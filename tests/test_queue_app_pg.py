"""실행 대기열을 앱에 연결한 흐름 (https://github.com/reddol18/docflow/issues/5 2단계 측정 시험). 실제 Postgres(PGlite)와
Postgres 대기열(app/jobqueue_pg.py)로 돌린다 — API 경로(main) → 대기열 → 워커(app/worker.py) → 결과.
그래프는 호출만 적는 가짜(LLM·OCR 없음), 쪽 OCR도 가짜(conftest). 이름·값은 모두 지어낸 것. 표를 지우므로 운영 DB에 대지 말 것.
"""
import collections
import json
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import auth, jobqueue, runs, store, worker
from app.jobqueue import ASK, GRAPH, OCR_PAGE, KindSpec, NewJob, QueueConfig
from app.jobqueue_pg import PgQueue

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_PG_URL"), reason="TEST_PG_URL 없음")
ADMIN = {"authorization": "Bearer a", "x-docflow-csrf": "1"}
VIEWER2 = {"authorization": "Bearer v", "x-docflow-csrf": "1"}
SESSIONS = {"a": auth.User(1, "a", "a", "admin"), "v": auth.User(2, "v", "v", "viewer")}
JPG = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))[1].tobytes()
IDLE = 0.6


class FakeGraph:
    """LangGraph 대신: 받은 입력을 적고, 그 순간을 진행 이벤트로도 남긴다 (OCR 이벤트와 순서를 보려고)"""

    def __init__(self, interrupts=(), fail=0, nxt=()):
        self.calls, self.fail, self.state = [], fail, SimpleNamespace(next=nxt, interrupts=list(interrupts),
                                                                       values={"docs": []})

    def invoke(self, arg, cfg):
        vol = cfg["configurable"]["thread_id"]
        self.calls.append(arg)
        store.event(vol, "graph", "start", None)
        if self.fail:
            self.fail -= 1
            self.state.next = ("ocr",)  # 실패한 실행처럼 멈춘 곳이 남는다
            raise RuntimeError("가상 실패")
        self.state.next = ()
        self.state.values = {"docs": [], "indexed": 0}  # 색인까지 끝난 철

    def get_state(self, cfg):
        return self.state


def cfg(**kw):
    base = QueueConfig(kinds={OCR_PAGE: KindSpec(idle=IDLE, limit=kw.pop("limit", 2000)),
                              GRAPH: KindSpec(idle=IDLE, limit=200, heartbeat=0.2),
                              ASK: KindSpec(idle=IDLE, limit=100)},
                       retry_after=30, max_attempts=3, lock_timeout=2)
    return replace(base, **kw)


@pytest.fixture
def app(pg_store, monkeypatch, tmp_path):
    from app import main
    auth.audit_flush()
    with pg_store.pool.connection() as c:
        for t in ("audit", "events", "edits", "inspection_plan", "inspection", "users", "ask_request", "run_stop", "api_quota"):
            c.execute(f"DELETE FROM {t}")  # noqa: S608 — 고정된 표 이름
        c.execute("INSERT INTO users (id, username, role) VALUES (1, 'a', 'admin'), (2, 'v', 'viewer')")
    monkeypatch.setattr(auth, "MODES", frozenset({"local"}))
    monkeypatch.setattr(auth, "session_user", lambda t: SESSIONS.get(t))
    monkeypatch.setattr(auth, "_anon", collections.deque())
    monkeypatch.setattr(auth, "_anon_state", {"dropped": 0, "overflow": 0})
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(worker, "NOT_YET_WAIT", 0.01)
    monkeypatch.setattr(worker, "HOLD_FACTOR", 30.0)  # 기다림 상한은 test_hold_* 에서 따로
    q = PgQueue(pg_store.pool, cfg(), poll=0.05)
    runs.set_queue(q)
    g = FakeGraph()
    monkeypatch.setattr(main, "G", g)
    yield SimpleNamespace(main=main, q=q, g=g, c=TestClient(main.app))
    runs.set_queue(None)


def upload(a, vol, n):
    files = [("files", (f"p{i:02d}.jpg", JPG, "image/jpeg")) for i in range(1, n + 1)]
    assert a.c.post(f"/volumes/{vol}/pages", headers=ADMIN, files=files).status_code == 200


def events(vol):
    return [(e["node"], e["phase"]) for e in store.events(vol)]


def test_run_splits_into_page_jobs_then_one_graph_after_last_page(app):
    """/run → 쪽 수만큼 ocr_page 작업. 쪽 작업을 하나씩 처리하는 동안 graph는 없고, 마지막 쪽 뒤에 딱 하나 —
    진행 이벤트도 run.start → ocr_page.end × 쪽 수 → 그래프 시작 순서"""
    upload(app, "v1", 3)
    r = app.c.post("/volumes/v1/run", headers=ADMIN)
    assert r.status_code == 200
    assert app.q.stats(OCR_PAGE).length == 3 and app.q.stats(GRAPH).length == 0
    assert app.c.get("/volumes/v1", headers=ADMIN).json()["stage"] == "queued"
    w = worker.Worker(q=app.q, name="w1")
    for _ in (2, 1):
        assert w.run_once(OCR_PAGE)
        assert app.q.stats(GRAPH).length == 0, "마지막 쪽 전에 graph가 들어감"
        assert app.c.get("/volumes/v1", headers=ADMIN).json()["stage"] == "running"
    assert w.run_once(OCR_PAGE)
    assert app.q.stats(GRAPH).length == 1
    assert w.run_once(GRAPH) and not w.run_once(GRAPH)
    assert app.g.calls == [{"vol": "v1", "review_mode": "human"}]
    ev = events("v1")
    assert ev[:5] == [("run", "start"), ("ocr_page", "end"), ("ocr_page", "end"), ("ocr_page", "end"), ("graph", "start")]
    assert ev[-1] == ("run", "end")
    s = app.c.get("/volumes/v1", headers=ADMIN).json()
    assert s["stage"] == "done" and s["running"] is None and s["ocr_done"] == 3
    assert runs.row("v1")["outcome"] == "ok" and runs.row("v1")["arg"] is None
    # 다 읽은 철을 다시 돌리면 OCR 작업 없이 graph 하나
    assert app.c.post("/volumes/v1/run", headers=ADMIN).status_code == 200
    assert app.q.stats(OCR_PAGE).length == 0 and app.q.stats(GRAPH).length == 1


def test_run_over_limit_429_changes_nothing(app, monkeypatch):
    """대기열 상한을 넘는 /run → 429 + Retry-After: 30. 실행 표시·대기열 길이·검사 목록·단계가 그대로"""
    app.q.cfg = cfg(limit=4)
    runs.set_queue(app.q)
    upload(app, "full", 1)
    app.q.put([NewJob(OCR_PAGE, vol="other", page=f"x{i}", ref="1") for i in range(3)])  # 다른 철 작업 3개
    upload(app, "v2", 2)
    plan = {"rate": 0.5, "fields100": [], "seed": 1, "flagged": 0, "unflagged": 1, "sample": 1}
    store.create_inspection("v2", plan, {"p01": "sample"}, 1)
    before = app.c.get("/volumes/v2", headers=ADMIN).json()
    r = app.c.post("/volumes/v2/run", headers=ADMIN)
    assert r.status_code == 429 and r.headers["retry-after"] == "30"
    after = app.c.get("/volumes/v2", headers=ADMIN).json()
    assert (after["stage"], after["running"]) == (before["stage"], before["running"]) == ("new", None)
    assert app.q.stats(OCR_PAGE).length == 3 and runs.row("v2") is None
    assert store.inspection_plan("v2") is not None  # 넣지 못했으면 검사 목록도 그대로
    assert ("run", "start") not in events("v2")
    assert app.main.running.get("v2") is None
    rows = [(r["action"], r["result"]) for r in store.audit_log() if r["vol"] == "v2"]
    assert ("run", "rejected_429") in rows


def test_queue_busy_is_503(app, monkeypatch):
    upload(app, "v3", 1)
    monkeypatch.setattr(runs, "put", lambda jobs: (_ for _ in ()).throw(jobqueue.QueueBusy(OCR_PAGE, 17)))
    r = app.c.post("/volumes/v3/run", headers=ADMIN)
    assert r.status_code == 503 and r.headers["retry-after"] == "17"  # 대기열이 준 값 그대로
    assert runs.row("v3") is None  # 확정한 행도 되돌린다


def test_run_while_running_409_and_upload_blocked(app):
    upload(app, "v4", 1)
    assert app.c.post("/volumes/v4/run", headers=ADMIN).status_code == 200
    assert app.c.post("/volumes/v4/run", headers=ADMIN).status_code == 409
    files = [("files", ("p09.jpg", JPG, "image/jpeg"))]
    assert app.c.post("/volumes/v4/pages", headers=ADMIN, files=files).status_code == 409
    worker.drain(worker.Worker(q=app.q))
    assert app.c.post("/volumes/v4/run", headers=ADMIN).status_code == 200


def test_dead_worker_page_job_reclaimed(app):
    """쪽 작업을 꺼낸 워커가 죽으면(ack 없음) 유휴 시간 뒤 다른 워커가 되찾아 끝내고 graph까지 간다"""
    upload(app, "v5", 2)
    assert app.c.post("/volumes/v5/run", headers=ADMIN).status_code == 200
    lost = app.q.take(OCR_PAGE, "dead-worker")
    assert lost is not None
    w = worker.Worker(q=app.q, name="w2")
    assert w.run_once(OCR_PAGE)  # 나머지 쪽
    assert not w.run_once(OCR_PAGE) and app.q.stats(GRAPH).length == 0  # 죽은 워커의 쪽은 아직
    time.sleep(IDLE + 0.3)
    worker.drain(w)
    assert app.g.calls and runs.row("v5")["outcome"] == "ok"
    assert not app.q.ack(lost)  # 늦게 살아난 옛 워커는 아무것도 못 한다


def test_dead_graph_worker_reclaimed_resumes_from_checkpoint(app):
    """그래프를 돌리던 워커가 죽으면 되찾은 워커가 체크포인트에서 이어 간다 (처음 입력을 다시 넣지 않음)"""
    upload(app, "v6", 1)
    assert app.c.post("/volumes/v6/run", headers=ADMIN).status_code == 200
    w = worker.Worker(q=app.q, name="w1")
    assert w.run_once(OCR_PAGE)
    job = app.q.take(GRAPH, "dead-worker")
    run = int(job.ref)
    _, claim = runs.claim_graph("v6", run, job.id, job.lease, stale=IDLE)
    w._input(job, run, claim, (job.id, job.lease))  # 시작 표시까지 하고 죽음
    app.g.state.next = ("doc",)
    time.sleep(IDLE + 0.3)
    assert w.run_once(GRAPH)
    assert app.g.calls == [None] and runs.row("v6")["outcome"] == "ok"


def test_graph_failure_retries_then_error(app):
    """그래프 실패는 시도로 센다 — 두 번 실패 뒤 세 번째에 끝나면 ok, 세 번 다 실패하면 오류로 닫고 감사·이벤트"""
    upload(app, "v7", 1)
    app.g.fail = 2
    assert app.c.post("/volumes/v7/run", headers=ADMIN).status_code == 200
    worker.drain(worker.Worker(q=app.q))
    assert runs.row("v7")["outcome"] == "ok" and len(app.g.calls) == 3
    assert app.g.calls[1:] == [None, None]  # 다시 할 때는 체크포인트에서
    app.g.fail = 9
    assert app.c.post("/volumes/v7/run", headers=ADMIN).status_code == 200
    worker.drain(worker.Worker(q=app.q))
    r = runs.row("v7")
    assert r["state"] == "ended" and r["outcome"] == "error"
    assert app.c.get("/volumes/v7", headers=ADMIN).json()["running"] is None
    assert [x["result"] for x in store.audit_log() if x["action"] == "run_done"][0] == "error"
    assert app.q.stats(GRAPH).length == 0


def test_page_job_dead_closes_run(app, monkeypatch):
    """쪽 OCR이 max_attempts번 실패하면 죽은 작업 → 실행을 오류로 닫는다 (영원히 '실행 중'으로 남지 않게)"""
    upload(app, "v8", 1)
    from app import graph as flow
    monkeypatch.setattr(flow, "ocr_one", lambda vol, p: (_ for _ in ()).throw(OSError("가상 디스크 오류")))
    assert app.c.post("/volumes/v8/run", headers=ADMIN).status_code == 200
    worker.drain(worker.Worker(q=app.q))
    assert runs.row("v8")["outcome"] == "error" and app.q.stats(OCR_PAGE).dead == 1
    assert ("run", "error") in events("v8")
    assert app.c.get("/volumes/v8", headers=ADMIN).json()["running"] is None


def test_bad_names_and_stale_jobs_dropped(app):
    """대기열 본문은 믿지 않는다: 철·쪽 이름이 규칙에 안 맞으면 경로에 쓰지 않고 버린다. 옛 실행 번호의 작업도 버린다"""
    seen = []
    from app import graph as flow
    real = flow.ocr_one
    flow.ocr_one = lambda vol, p: seen.append((vol, p))
    try:
        app.q.put([NewJob(OCR_PAGE, vol="..", page="p01", ref="1"), NewJob(OCR_PAGE, vol="v9", page="../x", ref="1"),
                   NewJob(GRAPH, vol="a/b", ref="1"), NewJob(GRAPH, vol="v9", ref="x")])
        upload(app, "v9", 1)
        assert app.c.post("/volumes/v9/run", headers=ADMIN).status_code == 200
        app.q.put([NewJob(OCR_PAGE, vol="v9", page="p01", ref="1")])  # 옛 실행
        worker.drain(worker.Worker(q=app.q))
    finally:
        flow.ocr_one = real
    assert seen == [("v9", "p01")]  # 지금 실행의 쪽 하나만
    assert app.q.stats(OCR_PAGE).length == 0 and app.q.stats(GRAPH).length == 0


def test_duplicate_graph_job_runs_once(app):
    upload(app, "va", 1)
    assert app.c.post("/volumes/va/run", headers=ADMIN).status_code == 200
    w = worker.Worker(q=app.q, name="w1")
    assert w.run_once(OCR_PAGE)
    run = runs.row("va")["run"]
    app.q.put([NewJob(GRAPH, vol="va", ref=str(run))])  # 넣기 재시도로 생긴 겹침
    first = app.q.take(GRAPH, "w1")
    assert runs.claim_graph("va", run, first.id, first.lease, stale=IDLE)[0] == "ok"
    worker.drain(w)  # 두 번째 graph 작업은 버려진다
    assert app.g.calls == []
    w.handle(first)
    assert len(app.g.calls) == 1 and runs.row("va")["outcome"] == "ok"


def test_review_submit_goes_through_queue(app):
    """검토 제출 → graph 작업(검토 값) → 워커가 Command(resume)로 잇는다. 대기열이 가득 차면 429이고 이력도 남지 않는다"""
    intr = SimpleNamespace(value={"flagged": [{"doc_id": "d1", "pages": ["p01"], "fields": {"title": "옛"}, "flags":
                                               {"title": ["x"]}, "hw": {}}]}, id="7" * 32)
    app.g.state.interrupts = [intr]
    app.q.cfg = replace(app.q.cfg, kinds={**app.q.cfg.kinds, GRAPH: KindSpec(idle=IDLE, limit=1)})
    app.q.put([NewJob(GRAPH, vol="zz", ref="1")])
    r = app.c.post("/review/vb/json", headers=ADMIN, json={"d1": {"title": "가상 새 제목"}})
    assert r.status_code == 429 and r.headers["retry-after"] == "30"
    with store.pool.connection() as c:
        assert c.execute("SELECT count(*) AS n FROM edits WHERE vol = 'vb'").fetchone()["n"] == 0
    c_ = app.q.take(GRAPH, "x")
    app.q.ack(c_)
    r = app.c.post("/review/vb/json", headers=ADMIN, json={"d1": {"title": "가상 새 제목"}})
    assert r.status_code == 200
    assert app.c.post("/review/vb/json", headers=ADMIN, json={}).status_code == 409  # 넣은 제출이 돌기 전 두 번째
    app.g.state.interrupts = []

    def resume(arg, cfg_):
        app.g.calls.append(arg)
    app.g.invoke = resume
    worker.drain(worker.Worker(q=app.q))
    assert len(app.g.calls) == 1 and app.g.calls[0].resume == {"7" * 32: {"d1": {"title": "가상 새 제목"}}}
    assert runs.row("vb")["arg"] is None  # 검토 값은 끝나면 지운다


def test_ask_through_queue(app, monkeypatch):
    """/ask → 요청 행(질문 본문) + 대기열(id만) → 워커 → 결과 조회. 기다림 안에 못 끝나면 202 {id} → /ask/{id}.
    다른 사람은 남의 요청을 못 본다. 대기열이 가득 차면 429"""
    monkeypatch.setattr(app.main, "hybrid", lambda q, yf, yt, k, user=None: [])
    monkeypatch.setattr(app.main.llm, "answer", lambda q, hits, user_id=None: ("가상 답", []))
    monkeypatch.setattr(app.main, "ASK_WAIT", 0)
    r = app.c.get("/ask", params={"q": "가상 질문"}, headers=ADMIN)
    assert r.status_code == 202
    req = r.json()["id"]
    with store.pool.connection() as c:
        qb = c.execute("SELECT body FROM job_queue WHERE kind = 'ask'").fetchone()["body"]
    assert qb == {"ref": req}  # 대기열에는 id만 (질문 본문은 ask_request)
    assert app.c.get(f"/ask/{req}", headers=ADMIN).status_code == 202
    worker.drain(worker.Worker(q=app.q))
    assert app.c.get(f"/ask/{req}", headers=VIEWER2).status_code == 404  # 남의 요청
    r = app.c.get(f"/ask/{req}", headers=ADMIN)
    # answer_id: 👍/👎가 가리키는 답 (https://github.com/reddol18/docflow/issues/23) — 요청 id와 같다
    assert r.status_code == 200 and r.json() == {"answer": "가상 답", "sources": [], "warnings": [], "answer_id": req}
    assert app.c.get(f"/ask/{req}", headers=ADMIN).status_code == 404  # 한 번 돌려주면 지운다
    assert app.c.get("/ask/..%2F..", headers=ADMIN).status_code == 404
    # 기다림 안에 끝나면 예전처럼 바로 답 (워커가 다른 스레드에서 돈다)
    import threading
    monkeypatch.setattr(app.main, "ASK_WAIT", 10)
    stop = threading.Event()
    t = threading.Thread(target=worker.Worker(q=app.q).loop, args=(ASK, stop), daemon=True)
    t.start()
    try:
        r = app.c.get("/ask", params={"q": "가상 질문 둘"}, headers=ADMIN)
    finally:
        stop.set()
        t.join(5)
    assert r.status_code == 200 and r.json()["answer"] == "가상 답"
    # 예산이 차면 503 (워커가 남긴 코드 → API가 예전과 같은 처리기로)
    monkeypatch.setattr(app.main, "hybrid", lambda *a, **k: (_ for _ in ()).throw(app.main.llm.BudgetExceeded("가상")))
    monkeypatch.setattr(app.main, "ASK_WAIT", 0)
    req = app.c.get("/ask", params={"q": "가상 셋"}, headers=ADMIN).json()["id"]
    worker.drain(worker.Worker(q=app.q))
    r = app.c.get(f"/ask/{req}", headers=ADMIN)
    assert r.status_code == 503 and r.json()["code"] == "budget"
    with store.pool.connection() as c:  # 질문 본문은 끝나면 지운다
        assert c.execute("SELECT count(*) AS n FROM ask_request WHERE q <> ''").fetchone()["n"] == 0
    app.q.cfg = replace(app.q.cfg, kinds={**app.q.cfg.kinds, ASK: KindSpec(idle=IDLE, limit=1)})
    app.q.put([NewJob(ASK, ref="x" * 20)])
    r = app.c.get("/ask", params={"q": "가상 넷"}, headers=ADMIN)
    assert r.status_code == 429 and r.headers["retry-after"] == "30"


def test_resume_unfinished_on_worker_start(app):
    """워커 기동 때: 그래프가 중간에 멈춘 철(예전 판에서 Pod 재시작으로 끊김, 실행 행 없음)을 이어 간다.
    검토 대기·실행 중·마지막 실행 오류·한도 멈춤인 철은 건드리지 않는다. 두 워커가 함께 떠도 한 번만"""
    for v in ("s1", "s2", "s3", "s4"):
        (store.pages_dir(v)).mkdir(parents=True)
    app.g.state.next = ("doc",)
    runs.prepare("s2", runs.next_run(), "start", {})
    runs.end("s2", runs.row("s2")["run"], "error")  # 마지막 실행이 오류 — 사람이 /resume
    store.set_run_stop("s3", "budget")
    run4 = runs.next_run()
    runs.prepare("s4", run4, "start", {})  # 실행 중 — 대기열 작업이 잇는다
    runs.ready("s4", run4)
    assert worker.resume_unfinished(app.main) == ["s1"]
    assert worker.resume_unfinished(app.main) == []  # 두 번째 워커
    assert app.q.stats(GRAPH).length == 1
    worker.drain(worker.Worker(q=app.q), kinds=(GRAPH,))
    assert app.g.calls == [None] and runs.row("s1")["outcome"] in ("ok", "error")
    assert ("run", "start") in events("s1")


BACKENDS = ["pg", "fakeredis", "redis-real"]


def use_backend(app, backend, request):
    """대기열 구현을 바꿔 끼운다 — Redis는 되돌리기·실패가 새 항목 id를 만든다(PG는 같은 행)는 차이가 임대 판단에 걸리므로
    임대 시험은 세 구현 모두에. redis-real은 실제 Redis 7.4 + 앱 전용 ACL 사용자 (TEST_REDIS_URL, 선택)"""
    if backend == "pg":
        return
    import fakeredis

    from app.jobqueue_redis import RedisQueue
    if backend == "fakeredis":
        q = RedisQueue(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True), cfg(), prefix="t:app",
                       poll=0.05)
    else:
        from test_jobqueue import REAL_REDIS, acl_queue
        if not REAL_REDIS:
            pytest.skip("TEST_REDIS_URL 없음 — 실제 Redis 시험은 선택")
        q = acl_queue(request, cfg())
    app.q = q
    runs.set_queue(q)


def _graph_job(app, vol, pages=1):
    upload(app, vol, pages)
    assert app.c.post(f"/volumes/{vol}/run", headers=ADMIN).status_code == 200
    w = worker.Worker(q=app.q, name="w0")
    while w.run_once(OCR_PAGE):
        pass
    return runs.row(vol)["run"]


def test_heartbeat_failure_cancels_graph_before_reclaimer_starts(app, monkeypatch):
    """A가 긴 노드 안에 있는 동안 살아 있음 표시가 계속 실패하면(대기열 오류) A는 (유휴 - 표시 간격)초 뒤 임대를 잃은 것으로
    보고 다음 노드 경계에서 끊긴다. B는 A가 노드 안에 있을 때부터 계속 꺼내려 하지만, 대기열 유휴 시간과 A의 행 표시가
    멈출 때까지 쥐지 못한다 — 'A가 끊김'이 'B 시작'보다 먼저이고, 결과는 B만 남긴다"""
    import threading

    from app import cancel
    run = _graph_job(app, "vh")
    order, lock, a_in = [], threading.Lock(), threading.Event()

    def note(*x):
        with lock:
            order.append(x)

    class SlowGraph(FakeGraph):
        def invoke(self, arg, cfg_):
            who = threading.current_thread().name
            vol = cfg_["configurable"]["thread_id"]
            note(who, "start")
            if who == "A":
                a_in.set()
                try:
                    for _ in range(500):  # 긴 노드들 — 노드 경계마다 취소 표시를 본다 (app/graph.py traced)
                        cancel.check(vol)
                        time.sleep(0.02)
                except cancel.Cancelled:
                    note("A", "cancelled")
                    raise
                raise AssertionError("A가 끊기지 않음")
            self.state.next, self.state.values = (), {"docs": [], "indexed": 0}
            note(who, "end")
    monkeypatch.setattr(app.main, "G", SlowGraph(nxt=("doc",)))
    real_hb = app.q.heartbeat

    def hb(job):  # A의 살아 있음 표시만 대기열 오류
        if job.consumer == "A":
            raise ConnectionError("가상 대기열 끊김")
        return real_hb(job)
    monkeypatch.setattr(app.q, "heartbeat", hb)
    ta = threading.Thread(target=worker.Worker(q=app.q, name="A").run_once, args=(GRAPH,), name="A")
    ta.start()
    assert a_in.wait(5)
    wb = worker.Worker(q=app.q, name="B")

    def b_loop():
        end = time.monotonic() + 15
        while time.monotonic() < end and runs.row("vh")["state"] != "ended":
            wb.run_once(GRAPH, wait=0.05)
    tb = threading.Thread(target=b_loop, name="B")
    tb.start()  # A가 노드 안에 있는 동안 B가 떠 있다
    ta.join(15)
    tb.join(15)
    assert not ta.is_alive() and not tb.is_alive()
    assert ("A", "cancelled") in order and ("B", "start") in order
    assert order.index(("A", "cancelled")) < order.index(("B", "start"))  # 겹치지 않음
    assert ("A", "end") not in order and order[-1] == ("B", "end")
    r = runs.row("vh")
    assert (r["run"], r["outcome"]) == (run, "ok") and app.q.stats(GRAPH).length == 0


@pytest.mark.parametrize("backend", BACKENDS)
def test_claim_waits_while_previous_lease_alive(app, backend, request):
    """같은 graph 작업을 되찾았어도 앞선 임대의 행 표시가 살아 있으면 쥐지 않고, 작업을 쥔 채(되돌리지 않고 — Redis는 되돌리면
    새 id가 되어 '다른 작업'으로 버려진다) 기다린다. 앞선 표시가 멈추면 넘겨받아 한 번 돌린다. 옛 임대로는 결과를 못 남긴다"""
    import threading
    use_backend(app, backend, request)
    run = _graph_job(app, "vw")
    old = app.q.take(GRAPH, "old")
    assert runs.claim_graph("vw", run, old.id, old.lease, stale=IDLE)[0] == "ok"
    alive = threading.Event()
    alive.set()

    def old_row_beat():  # 옛 워커: 행 표시만 (대기열 표시는 끊김 → 대기열은 되찾게 해 줌)
        while alive.is_set():
            runs.beat_graph("vw", run, (old.id, old.lease))
            time.sleep(0.1)
    tb = threading.Thread(target=old_row_beat, daemon=True)
    tb.start()
    time.sleep(IDLE + 0.2)
    w = worker.Worker(q=app.q, name="new")
    tw = threading.Thread(target=w.run_once, args=(GRAPH, 5.0))  # 되찾을 때까지 기다리며 꺼낸다 (부하에도)
    tw.start()
    time.sleep(1.2)
    assert tw.is_alive() and app.g.calls == []  # 쥔 채 기다리는 중
    s = app.q.stats(GRAPH)
    assert (s.length, s.running) == (1, 1)  # 되돌리지 않았다 (새 항목 없음)
    alive.clear()  # 옛 워커가 사라짐
    tw.join(10)
    assert not tw.is_alive() and len(app.g.calls) == 1 and runs.row("vw")["outcome"] == "ok"
    assert app.q.stats(GRAPH).length == 0
    assert not runs.end("vw", run, "error", (old.id, old.lease))  # 옛 임대로는 결과를 못 남긴다


def test_preparing_row_job_released_not_counted(app):
    """행이 준비 중(preparing)일 때 꺼낸 작업은 시도로 세지 않고 되돌린다. 준비가 끝나면 처리한다"""
    upload(app, "vp", 1)
    run = runs.next_run()
    runs.prepare("vp", run, "start", {"review_mode": "human"}, pages_left=1)
    app.q.put([NewJob(OCR_PAGE, vol="vp", page="p01", ref=str(run))])
    w = worker.Worker(q=app.q, name="w")
    for _ in range(4):  # max_attempts(3)보다 많이 — 죽은 작업이 되지 않는다
        assert w.run_once(OCR_PAGE)
    assert app.q.stats(OCR_PAGE).dead == 0 and app.q.stats(OCR_PAGE).length == 1
    runs.ready("vp", run)
    worker.drain(w)
    assert runs.row("vp")["outcome"] == "ok"


def test_commit_is_conditional_and_races_with_resume(app):
    """행 확정은 끝난 행일 때만 — 실행 중이면 Busy(409). 자동 재개와 /run이 겹쳐도 하나만 이긴다"""
    upload(app, "vr", 1)
    app.g.state.next = ("doc",)  # 그래프가 중간에 멈춘 철
    assert worker.resume_unfinished(app.main) == ["vr"]
    assert app.c.post("/volumes/vr/run", headers=ADMIN).status_code == 409  # 자동 재개가 먼저
    with pytest.raises(runs.Busy):
        runs.prepare("vr", runs.next_run(), "start", {})
    worker.drain(worker.Worker(q=app.q))
    app.g.state.next = ("doc",)
    assert app.c.post("/volumes/vr/run", headers=ADMIN).status_code == 200  # /run이 먼저면
    assert worker.resume_unfinished(app.main) == []  # 재개는 건너뛴다


def test_before_failure_rolls_back(app, monkeypatch):
    """검토 기록(before)이 실패하면 행을 되돌리고, 이미 넣은 작업은 실행 번호가 달라 워커가 버린다 (검토 값이 반영되지 않음)"""
    intr = SimpleNamespace(value={"flagged": []}, id="9" * 32)
    app.g.state.interrupts = [intr]
    monkeypatch.setattr(app.main, "record_review", lambda *a: (_ for _ in ()).throw(RuntimeError("가상 저장 실패")))
    r = app.c.post("/review/vc/json", headers=ADMIN, json={})
    assert r.status_code == 500 and runs.row("vc") is None
    worker.drain(worker.Worker(q=app.q))
    assert app.g.calls == [] and app.q.stats(GRAPH).length == 0


def test_sweep_closes_orphan_active_runs(app):
    """작업이 유실된 실행(활성인데 대기열에 그 철 작업이 없음)은 감시가 오류로 닫는다 — 작업이 남아 있으면 그대로"""
    upload(app, "vs", 1)
    assert app.c.post("/volumes/vs/run", headers=ADMIN).status_code == 200
    upload(app, "vt", 1)
    assert app.c.post("/volumes/vt/run", headers=ADMIN).status_code == 200
    with store.pool.connection() as c:  # vs의 작업이 유실됨 (Redis 초기화 등)
        c.execute("DELETE FROM job_queue WHERE body->>'vol' = 'vs'")
    assert runs.sweep(app.q, stale=3600) == []  # 아직 오래되지 않음
    time.sleep(0.3)
    assert runs.sweep(app.q, stale=0.1) == ["vs"]  # vt는 작업이 있어 그대로
    assert runs.row("vs")["outcome"] == "error" and runs.row("vt")["state"] == "queued"
    assert ("run", "error") in events("vs")
    assert app.c.post("/volumes/vs/run", headers=ADMIN).status_code == 200  # 다시 돌릴 수 있다


def test_bad_page_name_closes_run(app):
    """쪽 이름이 규칙에 맞지 않는 작업은 버리고, 그 실행을 오류로 닫는다 (영원히 실행 중으로 남지 않게)"""
    upload(app, "vx", 1)
    assert app.c.post("/volumes/vx/run", headers=ADMIN).status_code == 200
    run = runs.row("vx")["run"]
    with store.pool.connection() as c:
        c.execute("UPDATE job_queue SET body = jsonb_set(body, '{page}', '\"a/b\"') WHERE body->>'vol' = 'vx'")
    worker.drain(worker.Worker(q=app.q))
    r = runs.row("vx")
    assert (r["run"], r["outcome"]) == (run, "error")


@pytest.mark.parametrize("backend", BACKENDS)
def test_ask_runs_once_even_if_reclaimed(app, monkeypatch, backend, request):
    """ask 작업을 되찾았는데 앞선 워커가 행 표시 중이면 처리하지 않고 쥔 채 기다린다. 앞선 워커가 끝내면 버리고(한 번만),
    사라지면 넘겨받아 한 번 처리한다 — 영구 running 없음"""
    import threading
    use_backend(app, backend, request)
    calls = []
    monkeypatch.setattr(app.main, "ask_answer",
                        lambda q, yf, yt, user, contexts=None: calls.append(q) or {"answer": "새 워커", "sources": []})
    monkeypatch.setattr(app.main, "ASK_WAIT", 0)

    def old_holds(req):
        first = app.q.take(ASK, "old")
        tok = f"{first.id}:{first.lease}"
        assert runs.ask_claim(req, tok, stale=IDLE) is not None
        alive = threading.Event()
        alive.set()

        def beat():
            while alive.is_set():
                runs.ask_beat(req, tok)
                time.sleep(0.1)
        threading.Thread(target=beat, daemon=True).start()
        time.sleep(IDLE + 0.2)
        tw = threading.Thread(target=worker.Worker(q=app.q, name="new").run_once, args=(ASK, 5.0))
        tw.start()
        time.sleep(1.0)
        assert tw.is_alive() and calls == []  # 처리하지 않고 쥔 채 기다림
        return tok, alive, tw
    # 1) 앞선 워커가 끝냄 → 새 워커는 버린다
    req = app.c.get("/ask", params={"q": "가상 하나"}, headers=ADMIN).json()["id"]
    tok, alive, tw = old_holds(req)
    assert runs.ask_done(req, {"answer": "옛 워커", "sources": []}, None, tok)
    alive.clear()
    tw.join(10)
    assert not tw.is_alive() and calls == []
    assert app.c.get(f"/ask/{req}", headers=ADMIN).json()["answer"] == "옛 워커"
    # 2) 앞선 워커가 사라짐 → 표시가 멈추면 넘겨받아 한 번 처리
    req = app.c.get("/ask", params={"q": "가상 둘"}, headers=ADMIN).json()["id"]
    tok, alive, tw = old_holds(req)
    alive.clear()
    tw.join(10)
    assert not tw.is_alive() and calls == ["가상 둘"]
    r = app.c.get(f"/ask/{req}", headers=ADMIN)
    assert r.status_code == 200 and r.json()["answer"] == "새 워커"
    assert app.q.stats(ASK).length == 0


def test_ask_poll_refunds_quota_on_budget(app, monkeypatch):
    """결과 조회 경로(202 뒤 GET /ask/{id})의 예산 503도 호출 1회를 되돌린다 (동기 경로와 같은 함수)"""
    refunds = []
    monkeypatch.setattr(app.main, "ASK_WAIT", 0)
    monkeypatch.setattr(app.main, "hybrid", lambda *a, **k: (_ for _ in ()).throw(app.main.llm.BudgetExceeded("가상")))
    real = store.refund_quota
    monkeypatch.setattr(store, "refund_quota", lambda key, route, wins: (refunds.append((key, route, [w[0] for w in wins])),
                                                                          real(key, route, wins)))
    req = app.c.get("/ask", params={"q": "가상"}, headers=ADMIN).json()["id"]
    worker.drain(worker.Worker(q=app.q))
    row = runs.ask_get(req)
    assert app.c.get(f"/ask/{req}", headers=ADMIN).status_code == 503
    # 같은 결과를 두 조회가 동시에 읽었어도(행을 먼저 읽고 늦게 지움) 지운 쪽만 되돌린다
    with store.pool.connection() as c:
        c.execute("INSERT INTO ask_request (id, user_id, username, q, state, code, quota_key, quota_wins) "
                  "VALUES (%s, 1, 'a', '', 'error', 'budget', %s, %s::jsonb)",
                  (req, row["quota_key"], json.dumps(row["quota_wins"])))
    monkeypatch.setattr(runs, "ask_forget", lambda req_id, real=runs.ask_forget: (real(req_id), False)[1])  # 다른 조회가 먼저 지움
    assert app.c.get(f"/ask/{req}", headers=ADMIN).status_code == 404
    assert refunds == [("1", "ask", ["min", "day"])]  # 한 번만
    with store.pool.connection() as c:
        assert c.execute("SELECT coalesce(sum(n), 0) AS n FROM api_quota WHERE route = 'ask' AND kind = 'min'").fetchone()["n"] == 0


def test_summary_reads_run_states_once(app, monkeypatch):
    """철 목록은 실행 상태를 한 번에 읽는다 (철마다 runs.active를 부르지 않음)"""
    for v in ("l1", "l2", "l3"):
        upload(app, v, 1)
    monkeypatch.setattr(runs, "active", lambda vol: pytest.fail("철마다 읽음"))
    assert len(app.c.get("/volumes", headers=ADMIN).json()) >= 3


def test_hold_gives_up_without_release(app, monkeypatch):
    """쥔 채 기다리기(_hold): 자기 대기열 임대를 잃음·멈춤 신호·상한 → None (ack도 release도 없이 놓는다). 행이 끝나면 gone"""
    run = _graph_job(app, "vg")
    job = app.q.take(GRAPH, "w")
    w = worker.Worker(q=app.q, name="w")
    # 1) 기다리는 중 자기 임대를 잃음
    real_hb, n = app.q.heartbeat, []
    monkeypatch.setattr(app.q, "heartbeat", lambda j: (n.append(1), len(n) < 3 and real_hb(j))[1])
    assert w._hold(job, lambda: "retry") is None and len(n) == 3
    monkeypatch.setattr(app.q, "heartbeat", real_hb)
    assert app.q.stats(GRAPH).length == 1  # 되돌리지 않았다 (같은 항목)
    # 2) 멈춤 신호
    w.stopping.set()
    t0 = time.monotonic()
    assert w._hold(job, lambda: "retry") is None and time.monotonic() - t0 < 1
    w.stopping.clear()
    # 3) 상한 (유휴 시간 × HOLD_FACTOR)
    monkeypatch.setattr(worker, "HOLD_FACTOR", 1.0)
    t0 = time.monotonic()
    assert w._hold(job, lambda: "retry") is None and IDLE <= time.monotonic() - t0 < IDLE + 1
    # 4) 기다리는 중 실행이 끝남 → graph는 작업을 버린다
    monkeypatch.setattr(worker, "HOLD_FACTOR", 30.0)
    old = SimpleNamespace(id=job.id, lease="old-lease")
    with store.pool.connection() as c:  # 같은 작업의 앞선 임대가 쥐고 있고 표시가 살아 있다
        c.execute("UPDATE vol_run SET graph_job = %s, graph_lease = %s, graph_beat = clock_timestamp() + interval '1 hour' "
                  "WHERE vol = 'vg'", (old.id, old.lease))
    import threading
    tw = threading.Thread(target=w.graph, args=(job, run))
    tw.start()
    time.sleep(0.5)
    assert tw.is_alive()  # 기다리는 중
    with store.pool.connection() as c:
        c.execute("UPDATE vol_run SET state = 'ended', outcome = 'ok' WHERE vol = 'vg'")
    tw.join(5)
    assert not tw.is_alive() and app.q.stats(GRAPH).length == 0 and app.g.calls == []  # 버림 (돌리지 않음)


@pytest.mark.parametrize("backend", BACKENDS)
def test_ask_lost_lease_does_not_ack(app, monkeypatch, backend, request):
    """ask를 처리하던 워커가 임대를 잃으면(대기열 표시 오류가 이어짐) 결과를 남기지 않고 ack도 하지 않는다 — 그대로 두면
    대기열 항목이 사라지고 행은 running으로 남는다. 되찾은 워커가 넘겨받아 답한다 (LLM은 두 번 불릴 수 있다 — 결과는 한 번)"""
    import threading
    use_backend(app, backend, request)
    app.q.cfg = replace(app.q.cfg, kinds={**app.q.cfg.kinds, ASK: KindSpec(idle=IDLE, limit=100, heartbeat=0.15)})
    monkeypatch.setattr(app.main, "ASK_WAIT", 0)
    calls, release_a = [], threading.Event()

    def answer(q, yf, yt, user, contexts=None):
        who = threading.current_thread().name
        calls.append(who)
        if who == "A":
            release_a.wait(10)  # A는 오래 걸린다 — 그 사이 임대를 잃는다
        return {"answer": who, "sources": []}
    monkeypatch.setattr(app.main, "ask_answer", answer)
    real_hb = app.q.heartbeat
    monkeypatch.setattr(app.q, "heartbeat", lambda j: (_ for _ in ()).throw(ConnectionError("가상"))
                        if j.consumer == "A" else real_hb(j))
    req = app.c.get("/ask", params={"q": "가상"}, headers=ADMIN).json()["id"]
    ta = threading.Thread(target=worker.Worker(q=app.q, name="A").run_once, args=(ASK,), name="A")
    ta.start()
    time.sleep(IDLE + 0.3)  # A의 Keeper가 잃음으로 본다 (idle - beat 넘게 표시 실패)
    release_a.set()
    ta.join(5)
    assert runs.ask_get(req)["state"] == "running" and app.q.stats(ASK).length == 1  # A는 ack하지 않았다
    tb = threading.Thread(target=worker.Worker(q=app.q, name="B").run_once, args=(ASK, 5.0), name="B")
    tb.start()
    tb.join(10)
    r = app.c.get(f"/ask/{req}", headers=ADMIN)
    assert r.status_code == 200 and r.json()["answer"] == "B" and calls == ["A", "B"]
    assert app.q.stats(ASK).length == 0

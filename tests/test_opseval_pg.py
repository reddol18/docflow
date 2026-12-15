"""운영 평가 (https://github.com/reddol18/docflow/issues/23 조건 3~6) — 실제 Postgres(PGlite)·API 경로·워커 /ask 처리로 돌린다.
TEST_PG_URL이 없으면 건너뛴다. 표를 지우므로 운영 DB에 대지 말 것. 철·문서·이름·질문은 모두 지어낸 것, 심판은 가짜(네트워크 없음).
  조건 3  리포트의 기관·연도별 칸별 오류율·'표시 없이 고쳐진 비율' = 수정 이력에서 직접 센 값
  조건 4  검색·답변 화면 신호 네 종류(👍/👎+이유, 근거 클릭, 결과 0건, 바로 다시 검색)를 한 번씩 → 네 종류가 기록됨
  조건 5  답 N건 → 약 5%에 점수(DB + Phoenix 점수), 심판 실패는 /ask를 깨지 않음, 주간 평균이 기준 아래면 리포트 경고 + 감사 한 번
  조건 6  내보내기에 사람이 확인한 후보만, 사전 평가 질의 세트(#20) 형식으로 읽힘
  조건 7  가상 실명이 신호 이유·질문·문서 글·답·심판 응답에 있어도 서버 로그·감사·사용량·추적·Phoenix 점수·내보내기에 0건
"""
import collections
import datetime as dt
import importlib.util
import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import auth, judge, opseval, runs, store, tracing, worker
from app.jobqueue import ASK, KindSpec, QueueConfig
from app.jobqueue_pg import PgQueue

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_PG_URL"), reason="TEST_PG_URL 없음")
ADMIN = {"authorization": "Bearer a", "x-docflow-csrf": "1"}
VIEWER = {"authorization": "Bearer v", "x-docflow-csrf": "1"}
SESSIONS = {"a": auth.User(1, "a", "a", "admin"), "v": auth.User(2, "v", "v", "viewer")}
NAME = "가상실명홍길순"
TABLES = ("audit", "events", "edits", "documents", "users", "ask_request", "api_quota", "usage", "answer_log", "ops_signal",
          "judge_alert", "eval_feedback", "job_queue")
ROOT = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location("search_score", ROOT / "eval" / "search_score.py")
search_score = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(search_score)


@pytest.fixture
def app(pg_store, monkeypatch, tmp_path):
    from app import main
    auth.audit_flush()
    with pg_store.pool.connection() as c:
        for t in TABLES:
            c.execute(f"DELETE FROM {t}")  # noqa: S608 — 고정된 표 이름
        c.execute("INSERT INTO users (id, username, role) VALUES (1, 'a', 'admin'), (2, 'v', 'viewer')")
    monkeypatch.setattr(auth, "MODES", frozenset({"local"}))
    monkeypatch.setattr(auth, "session_user", lambda t: SESSIONS.get(t))
    monkeypatch.setattr(auth, "_anon", collections.deque())
    monkeypatch.setattr(auth, "_anon_state", {"dropped": 0, "overflow": 0})
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setitem(judge._impl, "inline", True)  # 심판을 이 스레드에서 (실제는 심판 스레드 하나)
    monkeypatch.setitem(judge._impl, "judge", None)
    q = PgQueue(pg_store.pool, QueueConfig(kinds={ASK: KindSpec(idle=0.6, limit=100)}, retry_after=30, max_attempts=3,
                                           lock_timeout=2), poll=0.05)
    runs.set_queue(q)
    monkeypatch.setattr(main, "ASK_WAIT", 0)
    yield SimpleNamespace(main=main, q=q, c=TestClient(main.app))
    runs.set_queue(None)


def rows(sql, args=()):
    with store.pool.connection() as c:
        return c.execute(sql, args).fetchall()


def doc(vol, did, year, flags=None, **f):
    fields = {"docno": "가상 100-1", "date": f"{year}-03-07", "recipient": "가상시장", "title": "가상 제목"} | f
    return {"doc_id": did, "vol": vol, "pages": [did], "flags": flags or {}, "reviewed": False, "fields": fields}


def ask(a, user=ADMIN, q="가상 질문"):
    """/ask → 워커 처리 → 결과 조회 (답 id가 붙는다)"""
    req = a.c.post("/ask", json={"q": q}, headers=user).json()["id"]
    worker.drain(worker.Worker(q=a.q), kinds=(ASK,))
    r = a.c.get(f"/ask/{req}", headers=user)
    assert r.status_code == 200, r.text
    return r.json()


def fake_answer(monkeypatch, main, hits, text="가상 답 [1234567-1995-0001/d1]"):
    monkeypatch.setattr(main, "hybrid", lambda q, yf, yt, k, user=None, empty_on_miss=False: [dict(h) for h in hits])
    monkeypatch.setattr(main.store, "load_ocr", lambda vol, d: {"lines": [f"{d} 본문"]})
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: (text, []))


HIT = {"vol": "1234567-1995-0001", "doc_id": "d1", "rrf": 0.1, "vector_rank": 1, "keyword_rank": None, "fields": {}}


# ---------- 조건 3 ----------

def test_field_quality_equals_direct_count(app):
    """리포트(/report) quality = 수정 이력(edits)에서 직접 센 값. 기관은 철 이름 규칙(AI Hub 88: 생산기관코드 7자리), 연도는 문서 연도"""
    A, B = "1234567-1995-0001", "7654321-1996-0001"
    store.save_documents([doc(A, "a1", 1995, {"serial": ["LLM"]}), doc(A, "a2", 1995), doc(A, "a3", 1995),
                          doc(A, "a4", 1997, {"date": ["형식"]}), doc(B, "b1", 1996), doc(B, "b2", 1996, {"title": ["LLM"]})])
    store.add_edits(A, [("a1", "docno", "x", "y", True),  # 표시(serial→docno) 있는 칸을 고침
                        ("a1", "title", "x", "y", False),  # 표시 없는 칸을 고침
                        ("a2", "title", "x", "y", False), ("a2", "title", "y", "z", False),  # 같은 칸 두 번 → 문서 1건
                        ("a4", "date", "x", "y")], 1, "review")  # 표시 값 없는 예전 행 → 문서의 지금 표시(date)로 본다
    store.add_edits(B, [("b2", "title", "x", "y"), ("b1", "recipient", "x", "y", False)], 1, "edit")
    store.add_edits(B, [("b1", "docno", "same", "same", False)], 1, "edit")  # 값이 같으면 고친 것이 아님
    r = app.c.get("/report", headers=VIEWER)
    assert r.status_code == 200
    q = r.json()["quality"]
    got = {(x["agency"], x["year"]): x for x in q["rows"]}

    # 직접 셈: 수정 이력 → (기관, 연도, 칸)마다 고쳐진 문서 수와 표시 없이 고쳐진 문서 수
    direct = rows(
        "SELECT split_part(e.vol, '-', 1) AS agency, d.year, e.field, count(DISTINCT e.doc_id) AS fixed, "
        "count(DISTINCT e.doc_id) FILTER (WHERE NOT coalesce(e.flagged, d.flags ? e.field OR (e.field = 'docno' AND d.flags ? 'serial'))) "
        "AS silent FROM edits e JOIN documents d ON d.vol = e.vol AND d.doc_id = e.doc_id WHERE e.old IS DISTINCT FROM e.new "
        "GROUP BY 1, 2, 3")
    docs = {(r["agency"], r["year"]): r["n"] for r in rows(
        "SELECT split_part(vol, '-', 1) AS agency, year, count(*) AS n FROM documents GROUP BY 1, 2")}
    assert {k: got[k]["docs"] for k in got} == docs
    assert len(direct) == 5
    for d in direct:
        c = got[(d["agency"], d["year"])]["fields"][d["field"]]
        n = docs[(d["agency"], d["year"])]
        assert (c["fixed"], c["silent"]) == (d["fixed"], d["silent"]), d
        assert c["error_rate"] == round(d["fixed"] / n, 4) and c["silent_rate"] == round(d["silent"] / n, 4)
    a95 = got[("1234567", 1995)]["fields"]
    assert (a95["docno"]["fixed"], a95["docno"]["silent"]) == (1, 0)
    assert (a95["title"]["fixed"], a95["title"]["silent"], a95["title"]["error_rate"]) == (2, 2, 0.6667)
    assert (a95["_any"]["fixed"], a95["_any"]["silent"]) == (2, 2)  # a1(title 표시 없음)·a2
    assert got[("1234567", 1997)]["fields"]["date"] == {"fixed": 1, "silent": 0, "error_rate": 1.0, "silent_rate": 0.0}
    assert got[("7654321", 1996)]["fields"]["title"]["silent"] == 0  # b2 title 표시 있음 (예전 행 → 지금 표시)
    assert got[("7654321", 1996)]["fields"]["docno"]["fixed"] == 0
    assert q["total"]["docs"] == 6 and q["total"]["fields"]["_any"]["fixed"] == 5
    csv = app.c.get("/report.csv", headers=VIEWER).text
    assert "기관,연도,문서,칸,고쳐진 문서,오류율,표시 없이 고쳐진 문서,표시 없이 고쳐진 비율" in csv
    assert "1234567,1995,3,제목,2,0.6667,2,0.6667" in csv


def test_edit_paths_record_flag_at_edit_time(app, monkeypatch):
    """문서 수정 경로(PATCH)가 고치기 전 표시를 칸마다 edits.flagged에 남긴다 (김해: serial 표시 → docno 칸)"""
    from app import main
    vol = "1234567-1995-0001"
    d = doc(vol, "p1", 1995, {"serial": ["LLM"]}) | {"hw": {}}
    store.save_documents([d])
    state = SimpleNamespace(next=(), interrupts=[], values={"docs": [d]})
    monkeypatch.setattr(main, "G", SimpleNamespace(get_state=lambda cfg: state, update_state=lambda *a, **k: None))
    monkeypatch.setattr(main.llm, "embed", lambda *a, **k: [[0.0]])
    monkeypatch.setattr(main.store, "upsert_vectors", lambda *a, **k: None)
    monkeypatch.setattr(main.flow, "doc_text", lambda vol, d: "x")
    r = app.c.patch(f"/documents/{vol}/p1", json={"docno": "가상 100-2", "title": "새 제목"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert {x["field"]: x["flagged"] for x in rows("SELECT field, flagged FROM edits")} == {"docno": True, "title": False}


# ---------- 조건 4 ----------

def test_four_signals_recorded(app, monkeypatch):
    """검색·답변 화면의 신호를 한 번씩: 👎+이유(+물은 질문), 근거 클릭, 결과 0건 검색, 바로 다시 검색 → 네 종류 모두 표에"""
    main = app.main
    fake_answer(monkeypatch, main, [HIT])
    out = ask(app, q=f"{NAME} 관련 질문")
    aid = out["answer_id"]
    assert rows("SELECT user_id, sampled FROM answer_log WHERE id = %s", (aid,)) == [{"user_id": 1, "sampled": False}]
    c = app.c
    r = c.post("/signals", json={"kind": "vote", "answer_id": aid, "vote": -1, "reason": f"{NAME}\n 틀림", "q": f"{NAME} 관련 질문"},
               headers=ADMIN)
    assert r.status_code == 200, r.text
    assert c.post("/signals", json={"kind": "click", "answer_id": aid, "vol": HIT["vol"], "doc_id": "d1", "rank": 1},
                  headers=ADMIN).status_code == 200
    assert c.post("/signals", json={"kind": "requery"}, headers=ADMIN).status_code == 200
    monkeypatch.setattr(main, "hybrid", lambda *a, **k: [])
    assert c.post("/search", json={"q": f"{NAME} 없는 검색"}, headers=ADMIN).json() == []
    got = rows("SELECT kind, vote, reason, q, vol, doc_id, rank, answer_id FROM ops_signal ORDER BY id")
    assert [g["kind"] for g in got] == ["vote", "click", "requery", "zero"]
    assert got[0]["vote"] == -1 and got[0]["reason"] == f"{NAME} 틀림" and got[0]["q"] == f"{NAME} 관련 질문"
    assert (got[1]["vol"], got[1]["doc_id"], got[1]["rank"], got[1]["answer_id"]) == (HIT["vol"], "d1", 1, aid)
    assert got[3]["q"] == f"{NAME} 없는 검색"
    # 다시 누르면 앞 표를 바꾼다. 👍에는 질문을 남기지 않는다
    assert c.post("/signals", json={"kind": "vote", "answer_id": aid, "vote": 1, "q": "남기지 않음"}, headers=ADMIN).status_code == 200
    votes = rows("SELECT id, vote, q FROM ops_signal WHERE kind = 'vote'")
    assert votes == [{"id": r.json()["id"], "vote": 1, "q": None}]  # 같은 행(id 그대로 — 관리자 판정이 따라간다)
    with pytest.raises(Exception, match="ops_signal_vote"):  # 동시 요청도 유일 색인이 한 행으로 막는다
        with store.pool.connection() as cn:
            cn.execute("INSERT INTO ops_signal (user_id, kind, answer_id, vote) VALUES (1, 'vote', %s, -1)", (aid,))
    assert opseval.signal_counts(dt.datetime(2000, 1, 1, tzinfo=store.KST), dt.datetime(2100, 1, 1, tzinfo=store.KST)) == \
        {"vote_up": 1, "vote_down": 0, "click": 1, "zero": 1, "requery": 1}
    # 거절: 남의 답 404, 없는 답 404, 이유 길이 넘침 422, 빠진 칸 422, 잘못된 철 400, 로그인 없음 401, 0건 종류는 받지 않음
    assert c.post("/signals", json={"kind": "vote", "answer_id": aid, "vote": -1}, headers=VIEWER).status_code == 404
    assert c.post("/signals", json={"kind": "vote", "answer_id": "z" * 20, "vote": 1}, headers=ADMIN).status_code == 404
    assert c.post("/signals", json={"kind": "vote", "answer_id": aid, "vote": -1, "reason": "가" * 201},
                  headers=ADMIN).status_code == 422
    assert c.post("/signals", json={"kind": "vote", "answer_id": aid}, headers=ADMIN).status_code == 422
    assert c.post("/signals", json={"kind": "click", "vol": "..", "doc_id": "d1"}, headers=ADMIN).status_code == 400
    assert c.post("/signals", json={"kind": "zero", "q": "x"}, headers=ADMIN).status_code == 422
    assert c.post("/signals", json={"kind": "requery"}, headers={"x-docflow-csrf": "1"}).status_code == 401
    auth.audit_flush()
    audits = rows("SELECT action, result, info FROM audit WHERE action = 'signal' ORDER BY id")
    assert audits[0]["result"] == "ok" and audits[0]["info"]["reason_len"] == len(f"{NAME} 틀림")
    assert {a["result"] for a in audits} >= {"ok", "rejected_404", "rejected_422", "rejected_400", "rejected_401"}


def test_signal_rate_limit(app, monkeypatch):
    monkeypatch.setitem(app.main.RATE, "signal", {"min": 2, "day": 100})
    for _ in range(2):
        assert app.c.post("/signals", json={"kind": "requery"}, headers=ADMIN).status_code == 200
    r = app.c.post("/signals", json={"kind": "requery"}, headers=ADMIN)
    assert r.status_code == 429 and "retry-after" in r.headers


# ---------- 조건 5 ----------

class FakeJudge:
    def __init__(self, score=0.75, fail=False):
        self.score, self.fail, self.calls = score, fail, []

    def faithfulness(self, question, answer, contexts):
        self.calls.append((question, answer, contexts))
        if self.fail:
            raise RuntimeError(f"가상 심판 오류 {NAME}")
        return self.score, False


def on_cfg(rate=0.05, **kw):
    return judge.load_config({"JUDGE_BASE_URL": "http://127.0.0.1:9/v1", "JUDGE_MODEL": "fake-judge",
                              "JUDGE_SAMPLE_RATE": str(rate), **kw})


def test_sample_about_five_percent(app, monkeypatch):
    """답 400건 → 표본 비율 5%(시드 고정) 근처만 점수가 붙고, 점수는 DB에 (리포트는 Phoenix 없이 센다)"""
    fj = FakeJudge(score=0.9)
    monkeypatch.setitem(judge._impl, "judge", fj)
    cfg = on_cfg()
    rng = random.Random(23).random
    out = {"answer": "가상 답", "sources": [HIT]}
    n = sum(judge.after_answer(f"ans{i:020d}", 1, "가상 질문", out, ["문맥"], rng=rng, cfg=cfg) for i in range(400))
    scored = rows("SELECT count(*) AS n FROM answer_log WHERE judge_state = 'done' AND score = 0.9")[0]["n"]
    assert 10 <= n <= 35 and scored == n == len(fj.calls)  # 기대 20건
    assert rows("SELECT count(*) AS n FROM answer_log")[0]["n"] == 400
    assert rows("SELECT DISTINCT judge_version, judge_model FROM answer_log WHERE score IS NOT NULL") == \
        [{"judge_version": judge.VERSION, "judge_model": "fake-judge"}]
    # 같은 답을 다시 처리하면(임대를 잃고 재처리) 앞 기록 그대로 — 두 번 채점하지 않는다
    assert not judge.after_answer(f"ans{0:020d}", 1, "가상 질문", out, ["문맥"], rng=lambda: 0.0, cfg=cfg)
    assert len(fj.calls) == n
    # 근거 없는 답·숨긴 답은 뽑지 않는다
    assert not judge.after_answer("x" * 20, 1, "q", {"answer": "a", "sources": []}, [], rng=lambda: 0.0, cfg=cfg)
    assert not judge.after_answer("y" * 20, 1, "q", {"answer": judge.llm.LEAK_MESSAGE, "sources": [HIT]}, [], rng=lambda: 0.0,
                                  cfg=cfg)


def test_judge_failure_does_not_break_ask(app, monkeypatch, capsys):
    """심판이 실패해도 /ask 답은 그대로. 상태 error, 서버 로그에는 예외 종류만"""
    fake_answer(monkeypatch, app.main, [HIT])
    monkeypatch.setitem(judge._impl, "judge", FakeJudge(fail=True))
    monkeypatch.setattr(judge, "CONFIG", on_cfg(rate=1.0))
    out = ask(app)
    assert out["answer"].startswith("가상 답")
    assert rows("SELECT judge_state, score FROM answer_log") == [{"judge_state": "error", "score": None}]
    err = capsys.readouterr().err
    assert "[judge] 심판 실패 RuntimeError" in err and NAME not in err
    # 답 기록 자체가 실패해도 답은 돌아간다
    monkeypatch.setattr(judge.opseval, "add_answer", lambda *a: (_ for _ in ()).throw(RuntimeError("db")))
    out = ask(app)
    assert out["answer"].startswith("가상 답") and "answer_id" not in out  # 기록 없는 답 id는 주지 않는다 (표·클릭이 404가 되므로)


def put_scores(week_monday, scores):
    ts = dt.datetime.combine(week_monday, dt.time(10), store.KST)
    with store.pool.connection() as c:
        for i, s in enumerate(scores):
            c.execute("INSERT INTO answer_log (id, ts, user_id, sampled, judge_state, score) VALUES (%s,%s,1,true,'done',%s)",
                      (f"w{week_monday:%Y%m%d}{i:012d}", ts, s))


def test_weekly_alert_in_report_and_audit_once(app, monkeypatch, capsys):
    """주간 평균을 기준(0.8) 아래로 넣으면 리포트에 경고 + 감사 한 행 + 앱 로그 경고. 다시 열어도 같은 주는 한 번만.
    20건 미만 주는 판정하지 않는다"""
    today = dt.datetime.now(store.KST).date()
    this = today - dt.timedelta(days=today.weekday())
    last = this - dt.timedelta(days=7)
    put_scores(this - dt.timedelta(days=21), [0.1] * 19)  # 19건 — 판정 안 함
    put_scores(this - dt.timedelta(days=14), [0.9] * 20)  # 평균 0.9
    put_scores(last, [0.7] * 25)  # 평균 0.7 — 기준선 아래 + 20%p 하락 (끝난 주)
    put_scores(this, [0.5] * 30)  # 이번 주(진행 중) — 화면 판정만, 경보 행·감사는 주가 끝난 뒤
    for _ in range(2):
        j = app.c.get("/report", headers=VIEWER).json()["judge"]
    weeks = {w["week"]: w for w in j["weeks"]}
    assert weeks[str(last)]["status"] == "alert" and weeks[str(last)]["reasons"] == ["below_baseline", "drop"]
    assert weeks[str(this - dt.timedelta(days=21))]["status"] == "few"
    assert weeks[str(this - dt.timedelta(days=14))]["status"] == "ok"
    assert weeks[str(this)]["status"] == "alert" and weeks[str(this)]["partial"] is True
    assert [a["week"] for a in j["alerts"]] == [str(last)] and j["alerts"][0]["reason"] == "below_baseline,drop"
    assert (j["baseline"], j["drop"], j["min_samples"]) == (0.8, 0.1, 20)
    # API에 심판 설정이 없어도(워커에서만 돈다) 기록에 표본이 있으면 켜짐, 비율은 실제 뽑힌 몫
    assert judge.CONFIG.on is False and j["on"] is True and j["rate"] == 1.0
    auth.audit_flush()
    al = rows("SELECT result, info FROM audit WHERE action = 'judge_alert'")
    assert len(al) == 1 and al[0]["result"] == "alert" and al[0]["info"]["n"] == 25
    assert capsys.readouterr().err.count("[judge] 경고") == 1


# ---------- 조건 6 ----------

def test_feedback_confirm_then_export(app, monkeypatch, tmp_path):
    """후보(고친 검색 칸·👎 질문) → 관리자 확인·거절 → 내보내기는 확인한 것만, #20 질의 세트 형식(eval/search_score.py가 읽음)"""
    vol = "1234567-1995-0001"
    store.save_documents([doc(vol, "d1", 1995), doc(vol, "d2", 1995)])
    store.add_edits(vol, [("d1", "docno", "가상 1-1", "가상 100-1", True), ("d2", "title", "옛 제목", f"{NAME} 민원 회신", False),
                          ("d2", "date", "1995-01-01", "1995-01-02", False)], 1, "review")  # date는 검색 칸이 아님
    store.save_documents([doc(vol, "d9", 1995)])
    opseval.add_answer("q" * 20, 1, False)
    sid = opseval.add_signal(1, "vote", answer_id="q" * 20, vote=-1, reason=f"{NAME} 이유", q=f"{NAME} 도로 허가")
    c = app.c
    assert c.get("/feedback/candidates", headers=VIEWER).status_code == 403
    cands = c.get("/feedback/candidates", headers=ADMIN).json()["candidates"]
    assert sorted((x["src"], x["ref"]) for x in cands) == [("down", str(sid)), ("edit", f"{vol}/d1/docno"), ("edit", f"{vol}/d2/title")]
    assert all(x["state"] == "pending" for x in cands)
    # 확인: 문서번호 그대로 / 제목은 이름을 지우고 고쳐 씀 / 👎 질문은 이름을 지우고 정답 문서 지정 → 다시 거절로 바꿈 → 다시 확인
    d = lambda **b: c.post("/feedback/decide", json=b, headers=ADMIN)  # noqa: E731
    assert d(src="edit", ref=f"{vol}/d1/docno", action="confirm").json() == {"state": "confirmed", "q": "가상 100-1", "relevant": ["d1"]}
    assert d(src="edit", ref=f"{vol}/d2/title", action="reject").json()["state"] == "rejected"
    assert d(src="down", ref=str(sid), action="confirm", q="도로 허가", relevant=["없는문서"]).status_code == 400
    assert d(src="down", ref=str(sid), action="confirm", q="도로 허가", relevant=["d9"]).status_code == 200
    assert d(src="edit", ref=f"{vol}/d2/date", action="confirm").status_code == 404  # 검색 칸 아님
    assert d(src="edit", ref="../x/title", action="confirm").status_code == 400
    assert d(src="down", ref="999999", action="confirm").status_code == 404
    assert c.post("/feedback/decide", json={"src": "down", "ref": str(sid), "action": "reject"}, headers=VIEWER).status_code == 403
    r = c.get("/feedback/export.jsonl", headers=ADMIN)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert c.get("/feedback/export.jsonl", headers=VIEWER).status_code == 403
    p = tmp_path / "ops.jsonl"
    p.write_text(r.text, encoding="utf-8")
    queries = [json.loads(line) for line in open(p, encoding="utf-8") if line.strip()]  # search_score.run과 같은 읽기
    assert [(x["type"], x["q"], x["relevant"]) for x in queries] == [("정확 조회", "가상 100-1", ["d1"]), ("주제", "도로 허가", ["d9"])]
    allowed = {"id", "type", "q", "year", "relevant", "answer", "must_cite", "rule", "checked"}  # tests/test_search_score.py와 같은 칸
    for x in queries:
        assert set(x) <= allowed and {"id", "type", "q", "relevant", "answer", "must_cite", "checked"} <= set(x)
        assert x["checked"] is True and set(x["must_cite"]) <= set(x["relevant"])
    s = search_score.score({x["id"]: {"vector": x["relevant"], "keyword": [], "rrf": x["relevant"]} for x in queries}, queries)
    assert s["rrf"]["전체"]["n"] == 2 and s["rrf"]["전체"]["recall@5"] == 1.0
    assert NAME not in r.text and "이유" not in r.text  # 이유 글·고친 질문의 원래 글은 없음
    auth.audit_flush()
    seen = rows("SELECT result, info FROM audit WHERE action = 'feedback_candidates' ORDER BY id")
    assert [(e["result"], (e["info"] or {}).get("rows")) for e in seen] == [("rejected_403", None), ("ok", 3)]  # 민감 글 열람도 감사
    ex = rows("SELECT result, info FROM audit WHERE action = 'feedback_export' ORDER BY id")
    assert [(e["result"], (e["info"] or {}).get("rows")) for e in ex] == [("ok", 2), ("rejected_403", None)]


# ---------- 조건 7: 새 경로의 가상 실명 ----------

def test_fictional_name_not_in_new_paths(app, monkeypatch, capsys):
    """가상 실명이 질문·문서 글·답·👎 이유·심판 응답(이유 글)에 있다 → 서버 로그·감사·사용량·추적 payload·Phoenix 점수 payload·
    answer_log·내보내기에 0건. 심판은 실제 OpenAI SDK + 가짜 HTTP(네트워크 없음)로 불러 OpenInference 계측까지 지난다"""
    import httpx
    from openai import OpenAI
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from test_llm_boundary import span_payload

    def handler(req):
        a = json.loads(req.content)
        prompt = a["messages"][0]["content"]
        assert NAME in prompt  # 실명이 심판 입력까지 갔다 (고객 환경 안 심판 서버 — 시험이 헛돌지 않게)
        if '"refused"' in prompt:
            body = {"reason": f"{NAME} 답함", "refused": 0}
        elif '"verdict"' in prompt:
            body = {"statements": [{"statement": f"{NAME} 진술", "reason": f"{NAME} 문맥에 있음", "verdict": 1}]}
        else:
            body = {"statements": [f"{NAME} 진술"]}
        return httpx.Response(200, json={"id": "x", "object": "chat.completion", "created": 1, "model": a["model"],
                                         "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
                                         "choices": [{"index": 0, "finish_reason": "stop", "logprobs": None,
                                                      "message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}}]})
    cfg = on_cfg(rate=1.0)
    j = judge.Judge(cfg)
    j._client = OpenAI(api_key="unused", base_url=cfg.base_url, max_retries=0,
                       http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setitem(judge._impl, "judge", j)
    monkeypatch.setattr(judge, "CONFIG", cfg)
    posted = []
    monkeypatch.setattr(tracing, "_post_annotation", lambda url, body, timeout: posted.append((url, body)))
    exp = InMemorySpanExporter()
    assert tracing.setup("docflow-test", env={}, exporter=exp, cost=judge.llm.cost_parts, batch=False)
    monkeypatch.setitem(tracing._state, "endpoint", "http://phoenix.phoenix.svc.cluster.local:6006/v1/traces")
    try:
        fake_answer(monkeypatch, app.main, [HIT], text=f"{NAME}에게 보낸 문서다 [{HIT['vol']}/d1]")
        monkeypatch.setattr(app.main.store, "load_ocr", lambda vol, d: {"lines": [f"수신 {NAME} 귀하"]})
        out = ask(app, q=f"{NAME}에게 보낸 문서는?")
        assert NAME in out["answer"]
        c = app.c
        assert c.post("/signals", json={"kind": "vote", "answer_id": out["answer_id"], "vote": -1, "reason": f"{NAME} 아님",
                                        "q": f"{NAME}에게 보낸 문서는?"}, headers=ADMIN).status_code == 200
        monkeypatch.setattr(app.main, "hybrid", lambda *a, **k: [])
        c.post("/search", json={"q": f"{NAME} 검색"}, headers=ADMIN)
        sid = rows("SELECT id FROM ops_signal WHERE kind = 'vote'")[0]["id"]
        store.save_documents([doc(HIT["vol"], "d1", 1995)])
        assert c.post("/feedback/decide", json={"src": "down", "ref": str(sid), "action": "confirm", "q": "보낸 문서",
                                                "relevant": ["d1"]}, headers=ADMIN).status_code == 200
        export = c.get("/feedback/export.jsonl", headers=ADMIN).text
        report = c.get("/report", headers=ADMIN).text
    finally:
        spans = exp.get_finished_spans()
        tracing.shutdown()
    assert rows("SELECT judge_state, score FROM answer_log") == [{"judge_state": "done", "score": 1.0}]
    assert len(posted) == 1 and posted[0][0] == "http://phoenix.phoenix.svc.cluster.local:6006/v1/span_annotations"
    ann = posted[0][1]["data"][0]
    assert ann["name"] == "faithfulness" and ann["result"] == {"score": 1.0, "label": "pass"} and len(ann["span_id"]) == 16
    ask_span = [s for s in spans if s.name == "ask"][0]
    assert ann["span_id"] == format(ask_span.context.span_id, "016x")  # 그 답의 ask span에 붙는다
    judge_llm = [s for s in spans if s.attributes.get("openinference.span.kind") == "LLM"]
    assert len(judge_llm) == 3 and all(json.loads(s.attributes["metadata"])["kind"] == "judge" for s in judge_llm)
    auth.audit_flush()
    logs = capsys.readouterr()
    stored = json.dumps([rows("SELECT * FROM audit"), rows("SELECT * FROM usage"), rows("SELECT * FROM answer_log"),
                         rows("SELECT * FROM events")], ensure_ascii=False, default=str)
    for where, text in (("서버 로그", logs.out + logs.err), ("감사·사용량·답 기록", stored), ("추적", span_payload(spans)),
                        ("Phoenix 점수", json.dumps(posted, ensure_ascii=False)), ("내보내기", export), ("리포트", report)):
        assert text.count(NAME) == 0, where
    assert rows("SELECT count(*) AS n FROM ops_signal WHERE reason LIKE %s", (f"%{NAME}%",))[0]["n"] == 1  # 저장소에는 남는다

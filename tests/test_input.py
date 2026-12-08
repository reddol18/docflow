"""입력 검증 (https://github.com/reddol18/docflow/issues/49): 철 이름 경로 이탈, 칸·검색어 상한, 업로드 형식, API 목록."""
import re
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import auth, store

ADMIN = {"authorization": "Bearer a", "x-docflow-csrf": "1"}
INTR_ID = "0" * 32  # 지어낸 interrupt id (xxh3 128 hex 형식)


@pytest.fixture
def main(monkeypatch, tmp_path):
    from app import main
    monkeypatch.setattr(auth, "MODES", frozenset({"local"}))
    monkeypatch.setattr(auth, "session_user", lambda t: auth.User(1, "a", "a", "admin") if t == "a" else None)
    monkeypatch.setattr(store, "DATA", tmp_path)
    return main


def _routes(main):
    return [r for r in main.app.routes if isinstance(r, APIRoute) and not r.path.startswith("/auth")]


@pytest.mark.parametrize("bad", ["%2E", "%2E%2E", "%2E%2E%2E", "v1%0A"])  # 끝 줄바꿈: '$'는 그 앞에서도 맞는다
def test_dot_volume_rejected_on_every_route(main, bad):
    """점만으로 된 철 이름으로 철 경로를 모두 부르면 400 — 본문이 필요한 경로(업로드 등)도 본문 검증보다 먼저."""
    c = TestClient(main.app)
    vol_routes = [r for r in _routes(main) if "{vol}" in r.path]
    assert len(vol_routes) >= 12
    for r in vol_routes:
        url = r.path.replace("{vol}", bad).replace("{doc_id}", "d").replace("{name}", "d_docno.png").replace("{page}", "p")
        for m in r.methods:
            res = c.request(m, url, headers=ADMIN)
            assert res.status_code == 400, f"{m} {url} → {res.status_code}"


def test_under_keeps_paths_inside(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    assert store.under("pages", "v1", "p.jpg") == tmp_path / "pages" / "v1" / "p.jpg"
    assert store.pages_dir("5350109-1999-0002") == tmp_path / "pages" / "5350109-1999-0002"
    for parts in [("..",), (".",), ("v", "..", "w"), ("a/../../x",), ("../ocr",), ("v", "../../etc")]:
        with pytest.raises(store.PathEscape):
            store.under("pages", *parts)


def test_volume_names_skips_bad_dirs(main, tmp_path):
    for n in ("v1", "a b", "5350109-1999-0002"):
        (tmp_path / "pages" / n).mkdir(parents=True)
    assert main.volume_names() == ["5350109-1999-0002", "v1"]  # 규칙에 안 맞는 폴더 하나가 목록 전체를 막지 않는다


def _review_ready(main, monkeypatch):
    doc = {"doc_id": "d1", "pages": ["p1"], "flags": {"title": ["확신도"]},
           "fields": {"docno": "가-1", "date": "", "recipient": "긴" * 600, "title": "옛 제목"}, "hw": {}}
    snap = SimpleNamespace(interrupts=[SimpleNamespace(value={"flagged": [doc]}, id=INTR_ID)])
    monkeypatch.setattr(main, "G", SimpleNamespace(get_state=lambda cfg: snap))
    got, ids = [], []
    monkeypatch.setattr(main, "resume_review",
                        lambda vol, flagged, fixes, user, interrupt_id: (got.append(fixes), ids.append(interrupt_id)))
    return got, ids


def test_review_form_value_limit(main, monkeypatch):
    got, _ = _review_ready(main, monkeypatch)
    c = TestClient(main.app)
    res = c.post("/review/v1", data={"d1__title": "가" * 501}, headers=ADMIN, follow_redirects=False)
    assert res.status_code == 422 and not got
    # 고치지 않은 칸은 기존 값이 500자를 넘어도(OCR·GPT가 낸 값) 막지 않는다 — 바뀐 값만 본다
    res = c.post("/review/v1", data={"d1__title": "가" * 500, "d1__recipient": "긴" * 600}, headers=ADMIN,
                 follow_redirects=False)
    assert res.status_code == 303 and got == [{"d1": {"title": "가" * 500}}]


def test_review_empty_submit_both_routes(main, monkeypatch):
    """고친 칸 없는 제출(폼 '그대로 승인'·JSON {})도 두 경로 모두 대기 중인 interrupt id와 함께 resume_review로 간다.
    빈 fixes로 흐름이 끝까지 가는지는 test_llm_provider.test_empty_review_submit_reaches_index
    (https://github.com/reddol18/docflow/issues/120)"""
    got, ids = _review_ready(main, monkeypatch)
    c = TestClient(main.app)
    res = c.post("/review/v1", data={"d1__title": "옛 제목"}, headers=ADMIN, follow_redirects=False)
    assert res.status_code == 303
    assert c.post("/review/v1/json", json={}, headers=ADMIN).status_code == 200
    assert got == [{}, {}] and ids == [INTR_ID, INTR_ID]


def test_search_ask_limits(main, monkeypatch, ask_inline):
    # /search는 empty_on_miss=True를 넘긴다 (문서번호 없음 → 빈 목록, https://github.com/reddol18/docflow/issues/61)
    monkeypatch.setattr(main, "hybrid", lambda q, yf, yt, k, user=None, **kw: [])
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: ("답", []))
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)  # 호출 제한은 test_budget_pg에서
    c = TestClient(main.app)
    ok = "가" * main.Q_MAX
    # 질의는 POST JSON 본문으로 (https://github.com/reddol18/docflow/issues/131)
    assert c.post("/search", json={"q": ok}, headers=ADMIN).status_code == 200
    assert c.post("/search", json={"q": ok + "가"}, headers=ADMIN).status_code == 422
    assert c.post("/search", json={"q": ""}, headers=ADMIN).status_code == 422
    assert c.post("/search", json={}, headers=ADMIN).status_code == 422
    for k, want in [(0, 422), (1, 200), (50, 200), (51, 422)]:
        assert c.post("/search", json={"q": "농지", "k": k}, headers=ADMIN).status_code == want, k
    assert c.post("/search", json={"q": "농지", "year_from": "1999", "year_to": 2000}, headers=ADMIN).status_code == 200
    assert c.post("/search", json={"q": "농지", "year_from": "가상"}, headers=ADMIN).status_code == 422
    assert c.post("/ask", json={"q": ok}, headers=ADMIN).status_code == 200
    assert c.post("/ask", json={"q": ok + "가"}, headers=ADMIN).status_code == 422


def test_search_ask_post_same_as_get(main, monkeypatch, ask_inline, capsys):
    """POST 본문과 옛 GET ?q=가 같은 인자로 같은 결과를 낸다. 옛 GET은 경고 로그를 남기되 질의 글은 싣지 않는다
    (https://github.com/reddol18/docflow/issues/131 조건 1·2)"""
    seen = []

    def fake_hybrid(q, yf, yt, k, user=None, **kw):
        seen.append((q, yf, yt, k, kw.get("empty_on_miss", False)))
        return [{"vol": "v1", "doc_id": "d1", "fields": {}}]
    monkeypatch.setattr(main, "hybrid", fake_hybrid)
    monkeypatch.setattr(main.store, "load_ocr", lambda vol, doc_id: {"lines": ["가상 본문"]})
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: (f"답:{q}", []))
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)
    c = TestClient(main.app)
    secret = "남궁가온 가상 질의"  # 지어낸 이름
    post = c.post("/search", json={"q": secret, "year_from": 1999, "year_to": 2000, "k": 3}, headers=ADMIN)
    capsys.readouterr()
    get = c.get("/search", params={"q": secret, "year_from": 1999, "year_to": 2000, "k": 3}, headers=ADMIN)
    assert post.status_code == get.status_code == 200 and post.json() == get.json()
    assert seen[0] == seen[1] == (secret, 1999, 2000, 3, True)
    err = capsys.readouterr().err
    assert "[deprecated] GET /search" in err and "남궁가온" not in err and "q=" + secret not in err
    a_post = c.post("/ask", json={"q": secret}, headers=ADMIN)
    capsys.readouterr()
    a_get = c.get("/ask", params={"q": secret}, headers=ADMIN)
    assert a_post.status_code == a_get.status_code == 200
    drop = lambda r: {k: v for k, v in r.items() if k != "answer_id"}  # noqa: E731 — 답 id는 답마다 다르다
    assert drop(a_post.json()) == drop(a_get.json()) and a_post.json()["answer"] == f"답:{secret}"
    err = capsys.readouterr().err
    assert "[deprecated] GET /ask" in err and "남궁가온" not in err
    # POST는 경고를 남기지 않는다
    c.post("/search", json={"q": secret}, headers=ADMIN)
    assert "[deprecated]" not in capsys.readouterr().err


def test_search_ask_post_needs_csrf_with_cookie(main, monkeypatch, ask_inline):
    """쿠키 세션의 POST /search·/ask는 X-Docflow-CSRF(또는 같은 사이트 Sec-Fetch-Site)가 있어야 한다 — 다른 사이트 폼이
    사용자 쿠키로 질의를 보내 호출 제한·예산을 깎지 못하게 (https://github.com/reddol18/docflow/issues/131 조건 3)"""
    monkeypatch.setattr(main, "hybrid", lambda q, yf, yt, k, user=None, **kw: [])
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: ("답", []))
    taken = []
    monkeypatch.setattr(main.store, "take_quota", lambda key, route, wins: taken.append(route))
    c = TestClient(main.app)
    jar = {"cookie": f"{auth.COOKIE}=a; {auth.HTTP_COOKIE}=a"}  # 세션 쿠키 (https·http 이름 둘 다 — 어느 쪽을 읽든)
    for path in ("/search", "/ask"):
        assert c.post(path, json={"q": "가상"}, headers=jar).status_code == 403
        assert c.post(path, json={"q": "가상"}, headers={**jar, "sec-fetch-site": "cross-site"}).status_code == 403
    assert taken == []  # CSRF 거절은 호출 제한을 세지 않는다 (처리 함수 앞에서 막힘)
    for path in ("/search", "/ask"):
        assert c.post(path, json={"q": "가상"}, headers={**jar, "x-docflow-csrf": "1"}).status_code == 200
        assert c.post(path, json={"q": "가상"}, headers={**jar, "sec-fetch-site": "same-origin"}).status_code == 200
    assert taken == ["search", "search", "ask", "ask"]


def test_legacy_get_needs_csrf_with_cookie(main, monkeypatch, ask_inline, capsys):
    """옛 GET /search?q=·/ask?q=도 쿠키 세션이면 CSRF 머리를 본다 — GET은 auth.SAFE_METHODS라 resolve가 보지 않고, Lax 쿠키는
    다른 사이트의 최상위 이동(링크·location)에도 실려 호출 제한·예산을 쓰고 답 기록에 질문을 심을 수 있다.
    거절은 호출 제한을 세기 전. Bearer 토큰은 그대로 (https://github.com/reddol18/docflow/issues/131 리뷰)"""
    monkeypatch.setattr(main, "hybrid", lambda q, yf, yt, k, user=None, **kw: [])
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: ("답", []))
    taken = []
    monkeypatch.setattr(main.store, "take_quota", lambda key, route, wins: taken.append(route))
    c = TestClient(main.app)
    jar = {"cookie": f"{auth.COOKIE}=a; {auth.HTTP_COOKIE}=a"}
    for path in ("/search", "/ask"):
        assert c.get(path, params={"q": "가상"}, headers=jar).status_code == 403
        assert c.get(path, params={"q": "가상"}, headers={**jar, "sec-fetch-site": "cross-site"}).status_code == 403
    assert taken == []
    for path in ("/search", "/ask"):
        assert c.get(path, params={"q": "가상"}, headers={**jar, "x-docflow-csrf": "1"}).status_code == 200
        assert c.get(path, params={"q": "가상"}, headers={**jar, "sec-fetch-site": "same-origin"}).status_code == 200
        assert c.get(path, params={"q": "가상"}, headers={"authorization": "Bearer a"}).status_code == 200  # Bearer는 머리 없이
    assert taken == ["search"] * 3 + ["ask"] * 3
    err = capsys.readouterr().err
    assert "[deprecated] GET /search?q= 사용" in err and "user 1" in err and "가상" not in err and "name:" not in err


def _capture_audit(main, monkeypatch):
    rows = []
    monkeypatch.setattr(main.store, "audit", lambda user, action, vol=None, doc_id=None, result="ok", ts=None, **info:
                        rows.append((action, result, info)))
    return rows


def test_search_ask_audit_rows_have_no_query(main, monkeypatch, ask_inline):
    """POST /search·/ask 감사 행: 질의 글자 수·k·결과 수·대기 여부만, 질의 글은 어디에도 없다 — 성공·429·예산 503·검증 422"""
    secret = "남궁가온 가상 질의"  # 지어낸 이름
    rows = _capture_audit(main, monkeypatch)
    monkeypatch.setattr(main, "hybrid", lambda q, yf, yt, k, user=None, **kw: [{"vol": "v1", "doc_id": "d1", "fields": {}}])
    monkeypatch.setattr(main.store, "load_ocr", lambda vol, doc_id: {"lines": ["가상 본문"]})
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: ("답", []))
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)
    monkeypatch.setattr(main.store, "refund_quota", lambda *a: None)
    c = TestClient(main.app)
    assert c.post("/search", json={"q": secret, "k": 3}, headers=ADMIN).status_code == 200
    assert c.post("/ask", json={"q": secret}, headers=ADMIN).status_code == 200
    assert rows[0] == ("search", "ok", {"q_len": len(secret), "k": 3, "hits": 1})
    assert rows[1] == ("ask", "ok", {"q_len": len(secret), "queued": False})
    rows.clear()
    monkeypatch.setattr(main.store, "take_quota", lambda *a: "min")  # 호출 제한 429
    assert c.post("/search", json={"q": secret}, headers=ADMIN).status_code == 429
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)

    def over(*a, **k):
        raise main.llm.BudgetExceeded("query 예산 한도 (가상)")
    monkeypatch.setattr(main, "hybrid", over)
    assert c.post("/ask", json={"q": secret}, headers=ADMIN).status_code == 503
    assert c.post("/search", json={"q": secret + "가" * main.Q_MAX}, headers=ADMIN).status_code == 422
    assert [(a, r) for a, r, _ in rows] == [("search", "rejected_429"), ("ask", "error"), ("search", "rejected_422")]
    assert rows[0][2] == {"q_len": len(secret), "k": 10} and rows[1][2] == {"q_len": len(secret), "code": "budget"}
    assert "남궁가온" not in repr(rows)


def test_search_ask_rate_and_budget_responses(main, monkeypatch, ask_inline):
    """두 경로 모두 호출 제한을 거치고(넘으면 429 + Retry-After), 검색·질문 예산이 차면 503 + 공개 문구
    (https://github.com/reddol18/docflow/issues/7). 실제 셈은 test_budget_pg. POST 본문 경로로
    (https://github.com/reddol18/docflow/issues/131 조건 3) — 옛 GET도 같은 셈을 거친다"""
    seen = []
    monkeypatch.setattr(main.store, "take_quota", lambda key, route, wins: seen.append((route, [w[0] for w in wins])) or "min")
    c = TestClient(main.app)
    # 질의 검증(422)에 걸린 요청은 세지 않는다 — 경로 함수 안에서 센다
    assert c.post("/search", json={"q": ""}, headers=ADMIN).status_code == 422
    assert c.post("/ask", json={"q": "가" * (main.Q_MAX + 1)}, headers=ADMIN).status_code == 422
    assert seen == []
    for path in ("/search", "/ask"):
        r = c.post(path, json={"q": "가상"}, headers=ADMIN)
        assert r.status_code == 429 and 1 <= int(r.headers["retry-after"]) <= 60  # 지금 분이 끝날 때까지
    assert seen == [("search", ["min", "day"]), ("ask", ["min", "day"])]
    for path in ("/search", "/ask"):  # 옛 GET도 같은 호출 제한
        assert c.get(path, params={"q": "가상"}, headers=ADMIN).status_code == 429
    assert seen[2:] == [("search", ["min", "day"]), ("ask", ["min", "day"])]
    refunds = []
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)
    monkeypatch.setattr(main.store, "refund_quota", lambda key, route, wins: refunds.append(route))

    def over(*a, **k):
        raise main.llm.BudgetExceeded("query 예산 한도 (가상)")
    monkeypatch.setattr(main, "hybrid", over)
    for path in ("/search", "/ask"):
        r = c.post(path, json={"q": "가상"}, headers=ADMIN)
        assert r.status_code == 503 and r.json()["code"] == "budget" and "가상" not in r.text and int(r.headers["retry-after"]) > 0
    assert refunds == ["search", "ask"]  # 예산 503은 그 사용자의 호출 1회를 되돌린다
    r = c.get("/ask", params={"q": "가상"}, headers=ADMIN)
    assert r.status_code == 503 and refunds == ["search", "ask", "ask"]


def test_minute_retry_after_is_rest_of_window(main, monkeypatch):
    """분당 429의 Retry-After = 지금 분이 끝날 때까지 남은 초"""
    import datetime as dt
    monkeypatch.setattr(main, "_now", lambda: dt.datetime(2001, 3, 1, 10, 0, 45, tzinfo=main.store.KST))
    monkeypatch.setattr(main.store, "take_quota", lambda *a: "min")
    r = TestClient(main.app).post("/search", json={"q": "가상"}, headers=ADMIN)
    assert r.status_code == 429 and r.headers["retry-after"] == "15"

def test_upload_requires_jpeg(main, tmp_path, monkeypatch):
    # 내용까지 검사하므로 진짜 JPEG, 쓰는 업로드는 철 단계를 본다 (https://github.com/reddol18/docflow/issues/26)
    snap = SimpleNamespace(values={}, next=(), interrupts=[])
    monkeypatch.setattr(main, "G", SimpleNamespace(get_state=lambda cfg: snap))
    c = TestClient(main.app)
    jpg = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))[1].tobytes()
    jpg2 = cv2.imencode(".jpg", np.full((8, 8, 3), 200, np.uint8))[1].tobytes()
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    files = [("files", ("a.jpg", jpg, "image/jpeg")), ("files", ("b.jpg", png, "image/jpeg"))]
    res = c.post("/volumes/v1/pages", files=files, headers=ADMIN)
    assert res.status_code == 400 and "b.jpg" in res.text
    assert not any((tmp_path / "pages" / "v1").iterdir())  # 하나라도 틀리면 아무것도 저장하지 않는다 (임시 파일도)
    res = c.post("/volumes/v1/pages", files=[("files", ("t.jpg", b"text", "image/jpeg"))], headers=ADMIN)
    assert res.status_code == 400
    res = c.post("/volumes/v1/pages", files=[("files", ("a.jpg", jpg, "image/jpeg"))], headers=ADMIN)
    assert res.status_code == 200 and (tmp_path / "pages" / "v1" / "a.jpg").read_bytes() == jpg
    # 틀린 파일이 섞인 다시 올리기는 같은 이름의 기존 쪽을 건드리지 않고, 임시 파일도 남기지 않는다
    res = c.post("/volumes/v1/pages", params={"replace": "true"},
                 files=[("files", ("a.jpg", jpg2, "image/jpeg")), ("files", ("b.jpg", png, "image/jpeg"))], headers=ADMIN)
    assert res.status_code == 400 and (tmp_path / "pages" / "v1" / "a.jpg").read_bytes() == jpg
    assert sorted(p.name for p in (tmp_path / "pages" / "v1").iterdir()) == ["a.jpg"]


def test_header_api_list_matches_routes(main):
    """`app/main.py` 머리말 목록과 실제 라우트의 (메서드, 경로) 집합이 같다 — 경로를 더하거나 빼면 목록도 고친다."""
    listed = set()
    for line in main.__doc__.splitlines():
        m = re.match(r"^\s+(GET|POST|PATCH|PUT|DELETE)\s+(/\S+)", line)
        if m:
            listed.add((m.group(1), m.group(2)))
    actual = {(meth, r.path) for r in _routes(main) for meth in r.methods}
    assert listed - actual == set(), f"목록에만 있음: {listed - actual}"
    assert actual - listed == set(), f"목록에 없음: {actual - listed}"

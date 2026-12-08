"""서버 캐시 (https://github.com/reddol18/docflow/issues/15, 2026-12-08 사용자 결정 B — 응답은 계속 no-store):
/head 미리보기 디스크 저장, 검색어 임베딩 LRU 캐시, 폴링 응답 ETag/304(인증·권한 확인 뒤)."""
import dataclasses
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import auth, llm, store

A = {"authorization": "Bearer a", "x-docflow-csrf": "1"}
B = {"authorization": "Bearer b", "x-docflow-csrf": "1"}
SECRET = "남궁가온 가상 검색어"  # 지어낸 이름


@pytest.fixture
def main(monkeypatch, tmp_path):
    from app import main
    users = {"a": auth.User(1, "a", "a", "viewer"), "b": auth.User(2, "b", "b", "viewer")}
    monkeypatch.setattr(auth, "MODES", frozenset({"local"}))
    monkeypatch.setattr(auth, "session_user", lambda t: users.get(t))
    monkeypatch.setattr(store, "DATA", tmp_path)
    return main


def _page(tmp_path, vol, page, h=400, w=300, val=128):
    p = tmp_path / "pages" / vol / f"{page}.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(cv2.imencode(".jpg", np.full((h, w, 3), val, np.uint8))[1].tobytes())
    return p


def _count_reads(main, monkeypatch):
    calls = []
    real = main.ocr.read_image

    def read(path):
        calls.append(path)
        return real(path)
    monkeypatch.setattr(main.ocr, "read_image", read)
    return calls


# ---------- /head 미리보기 저장 ----------

def test_head_made_once_then_served_from_disk(main, monkeypatch, tmp_path):
    _page(tmp_path, "v1", "p1")
    reads = _count_reads(main, monkeypatch)
    c = TestClient(main.app)
    r1 = c.get("/head/v1/p1", headers=A)
    r2 = c.get("/head/v1/p1", headers=A)
    assert r1.status_code == r2.status_code == 200 and r1.content == r2.content
    assert len(reads) == 1  # 두 번째는 원본 JPEG를 읽지 않는다
    saved = list((tmp_path / "head" / "v1" / "p1").iterdir())
    assert len(saved) == 1 and saved[0].read_bytes() == r1.content
    img = cv2.imdecode(np.frombuffer(r2.content, np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[1] == 900 and img.shape[0] == int(int(400 * 0.45) * 900 / 300)  # 자르고 줄인 결과 그대로
    assert r2.headers["cache-control"] == "no-store"  # 브라우저 캐시 정책은 그대로 (ASVS V8.2.1, 결정 B)


def test_head_reupload_makes_new_preview(main, monkeypatch, tmp_path):
    p = _page(tmp_path, "v1", "p1", val=100)
    reads = _count_reads(main, monkeypatch)
    c = TestClient(main.app)
    first = c.get("/head/v1/p1", headers=A).content
    _page(tmp_path, "v1", "p1", h=600, val=200)  # 같은 쪽을 다시 올림 (크기·mtime이 바뀐다)
    second = c.get("/head/v1/p1", headers=A).content
    assert len(reads) == 2 and first != second
    st = p.stat()
    saved = list((tmp_path / "head" / "v1" / "p1").iterdir())
    assert [s.name for s in saved] == [f"{st.st_mtime_ns}-{st.st_size}.jpg"]  # 옛 미리보기는 지웠다
    assert c.get("/head/v1/p1", headers=A).content == second and len(reads) == 2


def test_head_missing_page_and_auth_before_cache(main, monkeypatch, tmp_path):
    _page(tmp_path, "v1", "p1")
    reads = _count_reads(main, monkeypatch)
    c = TestClient(main.app, raise_server_exceptions=False)
    # 없는 쪽: 지금처럼 원본 읽기에서 실패(200 아님)하고 아무것도 저장하지 않는다
    assert c.get("/head/v1/없는쪽", headers=A).status_code != 200
    assert not (tmp_path / "head" / "v1" / "없는쪽").exists()
    assert c.get("/head/v1/p1", headers=A).status_code == 200
    # 로그인 없이: 저장된 미리보기가 있어도 401 (본문 없음)
    r = c.get("/head/v1/p1")
    assert r.status_code == 401 and b"\xff\xd8" not in r.content
    # 원본을 지운 쪽은 미리보기가 남아 있어도 내보내지 않는다
    (tmp_path / "pages" / "v1" / "p1.jpg").unlink()
    r = c.get("/head/v1/p1", headers=A)
    assert r.status_code != 200 and b"\xff\xd8" not in r.content
    assert len(reads) == 3


def test_head_save_failure_still_answers(main, monkeypatch, tmp_path):
    _page(tmp_path, "v1", "p1")
    (tmp_path / "head").write_text("파일이라 폴더를 못 만든다")
    r = TestClient(main.app).get("/head/v1/p1", headers=A)
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"


def test_head_replace_failure_removes_tmp(main, monkeypatch, tmp_path):
    """이름 바꾸기 실패(Windows 잠금·디스크 가득)에도 .tmp가 남지 않는다"""
    _page(tmp_path, "v1", "p1")

    def fail(a, b):
        raise PermissionError("잠김 (가상)")
    monkeypatch.setattr(main.os, "replace", fail)
    assert TestClient(main.app).get("/head/v1/p1", headers=A).status_code == 200
    assert list((tmp_path / "head" / "v1" / "p1").iterdir()) == []


def _read_then(main, monkeypatch, action):
    """원본을 읽은 직후(저장 전)에 action을 끼워 넣는다 — 경쟁을 결정적으로 재현"""
    real = main.ocr.read_image

    def read(path):
        img = real(path)
        action()
        return img
    monkeypatch.setattr(main.ocr, "read_image", read)


def test_head_racing_purge_leaves_nothing(main, monkeypatch, tmp_path):
    """/head가 원본을 읽은 뒤 철 지우기(store.purge_files — purge_volume의 파일 부분)가 끝나면, 그 /head는 미리보기를 놓지 않는다"""
    _page(tmp_path, "v1", "p1")
    _read_then(main, monkeypatch, lambda: store.purge_files("v1"))
    r = TestClient(main.app).get("/head/v1/p1", headers=A)
    assert r.status_code == 200  # 요청 시점에 권한이 있던 사용자에게는 이미 읽은 이미지를 준다
    assert not (tmp_path / "head" / "v1").exists() and not (tmp_path / "pages" / "v1").exists()


def test_head_racing_purge_flag_skips_save(main, monkeypatch, tmp_path):
    """철 지우기 표시(running 'purging')가 선 동안에는 원본이 아직 있어도 저장하지 않는다 — 지우기의 rmtree와 겹치지 않게"""
    _page(tmp_path, "v1", "p1")

    def flag():
        main.running["v1"] = main.Busy("purging")
    _read_then(main, monkeypatch, flag)
    try:
        assert TestClient(main.app).get("/head/v1/p1", headers=A).status_code == 200
    finally:
        main.running.pop("v1", None)
    assert not (tmp_path / "head" / "v1" / "p1").exists()


def test_head_racing_reupload_drops_stale(main, monkeypatch, tmp_path):
    """/head가 옛 원본을 읽은 뒤 같은 쪽이 바뀌면, 옛 이미지로 만든 미리보기를 남기지 않는다"""
    _page(tmp_path, "v1", "p1", val=100)
    _read_then(main, monkeypatch, lambda: _page(tmp_path, "v1", "p1", h=600, val=200))
    assert TestClient(main.app).get("/head/v1/p1", headers=A).status_code == 200
    d = tmp_path / "head" / "v1" / "p1"
    assert not d.exists() or list(d.iterdir()) == []


def test_purge_files_removes_head(main, tmp_path):
    _page(tmp_path, "v1", "p1")
    _page(tmp_path, "v2", "p1")
    c = TestClient(main.app)
    for v in ("v1", "v2"):
        assert c.get(f"/head/{v}/p1", headers=A).status_code == 200
    assert store.purge_files("v1") == 2  # 쪽 1 + 미리보기 1
    assert not (tmp_path / "head" / "v1").exists() and (tmp_path / "head" / "v2" / "p1").exists()


def test_place_changed_page_drops_head(main, tmp_path):
    """다시 올리기(_place의 바꿀 쪽)는 그 쪽의 미리보기도 지운다"""
    dest = _page(tmp_path, "v1", "p1")
    _page(tmp_path, "v1", "p2")
    c = TestClient(main.app)
    for p in ("p1", "p2"):
        assert c.get(f"/head/v1/{p}", headers=A).status_code == 200
    tmp = tmp_path / "pages" / "v1" / "new.tmp"
    tmp.write_bytes(cv2.imencode(".jpg", np.full((500, 300, 3), 50, np.uint8))[1].tobytes())
    main._place("v1", [], [(tmp, dest)])
    assert not (tmp_path / "head" / "v1" / "p1").exists() and (tmp_path / "head" / "v1" / "p2").exists()


# ---------- 검색어 임베딩 캐시 ----------

def _search_store(main, monkeypatch):
    calls = []

    def embed(vol, texts, scope="index", user_id=None):
        calls.append((scope, user_id))
        return [[0.0]] * len(texts)
    monkeypatch.setattr(main.llm, "embed", embed)
    monkeypatch.setattr(main.store, "vector_search", lambda vec, yf, yt, limit: [{"vol": "V", "doc_id": "a", "score": 0.9}])
    monkeypatch.setattr(main.store, "keyword_search", lambda words, yf, yt, limit: [{"vol": "V", "doc_id": "a"}])
    monkeypatch.setattr(main.store, "docno_search", lambda *a: [])
    monkeypatch.setattr(main.store, "get_documents", lambda keys: {k: {"vol": k[0], "fields": {}} for k in keys})
    monkeypatch.setattr(main.store, "load_ocr", lambda vol, doc_id: {"lines": ["가상 본문"]})
    monkeypatch.setattr(main.store, "take_quota", lambda *a: None)
    monkeypatch.setattr(main.store, "audit", lambda *a, **k: None)
    monkeypatch.setattr(main.opseval, "add_signal", lambda *a, **k: None)
    monkeypatch.setattr(main.llm, "answer", lambda q, hits, user_id=None: ("답", []))
    return calls


def test_same_query_embeds_once_search_and_ask(main, monkeypatch, ask_inline, capsys):
    calls = _search_store(main, monkeypatch)
    c = TestClient(main.app)
    r1 = c.post("/search", json={"q": SECRET}, headers=A)
    r2 = c.post("/search", json={"q": SECRET, "year_from": 1990}, headers=A)  # 연도만 바꿔 다시 찾기
    assert r1.status_code == r2.status_code == 200 and r1.json()[0]["doc_id"] == "a"
    assert calls == [("query", 1)]  # 임베딩(OpenAI) 1회
    assert c.post("/ask", json={"q": SECRET}, headers=A).status_code == 200  # 같은 프로세스면 /ask도 같은 캐시
    assert c.post("/ask", json={"q": SECRET}, headers=A).status_code == 200
    assert calls == [("query", 1)]
    out = capsys.readouterr()
    assert "남궁가온" not in out.out + out.err  # 캐시는 검색어를 찍지 않는다


def test_cached_query_works_after_budget_full(main, monkeypatch):
    """질의 예산이 찬 뒤에도 캐시에 있는 검색어의 /search는 성공(비용 0), 새 검색어는 503 (asvs LLM10)"""
    _search_store(main, monkeypatch)
    c = TestClient(main.app)
    assert c.post("/search", json={"q": SECRET}, headers=A).status_code == 200

    def over(*a, **k):
        raise llm.BudgetExceeded("query 예산 한도 (가상)")
    monkeypatch.setattr(main.llm, "embed", over)
    assert c.post("/search", json={"q": SECRET}, headers=A).status_code == 200
    assert c.post("/search", json={"q": SECRET + "!"}, headers=A).status_code == 503


def test_ask_same_query_embeds_once(main, monkeypatch, ask_inline):
    calls = _search_store(main, monkeypatch)
    c = TestClient(main.app)
    for _ in range(2):
        assert c.post("/ask", json={"q": SECRET}, headers=A).status_code == 200
    assert calls == [("query", 1)]


def test_cache_key_user_model_dim(main, monkeypatch):
    calls = _search_store(main, monkeypatch)
    c = TestClient(main.app)
    c.post("/search", json={"q": SECRET}, headers=A)
    c.post("/search", json={"q": SECRET}, headers=B)  # 다른 사용자 — 공유하지 않는다 (시간 부채널)
    c.post("/search", json={"q": SECRET + "?"}, headers=A)  # 다른 검색어
    assert calls == [("query", 1), ("query", 2), ("query", 1)]
    monkeypatch.setattr(store, "EMBED_DIM", 3072)  # 차원이 바뀌면 다른 키
    c.post("/search", json={"q": SECRET}, headers=A)
    p = llm.PROVIDER
    monkeypatch.setattr(llm, "PROVIDER", dataclasses.replace(p, models={**p.models, "embed": "text-embedding-3-large"}))
    c.post("/search", json={"q": SECRET}, headers=A)  # 모델이 바뀌면 다른 키
    assert len(calls) == 5
    c.post("/search", json={"q": SECRET}, headers=A)
    assert len(calls) == 5


def test_cache_lru_cap_ttl_and_no_failures(main, monkeypatch):
    calls = _search_store(main, monkeypatch)
    monkeypatch.setattr(llm, "QUERY_EMBED_CACHE_SIZE", 2)
    for q in ("가", "나", "다"):
        llm.embed_query(q, user_id=1)
    assert len(llm._qcache) == 2 and len(calls) == 3
    llm.embed_query("다", user_id=1)
    assert len(calls) == 3  # 최근 것은 남아 있다
    llm.embed_query("가", user_id=1)
    assert len(calls) == 4  # 가장 오래된 '가'는 밀려났다
    # TTL: 들어온 지 오래된 것은 쓰지 않는다
    llm.clear_query_cache()
    clock = [1000.0]
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(llm, "QUERY_EMBED_CACHE_TTL", 60)
    llm.embed_query("라", user_id=1)
    clock[0] += 30
    llm.embed_query("라", user_id=1)
    assert len(calls) == 5
    clock[0] += 61
    llm.embed_query("라", user_id=1)
    assert len(calls) == 6
    # 만료 항목은 다른 검색어를 찾을 때도 모두 지운다 (최근에 쓴 것도 들어온 시각 기준)
    clock[0] += 61
    llm.embed_query("새", user_id=1)
    assert [k[-1] for k in llm._qcache] == ["새"]
    # 실패(예산 등)는 담지 않는다
    llm.clear_query_cache()

    def over(*a, **k):
        raise llm.BudgetExceeded("query 예산 한도 (가상)")
    monkeypatch.setattr(llm, "embed", over)
    with pytest.raises(llm.BudgetExceeded):
        llm.embed_query("마", user_id=1)
    assert len(llm._qcache) == 0
    # 0 = 끔
    monkeypatch.setattr(llm, "embed", lambda vol, texts, **k: calls.append(1) or [[0.0]])
    monkeypatch.setattr(llm, "QUERY_EMBED_CACHE_SIZE", 0)
    llm.embed_query("바", user_id=1)
    llm.embed_query("바", user_id=1)
    assert len(calls) == 9 and len(llm._qcache) == 0


def test_cache_off_provider_raises(main, monkeypatch):
    monkeypatch.setattr(llm, "PROVIDER", llm.load_provider({"LLM_PROVIDER": "off"}))
    with pytest.raises(llm.LLMOff):
        llm.embed_query(SECRET, user_id=1)


# ---------- 폴링 ETag/304 ----------

def test_documents_etag_304_after_auth(main, monkeypatch):
    state = {"docs": [{"doc_id": "d1", "fields": {"title": "가상 제목"}}]}
    monkeypatch.setattr(main, "G", SimpleNamespace(get_state=lambda cfg: SimpleNamespace(values=state)))
    c = TestClient(main.app)
    r = c.get("/volumes/v1/documents", headers=A)
    tag = r.headers["etag"]
    assert r.status_code == 200 and r.json() == state["docs"] and r.headers["cache-control"] == "no-store"
    same = c.get("/volumes/v1/documents", headers={**A, "if-none-match": tag})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == tag
    assert same.headers["cache-control"] == "no-store"
    assert c.get("/volumes/v1/documents", headers={**A, "if-none-match": f'"x", W/{tag}'}).status_code == 304
    two = c.get("/volumes/v1/documents", headers=[*A.items(), ("if-none-match", '"x"'), ("if-none-match", tag)])
    assert two.status_code == 304  # 같은 머리가 여러 줄로 와도
    # 권한 확인이 먼저: 로그인 없이 같은 ETag → 401 (304로 존재·내용 일치를 알려 주지 않는다), 나쁜 철 이름 → 400
    assert c.get("/volumes/v1/documents", headers={"if-none-match": tag}).status_code == 401
    assert c.get("/volumes/v1/documents", headers={"authorization": "Bearer nobody", "if-none-match": tag}).status_code == 401
    assert c.get("/volumes/v1/documents", headers={"if-none-match": "*"}).status_code == 401
    assert c.get("/volumes/%2E%2E/documents", headers={**A, "if-none-match": tag}).status_code == 400
    # 문서를 고치면 200·새 ETag
    state["docs"][0]["fields"]["title"] = "고친 가상 제목"
    r2 = c.get("/volumes/v1/documents", headers={**A, "if-none-match": tag})
    assert r2.status_code == 200 and r2.headers["etag"] != tag and r2.json()[0]["fields"]["title"] == "고친 가상 제목"


def test_volumes_list_etag(main, monkeypatch):
    c = TestClient(main.app)
    r = c.get("/volumes", headers=A)
    assert r.status_code == 200 and r.json() == []
    assert c.get("/volumes", headers={**A, "if-none-match": r.headers["etag"]}).status_code == 304
    assert c.get("/volumes", headers={"if-none-match": r.headers["etag"]}).status_code == 401


def test_volume_status_etag(main, monkeypatch):
    monkeypatch.setattr(main, "summary", lambda vol, *a: {"vol": vol, "docs": 3})
    c = TestClient(main.app)
    r = c.get("/volumes/v1", headers=A)
    assert r.status_code == 200 and r.json() == {"vol": "v1", "docs": 3}
    assert c.get("/volumes/v1", headers={**A, "if-none-match": r.headers["etag"]}).status_code == 304
    monkeypatch.setattr(main, "summary", lambda vol, *a: {"vol": vol, "docs": 4})
    assert c.get("/volumes/v1", headers={**A, "if-none-match": r.headers["etag"]}).status_code == 200

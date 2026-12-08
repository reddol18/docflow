"""서버 캐시 효과 재기 (https://github.com/reddol18/docflow/issues/15, 이 PC). TestClient로 실제 경로 함수를 부른다 — DB·Qdrant·OpenAI 없이.
쪽 이미지·문서 목록은 지어낸 것(잡음 JPEG, 가상 칸 값)이고 임시 폴더에 만들고 끝나면 지운다. 운영 데이터는 읽지 않는다.
  /head: 원본 크기(2464x3504) 가짜 쪽 N장을 에디터에서 넘기듯 두 번 차례로 본다. '전' = 저장본을 매번 지움(바꾸기 전 코드와 같은 일),
         '후' = 저장본 사용. 쪽마다 응답 시간 중앙값
  검색:  같은 검색어로 POST /search를 M번. 임베딩은 가짜(EMBED_LATENCY초 sleep — OpenAI 실호출 금지) — '전' = 캐시 끔(크기 0),
         '후' = 캐시 켬. 임베딩 호출 수와 요청당 시간
  폴링:  GET /volumes/{vol}/documents(가짜 문서 K건) 200 본문 바이트 vs If-None-Match 304 바이트 (화면은 아직 보내지 않는다 — 결정 B)
사용:
  uv run --no-project --with-requirements requirements-test.txt python -I -X utf8 scripts/measure_server_cache.py \
      <doc_platform 경로> [N] [M] [K]
2026-12-08 이 PC (N=10, M=10, K=200, EMBED_LATENCY 0.3): /head 재호출 중앙값 132.0 → 11.4ms, 원본 읽기 20 → 10회,
  같은 검색 10회 임베딩 10 → 1회·재호출 314.8 → 6.3ms, 문서 목록 200 본문 32381 바이트 vs 304 0 바이트
"""
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

root = sys.argv[1]
N, M, K = (int(a) for a in (sys.argv[2:5] + ["10", "10", "200"][len(sys.argv[2:5]):]))
EMBED_LATENCY = float(os.environ.get("EMBED_LATENCY", "0.3"))
sys.path.insert(0, root)
data = Path(tempfile.mkdtemp(prefix="docflow-cache-"))
os.environ["DATA_DIR"] = str(data)
os.environ["LLM_PROVIDER"] = "openai"

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, llm, main, store  # noqa: E402

auth.MODES = frozenset({"local"})
auth.session_user = lambda t: auth.User(1, "bench", "bench", "viewer") if t == "t" else None
H = {"authorization": "Bearer t", "x-docflow-csrf": "1"}
c = TestClient(main.app)


def ms(f):
    t = time.perf_counter()
    r = f()
    return (time.perf_counter() - t) * 1000, r


def bench_head():
    rng = np.random.default_rng(15)
    for i in range(N):
        p = store.page_path("bench", f"p{i:03d}")
        p.parent.mkdir(parents=True, exist_ok=True)
        img = rng.integers(0, 255, (3504, 2464, 3), dtype=np.uint8)
        p.write_bytes(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
    reads = [0]
    real = main.ocr.read_image
    main.ocr.read_image = lambda path: reads.__setitem__(0, reads[0] + 1) or real(path)
    out = {}
    for mode in ("before", "after"):
        shutil.rmtree(data / "head", ignore_errors=True)
        reads[0] = 0
        times, size = [], 0
        for _ in range(2):  # 문서 N건을 두 번 넘긴다 (앞뒤로 다시 보기)
            for i in range(N):
                if mode == "before":
                    shutil.rmtree(data / "head", ignore_errors=True)
                t, r = ms(lambda i=i: c.get(f"/head/bench/p{i:03d}", headers=H))
                assert r.status_code == 200
                times.append(t)
                size += len(r.content)
        out[mode] = {"requests": 2 * N, "bytes": size, "reads": reads[0], "first": statistics.median(times[:N]),
                     "repeat": statistics.median(times[N:])}
    main.ocr.read_image = real
    return out


def bench_search():
    calls = [0]

    def embed(vol, texts, scope="index", user_id=None):
        calls[0] += 1
        time.sleep(EMBED_LATENCY)
        return [[0.0]] * len(texts)
    llm.embed = embed
    store.vector_search = lambda vec, yf, yt, limit: [{"vol": "V", "doc_id": "a", "score": 0.9}]
    store.keyword_search = lambda words, yf, yt, limit: [{"vol": "V", "doc_id": "a"}]
    store.docno_search = lambda *a: []
    store.get_documents = lambda keys: {k: {"vol": k[0], "fields": {}} for k in keys}
    store.take_quota = lambda *a: None
    store.audit = lambda *a, **k: None
    out = {}
    for mode, size in (("before", 0), ("after", 256)):
        llm.QUERY_EMBED_CACHE_SIZE = size
        llm.clear_query_cache()
        calls[0] = 0
        times = []
        for _ in range(M):
            t, r = ms(lambda: c.post("/search", json={"q": "가상 검색어 농지 전용"}, headers=H))
            assert r.status_code == 200
            times.append(t)
        out[mode] = {"requests": M, "embed_calls": calls[0], "first": times[0], "repeat": statistics.median(times[1:])}
    return out


def bench_poll():
    docs = [{"doc_id": f"bench-{i:04d}", "pages": [f"p{i:04d}"], "flags": {},
             "fields": {"docno": f"가상 {i}", "date": "1997. 5. 15.", "recipient": "가상 수신", "title": f"가상 제목 {i}"}}
            for i in range(K)]
    main.G = SimpleNamespace(get_state=lambda cfg: SimpleNamespace(values={"docs": docs}))
    r = c.get("/volumes/bench/documents", headers=H)
    r2 = c.get("/volumes/bench/documents", headers={**H, "if-none-match": r.headers["etag"]})
    return {"200": len(r.content), "304": len(r2.content), "status": r2.status_code}


try:
    head, search, poll = bench_head(), bench_search(), bench_poll()
finally:
    shutil.rmtree(data, ignore_errors=True)
print(f"/head  N={N} (x2 passes)")
for k, v in head.items():
    print(f"  {k:6} requests={v['requests']} bytes={v['bytes']} original_reads={v['reads']} "
          f"first_ms={v['first']:.1f} repeat_ms={v['repeat']:.1f}")
print(f"/search M={M} same query, fake embed latency {EMBED_LATENCY}s")
for k, v in search.items():
    print(f"  {k:6} requests={v['requests']} embed_calls={v['embed_calls']} first_ms={v['first']:.1f} repeat_ms={v['repeat']:.1f}")
print(f"/volumes/{{vol}}/documents K={K}: 200 body={poll['200']} bytes, If-None-Match -> {poll['status']} body={poll['304']} bytes")

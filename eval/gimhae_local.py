"""김해(AI Hub) 7철을 이 PC 안에서만 bge-m3로 다시 색인하고 실제 질의로 검색·'없음' 임계값을 잰다
(https://github.com/reddol18/docflow/issues/160 조건 2·3 — 2026-12-03 사용자 결정: 임계값은 이 PC 로컬에서).

AI Hub 자료는 이 PC 밖으로 보내지 않는다 (2026-11-18 데이터 정책): 임베딩은 이 PC Ollama(루프백 http만 받는다 —
사설 IP·https·OpenAI 주소는 거부), Qdrant는 이 PC 파일(qdrant-client 로컬 모드, 결과 폴더 안), OPENAI_API_KEY는 프로세스에서 지운다.
#61 측정 도구(eval/search_synth.py)처럼 운영과 같은 함수를 이 PC 프로세스 안에서 부른다:
  모음     store.embed_config(EMBED_MODEL=bge-m3, EMBED_DIM=1024) → 'documents_bge-m3_1024', store.ensure_collection(메타데이터
           embed_model·embed_dim), 점 넣기 store.upsert_vectors, 벡터 검색 store.vector_search (Qdrant 로컬 모드)
  임베딩   app.llm.embed (LLM_PROVIDER=local, 벡터 길이 = EMBED_DIM 확인) — 사용량 기록(Postgres)만 끈다
  문서 글  app.graph.doc_text (OCR은 PoC work의 ocr_platform에서 읽는다), 칸 값은 PoC 결과(work/platform)의 fields
  순위     eval/search_synth.rank_queries — app/retrieval(운영 /search 설정 retrieval.SEARCH)과 같은 셈, 벡터 후보만 Qdrant에서
  질의     eval/data/search_queries.jsonl (사람 확인 64개: 답 있음 54·답 없음 10). 조건 질의는 화면 연도 칸(year)
  '없음'   벡터 1위 유사도 < t 이면 '없음'(app/retrieval.no_match) 훑기, 잘못 '없음' 0·1·2 허용 임계값, 하나 빼고 고르기
결과는 저장소 밖 PoC work 폴더(<work>/search_eval/gimhae_<label>.json, 문서 글자는 넣지 않는다). 표준 출력에는 숫자만 낸다
(질의·문서 글·문서 id를 찍지 않는다 — 대화·로그로 나가지 않게).

실행 (doc_platform 폴더, 이 PC Ollama에 bge-m3가 있어야 한다 — 받기(pull)는 하지 않는다):
  uv run --quiet --no-project --with-requirements requirements-test.txt python -I -X utf8 eval/gimhae_local.py `
      --base-url http://127.0.0.1:11434/v1 --work ..\\work
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

EVAL = Path(__file__).resolve().parent
APP_ROOT = EVAL.parent
QUERIES = EVAL / "data" / "search_queries.jsonl"
MODEL, DIM = "bge-m3", 1024
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def loopback_url(url):
    """이 PC 안 주소만: http + 루프백 호스트, 사용자·비밀번호 없음. 아니면 SystemExit"""
    try:
        u = urlsplit(url)
        _ = u.port
    except ValueError as e:
        raise SystemExit(f"--base-url을 읽을 수 없음: {e}") from None
    if u.scheme != "http" or (u.hostname or "") not in LOOPBACK or u.username or u.password:
        raise SystemExit("--base-url은 이 PC 안 주소(http://127.0.0.1:<포트>/v1)만 — 김해 자료는 이 PC 밖으로 보내지 않는다")
    return url.rstrip("/")


def local_env(base_url, data_dir):
    """app을 부르기 전에 둘 환경변수 — local 제공자, bge-m3 1024, 외부 키 없음. 추출·판독·답변 모델은 부르지 않지만
    app.graph를 불러오려면 이름이 있어야 한다 (llm.require_models)"""
    return {"LLM_PROVIDER": "local", "LLM_BASE_URL": base_url, "EMBED_MODEL": MODEL, "EMBED_DIM": str(DIM),
            "EXTRACT_MODEL": "unused", "CHAT_MODEL": "unused", "CELL_MODEL": "unused", "LLM_TIMEOUT_SECONDS": "600",
            "DATA_DIR": str(data_dir)}


PROXY_ENVS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def local_client(base_url):
    """이 PC Ollama 클라이언트 — 프록시를 따르지 않는다(httpx trust_env=False: 환경변수·Windows 시스템 프록시를 읽지 않음).
    기본 클라이언트는 프록시 설정이 있으면 루프백 요청도 프록시로 보낼 수 있어 문서 글이 PC 밖으로 나갈 수 있다 (PR 192 보안 리뷰)"""
    import httpx  # noqa: PLC0415
    from openai import OpenAI  # noqa: PLC0415
    return OpenAI(api_key="unused", base_url=loopback_url(base_url), timeout=600, max_retries=2,
                  http_client=httpx.Client(trust_env=False, timeout=600))


def query_year(v):
    """질의 파일의 연도 칸("1999" 글자도 있다) → 정수 또는 None. 문서 연도(fields.year_of)는 정수라 글자 그대로면
    메모리 낱말·문서번호 후보가 모두 걸러진다 — 운영 /search는 정수로 받는다"""
    if v in (None, ""):
        return None
    return int(v)


def gold_keys(relevant, by_doc):
    """질의 정답(doc_id 목록) → 'vol/doc_id' 목록. 같은 doc_id가 여러 철에 있으면 모두"""
    return [k for d in relevant for k in by_doc.get(d, [])]


def threshold_rows(ssy, rows, max_false):
    t = ssy.pick_threshold(rows, max_false)
    rep, lo = ssy.none_report(rows, t), ssy.loo(rows, max_false)
    neg = [r for r in rows if not r["answerable"]]
    fn = [r for r in rows if r["answerable"] and ssy.predict_none(r, t)]
    return {"max_false": max_false, "t": t, "none_hit": sum(ssy.predict_none(r, t) for r in neg), "n_neg": len(neg),
            "false_none": len(fn), "false_none_types": sorted({r["type"] for r in fn}),
            "loo_hit": lo["tp"], "loo_false": lo["false_none"], "report_all": rep["all"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", required=True, help="이 PC Ollama OpenAI 호환 주소 (http://127.0.0.1:<포트>/v1)")
    ap.add_argument("--work", required=True, help="김해 PoC work 폴더 records_poc/work (platform·ocr_platform)")
    ap.add_argument("--queries", default=str(QUERIES))
    ap.add_argument("--label", default="bge-m3")
    a = ap.parse_args(argv)
    base = loopback_url(a.base_url)
    work = Path(a.work).resolve()
    if not sorted((work / "platform").glob("*.json")) or not (work / "ocr_platform").is_dir():
        raise SystemExit("--work에 platform/*.json·ocr_platform이 없다 (records_poc/work)")
    sys.path.insert(0, str(EVAL))
    sys.path.insert(0, str(APP_ROOT))
    import compare_common as cc  # noqa: PLC0415
    out = cc.out_dir(work, "search_eval")
    label = cc.label_ok(a.label)
    qdir = out / f"qdrant_{label}"
    os.environ.pop("OPENAI_API_KEY", None)
    os.environ.pop("QDRANT_API_KEY_FILE", None)
    for k in PROXY_ENVS:
        os.environ.pop(k, None)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost,::1"
    os.environ.update(local_env(base, out / "data_unused"))

    import warnings  # noqa: PLC0415

    import embed_compare as ec  # noqa: PLC0415
    import search_synth as ssy  # noqa: PLC0415
    from qdrant_client import QdrantClient  # noqa: PLC0415
    warnings.filterwarnings("ignore", message="Payload indexes have no effect in the local Qdrant")  # 로컬 모드 안내 (결과 같음)

    from app import cancel, fields, graph, llm, retrieval, store  # noqa: PLC0415

    model, dim, name = store.embed_config(os.environ)
    assert (model, dim, name) == (MODEL, DIM, "documents_bge-m3_1024"), (model, dim, name)
    assert llm.PROVIDER.name == "local" and llm.PROVIDER.base_url == base
    llm._client = local_client(base)  # llm.embed가 쓰는 클라이언트 — 프록시 없이 (운영 make_client 대신)
    store.add_usage = lambda *x, **k: None  # 사용량 기록(Postgres)은 끈다 — 이 측정에는 DB가 없다
    cancel.check = lambda vol: None
    store.load_ocr = lambda vol, page: cc.page_ocr(work, vol, page)  # graph.doc_text가 PoC OCR을 읽게

    # ---- 문서 (PoC 결과) ----
    vols = sorted(p.stem for p in (work / "platform").glob("*.json"))
    raw = [d for v in vols for d in cc.stored_docs(work, v)]
    schema = fields.SCHEMA
    docs, recs, texts = [], [], []
    for d in raw:
        f = d["fields"]
        docs.append({"key": (d["vol"], d["doc_id"]), "values": f, "search_text": fields.search_text(schema, f),
                     "year": fields.year_of(schema, f)})
        recs.append({"vol": d["vol"], "doc_id": d["doc_id"], "fields": f})
        texts.append(graph.doc_text(d["vol"], d))
    by_doc = {}
    for d in docs:
        by_doc.setdefault(d["key"][1], []).append("/".join(d["key"]))

    # ---- 색인: 모음 만들기 → 임베딩(이 PC Ollama) → 점 넣기 ----
    t0 = time.time()
    q = QdrantClient(path=str(qdir))
    store._q = q
    if q.collection_exists(name):  # 다시 잴 때는 처음부터 (같은 id 덮어쓰기라 결과는 같지만 남은 점이 섞이지 않게)
        q.delete_collection(name)
    created = store.ensure_collection(q, name, dim, model)
    dvecs = []
    for i in range(0, len(docs), 64):  # app/graph.index와 같은 묶음
        vs = llm.embed("gimhae", texts[i:i + 64])
        store.upsert_vectors(recs[i:i + 64], vs)
        dvecs += vs
    t_index = time.time() - t0
    n_points = q.count(name, exact=True).count
    per_vol = {v: (store.count_vectors(v), sum(d["vol"] == v for d in raw)) for v in vols}
    meta = q.get_collection(name).config.metadata or {}

    # ---- 질의 ----
    qs = [json.loads(ln) for ln in Path(a.queries).read_text(encoding="utf-8").splitlines() if ln.strip()]
    queries = [{"id": x["id"], "type": x["type"], "q": x["q"], "year": query_year(x.get("year")),
                "answerable": bool(x.get("relevant")),
                "gold": gold_keys(x.get("relevant") or [], by_doc)} for x in qs]
    unknown_gold = sum(1 for x in qs for g in (x.get("relevant") or []) if g not in by_doc)
    t1 = time.time()
    qvecs = []
    for i in range(0, len(queries), 64):
        qvecs += llm.embed("gimhae", [x["q"] for x in queries[i:i + 64]], scope="query")
    t_query = time.time() - t1

    # 벡터 후보는 Qdrant 모음에서 (운영 /search와 같은 store.vector_search). 메모리 코사인과 순서가 같은지도 본다
    memory_rank = ec.vector_rank
    # 순서가 다른 질의 수, 상위 10 묶음이 다른 질의 수, 같은 문서 유사도의 가장 큰 차이 (Qdrant는 float32라 거의 같은 값끼리 자리가 바뀐다)
    mism = {"order": 0, "top10_set": 0, "max_score_diff": 0.0}
    for x, qv in zip(queries, qvecs):
        hits = store.vector_search(qv, x["year"], x["year"], ec.CANDIDATES)
        mk, ms = memory_rank(qv, docs, dvecs, x["year"])
        hk = [(h["vol"], h["doc_id"]) for h in hits]
        mism["order"] += hk != list(mk)
        # 자리가 다른 곳의 두 점수가 같지 않으면(동점이 아닌데 순서가 다름) 따로 센다
        mism["non_tie"] = mism.get("non_tie", 0) + any(
            a != b and abs(h["score"] - s) > 1e-6 for a, b, h, s in zip(hk, mk, hits, ms))
        mism["top10_set"] += set(hk[:10]) != set(mk[:10])
        mem = dict(zip(mk, ms))
        mism["max_score_diff"] = max([mism["max_score_diff"], *(abs(h["score"] - mem[k]) for h, k in zip(hits, hk) if k in mem)])

    def qdrant_rank(qv, _docs, _vecs, year=None):
        hits = store.vector_search(qv, year, year, ec.CANDIDATES)
        return [(h["vol"], h["doc_id"]) for h in hits], [float(h["score"]) for h in hits]

    ec.vector_rank = qdrant_rank
    rows = ssy.rank_queries(queries, docs, None, qvecs, retrieval.SEARCH)
    summary = ssy.summarize(rows)
    sw = ssy.sweep(rows)
    th = [threshold_rows(ssy, rows, k) for k in (0, 1, 2)]
    fixed = {}
    for t in (0.5, 0.55, 0.578, 0.6):
        neg = [r for r in rows if not r["answerable"]]
        fixed[str(t)] = {"none_hit": sum(ssy.predict_none(r, t) for r in neg), "n_neg": len(neg),
                         "false_none": sum(ssy.predict_none(r, t) for r in rows if r["answerable"])}
    sims = {"답 있음": sorted(r["top_sim"] for r in rows if r["answerable"] and r["top_sim"] is not None),
            "답 없음": sorted(r["top_sim"] for r in rows if not r["answerable"] and r["top_sim"] is not None)}
    res = {"issue": "https://github.com/reddol18/docflow/issues/160", "model": model, "dim": dim, "collection": name,
           "collection_created": created, "collection_meta": meta, "where": base.split("/v1")[0],
           "vols": len(vols), "docs": len(docs), "points": n_points, "per_vol_match": all(a_ == b_ for a_, b_ in per_vol.values()),
           "duplicate_doc_ids": sum(len(v) > 1 for v in by_doc.values()), "unknown_gold": unknown_gold,
           "queries": len(queries), "answerable": sum(x["answerable"] for x in queries),
           "index_s": round(t_index, 1), "query_embed_s": round(t_query, 1), "qdrant_vs_memory_mismatch": mism,
           "fusion": retrieval.SEARCH.name, "summary": summary, "summary_after": ssy.summarize(rows, ssy.AFTER_METHODS),
           "sweep": sw, "thresholds": th, "fixed": fixed, "top_sim": sims,
           "rows": [{k: v for k, v in r.items() if k not in ("_ranking", "q", "terms")} for r in rows]}
    p = out / f"gimhae_{label}.json"
    p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    q.close()

    print(f"모음 {name} (새로 만듦 {created}, 메타데이터 {meta}), 철 {len(vols)}, 문서 {len(docs)}, 점 {n_points}, "
          f"철별 수 일치 {res['per_vol_match']}, 겹친 doc_id {res['duplicate_doc_ids']}, 정답 중 없는 doc_id {unknown_gold}")
    print(f"색인 {res['index_s']}s, 질의 {len(queries)}개 임베딩 {res['query_embed_s']}s, Qdrant·메모리 벡터 순위 다른 질의 {mism}")
    print(ssy.type_table(summary))
    print()
    print(ssy.sweep_table(sw))
    print()
    print("| 잘못 '없음' 허용 | 임계값 | 답 없음 맞힘 | 잘못 '없음' | 잘못 '없음' 유형 | 하나 빼고: 맞힘 · 잘못 |")
    print("|---|---|---|---|---|---|")
    for x in th:
        print(f"| {x['max_false']} | {x['t']} | {x['none_hit']}/{x['n_neg']} | {x['false_none']} | "
              f"{', '.join(x['false_none_types']) or '-'} | {x['loo_hit']}/{x['n_neg']} · {x['loo_false']} |")
    print("고정 임계값:", json.dumps(fixed, ensure_ascii=False))
    for k, v in sims.items():
        print(f"1위 유사도 {k}: n {len(v)}, min {v[0] if v else None}, median {v[len(v) // 2] if v else None}, max {v[-1] if v else None}")
    print(f"결과: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

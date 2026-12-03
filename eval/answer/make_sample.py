"""심판 재측정 표본 만들기 — 인용 정확도·질문 적합도 바닥값을 가를 실패 예를 섞은 답변 파일
(https://github.com/reddol18/docflow/issues/157).

입력: gen_answers.py 결과 하나(합성 질의·합성 철 글뿐 — 보통 --reuse-retrieval --ensure-sources로 만든 것)와
      make_queries.py 사실표(--facts JSON, 생성기 정답).
표본 줄 (variant — 결과 JSON·judge.py 결과에만 남고, 사람 채점표·채점 페이지에는 나오지 않는다):
  original   답 있는 질의의 모델 답 그대로 (답 없는 질의는 넣지 않는다 — '모른다'는 #21 42건으로 다시 맞춘다)
  cite_swap  인용이 있는 모델 답에서 근거 표시 하나를 같은 질의가 가져온 다른 문서(근거 문서 아님)로 바꾼 것 —
             인용 정확도의 '엉뚱한 문서를 달았다' 실패 예 (값은 그대로라 충실도는 대개 통과, 인용만 실패)
  off_topic  같은 근거 문서의 다른 항목 값을 답한 것 (처리결과를 물었는데 시행일자를 답함) — 같은 분야 딴소리.
             값·인용은 그 문서 그대로라 충실도·인용은 통과, 질문 적합도만 실패여야 한다 → 바닥값 0.3이 거르는지 본다
             (https://github.com/reddol18/docflow/issues/157 12-02 메모 2)
id는 c01…로 새로 매기고 seed로 섞는다 (원래 질의 id는 source_id, 사람에게 줄 종류가 드러나지 않게).
결과: <답변 폴더>/<--label>.json — gen_answers 결과와 같은 꼴(judge.py·human_sheet.py가 그대로 읽는다). 저장소 밖에만 쓴다.

실행 (표준 라이브러리만):
  python -I -X utf8 eval/answer/make_sample.py --answers <work>\\answers\\w49_4omini_src.json `
      --facts <work_synth>\\w48_21\\facts.json --label w49_157_sample [--swap 8] [--off-topic 6] [--seed 157]
"""
import argparse
import hashlib
import json
import random
import re
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
SYNTH_PREFIX = "SYNTH"
# 질의 유형 → 그 유형이 묻는 항목 (off_topic은 이것 말고 다른 항목을 답한다)
ASKED = {"처리결과": "result", "신청인": "applicant", "시행일자": "date", "부서": "dept", "위치": "addr", "수신": "recipient"}
OFF_TEMPLATES = {  # 같은 문서의 다른 항목 — 모두 생성기 사실표 값
    "result": lambda f: f"문서번호 {f['docno']} 문서에서 {f['case']} 신청의 처리결과는 '{f['result']}'입니다.",
    "applicant": lambda f: f"문서번호 {f['docno']} 문서의 신청인은 주식회사 {f['company']}(대표 {f['rep']})입니다.",
    "date": lambda f: f"문서번호 {f['docno']} 문서의 시행일자는 {f['date_ko']}입니다.",
    "dept": lambda f: f"문서번호 {f['docno']} 문서는 {f['city']} {f['dept']}에서 냈습니다.",
    "addr": lambda f: f"문서번호 {f['docno']} 문서의 신청 위치는 {f['addr']}입니다.",
    "recipient": lambda f: f"문서번호 {f['docno']} 문서의 수신자는 {f['recipient']}입니다.",
}


def cite_swap(row, rng):
    """인용 하나를 같은 질의가 가져온 다른 문서(근거·이미 단 인용 아님)로 바꾼 줄. 바꿀 수 없으면 None"""
    cited = row.get("cited") or []
    if not cited:
        return None
    old = cited[0]
    pool = [c["key"] for c in row["retrieved"] if c["key"] not in row["source_docs"] and c["key"] not in cited]
    if not pool or f"[{old}]" not in row["answer"]:
        return None
    new = rng.choice(pool)
    return {**row, "answer": row["answer"].replace(f"[{old}]", f"[{new}]"),
            "cited": [new if c == old else c for c in cited], "variant": "cite_swap", "swap": {"from": old, "to": new}}


def off_topic(row, facts, rng):
    """같은 근거 문서의 다른 항목을 답한 줄 (단일 문서 유형만). 질문에 이미 든 값은 고르지 않는다. 못 만들면 None"""
    asked = ASKED.get(row["type"])
    if asked is None or len(row["source_docs"]) != 1:
        return None
    key = row["source_docs"][0]
    f = facts.get(key)
    if f is None or key not in {c["key"] for c in row["retrieved"]}:
        return None
    opts = []
    for field, tpl in OFF_TEMPLATES.items():
        if field == asked:
            continue
        text = tpl(f)
        val = {"applicant": f["company"], "date": f["date_ko"]}.get(field, f.get(field, ""))
        if val and val in row["question"]:
            continue
        opts.append((field, text))
    if not opts:
        return None
    field, text = rng.choice(opts)
    answer = f"{text} [{key}]"
    return {**row, "answer": answer, "raw_answer": answer, "cited": [key], "variant": "off_topic",
            "off_topic": {"asked": asked, "answered": field}, "model": "make_sample", "usage": {"prompt_tokens": 0,
                                                                                                "completion_tokens": 0},
            "usd": 0.0, "dropped_citations": 0, "warnings": []}


def build(answers, facts, n_swap=8, n_off=6, seed=157):
    """→ 표본 rows (c01…, 섞임). 원래 답 있는 질의 전부 + cite_swap n_swap + off_topic n_off"""
    rng = random.Random(seed)
    src = [r for r in answers["rows"] if r["answerable"] and "error" not in r]
    if not src:
        raise SystemExit("답 있는 질의가 없다")
    if not all(k.startswith(SYNTH_PREFIX) for r in src for k in [*r["source_docs"], *(c["key"] for c in r["retrieved"])]):
        raise SystemExit("합성 철이 아닌 문서가 들었다 — 합성 답변 파일만 받는다")
    rows = [{**r, "variant": "original"} for r in src]
    order = list(src)
    rng.shuffle(order)
    swaps = [x for x in (cite_swap(r, rng) for r in order) if x][:n_swap]
    rng.shuffle(order)
    offs = [x for x in (off_topic(r, facts, rng) for r in order) if x][:n_off]
    if len(swaps) < n_swap or len(offs) < n_off:
        raise SystemExit(f"실패 예가 모자람 (cite_swap {len(swaps)}/{n_swap}, off_topic {len(offs)}/{n_off})")
    out = rows + swaps + offs
    rng.shuffle(out)
    return [{**r, "source_id": r["id"], "id": f"c{i:02d}"} for i, r in enumerate(out, 1)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--answers", required=True, help="gen_answers.py 결과 JSON")
    ap.add_argument("--facts", required=True, help="make_queries.py --facts 사실표 JSON")
    ap.add_argument("--label", required=True)
    ap.add_argument("--swap", type=int, default=8)
    ap.add_argument("--off-topic", type=int, default=6)
    ap.add_argument("--seed", type=int, default=157)
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", a.label):
        raise SystemExit("--label은 영문·숫자·_.- 64자까지")
    ans = json.loads(Path(a.answers).read_text(encoding="utf-8"))
    facts = {f["key"]: f for f in json.loads(Path(a.facts).read_text(encoding="utf-8"))}
    rows = build(ans, facts, a.swap, a.off_topic, a.seed)
    p = Path(a.answers).resolve().parent / f"{a.label}.json"
    if p.resolve().is_relative_to(APP_ROOT):
        raise SystemExit("결과는 저장소 밖에 쓴다")
    if p.exists():
        raise SystemExit(f"이미 있다 — 덮지 않는다: {p}")
    res = {k: v for k, v in ans.items() if k not in ("rows", "totals", "label", "ids")}
    res.update(label=a.label, issue="https://github.com/reddol18/docflow/issues/157",
               sample={"from": Path(a.answers).name, "from_label": ans.get("label"), "seed": a.seed,
                       "facts_sha256": hashlib.sha256(Path(a.facts).read_bytes()).hexdigest(),
                       "counts": {v: sum(1 for r in rows if r["variant"] == v) for v in ("original", "cite_swap", "off_topic")},
                       "with_citation": sum(1 for r in rows if r.get("cited"))},
               rows=rows)
    p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res["sample"], ensure_ascii=False))
    print(f"결과: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

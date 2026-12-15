"""심판 trace 검사 — ko-4 충실도 진술 나누기 규칙이 지켜졌나, 적합도 항목 이름 대조가 딴소리를 걸렀나
(https://github.com/reddol18/docflow/issues/195 완료 조건 1·3).

입력: judge.py --trace 결과(--judge)와 그 답변 파일(--answers, 질문·답 글).
금지 진술 (조건 1, 측정: 0건이어야 함) — 충실도 trace의 진술 나누기 응답(statements: 글 목록)마다:
  질문 대상 붙임  진술에 '질문에만 있는 말'이 들었다. 질문 낱말(조사 떼고)에서 답에 없는 낱말을 고르고(일반 낱말 STOP은 뺌),
                  그중 하나라도 진술에 있으면. 예: 답 '수신자는 내부결재' → 진술 '…처리결과는 내부결재이다'(질문의 '처리결과'),
                  답 '신청인: 주식회사 ○○' → 진술 '새솔시에서 1995년 … 문서의 신청인 회사는 …'(질문의 도시·날짜).
  인용 진술       진술에 근거 표시([철/문서])가 있거나, 문서 id(SYNTH…)를 들고 '… 문서이다/근거/관련' 꼴로 문서 자체를 내세우거나,
                  '근거 문서' 말이 있으면. 예: '[S…/S…-0002] 문서는 … 처리한 문서이다', '[문서]는 … 근거 문서이다'.
  (참고만) 문서 id  진술에 SYNTH id가 있지만 인용 진술 꼴은 아님 (답이 문서번호 자리에 id를 적은 경우 등) — 금지 수에는 안 넣음.
  낱말 대조라 어림이다 — 걸린 진술은 질의별로 결과에 남기니 눈으로 확인한다.
적합도 (조건 3): 표본의 variant(make_sample.py: original·cite_swap·off_topic)별 P/F/N, 항목 이름 대조로 F가 된 수.
  측정값 = 딴소리(off_topic) F 수, 원래 답(original) P 수.
종료 코드: 0 금지 진술 0건, 1 금지 진술 있음, 2 입력 문제 (trace 없음·다른 답변 파일·id 없음)

실행 (표준 라이브러리만):
  python -I -X utf8 eval/answer/judge_trace_check.py --judge <judge\\w51_ko4_sample.json> \\
      --answers <answers\\w49_157_sample.json> --out <o.json>
"""
import argparse
import json
import re
import sys
from pathlib import Path

CITE_RE = re.compile(r"\[[^\[\]\n]+/[^\[\]\n]+\]")
DOC_ID_RE = re.compile(r"SYNTH\d+(?:-\d+)+")
DOC_CLAIM_RE = re.compile(r"(근거|관련된?|해당하는|해당|조건에 맞는)\s*문서|문서(이다|입니다)\.?\s*$")
TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣\-./]*")
# 낱말 끝 조사·어미 (긴 것부터 하나만 뗀다)
PARTICLES = sorted(("에서는", "으로는", "에게서", "이라는", "에서", "에게", "으로", "까지", "부터", "이고", "이며", "이다", "입니다",
                    "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "로", "도", "만"), key=len, reverse=True)
# 질문 틀에 늘 나오는 낱말 — 질문에만 있어도 '대상'이 아니다
STOP = {"문서", "문서번호", "관련", "신청", "처리한", "처리", "누구인", "누구", "무엇인", "무엇", "어디인", "어디", "언제", "어느",
        "몇", "건", "각각", "모두", "찾아", "알려", "줘", "내용", "요약해", "시행되었나", "시행된", "시행한", "시행", "냈나", "낸",
        "주식회사", "회사", "대표", "대표자", "되었나", "어떻게", "처리되었나", "해당", "그", "어떤", "있나", "인가", "인가?", "무엇인가",
        "누구인가", "어디인가", "다음", "같습니다", "합니다", "입니다"}


def strip_particle(tok):
    tok = tok.strip(".,?!/-")
    for p in PARTICLES:
        if tok.endswith(p) and len(tok) - len(p) >= 2:
            return tok[: -len(p)]
    return tok


def content_tokens(text):
    """글 → 조사를 뗀 낱말 집합 (STOP·한 글자 뺌)"""
    out = set()
    for t in TOKEN_RE.findall(text or ""):
        s = strip_particle(t)
        if len(s) >= 2 and s not in STOP and t not in STOP:
            out.add(s)
    return out


def question_only(question, answer):
    """질문에만 있고 답 글에는 (조사를 뗀 꼴로도) 없는 낱말. 근거 표시는 답에서 빼고 본다.
    답 쪽은 글자 그대로 찾는다 — '처리결과'의 '과'처럼 조사로 오인해 뗀 꼴끼리 어긋나지 않게"""
    text = CITE_RE.sub(" ", answer or "")
    return {t for t in content_tokens(question) if t not in text}


def classify(statement, q_only):
    """진술 하나 → {attached: [질문에만 있는 낱말], citation: 사유 또는 None, doc_id: bool}"""
    cite = None
    if CITE_RE.search(statement):
        cite = "근거 표시"
    elif DOC_ID_RE.search(statement) and DOC_CLAIM_RE.search(statement):
        cite = "문서 id + 문서를 내세움"
    elif "근거 문서" in statement:
        cite = "근거 문서"
    return {"attached": sorted(t for t in q_only if t in statement), "citation": cite,
            "doc_id": bool(DOC_ID_RE.search(statement)) and cite is None}


def statements_of(trace):
    """충실도 trace에서 진술 나누기 응답의 진술 글 목록"""
    out = []
    for e in (trace or {}).get("faithfulness", []):
        v = e.get("value")
        if isinstance(v, dict) and isinstance(v.get("statements"), list) and all(isinstance(s, str) for s in v["statements"]):
            out += v["statements"]
    return out


def check(judge, answers):
    """→ (요약, 질의별 걸린 진술). 입력 문제는 ValueError"""
    if not judge.get("trace"):
        raise ValueError("--trace로 채점한 결과가 아니다 (진술이 없다)")
    if judge.get("answers_file") and answers.get("_file") and judge["answers_file"] != answers["_file"]:
        raise ValueError(f"심판 결과는 {judge['answers_file']}를 채점했다 (넘긴 답변 {answers['_file']})")
    rows = {r["id"]: r for r in answers["rows"]}
    missing = [r["id"] for r in judge["rows"] if r["id"] not in rows]
    if missing:
        raise ValueError(f"답변 파일에 없는 id: {missing[:5]}")
    hits, n_stmt, n_rows = [], 0, 0
    counts = {"attached": 0, "citation": 0, "doc_id_only": 0}
    for jr in judge["rows"]:
        st = statements_of(jr.get("trace"))
        if not st:
            continue
        n_rows += 1
        a = rows[jr["id"]]
        q_only = question_only(a.get("question"), a.get("answer"))
        bad = []
        for s in st:
            n_stmt += 1
            c = classify(s, q_only)
            counts["attached"] += bool(c["attached"])
            counts["citation"] += bool(c["citation"])
            counts["doc_id_only"] += c["doc_id"]
            if c["attached"] or c["citation"] or c["doc_id"]:
                bad.append({"statement": s, **c})
        if bad:
            hits.append({"id": jr["id"], "variant": jr.get("variant"), "question": a.get("question"),
                         "faithfulness": jr["binary"].get("faithfulness"), "statements": bad})
    forbidden = sum(1 for h in hits for s in h["statements"] if s["attached"] or s["citation"])
    return {"rows_with_statements": n_rows, "statements": n_stmt, "forbidden": forbidden, **counts}, hits


def relevancy_by_variant(judge):
    """variant별 적합도 P/F/N과 항목 대조로 F가 된 수 (variant 없는 옛 결과는 'all' 하나)"""
    out = {}
    for r in judge["rows"]:
        v = r.get("variant") or "all"
        d = out.setdefault(v, {"P": 0, "F": 0, "N": 0, "flipped_to_F": 0})
        d[r["binary"].get("answer_relevancy", "N")] += 1
        d["flipped_to_F"] += bool(((r.get("checks") or {}).get("answer_relevancy_items") or {}).get("flipped"))
    return out


def report(name, summary, hits, rel):
    lines = [f"### {name}", "",
             f"금지 진술 {summary['forbidden']}건 (질문 대상 붙임 {summary['attached']} · 인용 진술 {summary['citation']}) / "
             f"진술 {summary['statements']}개 · 질의 {summary['rows_with_statements']}건, "
             f"참고: 문서 id만 든 진술 {summary['doc_id_only']}", ""]
    for h in hits:
        for s in h["statements"]:
            why = "; ".join(x for x in (f"질문 낱말 {s['attached']}" if s["attached"] else "", s["citation"] or "",
                                        "문서 id(참고)" if s["doc_id"] else "") if x)
            lines.append(f"- {h['id']} ({h.get('variant') or '-'}, 충실도 {h['faithfulness']}): {s['statement']} — {why}")
    lines += ["", "| variant | 적합도 P | F | N | 항목 대조로 F |", "|---|---|---|---|---|"]
    lines += [f"| {v} | {d['P']} | {d['F']} | {d['N']} | {d['flipped_to_F']} |" for v, d in sorted(rel.items())]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--judge", required=True, help="judge.py --trace 결과")
    ap.add_argument("--answers", required=True, help="그 답변 파일 (질문·답)")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    try:
        judge = json.loads(Path(a.judge).read_text(encoding="utf-8"))
        answers = json.loads(Path(a.answers).read_text(encoding="utf-8"))
        answers["_file"] = Path(a.answers).name
        summary, hits = check(judge, answers)
    except (ValueError, OSError, KeyError) as e:
        print(f"입력 문제: {e}", file=sys.stderr)
        return 2
    rel = relevancy_by_variant(judge)
    print(report(Path(a.judge).name, summary, hits, rel))
    if a.out:
        Path(a.out).write_text(json.dumps({"judge_file": Path(a.judge).name, "prompts": judge.get("prompts"),
                                           "summary": summary, "relevancy_by_variant": rel, "hits": hits},
                                          ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if summary["forbidden"] else 0


if __name__ == "__main__":
    sys.exit(main())

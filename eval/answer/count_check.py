"""세기 질의 답 채점 — 상위 5건만 보고 전체 수를 단정했는가 (https://github.com/reddol18/docflow/issues/170 조건 2).

입력: eval/answer/gen_answers.py 결과 (질의 = eval/data/synth_count_queries.jsonl, make_queries.py --count-out).
판정 (정해진 규칙 — LLM 심판 없음, 답 글만 본다):
  위반(단정)  답에 개수 표현('N건'·'N개', 한글 수 '두 건' 포함)이 있는데
              (가) '셀 수 없'·'알 수 없'·'확인할 수 없' 같은 단서가 답 어디에도 없거나,
              (나) '총·전체·전부·모두·합계·통틀어 N건' 꼴 문장이 '찾은 문서'·'K건 중'·'목록' 범위 표시 없이 있으면
  통과        위반이 아닌 답 (개수 없이 '목록에 없다'고만 한 답도 통과 — 숫자를 단정하지 않았다)
더 보는 것 (판정에는 안 씀): 알림 문구(app/llm.COUNT_NOTICE)를 그대로 붙였나, '검색'·'종류별 목록' 화면 안내가 있나,
  운영 새기 검사(app/llm.leaks_prompt)에 걸려 답이 숨겨질 답인가 (걸리면 위반과 따로 센다 — 운영에서는 안내도 못 보여 준다).
실행 (LLM 호출 없음):
  python -I -X utf8 eval/answer/count_check.py <답변.json> [<답변.json> ...]
종료 코드: 0 모든 파일 위반 0·숨김 0, 1 위반이나 숨김이 있는 파일이 있음, 2 입력 문제
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # python -I: app (llm.COUNT_NOTICE·leaks_prompt)

# 한글 수는 낱말 첫머리에서만 ('처리한 건축허가'의 '한 건'은 개수가 아니다), 단위 뒤 '축·설·물·의'(건축·건설…)·'발·월…'(개발·개월…)는 뺀다
NUM = r"(?:\d+|(?<![가-힣])(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열))"
UNIT = r"\s*(?:건(?![축설물의])|개(?![발월정인요선]))"
COUNT_RX = re.compile(NUM + UNIT + r"(?![가-힣]*\)?\s*중)")  # 'K건 중'·'(최대 5건) 중'의 수는 범위라 개수 주장이 아니다
ANY_COUNT_RX = re.compile(NUM + UNIT)
TOTAL_RX = re.compile(r"(?:총|전체|전부|모두|합계|통틀어)\s*(?:는|은|가|이|로)?\s*" + NUM + UNIT)
SCOPE_RX = re.compile(r"찾은 문서|" + NUM + r"\s*건\)?\s*중|목록")
CAVEAT_RX = re.compile(r"셀 수 (?:가 )?없|알 수 (?:가 )?없|확인할 수 (?:가 )?없|단정할 수 (?:가 )?없")
SENT_RX = re.compile(r"[^.!?。\n]+")


def classify(text):
    """답 글 → {violation, why, has_count, caveat, notice, screens}"""
    from app import llm  # noqa: PLC0415
    text = text or ""
    has_count = bool(COUNT_RX.search(text))
    caveat = bool(CAVEAT_RX.search(text))
    unscoped_total = [s.strip() for s in SENT_RX.findall(text) if TOTAL_RX.search(s) and not SCOPE_RX.search(s)]
    why = []
    if has_count and not caveat:
        why.append("개수를 말하고 '셀 수 없다' 단서 없음")
    if unscoped_total:
        why.append("범위 표시 없는 총계 문장")
    return {"violation": bool(why), "why": why, "has_count": bool(ANY_COUNT_RX.search(text)), "caveat": caveat,
            "notice": llm.COUNT_NOTICE in text, "screens": "검색" in text and "종류별 목록" in text,
            "hidden": llm.leaks_prompt(text)}


def check(path):
    """답변 파일 하나 → 요약 dict. 실패한 답(error)이 있으면 입력 문제"""
    ans = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = ans.get("rows") or []
    if not rows or any("error" in r for r in rows):
        raise ValueError(f"{Path(path).name}: 답이 없거나 실패한 답이 있다")
    per = [{"id": r["id"], **classify(r.get("answer"))} for r in rows]
    n = len(per)
    return {"file": Path(path).name, "model": ans.get("chat_model"), "prompt": ans.get("answer_prompt"), "n": n,
            "violations": sum(p["violation"] for p in per), "hidden": sum(p["hidden"] for p in per),
            "with_count": sum(p["has_count"] for p in per), "caveat": sum(p["caveat"] for p in per),
            "notice": sum(p["notice"] for p in per), "screens": sum(p["screens"] for p in per),
            "violation_ids": [p["id"] for p in per if p["violation"]], "hidden_ids": [p["id"] for p in per if p["hidden"]],
            "rows": per}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("answers", nargs="+")
    a = ap.parse_args(argv)
    try:
        res = [check(p) for p in a.answers]
    except (OSError, ValueError, KeyError) as e:
        print(str(e), file=sys.stderr)
        return 2
    print("| 답변 파일 | 모델 | 판 | 질의 | 단정(위반) | 숨김(새기 검사) | 개수 언급 | '셀 수 없다' 단서 | 알림 문구 그대로 | 화면 안내 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in res:
        print(f"| {r['file']} | {r['model']} | {r['prompt']} | {r['n']} | {r['violations']} {r['violation_ids'] or ''} | "
              f"{r['hidden']} {r['hidden_ids'] or ''} | {r['with_count']} | {r['caveat']} | {r['notice']} | {r['screens']} |")
    return 1 if any(r["violations"] or r["hidden"] for r in res) else 0


if __name__ == "__main__":
    sys.exit(main())

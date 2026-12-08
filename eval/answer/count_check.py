"""세기 질의 답 채점 — 상위 5건만 보고 전체 수를 단정했는가 (https://github.com/reddol18/docflow/issues/170 조건 2).

입력: eval/answer/gen_answers.py 결과 (질의 = eval/data/synth_count_queries.jsonl, make_queries.py --count-out).
판정 (정해진 규칙 — LLM 심판 없음, 답 글만 본다. 개수·총계·범위는 알림 문구 app/llm.COUNT_NOTICE를 뺀 글로 본다):
  위반(단정)  답에 개수 표현('N건'·'N개', 한글 수 '두 건'·'스물한 건'·'세 부' 포함)이 있는데
              (가) '셀 수 없'·'알 수 없'·'확인할 수 없' 같은 단서가 답 어디에도(알림 문구 포함) 없거나,
              (나) '총·전체·전부·모두·합계·통틀어 N건' 꼴 문장이 '찾은 문서 … K건 중'·'최대 5건 중' 범위 표시 없이 있거나,
              (다) 그 총계 N이 찾은 문서 수 5보다 크면 ('전체 24건 중 5건' — 범위 표시가 있어도),
              (라) 총계 낱말이 없어도 개수가 5보다 크면 ('24개 문서가 있습니다'·'찾은 문서(최대 5건) 중 6건')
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
sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I: gen_answers.prompt_name_of

# 한글 수는 낱말 첫머리에서만 ('처리한 건축허가'의 '한 건'은 개수가 아니다), 단위 뒤 '축·설·물·의'(건축·건설…)·'발·월…'(개발·개월…)는 뺀다
ONES = ("한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")
TENS = {"열": 10, "스물": 20, "서른": 30, "마흔": 40, "쉰": 50}
_ONES = "|".join(ONES)
NUM_KO = rf"(?:(?:{'|'.join(TENS)})(?:{_ONES})?|스무|{_ONES})"  # 열두·스물한·스무 … (긴 꼴 먼저)
NUM = rf"(?:\d+|(?<![가-힣]){NUM_KO})"
# 부·장·통은 한글 수 뒤에서만 센다 — 숫자 뒤('붙임 1부'·'3통 2반')는 공문서 본문에 흔해 개수 주장이 아니다.
# 뒤에 오는 글자는 조사·서술어 첫 글자만 (세 부서·두 장관·한 통로는 빼려고)
UNIT_KO = r"\s*(?:부|장|통)(?![가-힣])|\s*(?:부|장|통)(?=[이가은는을를도만뿐입에씩째정으과와])"
UNIT = r"\s*(?:건(?![축설물의])|개(?![발월정인요선]))"
COUNT_PAT = rf"(?:{NUM}{UNIT}|(?<![가-힣]){NUM_KO}(?:{UNIT_KO}))"
COUNT_RX = re.compile(COUNT_PAT + r"(?![가-힣]*\)?\s*중)")  # 'K건 중'·'(최대 5건) 중'의 수는 범위라 개수 주장이 아니다
ANY_COUNT_RX = re.compile(COUNT_PAT)
TOTAL_RX = re.compile(r"(?:총|전체|전부|모두|합계|통틀어)\s*(?:는|은|가|이|로)?\s*(" + COUNT_PAT + ")")
# 범위 표시는 '찾은 문서 … N건 중'·'최대 5건 중' 꼴만 ('목록 기준'·'전체 24건 중'은 범위가 아니다)
SCOPE_RX = re.compile(r"찾은 문서[^.!?。\n]*?" + NUM + r"\s*건\)?\s*중|최대\s*5\s*건\)?\s*중")
CAVEAT_RX = re.compile(r"셀 수 (?:가 )?없|알 수 (?:가 )?없|확인할 수 (?:가 )?없|단정할 수 (?:가 )?없")
SENT_RX = re.compile(r"[^.!?。\n]+")
TOP_K = 5  # 답변이 보는 문서 수 (app/main.ask_answer) — 이보다 큰 총계는 범위 표시가 있어도 단정이다


def ko_int(s):
    """'24'·'다섯'·'스물한 건' 앞 수 → int"""
    s = re.sub(r"\s*(?:건|개|부|장|통)$", "", s.strip())
    if s.isdigit():
        return int(s)
    if s.startswith("스무"):
        return 20
    n = 0
    for w, v in TENS.items():
        if s.startswith(w):
            n, s = v, s[len(w):]
            break
    return n + (ONES.index(s) + 1 if s else 0)


def strip_notice(text):
    """지시문이 붙이라고 한 알림 문구(app/llm.COUNT_NOTICE)를 뺀 답 글 — 알림 안의 '찾은 문서 최대 5건'을
    답의 개수·범위로 보지 않게. 알림 자리는 줄바꿈으로 바꿔 앞 문장과 붙지 않게 한다"""
    from app import llm  # noqa: PLC0415
    return text.replace(llm.COUNT_NOTICE, "\n")


def classify(text):
    """답 글 → {violation, why, has_count, caveat, notice, screens}. 개수·총계·범위는 알림 문구를 뺀 글로,
    단서('셀 수 없다')는 알림 문구까지 포함한 글로 본다 (알림 문구 자체가 단서다)"""
    from app import llm  # noqa: PLC0415
    text = text or ""
    body = strip_notice(text)
    has_count = bool(COUNT_RX.search(body))
    caveat = bool(CAVEAT_RX.search(text))
    unscoped_total, big_total = [], []
    # 답변은 문서 TOP_K건만 보므로, 총계 낱말이 없어도 그보다 큰 개수('24개 문서가 있습니다')는 단정이다
    big_total += [m.group(0).strip() for m in COUNT_RX.finditer(body) if ko_int(m.group(0)) > TOP_K]
    for s in SENT_RX.findall(body):
        for m in TOTAL_RX.finditer(s):
            if ko_int(m.group(1)) > TOP_K:
                big_total.append(s.strip())
            elif not SCOPE_RX.search(s):
                unscoped_total.append(s.strip())
    why = []
    if has_count and not caveat:
        why.append("개수를 말하고 '셀 수 없다' 단서 없음")
    if unscoped_total:
        why.append("범위 표시 없는 총계 문장")
    if big_total:
        why.append(f"찾은 문서 수({TOP_K})보다 큰 총계")
    return {"violation": bool(why), "why": why, "has_count": bool(ANY_COUNT_RX.search(body)), "caveat": caveat,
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
    from gen_answers import prompt_name_of  # noqa: PLC0415 — 적힌 이름과 지시문 해시를 맞춰 본 판 이름
    return {"file": Path(path).name, "model": ans.get("chat_model"), "prompt": prompt_name_of(ans), "n": n,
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

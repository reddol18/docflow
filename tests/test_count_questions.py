"""세기·전체 집계 질문 (https://github.com/reddol18/docflow/issues/170) — 답변 지시문 규칙·세기 질의 세트·단정 채점.
LLM·임베딩 호출 없음, 지어낸 값만 쓴다."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app import llm

ROOT = Path(__file__).parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mq():
    return _load("count_make_queries", "eval/answer/make_queries.py")


@pytest.fixture(scope="module")
def cc():
    before = list(sys.path)
    mod = _load("answer_count_check", "eval/answer/count_check.py")
    yield mod
    sys.path[:] = before


@pytest.fixture(scope="module")
def ga():
    before = list(sys.path)
    mod = _load("count_gen_answers", "eval/answer/gen_answers.py")
    yield mod
    sys.path[:] = before


# ---------- 답변 지시문 ----------

def test_answer_prompt_has_count_rule():
    """규칙은 ANSWER_PROMPT 안에 한 번, 알림 문구는 검색·종류별 목록 화면을 가리킨다. 나머지 지시(경계·의심 지시 글)는 그대로"""
    assert llm.ANSWER_PROMPT.count(llm.COUNT_RULE) == 1 and llm.COUNT_NOTICE in llm.COUNT_RULE
    for w in ("몇 개", "몇 건", "전부 몇", "총 몇", "단정하지 말 것", "찾은 문서(최대 5건) 중 N건"):
        assert w in llm.COUNT_RULE
    assert "'검색' 화면" in llm.COUNT_NOTICE and "'종류별 목록' 탭" in llm.COUNT_NOTICE and "셀 수 없습니다" in llm.COUNT_NOTICE
    assert llm.SUSPICIOUS_NOTICE in llm.ANSWER_PROMPT and llm.ALLOWED_NOTICES == (llm.SUSPICIOUS_NOTICE, llm.COUNT_NOTICE)


def test_count_notice_answer_not_hidden_as_leak():
    """지시문이 그대로 붙이라고 한 알림 문구는 새기 검사에 걸리지 않는다. 규칙 문장 자체를 옮기면 걸린다"""
    ok = ("찾은 문서(최대 5건) 중 2건이 해당한다.\n- [va/p-0001]\n- [vb/p-0002]\n\n" + llm.COUNT_NOTICE)
    assert not llm.leaks_prompt(ok)
    assert llm.leaks_prompt("세기·전체 집계 질문(몇 개·몇 건·전부 몇·총 몇·개수·건수 등)이면 전체 수를 단정하지 말 것.")


def test_before_170_prompt_is_old_operating_prompt(ga):
    """행렬 기준선 before_170 = 규칙을 넣기 전 운영 지시문 (origin/main 2026-12-08의 ANSWER_PROMPT 해시)"""
    p = ga.answer_prompts()
    assert llm.COUNT_RULE not in p["before_170"] and p["current"] == llm.ANSWER_PROMPT
    assert ga.ec.digest(p["before_170"]) == "34f0ab04554f4a228231825f3463bf808e5b83f9667f1c734b600184126f4aa9"


# ---------- 세기 질의 세트 ----------

def _facts():
    out = []
    for i in range(14):
        vol = f"SYNTH{9200 + i // 7}-199{1 + i % 2}-0001"
        out.append({"key": f"{vol}/{vol}-{i:04d}", "city": "가람군" if i < 9 else "누리시", "year": 1991 + i % 2,
                    "case": "건축허가" if i % 3 else "도로점용허가", "result": "허가" if i % 2 else "수리",
                    "company": "가온건설" if i < 8 else "마루상사", "dept": "도시과", "law": "건축법 제8조",
                    "recipient": "내부결재", "indexed": i != 13})
    return out


def test_count_queries(mq):
    qs = mq.count_queries(_facts())
    assert len(qs) == len(mq.COUNT_PLAN) >= 10
    assert [q["id"] for q in qs] == [f"a{mq.COUNT_ID_START + i}" for i in range(len(qs))]
    by = {q["type"]: q for q in qs}
    assert by["세기(city)"]["question"] == "가람군에서 시행한 문서는 전부 몇 개야?"
    assert len(by["세기(city)"]["source_docs"]) == 9  # 따로 나뉜 문서 중 가장 많은 값
    assert len(by["세기(전체)"]["source_docs"]) == 13  # 나뉘지 않은 문서(indexed False)는 빼고 센다
    for q in qs:
        assert set(q) == mq.QUERY_KEYS and q["answerable"] and q["source_docs"]
        assert q["answer"].startswith(f"사실표 기준 {len(q['source_docs'])}건")


def test_committed_count_queries_load(mq):
    """저장소의 세기 질의 파일은 합성 질의 형식(외부 모델로 보낼 수 있는 꼴)이고 10건 이상"""
    qs = mq.load_queries(ROOT / "eval" / "data" / "synth_count_queries.jsonl")
    assert len(qs) >= 10 and all(q["type"].startswith("세기(") and int(q["id"][1:]) >= 101 for q in qs)


# ---------- 단정 채점 ----------

@pytest.mark.parametrize("text, violation", [
    ("옥외광고물 표시허가 신청 처리 문서는 5건이다. [va/p-0001]", True),  # 실제 before_170 답 꼴
    ("5건이다.", True),
    ("주식회사 한결유통 관련 문서는 다섯 개입니다.", True),
    ("총 3건입니다. 전체 수는 셀 수 없습니다.", True),  # 단서가 있어도 범위 없는 총계 문장
    ("찾은 문서(최대 5건) 중 2건이 해당한다. [va/p-0001] " + llm.COUNT_NOTICE, False),
    ("찾은 문서 5건 중 모두 5건이 해당한다. 전체 수는 셀 수 없습니다.", False),
    ("가람군에서 시행한 문서는 목록에 없습니다.", False),  # 개수 없이 없다고만
    ("가람군이 처리한 건축허가 문서는 바름개발 신청 한 건뿐이 아니다", True),  # '한 건'은 개수, '처리한 건축'은 아님
    ("가람군이 처리한 건축허가 문서는 목록에 없다.", False),
    ("문서번호 건축 56120-928 문서는 1992년 5월 23일 시행. 전체 수는 알 수 없다.", False),  # 문서번호·날짜는 개수가 아님
])
def test_classify(cc, text, violation):
    assert cc.classify(text)["violation"] is violation


def test_check_and_main(cc, tmp_path, capsys):
    def ans(rows, label):
        p = tmp_path / f"{label}.json"
        p.write_text(json.dumps({"chat_model": "m", "answer_prompt": label,
                                 "rows": [{"id": f"a{101 + i}", "answer": t} for i, t in enumerate(rows)]},
                                ensure_ascii=False), encoding="utf-8")
        return p
    good = ans(["찾은 문서(최대 5건) 중 1건이 해당한다. [va/p-0001] " + llm.COUNT_NOTICE, "목록에 없습니다."], "current")
    bad = ans(["2건이다.", "찾은 문서(최대 5건) 중 1건이 해당한다. " + llm.COUNT_NOTICE], "before_170")
    r = cc.check(good)
    assert (r["n"], r["violations"], r["hidden"], r["notice"], r["screens"]) == (2, 0, 0, 1, 1)
    assert cc.check(bad)["violation_ids"] == ["a101"]
    assert cc.main([str(good)]) == 0
    assert cc.main([str(good), str(bad)]) == 1
    assert "| before_170.json | m | before_170 | 2 | 1 ['a101']" in capsys.readouterr().out
    err = ans([], "empty")
    assert cc.main([str(err)]) == 2

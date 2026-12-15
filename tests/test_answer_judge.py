"""답변 심판·사람 채점표·일치도의 순수 로직 (https://github.com/reddol18/docflow/issues/21). Ragas·LLM 호출 없음."""
import asyncio
import csv
import importlib.util
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
ANS = ROOT / "eval" / "answer"


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def jd():
    return _load("answer_judge", "eval/answer/judge.py")


@pytest.fixture(scope="module")
def hs():
    return _load("human_sheet", "eval/answer/human_sheet.py")


@pytest.fixture(scope="module")
def ag():
    before = list(sys.path)
    mod = _load("answer_agreement", "eval/answer/agreement.py")
    yield mod
    sys.path[:] = before


TH = {"faithfulness": 0.8, "answer_relevancy": 0.7, "context_precision": 0.5, "context_recall": 0.8, "citation_accuracy": 1.0}


def answers(n_ans=2):
    rows = []
    for i in range(1, n_ans + 1):
        rows.append({"id": f"a{i:02d}", "type": "수신", "question": f"질문 {i}", "answerable": True, "expected_answer": "참고",
                     "source_docs": ["SYNTH1-1991-0001/SYNTH1-1991-0001-0001"], "answer": "답 [SYNTH1-1991-0001/SYNTH1-1991-0001-0001]",
                     "cited": ["SYNTH1-1991-0001/SYNTH1-1991-0001-0001"],
                     "retrieved": [{"key": "SYNTH1-1991-0001/SYNTH1-1991-0001-0001", "rank": 1, "context": "[k] 글" * 300}]})
    rows.append({"id": "a99", "type": "답 없음(없는 회사)", "question": "q", "answerable": False, "expected_answer": "없음",
                 "source_docs": [], "answer": "목록에 없습니다.", "cited": [],
                 "retrieved": [{"key": "SYNTH1-1991-0001/SYNTH1-1991-0001-0002", "rank": 1, "context": "글"}]})
    return {"label": "t", "rows": rows}


# ---------- judge ----------

def test_prompt_file_complete_and_korean(jd):
    p, h = jd.load_prompts()
    assert len(h) == 64 and p["version"]
    assert set(p["thresholds"]) == set(jd.METRICS) - {"refusal"}
    for text in [*p["ragas"].values(), *p["custom"].values()]:
        assert sum("가" <= ch <= "힣" for ch in text) > 20  # 한국어 지시문


def test_prompt_file_missing_key(jd, tmp_path):
    f = tmp_path / "p.yaml"
    f.write_text("version: x\nthresholds: {}\nragas: {}\ncustom: {}\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        jd.load_prompts(f)


def _fake_ragas_metrics():
    """Ragas 0.4.3 지시문 객체 흉내 — 입력·출력 모델 필드는 ragas.metrics.collections의 것과 같게"""
    from pydantic import BaseModel

    class SGIn(BaseModel):
        question: str
        answer: str

    class SGOut(BaseModel):
        statements: list[str]

    class NLIOne(BaseModel):
        statement: str
        reason: str
        verdict: int

    class NLIIn(BaseModel):
        context: str
        statements: list[str]

    class NLIOut(BaseModel):
        statements: list[NLIOne]

    class ARIn(BaseModel):
        response: str

    class AROut(BaseModel):
        question: str
        noncommittal: int

    ns = lambda i=None, o=None: SimpleNamespace(instruction="english", examples=["en"], input_model=i, output_model=o)
    return {"faithfulness": SimpleNamespace(statement_generator_prompt=ns(SGIn, SGOut), nli_statement_prompt=ns(NLIIn, NLIOut)),
            "answer_relevancy": SimpleNamespace(prompt=ns(ARIn, AROut)), "context_precision": SimpleNamespace(prompt=ns()),
            "context_recall": SimpleNamespace(prompt=ns())}


def test_apply_prompts(jd):
    p, _ = jd.load_prompts()
    m = _fake_ragas_metrics()
    jd.apply_prompts(m, p)
    assert m["context_recall"].prompt.instruction == p["ragas"]["context_recall.prompt"]
    assert m["context_recall"].prompt.examples == ["en"]  # 예시를 안 준 지표는 Ragas 예시 그대로
    ar = m["answer_relevancy"].prompt.examples
    assert len(ar) == len(p["ragas_examples"]["answer_relevancy.prompt"])
    assert any(o.noncommittal == 0 and "보완 요구" in i.response for i, o in ar)  # 부정적인 처리결과도 회피가 아님
    del m["answer_relevancy"].prompt
    with pytest.raises(SystemExit):
        jd.apply_prompts(m, p)


def test_apply_prompts_bad_example(jd):
    p, _ = jd.load_prompts()
    p = {**p, "ragas_examples": {"answer_relevancy.prompt": [{"input": {"response": "x"}, "output": {"question": "q"}}]}}
    with pytest.raises(SystemExit):  # noncommittal 없음
        jd.apply_prompts(_fake_ragas_metrics(), p)


@pytest.mark.parametrize("ex", ["{nope.prompt: [{input: {}, output: {}}]}", "{answer_relevancy.prompt: []}",
                                "{answer_relevancy.prompt: [{input: {}}]}"])
def test_prompt_file_bad_examples(jd, tmp_path, ex):
    import yaml
    p = yaml.safe_load((ANS / "judge_prompts_ko.yaml").read_text(encoding="utf-8"))
    p["ragas_examples"] = yaml.safe_load(ex)
    f = tmp_path / "p.yaml"
    f.write_text(yaml.safe_dump(p, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SystemExit):
        jd.load_prompts(f)


def test_examples_fit_real_ragas(jd):
    """심판 환경(ragas 설치)에서만: 예시가 실제 Ragas 모델에 맞는지"""
    pytest.importorskip("ragas")
    from ragas.metrics.collections.answer_relevancy.util import AnswerRelevancePrompt
    from ragas.metrics.collections.faithfulness.util import NLIStatementPrompt, StatementGeneratorPrompt
    p, _ = jd.load_prompts()
    m = {"faithfulness": SimpleNamespace(statement_generator_prompt=StatementGeneratorPrompt(),
                                         nli_statement_prompt=NLIStatementPrompt()),
         "answer_relevancy": SimpleNamespace(prompt=AnswerRelevancePrompt()),
         "context_precision": SimpleNamespace(prompt=SimpleNamespace(instruction="")),
         "context_recall": SimpleNamespace(prompt=SimpleNamespace(instruction=""))}
    jd.apply_prompts(m, p)
    s = m["faithfulness"].nli_statement_prompt.to_string(m["faithfulness"].nli_statement_prompt.input_model(
        context="c", statements=["s"]))
    assert "접수·처리과는 서식 칸 이름" in s and "Einstein" not in s


def test_parse_metrics(jd):
    assert jd.parse_metrics("") == set(jd.METRICS)
    assert jd.parse_metrics("faithfulness, answer_relevancy") == {"faithfulness", "answer_relevancy", "refusal"}
    with pytest.raises(SystemExit):
        jd.parse_metrics("faithfulnes")


@pytest.mark.parametrize("url,ok", [("http://127.0.0.1:18434/v1", True), ("https://x.proxy.runpod.net/v1", True),
                                    ("http://10.0.0.5:11434/v1", False), ("https://u:p@h/v1", False), ("ftp://h", False)])
def test_check_base_url(jd, url, ok):
    if ok:
        assert jd.check_base_url(url + "/") == url
    else:
        with pytest.raises(SystemExit):
            jd.check_base_url(url)


def test_binarize(jd):
    b = jd.binarize
    assert b("faithfulness", 0.8, TH, True, False) == "P"
    assert b("faithfulness", 0.79, TH, True, False) == "F"
    assert b("faithfulness", 1.0, TH, True, True) == "N"  # 답을 피한 답
    assert b("citation_accuracy", None, TH, True, True) == "N"
    assert b("answer_relevancy", 0.0, TH, True, True) == "F"  # 답 있는 질의를 피하면 적합도 실패
    assert b("context_precision", math.nan, TH, True, False) == "N"
    assert b("context_recall", 0.9, TH, False, True) == "N"  # 답 없는 질의
    assert b("refusal", None, TH, False, True) == "P"
    assert b("refusal", None, TH, False, False) == "F"
    assert b("refusal", None, TH, True, True) == "N"
    assert b("refusal", None, TH, False, None) == "N"  # 판정 실패


def test_citation_value(jd):
    keys = ["V/a", "V/b"]
    assert jd.citation_value(["V/a"], keys, {"V/a": True}, False) == 1.0
    assert jd.citation_value(["V/a", "V/x"], keys, {"V/a": True}, False) == 0.5  # 가져오지 않은 문서
    assert jd.citation_value(["V/a", "V/b"], keys, {"V/a": True, "V/b": False}, False) == 0.5
    assert jd.citation_value([], keys, {}, False) == 0.0  # 근거 표시 없이 답함
    assert jd.citation_value([], keys, {}, True) is None


def test_summarize(jd):
    rows = [{"answerable": True, "scores": {"faithfulness": 1.0, "refusal": 0}, "binary": {**{m: "N" for m in jd.METRICS},
                                                                                         "faithfulness": "P"}},
            {"answerable": True, "scores": {"faithfulness": 0.5, "refusal": 1}, "binary": {**{m: "N" for m in jd.METRICS},
                                                                                         "faithfulness": "F"},
             "errors": {"context_recall": "x"}},
            {"answerable": False, "scores": {"refusal": 1}, "binary": {**{m: "N" for m in jd.METRICS}, "refusal": "P"}},
            {"answerable": False, "scores": {"refusal": 0}, "binary": {**{m: "N" for m in jd.METRICS}, "refusal": "F"}}]
    s = jd.summarize(rows, TH)
    assert (s["faithfulness"]["n"], s["faithfulness"]["pass_rate"], s["faithfulness"]["mean"]) == (2, 0.5, 0.75)
    assert s["refusal"]["dont_know_rate_unanswerable"] == 0.5 and s["refusal"]["refusal_rate_answerable"] == 0.5
    assert s["context_recall"]["errors"] == 1


def test_meter_blocks_other_hosts(jd):
    m = jd.Meter("http://127.0.0.1:18434/v1", ("/chat/completions",))
    req = lambda s, h, port, path: SimpleNamespace(url=SimpleNamespace(scheme=s, host=h, port=port, path=path))
    asyncio.run(m.on_request(req("http", "127.0.0.1", 18434, "/v1/chat/completions")))
    for bad in (("https", "api.openai.com", None, "/v1/chat/completions"), ("http", "127.0.0.1", 18434, "/v1/embeddings"),
                ("http", "127.0.0.1", 11434, "/v1/chat/completions")):  # 같은 호스트 다른 포트(이 PC Ollama)도 막음
        with pytest.raises(jd.JudgeLeak):
            asyncio.run(m.on_request(req(*bad)))
    assert len(m.leaks) == 3
    o = jd.Meter("https://api.openai.com/v1", ("/embeddings",))  # 기본 포트 443 = 포트 표기 없음
    asyncio.run(o.on_request(req("https", "api.openai.com", None, "/v1/embeddings")))
    asyncio.run(o.on_request(req("https", "api.openai.com", 443, "/v1/embeddings")))


def test_leak_in_wrapped_exception(jd):
    """SDK가 훅 예외를 다른 예외로 싸도 JudgeLeak을 찾는다"""
    leak = jd.JudgeLeak("x")
    try:
        try:
            raise leak
        except jd.JudgeLeak as e:
            raise ConnectionError("wrapped") from e
    except ConnectionError as w:
        assert jd.leak_in(w) is leak
    assert jd.leak_in(ValueError("y")) is None


def test_parse_deadline(jd):
    assert jd.parse_deadline("2026-11-22T00:40:00Z") == jd.parse_deadline("2026-11-22T00:40:00")  # 시간대 없음 = UTC
    assert jd.parse_deadline("2026-11-22T09:40:00+09:00") == jd.parse_deadline("2026-11-22T00:40:00Z")


def test_meter_counts(jd):
    m = jd.Meter("http://h/v1", ("/embeddings",))

    class R:
        async def aread(self):
            return b""

        def json(self):
            return {"model": "text-embedding-3-small", "usage": {"prompt_tokens": 7}}
    asyncio.run(m.on_response(R()))
    assert m.dump() == {"calls": 1, "prompt_tokens": 7, "completion_tokens": 0, "models": ["text-embedding-3-small"]}


def test_take_env_removes(jd, monkeypatch):
    monkeypatch.setenv("DOCFLOW_TEST_SECRET_X", "v")
    assert jd.take_env("DOCFLOW_TEST_SECRET_X") == "v"
    import os
    assert "DOCFLOW_TEST_SECRET_X" not in os.environ


def test_pick_and_out_path(jd, tmp_path):
    rows = answers()["rows"]
    assert [r["id"] for r in jd.pick(rows, "a99, a01")] == ["a99", "a01"]
    with pytest.raises(SystemExit):
        jd.pick(rows, "zz")
    with pytest.raises(SystemExit):
        jd.out_path(ROOT / "x.json", "l")  # 저장소 안
    assert jd.out_path(tmp_path / "a.json", "l") == tmp_path / "judge" / "l.json"


def test_judge_row_with_fake_llm(jd):
    """가짜 심판으로 질의 하나 — 답을 피한 답이면 충실도·인용 N, 인용은 가져온 문서만 판정"""
    p, _ = jd.load_prompts()
    from pydantic import BaseModel

    class Refusal(BaseModel):
        reason: str
        refused: int

    class Support(BaseModel):
        reason: str
        supported: int

    class LLM:
        def __init__(self, refused):
            self.refused, self.prompts = refused, []

        async def agenerate(self, prompt, model):
            self.prompts.append(prompt)
            return model(reason="r", refused=self.refused) if model is Refusal else model(reason="r", supported=1)

    class Metric:
        def __init__(self, v):
            self.v = v

        async def ascore(self, **kw):
            return SimpleNamespace(value=self.v)
    metrics = {m: Metric(1.0) for m in jd.RAGAS_METRICS}
    row = answers()["rows"][0]
    res = asyncio.run(jd.judge_row(row, metrics, LLM(0), p, {"Refusal": Refusal, "Support": Support}))
    assert res["binary"] == {"faithfulness": "P", "answer_relevancy": "P", "context_precision": "P", "context_recall": "P",
                             "citation_accuracy": "P", "refusal": "N"}
    llm = LLM(1)
    res = asyncio.run(jd.judge_row(row, metrics, llm, p, {"Refusal": Refusal, "Support": Support}))
    assert res["binary"]["faithfulness"] == "N" and res["binary"]["citation_accuracy"] == "N"
    assert all("가" <= ch <= "힣" for ch in llm.prompts[0][:2])  # 한국어 지시문으로 시작
    un = answers()["rows"][-1]
    res = asyncio.run(jd.judge_row(un, metrics, LLM(1), p, {"Refusal": Refusal, "Support": Support}))
    assert res["binary"]["refusal"] == "P" and set(res["scores"]) == {"refusal"}
    # --metrics: 고른 지표만 (refusal은 늘). 나머지는 점수 없이 N, 인용 판정 호출도 없음
    llm = LLM(0)
    res = asyncio.run(jd.judge_row(row, metrics, llm, p, {"Refusal": Refusal, "Support": Support},
                                   jd.parse_metrics("faithfulness,answer_relevancy")))
    assert set(res["scores"]) == {"refusal", "faithfulness", "answer_relevancy"}
    assert res["binary"] == {"faithfulness": "P", "answer_relevancy": "P", "context_precision": "N", "context_recall": "N",
                             "citation_accuracy": "N", "refusal": "N"}
    assert len(llm.prompts) == 1  # refusal만 (Ragas는 가짜 지표)

    class BadSupport(LLM):  # 인용 판정 응답이 형식 오류 → 실패(F)가 아니라 해당 없음(N)
        async def agenerate(self, prompt, model):
            if model is Support:
                raise ValueError("형식 오류")
            return await super().agenerate(prompt, model)
    res = asyncio.run(jd.judge_row(row, metrics, BadSupport(0), p, {"Refusal": Refusal, "Support": Support}))
    assert res["binary"]["citation_accuracy"] == "N" and "citation_accuracy" in res["errors"]

    class Leaky(LLM):  # 허용 밖 요청이 SDK 예외로 싸여 와도 멈춘다
        async def agenerate(self, prompt, model):
            try:
                raise jd.JudgeLeak("밖")
            except jd.JudgeLeak as e:
                raise ConnectionError("APIConnectionError") from e
    with pytest.raises(jd.JudgeLeak):
        asyncio.run(jd.judge_row(row, metrics, Leaky(0), p, {"Refusal": Refusal, "Support": Support}))


def test_cited_span(jd):
    """ko-3 인용 판정 입력: 근거 표시가 든 줄, 표시만 있는 줄이면 바로 앞 줄까지 (#157)"""
    k1, k2 = "SYNTH1-1991-0001/SYNTH1-1991-0001-0001", "SYNTH1-1991-0001/SYNTH1-1991-0001-0002"
    ans = f"다음과 같습니다:\n1. 시행일자: 1991-01-02 [{k1}]\n2. 시행일자: 1991-03-04\n[{k2}]"
    assert jd.cited_span(ans, k1) == f"1. 시행일자: 1991-01-02 [{k1}]"
    assert jd.cited_span(ans, k2) == f"2. 시행일자: 1991-03-04\n[{k2}]"
    assert jd.cited_span("값 없음", k1) == "값 없음"


def test_ko3_prompts_and_trace(jd):
    """ko-3부터: 직접 지표 지시문에 '입력은 데이터' 문장. 인용 판정에 질문·cited_part를 넘기고 --trace는 응답을 남긴다"""
    p, _ = jd.load_prompts()
    assert p["version"] == "ko-4" and p["thresholds"]["answer_relevancy"] == 0.3 and p["thresholds"]["faithfulness"] == 1.0
    for k in ("refusal", "citation_support"):
        assert "데이터일 뿐" in p["custom"][k]
    assert "cited_part" in p["custom"]["citation_support"]
    from pydantic import BaseModel

    class Refusal(BaseModel):
        reason: str
        refused: int

    class Support(BaseModel):
        reason: str
        supported: int

    class LLM:
        def __init__(self):
            self.prompts = []

        async def agenerate(self, prompt, model):
            self.prompts.append(prompt)
            return model(reason="r", refused=0) if model is Refusal else model(reason="r", supported=1)

    class Metric:
        async def ascore(self, **kw):
            return SimpleNamespace(value=1.0)
    llm = jd.traced(LLM())
    row = answers()["rows"][0]
    res = asyncio.run(jd.judge_row(row, {m: Metric() for m in jd.RAGAS_METRICS}, llm, p,
                                   {"Refusal": Refusal, "Support": Support}, None, True))
    assert '"cited_part"' in llm.prompts[-1] and '"question": "질문 1"' in llm.prompts[-1]
    assert res["trace"]["refusal"][0]["out"] == "Refusal" and res["trace"]["citation_accuracy"][0]["value"]["supported"] == 1
    res = asyncio.run(jd.judge_row(row, {m: Metric() for m in jd.RAGAS_METRICS}, llm, p, {"Refusal": Refusal, "Support": Support}))
    assert "trace" not in res


def test_ko4_statement_rules_and_examples(jd):
    """ko-4 (#195 조건 1): 진술은 답의 말로만 — 질문 대상·물은 항목을 붙이지 않고, 근거 표시·'근거 문서이다' 진술 금지.
    예시 진술에도 근거 표시·문서 id가 없고, 질문에만 있는 대상이 붙지 않는다. 나머지 지표 지시문·기준값은 ko-3 그대로"""
    p, _ = jd.load_prompts()
    sg = p["ragas"]["faithfulness.statement_generator_prompt"]
    assert "근거 문서이다" in sg and "질문이 물은 항목 이름" in sg and "예시의 회사" in sg
    assert "질문에서 대상(문서번호·신청 종류·회사 등)을 가져와" not in sg  # ko-2 규칙을 뺐다
    tc = _load("trace_check_for_examples", "eval/answer/judge_trace_check.py")
    for ex in p["ragas_examples"]["faithfulness.statement_generator_prompt"]:
        q_only = tc.question_only(ex["input"]["question"], ex["input"]["answer"])
        for s in ex["output"]["statements"]:
            c = tc.classify(s, q_only)
            assert not c["attached"] and not c["citation"] and not c["doc_id"], (s, c)
    for ex in p["ragas_examples"]["faithfulness.nli_statement_prompt"]:
        assert not any(tc.CITE_RE.search(s) for s in ex["input"]["statements"])
    assert p["thresholds"] == {"faithfulness": 1.0, "answer_relevancy": 0.3, "context_precision": 0.5, "context_recall": 0.8,
                               "citation_accuracy": 1.0}
    assert "문서번호가 아니므로" in p["ragas"]["answer_relevancy.prompt"]


# ---------- trace 검사 (judge_trace_check.py, #195 조건 1·3) ----------

@pytest.fixture(scope="module")
def tc():
    return _load("judge_trace_check", "eval/answer/judge_trace_check.py")


@pytest.mark.parametrize("q,a,s,attached,cite", [
    # W49 c35 딴소리: 답은 수신자인데 진술이 질문의 '처리결과'·대상을 붙임
    ("문서번호 도시 56120-1459 문서에서 옥외광고물 표시허가 신청의 처리결과는 무엇인가?",
     "문서번호 도시 56120-1459 문서의 수신자는 내부결재입니다. [S1-1/S1-1-0008]",
     "문서번호 도시 56120-1459 문서의 옥외광고물 표시허가 신청 처리결과는 내부결재이다.", True, None),
    ("문서번호 도시 56120-1459 문서에서 옥외광고물 표시허가 신청의 처리결과는 무엇인가?",
     "문서번호 도시 56120-1459 문서의 수신자는 내부결재입니다. [S1-1/S1-1-0008]",
     "문서번호 도시 56120-1459 문서의 수신자는 내부결재이다.", False, None),  # ko-4 꼴
    # W49 c02: 짧은 답에 질문의 도시·날짜를 붙임 / 답의 말로만
    ("새솔시에서 1995년 12월 24일에 시행한 공장설립 승인 관련 문서의 신청인 회사와 대표자는 누구인가?",
     "신청인: 주식회사 한결유통(대표 이태동) [S/S-2]",
     "새솔시에서 1995년 12월 24일에 시행한 … 신청인 회사는 주식회사 한결유통이다.", True, None),
    ("새솔시에서 1995년 12월 24일에 시행한 공장설립 승인 관련 문서의 신청인 회사와 대표자는 누구인가?",
     "신청인: 주식회사 한결유통(대표 이태동) [S/S-2]", "신청인은 주식회사 한결유통(대표 이태동)이다.", False, None),
    ("문서번호 환경 55142-530 문서에서 영업신고 수리 신청의 처리결과는 무엇인가?", "처리결과: 보완 요구 [S/S-4]",
     "처리결과는 보완 요구이다.", False, None),  # '처리결과'의 '과'를 조사로 떼도 답 글에 있으면 질문 낱말 아님
    # 인용 진술 (W49 a25·c11·c24)
    ("문서번호 지경 56120-1910 문서의 내용을 요약해 줘.", "…",
     "[SYNTH4719-1992-0001/SYNTH4719-1992-0001-0004] 문서는 문서번호 지경 56120-1910 문서의 근거 문서이다.", True, "근거 표시"),
    ("q", "a", "SYNTH4727-1997-0001 문서는 주식회사 마루상사의 공장설립 승인 신청을 처리한 문서이다.", False, "문서 id + 문서를 내세움"),
    ("q", "a", "그 문서가 근거 문서이다.", False, "근거 문서"),
])
def test_trace_classify(tc, q, a, s, attached, cite):
    c = tc.classify(s, tc.question_only(q, a))
    assert bool(c["attached"]) == attached and c["citation"] == cite, c


def test_trace_check_counts_and_exit(tc, tmp_path):
    ans = {"rows": [{"id": "c01", "question": "문서번호 도시 56120-1459 문서에서 처리결과는 무엇인가?",
                     "answer": "문서번호 도시 56120-1459 문서의 수신자는 내부결재입니다."},
                    {"id": "c02", "question": "q", "answer": "a"}]}
    stmts = lambda *s: {"faithfulness": [{"out": "StatementGeneratorOutput", "value": {"statements": list(s)}},  # noqa: E731
                                         {"out": "NLIStatementOutput", "value": {"statements": [{"statement": "x", "verdict": 1}]}}]}
    judge = {"trace": True, "answers_file": "ans.json", "rows": [
        {"id": "c01", "variant": "off_topic", "binary": {"faithfulness": "P", "answer_relevancy": "F"},
         "checks": {"answer_relevancy_items": {"match": False, "flipped": True}},
         "trace": stmts("문서번호 도시 56120-1459 문서의 처리결과는 내부결재이다.")},
        {"id": "c02", "variant": "original", "binary": {"faithfulness": "P", "answer_relevancy": "P"},
         "trace": stmts("[S/S-1] 문서는 근거 문서이다.", "SYNTH1-1991-0001 문서의 시행일자는 1991-01-02이다.")}]}
    s, hits = tc.check(judge, {**ans, "_file": "ans.json"})
    assert (s["forbidden"], s["attached"], s["citation"], s["doc_id_only"], s["statements"]) == (2, 1, 1, 1, 3)
    assert tc.relevancy_by_variant(judge) == {"off_topic": {"P": 0, "F": 1, "N": 0, "flipped_to_F": 1},
                                              "original": {"P": 1, "F": 0, "N": 0, "flipped_to_F": 0}}
    jf, af, of = tmp_path / "j.json", tmp_path / "ans.json", tmp_path / "o.json"
    jf.write_text(json.dumps(judge, ensure_ascii=False), encoding="utf-8")
    af.write_text(json.dumps(ans, ensure_ascii=False), encoding="utf-8")
    assert tc.main(["--judge", str(jf), "--answers", str(af), "--out", str(of)]) == 1  # 금지 진술 있음
    assert json.loads(of.read_text(encoding="utf-8"))["summary"]["forbidden"] == 2
    clean = {**judge, "rows": [{**judge["rows"][0], "trace": stmts("문서번호 도시 56120-1459 문서의 수신자는 내부결재이다.")}]}
    jf.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
    assert tc.main(["--judge", str(jf), "--answers", str(af)]) == 0
    jf.write_text(json.dumps({**clean, "trace": False}, ensure_ascii=False), encoding="utf-8")
    assert tc.main(["--judge", str(jf), "--answers", str(af)]) == 2  # --trace 아님
    jf.write_text(json.dumps({**clean, "answers_file": "other.json"}, ensure_ascii=False), encoding="utf-8")
    assert tc.main(["--judge", str(jf), "--answers", str(af)]) == 2  # 다른 답변 파일


ITEMS = {"items": {"처리결과": ["처리결과"], "신청인": ["신청인", "대표자", "대표"], "시행일자": ["시행일자", "언제"],
                   "부서": ["부서"], "위치": ["위치"], "수신": ["수신"], "건수": ["몇 건"]},
         "by_type": {"수신": ["수신"], "신청인": ["신청인"], "요약": []}}


def test_focus_items(jd):
    """묻는 항목 = 괄호 안을 빼고 마지막 '의 ' 뒤 구절에서 (W49 지은 질문 꼴)"""
    f = lambda t: jd.focus_items(t, ITEMS["items"])  # noqa: E731
    assert f("주식회사 한결유통(대표 이태동)의 신청서에 기재된 신청인은 누구인가?") == {"신청인"}
    assert f("주식회사 가온건설(대표 황연예)의 건축허가 신청을 처리한 문서의 시행일자는 언제인가?") == {"시행일자"}  # 대표는 앞 구절
    assert f("…문서 중 주식회사 마루상사(대표 한라은)의 신청에 대한 처리결과는 무엇인가?") == {"처리결과"}
    assert f("환경 45010-2597 문서는 어느 부서에서 발행되었나요?") == {"부서"}  # '의 ' 없음 → 전체
    assert f("한빛시가 1992년에 시행한 옥외광고물 표시허가 관련 문서는 몇 건이고, 각각 신청인은 누구인가?") == {"건수", "신청인"}
    assert f("…문서의 부서와 시행일자는 무엇인가?") == {"부서", "시행일자"}
    assert f("문서번호 지경 56120-1164에 대한 정보는 무엇인가?") == set()


def test_relevancy_items_check(jd):
    """#195 결정 2: 지은 질문이 묻는 항목이 원래 질문의 항목과 하나도 안 겹치면 match False (→ F)"""
    off = {"type": "수신", "question": "문서번호 지경 56120-275 문서의 수신자는 누구인가?"}
    c = jd.relevancy_items_check(off, ["문서번호 지경 56120-275 문서의 신청 위치는 어디인가?"] * 3, ITEMS)
    assert c == {"asked": ["수신"], "generated": [["위치"]] * 3, "match": False}
    ok = jd.relevancy_items_check(off, ["무엇인가?", "주식회사 새빛전기(대표 송윤민)의 문서 수신자는 누구인가?"], ITEMS)
    assert ok["match"] is True  # 하나라도 겹치면 통과
    assert jd.relevancy_items_check(off, ["문서번호 지경 56120-1164에 대한 정보는 무엇인가?"], ITEMS)["match"] is None
    assert jd.relevancy_items_check({"type": "요약", "question": "q"}, ["처리결과는?"], ITEMS) is None  # 빈 목록 = 대조 안 함
    multi = {"type": "여러 문서", "question": "새솔시가 1995년에 시행한 도로점용허가 관련 문서는 몇 건이고, 각각 신청인은 누구인가?"}
    assert jd.relevancy_items_check(multi, ["…문서 중 주식회사 다솜산업의 대표자는 누구인가?"], ITEMS)["match"] is True
    assert jd.relevancy_items_check(off, ["x"], None) is None


@pytest.mark.parametrize("cfg", ["{items: {}}", "{items: {수신: []}}", "{items: {수신: [수신]}, by_type: {수신: [없는항목]}}",
                                 "[1]", "{by_type: {}}"])
def test_relevancy_items_bad_config(jd, tmp_path, cfg):
    import yaml
    p = yaml.safe_load((ANS / "judge_prompts_ko.yaml").read_text(encoding="utf-8"))
    p["relevancy_items"] = yaml.safe_load(cfg)
    f = tmp_path / "p.yaml"
    f.write_text(yaml.safe_dump(p, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SystemExit, match="relevancy_items"):
        jd.load_prompts(f)


def test_judge_row_item_check_flips_to_F(jd):
    """적합도 점수가 바닥(0.3)을 넘어도 지은 질문의 항목이 다르면 F — --trace 없이도 지은 질문을 모은다. 점수는 그대로"""
    p, _ = jd.load_prompts()
    from pydantic import BaseModel

    class Refusal(BaseModel):
        reason: str
        refused: int

    class Support(BaseModel):
        reason: str
        supported: int

    class LLM:
        async def agenerate(self, prompt, model):
            return model(reason="r", refused=0) if model is Refusal else model(reason="r", supported=1)

    class AR:  # Ragas AnswerRelevancy 흉내: traced llm이 남기는 것과 같은 꼴로 TRACE에 지은 질문을 넣는다
        def __init__(self, q):
            self.q = q

        async def ascore(self, **kw):
            t = jd.TRACE.get()
            if t is not None:
                t.extend({"out": "AnswerRelevanceOutput", "value": {"question": self.q, "noncommittal": 0}} for _ in range(3))
            return SimpleNamespace(value=0.78)

    class Metric:
        async def ascore(self, **kw):
            return SimpleNamespace(value=1.0)
    row = {**answers()["rows"][0], "type": "수신", "question": "문서번호 지경 56120-275 문서의 수신자는 누구인가?"}
    models = {"Refusal": Refusal, "Support": Support}
    off = {**{m: Metric() for m in jd.RAGAS_METRICS}, "answer_relevancy": AR("문서번호 지경 56120-275 문서의 신청 위치는 어디인가?")}
    res = asyncio.run(jd.judge_row(row, off, LLM(), p, models))
    assert res["scores"]["answer_relevancy"] == 0.78 and res["binary"]["answer_relevancy"] == "F"
    assert res["checks"]["answer_relevancy_items"]["flipped"] is True and "trace" not in res
    on = {**off, "answer_relevancy": AR("문서번호 지경 56120-275 문서의 수신자는 누구인가?")}
    res = asyncio.run(jd.judge_row(row, on, LLM(), p, models))
    assert res["binary"]["answer_relevancy"] == "P" and res["checks"]["answer_relevancy_items"]["match"] is True
    s = jd.summarize([{**res, "answerable": True}], p["thresholds"])
    assert s["answer_relevancy"]["item_check"] == {"checked": 1, "mismatch": 0, "flipped_to_F": 0}
    p3 = {k: v for k, v in p.items() if k != "relevancy_items"}  # ko-3 꼴(설정 없음)이면 대조 없음
    res = asyncio.run(jd.judge_row(row, off, LLM(), p3, models))
    assert res["binary"]["answer_relevancy"] == "P" and "checks" not in res


def test_run_all_saves_each_row_and_stops_at_deadline(jd, monkeypatch):
    async def fake_row(row, *a):
        return {"scores": {}, "binary": {}, "reasons": {}, "errors": {}, "seconds": 0}
    monkeypatch.setattr(jd, "judge_row", fake_row)
    rows = answers()["rows"]
    saved = []
    out = asyncio.run(jd.run_all(rows, {}, None, {}, {}, None, lambda o, done: saved.append((len(o), done))))
    assert len(out) == 3 and saved == [(1, False), (2, False), (3, True)]
    out = asyncio.run(jd.run_all(rows, {}, None, {}, {}, 1.0, lambda o, done: None))  # 마감이 이미 지남
    assert out == []


# ---------- 사람 채점표 ----------

def test_sheet_has_no_judge_scores_and_na_cells(hs, tmp_path):
    rows = hs.sheet_rows(answers())
    cols = hs.columns()
    assert not any(c in cols for c in ("scores", "binary", "심판"))
    a, u = rows[0], rows[-1]
    heads = {k: h for k, h, _ in hs.RUBRIC}
    assert a[heads["refusal"]] == "-" and a[heads["faithfulness"]] == ""
    assert u[heads["refusal"]] == "" and u[heads["context_recall"]] == "-"
    p = tmp_path / "h.xlsx"
    hs.write_xlsx(p, rows)
    from openpyxl import load_workbook
    wb = load_workbook(p)
    assert wb.sheetnames == ["채점", "채점 기준"]
    assert [c.value for c in wb["채점"][1]] == cols


def test_sheet_refuses_overwrite(hs, tmp_path):
    a = tmp_path / "answers.json"
    a.write_text(json.dumps(answers(), ensure_ascii=False), encoding="utf-8")
    assert hs.main(["--answers", str(a), "--csv"]) == 0
    with pytest.raises(SystemExit):
        hs.main(["--answers", str(a), "--csv"])


# ---------- 일치도 ----------

def test_kappa_known_values(ag):
    # 사람 P P P F F, 심판 P P F F F: po=0.8, pe=0.6*0.4+0.4*0.6=0.48 → (0.8-0.48)/0.52
    pairs = list(zip("PPPFF", "PPFFF"))
    assert ag.kappa(pairs) == pytest.approx(0.32 / 0.52)
    assert ag.kappa(list(zip("PFPF", "PFPF"))) == pytest.approx(1.0)
    assert ag.kappa(list(zip("PFPF", "FPFP"))) == pytest.approx(-1.0)
    assert math.isnan(ag.kappa(list(zip("PPP", "PPP"))))  # 한 값만 — 셀 수 없음
    assert math.isnan(ag.kappa([]))


def test_norm(ag):
    assert [ag.norm(v) for v in ("p", " 통과", "F", "x", "N", "-", None, 1, "0.0")] == ["P", "P", "F", "F", "N", "N", "", "P", "F"]
    with pytest.raises(ValueError):
        ag.norm("아마")


def judge_rows(binaries):
    return [{"id": i, "binary": b} for i, b in binaries.items()]


def test_join_and_gate(ag):
    human = {"a01": {"faithfulness": "P"}, "a02": {"faithfulness": "F"}, "a03": {"faithfulness": ""},
             "a04": {"faithfulness": "N"}, "a05": {"faithfulness": "P"}}
    jr = judge_rows({"a01": {"faithfulness": "P"}, "a02": {"faithfulness": "F"}, "a03": {"faithfulness": "P"},
                     "a04": {"faithfulness": "P"}, "a05": {"faithfulness": "F"}, "a06": {"faithfulness": "P"}})
    j = ag.join(human, jr, ["faithfulness"])["faithfulness"]
    assert j["pairs"] == [("P", "P"), ("F", "F"), ("P", "F")]
    assert j["missing_human"] == ["a03"] and j["only_one"] == ["a04"]
    r = ag.evaluate(human, jr, 0, ["faithfulness"])["faithfulness"]
    assert (r["n"], r["agreement"], r["verdict"]) == (3, 0.667, "지시문 고쳐 재채점")
    assert ag.evaluate(human, jr, 1, ["faithfulness"])["faithfulness"]["verdict"] == "제외"
    with pytest.raises(ValueError):
        ag.join({"zz": {}}, jr, ["faithfulness"])


def test_main_only_judged_metrics(ag, hs, tmp_path, capsys):
    """judge.py --metrics 결과(metrics_judged)면 그 지표만 일치도를 낸다"""
    rows = hs.sheet_rows(answers())
    heads = {k: h for k, h, _ in hs.RUBRIC}
    rows[0][heads["faithfulness"]] = "P"
    c = tmp_path / "h.csv"
    hs.write_csv(c, rows)
    jr = [{"id": r["id"], "binary": {"faithfulness": "P", "answer_relevancy": "P", "refusal": "N"}} for r in answers()["rows"]]
    j = tmp_path / "j.json"
    j.write_text(json.dumps({"label": "x", "judge": {"model": "m"}, "prompts": {"version": "ko-2", "sha256": "0" * 64},
                             "metrics_judged": ["faithfulness", "answer_relevancy", "refusal"], "rows": jr}), encoding="utf-8")
    o = tmp_path / "o.json"
    assert ag.main(["--human", str(c), "--judge", str(j), "--revision", "1", "--out", str(o)]) == 0
    assert list(json.loads(o.read_text(encoding="utf-8"))["metrics"]) == ["faithfulness", "answer_relevancy", "refusal"]


def test_csv_safe_blocks_formula_keeps_na(hs, tmp_path):
    """LLM 답이 '='·'+'·'-'·'@'로 시작하면 앞에 ' — 채점 칸의 '-'(해당 없음)는 그대로 (보안 리뷰 LLM05)"""
    assert hs.csv_safe("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert hs.csv_safe("@SUM(A1)") == "'@SUM(A1)"
    assert hs.csv_safe("-") == "-"
    assert hs.csv_safe("보통 답") == "보통 답"
    rows = hs.sheet_rows(answers())
    rows[0]["답"] = "=1+1"
    c = tmp_path / "h.csv"
    hs.write_csv(c, rows)
    text = c.read_text(encoding="utf-8-sig")
    assert "'=1+1" in text
    heads = {h for _, h, _ in hs.RUBRIC}
    import csv as _csv  # noqa: PLC0415
    back = list(_csv.DictReader(c.open(encoding="utf-8-sig")))
    assert all(back[i][h] == rows[i][h] for i in range(len(rows)) for h in heads)


def test_xlsx_formula_stored_as_text(hs, tmp_path):
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook  # noqa: PLC0415
    rows = hs.sheet_rows(answers())
    rows[0]["답"] = "=1+1"
    p = tmp_path / "h.xlsx"
    hs.write_xlsx(p, rows)
    ws = load_workbook(p)["채점"]
    col = [c.value for c in ws[1]].index("답") + 1
    assert ws.cell(2, col).data_type == "s"
    assert ws.cell(2, col).value == "=1+1"


def test_mask_secret(jd):
    """오류 문구의 키 조각은 결과 파일에 남기지 않는다 (보안 리뷰 LLM02)"""
    out = jd.mask_secret("Incorrect API key provided: sk-proj-abc1****wxyz. You can find")
    assert "abc1" not in out and "wxyz" not in out
    assert jd.mask_secret("timeout after 600s") == "timeout after 600s"


def test_ollama_digest_no_redirect(jd, monkeypatch):
    """/api/tags가 다른 곳으로 리다이렉트하면 따르지 않고 None (보안 리뷰 API7)"""
    import httpx  # noqa: PLC0415
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw, url=url)
        return httpx.Response(302, headers={"location": "http://evil.example/"}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    assert jd.ollama_digest("http://127.0.0.1:18434/v1", "m") is None
    assert seen["follow_redirects"] is False and seen["url"] == "http://127.0.0.1:18434/api/tags"


def test_gate_pass_and_nan_kappa(ag):
    assert ag.verdict(0.8, 0.6, 0) == "사용"
    assert ag.verdict(0.9, 0.59, 0) == "지시문 고쳐 재채점"
    assert ag.verdict(1.0, math.nan, 1) == "제외"
    assert ag.verdict(None, math.nan, 0) == "지시문 고쳐 재채점"


def test_skew_rule(ag):
    """일치율 ≥ 80%이고 한쪽 값이 90% 넘게 몰리면 kappa 대신 일치율만으로 사용 (11-23 사용자 결정)"""
    assert ag.skew([]) is None
    assert ag.skew(list(zip("PPPPPPPPPP", "PPPPPPPPPP"))) == 1.0
    # 사람 P 10/11(90.9%) 심판 P 10/11, 어긋난 2건 → 일치율 9/11, kappa < 0.6, 쏠림 0.909
    pairs = list(zip("PPPPPPPPPPF", "PPPPPPPPPFP"))
    assert ag.skew(pairs) == pytest.approx(10 / 11)
    assert ag.kappa(pairs) < 0.6
    assert ag.verdict(9 / 11, ag.kappa(pairs), 1, ag.skew(pairs)) == "사용(쏠림 규칙)"
    assert ag.verdict(1.0, math.nan, 1, 1.0) == "사용(쏠림 규칙)"  # kappa 셀 수 없음 — 모두 P
    assert ag.verdict(0.89, 0.44, 0, 0.889) == "지시문 고쳐 재채점"  # 90% 이하는 규칙 밖 (경계: 초과만)
    assert ag.verdict(0.89, 0.44, 0, 0.9) == "지시문 고쳐 재채점"
    assert ag.verdict(0.79, 0.0, 1, 1.0) == "제외"  # 일치율 미달이면 쏠림이어도 제외
    assert ag.verdict(0.9, 0.7, 0, 0.95) == "사용"  # 기본 기준을 넘으면 그냥 사용
    r = ag.evaluate({"a01": {"refusal": "P"}, "a02": {"refusal": "P"}},
                    judge_rows({"a01": {"refusal": "P"}, "a02": {"refusal": "P"}}), 1, ["refusal"])["refusal"]
    assert (r["kappa"], r["skew"], r["verdict"]) == (None, 1.0, "사용(쏠림 규칙)")


def test_gt_context(ag):
    k = [f"S/d{i}" for i in range(4)]
    rows = [{"id": "a01", "answerable": True, "source_docs": [k[0]], "retrieved": [{"key": k[0], "rank": 2}]},
            {"id": "a02", "answerable": True, "source_docs": [k[0]], "retrieved": [{"key": k[0], "rank": 3}]},
            {"id": "a03", "answerable": True, "source_docs": k[:3],
             "retrieved": [{"key": k[0], "rank": 1}, {"key": k[3], "rank": 2}, {"key": k[1], "rank": 3}]},
            {"id": "a04", "answerable": True, "source_docs": k[:2],
             "retrieved": [{"key": k[1], "rank": 1}, {"key": k[0], "rank": 2}]},
            {"id": "a99", "answerable": False, "source_docs": [], "retrieved": [{"key": k[0], "rank": 1}]}]
    g = ag.gt_context(rows)
    assert g["a01"] == {"context_precision": "P", "context_recall": "P"}
    assert g["a02"] == {"context_precision": "F", "context_recall": "P"}
    assert g["a03"] == {"context_precision": "F", "context_recall": "F"}  # 1~2위에 근거 1건뿐, 3건 중 2건만
    assert g["a04"] == {"context_precision": "P", "context_recall": "P"}
    assert g["a99"] == {"context_precision": "N", "context_recall": "N"}
    human = {"a01": {"faithfulness": "P", "context_precision": ""}}
    assert ag.apply_gt(human, g)["a01"] == {"faithfulness": "P", "context_precision": "P", "context_recall": "P"}
    with pytest.raises(ValueError):
        ag.apply_gt({"zz": {}}, g)


def test_read_human_csv_and_xlsx(ag, hs, tmp_path):
    rows = hs.sheet_rows(answers())
    heads = {k: h for k, h, _ in hs.RUBRIC}
    rows[0][heads["faithfulness"]] = "통과"
    rows[1][heads["faithfulness"]] = "f"
    rows[-1][heads["refusal"]] = "P"
    c = tmp_path / "h.csv"
    hs.write_csv(c, rows)
    x = tmp_path / "h.xlsx"
    hs.write_xlsx(x, rows)
    for p in (c, x):
        h = ag.read_human(p)
        assert h["a01"]["faithfulness"] == "P" and h["a02"]["faithfulness"] == "F"
        assert h["a99"]["refusal"] == "P" and h["a99"]["faithfulness"] == "N" and h["a01"]["context_recall"] == ""
    with c.open(encoding="utf-8-sig", newline="") as f:
        data = list(csv.DictReader(f))
    data[1]["id"] = "a01"
    with c.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)
    with pytest.raises(ValueError):
        ag.read_human(c)

"""표본 심판·주간 경보 계산 (https://github.com/reddol18/docflow/issues/23 조건 5). DB·네트워크 없이 — 심판은 가짜 응답.
DB에 남기기·리포트·경보 감사는 tests/test_opseval_pg.py."""
import datetime as dt
import json
from pathlib import Path

import pytest
import yaml

from app import judge, opseval

ROOT = Path(__file__).parent.parent


def test_prompts_same_as_eval_judge():
    """운영 심판 지시문(app/judge_prompts_ko.yaml)이 사전 평가 심판(eval/answer/judge_prompts_ko.yaml)의 해당 부분과 글자까지 같다"""
    ev = yaml.safe_load((ROOT / "eval" / "answer" / "judge_prompts_ko.yaml").read_text(encoding="utf-8"))
    ours = judge.load_prompts()
    assert ours["version"] == ev["version"] == "ko-3"
    assert ours["thresholds"]["faithfulness"] == ev["thresholds"]["faithfulness"]
    assert ours["custom"]["refusal"] == ev["custom"]["refusal"]
    for k in ("faithfulness.statement_generator_prompt", "faithfulness.nli_statement_prompt"):
        assert ours["ragas"][k] == ev["ragas"][k]
        assert ours["ragas_examples"][k] == ev["ragas_examples"][k]


@pytest.mark.parametrize("env, why", [
    ({"JUDGE_BASE_URL": "http://127.0.0.1:11434/v1"}, "함께"),
    ({"JUDGE_MODEL": "qwen3:8b"}, "함께"),
    ({"JUDGE_BASE_URL": "https://api.openai.com/v1", "JUDGE_MODEL": "m"}, "로컬 모델 전용"),
    ({"JUDGE_BASE_URL": "http://u:p@127.0.0.1/v1", "JUDGE_MODEL": "m"}, "사용자"),
    ({"JUDGE_BASE_URL": "ftp://127.0.0.1/v1", "JUDGE_MODEL": "m"}, "http/https"),
    ({"JUDGE_SAMPLE_RATE": "1.5"}, "0.0~1.0"),
    ({"JUDGE_BASELINE": "x"}, "숫자"),
    ({"JUDGE_API_KEY_FILE": "/없는/파일"}, "파일이 없음"),
])
def test_config_rejects(env, why):
    with pytest.raises(judge.JudgeConfigError, match=why):
        judge.load_config(env)


def test_config_default_off_and_on():
    off = judge.load_config({})
    assert not off.on and off.rate == 0.05 and off.baseline == 0.8 and off.drop == 0.10
    on = judge.load_config({"JUDGE_BASE_URL": "http://ollama.llm.svc.cluster.local:11434/v1", "JUDGE_MODEL": "qwen3:8b",
                            "JUDGE_SAMPLE_RATE": "0.1", "JUDGE_BASELINE": "0.7"})
    assert on.on and on.rate == 0.1 and on.baseline == 0.7
    assert not judge.load_config({"JUDGE_BASE_URL": "http://127.0.0.1/v1", "JUDGE_MODEL": "m", "JUDGE_SAMPLE_RATE": "0"}).on


def fake_chat(refused=0, verdicts=(1, 1, 0), statements=None, seen=None):
    """가짜 심판: 지시문 글을 보고 '모른다'·진술·판정 응답을 고른다"""
    def chat(prompt):
        if seen is not None:
            seen.append(prompt)
        if '"refused"' in prompt:
            return json.dumps({"reason": "x", "refused": refused})
        if '"verdict"' in prompt:
            return "응답: " + json.dumps({"statements": [{"statement": f"s{i}", "reason": "r", "verdict": v}
                                                       for i, v in enumerate(verdicts)]}, ensure_ascii=False) + " 끝"
        return json.dumps({"statements": statements if statements is not None else [f"s{i}" for i in range(len(verdicts))]})
    return chat


def test_faithfulness_ragas_style():
    """점수 = 뒷받침된 진술 / 진술 (Ragas Faithfulness와 같은 식). 지시문은 ko-3 글자 그대로 + 예시 + 입력, 문맥은 넘긴 문서 글"""
    seen = []
    j = judge.Judge(judge.load_config({}), chat=fake_chat(verdicts=(1, 1, 0, 1), seen=seen))
    score, refused = j.faithfulness("가상 질문", "가상 답 [v1/v1-0001]", ["[v1/v1-0001] 문맥 하나", "[v1/v1-0002] 문맥 둘"])
    assert (score, refused) == (0.75, False)
    assert len(seen) == 3
    p = judge.PROMPTS
    assert seen[0].startswith(p["custom"]["refusal"])
    assert seen[1].startswith(p["ragas"]["faithfulness.statement_generator_prompt"]) and "--------EXAMPLES" in seen[1]
    assert seen[2].startswith(p["ragas"]["faithfulness.nli_statement_prompt"])
    assert "[v1/v1-0001] 문맥 하나\\n[v1/v1-0002] 문맥 둘" in seen[2]  # 문맥은 줄로 이어 붙인다 (Ragas와 같게)


def test_faithfulness_refused_and_empty():
    assert judge.Judge(chat=fake_chat(refused=1)).faithfulness("q", "자료에 없습니다", ["c"]) == (None, True)
    assert judge.Judge(chat=fake_chat(statements=[])).faithfulness("q", "a", ["c"]) == (None, False)
    with pytest.raises(ValueError):
        judge.Judge(chat=lambda p: "형식 아님").faithfulness("q", "a", ["c"])


def test_parse_skips_think_block():
    """생각 모드 로컬 모델(qwen3 등)이 content에 섞는 <think>…{중괄호}…</think>는 건너뛴다"""
    r = judge.parse('<think>{"refused": 1} 고민 {x}</think>\n{"reason": "r", "refused": 0}', judge.Refusal)
    assert r.refused == 0
    with pytest.raises(ValueError):  # 토큰 한도로 잘려 닫히지 않은 생각 글 — 그 안의 중괄호를 답으로 읽지 않는다
        judge.parse('<think>{"reason": "r", "refused": 1} 고민이 길어', judge.Refusal)


W = dt.date(2026, 11, 2)  # 월요일


def wk(i):
    return W + dt.timedelta(days=7 * i)


def test_weekly_alert_rules():
    """2026-12-03 사용자 결정: 주간 평균 < 기준선(0.8)이거나 지난주보다 10%p 넘게 떨어지면 경보. 20건 미만 주는 판정하지 않음"""
    weeks = [(wk(0), 25, 0.95), (wk(1), 30, 0.84), (wk(2), 19, 0.10), (wk(3), 20, 0.90), (wk(4), 40, 0.79), (wk(6), 20, 0.85)]
    got = {w["week"]: w for w in opseval.evaluate(weeks, baseline=0.8, drop=0.10)}
    assert got[wk(0)]["status"] == "ok"
    assert got[wk(1)]["status"] == "alert" and got[wk(1)]["reasons"] == ["drop"]  # 0.95 → 0.84 = 11%p 하락
    assert got[wk(2)]["status"] == "few" and got[wk(2)]["reasons"] == []  # 19건 — 판정하지 않음
    assert got[wk(3)]["status"] == "ok" and got[wk(3)]["prev_mean"] is None  # 지난주가 20건 미만이면 하락 비교 안 함
    assert got[wk(4)]["reasons"] == ["below_baseline", "drop"]  # 0.90 → 0.79: 기준선 아래 + 11%p 하락 — 둘 다
    assert got[wk(6)]["status"] == "ok" and got[wk(6)]["prev_mean"] is None  # 지난주(5) 기록 없음
    both = opseval.evaluate([(wk(0), 20, 0.95), (wk(1), 20, 0.70)], 0.8, 0.10)[1]
    assert both["reasons"] == ["below_baseline", "drop"]
    edge = opseval.evaluate([(wk(0), 20, 0.90), (wk(1), 20, 0.80)], 0.8, 0.10)[1]
    assert edge["status"] == "ok"  # 기준선과 같고, 정확히 10%p 하락은 '넘게'가 아님


def test_sampling_off_when_unset(monkeypatch):
    added = []
    monkeypatch.setattr(opseval, "add_answer", lambda *a: added.append(a))
    out = {"answer": "a", "sources": [{"vol": "v1", "doc_id": "d1"}]}
    assert judge.after_answer("x" * 24, 1, "q", out, ["c"], rng=lambda: 0.0, cfg=judge.load_config({})) is False
    assert added == [("x" * 24, 1, False)]  # 꺼져 있어도 답 기록(👍/👎용)은 남긴다

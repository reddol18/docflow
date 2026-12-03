"""운영 표본 심판 (https://github.com/reddol18/docflow/issues/23 조건 5): /ask 답의 약 5%를 근거 충실도로 매긴다.

켜기: JUDGE_BASE_URL(OpenAI 호환 주소 — 고객 환경 안 로컬 모델만: 루프백·사설 IP·클러스터 내부 이름, app/llm.py internal_host)와
  JUDGE_MODEL이 둘 다 있을 때. 없으면 꺼짐(표본을 뽑지 않고 답 기록만 남긴다). 하나만 있거나 주소가 바깥이면 시작할 때 멈춘다.
  JUDGE_SAMPLE_RATE  표본 비율 (기본 0.05, 0~1)
  JUDGE_API_KEY_FILE 심판 서버 키 파일 (선택)
  JUDGE_TIMEOUT_SECONDS  호출 한 번의 시간 제한 (기본 120)
  JUDGE_BASELINE / JUDGE_DROP  주간 경보 기준선(기본 0.8)·지난주 대비 하락 폭(기본 0.10) — app/opseval.py check_alerts
심판은 사전 평가 심판(eval/answer/judge.py, Ragas 0.4.3 Faithfulness)과 같은 방식·같은 지시문(ko-3, app/judge_prompts_ko.yaml):
  1) '모른다' 판정(custom.refusal) — 답을 피했으면 점수 없음(사전 평가에서도 N)
  2) 진술 나누기(faithfulness.statement_generator_prompt + 예시) → 3) 진술마다 문맥으로 뒷받침되나(nli_statement_prompt + 예시)
  점수 = 뒷받침된 진술 / 진술 수 (Ragas와 같은 식). 문맥 = 답변 모델이 본 문서 글 그대로 (app/llm.py doc_contexts).
  지시문 모양은 Ragas PydanticPrompt(지시문 + JSON Schema + 예시 + 입력)를 따른다. Ragas 패키지는 앱 이미지에 넣지 않는다.
요청 경로 밖에서: 워커가 답을 남긴 뒤(app/worker.py) 표본이면 이 프로세스의 심판 스레드 하나에 넘긴다(대기 QUEUE_MAX건, 넘치면 버림 —
  'dropped'). 심판이 실패·느려도 /ask 답은 이미 돌아갔다. 실패는 answer_log.judge_state 'error'와 서버 로그 한 줄(예외 종류만).
남는 곳: answer_log(점수·모델·지시문 판) — 리포트가 Phoenix 없이 센다. 추적이 켜져 있으면 그 답의 ask span에 Phoenix 점수
  (app/tracing.py annotate: 이름 faithfulness·점수·pass/fail만, 심판 이유 글은 싣지 않음). 심판 LLM 호출도 다른 호출처럼 추적(허용 목록)과
  사용량(usage kind judge, 0원 — 로컬)에 남는다. 질문·답·문서 글은 심판 서버(고객 환경 안)에만 간다.
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel

from app import errors, llm, opseval, store, tracing

PROMPTS_PATH = Path(__file__).with_name("judge_prompts_ko.yaml")
MAX_TOKENS = 2048
QUEUE_MAX = 20
SKIP_ANSWERS = (llm.LEAK_MESSAGE,)  # 숨긴 답은 매기지 않는다


class JudgeConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    base_url: str | None = None
    model: str | None = None
    rate: float = 0.05
    timeout: float = 120.0
    key_file: str | None = None
    baseline: float = 0.8
    drop: float = 0.10

    @property
    def on(self):
        return bool(self.base_url and self.model) and self.rate > 0


def _num(env, name, default, lo, hi):
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        raise JudgeConfigError(f"{name}는 {lo}~{hi} 숫자 (받은 값: {raw!r})") from None
    if not lo <= v <= hi:
        raise JudgeConfigError(f"{name}는 {lo}~{hi} 숫자 (받은 값: {raw!r})")
    return v


def load_config(env=None):
    """환경변수 → Config. 주소·모델 중 하나만 있음, 바깥 주소, 키 파일 없음, 범위 밖 숫자는 시작할 때 멈춘다"""
    env = os.environ if env is None else env
    base = (env.get("JUDGE_BASE_URL") or "").strip() or None
    model = (env.get("JUDGE_MODEL") or "").strip() or None
    if bool(base) != bool(model):
        raise JudgeConfigError("JUDGE_BASE_URL과 JUDGE_MODEL은 함께 준다 (둘 다 없으면 표본 심판 꺼짐)")
    if base:
        try:
            u = urlsplit(base)
            host = u.hostname
            _ = u.port
        except ValueError as e:
            raise JudgeConfigError(f"JUDGE_BASE_URL을 읽을 수 없음: {e}") from None
        if u.scheme not in ("http", "https") or u.username or u.password:
            raise JudgeConfigError("JUDGE_BASE_URL은 http/https, 사용자·비밀번호 없이")
        if not llm.internal_host(host):
            raise JudgeConfigError(f"JUDGE_BASE_URL은 고객 환경 안 로컬 모델 전용 — 호스트 {host!r}는 "
                                   "루프백·사설 IP·클러스터 내부 이름이 아님")
    key_file = (env.get("JUDGE_API_KEY_FILE") or "").strip() or None
    if key_file and not Path(key_file).is_file():
        raise JudgeConfigError("JUDGE_API_KEY_FILE을 줬는데 파일이 없음")
    return Config(base, model, _num(env, "JUDGE_SAMPLE_RATE", 0.05, 0.0, 1.0),
                  _num(env, "JUDGE_TIMEOUT_SECONDS", 120.0, 1.0, 3600.0), key_file,
                  _num(env, "JUDGE_BASELINE", 0.8, 0.0, 1.0), _num(env, "JUDGE_DROP", 0.10, 0.0, 1.0))


def load_prompts(path=PROMPTS_PATH):
    p = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    need = ("faithfulness.statement_generator_prompt", "faithfulness.nli_statement_prompt")
    if not p.get("version") or any(k not in (p.get("ragas") or {}) for k in need) or "refusal" not in (p.get("custom") or {}):
        raise JudgeConfigError(f"{path.name}: version·ragas 두 지시문·custom.refusal이 있어야 한다")
    return p


CONFIG = load_config()
PROMPTS = load_prompts()
VERSION = PROMPTS["version"]
PASS = float(PROMPTS["thresholds"]["faithfulness"])  # 점수 판정(pass/fail) — 사전 평가 thresholds와 같은 값


# ---------- 지시문 (Ragas 모양) ----------

class Statements(BaseModel):
    statements: list[str]


class Verdict(BaseModel):
    statement: str
    reason: str
    verdict: int


class Verdicts(BaseModel):
    statements: list[Verdict]


class Refusal(BaseModel):
    reason: str
    refused: int


def _dump(x):
    return json.dumps(x, ensure_ascii=False, indent=4)


def ragas_prompt(instruction, examples, data, out_model):
    """Ragas PydanticPrompt.to_string 모양: 지시문 + 출력 JSON Schema + 예시 + 입력"""
    ex = "".join(f"Example {i}\nInput: {_dump(e['input'])}\nOutput: {_dump(e['output'])}\n"
                 for i, e in enumerate(examples or [], 1))
    return (f"{instruction}\nPlease return the output in a JSON format that complies with the following schema as specified in "
            f"JSON Schema:\n{json.dumps(out_model.model_json_schema(), ensure_ascii=False)}Do not use single quotes in your response "
            "but double quotes,properly escaped with a backslash.\n\n"
            + (f"--------EXAMPLES-----------\n{ex}-----------------------------\n\n" if ex else "")
            + f"Now perform the same with the following input\ninput: {_dump(data)}\nOutput: ")


def simple_prompt(instruction, data, out_model):
    """직접 지표 지시문 (eval/answer/judge.py make_prompt와 같은 모양)"""
    schema = json.dumps(out_model.model_json_schema(), ensure_ascii=False)
    return (f"{instruction}\n출력은 다음 JSON Schema를 따르는 JSON 하나로만 답한다:\n{schema}\n"
            f"-----------------------------\n입력: {json.dumps(data, ensure_ascii=False, indent=2)}\n출력: ")


def parse(text, model):
    """응답 글에서 JSON 객체 하나를 읽는다 (앞뒤 설명·코드 울타리·생각 모드 모델의 <think>…</think>는 건너뜀). 못 읽으면 ValueError"""
    s = re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S)  # 잘려서 닫히지 않은 생각 글도 지운다
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("JSON 객체 없음")
    return model.model_validate_json(s[i:j + 1])


class Judge:
    """근거 충실도 심판. chat(지시문 글) → 응답 글 (기본: OpenAI 호환 로컬 서버 호출)"""

    def __init__(self, cfg=CONFIG, prompts=PROMPTS, chat=None):
        self.cfg, self.p = cfg, prompts
        self.chat = chat or self._chat
        self._client = None
        self.version_hash = tracing.prompt_version(json.dumps(prompts, ensure_ascii=False, sort_keys=True))

    def _chat(self, prompt):
        from openai import OpenAI
        if self._client is None:
            key = Path(self.cfg.key_file).read_text().strip() if self.cfg.key_file else "unused"
            self._client = OpenAI(api_key=key, base_url=self.cfg.base_url, timeout=self.cfg.timeout, max_retries=1)
        with tracing.llm_call("judge", "judge", self.version_hash):
            r = self._client.chat.completions.create(model=self.cfg.model, temperature=0, max_tokens=MAX_TOKENS,
                                                     messages=[{"role": "user", "content": prompt}])
        tin, tout = llm._tokens(r.usage)
        store.add_usage("-", "judge", self.cfg.model, tin, tout, 0.0, "judge")  # 로컬 심판 — 0원, 사용량만
        return r.choices[0].message.content or ""

    def faithfulness(self, question, answer, contexts):
        """→ (점수 0~1 또는 None, 답을 피했나). 진술이 없으면 점수 None"""
        ref = parse(self.chat(simple_prompt(self.p["custom"]["refusal"], {"answer": answer}, Refusal)), Refusal)
        if ref.refused:
            return None, True
        r, ex = self.p["ragas"], self.p.get("ragas_examples") or {}
        key = "faithfulness.statement_generator_prompt"
        st = parse(self.chat(ragas_prompt(r[key], ex.get(key), {"question": question, "answer": answer}, Statements)),
                   Statements).statements
        st = [s for s in st if s.strip()]
        if not st:
            return None, False
        key = "faithfulness.nli_statement_prompt"
        v = parse(self.chat(ragas_prompt(r[key], ex.get(key), {"context": "\n".join(contexts), "statements": st}, Verdicts)),
                  Verdicts).statements
        if not v:
            return None, False
        return round(sum(1 for x in v if x.verdict == 1) / len(v), 4), False


# ---------- 표본 뽑기·요청 경로 밖 실행 ----------

_impl = {"judge": None, "pool": None, "pending": 0, "inline": False}
_lock = threading.Lock()


def get_judge():
    if _impl["judge"] is None:
        _impl["judge"] = Judge()
    return _impl["judge"]


def usable(out):
    """매길 만한 답인가: 근거 문서가 있고 숨긴 답이 아님"""
    return bool(out.get("sources")) and out.get("answer") not in SKIP_ANSWERS


def after_answer(answer_id, user_id, question, out, contexts, span_id=None, rng=random.random, cfg=None):
    """워커가 /ask 답을 남긴 뒤 부른다: 답 기록(answer_log) + 표본이면 심판에 넘긴다. 표본이면 True.
    부른 쪽(app/worker.py)이 예외를 삼킨다 — 여기서 무엇이 실패해도 답은 이미 돌아갔다"""
    cfg = cfg or CONFIG
    sampled = cfg.on and usable(out) and rng() < cfg.rate
    new = opseval.add_answer(answer_id, user_id, sampled)
    sampled = sampled and new  # 다시 처리한 답(임대를 잃음)은 앞 기록 그대로 — 두 번 채점하지 않는다
    if sampled:
        submit(answer_id, question, out["answer"], list(contexts), span_id, cfg)
    return sampled


def submit(answer_id, question, answer, contexts, span_id, cfg):
    with _lock:
        if _impl["pending"] >= QUEUE_MAX:
            full = True
        else:
            full = False
            _impl["pending"] += 1
            if _impl["pool"] is None and not _impl["inline"]:
                _impl["pool"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="judge")
    if full:
        opseval.set_judge(answer_id, "dropped")
        print("[judge] 심판 대기가 가득 차 이 답은 건너뜀", file=sys.stderr, flush=True)
        return
    if _impl["inline"]:  # 시험용: 이 스레드에서 바로
        run(answer_id, question, answer, contexts, span_id, cfg)
    else:
        try:
            _impl["pool"].submit(run, answer_id, question, answer, contexts, span_id, cfg)
        except Exception:  # 끝나는 중(shutdown 뒤) 등 — 대기 수를 되돌리고 그 답은 error
            with _lock:
                _impl["pending"] -= 1
            opseval.set_judge(answer_id, "error")
            errors.log_exception("[judge] 심판에 넘기기")


def run(answer_id, question, answer, contexts, span_id, cfg):
    """심판 하나 — 실패해도 예외를 밖으로 내지 않는다 (서버 로그에 종류만)"""
    try:
        try:
            with tracing.span("judge"):
                score, refused = get_judge().faithfulness(question, answer, contexts)
        except Exception as e:  # noqa: BLE001 — 심판 실패는 그 답의 점수만 빠진다
            print(f"[judge] 심판 실패 {type(e).__name__} (답 {answer_id[:6]}…)", file=sys.stderr, flush=True)
            opseval.set_judge(answer_id, "error", None, cfg.model, VERSION)
            return
        state = "refused" if refused else ("done" if score is not None else "none")
        opseval.set_judge(answer_id, state, score, cfg.model, VERSION)
        if score is None:
            return
        if span_id and tracing.enabled():
            tracing.flush(3000)  # ask span이 먼저 Phoenix에 들어가 있어야 점수가 붙는다
            tracing.annotate(span_id, "faithfulness", score, "pass" if score >= PASS - 1e-9 else "fail")
        opseval.check_alerts(cfg.baseline, cfg.drop)
    except Exception:  # noqa: BLE001 — DB 쓰기 실패 등
        errors.log_exception("[judge] 결과 남기기")
    finally:
        with _lock:
            _impl["pending"] -= 1

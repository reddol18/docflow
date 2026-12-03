"""운영 추적 (https://github.com/reddol18/docflow/issues/23 조건 2·7): LLM 호출과 그래프 노드를 OpenTelemetry(OpenInference 규약)
추적으로 고객 환경 안의 Arize Phoenix(k8s/phoenix.yaml)에 보낸다.

켜기: 환경 변수 TRACE_OTLP_ENDPOINT = Phoenix OTLP HTTP 주소 (예: http://phoenix.phoenix.svc.cluster.local:6006/v1/traces).
  없으면 꺼짐 — OpenTelemetry·OpenInference 모듈을 불러오지도 않고, 아래 문맥 관리자는 아무것도 하지 않는다.
  호스트는 LLM_BASE_URL과 같은 규칙(루프백·사설 IP·클러스터 내부 이름, http/https — app/llm.py internal_host)만 받는다.
  공인 주소면 시작할 때 멈춘다 (반출 규칙: 추적은 고객 환경 밖으로 나가지 않는다).
Phoenix가 죽어 있어도 앱은 그대로 돈다: 내보내기는 별도 스레드(BatchSpanProcessor)가 하고, 실패하면 그 묶음만 버린다
  (서버 로그에는 끊김·되살아남을 한 줄씩 — 실패마다 찍지 않는다). 호출 경로는 기다리지 않는다.

무엇이 남는가
  LLM 호출: OpenInference OpenAI 계측(openinference-instrumentation-openai)이 SDK 호출마다 span 하나 (LLM·EMBEDDING).
    모델(llm.model_name·embedding.model_name), 토큰(llm.token_count.*), 지연(span 시작·끝),
    지시문 버전(llm.prompt_template.version — app/llm.py prompt_version: 지시문 글자의 sha256 앞 12자리),
    입력 문서 id·호출 종류(metadata: vol·doc_id 또는 doc_ids·kind·scope), 비용(llm.cost.* — 내보낼 때 app/llm.py 가격표로 계산,
    local 제공자는 0원). 비용은 응답을 받은 뒤에야 알아 SDK span이 끝난 다음이라 내보내기 단계에서 붙인다.
  그래프 노드: app/graph.py traced()가 노드마다 CHAIN span (이름 = 노드 이름, metadata vol·doc_id), 워커의 철 실행 하나가
    run span 하나 — 노드·LLM span이 그 아래에 달린다. LangGraph 전용 계측 패키지는 없다 (docs/design.md '운영 추적').

본문은 싣지 않는다 (README '### LLM 입력 경계·로그에 남는 원문'):
  1) 계측 설정(TRACE_CONFIG)이 입력·출력·메시지·이미지·임베딩 글자·벡터를 모두 숨긴다.
  2) 내보내기 직전 허용 목록(ScrubExporter)이 다시 거른다 — 허용한 속성(위 목록)만 남기고, metadata도 허용 키만,
     예외 이벤트는 종류(exception.type)만, 상태 설명·링크는 버린다. 계측 패키지가 판을 올려 새 속성을 붙여도 나가지 않는다.
  tests/test_llm_boundary.py test_fictional_name_not_in_traces가 가상 실명 0건을 확인한다.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import re
import sys
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit

ENDPOINT_ENV = "TRACE_OTLP_ENDPOINT"
EXPORT_TIMEOUT = 3.0  # 초 — 내보내기 스레드만 기다린다 (호출 경로는 기다리지 않음)

# 내보낼 속성 허용 목록 (나머지는 모두 버린다)
KEEP = frozenset({
    "openinference.span.kind", "llm.system", "llm.provider", "llm.model_name", "embedding.model_name",
    "llm.prompt_template.version", "llm.finish_reason",
})
NUMERIC_PREFIX = ("llm.token_count.", "llm.cost.")  # 숫자 값만
META_KEYS = frozenset({"vol", "doc_id", "doc_ids", "kind", "scope"})
ID_RX = re.compile(r"[\w.-]{1,80}(/[\w.-]{1,80})?")  # 철·문서 id (main.VOL_RX 꼴), 답변 근거는 '철/문서'
WORD_RX = re.compile(r"[a-z_]{1,32}")  # finish_reason·span 종류·호출 종류 같은 짧은 낱말
VERSION_RX = re.compile(r"[0-9a-f]{1,64}")
MAX_IDS = 64  # 색인 임베딩 한 번의 문서 수 상한 (app/graph.py index)


class TraceConfigError(ValueError):
    pass


_state = {"on": False, "provider": None, "tracer": None, "instrumentor": None, "endpoint": None}
_scope = contextvars.ContextVar("docflow_trace_scope", default=None)  # {"vol", "doc_id"} 또는 {"doc_ids"}
_lock = threading.Lock()


def enabled():
    return _state["on"]


def check_endpoint(url):
    """TRACE_OTLP_ENDPOINT 검사: http/https + 내부 호스트(app/llm.py internal_host)만. 아니면 TraceConfigError"""
    from app.llm import internal_host
    try:
        u = urlsplit(url)
        host = u.hostname
        _ = u.port
    except ValueError as e:
        raise TraceConfigError(f"{ENDPOINT_ENV}를 읽을 수 없음: {e}") from None
    if u.scheme not in ("http", "https"):
        raise TraceConfigError(f"{ENDPOINT_ENV} 스킴은 http/https만 (받은 값: {u.scheme or '없음'})")
    if not internal_host(host):
        raise TraceConfigError(f"{ENDPOINT_ENV}는 고객 환경 안 Phoenix 전용 — 호스트 {host!r}는 루프백·사설 IP·클러스터 내부 이름이 아님")
    if u.username or u.password:
        raise TraceConfigError(f"{ENDPOINT_ENV}에 사용자·비밀번호를 넣지 않는다")


def trace_config():
    """OpenInference 계측 설정: 본문이 될 수 있는 것은 모두 숨긴다 (호출 설정값·모델·토큰만 남음)"""
    from openinference.instrumentation import TraceConfig
    return TraceConfig(hide_inputs=True, hide_outputs=True, hide_input_messages=True, hide_output_messages=True,
                       hide_input_images=True, hide_input_text=True, hide_output_text=True, hide_embeddings_vectors=True,
                       hide_embeddings_text=True, hide_prompts=True, hide_choices=True, hide_llm_tools=True,
                       hide_retrieval_documents=True, hide_llm_invocation_parameters=False)


def setup(service, env=None, exporter=None, cost=None, batch=True):
    """추적 켜기. env의 TRACE_OTLP_ENDPOINT가 없고 exporter도 안 주면 False (꺼짐). 이미 켰으면 그대로 True.
    exporter: 시험용 (주면 주소 없이 그것으로 내보낸다). cost(model, tokens_in, tokens_out) → USD 또는 None (app/llm.py cost_usd).
    batch=False: 끝난 span을 바로 내보낸다 (시험용)"""
    env = os.environ if env is None else env
    endpoint = (env.get(ENDPOINT_ENV) or "").strip()
    if exporter is None and not endpoint:
        return False
    with _lock:
        if _state["on"]:
            return True
        if exporter is None:
            check_endpoint(endpoint)
        from openinference.instrumentation.openai import OpenAIInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        if exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            # 실패 경고는 ScrubExporter가 상태가 바뀔 때만 한 줄 — 내보내기 라이브러리의 재시도·실패 경고는 끈다
            logging.getLogger("opentelemetry.exporter.otlp").setLevel(logging.CRITICAL)
            exporter = OTLPSpanExporter(endpoint=endpoint, timeout=EXPORT_TIMEOUT)
        provider = TracerProvider(resource=Resource.create({"service.name": service}))
        out = ScrubExporter(exporter, cost)
        provider.add_span_processor(BatchSpanProcessor(out) if batch else SimpleSpanProcessor(out))
        inst = OpenAIInstrumentor()
        inst.instrument(tracer_provider=provider, config=trace_config())
        _state.update(on=True, provider=provider, tracer=provider.get_tracer("docflow"), instrumentor=inst,
                      endpoint=endpoint or None)
    print(f"[trace] 추적 켬: {service} → {endpoint or '시험 exporter'}", flush=True)
    return True


def shutdown():
    """추적 끄기 (시험·종료): 계측을 풀고 남은 span을 내보낸다"""
    with _lock:
        if not _state["on"]:
            return
        _state["instrumentor"].uninstrument()
        _state["provider"].shutdown()
        _state.update(on=False, provider=None, tracer=None, instrumentor=None, endpoint=None)


def flush(timeout_ms=5000):
    if _state["on"]:
        _state["provider"].force_flush(timeout_ms)


def current_span_id():
    """지금 span의 id(16진 16자) — 표본 심판 점수를 그 답의 ask span에 붙일 때. 꺼져 있거나 span 밖이면 None"""
    if not _state["on"]:
        return None
    from opentelemetry import trace
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.span_id, "016x") if ctx.is_valid else None


SPAN_ID_RX = re.compile(r"[0-9a-f]{16}")
_annot = {"failing": False}


def _post_annotation(url, body, timeout):
    import httpx
    r = httpx.post(url, json=body, timeout=timeout, follow_redirects=False)
    r.raise_for_status()


def annotate(span_id, name, score, label, post=None):
    """Phoenix span 점수(annotation) 하나 — 표본 심판 (https://github.com/reddol18/docflow/issues/23 조건 5).
    Phoenix REST POST <추적 주소의 /v1/traces 앞>/v1/span_annotations. 싣는 것: span id·점수 이름·점수(숫자)·판정(낱말)뿐 —
    심판의 이유 글(문서·답 원문이 섞인다)은 싣지 않는다. 주소는 TRACE_OTLP_ENDPOINT(check_endpoint를 지난 내부 주소)에서만.
    꺼져 있거나 값 모양이 틀리면 보내지 않고 False. 실패는 서버 로그 한 줄(상태가 바뀔 때만) — 부른 쪽을 멈추지 않는다"""
    if not (_state["on"] and _state["endpoint"]) and post is None:
        return False
    if not (isinstance(span_id, str) and SPAN_ID_RX.fullmatch(span_id) and WORD_RX.fullmatch(name or "")
            and WORD_RX.fullmatch(label or "") and isinstance(score, (int, float)) and not isinstance(score, bool)):
        return False
    base = (_state["endpoint"] or "http://127.0.0.1:6006/v1/traces").rstrip("/")
    base = base[:-len("/v1/traces")] if base.endswith("/v1/traces") else base
    body = {"data": [{"span_id": span_id, "name": name, "annotator_kind": "LLM",
                      "result": {"score": float(score), "label": label}}]}
    try:
        (post or _post_annotation)(f"{base}/v1/span_annotations", body, EXPORT_TIMEOUT)
    except Exception as e:  # noqa: BLE001 — 점수를 못 붙여도 심판 결과는 DB에 있다
        if not _annot["failing"]:
            print(f"[trace] Phoenix 점수 붙이기 실패 {type(e).__name__} — DB에는 남음 (되살아나면 한 줄 더)", file=sys.stderr, flush=True)
        _annot["failing"] = True
        return False
    if _annot["failing"]:
        print("[trace] Phoenix 점수 붙이기 다시 됨", file=sys.stderr, flush=True)
    _annot["failing"] = False
    return True


def prompt_version(*texts):
    """지시문 버전: 지시문 글자의 sha256 앞 12자리 (지시문이 바뀌면 같이 바뀐다 — 문서 데이터는 넣지 않는다)"""
    return hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()[:12]


def _meta(**kv):
    return json.dumps({k: v for k, v in kv.items() if v not in (None, "", [])}, ensure_ascii=False)


@contextmanager
def span(name, vol=None, doc_id=None):
    """CHAIN span 하나 (그래프 노드·철 실행·질문). 안에서 부른 LLM 호출의 입력 문서 id로 vol·doc_id를 넘긴다.
    예외는 종류만 남긴다 (메시지·스택은 원문이 섞일 수 있어 싣지 않는다). 예산 한도(llm.BudgetExceeded,
    https://github.com/reddol18/docflow/issues/7)는 events에 'budget' 멈춤이라 상태를 ERROR로 두지 않는다.
    취소(app/cancel.Cancelled)는 BaseException이라 여기 오지 않는다"""
    if not _state["on"]:
        yield
        return
    from opentelemetry.trace import Status, StatusCode
    token = _scope.set({"vol": vol, "doc_id": doc_id})
    try:
        attrs = {"openinference.span.kind": "CHAIN", "metadata": _meta(vol=vol, doc_id=doc_id)}
        with _state["tracer"].start_as_current_span(name, attributes=attrs, record_exception=False,
                                                    set_status_on_exception=False) as sp:
            try:
                yield
            except Exception as e:
                sp.add_event("exception", {"exception.type": type(e).__name__})
                from app.llm import BudgetExceeded  # 늦게 (app.llm이 이 모듈을 부른다)
                if not isinstance(e, BudgetExceeded):
                    sp.set_status(Status(StatusCode.ERROR))
                raise
    finally:
        _scope.reset(token)


@contextmanager
def docs(ids):
    """안에서 부른 LLM 호출(색인 임베딩·답변)의 입력 문서 id 목록"""
    if not _state["on"]:
        yield
        return
    token = _scope.set({**(_scope.get() or {}), "doc_id": None, "doc_ids": list(ids)[:MAX_IDS]})
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def llm_call(kind, scope, version=""):
    """LLM 호출 하나 (app/llm.py _metered): OpenAI 계측 span에 호출 종류·예산 범위·입력 문서 id·지시문 버전을 붙인다"""
    if not _state["on"]:
        yield
        return
    from openinference.instrumentation import using_attributes
    s = _scope.get() or {}
    meta = {k: v for k, v in {"kind": kind, "scope": scope, "vol": s.get("vol"), "doc_id": s.get("doc_id"),
                              "doc_ids": s.get("doc_ids")}.items() if v not in (None, "", [])}
    with using_attributes(metadata=meta, prompt_template_version=version or ""):
        yield


# ---------- 내보내기 직전 허용 목록 ----------

def _clean_meta(raw):
    try:
        m = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(m, dict):
        return None
    out = {}
    for k in META_KEYS & set(m):
        v = m[k]
        if k == "doc_ids":
            if isinstance(v, list):
                ids = [x for x in v[:MAX_IDS] if isinstance(x, str) and ID_RX.fullmatch(x)]
                if ids:
                    out[k] = ids
        elif k in ("kind", "scope"):
            if isinstance(v, str) and WORD_RX.fullmatch(v):
                out[k] = v
        elif isinstance(v, str) and ID_RX.fullmatch(v):
            out[k] = v
    return json.dumps(out, ensure_ascii=False, sort_keys=True) if out else None


def scrub_attributes(attrs):
    """허용한 속성만 남긴다 (값 모양도 본다). metadata는 허용 키만"""
    out = {}
    for k, v in (attrs or {}).items():
        if k.startswith(NUMERIC_PREFIX):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = v
        elif k == "metadata":
            m = _clean_meta(v)
            if m:
                out[k] = m
        elif k == "llm.prompt_template.version":
            if isinstance(v, str) and VERSION_RX.fullmatch(v):
                out[k] = v
        elif k in ("llm.model_name", "embedding.model_name"):
            if isinstance(v, str) and re.fullmatch(r"[\w.:/-]{1,100}", v):
                out[k] = v
        elif k in KEEP:
            if isinstance(v, str) and WORD_RX.fullmatch(v.lower()):
                out[k] = v
    return out


def _request_model(attrs):
    """계측이 남긴 호출 설정(llm.invocation_parameters·embedding.invocation_parameters JSON)의 요청 모델 —
    응답 모델 이름은 날짜가 붙어(gpt-4.1-mini-2025-04-14) 가격표와 맞지 않을 수 있다. 이 속성 자체는 내보내지 않는다"""
    for k in ("llm.invocation_parameters", "embedding.invocation_parameters"):
        try:
            m = json.loads(attrs.get(k) or "{}").get("model")
        except (TypeError, ValueError, AttributeError):
            m = None
        if isinstance(m, str) and m:
            return m
    return attrs.get("llm.model_name") or attrs.get("embedding.model_name")


def with_cost(attrs, clean, cost):
    """LLM·EMBEDDING span에 비용(USD)을 붙인다: 가격표(cost)로 토큰에서 계산. 모르면(가격표에 없음·토큰 없음) 붙이지 않는다"""
    if cost is None or clean.get("openinference.span.kind") not in ("LLM", "EMBEDDING"):
        return clean
    tin = clean.get("llm.token_count.prompt")
    if tin is None:
        return clean
    tout = clean.get("llm.token_count.completion") or 0
    try:
        got = cost(_request_model(attrs), tin, tout)
    except Exception:  # noqa: BLE001 — 비용을 못 세도 추적은 보낸다
        got = None
    if got is None:
        return clean
    pin, pout = got
    return {**clean, "llm.cost.prompt": pin, "llm.cost.completion": pout, "llm.cost.total": pin + pout}


def scrub(s, cost=None):
    """끝난 span(ReadableSpan) → 허용 목록만 남긴 새 ReadableSpan"""
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.trace import Status
    attrs = dict(s.attributes or {})
    clean = scrub_attributes(attrs)
    if clean.get("openinference.span.kind") == "LLM" and "llm.model_name" not in clean:
        # 실패한 호출은 응답이 없어 모델 이름이 빠진다 — 요청 모델(호출 설정)로 채운다
        clean.update(scrub_attributes({"llm.model_name": _request_model(attrs)}))
    clean = with_cost(attrs, clean, cost)
    events = []
    for e in s.events or ():
        if e.name == "exception":
            t = (e.attributes or {}).get("exception.type")
            events.append(Event("exception", {"exception.type": t} if isinstance(t, str) and re.fullmatch(r"[\w.]{1,100}", t) else {},
                                e.timestamp))
    return ReadableSpan(name=s.name if re.fullmatch(r"[\w.:-]{1,64}", s.name or "") else "span", context=s.context,
                        parent=s.parent, resource=s.resource, attributes=clean, events=events, links=(), kind=s.kind,
                        status=Status(s.status.status_code), start_time=s.start_time, end_time=s.end_time,
                        instrumentation_scope=s.instrumentation_scope)


class ScrubExporter:
    """내보내기 전에 span마다 허용 목록(scrub)을 거친다. 내보내기 실패는 상태가 바뀔 때만 서버 로그 한 줄"""

    def __init__(self, inner, cost=None):
        self.inner, self.cost, self.failing = inner, cost, False

    def export(self, spans):
        from opentelemetry.sdk.trace.export import SpanExportResult
        try:
            r = self.inner.export([scrub(s, self.cost) for s in spans])
        except Exception as e:  # noqa: BLE001 — 추적 실패가 앱을 멈추지 않게
            if not self.failing:  # 실패가 이어지면 한 번만
                print(f"[trace] 내보내기 오류 {type(e).__name__}", file=sys.stderr, flush=True)
            r = SpanExportResult.FAILURE
        ok = r == SpanExportResult.SUCCESS
        if not ok and not self.failing:
            print("[trace] Phoenix로 내보내기 실패 — 앱은 그대로, 이 묶음의 추적만 빠진다 (되살아나면 한 줄 더)",
                  file=sys.stderr, flush=True)
        elif ok and self.failing:
            print("[trace] Phoenix로 내보내기 다시 됨", file=sys.stderr, flush=True)
        self.failing = not ok
        return r

    def shutdown(self):
        self.inner.shutdown()

    def force_flush(self, timeout_millis=30000):
        f = getattr(self.inner, "force_flush", None)
        return f(timeout_millis) if f else True

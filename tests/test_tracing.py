"""운영 추적 (https://github.com/reddol18/docflow/issues/23 조건 1·2·7): 꺼짐이 기본, 내부 주소만, Phoenix가 죽어도 앱은 그대로,
내보내기 직전 허용 목록, Phoenix 매니페스트(같은 Postgres·Secret·바깥 송신 없음·다이제스트 고정·폐쇄망 묶음).
네트워크·실제 LLM 없음 (닫힌 루프백 포트만). 값·이름은 지어낸 것."""
import json
import socket
import time
from pathlib import Path

import pytest
import yaml
from test_llm_boundary import NAME, sdk_client
from test_llm_provider import GOOD_EXTRACT, LOCAL, use

from app import llm, tracing

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _off():
    tracing.shutdown()
    yield
    tracing.shutdown()


# ---------- 켜기·끄기 ----------

def test_off_unless_configured(monkeypatch):
    """TRACE_OTLP_ENDPOINT가 없으면 꺼짐: 계측을 걸지 않고, 문맥 관리자는 아무것도 하지 않는다"""
    assert tracing.setup("t", env={}) is False and not tracing.enabled()
    with tracing.span("x", "v"), tracing.docs(["a"]), tracing.llm_call("extract", "index", "abc"):
        pass
    use(monkeypatch, LOCAL)
    monkeypatch.setattr(llm.store, "add_usage", lambda *a: None)
    monkeypatch.setattr(llm, "client", lambda: sdk_client(lambda a: GOOD_EXTRACT, lambda a: ""))
    assert llm.extract("v", ["가상 줄"])["title"]["value"] == "가상 제목"


@pytest.mark.parametrize("url", ["https://phoenix.example.com/v1/traces", "http://8.8.8.8:6006/v1/traces",
                                 "ftp://phoenix/v1/traces", "http://user:pw@phoenix:6006/v1/traces", "http://phoenix:x/v1"])
def test_endpoint_must_be_internal(url):
    """반출 규칙: 추적 주소는 고객 환경 안(루프백·사설 IP·클러스터 내부 이름)만 — 아니면 시작할 때 멈춘다"""
    with pytest.raises(tracing.TraceConfigError):
        tracing.setup("t", env={tracing.ENDPOINT_ENV: url})
    assert not tracing.enabled()


@pytest.mark.parametrize("url", ["http://phoenix.phoenix.svc.cluster.local:6006/v1/traces", "http://127.0.0.1:6006/v1/traces",
                                 "http://10.43.1.2:6006/v1/traces", "http://phoenix:6006/v1/traces"])
def test_endpoint_internal_ok(url):
    tracing.check_endpoint(url)


def _closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_phoenix_down_app_keeps_working(monkeypatch, capsys):
    """Phoenix가 죽어 있어도(닫힌 포트) LLM 호출은 바로 끝나고 결과가 같다. 내보내기 실패는 서버 로그 한 줄 (실패마다 찍지 않음)"""
    use(monkeypatch, LOCAL)
    monkeypatch.setattr(llm.store, "add_usage", lambda *a: None)
    monkeypatch.setattr(llm, "client", lambda: sdk_client(lambda a: GOOD_EXTRACT, lambda a: ""))
    assert tracing.setup("t", env={tracing.ENDPOINT_ENV: f"http://127.0.0.1:{_closed_port()}/v1/traces"}, cost=llm.cost_parts)
    t = time.perf_counter()
    for _ in range(3):
        with tracing.span("extract", "v", "d-1"):
            assert llm.extract("v", ["가상 줄"])["title"]["value"] == "가상 제목"
    assert time.perf_counter() - t < 2.0  # 호출 경로는 내보내기를 기다리지 않는다
    tracing.flush(8000)
    tracing.flush(8000)
    tracing.shutdown()
    err = capsys.readouterr().err
    assert err.count("Phoenix로 내보내기 실패") == 1


def test_budget_stop_is_not_error_and_export_error_logged_once(capsys):
    """예산 한도 멈춤은 span 상태 ERROR가 아니다(종류 이벤트만). 내보내기 예외가 이어져도 서버 로그는 한 줄"""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import StatusCode
    exp = InMemorySpanExporter()
    tracing.setup("t", env={}, exporter=exp, batch=False)
    with pytest.raises(llm.BudgetExceeded), tracing.span("extract", "v1", "v1-0001"):
        raise llm.BudgetExceeded("가상 한도")
    (s,) = exp.get_finished_spans()
    assert s.status.status_code != StatusCode.ERROR and [e.attributes["exception.type"] for e in s.events] == ["BudgetExceeded"]
    tracing.shutdown()

    class Boom:
        def export(self, spans):
            raise OSError("가상")
    se = tracing.ScrubExporter(Boom())
    for _ in range(3):
        se.export([s])
    assert capsys.readouterr().err.count("[trace] 내보내기 오류 OSError") == 1


# ---------- 허용 목록 ----------

def test_scrub_keeps_only_allowed():
    """계측이 무엇을 붙이든 허용한 속성만 나간다: 입력·출력·메시지·임베딩 글자·호출 설정·주소는 버리고, metadata는 허용 키만"""
    raw = {
        "openinference.span.kind": "LLM", "llm.model_name": "gpt-4.1-mini", "llm.system": "openai",
        "llm.token_count.prompt": 11, "llm.token_count.completion": 5, "llm.token_count.total": 16,
        "llm.prompt_template.version": "0123456789ab", "llm.finish_reason": "stop",
        "input.value": f"수신 {NAME}", "output.value": NAME, "llm.input_messages.0.message.content": NAME,
        "embedding.embeddings.0.embedding.text": NAME, "llm.invocation_parameters": json.dumps({"model": "gpt-4.1-mini", "x": NAME}),
        "llm.prompt_template.template": NAME, "llm.prompt_template.variables": NAME, "server.address": "127.0.0.1",
        "metadata": json.dumps({"vol": "v1", "doc_id": "v1-0001", "kind": "extract", "scope": "index", "q": NAME,
                                "doc_ids": ["v1/v1-0001", NAME + " x"]}, ensure_ascii=False),
        "llm.token_count.prompt_details.cache_read": "많음", "llm.provider": f"{NAME} 회사",
    }
    out = tracing.scrub_attributes(raw)
    assert json.dumps(out, ensure_ascii=False).count(NAME) == 0
    assert set(out) == {"openinference.span.kind", "llm.model_name", "llm.system", "llm.token_count.prompt",
                        "llm.token_count.completion", "llm.token_count.total", "llm.prompt_template.version",
                        "llm.finish_reason", "metadata"}
    assert json.loads(out["metadata"]) == {"vol": "v1", "doc_id": "v1-0001", "kind": "extract", "scope": "index",
                                           "doc_ids": ["v1/v1-0001"]}


def test_cost_from_price_table(monkeypatch):
    """비용 = 가격표(app/llm.py PRICE) × 토큰, 요청 모델(호출 설정)로 — 응답 모델 이름에 날짜가 붙어도.
    local은 0원, 모르는 모델은 안 붙임"""
    monkeypatch.setattr(llm, "PROVIDER", llm.Provider("openai", models={}))
    attrs = {"openinference.span.kind": "LLM", "llm.model_name": "gpt-4.1-mini-2025-04-14",
             "llm.invocation_parameters": json.dumps({"model": "gpt-4.1-mini"}),
             "llm.token_count.prompt": 1_000_000, "llm.token_count.completion": 500_000}
    out = tracing.with_cost(attrs, tracing.scrub_attributes(attrs), llm.cost_parts)
    assert out["llm.cost.prompt"] == pytest.approx(0.40) and out["llm.cost.completion"] == pytest.approx(0.80)
    assert out["llm.cost.total"] == pytest.approx(1.20)
    unknown = {**attrs, "llm.invocation_parameters": "{}", "llm.model_name": "가상-모델"}
    assert "llm.cost.total" not in tracing.with_cost(unknown, tracing.scrub_attributes(unknown), llm.cost_parts)
    monkeypatch.setattr(llm, "PROVIDER", llm.load_provider(LOCAL))
    assert tracing.with_cost(unknown, tracing.scrub_attributes(unknown), llm.cost_parts)["llm.cost.total"] == 0.0


def test_prompt_version_tracks_prompt_text():
    v = tracing.prompt_version(llm.ANSWER_PROMPT, llm.ANSWER_REMINDER)
    assert len(v) == 12 and v != tracing.prompt_version(llm.ANSWER_PROMPT + " ", llm.ANSWER_REMINDER)


# ---------- Phoenix 매니페스트 (조건 1·7) ----------

PHX = list(yaml.safe_load_all((ROOT / "k8s/phoenix.yaml").read_text(encoding="utf-8")))
DOCS = list(yaml.safe_load_all((ROOT / "k8s/docs.yaml").read_text(encoding="utf-8")))


def _get(docs, kind, name):
    got = [d for d in docs if d and d["kind"] == kind and d["metadata"]["name"] == name]
    assert len(got) == 1, (kind, name)
    return got[0]


def _env(c):
    return {e["name"]: e for e in c.get("env", [])}


def test_phoenix_manifest():
    """컨테이너 1개, 저장소 = 기존 Postgres의 따로 둔 DB(phoenix, 사용자 phoenix, TLS verify-full), 비밀번호는 Secret,
    인증 끔 대신 들어오는 길은 docflow·워커의 6006뿐(화면은 port-forward), 이미지 태그+다이제스트, 바깥으로 알리는 설정 끔"""
    dep = _get(PHX, "Deployment", "phoenix")
    spec = dep["spec"]["template"]["spec"]
    (c,) = spec["containers"]
    assert not spec.get("initContainers")
    assert c["image"].startswith("arizephoenix/phoenix:version-") and "@sha256:" in c["image"]
    env = _env(c)
    url = env["PHOENIX_SQL_DATABASE_URL"]["value"]
    assert url.startswith("postgresql://phoenix:$(PHOENIX_PG_PASSWORD)@postgres.docs.svc.cluster.local:5432/phoenix?")
    assert "sslmode=verify-full" in url and "sslrootcert=/etc/docflow-ca/ca.crt" in url
    assert env["PHOENIX_PG_PASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "phoenix-pg", "key": "password"}
    assert list(env).index("PHOENIX_PG_PASSWORD") < list(env).index("PHOENIX_SQL_DATABASE_URL")  # $(…) 풀기는 앞 변수만
    for k, v in {"PHOENIX_TELEMETRY_ENABLED": "false", "PHOENIX_ALLOW_EXTERNAL_RESOURCES": "false",
                 "PHOENIX_DISABLE_MODEL_COST_AUTO_UPDATE": "true", "PHOENIX_ALLOWED_PROVIDERS": "NONE"}.items():
        assert env[k]["value"] == v, k
    sc = c["securityContext"]
    assert sc["readOnlyRootFilesystem"] and not sc["allowPrivilegeEscalation"] and sc["capabilities"]["drop"] == ["ALL"]
    assert spec["securityContext"]["runAsNonRoot"] and spec["automountServiceAccountToken"] is False
    svc = _get(PHX, "Service", "phoenix")
    assert svc["spec"].get("type", "ClusterIP") == "ClusterIP" and [p["port"] for p in svc["spec"]["ports"]] == [6006]


def test_phoenix_network_no_outbound():
    """바깥 송신 없음: phoenix 네임스페이스는 기본 차단, 나가는 곳은 DNS와 docs Postgres 5432뿐. 들어오는 곳은 docflow·워커의 6006뿐"""
    _get(PHX, "NetworkPolicy", "default-deny")
    eg = _get(PHX, "NetworkPolicy", "phoenix-egress")["spec"]["egress"]
    assert len(eg) == 1 and eg[0]["ports"] == [{"protocol": "TCP", "port": 5432}]
    assert eg[0]["to"] == [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "docs"}},
                            "podSelector": {"matchLabels": {"app": "postgres"}}}]
    for d in PHX:
        if d and d["kind"] == "NetworkPolicy":
            for rule in d["spec"].get("egress", []):
                assert all("ipBlock" not in t for t in rule.get("to", [])), d["metadata"]["name"]
    ing = _get(PHX, "NetworkPolicy", "phoenix-from-docflow")["spec"]["ingress"]
    assert ing[0]["ports"] == [{"protocol": "TCP", "port": 6006}]
    # docs 쪽: docflow·워커 → phoenix 6006, phoenix → postgres 5432
    eg2 = _get(DOCS, "NetworkPolicy", "docflow-to-phoenix")["spec"]
    assert eg2["egress"][0]["ports"] == [{"protocol": "TCP", "port": 6006}]
    in2 = _get(DOCS, "NetworkPolicy", "postgres-from-phoenix")["spec"]
    assert in2["podSelector"] == {"matchLabels": {"app": "postgres"}} and in2["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 5432}]


def test_docflow_trace_endpoint_set_and_internal():
    """docflow·워커는 클러스터 안 Phoenix로만 보낸다 (주소 검사를 통과하는 내부 이름)"""
    for name, cname in (("docflow", "docflow"), ("docflow-worker", "worker")):
        c = next(x for x in _get(DOCS, "Deployment", name)["spec"]["template"]["spec"]["containers"] if x["name"] == cname)
        url = _env(c)[tracing.ENDPOINT_ENV]["value"]
        assert url == "http://phoenix.phoenix.svc.cluster.local:6006/v1/traces"
        tracing.check_endpoint(url)


def test_phoenix_in_offline_bundle():
    """폐쇄망 설치 묶음: 덧씌움이 phoenix.yaml을 싣고, 묶음 이미지 목록(build_bundle.sh)·설치(install.sh)·DB 준비 스크립트에 들어 있다"""
    kz = yaml.safe_load((ROOT / "k8s/offline/kustomization.yaml").read_text(encoding="utf-8"))
    assert "../phoenix.yaml" in kz["resources"]
    bb = (ROOT / "scripts/offline/build_bundle.sh").read_text(encoding="utf-8")
    assert '"$SRC/k8s/phoenix.yaml"' in bb and "smoke_test.sh phoenix_db.sh; do" in bb
    assert "k8s/offline/llm.yaml k8s/phoenix.yaml \\" in bb  # --refresh: 이미지 다이제스트가 든 매니페스트가 바뀌면 거절
    inst = (ROOT / "scripts/offline/install.sh").read_text(encoding="utf-8")
    assert 'sh "$B/scripts/phoenix_db.sh"' in inst and "-n phoenix rollout status deploy/phoenix" in inst
    assert "|| { PHOENIX_OK=0;" in inst  # Phoenix 실패가 설치(첫 관리자)를 멈추지 않는다


# 가짜 kubectl — phoenix_db.sh가 부르는 것만. OLD=1이면 맥의 1.15처럼 '--dry-run=client'를 거절한다
FAKE_KUBECTL_PHX = r"""#!/bin/sh
echo "$*" >> "$FAKE/calls"
case " $* " in *" --dry-run=client "*)
  [ "$OLD" = 1 ] && { echo 'error: invalid argument "client" for "--dry-run" flag' >&2; exit 1; } ;; esac
case "$*" in
  "get namespace phoenix"|"-n phoenix get secret phoenix-pg") exit 0 ;;
  "-n docs get configmap docflow-ca -o jsonpath="*) echo "FAKE-CA" ;;
  "create configmap dry-run-probe "*) echo "configmap/dry-run-probe" ;;
  "-n phoenix create configmap docflow-ca "*) echo "kind: ConfigMap" ;;
  "apply -f -") cat > "$FAKE/applied" ;;
  "-n phoenix get secret phoenix-pg -o jsonpath="*) printf 'YWJjMTIz' ;;
  "-n docs exec "*) cat > /dev/null ;;
  *) echo "fake kubectl: 모르는 명령: $*" >&2; exit 2 ;;
esac
"""


@pytest.mark.parametrize("old,dry", [("1", "--dry-run"), ("0", "--dry-run=client")])
def test_phoenix_db_dry_run_flag_fits_kubectl(old, dry):
    """맥 kubectl 1.15는 '--dry-run=client'를 거절한다 → phoenix_db.sh가 되는 쪽을 골라 ConfigMap docflow-ca를 넣는다
    (2026-12-03 맥 배포가 이 줄에서 멈춤, https://github.com/reddol18/docflow/issues/23)"""
    from test_disk_check import RUNNER, run_code
    if RUNNER is None:
        pytest.skip("sh도 WSL도 없음")
    code = (
        # 실제 클러스터로 새지 않게: KUBECTL 지우고 KUBECONFIG 없음. 임시 폴더는 trap으로 지운다
        'unset KUBECTL; export KUBECONFIG=/dev/null; B=$(mktemp -d); trap \'rm -rf "$B"\' EXIT;'
        ' mkdir -p "$B/bin" "$B/state"; export FAKE="$B/state" OLD=' + old + ';'
        " cat > \"$B/bin/kubectl\" <<'EOF'\n" + FAKE_KUBECTL_PHX + "EOF\n"
        'chmod +x "$B/bin/kubectl"; tr -d "\\r" < scripts/offline/phoenix_db.sh > "$B/phoenix_db.sh";'
        ' PATH="$B/bin:$PATH" sh "$B/phoenix_db.sh"; echo "rc=$?"; echo "--calls"; cat "$FAKE/calls";'
        ' echo "--applied"; cat "$FAKE/applied" 2>/dev/null'
    )
    _, out = run_code(code)
    assert "rc=0" in out, out
    calls = out.split("--calls", 1)[1].split("--applied", 1)[0].splitlines()
    cm = [c for c in calls if c.startswith("-n phoenix create configmap docflow-ca ")]
    assert len(cm) == 1 and cm[0].split()[-3:] == [dry, "-o", "yaml"], calls
    assert "kind: ConfigMap" in out.split("--applied", 1)[1]
    assert any(c.startswith("-n docs exec -i deploy/postgres ") for c in calls)
    assert "abc123" not in "\n".join(calls) and "abc123" not in out  # 가짜 비밀번호가 명령줄·출력에 없음

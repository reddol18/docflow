"""eval/gimhae_local.py (https://github.com/reddol18/docflow/issues/160) — 김해 자료를 이 PC 밖으로 보내지 않는 가드.
모델·Qdrant를 부르지 않는다 (주소 검사·환경·정답 키만)."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location("gimhae_local", ROOT / "eval" / "gimhae_local.py")
gl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gl)


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1", "http://localhost:11435/v1/", "http://[::1]:11434/v1"])
def test_loopback_url_accepts_this_pc(url):
    assert gl.loopback_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1",          # OpenAI
    "https://127.0.0.1:11434/v1",         # https라도 — 이 PC Ollama는 http
    "http://192.168.0.10:11434/v1",       # 사설 IP (맥·다른 PC)
    "http://10.0.0.5:11434/v1",
    "http://ollama.llm.svc.cluster.local:11434/v1",
    "http://u:p@127.0.0.1:11434/v1",      # 주소 안 사용자·비밀번호
    "http://127.0.0.1:notaport/v1",
    "http://127.0.0.1.example.com/v1",
])
def test_loopback_url_rejects_outside(url):
    with pytest.raises(SystemExit):
        gl.loopback_url(url)


def test_local_env_is_local_bge_m3_without_openai():
    env = gl.local_env("http://127.0.0.1:11434/v1", Path("x"))
    assert env["LLM_PROVIDER"] == "local" and env["LLM_BASE_URL"] == "http://127.0.0.1:11434/v1"
    assert (env["EMBED_MODEL"], env["EMBED_DIM"]) == ("bge-m3", "1024")
    assert not any("OPENAI" in k for k in env)


def test_local_client_ignores_proxy_settings(monkeypatch):
    """프록시 환경변수가 있어도 루프백 요청을 프록시로 보내지 않는다 (PR 192 보안 리뷰)"""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example:3128")
    c = gl.local_client("http://127.0.0.1:11434/v1")
    assert c._client._trust_env is False
    assert not c._client._mounts or all(t is None for t in c._client._mounts.values())
    with pytest.raises(SystemExit):
        gl.local_client("https://api.openai.com/v1")


def test_query_year_is_int():
    """질의 파일 연도가 글자여도 정수 문서 연도와 견줄 수 있게 (PR 192 코드 리뷰)"""
    assert gl.query_year("1999") == 1999 and gl.query_year(1999) == 1999
    assert gl.query_year(None) is None and gl.query_year("") is None


def test_gold_keys_maps_doc_ids_to_vol_keys():
    by_doc = {"d1": ["v1/d1"], "d2": ["v1/d2", "v2/d2"]}
    assert gl.gold_keys(["d2", "d1", "없음"], by_doc) == ["v1/d2", "v2/d2", "v1/d1"]

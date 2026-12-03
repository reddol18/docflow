"""scripts/offline/ollama_model_lock.py — 폐쇄망 묶음 Ollama 모델 목록·sha256 고정 (https://github.com/reddol18/docflow/issues/160).
네트워크 없음. 가짜 모델 폴더(manifest + blob)로 write → verify → 바꿔치기·빠짐·남음을 본다."""
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

import pytest
import yaml

from app import model_lock as ml

REPO = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location("ollama_model_lock", REPO / "scripts" / "offline" / "ollama_model_lock.py")
oml = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oml)
LOCK = REPO / "scripts" / "offline" / "ollama_models.lock"


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _model(root, name, tag, blobs):
    """manifest 하나와 blob들을 만든다 → manifest 상대 경로"""
    (root / "blobs").mkdir(parents=True, exist_ok=True)
    digests = []
    for b in blobs:
        d = _sha(b)
        (root / "blobs" / f"sha256-{d}").write_bytes(b)
        digests.append(f"sha256:{d}")
    mf = Path("manifests/registry.ollama.ai/library") / name / tag
    (root / mf).parent.mkdir(parents=True, exist_ok=True)
    (root / mf).write_text(json.dumps({"schemaVersion": 2, "config": {"digest": digests[0]},
                                       "layers": [{"digest": d} for d in digests[1:]]}), encoding="utf-8")
    return mf.as_posix()


def _models(root):
    _model(root, "emb", "latest", [b"cfg-emb", b"weights-emb", b"license"])
    _model(root, "chat", "7b", [b"cfg-chat", b"weights-chat", b"license"])  # license blob은 두 모델이 함께 쓴다
    _model(root, "other", "1b", [b"cfg-other", b"weights-other"])  # lock에 없는 모델 — 폴더에 있어도 싣지 않는다
    return root


def test_write_then_verify_lists_manifest_and_blobs(tmp_path):
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    assert oml.write(root, lock, ["library/emb:latest", "library/chat:7b"]) == 0
    want = ml.parse(lock.read_text(encoding="utf-8"))
    assert len(want) == 2 + 5  # manifest 2 + blob 5 (license 하나를 함께 씀)
    assert not any("other" in p for p in want)
    out = tmp_path / "list.txt"
    assert oml.verify(root, lock, out) == 0
    assert out.read_text(encoding="utf-8").splitlines() == sorted(want)


def test_verify_fails_when_blob_swapped(tmp_path):
    """모델 폴더의 manifest가 다른 가중치를 가리키게 바뀌면(다시 받기·다른 판) 멈춘다"""
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    oml.write(root, lock, ["library/emb:latest"])
    _model(root, "emb", "latest", [b"cfg-emb", b"weights-emb-v2", b"license"])
    out = tmp_path / "list.txt"
    assert oml.verify(root, lock, out) == 1
    assert not out.exists()  # 다르면 묶을 목록을 쓰지 않는다


def test_verify_fails_when_blob_corrupted(tmp_path):
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    oml.write(root, lock, ["library/emb:latest"])
    (root / "blobs" / f"sha256-{_sha(b'weights-emb')}").write_bytes(b"tampered")
    assert oml.verify(root, lock) == 1


def test_verify_stops_when_manifest_missing(tmp_path):
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    oml.write(root, lock, ["library/emb:latest"])
    (root / "manifests/registry.ollama.ai/library/emb/latest").unlink()
    with pytest.raises(SystemExit):
        oml.verify(root, lock)


def _tar(path, root, names):
    with tarfile.open(path, "w") as t:
        for n in names:
            t.add(root / n, arcname=n)


def test_check_tar(tmp_path):
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    oml.write(root, lock, ["library/emb:latest", "library/chat:7b"])
    names = sorted(ml.parse(lock.read_text(encoding="utf-8")))
    good = tmp_path / "good.tar"
    _tar(good, root, names)
    assert oml.check_tar(good, lock) == 0
    short = tmp_path / "short.tar"
    _tar(short, root, names[1:])
    assert oml.check_tar(short, lock) == 1  # 빠짐
    extra = tmp_path / "extra.tar"
    _tar(extra, root, [*names, "manifests/registry.ollama.ai/library/other/1b"])
    assert oml.check_tar(extra, lock) == 1  # 남음


def test_check_tar_rejects_links_and_duplicates(tmp_path):
    root = _models(tmp_path / "m")
    lock = tmp_path / "ollama.lock"
    oml.write(root, lock, ["library/emb:latest"])
    names = sorted(ml.parse(lock.read_text(encoding="utf-8")))
    bad = tmp_path / "bad.tar"
    _tar(bad, root, names)
    with tarfile.open(bad, "a") as t:  # 같은 이름을 한 번 더 (뒤 것이 풀릴 때 앞 것을 덮는다)
        data = b"tampered"
        info = tarfile.TarInfo(names[0])
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    assert oml.check_tar(bad, lock) == 1


def test_model_name_shape():
    assert oml.manifest_path("library/bge-m3:latest") == "manifests/registry.ollama.ai/library/bge-m3/latest"
    for bad in ("bge-m3", "library/../x:1", "library/x:", "/library/x:1"):
        with pytest.raises(SystemExit):
            oml.manifest_path(bad)


def _offline_env():
    """k8s/offline/kustomization.yaml 패치의 API·워커 env → {컨테이너: {이름: 값}}"""
    k = yaml.safe_load((REPO / "k8s" / "offline" / "kustomization.yaml").read_text(encoding="utf-8"))
    out = {}
    for p in k["patches"]:
        doc = yaml.safe_load(p["patch"]) if isinstance(p.get("patch"), str) else None
        if isinstance(doc, dict) and doc.get("kind") == "Deployment":
            for c in doc["spec"]["template"]["spec"]["containers"]:
                out[c["name"]] = {e["name"]: e.get("value") for e in c.get("env", []) if "value" in e}
    return out


def test_offline_no_match_threshold_auto_on_api():
    """폐쇄망 설치판 /search '없음' 하한 = auto (bge-m3 0.578, 2026-12-03 사용자 결정). /search는 API만 — 워커에는 없다"""
    from app import retrieval
    envs = _offline_env()
    assert envs["docflow"]["SEARCH_NO_MATCH_THRESHOLD"] == "auto"
    assert "SEARCH_NO_MATCH_THRESHOLD" not in envs["worker"]
    assert retrieval.NO_MATCH_THRESHOLD[envs["docflow"]["EMBED_MODEL"]] == 0.578


def test_repo_lock_covers_offline_models():
    """저장소 lock이 폐쇄망 설치판(k8s/offline)이 쓰는 모델 4가지(추출·답변·판독·임베딩)를 모두 싣고, 임베딩은 bge-m3 1024차원"""
    want = ml.parse(LOCK.read_text(encoding="utf-8"))
    manifests = {p.removeprefix("manifests/registry.ollama.ai/library/").replace("/", ":") for p in want
                 if p.startswith("manifests/")}
    envs = _offline_env()
    assert set(envs) == {"docflow", "worker"}
    for env in envs.values():
        used = {env[k] for k in ("EXTRACT_MODEL", "CHAT_MODEL", "CELL_MODEL", "EMBED_MODEL")}
        assert {m if ":" in m else f"{m}:latest" for m in used} <= manifests
        assert (env["EMBED_MODEL"], env["EMBED_DIM"]) == ("bge-m3", "1024")
    # blob 줄의 해시 = 이름 (Ollama blob은 내용의 sha256)
    for p, h in want.items():
        if p.startswith("blobs/"):
            assert p == f"blobs/sha256-{h}"

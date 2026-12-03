"""폐쇄망 묶음의 Ollama 모델을 목록·sha256으로 고정한다 (https://github.com/reddol18/docflow/issues/160, #102 방식).

묶음(scripts/offline/build_bundle.sh)은 모델 폴더(이 PC E:\\dev\\models, 읽기만)에서 모델 manifest와 그 blob을 꺼내 싣는다.
blob 이름은 내용의 sha256이라 깨진 파일은 걸러지지만, 폴더의 모델이 바뀌면(다시 받기·다른 판 태그) 다른 가중치가 그대로 묶음에
들어간다. 그래서 실을 파일(manifest + manifest가 가리키는 blob)의 목록·sha256을 scripts/offline/ollama_models.lock에 고정하고,
묶기 전에 모델 폴더를, 묶은 뒤에 묶음 tar를 lock과 견준다 — 빠짐·남음·해시 다름이 하나라도 있으면 0이 아닌 값으로 끝나
묶음 만들기가 멈춘다. 실을 모델 목록도 lock의 manifest 줄에서 정해진다 (모델을 더하거나 바꾸려면 lock을 다시 만든다).

  python3 -I scripts/offline/ollama_model_lock.py verify <모델 폴더> <lock> [<tar -T 목록 파일>]  # 묶기 전 (build_bundle.sh)
  python3 -I scripts/offline/ollama_model_lock.py check-tar <ollama-models.tar> <lock>           # 묶은 뒤 tar 안 파일
  python3 -I scripts/offline/ollama_model_lock.py write <모델 폴더> <lock> <모델>...              # 모델을 바꿀 때만
      <모델> = library/bge-m3:latest 꼴 (registry.ollama.ai 아래 manifests 경로의 이름:태그)

lock 형식은 app/models.lock과 같다(`<sha256>  <모델 폴더 기준 경로>`, 경로 순, #은 머리말). 표준 라이브러리만
(app/model_lock.py의 parse·compare를 쓴다, 시험: tests/test_ollama_model_lock.py).
"""
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # python -I: 저장소 뿌리 (app/model_lock.py)
    sys.path.insert(0, str(ROOT))

from app import model_lock as ml  # noqa: E402

REGISTRY = "manifests/registry.ollama.ai"
HEADER = (
    "# 자동 생성 — 손으로 고치지 않는다. 폐쇄망 묶음에 싣는 Ollama 모델(manifest + blob)의 목록·sha256\n"
    "# (https://github.com/reddol18/docflow/issues/160). scripts/offline/build_bundle.sh가 묶기 전 모델 폴더와,\n"
    "# 묶은 뒤 models/ollama-models.tar와 견준다 — 다르면 묶음 만들기 실패. 실을 모델도 이 파일의 manifest 줄에서 정해진다.\n"
    "# 모델을 바꿀 때만 다시 만든다: python3 -I scripts/offline/ollama_model_lock.py write <모델 폴더> <이 파일> <모델>...\n"
)
_MODEL = re.compile(r"^([a-z0-9][a-z0-9._-]*)/([a-z0-9][a-z0-9._-]*):([A-Za-z0-9][A-Za-z0-9._-]*)$")
_DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")


def manifest_path(model):
    """'library/bge-m3:latest' → 'manifests/registry.ollama.ai/library/bge-m3/latest'"""
    m = _MODEL.match(model)
    if not m:
        raise SystemExit(f"모델 이름은 <이름공간>/<이름>:<태그> 꼴 (예: library/bge-m3:latest): {model!r}")
    return f"{REGISTRY}/{m.group(1)}/{m.group(2)}/{m.group(3)}"


def blobs_of(manifest_bytes, where):
    """manifest JSON → 가리키는 blob 경로 목록 (config + layers). digest가 sha256 꼴이 아니면 멈춘다"""
    try:
        doc = json.loads(manifest_bytes)
        digests = [doc["config"]["digest"], *(x["digest"] for x in doc["layers"])]
    except (ValueError, KeyError, TypeError):
        raise SystemExit(f"Ollama manifest를 읽을 수 없음: {where}") from None
    out = []
    for d in digests:
        m = _DIGEST.match(str(d))
        if not m:
            raise SystemExit(f"manifest의 digest가 sha256 꼴이 아님: {where}")
        out.append(f"blobs/sha256-{m.group(1)}")
    return out


def files_for(models_dir, manifests):
    """manifest 경로들 → 실을 파일(manifest + blob) 경로 집합. 모델 폴더의 manifest를 읽는다"""
    root = Path(models_dir)
    out = set()
    for mf in manifests:
        p = root / mf
        if p.is_symlink() or not p.is_file():
            raise SystemExit(f"모델 manifest 없음(또는 일반 파일 아님): {mf}")
        out.add(mf)
        out.update(blobs_of(p.read_bytes(), mf))
    return out


def lock_manifests(want):
    """lock 항목 중 manifest 줄. 하나도 없으면 멈춘다"""
    mfs = sorted(p for p in want if p.startswith(REGISTRY + "/"))
    if not mfs:
        raise SystemExit("lock에 모델 manifest 줄이 없음")
    return mfs


def hash_files(models_dir, paths):
    root = Path(models_dir)
    have = {}
    for rel in sorted(paths):
        p = root / rel
        if p.is_symlink() or not p.is_file():
            raise SystemExit(f"모델 파일 없음(또는 일반 파일 아님): {rel}")
        have[rel] = ml.sha256_file(p)
    return have


def report(want, have, lock_path, what):
    """맞으면 0, 다르면 1 (무엇이 다른지 표준 오류로)"""
    missing, extra, changed = ml.compare(want, have)
    if missing or extra or changed:
        for label, paths in (("빠짐", missing), ("남음(lock에 없음)", extra), ("해시 다름", changed)):
            for p in paths:
                print(f"!! Ollama 모델 {label}: {p}", file=sys.stderr)
        print(f"!! Ollama 모델 불일치({what}): 빠짐 {len(missing)} · 남음 {len(extra)} · 해시 다름 {len(changed)} — "
              f"{lock_path}와 다름. 모델을 일부러 바꾼 것이면 write로 lock을 다시 만들어 확인 뒤 커밋", file=sys.stderr)
        return 1
    n = len(lock_manifests(want))
    print(f"Ollama 모델 일치({what}): 모델 {n}개 · 파일 {len(want)}개 = {lock_path}")
    return 0


def verify(models_dir, lock_path, list_out=None):
    """모델 폴더의 manifest(lock에 적힌 것)와 그 blob을 lock과 견준다. 맞으면 tar -T 목록(경로 순)을 list_out에 쓴다"""
    want = ml.parse(Path(lock_path).read_text(encoding="utf-8"))
    paths = files_for(models_dir, lock_manifests(want))
    have = hash_files(models_dir, paths)
    rc = report(want, have, lock_path, "모델 폴더")
    if rc == 0 and list_out:
        Path(list_out).write_text("".join(f"{p}\n" for p in sorted(have)), encoding="utf-8")
    return rc


def check_tar(tar_path, lock_path):
    """묶음의 models/ollama-models.tar 안 파일이 lock 그대로인지 — 일반 파일만, 겹친 이름·링크·특수 파일이 있으면 다름"""
    want = ml.parse(Path(lock_path).read_text(encoding="utf-8"))
    have, bad = {}, []
    with tarfile.open(tar_path, "r:") as t:
        for m in t:
            if m.isdir():
                continue
            name = m.name.removeprefix("./")
            if not m.isfile() or name in have or name.startswith("/") or ".." in name.split("/"):
                bad.append(name)
                continue
            have[name] = hashlib.file_digest(t.extractfile(m), "sha256").hexdigest()
    if bad:
        for b in bad:
            print(f"!! tar에 일반 파일이 아니거나 겹친 이름: {b}", file=sys.stderr)
        return 1
    return report(want, have, lock_path, "묶음 tar")


def write(models_dir, lock_path, models):
    if not models:
        raise SystemExit("write에 모델을 하나 이상 준다 (예: library/bge-m3:latest)")
    paths = files_for(models_dir, [manifest_path(m) for m in models])
    have = hash_files(models_dir, paths)
    Path(lock_path).write_bytes((HEADER + "".join(f"{have[p]}  {p}\n" for p in sorted(have))).encode("utf-8"))
    print(f"Ollama 모델 lock 씀: 모델 {len(models)}개 · 파일 {len(have)}개 → {lock_path}")
    return 0


def main(argv):
    if len(argv) >= 3 and argv[0] == "verify" and len(argv) <= 4:
        return verify(argv[1], argv[2], argv[3] if len(argv) == 4 else None)
    if len(argv) == 3 and argv[0] == "check-tar":
        return check_tar(argv[1], argv[2])
    if len(argv) >= 3 and argv[0] == "write":
        return write(argv[1], argv[2], argv[3:])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

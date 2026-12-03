#!/bin/sh
# 맥에서: 운영 추적 Phoenix 올리기 (https://github.com/reddol18/docflow/issues/23, k8s/phoenix.yaml). 보통은 Windows의 scripts/phoenix.ps1이
# 복사한 뒤 부른다. 배치: 이 파일·phoenix_db.sh·disk_check.sh는 ~/doc_platform/scripts, 매니페스트는 ~/doc_platform/k8s.
#   sh ~/doc_platform/scripts/phoenix.sh    디스크 확인 → 저장소 준비(phoenix_db.sh) → apply → 준비 대기
# 이미지는 처음 한 번 받는다 (amd64 압축 약 316MB — 맥은 arm64 약 312MB, 풀면 그 2~3배) → 디스크 확인은 1GB를 더 쓴다고 보고 한다.
# docflow·워커는 k8s/docs.yaml의 TRACE_OTLP_ENDPOINT로 이미 보내고 있다 (Phoenix가 없던 동안은 추적만 빠졌다) — 다시 띄우지 않는다.
set -eu
export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"
# 디스크 확인의 시험 값·바꾼 기준은 늘 지운다 (scripts/mac/deploy.sh와 같은 목록)
unset DISK_TEST_IMG_PCT DISK_TEST_IMG_SIZE_GB DISK_TEST_VM_AVAIL_GB DISK_TEST_HOST_AVAIL_GB DISK_GC_HIGH_PCT DISK_GC_LOW_PCT DISK_GC_QUERY DISK_GC_MARGIN_PCT DISK_GC_REBUILD_MARGIN_PCT DISK_IMAGE_FS DISK_MIN_VM_GB DISK_MIN_HOST_GB
HERE=$(cd "$(dirname "$0")" && pwd)

echo "== 디스크 여유 확인 (Phoenix 이미지 처음 받기 1GB)"
sh "$HERE/disk_check.sh" 1 </dev/null || { echo "디스크 여유가 모자람 — Phoenix를 올리지 않음 (위 메시지)" >&2; exit 1; }

echo "== 저장소 준비 (docs Postgres의 사용자·DB phoenix, Secret·CA)"
kubectl rollout status deploy/postgres -n docs --timeout=120s </dev/null
sh "$HERE/phoenix_db.sh" </dev/null

echo "== apply → 준비 대기"
kubectl apply -f "$HERE/../k8s/phoenix.yaml" </dev/null
kubectl rollout status deploy/phoenix -n phoenix --timeout=600s </dev/null \
  || { kubectl logs deploy/phoenix -n phoenix --tail=40 </dev/null || true; exit 1; }
kubectl get pods -n phoenix </dev/null
echo "== 화면: 맥에서 kubectl port-forward -n phoenix svc/phoenix 6006:6006 → 이 PC에서 ssh -L 6006:127.0.0.1:6006 → http://localhost:6006"

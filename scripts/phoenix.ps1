<#
운영 추적 Phoenix를 맥 k3s(phoenix 네임스페이스)에 올린다 (https://github.com/reddol18/docflow/issues/23, k8s/phoenix.yaml).

  $env:DOCFLOW_MAC = "user@host"
  .\scripts\phoenix.ps1     # 복사 → 맥 scripts/mac/phoenix.sh (디스크 확인 → 저장소 준비 → apply → 준비 대기)

docflow·워커 쪽 설정(TRACE_OTLP_ENDPOINT·NetworkPolicy)은 k8s/docs.yaml에 있어 .\scripts\deploy.ps1이 올린다 — 순서는 상관없다
(Phoenix가 없는 동안은 추적만 빠진다). 비밀값(Postgres 사용자 phoenix 비밀번호)은 맥에서 무작위로 만들고 화면·저장소에 남기지 않는다.
#>
param(
    [string]$Mac = $env:DOCFLOW_MAC
)
$ErrorActionPreference = "Stop"
if (-not $Mac) { throw "맥 주소가 없습니다: -Mac user@host 또는 `$env:DOCFLOW_MAC" }
$root = Split-Path $PSScriptRoot -Parent
# 맥 명령은 Invoke-Mac·Copy-ToMac로만 — ssh 옵션·시간 제한은 그 한 곳 (https://github.com/reddol18/docflow/issues/117)
. (Join-Path $PSScriptRoot "lib/remote.ps1")

Invoke-Mac -Mac $Mac -Script "mkdir -p ~/doc_platform/scripts ~/doc_platform/k8s" -Stream -FailMessage "맥 접속 실패"
Copy-ToMac -Mac $Mac -Path (Join-Path $root "scripts/mac/phoenix.sh"), (Join-Path $root "scripts/offline/phoenix_db.sh"), (Join-Path $root "scripts/mac/disk_check.sh") -Destination "doc_platform/scripts/" -FailMessage "복사 실패 (scripts)"
Copy-ToMac -Mac $Mac -Path (Join-Path $root "k8s/phoenix.yaml") -Destination "doc_platform/k8s/" -FailMessage "복사 실패 (phoenix.yaml)"
# 디스크 확인·이미지 받기·롤아웃 대기(600초)를 덮는 시간 제한
Invoke-Mac -Mac $Mac -Script "sh ~/doc_platform/scripts/phoenix.sh" -Stream -TimeoutSec 1200 -FailMessage "Phoenix 올리기 실패 (위 메시지)"

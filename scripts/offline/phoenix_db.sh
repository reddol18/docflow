#!/bin/sh
# Phoenix 저장소 준비 (https://github.com/reddol18/docflow/issues/23, k8s/phoenix.yaml 머리말 '저장소'). 여러 번 돌려도 된다.
#   KUBECTL="k3s kubectl" sh phoenix_db.sh     (폐쇄망 install.sh)
#   sh ~/doc_platform/scripts/phoenix_db.sh    (맥 scripts/mac/phoenix.sh — 기본 kubectl)
# 하는 일 (값은 찍지 않는다):
#   1) phoenix 네임스페이스 (없으면 만든다 — 레이블은 뒤의 apply가 k8s/phoenix.yaml대로)
#   2) Secret phoenix/phoenix-pg(password): 없을 때만 영숫자 무작위로 만든다 (URL에 그대로 넣을 수 있게)
#   3) ConfigMap phoenix/docflow-ca: docs의 내부 CA 인증서(공개 값)를 복사 — Postgres TLS verify-full용
#   4) docs Postgres 안(파드 안 소켓, trust)에서 사용자 phoenix(로그인만, 관리 권한 없음)·DB phoenix(소유자 phoenix)를 만들고
#      비밀번호를 Secret 값으로 맞춘다. phoenix·docflow 두 DB의 PUBLIC CONNECT·TEMPORARY를 거둔다 (phoenix 사용자는 docflow DB에 못 붙음).
#      비밀번호는 psql 표준 입력으로만 넘긴다 (명령줄·환경 변수에 없음). 그 문장이 서버 로그에 남지 않게
#      (성공 — log_statement, 실패 — log_min_error_statement) 그 문장 동안만 끈다 (docflow는 이미지가 만든 관리 사용자라 바꿀 수 있다)
# 필요한 것: docs/postgres가 떠 있음, docs/docflow-ca가 있음.
set -eu
K=${KUBECTL:-kubectl}
say() { printf '[phoenix_db] %s\n' "$*"; }
# 맥 kubectl은 1.15라 '--dry-run=client'가 없다(scripts/mac/kube_put.sh와 같은 확인) → 되는 쪽을 고른다. k3s kubectl은 client.
DRY=--dry-run=client
$K create configmap dry-run-probe --from-literal=a=b $DRY -o name >/dev/null 2>&1 </dev/null || DRY=--dry-run

$K get namespace phoenix >/dev/null 2>&1 || { $K create namespace phoenix >/dev/null; say "namespace phoenix 만듦"; }

if $K -n phoenix get secret phoenix-pg >/dev/null 2>&1; then
  say "secret phoenix/phoenix-pg: 있음 (그대로)"
else
  head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 \
    | $K -n phoenix create secret generic phoenix-pg --from-file=password=/dev/stdin >/dev/null
  say "secret phoenix/phoenix-pg: 새로 만듦"
fi

tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT
$K -n docs get configmap docflow-ca -o jsonpath='{.data.ca\.crt}' > "$tmp"
[ -s "$tmp" ] || { echo "docs/docflow-ca에 ca.crt가 없음 — 멈춤" >&2; exit 1; }
$K -n phoenix create configmap docflow-ca --from-file=ca.crt="$tmp" $DRY -o yaml | $K apply -f - >/dev/null
say "configmap phoenix/docflow-ca: docs와 같게"

# base64 풀기: 맥 옛 판은 -D, GNU는 -d
if printf 'YQ==' | base64 -d >/dev/null 2>&1; then B64D="base64 -d"; else B64D="base64 -D"; fi
pw=$($K -n phoenix get secret phoenix-pg -o jsonpath='{.data.password}' | $B64D)
case "$pw" in "" | *[!A-Za-z0-9]*) echo "phoenix-pg password는 [A-Za-z0-9]+ 이어야 함 — 멈춤" >&2; exit 1;; esac
# 표준 입력으로 SQL (비밀번호는 \set 한 줄 — psql 변수 :'pw'가 따옴표를 붙인다)
{ printf "\\\\set pw '%s'\n" "$pw"
  cat <<'SQL'
SELECT 'CREATE ROLE phoenix LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'phoenix') \gexec
SET log_min_error_statement = panic;
SET log_statement = 'none';
ALTER ROLE phoenix WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'pw';
RESET log_statement;
RESET log_min_error_statement;
SELECT 'CREATE DATABASE phoenix OWNER phoenix' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'phoenix') \gexec
REVOKE CONNECT, TEMPORARY ON DATABASE phoenix FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE docflow FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE phoenix TO phoenix;
SQL
} | $K -n docs exec -i deploy/postgres -c postgres -- psql -X -q -v ON_ERROR_STOP=1 -U docflow -d docflow -f - >/dev/null
unset pw
say "Postgres: 사용자·DB phoenix 준비됨 (docflow DB에는 못 붙음)"

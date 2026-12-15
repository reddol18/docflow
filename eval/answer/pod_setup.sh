#!/bin/sh
# 런파드 파드에 답변 심판 Ollama를 준비한다 (https://github.com/reddol18/docflow/issues/195 E).
# 이 PC eval/answer/pod_judge.ps1이 ssh 표준 입력으로 보내 돌린다 (sh -s). 파드에서 직접: MODEL=... sh pod_setup.sh
# 하는 일 (차례로):
#   1. 디스크 여유 확인 — 모델 폴더에 NEED_GB 이상 (모델이 이미 있으면 건너뜀)
#   2. Ollama 설치, 판 고정(OLLAMA_VERSION — W49 #157·#158 측정과 같은 0.40.16). 이미 그 판이면 건너뜀
#   3. 127.0.0.1에만 묶어 띄움 (밖에서는 SSH 터널로만 닿는다). 이미 떠 있으면 판만 확인
#   4. 모델 받기, 다이제스트가 W49 기록(EXPECT_DIGEST)과 같은지 확인 — 다르면 멈춤 (EXPECT_DIGEST=''이면 확인 안 함)
#   5. 모델을 GPU에 올림(예열, keep_alive) — 첫 채점 질의가 적재 시간을 먹지 않게
# 출력: 단계마다 'POD_STEP <단계> <초>' 한 줄, 끝에 'POD_READY …' 한 줄. 실패하면 'POD_FAIL <이유>'와 종료 코드 1.
# 키·비밀은 쓰지 않는다 — 모델은 공개 Ollama 레지스트리에서 받고, 이 스크립트는 환경변수의 키를 읽지 않는다.
set -eu

OLLAMA_VERSION="${OLLAMA_VERSION:-0.40.16}"
MODEL="${MODEL:-qwen3:30b-a3b-instruct-2507-q4_K_M}"
EXPECT_DIGEST="${EXPECT_DIGEST-19e422b0231392335cfc49cfd172de7034bb1aeabb08aa307cce745c60b272fe}"
PORT="${PORT:-11434}"
NEED_GB="${NEED_GB:-25}"         # 모델 약 18.6GB + 여유
KEEP_ALIVE="${KEEP_ALIVE:-3h}"   # 채점 내내 GPU에 둔다 (파드를 끄면 사라짐)
# 모델 폴더: /workspace(볼륨)와 컨테이너 디스크($HOME) 중 여유가 큰 쪽 — 2026-12-15 파드는 볼륨 20GB(여유 18)·컨테이너 40GB라
# /workspace 고정이면 모자랐다. 이미 모델이 든 쪽이 있으면 그쪽을 쓴다
if [ -z "${MODELS_DIR:-}" ]; then
  _free() { mkdir -p "$1" 2>/dev/null; df -Pk "$1" 2>/dev/null | awk 'NR==2{printf "%d", $4/1048576}'; }
  _c1=/workspace/ollama-models; _c2="$HOME/.ollama/models"
  if [ -d "$_c1/manifests" ]; then MODELS_DIR=$_c1
  elif [ -d "$_c2/manifests" ]; then MODELS_DIR=$_c2
  elif [ -d /workspace ] && [ "$(_free $_c1)" -ge "$(_free $_c2)" ]; then MODELS_DIR=$_c1
  else MODELS_DIR=$_c2; fi
fi
BASE="http://127.0.0.1:$PORT"
LOG=/tmp/pod_setup
mkdir -p "$LOG" "$MODELS_DIR"
: >"$LOG/steps.txt"  # POD_ 줄을 여기에도 — pod_judge.ps1이 화면 출력과 따로 읽어 단계별 초를 요약한다

say() { echo "$*"; echo "$*" >>"$LOG/steps.txt"; }
fail() { say "POD_FAIL $*"; exit 1; }
now() { date +%s; }
step() { say "POD_STEP $1 $2"; }
case "$MODEL" in *[!A-Za-z0-9._:/-]*|'') fail "모델 이름이 이상함: $MODEL" ;; esac
case "$OLLAMA_VERSION" in *[!0-9.]*|'') fail "Ollama 판이 이상함: $OLLAMA_VERSION" ;; esac
command -v curl >/dev/null 2>&1 || fail "curl 없음"

ollama_ver() { ollama --version 2>/dev/null | grep -o '[0-9][0-9.]*[0-9]' | tail -n 1 || true; }
up() { curl -fsS -m 3 "$BASE/api/version" 2>/dev/null; }
digest_of() {  # /api/tags에서 그 모델의 다이제스트 (python3 없으면 ollama list의 ID 12자)
  if command -v python3 >/dev/null 2>&1; then
    curl -fsS -m 10 "$BASE/api/tags" | python3 -c 'import json,sys
m=sys.argv[1]
for x in json.load(sys.stdin).get("models",[]):
    if m in (x.get("name"),x.get("model")): print(x.get("digest","")); break' "$MODEL"
  else
    OLLAMA_HOST="127.0.0.1:$PORT" ollama list 2>/dev/null | awk -v m="$MODEL" '$1==m{print $2}'
  fi
}

# 0. 하드웨어 (기록용)
if command -v nvidia-smi >/dev/null 2>&1; then
  say "POD_GPU $(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | head -n 1)"
else
  say "POD_GPU 없음 (nvidia-smi 없음) — CPU로는 너무 느리다"
fi

# 1. 디스크 여유
t=$(now)
have_model=0
[ -d "$MODELS_DIR/manifests" ] && find "$MODELS_DIR/manifests" -type f 2>/dev/null | grep -q "$(echo "$MODEL" | sed 's/:.*//')" && have_model=1
avail_gb=$(df -Pk "$MODELS_DIR" | awk 'NR==2{printf "%d", $4/1048576}')
say "POD_DISK dir=$MODELS_DIR avail_gb=$avail_gb need_gb=$NEED_GB have_model=$have_model"
if [ "$have_model" -eq 0 ] && [ "$avail_gb" -lt "$NEED_GB" ]; then
  fail "디스크 여유 ${avail_gb}GB < ${NEED_GB}GB ($MODELS_DIR) — 컨테이너·볼륨 디스크를 늘린 파드로"
fi
step disk_check $(( $(now) - t ))

# 2. Ollama 설치 (판 고정)
t=$(now)
if command -v ollama >/dev/null 2>&1 && [ "$(ollama_ver)" = "$OLLAMA_VERSION" ]; then
  say "POD_INFO Ollama $OLLAMA_VERSION 이미 설치됨"
else
  if ! command -v zstd >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    (apt-get update -qq && apt-get install -y -qq zstd) >"$LOG/apt.log" 2>&1 || say "POD_INFO zstd 설치 실패 (설치 스크립트가 tgz면 괜찮다)"
  fi
  curl -fsSL -m 60 https://ollama.com/install.sh -o "$LOG/install.sh" || fail "Ollama 설치 스크립트 받기 실패"
  OLLAMA_VERSION="$OLLAMA_VERSION" sh "$LOG/install.sh" >"$LOG/install.log" 2>&1 || { tail -n 20 "$LOG/install.log"; fail "Ollama 설치 실패"; }
  got=$(ollama_ver)
  [ "$got" = "$OLLAMA_VERSION" ] || fail "설치된 Ollama 판 $got ≠ $OLLAMA_VERSION"
fi
step install $(( $(now) - t ))

# 3. 127.0.0.1에만 띄우기 (install.sh가 systemd로 띄운 0.0.0.0 서버가 있으면 그 포트와 겹치지 않게 같은 PORT를 쓰기 전에 확인)
t=$(now)
if v=$(up); then
  say "POD_INFO 이미 떠 있음: $v"
  case "$v" in *"$OLLAMA_VERSION"*) ;; *) fail "떠 있는 Ollama 판이 다름: $v" ;; esac
else
  OLLAMA_HOST="127.0.0.1:$PORT" OLLAMA_MODELS="$MODELS_DIR" OLLAMA_KEEP_ALIVE="$KEEP_ALIVE" \
    nohup ollama serve >"$LOG/serve.log" 2>&1 &
  i=0
  until up >/dev/null; do
    i=$((i + 1)); [ $i -gt 120 ] && { tail -n 20 "$LOG/serve.log"; fail "Ollama가 60초 안에 뜨지 않음"; }
    sleep 0.5
  done
fi
# 밖(0.0.0.0·다른 주소)에 열린 Ollama 포트가 없는지 (ss·netstat 중 있는 것으로)
if command -v ss >/dev/null 2>&1; then
  ss -ltn 2>/dev/null | awk '{print $4}' | grep -E ":$PORT\$" | grep -vqE '^(127\.0\.0\.1|\[::1\]):' && fail "Ollama 포트 $PORT가 127.0.0.1 밖에도 열려 있음"
fi
step startup $(( $(now) - t ))

# 4. 모델 받기·다이제스트 확인
t=$(now)
OLLAMA_HOST="127.0.0.1:$PORT" ollama pull "$MODEL" >"$LOG/pull.log" 2>&1 || { tail -n 5 "$LOG/pull.log"; fail "모델 받기 실패: $MODEL"; }
dig=$(digest_of)
[ -n "$dig" ] || fail "받은 모델의 다이제스트를 못 읽음: $MODEL"
if [ -n "$EXPECT_DIGEST" ]; then
  case "$EXPECT_DIGEST" in "$dig"*) ;; *) fail "다이제스트 $dig ≠ W49 기록 $EXPECT_DIGEST — 같은 모델이 아니다" ;; esac
fi
step download $(( $(now) - t ))

# 5. 모델 올리기 (예열)
t=$(now)
curl -fsS -m 600 "$BASE/api/generate" -d "{\"model\":\"$MODEL\",\"prompt\":\"\",\"keep_alive\":\"$KEEP_ALIVE\"}" >"$LOG/warm.log" 2>&1 \
  || { tail -c 500 "$LOG/warm.log"; fail "모델 올리기 실패"; }
say "POD_PS $(OLLAMA_HOST="127.0.0.1:$PORT" ollama ps 2>/dev/null | awk 'NR==2' || true)"
step load $(( $(now) - t ))

say "POD_READY ollama=$(ollama_ver) model=$MODEL digest=$dig port=$PORT bind=127.0.0.1 models_dir=$MODELS_DIR"

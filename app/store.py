"""저장소: 파일(쪽 이미지·OCR·잘라낸 칸), Postgres(문서 색인·비용 장부·LangGraph 체크포인트), Qdrant(벡터)."""
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from app import fields
from app.workflow import CONFIRMED

DATA = Path(os.environ.get("DATA_DIR", "/data"))
PG_URL = os.environ.get("PG_URL", "postgresql://docflow@postgres:5432/docflow")
QDRANT_URL = os.environ.get("QDRANT_URL", "http://qdrant:6333")

# ---------- 임베딩 모델·차원 → Qdrant 모음 (https://github.com/reddol18/docflow/issues/81, docs/design.md '임베딩 비교') ----------
# EMBED_MODEL(app/llm.py와 같은 환경변수)과 EMBED_DIM(벡터 차원)으로 모음을 고른다.
#   기본(openai text-embedding-3-small, 1536)  → 지금 이름 'documents' 그대로 — 지금 배포는 설정을 바꾸지 않아도 같은 모음을 쓴다
#   그 밖(예: local bge-m3, 1024)            → 'documents_<모델>_<차원>' (예: documents_bge-m3_1024). 새 모음이라 비어서 시작한다
# 모델 이름은 정규화한다: 앞뒤 빈칸·끝의 ':latest'를 뗀다 (Ollama에서 bge-m3와 bge-m3:latest는 같은 모델 — 다른 모음이 생기지 않게).
# 기본 모델이 아니면 EMBED_DIM이 꼭 있어야 한다 (모르는 차원을 1536으로 짐작하지 않는다). 기본 모델은 1536만 받는다 —
# OpenAI에 dimensions=를 보내지 않으므로 다른 값이면 벡터 길이가 맞지 않는다.
# 시작할 때(init → ensure_collection) 모음이 이미 있으면 차원과 모음에 적어 둔 모델 이름(metadata embed_model)이 설정과 같은지 보고,
# 다르면 멈춘다 (모델 이름을 이름 조각(slug)으로 바꾸면 다른 모델이 같은 이름이 될 수 있어서). 예전 운영 모음 'documents'는
# 메타데이터가 없어 차원만 본다(그대로 동작). 실제 벡터 길이는 app/llm.py embed가 EMBED_DIM과 견준다(다르면 멈춤).
# 모델을 바꾸면 예전 모음은 지우지 않고 남긴다(되돌리기용). 새 모음은 철을 다시 돌려 채운다 — docs/offline_install.md '임베딩 모델 바꾸기'
DEFAULT_EMBED_MODEL, DEFAULT_EMBED_DIM = "text-embedding-3-small", 1536
LEGACY_COLLECTION = "documents"


class EmbedConfigError(RuntimeError):
    """임베딩 모델·차원 설정이 틀렸거나 Qdrant 모음·실제 벡터와 맞지 않음 — 시작(또는 그 작업)을 멈춘다"""


def normalize_model(model):
    """모델 이름 정규화: 앞뒤 빈칸, 끝의 ':latest'를 뗀다 (bge-m3:latest → bge-m3)"""
    m = (model or "").strip()
    return m[:-len(":latest")] if m.endswith(":latest") else m


def embed_config(env=os.environ):
    """환경변수 → (임베딩 모델(정규화), 차원, 모음 이름). 모델은 EMBED_MODEL, 없으면 openai·off 제공자의 기본 모델.
    local 제공자는 EMBED_MODEL이 꼭 있어야 하고(app/llm.py require_models와 같은 조건), 기본 모델이 아니면 EMBED_DIM도 꼭.
    기본 모델은 1536만"""
    provider = (env.get("LLM_PROVIDER") or "openai").strip().lower()
    model = normalize_model(env.get("EMBED_MODEL"))
    if not model:
        if provider == "local":
            raise EmbedConfigError("LLM_PROVIDER=local이면 EMBED_MODEL 필요")
        model = DEFAULT_EMBED_MODEL
    raw = (env.get("EMBED_DIM") or "").strip()
    if raw:
        try:
            dim = int(raw)
        except ValueError:
            raise EmbedConfigError(f"EMBED_DIM은 양의 정수 (받은 값: {raw!r})") from None
        if dim <= 0:
            raise EmbedConfigError(f"EMBED_DIM은 양의 정수 (받은 값: {raw!r})")
        if model == DEFAULT_EMBED_MODEL and dim != DEFAULT_EMBED_DIM:
            raise EmbedConfigError(f"EMBED_MODEL={model}은 {DEFAULT_EMBED_DIM}차원만 (받은 EMBED_DIM={dim}) — "
                                   "dimensions=로 줄이는 설정은 지원하지 않는다")
    elif model == DEFAULT_EMBED_MODEL:
        dim = DEFAULT_EMBED_DIM
    else:
        raise EmbedConfigError(f"EMBED_MODEL={model}이면 EMBED_DIM(벡터 차원, 예: bge-m3 1024) 필요")
    return model, dim, collection_name(model, dim)


def collection_name(model, dim):
    """기본(text-embedding-3-small, 1536)은 'documents'(지금 이름), 그 밖은 'documents_<모델>_<차원>'.
    모델 이름은 정규화한 뒤, 영숫자·'-'·'_' 밖의 글자(':', '/', '.')는 '-'로 바꾼다 (예: qwen3-embedding:0.6b → qwen3-embedding-0-6b).
    이렇게 바꾼 이름은 다른 모델과 겹칠 수 있어 모음 메타데이터(embed_model)에 원래 이름을 적고 시작할 때 견준다"""
    model = normalize_model(model)
    if (model, dim) == (DEFAULT_EMBED_MODEL, DEFAULT_EMBED_DIM):
        return LEGACY_COLLECTION
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", model).strip("-") or "model"
    return f"{LEGACY_COLLECTION}_{slug}_{dim}"

EMBED_MODEL, EMBED_DIM, COLLECTION = embed_config()
KST = dt.timezone(dt.timedelta(hours=9))
PG_TLS_MODES = ("require", "verify-ca", "verify-full")


def _is_rediss(url) -> bool:
    """rediss://<호스트> 인가 — scheme 대소문자는 무시한다 (urlsplit이 소문자로 바꾼다, Redis 연결도 같게 다시 짠다)"""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url or ""))
        return parts.scheme == "rediss" and bool(parts.hostname)
    except ValueError:
        return False


def check_transport(env=os.environ):
    """배포 표시 DOCFLOW_REQUIRE_TLS=1(k8s/docs.yaml)이면 안쪽 통신이 평문·무키일 때 시작을 멈춘다 (https://github.com/reddol18/docflow/issues/48).
    PG_URL(또는 PGSSLMODE)의 sslmode가 require 이상, QDRANT_URL이 https, QDRANT_API_KEY_FILE이 있어야 한다.
    QUEUE_BACKEND=redis이면 REDIS_URL이 rediss://, REDIS_PASSWORD_FILE이 있어야 한다.
    표시가 없으면(이 PC 시험 PGlite·개발) 아무것도 보지 않는다 — 기본값은 개발용 평문 그대로."""
    if env.get("DOCFLOW_REQUIRE_TLS") != "1":
        return
    from psycopg import Error as PgError
    from psycopg.conninfo import conninfo_to_dict
    try:
        info = conninfo_to_dict(env.get("PG_URL", PG_URL))
    except (ValueError, PgError):  # 형식 오류도 멈춤 (값은 비밀번호가 있을 수 있어 싣지 않음)
        raise RuntimeError("DOCFLOW_REQUIRE_TLS: PG_URL을 읽지 못함") from None
    mode = info.get("sslmode") or env.get("PGSSLMODE")
    hosts = [h.strip() for h in str(info.get("host") or env.get("PGHOST") or "").split(",")]
    bad = []
    if mode not in PG_TLS_MODES:
        bad.append("PG_URL sslmode가 require·verify-ca·verify-full이 아님")
    # 유닉스 소켓(호스트가 '/'로 시작하거나 없음 = libpq 기본 소켓)에는 sslmode가 듣지 않는다 — TLS 없이 붙는다
    if any(not h or h.startswith("/") or h.startswith("@") for h in hosts):
        bad.append("PG_URL 호스트가 유닉스 소켓(TLS 아님)")
    if not env.get("QDRANT_URL", QDRANT_URL).startswith("https://"):
        bad.append("QDRANT_URL이 https가 아님")
    if not env.get("QDRANT_API_KEY_FILE"):
        bad.append("QDRANT_API_KEY_FILE 없음")
    if env.get("QUEUE_BACKEND") == "redis":  # 대기열 Redis (https://github.com/reddol18/docflow/issues/5). 값(주소)은 싣지 않는다
        if not _is_rediss(env.get("REDIS_URL")):
            bad.append("REDIS_URL이 rediss가 아님")
        if not env.get("REDIS_PASSWORD_FILE"):
            bad.append("REDIS_PASSWORD_FILE 없음")
    if bad:
        raise RuntimeError("DOCFLOW_REQUIRE_TLS=1인데 " + ", ".join(bad))


check_transport()

pool = ConnectionPool(PG_URL, open=False, min_size=1, max_size=8,
                      kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
# 문서 잠금(doc_lock)만 쥐는 연결. 잠금을 쥔 요청이 pool에서 쓰기 연결을 하나 더 쓰므로 pool보다 작게 둔다
lock_pool = ConnectionPool(PG_URL, open=False, min_size=0, max_size=4,
                           kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})


class PathEscape(ValueError):
    """철·쪽 이름이 저장 폴더 밖을 가리킴 (main이 400으로 바꾼다)"""


def under(kind, *parts):
    """DATA/kind 아래 경로. 각 부분은 경로 한 칸이어야 하고('.'·'..'·구분자 없음), 합친 경로가 그 폴더 안이어야 한다
    — 철 이름·쪽 이름이 '..'·'/'로 새지 않게 (https://github.com/reddol18/docflow/issues/49, ASVS V12.3.1).
    입력 형식 검사(main.check)에 더한 두 번째 방어. 경로 정규화는 글자로만 한다(os.path.abspath) —
    resolve()는 심볼릭 링크를 따라가 정상 폴더(링크로 붙인 데이터 폴더)를 밖으로 잘못 볼 수 있다."""
    for part in parts:
        if part in ("", ".", "..") or any(s in part for s in ("/", "\\", "\0")):
            raise PathEscape(f"bad path part in {kind}: {parts!r}")
    root = Path(os.path.abspath(DATA / kind))
    p = Path(os.path.abspath(root.joinpath(*parts)))
    if p == root or not p.is_relative_to(root):
        raise PathEscape(f"path escapes {kind}: {parts!r}")
    return DATA / kind / Path(*parts)


def pages_dir(vol):
    return under("pages", vol)


def page_path(vol, page):
    return under("pages", vol, f"{page}.jpg")


def ocr_dir(vol):
    return under("ocr", vol)


def ocr_path(vol, page):
    return under("ocr", vol, f"{page}.json")


def crop_path(vol, page, field):
    return under("crops", vol, f"{page}_{field}.png")


def crop_file(vol, name):
    return under("crops", vol, name)


def head_dir(vol, page):
    """/head가 만든 머리부 미리보기(위 45%, 900px JPEG)를 쪽마다 두는 폴더 (https://github.com/reddol18/docflow/issues/15).
    안의 파일 이름 = 원본 쪽 JPEG의 '<mtime_ns>-<크기>.jpg' — 쪽을 다시 올리면 이름이 달라져 새로 만든다"""
    return under("head", vol, page)


def load_ocr(vol, page):
    return json.loads(ocr_path(vol, page).read_text(encoding="utf-8"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  doc_id text NOT NULL, vol text NOT NULL, pages text[] NOT NULL,
  fields jsonb NOT NULL DEFAULT '{}'::jsonb, search_text text, year int,
  flags jsonb, reviewed boolean DEFAULT false, updated_at timestamptz DEFAULT now(),
  PRIMARY KEY (vol, doc_id));
ALTER TABLE documents ADD COLUMN IF NOT EXISTS fields jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS search_text text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS year int;
CREATE TABLE IF NOT EXISTS usage (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT now(), vol text, kind text, model text,
  tin int, tout int, usd numeric(12,8));
CREATE TABLE IF NOT EXISTS events (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT now(), vol text NOT NULL, node text NOT NULL,
  phase text NOT NULL, doc_id text, info jsonb);
CREATE INDEX IF NOT EXISTS events_vol_id ON events (vol, id);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS edited boolean DEFAULT false;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS created_at timestamptz DEFAULT now();
CREATE TABLE IF NOT EXISTS review_time (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT now(), vol text NOT NULL, doc_id text NOT NULL,
  mode text NOT NULL, active_ms int NOT NULL, opened_at timestamptz, fields_changed int);
CREATE INDEX IF NOT EXISTS review_time_ts ON review_time (ts);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS users (
  id bigserial PRIMARY KEY, username text NOT NULL, name text, role text NOT NULL,
  issuer text, subject text, password_hash text, failed int NOT NULL DEFAULT 0, locked_until timestamptz,
  disabled boolean NOT NULL DEFAULT false, created_at timestamptz DEFAULT now(), last_login timestamptz);
CREATE UNIQUE INDEX IF NOT EXISTS users_local ON users (username) WHERE issuer IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS users_oidc ON users (issuer, subject) WHERE issuer IS NOT NULL;
CREATE TABLE IF NOT EXISTS sessions (
  token_hash text PRIMARY KEY, user_id bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  via text NOT NULL, created_at timestamptz DEFAULT now(), last_seen timestamptz DEFAULT now(), expires_at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS oidc_pending (
  state text PRIMARY KEY, nonce text NOT NULL, verifier text NOT NULL, next text, created_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS edits (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT now(), vol text NOT NULL, doc_id text NOT NULL, field text NOT NULL,
  old text, new text, user_id bigint REFERENCES users (id), source text NOT NULL);
CREATE INDEX IF NOT EXISTS edits_doc ON edits (vol, doc_id);
ALTER TABLE review_time ADD COLUMN IF NOT EXISTS user_id bigint;
ALTER TABLE users ADD COLUMN IF NOT EXISTS attempt_at timestamptz;
CREATE TABLE IF NOT EXISTS audit (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT now(), user_id bigint, username text,
  action text NOT NULL, vol text, doc_id text, result text NOT NULL, info jsonb);
CREATE INDEX IF NOT EXISTS audit_ts ON audit (ts);
UPDATE events SET info = (info - 'error') || jsonb_build_object('code', 'internal') WHERE info ? 'error';
CREATE TABLE IF NOT EXISTS inspection_plan (
  vol text PRIMARY KEY, rate numeric NOT NULL, fields100 text[] NOT NULL, seed bigint NOT NULL,
  flagged int NOT NULL, unflagged int NOT NULL, sample int NOT NULL,
  created_by bigint, created_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS inspection (
  vol text NOT NULL, doc_id text NOT NULL, reason text NOT NULL,
  inspected_by bigint, inspected_at timestamptz, fixed_fields text[],
  PRIMARY KEY (vol, doc_id));
ALTER TABLE inspection ADD COLUMN IF NOT EXISTS rejects int NOT NULL DEFAULT 0;
ALTER TABLE inspection ADD COLUMN IF NOT EXISTS rejected_at timestamptz;
ALTER TABLE inspection ADD COLUMN IF NOT EXISTS rejected_by bigint[] NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS review_submitters (
  vol text NOT NULL, user_id bigint NOT NULL, ts timestamptz DEFAULT now(), PRIMARY KEY (vol, user_id));
CREATE TABLE IF NOT EXISTS exports (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT clock_timestamp(), vol text NOT NULL, problems int NOT NULL, user_id bigint);
CREATE TABLE IF NOT EXISTS doc_stage (
  vol text NOT NULL, doc_id text NOT NULL, stage text NOT NULL, round int NOT NULL DEFAULT 1,
  last_reason text, rejected_from text, updated_at timestamptz DEFAULT now(),
  PRIMARY KEY (vol, doc_id));
CREATE TABLE IF NOT EXISTS stage_log (
  id bigserial PRIMARY KEY, ts timestamptz DEFAULT clock_timestamp(), vol text NOT NULL, doc_id text NOT NULL,
  stage text NOT NULL, round int NOT NULL, action text NOT NULL, to_stage text NOT NULL, user_id bigint,
  reason text, fixed_fields text[], gen int NOT NULL DEFAULT 0);
ALTER TABLE stage_log ADD COLUMN IF NOT EXISTS gen int NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS stage_log_doc ON stage_log (vol, doc_id);
CREATE TABLE IF NOT EXISTS stage_gen (vol text PRIMARY KEY, gen int NOT NULL, since timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, done_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS maint_run (name text PRIMARY KEY, done_at timestamptz NOT NULL);
ALTER TABLE usage ADD COLUMN IF NOT EXISTS scope text;
ALTER TABLE usage ADD COLUMN IF NOT EXISTS user_id bigint;
CREATE INDEX IF NOT EXISTS usage_ts ON usage (ts);
CREATE TABLE IF NOT EXISTS budget_day (
  scope text NOT NULL, day date NOT NULL, used numeric(14,8) NOT NULL DEFAULT 0, PRIMARY KEY (scope, day));
CREATE TABLE IF NOT EXISTS budget_hold (
  id bigserial PRIMARY KEY, scope text NOT NULL, day date NOT NULL, usd numeric(14,8) NOT NULL,
  ts timestamptz NOT NULL DEFAULT clock_timestamp(), vol text, kind text, model text, user_id bigint);
ALTER TABLE budget_hold ADD COLUMN IF NOT EXISTS vol text;
ALTER TABLE budget_hold ADD COLUMN IF NOT EXISTS kind text;
ALTER TABLE budget_hold ADD COLUMN IF NOT EXISTS model text;
ALTER TABLE budget_hold ADD COLUMN IF NOT EXISTS user_id bigint;
CREATE TABLE IF NOT EXISTS run_stop (vol text PRIMARY KEY, reason text NOT NULL, ts timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS budget_hold_day ON budget_hold (scope, day);
CREATE TABLE IF NOT EXISTS api_quota (
  user_key text NOT NULL, route text NOT NULL, kind text NOT NULL, win timestamptz NOT NULL, n int NOT NULL,
  PRIMARY KEY (user_key, route, kind, win));
CREATE SEQUENCE IF NOT EXISTS job_queue_seq;
CREATE TABLE IF NOT EXISTS job_queue (
  id bigserial PRIMARY KEY, seq bigint NOT NULL DEFAULT nextval('job_queue_seq'), kind text NOT NULL, body jsonb NOT NULL,
  attempts int NOT NULL DEFAULT 0, owner text, taken_at timestamptz,
  dead boolean NOT NULL DEFAULT false, dead_at timestamptz, dead_reason text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp());
ALTER TABLE job_queue ADD COLUMN IF NOT EXISTS dead_at timestamptz;
ALTER TABLE job_queue ADD COLUMN IF NOT EXISTS dead_reason text;
CREATE SEQUENCE IF NOT EXISTS job_queue_lease_seq;
ALTER TABLE job_queue ADD COLUMN IF NOT EXISTS lease bigint;
DROP INDEX IF EXISTS job_queue_take;
CREATE INDEX IF NOT EXISTS job_queue_new ON job_queue (kind, seq) WHERE owner IS NULL AND NOT dead;
CREATE INDEX IF NOT EXISTS job_queue_taken ON job_queue (kind, seq) WHERE owner IS NOT NULL AND NOT dead;
CREATE INDEX IF NOT EXISTS job_queue_dead ON job_queue (kind, dead_at) WHERE dead;
CREATE TABLE IF NOT EXISTS job_queue_kind (kind text PRIMARY KEY);
CREATE SEQUENCE IF NOT EXISTS vol_run_seq;
CREATE TABLE IF NOT EXISTS vol_run (
  vol text PRIMARY KEY, run bigint NOT NULL, kind text NOT NULL, arg jsonb, state text NOT NULL, outcome text,
  user_id bigint, username text, graph_put boolean NOT NULL DEFAULT false, graph_job text,
  started boolean NOT NULL DEFAULT false, updated_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE IF NOT EXISTS ask_request (
  id text PRIMARY KEY, user_id bigint, username text, q text NOT NULL, year_from int, year_to int,
  state text NOT NULL DEFAULT 'queued', result jsonb, code text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(), done_at timestamptz);
CREATE INDEX IF NOT EXISTS ask_request_created ON ask_request (created_at);
ALTER TABLE vol_run ADD COLUMN IF NOT EXISTS graph_lease text;
ALTER TABLE vol_run ADD COLUMN IF NOT EXISTS graph_beat timestamptz;
ALTER TABLE vol_run ADD COLUMN IF NOT EXISTS pages_left int NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS run_page (vol text NOT NULL, run bigint NOT NULL, page text NOT NULL, PRIMARY KEY (vol, run, page));
ALTER TABLE ask_request ADD COLUMN IF NOT EXISTS claimed_by text;
ALTER TABLE ask_request ADD COLUMN IF NOT EXISTS beat timestamptz;
ALTER TABLE ask_request ADD COLUMN IF NOT EXISTS quota_key text;
ALTER TABLE ask_request ADD COLUMN IF NOT EXISTS quota_wins jsonb;
ALTER TABLE edits ADD COLUMN IF NOT EXISTS flagged boolean;
CREATE TABLE IF NOT EXISTS answer_log (
  id text PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), user_id bigint, sampled boolean NOT NULL DEFAULT false,
  judge_state text, score double precision, judge_model text, judge_version text, judged_at timestamptz);
CREATE INDEX IF NOT EXISTS answer_log_ts ON answer_log (ts);
CREATE TABLE IF NOT EXISTS ops_signal (
  id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), user_id bigint, kind text NOT NULL,
  answer_id text, vote smallint, reason text, q text, vol text, doc_id text, rank int);
CREATE INDEX IF NOT EXISTS ops_signal_ts ON ops_signal (ts);
CREATE UNIQUE INDEX IF NOT EXISTS ops_signal_vote ON ops_signal (answer_id, user_id) WHERE kind = 'vote';
CREATE TABLE IF NOT EXISTS judge_alert (
  week date PRIMARY KEY, reason text NOT NULL, mean double precision NOT NULL, n int NOT NULL, prev_mean double precision,
  ts timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS eval_feedback (
  id bigserial PRIMARY KEY, src text NOT NULL, ref text NOT NULL, vol text, state text NOT NULL, type text, q text,
  relevant text[], user_id bigint, ts timestamptz NOT NULL DEFAULT now(), UNIQUE (src, ref))
"""
# ↑ 운영 평가 (https://github.com/reddol18/docflow/issues/23 조건 3~6):
#   edits.flagged = 고칠 때 그 칸에 검토 표시가 있었나 ('표시 없이 고쳐진 비율'). 이 판 이전 행은 NULL — 리포트는 문서의 지금 표시로 본다
#   answer_log = /ask 답 하나 (글 없음 — id·사용자·시각·표본 여부·심판 점수). 👍/👎가 이 id를 가리킨다
#   ops_signal = 검색·답변 신호 (vote 👍/👎+이유, click 근거 문서, zero 결과 0건 질의, requery 바로 다시 검색).
#     reason·q는 사람이 쓴 글이라 민감으로 본다: 로그·감사·추적에 싣지 않고, 원문으로 내보내지 않는다. SIGNAL_KEEP 뒤 지운다
#   judge_alert = 표본 심판 주간 경보 (주마다 한 행 — 감사·앱 로그는 처음 넣을 때 한 번)
#   eval_feedback = 사전 평가 후보의 사람 확인 (src edit|down, ref = 철/문서/칸 또는 신호 id). 확인한 행만 내보낸다
# ↑ vol_run.graph_job·graph_lease·graph_beat = 그래프를 쥔 대기열 작업 id·임대(펜싱 토큰)·마지막 살아 있음 (DB 시계).
#   다른 임대는 graph_beat가 유휴 시간보다 오래됐을 때만 넘겨받는다. pages_left = 남은 쪽 OCR 수, run_page = 끝낸 쪽 (같은 쪽을
#   두 번 세지 않게). ask_request.claimed_by·beat = 처리 중인 워커 임대(한 번만 처리), quota_* = 호출 제한 되돌리기용 창
# ↑ vol_run (https://github.com/reddol18/docflow/issues/5 2단계): 철마다 마지막 실행 한 행 (app/runs.py). 예전 프로세스 안
#   running 표시를 대신한다 — API와 워커(다른 Pod)가 같이 본다. run = vol_run_seq 번호(대기열 작업 ref), state queued/running/ended,
#   arg = 그래프 입력(처음 실행·이어 가기·검토 값). 검토 값이 들어 있어 끝나면 지우고, 철 일괄 삭제도 행을 지운다.
#   ask_request = /ask 요청 (질문 본문은 여기, 대기열에는 id만). 하루 지난 행은 새 요청 때 지운다
# ↑ job_queue·job_queue_kind (https://github.com/reddol18/docflow/issues/5): 대기열 Postgres 구현(app/jobqueue_pg.py).
#   새 작업은 job_queue_new(seq 순), 되찾기는 job_queue_taken(쥔 작업만 — 워커 수만큼이라 작다)을 훑는다.
#   job_queue_kind = 종류마다 한 행: 넣을 때 FOR UPDATE로 잡고 세어 상한을 지킨다. 죽은 작업은 QUEUE_DEAD_KEEP·QUEUE_DEAD_DAYS로 지운다
#   lease = 꺼낼 때마다 job_queue_lease_seq에서 받는 임대 번호(펜싱). ALTER … ADD COLUMN·DROP INDEX job_queue_take는
#   1단계 첫 판(daa3417)으로 만든 개발 DB를 지금 모양으로 맞춘다 (dead_at·dead_reason·lease 없음, 옛 인덱스)
# ↑ 비용 한도 (https://github.com/reddol18/docflow/issues/7): usage.scope = 어느 예산을 썼나(index 색인·수정 / query 검색·질문),
#   usage.user_id = 검색·질문을 부른 사람. 예전 행은 둘 다 NULL (vol '-'가 검색·질문이었다).
#   budget_day = 예산·날짜(KST)마다 한 행: 정산된 사용액. 예약할 때 이 행을 FOR UPDATE로 잡는다 (프로세스·Pod 사이 원자적).
#   budget_hold = 부르는 중인 호출의 예약(예상 비용). 끝나면 지우고 실제 비용을 used에 더한다
#   api_quota = /search·/ask 사용자별 분·일 호출 수
#   run_stop = 철 실행이 멈춘 이유 (지금은 'budget' — 비용 한도). 실행·이어 가기를 시작하면 지운다
# ↑ schema_migrations: 한 번만 돌리는 데이터 옮기기의 완료 표시 (전체를 훑는 옮기기를 시작할 때마다 다시 돌리지 않게).
#   중간에 실패하면 표시를 남기지 않아 다음 시작에 이어서 한다
# ↑ maint_run: 주기 작업을 마지막으로 끝낸 때 (지금은 'prune' — 보존 기간 정리, https://github.com/reddol18/docflow/issues/204).
#   여러 파드·재시작이 같은 시각을 보도록 DB에 둔다
# ↑ doc_stage·stage_log (https://github.com/reddol18/docflow/issues/86): 새 표만 더한다. 행이 없는 문서(예전 철)는
#   흐름 설정의 처음 단계에 있는 것으로 본다 → 옛 철은 옮길 것 없이 그대로 열린다
# ↑ 예전 판(https://github.com/reddol18/docflow/issues/28 이전)이 저장한 예외 원문을 표에서 지운다 (시작할 때마다, 남은 행만)


def init_db():
    if pool.closed:
        pool.open()
    if lock_pool.closed:
        lock_pool.kwargs = dict(pool.kwargs)  # 시험 서버용 설정(prepare_threshold)도 같게
        lock_pool.open()
    with pool.connection() as c:
        for stmt in SCHEMA.split(";"):  # prepare_threshold=0이라 한 번에 한 문장만 실행할 수 있다
            if stmt.strip():
                c.execute(stmt)
        migrate_documents(c)
        migrate_doc_key(c)
    prune_audit()
    prune_budget()
    prune_signals()
    mark_pruned()  # 시작 때 정리도 주기 정리로 센다 — 배포 직후 워커가 같은 정리를 또 하지 않게


LEGACY_COLUMNS = ("docno", "serial", "date", "recipient", "title")  # https://github.com/reddol18/docflow/issues/9 이전 고정 열


def migrate_documents(c, schema=None):
    """예전 고정 열 → fields jsonb + 검색용 열(search_text·year). 예전 열이 남아 있을 때만, 한 트랜잭션으로.
    중간에 실패하면 되돌아가 예전 열이 그대로 남고 다음 시작 때 다시 한다. 옮긴 행 수"""
    schema = schema or fields.SCHEMA
    have = {r["column_name"] for r in c.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name = 'documents'").fetchall()}
    old = [k for k in LEGACY_COLUMNS if k in have]
    if not old:
        return 0
    with c.transaction():
        pairs = ", ".join(f"'{k}', coalesce({k}, '')" for k in old)
        c.execute(f"UPDATE documents SET fields = jsonb_build_object({pairs}) || fields")  # noqa: S608 — 고정 열 이름
        rows = c.execute("SELECT vol, doc_id, fields FROM documents").fetchall()
        with c.cursor() as cur:
            cur.executemany("UPDATE documents SET search_text = %s, year = %s WHERE vol = %s AND doc_id = %s",
                            [(fields.search_text(schema, r["fields"]), fields.year_of(schema, r["fields"]), r["vol"],
                              r["doc_id"]) for r in rows])
        c.execute("ALTER TABLE documents " + ", ".join(f"DROP COLUMN {k}" for k in old))
    print(f"documents: 예전 고정 열 {old} → fields jsonb ({len(rows)}행)", flush=True)
    return len(rows)


def _pk_columns(c, table):
    """표의 기본 키 열 (순서대로)과 제약 이름"""
    rows = c.execute(
        "SELECT con.conname, a.attname FROM pg_constraint con "
        "JOIN pg_class t ON t.oid = con.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
        "JOIN unnest(con.conkey) WITH ORDINALITY k(attnum, ord) ON true "
        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
        "WHERE con.contype = 'p' AND t.relname = %s AND n.nspname = current_schema() ORDER BY k.ord",
        (table,)).fetchall()
    return (rows[0]["conname"] if rows else None), [r["attname"] for r in rows]


def migrate_doc_key(c):
    """문서 키 doc_id → (vol, doc_id) (https://github.com/reddol18/docflow/issues/50). documents 기본 키만 doc_id 하나였다
    (다른 표 edits·events·audit·review_time·inspection·doc_stage·stage_log는 처음부터 vol 칸을 함께 가진다).
    기본 키를 한 트랜잭션에서 바꾼다 — 행은 그대로 두므로 사람이 고친 값·검사·감사 기록이 그대로 남는다.
    이미 바뀌었으면 아무것도 안 한다 (카탈로그 한 번 읽기, 시작할 때마다). 바꿨으면 True.
    예전 키로 섞인 행은 시작 마무리(main.repair_documents)가 철의 그래프 상태대로 바로잡는다"""
    name, cols = _pk_columns(c, "documents")
    if cols == ["vol", "doc_id"]:
        return False
    with c.transaction():
        if name:
            c.execute(f'ALTER TABLE documents DROP CONSTRAINT "{name}"')  # 카탈로그에서 읽은 제약 이름
        c.execute("ALTER TABLE documents ADD PRIMARY KEY (vol, doc_id)")
    print(f"documents: 기본 키 {cols} → [vol, doc_id]. 여러 철에 나온 doc_id {shared_doc_ids(c)}개 — 섞인 행은 "
          "시작 마무리에서 철의 상태대로 바로잡는다 (documents: 바로잡음 로그)", flush=True)
    return True


def shared_doc_ids(c):
    """여러 철에 나온 doc_id 수 (이벤트 기준) — 예전 키(doc_id 하나)에서 충돌했을 수 있는 문서"""
    return c.execute("SELECT count(*) AS n FROM (SELECT doc_id FROM events WHERE doc_id IS NOT NULL "
                     "GROUP BY doc_id HAVING count(DISTINCT vol) > 1) t").fetchone()["n"]


DOC_KEY_MIGRATION = "doc_key_50"  # Qdrant 점 다시 매기기 + documents 행 바로잡기 (https://github.com/reddol18/docflow/issues/50)


def migration_done(name):
    with pool.connection() as c:
        return c.execute("SELECT 1 FROM schema_migrations WHERE name = %s", (name,)).fetchone() is not None


def mark_migration(name):
    with pool.connection() as c:
        c.execute("INSERT INTO schema_migrations (name) VALUES (%s) ON CONFLICT DO NOTHING", (name,))


AUDIT_KEEP = "1 year"  # 감사 로그 보존 기간 (2026-11-06 확정, README)


def prune_audit():
    """보존 기간이 지난 감사 로그 행을 지운다 — 시작할 때마다 (배포·재시작)와 워커 주기 정리(prune_due). 지운 행 수"""
    with pool.connection() as c:
        return c.execute("DELETE FROM audit WHERE ts < now() - %s::interval", (AUDIT_KEEP,)).rowcount


SIGNAL_KEEP = os.environ.get("SIGNAL_KEEP", "180 days")  # 검색·답변 신호(질의·이유 글이 있음)와 답 기록 보존 기간


def prune_signals():
    """보존 기간이 지난 신호·답 기록을 지운다 — 시작할 때마다와 워커 주기 정리(prune_due). 사람 확인을 거친 후보(eval_feedback)는 남긴다"""
    with pool.connection() as c:
        n = c.execute("DELETE FROM ops_signal WHERE ts < now() - %s::interval", (SIGNAL_KEEP,)).rowcount
        return n + c.execute("DELETE FROM answer_log WHERE ts < now() - %s::interval", (SIGNAL_KEEP,)).rowcount


# 주기 정리 (https://github.com/reddol18/docflow/issues/204): 파드가 오래 살아도 기한이 지난 행이 남지 않게 워커가 하루 한 번
# prune_audit·prune_signals를 돌린다. 마지막 정리 시각은 DB(maint_run)에 둔다 — 프로세스 메모리면 파드마다·재시작마다
# 따로 세어 하루에 여러 번 돌거나 재시작 직후 시각을 잃는다. 시각은 DB 시계(clock_timestamp)로 재어 파드 시계 차이를 타지 않는다.
# 여러 워커가 함께 떠도 이름 잠금(named_lock)을 기다리지 않고 한 번만 잡아 본다 — 못 잡으면 다른 곳이 하는 중이라 건너뛴다
PRUNE_EVERY = dt.timedelta(hours=24)
PRUNE_LOCK = "docflow-maint/prune"


def mark_pruned():
    with pool.connection() as c:
        c.execute("INSERT INTO maint_run (name, done_at) VALUES ('prune', clock_timestamp()) "
                  "ON CONFLICT (name) DO UPDATE SET done_at = excluded.done_at")


def prune_age():
    """마지막 정리 뒤 지난 시간 (DB 시계). 기록이 없으면 None"""
    with pool.connection() as c:
        r = c.execute("SELECT clock_timestamp() - done_at AS age FROM maint_run WHERE name = 'prune'").fetchone()
    return None if r is None else r["age"]


def prune_due(every=PRUNE_EVERY):
    """마지막 정리 뒤 every가 지났으면 감사·신호 정리를 돌리고 지운 행 수 {"audit": n, "signals": n}를 돌려준다.
    아직이거나 다른 곳이 잠금을 쥐고 있으면 None (기다리지 않음). 정리가 실패하면 시각을 남기지 않고 예외를 올린다 —
    부르는 쪽(워커)이 로그를 남기고 다음 주기에 다시 한다"""
    try:
        with named_lock(PRUNE_LOCK, wait=0):
            age = prune_age()
            if age is not None and age < every:
                return None
            out = {"audit": prune_audit(), "signals": prune_signals()}
            mark_pruned()
            return out
    except LockBusy:
        return None


def collection_dim(q, name):
    """있는 모음의 벡터 차원. 이름 붙은 벡터 여러 개(dict) 모음은 우리가 만든 모양이 아니라 멈춘다"""
    vectors = q.get_collection(name).config.params.vectors
    size = getattr(vectors, "size", None)
    if size is None:
        raise EmbedConfigError(f"Qdrant 모음 '{name}'의 벡터 설정을 읽을 수 없음 (이름 붙은 벡터 모음?) — 시작을 멈춘다")
    return size


def collection_model(q, name):
    """모음 메타데이터에 적어 둔 임베딩 모델 이름 (없으면 None — 예전 운영 모음 'documents'처럼 이 기능 전에 만든 모음)"""
    meta = getattr(q.get_collection(name).config, "metadata", None) or {}
    return meta.get("embed_model")


def ensure_collection(q, name=None, dim=None, model=None):
    """모음이 없으면 dim 차원으로 만들고(메타데이터에 모델 이름·차원) True. 있으면 차원과 적어 둔 모델 이름이 설정과 같은지 보고
    (다르면 EmbedConfigError) False. 메타데이터가 없는 모음은 차원만 본다 (예전 운영 'documents'는 그대로 동작).
    새로 만들 때 예전 기본 모음('documents')이 따로 남아 있으면 알린다 — 그 벡터는 새 모음에 옮겨지지 않는다"""
    name = name or COLLECTION
    dim = dim or EMBED_DIM
    model = normalize_model(model or EMBED_MODEL)
    if q.collection_exists(name):
        have = collection_dim(q, name)
        if have != dim:
            raise EmbedConfigError(
                f"Qdrant 모음 '{name}'은 {have}차원인데 설정(EMBED_MODEL={model}, EMBED_DIM={dim})은 {dim}차원 — "
                "시작을 멈춘다. 모델에 맞는 EMBED_DIM을 주거나, 모델을 바꿨다면 모음 이름이 달라지므로 EMBED_MODEL을 확인한다 "
                "(docs/offline_install.md '임베딩 모델 바꾸기')")
        written = collection_model(q, name)
        if written is not None and normalize_model(written) != model:
            raise EmbedConfigError(
                f"Qdrant 모음 '{name}'은 모델 {written!r}로 만든 것인데 설정은 EMBED_MODEL={model!r} — 이름 조각이 겹친 다른 모델이라 "
                "섞지 않고 시작을 멈춘다 (docs/offline_install.md '임베딩 모델 바꾸기')")
        if written is None and name != LEGACY_COLLECTION:
            print(f"qdrant: 모음 '{name}'에 모델 이름 메타데이터가 없다 (이 기능 전에 만든 모음) — 차원만 확인했다", flush=True)
        return False
    from qdrant_client.models import Distance, PayloadSchemaType, VectorParams
    q.create_collection(name, vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
                        metadata={"embed_model": model, "embed_dim": dim})
    q.create_payload_index(name, "year", PayloadSchemaType.INTEGER)
    q.create_payload_index(name, "vol", PayloadSchemaType.KEYWORD)
    if name != LEGACY_COLLECTION and q.collection_exists(LEGACY_COLLECTION):
        print(f"qdrant: 새 모음 '{name}'({dim}차원)을 만들었다. 예전 모음 '{LEGACY_COLLECTION}'은 그대로 둔다 — "
              "검색은 새 모음만 보므로 철을 다시 돌려 채운다 (docs/offline_install.md '임베딩 모델 바꾸기')", flush=True)
    return True


def off_mode_warning(q, env=os.environ):
    """LLM_PROVIDER=off인데 EMBED_MODEL·EMBED_DIM이 비어 기본 모음('documents')을 보고 있고, 기본 아닌 모음
    (documents_<모델>_<차원>)이 따로 있으면 경고 글. off 모드는 다시 색인·수정한 문서의 벡터를 지금 모음에서만 지우므로
    local에서 off로 바꾸며 EMBED_*를 지우면 기본 아닌 모음에 옛 벡터가 남는다 (docs/offline_install.md '임베딩 모델 바꾸기')"""
    if (env.get("LLM_PROVIDER") or "").strip().lower() != "off" or COLLECTION != LEGACY_COLLECTION:
        return None
    if (env.get("EMBED_MODEL") or "").strip() or (env.get("EMBED_DIM") or "").strip():
        return None
    others = sorted(c.name for c in q.get_collections().collections if c.name.startswith(LEGACY_COLLECTION + "_"))
    if not others:
        return None
    return (f"qdrant: LLM_PROVIDER=off인데 EMBED_MODEL·EMBED_DIM이 비어 기본 모음 '{LEGACY_COLLECTION}'을 본다. 기본 아닌 모음 "
            f"{others}이 남아 있다 — off에서 지우는 벡터는 '{LEGACY_COLLECTION}'에서만 지워진다. 그 모음을 쓰던 설치면 "
            "EMBED_MODEL·EMBED_DIM을 그대로 두고 LLM_PROVIDER만 off로 바꾼다")


def init():
    init_db()
    q = qdrant()
    print(f"qdrant: 모음 '{COLLECTION}' (임베딩 {EMBED_MODEL}, {EMBED_DIM}차원)", flush=True)
    warn = off_mode_warning(q)
    if warn:
        print(warn, file=sys.stderr, flush=True)
    if not ensure_collection(q) and not migration_done(DOC_KEY_MIGRATION):
        migrate_vectors()  # 예전 키(doc_id)의 점을 (vol, doc_id)로. 완료 표시는 main.startup_migrate가 행 바로잡기 뒤에 남긴다

_USAGE_INSERT = "INSERT INTO usage (vol, kind, model, tin, tout, usd, scope, user_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"


def add_usage(vol, kind, model, tin, tout, usd, scope=None, user_id=None):
    """예약 없이 남기는 사용량 (로컬 제공자 — 0원)"""
    with pool.connection() as c:
        c.execute(_USAGE_INSERT, (vol, kind, model, tin, tout, usd, scope, user_id))


def kst_day(now=None):
    """오늘 날짜(KST)와 그 날의 시작 시각"""
    start = (now or dt.datetime.now(KST)).astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.date(), start


def spent_today():
    _, start = kst_day()
    with pool.connection() as c:
        return float(c.execute("SELECT coalesce(sum(usd),0) AS s FROM usage WHERE ts >= %s", (start,)).fetchone()["s"])


# ---------- 비용 한도: 예약(선차감) → 정산 (https://github.com/reddol18/docflow/issues/7) ----------
# 예약: budget_day 행을 FOR UPDATE로 잡고(같은 예산의 다른 예약·정산은 기다린다) 정산액 + 남은 예약 + 이번 예상이
# 한도 안일 때만 예약 행(budget_hold)을 넣는다. 정산: 예약을 지우고 실제 비용을 used에 더하고 usage 행을 남긴다 (한 트랜잭션).
# 호출이 실패하면 예약만 지운다.
# 정산하지 못한 예약(호출 중 프로세스가 죽음, 정산 쓰기 실패)은 지우지 않는다 — HOLD_TTL이 지나면 예상 비용 그대로 정산한다
# (보수 정산: used에 더하고 usage 행 kind '<종류>:unsettled'). 실제로 돈이 나갔는지 모르므로 모자라게 세지 않는다.
# HOLD_TTL은 SDK 재시도까지 다 해도 끝날 시간보다 길게 (60초 × 5번 + 백오프)
HOLD_TTL = "15 minutes"
UNSETTLED = ":unsettled"
# 이 판 이전에 남은 그날 사용량(scope 없음)을 예산 행을 처음 만들 때 넣는다 — 배포한 날 그때까지 쓴 돈도 한도에 든다.
# 예전 행의 vol '-'는 검색·질문이었다 (main.hybrid·answer). 범위는 그날 [0시, +1일) — 예약과 화면이 같은 식을 쓴다
_LEGACY_SUM = ("(SELECT coalesce(sum(usd), 0) FROM usage WHERE scope IS NULL "
               "AND CASE WHEN vol = '-' THEN 'query' ELSE 'index' END = %(s)s "
               "AND ts >= %(start)s AND ts < %(start)s + interval '1 day')")


def _lock_day(c, scope, day):
    """예산 행을 FOR UPDATE로 잡는다 — 예약·정산·보수 정산이 모두 이 순서(예산 행 → 예약 행)로 잠근다 (교착 없게).
    행이 없으면(예약 없이 생길 수 없지만) 0으로 만들고 잡는다. 잡은 used"""
    lock = "SELECT used FROM budget_day WHERE scope = %s AND day = %s FOR UPDATE"
    r = c.execute(lock, (scope, day)).fetchone()
    if r is None:
        c.execute("INSERT INTO budget_day (scope, day, used) VALUES (%s,%s,0) ON CONFLICT DO NOTHING", (scope, day))
        r = c.execute(lock, (scope, day)).fetchone()
    return r["used"]


def _settle_expired(c, scope=None, day=None):
    """HOLD_TTL이 지난 예약을 예상 비용 그대로 정산한다. 부른 쪽 트랜잭션 안에서.
    scope·day를 주면 그 예산만 — 부른 쪽이 이미 그 예산 행을 잡았다 (reserve_budget).
    안 주면(시작할 때) 만료 예약이 있는 예산 행을 하나씩 정해진 순서로 잡은 뒤 정산한다. 정산한 예산·날짜 수"""
    if scope is None:
        keys = c.execute("SELECT DISTINCT scope, day FROM budget_hold WHERE ts <= clock_timestamp() - %s::interval "
                         "ORDER BY scope, day", (HOLD_TTL,)).fetchall()
        for k in keys:
            _lock_day(c, k["scope"], k["day"])
            _settle_expired(c, k["scope"], k["day"])
        return len(keys)
    return c.execute(
        "WITH gone AS (DELETE FROM budget_hold WHERE ts <= clock_timestamp() - %(ttl)s::interval "
        "AND scope = %(s)s AND day = %(d)s RETURNING scope, day, usd, vol, kind, model, user_id, ts), "
        "ins AS (INSERT INTO usage (ts, vol, kind, model, tin, tout, usd, scope, user_id) "
        "SELECT ts, vol, coalesce(kind, 'llm') || %(mark)s, model, 0, 0, usd, scope, user_id FROM gone) "
        "UPDATE budget_day b SET used = b.used + g.s FROM (SELECT sum(usd) AS s FROM gone HAVING count(*) > 0) g "
        "WHERE b.scope = %(s)s AND b.day = %(d)s",
        {"ttl": HOLD_TTL, "s": scope, "d": day, "mark": UNSETTLED}).rowcount


def reserve_budget(scope, day, start, est, limit, meta=None):
    """예상 비용 est를 예약한다. 한도 안이면 예약 id, 넘으면 None.
    meta = (vol, kind, model, user_id) — 정산하지 못하고 만료되면 보수 정산 usage 행에 쓴다"""
    vol, kind, model, user_id = meta or (None, None, None, None)
    args = {"s": scope, "d": day, "start": start}
    with pool.connection() as c, c.transaction():
        lock = "SELECT used FROM budget_day WHERE scope = %(s)s AND day = %(d)s FOR UPDATE"
        if c.execute(lock, args).fetchone() is None:  # 그날 첫 예약 — 예전 사용량을 넣어 만든다 (그 뒤로는 합계를 다시 읽지 않음)
            c.execute(f"INSERT INTO budget_day (scope, day, used) SELECT %(s)s, %(d)s, {_LEGACY_SUM} "  # noqa: S608
                      "ON CONFLICT DO NOTHING", args)
            c.execute(lock, args)  # 만든 행(또는 그사이 남이 만든 행)을 잡는다
        _settle_expired(c, scope, day)
        used = c.execute("SELECT used FROM budget_day WHERE scope = %(s)s AND day = %(d)s", args).fetchone()["used"]
        held = c.execute("SELECT coalesce(sum(usd), 0) AS h FROM budget_hold WHERE scope = %(s)s AND day = %(d)s",
                         args).fetchone()["h"]
        if float(used) + float(held) + est > limit:
            return None
        return c.execute("INSERT INTO budget_hold (scope, day, usd, vol, kind, model, user_id) VALUES (%s,%s,%s,%s,%s,%s,%s) "
                         "RETURNING id", (scope, day, est, vol, kind, model, user_id)).fetchone()["id"]


def settle_budget(hold, scope, day, usd, row):
    """예약 hold를 실제 비용 usd로 정산하고 사용량 행 row = (vol, kind, model, tin, tout, user_id)를 남긴다 (한 트랜잭션).
    예약이 이미 없으면(만료되어 예상 비용으로 보수 정산됨) 아무것도 하지 않는다 — 두 번 세지 않게.
    그때 실제 비용이 예상보다 컸다면 그 차이는 세지 못한다(실제 ≤ 예상이 깨진 경우뿐) — 경고 로그를 남긴다. 잡는 순서는 예약과 같다"""
    vol, kind, model, tin, tout, user_id = row
    with pool.connection() as c, c.transaction():
        _lock_day(c, scope, day)
        if c.execute("DELETE FROM budget_hold WHERE id = %s", (hold,)).rowcount == 0:
            print(f"[budget] 늦은 정산 무시 — 예약 {hold}은 이미 예상 비용으로 정산됨 ({kind}, 실제 ${float(usd):.6f})",
                  file=sys.stderr, flush=True)
            return False
        c.execute("UPDATE budget_day SET used = used + %s WHERE scope = %s AND day = %s", (usd, scope, day))
        c.execute(_USAGE_INSERT, (vol, kind, model, tin, tout, usd, scope, user_id))
    return True


def release_budget(hold):
    """호출이 실패한 예약을 지운다"""
    with pool.connection() as c:
        c.execute("DELETE FROM budget_hold WHERE id = %s", (hold,))


def budget_today(limits):
    """화면용 오늘 예산 {scope: {used, held, limit}} — limits = {scope: 한도}. 행이 없는 예산은 예전 사용량으로 센다.
    held = 남은 예약 전부 (만료된 것도 예상 비용으로 정산될 몫이라 센다)"""
    day, start = kst_day()
    out = {}
    with pool.connection() as c:
        for scope, limit in limits.items():
            r = c.execute(
                "SELECT coalesce((SELECT used FROM budget_day WHERE scope = %(s)s AND day = %(d)s), "  # noqa: S608
                f"{_LEGACY_SUM})::float AS used, (SELECT coalesce(sum(usd), 0) FROM budget_hold WHERE scope = %(s)s "
                "AND day = %(d)s)::float AS held", {"s": scope, "d": day, "start": start}).fetchone()
            out[scope] = {"used": round(r["used"], 6), "held": round(r["held"], 6), "limit": limit}
    return out


def prune_budget():
    """시작할 때마다: 만료된 예약을 예상 비용으로 보수 정산(지난 날 것 포함 — 그날 used에), 지난 호출 수 행을 지운다.
    budget_day(날마다 예산당 한 행)는 남긴다"""
    with pool.connection() as c:
        with c.transaction():
            _settle_expired(c)
        c.execute("DELETE FROM api_quota WHERE win < now() - interval '2 days'")


class _QuotaFull(Exception):
    def __init__(self, kind):
        self.kind = kind


def take_quota(user_key, route, windows):
    """/search·/ask 호출 한 번을 센다. windows = [(kind, 창 시작 시각, 상한)]. 모든 창이 상한 안이면 None(셈),
    하나라도 차면 그 kind (아무 창도 세지 않는다 — 한 트랜잭션). 행 하나를 올리는 문장이라 프로세스·Pod 사이에도 원자적"""
    try:
        with pool.connection() as c, c.transaction():
            for kind, win, cap in windows:
                r = c.execute("INSERT INTO api_quota (user_key, route, kind, win, n) VALUES (%s,%s,%s,%s,1) "
                              "ON CONFLICT (user_key, route, kind, win) DO UPDATE SET n = api_quota.n + 1 "
                              "WHERE api_quota.n < %s RETURNING n", (user_key, route, kind, win, cap)).fetchone()
                if r is None:
                    raise _QuotaFull(kind)
                if kind == "day" and r["n"] == 1:  # 그 사람의 새 날 첫 호출 — 지난 창 행을 치운다 (행 수가 하루치로 묶임)
                    c.execute("DELETE FROM api_quota WHERE user_key = %s AND route = %s AND win < %s", (user_key, route, win))
    except _QuotaFull as e:
        return e.kind
    return None


def refund_quota(user_key, route, windows):
    """take_quota로 센 호출 한 번을 되돌린다 (그 호출의 창들 — 창이 바뀌었으면 그 창 행만 줄인다)"""
    with pool.connection() as c, c.transaction():
        for kind, win, _ in windows:
            c.execute("UPDATE api_quota SET n = n - 1 WHERE user_key = %s AND route = %s AND kind = %s AND win = %s AND n > 0",
                      (user_key, route, kind, win))


def usage_summary(vol=None):
    sql = "SELECT kind, count(*) AS calls, sum(tin) AS tin, sum(tout) AS tout, sum(usd)::float AS usd FROM usage"
    args = ()
    if vol:
        sql += " WHERE vol = %s"
        args = (vol,)
    with pool.connection() as c:
        return c.execute(sql + " GROUP BY kind ORDER BY kind", args).fetchall()


def event(vol, node, phase, doc_id=None, **info):
    """대시보드 진행 화면용 노드 이벤트 (start/end/error)."""
    with pool.connection() as c:
        c.execute("INSERT INTO events (vol, node, phase, doc_id, info) VALUES (%s,%s,%s,%s,%s)",
                  (vol, node, phase, doc_id, json.dumps(info, ensure_ascii=False) if info else None))


def set_run_stop(vol, reason):
    """철 실행이 멈춘 이유를 남긴다 (reason None이면 지움 — 실행·이어 가기 시작)"""
    with pool.connection() as c:
        if reason is None:
            c.execute("DELETE FROM run_stop WHERE vol = %s", (vol,))
        else:
            c.execute("INSERT INTO run_stop (vol, reason) VALUES (%s,%s) ON CONFLICT (vol) DO UPDATE "
                      "SET reason = EXCLUDED.reason, ts = now()", (vol, reason))


def run_stop(vol):
    """철 실행이 멈춘 이유 ('budget') 또는 None"""
    with pool.connection() as c:
        r = c.execute("SELECT reason FROM run_stop WHERE vol = %s", (vol,)).fetchone()
    return r["reason"] if r else None


def events(vol, after=0, limit=500):
    with pool.connection() as c:
        rows = c.execute("SELECT id, ts, node, phase, doc_id, info FROM events WHERE vol = %s AND id > %s "
                         "ORDER BY id LIMIT %s", (vol, after, limit)).fetchall()
    for r in rows:  # 예전 판(https://github.com/reddol18/docflow/issues/28 이전)은 예외 문구를 info.error에 저장했다 → 내보내지 않는다
        if r["info"] and "error" in r["info"]:
            r["info"] = {k: v for k, v in r["info"].items() if k != "error"} | {"code": r["info"].get("code", "internal")}
    return rows


def audit(user, action, vol=None, doc_id=None, result="ok", ts=None, **info):
    """감사 로그: 누가·언제·무엇을(행위·철·문서)·결과. info에는 개수·칸 이름 같은 요약만 — 값·원문은 넣지 않는다
    (값 이력은 edits 표). user는 auth.User 또는 None. ts: 사건 시각 (응답 뒤에 쓰는 행은 요청 때 시각, 없으면 지금)"""
    with pool.connection() as c:
        c.execute("INSERT INTO audit (ts, user_id, username, action, vol, doc_id, result, info) "
                  "VALUES (coalesce(%s::timestamptz, now()),%s,%s,%s,%s,%s,%s,%s)",
                  (ts, getattr(user, "id", None), getattr(user, "username", None), action, vol, doc_id, result,
                   json.dumps(info, ensure_ascii=False) if info else None))


def audit_log(limit=500):
    with pool.connection() as c:
        return c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT %s", (limit,)).fetchall()


def add_review_times(vol, rows, user_id=None):
    """검토 화면이 잰 문서별 작업 시간. rows = [{doc_id, mode, active_ms, opened_at, fields_changed}]"""
    with pool.connection() as c:
        for r in rows:
            c.execute("INSERT INTO review_time (vol, doc_id, mode, active_ms, opened_at, fields_changed, user_id) "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                      (vol, r["doc_id"], r["mode"], r["active_ms"], r.get("opened_at"), r.get("fields_changed"), user_id))


def add_edits(vol, rows, user_id, source):
    """수정 이력: rows = [(doc_id, 칸, 이전 값, 새 값[, 표시])], source = review(검토 제출) | edit(색인 뒤 수정). 한 연결·한 트랜잭션.
    표시 = 고칠 때 그 칸에 검토 표시가 있었나 (https://github.com/reddol18/docflow/issues/23 조건 3). 없으면 NULL(모름)"""
    if not rows:
        return
    with pool.connection() as c, c.transaction(), c.cursor() as cur:
        cur.executemany("INSERT INTO edits (vol, doc_id, field, old, new, user_id, source, flagged) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        [(vol, r[0], r[1], r[2], r[3], user_id, source, r[4] if len(r) > 4 else None) for r in rows])


def create_inspection(vol, summary, rows, user_id):
    """검사 목록을 한 번에 만든다 (한 트랜잭션). 이미 있으면 False"""
    with pool.connection() as c, c.transaction(), c.cursor() as cur:
        cur.execute("INSERT INTO inspection_plan (vol, rate, fields100, seed, flagged, unflagged, sample, created_by) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (vol) DO NOTHING",
                    (vol, summary["rate"], summary["fields100"], summary["seed"], summary["flagged"],
                     summary["unflagged"], summary["sample"], user_id))
        if cur.rowcount == 0:
            return False
        cur.executemany("INSERT INTO inspection (vol, doc_id, reason) VALUES (%s,%s,%s)",
                        [(vol, d, r) for d, r in sorted(rows.items())])
    return True


def inspection_plan(vol):
    """화면용 — 시드·만든 사람 id는 내보내지 않는다"""
    with pool.connection() as c:
        return c.execute("SELECT vol, rate::float AS rate, fields100, flagged, unflagged, sample, created_at "
                         "FROM inspection_plan WHERE vol = %s", (vol,)).fetchone()


def add_review_submitter(vol, user_id):
    """검토를 제출한 사람 — 교차검사의 근거. 감사 로그(실패해도 넘어감)와 달리 실패하면 검토 제출도 실패한다"""
    if user_id is None:
        return
    with pool.connection() as c:
        c.execute("INSERT INTO review_submitters (vol, user_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (vol, user_id))


def inspection_rows(vol):
    """검사 목록 행. owner_id·claim_age(차지한 뒤 지난 초, DB 시계)는 차지 풀기 판단용 — 화면에 내보내지 않는다"""
    with pool.connection() as c:
        return c.execute("SELECT i.doc_id, i.reason, i.inspected_at, i.fixed_fields, i.rejects, u.username AS inspected_by, "
                         "i.inspected_by AS owner_id, extract(epoch FROM now() - i.inspected_at)::float AS claim_age "
                         "FROM inspection i LEFT JOIN users u ON u.id = i.inspected_by WHERE i.vol = %s ORDER BY i.doc_id",
                         (vol,)).fetchall()


def inspection_row(vol, doc_id):
    with pool.connection() as c:
        return c.execute("SELECT * FROM inspection WHERE vol = %s AND doc_id = %s", (vol, doc_id)).fetchone()


_VOL_ENTRANTS = ("SELECT user_id FROM review_submitters WHERE vol = %(vol)s "
                 "UNION SELECT user_id FROM audit WHERE vol = %(vol)s AND action = 'review' AND result = 'ok' "
                 # review_submitters·audit 이전(https://github.com/reddol18/docflow/issues/28 이전)에 검토한 철: 이벤트의 사용자 이름
                 "UNION SELECT u.id FROM events e JOIN users u ON u.username = e.info->>'user' "
                 "WHERE e.vol = %(vol)s AND e.node = 'review' AND e.phase = 'submit'")


def entered(vol, user_id):
    """이 사용자가 입력 단계에 손댄 범위: (철 전체를 검토 제출했나, 칸을 고친 문서 id 집합). 교차검사용 — 한 번에 센다.
    실행 세대(stage_gen)로 거르지 않는다 (의도, https://github.com/reddol18/docflow/issues/86): 다시 돌리기 전에 입력을
    맡았던 사람도 계속 입력한 사람으로 본다 — 작업자 ≠ 검수자를 넓게(안전 쪽으로) 막는다. 단계 승인·반려 기록만 세대로 거른다"""
    with pool.connection() as c:
        whole = c.execute(f"SELECT 1 FROM ({_VOL_ENTRANTS}) t WHERE user_id = %(uid)s LIMIT 1",  # noqa: S608 — 상수 SQL
                          {"vol": vol, "uid": user_id}).fetchone() is not None
        docs = {r["doc_id"] for r in c.execute("SELECT DISTINCT doc_id FROM edits WHERE vol = %s AND user_id = %s "
                                                "AND source IN ('review','edit')", (vol, user_id)).fetchall()}
    return whole, docs


def claim_inspection(vol, doc_id, user_id):
    """검사할 문서를 먼저 차지한다 (동시에 두 사람이 고치지 않게). 이미 누가 차지했으면 False.
    판단은 inspected_at으로 — 사용자 id가 없을 때(인증 끈 개발 모드)도 두 번 검사되지 않게"""
    with pool.connection() as c:
        cur = c.execute("UPDATE inspection SET inspected_by = %s, inspected_at = now() "
                        "WHERE vol = %s AND doc_id = %s AND inspected_at IS NULL", (user_id, vol, doc_id))
        return cur.rowcount == 1


def inspected_fields(vol, doc_id):
    """검사 단계에서 고친 칸 (이력 기준). 지금 실행 세대(stage_gen.since 뒤)의 검사 수정만 — 철을 다시 돌린(/run) 뒤
    새 목록에서 다시 검사할 때 예전 세대 검사 수정까지 세어 오류율이 부풀지 않게 (https://github.com/reddol18/docflow/issues/100)"""
    with pool.connection() as c:
        return sorted(r["field"] for r in c.execute(
            "SELECT DISTINCT field FROM edits WHERE vol = %(v)s AND doc_id = %(d)s AND source = 'inspect' "  # noqa: S608
            f"AND ts >= {_SINCE}", {"v": vol, "d": doc_id}).fetchall())


def reset_inspection(vol):
    """철을 처음부터 다시 돌릴 때 예전 검사 목록을 지운다. 지운 것이 있으면 True"""
    with pool.connection() as c, c.transaction():
        c.execute("DELETE FROM inspection WHERE vol = %s", (vol,))
        return c.execute("DELETE FROM inspection_plan WHERE vol = %s", (vol,)).rowcount > 0


def release_inspection(vol, doc_id, user_id):
    """검사하다 실패하면(고치기·끝내기·확정) 이 사용자의 차지를 푼다"""
    with pool.connection() as c:
        c.execute("UPDATE inspection SET inspected_by = NULL, inspected_at = NULL, fixed_fields = NULL "
                  "WHERE vol = %s AND doc_id = %s AND inspected_by IS NOT DISTINCT FROM %s", (vol, doc_id, user_id))


def claim_row(vol, doc_id):
    """차지 풀기 판단용: 차지한 사람 id·시각·끝남 여부와 차지한 뒤 지난 초(DB 시계). 목록에 없으면 None"""
    with pool.connection() as c:
        return c.execute("SELECT inspected_by AS owner_id, inspected_at, fixed_fields, "
                         "extract(epoch FROM now() - inspected_at)::float AS claim_age "
                         "FROM inspection WHERE vol = %s AND doc_id = %s", (vol, doc_id)).fetchone()


def release_claim(vol, doc_id, inspected_at):
    """끝나지 않은 검사 차지를 푼다 (https://github.com/reddol18/docflow/issues/100). 확인 때 읽은 차지(inspected_at)가
    그대로이고 아직 끝나지 않았을 때만 — 그 사이 끝났거나 다른 차지로 바뀌었으면 건드리지 않는다. 풀었으면 True"""
    with pool.connection() as c:
        return c.execute("UPDATE inspection SET inspected_by = NULL, inspected_at = NULL, fixed_fields = NULL "
                         "WHERE vol = %s AND doc_id = %s AND inspected_at = %s AND fixed_fields IS NULL",
                         (vol, doc_id, inspected_at)).rowcount == 1


def inspection_stats(start=None, end=None):
    """철별 표본 검사 결과: 표본 수, 검사 끝난 표본 n, 그중 고친 k, 추정 오류율 k/n.
    start·end(시각)를 주면 그 기간에 검사한 것만 센다 (리포트 기간과 맞춤). 끝나지 않은(차지만 한) 검사는 세지 않는다.
    반려된 표본(https://github.com/reddol18/docflow/issues/94)은 다시 검사하기 전에도 검사해 오류를 찾은 것으로 센다
    (기간은 검사 시각, 아직 다시 검사하지 않았으면 반려 시각)"""
    done = "i.reason = 'sample' AND (i.fixed_fields IS NOT NULL OR i.rejects > 0)"
    at = "coalesce(i.inspected_at, i.rejected_at)"
    period = f" AND {at} >= %(start)s AND {at} < %(end)s" if start and end else ""
    with pool.connection() as c:
        rows = c.execute("SELECT p.vol, p.sample, p.rate::float AS rate, "  # noqa: S608 — 상수 조각만 끼움
                         f"count(*) FILTER (WHERE {done}{period}) AS inspected, "
                         f"count(*) FILTER (WHERE {done}{period} AND (cardinality(i.fixed_fields) > 0 OR i.rejects > 0)) "
                         "AS fixed "
                         "FROM inspection_plan p LEFT JOIN inspection i ON i.vol = p.vol GROUP BY p.vol, p.sample, p.rate "
                         "ORDER BY p.vol", {"start": start, "end": end}).fetchall()
    for r in rows:
        r["error_rate"] = round(r["fixed"] / r["inspected"], 4) if r["inspected"] else None
    return rows


def stage_of_source(source):
    """수정 이력 source → 단계: 입력(검토 제출·색인 뒤 수정) 'entry' / 표본 검사 'inspect'
    (https://github.com/reddol18/docflow/issues/10) / 설정 흐름의 검수 단계 'stage:<단계 이름>' → 그 단계 이름
    (https://github.com/reddol18/docflow/issues/86). 수정 이력 화면과 검수 오류목록이 이것 하나를 쓴다"""
    if source == "inspect":
        return "inspect"
    if source.startswith("stage:"):
        return source[len("stage:"):]
    return "entry"


# 사람 칸: sso — SSO 사용자는 이름을 제공자가 정하므로 local 계정과 이름이 같을 수 있다 → 구별해서 보여 준다.
# 수정 이력 화면과 검수 오류목록(표시 이름 모드)이 같은 칸을 쓴다
_USER_COLS = "u.username, u.name, u.issuer IS NOT NULL AS sso"


def edit_history(vol, doc_id):
    with pool.connection() as c:
        rows = c.execute(f"SELECT e.ts, e.field, e.old, e.new, e.source, {_USER_COLS} FROM edits e "  # noqa: S608 — 상수
                         "LEFT JOIN users u ON u.id = e.user_id WHERE e.vol = %s AND e.doc_id = %s ORDER BY e.id",
                         (vol, doc_id)).fetchall()
    for r in rows:
        r["stage"] = stage_of_source(r["source"])
    return rows


def add_export(vol, problems, user_id):
    """납품 출력 기록 (감사 로그와 따로 — 감사 로그 보존 기간 정리가 일괄 삭제의 근거를 지우지 않게)"""
    with pool.connection() as c:
        c.execute("INSERT INTO exports (vol, problems, user_id) VALUES (%s,%s,%s)", (vol, problems, user_id))


def last_export(vol, stage_moves=False):
    """마지막 출력이 철의 지금 내용과 같은가. None(내보낸 적 없음) 또는 {ts, problems, current}.
    current: 출력 뒤에 색인이 바뀌지 않았고(documents.updated_at — 실행·검토·수정·검사가 모두 여기를 바꾼다)
    쪽을 다시 올리거나 다시 돌리지 않았음(감사 로그 upload·run·resume).
    stage_moves: 검토 단계 이동도 내용 변화로 본다 — 출력 전 검증이 미확정 문서를 셀 때 (흐름 설정 count_unconfirmed)"""
    moves = ", (SELECT max(ts) FROM stage_log WHERE vol = %(v)s)" if stage_moves else ""
    with pool.connection() as c:
        e = c.execute("SELECT ts, problems FROM exports WHERE vol = %s ORDER BY id DESC LIMIT 1", (vol,)).fetchone()
        if not e:
            return None
        changed = c.execute(
            "SELECT greatest((SELECT max(updated_at) FROM documents WHERE vol = %(v)s), "  # noqa: S608 — 상수 조각만 끼움
            "(SELECT max(ts) FROM audit WHERE vol = %(v)s AND action IN ('upload','run','resume') AND result = 'ok')"
            f"{moves}) AS t", {"v": vol}).fetchone()["t"]
    return {**e, "current": changed is None or changed < e["ts"]}


# ---------- 검토 단계 (https://github.com/reddol18/docflow/issues/86) ----------
# doc_stage: 문서가 지금 어느 단계·몇 번째 차례(round)에 있나. 행이 없으면 흐름의 처음 단계 (app/workflow.py initial)
# stage_log: 단계 승인·반려 기록 (누가·언제·어느 단계·차례·어디로·사유·고친 칸) — 오류목록 내보내기의 원천
# stage_gen: 철의 실행 세대. 철을 처음부터 다시 돌리면(/run) 하나 늘고, 작업자 ≠ 검수자·단계 기록은 지금 세대만 본다
# 문서 하나를 바꾸는 일(입력 수정·검사·단계 승인/반려)은 doc_lock 안에서 확인하고 쓴다 — 확인과 쓰기 사이에 끼어들지 못하게
_GEN = "coalesce((SELECT gen FROM stage_gen WHERE vol = %(v)s), 0)"
_SINCE = "coalesce((SELECT since FROM stage_gen WHERE vol = %(v)s), '-infinity'::timestamptz)"


LOCK_WAIT = float(os.environ.get("DOC_LOCK_WAIT_SEC", "10"))  # 잠금을 이만큼 기다려도 못 얻으면 LockBusy (main이 409로)


class LockBusy(Exception):
    """다른 요청이 같은 문서·철을 처리 중이라 LOCK_WAIT 안에 잠금을 얻지 못함"""


def _lock_key(name):
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)


# 프로세스 안 잠금 (키를 256칸에 나눠 담는다). RLock: 한 요청이 문서 잠금 뒤 철 잠금을 같은 칸에서 다시 잡을 수 있게
_STRIPES = [threading.RLock() for _ in range(256)]
_held = threading.local()  # 이 스레드(요청)가 쥔 잠금용 연결 — 겹친 잠금은 같은 연결에 건다 (요청마다 잠금 연결 하나)


@contextmanager
def _pg_lock(c, key, deadline):
    """세션 advisory lock. 마감까지 pg_try_advisory_lock을 되풀이한다. 풀 때 실패하면 연결을 닫아 서버가 풀게 한다"""
    while not c.execute("SELECT pg_try_advisory_lock(%s) AS ok", (key,)).fetchone()["ok"]:
        if time.monotonic() >= deadline:
            raise LockBusy("잠금 대기 시간 초과")
        time.sleep(0.05)
    try:
        yield
    finally:
        try:
            c.execute("SELECT pg_advisory_unlock(%s)", (key,))
        except Exception:
            c.close()  # 닫힌 연결은 풀이 버린다 → 세션이 끝나며 잠금이 풀린다


@contextmanager
def named_lock(name, wait=None):
    """이름 잠금: 프로세스 안 잠금 + Postgres 세션 advisory lock (다른 프로세스·Pod 사이). 기다림은 LOCK_WAIT까지
    (wait를 주면 그만큼, 0이면 한 번만 잡아 보고 못 잡으면 바로 LockBusy).
    확인과 쓰기가 여러 연결에 걸치므로(그래프 상태·documents·edits·stage_log) 한 트랜잭션으로 묶지 않고, 잠금을 쥔 동안
    다른 요청이 같은 대상을 확인·쓰지 못하게 한다. 잠금용 연결(lock_pool)은 따로 둔다 — 같은 풀이면 잠금 대기가 쓰기 연결을
    다 잡아 멈출 수 있다. 트랜잭션을 열어 두지 않는다(xact lock이 아님): 트랜잭션 중인 연결이 있으면 다른 연결을 멈추는
    시험 서버(PGlite)가 있다. 잠금 순서는 문서 → 철로 고정한다 (교착 없게)"""
    wait = LOCK_WAIT if wait is None else wait
    key = _lock_key(name)
    deadline = time.monotonic() + wait
    stripe = _STRIPES[key % len(_STRIPES)]
    if not stripe.acquire(timeout=wait):
        raise LockBusy("잠금 대기 시간 초과")
    try:
        outer = getattr(_held, "conn", None)
        if outer is not None:
            with _pg_lock(outer, key, deadline):
                yield
            return
        try:
            c = lock_pool.getconn(timeout=max(0.1, deadline - time.monotonic()))
        except PoolTimeout:
            raise LockBusy("잠금 연결 대기 시간 초과") from None
        _held.conn = c
        try:
            with _pg_lock(c, key, deadline):
                yield
        finally:
            _held.conn = None
            lock_pool.putconn(c)
    finally:
        stripe.release()


def doc_lock(vol, doc_id):
    """문서 하나를 바꾸는 일(입력 수정·검사·단계 승인/반려)의 확인과 쓰기"""
    return named_lock(f"docflow-doc/{vol}/{doc_id}")


def vol_lock(vol):
    """철의 그래프 상태 읽고 쓰기(get_state → update_state) — 같은 철 다른 문서의 동시 수정이 서로 덮어쓰지 않게"""
    return named_lock(f"docflow-vol/{vol}")


def stage_rows(vol):
    with pool.connection() as c:
        return {r["doc_id"]: r for r in c.execute(
            "SELECT doc_id, stage, round, last_reason, rejected_from FROM doc_stage WHERE vol = %s",
            (vol,)).fetchall()}


def ensure_stage(vol, doc_id, stage):
    """행이 없으면 만든다 (이미 있으면 그대로). 지금 행"""
    with pool.connection() as c:
        c.execute("INSERT INTO doc_stage (vol, doc_id, stage) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (vol, doc_id, stage))
        return c.execute("SELECT * FROM doc_stage WHERE vol = %s AND doc_id = %s", (vol, doc_id)).fetchone()


def current_gen(vol):
    with pool.connection() as c:
        return c.execute(f"SELECT {_GEN} AS g", {"v": vol}).fetchone()["g"]  # noqa: S608 — 상수 조각만 끼움


def _same_gen(c, vol, gen):
    """트랜잭션 안에서 세대가 확인 때와 같은가 (stage_gen 행을 FOR SHARE로 잡아 /run의 세대 올리기와 엇갈리지 않게)"""
    r = c.execute("SELECT gen FROM stage_gen WHERE vol = %s FOR SHARE", (vol,)).fetchone()
    return (r["gen"] if r else 0) == gen


def move_stage(vol, doc_id, stage, rnd, action, to_stage, to_round, user_id, reason=None, fixed=None, gen=None,
               init=None):
    """단계 이동과 기록을 한 트랜잭션으로 (doc_lock 안에서 부른다). 옮겼으면 True. 옮기지 않는 경우(False):
    확인 때 읽은 세대(gen)가 바뀜(그 사이 /run이 다시 돌림), 문서의 단계·차례가 바뀜.
    행이 없던 문서는 같은 트랜잭션에서 처음 단계(init) 행을 만든다. 반려면 사유와 반려한 단계를 문서에 남기고,
    반려한 단계가 승인하거나 확정되면 지운다 (기록은 stage_log에 남음)"""
    try:
        with pool.connection() as c, c.transaction():
            if gen is not None and not _same_gen(c, vol, gen):
                return False
            if not _move_one(c, vol, doc_id, stage, rnd, action, to_stage, to_round, user_id, reason, fixed, init):
                raise _Rollback  # 만든 처음 단계 행까지 되돌린다
    except _Rollback:
        return False
    return True


def _move_one(c, vol, doc_id, stage, rnd, action, to_stage, to_round, user_id, reason, fixed, init, by=None):
    """트랜잭션 안에서 문서 하나를 옮기고 기록한다 (move_stage·reject_sample이 함께 쓴다). 옮겼으면 True.
    by: 처리한 단계 (기록·반려한 단계 칸) — 철 전체 되돌림에서 표본 단계가 다른 위치(확정 등)의 문서를 옮길 때. 기본은 stage"""
    by = by or stage
    if init is not None:
        c.execute("INSERT INTO doc_stage (vol, doc_id, stage) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                  (vol, doc_id, init))
    n = c.execute(
        "UPDATE doc_stage SET stage = %(to)s, round = %(tr)s, "
        "last_reason = CASE WHEN %(rej)s THEN %(why)s WHEN rejected_from = %(by)s OR %(to)s = %(fin)s THEN NULL "
        "ELSE last_reason END, "
        "rejected_from = CASE WHEN %(rej)s THEN %(by)s WHEN rejected_from = %(by)s OR %(to)s = %(fin)s THEN NULL "
        "ELSE rejected_from END, updated_at = now() "
        "WHERE vol = %(v)s AND doc_id = %(d)s AND stage = %(s)s AND round = %(r)s",
        {"to": to_stage, "tr": to_round, "rej": action == "reject", "why": reason, "fin": CONFIRMED,
         "v": vol, "d": doc_id, "s": stage, "by": by, "r": rnd}).rowcount
    if n != 1:
        return False
    add_stage_log(vol, doc_id, by, rnd, action, to_stage, user_id, reason, fixed, conn=c)
    return True


class _Rollback(Exception):
    """move_stage·reject_sample 트랜잭션을 되돌리는 신호"""


def reject_sample(vol, doc_id, stage, rnd, to_stage, user_id, reason, gen, init, volume=None):
    """표본 단계 반려 (https://github.com/reddol18/docflow/issues/94) — 한 트랜잭션으로 (doc_lock 안에서 부른다):
      1. 검사 목록 행에 반려를 센다 (inspection.rejects·rejected_at, 반려한 사람은 rejected_by에 한 번만).
         차지된(검사 중·끝난) 행이면 쓰지 않는다
      2. 그 문서를 to_stage로, 차례 +1, 사유·반려한 단계를 문서에 (move_stage와 같은 규칙), stage_log에 reject
      3. volume={"at": 기준 건수, "rejectors": 기준 반려자 수, "doc_ids": 철의 문서 id, "back": 되돌릴 위치 이름들,
         "reason": 기록 사유}를 주면 (다): 이 철 검사 목록의 반려된 무작위 표본 문서 수(reason=sample, 오류 건수)가
         기준 이상이고 그 표본을 반려한 서로 다른 사람(반려자 수)도 기준 이상일 때 — 검사자 한 명이 철 전체를 되돌리지
         못하게 (보안 리뷰 V4.1.3). 검사 목록은 세대가 바뀌거나(/run) 철 전체를 되돌리면 지워지므로 오류 건수·반려자 수는
         지금 검사 목록 안에서만 센다. 반려자가 모자라면 그 문서만 재작업((가)와 같음)
         back 위치(표본 단계·확정·그 사이 단계)에 있는 다른 문서도 모두 to_stage로 (차례 +1, stage_log에 reject와 기록 사유),
         검사 목록을 지운다 — 돌아온 철은 새 표본으로. 함께 옮긴 문서의 기록은 user_id 없이 남긴다(철 전체 처리 — 반려한
         사람은 감사 로그에). 그때 다른 문서가 검사 중이면(차지만 있고 끝나지 않음) 아무것도 쓰지 않고 {"busy": 검사 중 문서 id 목록}
    세대가 바뀌었거나(/run) 행·단계가 확인 때와 다르면 아무것도 쓰지 않고 None.
    결과 {"errors": 오류 건수, "rejectors": 반려자 수, "volume": 철 전체를 되돌렸나, "moved": 함께 되돌린 다른 문서 수,
          "moved_ids": 함께 되돌린 다른 문서 id (감사 로그에 — stage_log에는 사람 없이 남으므로)}"""
    try:
        with pool.connection() as c, c.transaction():
            if not _same_gen(c, vol, gen):
                return None
            claimed = []
            if volume is not None:
                # 철의 검사 목록 행을 doc_id 순서로 모두 잡는다: 같은 철의 반려끼리 차례로(오류 건수를 서로 못 보고 놓치거나
                # 교착되지 않게), 되돌리는 동안 다른 문서의 검사 차지가 끼어들지 못하게(차지는 기다렸다가 지워진 행에 409)
                rows = c.execute("SELECT doc_id, inspected_at, fixed_fields FROM inspection WHERE vol = %s "
                                 "ORDER BY doc_id FOR UPDATE", (vol,)).fetchall()
                claimed = [r["doc_id"] for r in rows if r["doc_id"] != doc_id and r["inspected_at"] is not None
                           and r["fixed_fields"] is None]
            if c.execute("UPDATE inspection SET rejects = rejects + 1, rejected_at = now(), "
                         "rejected_by = CASE WHEN %(u)s::bigint = ANY(rejected_by) THEN rejected_by "
                         "ELSE array_append(rejected_by, %(u)s::bigint) END "
                         "WHERE vol = %(v)s AND doc_id = %(d)s AND inspected_at IS NULL",
                         {"u": user_id, "v": vol, "d": doc_id}).rowcount != 1:
                raise _Rollback
            if not _move_one(c, vol, doc_id, stage, rnd, "reject", to_stage, rnd + 1, user_id, reason, None, init):
                raise _Rollback
            # 표본 오류 = 반려된 무작위 표본 문서 수 (reason=sample). 표시 문서·100% 검수 칸 문서의 반려는 그 문서만 되돌린다
            # — 표본 밖 문서를 의심할 근거는 무작위 표본의 오류이므로. 반려자 수 = 그 표본을 반려한 서로 다른 사람 수
            # (같은 사람이 같은·다른 문서를 여러 번 반려해도 1명)
            n = c.execute("SELECT count(*) AS errors, "
                          "(SELECT count(DISTINCT u) FROM inspection, unnest(rejected_by) AS u "
                          " WHERE vol = %(v)s AND reason = 'sample' AND rejects > 0) AS rejectors "
                          "FROM inspection WHERE vol = %(v)s AND reason = 'sample' AND rejects > 0",
                          {"v": vol}).fetchone()
            out = {"errors": n["errors"], "rejectors": n["rejectors"], "volume": False, "moved": 0, "moved_ids": []}
            if volume is None or n["errors"] < volume["at"] or n["rejectors"] < volume["rejectors"]:
                return out
            if claimed:  # 검사 중인 문서가 있으면 되돌리지 않는다 — 그 검사가 고친 칸이 되돌린 문서에 남지 않게
                raise _Busy(claimed)
            others = [d for d in volume["doc_ids"] if d != doc_id]
            if init is not None and others:  # 행이 없는 문서는 처음 단계 행부터 (위치는 그대로)
                c.cursor().executemany("INSERT INTO doc_stage (vol, doc_id, stage) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                                       [(vol, d, init) for d in others])
            rows = c.execute("SELECT doc_id, stage, round FROM doc_stage WHERE vol = %s AND doc_id = ANY(%s) "
                             "AND stage = ANY(%s) ORDER BY doc_id FOR UPDATE",
                             (vol, others, list(volume["back"]))).fetchall()
            for r in rows:
                if not _move_one(c, vol, r["doc_id"], r["stage"], r["round"], "reject", to_stage, r["round"] + 1,
                                 None, volume["reason"], None, None, by=stage):  # 사람 행위 아님 → 작업자≠검수자에 안 듦
                    raise _Rollback
            c.execute("DELETE FROM inspection WHERE vol = %s", (vol,))
            c.execute("DELETE FROM inspection_plan WHERE vol = %s", (vol,))
            out.update(volume=True, moved=len(rows), moved_ids=[r["doc_id"] for r in rows])
            return out
    except _Rollback:
        return None
    except _Busy as e:
        return {"busy": e.args[0]}


class _Busy(Exception):
    """철 전체 되돌림 때 다른 문서의 검사가 진행 중 (검사 중 문서 id 목록) — reject_sample 트랜잭션을 되돌린다"""


def confirm_sample(vol, doc_id, stage, rnd, user_id, fixed, gen):
    """표본 검사를 끝내고(inspection.fixed_fields) 문서를 확정으로 옮기고 기록한다 — 셋을 한 트랜잭션으로.
    끝냄과 확정 사이에 파드가 죽으면 '검사함'인데 확정되지 않은 문서가 남아 다시 검사도 차지 풀기도 못 했다
    (https://github.com/reddol18/docflow/issues/100) — 이제는 둘 다 쓰이거나 둘 다 안 쓰여 차지만 남고, 차지는 화면에서 푼다.
    행이 없던 문서(기본 흐름)는 만든다. 세대가 바뀌었거나(/run) 이 사용자의 끝나지 않은 검사 차지가 없으면 쓰지 않고 False"""
    with pool.connection() as c, c.transaction():
        if not _same_gen(c, vol, gen):
            return False
        if c.execute("UPDATE inspection SET fixed_fields = %s WHERE vol = %s AND doc_id = %s AND inspected_at IS NOT NULL "
                     "AND fixed_fields IS NULL AND inspected_by IS NOT DISTINCT FROM %s",
                     (fixed, vol, doc_id, user_id)).rowcount != 1:
            return False
        c.execute("INSERT INTO doc_stage (vol, doc_id, stage, round) VALUES (%(v)s, %(d)s, %(fin)s, %(r)s) "
                  "ON CONFLICT (vol, doc_id) DO UPDATE SET stage = %(fin)s, last_reason = NULL, rejected_from = NULL, "
                  "updated_at = now() WHERE doc_stage.stage = %(s)s",
                  {"v": vol, "d": doc_id, "fin": CONFIRMED, "r": rnd, "s": stage})
        add_stage_log(vol, doc_id, stage, rnd, "approve", CONFIRMED, user_id, None, fixed, conn=c)
    return True


def stage_fixed_fields(vol, doc_id, stage, sources):
    """이 단계 차례에 고친 칸 (이력 기준): 문서가 지금 세대에 이 단계로 들어온 뒤(마지막 stage_log to_stage, 없으면
    세대 시작) 이 단계 source(입력은 edit, 검수는 stage:<단계>)로 들어온 수정. 앞선 승인이 칸 반영 뒤 실패해
    다시 승인할 때 차이가 없어도 고친 칸이 기록에서 빠지지 않게"""
    with pool.connection() as c:
        return sorted(r["field"] for r in c.execute(
            "SELECT DISTINCT field FROM edits WHERE vol = %(v)s AND doc_id = %(d)s AND source = ANY(%(src)s) "  # noqa: S608
            f"AND ts >= greatest({_SINCE}, (SELECT max(ts) FROM stage_log WHERE vol = %(v)s AND doc_id = %(d)s "
            f"AND to_stage = %(s)s AND gen = {_GEN}))",
            {"v": vol, "d": doc_id, "s": stage, "src": list(sources)}).fetchall())


def backfill_inspected(stage):
    """예전 판에서 검사가 끝난 문서(단계 행 없음)를 확정 행으로, 승인 기록(stage_log)도 함께 — 시작할 때마다, 남은 것만.
    옮긴 행 수. 예전 판에서 끝나지 않은 검사 차지(inspected_at만 있고 fixed_fields 없음)는 건드리지 않는다 (README)"""
    with pool.connection() as c, c.transaction():
        return c.execute(
            "WITH moved AS (INSERT INTO doc_stage (vol, doc_id, stage) SELECT vol, doc_id, %(fin)s FROM inspection "
            "WHERE inspected_at IS NOT NULL AND fixed_fields IS NOT NULL ON CONFLICT (vol, doc_id) "
            "DO UPDATE SET stage = EXCLUDED.stage WHERE doc_stage.stage = %(s)s RETURNING vol, doc_id) "
            "INSERT INTO stage_log (vol, doc_id, stage, round, action, to_stage, user_id, fixed_fields, gen, ts) "
            "SELECT i.vol, i.doc_id, %(s)s, 1, 'approve', %(fin)s, i.inspected_by, i.fixed_fields, "
            "coalesce((SELECT gen FROM stage_gen g WHERE g.vol = i.vol), 0), i.inspected_at "
            "FROM moved m JOIN inspection i ON i.vol = m.vol AND i.doc_id = m.doc_id",
            {"fin": CONFIRMED, "s": stage}).rowcount


def add_stage_log(vol, doc_id, stage, rnd, action, to_stage, user_id, reason=None, fixed=None, conn=None):
    sql = ("INSERT INTO stage_log (vol, doc_id, stage, round, action, to_stage, user_id, reason, fixed_fields, gen) "  # noqa: S608
           f"VALUES (%(v)s,%(d)s,%(s)s,%(r)s,%(a)s,%(to)s,%(u)s,%(why)s,%(fx)s,{_GEN})")
    args = {"v": vol, "d": doc_id, "s": stage, "r": rnd, "a": action, "to": to_stage, "u": user_id, "why": reason,
            "fx": fixed}
    if conn is not None:
        conn.execute(sql, args)
        return
    with pool.connection() as c:
        c.execute(sql, args)


def stage_actors(vol, user_id):
    """이 사용자가 지금 세대에 승인·반려한 단계 {doc_id: {단계 이름}} — 작업자 ≠ 검수자 확인용 (검수 단계 수정 이력 포함)"""
    out = {}
    args = {"v": vol, "u": user_id}
    with pool.connection() as c:
        for r in c.execute("SELECT DISTINCT doc_id, stage FROM stage_log "  # noqa: S608 — 상수 조각만 끼움
                           f"WHERE vol = %(v)s AND user_id = %(u)s AND gen = {_GEN}", args).fetchall():
            out.setdefault(r["doc_id"], set()).add(r["stage"])
        for r in c.execute("SELECT DISTINCT doc_id, substr(source, 7) AS stage FROM edits "  # noqa: S608
                           f"WHERE vol = %(v)s AND user_id = %(u)s AND source LIKE 'stage:%%' AND ts >= {_SINCE}",
                           args).fetchall():
            out.setdefault(r["doc_id"], set()).add(r["stage"])
    return out


def inspected_docs_by(vol, user_id):
    """검사(표본 단계)를 맡은 문서 — 차지했거나 지금 세대에 검사로 칸을 고친 문서"""
    with pool.connection() as c:
        return {r["doc_id"] for r in c.execute(
            "SELECT doc_id FROM inspection WHERE vol = %(v)s AND inspected_by = %(u)s "  # noqa: S608
            "UNION SELECT doc_id FROM edits WHERE vol = %(v)s AND user_id = %(u)s AND source = 'inspect' "
            f"AND ts >= {_SINCE}", {"v": vol, "u": user_id}).fetchall()}


def stage_history(vol, doc_id):
    """문서의 지금 세대 단계 기록 — 화면과 오류목록 내보내기용 (사유·고친 칸 포함, 사용자 id는 이름으로).
    예전 세대 기록은 표에 남아 있다 (gen)"""
    with pool.connection() as c:
        return c.execute("SELECT s.ts, s.stage, s.round, s.action, s.to_stage, s.reason, s.fixed_fields, "  # noqa: S608
                         "u.username, u.name FROM stage_log s LEFT JOIN users u ON u.id = s.user_id "
                         f"WHERE s.vol = %(v)s AND s.doc_id = %(d)s AND s.gen = {_GEN} ORDER BY s.id",
                         {"v": vol, "d": doc_id}).fetchall()


def gen_edits(vol):
    """철의 지금 세대 수정 이력 (stage_gen.since 뒤, id 순) — 검수 오류목록용 (https://github.com/reddol18/docflow/issues/88).
    user_id는 가린 ID를 만드는 데만 쓰고 파일에 싣지 않는다. 사람 칸(_USER_COLS)은 수정 이력 화면과 같다"""
    with pool.connection() as c:
        return c.execute("SELECT e.id, e.ts, e.doc_id, e.field, e.old, e.new, e.source, e.user_id, "  # noqa: S608
                         f"{_USER_COLS} FROM edits e LEFT JOIN users u ON u.id = e.user_id "
                         f"WHERE e.vol = %(v)s AND e.ts >= {_SINCE} ORDER BY e.id", {"v": vol}).fetchall()


def gen_stage_log(vol):
    """철의 지금 세대 단계 승인·반려 기록 (id 순) — 검수 오류목록용. 예전 세대(다시 돌리기 전) 기록은 빼고 본다"""
    with pool.connection() as c:
        return c.execute("SELECT s.id, s.ts, s.doc_id, s.stage, s.round, s.action, s.to_stage, s.reason, "  # noqa: S608
                         f"s.fixed_fields, s.user_id, {_USER_COLS} FROM stage_log s "
                         f"LEFT JOIN users u ON u.id = s.user_id WHERE s.vol = %(v)s AND s.gen = {_GEN} ORDER BY s.id",
                         {"v": vol}).fetchall()


def reset_stages(vol):
    """철을 처음부터 다시 돌릴 때: 실행 세대를 하나 올리고 단계 위치를 지운다 (기록 stage_log는 세대와 함께 남긴다).
    지운 위치 행 수"""
    with pool.connection() as c, c.transaction():
        c.execute("INSERT INTO stage_gen (vol, gen, since) VALUES (%s, 1, clock_timestamp()) ON CONFLICT (vol) "
                  "DO UPDATE SET gen = stage_gen.gen + 1, since = clock_timestamp()", (vol,))
        return c.execute("DELETE FROM doc_stage WHERE vol = %s", (vol,)).rowcount


# 납품 뒤 지우는 사업 데이터 (https://github.com/reddol18/docflow/issues/12): 값·원문이 든 표.
# 남기는 표: usage(비용)·audit(감사)·review_time(작업 시간)·exports(출력 기록) — 개수·시각만 있고 값은 없다
PURGE_TABLES = ("documents", "edits", "events", "inspection", "inspection_plan", "review_submitters",
                "doc_stage", "stage_log",  # 단계 기록에는 반려 사유(사람이 쓴 글)가 있다
                "vol_run", "run_page",  # 실행 행(검토 값이 남을 수 있음) — https://github.com/reddol18/docflow/issues/5
                # 운영 평가 (https://github.com/reddol18/docflow/issues/23): 근거 문서 클릭, 고친 값으로 만든 평가 후보(칸 값이 질의)
                "ops_signal", "eval_feedback")


def purge_files(vol):
    """철의 파일을 지운다 — 쪽 이미지를 먼저 (그 뒤에 시작한 /head는 원본이 없어 미리보기를 저장하지 않는다). 지운 파일 수.
    head(/head 미리보기, https://github.com/reddol18/docflow/issues/15)는 원본을 이미 읽은 /head가 지우는 사이에 파일을 놓을 수
    있다 → rmtree가 '폴더가 비지 않음'으로 실패하면 몇 번 다시 지운다 (놓은 쪽도 쓴 뒤 원본이 없으면 스스로 지운다, main._save_head)"""
    files = 0
    for kind in ("pages", "ocr", "crops", "head"):
        d = under(kind, vol)
        if not d.exists():
            continue
        files += sum(1 for p in d.rglob("*") if p.is_file())
        for attempt in range(5):
            try:
                shutil.rmtree(d)
                break
            except OSError:
                if not d.exists():
                    break
                if kind != "head" or attempt == 4:
                    raise
                time.sleep(0.05)
    return files


def purge_volume(vol, delete_thread):
    """철 하나의 사업 데이터를 지운다: Qdrant 벡터 → 파일 → LangGraph 체크포인트 → Postgres 행(한 트랜잭션).
    바깥 저장소를 먼저 지운다 — 중간에 실패해도 출력 기록(exports)과 문서 행이 남아 다시 부르면 이어서 지운다.
    체크포인트는 저장기의 delete_thread로 (내부 표 목록을 이 코드가 따라가지 않게). 지운 개수를 돌려준다"""
    out = {"vectors": delete_vectors(vol)}
    out["files"] = purge_files(vol)
    delete_thread(vol)
    with pool.connection() as c, c.transaction():
        for t in PURGE_TABLES:
            out[t] = c.execute(f"DELETE FROM {t} WHERE vol = %s", (vol,)).rowcount  # noqa: S608 — 고정된 표 이름
        c.execute("DELETE FROM run_stop WHERE vol = %s", (vol,))  # 값은 없지만 지운 철의 멈춤 이유가 남지 않게
    return out


def save_documents(docs, schema=None):
    """칸 값은 fields jsonb 그대로, 검색용 열(search_text·year)은 스키마 search 설정으로 만든다"""
    schema = schema or fields.SCHEMA
    with pool.connection() as c:
        for d in docs:
            _upsert_doc(c, d, schema)


def _upsert_doc(c, d, schema):
    f = d["fields"]
    c.execute(
        """INSERT INTO documents (doc_id, vol, pages, fields, search_text, year, flags, reviewed, updated_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s, now())
           ON CONFLICT (vol, doc_id) DO UPDATE SET pages=EXCLUDED.pages, fields=EXCLUDED.fields,
             search_text=EXCLUDED.search_text, year=EXCLUDED.year, flags=EXCLUDED.flags,
             reviewed=EXCLUDED.reviewed, updated_at=now()""",
        (d["doc_id"], d["vol"], d["pages"], json.dumps(f, ensure_ascii=False),
         fields.search_text(schema, f), fields.year_of(schema, f),
         json.dumps(d["flags"], ensure_ascii=False), d.get("reviewed", False)))
    if d.get("edited"):
        c.execute("UPDATE documents SET edited = true WHERE vol = %s AND doc_id = %s", (d["vol"], d["doc_id"]))


def index_time(vol):
    """철을 처음 색인한 시각 (index 노드 끝 이벤트). 없으면 None"""
    with pool.connection() as c:
        return c.execute("SELECT min(ts) AS t FROM events WHERE vol = %s AND node = 'index' AND phase = 'end'",
                         (vol,)).fetchone()["t"]


def restore_documents(vol, docs, created_at, schema=None):
    """documents 행을 그래프 상태 그대로 다시 쓴다 (옮기기의 바로잡기 — https://github.com/reddol18/docflow/issues/50).
    save_documents와 달리 edited도 상태대로 (켜고 끈다), 새로 만드는 행의 created_at은 철의 색인 시각
    (리포트 '색인 문서 수'가 바로잡은 날에 부풀지 않게; 모르면 NULL — 리포트가 세지 않는다). 있던 행의 created_at은 그대로.
    있던 행의 updated_at도 그대로 둔다 — 바로잡기는 출력 내용(그래프 상태)을 바꾸지 않으므로, 내보낸 철이 '내보낸 뒤
    바뀜'(last_export current False → 일괄 삭제 409)이 되지 않게"""
    schema = schema or fields.SCHEMA
    with pool.connection() as c, c.transaction(), c.cursor() as cur:
        cur.executemany(
            """INSERT INTO documents (doc_id, vol, pages, fields, search_text, year, flags, reviewed, edited, created_at,
                                      updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
               ON CONFLICT (vol, doc_id) DO UPDATE SET pages=EXCLUDED.pages, fields=EXCLUDED.fields,
                 search_text=EXCLUDED.search_text, year=EXCLUDED.year, flags=EXCLUDED.flags,
                 reviewed=EXCLUDED.reviewed, edited=EXCLUDED.edited""",
            [(d["doc_id"], vol, d["pages"], json.dumps(d["fields"], ensure_ascii=False),
              fields.search_text(schema, d["fields"]), fields.year_of(schema, d["fields"]),
              json.dumps(d.get("flags"), ensure_ascii=False), d.get("reviewed", False), bool(d.get("edited")),
              created_at) for d in docs])


def save_edit(vol, d, flag_items, schema=None):
    """문서 수정 저장 — 고친 문서 d는 통째로, 철 안 중복이 바뀐 다른 문서는 검토 표시만 [(doc_id, flags)], 한 트랜잭션으로
    (https://github.com/reddol18/docflow/issues/87). 다른 문서의 칸 값·검토 여부는 건드리지 않는다 (그 문서를 동시에 고친 값을
    낡은 값으로 덮지 않게). 부른 쪽(main._edit_document)이 철 잠금을 쥔다"""
    schema = schema or fields.SCHEMA
    with pool.connection() as c, c.transaction():
        _upsert_doc(c, d, schema)
        for doc_id, flags in flag_items:
            c.execute("UPDATE documents SET flags = %s, updated_at = now() WHERE vol = %s AND doc_id = %s",
                      (json.dumps(flags, ensure_ascii=False), vol, doc_id))


def keyword_search(words, year_from=None, year_to=None, limit=20):
    """검색 칸(스키마 search.keyword — 김해는 제목·수신·문서번호)에 든 낱말 수로 점수를 매긴다
    (형태소 분석 없는 단순 부분 일치)."""
    if not words:
        return []
    hay = "coalesce(search_text,'')"
    score = " + ".join(f"(CASE WHEN {hay} ILIKE %s THEN 1 ELSE 0 END)" for _ in words)
    sql = f"SELECT vol, doc_id, ({score}) AS score FROM documents WHERE ({score}) > 0"  # noqa: S608 — 자리표시자만 끼움, 값은 매개변수
    args = [f"%{w}%" for w in words] * 2
    if year_from:
        sql += " AND year >= %s"
        args.append(int(year_from))
    if year_to:
        sql += " AND year <= %s"
        args.append(int(year_to))
    sql += " ORDER BY score DESC, doc_id, vol LIMIT %s"
    args.append(limit)
    with pool.connection() as c:
        return c.execute(sql, args).fetchall()


def docno_search(numbers, year_from=None, year_to=None, limit=20, schema=None):
    """문서번호 칸 값의 번호 부분이 numbers('NNNNN-N') 중 하나와 정확히 같은 문서 [{vol, doc_id, docno}] — 공백은 무시,
    앞뒤가 숫자로 이어지면 다른 번호('…-804'≠'…-8040'). SQL에서 정확히 거르므로 앞자리가 같은 문서가 많아도 limit에
    잘리지 않는다. 부서 약칭 비교는 app/retrieval.docno_matches가 한다 (https://github.com/reddol18/docflow/issues/61).
    스키마에 문서번호 칸(rule: docno)이 없으면 빈 목록"""
    from app import retrieval  # noqa: PLC0415
    col = retrieval.docno_field(schema or fields.SCHEMA)
    nums = [n.replace(" ", "") for n in numbers if re.fullmatch(r"\d{4,5}\s*-\s*\d{1,5}", n)]
    if not col or not nums:
        return []
    val = "replace(coalesce(fields->>%s, ''), ' ', '')"
    sql = f"SELECT vol, doc_id, fields->>%s AS docno FROM documents WHERE {val} ~ ANY(%s)"  # noqa: S608 — 값은 매개변수
    args = [col, col, [f"(^|[^0-9-]){n}([^0-9]|$)" for n in nums]]  # n은 숫자와 '-'뿐 (위 fullmatch)
    if year_from:
        sql += " AND year >= %s"
        args.append(int(year_from))
    if year_to:
        sql += " AND year <= %s"
        args.append(int(year_to))
    sql += " ORDER BY doc_id, vol LIMIT %s"
    args.append(limit)
    with pool.connection() as c:
        return c.execute(sql, args).fetchall()


def doc_key(r):
    """문서 키 (철, doc_id) — 같은 쪽 이름이 다른 철에도 있을 수 있다 (https://github.com/reddol18/docflow/issues/50)"""
    return r["vol"], r["doc_id"]


def get_documents(keys):
    """keys = [(vol, doc_id)] → {(vol, doc_id): 행}"""
    keys = list(keys)
    if not keys:
        return {}
    with pool.connection() as c:
        rows = c.execute("SELECT d.* FROM documents d JOIN unnest(%s::text[], %s::text[]) k(vol, doc_id) "
                         "ON d.vol = k.vol AND d.doc_id = k.doc_id",
                         ([v for v, _ in keys], [d for _, d in keys])).fetchall()
    return {doc_key(r): r for r in rows}


_q = None


def qdrant_args(env=os.environ):
    """Qdrant 연결 인자 (https://github.com/reddol18/docflow/issues/48).
    QDRANT_API_KEY_FILE  API 키 파일(k8s Secret 마운트). 주면 파일이 있고 비어 있지 않아야 한다 — 아니면 멈춤
    QDRANT_CA_FILE       https 주소의 서버 인증서를 확인할 CA 파일 (내부 데모 CA). 없으면 시스템 CA
    키를 http 주소로 보내지 않는다 (평문으로 키가 흐름) — 키가 있으면 https만."""
    url = env.get("QDRANT_URL", QDRANT_URL)
    args = {"url": url, "timeout": 30}
    key_file = env.get("QDRANT_API_KEY_FILE")
    if key_file:
        try:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise RuntimeError(f"QDRANT_API_KEY_FILE을 읽지 못함: {type(e).__name__}") from None
        if not key:
            raise RuntimeError("QDRANT_API_KEY_FILE이 비어 있음")
        if not url.startswith("https://"):
            raise RuntimeError("QDRANT_API_KEY_FILE을 주면 QDRANT_URL은 https여야 한다")
        args["api_key"] = key
    ca = env.get("QDRANT_CA_FILE")
    if ca:
        import ssl
        try:
            args["verify"] = ssl.create_default_context(cafile=ca)
        except OSError as e:
            raise RuntimeError(f"QDRANT_CA_FILE을 읽지 못함: {type(e).__name__}") from None
    return args


def qdrant():
    global _q
    if _q is None:
        from qdrant_client import QdrantClient
        _q = QdrantClient(**qdrant_args())
    return _q


def point_id(vol, doc_id):
    """Qdrant 점 id — (철, doc_id)에서 만든다 (https://github.com/reddol18/docflow/issues/50).
    철·doc_id에는 '/'가 들어가지 않으므로(main.VOL_RX·쪽 파일 이름 규칙) 이음 글자로 겹치지 않는다"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"docflow/doc/{vol}/{doc_id}"))


def legacy_point_id(doc_id):
    """#50 이전 점 id (doc_id만으로) — 옮기기와 시험에서만 쓴다"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "docflow/" + doc_id))


class VectorMigrationError(RuntimeError):
    """Qdrant 점을 안전하게 옮기지 못함 — 시작을 멈추고 무엇을 할지 알린다"""


def migrate_vectors(batch=256):
    """Qdrant 점 id를 doc_id → (vol, doc_id)로 다시 매긴다 (https://github.com/reddol18/docflow/issues/50).
    벡터를 다시 만들지 않는다 (임베딩 비용·LLM 호출 없음): payload의 vol·doc_id로 새 id를 셈해, id가 다른 점만
    벡터·payload를 그대로 새 id로 넣고(wait) 그 다음에 옛 id를 지운다. 중간에 멈춰도 다시 돌리면 이어서 끝난다
    (새 id 넣기는 같은 값 덮어쓰기, 옛 id 지우기는 없는 id면 그냥 지나감). 시작할 때마다 — 옮길 것이 없으면 id만 훑는다.
    payload에 vol·doc_id가 없는 점이 있으면 아무것도 옮기지 않고 VectorMigrationError (조용히 버리지 않는다). 옮긴 점 수"""
    from qdrant_client.models import PointIdsList, PointStruct
    q = qdrant()
    moves, bad, offset = [], [], None
    while True:
        pts, offset = q.scroll(COLLECTION, limit=batch, offset=offset, with_payload=["vol", "doc_id"],
                               with_vectors=False)
        for p in pts:
            pl = p.payload or {}
            if not pl.get("vol") or not pl.get("doc_id"):
                bad.append(str(p.id))
            elif str(p.id) != point_id(pl["vol"], pl["doc_id"]):
                moves.append(p.id)
        if offset is None:
            break
    if bad:
        raise VectorMigrationError(
            f"Qdrant '{COLLECTION}'에 vol·doc_id payload가 없는 점 {len(bad)}개 (예: {bad[:3]}) — 문서 키(vol, doc_id)로 "
            "옮길 수 없어 시작을 멈춘다. 그 점들을 지우거나(그 철을 다시 돌리면 다시 만든다) 컬렉션을 백업한 뒤 지우고 "
            "철을 다시 돌린다 (https://github.com/reddol18/docflow/issues/50)")
    if not moves:
        return 0
    before = q.count(COLLECTION, exact=True).count
    for i in range(0, len(moves), batch):
        old = q.retrieve(COLLECTION, ids=moves[i:i + batch], with_payload=True, with_vectors=True)
        q.upsert(COLLECTION, wait=True, points=[
            PointStruct(id=point_id(p.payload["vol"], p.payload["doc_id"]), vector=p.vector, payload=p.payload)
            for p in old])
        q.delete(COLLECTION, points_selector=PointIdsList(points=[p.id for p in old]), wait=True)
    after = q.count(COLLECTION, exact=True).count
    print(f"qdrant: 점 {len(moves)}개 id를 (vol, doc_id)로 옮김 (점 수 {before} → {after})", flush=True)
    return len(moves)


def upsert_vectors(docs, vectors, schema=None):
    """payload: doc_id·vol·year(연도 필터) + 보이는 칸 값 (숨김 칸은 넣지 않는다)"""
    from qdrant_client.models import PointStruct
    schema = schema or fields.SCHEMA
    pts = []
    for d, v in zip(docs, vectors):
        f = d["fields"]
        pts.append(PointStruct(id=point_id(d["vol"], d["doc_id"]), vector=v, payload={
            "doc_id": d["doc_id"], "vol": d["vol"], "year": fields.year_of(schema, f),
            "fields": {k: f.get(k, "") for k in fields.shown(schema)}}))
    qdrant().upsert(COLLECTION, points=pts)


def _vol_filter(vol):
    from qdrant_client.models import FieldCondition, Filter, MatchValue
    return Filter(must=[FieldCondition(key="vol", match=MatchValue(value=vol))])


def count_vectors(vol):
    return qdrant().count(COLLECTION, count_filter=_vol_filter(vol), exact=True).count


def delete_vectors(vol):
    """철의 벡터를 모두 지운다. 지운 개수(지우기 전 센 값)"""
    from qdrant_client.models import FilterSelector
    n = count_vectors(vol)
    if n:
        qdrant().delete(COLLECTION, points_selector=FilterSelector(filter=_vol_filter(vol)), wait=True)
    return n


def delete_doc_vectors(vol, doc_ids):
    """철 vol의 문서들의 벡터를 지운다 (LLM_PROVIDER=off로 다시 색인·수정한 문서 — 예전 값의 벡터를 남기지 않는다)"""
    from qdrant_client.models import PointIdsList
    if doc_ids:
        qdrant().delete(COLLECTION, points_selector=PointIdsList(points=[point_id(vol, d) for d in doc_ids]), wait=True)


def vector_search(vec, year_from=None, year_to=None, limit=20):
    from qdrant_client.models import FieldCondition, Filter, Range
    flt = None
    if year_from or year_to:
        flt = Filter(must=[FieldCondition(key="year", range=Range(gte=year_from, lte=year_to))])
    res = qdrant().query_points(COLLECTION, query=vec, query_filter=flt, limit=limit)
    return [{"vol": p.payload["vol"], "doc_id": p.payload["doc_id"], "score": p.score} for p in res.points]


def missing_vectors(keys):
    """(vol, doc_id) 중 Qdrant 점이 없는 것 — 시작 때 예전 키 충돌로 잃은 벡터를 세는 데 쓴다"""
    keys = list(keys)
    have = set()
    for i in range(0, len(keys), 256):
        have |= {str(p.id) for p in qdrant().retrieve(COLLECTION, ids=[point_id(v, d) for v, d in keys[i:i + 256]],
                                                      with_payload=False, with_vectors=False)}
    return [k for k in keys if point_id(*k) not in have]

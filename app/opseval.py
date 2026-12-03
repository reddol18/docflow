"""운영 평가 저장 (https://github.com/reddol18/docflow/issues/23 조건 4~6). 표는 app/store.py SCHEMA (answer_log·ops_signal·
judge_alert·eval_feedback) — 이 모듈은 그 표를 읽고 쓰는 SQL만 둔다. 심판 호출 자체는 app/judge.py.

신호 (조건 4): 검색·답변 화면이 보내는 네 종류를 ops_signal 한 표에.
  vote     답 하나(answer_log id)에 👍(1)/👎(-1)와 이유(선택, REASON_MAX자). 같은 사람이 다시 누르면 앞 표를 바꾼다.
           👎면 화면이 물은 질문(q)도 남긴다 — 사람이 확인한 뒤 사전 평가 후보로 (조건 6)
  click    근거 문서 클릭 (철·문서·순위, 답에서 눌렀으면 answer_id)
  zero     결과 0건 질의 (q) — /search가 빈 목록을 돌려줄 때 서버가 남긴다
  requery  바로 다시 검색 (앞 검색 뒤 REQUERY_SEC 안에 결과를 누르지 않고 다른 검색) — 글 없이 개수만
  reason·q는 사람이 쓴 글이다. 이름·연락처가 들어갈 수 있어 민감으로 본다: 서버 로그·감사 로그·추적에 싣지 않고(감사에는 글자 수만),
  원문으로 내보내지 않는다. 관리자 확인 화면(같은 고객 환경)에서만 보이고, 보존 기간(store.SIGNAL_KEEP) 뒤 지운다.
  사전 평가 내보내기에는 사람이 확인(필요하면 고쳐 쓴) 질의만 실린다 — 이유 글은 실리지 않는다.
주간 심판 경보 (조건 5, 2026-12-03 사용자 결정): 표본 심판 근거 충실도의 주(KST 월요일 시작) 평균이 기준선(JUDGE_BASELINE, 기본 0.8)
  아래거나 지난주보다 JUDGE_DROP(기본 0.10 = 10%p) 넘게 떨어지면 경보. 표본이 MIN_SAMPLES(20)건 미만인 주는 판정하지 않는다
  (지난주가 20건 미만이면 하락 비교도 하지 않는다). 경보는 주마다 한 번 judge_alert에 넣고, 처음 넣을 때 감사 로그 + 앱 로그 경고.
  리포트 화면이 judge_alert를 경고로 보인다. 바깥 알림(메일·메신저)은 없다 (폐쇄망).
"""
from __future__ import annotations

import datetime as dt
import json
import sys

from app import store

KINDS = ("vote", "click", "zero", "requery")
REASON_MAX = 200
MIN_SAMPLES = 20
WEEKS = 8  # 리포트에 보이는 주 수
REF_RX = r"[\w.-]{1,80}/[\w.-]{1,120}/\w{1,64}"  # 고친 칸 후보의 ref: 철/문서/칸


def _rows(sql, args=()):
    with store.pool.connection() as c:
        return c.execute(sql, args).fetchall()


# ---------- 답 기록 ----------

def add_answer(answer_id, user_id, sampled):
    """/ask 답 하나 (글 없음). 같은 id를 두 번 넣으면(임대를 잃고 다시 처리) 앞 행 그대로. 새로 넣었으면 True —
    다시 처리한 답은 심판에 또 넘기지 않는다"""
    with store.pool.connection() as c:
        return c.execute("INSERT INTO answer_log (id, user_id, sampled, judge_state) VALUES (%s,%s,%s,%s) "
                         "ON CONFLICT (id) DO NOTHING RETURNING id",
                         (answer_id, user_id, sampled, "pending" if sampled else None)).fetchone() is not None


def sampled_share(since):
    """기간 안 답 수와 표본으로 뽑힌 수 (n, sampled) — 심판은 워커가 돌리므로 API는 설정 대신 기록으로 켜짐·비율을 본다"""
    r = _rows("SELECT count(*) AS n, count(*) FILTER (WHERE sampled) AS s FROM answer_log WHERE ts >= %s", (since,))[0]
    return r["n"], r["s"]


def answer_owner(answer_id):
    """답이 있으면 (True, 사용자 id), 없으면 (False, None)"""
    r = _rows("SELECT user_id FROM answer_log WHERE id = %s", (answer_id,))
    return (True, r[0]["user_id"]) if r else (False, None)


def set_judge(answer_id, state, score=None, model=None, version=None):
    with store.pool.connection() as c:
        c.execute("UPDATE answer_log SET judge_state = %s, score = %s, judge_model = %s, judge_version = %s, judged_at = now() "
                  "WHERE id = %s", (state, score, model, version, answer_id))


# ---------- 신호 ----------

def add_signal(user_id, kind, answer_id=None, vote=None, reason=None, q=None, vol=None, doc_id=None, rank=None):
    """신호 한 행. vote는 같은 사람·같은 답에 하나 — 다시 누르면 그 행을 바꾼다(id 그대로, 동시 요청도 유일 색인
    ops_signal_vote가 막는다). 행 id"""
    if kind not in KINDS:
        raise ValueError(kind)
    with store.pool.connection() as c:
        if kind == "vote":
            return c.execute(
                "INSERT INTO ops_signal (user_id, kind, answer_id, vote, reason, q) VALUES (%s,'vote',%s,%s,%s,%s) "
                "ON CONFLICT (answer_id, user_id) WHERE kind = 'vote' "
                "DO UPDATE SET vote = EXCLUDED.vote, reason = EXCLUDED.reason, q = EXCLUDED.q, ts = now() RETURNING id",
                (user_id, answer_id, vote, reason, q)).fetchone()["id"]
        return c.execute("INSERT INTO ops_signal (user_id, kind, answer_id, vote, reason, q, vol, doc_id, rank) "
                         "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                         (user_id, kind, answer_id, vote, reason, q, vol, doc_id, rank)).fetchone()["id"]


def signal_counts(start, end):
    """리포트용 기간 신호 수 {vote_up, vote_down, click, zero, requery} — 글은 읽지 않는다"""
    rows = _rows("SELECT kind, coalesce(vote, 0) AS v, count(*) AS n FROM ops_signal WHERE ts >= %s AND ts < %s "
                 "GROUP BY kind, coalesce(vote, 0)", (start, end))
    out = {"vote_up": 0, "vote_down": 0, "click": 0, "zero": 0, "requery": 0}
    for r in rows:
        key = r["kind"] if r["kind"] != "vote" else ("vote_up" if r["v"] > 0 else "vote_down")
        out[key] = out.get(key, 0) + r["n"]
    return out


# ---------- 주간 심판 지표·경보 ----------

def week_of(ts):
    """KST 기준 그 주 월요일"""
    d = ts.astimezone(store.KST).date()
    return d - dt.timedelta(days=d.weekday())


def weekly(since):
    """주마다 표본 심판 점수 수·평균 [(월요일, n, 평균)] — 점수가 난 것만 (심판 실패·답 피함은 빠진다)"""
    rows = _rows("SELECT date_trunc('week', ts AT TIME ZONE 'Asia/Seoul')::date AS week, count(*) AS n, avg(score) AS mean "
                 "FROM answer_log WHERE judge_state = 'done' AND score IS NOT NULL AND ts >= %s GROUP BY 1 ORDER BY 1", (since,))
    return [(r["week"], r["n"], float(r["mean"])) for r in rows]


def evaluate(weeks, baseline, drop, min_n=MIN_SAMPLES):
    """주간 판정 (계산만, DB 없음). weeks = [(월요일, n, 평균)] → 주마다 {week, n, mean, status, reasons, prev_mean}.
    status: few(표본 min_n 미만 — 판정 안 함) / ok / alert. reasons: below_baseline, drop(지난주보다 drop 넘게 떨어짐 —
    지난주도 min_n 이상일 때만)"""
    by = {w: (n, m) for w, n, m in weeks}
    out = []
    for w, n, m in sorted(weeks):
        prev = by.get(w - dt.timedelta(days=7))
        prev_mean = prev[1] if prev and prev[0] >= min_n else None
        if n < min_n:
            out.append({"week": w, "n": n, "mean": round(m, 4), "status": "few", "reasons": [], "prev_mean": prev_mean})
            continue
        reasons = []
        if m < baseline - 1e-9:
            reasons.append("below_baseline")
        if prev_mean is not None and prev_mean - m > drop + 1e-9:
            reasons.append("drop")
        out.append({"week": w, "n": n, "mean": round(m, 4), "status": "alert" if reasons else "ok", "reasons": reasons,
                    "prev_mean": None if prev_mean is None else round(prev_mean, 4)})
    return out


def check_alerts(baseline, drop, today=None, weeks=WEEKS):
    """최근 weeks주를 판정해 새 경보를 judge_alert에 넣는다. 처음 넣은 주마다 감사 로그(judge_alert) + 앱 로그 경고 한 줄 —
    리포트를 열 때마다·점수가 날 때마다 불러도 같은 주는 한 번만. → 최근 주 판정 목록"""
    today = today or dt.datetime.now(store.KST).date()
    start = today - dt.timedelta(days=today.weekday() + 7 * (weeks - 1))
    since = dt.datetime.combine(start, dt.time(), store.KST)
    judged = evaluate(weekly(since - dt.timedelta(days=7)), baseline, drop)  # 첫 주의 하락 비교용으로 한 주 더 읽는다
    judged = [w for w in judged if w["week"] >= start]
    this_week = today - dt.timedelta(days=today.weekday())
    for w in judged:
        w["partial"] = w["week"] >= this_week  # 아직 안 끝난 주 — 화면 판정만, 경보 행·감사는 끝난 주만 (주중 일부 값으로 굳지 않게)
        if w["status"] != "alert" or w["partial"]:
            continue
        with store.pool.connection() as c:
            new = c.execute("INSERT INTO judge_alert (week, reason, mean, n, prev_mean) VALUES (%s,%s,%s,%s,%s) "
                            "ON CONFLICT (week) DO NOTHING RETURNING week",
                            (w["week"], ",".join(w["reasons"]), w["mean"], w["n"], w["prev_mean"])).fetchone()
        if new:
            print(f"[judge] 경고: {w['week']} 주 근거 충실도 평균 {w['mean']:.3f} (표본 {w['n']}건, 기준 {baseline}, "
                  f"지난주 {w['prev_mean']}) — {','.join(w['reasons'])}", file=sys.stderr, flush=True)
            from app import auth  # 늦게 (auth가 store를 부른다 — 순환 피함)
            auth.audit_event(None, "judge_alert", "alert", week=str(w["week"]), mean=w["mean"], n=w["n"],
                             reasons=w["reasons"], baseline=baseline)
    return judged


def alerts(since_week):
    return _rows("SELECT week, reason, mean, n, prev_mean, ts FROM judge_alert WHERE week >= %s ORDER BY week DESC",
                 (since_week,))


# ---------- 사전 평가 후보 (조건 6) ----------

def candidates(fields, limit=200):
    """사람이 확인할 후보: 고친 칸(검색 칸만, 마지막 값 — 그 값이 그 문서를 찾는 질의가 된다) + 👎 질의.
    확인·거절한 것은 state·확정 질의와 함께. 이유 글은 관리자 확인 화면에만 (내보내기에는 없음)"""
    dec = {(r["src"], r["ref"]): r for r in _rows("SELECT src, ref, state, q, relevant, ts FROM eval_feedback")}
    edits = _rows("SELECT * FROM (SELECT DISTINCT ON (vol, doc_id, field) vol, doc_id, field, new, ts FROM edits "
                  "WHERE field = ANY(%s) ORDER BY vol, doc_id, field, id DESC) t "
                  "WHERE coalesce(new, '') <> '' ORDER BY ts DESC LIMIT %s", (list(fields), limit))
    downs = _rows("SELECT id, ts, q, reason, answer_id FROM ops_signal WHERE kind = 'vote' AND vote < 0 AND coalesce(q, '') <> '' "
                  "ORDER BY id DESC LIMIT %s", (limit,))
    out = []
    for e in edits:
        ref = f"{e['vol']}/{e['doc_id']}/{e['field']}"
        d = dec.get(("edit", ref))
        out.append({"src": "edit", "ref": ref, "ts": e["ts"], "q": e["new"], "relevant": [e["doc_id"]], "field": e["field"],
                    "vol": e["vol"], "reason": None, "state": d["state"] if d else "pending",
                    "confirmed_q": d["q"] if d else None, "confirmed_relevant": d["relevant"] if d else None})
    for s in downs:
        d = dec.get(("down", str(s["id"])))
        out.append({"src": "down", "ref": str(s["id"]), "ts": s["ts"], "q": s["q"], "relevant": [], "field": None, "vol": None,
                    "reason": s["reason"], "state": d["state"] if d else "pending",
                    "confirmed_q": d["q"] if d else None, "confirmed_relevant": d["relevant"] if d else None})
    return out


def candidate(src, ref, fields, docno_field=None):
    """후보 하나의 원래 값 (확인할 때 서버가 다시 찾는다 — 화면이 보낸 값을 믿지 않게). 없으면 None.
    질의 유형(#20 type): 문서번호 칸을 고친 값은 '정확 조회', 다른 검색 칸·👎 질문은 '주제' (정답 문서가 없으면 확인 때 '답 없음')"""
    if src == "edit":
        vol, doc_id, field = ref.split("/")
        if field not in fields:
            return None
        r = _rows("SELECT new FROM edits WHERE vol = %s AND doc_id = %s AND field = %s ORDER BY id DESC LIMIT 1",
                  (vol, doc_id, field))
        if not r or not (r[0]["new"] or "").strip():
            return None
        return {"q": r[0]["new"], "relevant": [doc_id], "vol": vol, "type": "정확 조회" if field == docno_field else "주제"}
    r = _rows("SELECT q FROM ops_signal WHERE id = %s AND kind = 'vote' AND vote < 0", (int(ref),))
    if not r or not (r[0]["q"] or "").strip():
        return None
    return {"q": r[0]["q"], "relevant": [], "vol": None, "type": "주제"}


def known_doc_ids(ids):
    """색인에 있는 doc_id만 (사전 평가 정답은 doc_id — eval/data/search_queries.jsonl)"""
    if not ids:
        return set()
    return {r["doc_id"] for r in _rows("SELECT DISTINCT doc_id FROM documents WHERE doc_id = ANY(%s)", (list(ids),))}


def decide(src, ref, state, user_id, q=None, relevant=None, type_=None, vol=None):
    """확인(confirmed)·거절(rejected). 같은 후보를 다시 정하면 바꾼다"""
    with store.pool.connection() as c:
        c.execute("INSERT INTO eval_feedback (src, ref, vol, state, type, q, relevant, user_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                  "ON CONFLICT (src, ref) DO UPDATE SET state = EXCLUDED.state, type = EXCLUDED.type, q = EXCLUDED.q, "
                  "relevant = EXCLUDED.relevant, user_id = EXCLUDED.user_id, vol = EXCLUDED.vol, ts = now()",
                  (src, ref, vol, state, type_, q if state == "confirmed" else None,
                   relevant if state == "confirmed" else None, user_id))


EXPORT_KEYS = ("id", "type", "q", "relevant", "answer", "must_cite", "checked")


def export_lines():
    """사람이 확인한 후보만 → 사전 평가 질의 세트 줄 (https://github.com/reddol18/docflow/issues/20 eval/data/search_queries.jsonl 형식:
    id(ops<번호>)·type·q·relevant(정답 doc_id, 비면 '답 없음')·answer(참고 답 — 운영 후보는 없어 빈칸)·must_cite(빈 목록)·checked).
    이유 글·문서 본문·다른 칸 값은 싣지 않는다"""
    rows = _rows("SELECT id, type, q, relevant FROM eval_feedback WHERE state = 'confirmed' ORDER BY id")
    out = []
    for r in rows:
        rel = list(r["relevant"] or [])
        out.append(json.dumps({"id": f"ops{r['id']}", "type": r["type"] if rel else "답 없음", "q": r["q"], "relevant": rel,
                               "answer": "", "must_cite": [], "checked": True}, ensure_ascii=False))
    return out

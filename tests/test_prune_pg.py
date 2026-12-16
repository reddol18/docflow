"""보존 기간 주기 정리 (https://github.com/reddol18/docflow/issues/204) — 실제 Postgres(PGlite)로 본다. TEST_PG_URL이 없으면 건너뛴다.
표를 지우므로 운영 DB에 대지 말 것. 이름·이유 글은 지어낸 것.
  마지막 정리(maint_run, DB 시계) 뒤 23시간이면 그대로, 25시간이면 기한 지난 감사·신호·답 기록을 지우고 시각을 새로 남긴다
  다른 연결(다른 파드)이 advisory lock을 쥐고 있으면 기다리지 않고 건너뛴다
  워커 한 주기(prune_tick) 로그에 지운 행 수만 있고 👎 이유·질의 글은 없다
"""
import os

import pytest

from app import store, worker

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_PG_URL"), reason="TEST_PG_URL 없음")
SECRET = "가상실명홍길순"


@pytest.fixture
def db(pg_store):
    with pg_store.pool.connection() as c:
        for t in ("audit", "ops_signal", "answer_log", "maint_run"):
            c.execute(f"DELETE FROM {t}")  # noqa: S608 — 고정된 표 이름
        c.execute("INSERT INTO audit (ts, action, result) VALUES (now() - interval '366 days', 'old', 'ok'), "
                  "(now() - interval '10 days', 'kept', 'ok')")
        c.execute("INSERT INTO ops_signal (ts, kind, vote, reason, q) VALUES "
                  "(now() - %s::interval - interval '1 day', 'vote', -1, %s, %s), (now(), 'vote', 1, NULL, 'kept')",
                  (store.SIGNAL_KEEP, f"{SECRET} 👎 이유", f"{SECRET} 질의"))
        c.execute("INSERT INTO answer_log (id, ts) VALUES ('old', now() - %s::interval - interval '1 day'), ('kept', now())",
                  (store.SIGNAL_KEEP,))
    return pg_store


def last_done(hours):
    with store.pool.connection() as c:
        c.execute("INSERT INTO maint_run (name, done_at) VALUES ('prune', clock_timestamp() - %s * interval '1 hour') "
                  "ON CONFLICT (name) DO UPDATE SET done_at = excluded.done_at", (hours,))


def counts():
    with store.pool.connection() as c:
        return tuple(c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"]  # noqa: S608 — 고정된 표 이름
                     for t in ("audit", "ops_signal", "answer_log"))


def test_before_24h_keeps_rows(db):
    last_done(23)
    assert store.prune_due() is None
    assert counts() == (2, 2, 2)


def test_after_24h_prunes_and_marks(db):
    last_done(25)
    assert store.prune_due() == {"audit": 1, "signals": 2}
    assert counts() == (1, 1, 1)
    assert store.prune_age().total_seconds() < 60  # 시각을 새로 남겼다 → 바로 다시 불러도 건너뛴다
    assert store.prune_due() is None


def test_no_record_prunes(db):
    assert store.prune_age() is None
    assert store.prune_due() == {"audit": 1, "signals": 2}


def test_init_marks_startup_prune(db):
    store.init_db()  # 시작 때 정리도 시각을 남긴다 — 배포 직후 워커가 같은 정리를 또 하지 않게
    assert counts() == (1, 1, 1)
    assert store.prune_age().total_seconds() < 60


def test_lock_held_by_other_connection_skips(db):
    """다른 파드가 같은 이름 잠금을 쥔 것처럼, 따로 연 연결로 advisory lock을 쥔 채 부른다.
    PGlite는 모든 연결이 한 세션을 나눠 써 advisory lock이 연결 사이에 갈리지 않는다 → 거기서는 건너뛴다
    (같은 판단은 tests/test_prune_periodic.py test_skips_when_pg_lock_held_elsewhere가 가짜 연결로 본다)"""
    last_done(25)
    key = store._lock_key(store.PRUNE_LOCK)
    with store.pool.connection() as other, store.lock_pool.connection() as mine:
        pid = "SELECT pg_backend_pid() AS p"
        if other.execute(pid).fetchone()["p"] == mine.execute(pid).fetchone()["p"]:
            pytest.skip("연결들이 한 세션을 나눠 쓰는 시험 서버(PGlite) — 연결 사이 advisory lock을 볼 수 없음")
    with store.pool.connection() as other:
        assert other.execute("SELECT pg_try_advisory_lock(%s) AS ok", (key,)).fetchone()["ok"]
        try:
            assert store.prune_due() is None
            assert counts() == (2, 2, 2)
        finally:
            other.execute("SELECT pg_advisory_unlock(%s)", (key,))
    assert store.prune_due() == {"audit": 1, "signals": 2}  # 풀린 뒤 다음 주기에는 돈다


def test_worker_tick_logs_counts_only(db, capsys):
    last_done(25)
    w = worker.Worker(q=object(), name="t")
    assert w.prune_tick() == {"audit": 1, "signals": 2}
    out = capsys.readouterr()
    assert "보존 정리: 감사 1행, 신호·답 기록 2행 지움" in out.out
    assert SECRET not in out.out + out.err

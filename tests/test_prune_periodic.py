"""보존 기간 주기 정리 (https://github.com/reddol18/docflow/issues/204) — DB 없이 store.prune_due·Worker.pruner의 판단만 본다.
실제 Postgres(maint_run 시각·다른 연결이 쥔 advisory lock)로 보는 시험은 tests/test_prune_pg.py
  24시간 전에는 건너뛰고, 지나면(또는 기록이 없으면) 감사·신호 정리를 돌리고 시각을 남긴다
  잠금을 못 잡으면(다른 워커·다른 파드) 기다리지 않고 건너뛴다
  정리가 실패해도 워커 루프는 계속 돌고 다음 주기에 다시 한다. 로그에는 지운 행 수만
"""
import contextlib
import datetime as dt
import threading
import time

import pytest

from app import store, worker

H = dt.timedelta(hours=1)


class _Conn:
    """advisory lock 결과만 흉내 낸다 (ok=False면 다른 연결이 쥔 것)"""

    def __init__(self, ok):
        self.ok, self.sql = ok, []

    def execute(self, sql, args=None):
        self.sql.append(sql)
        return type("R", (), {"fetchone": lambda _: {"ok": self.ok}})()

    def close(self):
        pass


class _Pool:
    def __init__(self, conn):
        self.conn = conn

    def getconn(self, timeout=None):
        return self.conn

    def putconn(self, c):
        pass


@pytest.fixture
def calls(monkeypatch):
    """정리 함수들을 가짜로: 부른 순서를 남긴다"""
    log = []
    monkeypatch.setattr(store, "named_lock", lambda name, wait=None: contextlib.nullcontext())
    monkeypatch.setattr(store, "prune_audit", lambda: log.append("audit") or 2)
    monkeypatch.setattr(store, "prune_signals", lambda: log.append("signals") or 3)
    monkeypatch.setattr(store, "mark_pruned", lambda: log.append("mark"))
    return log


@pytest.mark.parametrize("age", [dt.timedelta(0), 23 * H, 24 * H - dt.timedelta(seconds=1)])
def test_not_due_before_24h(calls, monkeypatch, age):
    monkeypatch.setattr(store, "prune_age", lambda: age)
    assert store.prune_due() is None
    assert calls == []


@pytest.mark.parametrize("age", [None, 24 * H, 25 * H, 400 * 24 * H])
def test_due_after_24h_or_never(calls, monkeypatch, age):
    monkeypatch.setattr(store, "prune_age", lambda: age)
    assert store.prune_due() == {"audit": 2, "signals": 3}
    assert calls == ["audit", "signals", "mark"]  # 시각은 정리가 다 끝난 뒤에만 남긴다


def test_failed_prune_leaves_no_mark(calls, monkeypatch):
    """정리가 실패하면 시각을 남기지 않는다 → 다음 주기에 다시 돈다"""
    monkeypatch.setattr(store, "prune_age", lambda: 25 * H)

    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(store, "prune_signals", boom)
    with pytest.raises(RuntimeError):
        store.prune_due()
    assert calls == ["audit"]


def test_skips_when_pg_lock_held_elsewhere(monkeypatch):
    """다른 파드가 advisory lock을 쥐고 있으면(pg_try_advisory_lock = false) 한 번만 보고 바로 건너뛴다"""
    conn = _Conn(ok=False)
    monkeypatch.setattr(store, "lock_pool", _Pool(conn))
    monkeypatch.setattr(store, "LOCK_WAIT", 30)  # 기본 기다림이 길어도 주기 정리는 기다리지 않는다
    monkeypatch.setattr(store, "prune_age", lambda: pytest.fail("잠금 없이 시각을 읽으면 안 된다"))
    t0 = time.monotonic()
    assert store.prune_due() is None
    assert time.monotonic() - t0 < 1
    assert sum("pg_try_advisory_lock" in s for s in conn.sql) == 1


def test_skips_when_other_thread_in_process_holds_lock(monkeypatch):
    """같은 프로세스의 다른 스레드가 쥐고 있어도 기다리지 않고 건너뛴다"""
    monkeypatch.setattr(store, "lock_pool", _Pool(_Conn(ok=True)))
    monkeypatch.setattr(store, "LOCK_WAIT", 30)
    monkeypatch.setattr(store, "prune_age", lambda: pytest.fail("잠금 없이 시각을 읽으면 안 된다"))
    held, done = threading.Event(), threading.Event()

    def hold():
        with store.named_lock(store.PRUNE_LOCK):
            held.set()
            done.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        t0 = time.monotonic()
        assert store.prune_due() is None
        assert time.monotonic() - t0 < 1
    finally:
        done.set()
        t.join()


def test_pruner_survives_failures_and_logs_counts_only(monkeypatch, capsys):
    """정리가 실패해도 루프가 계속 돌고(다음 주기에 다시), 성공하면 지운 행 수만 로그에 남긴다"""
    seen = []

    def prune_due():
        seen.append(1)
        if len(seen) == 1:
            raise RuntimeError("일시 오류")
        if len(seen) == 2:
            return None  # 아직 때가 아님 / 다른 워커가 하는 중
        return {"audit": 4, "signals": 5}
    monkeypatch.setattr(store, "prune_due", prune_due)
    w = worker.Worker(q=object(), name="t")
    stopping = threading.Event()
    t = threading.Thread(target=w.pruner, args=(stopping, 0.01), daemon=True)
    t.start()
    deadline = time.monotonic() + 5
    while len(seen) < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    stopping.set()
    t.join(2)
    assert not t.is_alive() and len(seen) >= 4
    out = capsys.readouterr()
    assert "[worker] 보존 정리: 감사 4행, 신호·답 기록 5행 지움" in out.out
    assert "[error] [worker] 보존 정리" in out.err  # 실패는 로그로 (루프를 죽이지 않음)


def test_worker_thread_uses_daily_period():
    assert store.PRUNE_EVERY == dt.timedelta(hours=24)
    assert 0 < worker.PRUNE_CHECK_SECONDS <= 3600

"""Lock-contention retry on the cron executions ledger (state.db "database is locked").

Live incident: ``scheduler.py:3937 → adopt_claimed_execution → executions.py:442 →
sqlite3.OperationalError: database is locked`` at 05:02. The ledger opened its store with
``busy_timeout_ms=5000`` and had no replay, so a maintenance hold (21–72 s per profile) simply
outlived it. Raising the timeout is the wrong knob — the hold outlasts any sane value — so the
whole write call is replayed instead.

These tests keep the real code path: a second process/thread holds the actual WAL write lock on a
temporary copy of the ledger and the assertions read the resulting row, so the retry is proven by
effect, not by inspecting internals.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

import pytest

from hermes_cli import sqlite_util


def _point_ledger(monkeypatch, tmp_path):
    from cron import executions

    monkeypatch.setattr(executions, "EXECUTIONS_FILE", tmp_path / "cron" / "executions.db")
    return executions


class _WriterLock:
    """Hold the real WAL write lock on ``db_path`` from another connection."""

    def __init__(self, db_path):
        self.db_path = db_path
        self.conn = None
        self.released = threading.Event()

    def __enter__(self):
        self.conn = sqlite3.connect(str(self.db_path), timeout=60.0, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout=60000")
        self.conn.execute("BEGIN IMMEDIATE")
        # A real write, so the WAL write lock is genuinely held (an empty txn may not be).
        self.conn.execute(
            "UPDATE executions SET status=status WHERE rowid IN (SELECT rowid FROM executions)")
        return self

    def __exit__(self, *exc_info):
        if self.conn is not None:
            try:
                self.conn.execute("COMMIT")
            finally:
                self.conn.close()
        self.released.set()
        return False


def _hold_in_thread(db_path, hold_s):
    """Hold the write lock for ``hold_s`` in a background thread; return a join handle."""
    holder: dict[str, object] = {}

    def _run():
        with _WriterLock(db_path):
            time.sleep(hold_s)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    holder["thread"] = thread
    return thread


@pytest.fixture()
def ledger_with_claim(monkeypatch, tmp_path):
    """A ledger holding one claimed + handoff-pending attempt, ready for adoption."""
    executions = _point_ledger(monkeypatch, tmp_path)
    record = executions.create_execution("retry-job", source="builtin")
    assert executions.mark_execution_handoff_pending(record["id"]) is not None
    return executions, record["id"]


def _wait_lock_held(db_path, timeout_s=5.0):
    """Block until ``BEGIN IMMEDIATE`` on the store would actually fail, so the retry is exercised."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        probe = sqlite3.connect(str(db_path), timeout=0, isolation_level=None)
        try:
            try:
                probe.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                return True
            else:
                probe.execute("ROLLBACK")
        finally:
            probe.close()
        time.sleep(0.02)
    return False


def test_adopt_claimed_execution_survives_a_hold_that_outlives_busy_timeout(
    ledger_with_claim, monkeypatch, tmp_path, caplog,
):
    """The defect: a 5 s busy timeout plus no replay. Shortening busy_timeout below the hold makes
    the bare path fail deterministically, and the retry must still land the row."""
    executions, execution_id = ledger_with_claim
    db_path = executions.EXECUTIONS_FILE

    # Force the un-retried path to lose: the in-statement wait is far shorter than the hold.
    real_connect = sqlite_util.open_db
    monkeypatch.setattr(
        executions, "_connect",
        lambda: real_connect(executions.EXECUTIONS_FILE, db_label="cron/executions.db",
                             busy_timeout_ms=50, synchronous_full=True))
    # Tighten the policy so the test is fast but still exercises several attempts.
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_ATTEMPTS", 8)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_BASE_DELAY_S", 0.05)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_MAX_DELAY_S", 0.2)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_BUDGET_S", 20.0)

    hold_s = 3.0
    holder = _hold_in_thread(db_path, hold_s)
    try:
        assert _wait_lock_held(db_path), "probe never saw the write lock held"

        # Baseline: the bare statement really does refuse at the busy timeout.
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError) as bare:
            conn = sqlite3.connect(str(db_path), timeout=0.05, isolation_level=None)
            try:
                conn.execute("PRAGMA busy_timeout=50")
                conn.execute("BEGIN IMMEDIATE")
            finally:
                conn.close()
        bare_elapsed = time.monotonic() - started
        assert "database is locked" in str(bare.value)
        assert bare_elapsed < hold_s, "the bare path must fail while the lock is still held"

        with caplog.at_level(logging.WARNING, logger="cron.executions"):
            record = executions.adopt_claimed_execution(execution_id)
    finally:
        holder.join(timeout=hold_s + 10)

    assert record is not None, "adoption must succeed once the holder releases"
    assert record["status"] == "running"
    # The retry is proven by effect: the row is durably running.
    assert executions.get_execution(execution_id)["status"] == "running"
    retry_logs = [r for r in caplog.records if "cron/executions.db" in r.getMessage()]
    assert retry_logs, "the successful replay must be reported at WARNING"
    assert any("attempts" in r.getMessage() for r in retry_logs)


def test_retry_gives_up_after_budget_and_reports_attempts(
    ledger_with_claim, monkeypatch,
):
    """A hold longer than the retry budget must still raise, naming the original error and the
    number of attempts — never hang and never swallow."""
    executions, execution_id = ledger_with_claim
    db_path = executions.EXECUTIONS_FILE

    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_ATTEMPTS", 3)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_MAX_DELAY_S", 0.05)
    monkeypatch.setattr(sqlite_util, "LOCK_RETRY_BUDGET_S", 0.2)

    with _WriterLock(db_path):
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError) as excinfo:
            executions.adopt_claimed_execution(execution_id)
        elapsed = time.monotonic() - started

    message = str(excinfo.value)
    assert "database is locked" in message, "the original SQLite error must survive"
    assert "attempts" in message, "the refusal must name how many attempts were made"
    assert elapsed < 5.0, "the budget must bound the wait, not the holder's duration"
    # Nothing was durably started: the row is still claimed.
    assert executions.get_execution(execution_id)["status"] == "claimed"


def test_non_lock_operational_error_is_not_retried(ledger_with_claim, monkeypatch):
    """A real refusal (``disk I/O error``) must propagate on the first attempt: replaying it would
    turn a hard failure into a 20 s stall and hide the cause."""
    executions, execution_id = ledger_with_claim
    calls: list[int] = []

    class _Boom:
        def __enter__(self):
            calls.append(1)
            raise sqlite3.OperationalError("disk I/O error")

        def __exit__(self, *exc_info):
            return False

    monkeypatch.setattr(executions, "_transaction", lambda: _Boom())

    with pytest.raises(sqlite3.OperationalError) as excinfo:
        executions.adopt_claimed_execution(execution_id)

    assert str(excinfo.value) == "disk I/O error", "the error must not be wrapped or reworded"
    assert len(calls) == 1, "a non-lock OperationalError must be attempted exactly once"


def test_lock_attribution_is_exact():
    """Only SQLite's two lock messages count as contention."""
    assert sqlite_util.is_lock_contention(sqlite3.OperationalError("database is locked"))
    assert sqlite_util.is_lock_contention(sqlite3.OperationalError("database table is locked"))
    assert sqlite_util.is_lock_contention(
        sqlite3.OperationalError("database is locked: unable to open database file"))
    assert not sqlite_util.is_lock_contention(sqlite3.OperationalError("disk I/O error"))
    assert not sqlite_util.is_lock_contention(sqlite3.OperationalError("database is malformed"))
    assert not sqlite_util.is_lock_contention(sqlite3.OperationalError("database disk image is malformed"))
    assert not sqlite_util.is_lock_contention(sqlite3.DatabaseError("database is locked"))


def test_retry_delays_double_and_stay_within_budget():
    """The sleep schedule is exponential with jitter and never overshoots the budget."""
    sleeps: list[float] = []
    now = {"t": 0.0}

    def clock():
        return now["t"]

    def sleep(seconds):
        sleeps.append(seconds)
        now["t"] += seconds

    state = {"n": 0}

    def write():
        state["n"] += 1
        if state["n"] < 5:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    result = sqlite_util.retry_on_lock(
        write, db_label="probe", logger=logging.getLogger("probe"),
        sleep=sleep, clock=clock, rand=lambda: 1.0,
    )

    assert result == "ok"
    assert len(sleeps) == 4
    # 100 ms base doubling to a 1.6 s cap, each +up to 25 % jitter (rand pinned to 1.0).
    assert sleeps[0] == pytest.approx(0.125)
    assert sleeps[1] == pytest.approx(0.25)
    assert sleeps[2] == pytest.approx(0.5)
    assert sleeps[3] == pytest.approx(1.0)
    assert all(s > 0 for s in sleeps)
    assert sum(sleeps) < sqlite_util.LOCK_RETRY_BUDGET_S


def test_retry_stops_at_budget_boundary():
    """When the elapsed time reaches the budget, the loop stops even with attempts to spare."""
    now = {"t": 0.0}

    def clock():
        return now["t"]

    def sleep(seconds):
        now["t"] += seconds

    def write():
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError) as excinfo:
        sqlite_util.retry_on_lock(
            write, db_label="probe", logger=logging.getLogger("probe"),
            sleep=sleep, clock=clock, rand=lambda: 1.0,
        )

    assert "attempts" in str(excinfo.value)
    assert "database is locked" in str(excinfo.value)

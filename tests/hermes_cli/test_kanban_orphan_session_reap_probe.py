"""Acceptance probe (criterion 1): crash path reaps a worker's orphaned setsid session on an isolated board.

Runs against HERMES_KANBAN_HOME=/var/tmp/orphan-probe. Spawns a session-leader worker with a
'sleep 600' child in its session, records the worker pid+fingerprint on a claimed running task,
SIGKILLs the worker, then drives the real dispatcher crash path (detect_crashed_workers) which
calls _reap_orphan_session. Asserts the orphan is gone within ~15 s and a reap log line is emitted.
Then asserts a live worker (fresh heartbeat) is left untouched by release_stale_claims.

This intentionally bypasses the live-system signal guard — it genuinely delivers signals to child
processes it spawned, on an isolated temp board, outside the real gateway.
"""
import os
import signal
import time

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from gateway.status import get_process_start_time


@pytest.fixture
def board(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        yield conn
    finally:
        conn.close()


def _spawn_worker_with_orphan():
    """Session-leader worker that spawns a 'sleep 600' child in ITS session and stays alive."""
    worker = os.fork()
    if worker == 0:
        os.setsid()
        c = os.fork()
        if c == 0:
            os.execvp("sleep", ["sleep", "600"])
            os._exit(125)
        os.execvp("sleep", ["sleep", "600"])
    import glob
    child = None
    deadline = time.time() + 5
    while time.time() < deadline:
        for p in glob.glob("/proc/[0-9]*"):
            try:
                t = open(p + "/stat", "rb").read().rsplit(b")", 1)[1].split()
                if int(t[3]) == worker and int(p.split("/")[2]) != worker:
                    child = int(p.split("/")[2])
                    break
            except OSError:
                continue
        if child is not None:
            break
        time.sleep(0.05)
    if child is None:
        raise RuntimeError("orphan not found")
    return worker, child


def _claimed_running(conn, *, pid, started_at):
    tid = kb.create_task(conn, title="probe-orphan", assignee="worker")
    kb.claim_task(conn, tid)
    kbd._set_worker_pid(conn, tid, pid)
    old = int(time.time()) - 3600
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET worker_started_at = ?, started_at = ?, claim_expires = ? WHERE id = ?",
                     (started_at, old, old, tid))
        conn.execute("UPDATE task_runs SET started_at = ? WHERE id = (SELECT current_run_id FROM tasks WHERE id = ?)",
                     (old, tid))
    return tid


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_crash_path_reaps_orphan_session(board, caplog):
    worker, child = _spawn_worker_with_orphan()
    try:
        tid = _claimed_running(conn=board, pid=worker,
                               started_at=kbd._process_fingerprint(worker) or get_process_start_time(worker))
        assert kbd._worker_alive(worker, kbd._process_fingerprint(worker)) is True
        # Worker dies -> the crash path must run the reap and remove its session child.
        os.kill(worker, signal.SIGKILL)
        deadline = time.time() + 5
        while kbd._pid_alive(worker) and time.time() < deadline:
            time.sleep(0.02)
        assert not kbd._pid_alive(worker)
        assert kbd._pid_alive(child), "orphan must still be alive before the crash sweep"

        with caplog.at_level("INFO"):
            crashed = kbd.detect_crashed_workers(board)
        assert tid in crashed
        # Within ~15 s the orphan is gone.
        gone_by = time.time() + 15
        while kbd._pid_alive(child) and time.time() < gone_by:
            time.sleep(0.2)
        assert not kbd._pid_alive(child), "orphan child must be reaped after the crash release"
        assert any("orphan child process(es) of run" in (r.getMessage() or "") for r in caplog.records)
    finally:
        for pid in (worker, child):
            if kbd._pid_alive(pid):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_live_worker_with_fresh_claim_is_untouched_by_release_stale_claims(board):
    worker, child = _spawn_worker_with_orphan()
    try:
        # A freshly heartbeated claim is NOT stale -> release_stale_claims reclaims nothing and the
        # reap integration must not touch the live worker or its child.
        start = get_process_start_time(worker)
        tid = kb.create_task(board, title="live", assignee="worker")
        kb.claim_task(board, tid)
        kbd._set_worker_pid(board, tid, worker)
        with kb.write_txn(board):
            board.execute("UPDATE tasks SET worker_started_at = ?, claim_expires = ? WHERE id = ?",
                          (start, int(time.time()) + 3600, tid))
        assert kb.release_stale_claims(board) == 0
        assert kbd._pid_alive(worker), "live worker must be untouched"
        assert kbd._pid_alive(child), "live worker's child must be untouched"
    finally:
        for pid in (worker, child):
            if kbd._pid_alive(pid):
                os.kill(pid, signal.SIGKILL)

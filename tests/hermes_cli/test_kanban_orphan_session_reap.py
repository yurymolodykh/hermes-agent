"""Orphaned worker sessions are reaped with their card, never a live worker's.

A worker spawns with ``start_new_session=True`` (``setsid``), so ``sid == worker_pid``. When the run
reaches a terminal outcome (``crashed``/``gave_up``/``reclaimed``/forced release) the lead process
is gone but its children inherit the orphaned session and keep running under the session manager.
``_reap_orphan_session`` kills exactly that session — SIGTERM then SIGKILL — without ever touching
a live worker (matching start time) or a PID-reused stranger, and quietly no-ops without ``/proc``.
"""

import os
import signal
import sys
import time

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture(autouse=True)
def _no_grace_sleep(monkeypatch):
    """Collapse the SIGTERM->SIGKILL pause for tests (the grace sleep lives in source, not here)."""
    monkeypatch.setattr(kbd, "_ORPHAN_SESSION_TERM_GRACE_SECONDS", 0)


def _spawn_session_with_orphan(keep_alive: bool = False):
    """Create a session leader (the 'worker', pid returned) and a live 'sleep 600' orphan child in its
    session (``sid == worker_pid``). Returns ``(worker_pid, worker_start_ticks, child_pid)``.
    Unless ``keep_alive``, the worker exits right after forking so we can model a crash/card release.
    """
    worker = os.fork()
    if worker == 0:  # session leader
        os.setsid()
        child = os.fork()
        if child == 0:  # the orphan: inherits sid == worker pid, execs sleep
            os.execvp("sleep", ["sleep", "600"])
            os._exit(125)
        if keep_alive:  # stay as the live session leader
            os.execvp("sleep", ["sleep", "600"])
        os._exit(0)
    # parent: read the worker's start ticks (field 22) and the orphan's pid
    stat = f"/proc/{worker}/stat"
    for _ in range(100):
        try:
            stat_b = open(stat, "rb").read().rsplit(b")", 1)[1].split()
            if len(stat_b) > 19:
                break
        except FileNotFoundError:
            pass
        time.sleep(0.02)
    try:
        tokens = open(stat, "rb").read().rsplit(b")", 1)[1].split()
        w_start = int(tokens[19])
    except FileNotFoundError:
        # worker already exited and was reaped; degrade
        raise RuntimeError("worker leader failed to spawn")
    # find the orphan: a live child in worker's session, polling until it stabilizes
    import glob
    child = None
    deadline = time.time() + 5
    while time.time() < deadline:
        for p in glob.glob("/proc/[0-9]*"):
            try:
                t = open(p + "/stat", "rb").read().rsplit(b")", 1)[1].split()
                if len(t) > 19 and t[3].decode(errors="ignore") == str(worker) and int(p.split("/")[2]) != worker:
                    child = int(p.split("/")[2])
                    break
            except OSError:
                continue
        if child is not None:
            break
        time.sleep(0.05)
    if child is None:
        raise RuntimeError("orphan child not found")
    return worker, w_start, child


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_reaps_orphan_session_of_dead_worker(caplog):
    """A dead worker's setsid session (its orphaned child) is SIGTERM'd/SIGKILL'd and logged."""
    worker, w_start, child = _spawn_session_with_orphan(keep_alive=True)
    try:
        # leader is gone -> reap the session
        os.kill(worker, signal.SIGKILL)
        # The leader is dead (zombie -> _pid_alive False); the orphan is reparented and still alive.
        deadline = time.time() + 5
        while kbd._pid_alive(worker) and time.time() < deadline:
            time.sleep(0.02)
        assert not kbd._pid_alive(worker), "leader must be gone for the orphan scenario"
        assert kbd._pid_alive(child), "orphan must still be alive before the reap calls"

        with caplog.at_level("INFO"):
            reaped = kbd._reap_orphan_session(worker, w_start, run_id=42, task_id="t_orphan")
        assert child in [pid for pid, _ in reaped]
        assert not kbd._pid_alive(child), "orphan must be reaped"
        assert any("reaped" in (r.getMessage() or "") and "orphan child process(es) of run" in (r.getMessage() or "")
                  for r in caplog.records)
    finally:
        for pid in (worker, child):
            if os.path.exists(f"/proc/{pid}"):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_live_worker_session_is_never_touched():
    """A live worker (matching start time) and its children are untouched: no reap, both still alive."""
    worker, w_start, child = _spawn_session_with_orphan(keep_alive=True)
    try:
        # The worker is still alive with its own starttime: the reaper must return [] and kill nothing.
        reaped = kbd._reap_orphan_session(worker, w_start, run_id=7, task_id="t_live")
        assert reaped == []
        assert os.path.exists(f"/proc/{worker}"), "live worker must survive"
        assert os.path.exists(f"/proc/{child}"), "live worker's child must survive"
    finally:
        for pid in (worker, child):
            if os.path.exists(f"/proc/{pid}"):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_pid_reused_with_large_starttime_is_untouched(monkeypatch):
    """A stored worker pid whose current process has a much larger start time models PID reuse: the
    reaper refuses to touch that session (it could be an unrelated session leader)."""
    # A live session with a start time; record a 'large' start time FAR bigger than it -> reuse signal.
    worker, w_start, child = _spawn_session_with_orphan(keep_alive=True)
    try:
        reused_large = w_start + 100_000  # the recorded worker supposedly started in a far-later tick
        reaped = kbd._reap_orphan_session(worker, reused_large, run_id=9, task_id="t_reused")
        assert reaped == []
        assert kbd._pid_alive(worker), "reused/foreign session leader must be untouched"
        assert kbd._pid_alive(child), "reused-pid session's child must be untouched"
    finally:
        for pid in (worker, child):
            if kbd._pid_alive(pid):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.platforms("linux")
def test_invalid_or_absent_pid_is_a_quiet_noop():
    """A None/absent pid has no session to reap: the reaper is a silent no-op returning []."""
    assert kbd._reap_orphan_session(None, None, run_id=1, task_id="t_noproc") == []
    assert kbd._reap_orphan_session(0, None, run_id=1, task_id="t_noproc") == []


@pytest.fixture
def board(monkeypatch, tmp_path):
    """Isolated kanban board on a temp HERMES_KANBAN_HOME (tests must never touch ~/.hermes)."""
    from hermes_cli import kanban_db_connect as kbc
    home = tmp_path / "board"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    conn = kbc.connect(home / "kanban.db")
    try:
        yield conn
    finally:
        conn.close()


def _claimed_overrunning_task(board, *, pid, started_at, max_runtime_seconds=1):
    """Create a running claimed task whose active run started well before now, so its elapsed runtime
    exceeds ``max_runtime_seconds`` and ``enforce_max_runtime`` will terminate it."""
    from hermes_cli import kanban_db as kb
    tid = kb.create_task(board, title="orphan-timeout", assignee="worker",
                        max_runtime_seconds=max_runtime_seconds)
    kb.claim_task(board, tid)
    claimed = kb.get_task(board, tid)
    assert claimed is not None
    kbd._set_worker_pid(board, tid, pid, claim_lock=claimed.claim_lock)
    old = int(time.time()) - 3600
    with kb.write_txn(board):
        board.execute("UPDATE tasks SET worker_started_at = ?, started_at = ?, claim_expires = ? WHERE id = ?",
                      (started_at, old, old, tid))
        board.execute("UPDATE task_runs SET started_at = ? WHERE id = (SELECT current_run_id FROM tasks WHERE id = ?)",
                      (old, tid))
    return tid


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass
def test_timed_out_worker_session_is_reaped_by_enforce_max_runtime(board, caplog):
    """``enforce_max_runtime`` (the timed_out/gave_up path) reaps the dead leader's orphaned session.

    A live session-leader worker with a 'sleep 600' orphan child overruns its max_runtime; the
    dispatcher SIGTERMs the leader, closes the run as ``timed_out``, and must reap the orphaned
    child (the exact defect class this card targets) rather than leaving it holding cores.
    """
    worker, w_start, child = _spawn_session_with_orphan(keep_alive=True)
    try:
        tid = _claimed_overrunning_task(board, pid=worker, started_at=w_start)
        assert kbd._worker_alive(worker, w_start), "worker must be live before enforcement"
        assert kbd._pid_alive(child), "orphan child must be alive in the worker's session"

        with caplog.at_level("INFO"):
            timed_out = kbd.enforce_max_runtime(board)

        assert tid in timed_out
        task_after = kb.get_task(board, tid)
        assert task_after is not None
        assert task_after.status == "ready", "timed-out task resets to ready"
        # Within ~15 s the orphaned session is gone.
        gone_by = time.time() + 15
        while kbd._pid_alive(child) and time.time() < gone_by:
            time.sleep(0.2)
        assert not kbd._pid_alive(child), "timed-out worker's orphan child must be reaped"
        assert any("orphan child process(es) of run" in (r.getMessage() or "") for r in caplog.records)
    finally:
        for pid in (worker, child):
            if kbd._pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass

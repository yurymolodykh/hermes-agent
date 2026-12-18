"""A card returned to ``ready``/``blocked`` with a stale claim + dead worker is
dispatched again instead of sitting frozen forever (t_066ce65f).

Root cause: ``_claim_and_open_run`` CAS gates on ``claim_lock IS NULL``, and the
auto-cleanup of expired claims (``release_stale_claims``) only scanned
``status='running'``. When a run fell back to ``ready``/``blocked`` without
nulling its claim fields, the card became permanently un-dispatchable: the tick
was silent, it appeared in neither ``spawned`` nor any ``skipped_*`` bucket, and
the board just stood still.

The fix broadens ``release_stale_claims`` to also clear dead-worker claims on
``status IN ('ready','blocked')``, so one ``dispatch_once`` reaps the leftover and
spawns the card.
"""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated kanban DB (boards ignore HERMES_HOME; pin the board root)."""
    from pathlib import Path

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def all_assignees_spawnable(monkeypatch):
    """Pretend every assignee maps to a real profile (dispatcher guard)."""
    from hermes_cli import profiles

    monkeypatch.setattr(profiles, "profile_exists", lambda name: True)


def _dead_pid() -> int:
    """A pid that is certainly not running: spawn a child and reap it. ``subprocess.run``
    reaps the child, so its number is free; the OS may recycle it to a new live process,
    so confirm ``_pid_alive`` reports it dead before relying on it."""
    for _ in range(20):
        child = subprocess.run(
            [sys.executable, "-c", "import os; print(os.getpid())"],
            capture_output=True, text=True, timeout=60, check=True,
        )
        pid = int(child.stdout.strip())
        if not kbd._pid_alive(pid):
            return pid
    raise AssertionError("could not obtain a dead pid")


def _stale_ready_card(conn, *, status="ready"):
    """Create a card, claim it, then put it back in ``status`` with an expired claim
    whose worker pid is dead — the exact leftover t_066ce65f shape."""
    host = kb._claimer_id().split(":", 1)[0]
    tid = kb.create_task(conn, title="stale nonrunning", assignee="a")
    kb.claim_task(conn, tid, claimer=f"{host}:worker")
    kbd._set_worker_pid(conn, tid, _dead_pid())
    conn.execute(
        "UPDATE tasks SET status = ?, claim_expires = ? WHERE id = ?",
        (status, int(time.time()) - 3600, tid),
    )
    return tid


def test_ready_card_with_stale_claim_is_dispatched(kanban_home, all_assignees_spawnable):
    """One ``dispatch_once`` reaps the dead non-running claim and spawns the card."""
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        tid = _stale_ready_card(conn, status="ready")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, failure_limit=2)
        row = conn.execute(
            "SELECT status, claim_lock, claim_expires, worker_pid, "
            "worker_started_at, current_run_id FROM tasks WHERE id = ?", (tid,),
        ).fetchone()
        kinds = [e.kind for e in kb.list_events(conn, tid)]

    assert [s[0] for s in res.spawned] == [tid]
    assert spawns == [tid]
    assert row["status"] == "running"
    # The stale lock was cleared and the card re-claimed by this spawn.
    assert row["claim_lock"] is not None and row["claim_lock"] != "stale:leftover"
    assert row["worker_pid"] is not None
    # The re-claim must come AFTER the reap; later dispatcher stages append their own
    # events (provider_assigned/spawned/owner_admitted), so do not pin the tail.
    reclaimed_at = kinds.index("reclaimed")
    assert "claimed" in kinds[reclaimed_at:], "the reaped card must be re-claimed by this spawn"
    reclaimed = [e for e in kb.list_events(conn, tid) if e.kind == "reclaimed"]
    assert reclaimed, "the stale claim must emit a reclaimed event"
    assert reclaimed[0].payload.get("stop_reason") == "stale_claim_nonrunning"


def test_blocked_card_stale_claim_is_cleared_by_cleanup(kanban_home):
    """``release_stale_claims`` drops a dead stale claim on a ``blocked`` card so it
    can be dispatched once unblocked, without flipping the card's own status.

    This exercises the cleanup path directly. A full ``dispatch_once`` would
    resume a resumable ``blocked`` card into ``ready`` and spawn it, which is
    the dispatcher's pre-existing promote/resume behaviour, not what this fix
    changes — the fix is that the leftover claim fields are cleared at all.
    """
    with kbc.connect() as conn:
        tid = _stale_ready_card(conn, status="blocked")
        reclaimed = kb.release_stale_claims(conn)
        row = conn.execute(
            "SELECT status, claim_lock, worker_pid, worker_started_at, "
            "current_run_id FROM tasks WHERE id = ?",
            (tid,),
        ).fetchone()
        events = kb.list_events(conn, tid)

    assert reclaimed == 1
    # The card's own status is untouched by the cleanup.
    assert row["status"] == "blocked"
    # Every stale claim field is cleared so the card becomes dispatachable.
    assert row["claim_lock"] is None
    assert row["worker_pid"] is None
    assert row["worker_started_at"] is None
    assert row["current_run_id"] is None
    rc = [e for e in events if e.kind == "reclaimed"]
    assert rc, "the stale non-running claim must emit a reclaimed event"
    assert (rc[-1].payload or {}).get("stop_reason") == "stale_claim_nonrunning"


def test_live_worker_behind_ready_card_is_never_cleared(kanban_home, monkeypatch):
    """A card that reports ``ready`` but whose worker is still alive must keep its
    claim (do not clear beside a possibly-live process)."""
    import hermes_cli.kanban_db as _kb

    with kbc.connect() as conn:
        host = _kb._claimer_id().split(":", 1)[0]
        tid = kb.create_task(conn, title="live nonrunning", assignee="a")
        kb.claim_task(conn, tid, claimer=f"{host}:worker")
        kbd._set_worker_pid(conn, tid, 12345)
        conn.execute(
            "UPDATE tasks SET status = 'ready', claim_expires = ? WHERE id = ?",
            (int(time.time()) - 3600, tid),
        )
        monkeypatch.setattr(_kb, "_pid_alive", lambda _pid: True)

        assert kb.release_stale_claims(conn, signal_fn=lambda _p, _s: None) == 0
        row = conn.execute(
            "SELECT claim_lock, worker_pid FROM tasks WHERE id = ?", (tid,),
        ).fetchone()

    assert row["claim_lock"] is not None, "a live worker's claim must survive"


def test_stale_claim_event_records_reason(kanban_home, all_assignees_spawnable):
    """The reclaimed event carries the stale_claim_nonrunning reason + pid."""
    with kbc.connect() as conn:
        tid = _stale_ready_card(conn, status="ready")
        kbd.dispatch_once(conn, spawn_fn=lambda t, w, board=None: 42)
        events = [e for e in kb.list_events(conn, tid) if e.kind == "reclaimed"]
        assert events
        payload = events[-1].payload or {}
        assert payload.get("stop_reason") == "stale_claim_nonrunning"
        assert isinstance(payload.get("worker_pid"), int)

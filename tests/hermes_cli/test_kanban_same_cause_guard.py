"""Same-cause re-dispatch guard (owner dispatch-waste rule).

The dispatcher must not burn a fresh run to re-derive the SAME blocking cause
(typed ``blocked`` reason or a deterministic ``spawn_failed`` defect) when the
card's work inputs have not changed. A card unblocked from ``blocked`` with the
same reason and no body/comment/handoff touch is returned to ``blocked`` with an
explicit ``dispatch_refused_same_cause`` verdict instead of starting a new run;
any edit/comment/reassign/review touch after the blocking run lifts the guard.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    kb.init_db()
    return home


def _blocked_task(conn, *, kind="capability", reason="wall"):
    """Create a task, drive it to a running block with a typed reason."""
    tid = kb.create_task(conn, title="same-cause", assignee="worker", body="do the work")
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    claimed = kb.claim_task(conn, tid, claimer="worker")
    assert claimed is not None
    kb.block_task(conn, tid, reason=reason, kind=kind)
    return tid


def _unblock_to_ready(conn, tid):
    assert kb.unblock_task(conn, tid)
    task = kb.get_task(conn, tid)
    assert task.status == "ready"


# ---------------------------------------------------------------------------
# same_cause_guard
# ---------------------------------------------------------------------------

def test_same_reason_unblock_without_change_is_refused(kanban_home):
    """A card unblocked from ``blocked`` with unchanged body + same kind is
    refused a fresh run with an explicit 'reason_not_changed' verdict."""
    with kbc.connect() as conn:
        tid = _blocked_task(conn, kind="capability", reason="wall")
        _unblock_to_ready(conn, tid)
        verdict = kbd.same_cause_guard(conn, tid)
        assert verdict is not None
        assert "same_cause_unchanged" in verdict


def test_body_edit_after_block_lifts_the_guard(kanban_home):
    with kbc.connect() as conn:
        tid = _blocked_task(conn, kind="capability", reason="wall")
        # A body edit after the blocking run = the work changed, re-run is warranted.
        kb.edit_task(conn, tid, body="do the work AND the new thing")
        _unblock_to_ready(conn, tid)
        assert kbd.same_cause_guard(conn, tid) is None


def test_comment_after_block_lifts_the_guard(kanban_home):
    with kbc.connect() as conn:
        tid = _blocked_task(conn, kind="capability", reason="wall")
        kb.add_comment(conn, tid, author="owner", body="the wall is down, go")
        _unblock_to_ready(conn, tid)
        assert kbd.same_cause_guard(conn, tid) is None


def test_transient_kind_self_resolves_not_gated(kanban_home):
    """A ``transient`` block is self-resolving (re-queued on the transient
    clearing) and never gets a durable same-cause refusal."""
    with kbc.connect() as conn:
        tid = _blocked_task(conn, kind="transient", reason="flaky")
        _unblock_to_ready(conn, tid)
        assert kbd.same_cause_guard(conn, tid) is None


def test_rate_limited_and_worktree_wait_not_durably_gated(kanban_home):
    """Self-resolving outcomes (``rate_limited``/``worktree_wait``) stay on
    their existing cooldown/wait paths, never a durable same-cause block."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="rl", assignee="worker", body="b")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        claimed = kb.claim_task(conn, tid, claimer="worker")
        conn.execute(
            "UPDATE task_runs SET outcome='rate_limited', ended_at=?, error='quota wall' "
            "WHERE id=?",
            (int(__import__('time').time()), claimed.current_run_id),
        )
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET status='ready' WHERE id=?"
                " AND current_run_id IS NOT NULL", (tid,),
            )
        assert kbd.same_cause_guard(conn, tid) is None


def test_infrastructure_spawn_refusal_is_not_a_same_cause_halt(kanban_home):
    """A host-side spawn refusal is not a card defect: the guard must let the card spawn as soon
    as the host condition clears (a dependency environment appears, a bridge is re-pointed).

    Regression: the dispatcher recorded the hold as ``spawn_failed`` with ``infrastructure: true``
    and the next tick's same-cause guard saw a spawn_failed run with unchanged inputs — it refused
    the dispatch and re-blocked the card as ``capability``, so a card held by a missing dependency
    environment never ran again.
    """
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="env-held", assignee="worker", body="b")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        claimed = kb.claim_task(conn, tid, claimer="worker")
        assert claimed is not None
        conn.execute(
            "UPDATE task_runs SET outcome='spawn_failed', ended_at=?, error=?, metadata=? WHERE id=?",
            (int(__import__("time").time()),
             "workspace: dependency environment for the card tree /x is not ready: "
             "no dependency directory [dependency_environment_unready]",
             '{"failures": 0, "retry_status": "ready", "infrastructure": true}',
             claimed.current_run_id),
        )
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET status='ready' WHERE id=? AND current_run_id IS NOT NULL", (tid,),
            )
        assert kbd.same_cause_guard(conn, tid) is None


def test_card_fault_spawn_failed_is_still_refused(kanban_home):
    """Without the infrastructure flag a repeated spawn_failed defect is still a same-cause halt."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="bad-workspace", assignee="worker", body="b")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        claimed = kb.claim_task(conn, tid, claimer="worker")
        assert claimed is not None
        conn.execute(
            "UPDATE task_runs SET outcome='spawn_failed', ended_at=?, error=?, metadata=? WHERE id=?",
            (int(__import__("time").time()),
             "workspace: worktree path /x is not inside a git repo",
             '{"failures": 1, "retry_status": "ready"}',
             claimed.current_run_id),
        )
        with kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET status='ready' WHERE id=? AND current_run_id IS NOT NULL", (tid,),
            )
        verdict = kbd.same_cause_guard(conn, tid)
        assert verdict is not None and "same_cause_unchanged" in verdict


def test_apply_refusal_persists_verdict_and_reblocks(kanban_home):
    """The refusal writes ``dispatch_refused_same_cause`` with a clear verdict
    and returns the card to ``blocked`` so it stops occupying the ready lane."""
    with kbc.connect() as conn:
        tid = _blocked_task(conn, kind="capability", reason="wall")
        _unblock_to_ready(conn, tid)
        verdict = kbd.same_cause_guard(conn, tid)
        assert verdict is not None
        with kb.write_txn(conn):
            kbd._apply_same_cause_refusal(conn, tid, verdict, cause=verdict)
        event = [e for e in kb.list_events(conn, tid)
                if e.kind == "dispatch_refused_same_cause"]
        assert event, "expected a dispatch_refused_same_cause event"
        assert kb.get_task(conn, tid).status == "blocked"

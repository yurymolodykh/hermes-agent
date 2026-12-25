"""Crash-loop dead-letter (DLQ) guard and ``idempotency_key`` dedup.

Regression for platform-audit-2026-12 (repeat respawns): a card that keeps
accumulating non-successful runs since its last ``completed`` run must hit the
DLQ cap and be parked in ``blocked`` with an explicit ``crash_loop_dlq`` verdict
instead of being respawned forever, even when the soft loops (host drops, code
skew, rate-limit cooldown, infrastructure refusals) are never counted by the
``consecutive_failures`` breaker. Repeat submissions with the same
``idempotency_key`` must return the existing card, never create a second run.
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


def _ready_task(conn, title="dlq", assignee="worker"):
    tid = kb.create_task(conn, title=title, assignee=assignee, body="do the work")
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    return tid


def _add_run(conn, tid, outcome, started=0, ended=1):
    with kb.write_txn(conn):
        conn.execute(
            "INSERT INTO task_runs (task_id, started_at, ended_at, outcome, status) "
            "VALUES (?, ?, ?, ?, ?)",
            (tid, started, ended, outcome, outcome),
        )


# ---------------------------------------------------------------------------
# idempotency_key
# ---------------------------------------------------------------------------

def test_create_task_same_idempotency_key_returns_same_id(kanban_home):
    """A repeat submission with the same ``idempotency_key`` returns the existing
    card and never creates a second run."""
    with kbc.connect() as conn:
        first = kb.create_task(conn, title="ik", assignee="worker", body="b",
                              idempotency_key="key-abc")
        second = kb.create_task(conn, title="ik", assignee="worker", body="b",
                               idempotency_key="key-abc")
        assert second == first
        rows = conn.execute(
            "SELECT id FROM tasks WHERE idempotency_key = 'key-abc'").fetchall()
        assert len(rows) == 1


def test_create_task_different_key_creates_distinct_card(kanban_home):
    with kbc.connect() as conn:
        a = kb.create_task(conn, title="ik", assignee="worker", body="b",
                          idempotency_key="key-a")
        b = kb.create_task(conn, title="ik", assignee="worker", body="b",
                          idempotency_key="key-b", allow_duplicate_title=True)
        assert a != b


# ---------------------------------------------------------------------------
# crash-loop DLQ guard
# ---------------------------------------------------------------------------

def test_dlq_returns_none_below_limit(kanban_home):
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        _add_run(conn, tid, "crashed")
        _add_run(conn, tid, "timed_out")
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def test_dlq_fires_at_limit(kanban_home):
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT):
            _add_run(conn, tid, "crashed", started=i, ended=i + 1)
        assert kbd.check_crash_loop_dlq(conn, tid) == kbd.CRASH_LOOP_DLQ_RUN_LIMIT


def test_dlq_resets_after_completed_run(kanban_home):
    """A ``completed`` run restarts the streak: prior waste is moot."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT):
            _add_run(conn, tid, "timed_out", started=i, ended=i + 1)
        # A successful run after the waste resets the DLQ count.
        _add_run(conn, tid, "completed", started=100, ended=101)
        # One waste after the completed run is below the limit again.
        _add_run(conn, tid, "crashed", started=200, ended=201)
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def test_dlq_ignores_non_wasteful_outcomes(kanban_home):
    """Self-resolving outcomes (rate_limited / worktree_wait / key_slot_wait) are
    not work spent and never contribute to the DLQ cap."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT * 2):
            _add_run(conn, tid, "rate_limited", started=i, ended=i + 1)
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def test_dlq_apply_parks_card_blocked(kanban_home):
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT):
            _add_run(conn, tid, "crashed", started=i, ended=i + 1)
        with kb.write_txn(conn):
            kbd._apply_crash_loop_dlq(conn, tid, kbd.CRASH_LOOP_DLQ_RUN_LIMIT)
        assert kb.get_task(conn, tid).status == "blocked"
        kinds = [e.kind for e in kb.list_events(conn, tid)]
        assert "crash_loop_dlq" in kinds


# ---------------------------------------------------------------------------
# infrastructure refusals never burn the DLQ budget (t_32a7df41)
# ---------------------------------------------------------------------------

def _add_infra_run(conn, tid, started=0, ended=1):
    """A ``spawn_failed`` run the host refused before the card ran
    (``metadata.infrastructure: true``) — nothing about the card was spent."""
    with kb.write_txn(conn):
        conn.execute(
            "INSERT INTO task_runs (task_id, started_at, ended_at, outcome, status, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (tid, started, ended, "spawn_failed", "spawn_failed", '{"infrastructure": true}'),
        )


def test_dlq_ignores_infrastructure_spawn_failures(kanban_home):
    """(а) A host-side outage that refuses every spawn must not dead-letter the
    card: infrastructure runs are exempt from the wasteful-run budget."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT + 3):
            _add_infra_run(conn, tid, started=i, ended=i + 1)
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def test_dlq_counts_card_runs_around_infrastructure_noise(kanban_home):
    """(б) Infrastructure refusals are skipped, card outcomes still count: the
    DLQ fires on the 4th CARD run, not on the 4th run overall."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(3):
            _add_infra_run(conn, tid, started=i, ended=i + 1)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT - 1):
            _add_run(conn, tid, "crashed", started=10 + i, ended=11 + i)
        assert kbd.check_crash_loop_dlq(conn, tid) is None
        # The 4th card outcome reaches the cap; the 3 infra runs never counted.
        _add_run(conn, tid, "crashed", started=99, ended=100)
        assert kbd.check_crash_loop_dlq(conn, tid) == kbd.CRASH_LOOP_DLQ_RUN_LIMIT


def test_dlq_t32a7df41_shape_infra_plus_one_card_run(kanban_home):
    """The exact t_32a7df41 shape: 7 infrastructure ``spawn_failed`` runs plus
    one real ``protocol_violation`` must NOT dead-letter the card. The old
    counter saw 8 wasteful runs (limit 4) and parked a card that had spent one
    run of its own; only the card outcome counts, so the verdict stays ``None``.
    """
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(7):
            _add_infra_run(conn, tid, started=i, ended=i + 1)
        _add_run(conn, tid, "protocol_violation", started=10, ended=11)
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def test_dlq_infrastructure_runs_never_reach_the_cap(kanban_home):
    """Unbounded host outage: 100 consecutive infrastructure ``spawn_failed``
    runs must never dead-letter the card — the exemption is absolute, not a
    higher cap. The card re-spawns as soon as the host condition clears."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(100):
            _add_infra_run(conn, tid, started=i, ended=i + 1)
        assert kbd.check_crash_loop_dlq(conn, tid) is None


def _status(conn, tid):
    task = kb.get_task(conn, tid)
    assert task is not None
    return task.status


def test_dlq_block_is_sticky_until_unblock(kanban_home):
    """(в) The DLQ park holds: ``recompute_ready`` must not promote a dead-lettered
    card back to ``ready`` (the promote→DLQ spin), and an explicit unblock
    releases it."""
    with kbc.connect() as conn:
        tid = _ready_task(conn)
        for i in range(kbd.CRASH_LOOP_DLQ_RUN_LIMIT):
            _add_run(conn, tid, "crashed", started=i, ended=i + 1)
        with kb.write_txn(conn):
            kbd._apply_crash_loop_dlq(conn, tid, kbd.CRASH_LOOP_DLQ_RUN_LIMIT)
        assert _status(conn, tid) == "blocked"
        # The park wrote the sticky ``blocked`` event the promotion readers trust.
        blocked_events = [
            e for e in kb.list_events(conn, tid) if e.kind == "blocked"
        ]
        assert blocked_events, "DLQ park must write a sticky blocked event"
        # recompute_ready must leave the dead-lettered card blocked.
        kb.recompute_ready(conn)
        assert _status(conn, tid) == "blocked"
        # An explicit unblock releases the sticky park.
        assert kb.unblock_task(conn, tid) is True
        assert _status(conn, tid) == "ready"
        kb.recompute_ready(conn)
        assert _status(conn, tid) == "ready"

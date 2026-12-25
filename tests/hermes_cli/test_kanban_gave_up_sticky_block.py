"""A sticky ``gave_up`` park writes a ``blocked`` event with kind and reason.

Live case t_30f0a1f6: the dispatcher parked a review-lane run after a systemic
wave (``gave_up`` payload ``sticky: true``, ``kind: null``) and no ``blocked``
event existed — ``last_block_event`` saw neither a reason nor a date. The park
now records the typed ``blocked`` event the crash-loop DLQ park already writes
(commit 2d039789264) and types the card ``capability``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_auto_continue as kac
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def conn(board: Path):
    connection = kbc.connect()
    try:
        yield connection
    finally:
        connection.close()


def _park_sticky(conn, tid: str) -> None:
    """One systemic-wave trip: ``extra={"sticky": True}``, below any budget."""
    kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
    kbd._set_worker_pid(conn, tid, 981_000)
    tripped = kbd._record_task_failure(
        conn, tid, error="Worker's last output: managed worker lost",
        outcome="crashed", failure_limit=1, release_claim=False, end_run=False,
        event_payload_extra={"sticky": True},
    )
    assert tripped is True


def _blocked_events(conn, tid: str):
    return [e for e in kb.list_events(conn, tid) if e.kind == "blocked"]


def test_sticky_gave_up_writes_typed_blocked_event(conn):
    """(а) The park writes one ``blocked`` event carrying kind and reason."""
    tid = kb.create_task(conn, title="parked", assignee="worker")
    _park_sticky(conn, tid)

    task = kb.get_task(conn, tid)
    assert task.status == "blocked"
    assert task.block_kind == "capability", "the sticky park must be typed like the DLQ park"

    events = _blocked_events(conn, tid)
    assert len(events) == 1, "exactly one blocked audit event for the park"
    payload = events[0].payload
    assert payload["kind"] == "capability"
    assert payload["reason"].startswith("gave_up: ")
    assert "1 attempt" in payload["reason"]
    assert "managed worker lost" in payload["reason"]
    assert payload["retry_status"] == "ready"


def test_sticky_blocked_event_survives_recompute_ready(conn):
    """(б) ``recompute_ready`` does not promote the parked card."""
    tid = kb.create_task(conn, title="parked", assignee="worker")
    _park_sticky(conn, tid)
    assert kb._has_sticky_block(conn, tid) is True
    assert kb.recompute_ready(conn, failure_limit=10) == 0
    assert kb.get_task(conn, tid).status == "blocked"


def test_unblock_task_lifts_the_sticky_park(conn):
    """(в) An explicit ``unblock_task`` releases it back to ready."""
    tid = kb.create_task(conn, title="parked", assignee="worker")
    _park_sticky(conn, tid)
    assert kb.unblock_task(conn, tid) is True
    assert kb.get_task(conn, tid).status == "ready"


def test_non_sticky_block_stays_untyped_and_has_no_blocked_event(conn, monkeypatch):
    """The opt-out plain counter block keeps the old shape: untyped, no blocked event."""
    monkeypatch.setattr(
        kac, "resolve_settings",
        lambda: kac.AutoContinueSettings(enabled=False, max_splits=2),
    )
    tid = kb.create_task(conn, title="plain", assignee="worker")
    kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
    kbd._set_worker_pid(conn, tid, 982_000)
    kbd._record_task_failure(
        conn, tid, error="boom", outcome="crashed", failure_limit=1,
        release_claim=False, end_run=False,
    )
    task = kb.get_task(conn, tid)
    assert task.status == "blocked" and task.block_kind is None
    assert _blocked_events(conn, tid) == []

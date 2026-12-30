"""Measure 9.1 (t_57495f72): a failed or timed-out run escalates to the human channel.

The dispatcher writes one ``failure_escalated`` event per card per hour for the
``failed`` family of run outcomes (``timed_out`` / ``crashed`` / ``spawn_failed``);
the notifier turns that event into a single «выполнено X, сбой Y, следующий шаг Z»
ping — a visible ping, never a session wake. The tests below pin the three
scenarios of the measure: a simulated timeout/crash produces the event and a
renderable notification, a burst of failures inside one hour escalates exactly
once, and a normal completion never escalates.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _escalations(conn, task_id):
    return [e for e in kb.list_events(conn, task_id) if e.kind == "failure_escalated"]


def _assert_notification_shape(ev, task_id):
    """The event is deliverable to the human channel and renders the card's form."""
    from gateway.kanban_watchers_notifier import (
        TERMINAL_KINDS, _EVENT_FORMATTERS, _WAKE_KINDS,
    )
    from gateway.owner_delivery_policy import classify_kanban_event

    # Claimed by the notifier's delivery set, but never a session wake (OPS-16 rule).
    assert ev.kind in TERMINAL_KINDS
    assert ev.kind not in _WAKE_KINDS
    # The owner policy keeps it even when diagnostics are suppressed.
    category, reason = classify_kanban_event(kind=ev.kind, payload=ev.payload)
    assert category == "failed" and reason == "failed:escalation"
    # The formatter renders «done X, failed Y, next step Z» (default locale: en).
    msg, wake_handoff, review_detail = _EVENT_FORMATTERS[ev.kind](
        ev, SimpleNamespace(head=f"{task_id} «job»"),
    )
    assert wake_handoff is None and review_detail is None
    assert task_id in msg
    assert f"done {ev.payload['done']}" in msg
    assert ev.payload["outcome"] in msg and ev.payload["error"] in msg


# ---------------------------------------------------------------------------
# Scenario 1: a simulated ``timed_out`` and a simulated ``failed`` run each
# produce the escalation event AND a renderable human-channel notification.
# ---------------------------------------------------------------------------

def test_timed_out_run_escalates(kanban_home, monkeypatch):
    """The runtime wall path (``enforce_max_runtime``) writes ``failure_escalated``
    with done/failed/next-step fields and a deliverable notification."""
    import os

    killed: list = []
    monkeypatch.setattr(kb, "_pid_alive", lambda pid: False)

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="long job", assignee="worker",
                             max_runtime_seconds=1)
        kb.claim_task(conn, tid)
        kbd._set_worker_pid(conn, tid, os.getpid())
        old_started = int(time.time()) - 30
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET started_at = ? WHERE id = ?", (old_started, tid))
            conn.execute(
                "UPDATE task_runs SET started_at = ? "
                "WHERE id = (SELECT current_run_id FROM tasks WHERE id = ?)",
                (old_started, tid),
            )

        assert tid in kbd.enforce_max_runtime(conn, signal_fn=lambda pid, sig: killed.append((pid, sig)))

        events = _escalations(conn, tid)
        assert len(events) == 1
        payload = events[0].payload
        assert payload["outcome"] == "timed_out"
        assert payload["done"] == 0
        assert payload["failures"] == 1
        assert "elapsed" in payload["error"]
        assert payload["next_step"] == "retry"
        _assert_notification_shape(events[0], tid)
    finally:
        conn.close()


def test_crashed_run_escalates(kanban_home):
    """A dead worker (``crashed``) below the breaker limit escalates with the
    retry next-step and a renderable notification."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="flaky job", assignee="worker")
        kb.claim_task(conn, tid)
        tripped = kbd._record_task_failure(conn, tid, "boom", outcome="crashed",
                                           failure_limit=5)
        assert not tripped

        events = _escalations(conn, tid)
        assert len(events) == 1
        payload = events[0].payload
        assert payload["outcome"] == "crashed"
        assert payload["failures"] == 1
        assert payload["error"] == "boom"
        assert payload["next_step"] == "retry"
        _assert_notification_shape(events[0], tid)
    finally:
        conn.close()


def test_ru_notification_matches_card_form():
    """The Russian rendering is exactly the measure's form
    «выполнено X, сбой Y, следующий шаг Z»."""
    from agent.i18n import t

    step = t("gateway.kanban.ping.escalation_next.retry", lang="ru")
    msg = t("gateway.kanban.ping.failure_escalated", lang="ru",
            head="t_abc «job»", done=2, failed="timed_out ×1: boom", next_step=step)
    assert msg == (
        "🚨 t_abc «job»: выполнено 2, сбой timed_out ×1: boom, "
        "следующий шаг автоматический перезапуск воркера"
    )


# ---------------------------------------------------------------------------
# Scenario 2: two failures inside one hour escalate exactly once.
# ---------------------------------------------------------------------------

def test_two_failures_within_hour_one_escalation(kanban_home):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="flaky job", assignee="worker")
        kb.claim_task(conn, tid)
        kbd._record_task_failure(conn, tid, "boom 1", outcome="crashed", failure_limit=5)
        kbd._record_task_failure(conn, tid, "boom 2", outcome="timed_out", failure_limit=5)

        events = _escalations(conn, tid)
        assert len(events) == 1, "a burst inside the dedup window must escalate once"
        # The first failure's facts are the ones kept (first-in-window wins).
        assert events[0].payload["outcome"] == "crashed"
    finally:
        conn.close()


def test_escalation_resumes_after_dedup_window(kanban_home):
    """Once an hour has passed the next failure escalates again — the dedup is a
    rate limit, not a mute."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="flaky job", assignee="worker")
        base = int(time.time())
        kbd._escalate_run_failure(conn, tid, outcome="crashed", error="e1",
                                  failures=1, next_step="retry", now=base)
        kbd._escalate_run_failure(conn, tid, outcome="crashed", error="e2",
                                  failures=2, next_step="retry", now=base + 3599)
        assert len(_escalations(conn, tid)) == 1
        kbd._escalate_run_failure(conn, tid, outcome="crashed", error="e3",
                                  failures=3, next_step="retry", now=base + 3601)
        events = _escalations(conn, tid)
        assert len(events) == 2
        assert events[1].payload["error"] == "e3"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Scenario 3: a normal completion never escalates.
# ---------------------------------------------------------------------------

def test_normal_completion_does_not_escalate(kanban_home):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="healthy job", assignee="worker")
        kb.claim_task(conn, tid)
        assert kb.complete_task(conn, tid, summary="done")
        assert _escalations(conn, tid) == []
        assert any(e.kind == "completed" for e in kb.list_events(conn, tid))
    finally:
        conn.close()


def test_non_failure_outcomes_do_not_escalate(kanban_home):
    """``reclaimed`` (stale-claim reclaim) and ``blocked`` are not the failed
    family — no escalation event for them."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="job", assignee="worker")
        kb.claim_task(conn, tid)
        kbd._record_task_failure(conn, tid, "stale", outcome="reclaimed", failure_limit=5)
        kbd._record_task_failure(conn, tid, "wait", outcome="blocked", failure_limit=5)
        assert _escalations(conn, tid) == []
    finally:
        conn.close()

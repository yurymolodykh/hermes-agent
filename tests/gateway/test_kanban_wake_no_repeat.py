"""Synthetic acceptance: ONE crashed event on a card must not be delivered repeatedly.

Replays the production shape of the defect (t_add695ed) through the REAL notifier:
``_notifier_collect`` → ``_KanbanNotification.deliver`` → ``deliver_wake`` → session authority, with
a real ``GatewayRunner``, Discord adapter and SQLite state DB. The durable cursor is rewound between
ticks, so the SAME claimed terminal event is delivered again — what an at-least-once notifier does
after a lost acknowledgement, and what produced the repeated "Task … crashed" notices on one
session. The wake identity is now the card event itself, so a retry lands on the admission it
already created. Counts are asserted, never inferred.
"""
import asyncio

import pytest

from tests.gateway.test_wake_admitted_before_drain_authority import authority_route
from tests.waiting import async_wait_until


def _board(tmp_path, monkeypatch, chats):
    """A card with one subscription per chat, blocked by a worker failure."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "board.db"))
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="worker crash", assignee="worker")
        for chat in chats:
            kbn.add_notify_sub(conn, task_id=tid, platform="discord", chat_id=chat, user_id=chat,
                               chat_type="dm", delivery_mode="notify+wake")
        kb.block_task(conn, tid, reason="worker exited", kind="transient")
    return tid


async def _tick(runner):
    from gateway.config import Platform
    from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect
    from hermes_cli import kanban_db as kb

    deliveries = await asyncio.to_thread(_notifier_collect, runner, kb, notifier_profile=None,
                                         gc_due=False, gc_retention_days=30)
    for delivery in deliveries:
        await _KanbanNotification(runner, delivery, platform_cls=Platform, sub_fail_counts={}).deliver()
    return len(deliveries)


def _rewind(task_id):
    """Lose the durable claim: the same event is claimed and delivered again."""
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect() as conn:
        conn.execute("UPDATE kanban_notify_subs SET last_event_id=0, last_ping_event_id=0 WHERE task_id=?",
                     (task_id,))
        conn.commit()


def _admissions(authority, kind):
    from hermes_state_runtime import list_session_admissions
    rows = []
    for session_id in list(authority.sessions):
        rows += [r for r in list_session_admissions(authority.db, session_id=session_id, pending_only=False)
                 if r['principal_id'].startswith(kind + ':')]
    return rows


def _wakes(authority):
    return [r for r in _admissions(authority, 'automation') if 'kanban-wake' in r['request_id']]


@pytest.mark.asyncio
async def test_one_crashed_event_delivers_once_across_five_ticks(tmp_path, monkeypatch):
    executed = []
    runner, adapter, authority, source = await authority_route(monkeypatch, "owner", executed)
    runner._kanban_dispatcher_lock_handle = object()
    tid = _board(tmp_path, monkeypatch, [source.chat_id])

    # A committed human turn on the route: only then does a wake ride the authority FIFO.
    from gateway.platforms.event import MessageEvent
    await adapter.handle_message(MessageEvent(text="A", source=source, message_id="A"))
    await async_wait_until(lambda: len(_admissions(authority, 'messaging')) == 1,
                           what="the human turn to commit")

    assert await _tick(runner) == 1, "the crash must be claimed on the first tick"
    await async_wait_until(lambda: len(_wakes(authority)) == 1, what="the first wake admission")
    first = len(_wakes(authority))

    for tick_no in (2, 3, 4, 5):  # three+ further ticks over the SAME card event
        _rewind(tid)
        assert await _tick(runner) == 1, f"tick {tick_no}: the event must still be claimable"
        await asyncio.sleep(0.15)
        assert len(_wakes(authority)) == first, (
            f"tick {tick_no}: re-delivering one crash admitted a duplicate wake "
            f"({len(_wakes(authority))} rows)")

    assert len([t for t in executed if 'blocked' in t[1] or 'crashed' in t[1]]) == 1, \
        f"the owner got repeated notices: {[t[1][:60] for t in executed]}"

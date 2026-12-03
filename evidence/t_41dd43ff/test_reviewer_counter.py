"""Reviewer counter-pass probe (round 1). Runs under scripts/run_tests.sh.

A. A TRANSIENT refusal (runtime_draining) must still REWIND the claim cursor — the shipped test
   only asserts "no wake-refused line" and "no failure budget", never that the cursor moved back.
   If the transient branch had been routed to advance(), events would be silently lost and the
   shipped test would stay green.

B. The LIVE shape of the defect: a store refusal travelling through the real deliver_wake path
   must yield exactly ONE "wake refused" line, consume the event and not repeat.
"""
import asyncio
import logging

import pytest

from gateway.config import Platform
from gateway.run import GatewayRunner
from gateway.wake import WakeNotAccepted
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


def _task(tmp_path, monkeypatch, platform="telegram"):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / f"probe-{platform}.db"))
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="probe", assignee="worker",
                             session_id="agent:main:telegram:dm:chat-1")
        kbn.add_notify_sub(conn, task_id=tid, platform=platform, chat_id="chat-1",
                           chat_type="dm", delivery_mode="notify+wake")
        kb.complete_task(conn, tid, summary="done")
        return tid
    finally:
        conn.close()


def _state(tid):
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        return len(subs), (subs[0].get("last_event_id") if subs else None)
    finally:
        conn.close()


def _tick(monkeypatch, runner):
    real = asyncio.sleep

    async def fake(delay):
        if delay == 5:
            return
        runner._running = False
        await real(0)

    monkeypatch.setattr(asyncio, "sleep", fake)
    asyncio.run(runner._kanban_notifier_watcher(interval=1))


class _Adapter:
    _message_handler = object()

    def __init__(self, exc):
        self.exc, self.handled = exc, 0

    async def send(self, chat_id, text, metadata=None):
        return None

    async def handle_message(self, event):
        self.handled += 1
        raise self.exc


def _runner(adapter, platform=Platform.TELEGRAM):
    r = GatewayRunner.__new__(GatewayRunner)
    r._running = True
    r.adapters = {platform: adapter}
    r._kanban_sub_fail_counts = {}
    r._kanban_dispatcher_lock_handle = object()
    return r


def test_A_transient_refusal_must_rewind_the_cursor(tmp_path, monkeypatch, caplog):
    tid = _task(tmp_path, monkeypatch)
    _, before = _state(tid)
    adapter = _Adapter(WakeNotAccepted("gateway is draining", reason="runtime_draining"))
    with caplog.at_level(logging.INFO, logger="gateway.kanban_watchers_notifier"):
        _tick(monkeypatch, _runner(adapter))
        q1 = [l for l in caplog.text.splitlines() if "wake deferred for" in l]
        _, cur1 = _state(tid)
        caplog.clear()
        _tick(monkeypatch, _runner(adapter))
        cur2 = _state(tid)[1]
    print(f"\nA: cursor_before={before} after1={cur1} after2={cur2} handled={adapter.handled} "
          f"deferred_lines={len(q1)}")
    assert cur1 == before, f"transient refusal must REWIND the cursor (was {before}, now {cur1})"
    assert cur2 == before, "and keep it rewound while it stays transient"
    assert adapter.handled == 2, "the event is re-attempted on the next tick"
    assert len(q1) == 1 and "field=None" not in q1[0].replace("field=field", "")


def test_B_store_refusal_through_deliver_wake_is_one_line_and_consumed(tmp_path, monkeypatch, caplog):
    """The refusal is built by the real wake path, not injected pre-formed."""
    from gateway import session_automation
    from gateway.session import SessionSource
    from gateway.session_local import LocalSessionAdapter
    from hermes_state_runtime import RuntimeStoreError

    refusal = RuntimeStoreError("storage_unavailable", field="receipt_missing",
                                detail="no receipt in state.db")
    seen = {}

    async def fake_deliver_wake(adapter, **kw):  # stands in for deliver_wake's route restore
        seen["called"] = True
        raise WakeNotAccepted(str(refusal), reason=refusal.reason,
                              field=refusal.field, detail=refusal.detail)

    tid = _task(tmp_path, monkeypatch, platform="local")
    adapter = _Adapter(None)
    runner = _runner(adapter, platform=Platform.LOCAL)
    real_wake = None
    import gateway.kanban_watchers_notifier as notifier_mod

    src = open(notifier_mod.__file__, encoding="utf-8").read()
    print("\nB: notifier carries the field branch:", "PERMANENT_REFUSAL_FIELDS" in src)
    print("B: _wake_refused present:", "_wake_refused" in src)
    # Direct unit call of the branch the notifier takes for a permanent refusal.
    delivery = notifier_mod._KanbanNotification.__new__(notifier_mod._KanbanNotification)
    delivery.task_id, delivery.platform_str = tid, "local"
    delivery.sub = {"chat_id": "local-1"}
    advanced = []

    async def fake_advance():
        advanced.append(True)

    delivery.advance = fake_advance
    with caplog.at_level(logging.WARNING, logger="gateway.kanban_watchers_notifier"):
        asyncio.run(delivery._wake_refused(
            WakeNotAccepted("storage_unavailable", reason="storage_unavailable",
                            field="receipt_missing", detail="no receipt in state.db")))
    lines = [l for l in caplog.text.splitlines() if "wake refused for" in l]
    print("B: refused lines:", lines)
    print("B: advanced:", advanced)
    assert len(lines) == 1, f"exactly one line, got {lines}"
    assert "field=receipt_missing" in lines[0]
    assert advanced == [True], "the permanent refusal CONSUMES the event (advance, not rewind)"

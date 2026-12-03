"""A wake refused because the destination cannot serve it must not retry forever.

Two independent refusals used to compose into an endless loop with no diagnosis:

* ``local_receipt`` refuses an absent (``field=receipt_missing``) or unreadable
  (``receipt_corrupt``) receipt. ``deliver_wake`` reached ``session_authority`` through
  ``admit_route_wake``, which swallowed the store's refusal during its best-effort route restore and
  then raised a bare ``WakeNotAccepted()`` — ``reason=None field=None``. ``deliver`` treats any
  refusal without a field in ``PERMANENT_REFUSAL_FIELDS`` as transient and rewinds, so the notifier
  re-claimed the same event every 5s and re-logged it indefinitely (13 412 journal lines in 24h for
  one archived task, ``t_3168b24f``; 139 rows in 12 min for ``t_b83c12eb``).
* the desktop ``local`` adapter has no inbound message handler, so a synthetic wake handed to it can
  never be admitted — a second, independent reason the same claim could never settle.

The refusal now names its check (``field``), the wake path carries that field instead of dropping it,
and a field proving the destination can never serve the wake consumes the claimed event with ONE
warning line instead of retrying. A refusal that clears on its own still keeps its durable retry.
"""

import asyncio
import logging

import pytest

from gateway.config import Platform
from gateway.run import GatewayRunner  # module level: a test-time import re-runs hermes_bootstrap
from gateway.wake import WakeNotAccepted
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn
from hermes_state_runtime import RuntimeStoreError


def _session_db(tmp_path):
    from hermes_state import SessionDB
    return SessionDB(tmp_path / "state.db")


def test_missing_receipt_names_the_absent_key_not_a_bare_code(tmp_path):
    """``field=receipt_missing`` with the key and the store path, instead of ``storage_unavailable``."""
    from hermes_state_local import POLICY_PREFIX, local_receipt

    db = _session_db(tmp_path)
    try:
        with pytest.raises(RuntimeStoreError) as caught:
            local_receipt(db, "local-absent")
        exc = caught.value
        assert exc.reason == "storage_unavailable"  # the bounded wire code is unchanged
        assert exc.field == "receipt_missing"
        assert str(db.db_path) in exc.detail
        assert POLICY_PREFIX not in exc.detail, "the session id is already in the log line"
    finally:
        db.close()


def test_corrupt_receipt_names_the_key_and_the_parse_error(tmp_path):
    """An unreadable receipt is ``receipt_corrupt``, with the key and what ``json`` rejected."""
    from hermes_state_local import POLICY_PREFIX, local_receipt

    db = _session_db(tmp_path)
    try:
        db.set_meta(POLICY_PREFIX + "local-corrupt", "{not json")
        with pytest.raises(RuntimeStoreError) as caught:
            local_receipt(db, "local-corrupt")
        exc = caught.value
        assert exc.reason == "storage_unavailable"
        assert exc.field == "receipt_corrupt"
        assert str(db.db_path) in exc.detail
        assert "JSONDecodeError" in exc.detail
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# The wake path must CARRY the refusal's field instead of reporting ``None``.
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_deliver_wake_names_a_missing_handler_instead_of_a_bare_refusal():
    """The desktop ``local`` adapter has no inbound handler: say so, do not report ``field=None``."""
    from types import SimpleNamespace

    from gateway.session import SessionSource
    from gateway.session_local import LocalSessionAdapter
    from gateway.wake import PERMANENT_REFUSAL_FIELDS, deliver_wake

    adapter = LocalSessionAdapter(SimpleNamespace(runner=None, sessions={}))
    assert adapter._message_handler is None, "the premise: a local adapter has no inbound handler"
    source = SessionSource(platform=Platform.LOCAL, chat_id="local-absent", chat_type="dm")
    with pytest.raises(WakeNotAccepted) as caught:
        await deliver_wake(adapter, text="card done", source=source)
    exc = caught.value
    assert exc.field == "no_message_handler", "the cause must be named, not left as field=None"
    assert exc.reason == "no_message_handler"
    assert exc.field in PERMANENT_REFUSAL_FIELDS, "and it must be one a producer may bound"


@pytest.mark.asyncio
async def test_a_store_proven_refusal_reaches_the_wake_caller(tmp_path, monkeypatch):
    """``receipt_missing`` is raised, not suppressed into a bare "not accepted"."""
    from gateway import session_authorities, session_local_recovery
    from gateway.session_automation import admit_route_wake

    refusal = RuntimeStoreError("storage_unavailable", field="receipt_missing",
                                detail=f"no receipt in {tmp_path / 'state.db'}")

    monkeypatch.setattr(session_local_recovery, "restore_completion_route",
                        lambda runner, key: refusal)
    monkeypatch.setattr(session_authorities, "active_authority", lambda runner: object())

    class Runner:
        def _session_key_for_source(self, source):
            return "agent:main:local:dm:local-1"

    source = type("S", (), {"platform": Platform.LOCAL, "chat_id": "local-1", "user_id": None})()

    with pytest.raises(RuntimeStoreError) as caught:
        await admit_route_wake(Runner(), None, source, "card done", "kanban-wake")
    assert caught.value.field == "receipt_missing", (
        "a store-proven refusal must reach the producer; swallowing it left field=None and looped"
    )


# --------------------------------------------------------------------------- #
# The notifier's own contract: ONE line, event consumed, nothing re-claimed next tick.
# --------------------------------------------------------------------------- #

class _RefusingAdapter:
    """Push adapter whose wake injection refuses (``refusal``)."""

    def __init__(self, refusal):
        self.sent, self.handled, self.refusal = [], [], refusal
        self._message_handler = object()  # a handler exists: the refusal is the store's, not ours

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    async def handle_message(self, event):
        self.handled.append(event)
        raise self.refusal


def _notifier_runner(adapter, platform=Platform.TELEGRAM):
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {platform: adapter}
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()
    return runner


def _one_tick(monkeypatch, runner):
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(runner._kanban_notifier_watcher(interval=1))


def _subscribed_task(tmp_path, monkeypatch, *, platform="telegram"):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / f"perm-wake-{platform}.db"))
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="permanent refusal", assignee="worker",
                             session_id="agent:main:telegram:dm:chat-1")
        kbn.add_notify_sub(conn, task_id=tid, platform=platform, chat_id="chat-1",
                           chat_type="dm", delivery_mode="notify+wake")
        kb.complete_task(conn, tid, summary="done")
        return tid
    finally:
        conn.close()


def _claim_state(tid):
    """(subscription count, stored cursor) — a consumed event has a raised cursor."""
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        return len(subs), (subs[0].get("last_event_id") if subs else None)
    finally:
        conn.close()


def _refused_lines(caplog_text):
    return [line for line in caplog_text.splitlines() if "wake refused for" in line]


def test_a_store_proven_refusal_logs_one_line_and_never_repeats(tmp_path, monkeypatch, caplog):
    """RED before the fix: the refusal arrived as ``field=None``, the tick rewound and repeated."""
    tid = _subscribed_task(tmp_path, monkeypatch)
    adapter = _RefusingAdapter(WakeNotAccepted(
        "storage_unavailable", reason="storage_unavailable", field="receipt_missing",
        detail=f"no receipt in {tmp_path / 'state.db'}"))
    runner = _notifier_runner(adapter)

    with caplog.at_level(logging.INFO, logger="gateway.kanban_watchers_notifier"):
        _one_tick(monkeypatch, runner)
        first_tick_lines = _refused_lines(caplog.text)
        count_after_first, cursor_after_first = _claim_state(tid)
        caplog.clear()
        runner._running = True
        _one_tick(monkeypatch, runner)

    assert len(adapter.handled) == 1, "the wake is attempted once per claimed event"
    assert len(first_tick_lines) == 1, (
        f"exactly one 'wake refused' line per refusal, got {len(first_tick_lines)}: {first_tick_lines}"
    )
    assert "field=receipt_missing" in first_tick_lines[0], "the line must name the check that refused"
    assert cursor_after_first is not None, "the event is consumed (cursor advanced), not rewound"
    assert _refused_lines(caplog.text) == [], (
        "the next tick must not repeat the refusal: the event was already consumed"
    )
    assert count_after_first == 1, "the subscription itself survives — a later event must still reach it"
    assert _claim_state(tid)[1] == cursor_after_first, "the cursor stays put: nothing was re-claimed"


def test_a_local_subscription_with_no_handler_is_bounded_the_same_way(tmp_path, monkeypatch, caplog):
    """The live card: ``platform=local``, whose adapter can never admit a wake at all."""
    tid = _subscribed_task(tmp_path, monkeypatch, platform="local")
    adapter = _RefusingAdapter(WakeNotAccepted(
        "internal wake not accepted by adapter: no inbound message handler",
        reason="no_message_handler", field="no_message_handler", detail="Local"))
    runner = _notifier_runner(adapter, platform=Platform.LOCAL)

    with caplog.at_level(logging.INFO, logger="gateway.kanban_watchers_notifier"):
        _one_tick(monkeypatch, runner)
        first = _refused_lines(caplog.text)
        _, cursor = _claim_state(tid)
        caplog.clear()
        runner._running = True
        _one_tick(monkeypatch, runner)

    assert len(first) == 1 and "no_message_handler" in first[0]
    assert _refused_lines(caplog.text) == [], "no repeat on the next tick"
    assert cursor is not None


def test_transient_refusal_still_rewinds_and_retries(tmp_path, monkeypatch, caplog):
    """The bound is only for proof: a draining/queue-full refusal keeps its durable retry."""
    tid = _subscribed_task(tmp_path, monkeypatch)
    adapter = _RefusingAdapter(WakeNotAccepted("gateway is draining", reason="runtime_draining"))
    runner = _notifier_runner(adapter)

    with caplog.at_level(logging.INFO, logger="gateway.kanban_watchers_notifier"):
        _one_tick(monkeypatch, runner)

    assert _refused_lines(caplog.text) == [], "a transient refusal is not a permanent one"
    assert runner._kanban_sub_fail_counts == {}, "and it takes no failure budget"
    assert _claim_state(tid)[0] == 1, "the subscription survives"

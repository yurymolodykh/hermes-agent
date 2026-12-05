"""Tests for the durable spool that keeps watch notifications refused with ``runtime_draining``
from being lost when the draining gateway process exits.

A refusal during the shutdown/drain window requeues the event only into the in-memory
``completion_queue``, which dies with the process. The spool (``<hermes_home>
/.watch-notifications-pending.json``) records it durably so a restarted gateway re-injects it
(or the outstanding record stays visible to a watcher) instead of silently dropping the alert
(t_1a9d2d5a).
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import GatewayConfig, Platform
from gateway.run import GatewayRunner
from gateway import run_notifications as rn


def _watch_event(session_id="proc_watch", event_id="evt-1"):
    return {
        "type": "watch_match",
        "session_id": session_id,
        "session_key": "agent:main:telegram:dm:123:42",
        "pattern": "READY",
        "command": "build",
        "output": "READY\n",
        "event_id": event_id,
        "platform": "telegram",
        "chat_id": "123",
        "thread_id": "42",
    }


def _build_runner(monkeypatch, tmp_path) -> GatewayRunner:
    import gateway.run as gateway_run
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    runner = GatewayRunner(GatewayConfig())
    runner.adapters[Platform.TELEGRAM] = SimpleNamespace(send=AsyncMock(), handle_message=AsyncMock())
    return runner



# ---------------------------------------------------------------------------
# Spool-key stability
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fields", [
    {"type": "watch_match", "session_id": "p", "event_id": "e1"},
    {"type": "watch_disabled", "session_id": "p", "event_id": "e9"},
    {"type": "heartbeat", "session_id": "p", "event_id": "h2"},
    {"type": "completion", "session_id": "p", "started_at": 123.0},
])
def test_watch_spool_key_is_stable_and_deterministic(fields):
    a = rn._watch_spool_key({**fields})
    b = rn._watch_spool_key({**fields})
    assert a and a == b
    # routing fields never change the identity key (only producer-stable fields do)
    assert rn._watch_spool_key({**fields}) == rn._watch_spool_key({**fields, "chat_id": "999"})


def test_watch_spool_key_empty_when_no_stable_identity():
    assert rn._watch_spool_key({"type": "watch_match", "session_id": "p"}) == ""
    assert rn._watch_spool_key({}) == ""


# ---------------------------------------------------------------------------
# Spool defer / discard / replay round-trip (pure helpers)
# ---------------------------------------------------------------------------

def test_defer_discard_replay_round_trip(tmp_path):
    import queue as _queue
    evt = _watch_event()
    key = rn._watch_spool_key(evt)
    spool = tmp_path / rn._WATCH_PENDING_FILENAME

    assert not spool.exists()

    rn._defer_pending_watch_notification(evt, hermes_home=tmp_path)
    assert spool.exists()
    assert json.loads(spool.read_text(encoding="utf-8-sig"))[key]["session_id"] == "proc_watch"

    # Re-deferring the same event (a retry that is refused again) is idempotent: one row.
    rn._defer_pending_watch_notification(_watch_event(), hermes_home=tmp_path)
    rows = json.loads(spool.read_text(encoding="utf-8-sig"))
    assert len(rows) == 1

    # Replay survives a restart: re-queues the deferred event into a fresh queue.
    q = _queue.Queue()
    assert rn._replay_pending_watch_notifications(q, hermes_home=tmp_path) == 1
    assert q.get_nowait()["session_id"] == "proc_watch"

    # Delivery clears the outstanding row (spool gone when empty).
    rn._discard_pending_watch_notification(evt, hermes_home=tmp_path)
    assert not spool.exists()
    assert rn._replay_pending_watch_notifications(_queue.Queue(), hermes_home=tmp_path) == 0


def test_replay_empty_spool_returns_zero(tmp_path):
    import queue as _queue
    assert rn._replay_pending_watch_notifications(_queue.Queue(), hermes_home=tmp_path) == 0


def test_spool_survives_two_distinct_events(tmp_path):
    rn._defer_pending_watch_notification(_watch_event(event_id="e1"), hermes_home=tmp_path)
    rn._defer_pending_watch_notification(_watch_event(event_id="e2"), hermes_home=tmp_path)
    data = json.loads((tmp_path / rn._WATCH_PENDING_FILENAME).read_text(encoding="utf-8-sig"))
    assert len(data) == 2


# ---------------------------------------------------------------------------
# Integration: _inject_watch_notification refuses with runtime_draining
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_runtime_draining_refusal_is_deferred_to_spool(monkeypatch, tmp_path):
    import gateway.run as gateway_run
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    from hermes_state_runtime import RuntimeStoreError

    runner = _build_runner(monkeypatch, tmp_path)
    monkeypatch.setattr("gateway.session_authorities.active_authority", lambda _self: object())
    # Force admission to refuse with runtime_draining (the shutdown/drain window).
    async def _refuse(*_a, **_kw):
        raise RuntimeStoreError("runtime_draining", field="profile", detail="gateway is draining")
    monkeypatch.setattr("gateway.session_automation.admit_process_notice", _refuse)
    # Not a pinned-gone session — so the refusal is transient and deferrable.
    monkeypatch.setattr(runner, "_watch_pin_gone", AsyncMock(return_value=False))

    evt = _watch_event()
    result = await runner._inject_watch_notification("READY", evt)
    assert result is False

    spool = tmp_path / rn._WATCH_PENDING_FILENAME
    assert spool.exists(), "runtime_draining refusal must leave a durable undelivered record"
    data = json.loads(spool.read_text(encoding="utf-8-sig"))
    assert rn._watch_spool_key(evt) in data


@pytest.mark.asyncio
async def test_runtime_draining_refusal_record_cleared_on_delivery(monkeypatch, tmp_path):
    import gateway.run as gateway_run
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    from hermes_state_runtime import RuntimeStoreError

    runner = _build_runner(monkeypatch, tmp_path)
    monkeypatch.setattr("gateway.session_authorities.active_authority", lambda _self: object())
    spool = tmp_path / rn._WATCH_PENDING_FILENAME

    # First: drain-window refusal records the event durably.
    async def _refuse(*_a, **_kw):
        raise RuntimeStoreError("runtime_draining", field="profile", detail="gateway is draining")
    monkeypatch.setattr("gateway.session_automation.admit_process_notice", _refuse)
    monkeypatch.setattr(runner, "_watch_pin_gone", AsyncMock(return_value=False))
    await runner._inject_watch_notification("READY", _watch_event())
    assert spool.exists()

    # Then the gateway is back up: admission accepts, the record is cleared.
    async def _accept(*_a, **_kw):
        return None
    monkeypatch.setattr("gateway.session_automation.admit_process_notice", _accept)
    monkeypatch.setattr(runner, "_watch_pin_gone", AsyncMock(return_value=False))
    delivered = await runner._inject_watch_notification("READY", _watch_event())
    assert delivered is True
    assert not spool.exists(), "a delivered notification is no longer an outstanding undelivered record"


@pytest.mark.asyncio
async def test_non_drain_refusal_is_not_spooled(monkeypatch, tmp_path):
    """A transient (non-draining) refusal still requeues in memory and must NOT write a spool row."""
    import gateway.run as gateway_run
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    from hermes_state_runtime import RuntimeStoreError

    runner = _build_runner(monkeypatch, tmp_path)
    monkeypatch.setattr("gateway.session_authorities.active_authority", lambda _self: object())
    async def _refuse(*_a, **_kw):
        raise RuntimeStoreError("queue_full", field="profile", detail="owner FIFO full")
    monkeypatch.setattr("gateway.session_automation.admit_process_notice", _refuse)
    monkeypatch.setattr(runner, "_watch_pin_gone", AsyncMock(return_value=False))

    spool = tmp_path / rn._WATCH_PENDING_FILENAME
    result = await runner._inject_watch_notification("READY", _watch_event())
    assert result is False
    assert not spool.exists(), "only drain-window refusals are deferred durably"

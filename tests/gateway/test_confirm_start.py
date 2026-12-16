"""Confirm-start replica + TTFT metrics (card t_2596a262).

Exercises the *behavior* of ``gateway.turn_confirm_start`` directly: policy
resolution, interactive-turn gating, and the replica/first-token race.  No gateway
process, no network, no ``stream=True``.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest

# Card worktree: the root tests/conftest.py resolves PROJECT_ROOT to the parent checkout
# and imports `gateway` from there, so a NEW sibling module exists only in this worktree.
# Load the module under test by its file path instead of fighting the package shadow.
_ROOT = Path(__file__).resolve().parent.parent.parent
_spec = importlib.util.spec_from_file_location(
    "gateway.turn_confirm_start", str(_ROOT / "gateway" / "turn_confirm_start.py"))
assert _spec is not None and _spec.loader is not None
_confirm_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_confirm_mod)
DEFAULT_DELAY_MS = _confirm_mod.DEFAULT_DELAY_MS
StartConfirmation = _confirm_mod.StartConfirmation
interactive_human_turn = _confirm_mod.interactive_human_turn
resolve_confirm_start_policy = _confirm_mod.resolve_confirm_start_policy


# --------------------------------------------------------------------------- helpers


class _FakeAdapter:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, content, metadata=None):
        self.sent.append(content)
        return {"success": True, "message_id": "m1"}


class _Scheduler:
    """Sync runner: executes the coro on a short-lived loop and returns a done future."""

    def __init__(self):
        self.calls = []
        self.done = threading.Event()

    def __call__(self, coro, log_message):
        import asyncio

        fut = Future()
        try:
            fut.set_result(asyncio.run(coro))
        except Exception as exc:  # pragma: no cover - only on unexpected send errors
            fut.set_exception(exc)
        self.calls.append(log_message)
        self.done.set()
        return fut


def _source(platform="telegram", **kw):
    fields = {"platform": SimpleNamespace(value=platform), "chat_id": "c1", "is_bot": False}
    fields.update(kw)
    return SimpleNamespace(**fields)


def make_ctx(**overrides):
    """A minimal TurnContext-shaped object with the attributes the module reads."""
    obj = SimpleNamespace(
        source=_source(),
        session_key="sess-1",
        scheduled_heartbeat=False,
        mute_notification_reply=False,
        _status_thread_metadata=None,
    )
    for key, value in overrides.items():
        setattr(obj, key, value)
    return obj


def make_confirm(ctx, **kw):
    adapter = _FakeAdapter()
    scheduler = _Scheduler()
    confirm = StartConfirmation(
        adapter=adapter,
        chat_id=getattr(ctx.source, "chat_id", ""),
        session=ctx.session_key,
        source="telegram",
        mode=kw.pop("mode", "auto"),
        delay_ms=kw.pop("delay_ms", DEFAULT_DELAY_MS),
        interactive=kw.pop("interactive", True),
        schedule=scheduler,
        metadata=getattr(ctx, "_status_thread_metadata", None),
    )
    confirm.arm()
    return confirm, adapter, scheduler


# ----------------------------------------------------------------- policy resolution


def test_policy_defaults():
    assert resolve_confirm_start_policy({}) == ("auto", DEFAULT_DELAY_MS)


def test_policy_reads_gateway_block():
    cfg = {"gateway": {"confirm_start": "on", "confirm_start_delay_ms": 5000}}
    assert resolve_confirm_start_policy(cfg) == ("on", 5000)


def test_policy_off_passthrough_and_bad_delay():
    assert resolve_confirm_start_policy({"gateway": {"confirm_start": "off"}})[0] == "off"
    # A malformed/negative delay collapses to the default, never disables safety.
    assert resolve_confirm_start_policy({"gateway": {"confirm_start_delay_ms": -3}})[1] == DEFAULT_DELAY_MS
    assert resolve_confirm_start_policy({"gateway": {"confirm_start": "bogus"}})[0] == "auto"


# ------------------------------------------------------------- interactive gating


def test_interactive_human_turn():
    assert interactive_human_turn(make_ctx()) is True
    assert interactive_human_turn(make_ctx(scheduled_heartbeat=True)) is False
    assert interactive_human_turn(make_ctx(mute_notification_reply=True)) is False

    webhook = make_ctx()
    webhook.source = _source("webhook")
    assert interactive_human_turn(webhook) is False
    bot = make_ctx()
    bot.source = _source("telegram", is_bot=True)
    assert interactive_human_turn(bot) is False


# ---------------------------------------------------- replica + first-token race


def test_auto_interactive_delayed_first_token_sends_replica(caplog):
    """auto + interactive + first token later than the delay -> replica + first_ack, then first_token."""
    caplog.set_level(logging.INFO, logger="gateway.confirm_start")
    ctx = make_ctx()
    confirm, adapter, scheduler = make_confirm(ctx, mode="auto", delay_ms=50)
    assert scheduler.done.wait(5.0), "replica was not sent within 5s"
    assert len(adapter.sent) == 1
    assert adapter.sent[0]  # deterministic non-empty replica text
    ack_msgs = [r.message for r in caplog.records if "first_ack" in r.message]
    assert ack_msgs, "expected a [latency] first_ack log"
    assert "session=sess-1" in ack_msgs[0] and "source=telegram" in ack_msgs[0]

    confirm.mark_first_token()
    token_msgs = [r.message for r in caplog.records if "first_token" in r.message]
    assert token_msgs, "expected a [latency] first_token log"
    assert "session=sess-1" in token_msgs[0] and "source=telegram" in token_msgs[0]


def test_auto_interactive_token_before_delay_no_replica():
    """auto + interactive + first token within the delay -> no replica."""
    confirm, adapter, scheduler = make_confirm(make_ctx(), mode="auto", delay_ms=500)
    confirm.mark_first_token()
    scheduler.done.wait(0.3)
    assert adapter.sent == []


def test_auto_unattended_no_replica():
    """auto + unattended (heartbeat) -> no replica even when the token is late."""
    ctx = make_ctx(scheduled_heartbeat=True)
    _confirm, adapter, scheduler = make_confirm(ctx, mode="auto", interactive=False, delay_ms=50)
    assert not scheduler.done.wait(0.5)
    assert adapter.sent == []


def test_off_never_sends():
    """off -> current behaviour: no replica ever."""
    _confirm, adapter, _scheduler = make_confirm(make_ctx(), mode="off", delay_ms=50)
    _confirm.mark_first_token()
    assert adapter.sent == []

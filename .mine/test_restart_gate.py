"""Every stop path waits in the same gate before ``stop()`` interrupts in-flight work.

The in-band restart already waited (``_await_active_work_before_restart``); the signal path
(SIGTERM / ``systemctl stop|restart``) went straight into the drain and interrupted live Kanban
turns anyway. These tests pin the gate itself and its wiring into ``stop()``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from gateway.restart_gate import (
    DEFAULT_GATE_MAX_RUNNING,
    DEFAULT_GATE_TIMEOUT,
    GATE_TEARDOWN_RESERVE_S,
    await_restart_gate,
    gate_budget,
    gate_settings,
    supervisor_stop_budget,
)


class GateRunner:
    """Minimal runner double: a mutable awaitable-work count and a stop() recorder."""

    def __init__(self, counts, *, drain=60.0, launchd=None):
        self._counts = list(counts)
        self._restart_drain_timeout = drain
        self._launchd_exit_timeout_s = launchd
        self._draining = False
        self._stop_task = None
        self.stop_calls = 0

    def _awaitable_work_count(self):
        return self._counts.pop(0) if len(self._counts) > 1 else self._counts[0]

    def _describe_active_work(self):
        return []


def test_gate_settings_read_the_live_config(monkeypatch):
    cfg = {"kanban": {"restart_gate_max_running": 2, "restart_gate_timeout": 300,
                      "restart_gate_poll_interval": 90}}
    settings = gate_settings(cfg)
    assert settings == {"max_running": 2, "timeout": 300.0, "poll_interval": 5.0}  # poll capped at 5s


def test_gate_settings_fall_back_to_defaults_on_garbage():
    assert gate_settings({"kanban": {"restart_gate_max_running": "nonsense"}}) == {
        "max_running": DEFAULT_GATE_MAX_RUNNING, "timeout": DEFAULT_GATE_TIMEOUT, "poll_interval": 5.0}
    assert gate_settings({}) == {
        "max_running": DEFAULT_GATE_MAX_RUNNING, "timeout": DEFAULT_GATE_TIMEOUT, "poll_interval": 5.0}


def test_gate_budget_is_capped_by_the_supervisor_stop_window():
    settings = {"max_running": 1, "timeout": 1800.0, "poll_interval": 0.1}
    runner = GateRunner([0], drain=60.0, launchd=120.0)
    assert supervisor_stop_budget(runner) == 120.0
    assert gate_budget(settings, runner, 60.0) == 120.0 - GATE_TEARDOWN_RESERVE_S - 60.0
    # No supervisor budget known (bare shell start) leaves the configured fuse in charge.
    assert gate_budget(settings, GateRunner([0]), 60.0) == 1800.0


@pytest.mark.asyncio
async def test_gate_waits_for_a_live_turn_and_pauses_dispatch(monkeypatch):
    """One running turn: the gate refuses new turns, then leaves once the turn ends."""
    from gateway import run as run_mod

    pending = [1, 1, 0]
    runner = GateRunner(pending, drain=0.0)
    awakened = []

    async def fake_sleep(_seconds):
        awakened.append(True)
        if len(awakened) > 50:  # never hang the suite
            raise AssertionError("gate did not settle")

    monkeypatch.setattr(run_mod, "_load_gateway_config", lambda: {"kanban": {
        "restart_gate_max_running": 1, "restart_gate_timeout": 30, "restart_gate_poll_interval": 0.01}})
    monkeypatch.setattr("gateway.restart_gate.asyncio.sleep", fake_sleep)

    assert await await_restart_gate(runner, "stop") is True
    assert runner._draining is True, "the gate must pause dispatch, or running can never fall"
    assert awakened, "the gate must re-read the count instead of returning at once"


@pytest.mark.asyncio
async def test_gate_returns_immediately_when_nothing_is_running(monkeypatch):
    runner = GateRunner([0])
    assert await await_restart_gate(runner, "stop") is True
    assert runner._draining is False, "an idle stop must not be turned into a draining window"


@pytest.mark.asyncio
async def test_gate_gives_up_at_its_cap_instead_of_hanging_the_stop(monkeypatch):
    from gateway import run as run_mod

    runner = GateRunner([3], drain=0.0)
    monkeypatch.setattr(run_mod, "_load_gateway_config", lambda: {"kanban": {
        "restart_gate_max_running": 1, "restart_gate_timeout": 0.05, "restart_gate_poll_interval": 0.01}})
    monkeypatch.setattr("gateway.restart_gate.asyncio.sleep", _instant_sleep)

    assert await await_restart_gate(runner, "stop") is False


async def _instant_sleep(_seconds):
    return None


@pytest.mark.asyncio
async def test_stop_waits_in_the_gate_before_teardown(monkeypatch):
    """The signal path (no in-band wait) must not reach ``_stop_impl`` while a turn is live."""
    from gateway import run_shutdown
    from gateway.run import GatewayRunner

    order = []
    runner = GateRunner([1, 1, 1, 0], drain=0.0)

    async def fake_gate(r, reason):
        order.append(f"gate:{reason}")
        return await await_restart_gate(r, reason)

    async def fake_stop_impl(_self):
        order.append("stop_impl")

    monkeypatch.setattr("gateway.restart_gate.await_restart_gate", fake_gate, raising=False)
    monkeypatch.setattr(GatewayRunner, "_stop_impl", fake_stop_impl, raising=False)
    runner._stop_loop_liveness_guards = lambda: None

    await GatewayRunner.stop(runner)
    assert order == ["gate:stop", "stop_impl"]
    assert runner.stop_calls == 0

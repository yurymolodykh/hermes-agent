"""26.12.2026: a PLANNED stop whose drain outran the 180s watchdog came out as a crash.

Nightly 05:30 caps ``kanban.restart_gate_timeout`` to 60s (``NIGHTLY_GATE_CAP_S``, ops/bin/
nightly-restart.py), so the shutdown watchdog is 60 drain + 60 gate + 60 grace = 180s. The gate
clamp subtracted only ``_GATE_TAIL_RESERVE_S`` (10s) and let the gate wait 170s, leaving the drain
10s of its 60; the watchdog fired at 180s, ``os._exit(1)``'d a planned (drain-marker) stop, systemd
booked ``status=1/FAILURE`` and ``code-activation-gate --check-start`` read the restart as an
unclaimed emergency.

Two contracts here:
  * the gate ceiling plus the drain reserve never exceeds the watchdog leash, and the reserve is
    the real drain budget (≥ 60s), not the 10s tail guess;
  * the watchdog's exit code is 0 for a planned stop (drain marker / in-band restart) and 1 for a
    bare unplanned SIGTERM, as before.
"""
from __future__ import annotations

import time

import pytest

import gateway.run as gw_mod
import gateway.run_shutdown as rs_mod
import gateway.run_shutdown_kanban_gate as gate_mod
from gateway.restart import RestartGateSettings
from gateway.shutdown_watchdog import resolve_shutdown_watchdog_delay
from tests.gateway.test_shutdown_executor_quiesce import _FakeGateway


class _GateGateway(_FakeGateway, gate_mod.GatewayKanbanRunningGateMixin):
    _announce_termination = gw_mod.GatewayShutdownMixin._announce_termination
    _termination_initiator = gw_mod.GatewayShutdownMixin._termination_initiator
    _kanban_gate_ceiling_s = gate_mod.GatewayKanbanRunningGateMixin._kanban_gate_ceiling_s

    def __init__(self, events):
        super().__init__(events)
        self._stop_requested_by_signal = False
        self._external_drain_active = False
        self._termination_announced = False
        self._restart_command_source = None
        self._restart_drain_timeout = 60.0


def _ctx():
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()
    return ctx


@pytest.fixture()
def ceiling_env(monkeypatch):
    """A 180s watchdog (drain 60 + gate 60 + grace 60), as the nightly cap produces."""
    monkeypatch.setattr(gate_mod, "_owner_wait_ceiling_s", lambda self_, poll: None)
    monkeypatch.setattr(gate_mod, "_owner_silence_budget_s", lambda: None)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr(rs_mod, "_effective_watchdog_leash", lambda runner: 180.0)
    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(max_running=1, timeout_s=420.0, poll_interval_s=0.01),
    )


def test_gate_ceiling_leaves_the_full_drain_budget_under_the_watchdog(ceiling_env):
    gw = _GateGateway([])
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, _ctx())

    drain = gate_mod._drain_budget_s(gw)
    assert drain == 60.0, "the drain budget is read from the runner, not assumed"
    assert configured == 420.0
    # 180s watchdog - 60s drain - 10s tail = 110s for the gate; the old clamp gave 170s and left
    # the drain 10s of its 60.
    assert ceiling <= 180.0 - drain - gate_mod._GATE_TAIL_RESERVE_S
    assert ceiling == pytest.approx(110.0, abs=0.5)
    assert ceiling + drain + gate_mod._GATE_TAIL_RESERVE_S <= 180.0


def test_gate_reserve_is_the_drain_budget_not_the_ten_second_tail():
    gw = _GateGateway([])
    assert gate_mod._gate_leash_reserve_s(gw) == 60.0 + gate_mod._GATE_TAIL_RESERVE_S
    assert gate_mod._gate_leash_reserve_s(gw) >= 60.0, "the drain reserve never shrinks to the 10s tail"


def test_watchdog_leash_covers_gate_plus_drain_plus_grace():
    """The shipped arithmetic the 26.12 incident violated (gate 60 + drain 60 + grace 60 = 180)."""
    leash = resolve_shutdown_watchdog_delay(60.0 + 60.0)
    assert leash == 180.0
    assert leash >= 60.0 + 60.0, "watchdog must outlast gate + drain"
    # and with the fixed clamp the gate ceiling fits inside the same leash with the drain
    gw = _GateGateway([])
    assert gate_mod._gate_leash_reserve_s(gw) + 60.0 <= leash


@pytest.mark.asyncio
async def test_planned_stop_watchdog_exits_zero(monkeypatch):
    """A drain marker makes the stop planned: the watchdog must not report a failure code."""
    gw = _GateGateway([])
    gw._external_drain_active = True
    assert gate_mod.shutdown_watchdog_exit_code(gw) == 0

    # the in-band restart request is the second planned signal
    gw2 = _GateGateway([])
    gw2._restart_requested = True
    assert gate_mod.shutdown_watchdog_exit_code(gw2) == 0

    # the live marker on disk (drain_requested) is read too
    gw3 = _GateGateway([])
    monkeypatch.setattr("gateway.drain_control.drain_requested", lambda **_: True)
    assert gate_mod.shutdown_watchdog_exit_code(gw3) == 0


def test_unplanned_stop_watchdog_still_exits_one(monkeypatch):
    gw = _GateGateway([])
    monkeypatch.setattr("gateway.drain_control.drain_requested", lambda **_: False)
    assert gate_mod.shutdown_watchdog_exit_code(gw) == 1


def test_stop_impl_arms_the_watchdog_with_the_planned_code(monkeypatch):
    """The seam ``_stop_impl`` calls: exit_code is resolved per stop, not hardcoded 1."""
    import asyncio

    seen: dict = {}

    def fake_arm(delay, *, done_event=None, snapshot_fn=None, exit_code=1):
        seen["exit_code"] = exit_code
        return done_event

    import gateway.run_shutdown as rs
    monkeypatch.setattr(rs, "arm_shutdown_watchdog", fake_arm)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    # the gate double needs scripted counts and a recording pause
    monkeypatch.setattr(_GateGateway, "_kanban_running_count", lambda self: 0)
    monkeypatch.setattr(_GateGateway, "_awaitable_turn_count", lambda self: 0)
    monkeypatch.setattr("gateway.restart.engage_restart_gate", lambda **kw: None)
    monkeypatch.setattr("gateway.restart.disengage_restart_gate", lambda **kw: True)
    monkeypatch.setattr("gateway.restart.restart_gate_paused", lambda: True)

    gw = _GateGateway([])
    gw._external_drain_active = True
    gw._restart_drain_timeout = 0.01
    try:
        asyncio.run(gw_mod.GatewayRunner.stop(gw))
    finally:
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "x", prepend=False)
    assert seen.get("exit_code") == 0, f"planned stop must arm the watchdog with 0, got {seen}"

    # unplanned: the same seam keeps the failure code so systemd revives the gateway
    seen.clear()
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr("gateway.drain_control.drain_requested", lambda **_: False)
    gw2 = _GateGateway([])
    gw2._restart_drain_timeout = 0.01
    try:
        asyncio.run(gw_mod.GatewayRunner.stop(gw2))
    finally:
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "x", prepend=False)
    assert seen.get("exit_code") == 1, f"unplanned stop must keep 1, got {seen}"


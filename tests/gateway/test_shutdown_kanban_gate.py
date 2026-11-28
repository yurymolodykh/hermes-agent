"""Kanban running-gate phase in ``_stop_impl``: the drain waits for ``running`` to fall.

The gateway pauses NEW kanban dispatch before it drains (parent card ``t_d0beb9c2`` built the pause
state), then waits until the ``running`` count is at or under ``kanban.restart_gate_max_running``.
These tests drive ``_stop_impl`` itself through a bare double (the same shape
``tests/gateway/test_shutdown_executor_quiesce.py`` uses) and prove:

* the drain is NOT called while the gate is waiting, and the count sequence 3 → 2 → 1 opens it;
* the gate runs on EVERY stop path — planned SIGTERM, unplanned SIGTERM and in-band restart;
* dispatch is paused for the whole wait and released afterwards;
* the ``kanban.restart_gate_timeout`` ceiling ends the wait and the ordinary drain still runs;
* a running count that never falls is waited out, never hard-interrupted before the ceiling.

The DB probe is replaced by a scripted count: these are contract tests for the phase ordering, not
SQLite tests (``tests/hermes_cli/test_kanban_restart_gate.py`` covers the real counts).
"""
from __future__ import annotations

import asyncio

import pytest

import gateway.run as gw_mod
from gateway import run_shutdown_kanban_gate as gate_mod


class _RecordingGateway(gate_mod.GatewayKanbanRunningGateMixin):
    """Minimal stop-path double: records the phase order, no real adapters/agents."""

    def __init__(self, events):
        self.events = events
        self._running = True
        self._draining = False
        self._restart_requested = False
        self._restart_detached = False
        self._restart_via_service = False
        self._stop_task = None
        self._restart_drain_timeout = 0.0
        self._launchd_exit_timeout_s = None
        self._stop_requested_by_signal = False
        self._running_agents = {}
        self._running_agents_ts = {}
        self._pending_messages = {}
        self._pending_approvals = {}
        self._background_tasks = set()
        self.adapters = {}
        self._shutdown_event = asyncio.Event()
        self._exit_code = None

    # -- counters the stop phases consult ---------------------------------
    def _running_agent_count(self):
        return 0

    def _active_cron_job_count(self):
        return 0

    def _running_cron_job_count(self):
        return 0

    def _active_api_run_count(self):
        return 0

    def _active_api_worker_count(self):
        return 0

    _api_server_hook = gw_mod.GatewayShutdownMixin._api_server_hook
    _mark_api_runs_shutdown_requested = gw_mod.GatewayShutdownMixin._mark_api_runs_shutdown_requested
    _active_deferred_agent_worker_count = gw_mod.GatewayShutdownMixin._active_deferred_agent_worker_count
    _update_runtime_status = lambda self, *a, **k: None
    _clear_plugin_message_injector = lambda self: None
    _termination_initiator = lambda self: "test"
    _announce_termination = lambda self, initiator, reason: None

    async def _cancel_secondary_profile_reconnect_tasks(self):
        return None

    async def _notify_active_sessions_of_shutdown(self):
        self.events.append("notify")

    async def _stop_drain_active_work(self, timeout, ctx):
        self.events.append("drain")
        return None

    async def _stop_finalize_agents_and_adapters(self, ctx):
        self.events.append("finalize")

    async def _stop_release_runtime_state(self, ctx):
        self.events.append("release")

    def _stop_quiesce_and_close_session_dbs(self, timeout, ctx):
        self.events.append("close")

    async def _stop_persist_exit_state(self, ctx):
        self.events.append("persist")


@pytest.fixture()
def gate_env(monkeypatch):
    """Scripted running counts + a recording pause, on a temp HERMES_HOME."""
    state = {"counts": [3], "paused": False, "engaged": 0, "disengaged": 0, "probes": 0}

    def _next_count():
        state["probes"] += 1
        counts = state["counts"]
        return counts.pop(0) if len(counts) > 1 else counts[0]

    def _engage(*, reason="restart", home=None):
        state["engaged"] += 1
        state["paused"] = True

    def _disengage(*, home=None):
        state["disengaged"] += 1
        state["paused"] = False
        return True

    monkeypatch.setattr(gate_mod, "running_task_count_all_boards", _next_count)
    monkeypatch.setattr("gateway.restart.engage_restart_gate", _engage)
    monkeypatch.setattr("gateway.restart.disengage_restart_gate", _disengage)
    monkeypatch.setattr("gateway.restart.restart_gate_paused", lambda home=None: state["paused"])
    # The gate re-reads the ceiling through the same settings object the phase resolves.
    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: _settings(state),
    )
    state["settings"] = {"max_running": 1, "timeout_s": 30.0, "poll_interval_s": 0.01}
    return state


def _settings(state):
    from gateway.restart import RestartGateSettings

    s = state["settings"]
    return RestartGateSettings(
        max_running=s["max_running"], timeout_s=s["timeout_s"], poll_interval_s=s["poll_interval_s"],
    )


# ─── the core contract: no drain while the gate waits ───

@pytest.mark.asyncio
async def test_gate_waits_for_three_two_one_and_the_drain_runs_only_after(gate_env):
    """running 3 → 2 → 1: the drain is not called until the count is at or under max_running."""
    gate_env["counts"] = [3, 2, 1]
    gw = _RecordingGateway([])
    order = []
    probe_at_pause = []

    async def _drain(timeout, ctx):
        order.append(("drain", gate_env["probes"]))

    # The probe itself asserts dispatch is still paused while the gate is counting.
    real_next = gate_mod.running_task_count_all_boards

    def _next_count():
        probe_at_pause.append(gate_env["paused"])
        return real_next()

    import gateway.run_shutdown_kanban_gate as gm

    gm.running_task_count_all_boards = _next_count
    try:
        gw._stop_drain_active_work = _drain  # type: ignore[assignment]
        await gw_mod.GatewayRunner.stop(gw)
    finally:
        gm.running_task_count_all_boards = real_next

    assert order and order[0][0] == "drain"
    # drain happened only once the count had fallen to 1, i.e. after all three probes
    assert order[0][1] == 3, f"drain started before the count fell: probes={order}"
    assert gate_env["probes"] == 3
    assert all(probe_at_pause), "dispatch was not paused while the gate was waiting"
    assert gate_env["engaged"] >= 1 and gate_env["disengaged"] >= 1
    assert gate_env["paused"] is False, "the gate left dispatch paused after the stop"


@pytest.mark.asyncio
async def test_gate_opens_immediately_when_already_idle(gate_env):
    """A board already at or under max_running costs one probe and no wait."""
    gate_env["counts"] = [0]
    gw = _RecordingGateway([])
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["probes"] == 1
    assert gate_env["paused"] is False


@pytest.mark.asyncio
async def test_timeout_ceiling_ends_the_wait_and_the_drain_still_runs(gate_env):
    """A count that never falls is waited out to the ceiling, then the ordinary drain runs."""
    gate_env["counts"] = [5]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 0.05, "poll_interval_s": 0.01}
    gw = _RecordingGateway([])
    events = []
    gw.events = events

    await gw_mod.GatewayRunner.stop(gw)

    assert "drain" in events, "the timeout path must still reach the drain"
    assert gate_env["probes"] > 1, "the gate must poll, not give up after one read"
    assert gate_env["paused"] is False


@pytest.mark.asyncio
async def test_zero_timeout_reads_the_count_once_and_proceeds(gate_env):
    """``kanban.restart_gate_timeout=0`` is the documented disable: one read, no wait."""
    gate_env["counts"] = [7]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 0.0, "poll_interval_s": 0.01}
    gw = _RecordingGateway([])
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["probes"] == 1


# ─── entry points: every stop path goes through the gate ───

@pytest.mark.asyncio
async def test_planned_sigterm_stop_runs_the_gate(gate_env):
    gate_env["counts"] = [2, 1]
    gw = _RecordingGateway([])
    gw._stop_requested_by_signal = True
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["engaged"] == 1


@pytest.mark.asyncio
async def test_unplanned_sigterm_stop_runs_the_gate(gate_env):
    gate_env["counts"] = [2, 1]
    gw = _RecordingGateway([])
    gw._stop_requested_by_signal = True
    gw._restart_requested = False
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["engaged"] == 1


@pytest.mark.asyncio
async def test_in_band_restart_runs_the_gate(gate_env):
    """An in-band restart (``/restart`` after the turn) enters the same stop path."""
    gate_env["counts"] = [2, 1]
    gw = _RecordingGateway([])
    await gw_mod.GatewayRunner.stop(gw, restart=True)
    assert gate_env["engaged"] == 1
    assert gw._restart_requested is True


# ─── the ceiling never outlives the shutdown watchdog ───

@pytest.mark.asyncio
async def test_ceiling_is_clamped_under_the_watchdog_leash(gate_env, monkeypatch):
    """The configured gate may not outlive the leash: past it the watchdog hard-exits mid-teardown."""
    gate_env["settings"] = {"max_running": 1, "timeout_s": 3600.0, "poll_interval_s": 0.01}
    gw = _RecordingGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = 0.0
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 40.0)
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert configured == 3600.0
    assert ceiling < configured and ceiling > 0


@pytest.mark.asyncio
async def test_gate_releases_the_pause_even_when_a_later_phase_raises(gate_env):
    """A failing teardown phase must not leave dispatch paused forever (finally, not happy path)."""
    gate_env["counts"] = [0]
    gw = _RecordingGateway([])

    async def _boom(ctx):
        raise RuntimeError("teardown exploded")

    gw._stop_finalize_agents_and_adapters = _boom  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["paused"] is False
    assert gate_env["disengaged"] >= 1

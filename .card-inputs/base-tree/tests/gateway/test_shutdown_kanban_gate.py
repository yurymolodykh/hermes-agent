"""Kanban running-gate phase in ``_stop_impl``: the drain waits for ``running`` to fall.

The gateway pauses NEW kanban dispatch before it drains (parent card ``t_d0beb9c2`` built the pause
state), then waits until the ``running`` count is at or under ``kanban.restart_gate_max_running``.
These tests drive the real ``GatewayRunner.stop`` / ``_stop_impl`` over the same minimal runner
double ``tests/gateway/test_shutdown_executor_quiesce.py`` uses, and prove:

* the drain is NOT called while the gate is waiting, and the count sequence 3 → 2 → 1 opens it;
* the gate runs on every stop path — planned SIGTERM, unplanned SIGTERM and in-band restart;
* dispatch is paused for the whole wait and released afterwards (including on a teardown raise);
* the ``kanban.restart_gate_timeout`` ceiling ends the wait and the ordinary drain still runs;
* a count that never falls is waited out, never hard-interrupted before the ceiling.

The board probe is replaced by a scripted count: these are contract tests for the phase ordering.
``tests/hermes_cli/test_kanban_restart_gate.py`` covers the real DB counts.
"""
from __future__ import annotations

import asyncio
import time

import pytest

import gateway.run as gw_mod
import gateway.run_shutdown_kanban_gate as gate_mod
from tests.gateway.test_shutdown_executor_quiesce import _FakeGateway

_STATE: dict = {}


class _GateGateway(_FakeGateway, gate_mod.GatewayKanbanRunningGateMixin):
    """The shared shutdown double, recording the drain call and the probe count at that moment."""

    # Real hooks the stop path calls: the double only omits the machinery they need.
    _announce_termination = gw_mod.GatewayShutdownMixin._announce_termination
    _termination_initiator = gw_mod.GatewayShutdownMixin._termination_initiator
    # The gate phases call themselves through ``self`` after ``_stop_impl`` dispatches through
    # ``GatewayRunner``; bind the real ones so the double exercises the production code.
    _kanban_gate_ceiling_s = gate_mod.GatewayKanbanRunningGateMixin._kanban_gate_ceiling_s

    def _kanban_running_count(self):
        _STATE["probes"] = _STATE.get("probes", 0) + 1
        counts = _STATE["counts"]
        return counts.pop(0) if len(counts) > 1 else counts[0]

    def __init__(self, events):
        super().__init__(events)
        self._stop_requested_by_signal = False
        self._termination_announced = False
        self._restart_command_source = None
        self.drain_calls = 0
        self.drain_probes_at_call = []

    async def _drain_active_agents(self, timeout, cron_timeout=None):
        self.drain_calls += 1
        self.drain_probes_at_call.append(_STATE.get("probes", -1))
        self._events.append("drain")
        return {}, False


@pytest.fixture()
def gate_env(monkeypatch):
    """Scripted running counts + a recording pause."""
    state = {"counts": [3], "paused": False, "engaged": 0, "disengaged": 0,
             "settings": {"max_running": 1, "timeout_s": 30.0, "poll_interval_s": 0.01}}
    state["probes"] = 0
    global _STATE
    _STATE = state  # one object: the double's probe counter and the test's assertions agree

    def _engage(*, reason="restart", home=None):
        state["engaged"] += 1
        state["paused"] = True

    def _disengage(*, home=None):
        state["disengaged"] += 1
        state["paused"] = False
        return True

    monkeypatch.setattr("gateway.restart.engage_restart_gate", _engage)
    monkeypatch.setattr("gateway.restart.disengage_restart_gate", _disengage)
    monkeypatch.setattr("gateway.restart.restart_gate_paused", lambda home=None: state["paused"])
    monkeypatch.setattr("gateway.restart.restart_gate_settings", lambda cfg=None: _settings(state))
    return state


def _settings(state):
    from gateway.restart import RestartGateSettings

    s = state["settings"]
    return RestartGateSettings(
        max_running=s["max_running"], timeout_s=s["timeout_s"], poll_interval_s=s["poll_interval_s"],
        turn_timeout_s=s.get("turn_timeout_s"),
    )


# ─── the core contract: no drain while the gate waits ───

@pytest.mark.asyncio
async def test_gate_waits_for_three_two_one_and_the_drain_runs_only_after(gate_env):
    """running 3 → 2 → 1: the drain is not called until the count is at or under max_running."""
    gate_env["counts"] = [3, 2, 1]
    gw = _GateGateway([])
    paused_during_probe = []
    counts_once = gw._kanban_running_count

    def _next_count():
        paused_during_probe.append(gate_env["paused"])
        return counts_once()

    gw._kanban_running_count = _next_count  # type: ignore[method-assign]
    await gw_mod.GatewayRunner.stop(gw)

    assert gw.drain_calls == 1, "the drain must run exactly once"
    assert gw.drain_probes_at_call == [3], (
        "the drain started before the count fell to 1: probes at the drain call "
        f"{gw.drain_probes_at_call} (expected 3, i.e. after the third probe)"
    )
    assert gate_env["probes"] == 3
    assert all(paused_during_probe), "dispatch was not paused while the gate was waiting"
    assert gate_env["engaged"] == 1 and gate_env["disengaged"] == 1
    assert gate_env["paused"] is False, "the gate left dispatch paused after the stop"


@pytest.mark.asyncio
async def test_live_managed_turn_holds_the_gate_with_zero_cards(gate_env):
    """The 14:04 incident shape: no card in ``running``, five live managed turns.

    A card-only gate opens at once and the drain then interrupts every one of them, which is the
    loss this gate exists to prevent. A live turn must hold the gate exactly like a card does.
    """
    gate_env["counts"] = [0]
    gw = _GateGateway([])
    turns = [3, 2, 0]

    def _turn_count():
        return turns.pop(0) if len(turns) > 1 else turns[0]

    gw._awaitable_turn_count = _turn_count  # type: ignore[method-assign]
    await gw_mod.GatewayRunner.stop(gw)

    assert gw.drain_calls == 1
    assert gate_env["probes"] == 3, "the gate must re-read until the live turns end"
    assert gate_env["engaged"] == 1 and gate_env["paused"] is False


@pytest.mark.asyncio
async def test_cards_and_turns_are_summed_not_alternatives(gate_env):
    """One card plus one turn is 2 — over a ceiling of 1 — so neither count alone can open the gate."""
    gate_env["counts"] = [1, 0]
    gw = _GateGateway([])
    turns = [1, 0]
    gw._awaitable_turn_count = lambda: turns.pop(0) if len(turns) > 1 else turns[0]  # type: ignore[method-assign]

    await gw_mod.GatewayRunner.stop(gw)

    assert gate_env["probes"] == 2, "running must be cards+turns; the first probe reads 2 > 1"
    assert gw.drain_calls == 1


@pytest.mark.asyncio
async def test_gate_opens_immediately_when_already_idle(gate_env):
    """A board already at or under max_running costs one probe and no wait."""
    gate_env["counts"] = [0]
    gw = _GateGateway([])
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["probes"] == 1
    assert gw.drain_calls == 1
    assert gate_env["paused"] is False


@pytest.mark.asyncio
async def test_timeout_ceiling_ends_the_wait_and_the_drain_still_runs(gate_env):
    """A count that never falls is waited out to the ceiling, then the ordinary drain runs."""
    gate_env["counts"] = [5]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 0.05, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    await gw_mod.GatewayRunner.stop(gw)
    assert gw.drain_calls == 1, "the timeout path must still reach the drain"
    assert gate_env["probes"] > 1, "the gate must poll, not give up after one read"
    assert gate_env["paused"] is False


@pytest.mark.asyncio
async def test_zero_timeout_reads_the_count_once_and_proceeds(gate_env):
    """``kanban.restart_gate_timeout=0`` is the documented disable: one read, no wait."""
    gate_env["counts"] = [7]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 0.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["probes"] == 1
    assert gw.drain_calls == 1


# ─── entry points: every stop path goes through the gate ───

@pytest.mark.asyncio
async def test_planned_sigterm_stop_runs_the_gate(gate_env):
    gate_env["counts"] = [2, 1]
    gw = _GateGateway([])
    gw._stop_requested_by_signal = True
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["engaged"] == 1
    assert gate_env["probes"] == 2


@pytest.mark.asyncio
async def test_unplanned_sigterm_stop_runs_the_gate(gate_env):
    gate_env["counts"] = [2, 1]
    gw = _GateGateway([])
    gw._stop_requested_by_signal = True
    gw._restart_requested = False
    await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["engaged"] == 1
    assert gate_env["probes"] == 2


@pytest.mark.asyncio
async def test_in_band_restart_runs_the_gate(gate_env):
    """An in-band restart (``/restart`` after the turn) enters the same stop path."""
    gate_env["counts"] = [2, 1]
    gw = _GateGateway([])
    await gw_mod.GatewayRunner.stop(gw, restart=True)
    assert gate_env["engaged"] == 1
    assert gw._restart_requested is True
    assert gate_env["probes"] == 2


# ─── the ceiling never outlives the shutdown watchdog ───

def test_ceiling_is_clamped_under_the_watchdog_leash(gate_env, monkeypatch):
    """The configured gate may not outlive the leash: past it the watchdog hard-exits mid-teardown."""
    import time as _time

    gate_env["settings"] = {"max_running": 1, "timeout_s": 3600.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = _time.monotonic()
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 40.0)
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert configured == 3600.0
    assert 0 < ceiling < configured


def test_restart_budget_override_narrows_the_card_ceiling(gate_env, monkeypatch):
    """A per-restart budget cap (the nightly 60s) shrinks the CARD ceiling below the configured 420s.

    The A9b incident: ``kanban gate timeout: running=2 (cards=2, turns=0) after 420s`` — the
    per-restart budget cap (which already sizes the watchdog at ``_effective_watchdog_leash``) left
    the CARD wait at the configured 420s. The gate must honor the same override, or a small
    per-restart cap only shortens the leash, not the wait.

    ``runner._restart_gate_budget_override`` (seconds) is the external seam the nightly maintenance
    restart sets on the stopping runner. 0/absent keeps the configured ceiling; larger-than-set
    values are a cap, never a floor.
    """
    import time as _time

    gate_env["settings"] = {"max_running": 1, "timeout_s": 420.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = _time.monotonic()
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 90.0)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr(gate_mod, "_owner_silence_budget_s", lambda: None)

    # control: no override -> the configured 420s is kept
    gw._restart_gate_budget_override = None
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert configured == 420.0

    # the nightly 60s cap narrows the ceiling to 60s (below the watchdog leash)
    gw._restart_gate_budget_override = 60.0
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert configured == 60.0
    assert 0 < ceiling <= 60.0

    # an override above the configured value is a cap, not a floor
    gw._restart_gate_budget_override = 5000.0
    ceiling, _ = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert ceiling <= 420.0


@pytest.mark.asyncio
async def test_gate_releases_the_pause_even_when_a_later_phase_raises(gate_env):
    """A failing teardown phase must not leave dispatch paused forever (``finally``)."""
    gate_env["counts"] = [0]
    gw = _GateGateway([])

    def _boom(agents):
        raise RuntimeError("teardown exploded")

    gw._finalize_shutdown_agents = _boom  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        await gw_mod.GatewayRunner.stop(gw)
    assert gate_env["paused"] is False
    assert gate_env["disengaged"] >= 1


# ─── the signal entry point: SIGTERM reaches the gate, not the drain ───

@pytest.mark.asyncio
async def test_sigterm_handler_waits_at_the_gate_before_the_drain(gate_env, monkeypatch):
    """The regression this card exists for: ``systemctl stop|restart``/SIGTERM must not drain first.

    The handler is the real one built by ``_start_gateway_make_shutdown_signal_handler``; it
    schedules ``runner.stop()``. On the old code that went straight to ``_drain_active_agents``
    with the flat ``agent.restart_drain_timeout``, so a live card paid the drain and was then
    interrupted anyway. Here the drain may only run after the gate saw the count fall.
    """
    import signal as signal_mod

    import gateway.run as run_mod
    import gateway.shutdown_forensics as forensics
    from gateway import status as status_mod

    gate_env["counts"] = [3, 2, 1]
    gw = _GateGateway([])
    # The double has no bound ``stop``; the handler schedules ``runner.stop()`` and the real one is
    # what would run in production, so bind it (the test awaits the coroutine the handler made).
    gw.stop = lambda **kwargs: gw_mod.GatewayRunner.stop(gw, **kwargs)  # type: ignore[method-assign]

    monkeypatch.setattr(status_mod, "consume_takeover_marker_for_self", lambda: False)
    monkeypatch.setattr(status_mod, "consume_planned_stop_marker_for_self", lambda: False)
    monkeypatch.setattr(forensics, "snapshot_shutdown_context", lambda *a, **k: None)

    handler = run_mod._start_gateway_make_shutdown_signal_handler(gw, [False])
    handler(signal_mod.SIGTERM)
    # The handler schedules ``runner.stop()`` on the live loop; wait for the stop task it created.
    for _ in range(200):
        if getattr(gw, "_stop_task", None) is not None:
            break
        await asyncio.sleep(0.01)
    assert getattr(gw, "_stop_task", None) is not None, "the signal handler did not schedule a stop"
    await gw._stop_task

    assert gw._stop_requested_by_signal is True
    assert gate_env["engaged"] == 1, "the signal path never engaged the gate"
    assert gw.drain_calls == 1
    assert gw.drain_probes_at_call == [3], (
        f"the drain ran before the running count fell under the ceiling: {gw.drain_probes_at_call}"
    )
    assert gate_env["paused"] is False



# ─── the gate and the drain share ONE budget (card t_ba40345f) ───

@pytest.mark.asyncio
async def test_drain_inherits_the_gate_remainder_so_a_long_run_is_not_killed(gate_env):
    """Gate opens at ``running=1`` with 600s configured and 5s spent: the drain gets the remaining 595s.

    The defect this reproduces: the gate correctly opens while one run is live (``max_running=1``,
    comment "идущие воркеры дорабатывают"), then the drain ran with the flat
    ``restart_drain_timeout=60`` and interrupted that very run — on every restart (live journal
    30.11: ``kanban gate open: running=1 after 0s`` → 60s → ``drain timed out ... interrupting``,
    run 2049 lost after 2813s).
    """
    gate_env["counts"] = [1]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    gw._restart_drain_timeout = 0.01          # the flat, deliberately tiny configured drain
    drain_budgets = []

    async def _drain(timeout, cron_timeout=None):
        drain_budgets.append(timeout)
        return {}, False

    gw._drain_active_agents = _drain  # type: ignore[method-assign]
    await gw_mod.GatewayRunner.stop(gw)

    assert len(drain_budgets) == 1, "the drain must run exactly once"
    budget = drain_budgets[0]
    assert budget > gw._restart_drain_timeout, (
        "the drain kept the flat restart_drain_timeout and would kill the run the gate just let "
        f"through (budget {budget}, configured {gw._restart_drain_timeout})"
    )
    # The drain inherits what the gate did not spend. At 600s configured the owner-wait clamp caps
    # the gate at 600 - 10 (drain floor) - 90 (measured path reserve) = 500s, so ~500s is what is
    # left over here; the bound only has to prove the remainder was handed down, not the clamp value.
    assert 400 < budget <= 600, f"the drain must inherit the gate remainder, not exceed its ceiling ({budget})"


@pytest.mark.asyncio
async def test_drain_keeps_its_budget_when_the_gate_opened_idle(gate_env):
    """``running=0`` at open: nothing was left over, so the plain drain budget stands unchanged."""
    gate_env["counts"] = [0]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    gw._restart_drain_timeout = 7.0
    drain_budgets = []

    async def _drain(timeout, cron_timeout=None):
        drain_budgets.append(timeout)
        return {}, False

    gw._drain_active_agents = _drain  # type: ignore[method-assign]
    await gw_mod.GatewayRunner.stop(gw)
    assert drain_budgets == [7.0], "an idle gate must not extend the drain"


@pytest.mark.asyncio
async def test_gate_leftover_budget_never_exceeds_the_configured_ceiling(gate_env, monkeypatch):
    """Two runs left over at 590s of a 600s ceiling: the drain gets ~10s, never 600 more."""
    import time as _time

    from gateway.restart import RestartGateSettings

    monkeypatch.setattr("gateway.restart.restart_gate_settings",
                        lambda cfg=None: RestartGateSettings(max_running=1, timeout_s=600.0, poll_interval_s=0.01))
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    gw = _GateGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = _time.monotonic() - 590.0
    ctx.gate_leftover_runs = 2
    ctx.gate_leftover_budget_s = 10.0
    assert gw_mod.GatewayRunner._gate_leftover_drain_budget(gw, ctx, 60.0) == 60.0, (
        "a remainder smaller than the ordinary drain must not shorten it"
    )
    ctx.gate_leftover_budget_s = 595.0
    budget = gw_mod.GatewayRunner._gate_leftover_drain_budget(gw, ctx, 60.0)
    assert budget <= 595.0 + 1e-6, f"the drain must not outlive the gate ceiling ({budget})"


# ─── the journal line names the budget (P3-2 of the t_4bd56794 acceptance) ───

@pytest.mark.asyncio
async def test_gate_open_line_names_the_ceiling_and_envelope(gate_env, monkeypatch):
    """``kanban gate open: running=1 after 0s (ceiling 600s, envelope 750s; max_running=1)``."""
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: 750.0)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    # The owner-wait leash is not what this line is about: lift it so the envelope alone is tested.
    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", "3600")
    gate_env["counts"] = [1]
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 0.01}
    gw = _GateGateway([])
    records = []

    class _Capture:
        def info(self, fmt, *args):
            records.append((fmt, args))

        def warning(self, fmt, *args):
            records.append((fmt, args))

    monkeypatch.setattr(gate_mod, "logger", _Capture())
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()
    await gw._stop_kanban_running_gate(ctx)
    opens = [(f, a) for f, a in records if "kanban gate open" in f]
    assert len(opens) == 1
    fmt, args = opens[0]
    assert "cards_budget" in fmt and "turns_budget" in fmt and "envelope" in fmt and "max_running" in fmt, fmt
    assert args[0] == 1 and args[1] == 1 and args[3] == 600.0 and args[4] == 600.0, args
    assert args[5] == "750s" and args[6] == 1, args
    assert 0.0 <= float(args[2]) < 5.0, f"the gate opened at once, so elapsed must be ~0 ({args[2]})"
    # The rendered line is what an operator reads: no float noise, both budgets on one line. With
    # ``turn_timeout_s`` unset the double keeps the pre-split behaviour, so both budgets are 600s.
    assert fmt % args == (
        "kanban gate open: running=1 (cards=1) after 0s (cards_budget 600s, turns_budget 600s, "
        "envelope 750s; max_running=1)"
    ), fmt % args


# ─── the unit that sizes the envelope: the leaf, never the per-user manager ───

#: The live cgroup of the gateway under user-systemd (read 29.11 from /proc/3458713/cgroup).
_LIVE_USER_CGROUP = (
    "0::/user.slice/user-1001.slice/user@1001.service/app.slice/hermes-gateway.service"
)


def test_leaf_unit_is_the_service_under_the_user_manager():
    """The FIRST ``*.service`` segment is ``user@1001.service``; the gate must read the LAST one.

    Sizing from the manager cost the gate 8 clamps to 80s under a configured 600s (28.11): the
    manager's own ``TimeoutStopSec`` is 90s and has nothing to do with this service's stop budget.
    """
    assert gate_mod._leaf_service_unit(_LIVE_USER_CGROUP) == "hermes-gateway.service"


def test_leaf_unit_ignores_the_user_manager_alone():
    """A session scope under the manager names no leaf service → ``None``, so systemd is asked."""
    assert gate_mod._leaf_service_unit(
        "0::/user.slice/user-1001.slice/user@1001.service/init.scope") is None


def test_leaf_unit_survives_a_cgroup_without_any_service(tmp_path):
    """A cgroup v2 line with no ``.service`` must not raise and must not invent a unit."""
    assert gate_mod._leaf_service_unit("0::/\n") is None
    assert gate_mod._leaf_service_unit("") is None


def test_gateway_unit_name_reads_the_leaf_from_the_real_path(monkeypatch):
    """End-to-end on the LIVE cgroup text: the name is the gateway's own unit, not the manager."""
    import pathlib

    real_read_text = pathlib.Path.read_text

    def _fake_read_text(self, *args, **kwargs):
        if str(self) == "/proc/self/cgroup":
            return _LIVE_USER_CGROUP
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", _fake_read_text)
    assert gate_mod._gateway_unit_name() == "hermes-gateway.service"


def test_gateway_unit_name_falls_back_to_systemd_when_the_cgroup_has_no_leaf(monkeypatch):
    """No leaf in the path → ask ``systemctl show -p Id`` (the card's required fallback)."""
    import pathlib
    import subprocess

    real_read_text = pathlib.Path.read_text

    def _fake_read_text(self, *args, **kwargs):
        if str(self) == "/proc/self/cgroup":
            return "0::/user.slice/user-1001.slice/user@1001.service/init.scope"
        return real_read_text(self, *args, **kwargs)

    class _Result:
        returncode = 0
        stdout = "Id=hermes-gateway.service\n"

    monkeypatch.setattr(pathlib.Path, "read_text", _fake_read_text)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Result())
    assert gate_mod._gateway_unit_name() == "hermes-gateway.service"


def test_envelope_reads_the_leaf_unit_not_the_manager(monkeypatch):
    """The clamp is driven by the gateway's 750s envelope, so a 600s gate is NOT clamped to 80s."""
    import time as _time

    from gateway import shutdown_forensics

    asked: list[str] = []

    def _fake_stop_us(unit):
        asked.append(unit)
        return {"hermes-gateway.service": 750_000_000, "user@1001.service": 90_000_000}.get(unit)

    # The envelope is read only under systemd (``INVOCATION_ID``), so the test must say it is
    # supervised itself: inheriting the runner's environment made this pass under systemd and fail
    # in a plain shell/CI (D1, card t_a8fd61a9).
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(gate_mod, "_gateway_unit_name", lambda: "hermes-gateway.service")
    monkeypatch.setattr(shutdown_forensics, "_systemd_timeout_stop_us", _fake_stop_us)
    monkeypatch.setattr(gate_mod, "_ENVELOPE_CACHE", gate_mod._UNSET_ENVELOPE)
    # The envelope is the only leash under test here: lift the owner-wait clamp (600 - 10 - 90 = 500).
    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", "3600")

    assert gate_mod._systemd_stop_envelope_s() == 750.0
    assert asked == ["hermes-gateway.service"], "the envelope must be read from the leaf unit"

    def _settings():
        from gateway.restart import RestartGateSettings

        return RestartGateSettings(max_running=1, timeout_s=600.0, poll_interval_s=5.0)

    monkeypatch.setattr("gateway.restart.restart_gate_settings", lambda cfg=None: _settings())
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    gw = _GateGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = _time.monotonic()
    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert configured == 600.0
    assert ceiling >= 600.0, f"a 750s envelope must not clamp a 600s gate (got {ceiling})"

    monkeypatch.setattr(gate_mod, "_ENVELOPE_CACHE", gate_mod._UNSET_ENVELOPE)


def test_envelope_is_unknown_outside_systemd(monkeypatch):
    """Without ``INVOCATION_ID`` the parent does the timing: the envelope is ``None``, never a guess.

    The counterpart of the leaf-unit test above. Outside systemd no ``TimeoutStopSec`` governs this
    process, so the gate falls back to ``kanban.restart_gate_timeout`` instead of clamping to a
    foreign budget — and it must not even ask systemd for one.
    """
    from gateway import shutdown_forensics

    asked: list[str] = []

    def _fake_stop_us(unit):
        asked.append(unit)
        return 750_000_000

    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(shutdown_forensics, "_systemd_timeout_stop_us", _fake_stop_us)
    monkeypatch.setattr(gate_mod, "_ENVELOPE_CACHE", gate_mod._UNSET_ENVELOPE)

    assert gate_mod._systemd_stop_envelope_s() is None
    assert asked == [], "systemd must not be asked at all when this process is not supervised"

    # Cached per process on purpose: a stop cannot change units under itself, so the second read
    # costs nothing and still answers None.
    assert gate_mod._systemd_stop_envelope_s() is None
    assert asked == [], "the unsupervised answer is cached, not re-probed"

    # Same process, now supervised: with the cache released the real envelope is read from the leaf.
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(gate_mod, "_gateway_unit_name", lambda: "hermes-gateway.service")
    monkeypatch.setattr(gate_mod, "_ENVELOPE_CACHE", gate_mod._UNSET_ENVELOPE)
    assert gate_mod._systemd_stop_envelope_s() == 750.0
    assert asked == ["hermes-gateway.service"]



# ─── the two budgets: cards keep the long fuse, live turns get their own short one ───
#
# 30.11.2026: the gate waited the full ``restart_gate_timeout`` (600s) while ONE live chat turn kept
# ``running`` at 1, then the drain added 60s — every interactive restart cost 600-681s and the
# service manager's stop budget was spent on a reply that resumes on the next message. The count is
# still ``cards + turns`` (a live turn must not be interrupted by the drain), but the turn half may
# only hold the gate for ``kanban.restart_gate_turn_timeout``, and the cards keep their own budget.

@pytest.mark.asyncio
async def test_live_turn_releases_the_gate_on_the_turn_budget(gate_env):
    """``turns=1`` and ``cards=1`` forever: the gate opens on the TURN budget, not after 600s.

    The card count is at ``max_running``, so nothing about the cards justifies the wait; only the
    live turn holds it. When its 0.15s budget is spent the gate opens and the stop proceeds — with
    no leftover drain budget, because an interrupted turn resumes from the next message.
    """
    gate_env["counts"] = [1]
    gate_env["settings"] = {
        "max_running": 1, "timeout_s": 5.0, "poll_interval_s": 0.01, "turn_timeout_s": 0.15,
    }
    gw = _GateGateway([])
    gw._awaitable_turn_count = lambda: 1  # type: ignore[method-assign]
    records: list[str] = []

    class _Capture:
        def info(self, fmt, *args):
            records.append(fmt % args)

        def warning(self, fmt, *args):
            records.append(fmt % args)

    started = time.monotonic()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gate_mod, "logger", _Capture())
        await gw_mod.GatewayRunner.stop(gw)  # type: ignore[arg-type] -- stop-path double
    elapsed = time.monotonic() - started

    assert gw.drain_calls == 1
    assert elapsed < 3.0, (
        f"the gate charged the card ceiling (5s) for a live turn: stop took {elapsed:.1f}s"
    )
    assert elapsed >= 0.15, f"the gate closed before the turn budget was spent ({elapsed:.2f}s)"
    assert gate_env["paused"] is False, "the gate left dispatch paused"
    text = "\n".join(records)
    assert "hold the gate; the turn budget is" in text, f"the turn fuse must be announced:\n{text}"
    assert "turn budget spent" in text, f"the terminal line must name WHY the gate opened:\n{text}"
    assert "cards_budget 5s" in text and "turns_budget 0s" in text, text


@pytest.mark.asyncio
async def test_cards_over_the_limit_still_wait_the_full_card_ceiling(gate_env):
    """``cards=6`` forever: the card budget governs — wait to the ceiling and log ``kanban gate timeout``.

    This is the behaviour the split must NOT change: six running cards are six lost runs if the drain
    interrupts them, so the gate holds for the card ceiling and only then hands over to the drain.
    """
    gate_env["counts"] = [6]
    gate_env["settings"] = {
        "max_running": 1, "timeout_s": 0.2, "poll_interval_s": 0.01, "turn_timeout_s": 0.05,
    }
    gw = _GateGateway([])
    gw._awaitable_turn_count = lambda: 0  # type: ignore[method-assign]

    records = []

    class _Capture:
        def info(self, fmt, *args):
            records.append(("info", fmt % args))

        def warning(self, fmt, *args):
            records.append(("warning", fmt % args))

    started = time.monotonic()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gate_mod, "logger", _Capture())
        await gw_mod.GatewayRunner.stop(gw)
    elapsed = time.monotonic() - started

    assert gw.drain_calls == 1, "the timeout path must still reach the drain"
    assert elapsed >= 0.2, f"the gate opened before the card ceiling ({elapsed:.2f}s)"
    timeouts = [line for level, line in records if level == "warning" and "kanban gate timeout" in line]
    assert timeouts, f"the ceiling expiry must be logged as a timeout, got {records}"
    line = timeouts[0]
    assert "cards=6" in line and "cards_budget" in line and "turns_budget" in line, line

def test_turn_budget_defaults_to_its_own_key_and_is_clamped_to_the_card_ceiling():
    """``restart_gate_turn_timeout`` resolves independently and can never exceed the card ceiling."""
    from gateway.restart import restart_gate_settings

    resolved = restart_gate_settings(
        {"kanban": {"restart_gate_max_running": 1, "restart_gate_timeout": 420,
                    "restart_gate_turn_timeout": 90, "restart_gate_poll_interval": 5}}
    )
    assert resolved.timeout_s == 420.0 and resolved.turn_timeout_s == 90.0
    assert resolved.effective_turn_timeout_s == 90.0

    # Above the card ceiling: clamped, because a "turn" budget longer than the card one would make
    # the card ceiling unreachable.
    clamped = restart_gate_settings(
        {"kanban": {"restart_gate_timeout": 100, "restart_gate_turn_timeout": 500}}
    )
    assert clamped.timeout_s == 100.0 and clamped.turn_timeout_s == 100.0
    assert clamped.effective_turn_timeout_s == 100.0

    # Absent key: the shipped default (90s) applies — a config written before the split gets the
    # short turn fuse for free, so an un-updated config.yaml cannot keep the 600s stall forever.
    legacy = restart_gate_settings({"kanban": {"restart_gate_timeout": 600}})
    assert legacy.turn_timeout_s == 90.0
    assert legacy.effective_turn_timeout_s == 90.0


def test_ceiling_plus_drain_over_the_owner_silence_budget_is_warned(monkeypatch):
    """A gate whose ceiling + drain reaches the worker owner-silence budget must be visible.

    30.11.2026: the gate held exactly 600s with six live runs while the worker's owner-silence budget
    was also 600s (``OWNER_WAIT_S``), and five workers died ``owner_lost`` in one second. The gate does
    not silently clamp the operator's number — it warns with the safe value, so the deadly pairing
    cannot come back unnoticed.
    """
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    monkeypatch.setattr(gate_mod, "_owner_silence_budget_s", lambda: 600.0)
    monkeypatch.setattr(gate_mod, "_drain_budget_s", lambda runner: 60.0)

    from gateway.restart import RestartGateSettings

    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(max_running=1, timeout_s=600.0, poll_interval_s=5.0),
    )

    records: list[str] = []

    class _Capture:
        def info(self, fmt, *args):
            records.append(fmt % args)

        def warning(self, fmt, *args):
            records.append("WARNING " + fmt % args)

    monkeypatch.setattr(gate_mod, "logger", _Capture())
    gw = _GateGateway([])
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()

    ceiling, configured = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)

    assert configured == 600.0, "the operator's number must not be silently rewritten"
    # The owner-wait clamp (wt/t_92056608) may lower the ceiling; the warning still has to fire,
    # because even the clamped 450s plus a 60s drain and the 90s measured-path reserve equals 600s.
    assert ceiling <= 600.0
    warnings = [line for line in records if line.startswith("WARNING") and "owner-silence" in line]
    assert warnings, f"the deadly ceiling+budget pairing must warn, got {records}"
    # The safe value is named: 600 - 60 drain - 90 measured-path reserve = 450.
    assert "450s" in warnings[0], warnings[0]

    # The safe side of the line: 420 + 60 drain + 90 reserve = 570 < 600, so no warning.
    records.clear()
    monkeypatch.setattr(
        "gateway.restart.restart_gate_settings",
        lambda cfg=None: RestartGateSettings(max_running=1, timeout_s=420.0, poll_interval_s=5.0),
    )
    ceiling, _ = gw_mod.GatewayRunner._kanban_gate_ceiling_s(gw, ctx)
    assert ceiling == 420.0
    assert not [line for line in records if "owner-silence" in line], records

# ─── the gate must open before the kanban worker gives up on its owner ───

def test_owner_wait_clamp_reserves_the_measured_path(gate_env, monkeypatch):
    """600s gate vs 600s owner-wait: the ceiling must fit ``drain + measured path`` inside 600s.

    A kanban submitter exits ``owner_lost`` after ``owner_wait_seconds()`` and never drains: the two
    equal budgets made the gate spend the worker's whole patience waiting, then five live runs died
    in the same second (30.11.2026 20:39:48). The reserve is NOT ``2*poll`` (10s at poll=5): the
    measured gate → drain → control-socket path is 42s and gate → ``Gateway running`` is 69s
    (``t_0964b7dc``), so 530s of ceiling still produced 611s of silence against a 600s budget.
    """
    monkeypatch.delenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", raising=False)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 5.0}
    gw = _GateGateway([])
    gw._restart_drain_timeout = 60.0

    records = []

    class _Capture:
        def info(self, fmt, *args):
            records.append((fmt, args))

        def warning(self, fmt, *args):
            records.append((fmt, args))

        def error(self, fmt, *args):
            records.append((fmt, args))

    monkeypatch.setattr(gate_mod, "logger", _Capture())
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()
    ceiling, configured = gw._kanban_gate_ceiling_s(ctx)
    assert configured == 600.0
    # 600 - 60 drain - 90 measured-path reserve.
    assert ceiling == 450.0, f"the clamp must reserve the measured path, not 2*poll (got {ceiling})"
    # The real invariant: the WORST case silence still fits the worker's patience. 450 + 60 + 69s
    # (measured to ``Gateway running``) = 579 < 600. With the old 2*poll reserve this was 611 > 600.
    assert ceiling + 60.0 + _MEASURED_GATE_TO_RUNNING_S <= 600.0
    clamp_lines = [fmt % args for fmt, args in records if "owner-wait" in fmt]
    assert clamp_lines, f"the clamp must be logged (got {[f for f, _ in records]})"
    assert "cannot outlive the worker's owner-wait" in clamp_lines[0], clamp_lines[0]


def test_no_headroom_means_an_explicitly_logged_disabled_gate(gate_env, monkeypatch):
    """A ceiling below the sane minimum must be logged loudly, never silently zeroed.

    ``ceiling = 0`` is the documented "read the count once" path, which reads in the journal exactly
    like a working gate. When the arithmetic leaves no real wait the operator must see WHY.
    """
    monkeypatch.delenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", raising=False)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 5.0}
    gw = _GateGateway([])
    # A drain budget that eats the whole headroom: 600 - 420 - 90 = 90s < 120s minimum.
    gw._restart_drain_timeout = 420.0

    records: list[tuple[str, str]] = []

    class _Capture:
        def info(self, fmt, *args):
            records.append(("info", fmt % args))

        def warning(self, fmt, *args):
            records.append(("warning", fmt % args))

        def error(self, fmt, *args):
            records.append(("error", fmt % args))

    monkeypatch.setattr(gate_mod, "logger", _Capture())
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()
    ceiling, _ = gw._kanban_gate_ceiling_s(ctx)

    assert ceiling == 0.0
    errors = [line for level, line in records if level == "error"]
    assert errors, f"a disabled gate must be an ERROR line, got {records}"
    assert "gate disabled: owner_wait leaves no headroom" in errors[0], errors[0]
    # The numbers that produced it are named, not implied.
    for needle in ("owner_wait=600s", "drain_reserve=420s", "path_reserve=90s", "ceiling=90s"):
        assert needle in errors[0], f"{needle!r} missing from {errors[0]!r}"
    # And the stop path says what happens instead of a wait.
    warnings = [line for level, line in records if level == "warning"]
    assert any("wait disabled" in line for line in warnings), warnings


#: Measured gate → ``Gateway running`` (t_0964b7dc: 21.0s to ``Gateway stopped`` + 69.0s to
#: ``Gateway running`` from the stop, of which 48s resumes after the socket is up). The invariant
#: tests below use the longest leg — the moment the owner can answer again.
_MEASURED_GATE_TO_RUNNING_S = 69.0


@pytest.mark.parametrize(
    "owner_wait_env, configured, drain",
    [
        (None, 600.0, 60.0),    # ship defaults of the clamp arithmetic
        (None, 420.0, 60.0),    # the live config.yaml pair
        (None, 1800.0, 60.0),   # a config written before the split: clamped, still safe
        ("1000", 600.0, 60.0),  # raised patience: the clamp moves with it
        ("1000", 1800.0, 60.0),
        (None, 600.0, 0.0),     # drain timeout 0: the tail floor applies
    ],
)
def test_full_silence_stays_inside_the_owner_wait(gate_env, monkeypatch, owner_wait_env, configured, drain):
    """The contract is the WHOLE silence, not the ceiling: ``ceiling + drain + path <= owner_wait``.

    The previous test only asserted ``ceiling <= 530`` and therefore stayed green while 530 + 60 +
    42 = 632s of silence killed every live worker. Here the assertion is the sum the worker actually
    experiences. Mutation guard: put ``2*poll`` back into ``_owner_wait_reserve_s`` and the first case
    yields 530 + 60 + 69 = 659 > 600 — the test goes red.
    """
    if owner_wait_env is None:
        monkeypatch.delenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", raising=False)
        owner_wait = 600.0
    else:
        monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", owner_wait_env)
        owner_wait = float(owner_wait_env)
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    gate_env["settings"] = {"max_running": 1, "timeout_s": configured, "poll_interval_s": 5.0}
    gw = _GateGateway([])
    gw._restart_drain_timeout = drain
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()

    ceiling, configured_s = gw._kanban_gate_ceiling_s(ctx)
    assert configured_s == configured
    assert ceiling > 0.0, f"{configured}/{drain} must still leave a real gate (got {ceiling})"
    silence = ceiling + drain + _MEASURED_GATE_TO_RUNNING_S
    assert silence <= owner_wait, (
        f"{configured:.0f}s configured / {drain:.0f}s drain gives {ceiling:.0f}s ceiling → "
        f"{silence:.0f}s of silence, over the {owner_wait:.0f}s owner wait"
    )

def test_owner_wait_override_lets_the_gate_use_its_configured_ceiling(gate_env, monkeypatch):
    """``HERMES_KANBAN_OWNER_WAIT_SECONDS=1200``: the 600s configured ceiling is no longer clamped."""
    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", "1200")
    monkeypatch.setattr(gate_mod, "_systemd_stop_envelope_s", lambda: None)
    monkeypatch.setattr("gateway.run_shutdown._effective_watchdog_leash", lambda runner: 3600.0)
    gate_env["settings"] = {"max_running": 1, "timeout_s": 600.0, "poll_interval_s": 5.0}
    gw = _GateGateway([])
    gw._restart_drain_timeout = 60.0
    ctx = gw_mod.GatewayShutdownMixin._StopContext(deferred_count=lambda: 0)
    ctx.started_at = time.monotonic()
    ceiling, configured = gw._kanban_gate_ceiling_s(ctx)
    assert configured == 600.0
    assert ceiling == 600.0, f"1200s of patience allows the configured 600s gate (got {ceiling})"

    # A configured ceiling above the patched allowance is still clamped by it:
    # 1200 - 60 drain - 90 measured-path reserve = 1050.
    gate_env["settings"] = {"max_running": 1, "timeout_s": 1800.0, "poll_interval_s": 5.0}
    ceiling, configured = gw._kanban_gate_ceiling_s(ctx)
    assert configured == 1800.0
    assert ceiling == 1050.0, f"the override sets the allowance, the gate still fits under it ({ceiling})"

    # ...and even at the raised patience the whole silence (ceiling + drain + measured path to
    # ``Gateway running``) stays inside it: 1050 + 60 + 69 = 1179 <= 1200.
    # NOTE: an owner budget above ~1000s is only reachable if systemd's TimeoutStopSec is raised
    # with it (the 750s envelope clamps the gate at 740s long before this arithmetic runs).
    assert ceiling + 60.0 + _MEASURED_GATE_TO_RUNNING_S <= 1200.0

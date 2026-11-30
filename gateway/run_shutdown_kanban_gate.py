"""Kanban running-gate phase for the gateway stop path.

Before the gateway drains, it stops NEW kanban dispatch and waits until the number of cards in
``running`` falls to ``kanban.restart_gate_max_running``. Without the gate the dispatcher keeps
claiming cards while the drain counts down, so the drain waits on work that its own restarts keep
refilling; the gate makes the count monotonically fall instead.

Two pieces, one state each:

* the pause is the SINGLE marker owned by :mod:`gateway.restart`
  (:func:`~gateway.restart.engage_restart_gate` / ``disengage_restart_gate``), published here once
  per stop and read by the dispatcher's existing predicate — this module adds no second flag;
* the count is a direct ``SELECT COUNT(*) ... WHERE status='running'`` per board, run off the event
  loop, over the boards the dispatcher serves (``kanban_db.list_boards``), NOT over one board: a
  worker running on a secondary board is live work just the same.

The wait never starts the drain. It ends on the count, on the ``kanban.restart_gate_timeout``
ceiling, or when the shutdown watchdog's own leash leaves no room — the gate must never outlive the
supervisor, or systemd SIGKILLs the gateway mid-teardown instead of the gate yielding to it.

Split out of ``gateway/run_shutdown.py`` (bound onto ``GatewayRunner`` via the MRO) so the stop
facade does not grow past its line cap.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import suppress
from typing import Any

logger = logging.getLogger("gateway.run")

#: Fallback poll interval when the resolved setting is unusable — the ceiling in
#: ``gateway.restart.RESTART_GATE_MAX_POLL_INTERVAL_S`` already caps the real value at 5s.
_FALLBACK_POLL_INTERVAL_S = 5.0
#: Teardown still has to run after the gate opens (agents, adapters, executor quiesce, DB close), so
#: the gate may not spend the whole watchdog leash. Kept small: the leash already carries a drain
#: plus a 60s grace on top of the drain budget.
_GATE_TAIL_RESERVE_S = 10.0


def _systemd_stop_envelope_s() -> float | None:
    """The live systemd ``TimeoutStopSec`` of this service, in seconds; None when unknowable.

    A gate that waits past the envelope is worse than no gate: systemd SIGKILLs the whole cgroup at
    the deadline, so the stop spends its entire budget waiting and then loses the drain *and* every
    worker — the original loss, only slower. The gate therefore clamps to the envelope it is actually
    running under, not to the value the config asks for. Reading it costs one ``systemctl show``;
    the answer is cached per process because the unit cannot change under a running stop.

    Only the *supervised* case matters: outside systemd the parent does the timing and the shutdown
    watchdog (which covers the drain) is the only leash, so None is returned rather than a guess.
    """
    global _ENVELOPE_CACHE, _ENVELOPE_UNIT
    if _ENVELOPE_CACHE is _UNSET_ENVELOPE:
        _ENVELOPE_CACHE = None
        _ENVELOPE_UNIT = None
        try:
            import os

            if os.environ.get("INVOCATION_ID"):  # set by systemd for every service start
                from gateway.shutdown_forensics import _systemd_timeout_stop_us

                unit = _gateway_unit_name()
                us = _systemd_timeout_stop_us(unit) if unit else None
                if us:
                    _ENVELOPE_CACHE = us / 1_000_000.0
                    _ENVELOPE_UNIT = unit
        except Exception:  # health: allow BLE001 -- an unreadable envelope keeps the watchdog leash
            _ENVELOPE_CACHE = None
    return _ENVELOPE_CACHE


#: Per-user manager unit (``systemctl --user``): its ``TimeoutStopSec`` governs the manager, not the
#: service started under it, and on user-systemd it is always the first ``*.service`` in the cgroup.
_USER_MANAGER_UNIT = re.compile(r"^user@\d+\.service$")

#: The gateway's own unit name — asked of systemd when the cgroup does not name a leaf service.
_FALLBACK_UNIT_NAME = "hermes-gateway.service"


def _leaf_service_unit(cgroup_text: str) -> str | None:
    """The LEAF ``*.service`` segment of ``/proc/self/cgroup`` content; ``None`` when there is none.

    A user-systemd cgroup looks like
    ``0::/user.slice/user-1001.slice/user@1001.service/app.slice/hermes-gateway.service``: the FIRST
    ``*.service`` segment is the per-user manager (``TimeoutStopSec=90s`` by default), the LAST is
    the unit this process actually runs under. Reading the first sized the gate from a foreign
    budget (28.11: gate clamped to 80s under a configured 600s). The manager itself is never
    accepted as the answer — a session scope under it yields ``None``, so the caller asks systemd.
    """
    for line in cgroup_text.splitlines():
        segments = [part for part in line.split("/") if part]
        services = [
            part for part in segments
            if part.endswith(".service") and not _USER_MANAGER_UNIT.match(part)
        ]
        if services:
            return services[-1]
    return None


def _gateway_unit_name() -> str | None:
    """Best-effort ``<name>.service`` for this process: the leaf unit, else systemd's own answer."""
    try:
        from pathlib import Path

        leaf = _leaf_service_unit(Path("/proc/self/cgroup").read_text())
        if leaf:
            return leaf
    except Exception:  # health: allow BLE001 -- no cgroup readable means no unit from the path
        pass
    try:
        import subprocess

        for flag in (["--user"], []):
            result = subprocess.run(
                ["systemctl", *flag, "show", _FALLBACK_UNIT_NAME, "--property=Id"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.0,
                check=False,
            )
            if result.returncode != 0:
                continue
            for line in result.stdout.splitlines():
                if line.startswith("Id="):
                    value = line.split("=", 1)[1].strip()
                    if value.endswith(".service"):
                        return value
    except Exception:  # health: allow BLE001 -- systemd unreachable means no name at all
        return None
    return None


_UNSET_ENVELOPE = object()
_ENVELOPE_CACHE: Any = _UNSET_ENVELOPE
#: Unit whose ``TimeoutStopSec`` produced ``_ENVELOPE_CACHE`` — named in the clamp warning so an
#: operator can tell which envelope was read (a wrong name is visible instead of silent).
_ENVELOPE_UNIT: str | None = None


def running_task_count_all_boards() -> int:
    """Total ``running`` cards across every board the dispatcher serves.

    Fails open per board (a board that cannot be opened contributes 0) for the same reason
    ``hermes_cli.kanban_db_capacity`` does: an unreadable board must not wedge the stop path. A
    board registry that cannot be enumerated degrades to the default board only.
    """
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_connect as _kbc
    from hermes_cli.kanban_db_capacity import count_running_tasks

    try:
        boards = _kb.list_boards(include_archived=False)
    except Exception:  # health: allow BLE001 -- a broken board registry must not wedge the stop
        logger.warning("kanban gate: cannot enumerate boards; counting the default board only",
                       exc_info=True)
        boards = None
    slugs = ([m.get("slug") or _kb.DEFAULT_BOARD for m in boards] if boards is not None
             else [_kb.DEFAULT_BOARD])
    total = 0
    for slug in slugs:
        try:
            conn = _kbc.connect(board=slug)
        except Exception:  # health: allow BLE001 -- one unreadable board is skipped, never fatal
            logger.warning("kanban gate: skipping unreadable board %r", slug, exc_info=True)
            continue
        try:
            total += count_running_tasks(conn)
        finally:
            with suppress(Exception):
                conn.close()
    return total


class GatewayKanbanRunningGateMixin:
    """The kanban running-gate phase of ``_stop_impl`` (see the module docstring)."""

    def _kanban_running_count(self) -> int:
        """The one seam every wait iteration reads. Tests override this, never the module global."""
        return running_task_count_all_boards()

    def _awaitable_turn_count(self) -> int:
        """Live chat/managed turns — the other half of the work a stop can destroy.

        The incident shape this gate exists for was ``active_work=10`` with ``5`` of them
        ``managed:*``: a card count alone would open the gate and let the drain interrupt every one
        of those turns. The in-band restart already waits on this same number
        (``_await_active_work_before_restart`` → ``_awaitable_work_count``), which is exactly why the
        signal path must read it too — one wait, both paths. It already excludes wedged chat agents
        and restart-starved managed turns, so the gate cannot wait on a count that never falls.
        """
        counter = getattr(self, "_awaitable_work_count", None)
        try:
            return int(counter()) if callable(counter) else 0  # type: ignore[arg-type]
        except Exception:  # health: allow BLE001 -- an unreadable count must not wedge the stop
            return 0

    def _engage_kanban_gate(self) -> bool:
        """Publish the ONE dispatch-pause marker; returns whether it is ours to withdraw.

        Best-effort on purpose: a marker that cannot be written costs the pause (dispatch keeps
        claiming) rather than the stop. That is the safe direction — the gate then never waits.
        """
        from gateway.restart import engage_restart_gate, restart_gate_paused

        engage_restart_gate(reason="gateway-stop")
        return restart_gate_paused()

    def _disengage_kanban_gate(self) -> None:
        """Withdraw the marker this stop published (idempotent; never raises)."""
        from gateway.restart import disengage_restart_gate

        disengage_restart_gate()

    def _kanban_gate_ceiling_s(self, ctx: Any) -> tuple[float, float]:
        """``(ceiling_s, configured_s)`` — the wait budget after clamping under every hard leash.

        ``kanban.restart_gate_timeout`` is the operator's ceiling, but two foreign budgets can end
        the process first, and waiting past either is worse than draining early:

        * the live systemd ``TimeoutStopSec`` — past it systemd SIGKILLs the whole cgroup, taking the
          drain and every worker with it. The shipped unit is sized from the drain alone, so a gate
          of 1800s under a 120s envelope would spend 120s waiting and then die with the work still
          running: the exact loss the gate exists to prevent, only slower.
        * the shutdown watchdog (drain + grace) — past it the thread ``os._exit``s mid-teardown.

        Each clamp is logged once, so a unit that no longer covers its gate is visible instead of
        silent. A generated unit sizes ``TimeoutStopSec`` from this same key (``hermes_cli.gateway``),
        so the warning appears only for units written before the gate existed.
        """
        from gateway.restart import GATE_OWNER_RESTART_RESERVE_S, gate_ceiling_cap_s, restart_gate_settings

        configured = restart_gate_settings().timeout_s
        if configured <= 0:  # deliberate disable: read the count once, proceed
            return 0.0, configured
        elapsed = ctx.elapsed() if callable(getattr(ctx, "elapsed", None)) else 0.0
        ceiling = configured
        leash = None
        try:
            from gateway.run_shutdown import _effective_watchdog_leash

            leash = _effective_watchdog_leash(self) - elapsed - _GATE_TAIL_RESERVE_S
        except Exception:  # health: allow BLE001 -- an unmeasurable leash keeps the configured ceiling
            leash = None
        if leash is not None and leash < ceiling:
            ceiling = max(0.0, leash)
            logger.warning(
                "kanban gate: ceiling clamped to %.0fs (configured kanban.restart_gate_timeout=%.0fs) "
                "so the gate cannot outlive the shutdown watchdog", ceiling, configured,
            )
        envelope = _systemd_stop_envelope_s()
        if envelope is not None and envelope - elapsed - _GATE_TAIL_RESERVE_S < ceiling:
            ceiling = max(0.0, envelope - elapsed - _GATE_TAIL_RESERVE_S)
            logger.warning(
                "kanban gate: ceiling clamped to %.0fs so the gate cannot outlive the live systemd "
                "TimeoutStopSec=%.0fs of unit %s (configured kanban.restart_gate_timeout=%.0fs); "
                "raise TimeoutStopSec of that unit (or lower kanban.restart_gate_timeout) to give "
                "the gate its full budget",
                ceiling, envelope, _ENVELOPE_UNIT or "unknown", configured,
            )
        # Third foreign budget: the worker's patience. While the gate waits it holds this owner
        # SILENT to every Kanban submitter (the pause refuses machine dials), so the gate ceiling and
        # the worker's ``owner_wait_seconds()`` are spent from one purse. A ceiling that reaches that
        # budget converts "this run survives the restart" into ``owner_lost`` — the 30.11.2026 shape,
        # where ceiling 600 s == OWNER_WAIT_FLOOR_S killed run 2086 (444 s old) at 600 s of silence.
        try:
            cap = gate_ceiling_cap_s()
        except Exception:  # health: allow BLE001 -- an unmeasurable budget keeps the configured ceiling
            cap = None
        if cap is not None and cap < ceiling:
            ceiling = max(0.0, cap)
            logger.warning(
                "kanban gate: ceiling clamped to %.0fs (configured kanban.restart_gate_timeout=%.0fs) "
                "so the gate cannot outlive the owner-silence budget of the Kanban workers "
                "(%.0fs, reserve %.0fs for stop+start+re-attach); lower kanban.restart_gate_timeout "
                "or raise HERMES_KANBAN_OWNER_WAIT_SECONDS — a gate at the budget kills the short "
                "runs it exists to save",
                ceiling, configured, ceiling + GATE_OWNER_RESTART_RESERVE_S, GATE_OWNER_RESTART_RESERVE_S,
            )
        return ceiling, configured

    def _record_gate_leftover(self, ctx: Any, runs: int, leftover_s: float) -> None:
        """Remember how much of the gate ceiling is left for the runs the gate let through.

        ``restart_gate_max_running > 0`` means the gate opens with live work on the promise that it
        finishes; the drain that follows must get the rest of that promise, not the flat
        ``restart_drain_timeout`` (60s), which killed exactly that leftover run on every restart
        (30.11.2026: gate open at ``running=1``, drain out at 60s, run 2049 lost after 2813s).
        Getattr-safe: bare shutdown-path doubles carry a plain ``_StopContext``.
        """
        try:
            ctx.gate_leftover_runs = int(runs)
            ctx.gate_leftover_budget_s = max(0.0, float(leftover_s))
        except Exception:  # health: allow BLE001 -- an unrecordable leftover keeps the plain drain
            pass

    def _gate_leftover_drain_budget(self, ctx: Any, drain_timeout: float) -> float:
        """Drain budget for stopping with ``running>0``: the rest of the gate ceiling, clamped.

        The gate and the drain are one wait with one budget. If the gate opened while
        ``max_running`` runs were still live, the drain may spend what the gate did not
        (``ceiling - gate_elapsed``) instead of the flat ``restart_drain_timeout``; the total wait
        then never exceeds ``kanban.restart_gate_timeout``, which is what the config comment
        ("идущие воркеры дорабатывают") promises. Both foreign leashes still clamp it: the thread
        watchdog (drain + grace) and the live systemd ``TimeoutStopSec`` — waiting past either
        loses the drain *and* the work.
        """
        runs = int(getattr(ctx, "gate_leftover_runs", 0) or 0)
        leftover = float(getattr(ctx, "gate_leftover_budget_s", 0.0) or 0.0)
        budget = float(drain_timeout)
        if runs <= 0 or leftover <= budget:
            # Nothing the gate let through, or its remainder is smaller than the ordinary drain.
            return budget
        elapsed = ctx.elapsed() if callable(getattr(ctx, "elapsed", None)) else 0.0
        try:
            from gateway.run_shutdown import _effective_watchdog_leash

            leash = _effective_watchdog_leash(self) - elapsed - _GATE_TAIL_RESERVE_S
            budget = max(budget, min(leftover, leash))
        except Exception:  # health: allow BLE001 -- an unmeasurable leash keeps the gate remainder
            budget = max(budget, leftover)
        envelope = _systemd_stop_envelope_s()
        if envelope is not None:
            room = envelope - elapsed - _GATE_TAIL_RESERVE_S
            budget = max(float(drain_timeout), min(budget, room))
        return budget

    async def _stop_kanban_running_gate(self, ctx: Any) -> tuple[int, bool]:
        """Wait (bounded) until live work is at or under its ceiling on BOTH senses of ``running``.

        Returns ``(last_count, timed_out)``. The count is ``cards + turns``: a card in ``running``
        and a live chat/managed turn are the same thing to a stop — work whose interruption is a lost
        run. Waiting on cards alone would open the gate and then let the drain kill every managed turn
        (the 2026-11-28 14:04 shape: ``active_work=10``, 5 of them ``managed:*``).

        Logs exactly one journal line per count change plus one terminal line — ``kanban gate open:``
        when the ceiling is reached, ``kanban gate timeout:`` on the ceiling — so an operator can
        reconstruct the wait from the journal alone.
        """
        from gateway.restart import restart_gate_settings

        settings = restart_gate_settings()
        ceiling_s, configured_s = self._kanban_gate_ceiling_s(ctx)
        max_running = settings.max_running
        poll_s = settings.poll_interval_s if settings.poll_interval_s > 0 else _FALLBACK_POLL_INTERVAL_S

        def _live_count() -> tuple[int, int]:
            """``(cards, turns)`` — ONE probe of each, so a logged line costs no extra read."""
            return self._kanban_running_count(), self._awaitable_turn_count()

        started = time.monotonic()
        cards, turns = await asyncio.to_thread(_live_count)
        running = cards + turns
        last_logged = None
        while True:
            elapsed = time.monotonic() - started
            if running != last_logged:
                logger.info(
                    "kanban gate: running=%d (cards=%d, turns=%d) waiting", running, cards, turns)
                last_logged = running
            if running <= max_running:
                # Name the budget on the terminal line: with only ``running=1 after 0s`` an
                # operator cannot tell whether the gate opened under a 600s ceiling or a 5s one,
                # and has to read the config to find out what the leftover run was granted.
                _envelope = _systemd_stop_envelope_s()
                _envelope_text = "unknown" if _envelope is None else f"{_envelope:.0f}s"
                logger.info(
                    "kanban gate open: running=%d after %.0fs (ceiling %.0fs, envelope %s; max_running=%d)",
                    running, elapsed, ceiling_s, _envelope_text, max_running,
                )
                self._record_gate_leftover(ctx, running, ceiling_s - elapsed)
                return running, False
            if ceiling_s <= 0:
                # configured timeout 0 (or no leash left): the documented "read once and proceed".
                logger.info("kanban gate open: running=%d after %.0fs (wait disabled)", running, elapsed)
                self._record_gate_leftover(ctx, running, 0.0)
                return running, False
            remaining = ceiling_s - elapsed
            if remaining <= 0:
                logger.warning(
                    "kanban gate timeout: running=%d after %.0fs (ceiling %.0fs, configured %.0fs); "
                    "proceeding to the ordinary drain", running, elapsed, ceiling_s, configured_s,
                )
                self._record_gate_leftover(ctx, running, 0.0)
                return running, True
            await asyncio.sleep(min(poll_s, remaining))
            cards, turns = await asyncio.to_thread(_live_count)
            running = cards + turns

"""One wait gate for every gateway stop path: settle in-flight work before stop() starts.

The in-band restart (SIGUSR1 → ``request_restart`` → ``_await_active_work_before_restart``)
already waits for active turns. The signal path (SIGTERM / ``systemctl stop|restart`` /
``hermes gateway stop``) went straight to ``_stop_impl`` → ``_drain_active_agents`` with the flat
``agent.restart_drain_timeout`` budget, so a live Kanban turn paid the drain and was then
interrupted anyway.

This module is that wait, extracted so both paths use the same rules and the same config:

* ``kanban.restart_gate_max_running`` — the floor the wait stops at (running workers finish; no new
  ones spawn because ``_draining`` pauses the dispatcher and the cron ticker).
* ``kanban.restart_gate_timeout`` — the fuse, not a target.
* ``kanban.restart_gate_poll_interval`` — how often running work is re-read.

The budget is additionally capped by the supervisor's own stop budget (systemd ``TimeoutStopSec``,
launchd ``ExitTimeOut``) minus the post-drain cleanup reserve and the drain that still has to run:
a gate that outlives it would only trade a graceful drain for a SIGKILL.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional, TypedDict

logger = logging.getLogger("gateway.run")

DEFAULT_GATE_MAX_RUNNING = 1
DEFAULT_GATE_TIMEOUT = 1800.0
DEFAULT_GATE_POLL_INTERVAL = 5.0


class GateSettings(TypedDict):
    max_running: int
    timeout: float
    poll_interval: float


# Max seconds between two `running` re-reads: a tighter value only adds load, a looser one makes the
# gate miss its own budget.
MAX_POLL_INTERVAL = 5.0
# Held back from the supervisor's stop budget for the drain and teardown that follow the gate.
GATE_TEARDOWN_RESERVE_S = 15.0


def _positive_float(raw: Any, default: float) -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def gate_settings(cfg: Optional[dict] = None) -> "GateSettings":
    """``kanban.restart_gate_*`` as ``{max_running, timeout, poll_interval}``.

    Read on every stop (not cached at boot) so an operator edits config.yaml and the NEXT stop obeys
    it without a restart — the gate exists for stops, it cannot depend on one to take effect.
    """
    if cfg is None:
        from gateway.run import _load_gateway_config
        cfg = _load_gateway_config()
    from hermes_cli.config import cfg_get

    raw_max = cfg_get(cfg, "kanban", "restart_gate_max_running", default=None)
    try:
        max_running = int(raw_max)  # type: ignore[arg-type]  # config values arrive as str|int|None
    except (TypeError, ValueError):
        max_running = DEFAULT_GATE_MAX_RUNNING
    poll = _positive_float(
        cfg_get(cfg, "kanban", "restart_gate_poll_interval", default=None), DEFAULT_GATE_POLL_INTERVAL)
    return {
        "max_running": max(max_running, 0),
        "timeout": _positive_float(
            cfg_get(cfg, "kanban", "restart_gate_timeout", default=None), DEFAULT_GATE_TIMEOUT),
        "poll_interval": min(poll, MAX_POLL_INTERVAL),
    }


def supervisor_stop_budget(runner) -> Optional[float]:
    """The stop budget the supervisor itself enforces, in seconds, or None when unknown.

    systemd SIGKILLs the unit at ``TimeoutStopSec``; launchd at the live ``ExitTimeOut`` the runner
    read at boot. Both are hard walls — the gate has to fit inside one of them, not size itself.
    """
    launchd_budget = getattr(runner, "_launchd_exit_timeout_s", None)
    if launchd_budget:
        return float(launchd_budget)
    if not os.environ.get("INVOCATION_ID"):
        return None  # not directly under systemd
    from gateway.shutdown_forensics import _systemd_timeout_stop_us
    unit = None
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as fh:
            for line in fh:
                unit = next((p for p in reversed(line.strip().split("/")) if p.endswith(".service")), None)
                if unit:
                    break
    except OSError:
        return None
    except Exception:  # never let a probe failure change a stop
        return None
    timeout_us = _systemd_timeout_stop_us(unit) if unit else None
    return None if timeout_us is None else timeout_us / 1_000_000.0


def gate_budget(settings: "GateSettings", runner, drain_timeout: float) -> float:
    """Seconds the gate may wait: its fuse, capped by the supervisor budget minus drain+teardown."""
    budget = float(settings["timeout"])
    supervisor = supervisor_stop_budget(runner)
    if supervisor:
        budget = min(budget, max(0.0, supervisor - GATE_TEARDOWN_RESERVE_S - max(drain_timeout, 0.0)))
    return budget


def _count(runner) -> int:
    counter = getattr(runner, "_awaitable_work_count", None)
    try:
        return int(counter()) if callable(counter) else 0
    except Exception:
        return 0


async def await_restart_gate(runner, reason: str) -> bool:
    """Wait for awaitable work to fall to ``restart_gate_max_running``; True when it did.

    ``_draining`` is set BEFORE the first read: it is what refuses new turns, pauses the cron ticker
    (``can_dispatch``) and stops the Kanban dispatcher from spawning, so ``running`` can actually go
    down. Without it the gate would wait on a count its own traffic keeps alive.
    """
    if getattr(runner, "_stop_task", None) is not None:
        return False  # a stop is already running; the gate has nothing left to gate
    active = _count(runner)
    settings = gate_settings()
    if active <= settings["max_running"]:
        return True
    drain = float(getattr(runner, "_restart_drain_timeout", 0.0) or 0.0)
    budget = gate_budget(settings, runner, drain)
    if budget <= 0:
        logger.warning(
            "Restart gate: %s with %d active work unit(s) but no budget left inside the supervisor "
            "stop window (TimeoutStopSec/ExitTimeOut=%.0fs, drain=%.0fs); proceeding to stop()",
            reason, active, supervisor_stop_budget(runner) or 0.0, drain,
        )
        return False
    runner._draining = True
    logger.info(
        "Restart gate open (%s): %d active work unit(s), waiting until <=%d or the %.0fs budget "
        "is spent — new turns refused, dispatch paused",
        reason, active, settings["max_running"], budget,
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    poll = settings["poll_interval"]
    last_report = 0.0
    while True:
        remaining = _count(runner)
        if remaining <= settings["max_running"]:
            logger.info("Restart gate satisfied (%s): %d active work unit(s) remain", reason, remaining)
            return True
        now = loop.time()
        if now >= deadline:
            logger.warning(
                "Restart gate timed out after %.0fs (%s) with %d active work unit(s) still running; "
                "proceeding to stop()/drain, which may interrupt them", budget, reason, remaining)
            return False
        if (now - last_report) >= 30.0:
            described = []
            describe = getattr(runner, "_describe_active_work", None)
            if callable(describe):
                try:
                    described = describe()
                except Exception:
                    described = []
            logger.info("Restart gate waiting (%s): %d unit(s) left, %.0fs budget left: %s",
                        reason, remaining, deadline - now, described)
            last_report = now
        await asyncio.sleep(min(poll, max(0.05, deadline - now)))

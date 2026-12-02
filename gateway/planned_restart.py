"""The ONE planned-restart entry: open a window, drain within a bound, restart, verify, close.

Every route that takes the gateway out of service on purpose must come through
:func:`planned_restart`. The reason is not purity — it is that a restart with no announcement is
what produces false cron failures, and a restart nobody counts is what produces two of them at once
(a CLI restart racing an update's restart). One door makes the sequence auditable:

1. **announce** — write the maintenance window (``cron/maintenance_window.write_window``). From
   this instant the cron ticker stops reading due jobs and the Kanban dispatcher stops claiming new
   cards, so neither consumes a slot for work it cannot run;
2. **drain** — wait for in-flight cron fires and running cards *within* ``drain_timeout_s``
   (``wait_for_inflight``, bounded, and honest about what is left). An absolute "nothing running"
   gate is unreachable on a loaded board and was proven so: a deploy once waited six hours for
   ``running=7`` and a human killed the seven runs by hand;
3. **restart** — hand the actual stop+start to the existing, battle-tested backend
   (:mod:`hermes_cli.gateway`'s service-manager path, i.e. ``hermes gateway restart``'s own body).
   ``Restart=always`` on the unit is untouched: this module never stops supervising, it only
   announces and paces a supervised restart;
4. **verify** — poll the new gateway's health and its ``code_sha`` until it answers, then compare
   the SHA with what is on disk. "The process is up" is not readiness and is not the code we meant
   to deploy; the acceptance criterion names both;
5. **resume** — clear the window. Interrupted cron fires are already booked as ``deferred``, not
   ``failed``, so they re-run on the first tick after this point.

A failure anywhere after step 1 still clears the window in ``finally`` (the marker also self-expires
at its deadline), so a botched restart cannot leave cron silent.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from cron.maintenance_window import (
    DEFAULT_WINDOW_SECONDS,
    MAX_WINDOW_SECONDS,
    clear_window,
    in_flight_snapshot,
    wait_for_inflight,
    write_window,
)

logger = logging.getLogger(__name__)

#: Readiness poll after the restart: how long the new gateway gets to answer ``identify``.
DEFAULT_VERIFY_TIMEOUT_S = 120.0
VERIFY_POLL_S = 2.0


@dataclass
class RestartOutcome:
    """What actually happened — every field is a fact, none is an intention."""

    reason: str
    principal: str
    window_opened: bool = False
    window_cleared: bool = False
    drained: bool = False
    waited_s: float = 0.0
    still_running: dict[str, Any] = field(default_factory=dict)
    restarted: bool = False
    restart_delegated: bool = False
    restart_error: Optional[str] = None
    healthy: bool = False
    code_sha_boot: Optional[str] = None
    code_sha_disk: Optional[str] = None
    code_sha_match: Optional[bool] = None
    verify_error: Optional[str] = None

    @property
    def ok(self) -> bool:
        """A restart is a success only when the replacement is up on the intended code.

        ``restart_delegated`` counts the same as ``restarted``: under s6 / an external supervisor
        the stop+start is performed by ANOTHER process, but this entry still announced the window,
        drained within the bound and verified what came back — which is the whole contract.
        """
        return bool((self.restarted or self.restart_delegated) and self.healthy
                    and self.code_sha_match is not False)

    def as_dict(self) -> dict[str, Any]:
        body = dict(self.__dict__)
        body["ok"] = self.ok
        return body

    def summary_line(self) -> str:
        parts = [f"reason={self.reason}", f"principal={self.principal}"]
        parts.append(f"drained={'yes' if self.drained else 'no'}({self.waited_s}s)")
        if not self.drained:
            parts.append(
                f"left-running=cron:{len(self.still_running.get('cron') or [])}"
                f"/kanban:{len(self.still_running.get('kanban') or [])}")
        if self.restart_delegated:
            parts.append("restarted=delegated")
        else:
            parts.append(f"restarted={'yes' if self.restarted else 'no'}")
        parts.append(f"healthy={'yes' if self.healthy else 'no'}")
        if self.code_sha_match is None:
            parts.append("code_sha=unknown")
        else:
            parts.append(f"code_sha={'match' if self.code_sha_match else 'MISMATCH'}")
        return "planned_restart: " + " ".join(parts)


# ---------------------------------------------------------------------------------------------
# Verification helpers (kept injectable so the live probe can exercise the whole sequence)
# ---------------------------------------------------------------------------------------------

def _disk_code_sha() -> Optional[str]:
    """The commit installed on disk now, or ``None`` when unresolvable."""
    try:
        from hermes_cli.version_info import installed_commit_sha

        return installed_commit_sha()
    except Exception:
        logger.debug("disk code sha probe failed", exc_info=True)
        return None


def _gateway_identity(home) -> tuple[Optional[str], Optional[str]]:
    """``(state, booted code_sha)`` of the owner serving *home*, observed without spawning one."""
    try:
        from hermes_cli.gateway_runtime import discover_gateway_endpoint

        observed = discover_gateway_endpoint(home, timeout=5.0)
        return getattr(observed, "state", None), getattr(observed, "code_sha", None)
    except Exception as exc:
        logger.debug("gateway identity probe failed: %s", exc)
        return None, None


def wait_for_ready(
    home,
    *,
    timeout_s: float = DEFAULT_VERIFY_TIMEOUT_S,
    poll_s: float = VERIFY_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    probe: Callable[[Any], tuple[Optional[str], Optional[str]]] = _gateway_identity,
) -> tuple[bool, Optional[str], Optional[str]]:
    """Poll until the owner answers ``ready``; return ``(ready, boot_sha, last_state)``.

    A ``draining`` owner still counts as not ready: the point of the poll is to see the
    REPLACEMENT, not the process that is on its way out.
    """
    started = clock()
    last_state: Optional[str] = None
    boot_sha: Optional[str] = None
    while True:
        state, boot_sha = probe(home)
        last_state = state
        if state == "ready":
            return True, boot_sha, state
        if (clock() - started) >= max(0.0, float(timeout_s)):
            return False, boot_sha, last_state
        sleep(poll_s)


# ---------------------------------------------------------------------------------------------
# The entry
# ---------------------------------------------------------------------------------------------

def planned_restart(
    *,
    reason: str,
    principal: str = "cli",
    drain_timeout_s: float = 300.0,
    verify_timeout_s: float = DEFAULT_VERIFY_TIMEOUT_S,
    window_s: Optional[float] = None,
    home: str | Path | None = None,
    restart_fn: Optional[Callable[[], Any]] = None,
    skip_restart_if: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    snapshot: Callable[[], dict[str, Any]] = in_flight_snapshot,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    probe: Callable[[Any], tuple[Optional[str], Optional[str]]] = _gateway_identity,
    disk_sha: Callable[[], Optional[str]] = _disk_code_sha,
) -> RestartOutcome:
    """Take the gateway out of service in the one supported way and prove what came back.

    Every collaborator is injectable: the live probe in ``tests/cron/test_maintenance_window.py``
    drives this function end to end with a fake backend, so the sequence itself is what is tested.
    """
    from cron.maintenance_window import root_home

    root = root_home(home)
    # Callers that read an optional CLI flag pass the flag's value straight through, so an absent
    # flag arrives as an explicit ``None`` and would shadow the signature default. Normalise here
    # rather than in every caller: ``None + None`` in the span arithmetic below aborted every
    # restart with a TypeError before the window was even written.
    if drain_timeout_s is None:
        drain_timeout_s = 300.0
    if verify_timeout_s is None:
        verify_timeout_s = DEFAULT_VERIFY_TIMEOUT_S
    outcome = RestartOutcome(reason=str(reason or "maintenance_window"),
                             principal=str(principal or "cli"))

    def say(msg: str) -> None:
        logger.info("%s", msg)
        if on_progress is not None:
            try:
                on_progress(msg)
            except Exception:
                logger.debug("restart progress reporter failed", exc_info=True)

    # The window must outlive the drain + the restart + the verification, or it would expire
    # mid-sequence and reopen the door we just closed.
    span = float(window_s if window_s is not None else
                 max(DEFAULT_WINDOW_SECONDS, drain_timeout_s + verify_timeout_s + 120.0))
    span = min(span, MAX_WINDOW_SECONDS)

    try:
        try:
            write_window(reason=outcome.reason, principal=outcome.principal,
                         timeout_s=span, home=root)
            outcome.window_opened = True
            say(f"Maintenance window opened ({outcome.reason}) for up to {int(span)}s — "
                "cron dispatch and Kanban claims are held")
        except Exception as exc:
            # No announcement means the restart is NOT planned-safe: refuse rather than trade a
            # window for a burst of false failures.
            outcome.restart_error = f"could not open the maintenance window: {type(exc).__name__}: {exc}"
            say(outcome.restart_error)
            return outcome

        before = snapshot()
        if before["count"]:
            say(f"Draining {before['count']} in-flight piece(s) "
                f"(cron={len(before['cron'])}, kanban={len(before['kanban'])}) for up to "
                f"{int(drain_timeout_s)}s")
        drained = wait_for_inflight(
            drain_timeout_s, snapshot=snapshot, clock=clock, sleep=sleep,
            on_progress=lambda snap, left: say(
                f"  still running: cron={len(snap['cron'])} kanban={len(snap['kanban'])} "
                f"({left:.0f}s left in the drain budget)"))
        outcome.drained = bool(drained.get("drained"))
        outcome.waited_s = float(drained.get("waited_s") or 0.0)
        outcome.still_running = drained.get("remaining") or {}

        try:
            if skip_restart_if is not None and skip_restart_if():
                # s6 / external supervisor: the stop+start already happened (or is happening) from
                # another process. We keep the announced window, the drain and the verification —
                # only the hand-off is skipped.
                outcome.restart_delegated = True
                say("Restart is delegated to the service manager/supervisor — verifying the replacement")
            else:
                if restart_fn is None:
                    # No default ladder here on purpose: the real stop+start lives in
                    # hermes_cli/gateway.py's battle-tested rungs. A caller that wants a restart
                    # must hand one in, so there is never a second implementation of it.
                    raise RuntimeError("planned_restart needs a restart_fn when the restart is not delegated")
                say("Handing the stop+start to the service manager")
                issued = restart_fn()
                # A ladder that ran to completion but issued no restart (external-supervisor
                # hand-back) is still a delegated restart, not a failure.
                if issued is False:
                    outcome.restart_delegated = True
                else:
                    outcome.restarted = True
        except Exception as exc:
            outcome.restart_error = f"{type(exc).__name__}: {exc}"
            say(f"Restart failed: {outcome.restart_error}")

        ready, boot_sha, last_state = wait_for_ready(
            root, timeout_s=verify_timeout_s, clock=clock, sleep=sleep, probe=probe)
        outcome.healthy = bool(ready)
        outcome.code_sha_boot = boot_sha
        if not ready:
            outcome.verify_error = f"gateway did not reach ready within {int(verify_timeout_s)}s " \
                                   f"(last state: {last_state})"
            say(outcome.verify_error)
        else:
            say(f"Gateway is ready (boot code_sha={boot_sha or 'unknown'})")

        try:
            outcome.code_sha_disk = disk_sha()
        except Exception:
            outcome.code_sha_disk = None
        if outcome.code_sha_boot and outcome.code_sha_disk:
            outcome.code_sha_match = outcome.code_sha_boot == outcome.code_sha_disk
            if not outcome.code_sha_match:
                say(f"⚠ code_sha mismatch: booted {outcome.code_sha_boot[:10]} "
                    f"but disk has {outcome.code_sha_disk[:10]}")
        return outcome
    finally:
        try:
            outcome.window_cleared = clear_window(root)
            if outcome.window_cleared:
                say("Maintenance window closed — cron dispatch resumes on the next tick")
        except Exception:
            logger.warning("could not clear the maintenance window", exc_info=True)


__all__ = [
    "DEFAULT_VERIFY_TIMEOUT_S", "RestartOutcome", "planned_restart", "wait_for_ready",
]

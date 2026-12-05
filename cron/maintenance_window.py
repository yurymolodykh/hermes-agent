"""A planned gateway stop opens a maintenance window: new work is held, in-flight work drains.

A restart is not instantaneous and the cron ticker keeps ticking through it. Before this module a
planned stop had no announcement: the ticker kept dispatching into a gateway that was going away
(or was already gone), the fire reached ``connect_gateway`` at the worst moment and came back as a
``failed`` run — the same class of false failure ``cron/maintenance_defer.py`` fixes for an
*update* drain, but caused by a restart nobody had announced.

The window is the announcement: a small JSON marker in the install ROOT home (so every profile's
ticker sees it, exactly like ``hermes_cli/update_lock.MARKER_NAME``) carrying a reason, a principal
and a deadline. While it is live:

* ``gateway/run_bootstrap``'s ``can_dispatch`` returns False, so the ticker never even READS due
  jobs: no slot is consumed, nothing is claimed, nothing is booked. A held tick stamps
  ``cron/dispatch_hold.py``'s marker so a one-shot due inside the window keeps its grace;
* ``gateway.kanban_watchers_common._kanban_dispatch_allowed`` returns False, so the dispatcher
  claims no new card during the drain (in-flight turns are untouched — they drain normally);
* ``cron/maintenance_defer.py`` already turns a fire that races the stop into a ``deferred``
  ledger row rather than a failure, so the residual race costs an occurrence nothing.

``wait_for_inflight`` is the other half: it waits for in-flight work **within a bound** and returns
what is still running when the bound expires. That is deliberate — an absolute "zero runs" condition
is unreachable on a loaded board (a deploy once waited six hours for ``running=7`` and then a human
killed seven runs by hand). A bound plus a truthful report is the operationally correct contract;
``gateway/planned_restart.py`` is its single caller.

The marker is honoured until ``deadline_at`` and then ignored, so a process that dies mid-window
cannot hold cron forever.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

#: Marker name in the install root home. Deliberately hidden and machine-named.
WINDOW_FILE = ".cron-maintenance-window.json"

#: A window wider than this is a stuck marker, not a restart.
MAX_WINDOW_SECONDS = 7200.0

#: Default park: covers a graceful restart (``agent.restart_drain_timeout`` + cron drain floor +
#: cleanup reserve) with room for the health probe after the replacement is up.
DEFAULT_WINDOW_SECONDS = 900.0

#: How often ``wait_for_inflight`` re-samples the in-flight set.
POLL_SECONDS = 2.0


# ---------------------------------------------------------------------------------------------
# Locating the marker
# ---------------------------------------------------------------------------------------------

def root_home(home: str | Path | None = None) -> Path:
    """The install ROOT home: a profile home collapses to it, an explicit home is used as given.

    A profile-scoped marker would be one that the *other* profiles' tickers never read, and one
    host gateway ticks every profile — the window has to be host-wide to mean anything.
    """
    if home is not None:
        return Path(home)
    try:
        from hermes_constants import get_default_hermes_root

        return Path(get_default_hermes_root())
    except Exception:  # a partial tree must not make the window unreadable
        raw = os.environ.get("HERMES_HOME", "").strip()
        if raw:
            base = Path(raw).expanduser()
            return base.parent.parent if base.parent.name == "profiles" else base
        return Path.home() / ".hermes"


def window_path(home: str | Path | None = None) -> Path:
    return root_home(home) / WINDOW_FILE


# ---------------------------------------------------------------------------------------------
# Reading / writing
# ---------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_instant(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def read_marker(home: str | Path | None = None) -> Optional[dict[str, Any]]:
    """The raw marker body, or ``None`` when absent/unreadable/malformed.

    Unreadable or malformed reads as *no window*: this is an optimisation for scheduling, never a
    safety interlock, and a corrupt marker that blocked cron forever would be the worse failure.
    """
    path = window_path(home)
    try:
        body = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def _proc_start_epoch(pid: int) -> Optional[float]:
    """Wall-clock start of *pid* via /proc (Linux), or ``None`` when it can't be told.

    Field 22 of ``/proc/<pid>/stat`` is the start time in clock ticks since boot;
    ``btime`` from ``/proc/stat`` converts it to an epoch. Comparing it with the
    marker's ``started_at`` is what separates "the owner is still here" from "the
    owner died and the pid was recycled by an unrelated process".
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = stat[stat.rindex(")") + 2:].split()
        start_ticks = int(fields[19])
        ticks = os.sysconf("SC_CLK_TCK")
        btime = None
        for line in Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("btime "):
                btime = int(line.split()[1])
                break
        if btime is None:
            return None
        return btime + start_ticks / float(ticks)
    except (OSError, ValueError, IndexError):
        return None


def _owner_alive(body: dict[str, Any]) -> bool:
    """True while the process named in the marker is plausibly still running.

    Opt-in per marker (``survives_owner: false``): the in-process gateway restart
    opens its window from the process it is about to replace, so for THAT caller
    the window must outlive its writer — the whole point is to cover the gap. An
    out-of-process announcer (``gw-restart-planned.py``) is the opposite case: it
    closes the window on SIGTERM, and when it is killed or crashes nothing is left
    to close it, so the marker used to hold cron and kanban claims until
    ``deadline_at`` — up to two hours of a block whose reason no longer exists
    (t480s, 05.12.2026: the restart service was stopped by hand, its drain marker
    went away, the window did not).

    Fail-open whenever the answer is uncertain (no /proc, no pid, unparsable
    times): wrongly ignoring a live window loses an announcement, while wrongly
    honouring a dead one wedges the install. A live pid whose start time is later
    than the marker is a recycled pid — the owner is gone.
    """
    try:
        pid = int(body.get("pid") or 0)
    except (TypeError, ValueError):
        return True
    if pid <= 0 or not Path("/proc").exists():
        return True
    if not Path(f"/proc/{pid}").exists():
        return False
    started = _parse_instant(body.get("started_at"))
    actual = _proc_start_epoch(pid)
    if started is None or actual is None:
        return True
    return actual <= started.timestamp() + 120.0


def window_active(home: str | Path | None = None) -> bool:
    """True while a live, unexpired maintenance window covers this install.

    A marker written with ``survives_owner=false`` is only live while the process
    that wrote it still is — see :func:`_owner_alive`.
    """
    body = read_marker(home)
    if not body:
        return False
    deadline = _parse_instant(body.get("deadline_at"))
    if deadline is None or deadline <= _now():
        return False
    if body.get("survives_owner") is False:
        return _owner_alive(body)
    return True


def window_reason(home: str | Path | None = None) -> Optional[str]:
    """The window's reason code while it is active, else ``None``."""
    if not window_active(home):
        return None
    body = read_marker(home) or {}
    reason = body.get("reason")
    return reason if isinstance(reason, str) and reason else "maintenance_window"


def read_window(home: str | Path | None = None) -> Optional[dict[str, Any]]:
    """The marker body while it is active (for status surfaces), else ``None``."""
    if not window_active(home):
        return None
    return read_marker(home)


def _write_marker_atomic(path: Path, body: dict[str, Any]) -> None:
    """Write the marker as plain JSON: temp file in the same dir, fsync, ``os.replace``.

    Deliberately stdlib-only. The previous path went through ``utils.atomic_json_write``, which
    lazily imports ``ruamel`` (YAML round-trip) — so under a bare ``/usr/bin/python3`` the window
    silently failed to open (``ModuleNotFoundError``) and cron was preempted by the general drain
    anyway. A five-key JSON marker needs no YAML engine, and a marker writer that can fail because
    of a *formatting* library is a fail-open hole in the restart path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(body, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:  # the rename itself durable
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _join_live_marker(existing: dict[str, Any], deadline: datetime) -> dict[str, Any]:
    """Keep the live window's owner, extend only its deadline.

    Deliberately does not re-read or re-validate liveness: the caller already knows the
    marker is unexpired, and asking ``_owner_alive`` here would let a joiner silently
    bury a window whose owner is mid-restart but momentarily unreadable.
    """
    body = dict(existing)
    body["deadline_at"] = deadline.isoformat()
    return body


def write_window(
    *,
    reason: str,
    principal: str = "cli",
    timeout_s: Optional[float] = DEFAULT_WINDOW_SECONDS,
    home: str | Path | None = None,
    now: Optional[datetime] = None,
    survives_owner: bool = True,
) -> dict[str, Any]:
    """Open (or widen) the window and return the stamped body.

    Idempotent by design: a second caller joins the window already open instead of shortening it,
    and a longer request widens the deadline. ``principal`` names WHO is restarting, so a status
    read can say why cron is quiet.

    Ownership belongs to the FIRST announcer, not the last writer: a joiner keeps the existing
    ``reason``/``principal``/``pid``/``started_at``/``survives_owner`` and may only extend
    ``deadline_at``. Re-stamping on join looked harmless and was not (t480s, 05.12.2026): a
    short-lived process that joined a live restart window took ownership, died a second later,
    and the window — written with ``survives_owner=False`` — stopped holding cron and kanban
    while the restart it announced was still draining. The restart then reported
    ``window: снимать было нечего``.
    """
    seconds = float(timeout_s if timeout_s is not None else DEFAULT_WINDOW_SECONDS)
    seconds = max(1.0, min(seconds, MAX_WINDOW_SECONDS))
    started = (now or _now()).astimezone(timezone.utc)
    deadline = started + timedelta(seconds=seconds)

    existing = read_marker(home) or {}
    existing_deadline = _parse_instant(existing.get("deadline_at"))
    existing_live = existing_deadline is not None and existing_deadline > started
    if existing_live:
        # Никогда не укорачиваем чужое окно: join только продлевает.
        if existing_deadline > deadline:
            deadline = existing_deadline
        body = _join_live_marker(existing, deadline)
    else:
        body = {
            "reason": str(reason or "maintenance_window"),
            "principal": str(principal or "cli"),
            "pid": os.getpid(),
            "started_at": started.isoformat(),
            "deadline_at": deadline.isoformat(),
            # False = the window dies with the process that opened it (out-of-process
            # announcer). A gateway restart keeps the default: its window must outlive
            # the process it is replacing.
            "survives_owner": bool(survives_owner),
        }
    path = window_path(home)
    try:
        _write_marker_atomic(path, body)
    except Exception as exc:
        # Loud degradation: the marker is the announcement, and a silent miss re-opens exactly the
        # defect t_40d830b1 closed (cron preempted by a general drain nobody declared). Whoever
        # called us must be able to see and decide; the marker writer itself has no optional
        # dependencies, so any failure here is a real filesystem/permission problem.
        logger.error("window: DEGRADED — маркер не записан (%s: %s); cron удержан не будет",
                     type(exc).__name__, exc)
        raise
    logger.info(
        "Maintenance window opened by %s (%s) until %s — cron dispatch and kanban claims are held",
        body["principal"], body["reason"], body["deadline_at"])
    return body


def clear_window(home: str | Path | None = None) -> bool:
    """Close the window. True when a marker was actually removed."""
    path = window_path(home)
    try:
        path.unlink()
        logger.info("Maintenance window closed (%s) — dispatch resumes", path)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        # A stale marker self-expires at its deadline, so a failed clear is a delay, not a wedge.
        logger.warning("Could not clear the maintenance window %s: %s", path, exc)
        return False


# ---------------------------------------------------------------------------------------------
# The combined hold predicate
# ---------------------------------------------------------------------------------------------

def update_hold_reason() -> Optional[str]:
    """Reason code while an update owns the install, else ``None`` (never raises)."""
    try:
        from hermes_cli.update_lock import update_in_progress

        return "update_in_progress" if update_in_progress() else None
    except Exception:
        logger.debug("update-marker probe failed", exc_info=True)
        return None


def drain_hold_reason() -> Optional[str]:
    """Reason code while a gateway drain has been requested, else ``None`` (never raises)."""
    try:
        from gateway.drain_control import drain_requested

        return "gateway_draining" if drain_requested() else None
    except Exception:
        logger.debug("drain-marker probe failed", exc_info=True)
        return None


def effective_hold(home: str | Path | None = None) -> Optional[str]:
    """Why dispatch must be held right now, or ``None`` to dispatch normally.

    One predicate over the three markers that all mean "the install is being taken out of
    service": this module's window, an update's own fence, and a gateway drain request. Reading
    them together is what closes the second road — a caller that never learned about the window
    still opens one of these.
    """
    return window_reason(home) or update_hold_reason() or drain_hold_reason()


def hold_detail(home: str | Path | None = None) -> Optional[dict[str, Any]]:
    """``{"reason", "source", "until"}`` for status surfaces, or ``None`` when free."""
    body = read_window(home)
    if body:
        return {"reason": body.get("reason") or "maintenance_window",
                "source": "maintenance_window",
                "principal": body.get("principal"),
                "until": body.get("deadline_at")}
    reason = update_hold_reason()
    if reason:
        return {"reason": reason, "source": "update_marker", "until": None}
    reason = drain_hold_reason()
    if reason:
        return {"reason": reason, "source": "drain_request", "until": None}
    return None


# ---------------------------------------------------------------------------------------------
# Bounded drain of in-flight work
# ---------------------------------------------------------------------------------------------

def _cron_inflight() -> list[dict[str, Any]]:
    """In-flight cron fires in THIS process (the ticker lives in the gateway)."""
    try:
        from cron.scheduler import get_running_job_details

        return list(get_running_job_details())
    except Exception:
        logger.debug("in-flight cron probe failed", exc_info=True)
        return []


def _kanban_running() -> list[str]:
    """Cards currently ``running`` on the shared board — claimed work a stop would interrupt."""
    try:
        from hermes_cli import kanban_db as kb

        rows = kb.list_tasks(status="running", limit=500)
    except Exception:
        logger.debug("in-flight kanban probe failed", exc_info=True)
        return []
    ids: list[str] = []
    for row in rows or []:
        task_id = row.get("id") if isinstance(row, dict) else getattr(row, "id", None)
        if task_id:
            ids.append(str(task_id))
    return ids


def in_flight_snapshot() -> dict[str, Any]:
    """``{"cron": [{job_id, elapsed_s, restart_safe}], "kanban": [task ids], "count": n}``."""
    cron = _cron_inflight()
    kanban = _kanban_running()
    return {
        "cron": [{"job_id": row.get("job_id"), "elapsed_s": row.get("elapsed_s"),
                  "restart_safe": row.get("restart_safe")} for row in cron],
        "kanban": kanban,
        "count": len(cron) + len(kanban),
    }


def wait_for_inflight(
    timeout_s: float,
    *,
    poll_s: float = POLL_SECONDS,
    on_progress: Optional[Callable[[dict[str, Any], float], None]] = None,
    clock: Callable[[], float] = time.monotonic,
    snapshot: Callable[[], dict[str, Any]] = in_flight_snapshot,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait up to *timeout_s* for in-flight cron fires and running cards, then report honestly.

    Returns ``{"drained": bool, "waited_s": float, "remaining": <snapshot>}``. ``drained`` is True
    only when the last sample found nothing running: the caller may still restart on a False
    result — that is the point of a *bounded* drain (the alternative, waiting for zero, once took
    six hours and ended with seven runs killed by hand).
    """
    budget = max(0.0, float(timeout_s))
    started = clock()
    last = snapshot()
    while last["count"] and (clock() - started) < budget:
        if on_progress is not None:
            try:
                on_progress(last, max(0.0, budget - (clock() - started)))
            except Exception:
                logger.debug("drain progress reporter failed", exc_info=True)
        sleep(min(poll_s, max(0.0, budget - (clock() - started))) or poll_s)
        last = snapshot()
    waited = round(clock() - started, 2)
    drained = not last["count"]
    if not drained:
        logger.warning(
            "Drain bound reached after %ss with %d piece(s) still in flight (cron=%d, kanban=%d); "
            "restarting anyway — interrupted cron fires are booked as deferred, not failed",
            waited, last["count"], len(last["cron"]), len(last["kanban"]))
    else:
        logger.info("Drained in %ss — nothing in flight", waited)
    return {"drained": drained, "waited_s": waited, "remaining": last}


def hold_notice(reason: str) -> str:
    """Short human line for logs / status: why dispatch is quiet."""
    return (
        f"Cron dispatch is held: the install is in a maintenance window ({reason}). "
        "Nothing is lost — due fires run on the first tick after the window closes."
    )


__all__ = [
    "DEFAULT_WINDOW_SECONDS", "MAX_WINDOW_SECONDS", "WINDOW_FILE",
    "clear_window", "drain_hold_reason", "effective_hold", "hold_detail", "hold_notice",
    "in_flight_snapshot", "read_marker", "read_window", "root_home", "update_hold_reason",
    "wait_for_inflight", "window_active", "window_path", "window_reason", "write_window",
]

"""A fire that lands inside a maintenance pause is deferred, never booked as a failure.

``hermes update`` (and a plain gateway restart) drains the install: the update marker
(``hermes_cli/update_lock.MARKER_NAME``) makes ``ensure_gateway_runtime`` answer
``draining`` / ``update_paused``, so ``singleflighted`` admission refuses every *new* client.
A **detached cron worker** that was spawned just before the drain is not covered by that
refusal — it is already past ``claim_dispatch`` and contacts the owner exactly once, from
``cron.scheduler_authority.run_canonical_job`` → ``connect_gateway``. Nothing was submitted
(``attempted`` is still false, the admission journal was never written), so the refusal is a
scheduling outcome and not a job failure.

Before this module the refusal reached the ordinary failure tail: ``mark_job_run(False, ...)``
stamped ``last_status="error"``, incremented ``failure_streak``, wrote a ``failed`` ledger row
with ``delivery_outcome="failed"`` and delivered a crash alert — for a run that never started
and whose slot the tick's pre-dispatch ``advance_next_runs`` had already consumed. The
occurrence was lost and the job looked broken.

Now the refusal is raised as ``CronMaintenanceDeferred`` and the caller books it as a
*deferral*: the slot is restored (or pushed past the window), a ``deferred`` ledger row is
written, and the job is retried on the first tick after the pause lifts. Same shape as
``cron/quota_hold.py`` (hold, then resume) — but keyed on the install's maintenance window
instead of a provider's usage window, and with no delivered alert: nothing failed.

A deferral is bounded (``MAX_DEFER_ATTEMPTS``). Past the bound the pause is no longer a
maintenance pause in any useful sense, so the run is failed for real rather than held forever.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from hermes_time import now as _hermes_now

logger = logging.getLogger("cron.scheduler")

#: The job's active deferral: ``{"at": <stamped instant>, "until": <retry instant>,
#: "reason": <code>, "attempts": <n>}``. Absent/expired = inert (a stale marker never holds a job).
STATE_KEY = "maintenance_defer"
SCHEDULE_EXPR_KEY = "maintenance_defer_cron_expr"

#: Retry once the pause should be over. An update's own drain is bounded by
#: ``agent.restart_after_turn_timeout`` (default 30 min) and the marker itself is only honoured
#: for ``update_lock.UPDATE_MARKER_MAX_AGE_SECONDS`` (20 min), so a 5-minute backoff polls the
#: install's state a handful of times without re-dispatching a full agent fire every tick.
DEFER_WINDOW_SECONDS = 300.0

#: Give up after this many consecutive deferrals (≈2 h at the default window): the pause then
#: really is broken, and a silent infinite hold would be worse than an honest failure.
MAX_DEFER_ATTEMPTS = 24

#: ``GatewayUnavailableError.state`` values that mean "there is an owner-shaped thing, it is just
#: busy with maintenance". ``starting``/``inaccessible`` are transient too, but they are already
#: handled by the headless gate and the restart drain; only the update pause is a *pause*.
_MAINTENANCE_REASON_CODES = frozenset({"update_paused"})
_MAINTENANCE_STATES = frozenset({"draining"})


class CronMaintenanceDeferred(RuntimeError):
    """The fire never reached the owner: the install is paused for maintenance.

    Raised instead of returning a FAILED result tuple so the caller can book a deferral
    (restore the slot, write a ``deferred`` ledger row, no alert) rather than a run.
    """

    def __init__(self, message: str, *, reason: str = "update_paused"):
        super().__init__(message)
        self.reason = reason


def maintenance_reason(exc: BaseException) -> Optional[str]:
    """The maintenance reason code when *exc* (or anything in its cause chain) is a gateway
    refusal caused by an install pause, else ``None``.

    Anchored on ``GatewayUnavailableError.state`` / ``reason_code`` — never on message text —
    so an agent whose *output* quotes "update_paused" cannot defer its own run.
    """
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        state = getattr(cur, "state", None)
        reason = getattr(cur, "reason_code", None)
        if isinstance(state, str) and state in _MAINTENANCE_STATES:
            code = reason if isinstance(reason, str) and reason else "gateway_draining"
            if code in _MAINTENANCE_REASON_CODES or code == "gateway_draining":
                return code
        cur = cur.__cause__ or cur.__context__
    return None


def defer_active(job: dict[str, Any], now: Optional[datetime] = None) -> bool:
    """True while *job* carries an unexpired deferral (a finished one is inert)."""
    from cron.jobs import _instant_after, _parse_aware

    until = _parse_aware(job.get(STATE_KEY, {}).get("until")) if job.get(STATE_KEY) else None
    return until is not None and _instant_after(until, now or _hermes_now())


def clear_state(job: dict[str, Any]) -> None:
    job.pop(STATE_KEY, None)
    job.pop(SCHEDULE_EXPR_KEY, None)


def is_defer_fire(job: dict[str, Any], next_run: str) -> bool:
    """True for the exact off-lattice retry instant ``plan_deferral`` parked.

    The deferred retry is deliberately off the cron lattice, so the stale-schedule guard would
    otherwise "re-anchor" it — silently skipping the very occurrence the deferral preserved. The
    expression fingerprint keeps a direct ``jobs.json`` schedule edit from inheriting the pass.
    """
    schedule = job.get("schedule") or {}
    state = job.get(STATE_KEY) or {}
    return (
        bool(state)
        and state.get("until") == next_run
        and job.get(SCHEDULE_EXPR_KEY) == schedule.get("expr")
    )


def _window_end(seconds: float) -> datetime:
    return _hermes_now() + timedelta(seconds=float(seconds))


def plan_deferral(
    job_id: str, *, reason: str, window_seconds: float = DEFER_WINDOW_SECONDS,
) -> dict[str, Any]:
    """Hold *job_id* past the maintenance pause and restore the occurrence it consumed.

    Called AFTER the fire was claimed and after the tick's pre-dispatch advance, so the work is
    undone here rather than avoided:

    * recurring — ``next_run_at`` moves to the retry instant (the consumed slot is *not* replayed;
      the pause is a few minutes and the next natural occurrence would otherwise be skipped
      entirely, which is the loss this task is about);
    * one-shot — ``claim_dispatch`` bumped ``repeat.completed`` before the run; that bump is
      returned so the retry is admitted. Without it ``claim_dispatch`` sees ``completed >= times``
      and **deletes** the job as a wedged claim.

    Never touches ``last_run_at`` / ``last_status`` / ``failure_streak``: no run happened.
    Returns the stamped job fields (``{}`` when the job is gone).
    """
    from cron.jobs import _parse_aware, save_jobs, _with_job

    now = _hermes_now()
    until = _window_end(window_seconds)

    def apply(jobs, _i, job):
        previous = job.get(STATE_KEY) or {}
        attempts = int(previous.get("attempts") or 0) + 1
        if attempts > MAX_DEFER_ATTEMPTS:
            save_jobs(jobs)
            logger.error(
                "Job '%s': deferred %d times for maintenance (%s) — giving up on this fire",
                job.get("name", job_id), attempts - 1, reason)
            return {}
        schedule_kind = (job.get("schedule") or {}).get("kind")
        if schedule_kind == "once":
            repeat = job.get("repeat")
            if isinstance(repeat, dict):
                times = repeat.get("times")
                completed = repeat.get("completed")
                if isinstance(times, int) and times > 0 and isinstance(completed, int) and completed > 0:
                    repeat["completed"] = completed - 1
        # The tick advanced ``next_run_at`` to the NEXT occurrence BEFORE dispatching this one, so the
        # occurrence this fire owned is already gone from the schedule. Put it back as a retry at the
        # end of the window: for a nightly job the natural next instant is ~a day away, and leaving it
        # there would silently skip a whole period — exactly the loss this module exists to prevent.
        job["next_run_at"] = until.isoformat()
        job[STATE_KEY] = {
            "at": now.isoformat(),
            "until": until.isoformat(),
            "reason": reason,
            "attempts": attempts,
        }
        job[SCHEDULE_EXPR_KEY] = (job.get("schedule") or {}).get("expr")
        # The attempt is over; a stale claim would block the retry's claim.
        job["fire_claim"] = None
        job.pop("pending_slot", None)
        if job.get("run_claim") is not None:
            job["run_claim"] = None
        save_jobs(jobs)
        logger.warning(
            "Job '%s': install paused for maintenance (%s) — deferred, retrying at %s "
            "(attempt %d/%d), no failure recorded",
            job.get("name", job_id), reason, until.isoformat(), attempts, MAX_DEFER_ATTEMPTS)
        return dict(job[STATE_KEY])

    stamped = _with_job(job_id, apply, missing={})
    return stamped or {}


def deferral_notice(reason: str, until_iso: Optional[str]) -> str:
    """Short human line for the ledger row / dashboard run history."""
    until = until_iso or ""
    return (
        f"Deferred: the install was paused for maintenance ({reason}); this fire was held and "
        f"re-runs from {until}. It did not fail and nothing was lost."
    )

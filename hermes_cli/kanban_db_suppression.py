"""One-line summaries of a dispatcher tick: why it held ready work back.

Split out of ``hermes_cli.kanban_db_dispatch`` (which may only shrink) so the
tick's explanations live with their own tests. The results are duck-typed:
callers pass whatever ``dispatch_once`` returned, and a missing field reads as
"no hold", never as an error.
"""

from __future__ import annotations

from typing import Iterable, Optional, Protocol


class _TickResult(Protocol):
    """The fields of ``DispatchResult`` this summary reads (duck-typed on purpose)."""

    respawn_guarded: list
    rate_limited: list
    key_slot_wait: list
    skipped_keypool_capped: list
    skipped_no_capacity: Optional[list]
    skipped_env_unready: list
    skipped_locked: object
    memory_pressure: Optional[str]
    skipped_per_profile_capped: Optional[list]
    budget_hold: Optional[str]
    load_deferred: Optional[str]
    paused: Optional[str]
    open_inputs_wait: list


def describe_suppression(results: Iterable[Optional[_TickResult]]) -> str:
    """One line naming why the tick(s) held ready work back, or ``""``.

    ``active_pr=1, recent_success=2, rate_limited=1, skipped_locked=1,
    memory_pressure=critical`` — the respawn-guard reasons counted per task
    plus the tick-level holds. Feeds the "dispatcher stuck" warnings of the
    CLI daemon and the embedded gateway dispatcher, which otherwise report a
    bare zero-spawn count while ``hermes kanban tail`` is the only place the
    guard reason is written (#111910).
    """
    counts: dict[str, int] = {}
    pressure: Optional[str] = None
    load_hold: Optional[str] = None
    for res in results:
        if res is None:
            continue
        for _task_id, reason in res.respawn_guarded:
            counts[reason] = counts.get(reason, 0) + 1
        if res.rate_limited:
            counts["rate_limited"] = counts.get("rate_limited", 0) + len(res.rate_limited)
        wait_for_key = getattr(res, "key_slot_wait", None) or []
        if wait_for_key:  # capacity, named apart from a provider quota wall
            counts["key_slot_wait"] = counts.get("key_slot_wait", 0) + len(wait_for_key)
        if res.skipped_keypool_capped:  # a key hold reads as "stuck" otherwise
            counts["keypool_capped"] = counts.get("keypool_capped", 0) + len(res.skipped_keypool_capped)
        no_capacity = getattr(res, "skipped_no_capacity", None) or []
        if no_capacity:  # every provider at its slot limit: saturation, not a stall
            counts["no_capacity"] = counts.get("no_capacity", 0) + len(no_capacity)
        per_profile = getattr(res, "skipped_per_profile_capped", None) or []
        if per_profile:  # same for an assignee at its own cap
            counts["per_profile_capped"] = counts.get("per_profile_capped", 0) + len(per_profile)
        if res.skipped_env_unready:  # a host condition, named so it is not read as a stall
            counts["env_unready"] = counts.get("env_unready", 0) + len(res.skipped_env_unready)
        budget_hold = getattr(res, "budget_hold", None)
        if budget_hold:  # a full host/per-board cap: saturation, not a stall
            counts[f"budget_hold:{budget_hold}"] = counts.get(f"budget_hold:{budget_hold}", 0) + 1
        if res.skipped_locked:
            counts["skipped_locked"] = counts.get("skipped_locked", 0) + 1
        if res.memory_pressure:
            pressure = res.memory_pressure
        paused = getattr(res, "paused", None)
        if paused:  # a deliberate hold, never a stall
            counts[f"paused:{paused}"] = counts.get(f"paused:{paused}", 0) + 1
        open_inputs = getattr(res, "open_inputs_wait", None) or []
        if open_inputs:
            # A card waiting for the owner to answer «ОТКРЫТЫЕ ВХОДЫ» is a
            # deliberate hold, not a profile-health stall. Unnamed it read as
            # a bare zero-spawn "stuck" (28.12: three cards held ~2.5 h by a
            # stale in-memory open-inputs gate, warning carried no detail).
            counts["open_inputs_wait"] = counts.get("open_inputs_wait", 0) + len(open_inputs)
        deferred_by_load = getattr(res, "load_deferred", None)
        if deferred_by_load:  # the HOST is saturated: name the measured value
            load_hold = deferred_by_load
    parts = [f"{k}={v}" for k, v in sorted(counts.items())]
    if pressure:
        parts.append(f"memory_pressure={pressure}")
    if load_hold:
        parts.append(f"load_deferred[{load_hold}]")
    return ", ".join(parts)


__all__ = ["describe_suppression"]

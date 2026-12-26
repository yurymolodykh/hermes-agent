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
#: MEASURED path a worker still has to travel after the gate lets go, before it can see the owner
#: again. Journal of the 30.11.2026 incident (``gateway.log``, measured in ``t_0964b7dc``):
#: gate ceiling → ``Gateway stopped`` = 21.0s, ``Gateway stopped`` → ``Gateway control socket
#: listening`` = 21.0s (42.0s gate → control socket), ``Gateway stopped`` → ``Gateway running with
#: N platform(s)`` = 69.0s (gate → owner answering = 90.0s). The reserve covers the longest of
#: those (69s) plus ~20s of scheduler slack, because a worker polling a socket that is not listening
#: yet is still silent and its ``owner_lost`` clock does not stop. The old ``2*poll`` (10s at
#: poll=5) was smaller than the measured 42s alone, which is why 600/60/5 still produced 611s of
#: silence and ``owner_lost``.
_OWNER_WAIT_PATH_RESERVE_S = 90.0
#: Room the restart needs inside the worker's owner-silence budget when the gate WARNS about a
#: configured pair. The drain is reserved separately (``_drain_budget_s``); this is the restart's own
#: stop+start before a worker's control socket answers again — the SAME measured path the clamp
#: reserves, so the two layers cannot disagree about how long silence really lasts.
_GATE_OWNER_RESERVE_S = _OWNER_WAIT_PATH_RESERVE_S
#: Drain reserve floor for the owner-wait clamp: ``agent.restart_drain_timeout`` may be 0 (chat
#: turns only), but the gate must still leave room for teardown (agents, adapters, DB close).
_OWNER_WAIT_DRAIN_FLOOR_S = _GATE_TAIL_RESERVE_S
#: Below this a gate is no gate at all: it would wake once, see ``running`` over the limit and hand
#: straight over to the drain. Reported loudly instead of silently disabling the wait.
_OWNER_WAIT_MIN_CEILING_S = 120.0


def _owner_wait_reserve_s(poll_interval_s: float) -> float:
    """Seconds the gate must leave for the drain path after its own ceiling expires.

    ``max(2*poll, 90)``: the poll term covers the gate overshooting its own ceiling by one interval
    and the worker noticing the owner, the measured-path term covers drain → control socket →
    ``Gateway running`` (42s / 69s measured, see ``_OWNER_WAIT_PATH_RESERVE_S``). The measured term
    always wins at the shipped poll=5, so the reserve cannot fall back to a 10s guess.
    """
    poll = float(poll_interval_s) if poll_interval_s and poll_interval_s > 0 else _FALLBACK_POLL_INTERVAL_S
    return max(2.0 * poll, _OWNER_WAIT_PATH_RESERVE_S)


def _owner_wait_ceiling_s(runner: Any, poll_interval_s: float) -> tuple[float, float] | None:
    """``(ceiling_s, owner_wait_s)`` — the gate ceiling the kanban worker's patience allows.

    A kanban submitter treats a silent owner as gone after
    :func:`hermes_cli.kanban_worker_client.owner_wait_seconds` and exits ``owner_lost``, which is a
    *kill from the worker's side*, not a gate timeout: the drain never runs and every live run dies
    in the same second. The gate must therefore finish, drain and let the worker answer again all
    inside that budget:

        ceiling = owner_wait - max(drain, floor) - reserve

    where ``reserve`` is :func:`_owner_wait_reserve_s` — NOT ``2*poll``. The old two-poll reserve
    (10s at the shipped poll=5) covered the gate's own poll granularity and nothing else, while the
    MEASURED gate → drain → control-socket path is 42s (gate → ``Gateway stopped`` 21s +
    ``Gateway stopped`` → ``Gateway control socket listening`` 21s) and gate → ``Gateway running``
    is 69s (``t_0964b7dc``, journal of 30.11.2026). With 600/60/5 that arithmetic gave 530 + 60 + 21
    = 611s of silence against a 600s budget: the gate still produced ``owner_lost`` on the very
    configuration the shipped default describes, and only the live 420s config saved it. The
    90s measured-path reserve makes 600/60/5 land at 450 + 60 + 42 = 552s (inside 600 with 48s of
    slack) and 69s → ``Gateway running`` still fits.

    When even the reserve leaves less than :data:`_OWNER_WAIT_MIN_CEILING_S` the gate has no real
    wait to offer: it returns ``0.0`` (the documented "read the count once") but says so loudly —
    ``gate disabled: owner_wait leaves no headroom`` with every number — because a silent 0 reads as
    "the gate is working", while in truth it no longer waits.

    The owner budget is read through its own function, never hardcoded: the operator can raise it
    with ``HERMES_KANBAN_OWNER_WAIT_SECONDS`` (10-minute floor), and the clamp follows.
    ``None`` when the budget cannot be read — an unreadable worker must not clamp the gate.
    """
    try:
        from hermes_cli.kanban_worker_client import owner_wait_seconds

        owner_wait = float(owner_wait_seconds())
    except Exception:  # health: allow BLE001 -- an unreadable budget keeps the configured ceiling
        return None
    try:
        from gateway.restart import effective_stop_drain_timeout

        drain = float(effective_stop_drain_timeout(runner))
    except Exception:  # health: allow BLE001 -- a bare shutdown double keeps the reserve floor
        drain = 0.0
    reserve = _owner_wait_reserve_s(poll_interval_s)
    drain_reserve = max(drain, _OWNER_WAIT_DRAIN_FLOOR_S)
    ceiling = owner_wait - drain_reserve - reserve
    if ceiling < _OWNER_WAIT_MIN_CEILING_S:
        logger.error(
            "kanban gate disabled: owner_wait leaves no headroom — owner_wait=%.0fs, "
            "drain_reserve=%.0fs, path_reserve=%.0fs (measured 42s to the control socket, 69s to "
            "Gateway running) gives ceiling=%.0fs, below the %.0fs minimum; the gate reads the "
            "running count once and proceeds to the drain without waiting. Raise "
            "HERMES_KANBAN_OWNER_WAIT_SECONDS (and systemd TimeoutStopSec with it) or lower "
            "restart_gate_timeout",
            owner_wait, drain_reserve, reserve, ceiling, _OWNER_WAIT_MIN_CEILING_S,
        )
        return 0.0, owner_wait
    return ceiling, owner_wait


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


#: The reason stamped on every card the gate returns to the queue when its wait expires. The
#: explicit marker that separates "the host stopped me" from a real executor failure (t_2a93da51):
#: the card goes back to the queue with this text, NOT to ``blocked``, and no failure is counted.
GATE_INTERRUPT_REASON = "прервано остановкой шлюза по истечении ожидания"

#: Titles the owner notice lists in full; beyond it the list is counted, not truncated silently.
_NOTICE_MAX_TITLES = 10


def requeue_running_cards_on_timeout(reason: str = GATE_INTERRUPT_REASON) -> list[dict]:
    """Return every ``running`` card to the queue because the gate's wait expired.

    The gate timeout used to mean "proceed to the drain anyway": the drain killed the workers and
    the crash sweep — running only AFTER the restart — decided their fate. This function acts
    while the gateway is still alive and knows WHY the work dies, mirroring the crash sweep's
    host-interrupt booking (``kanban_db_dispatch`` ``host_interrupted`` path): release to
    ``_retry_status_for_run`` (ready/review), close the run as ``interrupted``, stamp
    ``last_failure_error`` with the reason and do NOT touch ``consecutive_failures`` — an
    interruption by the host is not the card's failure and must not spend the retry budget.

    The live worker keeps its process until the drain kills it; its later board writes are fenced
    by the cleared claim, and the post-restart crash sweep skips the card because it is no longer
    ``running`` — no double-booking, no double-worker (dispatch is paused for the whole stop).

    Returns ``[{"board", "task_id", "title", "status"}, ...]`` for the cards actually released.
    Never raises: a board or card that cannot be written is logged and left to the crash sweep.
    """
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_connect as _kbc

    try:
        boards = _kb.list_boards(include_archived=False)
    except Exception:  # health: allow BLE001 -- an unreadable registry leaves the cards to the sweep
        logger.warning("kanban gate timeout requeue: cannot enumerate boards", exc_info=True)
        return []
    slugs = ([m.get("slug") or _kb.DEFAULT_BOARD for m in boards] if boards is not None
             else [_kb.DEFAULT_BOARD])
    requeued: list[dict] = []
    for slug in slugs:
        try:
            conn = _kbc.connect(board=slug)
        except Exception:  # health: allow BLE001 -- one unreadable board never stops the release
            logger.warning("kanban gate timeout requeue: skipping unreadable board %r", slug, exc_info=True)
            continue
        try:
            try:
                rows = conn.execute(
                    "SELECT id, title FROM tasks WHERE status = 'running' ORDER BY id"
                ).fetchall()
            except Exception:  # health: allow BLE001 -- unreadable rows leave this board to the sweep
                logger.warning("kanban gate timeout requeue: cannot read board %r", slug, exc_info=True)
                continue
            for row in rows:
                task_id = row["id"]
                title = row["title"] or task_id
                try:
                    with _kbc.write_txn(conn):
                        retry_status = _kb._retry_status_for_run(conn, task_id)
                        cur = conn.execute(
                            "UPDATE tasks SET status = ?, claim_lock = NULL, claim_expires = NULL, "
                            "worker_pid = NULL, worker_started_at = NULL, last_failure_error = ? "
                            "WHERE id = ? AND status = 'running'",
                            (retry_status, reason, task_id),
                        )
                        if cur.rowcount != 1:
                            continue  # completed or re-claimed between the read and the write
                        run_id = _kb._end_run(
                            conn, task_id, outcome="interrupted", status="interrupted",
                            error=reason,
                            metadata={"requeued_by": "shutdown-gate-timeout", "host_interrupted": True},
                        )
                        _kb._append_event(
                            conn, task_id, "interrupted",
                            {"host_interrupted": True, "interrupt_message": reason,
                             "requeued_by": "shutdown-gate-timeout", "retry_status": retry_status},
                            run_id=run_id,
                        )
                    requeued.append({"board": slug, "task_id": task_id, "title": title,
                                     "status": retry_status})
                except Exception:  # health: allow BLE001 -- one unwritable card never stops the rest
                    logger.warning("kanban gate timeout requeue: card %s on board %r failed",
                                   task_id, slug, exc_info=True)
        finally:
            with suppress(Exception):
                conn.close()
    if requeued:
        logger.warning(
            "kanban gate timeout: returned %d running card(s) to the queue: %s",
            len(requeued), ", ".join(item["task_id"] for item in requeued),
        )
    return requeued


def gate_interrupt_notice_text(cards: int, turns: int, requeued: list[dict]) -> str:
    """The owner notice for a gate timeout: counts, titles, how many went back to the queue.

    Pure (no I/O) so the contract "the owner sees how many and WHICH works were interrupted"
    is testable without a transport. Empty string when nothing was live.
    """
    total = int(cards) + int(turns)
    if total <= 0:
        return ""
    lines = [
        f"⚠ Остановка шлюза: ожидание истекло, прервано работ: {total} "
        f"(карточек: {int(cards)}, диалогов: {int(turns)})."
    ]
    if requeued:
        lines.append(f"Возвращено в очередь: {len(requeued)}.")
        for item in requeued[:_NOTICE_MAX_TITLES]:
            lines.append(f"— {item.get('title') or '?'} ({item.get('task_id', '?')})")
        if len(requeued) > _NOTICE_MAX_TITLES:
            lines.append(f"— … и ещё {len(requeued) - _NOTICE_MAX_TITLES}")
    else:
        lines.append("В очередь ничего не возвращено — судьбу карточек разберёт "
                     "crash-sweep после подъёма шлюза.")
    lines.append(f"Причина: {GATE_INTERRUPT_REASON}.")
    return "\n".join(lines)


def _owner_silence_budget_s() -> float | None:
    """The worker's owner-silence budget (``HERMES_KANBAN_OWNER_WAIT_SECONDS``, floored at 600s).

    A worker that loses its owner waits this long for the control socket and then exits
    ``owner_lost``. The gate is the owner's side of that silence, so its ceiling and the drain that
    follows have to fit inside this number — see ``_kanban_gate_ceiling_s``. Read through the real
    accessor (never a copied constant) so a raise of the budget moves the warning with it.
    """
    try:
        from hermes_cli.kanban_worker_client import owner_wait_seconds

        budget = float(owner_wait_seconds())
    except Exception:  # health: allow BLE001 -- an unreadable budget must not wedge the stop
        return None
    return budget if budget > 0 else None


def _drain_budget_s(runner: Any) -> float:
    """The drain budget the ordinary stop path would use for ``runner`` (0 when unknowable)."""
    try:
        from gateway.restart import effective_stop_drain_timeout

        return max(0.0, float(effective_stop_drain_timeout(runner)))
    except Exception:  # health: allow BLE001 -- an unknowable drain keeps the gate's own ceiling
        return 0.0


def _gate_leash_reserve_s(runner: Any) -> float:
    """Seconds the gate must leave under the watchdog: the FULL drain budget plus the tail.

    26.12.2026: the clamp reserved only ``_GATE_TAIL_RESERVE_S`` (10s) under a 180s watchdog
    (= drain 60 + gate 60 + grace 60) and let the gate wait 170s; the drain then got 10s of its
    60, the watchdog fired at 180s mid-drain and ``os._exit(1)``'d a PLANNED stop. The gate and
    the drain share one leash, so the gate volume left for the drain must be the drain's own
    budget (``_drain_budget_s``), not a 10s guess — plus the tail reserve for teardown.
    """
    return _drain_budget_s(runner) + _GATE_TAIL_RESERVE_S


def shutdown_watchdog_exit_code(runner: Any) -> int:
    """Exit code the shutdown watchdog uses if teardown wedges past its leash.

    A planned stop (in-band restart request, external drain marker) exits cleanly on its ordinary
    path, so the watchdog backstop must not turn the same stop into a failure ``1`` just because it
    fired first: on 26.12.2026 the drain ran out of leash at 180s under a 60s nightly gate cap, the
    watchdog ``os._exit(1)``'d a PLANNED stop, systemd booked ``status=1/FAILURE`` and the restart
    was counted as a crash. An UNPLANNED stop keeps ``1`` so the service manager revives the gateway.
    """
    planned = getattr(runner, "_planned_activation", None)
    if callable(planned):
        try:
            if planned():
                return 0
        except Exception as exc:  # health: allow BLE001 -- an unreadable marker keeps the failure verdict
            logger.debug("planned-activation check failed (%r); watchdog keeps exit code 1", exc)
    return 1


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

    def _planned_activation(self) -> bool:
        """True when this stop is a planned, owner-sanctioned activation.

        Two sanctioned signals, both written BEFORE the stop arrives: the in-band restart request
        (``hermes update``, ``/restart`` — ``_restart_requested``) and the external drain marker
        the code-activation window writes before stopping the gateway (``.drain_request.json`` —
        ``_external_drain_active`` while the watcher holds it, ``drain_requested()`` reads the
        marker itself). Everything else — a bare SIGTERM from systemd, an operator kill, a host
        shutdown — is an emergency and keeps the short ceiling.
        """
        if getattr(self, "_restart_requested", False):
            return True
        if getattr(self, "_external_drain_active", False):
            return True
        try:
            from gateway.drain_control import drain_requested

            return bool(drain_requested())
        except Exception:  # health: allow BLE001 -- an unreadable marker reads as an emergency
            return False

    async def _handle_gate_timeout(self, cards: int, turns: int) -> None:
        """The wait expired: release the running cards to the queue, then tell the owner.

        Never raises — the stop path continues to the drain regardless; a card this function
        could not release is still booked by the post-restart crash sweep exactly as before.
        """
        requeued: list[dict] = []
        try:
            requeued = await asyncio.to_thread(requeue_running_cards_on_timeout)
        except Exception:  # health: allow BLE001 -- a failed release must not wedge the stop
            logger.warning("kanban gate timeout requeue failed", exc_info=True)
        try:
            text = gate_interrupt_notice_text(cards, turns, requeued)
            if text:
                await self._notify_owner_gate_interrupts(text)
        except Exception:  # health: allow BLE001 -- an undeliverable notice never blocks the stop
            logger.warning("kanban gate: owner interruption notice failed", exc_info=True)

    async def _notify_owner_gate_interrupts(self, text: str) -> None:
        """Send the interruption notice to every live home channel (best effort).

        The gate runs at the start of ``stop()`` while adapters are still connected — the same
        window ``_announce_termination`` uses, and the same canonical sender. Going through
        ``_send_home_channel_message`` (GatewayNotificationsMixin) is not cosmetic: it resolves
        the thread metadata a forum-topic home needs and the relay/non-conversational markers.
        A raw ``transport.send`` without ``metadata`` raises TypeError inside
        ``DeliveryTransport.send`` (the argument is required, gateway/delivery.py), and this
        best-effort path would swallow it — the owner would silently never hear. The canonical
        sender logs its own per-channel failures and returns a bool.
        """
        transports = getattr(self, "_home_channel_transports", None)
        sender: Any = getattr(self, "_send_home_channel_message", None)
        if not callable(transports) or not callable(sender):
            return
        sent = 0
        entries: Any = transports()
        for platform, _platform_cfg, home, transport in entries:
            if await sender(platform, home, transport, text,
                            "kanban gate: interruption notice failed on %s chat %s: %s"):
                sent += 1
        logger.info("kanban gate: interruption notice delivered to %d home channel(s)", sent)

    def _kanban_gate_ceiling_s(self, ctx: Any) -> tuple[float, float]:
        """``(ceiling_s, configured_s)`` — the CARD wait budget after clamping under every hard leash.

        ``kanban.restart_gate_timeout`` is the operator's ceiling for the card half of the wait, but
        three foreign budgets can end the process (or its workers) first, and waiting past any of
        them is worse than draining early:

        * the live systemd ``TimeoutStopSec`` — past it systemd SIGKILLs the whole cgroup, taking the
          drain and every worker with it. The shipped unit is sized from the drain alone, so a gate
          of 1800s under a 120s envelope would spend 120s waiting and then die with the work still
          running: the exact loss the gate exists to prevent, only slower.
        * the shutdown watchdog (drain + grace) — past it the thread ``os._exit``s mid-teardown.
        * the worker's owner-silence budget (``hermes_cli.kanban_worker_client.owner_wait_seconds``,
          600s floor) — while the gateway is silent, a worker that loses its owner waits that long and
          then kills itself with ``owner_lost``. A gate whose ceiling plus the following drain
          reaches that budget burns the worker's patience and converts a recoverable interruption
          into a lost run: on 30.11 run 2086 (444s, well under the 600s ceiling) died exactly this
          way. The ceiling therefore has to leave the drain room *inside* the owner budget.

        Each clamp is logged once, so a unit or config that no longer covers its gate is visible
        instead of silent. A generated unit sizes ``TimeoutStopSec`` from this same key
        (``hermes_cli.gateway``), so the warning appears only for units written before the gate
        existed.

        The third leash is the worker itself: a kanban submitter gives up on a silent owner at
        ``hermes_cli.kanban_worker_client.owner_wait_seconds()`` (10-minute floor, raised by
        ``HERMES_KANBAN_OWNER_WAIT_SECONDS``) and exits ``owner_lost``. A gate that may spend that
        whole budget turns the wait into the kill: on 30.11.2026 20:39:48 a 600s gate against a 600s
        owner wait left five live runs no room to drain and they all died ``owner_lost`` in the same
        second — one of them after only 444s. The gate therefore opens strictly earlier than the
        worker's patience, reserving a full drain plus the MEASURED path back to the control socket
        (42s gate → socket, 69s gate → ``Gateway running``, ``t_0964b7dc``) rather than a two-poll
        guess. Two layers enforce it: ``_owner_wait_ceiling_s`` clamps the ceiling, and the check at
        the end of this method warns when the configured pair would burn the worker's patience
        anyway.
        """
        from gateway.restart import restart_gate_settings

        settings = restart_gate_settings()
        # A planned, owner-sanctioned stop gets the long fuse (``restart_gate_timeout_planned``)
        # so running cards can finish on their own; an emergency stop keeps the short one. The
        # leashes below (owner-silence budget, watchdog, TimeoutStopSec) clamp whichever half was
        # chosen and log when they do — the planned ceiling is only as long as those budgets allow.
        planned = self._planned_activation()
        configured = settings.planned_timeout_s if planned else settings.timeout_s
        if planned and settings.planned_timeout_s > settings.timeout_s:
            logger.info(
                "kanban gate: planned activation — card ceiling %.0fs (emergency ceiling %.0fs)",
                settings.planned_timeout_s, settings.timeout_s,
            )
        if configured <= 0:  # deliberate disable: read the count once, proceed
            return 0.0, configured
        # An explicit per-restart budget cap (``runner._restart_gate_budget_override``, set by the
        # requesting party — e.g. the nightly maintenance restart, which caps the whole gate at 60s)
        # narrows the CARD ceiling below the configured ``kanban.restart_gate_timeout``. The seam
        # already sizes the shutdown watchdog (``_effective_watchdog_leash``); the gate itself must
        # honor the same number or the override would only shorten the leash, not the wait (the A9b
        # incident: a 420s card wait under a small per-restart cap). 0/negative/absent keeps the
        # configured ceiling.
        _override = getattr(self, "_restart_gate_budget_override", None)
        override = float(_override) if _override is not None else 0.0
        if override > 0 and override < configured:
            configured = override
        elapsed = ctx.elapsed() if callable(getattr(ctx, "elapsed", None)) else 0.0
        ceiling = configured
        owner_budget = _owner_wait_ceiling_s(self, settings.poll_interval_s)
        if owner_budget is not None and owner_budget[0] < ceiling:
            ceiling, owner_wait = owner_budget
            ceiling = max(0.0, ceiling)
            if ceiling <= 0.0:
                # _owner_wait_ceiling_s already logged the numbers for the disabled gate; name the
                # consequence on the stop path too, so the journal shows why nothing was waited for.
                logger.warning(
                    "kanban gate: wait disabled — owner_wait %.0fs leaves no headroom for a gate "
                    "(configured kanban.restart_gate_timeout=%.0fs); the running count is read once "
                    "and the stop proceeds to the drain",
                    owner_wait, configured,
                )
            else:
                logger.warning(
                    "kanban gate: ceiling clamped to %.0fs so the gate cannot outlive the worker's "
                    "owner-wait (%.0fs; configured kanban.restart_gate_timeout=%.0fs); raise "
                    "HERMES_KANBAN_OWNER_WAIT_SECONDS to give the gate a longer wait than the worker "
                    "will allow (reserve includes the measured 42s/69s path back to the control socket)",
                    ceiling, owner_wait, configured,
                )
        leash = None
        try:
            from gateway.run_shutdown import _effective_watchdog_leash

            leash = _effective_watchdog_leash(self) - elapsed - _gate_leash_reserve_s(self)
        except Exception:  # health: allow BLE001 -- an unmeasurable leash keeps the configured ceiling
            leash = None
        if leash is not None and leash < ceiling:
            ceiling = max(0.0, leash)
            logger.warning(
                "kanban gate: ceiling clamped to %.0fs (configured kanban.restart_gate_timeout=%.0fs) "
                "so the gate cannot outlive the shutdown watchdog (reserving the %.0fs drain budget "
                "plus %.0fs tail)", ceiling, configured, _drain_budget_s(self), _GATE_TAIL_RESERVE_S,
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
        owner_budget = _owner_silence_budget_s()
        if owner_budget is not None:
            # The invariant the config must satisfy: the card ceiling plus the drain that follows it
            # stays inside the worker's owner-silence budget with the drain's own room reserved.
            # Otherwise the gate burns the worker's patience and a run well under the ceiling
            # (30.11: 444s against 600s) still dies ``owner_lost`` instead of finishing. Warned, not
            # clamped: the configured value stays the operator's, and the journal names the number
            # that is safe.
            drain = _drain_budget_s(self)
            safe_ceiling = max(0.0, owner_budget - drain - _GATE_OWNER_RESERVE_S)
            if ceiling + drain + _GATE_OWNER_RESERVE_S > owner_budget:
                logger.warning(
                    "kanban gate: ceiling %.0fs plus the %.0fs drain exceeds the worker owner-silence "
                    "budget of %.0fs minus the %.0fs reserve — waiting workers will exit "
                    "``owner_lost`` when the gate reaches its own ceiling; keep "
                    "kanban.restart_gate_timeout at or below %.0fs",
                    ceiling, drain, owner_budget, _GATE_OWNER_RESERVE_S, safe_ceiling,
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

            leash = _effective_watchdog_leash(self) - elapsed - _gate_leash_reserve_s(self)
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

        The two halves carry DIFFERENT budgets (``kanban.restart_gate_timeout`` for cards,
        ``kanban.restart_gate_turn_timeout`` for turns). Both halves join the same open condition,
        but only the card half is worth a long fuse: an interrupted card is a lost run, while an
        interrupted chat/managed turn resumes on the next message. Charging the card ceiling for a
        live turn is what made every interactive restart take 600s; the turn budget (90s by default)
        bounds exactly that share. When cards alone are already over ``max_running`` the card ceiling
        governs — a turn does not shorten the wait the cards asked for.

        Logs exactly one journal line per count change plus one terminal line — ``kanban gate open:``
        when it opens, ``kanban gate timeout:`` on the ceiling — naming both budgets so an operator
        can reconstruct which one ran out from the journal alone.
        """
        from gateway.restart import restart_gate_settings

        settings = restart_gate_settings()
        card_ceiling_s, configured_s = self._kanban_gate_ceiling_s(ctx)
        turn_budget_s = min(max(0.0, settings.effective_turn_timeout_s), card_ceiling_s)
        max_running = settings.max_running
        poll_s = settings.poll_interval_s if settings.poll_interval_s > 0 else _FALLBACK_POLL_INTERVAL_S

        def _live_count() -> tuple[int, int]:
            """``(cards, turns)`` — ONE probe of each, so a logged line costs no extra read."""
            return self._kanban_running_count(), self._awaitable_turn_count()

        started = time.monotonic()
        turn_wait_started: float | None = None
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
                self._log_gate_open(ctx, running, cards, elapsed, card_ceiling_s, turn_budget_s,
                                    max_running, card_ceiling_s - elapsed, trouble=None)
                return running, False
            if card_ceiling_s <= 0:
                # configured timeout 0 (or no leash left): the documented "read once and proceed".
                logger.info("kanban gate open: running=%d after %.0fs (wait disabled)", running, elapsed)
                self._record_gate_leftover(ctx, running, 0.0)
                return running, False
            # The turn half only gets its own fuse once the cards are already within the ceiling:
            # with cards over the limit the wait is the cards' and the card ceiling governs it.
            if turns > 0 and cards <= max_running:
                if turn_wait_started is None:
                    turn_wait_started = time.monotonic()
                    logger.info(
                        "kanban gate: turns=%d hold the gate; the turn budget is %.0fs "
                        "(cards=%d within max_running=%d, card ceiling %.0fs)",
                        turns, turn_budget_s, cards, max_running, card_ceiling_s,
                    )
                if time.monotonic() - turn_wait_started >= turn_budget_s:
                    # Cards are done; only live turns remain, and their budget is spent. The drain
                    # gets no leftover: an interrupted turn resumes, so extending it here would
                    # rebuild the very stall this budget removes.
                    self._log_gate_open(ctx, running, cards, elapsed, card_ceiling_s, turn_budget_s,
                                        max_running, 0.0, trouble="turn budget spent")
                    return running, True
            remaining = card_ceiling_s - elapsed
            if remaining <= 0:
                logger.warning(
                    "kanban gate timeout: running=%d (cards=%d, turns=%d) after %.0fs "
                    "(cards_budget %.0fs, turns_budget %.0fs, ceiling %.0fs); proceeding to the "
                    "ordinary drain",
                    running, cards, turns, elapsed, card_ceiling_s, turn_budget_s, configured_s,
                )
                # The wait expired with cards still over the threshold: the drain is about to kill
                # their workers. Release them NOW, while this process knows WHY they die — back to
                # the queue with an explicit shutdown-interruption reason, no failure counted —
                # and tell the owner what was interrupted (t_2a93da51).
                await self._handle_gate_timeout(cards, turns)
                self._record_gate_leftover(ctx, running, 0.0)
                return running, True
            if turn_wait_started is not None and turn_budget_s > 0:
                # Never sleep past the turn budget: a 5s poll on a 90s budget is fine, a 5s poll on
                # a 2s budget would overshoot the only number an interactive restart can feel.
                remaining = min(remaining, max(0.0, turn_budget_s - (time.monotonic() - turn_wait_started)))
            await asyncio.sleep(min(poll_s, remaining) if remaining > 0 else poll_s)
            cards, turns = await asyncio.to_thread(_live_count)
            running = cards + turns

    def _log_gate_open(
        self, ctx: Any, running: int, cards: int, elapsed: float, card_ceiling_s: float,
        turn_budget_s: float, max_running: int, leftover_s: float, *, trouble: str | None,
    ) -> None:
        """One terminal line naming BOTH budgets, then record what the drain may inherit.

        ``leftover_s`` is what the gate did not spend of the CARD ceiling — the leftover the drain
        inherits for the runs the gate let through (card ``t_ba40345f``). It is zero when the gate
        opened on the turn budget or on the ceiling: nothing the cards were promised is left.
        """
        via = f", {trouble}" if trouble else ""
        if max_running >= 0 and card_ceiling_s > 0:
            _envelope = _systemd_stop_envelope_s()
            _envelope_text = "unknown" if _envelope is None else f"{_envelope:.0f}s"
            logger.info(
                "kanban gate open: running=%d (cards=%d) after %.0fs (cards_budget %.0fs, "
                "turns_budget %.0fs, envelope %s; max_running=%d%s)",
                running, cards, elapsed, card_ceiling_s, turn_budget_s, _envelope_text,
                max_running, via,
            )
        else:
            logger.info("kanban gate open: running=%d after %.0fs (wait disabled%s)", running, elapsed, via)
        self._record_gate_leftover(ctx, cards, leftover_s)

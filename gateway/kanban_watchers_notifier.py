# health: allow FILE_LINES -- AC-6 lane probe (owner decision 16.12): threads
# ``suppress_terminal_assignees`` through both classification seams (+3 over main 2071).
"""Kanban notifier: claim terminal task events per subscription and deliver them.

``GatewayKanbanWatchersMixin._kanban_notifier_watcher`` owns the loop and
the GC cadence; the per-tick claim (``_notifier_collect``) and the
per-subscription delivery (``_KanbanNotification``) live here.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
from functools import partial
from pathlib import Path
import weakref
from typing import Any, Callable, Optional

from agent.i18n import t

from gateway.kanban_watchers_common import _list_boards, _to_thread_process_service, logger
from gateway.owner_delivery_policy import (
    CLASS_FAILED,
    CLASS_FINAL_ARTIFACT,
    CLASS_NEEDS_ATTENTION,
    DECISION_QUESTION_CLIP,
    REASON_FOREIGN_USER,
    OwnerDeliveryConfig,
    artifact_paths,
    classify_kanban_event,
    decision_question_text,
    deliverable_artifacts,
    filter_artifacts,
    foreign_recipient,
    offlist_artifacts,
    record_delivered,
    record_suppressed,
)
from gateway.wake import session_owned_by_profile


def _kbc():
    from hermes_cli import kanban_db_connect
    return kanban_db_connect


def _kbn():
    from hermes_cli import kanban_db_notify
    return kanban_db_notify


def _is_dm(chat_type: Any) -> bool:
    """True for a private conversation (a person's own chat), False for group/channel/thread."""
    return (chat_type or "dm") == "dm"


def _duplicate_target_key(sub: dict) -> Optional[tuple]:
    """Identity under which two subscriptions deliver the SAME event to the SAME person.

    Mirrors ``kanban_db_notify.collapse_duplicate_dm_notify_subs`` exactly — same
    ``_IS_DM_SQL`` shape (DM row, no thread) and same (task, profile, platform, person)
    grouping. A group/channel/thread row is a separate audience and a ``local`` row next
    to a ``telegram`` row is two destinations, not a duplicate; grouping them together
    (as this check used to) made every ordinary two-channel card look broken.
    """
    if not _is_dm(sub.get("chat_type")) or (sub.get("thread_id") or ""):
        return None
    person = _person_key_of(sub)
    if not person:
        return None
    return (sub.get("task_id"), (sub.get("notifier_profile") or "").strip(),
            (sub.get("platform") or "").lower(), person)


# Groups already journalled by this process. The duplicate is a durable ROW, not a tick
# event: repeating the same warning every notifier tick (5s) buried every other line of
# the gateway log under it. Warn once per distinct group; a group that is folded away
# drops out of the current set, so a genuine recurrence is reported again.
_REPORTED_DUP_SUB_GROUPS: set[tuple] = set()
_REPORTED_DUP_SUB_LOCK = threading.Lock()


def _person_key_of(sub: dict) -> Optional[str]:
    """Person identity of a DM subscription: the numeric id, else the alt id.

    Mirrors ``kanban_db_notify._PERSON_KEY_SQL``: a Signal/Feishu row may carry
    only ``user_id_alt``, so keying the in-tick dedupe on ``user_id`` alone would
    still deliver twice for that person.
    """
    return (sub.get("user_id") or "").strip() or (sub.get("user_id_alt") or "").strip() or None


def _pin_first():
    """Machine-flow board resolution: env pins outrank the enumerated slug.

    The slug here came from ``list_boards()``, not from a user — on a box whose
    env pins ``HERMES_KANBAN_DB`` every board must resolve to the pinned file
    or the notifier reads per-slug DBs nobody writes (see
    ``kanban_db.pin_first_board_resolution``)."""
    from hermes_cli import kanban_db
    return kanban_db.pin_first_board_resolution()

# "status" covers dashboard drag-drop and `_set_status_direct()`.
# ``review_requested`` wakes the origin like a block but is not one;
# the task is not archived so later review cycles keep notifying.
# ``commented`` is here so a handoff note written after a card closed still reaches the
# subscribed chat — deliberately absent from ``_WAKE_KINDS``: a comment is information for
# the human, it must never start a worker turn (that is the OPS-16 bug this guards).
TERMINAL_KINDS = ("completed", "blocked", "gave_up", "crashed", "timed_out", "status", "archived", "unblocked", "block_loop_detected", "review_requested", "changes_requested", "commented", "claim_loop_detected", "failure_escalated")
# Kinds that hand a decision back to the origin, which must take a turn.
# status/archived/unblocked are bookkeeping.
_WAKE_KINDS = ("completed", "gave_up", "crashed", "timed_out", "blocked", "review_requested", "changes_requested", "block_loop_detected")
# Statuses where a card still genuinely awaits the OWNER's attention. A decision event
# (blocked / needs_input / block_loop / sticky give-up) is only actionable while the card is in
# one of these. If by delivery time it has moved on — resumed to ready/running/todo/scheduled,
# or closed to done/archived — the decision is a stale echo of a state that no longer holds and
# must not wake the live conversation (a full agent turn about a card nobody is waiting on).
_ATTENTION_CARD_STATUSES = frozenset({"blocked", "triage", "review"})


def wake_event_key(task_id: str, events) -> str:
    """``"<task_id>:<highest event id>"`` — the reproducible name of ONE card wake.

    The producer's identity for a wake must be the event it announces, never a random tail: the
    admission key is (principal, target, request) and it is what makes a re-delivery land on the
    wake it already created. Events of a batch are the claimed rows of one subscription tick; their
    high-water mark names the batch, and each wake group (the diagnostic split) has its own list.
    ``""`` when the rows carry no id at all — the identity then falls back to a fresh uuid4.
    """
    ids = [int(getattr(ev, "id", 0) or 0) for ev in (events or ())]
    return f"{task_id}:{max(ids)}" if ids else ""


def diagnostic_event(ev) -> bool:
    """Infrastructure attention is distinct from an explicit owner decision."""
    if ev.kind in {"crashed", "timed_out", "gave_up"}:
        return True
    if ev.kind in {"blocked", "block_loop_detected"}:
        return (ev.payload or {}).get("kind") != "needs_input"
    return ev.kind == "status" and (ev.payload or {}).get("status") in {"blocked", "triage"}


# Failure kinds that are only meaningful while the card still needs someone. On a card that
# already reached a terminal status they are a stale echo of an attempt that outlived its own
# handoff — paging the owner about them is a false alarm on closed work.
_STALE_ON_CLOSED_CARD_KINDS = frozenset({"crashed", "timed_out", "gave_up", "failure_escalated"})
_CLOSED_CARD_STATUSES = frozenset({"done", "archived"})
# Journal kinds that record the card BECOMING terminal. ``tasks.completed_at`` is not enough:
# a card can be archived without ever completing, and that column then stays NULL.
_CLOSURE_EVENT_KINDS = ("completed", "archived")
# Journal kinds that put the card BACK IN PLAY after a terminal transition. A failure that
# follows one of these belongs to a live attempt, not to the finished handoff.
_REOPEN_EVENT_KINDS = (
    "created", "promoted", "unblocked", "claimed", "spawned", "worker_bound",
    "scheduled", "review_requested", "changes_requested", "respawn_guarded",
)


_CLOSED_ANCESTOR_STATUSES = frozenset({"done", "archived"})
# Bound for the recursive ancestor walk: a malformed (cyclic) link graph must not hang a tick.
_ANCESTOR_WALK_LIMIT = 200


def has_open_ancestor(conn: Any, task_id: str) -> bool:
    """Whether any transitive ancestor of ``task_id`` is still open (not done/archived).

    A card finished under an open parent is an intermediate step of a bigger card, so
    its completion is machine flow for the owner, not a deliverable. Cycle-safe and
    never raises: an unreadable graph counts as "open" (the conservative side — better
    to stay quiet in Telegram than to page the owner for a sub-step).
    """
    try:
        seen: set[str] = {task_id}
        frontier = [task_id]
        while frontier:
            current = frontier.pop()
            rows = conn.execute(
                "SELECT p.id, p.status FROM task_links l JOIN tasks p ON p.id = l.parent_id "
                "WHERE l.child_id = ?",
                (current,),
            ).fetchall()
            for row in rows:
                parent_id = row["id"] if hasattr(row, "keys") else row[0]
                status = row["status"] if hasattr(row, "keys") else row[1]
                if parent_id in seen:
                    continue
                if str(status) not in _CLOSED_ANCESTOR_STATUSES:
                    return True
                if len(seen) >= _ANCESTOR_WALK_LIMIT:
                    return True
                seen.add(parent_id)
                frontier.append(parent_id)
    except Exception:  # health: allow BLE001 -- a graph read must never break delivery
        return True
    return False


def _epochs_for(conn: Any, task_id: str, kinds: tuple) -> list[int]:
    """Every journal stamp of ``kinds`` for ``task_id``, ascending. Never raises."""
    placeholders = ",".join("?" * len(kinds))
    try:
        rows = conn.execute(
            f"SELECT created_at FROM task_events WHERE task_id = ? AND kind IN ({placeholders}) "
            "ORDER BY created_at",
            (task_id, *kinds),
        ).fetchall()
    except Exception:  # a journal read must never break delivery
        return []
    out: list[int] = []
    for row in rows:
        try:
            stamp = row[0] if not hasattr(row, "keys") else row["created_at"]
            out.append(int(stamp))
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    return out


def card_closures(conn: Any, task_id: str, task: Any = None) -> list[int]:
    """Every known moment ``task_id`` became terminal, ascending — [] when unknown.

    The board journal is the primary source (``completed``/``archived`` events), because
    ``tasks.completed_at`` is NULL on cards archived without completing — exactly the two
    cards of the 21.11 incident, archived 00:27:18 with ``completed_at IS NULL``.
    """
    stamps = _epochs_for(conn, task_id, _CLOSURE_EVENT_KINDS)
    if stamps:
        return stamps
    # Legacy rows (pre-journal or hand-migrated archives) may still carry completed_at.
    completed_at = getattr(task, "completed_at", None) if task is not None else None
    try:
        return [int(completed_at)] if completed_at else []
    except (TypeError, ValueError):
        return []


def event_is_stale_for_closed_card(ev, task, closure_ts: Optional[int] = None) -> bool:
    """True when ``ev`` reports a failure booked AFTER the card had already gone terminal.

    The worker hands the card off, its conversation turn keeps running for a while, and
    the leftover attempt is then booked as ``timed_out``/``crashed``/``gave_up`` — after
    the card is ``done``. That event describes an attempt nobody can act on, so it must
    not become a ping or a wake in the owner's chat.

    The evidence is the ORDER OF EVENTS, not the card's status at delivery time. A card
    can be closed long before the notifier reaches its events (processing lag, a gateway
    restart, the nightly archive sweep); suppressing on status alone silently swallowed
    five real crashes on 21.11.2026 (``t_48888b47``/``t_d9ceb3ac``: events at 00:17:49…
    00:19:51, card archived 00:27:18 — 569 s later). So:

    * a failure on a card that is not terminal is real — always delivered;
    * a failure WITHOUT a known closure time cannot be justified as stale — delivered;
    * a failure that happened BEFORE the closure is real — always delivered;
    * only a failure booked after the closure is the stale echo of a finished handoff.

    ``closure_ts`` is the last terminal transition at or before this event (see
    :func:`closure_before_event`); None means "no evidence", which never suppresses.
    """
    if ev.kind not in _STALE_ON_CLOSED_CARD_KINDS:
        return False
    if str(getattr(task, "status", "") or "") not in _CLOSED_CARD_STATUSES:
        return False
    if closure_ts is None:
        return False
    try:
        event_ts = int(getattr(ev, "created_at", 0) or 0)
    except (TypeError, ValueError):
        return False
    return event_ts > int(closure_ts)


def closure_before_event(
    conn: Any, task_id: str, event_ts: int, closures: Optional[list[int]] = None,
    task: Any = None,
) -> Optional[int]:
    """The card's last terminal transition at or before ``event_ts`` — None when there is none.

    Only a closure the failure could actually have outlived counts. A *later* archive (the
    nightly sweep, a day-old ``archived`` event) says nothing about an attempt that had
    already finished, and treating it as the closure would resurrect exactly the false
    alarms OPS-16 removed (``t_6018df99``: ``completed`` 02:05:10, ``timed_out`` 02:07:04,
    armed a day later).

    A failure that follows an event putting the card back in play belongs to a live attempt
    and is delivered: the card was NOT closed at that moment, whatever an older stamp says.
    """
    stamps = closures if closures is not None else card_closures(conn, task_id, task)
    eligible = [ts for ts in stamps if ts <= int(event_ts)]
    if not eligible:
        return None
    closure = max(eligible)
    reopened = [ts for ts in _epochs_for(conn, task_id, _REOPEN_EVENT_KINDS)
                if closure < ts <= int(event_ts)]
    if reopened:
        return None
    return closure


# Consecutive send failures (adapter raised OR reported SendResult(success=False))
# before a sub is dropped as a dead chat. 12 ≈ 60s at the 5s cadence: a transient
# API outage must not permanently unsubscribe a live review-gate channel.
# Subscriptions are removed only when the task reaches the irreversible archived status. ``done`` is
# reversible in review/controller flows, so removing its subscription would silence a later reopen. We used
# to also unsub on any terminal event kind (gave_up / crashed / timed_out / blocked), but that silently
# dropped the user out of the loop whenever the dispatcher respawned the task: a worker that crashes, gets
# reclaimed, runs again, and crashes a second time would only notify on the first crash because the
# subscription was deleted after the first event. Same shape as the reblock-after-unblock cycle that PR
# #22941 fixed for `blocked`. Keeping the subscription alive until the task is archived lets the cursor
# (advanced atomically by claim_unseen_events_for_sub) handle dedup, and any retry-loop event reaches the
# user. Per-subscription send-failure counter. Adapter.send raising means the chat is dead (deleted, bot
# kicked, etc.) — after N consecutive send failures the sub is dropped so we don't spin against a dead chat
# every 5 seconds forever. A genuinely dead chat still drops, just ~60s later — a fine trade for an
# unattended gate where a false drop means silent work pileup.
MAX_SEND_FAILURES = 12

_LOCAL_PATH_RE = re.compile(r"(?<![\w:/])(?:/(?:Users|home|private|tmp|var|etc|workspace)/[^\s,;]+|" r"[A-Za-z]:\\[^\s,;]+)")


def _safe_review_reason(value: Any, limit: int = 160) -> str:
    """Return a mobile-friendly review reason safe for external delivery."""
    from agent.redact import redact_sensitive_text

    reason = redact_sensitive_text("" if value is None else str(value), force=True, redact_url_credentials=True)
    reason = " ".join(_LOCAL_PATH_RE.sub("[local path]", reason).split())
    if len(reason) > limit:
        reason = reason[: limit - 1].rstrip() + "…"
    return reason


def _wake_scope_id(adapter: Any, sub: dict) -> Optional[str]:
    """Return the tenant scope (Slack workspace) a subscription's wake keys to.

    ``build_session_key()`` includes ``scope_id`` on multi-tenant platforms,
    so the wake must carry the same scope as inbound messages. Persisted
    ``delivery_metadata`` wins (it records the creating scope); the adapter's
    live chat → scope map only covers rows without metadata. ``None`` means
    unscoped, matching an unscoped platform's key.
    """
    delivery_meta = sub.get("delivery_metadata")
    if isinstance(delivery_meta, dict):
        for key in ("scope_id", "guild_id", "slack_team_id", "team_id"):
            value = delivery_meta.get(key)
            if value:
                return str(value)
    resolver = getattr(adapter, "scope_id_for_chat", None)
    if not callable(resolver):
        return None
    try:
        resolved = resolver(str(sub.get("chat_id") or ""))
    except Exception as exc:
        # An adapter-side lookup failure yields no scope, never an error.
        logger.debug("kanban notifier: scope lookup failed for chat %s: %s", sub.get("chat_id"), exc, exc_info=True)
        return None
    return str(resolved) if resolved else None


_ANCHORLESS_WARNED: set[tuple] = set()


def _warn_anchorless_thread_sub_once(sub: dict, platform: str) -> None:
    """A thread-shaped subscription without ``parent_chat_id`` cannot match a channel-level
    ``profile_routes`` entry, so the fail-closed route gate skips it on every tick. Say so ONCE per
    row at WARNING — a subscription that can never deliver was invisible below DEBUG (#110919)."""
    metadata = sub.get("delivery_metadata") or {}
    thread_like = bool(sub.get("thread_id")) or (sub.get("chat_type") or metadata.get("chat_type")) in {
        "thread", "forum", "forum_post", "forum-post", "topic"}
    if not thread_like or metadata.get("parent_chat_id"):
        return
    key = (sub.get("task_id"), platform, sub.get("chat_id"), sub.get("thread_id") or "")
    if key in _ANCHORLESS_WARNED:
        return
    _ANCHORLESS_WARNED.add(key)
    logger.warning(
        "kanban notifier: subscription for %s on %s thread %s has no parent_chat_id anchor and matched no "
        "profile route; it will not be delivered. Re-subscribe with `hermes kanban notify-subscribe ... "
        "--parent-chat-id <channel id> [--guild-id <guild id>]`.",
        sub.get("task_id"), platform, sub.get("chat_id"),
    )


_UNROUTABLE_WARNED: set[tuple] = set()


def _warn_unroutable_sub_once(sub: dict, platform: Any, message: str, *extra_args: Any) -> None:
    """A routed subscription the credential gate fail-closes is a permanent dead-end: delivery
    rewinds every tick with only a DEBUG line. Say so ONCE per row at WARNING, mirroring
    ``_warn_anchorless_thread_sub_once`` (#115460)."""
    key = (sub.get("task_id"), platform, sub.get("chat_id"), sub.get("thread_id") or "")
    if key in _UNROUTABLE_WARNED:
        return
    _UNROUTABLE_WARNED.add(key)
    logger.warning(message, sub.get("task_id"), getattr(platform, "value", platform),
                   sub.get("chat_id"), *extra_args)


def _platform_names(mapping: Any) -> set[str]:
    """Lower-cased platform names of an adapters mapping (Platform enums or strings)."""
    return {getattr(platform, "value", str(platform)).lower() for platform in mapping}


def _adapter_for_subscription(runner: Any, platform: Any, sub: dict, owner_profile: Optional[str]) -> Any:
    """Resolve a durable route without turning a missing secondary bot into primary authority."""
    adapter = runner._authorization_adapter(platform, owner_profile)
    config = getattr(runner, "config", None)
    if not getattr(config, "multiplex_profiles", False):
        return adapter
    primary = runner.adapters.get(platform)
    if adapter is not None and adapter is not primary:
        return adapter
    profile = owner_profile or getattr(runner, "_kanban_notifier_profile", None)
    primary_profile = getattr(runner, "_primary_profile_name", None) or runner._active_profile_name()
    profile = profile or primary_profile
    # A profile holding its OWN adapter for this platform is an independent credential boundary —
    # ``_authorization_adapter`` already answered for it, so the primary never stands in. Adapters
    # on OTHER platforms do not gate this one: the primary bot is the only credential serving the
    # pinned chat, for inbound turns and for these notifications alike (#115460).
    own_adapters = (getattr(runner, "_profile_adapters", {}) or {}).get(profile) or {}
    if getattr(platform, "value", str(platform)).lower() in _platform_names(own_adapters):
        return None
    metadata = sub.get("delivery_metadata") or {}
    guild = metadata.get("scope_id") or metadata.get("guild_id")
    parent = metadata.get("parent_chat_id")
    chat, thread = sub.get("chat_id"), sub.get("thread_id") or None
    user_id = sub.get("user_id") or None
    thread_like = bool(thread) or (sub.get("chat_type") or metadata.get("chat_type")) in {
        "thread", "forum", "forum_post", "forum-post", "topic",
    }
    # Preserve canonical route order, including equal-specificity ties. An older
    # row missing an anchor must not skip a potentially winning route. Reuse the
    # route's matcher (including platform-specific identity aliases), not a second
    # hand-maintained equality implementation.
    for route in getattr(config, "profile_routes", None) or []:
        # The notifier CHOOSES its bot, so the route's own ``bot_profile`` is the
        # receiving-bot identity: match the destination discriminators and resolve the
        # serving adapter from that bot. A shared bot owned by a secondary profile lives in
        # ``_profile_adapters``, not in the primary's map — passing no ``adapter_profile``
        # made every ``bot_profile`` route never match, freezing personal-stamp subs.
        if route.matches(platform.value, guild_id=guild, chat_id=chat,
                         thread_id=thread, parent_chat_id=parent,
                         adapter_profile=route.bot_profile, user_id=user_id):
            if route.profile != profile:
                _warn_unroutable_sub_once(
                    sub, platform,
                    "kanban notifier: subscription for %s on %s chat %s is stamped with profile %s but a "
                    "profile_routes entry pins that chat to profile %s; it will not be delivered. "
                    "Re-subscribe with `hermes kanban notify-subscribe ... --notifier-profile %s`.",
                    profile, route.profile, route.profile)
                return None
            from gateway.run import _multiplex_profile_homes
            served = {name for name, _home in _multiplex_profile_homes(config)}
            if profile not in served:
                return None
            adapter = runner._adapters_for_profile(route.bot_profile).get(platform)
            if adapter is None:
                _warn_unroutable_sub_once(
                    sub, platform,
                    "kanban notifier: subscription for %s on %s chat %s is routed to profile %s whose "
                    "%s bot is not live in this gateway; it will not be delivered.",
                    route.profile, getattr(platform, "value", platform))
            return adapter
        if route.matches(platform.value, guild_id=guild or route.guild_id, chat_id=chat,
                         thread_id=thread, parent_chat_id=parent or (route.chat_id if thread_like else None),
                         user_id=user_id or route.user_id, adapter_profile=route.bot_profile):
            return None
    # A stateless (api_server) subscription carries a RAW session id, not a routable chat, so no
    # profile_routes entry can anchor it — and a platform-wide api_server route would deny the
    # default profile's own api_server destinations. The shared listener mirrors /p/<profile>/ for
    # every served profile, so the owner's own session store is the proof: authorize exactly the
    # session that lives in the served profile's state.db, never the platform. The default profile
    # keeps the historical fallthrough below (no store read).
    if profile != primary_profile and getattr(platform, "value", platform) == "api_server" \
            and session_owned_by_profile(config, profile, chat):
        return primary
    if profile == primary_profile and primary is None:
        # The stamp names THIS gateway but no adapter for the platform is live here:
        # a permanent dead-end, so journal it once instead of rewinding in silence.
        _warn_unroutable_sub_once(
            sub, platform,
            "kanban notifier: subscription for %s on %s chat %s is stamped with profile %s but this "
            "gateway holds no %s adapter; it will not be delivered.",
            profile, getattr(platform, "value", platform))
    return primary if profile == primary_profile else None


def _policy_artifact_payload(task_id: str, platform: str, chat_id: str, event_payload: Any,
                             extensions) -> Optional[dict]:
    """The payload handed to the shared delivery path under the owner policy.

    The owner's standing rule is that ``only`` final artifacts reach their Telegram chat —
    "без каких-то джейсонов, промежуточных скриптов на питоне". The whitelist
    (``owner_delivery_policy.artifact_extensions``) is therefore the GATE here again: a ``.py``,
    ``.json``, ``.jsonl``, ``.sh``, ``.slice``, ``.diff`` or ``.log`` produced along the way stays
    on the board. A file the card marks as final (``final: true`` on the payload,
    ``final_artifacts: [...]`` or an ``artifacts`` entry ``{"path": ..., "final": true}``) rides
    out anyway, so a legitimate final ``.md`` report is not lost to its suffix.

    Every suppressed file is journalled with ``service:extension:<ext>`` — a file the owner does
    not get is never a silent disappearance. ``None`` is returned when nothing survives the gate:
    the caller still sent the text ping, so the card's closing remains visible.
    """
    raw = (event_payload or {}).get("artifacts") if isinstance(event_payload, dict) else None
    entries = raw if isinstance(raw, (list, tuple)) else ()
    delivered, suppressed = deliverable_artifacts(entries, extensions, payload=event_payload)
    for path in suppressed:
        record_suppressed(
            task_id=task_id,
            event_kind="completed",
            platform=platform,
            chat_id=chat_id,
            reason=f"service:extension:{Path(path).suffix.lower() or '<none>'}",
            artifacts=[Path(path).name],
        )
    return {"artifacts": delivered} if delivered else None


def _journal_offlist(task_id: str, platform: str, chat_id: str, event_payload: Any,
                     extensions) -> None:
    """Record, per artifact the owner's list would have hidden, that it rode out anyway.

    Kept for callers that deliver past the list on purpose (desktop mirror diagnostics). The
    Telegram gate does NOT use it: the files it once excused are suppressed there and journalled
    by :func:`_policy_artifact_payload` as ``service:extension:<ext>``.
    """
    raw = (event_payload or {}).get("artifacts") if isinstance(event_payload, dict) else None
    for path in offlist_artifacts(raw if isinstance(raw, (list, tuple)) else (), extensions):
        record_delivered(
            task_id=task_id,
            event_kind="completed",
            platform=platform,
            chat_id=chat_id,
            reason=f"delivered_despite_extension_list:{Path(path).suffix.lower() or '<none>'}",
        )


def _owner_delivery_config() -> OwnerDeliveryConfig:
    """``kanban.owner_delivery_policy`` from the active profile's effective config.

    Read once per tick (not at import) so flipping ``enabled`` is a live rollback: the
    next tick delivers the old way. An unreadable config keeps the shipped defaults.
    """
    try:
        from hermes_cli.config import load_config

        cfg = load_config()
        kanban_cfg = cfg.get("kanban", {}) if isinstance(cfg, dict) else {}
    except Exception as exc:  # health: allow BLE001 -- config read is optional; defaults apply
        logger.debug("kanban notifier: cannot read owner delivery policy (%s); using defaults", exc)
        kanban_cfg = {}
    return OwnerDeliveryConfig.from_config(kanban_cfg)


def _task_origin_binding(task: Any) -> tuple[str, str]:
    """``(platform, chat_id)`` of the card's setting-chat binding, or ``("", "")``.

    The binding stamped on the task row (owner rule 14.12.2026) is the ONLY
    legitimate delivery address of a card's results — the session store is no
    longer consulted, because the binding is written at creation from the setting
    context and inherited by children, while a session lookup can resolve to a
    chat the card was merely discussed in afterwards. ``origin_platform ==
    'unknown'`` (the explicit "address unrecoverable" marker) and empty columns
    both mean unbound: an unbound card is journalled ``no-origin-chat``, never
    delivered to a guessed or "similar" chat.
    """
    from hermes_cli.kanban_db import ORIGIN_UNKNOWN
    platform = str(getattr(task, "origin_platform", "") or "").strip().lower()
    chat_id = str(getattr(task, "origin_chat_id", "") or "").strip()
    if not platform or platform == ORIGIN_UNKNOWN or not chat_id:
        return "", ""
    return platform, chat_id


# --- Collection (runs in a worker thread) ---


class _Collector:
    """One tick's claim state: which profiles/platforms this gateway serves and the GC gate."""

    def __init__(self, runner: Any, kb: Any, *, notifier_profile: Optional[str], gc_due: bool, gc_retention_days: int) -> None:
        self.runner = runner
        self.kb = kb
        self.notifier_profile = notifier_profile
        self.gc_due = gc_due
        self.gc_retention_days = gc_retention_days
        self.deliveries: list[dict] = []
        # Owner delivery policy (default: Telegram gets decisions and final deliverables only).
        # Read per tick and matched against each subscription's platform, so desktop/local,
        # api_server and cron keep the pre-policy behaviour byte for byte.
        self.owner_policy = _owner_delivery_config()
        self.include_unowned = runner._owns_kanban_dispatcher_lock()
        self.profile_adapters = getattr(runner, "_profile_adapters", {})
        self.notifier_profiles = {notifier_profile}
        self.notifier_profiles.update(str(p).strip() for p in self.profile_adapters if str(p).strip())
        config = getattr(runner, "config", None)
        if getattr(config, "multiplex_profiles", False):
            # A route is served by THIS process when its bot (``bot_profile``, None = the
            # primary's bot) holds a live adapter for the route's platform. The shared-bot
            # topology puts every user route behind a secondary profile's bot, so checking
            # only the primary's adapters left every personal route profile out of the claim
            # set — their subscriptions were never listed, never claimed (frozen cursors).
            bot_platforms = {None: _platform_names(runner.adapters)}
            for _prof, _adapters in (self.profile_adapters or {}).items():
                bot_platforms[str(_prof).strip()] = _platform_names(_adapters)
            self.notifier_profiles.update(
                route.profile for route in config.profile_routes
                if route.enabled and route.platform in bot_platforms.get(route.bot_profile, set())
            )
        # Include every platform any secondary profile has live. This is only a
        # coarse pre-filter; exact destination authorization runs before claim
        # and again at delivery, rewinding if the route or adapter changed.
        self.active_platforms = _platform_names(runner.adapters).union(
            *(_platform_names(m) for m in self.profile_adapters.values()))

    def collect(self) -> list[dict]:
        if not self.active_platforms:
            logger.debug("kanban notifier: no connected adapters; skipping tick")
            return self.deliveries
        # Poll each resolved DB path once: several slugs can map to one DB when
        # HERMES_KANBAN_DB pins the board path. The whole tick resolves pin-first:
        # on a dispatcher-pinned box each enumerated slug must map to the pinned
        # DB, never to that slug's own (empty) physical file.
        kb = self.kb
        with _pin_first():
            seen_db_paths: set[str] = set()
            for board_meta in _list_boards(kb):
                slug = board_meta.get("slug") or kb.DEFAULT_BOARD
                db_path = board_meta.get("db_path")
                try:
                    resolved_db_path = str(Path(db_path).expanduser().resolve()) if db_path else str(kb.kanban_db_path(slug).resolve())
                except Exception:
                    resolved_db_path = f"slug:{slug}"
                if resolved_db_path in seen_db_paths:
                    logger.debug("kanban notifier: skipping duplicate board slug %s for DB %s", slug, resolved_db_path)
                    continue
                seen_db_paths.add(resolved_db_path)
                self.collect_board(slug)
        self._dedupe_dm_deliveries()
        return self.deliveries

    def _dm_delivery_survivor(self, indices: list[int]) -> int:
        """Which duplicate DM delivery survives one tick (same rule as ``kanban_db_notify``).

        The card's setting chat (``task.origin_chat_id``) wins when it is one of the
        rows; otherwise the most recently ACTIVE row (one whose ping cursor moved),
        and only then the newest ``created_at``.
        """
        origin_chat = ""
        for i in indices:
            task = self.deliveries[i].get("task")
            origin_chat = str(getattr(task, "origin_chat_id", "") or "").strip()
            if origin_chat:
                break
        if origin_chat:
            for i in indices:
                sub = self.deliveries[i]["sub"]
                if str(sub.get("chat_id") or "").strip() == origin_chat:
                    return i
        active = [
            i for i in indices
            if int(self.deliveries[i]["sub"].get("last_ping_event_id") or 0) > 0
        ]
        pool = active or indices
        return max(pool, key=lambda i: self.deliveries[i]["sub"].get("created_at") or 0)

    def _dedupe_dm_deliveries(self) -> None:
        """Deliver at most one message per (task, platform, person) in a tick.

        The DB layer keeps a single DM row per person, but a board written by an
        older build (or a concurrent subscribe from two sessions) can still carry
        several. Every row claims its own unseen events and atomically advances
        its own cursor, and the rows' cursors differ (that is how the duplicates
        were born: they were subscribed at different times and lived different
        lives). Dropping a delivery without moving its events would therefore
        strand everything only that row had claimed — both cursors are already
        past it, so nothing would ever re-deliver it (silence instead of a ping).

        The survivor is the newest row (the person's last active channel); its
        event list becomes the UNION of every collapsed delivery's events,
        deduplicated by event id and sorted ascending, and its cursor span is
        widened to ``min(old_cursor)..max(cursor)`` so a failed delivery rewinds
        over the whole merged range instead of only the survivor's own slice.
        Group and thread subs are left alone: there the chat is the audience.
        """
        groups: dict[tuple, list[int]] = {}
        for index, delivery in enumerate(self.deliveries):
            sub = delivery.get("sub") or {}
            person = _person_key_of(sub)
            if not person or not _is_dm(sub.get("chat_type")):
                continue
            # ``board`` is part of the key: deliveries from two boards live in two
            # DBs, and a merged cursor would be written to the survivor's board only.
            key = (delivery.get("board"), sub.get("task_id"),
                   (sub.get("platform") or "").lower(), person)
            groups.setdefault(key, []).append(index)

        replacements: dict[int, dict] = {}
        dropped: set[int] = set()
        for (board, task_id, platform, person), indices in groups.items():
            if len(indices) < 2:
                continue
            survivor_index = self._dm_delivery_survivor(indices)
            survivor = dict(self.deliveries[survivor_index])
            by_id: dict[int, Any] = {}
            for i in indices:
                for ev in self.deliveries[i].get("events") or []:
                    by_id[int(getattr(ev, "id", 0) or 0)] = ev
            categories: dict = {}
            for i in indices:
                categories.update(self.deliveries[i].get("categories") or {})
            events = [by_id[eid] for eid in sorted(by_id)]
            old_cursor = min(int(self.deliveries[i].get("old_cursor") or 0) for i in indices)
            cursor = max(int(self.deliveries[i].get("cursor") or 0) for i in indices)
            survivor.update({"events": events, "old_cursor": old_cursor,
                             "cursor": cursor, "categories": categories})
            replacements[survivor_index] = survivor
            dropped.update(indices)
            dropped.discard(survivor_index)
            logger.info(
                "kanban notifier: suppressed %d duplicate DM delivery row(s) for %s person=%s "
                "on %s; kept chat_id=%s, merged %d event(s) (cursor %d→%d)",
                len(indices) - 1, task_id, person, platform,
                survivor["sub"].get("chat_id"), len(events), old_cursor, cursor,
            )
        if not dropped:
            return
        kept: list[dict] = []
        for index, delivery in enumerate(self.deliveries):
            if index in replacements:
                kept.append(replacements[index])
            elif index in dropped:
                continue
            else:
                kept.append(delivery)
        logger.info("kanban notifier: suppressed %d duplicate DM delivery row(s) in this tick "
                    "(one message per person per task)", len(dropped))
        self.deliveries = kept

    def _board_has_subs(self, slug: str) -> bool:
        """Cheap read-only probe before the writable connect() (schema init, WAL
        sidecars, checkpoints); a probe failure falls back to the writable open."""
        try:
            count = _kbn().count_notify_subs(
                board=slug, notifier_profiles=self.notifier_profiles, include_unowned=self.include_unowned)
        except Exception as exc:
            logger.debug("kanban notifier: read-only subscription probe failed "
                         "for board %s (%s); falling back to writable open", slug, exc)
            return True
        if count == 0:
            logger.debug("kanban notifier: board %s has no subscriptions owned by %s; skipping open",
                         slug, sorted(self.notifier_profiles))
        return count != 0

    def _log_duplicate_subs(self, subs: list[dict]) -> None:
        """Journal cards carrying several DM subscriptions of the SAME person.

        Two live DM subscriptions of one person on one card deliver every event twice (two
        chats, two admissions, two wake turns) — the second independent cause of the
        duplicated ``crashed`` notices. Collapsing them is an operator decision on a durable
        row, so this only names the pairs; ``hermes kanban notify-unsubscribe <task>
        <platform> <chat>`` is the existing way to fold one away. Nothing is deleted here.

        Warned once per distinct group per process: the row persists, so re-emitting it on
        every tick (5s) turned this audit hint into the overwhelming majority of the gateway
        log. A group that disappears stops being reported; if it comes back it warns again.
        """
        seen: dict[tuple, list[str]] = {}
        for sub in subs:
            key = _duplicate_target_key(sub)
            if key is None:
                continue
            seen.setdefault(key, []).append(
                ":".join(filter(None, (sub.get("platform") or "", sub.get("chat_id") or "",
                                       sub.get("thread_id") or ""))))
        duplicates = {key: targets for key, targets in seen.items() if len(targets) > 1}
        with _REPORTED_DUP_SUB_LOCK:
            # Forget groups that no longer exist so a recurrence is journalled again.
            _REPORTED_DUP_SUB_GROUPS.intersection_update(duplicates)
            fresh = [key for key in duplicates if key not in _REPORTED_DUP_SUB_GROUPS]
            _REPORTED_DUP_SUB_GROUPS.update(fresh)
        for key in fresh:
            task_id, profile, _platform, _person = key
            targets = duplicates[key]
            logger.warning(
                "kanban notifier: card %s has %d subscriptions for profile %r (%s); every terminal "
                "event is delivered once per subscription — collapse with "
                "`hermes kanban notify-unsubscribe %s <platform> <chat>`",
                task_id, len(targets), profile or "<unowned>", ", ".join(targets), task_id)

    def _gc_stale_subs(self, conn: Any, slug: str) -> None:
        """Best-effort stale-sub sweep: a failed sweep never blocks delivery; the next hourly gate retries."""
        try:
            _purged = _kbn().purge_stale_done_notify_subs(conn, max_age_days=self.gc_retention_days)
            if _purged:
                logger.info("kanban notifier: purged %d stale done/blocked-task subscription(s) on board %s (retention %dd)",
                            _purged, slug, self.gc_retention_days)
        except Exception as _gc_exc:
            logger.debug("kanban notifier: stale-sub GC failed for board %s: %s", slug, _gc_exc)

    def _journal_unsubscribed_terminal_events(self, conn: Any, slug: str) -> None:
        """Leave a suppression row for every decision/final event no subscription can deliver.

        Runs only for the board-wide owner (dispatcher lock holder). A ``completed``/``blocked``
        on a card with no notify subscription has no recipient and is never claimed by the
        per-subscription loop, and a decision that EVERY subscription was born above (created
        after it, caught-up past it) is never claimable either — without this both vanish with
        no journal trail. Each event is marked once in ``kanban_unsubscribed_terminal_events``
        so the journal gets exactly one row per event (reason ``no-subscription`` or
        ``sub-born-above-event``), not a flood on every tick. A failure here only skips
        this tick's journaling; it never changes delivery and is retried on the next.
        """
        try:
            _kbn()._ensure_unsubscribed_terminal_table(conn)
            for row in _kbn().unsubscribed_terminal_events(conn):
                # An unbound card gets the more fundamental reason: its result has
                # no legitimate recipient at all (owner rule 14.12.2026), not just
                # a missing subscription.
                task = self.kb.get_task(conn, row["task_id"])
                unbound = not _task_origin_binding(task)[0]
                reason = "no-origin-chat" if unbound else (row.get("reason") or "no-subscription")
                if record_suppressed(
                    task_id=row["task_id"],
                    event_kind=row["event_kind"],
                    platform=f"board:{slug}",
                    chat_id="<no-subscription>",
                    reason=reason,
                ):
                    _kbn().mark_unsubscribed_terminal_event(
                        conn, event_id=row["event_id"],
                        task_id=row["task_id"], event_kind=row["event_kind"],
                    )
                    logger.info(
                        "kanban notifier: journaled unsubscribed %s for %s on board %s "
                        "(no subscription to deliver to)",
                        row["event_kind"], row["task_id"], slug,
                    )
        except Exception as _j_exc:
            logger.debug("kanban notifier: unsubscribed-terminal journaling failed on board %s: %s",
                         slug, _j_exc)

    def _mission_root_payload(self, conn: Any, sub: dict) -> Optional[dict]:
        """When this subscription's card is a *mission root* that has fully closed, return the
        mission-terminal summary; else None.

        A card is a mission root (``not has_open_ancestor``) and the mission is terminal when
        every card connected to it is ``done``/``archived`` (none ``blocked``/``running``). This
        is the ``mission_terminal`` event — a real mission handed to the owner — as opposed to a
        single card's ``final``. Read-only; returns None for an open/subscript mission so the
        ordinary final path is untouched.
        """
        try:
            from gateway import kanban_mission_terminal as kmt
        except Exception:  # health: allow BLE001 -- feature must never break the tick
            return None
        task_id = sub["task_id"]
        if has_open_ancestor(conn, task_id):
            return None  # not a root: intermediate card, not a mission closure
        try:
            summary = kmt.collect_mission(conn, task_id)
        except Exception:  # health: allow BLE001 -- read-only probe must never break the tick
            logger.warning("kanban notifier: mission-terminal read failed for %s", task_id, exc_info=True)
            return None
        if not kmt.should_deliver_mission(summary):
            # Mission NOT over (a card is blocked/running/…): this is the negative control —
            # the "всё готово" wake must not fire; unclosed cards are listed in the summary.
            return None
        if len(summary.get("cards") or []) <= 1:
            # A lone card closing is that card's FINAL, not a mission closure. Routing it
            # through the mission route would dedup its re-close (a corrected completion must
            # re-deliver — the done→reopen→re-complete contract) and would wake even a
            # notify-only subscription. The mission_terminal event is for a connected
            # component; single-card closes stay on the ordinary final path.
            return None
        return summary

    def _claim_for_sub(self, conn: Any, slug: str, sub: dict) -> Optional[dict]:
        """Claim one subscription's unseen events; None when skipped or nothing new."""
        owner_profile = sub.get("notifier_profile") or None
        platform = (sub.get("platform") or "").lower()
        if platform not in self.active_platforms:
            logger.debug("kanban notifier: subscription for %s on %s skipped; adapter not connected",
                         sub.get("task_id"), platform or "<missing>")
            return None
        from gateway.config import Platform
        if _adapter_for_subscription(self.runner, Platform(platform), sub, owner_profile or self.notifier_profile) is None:
            _warn_anchorless_thread_sub_once(sub, platform)
            return None
        old_cursor, cursor, events = _kbn().claim_unseen_events_for_sub(
            conn, task_id=sub["task_id"], platform=sub["platform"], chat_id=sub["chat_id"],
            thread_id=sub.get("thread_id") or "", kinds=TERMINAL_KINDS,
        )
        if not events:
            return None
        task = self.kb.get_task(conn, sub["task_id"])
        # A failure booked on a card that is already terminal is a stale echo of an attempt
        # that outlived its own handoff — dropping it here keeps the cursor moving while
        # neither pinging nor waking the owner about closed work. Whether it IS stale is
        # decided per event: the card's closure time against the event's OWN timestamp, never
        # the status at delivery time (that status silently swallowed five real crashes when
        # the notifier ran 569 s after the archive).
        closures: Optional[list[int]] = None
        if any(ev.kind in _STALE_ON_CLOSED_CARD_KINDS for ev in events):
            closures = card_closures(conn, sub["task_id"], task)

        def _is_stale(ev) -> bool:
            closure_ts = closure_before_event(
                conn, sub["task_id"], int(getattr(ev, "created_at", 0) or 0),
                closures=closures, task=task,
            )
            return event_is_stale_for_closed_card(ev, task, closure_ts)

        kept = [ev for ev in events if not _is_stale(ev)]
        if len(kept) != len(events):
            logger.info(
                "kanban notifier: dropped %d stale failure event(s) for card %s — booked "
                "after it closed (closures %s)",
                len(events) - len(kept), sub["task_id"], closures,
            )
        if not kept:
            return None
        events = kept
        events, categories = self._apply_owner_policy(conn, sub, platform, events)
        if not events:
            return None
        logger.debug("kanban notifier: claimed %d event(s) for %s on board %s cursor %s→%s",
                     len(events), sub["task_id"], slug, old_cursor, cursor)
        return {"sub": sub, "old_cursor": old_cursor, "cursor": cursor, "events": events,
                "task": task, "board": slug, "categories": categories,
                "owner_policy": self.owner_policy,
                "mission_root": self._mission_root_payload(conn, sub)}

    def _platform_supports_passive_delivery(self, platform: str) -> bool:
        """Whether ``platform`` has an adapter that can deliver without a turn.

        The owner policy suppresses a summary-only completion on the premise that a final
        deliverable reaches the chat passively (text + files). A channel whose ``send()`` is a
        no-op (desktop ``local``, stateless ``api_server``) has no such path: it declares
        ``delivers_passively = False``, and there the wake IS the only delivery. Applying the
        summary-only suppression there dropped every closed card out of the owner's desktop
        chats — 2026-12-05 change, 591 completions over the following days, zero notifications.

        This is NOT ``adapter_supports_push``: the desktop channel wakes perfectly well
        (``supports_async_delivery`` is True, wakes are admitted onto the live session); what it
        lacks is a real ``send``. Using the push flag here made ``local`` look passively
        deliverable and left the fix inert for the very channel it was written for.

        An unknown adapter (no row for this platform in any served map) answers ``True``:
        the shipped policy keeps its configured behaviour instead of guessing.
        """
        from gateway.wake import adapter_delivers_passively

        wanted = (platform or "").strip().lower()
        candidates: list[tuple] = []
        adapters = getattr(self.runner, "adapters", None)
        if isinstance(adapters, dict):
            candidates.extend(adapters.items())
        for per_platform in (getattr(self.runner, "_profile_adapters", None) or {}).values():
            if isinstance(per_platform, dict):
                candidates.extend(per_platform.items())
        for key, adapter in candidates:
            name = getattr(key, "value", key)
            if str(name).strip().lower() == wanted and adapter is not None:
                return adapter_delivers_passively(adapter)
        return True

    def _exempt_foreign_decisions(self, platform: str, events: list) -> tuple[list, dict]:
        """Needs-attention decisions a foreign gate must hand to the delivery stage.

        A decision (blocked / needs your input) must ALWAYS reach the owner: on a
        channel without passive delivery the delivery stage suppresses the foreign
        wake and falls back to the owner's home channel
        (``_deliver_foreign_decision_to_owner``). Dropping such an event at claim
        time re-silenced the blocked cards that fallback was written for. Passive
        channels keep the claim-time drop — their delivery stage has no foreign
        gate of its own and would deliver the wake to the foreign chat itself.
        """
        if self._platform_supports_passive_delivery(platform):
            return [], {}
        kept: list = []
        cats: dict = {}
        for ev in events:
            category, _reason = classify_kanban_event(
                kind=ev.kind, payload=getattr(ev, "payload", None))
            if category == CLASS_NEEDS_ATTENTION:
                kept.append(ev)
                cats[ev.kind] = category
        return kept, cats

    def _apply_owner_policy(self, conn: Any, sub: dict, platform: str, events: list):
        """Keep only owner-facing events for a covered platform; journal every drop.

        The setting-chat binding gate runs FIRST, on every platform: a card's
        results may only be delivered to the chat the card is bound to (owner rule
        14.12.2026). An unbound card (no binding, or the explicit ``unknown``
        marker) has no legitimate recipient — every event is journalled
        ``no-origin-chat`` and nothing is sent, instead of being delivered to a
        "similar" or freshly-live chat.

        The claim already advanced the cursor, so a dropped event never comes back — the
        suppression journal is what keeps that from being a silent loss. On a covered
        platform (telegram) the owner classes then narrow the kept events further; every
        other platform (desktop ``local``, api_server, cron) returns the bound events
        untouched.
        """
        task_id = sub["task_id"]
        task = self.kb.get_task(conn, task_id)
        origin_platform, origin_chat = _task_origin_binding(task)
        if not origin_platform:
            for ev in events:
                record_suppressed(
                    task_id=task_id,
                    event_kind=ev.kind,
                    platform=platform,
                    chat_id=sub.get("chat_id") or "",
                    reason="no-origin-chat",
                )
            return [], {}
        # Chat isolation applies even when content filtering is disabled for a platform.
        if foreign_recipient(
            origin_platform=origin_platform,
            origin_chat_id=origin_chat,
            target_platform=platform,
            target_chat_id=str(sub.get("chat_id") or ""),
        ):
            kept_decisions, decision_categories = self._exempt_foreign_decisions(platform, events)
            for ev in events:
                if ev.kind in decision_categories:
                    continue
                record_suppressed(
                    task_id=task_id,
                    event_kind=ev.kind,
                    platform=platform,
                    chat_id=sub.get("chat_id") or "",
                    reason=f"{REASON_FOREIGN_USER}:{origin_platform}:{origin_chat}",
                )
            if kept_decisions:
                return kept_decisions, decision_categories
            return [], {}
        # Cross-platform subscriptions do not establish identity on their own. Only an
        # explicitly registered Telegram address of the card creator may receive a copy.
        if str(platform).strip().lower() != str(origin_platform).strip().lower():
            from gateway.kanban_author_duplicate import author_telegram_addresses
            target = str(sub.get("chat_id") or "").strip()
            allowed = (str(platform).strip().lower() == "telegram"
                       and target in author_telegram_addresses(task, []))
            if not allowed:
                kept_decisions, decision_categories = self._exempt_foreign_decisions(platform, events)
                for ev in events:
                    if ev.kind in decision_categories:
                        continue
                    record_suppressed(task_id=task_id, event_kind=ev.kind, platform=platform,
                                      chat_id=target, reason="адресат не определён")
                if kept_decisions:
                    return kept_decisions, decision_categories
                return [], {}
        if not self.owner_policy.covers(platform):
            return events, {}
        open_ancestor = has_open_ancestor(conn, task_id)
        # Who asked for this card: a card born in ANOTHER chat of this same platform must not
        # report into this one. Looked up once per subscription, not per event.
        categories: dict = {}
        kept: list = []
        for ev in events:
            ev_payload = getattr(ev, "payload", None)
            category, reason = classify_kanban_event(
                kind=ev.kind,
                payload=ev_payload,
                task=task,
                has_open_ancestor=open_ancestor,
                extensions=self.owner_policy.artifact_extensions,
                # Owner rule 23.12.2026: a text-only completion IS the result on every
                # platform of the policy (local and telegram alike); the explicit operator
                # opt-out is uniform and no platform is exempt from it.
                suppress_summary_only=self.owner_policy.suppress_summary_only_completion,
                platform=platform,
                # AC-6 is Telegram-only (owner goal: desktop ``local`` unchanged): the
                # analysis-lane suppression never applies to any other covered platform,
                # even when the policy itself lists it (``platforms: [telegram, local]``).
                suppress_terminal_assignees=(
                    self.owner_policy.suppress_terminal_assignees
                    if str(platform).strip().lower() == "telegram" else ()
                ),
            )
            if category is None:
                # Journal the dropped artifact basenames too, so the owner digest can name
                # what was hidden even when the row's ``reason`` is the only other record.
                # The classifier's ``offlist`` reason embeds them, but a digest must not depend
                # on parsing prose — carry them as a structured field as well.
                dropped = [
                    Path(p).name for p in artifact_paths((ev_payload or {}).get("artifacts") or ())
                ]
                record_suppressed(
                    task_id=task_id,
                    event_kind=ev.kind,
                    platform=platform,
                    chat_id=sub.get("chat_id") or "",
                    reason=reason,
                    artifacts=dropped,
                )
                continue
            categories[ev.id] = (category, reason)
            kept.append(ev)
        if len(kept) != len(events):
            logger.debug(
                "kanban notifier: owner policy suppressed %d/%d event(s) for %s on %s",
                len(events) - len(kept), len(events), task_id, platform,
            )
        return kept, categories

    def collect_board(self, slug: str) -> None:
        """Claim events on one board, appending delivery dicts to ``deliveries``."""
        if not self._board_has_subs(slug):
            return
        try:
            conn = _kbc().connect(board=slug)
        except Exception as exc:
            logger.debug("kanban notifier: cannot open board %s: %s", slug, exc)
            return
        try:
            if self.gc_due:
                self._gc_stale_subs(conn, slug)
            # No explicit init_db(): connect() already runs the migration once per
            # process, and init_db() would re-run it on a second connection racing
            # the first.
            subs = _kbn().list_notify_subs(conn, notifier_profiles=self.notifier_profiles, include_unowned=self.include_unowned)
            if not subs:
                logger.debug("kanban notifier: board %s has no subscriptions", slug)
            else:
                self._log_duplicate_subs(subs)
            for sub in subs:
                try:
                    claimed = self._claim_for_sub(conn, slug, sub)
                    if claimed is not None:
                        self.deliveries.append(claimed)
                except Exception as sub_exc:
                    # One bad subscription must not block the rest of the tick.
                    logger.warning("kanban notifier: subscription for %s on board %s failed: %s",
                                   sub.get("task_id"), slug, sub_exc)
            # A terminal decision/final event on a card with NO subscription has no possible
            # recipient and is never claimed above, so it would otherwise vanish with neither a
            # delivery nor a suppression row. The board-wide owner (dispatcher lock holder)
            # journals each such event once as ``no-subscription`` so the audit always sees a
            # trail for every future ``completed``/``blocked``.
            if self.include_unowned:
                self._journal_unsubscribed_terminal_events(conn, slug)
        finally:
            conn.close()


def _notifier_collect(runner: Any, kb: Any, *, notifier_profile: Optional[str], gc_due: bool, gc_retention_days: int) -> list[dict]:
    """Claim unseen terminal events for every owned subscription on every board.

    Each gateway polls only subscriptions owned by profiles whose adapters it
    hosts; legacy rows without a profile stamp are visible only to the process
    holding the singleton dispatcher lock.
    """
    return _Collector(
        runner, kb, notifier_profile=notifier_profile, gc_due=gc_due, gc_retention_days=gc_retention_days,
    ).collect()


# --- Per-event message formatting: kind -> (msg, wake_handoff, wake_review_detail) ---
# ``None`` for handoff / review_detail leaves the accumulated wake value untouched.


def _payload(ev: Any, key: str) -> Any:
    """Shared "payload present and truthy" read."""
    return ev.payload.get(key) if ev.payload and ev.payload.get(key) else None


def _clip(ev: Any, key: str, msg_key: str, limit: int) -> str:
    """Catalog message ``msg_key`` (``{value}`` placeholder) rendered with the truncated payload
    value, or ``""`` when absent."""
    value = _payload(ev, key)
    return t(msg_key, value=str(value)[:limit]) if value else ""


_NL = "\n{}"


#: How many final-artifact directives a desktop ``local`` passive-final row may carry inline;
#: past this the full list is handed by path (the chat still gets every file, never a wall).
_PASSIVE_FINAL_INLINE_LIMIT = 30


def _final_artifact_paths(events: Any, *, owner_policy: Any) -> list[str]:
    """Final (deliverable) artifact ABSOLUTE paths across *events*, in input order, deduped.

    The same selection ``_policy_artifact_payload`` uses: whitelisted extensions ∪ artifacts the
    card marks final (``artifact_extensions`` + final marks via ``deliverable_artifacts``), so a
    re-runnable ``.py``/``.log`` work file never rides out as a "file of the result" directive.
    """
    extensions = getattr(owner_policy, "artifact_extensions", None)
    final: list[str] = []
    for ev in events or ():
        payload = getattr(ev, "payload", None) or {}
        delivered, _ = deliverable_artifacts(
            payload.get("artifacts") or (), extensions, payload=payload or None,
        )
        for p in artifact_paths(delivered):
            if p not in final:
                final.append(p)
    return final


def _desktop_artifact_directive(path: str) -> str:
    """The text line that makes *path* a renderable file-card in the desktop ``local`` chat."""
    from gateway.session_local import _LOCAL_PREVIEW_EXTS
    if Path(path).suffix.lower() in _LOCAL_PREVIEW_EXTS:
        return f'::preview{{file="{path}"}}'
    return f"MEDIA:{path}"


def _passive_full_artifact_list(paths: list[str]) -> str:
    """Write every *paths* entry to a file and return its absolute path. Never raises.

    Mirrors ``kanban_mission_terminal._write_full_artifact_list``: the inline directive cap
    must never silently drop a final file for a chat that can only read the text.
    """
    from gateway.kanban_mission_terminal import artifacts_dir_path
    try:
        target = artifacts_dir_path() / "passive-final-artifacts-full.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            fh.write("\n".join(paths) + "\n")
        return str(target)
    except OSError as exc:  # health: allow BLE001 -- a hidden list must never break the row
        logger.warning("kanban notifier: cannot write passive full artifact list: %s", exc)
        return f"(не удалось записать полный перечень: {exc})"


def _first_line(text: str, limit: int) -> str:
    lines = text.strip().splitlines()
    return lines[0][:limit] if lines else text[:limit]


def _event_is_decision(n: Any, ev: Any) -> bool:
    """Whether ``ev`` is a decision on this channel (claim-time category, else live classify)."""
    category = n.event_category(ev) or n._classify_kind(ev)
    return category == CLASS_NEEDS_ATTENTION


def _decision_clip(n: Any, ev: Any, status_limit: int) -> int:
    """Clip limit for an event's text: a decision carries a question the reader must ANSWER,
    so it travels whole (``DECISION_QUESTION_CLIP``); a plain status line keeps its short clip."""
    return DECISION_QUESTION_CLIP if _event_is_decision(n, ev) else status_limit


def _fmt_blocked(ev, n) -> tuple:
    return t("gateway.kanban.ping.blocked", head=n.head,
             reason=_clip(ev, "reason", "gateway.kanban.ping.reason_suffix",
                          _decision_clip(n, ev, 160))), None, None


def _fmt_commented(ev, n) -> tuple:
    # A question-comment is a decision (``commented:question``): its full text travels, a
    # routine note keeps the historical 600-char preview.
    return t("gateway.kanban.ping.commented", head=n.head,
             author=_clip(ev, "author", "gateway.kanban.ping.comment_author", 60),
             preview=_clip(ev, "preview", "gateway.kanban.ping.comment_body",
                           _decision_clip(n, ev, 600))), None, None


def _fmt_completed(ev, n) -> tuple:
    # Prefer the run summary from the event payload; fall back to task.result for legacy rows.
    wake_handoff = None
    payload_summary = _payload(ev, "summary")
    if payload_summary:
        wake_handoff = _first_line(str(payload_summary), 200)
    elif n.task and n.task.result:
        wake_handoff = _first_line(n.task.result, 160)
    handoff = f"\n{wake_handoff}" if wake_handoff is not None else ""
    return t("gateway.kanban.ping.completed", head=n.head, title=n.title, handoff=handoff), wake_handoff, None


def _fmt_review_requested(ev, n) -> tuple:
    # Implementation done; task moved to the review lane. Carry the handoff
    # into the wake turn like ``completed`` so the reviewer needn't re-read the board.
    handoff = ""
    wake_handoff = None
    summary = _payload(ev, "summary")
    if summary:
        summary = str(summary)
        handoff = f"\n{summary[:200]}"
        wake_handoff = _first_line(summary, 200)
    return t("gateway.kanban.ping.review_requested", head=n.head, title=n.title, handoff=handoff), wake_handoff, None


def _fmt_changes_requested(ev, n) -> tuple:
    payload = ev.payload or {}
    reason = _safe_review_reason(payload.get("reason"))
    reviewer = _safe_review_reason(payload.get("reviewer"), 48)
    implementer = _safe_review_reason(payload.get("implementer"), 48)
    reason_text = reason or t("gateway.kanban.ping.changes_default_reason")
    provenance = t("gateway.kanban.ping.reviewer_suffix", reviewer=reviewer) if reviewer else ""
    if implementer:
        provenance += t("gateway.kanban.ping.implementer_suffix", implementer=implementer)
    msg = t("gateway.kanban.ping.changes_requested",
            board_tag=n.board_tag, task_id=n.task_id, reason=reason_text, provenance=provenance)
    return msg, None, reason_text


def _fmt_block_loop_detected(ev, n) -> tuple:
    """Re-blocked for the same cause past the limit and routed to `triage`.

    It emits no blocked/status event, so ping loudly here. A repeated-block
    circuit breaker establishes that orchestration attention is needed; it
    does NOT establish that a human decision or owner input exists. Use
    neutral orchestration wording unless the block was typed as a genuine
    owner-input request (`needs_input`, the only kind that carries a concrete
    question for the owner).
    """
    kind = _payload(ev, "kind")
    decision = kind == "needs_input"
    msg = t(
        "gateway.kanban.ping.triage", head=n.head,
        why=t("gateway.kanban.ping.triage_decision" if decision else "gateway.kanban.ping.triage_attention"),
        recurrences=_clip(ev, "recurrences", "gateway.kanban.ping.triage_recurrences", 200),
        reason=_clip(ev, "reason", "gateway.kanban.ping.reason_suffix", 160),
    )
    return msg, None, None


def _fmt_gave_up(ev, n) -> tuple:
    # The dispatcher auto-blocked the task after ``failures`` consecutive non-success attempts
    # (spawn failure, crash, or timeout alike): it is now Blocked and waiting for a human.
    failures = _payload(ev, "failures")
    count = (t("gateway.kanban.ping.failed_n_times", count=int(failures)) if failures
             else t("gateway.kanban.ping.kept_failing"))
    last = _clip(ev, "error", "gateway.kanban.ping.last_error", 160)
    return t("gateway.kanban.ping.gave_up", head=n.head, count=count, last=last, task_id=n.task_id), None, None


def _failure_reason_suffix(ev, limit: int = 160) -> str:
    """The failure detail a terminal-failure ping carries (card t_d854b5e4): the payload's own
    ``error``, else the exit facts the dispatcher recorded (``exit_kind``/``exit_code``).
    ``""`` when the event carries neither — the ping then keeps its bare shape."""
    payload = getattr(ev, "payload", None) or {}
    err = str(payload.get("error") or "").strip()
    if not err:
        exit_kind = str(payload.get("exit_kind") or "").strip()
        exit_code = payload.get("exit_code")
        err = " ".join(p for p in (exit_kind, f"exit {exit_code}" if exit_code is not None else "") if p)
    err = " ".join(err.split())[:limit]
    return t("gateway.kanban.ping.last_error", value=err) if err else ""


def _fmt_timed_out(ev, n) -> tuple:
    limit = int(_payload(ev, "limit_seconds") or 0)
    minutes = max(1, round(limit / 60)) if limit else 0
    span = t("gateway.kanban.ping.limit_minutes", minutes=minutes) if minutes else t("gateway.kanban.ping.limit_generic")
    return t("gateway.kanban.ping.timed_out", head=n.head, span=span,
             reason=_failure_reason_suffix(ev)), None, None


def _fmt_crashed(ev, n) -> tuple:
    return t("gateway.kanban.ping.crashed", head=n.head,
             reason=_failure_reason_suffix(ev)), None, None


def _fmt_claim_loop_detected(ev, n) -> tuple:
    # One visible line per refusal series (t_32a7df41): the card has been refused on start
    # ``count`` times for the same cause and never ran. A visible ping, never a session wake.
    return t("gateway.kanban.ping.claim_loop", head=n.head,
             count=int(_payload(ev, "count") or 0),
             reason=str(_payload(ev, "reason") or "")), None, None


# Measure 9.1 (t_57495f72): the dispatcher's hourly failure summary. Machine-readable
# payload (see ``_escalate_run_failure``) rendered as «выполнено X, сбой Y, следующий
# шаг Z». A visible ping only — never a session wake (the OPS-16 rule above).
_ESCALATION_NEXT_STEP_KEYS = {
    "retry": "gateway.kanban.ping.escalation_next.retry",
    "blocked": "gateway.kanban.ping.escalation_next.blocked",
    "continued": "gateway.kanban.ping.escalation_next.continued",
}


def _fmt_failure_escalated(ev, n) -> tuple:
    failed = f"{_payload(ev, 'outcome') or ''} ×{int(_payload(ev, 'failures') or 0)}"
    err = " ".join(str(_payload(ev, "error") or "").split())[:200]
    if err:
        failed = f"{failed}: {err}"
    step = str(_payload(ev, "next_step") or "")
    step_text = t(_ESCALATION_NEXT_STEP_KEYS[step]) if step in _ESCALATION_NEXT_STEP_KEYS else step
    return t("gateway.kanban.ping.failure_escalated", head=n.head,
             done=int(_payload(ev, "done") or 0), failed=failed, next_step=step_text), None, None


# archived / unblocked are claimed (so the cursor advances past them) but
# intentionally silent (no formatter), and excluded from _WAKE_KINDS so they
# never wake the creator.
_EVENT_FORMATTERS: dict[str, Callable[[Any, _KanbanNotification], tuple]] = {
    "completed": _fmt_completed,
    "blocked": _fmt_blocked,
    "gave_up": _fmt_gave_up,
    "crashed": _fmt_crashed,
    "timed_out": _fmt_timed_out,
    "status": lambda ev, n: (t("gateway.kanban.ping.status", head=n.head, status=_payload(ev, "status") or ""), None, None),
    "review_requested": _fmt_review_requested,
    "changes_requested": _fmt_changes_requested,
    "block_loop_detected": _fmt_block_loop_detected,
    "claim_loop_detected": _fmt_claim_loop_detected,
    "failure_escalated": _fmt_failure_escalated,
    "commented": _fmt_commented,
}


# --- Delivery of one claimed batch (one subscription, N events) ---


class _KanbanNotification:
    """Deliver one subscription's claimed events, then settle the cursor.

    Both legs of notify+wake must succeed before settling. Sent pings have a
    separate durable checkpoint so wake retries do not resend them. Admission
    is at-least-once queueing, not an execution or final-response receipt.
    """

    def __init__(self, runner: Any, d: dict, *, platform_cls: Any, sub_fail_counts: dict) -> None:
        self.runner = runner
        self.d = d
        self.platform_cls = platform_cls
        self.sub_fail_counts = sub_fail_counts
        self.sub = sub = d["sub"]
        self.task = task = d["task"]
        self.board_slug = d.get("board")
        self.platform_str = (sub["platform"] or "").lower()
        self.task_id = sub["task_id"]
        self.sub_profile = sub.get("notifier_profile") or ""
        self.title = (task.title if task else sub["task_id"])[:120]
        self.board_tag = t("gateway.kanban.ping.board_tag", board=self.board_slug) if self.board_slug else ""
        # Attribute the ping to the worker that did the work.
        tag = t("gateway.kanban.ping.assignee_tag", assignee=task.assignee) if task and task.assignee else ""
        self.head = t("gateway.kanban.ping.head", board_tag=self.board_tag, assignee_tag=tag, task_id=self.task_id)
        # The wake self-post path needs the key even when every event was skipped.
        self.sub_key = (sub["task_id"], sub["platform"], sub["chat_id"], sub.get("thread_id") or "")
        mode = sub.get("delivery_mode") or "notify"
        self.wake_agent = mode in ("notify+wake", "wake")
        self.send_passive = mode != "wake"
        # Worker handoff carried into the synthetic wake turn so the woken
        # creator doesn't re-decompose work already on the board.
        self.wake_handoff = self.wake_review_detail = self.session_key = self.synth = ""
        # The full question a decision event carries (block reason / question-comment), and the
        # rendered question-comment message. Both ride into the wake text / passive row so the
        # setting chat sees the QUESTION, not just "blocked" (card t_778057f5).
        self.wake_question = ""
        self.question_comment_msg = ""
        # Deterministic name of the work being woken for: ``"<task_id>:<highest event id>"`` of the
        # batch forming THIS wake. It rides the wake's admission identity, so a re-delivery of the
        # same card event is recognised as a duplicate instead of admitting a second turn.
        self.wake_event_key = ""
        self.plat: Any = None
        self.adapter: Any = None
        self.is_push_adapter = True
        # Transport can show a message WITHOUT a turn (real ``send``). Default True: unknown/None
        # adapter keeps the shipped policy. ``deliver()`` overwrites it from the resolved adapter.
        self.delivers_passively = True
        self.wake_kinds: set = set()
        self.wake_board_metadata: dict = {}
        # Decision kinds that are no longer actionable by delivery time (the card moved out of a
        # needs-attention status before the notifier got to it). Journaled as suppressed so a skip
        # is never mistaken for a delivery.
        self.stale_decision_kinds: set = set()
        self._current_status: Optional[str] = None
        # Owner delivery policy: set by the collector for covered platforms only.
        # Absent → ``enabled=False`` → every path below behaves exactly as before.
        self.categories: dict = d.get("categories") or {}
        self.owner_policy = d.get("owner_policy") or OwnerDeliveryConfig(enabled=False)
        self.policy_active = self.owner_policy.covers(self.platform_str)
        # Mission-terminal payload: non-empty exactly when THIS subscription's card is a mission
        # root whose whole component just closed. When non-empty, delivery routes to the
        # real-wake mission summary (deliver_mission_terminal) instead of a passive row for any
        # single card, and no ``passive_local:final`` record is written for it.
        self.mission_root = d.get("mission_root") or None
        # None = not yet read; True = another card of the connected component is still open
        # (artifacts are a draft: the terminal card of the component delivers them).
        self._component_awaiting: Optional[bool] = None

    # -- cursor / subscription ops (blocking, run in a fresh-context thread) --

    async def rewind(self) -> None:
        await _to_thread_process_service(
            self.runner._kanban_rewind, self.sub, self.d["cursor"], self.d.get("old_cursor", 0), self.board_slug,
        )

    async def advance(self) -> None:
        await _to_thread_process_service(self.runner._kanban_advance, self.sub, self.d["cursor"], self.board_slug)

    async def unsub(self) -> None:
        await _to_thread_process_service(self.runner._kanban_unsub, self.sub, self.board_slug)

    def clear_failures(self) -> None:
        self.sub_fail_counts.pop(self.sub_key, None)

    async def delivery_failed(self, fmt: str, prefix: tuple, drop_fmt: str, exc: Exception, exc_info: bool) -> None:
        """Bump the failure counter; drop the sub past the limit, else rewind the claim so the next tick retries."""
        fails = self.sub_fail_counts.get(self.sub_key, 0) + 1
        self.sub_fail_counts[self.sub_key] = fails
        logger.warning(fmt, *prefix, fails, MAX_SEND_FAILURES, exc, exc_info=exc_info)
        if fails >= MAX_SEND_FAILURES:
            logger.warning(drop_fmt, self.task_id, self.platform_str, fails)
            await self.unsub()
            self.clear_failures()
        else:
            await self.rewind()

    async def _wake_refused(self, exc: Any) -> None:
        """A refusal whose FIELD proves the destination can never serve this wake.

        An absent/unreadable receipt or an adapter with no inbound handler cannot come true by
        retrying, so the claimed event is consumed and journalled after ONE WARNING line. The
        subscription itself stays: the same card's later events must still reach a destination that
        does get served (a receipt restored, a handler installed), and a dropped-sub loop is what
        this replaces, not a liveness guarantee for this one event.
        """
        field, detail, reason = (getattr(exc, 'field', None), getattr(exc, 'detail', None),
                                 getattr(exc, 'reason', None))
        logger.warning(
            "kanban notifier: wake refused for %s on %s (reason=%s field=%s detail=%s); "
            "event consumed, subscription kept", self.task_id, self.platform_str, reason, field, detail)
        try:
            from gateway.owner_delivery_policy import record_suppressed
            record_suppressed(
                task_id=self.task_id, event_kind="wake", platform=self.platform_str,
                chat_id=str(self.sub.get("chat_id") or ""),
                reason=f"wake_refused:{field or reason or 'refused'}@{self.platform_str}",
            )
        except Exception as _j_exc:  # a journal problem is not a delivery problem
            logger.debug("kanban notifier: cannot journal refused wake for %s: %s", self.task_id, _j_exc)
        await self.advance()

    async def _wake_failed(self, fmt: str, exc: Exception, *, check: tuple = ()) -> None:
        """Bump the failure counter on a failed wake. ``check`` is the refusal's own diagnosis
        (``field``/``detail``/``reason``), folded into the exception the warning prints so the line
        names the check that refused instead of only "wake failed"."""
        drop_fmt = "kanban notifier: dropping subscription %s on %s after %d consecutive wake failures"
        from gateway.wake import WakeNotAccepted
        show_tb = not isinstance(exc, WakeNotAccepted)  # a refusal is explained, not a crash
        field, detail, reason = check or (None, None, getattr(exc, 'reason', None))
        if field or detail:
            exc = RuntimeError(f'{reason or "refused"} field={field} detail={detail}')
        await self.delivery_failed(fmt, (self.task_id, self.platform_str), drop_fmt, exc,
                                   exc_info=show_tb)

    # -- formatting --

    def _category_for_kind(self, kind: str) -> Optional[str]:
        """Owner category of a claimed event kind.
        
        Policy channels are pre-classified at claim time (``self.categories``). A channel the
        policy does not cover (desktop ``local``) is classified here by the same rule, so a
        ``final`` vs ``decision`` vs ``service`` split applies there too — that is what lets a
        final be delivered passively and only a decision wake.
        """
        for ev in self.d["events"]:
            if ev.kind == kind:
                category = self.event_category(ev)
                if category:
                    return category
                return self._classify_kind(ev)
        return None

    def _classify_kind(self, ev: Any) -> Optional[str]:
        """``decision`` / ``final`` / ``None`` for an event not pre-classified by the owner policy."""
        from gateway.owner_delivery_policy import classify_kanban_event
        category, _reason = classify_kanban_event(
            kind=ev.kind, payload=getattr(ev, "payload", None),
            suppress_terminal_assignees=getattr(self.owner_policy, "suppress_terminal_assignees", ()))
        return category

    def _decision_is_foreign(self) -> bool:
        """Whether THIS chat is NOT the card's setting chat, for a decision wake.

        Judged from the card's setting-chat binding (owner rule 14.12.2026): the
        binding is the only legitimate recipient, so a channel that is not the
        bound conversation must not wake. Fail-closed: an unbound card cannot
        prove this chat is the setting chat, so it must not wake either — the
        claim-time gate already journals such cards ``no-origin-chat``; this is
        the defense-in-depth seam.
        """
        task = self.task
        origin_platform, origin_chat = _task_origin_binding(task)
        if foreign_recipient(
            origin_platform=origin_platform, origin_chat_id=origin_chat,
            target_platform=self.platform_str, target_chat_id=str(self.sub.get("chat_id") or ""),
        ):
            return True
        return (origin_platform or "").strip().lower() != self.platform_str

    def _recipient_subject(self) -> str:
        """The card's recipient subject for a journal row (mirrors ``_deliver_kanban_artifacts``)."""
        metadata = self.sub.get("delivery_metadata") if isinstance(self.sub, dict) else None
        if isinstance(metadata, dict):
            subj = str(metadata.get("customer_subject") or "").strip()
            if subj:
                return subj
        return str(getattr(self.task, "created_by", "") or "").strip() if self.task else ""

    def component_awaiting_acceptance(self) -> bool:
        """Whether another card of this card's connected component is still open.

        The component is the undirected ``task_links`` graph (children, parents, siblings — one
        mission: the document card plus its acceptance cards, the delivery card). An open peer
        means THIS close is a working draft — its artifacts must not reach the owner's chat;
        the component's terminal card delivers the accepted file. A card alone in its component
        (or with every peer done/archived) answers False and delivers exactly as before. Cached
        per notification; an unreadable board answers False (deliver as before, never withhold
        on a lost read).
        """
        cached = getattr(self, "_component_awaiting", None)
        if cached is not None:
            return bool(cached)
        awaiting = False
        try:
            from gateway import kanban_mission_terminal as kmt
            conn = _kbc().connect(board=self.board_slug)
            try:
                awaiting = bool(kmt.open_component_members(conn, self.task_id))
            finally:
                with contextlib.suppress(Exception):
                    conn.close()
        except Exception:  # health: allow BLE001 -- a graph read must never break the tick
            logger.debug("kanban notifier: component read failed for %s", self.task_id, exc_info=True)
        self._component_awaiting = awaiting
        return awaiting

    def _withhold_passive_if_awaiting(self, events) -> bool:
        """True when this batch's artifacts must be withheld, journalling the refusal."""
        awaiting = self.component_awaiting_acceptance()
        if awaiting:
            self._journal_awaiting_refusal(events)
        return awaiting

    def _journal_awaiting_refusal(self, events) -> None:
        """Journal ``verdict=refused``/``reason=awaiting-acceptance`` for withheld artifacts.

        One row per notification: ``_send_event``, the passive row and the author duplicate all
        hit the same batch of withheld files, and three identical rows would read as three
        separate refusals.
        """
        if getattr(self, "_awaiting_journalled", False):
            return
        self._awaiting_journalled = True
        from gateway import kanban_delivery
        count = 0
        kinds = []
        for ev in events or ():
            payload = getattr(ev, "payload", None)
            raw = payload.get("artifacts") if isinstance(payload, dict) else None
            count += len(artifact_paths(raw if isinstance(raw, (list, tuple)) else ()))
            k = str(getattr(ev, "kind", "") or "")
            if k:
                kinds.append(k)
        kanban_delivery.record_delivery(
            task_id=self.task_id, platform=self.platform_str,
            chat_id=str(self.sub.get("chat_id") or ""),
            verdict=kanban_delivery.VERDICT_REFUSED,
            reason="awaiting-acceptance", subject=self._recipient_subject(),
            event_kind=kinds[0] if kinds else "", artifacts=count,
        )
        logger.info(
            "kanban notifier: artifacts of %s withheld (awaiting-acceptance, %d file(s)); "
            "the component's terminal card delivers them", self.task_id, count)

    def _passive_final_text(self, *, withhold_artifacts: bool = False) -> str:
        """The rendered final-event message recorded into a no-passive-delivery chat (desktop).

        Independent of ``synth`` (which only exists when a decision wakes): this is what the
        chat shows passively for the completed/final events of this batch. A final deliverable
        must carry its own substance (the summary/result and artifact names, mirroring
        ``_owner_facing_text`` for policy channels) — a bare "status changed" row without the
        result was the 16.12 defect: the delivery journal recorded the row as delivered while
        the chat showed no итог (cause card t_154b3c1b, §1).

        For the desktop ``local`` channel the chat renders a file from a directive IN the text
        (its adapter has ``attaches_files=False``), so the final artifacts are emitted as
        absolute-path directives — ``::preview{file="…"}`` where the desktop previews the
        extension, else ``MEDIA:<abs>`` — not just basenames. Only final artifacts (whitelisted
        extensions ∪ artifacts the card marks final) ride out, mirroring ``_policy_artifact_payload``;
        the inline list is capped and the full list handed by path, never flooded into the row.
        Other routes (Telegram) keep the historical basename-only line.
        """
        task, sub = self.task, self.sub
        title = self.title
        status = t("gateway.kanban.wake.status_default")
        msg = t(
            "gateway.kanban.wake.message",
            task_id=sub["task_id"], status=status, title=title,
            assignee=task.assignee if task else "", board=self.board_slug,
        )
        # Carry the final events' summary/result and artifact basenames into the passive row so
        # the setting chat sees the mission/card result, not just a status line.
        summary = ""
        artifacts = []
        final = _final_artifact_paths(getattr(self, "d", {}).get("events", ()),
                                     owner_policy=getattr(self, "owner_policy", None))
        if withhold_artifacts:
            # Another card of the component is still open (acceptance/assembly/delivery): the
            # status line stays, the artifacts do not — no basenames, no ::preview/MEDIA directive.
            final = []
        for ev in getattr(self, "d", {}).get("events", ()):
            payload = getattr(ev, "payload", None) or {}
            if not summary:
                summary = str(payload.get("summary") or "").strip()
            if not withhold_artifacts:
                artifacts.extend(
                    Path(p).name for p in artifact_paths(payload.get("artifacts") or ())
                )
        if not summary and task is not None:
            summary = str(getattr(task, "result", "") or "").strip()
        if summary and summary[:60] not in msg:
            msg += "\n" + _first_line(summary, 400)
        if artifacts:
            msg += "\n" + t(
                "gateway.kanban.wake.artifacts",
                artifacts=", ".join(dict.fromkeys(artifacts)),
            )
        # Desktop ``local``: the chat cannot attach files, so make each final artifact reachable
        # by an absolute-path directive the adapter renders (see session_local._LOCAL_PREVIEW_EXTS).
        if self.platform_str == "local" and final:
            inline = final[:_PASSIVE_FINAL_INLINE_LIMIT]
            msg += "\n\n" + "\n".join(_desktop_artifact_directive(p) for p in inline)
            if len(final) > _PASSIVE_FINAL_INLINE_LIMIT:
                full = _passive_full_artifact_list(final)
                msg += (
                    f"\n… и ещё {len(final) - _PASSIVE_FINAL_INLINE_LIMIT} артефактов — "
                    f"полный перечень: {full}"
                )
        return msg + "\n\n" + t("gateway.kanban.wake.guidance")

    def event_category(self, ev: Any) -> Optional[str]:
        """``decision`` / ``final`` / ``None`` for ``ev`` as classified at claim time."""
        entry = self.categories.get(getattr(ev, "id", None))
        return entry[0] if entry else None

    def _current_card_status(self) -> Optional[str]:
        """Re-read the card's CURRENT status at delivery time; None = unknown (never suppresses).

        A decision event is claimed against a snapshot of the card, but the notifier can lag
        (drain, restart, a busy queue): a "blocked / needs your input" event may reach the chat
        AFTER the card was already resumed or closed. At that point the decision is a stale echo
        — it must not wake the live conversation. Best-effort read: an unreadable board returns
        None, and None is treated as "no evidence", i.e. the decision is delivered (never a
        suppressed-on-an-unreadable-store false negative).
        """
        try:
            conn = _kbc().connect(board=self.board_slug)
        except Exception:
            return None
        try:
            from hermes_cli.kanban_db import get_task
            task = get_task(conn, self.task_id)
            status = str(getattr(task, "status", "") or "").strip()
            return status or None
        except Exception:
            return None
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    def _stale_decision_kinds_for(self, current_status: Optional[str]) -> set:
        """Decision kinds whose card no longer needs the owner by delivery time.

        Only the needs-attention (decision) class is re-verified — a final deliverable stays
        delivered regardless of the card's later status, and service kinds are silent here anyway.
        A decision is actionable only while the card is still in an attention status; anything else
        (resumed, requeued, closed) makes it stale. No card state readable → not stale.
        """
        if not current_status:
            return set()
        if current_status in _ATTENTION_CARD_STATUSES:
            return set()
        return {
            k for k in self.wake_kinds
            if self._category_for_kind(k) == CLASS_NEEDS_ATTENTION
        }

    def format_event(self, ev: Any) -> Optional[str]:
        """Render one event; accumulates wake handoff/review detail. None → silent kind."""
        formatter = _EVENT_FORMATTERS.get(ev.kind)
        if formatter is None:
            return None
        msg, handoff, review_detail = formatter(ev, self)
        if handoff is not None:
            self.wake_handoff = handoff
        if review_detail is not None:
            self.wake_review_detail = review_detail
        if self.policy_active:
            msg = self._owner_facing_text(ev, msg)
        if _event_is_decision(self, ev):
            question = decision_question_text(getattr(ev, "payload", None))
            if question:
                self.wake_question = question
                if ev.kind == "commented":
                    self.question_comment_msg = msg
        return msg

    def _owner_facing_text(self, ev: Any, msg: str) -> str:
        """A policy message must carry its own substance: the deliverable's summary or the
        decision's question. A bare "✅" or "статус: blocked" is the noise the policy removes."""
        category = self.event_category(ev)
        payload = getattr(ev, "payload", None) or {}
        if category == CLASS_FINAL_ARTIFACT:
            summary = str(payload.get("summary") or "").strip()
            if not summary and self.task is not None:
                summary = str(getattr(self.task, "result", "") or "").strip()
            if summary and summary[:60] not in msg:
                msg += "\n" + _first_line(summary, 400)
        elif category == CLASS_NEEDS_ATTENTION:
            # The decision's substance IS its question — carry it whole (decision clip), the
            # 160-char status clip is for status lines, not for a question the owner answers.
            reason = decision_question_text(payload)
            if reason and reason[:40] not in msg:
                msg += "\n" + t("gateway.kanban.ping.reason_suffix", value=reason)
        return msg

    def build_wake_text(self) -> None:
        """Set ``wake_kinds`` / ``session_key`` / ``synth`` for the wake paths."""
        task, sub = self.task, self.sub
        self.wake_kinds = {ev.kind for ev in self.d["events"] if ev.kind in _WAKE_KINDS} if self.wake_agent else set()
        # The final/decision/service split applies to the owner-policy channels AND to channels that
        # cannot deliver passively (desktop local). A decision (blocked/needs-attention) is the one
        # thing that justifies a turn of the creator's session. A final deliverable is delivered
        # PASSIVELY everywhere: on a passive channel it is text+files via send(); on a channel
        # whose send() is a no-op (desktop local) it is recorded as a passive display row
        # (``persist_kanban_passive_delivery``), NOT a wake — a wake there would put the card's
        # event into the live conversation as a user reply. Service events never reached this point
        # on policy channels and are classified silent here on channels they do.
        #
        # A passive channel the owner policy does not cover (e.g. a non-telegram messaging route)
        # keeps its pre-policy behaviour byte-for-byte: every wake kind wakes.
        if self.policy_active or not self.delivers_passively:
            allowed = {CLASS_NEEDS_ATTENTION}
            self.wake_kinds = {k for k in self.wake_kinds if self._category_for_kind(k) in allowed}
        # A channel without passive delivery must only wake for the card it provably created; a
        # foreign or unresolvable origin must not wake the live conversation about somebody
        # else's card. Passive channels are already foreign-filtered upstream
        # (``_apply_owner_policy``), so this gate is scoped to them alone — their behaviour is
        # unchanged.
        self.suppressed_foreign_kinds = set()
        if not self.delivers_passively:
            # A decision from a non-creator chat is SUPPRESSED, not delivered: account it so the
            # observability count can tell a skip from a success.
            self.suppressed_foreign_kinds = {
                k for k in self.wake_kinds if self._decision_is_foreign()
            }
            self.wake_kinds = {k for k in self.wake_kinds if not self._decision_is_foreign()}
        self.passive_final_kinds = set()
        self.passive_question_kinds = set()
        self.passive_failed_kinds = set()
        self.passive_session_key = ""
        if not self.delivers_passively:
            # The final events this batch carries that a passive channel would have delivered via
            # send() and this one must record as a passive display row instead. They are kept
            # out of ``wake_kinds`` (above) so no turn runs for them.
            self.passive_final_kinds = {
                k for k in ({ev.kind for ev in self.d["events"] if ev.kind in _WAKE_KINDS})
                if self._category_for_kind(k) == CLASS_FINAL_ARTIFACT
            }
            # A question-comment is a decision but NOT a wake kind: on a channel whose send() is
            # a no-op (desktop local) it must still become a visible message — recorded as a
            # passive display row, the same mechanism finals use — instead of vanishing (card
            # t_778057f5: "комментарий-вопрос не должен подавляться молча").
            self.passive_question_kinds = {
                ev.kind for ev in self.d["events"]
                if ev.kind == "commented" and self._category_for_kind(ev.kind) == CLASS_NEEDS_ATTENTION
            }
            # A terminal failure (crashed / timed_out / non-sticky gave_up) on a channel whose
            # send() is a no-op (desktop local) must surface its "не выполнено" line the same
            # way — t_684f9995 crashed into silence in a local setting chat (card t_d854b5e4).
            # Gated on the policy: with the policy off the pre-policy silence is restored
            # byte-for-byte, exactly like the rollback contract for the telegram lane.
            if self.policy_active:
                self.passive_failed_kinds = {
                    k for k in ({ev.kind for ev in self.d["events"] if ev.kind in _WAKE_KINDS})
                    if self._category_for_kind(k) == CLASS_FAILED
                }
            self.passive_session_key = sub["chat_id"] or getattr(task, "session_id", None) or ""
        # A decision (blocked / needs your input) is only actionable while the card STILL needs the
        # owner. The notifier can lag the card: an event claimed on a snapshot may reach the chat
        # after the card was resumed or closed, and waking then starts a full agent turn about a
        # stale state. Re-read the card's current status and drop (and journal) decisions that no
        # longer hold. Unknown status never suppresses.
        self._current_status = self._current_card_status()
        self.stale_decision_kinds = self._stale_decision_kinds_for(self._current_status)
        self.wake_kinds = {k for k in self.wake_kinds if k not in self.stale_decision_kinds}
        # ``all()`` over an empty set is True: a batch with no wake kinds (a notify-only
        # subscription, or a passive channel whose finals never enter ``wake_kinds``) must NOT
        # inherit "everything here is diagnostic" — that vacuous stamp silenced the unread badge
        # for mission closures on notify-only desktop subs (finding H-1; owner rule 24.12: the
        # badge is for a decision or a mission close, and a mission close IS a result).
        considered = [ev for ev in self.d["events"] if ev.kind in self.wake_kinds]
        self.wake_diagnostic = bool(considered) and all(diagnostic_event(ev) for ev in considered)
        # The batch's own high-water mark: the same claimed events name the same wake, so a retry
        # after a lost acknowledgement admits nothing new. Each wake group (diagnostic split) has
        # its own event list and therefore its own key.
        self.wake_event_key = wake_event_key(self.task_id, self.d["events"])
        if not self.wake_kinds:
            return
        if self.is_push_adapter:
            self.session_key = getattr(task, "session_id", None) or ""
        else:
            # Non-push wakes target sub["chat_id"] (the raw session id the
            # subscriber registered). task.session_id may be a WORKER session
            # for child tasks; use it only for legacy rows.
            self.session_key = sub["chat_id"] or getattr(task, "session_id", None) or ""
        # i18n keys: gateway.kanban.wake.<kind> for each _WAKE_KINDS entry.
        _parts = [t(f"gateway.kanban.wake.{k}") for k in _WAKE_KINDS if k in self.wake_kinds]
        # The structured reference the closed-card gate reads: the wake's own card and the kinds it
        # summarises. It travels beside the rendered text so no consumer has to parse the prose.
        self.wake_board_metadata = {
            "kanban_card_id": sub["task_id"],
            "kanban_event_kinds": sorted(self.wake_kinds),
        }
        self.synth = self._build_synth_text(self.wake_kinds)

    def _build_synth_text(self, kinds) -> str:
        """Render the wake text for a set of wake kinds (creator wake or owner fallback).

        Extracted from ``build_wake_text`` so the foreign-decision fallback can re-render the
        SAME text for the owner's home channel instead of duplicating the message shape.
        ``_parts`` iterates the canonical ``_WAKE_KINDS`` order so the label is stable no matter
        the set's ordering; ``_status`` is the i18n joined label of ``kinds``.
        """
        task, sub = self.task, self.sub
        _parts = [t(f"gateway.kanban.wake.{k}") for k in _WAKE_KINDS if k in kinds]
        _status = t("gateway.kanban.wake.status_joiner").join(_parts) or t("gateway.kanban.wake.status_default")
        synth = t(
            "gateway.kanban.wake.message",
            task_id=sub["task_id"], status=_status, title=self.title,
            assignee=task.assignee if task else "", board=self.board_slug,
        )
        # Label as an automatic notification and carry the handoff so the
        # creator inspects the board instead of re-decomposing.
        if self.wake_handoff:
            synth += "\n" + t("gateway.kanban.wake.handoff", summary=self.wake_handoff)
        if self.wake_review_detail:
            synth += "\n" + t("gateway.kanban.wake.review_detail", reason=self.wake_review_detail)
        # A decision wake must show the QUESTION the owner has to answer, not just "blocked"
        # (card t_778057f5: on the desktop chat the wake text was the only visible message and
        # it carried no reason at all).
        if self.wake_question:
            synth += "\n" + t("gateway.kanban.wake.question", question=self.wake_question)
        return synth + "\n\n" + t("gateway.kanban.wake.guidance")

    def _log_woke(self) -> None:
        logger.info("kanban notifier: woke agent for %s on %s/%s profile=%s events=%s",
                    self.task_id, self.platform_str, self.sub["chat_id"], self.sub_profile or "default", self.wake_kinds)

    def _served_wake_profile(self) -> Optional[str]:
        """The subscription's profile when THIS gateway is a multiplexer serving it, else ``None``.

        ``None`` keeps the historical path: a standalone ``hermes -p <name>`` gateway owns its own
        listener and key, so its api_server wakes keep using the HTTP self-post.
        """
        if not self.sub_profile:
            return None
        if not getattr(getattr(self.runner, "config", None), "multiplex_profiles", False):
            return None
        return self.sub_profile

    def _wake_source(self):
        """Rebuild the creator's real session scope from the persisted chat_type.

        ``build_session_key()`` keys DMs differently from group/thread, so a hardcoded
        "group" mis-routed DM/thread creators into a fresh session. Legacy rows may carry
        chat_type in delivery_metadata; last resort is "group". A mismatch only degrades to a
        fresh session, never an exception. Shared by the single-card wake and the
        mission-terminal wake so the parent session is addressed identically by both.
        """
        from gateway.session import SessionSource
        sub = self.sub
        _delivery_meta = sub.get("delivery_metadata") or {}
        _chat_type = str(sub.get("chat_type") or _delivery_meta.get("chat_type") or "").strip()
        _source = SessionSource(
            platform=self.plat, chat_id=sub["chat_id"], chat_type=_chat_type or "group",
            thread_id=sub.get("thread_id") or None, user_id=sub.get("user_id"), user_id_alt=sub.get("user_id_alt"),
            profile=self.sub_profile or None, scope_id=_wake_scope_id(self.adapter, sub),
            parent_chat_id=_delivery_meta.get("parent_chat_id"),
        )
        _source._transport_adapter_ref = weakref.ref(self.adapter)
        return _source

    def _owner_scope(self):
        """Runtime scope of the subscription's profile under multiplex, else a no-op context."""
        runner = self.runner
        served_profile = self._served_wake_profile()
        if not served_profile:
            return contextlib.nullcontext()
        from gateway.run import _async_profile_runtime_scope
        from gateway.session import SessionSource
        source = SessionSource(platform=self.plat, chat_id=self.sub["chat_id"], profile=served_profile)
        return _async_profile_runtime_scope(runner._resolve_profile_home_for_source(source))

    async def wake(self) -> None:
        """Wake the creator session (raises on failure): push adapters get a full SessionSource, non-push a raw self-post."""
        from gateway.wake import deliver_wake
        if not self.is_push_adapter:
            # A served profile's raw-session wake runs in THAT profile's scope, in-process: the
            # shared listener's /p/<profile>/ self-post would need the profile's own
            # API_SERVER_KEY, which a route-only profile legitimately does not have, and an
            # unprefixed self-post would resume the session in the DEFAULT profile's store.
            async with self._owner_scope():
                await deliver_wake(self.adapter, text=self.synth, session_id=self.session_key,
                                   profile=self._served_wake_profile(),
                                   notification_category="diagnostic" if self.wake_diagnostic else "result",
                                   metadata=self.wake_board_metadata, event_key=self.wake_event_key)
            self._log_woke()
            return
        from gateway.run import _async_profile_runtime_scope
        _source = self._wake_source()
        if self.sub_profile and getattr(getattr(self.runner, "config", None), "multiplex_profiles", False):
            from hermes_cli.profiles import profile_exists
            if not profile_exists(self.sub_profile):
                raise RuntimeError(f"Kanban wake profile {self.sub_profile!r} no longer exists")
        async with _async_profile_runtime_scope(self.runner._resolve_profile_home_for_source(_source)):
            await deliver_wake(self.adapter, text=self.synth, session_id=self.session_key, source=_source,
                               notification_category="diagnostic" if self.wake_diagnostic else "result",
                               metadata=self.wake_board_metadata, event_key=self.wake_event_key)
        self._log_woke()

    async def _send_event(self, ev: Any, msg: str) -> bool:
        """Send one text ping; raises on adapter exception or SendResult(success=False)."""
        from gateway.warning_notifications import present_notification
        sub, adapter = self.sub, self.adapter
        delivery_metadata = sub.get("delivery_metadata")
        metadata: dict[str, Any] = dict(delivery_metadata) if isinstance(delivery_metadata, dict) else {}
        if sub.get("thread_id") and not metadata.get("thread_id"):
            metadata["thread_id"] = sub["thread_id"]
        _send_res = None
        async def send_ping():
            nonlocal _send_res
            _send_res = await adapter.send(sub["chat_id"], msg, metadata=metadata)
        if not await present_notification(send_ping, platform=self.platform_str, diagnostic=diagnostic_event(ev)):
            return False
        # SendResult(success=False) without an exception is a FAILED delivery
        # (else the event is lost); None / non-SendResult keeps the
        # "no exception == delivered" contract.
        if getattr(_send_res, "success", True) is False:
            raise RuntimeError(f"adapter send() reported failure: {getattr(_send_res, 'error', None) or 'unknown error'}")
        logger.debug("kanban notifier: delivered %s event for %s to %s/%s on board %s",
                     ev.kind, self.task_id, self.platform_str, sub["chat_id"], self.board_slug)
        # Upload artifact paths from the handoff payload / legacy result as
        # native files. Both handoff kinds stage files for exactly this: a
        # review-bound card's files exist precisely so the human sees them at
        # handoff time. Retry exposure matches ``completed`` (the sub cursor is
        # rewound only when a send failed).
        if ev.kind in ("completed", "review_requested"):
            event_payload = getattr(ev, "payload", None)
            if self.component_awaiting_acceptance():
                # The card closed while ANOTHER card of its connected component (acceptance,
                # assembly, delivery) is still open: its artifacts are a working draft and the
                # owner must not see them in the chat. The status ping above stays; the terminal
                # card of the component delivers the accepted file. A refusal is a JOURNAL ROW —
                # "nothing arrived" is never the whole story. Checked before the owner-policy
                # narrowing so the refusal row counts every artifact the card declared.
                self._journal_awaiting_refusal([ev])
                return True
            if self.policy_active:
                # Owner policy: only final deliverables ride out. The artifact set is narrowed to
                # the owner's whitelist (plus any artifact the card marks final); every suppressed
                # file is journalled ``service:extension:<ext>`` — nothing disappears silently.
                event_payload = _policy_artifact_payload(
                    self.task_id, self.platform_str, sub["chat_id"],
                    event_payload, self.owner_policy.artifact_extensions,
                )
                if event_payload is None:
                    return True
            try:
                attachment_outcome = await self.runner._deliver_kanban_artifacts(
                    adapter=adapter, chat_id=sub["chat_id"], metadata=metadata,
                    event_payload=event_payload, task=None if self.policy_active else self.task,
                    # The relation check needs the card even when the owner policy dropped it
                    # from the payload: "is this recipient on this card?" is a fact about the
                    # card, not about the narrowed artifact list.
                    relation_task=self.task, event_kind=str(getattr(ev, "kind", "") or ""),
                )
            except Exception as art_exc:
                logger.debug("kanban notifier: artifact delivery for %s failed: %s", self.task_id, art_exc)
                attachment_outcome = f"error:{art_exc}"[:200]
            # Second seam: a channel without a native file transport (desktop ``local``)
            # announces the deliverable and drops it. The owner's rule is that a card's final
            # artifacts reach Telegram too, so the file is mirrored to the owner's own chat —
            # deduplicated against an existing telegram subscription and journalled either way.
            # The mirror receives the SAME payload the channel did, i.e. already shaped by the
            # owner delivery policy: whatever set the policy sends is the set the owner gets,
            # so a future narrowing of the deliverable set (service extensions) is inherited
            # here instead of being bypassed.
            #
            # The seam is driven by the CONFIRMED attachment outcome, not by the platform name:
            # ``local`` (and any other adapter inheriting the base media fallback) answers
            # ``success=False``, so ``unconfirmed``/``error`` is exactly "the source announced
            # it and did not attach it". A source that attached the file reports ``delivered``
            # and the mirror stays out of the way (no second copy).
            if ev.kind == "completed" and event_payload is not None:
                await self._mirror_artifacts_to_owner(
                    ev, event_payload, attachment_outcome or "no-artifacts",
                )
        return True

    async def _deliver_foreign_decision_to_owner(self) -> None:
        """Deliver a foreign needs-attention decision to the OWNER's home channel, never drop it.

        The one class that must ALWAYS reach the owner is ``decision`` (blocked / needs your
        input) — losing it is exactly the "утром пришлось опрашивать миссии" failure. A
        channel without passive delivery (desktop ``local``) suppresses a decision whose
        origin chat is not the subscribing chat (``_decision_is_foreign``), which used to
        drop it to a journal row and nothing else. This is the fallback: route that decision
        to the owner's home Telegram chat (identity-resolved) in notify+wake mode — a message
        and a wake there, WITHOUT raising the foreign desktop dialog.

        Two journal rows are written together so "suppressed" and "delivered" cannot be
        confused: ``record_suppressed(foreign_creator:fallback:<route>)`` names the foreign
        provenance and the fallback route that caught it; ``record_delivered(...)`` records
        the copy actually sent. When the fallback route is unavailable (no owner address, no
        Telegram transport), the decision keeps its loud trace instead of vanishing: a WARNING
        log line plus a ``foreign_creator:fallback:unavailable`` suppression row that the
        night digest reads. Never raises into the tick.
        """
        from gateway.owner_delivery_policy import record_delivered, record_suppressed

        try:
            kinds = sorted(self.suppressed_foreign_kinds)
            if not kinds:
                return
            chat_id, adapter = await self._owner_fallback_route()
            text = self._build_synth_text(set(kinds))
            if not chat_id or adapter is None:
                route = f"telegram:{chat_id}" if chat_id else "unavailable"
                for k in kinds:
                    record_suppressed(
                        task_id=self.task_id, event_kind=k, platform=self.platform_str,
                        chat_id=str(self.sub.get("chat_id") or ""),
                        reason=f"foreign_creator:fallback:{route}",
                    )
                logger.warning(
                    "kanban notifier: needs-attention for %s is foreign on %s/%s and the owner "
                    "fallback route is UNAVAILABLE (telegram chat id=%r adapter=%s); decision "
                    "NOT delivered to owner, recorded in suppression journal",
                    self.task_id, self.platform_str, self.sub.get("chat_id"), chat_id,
                    "up" if adapter is not None else "absent",
                )
                return
            route = f"telegram:{chat_id}"
            ok = await self._owner_notify_wake(text, chat_id, adapter)
            for k in kinds:
                record_suppressed(
                    task_id=self.task_id, event_kind=k, platform=self.platform_str,
                    chat_id=str(self.sub.get("chat_id") or ""),
                    reason=f"foreign_creator:fallback:{route}",
                )
                record_delivered(
                    task_id=self.task_id, event_kind=k, platform="telegram",
                    chat_id=chat_id, reason=f"foreign_creator:fallback:{route}",
                )
            if not ok:
                logger.warning(
                    "kanban notifier: needs-attention for %s mirrored to owner %s but the "
                    "notify/wake delivery was NOT accepted; suppressed row carries the "
                    "fallback route so the night digest still surfaces it",
                    self.task_id, route,
                )
        except Exception as exc:  # health: allow BLE001 -- the fallback must never break the tick
            logger.warning(
                "kanban notifier: owner fallback for foreign decision %s failed: %s "
                "(suppressed row still written by the outer path)", self.task_id, exc,
            )

    async def _owner_fallback_route(self) -> tuple[str, Any]:
        """``(chat_id, telegram_adapter)`` of the owner's home channel, or ``(\"\", None)``.

        The owner's address comes from identity (``role: owner`` dashboard record), never a
        hardcoded id, so the fallback keeps working when the owner re-registers a device; the
        transport is the Telegram adapter this gateway can actually send through (the same
        resolver the artifact mirror uses). ``(\"\", None)`` means the fallback is unavailable
        and the caller must keep a loud journal trace instead of pretending delivery.
        """
        from gateway.kanban_owner_mirror import _telegram_adapter, owner_telegram_chat_ids

        chat_ids = owner_telegram_chat_ids()
        adapter = None
        try:
            adapter = _telegram_adapter(self.runner, self.sub_profile or None)
        except Exception:  # health: allow BLE001 -- a resolver miss means "not connected"
            adapter = None
        return (chat_ids[0] if chat_ids else "", adapter)

    async def _owner_notify_wake(self, text: str, chat_id: str, adapter: Any) -> bool:
        """Send ``text`` to the owner's home Telegram chat AND wake that session (notify+wake).

        A Telegram push adapter: the passive leg is ``adapter.send(chat_id, text)``; the wake
        leg builds the owner's DM ``SessionSource`` and calls ``deliver_wake`` so the owner's
        own session turns over that decision. Returns False when the wake was not accepted
        (the sender still counts as delivered + warned), True on success. Raises only on an
        unresolvable destination (no adapter / no session key).
        """
        from gateway.config import Platform
        from gateway.session import SessionSource
        from gateway.wake import deliver_wake

        source = SessionSource(platform=Platform.TELEGRAM, chat_id=chat_id, chat_type="dm")
        # The notify leg: a passive message lands in the owner's chat even if the wake turn
        # is busy/refused; a send failure raises (a failed ping is a failed delivery).
        await adapter.send(chat_id, text, metadata={"notification_category": "result"})
        try:
            await deliver_wake(
                adapter, text=text, session_id=chat_id, source=source,
                notification_category="result",
                metadata={"kanban_card_id": self.sub["task_id"],
                          "kanban_event_kinds": sorted(self.suppressed_foreign_kinds)},
                event_key=self.wake_event_key,
            )
        except Exception:  # health: allow BLE001 -- a refused/busy wake is a warn, not a drop
            return False
        return True

    async def _mirror_artifacts_to_owner(self, ev: Any, event_payload: Any = None,
                                        attachment_outcome: str = "") -> None:
        """Mirror a final deliverable to the owner's Telegram when the source channel cannot attach.

        Never raises: the source-channel delivery already succeeded, and a mirror failure is a
        journal row (``kanban_owner_mirror`` writes it), not a reason to rewind the claim.
        """
        from gateway import kanban_owner_mirror

        try:
            await kanban_owner_mirror.mirror_final_artifacts(
                runner=self.runner,
                task=self.task,
                source_adapter=self.adapter,
                source_platform=self.platform_str,
                source_chat_id=self.sub.get("chat_id") or "",
                event_payload=event_payload if event_payload is not None else getattr(ev, "payload", None),
                event_kind=str(getattr(ev, "kind", "") or ""),
                board=self.board_slug,
                source_profile=self.sub_profile or None,
                source_attachment_outcome=attachment_outcome,
            )
        except Exception as exc:  # health: allow BLE001 -- mirror must never break the delivery tick
            logger.warning("kanban notifier: owner mirror for %s failed: %s", self.task_id, exc)

    async def _duplicate_to_author(self) -> None:
        """Duplicate the two author-facing classes to the author's Telegram (best-effort).

        Owner rule 2026-12-14: the final result goes to the setting chat (the primary delivery,
        already done above); the author additionally gets the final-artifact list and any
        needs-attention reason through THEIR Telegram. Read-only on the card, best-effort, never
        rewinds the cursor and never raises into the tick. A card whose author has no Telegram is
        journalled ``no-telegram-for-author``; a routine completion with no artifacts and no
        decision is a journaled skip, so Telegram sees only the two classes.
        """
        if not self.task or not self.d.get("events"):
            return
        if self.component_awaiting_acceptance() and any(
            str(getattr(ev, "kind", "") or "") == "completed"
            for ev in self.d.get("events") or ()
        ):
            # Same rule as the artifact upload: while a peer card of the component is still
            # open (acceptance, assembly, delivery) the author must not get the draft's
            # artifact list either — the terminal card delivers the accepted file.
            self._journal_awaiting_refusal([
                ev for ev in self.d.get("events") or ()
                if str(getattr(ev, "kind", "") or "") == "completed"
            ])
            return
        try:
            from hermes_cli import kanban_db as _kb
            from hermes_cli import kanban_db_connect as _kbc
            from hermes_cli import kanban_db_notify as _kbn

            def _read_subs() -> tuple[list, bool]:
                from gateway.kanban_watchers_notifier import has_open_ancestor as _hoa
                try:
                    with _kb.pin_first_board_resolution():
                        conn = _kbc.connect(board=self.board_slug)
                        try:
                            return (list(_kbn.list_notify_subs(conn, task_id=self.task_id)),
                                    _hoa(conn, self.task_id))
                        finally:
                            conn.close()
                except Exception:  # health: allow BLE001 -- an unreadable card duplicates nothing
                    return [], False

            subs, has_open_ancestor = await asyncio.to_thread(_read_subs)
            if not subs:
                return
            from gateway.kanban_author_duplicate import deliver_author_duplicate

            await deliver_author_duplicate(
                runner=self.runner, task=self.task, events=self.d["events"], subs=subs,
                board=self.board_slug, profile=self.sub_profile or None,
                has_open_ancestor=has_open_ancestor,
                policy=self.owner_policy,
            )
        except Exception as exc:  # health: allow BLE001 -- a duplicate must never break the tick
            logger.warning("kanban notifier: author duplicate for %s failed: %s", self.task_id, exc)

    async def _send_pings(self) -> bool:
        """Send every text ping; False when a send failed (claim already rewound/dropped)."""
        for ev in self.d["events"]:
            msg = self.format_event(ev)
            if msg is None:
                continue
            # On the desktop ``local`` channel the per-card status-change pings fold into the ONE
            # terminal mission итог line (``fold_status_events``) instead of one message per
            # status change; skip them here so the desktop does not accumulate a status wall.
            if self.platform_str == "local" and getattr(ev, "kind", "") == "status":
                continue
            # Non-push adapters (api_server) always report SendResult(success=False)
            # from send(); treating that as failure would drop the sub forever and
            # make the wake path unreachable. Skip the doomed send; the self-post
            # IS the delivery and resolves the failure counter.
            if not self.is_push_adapter and self.wake_agent:
                logger.debug(
                    "kanban notifier: adapter %s has no push channel; skipping text ping for %s, relying "
                    "on wake self-post instead", self.platform_str, self.task_id,
                )
                continue
            if not self.send_passive:
                # Wake-only: the wake path is the sole delivery and resolves the counter.
                continue
            if ev.id <= self.sub.get("last_ping_event_id", 0):
                continue
            try:
                if await self._send_event(ev, msg) is False:
                    continue
                await _to_thread_process_service(partial(
                    self.runner._kanban_sub_op, self.board_slug, "record_notify_ping", self.sub,
                    event_id=ev.id,
                ))
                self.clear_failures()
            except Exception as exc:
                await self.delivery_failed(
                    "kanban notifier: send failed for %s on %s (attempt %d/%d): %s", (self.task_id, self.platform_str),
                    "kanban notifier: dropping subscription %s on %s after %d consecutive send failures", exc, False,
                )
                return False
        return True

    def _wake_refusal_is_permanent(self, exc: Any, permanent_fields: frozenset) -> bool:
        """Whether a ``WakeNotAccepted`` should be dropped (consumed) rather than retried.

        The ``field`` names the check that refused, but it does not by itself say whether the
        cause can ever clear. A store-proof field (``receipt_missing``/``receipt_corrupt``) is
        permanent for any channel. ``no_message_handler`` is the exception: it is only permanent
        on the desktop ``local`` channel, whose adapter never installs a message handler, so there
        it can never clear by retrying — exactly the journal flood (139 rows in 12 min for one
        card). On a push/messaging channel a ``no_message_handler`` refusal is the startup window
        before the adapter's handler is hooked up — transient: the claim is rewound and retried,
        and once the handler is installed the wake delivers.
        """
        field = getattr(exc, 'field', None)
        if field == 'no_message_handler':
            return self.platform_str == 'local'
        return field in permanent_fields

    async def _persist_passive_failed(self, events) -> None:
        """Record the terminal-failure line(s) as a passive display row on a no-op-send channel.

        A terminal failure (crashed / timed_out / non-sticky gave_up) on a channel whose
        send() is a no-op (desktop local) must still surface its "не выполнено" line — the
        chat learns the card failed and what happens next, no agent turn (card t_d854b5e4:
        t_684f9995 crashed into silence in a local setting chat). A failed write raises so
        the claim rewinds; it is never counted as delivered.
        """
        if not self.passive_failed_kinds:
            return
        from gateway.wake import persist_kanban_passive_delivery
        texts = [x for x in (self.format_event(ev) for ev in events
                             if ev.kind in self.passive_failed_kinds) if x]
        if not texts:
            return
        if not self.passive_session_key:
            raise RuntimeError(
                f"kanban notifier: no session to deliver failure of {self.task_id} passively")
        await persist_kanban_passive_delivery(
            self.runner, text="\n".join(texts),
            session_id=self.passive_session_key,
            # A terminal failure is infrastructure attention by definition (every failed kind is
            # ``diagnostic_event``) — it never raises the unread badge (owner rule 24.12). Stated
            # explicitly: ``wake_diagnostic`` no longer vacuously holds when ``wake_kinds`` is
            # empty, and a failure batch on a passive channel has no wake kinds at all.
            notify_category="diagnostic",
        )
        for k in sorted(self.passive_failed_kinds):
            record_delivered(task_id=self.task_id, event_kind=k, platform=self.platform_str,
                             chat_id=str(self.sub.get("chat_id") or ""), reason="passive_local:failed")

    async def deliver(self) -> None:
        try:
            self.plat = self.platform_cls(self.platform_str)
        except ValueError:
            await self.advance()
            return
        # Recheck the exact route after claiming: config/adapters can change between ticks. The
        # recheck reads the served profile's session store for a stateless destination, so it runs
        # off the event loop (the claim path already collects in a worker thread).
        adapter = await asyncio.to_thread(
            _adapter_for_subscription, self.runner, self.plat, self.sub, self.sub_profile or None)
        if adapter is None:
            logger.debug("kanban notifier: adapter %s disconnected before delivery for %s; rewinding claim",
                         self.platform_str, self.task_id)
            await self.rewind()
            return
        self.adapter = adapter
        from gateway.wake import adapter_delivers_passively, adapter_supports_push
        self.is_push_adapter = adapter_supports_push(adapter)
        self.delivers_passively = adapter_delivers_passively(adapter)

        # Pings, artifact uploads (media policy) and the wake text (display.language) all read the
        # SUBSCRIBER profile's config; the notifier thread itself runs in the launch profile's scope.
        async with self._owner_scope():
            if not await self._send_pings():
                return
            # All text pings delivered (or skipped for non-push / wake-only).
            original_events = self.d["events"]
            from gateway.warning_notifications import warning_notifications_enabled
            split = not warning_notifications_enabled(self.platform_str)
            wake_groups = ([original_events] if not split else [
                [ev for ev in original_events if diagnostic_event(ev)],
                [ev for ev in original_events if not diagnostic_event(ev)],
            ])
            wake_payloads = []
            for events in wake_groups:
                if not events:
                    continue
                self.d = {**self.d, "events": events}
                self.wake_handoff = self.wake_review_detail = ""
                self.wake_question = self.question_comment_msg = ""
                for ev in events:
                    self.format_event(ev)
                self.build_wake_text()
                if self.suppressed_foreign_kinds:
                    # A needs-attention decision from a non-creator chat must STILL reach the
                    # owner (it is the one class that always must): fall back to the owner's
                    # home Telegram channel in notify+wake mode instead of dropping it. The
                    # suppression journal records the foreign provenance AND the fallback route;
                    # the delivery journal records the actual sent copy, so "supressed" and
                    # "delivered" can never be confused. A foreign decision whose fallback
                    # route is unavailable stays a loud warning row (never silent).
                    await self._deliver_foreign_decision_to_owner()
                if self.stale_decision_kinds:
                    # Journal the skipped stale decisions with the status that outlived them, so a
                    # pause is never mistaken for a successful delivery (the 08.12 blocked-after-close
                    # complaint: three blocked cards woke the owner's chat after they were already
                    # closed). Unknown current status is never suppressed, so this only ever records
                    # a verified move-past-attention.
                    from gateway.owner_delivery_policy import record_suppressed
                    for k in sorted(self.stale_decision_kinds):
                        record_suppressed(task_id=self.task_id, event_kind=k, platform=self.platform_str,
                                          chat_id=str(self.sub.get("chat_id") or ""),
                                          reason=f"stale:decision:status={self._current_status or ''}")
                from gateway.owner_delivery_policy import record_delivered
                if self.mission_root and self.wake_agent:
                    # THIS is the mission-terminal event: the whole component closed, so the
                    # owner gets a real wake turn (role=assistant) in the session that spawned
                    # the mission, carrying every card id and artifact — not a passive row, and
                    # no ``passive_local:final`` for the root card. Fallback to the reserved
                    # telegram chat after N failed wake turns; journal the outcome.
                    # The mission wake IS a wake: a notify-only subscription (wake_agent False)
                    # must not be woken by it and keeps the ordinary ping path below.
                    from gateway import kanban_mission_terminal as _kmt
                    await _kmt.deliver_mission_terminal(
                        self.adapter, root_id=self.task_id, session_id=self.passive_session_key,
                        profile=self.sub_profile or None, platform=self.platform_str,
                        summary=self.mission_root,
                        artifacts_path=_kmt.artifacts_dir_path(),
                        source=self._wake_source() if self.is_push_adapter else None,
                        runner=self.runner,
                    )
                    # A mission-terminal delivery never writes passive_local:final for its root.
                    continue
                if self.passive_final_kinds:
                    # A channel with no passive send (desktop local): record the final event as a
                    # passive display row so the chat shows it WITHOUT running a turn. A failed
                    # write must rewind the claim (raises), never be counted as a delivery.
                    from gateway.wake import persist_kanban_passive_delivery
                    if not self.passive_session_key:
                        raise RuntimeError(
                            f"kanban notifier: no session to deliver final event of {self.task_id} passively")
                    awaiting = self._withhold_passive_if_awaiting(events)
                    await persist_kanban_passive_delivery(
                        self.runner, text=self._passive_final_text(withhold_artifacts=awaiting),
                        session_id=self.passive_session_key,
                        # The badge rule reads the delivered event, not ``wake_diagnostic`` (which
                        # says nothing about finals on a passive channel — they never enter
                        # ``wake_kinds``): a mission closure is a result — the badge the owner rule
                        # 24.12 asks for — while a routine card close stays diagnostic.
                        notify_category="result" if self.mission_root else "diagnostic",
                    )
                    for k in sorted(self.passive_final_kinds):
                        record_delivered(task_id=self.task_id, event_kind=k, platform=self.platform_str,
                                         chat_id=str(self.sub.get("chat_id") or ""), reason="passive_local:final")
                if self.passive_question_kinds:
                    # A question-comment on a channel whose send() is a no-op (desktop local):
                    # the rendered question becomes a passive display row — a visible message
                    # with the FULL question, no agent turn (the finals mechanism above).
                    from gateway.wake import persist_kanban_passive_delivery
                    if not self.passive_session_key:
                        raise RuntimeError(
                            f"kanban notifier: no session to deliver question of {self.task_id} passively")
                    await persist_kanban_passive_delivery(
                        self.runner, text=self.question_comment_msg or self.wake_question,
                        session_id=self.passive_session_key, notify_category="result",
                    )
                    for k in sorted(self.passive_question_kinds):
                        record_delivered(task_id=self.task_id, event_kind=k, platform=self.platform_str,
                                         chat_id=str(self.sub.get("chat_id") or ""), reason="passive_local:question")
                await self._persist_passive_failed(events)
                if self.wake_kinds:
                    wake_payloads.append((self.synth, self.wake_diagnostic, self.wake_kinds))
            self.d = {**self.d, "events": original_events}
        is_push = self.is_push_adapter
        from gateway.wake import WakeNotAccepted

        # A requested wake is required even when its passive ping already landed.
        if wake_payloads:
            try:
                for self.synth, self.wake_diagnostic, self.wake_kinds in wake_payloads:
                    await self.wake()
                self.clear_failures()
            except WakeNotAccepted as _wake_exc:
                # Startup / a full queue is not a dead destination: keep the durable subscription
                # and retry. A refusal whose FIELD proves the destination can never serve this wake
                # (an absent or unreadable receipt, an adapter with no inbound handler on the
                # desktop ``local`` channel) never clears — retrying it every tick is what flooded
                # the journal (139 rows in 12 min for one card) — so it is journalled and dropped on
                # the first refusal, one line only.
                from gateway.wake import PERMANENT_REFUSAL_FIELDS
                if self._wake_refusal_is_permanent(_wake_exc, PERMANENT_REFUSAL_FIELDS):
                    await self._wake_refused(_wake_exc)
                    return
                logger.info(
                    "kanban notifier: wake deferred for %s on %s (reason=%s field=%s); claim rewound",
                    self.task_id, self.platform_str, getattr(_wake_exc, 'reason', None),
                    getattr(_wake_exc, 'field', None))
                await self.rewind()
                return
            except Exception as _wk_err:
                await self._wake_failed(
                    "kanban notifier: wake-only delivery failed for %s on %s (attempt %d/%d): %s" if is_push
                    else "kanban notifier: wake self-post failed for %s on %s (attempt %d/%d): %s",
                    _wk_err,
                )
                return

        # Delivery complete: the author's Telegram duplicate of the two classes (final
        # artifacts / needs-attention) — best-effort, deduplicated, journaled; routine terminal
        # events are skipped with a reason. Runs before the cursor advances so a retry within
        # the row's window cannot double-send on top of a succeeded duplicate.
        # The 2026-12-11 "mirror the report into the owner's live desktop chat" leg was removed
        # with that cancelled rule — a card's result reaches its setting-chat binding and
        # nowhere else.
        await self._duplicate_to_author()
        await self.advance()
        if not is_push:
            self.clear_failures()
        # Unsubscribe only on archive; ``done`` is reversible.
        if self.task and self.task.status == "archived":
            await self.unsub()

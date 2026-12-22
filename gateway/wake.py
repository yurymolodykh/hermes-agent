"""Wake an existing agent session from a background completion event. Push-capable adapters
(``supports_async_delivery``) get a synthetic ``MessageEvent(internal=True)`` via handle_message;
stateless adapters (API server) would run that under a ``build_session_key()`` key that never
matches the raw ``X-Hermes-Session-Id`` real turns use (invisible parallel session), so we self-POST
``/v1/chat/completions`` with the raw id header to resume the REAL session. Exception:
async-delegation completions: the CLIENT owns the next turn, so they are never self-POSTed as a
new ``role=user`` prompt (could cross a pending human-confirmation gate); instead
``persist_delegation_delivery`` writes a durable DELIVERY row (``display_kind=
"async_delegation_complete"``, read by TUI/desktop pollers). Failures RAISE (after bounded retries
on transient errors) so callers can rewind cursors / retry instead of silently losing the event."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

# A wake self-post runs the whole agent turn synchronously (stream=false); generous ceiling so long
# tool-using turns aren't killed mid-flight.
WAKE_TURN_TIMEOUT_SECONDS = 600.0

# Backoff between retries on transient failures. The API server has no per-session lock (concurrent
# turns are last-writer-wins) but DOES enforce a global max_concurrent_runs cap via HTTP 429, which
# is worth waiting out.
_RETRY_DELAYS_SECONDS = (2.0, 5.0, 10.0)


def adapter_supports_push(adapter: Any) -> bool:
    """Whether this adapter can push a message to the user after a turn ends. Reads
    ``supports_async_delivery`` off the adapter class rather than the request-scoped contextvar
    (background watchers run outside any bound session context). Adapters that don't declare
    the flag are push-capable."""
    return bool(getattr(adapter, "supports_async_delivery", True))


def adapter_delivers_passively(adapter: Any) -> bool:
    """Whether ``adapter.send()`` really reaches the chat, i.e. a producer can show a message
    WITHOUT spending a turn. Reads ``delivers_passively`` (default True) — the desktop ``local``
    adapter's ``send()`` is a no-op and the stateless API server answers success=False, so both
    declare False there. That is the question a delivery policy must ask before assuming an update
    arrives "passively"; ``adapter_supports_push`` answers the different one (can a background
    producer wake a turn at all), and the desktop channel is push-capable but not passive."""
    return bool(getattr(adapter, "delivers_passively", True))


# Store refusal codes (``RuntimeStoreError.reason``) that refuse a notice for good by themselves: the
# route has no session (``not_found``) or the payload is malformed (``invalid_params``). A bare
# ``admission_conflict`` proves nothing: an unowned completion, or one pinned to a live session the
# route does not run, may still find its owner (d6635ffe03b), so it is permanent only when the
# authority's state proves the pin gone (``refusal_proven_permanent``). Every other refusal
# (``runtime_draining`` during a restart's after-turn wait or a parked profile, ``queue_full``,
# ``session_busy``, ``stale_epoch``, ...) clears on its own: back off, never give the notice up.
PERMANENT_REFUSAL_REASONS = frozenset({'not_found', 'invalid_params'})


class WakeNotAccepted(RuntimeError):
    """No adapter admission: retry without treating a healthy chat as dead. ``reason`` is the
    store's refusal code when the session authority refused it, ``runtime_draining`` when the
    adapter path refused it during a drain (None: the adapter did not accept); ``field``/``detail``
    name the exact check that refused (the store's own, e.g. ``receipt_missing``);
    ``permanent`` is set once the refusal is proven final (``refusal_proven_permanent``)."""

    def __init__(self, message: str = "internal wake not accepted by adapter", *, reason: Optional[str] = None,
                 field: Optional[str] = None, detail: Optional[str] = None):
        super().__init__(message)
        self.reason = reason
        self.field = field
        self.detail = detail
        self.permanent = False


#: ``field`` values that a durable wake producer may bound: the profile store the wake runs in holds
#: no such session (``receipt_missing``) or an unreadable one (``receipt_corrupt``), or the adapter
#: it would be handed to has no inbound handler (``no_message_handler``). Only ``no_message_handler``
#: is channel-dependent: the desktop ``local`` adapter never has one (it can only serve turns admitted
#: through the session authority), so there it is permanent and retrying is a loop; on a push/messaging
#: channel it is the transient startup window before the adapter's handler is hooked up and must be
#: retried. The notifier resolves that per channel (``_wake_refusal_is_permanent``); the others are
#: permanent for every channel.
PERMANENT_REFUSAL_FIELDS = frozenset({'receipt_missing', 'receipt_corrupt', 'no_message_handler'})


def session_owned_by_profile(config: Any, profile: Optional[str], session_id: Any) -> bool:
    """True when a stateless (``api_server``) destination's raw session id is canonically owned by
    served *profile*'s own session store.

    A shared-listener mirror platform has no chat/thread/guild anchor a ``profile_routes`` entry
    could match, so the session store itself is the ownership proof: the row must exist in that
    profile's ``state.db`` under its own home and carry that profile's stamp (a NULL legacy stamp
    belongs to the store's own profile — the same rule the dashboard's session routes apply). An
    unserved profile, a missing row, a row stamped for another profile, or an unreadable store all
    fail closed. Shared by the Kanban notifier and the background-process wake path.
    """
    import contextlib
    from pathlib import Path
    if not session_id or not profile:
        return False
    profile = str(profile)
    try:
        from gateway.run import _multiplex_profile_homes
        home = dict(_multiplex_profile_homes(config)).get(profile)
        if home is None:
            return False
        from hermes_state import SessionDB
        db = SessionDB(Path(home) / "state.db", read_only=True)
    except Exception as exc:
        logger.debug("wake: session ownership check unavailable for %s/%s: %s", profile, session_id, exc)
        return False
    try:
        row = db.get_session(str(session_id))
    except Exception as exc:
        logger.debug("wake: session ownership lookup failed for %s/%s: %s", profile, session_id, exc)
        return False
    finally:
        with contextlib.suppress(Exception):
            db.close()
    return bool(row) and (row.get("profile_name") or profile) == profile


async def admit_internal_event(adapter: Any, event: Any) -> None:
    """Require a concrete adapter admission, not merely a handler returning None.

    The public handler return stays unchanged. This receipt means scheduled/queued,
    not model execution, authorization of a later turn, or successful outbound delivery.
    """
    event._gateway_accepted = False
    # A draining gateway answers new work with a drain notice and discards queued follow-ups,
    # so a wake admitted now would never run. Refuse it so the caller keeps it for a retry.
    if _runner_draining(adapter):
        raise WakeNotAccepted("gateway is draining; retry after restart", reason="runtime_draining")
    await adapter.handle_message(event)
    if event._gateway_accepted is not True:
        # An adapter with no inbound handler cannot accept a synthetic event at all (the desktop
        # ``local`` adapter never has one: its turns are authority admissions). Name that cause, so a
        # durable producer bounds itself instead of rewinding the claim on a refusal that never clears.
        if getattr(adapter, "_message_handler", None) is None:
            raise WakeNotAccepted(
                "internal wake not accepted by adapter: no inbound message handler",
                reason="no_message_handler", field="no_message_handler",
                detail=str(getattr(adapter, "name", "") or ""))
        raise WakeNotAccepted()
    # handle_message can await before it claims or queues the event (Telegram topic recovery, the
    # busy handler's profile scope). A drain seen here dooms the stored event: the drain gate refuses
    # a claimed turn and the pending discard drops a queued follow-up. Refuse it so the producer
    # retries it after the restart.
    if _runner_draining(adapter):
        raise WakeNotAccepted("gateway began draining during admission; retry after restart",
                              reason="runtime_draining")
    # No drain began before or during admission, so the producer takes this receipt as final and
    # will not retry: a drain that begins later must run the wake rather than drop it (#138123).
    event._admitted_before_drain = True


def _runner_draining(adapter: Any) -> bool:
    return getattr(getattr(adapter, "gateway_runner", None), "_draining", False) is True


async def deliver_wake(adapter: Any, *, text: str, session_id: str = "", source: Any = None,
                       notification_category: str = "result", profile: Optional[str] = None,
                       metadata: Optional[dict] = None,
                       event_key: Optional[str] = None) -> None:
    """Deliver a wake turn to the session behind ``adapter``. ``session_id`` is the RAW session id
    (``X-Hermes-Session-Id`` / state.db key) — required for non-push adapters. ``source`` is the
    ``SessionSource`` for the synthetic event — required for push-capable adapters. ``profile``
    names the served profile that canonically owns a non-push destination; a non-default value is
    delivered in-process under the caller's profile scope (see ``_self_post_chat_completion``).
    ``metadata`` is the producer's structured reference to what it is waking about (a Kanban wake
    stamps ``kanban_card_id`` / ``kanban_event_kinds`` there, so the closed-card gate never has to
    read the rendered text).
    ``event_key`` names the producing event (``"<task_id>:<highest event id>"`` for a card wake):
    it makes the admission identity reproducible, so re-delivering the same event does not admit
    a duplicate. Raises on failure so the caller can rewind/retry."""
    # The card may have closed while this wake was in flight; every route out of here re-reads the
    # board first, so a wake for a closed card is journalled and dropped instead of delivered.
    from gateway.session_automation import closed_card_wake_reason, note_closed_card_wake
    card_id = (metadata or {}).get("kanban_card_id")
    kinds = (metadata or {}).get("kanban_event_kinds")
    if card_id is not None or kinds is not None:
        suppressed = closed_card_wake_reason(None, card_id=card_id, kinds=kinds)
    else:
        suppressed = closed_card_wake_reason(text)
    if suppressed is not None:
        note_closed_card_wake(*suppressed, source, "deliver")
        return
    if adapter_supports_push(adapter):
        if source is None:
            raise ValueError("deliver_wake: push-capable adapter requires a SessionSource")
        from gateway.platforms.event import MessageEvent, MessageType
        runner = getattr(adapter, "gateway_runner", None)
        if runner is not None:
            from gateway.session_automation import admit_route_wake
            from hermes_state_runtime import RuntimeStoreError
            category = {"notification_category": notification_category} if notification_category != "result" else {}
            if metadata:
                category.update(metadata)
            try:
                if await admit_route_wake(runner, adapter, source, text, "kanban-wake", category,
                                          event_key=event_key):
                    return  # committed to the session FIFO: never interrupts the admitted turn
            except RuntimeStoreError as exc:
                raise WakeNotAccepted(str(exc), reason=exc.reason, field=exc.field, detail=exc.detail) from exc
        synth_event = MessageEvent(text=text, message_type=MessageType.TEXT, source=source, internal=True,
                                   metadata={"notification_category": notification_category, **(metadata or {})})
        await admit_internal_event(adapter, synth_event)
        return
    if not session_id:
        raise ValueError("deliver_wake: non-push adapter (supports_async_delivery=False) "
                         "requires the raw session id to self-post the wake turn")
    extra: dict = {}
    if profile:
        extra["profile"] = profile
    if notification_category == "diagnostic":
        extra["notification_category"] = notification_category
    await _self_post_chat_completion(adapter, text=text, session_id=session_id, **extra)


def _delegation_display_metadata(evt: dict) -> dict:
    """Display-only metadata for a persisted delegation delivery row. Mirrors
    ``tui_gateway.server._async_delegation_display_metadata`` (same ``display_kind`` consumer
    contract) without importing the TUI stack."""
    raw_results = evt.get("results")
    results = [r for r in raw_results if isinstance(r, dict)] if isinstance(raw_results, list) else []
    task_count = len(results) or 1
    completed_count = sum(1 for r in results if r.get("status") in {"completed", "success"})
    failed_count = sum(1 for r in results if r.get("status") in {"failed", "error"})
    metadata = {"delegation_id": str(evt.get("delegation_id") or ""), "task_count": task_count,
                "completed_count": completed_count or task_count - failed_count,
                "failed_count": failed_count}
    if evt.get("task_failure_notice"):
        metadata["delivery_notice"] = f"task_failure:{results[0].get('task_index', '') if results else ''}"
        metadata["notification_category"] = "diagnostic"
        from gateway.warning_notifications import warning_notifications_enabled
        if not warning_notifications_enabled("api_server"):
            metadata["presentation_suppressed"] = True
    duration = evt.get("total_duration_seconds") or evt.get("duration_seconds")
    if isinstance(duration, (int, float)):
        metadata["duration_seconds"] = duration
    return metadata


async def persist_delegation_delivery(adapter: Any, *, text: str, session_id: str, evt: Optional[dict] = None) -> None:
    """Persist an async-delegation completion as a durable DELIVERY row (see module docstring)
    WITHOUT running any agent turn. Raises on failure so the caller can release the durable claim
    and retry.

    85957: on stateless api_server sessions the client owns the turn after ``event.complete`` — a completion
    must never become a new ``role=user`` prompt via the self-post (that starts an unauthorized agent turn
    and can cross a pending human-confirmation gate). Instead, append the completion to the session
    transcript as a timeline bookkeeping row (``display_kind="async_delegation_complete"`` + display
    metadata — the exact shape the TUI/desktop delivery path persists), WITHOUT running any agent turn.
    Clients polling ``GET /api/sessions/{id}/messages`` see it immediately; the pre-request repair belt
    folds it into the next real client turn as context. See #85957.
    """
    if not session_id:
        raise ValueError("persist_delegation_delivery: raw session id required to persist "
                         "the completion on the api_server session transcript")
    ensure = getattr(adapter, "_ensure_session_db", None)
    db: Any = await asyncio.to_thread(ensure) if callable(ensure) else None
    if db is None:
        raise RuntimeError("persist_delegation_delivery: api_server SessionDB unavailable — "
                           f"cannot persist completion for session {session_id}")
    # #98619: the parent run may have compressed/rotated between dispatch and this detached
    # completion — the captured origin id is then a closed parent and the append below is
    # rejected with CompressionSessionClosedError forever (the watcher retries the same stale
    # id). Adopt the live continuation tip first, the same canonical resolution
    # /api/sessions/{id}/messages reads use, so the delivery row lands where the next run and
    # the messages endpoint both resolve. Fails open to the original id.
    resolver = getattr(db, "resolve_resume_session_id", None)
    if callable(resolver):
        try:
            resolved = await asyncio.to_thread(resolver, session_id)
            if resolved:
                session_id = str(resolved)
        except Exception:
            logger.debug("delegation delivery continuation resolve failed for %s", session_id, exc_info=True)
    await asyncio.to_thread(
        db.append_delegation_delivery, session_id, text, _delegation_display_metadata(evt or {}),
    )
    logger.info(
        "async delegation completion persisted as delivery row for api_server session %s (no wake turn)", session_id
    )


#: The presentation kind of a Kanban event recorded passively into a live chat transcript. It is
#: deliberately NOT a machinery kind (``MACHINERY_DISPLAY_KINDS``): a machinery row is invisible to
#: the model context and treated as an echo by the attention heuristics, so a mission/card closing
#: recorded with one never surfaced as a message the owner or the agent could act on (t_549a3d6d).
#: An unknown-to-the-UI kind renders as a plain incoming message in every client (desktop
#: hydration and the TUI both fall through to a bubble for unrecognised ``display_kind`` values),
#: which is exactly what a closing summary must be: a visible message in the session. Only a row
#: admitted to the session FIFO (a wake) runs a turn; this path writes only a transcript row.
KANBAN_PASSIVE_DISPLAY_KIND = "kanban_notice"


def owner_live_chat(runner: Any, profile: str = "") -> str:
    """The desktop chat the owner is working in right now (``""`` when unknown).

    One rule, two callers: the kanban notifier writes a card's completion into it and the
    mission summary writes the board picture into it — if each kept its own lookup they
    would drift and the owner would get the two halves of the same story in different chats.

    Read-only and best-effort. The address is chosen by the OWNER'S ATTENTION, not by agent
    activity: the 14.12 complaint was a morning issue landing in a chat the agent had just
    worked in while the owner read another one. :func:`pick_owner_chat` holds the tiers;
    candidates come from core's own local source list
    (``gateway/session_listing.py:_LOCAL_SOURCES``) — a chat the desktop app opened as
    ``gui`` is addressed exactly like a ``local`` one, which is what the 11.12 complaint
    (reports stopped reaching the desktop chat) was about.
    """
    from pathlib import Path

    homes: list[tuple[str, Any]] = []
    try:
        from gateway.run import _multiplex_profile_homes
        homes = list(_multiplex_profile_homes(getattr(runner, "config", None)))
    except Exception:  # health: allow BLE001 -- the multiplex list is an optimisation
        homes = []
    if not homes:
        try:
            from hermes_constants import get_hermes_home
            homes = [(profile or "default", get_hermes_home())]
        except Exception:  # health: allow BLE001 -- address lookup is optional
            return ""
    ordered = ([h for h in homes if not profile or h[0] == profile]
               + [h for h in homes if profile and h[0] != profile])
    # Never address another person's chat: only the subscribing profile's own home and the
    # root install are candidates, whatever the multiplex list enumerates.
    ordered = [h for h in ordered if h[0] in {profile or "default", "default"}][:2]
    for _name, home in ordered:
        db_path = Path(home) / "state.db"
        if not db_path.exists():
            continue
        try:
            import sqlite3
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
            try:
                picked = pick_owner_chat(conn)
            finally:
                conn.close()
        except Exception as exc:  # health: allow BLE001 -- address lookup is optional
            logger.debug("kanban: cannot read owner chat from %s: %s", db_path, exc)
            continue
        if picked:
            session_id, basis = picked
            logger.info("kanban: owner desktop chat %s chosen by %s (%s)",
                        session_id, basis, db_path)
            return session_id
    return ""


def pick_owner_chat(conn: Any) -> Optional[tuple[str, str]]:
    """Choose the live local-surface session the OWNER attends in one profile's state.db.

    Returns ``(session_id, basis)`` — the basis string goes to the log so every delivery is
    auditable against the rule — or ``None`` when the profile has no live local-surface chat
    at all; the caller must then journal ``no-owner-chat`` rather than pass a random chat
    off as a delivery to the owner. Three tiers, first hit wins:

    1. ``owner-last-message`` — the candidate whose last human transcript row is the newest:
       the owner spoke there last;
    2. ``owner-last-read`` — the candidate with the newest ``last_read_at`` watermark: the
       owner opened it last;
    3. ``freshest-fallback`` — the pre-14.12 rule (newest ``last_activity_at``), kept only
       when neither attention signal exists, and logged as the fallback it is.

    Split out of :func:`owner_live_chat` so the acceptance probe can run the identical rule
    against a live ``state.db`` read-only.
    """
    candidates = conn.execute(
        "SELECT id FROM sessions"
        " WHERE source IN ('local','gui','tui','cli','desktop')"
        "   AND ended_at IS NULL AND archived = 0"
        "   AND (chat_type IS NULL OR chat_type IN ('dm','direct','private'))"
        " ORDER BY last_activity_at DESC").fetchall()
    ids = [str(r[0]) for r in candidates]
    if not ids:
        return None
    return (_owner_last_message_chat(conn, ids) or _owner_last_read_chat(conn, ids)
            or (ids[0], "freshest-fallback"))


def _owner_last_message_chat(conn: Any, ids: list[str]) -> Optional[tuple[str, str]]:
    """Tier 1: the session whose last human message is the newest among the candidates.

    Machinery rows (the summary's own ``internal_notification`` writes, process-complete
    notices) ride ``role='user'`` too, so they are excluded from the "last message" itself:
    counting them would let one delivery pin every later delivery to the chat it just wrote
    into, and the owner's real chat would lose to that echo. The passive Kanban row is visible
    (not machinery, t_549a3d6d) but is still an echo, not the owner speaking — it is excluded
    here for the same reason.
    """
    import sqlite3

    from gateway.response_filters import MACHINERY_DISPLAY_KINDS

    kinds = sorted(MACHINERY_DISPLAY_KINDS | {KANBAN_PASSIVE_DISPLAY_KIND})
    ph = ",".join("?" * len(ids))
    kh = ",".join("?" * len(kinds))
    try:
        rows = conn.execute(
            f"SELECT m.session_id, m.role, m.timestamp FROM messages m"
            f" JOIN (SELECT session_id, MAX(id) AS mid FROM messages"
            f"  WHERE session_id IN ({ph}) AND active = 1 AND _compressed_summary = 0"
            f"    AND (display_kind IS NULL OR display_kind NOT IN ({kh}))"
            f"  GROUP BY session_id) t ON m.id = t.mid",
            [*ids, *kinds]).fetchall()
    except sqlite3.Error as exc:  # an older state.db may carry no messages table at all
        logger.debug("kanban: owner-chat last-message probe unavailable: %s", exc)
        return None
    best: Optional[tuple[float, str]] = None
    for sid, role, ts in rows:
        if str(role) != "user":
            continue
        key = (float(ts or 0.0), str(sid))
        if best is None or key > best:
            best = key
    return (best[1], "owner-last-message") if best else None


def _owner_last_read_chat(conn: Any, ids: list[str]) -> Optional[tuple[str, str]]:
    """Tier 2: the session the owner opened last (newest read watermark).

    ``last_read_at`` is stamped when the app marks a session read; NULL/0 mean "never
    opened / marked unread" — no attention evidence, so they do not qualify.
    """
    import sqlite3

    ph = ",".join("?" * len(ids))
    try:
        row = conn.execute(
            f"SELECT id FROM sessions WHERE id IN ({ph})"
            " AND last_read_at IS NOT NULL AND last_read_at > 0"
            " ORDER BY last_read_at DESC LIMIT 1", ids).fetchone()
    except sqlite3.Error:  # pre-watermark schemas carry no last_read_at column
        return None
    return (str(row[0]), "owner-last-read") if row else None


async def persist_kanban_passive_delivery(
    runner: Any, *, text: str, session_id: str,
    notify_category: str = "result",
) -> None:
    """Write a Kanban FRAME event (a final deliverable) into a live chat's transcript as a PASSIVE
    display row WITHOUT running any agent turn.

    The desktop ``local`` channel is wake-capable but its ``send()`` is a no-op, so the notifier
    could previously only deliver a completion by waking the live session — which ran a full agent
    turn, putting a card's event into the conversation as a user reply (the "обсуждаем диск,
    гермес отвечает про чужую карточку" complaint). This is the passive delivery path that
    channel physically lacked: append the rendered event to the session transcript as a durable
    ``display_kind`` row the app shows as an incoming notification and that is never queued to the
    FIFO. Raises on failure so the caller must rewind the claim — a failed write must not be
    counted as a delivery (the delivery journal is the accounting).
    """
    if not session_id:
        raise ValueError("kanban passive delivery: raw session id required")
    store = getattr(runner, "session_store", None)
    if store is None or not callable(getattr(store, "append_to_transcript", None)):
        raise RuntimeError("kanban passive delivery: no session store — cannot persist the event")
    content = str(text or "")
    # A single correlation id for the row and the live frame: the durable transcript row
    # carries it (``display_metadata.message_uid``, countable for the no-duplicate audit) and the
    # published ``message.interim`` frame carries the same id, so a viewer can tie the live bubble
    # to exactly one durable row and replay can never insert a second one.
    message_uid = uuid.uuid4().hex
    message = {
        "role": "user",
        "content": content,
        "display_kind": KANBAN_PASSIVE_DISPLAY_KIND,
        "display_metadata": {"notification_category": notify_category, "message_uid": message_uid},
    }
    # Order is load-bearing: the durable row must land first (requirement 4). Only after the write
    # succeeds do we push a live frame into the OPEN window so the owner sees it immediately,
    # without entering the FIFO and without running an agent turn (grid: no-wake). The publish
    # reuses the session's own event stream (``SessionEvents.publish``): it stamps the frame into
    # the session's replay ring (so a reconnecting/view-late client catches it exactly once via the
    # existing ``session.events.since`` replay — requirement 2), returns False when no live viewer
    # holds the session without raising (closed window keeps just the durable row — requirement 3),
    # and raises are contained so a stream hiccup never turns a persisted delivery into a failure.
    await asyncio.to_thread(store.append_to_transcript, session_id, message)
    # The closing must also surface the session in the list: a passive row alone leaves the row's
    # ``last_activity_at`` at the last real turn, so the chat sits untouched at the bottom while
    # its history holds the summary (t_549a3d6d). ``append_message`` already bumped
    # ``message_count``; stamp the activity clock through the store's own handle. A failed stamp
    # never rewinds a delivery whose durable row already landed.
    touch = getattr(store, "touch_session_activity", None)
    if callable(touch):
        try:
            await asyncio.to_thread(touch, session_id)
        except Exception:  # health: allow BLE001 -- the durable row already landed
            logger.warning("kanban notifier: passive row landed but the activity stamp failed "
                           "for session %s", session_id, exc_info=True)
    try:
        from gateway.session_plugin_rpc import publish_session_event
        delivered = publish_session_event(
            session_id, "message.interim",
            {"text": content, "message_uid": message_uid},
        )
    except Exception as exc:  # health: allow BLE001 -- the durable delivery already succeeded
        logger.warning(
            "kanban notifier: passive row persisted for session %s but live fan-out failed: %s",
            session_id, exc,
        )
        delivered = False
    logger.info(
        "kanban notifier: final event delivered passively to session %s (no wake turn, live=%s)",
        session_id, delivered,
    )


async def _self_post_chat_completion(adapter: Any, *, text: str, session_id: str,
                                      notification_category: str = "result",
                                      profile: Optional[str] = None) -> None:
    """POST the wake text to the in-pod API server as a normal session turn, using the adapter's
    own bind host/port/key. Session continuation via ``X-Hermes-Session-Id`` is 403-gated on
    ``API_SERVER_KEY``, so a missing key is a hard error rather than a wake in a fresh session
    nobody watches.

    ``profile`` (a served secondary under ``gateway.multiplex_profiles``) takes the IN-PROCESS
    route instead of the HTTP one: the shared listener's ``/p/<profile>/`` mirror authenticates
    with that profile's own ``API_SERVER_KEY`` — which a route-only profile legitimately does not
    have — and an unprefixed self-post would resume the session in the DEFAULT profile's store.
    The caller already holds the owner profile's runtime scope, so the turn lands in that profile's
    own session. A non-default profile whose adapter cannot run in-process fails closed.
    """
    if profile and str(profile) != "default":
        in_process: Any = getattr(adapter, "run_internal_session_turn", None)
        if not callable(in_process):
            raise RuntimeError(
                f"wake self-post for served profile {profile!r} requires in-process session "
                "delivery; refusing to self-post as the default profile")
        await in_process(session_id=session_id, text=text, profile=str(profile),
                         notification_category=notification_category)
        return
    import aiohttp
    host = str(getattr(adapter, "_host", "") or "127.0.0.1")
    if host in ("0.0.0.0", "::", "*"):
        host = "127.0.0.1"  # wildcard bind — connect over loopback
    port = int(getattr(adapter, "_port", 0) or 8642)
    api_key = str(getattr(adapter, "_api_key", "") or "")
    if not api_key:
        raise RuntimeError("wake self-post requires API_SERVER_KEY: session continuation via "
                           "X-Hermes-Session-Id is rejected (403) on an unauthenticated API "
                           "server, so the wake cannot reach the target session")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # bare IPv6 literal
    url = f"http://{host}:{port}/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "X-Hermes-Session-Id": session_id}
    payload = {"model": str(getattr(adapter, "_model_name", "") or "hermes-agent"),
               "messages": [{"role": "user", "content": text}], "stream": False}
    if notification_category == "diagnostic":
        payload["hermes_notification_category"] = "diagnostic"
    last_err: Optional[BaseException] = None
    attempts = 1 + len(_RETRY_DELAYS_SECONDS)
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(_RETRY_DELAYS_SECONDS[attempt - 1])
        try:
            timeout = aiohttp.ClientTimeout(total=WAKE_TURN_TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout) as http:
                async with http.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 429:  # concurrency cap — transient; back off and retry
                        last_err = RuntimeError(
                            f"wake self-post got HTTP 429 (concurrency cap) for session {session_id}"
                        )
                        logger.warning("%s; attempt %d/%d", last_err, attempt + 1, attempts)
                        continue
                    if resp.status >= 400:  # non-transient (auth/validation): fail immediately
                        body = (await resp.text())[:300]
                        raise RuntimeError(
                            f"wake self-post failed for session {session_id}: HTTP {resp.status}: {body}"
                        )
                    await resp.read()
                    logger.info("wake self-post delivered for session %s (attempt %d)", session_id, attempt + 1)
                    return
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            last_err = exc
            logger.warning("wake self-post transient failure for session %s (attempt %d/%d): %s",
                           session_id, attempt + 1, attempts, exc)
    raise RuntimeError(
        f"wake self-post gave up for session {session_id} after {attempts} attempts: {last_err}"
    ) from last_err

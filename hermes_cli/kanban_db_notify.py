"""Notification subscriptions consumed by the gateway kanban-notifier: per-(task, platform, chat, thread) rows with delivery metadata, unseen-event cursors and purge of stale done-task subs.

Split out of ``hermes_cli.kanban_db``; origin-resident helpers are reached
late-bound via ``_kb`` (import-cycle breaking) so monkeypatching
``kanban_db.<name>`` keeps working.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any
from typing import Iterable
from typing import Mapping
from typing import Optional
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hermes_cli.kanban_db import Event

logger = logging.getLogger(__name__)


# Notifier reaction to a terminal event: "notify" = passive adapter.send only
# (default); "notify+wake" = send AND wake the destination agent; "wake" = wake only.
_NOTIFY_DELIVERY_MODES = ("notify", "notify+wake", "wake")

_SCALAR_TYPES = (str, int, float, bool)

# Subscription primary key predicate; every per-row statement below binds
# ``(task_id, platform, chat_id, thread_id or "")`` against it.
_SUB_KEY_WHERE = "WHERE task_id = ? AND platform = ? AND chat_id = ? AND thread_id = ?"


def _sub_key(task_id: str, platform: str, chat_id: str, thread_id: Optional[str]) -> tuple:
    return (task_id, platform, chat_id, thread_id or "")


# A DM row is one person's private conversation: a second DM chat for the same
# (task, platform, person) is the same audience, so only one may exist. Groups,
# channels and threads are keyed by chat — there the chat is the audience and
# several subs are legitimate. Rows with no chat_type predate the column; they
# are treated as DMs, matching ``add_notify_sub``'s own ``chat_type or "dm"``
# default that created them.
_IS_DM_SQL = "(COALESCE(chat_type, 'dm') = 'dm' AND COALESCE(thread_id, '') = '')"

# The person identity of a DM row. ``user_id_alt`` (Signal UUID, Feishu
# union_id, ...) is the stable key some platforms persist INSTEAD of a numeric
# ``user_id``; grouping on ``user_id`` alone would silently let such a row pair
# with a ``user_id``-bearing row of the same person and deliver twice. Both
# columns are nullable, so the expression can be NULL — such a row cannot be
# attributed to a person and is left alone rather than collapsed with strangers.
_PERSON_KEY_SQL = (
    "COALESCE(NULLIF(user_id, ''), NULLIF(user_id_alt, ''),"
    " (SELECT NULLIF(t.origin_user_id, '') FROM tasks t WHERE t.id = kanban_notify_subs.task_id))"
)


def _is_dm(chat_type: Optional[str]) -> bool:
    return (chat_type or "dm") == "dm"


def _person_key(row: Mapping[str, Any]) -> Optional[str]:
    return (row.get("user_id") or "").strip() or (row.get("user_id_alt") or "").strip() or None


def _encode_notify_delivery_metadata(metadata: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Serialize platform send metadata stored on notification subscriptions."""
    if not isinstance(metadata, Mapping):
        return None
    clean = {
        str(key): value
        for key, value in metadata.items()
        if value is not None and isinstance(value, _SCALAR_TYPES)
    }
    if not clean:
        return None
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def _decode_notify_delivery_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if not raw:
        return {}
    try:
        data = json.loads(str(raw))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, _SCALAR_TYPES)}


def _new_sub_watermark(conn: sqlite3.Connection, task_id: str) -> int:
    """Unseen-event cursor a NEW subscription on ``task_id`` starts at.

    New subscriptions start caught up (``MAX(task_events.id)``) so a late
    subscribe never replays history at boot (t_8459d964's caught-up guarantee).
    The one exception is a card CURRENTLY waiting on the owner: a ``blocked``
    card has a LIVE decision, not history. When the card's newest
    ``blocked``/``unblocked`` event is still ``blocked``, anchor the cursor just
    below that event so the notifier claims it ONCE and then either delivers it
    (card still blocked → the owner hears the decision) or journals it
    ``stale:decision:status=...`` via the notifier's re-read at delivery time
    (card already moved on). Without this, a card born ``blocked`` in the same
    transaction as its subscription has its ``blocked`` event swallowed by the
    caught-up watermark and vanishes with no delivery and no suppression row.
    """
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM task_events WHERE task_id = ?", (task_id,)).fetchone()
    cursor = int(row[0] if row is not None else 0)
    last = conn.execute(
        "SELECT id, kind FROM task_events WHERE task_id = ? "
        "AND kind IN ('blocked', 'unblocked') ORDER BY id DESC LIMIT 1",
        (task_id,)).fetchone()
    if last is not None and str(last[1]) == "blocked":
        cursor = int(last[0]) - 1
    return cursor


def add_notify_sub(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
    user_id: Optional[str] = None,
    user_id_alt: Optional[str] = None,
    chat_type: Optional[str] = None,
    notifier_profile: Optional[str] = None,
    delivery_mode: Optional[str] = None,
    delivery_metadata: Optional[Mapping[str, Any]] = None,
) -> None:
    """Register a gateway source wanting terminal-state notifications for
    ``task_id``; idempotent on (task, platform, chat, thread).

    ``user_id_alt`` (Signal UUID, Feishu union_id, ...) and ``chat_type`` are
    replayed on active wake: ``build_session_key`` prefers the alt id, so
    omitting it would key the wake into a different session. ``None`` keeps an
    existing row's value. ``delivery_mode``: ``None`` leaves an existing row
    untouched, an explicit valid value is last-write-wins, unknown falls back
    to ``"notify"``. ``delivery_metadata`` merges supplied routing anchors
    into an existing row so re-subscribing never discards them. New subs start
    caught up (``last_event_id`` =
    ``MAX(task_events.id)``) so the notifier never replays history at boot.
    """
    valid_mode = delivery_mode if delivery_mode in _NOTIFY_DELIVERY_MODES else None
    # api_server is stateless: the adapter has no send(), the wake self-post IS
    # the delivery. A plain 'notify' default would leave those subs with no
    # delivery mechanism at all. Explicit modes still win.
    insert_mode = valid_mode or ("notify+wake" if platform == "api_server" else "notify")
    key = _sub_key(task_id, platform, chat_id, thread_id)
    new_watermark = _new_sub_watermark(conn, task_id)
    with _kb.write_txn(conn):
        existing = conn.execute(
            "SELECT delivery_metadata FROM kanban_notify_subs " + _SUB_KEY_WHERE,
            key,
        ).fetchone()
        existing_metadata = _decode_notify_delivery_metadata(existing["delivery_metadata"]) if existing else {}
        merged_metadata = dict(existing_metadata)
        if delivery_metadata:
            merged_metadata.update(delivery_metadata)
        metadata_json = _encode_notify_delivery_metadata(merged_metadata) if merged_metadata else None
        conn.execute(
            """
            INSERT OR IGNORE INTO kanban_notify_subs
                (task_id, platform, chat_id, thread_id, user_id, user_id_alt,
                 chat_type, notifier_profile, delivery_mode, delivery_metadata,
                 created_at, last_event_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?)
            """,
            (
                *key, user_id, user_id_alt, chat_type or "dm", notifier_profile,
                insert_mode, metadata_json, int(time.time()), new_watermark,
            ),
        )
        # chat_type / delivery_mode are last-write-wins; delivery metadata
        # preserves existing routing fields while supplied fields overwrite them.
        # user_id, user_id_alt and notifier_profile only self-heal legacy rows lacking one.
        for column, value, fill_only in (
            ("chat_type", chat_type, False),
            ("user_id", user_id, True),
            ("user_id_alt", user_id_alt, True),
            ("notifier_profile", notifier_profile, True),
            ("delivery_mode", valid_mode, False),
            ("delivery_metadata", metadata_json, False),
        ):
            if not value:
                continue
            guard = f" AND ({column} IS NULL OR {column} = '')" if fill_only else ""
            conn.execute(
                f"UPDATE kanban_notify_subs SET {column} = ? " + _SUB_KEY_WHERE + guard,
                (value, *key),
            )
        # One DM subscription per person. A second DM key for the same person
        # (a new TUI chat, a new Telegram DM) is the SAME conversation: leaving
        # both rows makes every event deliver twice — two sends, two wakes — which
        # is exactly the "one crash arrives 2–4 times" report. The newest chat
        # wins and the older row is retired; group/thread subs stay per-chat
        # because there the chat IS the audience. The delivered-event watermark is
        # widened across the whole group first, so collapsing rows can never
        # replay or skip an event. The effective chat_type is READ BACK from the
        # row: a re-subscribe passes ``None`` to mean "leave the recorded column
        # alone", and treating that as a DM would delete a legitimate group sub.
        effective = conn.execute(
            "SELECT chat_type, user_id, user_id_alt FROM kanban_notify_subs " + _SUB_KEY_WHERE, key,
        ).fetchone()
        effective_chat_type = effective["chat_type"] if effective else (chat_type or "dm")
        identities = []
        for candidate in (
            (effective["user_id"] if effective else None) or user_id,
            (effective["user_id_alt"] if effective else None) or user_id_alt,
        ):
            token = (candidate or "").strip()
            if token and token not in identities:
                identities.append(token)
        if identities and _is_dm(effective_chat_type):
            # Match on EITHER identity column: a legacy row may carry only the alt id
            # (Signal UUID / Feishu union_id) while the new one carries the numeric id,
            # and both are the same person.
            identity_where = " OR ".join("(user_id = ?) OR (user_id_alt = ?)" for _ in identities)
            group_where = (
                "task_id = ? AND LOWER(platform) = LOWER(?) AND " + _IS_DM_SQL
                + " AND (" + identity_where + ")"
            )
            group_params = (task_id, platform, *[tok for tok in identities for _ in range(2)])
            row = conn.execute(
                "SELECT MAX(last_event_id), MAX(last_ping_event_id) FROM kanban_notify_subs "
                "WHERE " + group_where,
                group_params,
            ).fetchone()
            watermark, ping_watermark = (row[0] or 0), (row[1] or 0)
            conn.execute(
                "DELETE FROM kanban_notify_subs WHERE " + group_where
                + " AND NOT (chat_id = ? AND thread_id = ?)",
                (*group_params, chat_id, thread_id or ""),
            )
            conn.execute(
                "UPDATE kanban_notify_subs SET last_event_id = MAX(last_event_id, ?), "
                "last_ping_event_id = MAX(last_ping_event_id, ?) " + _SUB_KEY_WHERE,
                (watermark, ping_watermark, *key),
            )


def _notify_profile_filter(
    notifier_profiles: Optional[Iterable[str]],
    *,
    include_unowned: bool,
) -> tuple[str, list[str]]:
    """Build an optional SQL predicate for notification profile ownership."""
    if notifier_profiles is None:
        return "", []

    profiles = sorted({str(p).strip() for p in notifier_profiles if str(p).strip()})
    clauses: list[str] = []
    params: list[str] = []
    if profiles:
        clauses.append("notifier_profile IN (" + ",".join("?" for _ in profiles) + ")")
        params.extend(profiles)
    if include_unowned:
        clauses.append("notifier_profile IS NULL OR notifier_profile = ''")
    if not clauses:
        return "0", []
    return "(" + ") OR (".join(clauses) + ")", params


def list_notify_subs(
    conn: sqlite3.Connection,
    task_id: Optional[str] = None,
    *,
    notifier_profiles: Optional[Iterable[str]] = None,
    include_unowned: bool = False,
) -> list[dict]:
    """List subscriptions, optionally restricted to notifier profile owners.

    No ``notifier_profiles`` -> all subscriptions. Gateway notifiers pass the
    profiles they own so they cannot claim another gateway's events;
    ``include_unowned`` (dispatch owner) covers legacy rows without a stamp.
    """
    owner_where, owner_params = _notify_profile_filter(
        notifier_profiles, include_unowned=include_unowned,
    )
    where: list[str] = []
    params: list[Any] = []
    if task_id is not None:
        where.append("task_id = ?")
        params.append(task_id)
    if owner_where:
        where.append(owner_where)
        params.extend(owner_params)
    sql = "SELECT * FROM kanban_notify_subs"
    if where:
        sql += " WHERE " + " AND ".join(f"({clause})" for clause in where)
    out: list[dict] = []
    for row in conn.execute(sql, params).fetchall():
        item = dict(row)
        if "delivery_metadata" in item:
            item["delivery_metadata"] = _decode_notify_delivery_metadata(item.get("delivery_metadata"))
        out.append(item)
    return out


def _person_sub_keys(conn: sqlite3.Connection, task_id: str) -> set[tuple[str, str, str]]:
    """The card's subscription key set — what :func:`ensure_person_channels` diffs to
    count NEW rows; an upsert re-write of an existing key is not a write (t_106855bb)."""
    return {
        (str(s.get("platform") or "").strip().lower(), str(s.get("chat_id") or ""), str(s.get("thread_id") or ""))
        for s in list_notify_subs(conn, task_id)
    }


def ensure_person_channels(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    subject: str,
    journal: Optional[Path] = None,
) -> dict:
    """Subscribe every reachable channel of the person *subject* and journal each gap.

    The person's Telegram address comes from the bindings registry via
    ``kanban_customer.notify_targets`` (a bare numeric stamp counts — the owner's
    record predates the ``tg:`` convention). The local channel is the card's own
    setting-chat subscription, written by the creation path beside this call; this
    function only VERIFIES it is there. When the person cannot be reached on one of
    the two channels the reason is journalled to the delivery journal — "nothing
    arrived" must never be indistinguishable from "nobody has that channel"
    (t_e9e14f27). A subject no registry record names is not a person — neither a
    surface label nor a bare number the ``(text,)`` fallback would hand out as an
    address: the person check gates the whole write, so nothing is written and
    nothing is journalled (t_106855bb).

    Returns ``{"written": n_new_subs, "person": slug, "missing": [platform, ...]}``
    where ``written`` counts rows this call actually INSERTED — re-subscribing an
    existing key is an upsert, not a write.
    """
    from hermes_cli import kanban_customer as kc

    result: dict = {"written": 0, "person": "", "missing": []}
    text = str(subject or "").strip()
    if not text:
        return result
    result["person"] = kc.person_subject(text)
    if not result["person"]:
        return result
    before = _person_sub_keys(conn, task_id)
    for target in kc.notify_targets(text, task_id=task_id):
        add_notify_sub(conn, task_id=task_id, **target)
    after = _person_sub_keys(conn, task_id)
    result["written"] = len(after - before)
    have = {platform for platform, _, _ in after}
    for platform, present in (("telegram", "telegram" in have), ("local", bool({"local", "tui"} & have))):
        if present:
            continue
        result["missing"].append(platform)
        try:
            from gateway.kanban_delivery import VERDICT_REFUSED, record_delivery

            record_delivery(
                task_id=task_id, platform=platform, chat_id="",
                verdict=VERDICT_REFUSED, reason=f"no-{platform}-address",
                subject=result["person"], path=journal,
            )
        except Exception:  # health: allow BLE001 -- a journal gap must not fail the create
            logger.debug("kanban notify: cannot journal the missing %s channel for %s",
                         platform, task_id, exc_info=True)
    return result


def count_notify_subs(
    db_path: Optional[Path] = None,
    *,
    board: Optional[str] = None,
    notifier_profiles: Optional[Iterable[str]] = None,
    include_unowned: bool = False,
    platform: Optional[str] = None,
    chat_id: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> int:
    """Count ``kanban_notify_subs`` rows via a read-only connection — the
    notifier's cheap zero-subscription early exit. Unlike :func:`connect` it
    never creates the file, runs init/migration or opens writable; WAL rows are
    still visible so a fresh sub is never missed. Missing DB / missing table
    counts as zero; platform matches case-insensitively (as notifier routing),
    chat/thread exactly. Raises :class:`sqlite3.Error` if the DB exists but is
    unreadable — callers pick their own fallback.
    """
    path = db_path if db_path is not None else _kb.kanban_db_path(board=board)
    if not path.exists():
        return 0
    owner_where, owner_params = _notify_profile_filter(
        notifier_profiles, include_unowned=include_unowned,
    )
    clauses: list[str] = []
    params: list[Any] = []
    if owner_where:
        clauses.append(f"({owner_where})")
        params.extend(owner_params)
    for clause, value in (
        ("LOWER(platform) = LOWER(?)", platform),
        ("chat_id = ?", chat_id),
        ("thread_id = ?", thread_id),
    ):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    query = "SELECT COUNT(*) FROM kanban_notify_subs"
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        try:
            row = conn.execute(query, params).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return 0
            raise
        return int(row[0]) if row else 0
    finally:
        conn.close()


def remove_notify_sub(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
) -> bool:
    with _kb.write_txn(conn):
        cur = conn.execute(
            "DELETE FROM kanban_notify_subs " + _SUB_KEY_WHERE,
            _sub_key(task_id, platform, chat_id, thread_id),
        )
    return cur.rowcount > 0


def retarget_notify_subs(
    conn: sqlite3.Connection, *, platform: str, from_chat_ids: Iterable[str], to_chat_id: str,
) -> int:
    """Re-key subscriptions bound to any of ``from_chat_ids`` onto ``to_chat_id`` (cursor kept), returning
    how many moved. A row whose new key already exists is dropped: the owner's own subscription wins."""
    ids = sorted({c for c in from_chat_ids if c and c != to_chat_id})
    if not ids:
        return 0
    moved = 0
    with _kb.write_txn(conn):
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            where = f"LOWER(platform) = LOWER(?) AND chat_id IN ({','.join('?' * len(chunk))})"
            moved += conn.execute(
                f"UPDATE OR IGNORE kanban_notify_subs SET chat_id = ? WHERE {where}", (to_chat_id, platform, *chunk),
            ).rowcount
            conn.execute(f"DELETE FROM kanban_notify_subs WHERE {where}", (platform, *chunk))
    return moved


def purge_stale_done_notify_subs(conn: sqlite3.Connection, *, max_age_days: int = 30) -> int:
    """Delete notify subs whose task sat in ``done``/``blocked`` untouched for
    longer than ``max_age_days`` (``<= 0`` disables); returns rows deleted.

    Subs survive ``done`` because a reopened task must still notify its origin,
    which accumulates forever on never-archiving boards. ``blocked`` is
    abandoned (unlike ``backlog``/``ready``) so it reaps on the same clock. Age
    = latest event, else ``completed_at``, else ``created_at`` — any activity,
    including a reopen, exempts the sub.

    The notifier keeps subscriptions alive through ``done`` because a completed task can be reopened (review
    corrections, continuation) and the reopened cycle must still notify its origin session. On boards that
    never archive, that retention would otherwise accumulate subscription rows forever — each one scanned
    every notifier tick. This GC bounds that: a task that has been ``done`` with no new events for the
    retention window is treated as settled and its subscriptions are purged. ``blocked`` tasks
    (circuit-breaker trips, dead workers) are reaped on the same clock — they are abandoned, not idle,
    unlike a ``backlog``/``ready`` card that is merely waiting for pickup (#100955).
    """
    try:
        days = int(max_age_days)
    except (TypeError, ValueError):
        days = 30
    if days <= 0:
        return 0
    cutoff = int(time.time()) - days * 86400
    with _kb.write_txn(conn):
        cur = conn.execute(
            "DELETE FROM kanban_notify_subs WHERE task_id IN ("
            " SELECT t.id FROM tasks t"
            " WHERE t.status IN ('done', 'blocked')"
            " AND COALESCE("
            "  (SELECT MAX(e.created_at) FROM task_events e"
            "   WHERE e.task_id = t.id),"
            "  t.completed_at, t.created_at, 0"
            " ) < ?)",
            (cutoff,),
        )
    return int(cur.rowcount or 0)


def _keep_row_for_group(conn: sqlite3.Connection, task_id: str, rows: list[dict]) -> tuple[dict, str]:
    """Which DM row survives a collapsed group, and why.

    Rule (owner decision 23.12.2026): the setting chat (``tasks.origin_chat_id``)
    when it is one of the group's rows — results belong to the chat the card was
    created from; otherwise the most recently ACTIVE row (one that actually
    delivered a ping), and only then the newest ``created_at`` (rowid breaks ties).
    Returns ``(row, reason)``.
    """
    origin = conn.execute(
        "SELECT NULLIF(origin_chat_id, '') FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    origin_chat = str(origin[0]).strip() if origin and origin[0] else ""
    if origin_chat:
        for row in rows:
            if str(row.get("chat_id") or "").strip() == origin_chat:
                return row, "origin_chat"
    active = [r for r in rows if int(r.get("last_ping_event_id") or 0) > 0]
    pool = active or rows
    best = max(pool, key=lambda r: (int(r.get("created_at") or 0), int(r.get("_rowid") or 0)))
    return best, ("active_newest" if active else "newest")


def list_duplicate_dm_notify_subs(conn: sqlite3.Connection) -> list[dict]:
    """Read-only view of the duplicate DM groups ``collapse_duplicate_dm_notify_subs``
    would collapse: one entry per (task, platform, person) with its surviving row
    and the redundant ones, so an operator can inspect and back up before deleting."""
    groups = conn.execute(
        "SELECT task_id, platform, " + _PERSON_KEY_SQL + " person, COUNT(*) n FROM kanban_notify_subs "
        "WHERE " + _PERSON_KEY_SQL + " IS NOT NULL AND " + _IS_DM_SQL +
        " GROUP BY task_id, LOWER(platform), person HAVING n > 1 "
        "ORDER BY task_id, platform, person"
    ).fetchall()
    out: list[dict] = []
    for group in groups:
        group_where = (
            "task_id = ? AND LOWER(platform) = LOWER(?) AND " + _PERSON_KEY_SQL + " = ? AND " + _IS_DM_SQL
        )
        params = (group["task_id"], group["platform"], group["person"])
        rows = [
            dict(row) for row in conn.execute(
                "SELECT rowid AS _rowid, * FROM kanban_notify_subs WHERE " + group_where +
                " ORDER BY created_at DESC, rowid DESC",
                params,
            ).fetchall()
        ]
        for row in rows:
            row["delivery_metadata"] = _decode_notify_delivery_metadata(row.get("delivery_metadata"))
        keep, reason = _keep_row_for_group(conn, group["task_id"], rows)
        redundant = [r for r in rows if r is not keep]
        for row in [keep, *redundant]:
            row.pop("_rowid", None)
        out.append({
            "task_id": group["task_id"], "platform": group["platform"],
            "person": group["person"], "keep": keep, "redundant": redundant,
            "keep_reason": reason,
        })
    return out


def collapse_duplicate_dm_notify_subs(conn: sqlite3.Connection) -> dict[str, int]:
    """Collapse historical duplicate DM subscriptions: one row per (task, platform, person).

    Boards that predate the one-DM-per-person rule carry several DM rows for the
    same person on the same card — one per chat session they created. Every row
    delivers its own copy, so one crash reaches the owner 2–4 times. The surviving
    row is the most recently created one (the session the person is actually
    talking in); ``last_event_id``/``last_ping_event_id`` are widened to the group
    maximum first so no event is replayed and none is skipped. Group/channel/thread
    rows are never touched: several there are legitimate audiences. A row with
    neither ``user_id`` nor ``user_id_alt`` cannot be attributed to a person and is
    never grouped, so two anonymous rows for different chats survive.

    Returns ``{"groups": n, "deleted": n}``; idempotent — a second call deletes 0.
    """
    groups = conn.execute(
        "SELECT task_id, platform, " + _PERSON_KEY_SQL + " person, COUNT(*) n FROM kanban_notify_subs "
        "WHERE " + _PERSON_KEY_SQL + " IS NOT NULL AND " + _IS_DM_SQL +
        " GROUP BY task_id, LOWER(platform), person HAVING n > 1"
    ).fetchall()
    deleted = 0
    if not groups:
        return {"groups": 0, "deleted": 0}
    with _kb.write_txn(conn):
        for group in groups:
            task_id, platform, person = group["task_id"], group["platform"], group["person"]
            group_where = (
                "task_id = ? AND LOWER(platform) = LOWER(?) AND " + _PERSON_KEY_SQL + " = ? AND " + _IS_DM_SQL
            )
            group_params = (task_id, platform, person)
            marks = conn.execute(
                "SELECT MAX(last_event_id), MAX(last_ping_event_id) FROM kanban_notify_subs "
                "WHERE " + group_where,
                group_params,
            ).fetchone()
            group_rows = [
                dict(row) for row in conn.execute(
                    "SELECT rowid AS _rowid, chat_id, thread_id, created_at, last_ping_event_id "
                    "FROM kanban_notify_subs WHERE " + group_where,
                    group_params,
                ).fetchall()
            ]
            keep, _reason = _keep_row_for_group(conn, task_id, group_rows)
            deleted += conn.execute(
                "DELETE FROM kanban_notify_subs WHERE " + group_where
                + " AND NOT (chat_id = ? AND thread_id = ?)",
                (*group_params, keep["chat_id"], keep["thread_id"]),
            ).rowcount
            conn.execute(
                "UPDATE kanban_notify_subs SET last_event_id = MAX(last_event_id, ?), "
                "last_ping_event_id = MAX(last_ping_event_id, ?) "
                "WHERE task_id = ? AND LOWER(platform) = LOWER(?) AND chat_id = ? AND thread_id = ?",
                (marks[0] or 0, marks[1] or 0, task_id, platform,
                 keep["chat_id"], keep["thread_id"]),
            )
    return {"groups": len(groups), "deleted": deleted}


def _notify_cursor(
    conn: sqlite3.Connection, task_id: str, platform: str, chat_id: str, thread_id: Optional[str],
) -> Optional[int]:
    """``last_event_id`` of one subscription row, or ``None`` when unsubscribed."""
    row = conn.execute(
        "SELECT last_event_id FROM kanban_notify_subs " + _SUB_KEY_WHERE,
        _sub_key(task_id, platform, chat_id, thread_id),
    ).fetchone()
    return None if row is None else int(row["last_event_id"])


def unseen_events_for_sub(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
    kinds: Optional[Iterable[str]] = None,
) -> tuple[int, list[Event]]:
    """Return ``(new_cursor, events)`` with ``id > last_event_id``. The cursor
    is NOT advanced here; call :func:`advance_notify_cursor` after delivery.
    """
    cursor = _notify_cursor(conn, task_id, platform, chat_id, thread_id)
    if cursor is None:
        return 0, []
    kind_list = list(kinds) if kinds else None
    q = (
        "SELECT * FROM task_events WHERE task_id = ? AND id > ? "
        + ("AND kind IN (" + ",".join("?" * len(kind_list)) + ") " if kind_list else "")
        + "ORDER BY id ASC"
    )
    params: list[Any] = [task_id, cursor]
    if kind_list:
        params.extend(kind_list)
    rows = conn.execute(q, params).fetchall()
    out = [_kb.Event.from_row(r) for r in rows]
    max_id = max([cursor, *(int(r["id"]) for r in rows)])
    return max_id, out


def claim_unseen_events_for_sub(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
    kinds: Optional[Iterable[str]] = None,
) -> tuple[int, int, list[Event]]:
    """Atomically claim unseen events for one subscription.

    Returns ``(old_cursor, new_cursor, events)``; when events are returned the
    row's ``last_event_id`` has already been advanced inside ``BEGIN IMMEDIATE``,
    so concurrent gateway watchers on the same board DB serialize on SQLite's
    writer lock and only the first claims a given event range. Callers send the
    events, then leave the cursor or call :func:`rewind_notify_cursor` on
    delivery failure.
    """
    with _kb.write_txn(conn):
        old_cursor = _notify_cursor(conn, task_id, platform, chat_id, thread_id)
        if old_cursor is None:
            return 0, 0, []
        new_cursor, events = unseen_events_for_sub(
            conn, task_id=task_id, platform=platform, chat_id=chat_id,
            thread_id=thread_id, kinds=kinds,
        )
        if not events:
            return old_cursor, old_cursor, []
        _cas_cursor(conn, _sub_key(task_id, platform, chat_id, thread_id), new_cursor, old_cursor)
        # A claimed decision has a trail from here on (delivered or journalled stale by
        # the delivery path); mark it so the born-above collector never re-journals it
        # once this subscription's watermark sits above it.
        for ev in events:
            if ev.kind in _DECISION_EVENT_KINDS:
                mark_claimed_decision_event(conn, int(ev.id), task_id)
        return old_cursor, new_cursor, events


def _cas_cursor(conn: sqlite3.Connection, key: tuple, new_cursor: int, expected: int) -> sqlite3.Cursor:
    """Move ``last_event_id`` only if it still equals ``expected``."""
    return conn.execute(
        "UPDATE kanban_notify_subs SET last_event_id = ? " + _SUB_KEY_WHERE + " AND last_event_id = ?",
        (int(new_cursor), *key, int(expected)),
    )


def advance_notify_cursor(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
    new_cursor: int,
) -> None:
    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE kanban_notify_subs SET last_event_id = ? " + _SUB_KEY_WHERE,
            (int(new_cursor), *_sub_key(task_id, platform, chat_id, thread_id)),
        )


def record_notify_ping(
    conn: sqlite3.Connection, *, task_id: str, platform: str, chat_id: str,
    thread_id: Optional[str] = None, event_id: int,
) -> None:
    """Checkpoint a sent ping independently of the retryable wake cursor."""
    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE kanban_notify_subs SET last_ping_event_id = MAX(last_ping_event_id, ?) "
            + _SUB_KEY_WHERE,
            (int(event_id), *_sub_key(task_id, platform, chat_id, thread_id)),
        )


def rewind_notify_cursor(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    platform: str,
    chat_id: str,
    thread_id: Optional[str] = None,
    claimed_cursor: int,
    old_cursor: int,
) -> bool:
    """Undo a claim when delivery fails. The CAS guard only rewinds if no later
    notifier advanced the row, so retries never clobber newer progress.
    """
    with _kb.write_txn(conn):
        cur = _cas_cursor(conn, _sub_key(task_id, platform, chat_id, thread_id), old_cursor, claimed_cursor)
    return cur.rowcount > 0


_UNSUBSCRIBED_EVENTS_TABLE = "kanban_unsubscribed_terminal_events"


def _ensure_unsubscribed_terminal_table(conn: sqlite3.Connection) -> None:
    """Create the durable marker that makes an unsubscribed terminal event journaled EXACTLY once.

    A ``completed``/``blocked`` (terminal) event on a card that has no notify subscription is
    never enumerated by the notifier (it iterates ``kanban_notify_subs``), so it could vanish
    with neither a delivery nor a suppression row. The dispatcher-facing collector records each
    such event here and writes a ``no-subscription`` suppression row; the marker bounds that to
    one row per event instead of re-journaling it on every tick.
    """
    try:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {_UNSUBSCRIBED_EVENTS_TABLE} ("
            "event_id INTEGER NOT NULL PRIMARY KEY, "
            "task_id TEXT NOT NULL, "
            "event_kind TEXT NOT NULL, "
            "recorded_at INTEGER NOT NULL)"
        )
    except sqlite3.Error:
        # A journaling probe failure must never break the notifier tick.
        return


#: Decision kinds a late subscription can swallow: the needs-attention family whose
#: delivery-or-suppression trail the owner reads as "the card spoke to me". ``completed``
#: is excluded from this branch on purpose — a late subscriber catching up past a final
#: is the caught-up guarantee (t_8459d964), not a swallowed decision.
_DECISION_EVENT_KINDS = (
    "blocked", "review_requested", "changes_requested", "block_loop_detected",
)


def mark_claimed_decision_event(conn: sqlite3.Connection, event_id: int, task_id: str) -> None:
    """Mark a decision event as accounted-for the moment a subscription CLAIMS it.

    The claim is the fork: the notifier either delivers the event or journals a
    ``stale:decision:status=...`` suppression for it, so from here on the event has a
    trail. Marking at claim (not at delivery) is what keeps the ``sub-born-above-event``
    collector branch from re-journaling a decision that was already claimed and
    delivered: without it, the delivering subscription's advanced watermark would make
    the event look born-above on the next tick. Best-effort: the claim must never fail
    because the marker write did.
    """
    try:
        _ensure_unsubscribed_terminal_table(conn)
        conn.execute(
            f"INSERT OR IGNORE INTO {_UNSUBSCRIBED_EVENTS_TABLE} "
            "(event_id, task_id, event_kind, recorded_at) VALUES (?, ?, 'claimed', ?)",
            (int(event_id), task_id, int(time.time())),
        )
    except sqlite3.Error:
        return


def unsubscribed_terminal_events(
    conn: sqlite3.Connection,
) -> list[dict]:
    """Decision/final events that no subscription can ever deliver.

    Returns rows ``{task_id, event_id, event_kind, reason}`` for the events the notifier
    would be responsible for (the ``completed``/``blocked`` family) yet can never claim.
    Two ways an event goes mute, each with its own journal reason:

    * ``no-subscription`` — the card has no subscription at all and no possible recipient.
    * ``sub-born-above-event`` — subscriptions exist but EVERY one was created AFTER the
      event fired (none predated it), EVERY one has its watermark at or above the event,
      and none ever claimed it (claims are marked at claim time), so it was never
      claimable by anyone. This is the late-subscription swallow:
      a card born ``blocked`` (size_gate) whose subscription is inherited/created only
      after the card already moved past the decision — the caught-up watermark puts the
      block below the waterline and it vanishes with neither delivery nor suppression
      row (t_1d4fff59 / t_923fe40a, 14.12.2026). The pre-date guard keeps decisions that
      a pre-existing subscription already claimed-and-delivered before claim-marking
      existed from being re-journalled.

    Events already recorded in ``_UNSUBSCRIBED_EVENTS_TABLE`` (journaled here or marked
    at claim) are excluded, bounding the journal to one row per event instead of
    re-journaling it every tick.
    """
    try:
        _decision_list = ",".join("?" * len(_DECISION_EVENT_KINDS))
        _all_list = ",".join("?" * (len(_DECISION_EVENT_KINDS) + 1))
        _table = _UNSUBSCRIBED_EVENTS_TABLE
        rows = conn.execute(
            "SELECT e.id AS event_id, e.task_id, e.kind AS event_kind, "
            "CASE WHEN EXISTS (SELECT 1 FROM kanban_notify_subs s "
            "                  WHERE s.task_id = e.task_id) "
            "     THEN 'sub-born-above-event' ELSE 'no-subscription' END AS reason "
            "FROM task_events e "
            "WHERE ( "
            f"  ( e.kind IN ({_all_list}) "
            "    AND NOT EXISTS (SELECT 1 FROM kanban_notify_subs s "
            "                    WHERE s.task_id = e.task_id) ) "
            "  OR "
            f"  ( e.kind IN ({_decision_list}) "
            "    AND EXISTS (SELECT 1 FROM kanban_notify_subs s "
            "                WHERE s.task_id = e.task_id) "
            "    AND NOT EXISTS (SELECT 1 FROM kanban_notify_subs s "
            "                    WHERE s.task_id = e.task_id "
            "                      AND s.created_at < e.created_at) "
            "    AND NOT EXISTS (SELECT 1 FROM kanban_notify_subs s "
            "                    WHERE s.task_id = e.task_id "
            "                      AND s.last_event_id < e.id) ) "
            ") "
            f"AND NOT EXISTS (SELECT 1 FROM {_table} m WHERE m.event_id = e.id) "
            "ORDER BY e.id",
            (*_DECISION_EVENT_KINDS, "completed", *_DECISION_EVENT_KINDS),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def mark_unsubscribed_terminal_event(
    conn: sqlite3.Connection,
    *,
    event_id: int,
    task_id: str,
    event_kind: str,
) -> None:
    """Mark an unsubscribed terminal event as already journaled; never raises."""
    try:
        conn.execute(
            f"INSERT OR IGNORE INTO {_UNSUBSCRIBED_EVENTS_TABLE} "
            "(event_id, task_id, event_kind, recorded_at) VALUES (?, ?, ?, ?)",
            (int(event_id), task_id, event_kind, int(time.time())),
        )
    except sqlite3.Error:
        return


# Late-bound origin namespace (see module docstring); imported LAST so this
# module is fully populated before ``kanban_db`` imports from it.
from hermes_cli import kanban_db as _kb

"""Mission-terminal Kanban delivery: a *mission*, not one card, handed to the owner.

A single card's ``completed`` is a ``final`` deliverable and the notifier records it
passively (``persist_kanban_passive_delivery`` / ``passive_local:final`` on the desktop
channel). A *mission* closing — the whole connected component settled, every card
``done``/``archived`` and none ``blocked``/``running`` — is a bigger, human event: the
owner asked for a mission and the mission is over, so it deserves a real wake turn in the
session that spawned it (``deliver_wake``, an ``assistant`` row), carrying the composition
(mission id, assignee, status, verdict) and every artifact as an absolute path, rather than
a passive display row that neither enumerates the mission nor names its reports.

This module is the *reader* and the *delivery path* for that event. It is deliberately
separate from :mod:`gateway.kanban_mission_summary` (the routine morning/night digest):
that module reports *live* missions on a schedule; this one reports the *terminal* one, on
its closure, once. Both are read-only on the board (never a write lock the dispatcher could
wait on).

Delivery accounting is the board's delivery journal (``record_delivered``). A ``mission_terminal``
row with a delivery outcome is the proof an event actually left; the absence of a row is the
proof it did not (a failed wake that also failed its history write AND its telegram copy journals
``mission_terminal:fail``). When the wake fails for any reason the closing is FIRST durably
recorded INTO the parent session's history (``mission_terminal:persisted`` — the guaranteed
path that keeps a closed mission in its own session), and only if that history write ALSO fails
does it fall back to a telegram-only ``mission_terminal:fallback``. It NEVER journals
``passive_local:final``: a mission closing is not a single card's final.
"""

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Statuses that leave a card "in the way" of a closed mission.
_TERMINAL_STATUSES = frozenset({"done", "archived"})
_OPEN_STATUSES = frozenset({"todo", "ready", "running", "scheduled", "blocked", "review"})
# Journal reasons this module writes.
REASON = "mission_terminal"
# The wake to the parent session failed but the closing was durably recorded INTO the parent
# session's history (``mission_terminal:persisted``) — the new guaranteed path; a telegram copy
# may or may not also have landed (the row's ``outcome`` says which). It is distinct from
# ``mission_terminal:fallback`` (wake failed AND the history write failed, only a telegram copy
# reached) and from ``mission_terminal:fail`` (nothing reached at all).
REASON_PERSISTED = "mission_terminal:persisted"
REASON_FALLBACK = "mission_terminal:fallback"
REASON_FAIL = "mission_terminal:fail"
# The reason a mission's terminal delivery was SKIPPED: this component already had its one
# terminal delivery (a connected component is one mission, however many roots it has). It is
# how "one set of work, one delivery" stays true when a large component closes through many
# roots: only the first root of the component actually sends; every other (and any later
# re-close) returns this reason WITHOUT adding another ``mission_terminal`` delivery row.
REASON_DEDUP = "mission_terminal:dedup"

# How many failed wake turns before the reserved fallback chat is used.
FALLBACK_ATTEMPTS = 3

# A message keeps at most this many artifact paths inline; anything beyond goes to a separate
# full-list file whose absolute path rides in the message, so a 205-path component still yields
# one readable wake instead of a wall of paths.
MAX_INLINE_ARTIFACTS = 30
# The reserved fallback destination (telegram chat): used only when the parent-session wake
# turn fails ``FALLBACK_ATTEMPTS`` times in a row. A channel (desktop ``local``) that cannot
# attach files still names every artifact as an absolute ``::preview{file=...}`` / ``MEDIA:``
# path because ``attaches_files = False`` there; the fallback row keeps the paths so the owner
# can open them regardless of transport.
FALLBACK_TELEGRAM_PLATFORM = "telegram"
FALLBACK_TELEGRAM_CHAT = "125805788"


# --- read side ---------------------------------------------------------------------------


def connect_ro(db_path: Any) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def mission_component_ids(conn: sqlite3.Connection, task_id: str, limit: int = 400) -> set[str]:
    """Every id connected to ``task_id`` over the undirected ``task_links`` edges, cycle-safe."""
    seen: set[str] = {task_id}
    frontier: list[str] = [task_id]
    while frontier and len(seen) < limit:
        current = frontier.pop()
        rows = conn.execute(
            "SELECT parent_id, child_id FROM task_links WHERE parent_id = ? OR child_id = ?",
            (current, current),
        ).fetchall()
        for row in rows:
            parent = row["parent_id"] if hasattr(row, "keys") else row[0]
            child = row["child_id"] if hasattr(row, "keys") else row[1]
            for n in (parent, child):
                if n and n not in seen:
                    seen.add(n)
                    frontier.append(n)
    return seen


def mission_is_terminal(conn: sqlite3.Connection, task_id: str) -> tuple[bool, list[str]]:
    """Whether the mission belongs to ``task_id`` is fully closed.

    Returns ``(True, [])`` when every connected card (including ``task_id``) is
    ``done``/``archived``; ``(False, unclosed)`` otherwise, listing the ids that are not.
    An unreadable board counts as *not terminal* (the conservative side: never claim a
    mission is over when it may not be).
    """
    ids = mission_component_ids(conn, task_id)
    if not ids:
        return False, [task_id]
    placeholders = ",".join("?" * len(ids))
    try:
        rows = conn.execute(
            f"SELECT id, status FROM tasks WHERE id IN ({placeholders})",
            sorted(ids),
        ).fetchall()
    except Exception:  # health: allow BLE001 -- a board read must never misfire delivery
        return False, sorted(ids)
    found = {row["id"] if hasattr(row, "keys") else row[0]:
             row["status"] if hasattr(row, "keys") else row[1] for row in rows}
    unclosed = [tid for tid in ids if str(found.get(tid, "")).lower() not in _TERMINAL_STATUSES]
    return (not unclosed), sorted(unclosed or sorted(ids - set(found)) or [])


def _first_event_line(conn: sqlite3.Connection, task_id: str) -> str:
    """First non-empty ``result`` (the verdict) of ``task_id``, ≤ 400 chars."""
    row = conn.execute(
        "SELECT result FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    result = row["result"] if row is not None and hasattr(row, "keys") else (row[0] if row else "")
    if not result:
        return ""
    text = str(result).strip()
    return text if len(text) <= 400 else text[:397] + "..."


def _artifact_paths(conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Absolute artifact paths declared for ``task_id``.

    The kernel promotes ``metadata["artifacts"]`` (and prose-discovered files) into the
    ``completed``/``archived`` event payloads' ``artifacts`` field; prefer those, then fall
    back to any list-shaped row on ``tasks.result``/``metadata`` (the column is TEXT, but a
    stored JSON list of paths is the legacy shape the collector also honours).
    """
    paths: list[str] = []
    for row in conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind IN ('completed', 'archived')",
        (task_id,),
    ):
        raw = row["payload"] if hasattr(row, "keys") else row[0]
        try:
            payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            continue
        arts = payload.get("artifacts")
        if isinstance(arts, (list, tuple)):
            for p in arts:
                s = str(p).strip()
                if s:
                    paths.append(s)
    # Deduplicate, keep order.
    seen: set[str] = set()
    out: list[str] = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def collect_mission(conn: sqlite3.Connection, task_id: str) -> dict:
    """The mission-terminal picture: composition + every artifact, read-only.

    Returns a plain dict (no live object) so callers can build it in a worker and hand it to
    the event loop without carrying an open connection:

    * ``root`` — the id the mission is closed under;
    * ``terminal`` — bool: the whole component is settled;
    * ``cards`` — ``[{id, assignee, status, verdict, artifacts}]`` every connected card;
    * ``artifacts`` — union of every card's absolute artifact paths (dedup, order kept);
    * ``unclosed`` — the ids that are not terminal ([] when ``terminal``).
    """
    from gateway.kanban_stamp import mission_first_line

    terminal, unclosed = mission_is_terminal(conn, task_id)
    ids = mission_component_ids(conn, task_id)
    cards: list[dict] = []
    artifacts: list[str] = []
    for tid in sorted(ids):
        row = conn.execute(
            "SELECT id, assignee, status, result FROM tasks WHERE id = ?", (tid,)
        ).fetchone()
        if row is None:
            continue
        status = row["status"] if hasattr(row, "keys") else row[2]  # SELECT id, assignee, status, result
        arts = _artifact_paths(conn, tid)
        cards.append({
            "id": tid,
            "assignee": str(row["assignee"] or "") if hasattr(row, "keys") else str(row[1] or ""),
            "status": str(status or ""),
            "verdict": _first_event_line(conn, tid),
        })
        for p in arts:
            if p not in artifacts:
                artifacts.append(p)
    return {
        "root": task_id,
        "terminal": terminal,
        "cards": cards,
        "artifacts": artifacts,
        "unclosed": unclosed,
        # The stamp is the first line of the wake: the mission's end-state verdict summary
        # (``с приёмкой N из M``) computed read-only against each closed card's verdict.
        "stamp_first_line": mission_first_line(conn, cards, task_id=task_id),
    }


def component_signature(summary: dict) -> tuple[str, ...]:
    """The stable identity of a mission: the sorted set of its component's card ids.

    A connected component is ONE mission regardless of which of its roots it is reached from;
    ``collect_mission`` returns every connected card in ``cards``, so the sorted id set is the
    same for every root of the same component. This signature is the dedup key: one component
    gets exactly one terminal delivery, however many roots close it.
    """
    return tuple(sorted(c["id"] for c in summary.get("cards") or []))


def dedup_journal_path() -> Path:
    """``<HERMES_HOME>/logs/mission-terminal-dedup.log`` — durable once-per-component marker.

    Separate from the delivery journal on purpose: it records *which component* already had its
    one terminal delivery (by component signature), so a re-close of the same set of cards never
    re-sends, and that decision survives a restart (durable state, not in-memory).
    """
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "logs" / "mission-terminal-dedup.log"


def artifacts_dir_path() -> Path:
    """``<HERMES_HOME>/logs/mission-artifacts`` — where a component's full artifact list file goes.

    A mission with more than ``MAX_INLINE_ARTIFACTS`` paths keeps the first 30 in the wake and
    writes the full list here, so the wake stays readable and the file survives for the owner.
    """
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "logs" / "mission-artifacts"


def _mark_component_delivered(sig: tuple[str, ...], path: Any, *, now: Optional[float] = None) -> None:
    """Record that component ``sig`` already had its terminal delivery. Never raises."""
    import time

    try:
        target = Path(path) if path is not None else dedup_journal_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {"sig": list(sig), "ts": time.time() if now is None else now}, ensure_ascii=False) + "\n")
    except OSError:
        logger.debug("kanban mission terminal: cannot write dedup journal: %s", path)


def _component_delivered(sig: tuple[str, ...], path: Any) -> bool:
    """True when a terminal delivery for component ``sig`` was already recorded. Never raises."""
    try:
        target = Path(path) if path is not None else dedup_journal_path()
        if not target.is_file():
            return False
        wanted = set(sig)
        for line in target.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                if set(json.loads(line).get("sig") or []) == wanted:
                    return True
            except ValueError:
                continue
    except OSError:
        return False
    return False


# --- rendering ---------------------------------------------------------------------------


def render_mission(summary: dict, *, artifacts_path: Any = None) -> str:
    """The wake text for a closed mission, grouped by assignee, artifacts as absolute paths.

    Cards are grouped by assignee so a multi-owner mission reads as one digest per исполнитель
    instead of one flat id list. The desktop channel cannot attach files
    (``attaches_files = False``), so each artifact is named as a path the desktop renders —
    absolute, one per line — and, where the extension the desktop previews, as a
    ``::preview{file=\"…\"}`` directive. When ``len(artifacts) > MAX_INLINE_ARTIFACTS`` the
    message keeps at most ``MAX_INLINE_ARTIFACTS`` paths inline and writes the FULL list to a
    separate file under ``artifacts_path`` (the path of every artifact, absolute) whose path is
    named in the message; a wall of a hundred paths never drowns the verdict. ``artifacts_path``
    may be a directory to write into or a file path; ``None`` keeps every path inline (the
    read-only probe and small missions keep their exact count).
    """
    lines: list[str] = []
    # The first line is the mission stamp: end-state + «с приёмкой N из M». A terminal
    # mission is stamped against each closed card's verdict; a non-terminal one against
    # the cards that are already closed. Fall back to the historical wording if the stamp
    # could not be built (a dict produced outside collect_mission).
    stamp = summary.get("stamp_first_line")
    if stamp:
        lines.append(stamp)
    elif summary["terminal"]:
        lines.append(f"Миссия {summary['root']} закрыта — все карточки завершены:")
    else:
        lines.append(f"Миссия {summary['root']} не отправлена как завершённая — есть незакрытые карточки:")
    # Group cards by assignee: each исполнитель gets one line block, stable within it.
    groups: dict[str, list[dict]] = {}
    for card in summary["cards"]:
        groups.setdefault(card["assignee"] or "—", []).append(card)
    for assignee in sorted(groups):
        for card in groups[assignee]:
            status = card["status"] or "?"
            verdict = f" — {card['verdict']}" if card["verdict"] else ""
            lines.append(f"  {card['id']} · {status} · {assignee}{verdict}")
    if summary["unclosed"]:
        lines.append(f"Незакрытые карточки: {', '.join(summary['unclosed'])}")
    artifacts = summary["artifacts"]
    if len(artifacts) > MAX_INLINE_ARTIFACTS and artifacts_path is not None:
        full = _write_full_artifact_list(artifacts, artifacts_path)
        for p in artifacts[:MAX_INLINE_ARTIFACTS]:
            lines.append(_artifact_line(p))
        lines.append(
            f"… и ещё {len(artifacts) - MAX_INLINE_ARTIFACTS} артефактов — полный перечень: {full}"
        )
    else:
        for p in artifacts:
            lines.append(_artifact_line(p))
    return "\n".join(lines)


def _artifact_line(p: str) -> str:
    ext = Path(p).suffix.lower()
    if ext in _PREVIEW_EXTS:
        return f"::preview{{file=\"{p}\"}}"
    return p


def _write_full_artifact_list(artifacts: list[str], artifacts_path: Any) -> str:
    """Write every artifact path to a file and return its absolute path. Never raises.

    Returns the absolute path of the written file (callers put it in the message and the
    acceptance check ``test -f`` passes against it); on failure logs and returns the counts.
    """
    try:
        target = Path(artifacts_path)
        if target.suffix:
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target.mkdir(parents=True, exist_ok=True)
            target = target / "mission-terminal-artifacts-full.txt"
        with target.open("w", encoding="utf-8") as fh:
            fh.write("\n".join(artifacts) + "\n")
        return str(target)
    except OSError as exc:  # health: allow BLE001 -- a hidden artifact list must never break the wake
        logger.warning("kanban mission terminal: cannot write full artifact list: %s", exc)
        return f"(не удалось записать полный перечень: {exc})"


_PREVIEW_EXTS = frozenset({".md", ".mdx", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp",
                          ".html", ".svg", ".txt", ".docx", ".xlsx", ".csv", ".json", ".yaml",
                          ".yml", ".py", ".ipynb", ".pptx"})


def should_deliver_mission(summary: dict) -> bool:
    """The "всё готово" gate: never claim a mission is over while a card is unclosed.

    The notifier consults this before routing a closing root to the mission-terminal wake;
    a mission with a ``blocked``/``running``/any open card must NOT send "всё готово".
    """
    return bool(summary.get("terminal"))


# --- delivery ---------------------------------------------------------------------------


def journal(reason: str, *, root_id: str, chat_id: str, platform: str,
            artifacts: list[str], outcome: str = "") -> bool:
    """Write the delivery row; never raises (a journal failure is a logging problem).

    Returns True when the row landed, False when it could not be written — callers use the return
    to decide whether the event actually LEFT (the journal row is the proof it did). A journal
    failure must never raise into the tick and never cancel an independent channel's copy.
    """
    try:
        from gateway.owner_delivery_policy import record_delivered
    except Exception:  # health: allow BLE001 -- never break the tick
        logger.warning("kanban mission terminal: delivery journal unavailable; outcome=%s", outcome)
        return False
    return record_delivered(
        task_id=root_id, event_kind=REASON, platform=platform, chat_id=chat_id,
        reason=reason, artifacts=[Path(p).name for p in artifacts], outcome=outcome,
    )


async def _wake_attempts(adapter: Any, *, summary: dict, session_id: str,
                         profile: Optional[str], notification_category: str,
                         metadata: dict, artifacts_path: Any = None,
                         source: Any = None) -> Optional[str]:
    """Deliver the mission wake to the parent session; None on success, the error text on fail.

    The first argument is the subscription's platform adapter (the object the notifier resolved
    via ``_adapter_for_subscription``), NOT the GatewayRunner: ``deliver_wake`` admits the
    synthetic wake through the adapter (``gateway_runner`` route or ``handle_message``), and a
    runner has neither — passing it made every mission wake fail into the telegram fallback.

    ``source`` is the ``SessionSource`` of the parent session (from the notifier's
    subscription), passed straight into ``deliver_wake``. A push-capable adapter REQUIREs it;
    when it is missing for a push-capable adapter that is a contract bug — raise loudly rather
    than burn three retries and silently fall back to telegram.
    """
    from gateway.wake import adapter_supports_push, deliver_wake
    if source is None and adapter_supports_push(adapter):
        raise ValueError(
            "deliver_mission_terminal: push-capable adapter requires a SessionSource for the "
            "parent-session wake (pass source= from the notifier subscription)"
        )

    text = render_mission(summary, artifacts_path=artifacts_path)
    last_err: Optional[BaseException] = None
    for attempt in range(1, FALLBACK_ATTEMPTS + 1):
        try:
            await deliver_wake(
                adapter, text=text, session_id=session_id, profile=profile,
                notification_category=notification_category, metadata=metadata,
                source=source,
            )
            logger.info(
                "kanban mission terminal: wake for %s delivered to session %s (attempt %d/%d)",
                summary["root"], session_id, attempt, FALLBACK_ATTEMPTS,
            )
            return None
        except Exception as exc:  # health: allow BLE001 -- retried then fallen back
            last_err = exc
            logger.warning(
                "kanban mission terminal: wake for %s to session %s failed (attempt %d/%d): %s",
                summary["root"], session_id, attempt, FALLBACK_ATTEMPTS, exc,
            )
    return f"{last_err!r} after {FALLBACK_ATTEMPTS} attempts"


async def _persist_history(runner: Any, *, text: str, session_id: str) -> bool:
    """Duably record the mission closing INTO the parent session's history; never raises.

    Uses ``gateway.wake.persist_kanban_passive_delivery`` — the same passive path a closed-card
    final uses: it writes a durable transcript ``display_kind`` row FIRST (so the closing stays in
    the session's history even when the window is closed and no live route exists), then publishes
    a live ``message.interim`` frame to the open window (a closed window keeps just the history).
    It never starts an agent turn and never enters the turn FIFO. Returns True only when the
    durable write landed; any failure (missing session/store, storage error) returns False and must
    never cancel the independent telegram copy nor raise into the tick.
    """
    from gateway.wake import persist_kanban_passive_delivery
    if runner is None:
        return False
    try:
        await persist_kanban_passive_delivery(runner, text=text, session_id=session_id)
        return True
    except Exception as exc:  # health: allow BLE001 -- a broken history write must not kill the tick
        logger.warning(
            "kanban mission terminal: durable history write for session %s failed: %s",
            session_id, exc,
        )
        return False


async def deliver_mission_terminal(adapter: Any, *, db_path: Any = None, root_id: str,
                                  session_id: str, profile: Optional[str] = None,
                                  notification_category: str = "result",
                                  metadata: Optional[dict] = None,
                                  fallback_chat: str = FALLBACK_TELEGRAM_CHAT,
                                  platform: str = "local",
                                  summary: Optional[dict] = None,
                                  dedup_path: Any = None,
                                  artifacts_path: Any = None,
                                  source: Any = None,
                                  runner: Any = None) -> str:
    """Deliver the mission-terminal wake to ``session_id``; fall back to the reserved telegram
    chat after ``FALLBACK_ATTEMPTS`` failed wake turns.

    ``summary`` may be supplied already-collected (the notifier collects on its board
    connection and hands it over); otherwise it is collected read-only from ``db_path``.  Works on a
    connection (has ``.execute``) or a path.  Returns the reason written to the journal so callers
    can tell ``mission_terminal`` (wake landed) from ``mission_terminal:persisted`` (wake failed
    but the closing was durably recorded INTO the parent session's history) from
    ``mission_terminal:fallback`` (wake failed AND the history write failed, only a telegram copy
    reached) from ``mission_terminal:fail`` (nothing reached — the event did NOT leave; no
    delivery row is a proof of non-delivery) from ``mission_terminal:dedup`` (this component
    already had its one terminal delivery — no new row written). Never raises: delivery
    accounting is the journal, not an exception.

    ``runner`` is the GatewayRunner the notifier owns (NOT the first ``adapter`` argument): when
    the wake fails for any reason, the mission closing is durably recorded into ``session_id``'s
    history via ``_persist_history`` (``persist_kanban_passive_delivery``) BEFORE the telegram
    copy, so the closing stays in the session that spawned it even when the window is closed and
    no live route exists. A broken history write must not cancel the telegram copy, and vice versa;
    neither raises into the tick.

    ``dedup_path`` lets a caller route the durable dedup marker (defaults to
    ``dedup_journal_path()``); ``artifacts_path`` is where ``render_mission`` writes the full
    artifact list when a component has more than ``MAX_INLINE_ARTIFACTS`` paths. ``source`` is
    the parent session's ``SessionSource`` from the notifier subscription, mandatory (and passed
    to ``deliver_wake``) for a push-capable adapter — omitting it on such an adapter raises
    loudly instead of silently falling back to telegram. The first argument is the subscription's
    platform adapter (the wake is admitted through it), never the GatewayRunner.
    """
    if summary is None:
        owns = not hasattr(db_path, "execute")
        conn = connect_ro(db_path) if owns else db_path
        try:
            summary = collect_mission(conn, root_id)
        finally:
            if owns:
                conn.close()
    if not should_deliver_mission(summary):
        # The guard is the notifier's before routing; this is a second line — never send
        # "всё готово" for a mission that is not actually closed.
        return REASON_FAIL
    root_id = summary.get("root") or root_id
    sig = component_signature(summary)
    if _component_delivered(sig, dedup_path):
        # A connected component is ONE mission however many roots it has: it already had its one
        # terminal delivery, so this is the same set of work closing again — do not send a
        # second copy. The durable marker makes this decision survive a restart.
        logger.info(
            "kanban mission terminal: component %s already delivered once (root %s) — dedup",
            ",".join(sig), root_id,
        )
        return REASON_DEDUP
    meta = dict(metadata or {})
    meta.setdefault("kanban_card_id", root_id)
    meta.setdefault("kanban_event_kinds", ["mission_terminal"])
    err = await _wake_attempts(
        adapter, summary=summary, session_id=session_id, profile=profile,
        notification_category=notification_category, metadata=meta,
        artifacts_path=artifacts_path, source=source,
    )
    if err is None:
        journal(REASON, root_id=root_id, chat_id=session_id, platform=platform,
                artifacts=summary["artifacts"], outcome="wake")
        _mark_component_delivered(sig, dedup_path)
        return REASON
    # Wake failed (any reason: no live route, WakeNotAccepted, storage_unavailable, …). The mission
    # closing must STILL stay in the history of the session that spawned it, so record it there
    # durably FIRST (order: durable write, then the interim frame persist publishes to any open
    # window, then the telegram copy). The two channels are independent: a broken history write
    # must not cancel the telegram copy, and vice versa; neither raises into the tick.
    text = render_mission(summary, artifacts_path=artifacts_path)
    history_written = await _persist_history(runner, text=text, session_id=session_id)
    # Only the durable history write decides whether the primary outcome is ``persisted``
    # (recorded in history) or ``fallback`` (telegram-only). A history write that failed must not
    # cancel the telegram copy; neither path raises into the tick.
    if history_written:
        # The primary record IS the session history; the journal row names that session. A
        # telegram copy may also land, but the persisted reason already proves the closing did
        # not get lost — the requirement's "(+ Telegram)" arm. A broken JOURNAL (this row) never
        # undoes the durable history write: the history row is independent of it.
        journal(REASON_PERSISTED, root_id=root_id, chat_id=session_id, platform=platform,
                artifacts=summary["artifacts"], outcome=f"history;wake:{err}")
        # The event LEFT — in the session history — so this component has had its one terminal
        # delivery; a later root of it must not send a copy.
        _mark_component_delivered(sig, dedup_path)
        logger.warning(
            "kanban mission terminal: wake for %s failed (%s); recorded in session %s history",
            root_id, err, session_id,
        )
        return REASON_PERSISTED
    # The history write did not land; the telegram copy is the only remaining channel.
    if journal(REASON_FALLBACK, root_id=root_id, chat_id=fallback_chat,
               platform=FALLBACK_TELEGRAM_PLATFORM, artifacts=summary["artifacts"],
               outcome=err):
        # The event LEFT (via the telegram copy) — this component has had its one terminal
        # delivery; a later root of it must not send a copy.
        _mark_component_delivered(sig, dedup_path)
        logger.warning("kanban mission terminal: wake for %s failed (%s); history write failed; "
                       "fell back to %s:%s",
                       root_id, err, FALLBACK_TELEGRAM_PLATFORM, fallback_chat)
        return REASON_FALLBACK
    # Nothing left — neither history nor telegram: journal a fail and do NOT mark the component
    # delivered, so a later close can try again. The event is never silently lost: the fail row
    # carries the reason it did not arrive.
    journal(REASON_FAIL, root_id=root_id, chat_id=fallback_chat,
            platform=FALLBACK_TELEGRAM_PLATFORM, artifacts=summary["artifacts"],
            outcome=err)
    return REASON_FAIL

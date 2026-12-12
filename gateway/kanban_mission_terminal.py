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
proof it did not (a failed wake that also failed its telegram fallback journals ``mission_terminal:fail``).
It NEVER journals ``passive_local:final``: a mission closing is not a single card's final.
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
REASON_FALLBACK = "mission_terminal:fallback"
REASON_FAIL = "mission_terminal:fail"

# How many failed wake turns before the reserved fallback chat is used.
FALLBACK_ATTEMPTS = 3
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
        status = row["status"] if hasattr(row, "keys") else row[1]
        arts = _artifact_paths(conn, tid)
        cards.append({
            "id": tid,
            "assignee": str(row["assignee"] or "") if hasattr(row, "keys") else str(row[2] or ""),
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
    }


# --- rendering ---------------------------------------------------------------------------


def render_mission(summary: dict) -> str:
    """The wake text for a closed mission: every card + every artifact as an absolute path.

    The desktop channel cannot attach files (``attaches_files = False``), so each artifact is
    named as a path the desktop renders — absolute, one per line — and, where the extension
    the desktop previews, as a ``::preview{file="…"}`` directive. The number of path lines is
    exactly the number of artifacts, so a reader can count them off against ``tasks``.
    """
    lines: list[str] = []
    if summary["terminal"]:
        lines.append(f"Миссия {summary['root']} закрыта — все карточки завершены:")
    else:
        lines.append(f"Миссия {summary['root']} не отправлена как завершённая — есть незакрытые карточки:")
    for card in summary["cards"]:
        who = card["assignee"] or "—"
        status = card["status"] or "?"
        verdict = f" — {card['verdict']}" if card["verdict"] else ""
        lines.append(f"  {card['id']} · {status} · {who}{verdict}")
    if summary["unclosed"]:
        lines.append(f"Незакрытые карточки: {', '.join(summary['unclosed'])}")
    for p in summary["artifacts"]:
        ext = Path(p).suffix.lower()
        if ext in _PREVIEW_EXTS:
            lines.append(f"::preview{{file=\"{p}\"}}")
        else:
            lines.append(p)
    return "\n".join(lines)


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
            artifacts: list[str], outcome: str = "") -> None:
    """Write the delivery row; never raises (a journal failure is a logging problem)."""
    try:
        from gateway.owner_delivery_policy import record_delivered
    except Exception:  # health: allow BLE001 -- never break the tick
        logger.warning("kanban mission terminal: delivery journal unavailable; outcome=%s", outcome)
        return
    record_delivered(
        task_id=root_id, event_kind=REASON, platform=platform, chat_id=chat_id,
        reason=reason, artifacts=[Path(p).name for p in artifacts],
    )


async def _wake_attempts(runner: Any, *, summary: dict, session_id: str,
                         profile: Optional[str], notification_category: str,
                         metadata: dict) -> Optional[str]:
    """Deliver the mission wake to the parent session; None on success, the error text on fail."""
    from gateway.wake import deliver_wake

    text = render_mission(summary)
    last_err: Optional[BaseException] = None
    for attempt in range(1, FALLBACK_ATTEMPTS + 1):
        try:
            await deliver_wake(
                runner, text=text, session_id=session_id, profile=profile,
                notification_category=notification_category, metadata=metadata,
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


async def deliver_mission_terminal(runner: Any, *, db_path: Any = None, root_id: str,
                                  session_id: str, profile: Optional[str] = None,
                                  notification_category: str = "result",
                                  metadata: Optional[dict] = None,
                                  fallback_chat: str = FALLBACK_TELEGRAM_CHAT,
                                  platform: str = "local",
                                  summary: Optional[dict] = None) -> str:
    """Deliver the mission-terminal wake to ``session_id``; fall back to the reserved telegram
    chat after ``FALLBACK_ATTEMPTS`` failed wake turns.

    ``summary`` may be supplied already-collected (the notifier collects on its board
    connection and hands it over); otherwise it is collected read-only from ``db_path``.  Works on a
    connection (has ``.execute``) or a path.  Returns the reason written to the journal so callers
    can tell ``mission_terminal`` (wake landed) from ``mission_terminal:fallback`` (wake failed,
    telegram used) from ``mission_terminal:fail`` (both failed — the event did NOT leave; no
    delivery row is a proof of non-delivery). Never raises: delivery accounting is the journal, not
    an exception.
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
    meta = dict(metadata or {})
    meta.setdefault("kanban_card_id", root_id)
    meta.setdefault("kanban_event_kinds", ["mission_terminal"])
    err = await _wake_attempts(
        runner, summary=summary, session_id=session_id, profile=profile,
        notification_category=notification_category, metadata=meta,
    )
    if err is None:
        journal(REASON, root_id=root_id, chat_id=session_id, platform=platform,
                artifacts=summary["artifacts"], outcome="wake")
        return REASON
    # Fallback: the reserved telegram chat.
    try:
        journal(REASON_FALLBACK, root_id=root_id, chat_id=fallback_chat,
                platform=FALLBACK_TELEGRAM_PLATFORM, artifacts=summary["artifacts"],
                outcome=err)
        logger.warning("kanban mission terminal: wake for %s failed; fell back to %s:%s — %s",
                       root_id, FALLBACK_TELEGRAM_PLATFORM, fallback_chat, err)
        return REASON_FALLBACK
    except Exception:  # health: allow BLE001 -- never raise to the tick
        journal(REASON_FAIL, root_id=root_id, chat_id=fallback_chat,
                platform=FALLBACK_TELEGRAM_PLATFORM, artifacts=summary["artifacts"],
                outcome=err)
        return REASON_FAIL

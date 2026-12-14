"""One unified summary of the active kanban missions, posted to the owner's home channels.

Why (t_79f5dc98): a card's notifications reach the chat that spawned the card. That is right
for detail and useless for the whole picture — overnight 2026-12-11 the owner received 48
card messages spread over 7 chats, and the chat they actually work in received none. This
module builds ONE summary straight from the board (``tasks`` + ``task_events`` — no LLM, no
inference beyond what the tables say) and posts it to the owner's home Telegram channel and
the owner's desktop chat: on a night cadence, plus one morning issue.

Every number here is a fact of the schema and every one is reproducible by
:data:`VERIFICATION_SQL`, because a summary nobody can re-check is a rumour with a timestamp.

Definitions
-----------
**mission**
    A connected component of ``task_links`` (parent↔child, undirected) taken over
    non-archived cards. Diamonds are the norm on this board — one QA card hangs under
    fifteen parents — so a component, not a root's subtree, is the only grouping that puts
    every card in exactly one mission and never counts a card twice.
**mission title**
    The title of the component's earliest-created card (deterministic tie-break on id).
**active mission**
    Holds at least one card in :data:`ACTIVE_STATUSES`, or moved during the window.
**in work**
    ``running`` + ``review``. **queued**: ``todo`` / ``ready`` / ``scheduled``.
**awaits the owner**
    ``blocked`` whose ``block_kind`` is a decision kind — the same
    ``owner_delivery_policy._DECISION_BLOCK_KINDS`` rule the notifier uses to decide what
    is worth waking the owner for, so the summary and the pings never disagree.
**an event**
    Any ``task_events`` row except ``heartbeat``. A heartbeat is worker liveness (6 623
    rows in one day on the live board), not a board move; counting them would make the
    "nothing happened tonight" rule unreachable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Statuses that mean "this card is still live work".
ACTIVE_STATUSES = ("todo", "ready", "running", "scheduled", "blocked", "review")
#: Statuses that mean "someone is holding this card right now".
IN_WORK_STATUSES = ("running", "review")
#: Statuses that mean "not started yet, but planned".
QUEUED_STATUSES = ("todo", "ready", "scheduled")
#: Liveness chatter, excluded from "did the board move in this window".
NOISE_EVENT_KINDS = ("heartbeat",)
#: ``task_events.created_at`` is not type-uniform on a long-lived board — the live board
#: carries ISO-text and float rows among ~180k integers — and SQLite orders numbers
#: before strings, so a bare numeric comparison silently drops the text rows and the
#: summary under-reports. Normalise every row to epoch seconds before filtering.
EVENT_EPOCH_SQL = ("CAST(CASE WHEN typeof(created_at) IN ('integer', 'real') THEN created_at"
                   " ELSE strftime('%s', created_at) END AS INTEGER)")
#: The journal ``event_kind`` every row of this feature carries, so one grep finds them all.
SUMMARY_EVENT_KIND = "mission_summary"
#: The ``task_id`` column of those journal rows: this is a board-level report, not a card.
SUMMARY_JOURNAL_TASK = "mission-summary"

_STATE_FILENAME = "kanban-mission-summary.json"

#: Independent re-check of every number the summary prints. It is deliberately written as a
#: plain recursive CTE (not the module's union-find) so a bug in one does not hide in the
#: other: ``reach`` closes ``task_links`` over non-archived cards, ``comp`` names each
#: component by its smallest member, and the aggregate mirrors :func:`collect_summary`.
VERIFICATION_SQL = f"""
WITH RECURSIVE live AS (
    SELECT id, status, block_kind, created_at FROM tasks WHERE status <> 'archived'
),
edge(a, b) AS (
    SELECT l.parent_id, l.child_id FROM task_links l
    JOIN live p ON p.id = l.parent_id JOIN live c ON c.id = l.child_id
    UNION
    SELECT l.child_id, l.parent_id FROM task_links l
    JOIN live p ON p.id = l.parent_id JOIN live c ON c.id = l.child_id
),
reach(src, dst) AS (
    SELECT id, id FROM live
    UNION
    SELECT r.src, e.b FROM reach r JOIN edge e ON e.a = r.dst
),
comp AS (SELECT dst AS id, MIN(src) AS mission FROM reach GROUP BY dst),
win AS (
    SELECT task_id, COUNT(*) AS events,
           SUM(CASE WHEN kind = 'completed' THEN 1 ELSE 0 END) AS completed
    FROM task_events
    WHERE kind NOT IN ('heartbeat') AND {EVENT_EPOCH_SQL} >= :window_start AND {EVENT_EPOCH_SQL} < :window_end
    GROUP BY task_id
)
SELECT c.mission,
       COUNT(*)                                                       AS cards,
       SUM(CASE WHEN t.status IN ('running','review') THEN 1 ELSE 0 END) AS in_work,
       SUM(CASE WHEN t.status IN ('todo','ready','scheduled') THEN 1 ELSE 0 END) AS queued,
       SUM(CASE WHEN t.status = 'blocked' THEN 1 ELSE 0 END)           AS blocked,
       SUM(CASE WHEN t.status = 'blocked' AND t.block_kind IN ('needs_input','capability')
                THEN 1 ELSE 0 END)                                    AS awaiting_owner,
       COALESCE(SUM(w.completed), 0)                                  AS completed,
       COALESCE(SUM(w.events), 0)                                     AS events
FROM comp c
JOIN live t ON t.id = c.id
LEFT JOIN win w ON w.task_id = c.id
GROUP BY c.mission
-- an "active mission" is one that is live now or moved in the window; without this the
-- query would also report long-finished components and the two counts could not be compared
HAVING SUM(CASE WHEN t.status IN ('todo','ready','running','scheduled','blocked','review')
                THEN 1 ELSE 0 END) > 0
    OR COALESCE(SUM(w.events), 0) > 0
ORDER BY events DESC, in_work DESC, c.mission
"""


# --- settings ----------------------------------------------------------------------------


@dataclass(frozen=True)
class MissionSummarySettings:
    """``kanban.mission_summary`` — the night rhythm and the shape of one issue."""

    enabled: bool = True
    tick_seconds: float = 300.0
    night_start: str = "21:00"
    night_end: str = "09:00"
    cadence_seconds: int = 7200
    max_per_night: int = 6
    morning_grace_seconds: int = 6 * 3600
    max_missions: int = 15
    reason_chars: int = 160

    @classmethod
    def load(cls, kanban_cfg: Optional[dict] = None) -> MissionSummarySettings:
        """Read ``kanban.mission_summary``; a broken value falls back to its default.

        The watcher must never die because an operator typed ``"two hours"`` into a number:
        each key is coerced on its own and only that key falls back.
        """
        raw = (kanban_cfg or {}).get("mission_summary")
        if not isinstance(raw, dict):
            raw = {}
        defaults = cls()

        def _num(key: str, cast):
            if key not in raw:
                return getattr(defaults, key)
            try:
                return cast(raw[key])
            except (TypeError, ValueError):
                logger.warning("kanban mission summary: kanban.mission_summary.%s=%r is not a "
                               "%s; using %r", key, raw[key], cast.__name__, getattr(defaults, key))
                return getattr(defaults, key)

        return cls(
            enabled=bool(raw.get("enabled", defaults.enabled)),
            tick_seconds=max(30.0, _num("tick_seconds", float)),
            night_start=_num("night_start", lambda v: _require_hhmm(v, defaults.night_start)),
            night_end=_num("night_end", lambda v: _require_hhmm(v, defaults.night_end)),
            cadence_seconds=max(600, _num("cadence_seconds", int)),
            max_per_night=max(1, _num("max_per_night", int)),
            morning_grace_seconds=max(600, _num("morning_grace_seconds", int)),
            max_missions=max(1, _num("max_missions", int)),
            reason_chars=max(40, _num("reason_chars", int)),
        )


def _require_hhmm(value: Any, fallback: str) -> str:
    """Validate an ``HH:MM`` wall-clock string, keeping the fallback when it is not one."""
    text = str(value or "").strip()
    try:
        _hhmm_to_minutes(text)
    except ValueError:
        logger.warning("kanban mission summary: %r is not HH:MM; using %s", value, fallback)
        return fallback
    return text


def _hhmm_to_minutes(value: str) -> int:
    hours, _, minutes = str(value).strip().partition(":")
    total = int(hours) * 60 + int(minutes or 0)
    if not 0 <= total < 1440:
        raise ValueError(f"out of range: {value!r}")
    return total


def _minutes_of_day(moment: datetime) -> int:
    return moment.hour * 60 + moment.minute


# --- the night calendar ------------------------------------------------------------------


def in_night_window(moment: datetime, settings: MissionSummarySettings) -> bool:
    """Whether ``moment`` falls inside the night window (which may wrap past midnight)."""
    start, end = _hhmm_to_minutes(settings.night_start), _hhmm_to_minutes(settings.night_end)
    now = _minutes_of_day(moment)
    return now >= start or now < end if start > end else start <= now < end


def _night_started_previous_day(moment: datetime, settings: MissionSummarySettings) -> bool:
    """Whether the night relevant to ``moment`` started on the previous calendar day.

    The night window wraps past midnight (``night_start`` > ``night_end``), so the *tail of
    the night* — the hours from midnight up to ``night_end`` — and everything else before the
    next ``night_start`` (the daytime, including the morning just after ``night_end``) both
    belong to the night that started the day before. Only once the clock passes ``night_start``
    does a new night begin. Gating only on ``now < start`` (not also on ``now < end``) is what
    rolls the morning issue back to the night that just ended instead of one dated in the future.
    """
    return _minutes_of_day(moment) < _hhmm_to_minutes(settings.night_start)


def night_date(moment: datetime, settings: MissionSummarySettings) -> str:
    """The calendar date a night window belongs to (the date it started on)."""
    day = moment.date()
    if _night_started_previous_day(moment, settings):
        day = day - timedelta(days=1)
    return day.isoformat()


def night_window_start(moment: datetime, settings: MissionSummarySettings) -> float:
    """Epoch seconds of the night window this moment belongs to (its ``night_start`` wall-clock)."""
    start = _hhmm_to_minutes(settings.night_start)
    anchor = moment.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
    if _night_started_previous_day(moment, settings):
        anchor = anchor - timedelta(days=1)
    return anchor.timestamp()


def morning_boundary(moment: datetime, settings: MissionSummarySettings) -> float:
    """Epoch seconds of today's ``night_end`` wall-clock — the morning issue's nominal time."""
    end = _hhmm_to_minutes(settings.night_end)
    return moment.replace(hour=end // 60, minute=end % 60, second=0, microsecond=0).timestamp()


# --- state ledger ------------------------------------------------------------------------


def state_path(home: Optional[Path] = None) -> Path:
    """``<HERMES_HOME>/kanban-mission-summary.json`` — the send ledger (per gateway home)."""
    if home is not None:
        return Path(home) / _STATE_FILENAME
    from hermes_constants import get_hermes_home

    return get_hermes_home() / _STATE_FILENAME


def read_state(path: Path) -> dict:
    """The send ledger; ``{}`` when absent or unreadable (a lost ledger costs one extra issue)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(path: Path, state: dict) -> None:
    """Publish the ledger atomically; a failed write costs a duplicate issue, never a lost one."""
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
    except OSError as exc:
        logger.warning("kanban mission summary: cannot write state %s: %s", path, exc)


# --- the tick plan -----------------------------------------------------------------------


@dataclass(frozen=True)
class TickPlan:
    """What this tick should do: ``kind`` ``"night"`` / ``"morning"`` / ``""`` (stay silent)."""

    kind: str
    reason: str
    window_start: float
    window_end: float
    issue_no: int = 0


def plan_tick(now_epoch: float, state: dict, settings: MissionSummarySettings,
              *, now_dt: Optional[datetime] = None) -> TickPlan:
    """Decide whether this tick sends, and over what window. Pure: no clock, no I/O.

    The night lane sends at most once per ``cadence_seconds`` and never past
    ``max_per_night``; the morning issue is the first tick at or after ``night_end`` that has
    not been sent for that date, and unlike the night lane it is sent even on a still board
    (the owner asked to SEE the zero, not to be told nothing about it).
    """
    moment = now_dt or datetime.fromtimestamp(now_epoch)
    night_start_epoch = night_window_start(moment, settings)
    morning = morning_boundary(moment, settings)
    last_sent = float(state.get("last_sent_epoch") or 0.0)

    if in_night_window(moment, settings):
        night = str(state.get("night_date") or "")
        same_night = night == night_date(moment, settings)
        sends = int(state.get("night_sends") or 0) if same_night else 0
        if sends >= settings.max_per_night:
            return TickPlan("", f"night-cap ({sends}/{settings.max_per_night})",
                            night_start_epoch, now_epoch, issue_no=sends)
        since = now_epoch - last_sent if same_night and last_sent else 0.0
        if same_night and last_sent and since < settings.cadence_seconds:
            wait = int(settings.cadence_seconds - since)
            return TickPlan("", f"cadence ({wait}s left)", night_start_epoch, now_epoch,
                            issue_no=sends)
        window_start = max(last_sent, night_start_epoch) if same_night and last_sent else night_start_epoch
        return TickPlan("night", "night cadence", window_start, now_epoch, issue_no=sends + 1)

    today = moment.date().isoformat()
    if str(state.get("morning_sent_on") or "") == today:
        return TickPlan("", "morning already sent", morning, now_epoch)
    if now_epoch < morning:
        return TickPlan("", "before morning", morning, now_epoch)
    if now_epoch - morning > settings.morning_grace_seconds:
        return TickPlan("", "morning grace passed", morning, now_epoch)
    return TickPlan("morning", "morning issue", night_start_epoch, now_epoch, issue_no=1)


# --- the board read ----------------------------------------------------------------------


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def mission_components(conn: sqlite3.Connection) -> dict[str, str]:
    """``task_id -> mission id`` over non-archived cards (mission id = smallest member id).

    Union-find over the undirected ``task_links`` edges: the board is a DAG with diamonds, so
    walking down from every root would visit a shared descendant once per parent and count it
    into several missions. A component is the partition; the root walk is not.
    """
    live = [row["id"] for row in conn.execute("SELECT id FROM tasks WHERE status <> 'archived'")]
    parent = {tid: tid for tid in live}

    def find(item: str) -> str:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for row in conn.execute("SELECT parent_id, child_id FROM task_links"):
        a, b = row["parent_id"], row["child_id"]
        if a in parent and b in parent:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return {tid: find(tid) for tid in live}


def _blocked_reasons(conn: sqlite3.Connection, task_ids: set[str], reason_chars: int) -> dict[str, str]:
    """One line per blocked card: the payload of its most recent ``blocked`` event."""
    if not task_ids:
        return {}
    placeholders = ",".join("?" * len(task_ids))
    rows = conn.execute(
        f"""SELECT te.task_id, te.payload FROM task_events te
            JOIN (SELECT task_id, MAX(id) AS mid FROM task_events
                  WHERE kind = 'blocked' AND task_id IN ({placeholders})
                  GROUP BY task_id) last ON last.mid = te.id""",
        sorted(task_ids),
    )
    out: dict[str, str] = {}
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        kind = str(payload.get("kind") or "").strip()
        text = str(payload.get("detail") or payload.get("reason") or "").strip()
        if text in {"initial_status", ""}:
            text = str(payload.get("reason") or "").strip()
        line = " ".join(part for part in (kind, text) if part)
        line = " ".join(line.split())
        out[row["task_id"]] = (line[:reason_chars] + "…") if len(line) > reason_chars else line
    return out


def collect_summary(db_path: Path, *, window_start: float, window_end: float,
                    max_missions: int = 15, reason_chars: int = 160) -> dict:
    """Every number of one issue, read straight from ``tasks`` + ``task_events``.

    Read-only (``mode=ro``): the summary is a reader of the board and must never take a write
    lock the dispatcher could wait on.
    """
    conn = _connect_ro(db_path)
    try:
        tasks = {row["id"]: dict(row) for row in conn.execute(
            "SELECT id, title, status, assignee, block_kind, created_at, "
            "origin_platform, origin_chat_id, origin_thread_id, origin_session_id "
            "FROM tasks"
            " WHERE status <> 'archived'")}
        components = mission_components(conn)
        # The set of live cards that are some live card's CHILD: a mission root is the
        # component member with no live parent (the card the mission was set in).
        child_ids = {row["child_id"] for row in conn.execute(
            "SELECT child_id FROM task_links WHERE child_id IN (SELECT id FROM tasks"
            " WHERE status <> 'archived')")}
        placeholders = ",".join("?" * len(NOISE_EVENT_KINDS))
        window_rows = conn.execute(
            f"""SELECT task_id, COUNT(*) AS events,
                       SUM(CASE WHEN kind = 'completed' THEN 1 ELSE 0 END) AS completed
                FROM task_events
                WHERE kind NOT IN ({placeholders})
                  AND {EVENT_EPOCH_SQL} >= ? AND {EVENT_EPOCH_SQL} < ?
                GROUP BY task_id""",
            (*NOISE_EVENT_KINDS, int(window_start), int(window_end)),
        )
        window = {row["task_id"]: dict(row) for row in window_rows}
        events_in_window = sum(int(w["events"]) for w in window.values())
        blocked_ids = {t for t, v in tasks.items() if v["status"] == "blocked"}
        reasons = _blocked_reasons(conn, blocked_ids, reason_chars)
    finally:
        conn.close()

    grouped: dict[str, list[str]] = {}
    for task_id, mission in components.items():
        grouped.setdefault(mission, []).append(task_id)

    missions: list[dict] = []
    for mission, members in grouped.items():
        counts = {"in_work": 0, "queued": 0, "blocked": 0, "awaiting_owner": 0}
        awaiting: list[dict] = []
        completed = events = 0
        for tid in members:
            task = tasks[tid]
            if task["status"] in IN_WORK_STATUSES:
                counts["in_work"] += 1
            elif task["status"] in QUEUED_STATUSES:
                counts["queued"] += 1
            elif task["status"] == "blocked":
                counts["blocked"] += 1
                if str(task.get("block_kind") or "") in _owner_decision_kinds():
                    counts["awaiting_owner"] += 1
                    awaiting.append({
                        "task_id": tid,
                        "title": task["title"],
                        "kind": str(task.get("block_kind") or ""),
                        "reason": reasons.get(tid, ""),
                    })
            win = window.get(tid)
            if win:
                events += int(win["events"])
                completed += int(win["completed"])
        active = counts["in_work"] + counts["queued"] + counts["blocked"] > 0 or events > 0
        if not active:
            continue
        title_row = min(members, key=lambda t: (str(tasks[t].get("created_at") or ""), t))
        # The mission's setting chat is the ROOT card's origin binding — the card this
        # mission was set in, never a guessed live chat. The root is the component member
        # with no live parent; ``None`` when the origin is unrecoverable ('unknown'/NULL).
        roots = [m for m in members if m not in child_ids]
        root_tid = roots[0] if len(members) > 1 else members[0]
        root = tasks.get(root_tid, {})
        if str(root.get("origin_platform") or "").strip() in ("", "unknown"):
            origin = None
        else:
            origin = {
                "platform": str(root.get("origin_platform") or "telegram"),
                "chat_id": str(root.get("origin_chat_id") or "").strip(),
                "thread_id": str(root.get("origin_thread_id") or "").strip() or None,
            }
            if not origin["chat_id"]:
                origin = None
        missions.append({
            "mission": mission,
            "title": str(tasks[title_row]["title"] or mission),
            "cards": len(members),
            "in_work": counts["in_work"],
            "queued": counts["queued"],
            "blocked": counts["blocked"],
            "awaiting_owner": counts["awaiting_owner"],
            "completed": completed,
            "events": events,
            "awaiting": awaiting,
            "origin": origin,
        })

    missions.sort(key=lambda m: (-m["events"], -m["in_work"], m["mission"]))
    awaiting_all = [row for m in missions for row in m["awaiting"]]
    shown = missions[:max_missions]
    return {
        "window_start": float(window_start),
        "window_end": float(window_end),
        "events_in_window": events_in_window,
        "missions_total": len(missions),
        "missions_omitted": max(0, len(missions) - len(shown)),
        "missions": shown,
        "awaiting": awaiting_all,
        "totals": {
            "in_work": sum(m["in_work"] for m in missions),
            "queued": sum(m["queued"] for m in missions),
            "blocked": sum(m["blocked"] for m in missions),
            "awaiting_owner": sum(m["awaiting_owner"] for m in missions),
            "completed": sum(m["completed"] for m in missions),
        },
    }


def _owner_decision_kinds() -> frozenset:
    """The block kinds that mean "the owner must decide" — the notifier's own rule, imported."""
    try:
        from gateway.owner_delivery_policy import _DECISION_BLOCK_KINDS

        return frozenset(_DECISION_BLOCK_KINDS)
    except Exception:  # health: allow BLE001 -- a policy import miss must not lose the summary
        return frozenset({"needs_input", "capability"})


# --- rendering ---------------------------------------------------------------------------


def _fmt(moment_epoch: float) -> str:
    return datetime.fromtimestamp(moment_epoch).strftime("%d.%m %H:%M")


def group_issues(summary: dict) -> list[dict]:
    """Split one summary into per-chat issues, one per DISTINCT setting chat.

    The owner rule (14.12): a mission's summary goes to the chat it was SET in, so each
    distinct setting chat gets ONE issue containing only its missions, and missions with
    no binding (''без адреса'') land in the owner general issue — never a guessed chat.
    Returns a list of ``{"address": {...} | None, "missions": [...], "omitted": bool}``
    where ``address=None`` marks the owner general issue and its ``missions`` are the
    unbound ones.
    """
    by_chat: dict[tuple, list[dict]] = {}
    unbound: list[dict] = []
    for mission in summary["missions"]:
        origin = mission.get("origin")
        if origin is None:
            unbound.append(mission)
            continue
        key = (origin["platform"], origin["chat_id"], origin["thread_id"])
        by_chat.setdefault(key, []).append(mission)
    issues = []
    for (platform, chat_id, thread_id), missions in sorted(by_chat.items()):
        issues.append({"address": {"platform": platform, "chat_id": chat_id,
                                  "thread_id": thread_id},
                       "missions": missions, "summary": summary})
    issues.append({"address": None, "missions": unbound, "summary": summary})
    return issues


def render_summary(summary: dict, *, kind: str, issue_no: int = 0) -> str:
    """The OWNER general issue: the board picture plus the missions with no setting chat.

    Every unbound mission appears here as a 'без адреса' row (its fragment must reach the
    owner's Telegram, never a guessed desktop chat). Plain text (Telegram).
    """
    head = "Утренняя сводка" if kind == "morning" else "Ночная сводка"
    lines = [
        f"{head} по активным миссиям · {_fmt(summary['window_end'])}",
        f"Период {_fmt(summary['window_start'])} → {_fmt(summary['window_end'])}"
        f" · событий на доске: {summary['events_in_window']}",
        "",
    ]
    awaiting = summary["awaiting"]
    if awaiting:
        lines.append(f"Ждут решения владельца ({len(awaiting)}):")
        for row in awaiting:
            reason = row["reason"] or row["kind"]
            lines.append(f"  • {row['task_id']} [{row['kind']}] {row['title'][:60]}")
            if reason:
                lines.append(f"      {reason}")
        lines.append("")
    totals = summary["totals"]
    lines.append(f"Миссий активно: {summary['missions_total']}"
                 f" · в работе {totals['in_work']} · в очереди {totals['queued']}"
                 f" · завершено за период {totals['completed']}"
                 f" · заблокировано {totals['blocked']}")
    lines.append("")
    unbound = [m for m in summary["missions"] if m.get("origin") is None]
    if unbound:
        lines.append(f"Без адреса ({len(unbound)}):")
        for index, mission in enumerate(unbound, start=1):
            _append_mission_lines(lines, mission, prefix=f"{index}.")
            lines.append("")
    if summary["missions_omitted"]:
        lines.append(f"… и ещё {summary['missions_omitted']} миссий(и) без изменений")
    if kind == "morning" and summary["events_in_window"] == 0:
        lines.append("")
        lines.append("За период не было ни одного события — доска стояла.")
    return "\n".join(lines).rstrip()


def _append_mission_lines(lines: list[str], mission: dict, *, prefix: str) -> None:
    parts = [f"в работе {mission['in_work']}", f"очередь {mission['queued']}",
             f"готово {mission['completed']}", f"блок {mission['blocked']}"]
    if mission["events"]:
        parts.append(f"событий {mission['events']}")
    lines.append(f"{prefix} {mission['title'][:78]}")
    lines.append(f"   {' · '.join(parts)}")


def render_chat_issue(summary: dict, issue: dict, *, kind: str, issue_no: int = 0) -> str:
    """One bound setting chat's issue: header plus ONLY that chat's missions."""
    head = "Утренняя сводка" if kind == "morning" else "Ночная сводка"
    lines = [
        f"{head} по активным миссиям · {_fmt(summary['window_end'])}",
        f"Период {_fmt(summary['window_start'])} → {_fmt(summary['window_end'])}"
        f" · событий на доске: {summary['events_in_window']}",
        "",
    ]
    for index, mission in enumerate(issue["missions"], start=1):
        _append_mission_lines(lines, mission, prefix=f"{index}.")
        awaiting = mission.get("awaiting") or []
        for row in awaiting:
            reason = row["reason"] or row["kind"]
            lines.append(f"      ждёт владельца: [{row['kind']}] {row['title'][:60]}")
            if reason:
                lines.append(f"        {reason}")
        lines.append("")
    return "\n".join(lines).rstrip()


# --- delivery ----------------------------------------------------------------------------


def owner_delivery_profile(runner: Any) -> Optional[str]:
    """The served profile whose own Telegram home channel is the owner's chat (``None`` if unknown).

    The owner's Telegram is scoped by it: the Telegram adapter is that profile's bot. Picking
    it from the served home channels (not from the launcher or from ``_kanban_notifier_profile``)
    is what makes the summary reach the owner at all under a multiplexing gateway, where the
    launch profile owns no bot: the live defect logged ``telegram=no-adapter`` on every morning
    tick while the notifier delivered the same chat from the same process.
    """
    try:
        from gateway.kanban_owner_mirror import owner_home_channel_profiles

        profiles = owner_home_channel_profiles(runner)
    except Exception:  # health: allow BLE001 -- an unresolved profile falls back to the old path
        logger.debug("kanban mission summary: cannot resolve the owner's delivery profile", exc_info=True)
        profiles = []
    return profiles[0] if profiles else None


async def deliver_summary(runner: Any, issues: list[dict], *, kind: str,
                         profile: Optional[str] = None) -> list[dict]:
    """Send one issue per distinct setting chat; returns one row per leg attempted.

    The owner rule (14.12): a bound mission's fragment goes ONLY to its setting chat, one
    issue per chat; the owner general issue (``address is None``) reaches the owner's
    Telegram and is the ONLY home of 'без адреса' missions — never a guessed desktop chat.
    A leg that fails is reported, never raised: the rest still owe their chats their copy.
    """
    legs: list[dict] = []
    for issue in issues:
        if issue["address"] is None:
            text = render_summary(issue["summary"], kind=kind, issue_no=issue.get("issue_no", 0))
            for chat_id in await asyncio.to_thread(_owner_telegram_chats):
                legs.append(await _send_telegram(runner, chat_id, text, profile=profile))
            continue
        address = issue["address"]
        text = render_chat_issue(issue["summary"], issue, kind=kind,
                                 issue_no=issue.get("issue_no", 0))
        legs.append(await _send_telegram(runner, address["chat_id"], text, profile=profile,
                                         thread_id=address["thread_id"]))
    return legs


def _owner_telegram_chats() -> list[str]:
    from gateway.kanban_owner_mirror import owner_telegram_chat_ids

    return owner_telegram_chat_ids()


async def _send_telegram(runner: Any, chat_id: str, text: str, *, profile: Optional[str],
                         thread_id: Optional[str] = None) -> dict:
    from gateway.kanban_owner_mirror import _telegram_adapter

    adapter = _telegram_adapter(runner, profile)
    if adapter is None:
        logger.warning("kanban mission summary: no Telegram transport for chat %s", chat_id)
        return {"platform": "telegram", "chat_id": chat_id, "ok": False, "detail": "no-adapter"}
    metadata = {"thread_id": thread_id} if thread_id else None
    try:
        result = await adapter.send(chat_id, text, metadata=metadata)
    except Exception as exc:  # health: allow BLE001 -- one leg failing must not lose the other
        logger.warning("kanban mission summary: telegram send to %s failed: %s", chat_id, exc)
        return {"platform": "telegram", "chat_id": chat_id, "ok": False, "detail": str(exc)[:200]}
    if getattr(result, "success", True) is False:
        detail = str(getattr(result, "error", None) or "send refused")
        logger.warning("kanban mission summary: telegram send to %s refused: %s", chat_id, detail)
        return {"platform": "telegram", "chat_id": chat_id, "ok": False, "detail": detail[:200]}
    logger.info("kanban mission summary: delivered to telegram:%s (%d chars)", chat_id, len(text))
    return {"platform": "telegram", "chat_id": chat_id, "ok": True, "detail": f"{len(text)} chars"}



def _journal(verdict: str, *, chat_id: str, reason: str, detail: str = "") -> None:
    """One row in the owner delivery journal — the same file the notifier's policy writes."""
    from gateway.owner_delivery_policy import record_delivered, record_suppressed

    kwargs: dict[str, Any] = {"task_id": SUMMARY_JOURNAL_TASK, "event_kind": SUMMARY_EVENT_KIND,
                              "platform": "mission-summary", "chat_id": chat_id, "reason": reason}
    if detail:
        kwargs["artifacts"] = [detail]
    (record_delivered if verdict == "delivered" else record_suppressed)(**kwargs)


# --- the tick ----------------------------------------------------------------------------


def board_db_path() -> Path:
    from hermes_cli.kanban_db import kanban_db_path

    return kanban_db_path()


async def run_mission_summary_tick(runner: Any, *, now_dt: Optional[datetime] = None,
                                   settings: Optional[MissionSummarySettings] = None) -> str:
    """One tick: plan → build → deliver → advance the ledger. Returns a one-line verdict.

    The ledger advances only when at least one leg landed: a summary that reached nobody must
    be retried on the next tick, not silently counted as the night's issue.
    """
    settings = settings or MissionSummarySettings.load()
    moment = now_dt or datetime.now().astimezone()
    ledger = state_path()
    state = read_state(ledger)
    plan = plan_tick(moment.timestamp(), state, settings, now_dt=moment)
    if not plan.kind:
        logger.debug("kanban mission summary: silent tick — %s", plan.reason)
        return plan.reason

    summary = await asyncio.to_thread(
        collect_summary, board_db_path(),
        window_start=plan.window_start, window_end=plan.window_end,
        max_missions=settings.max_missions, reason_chars=settings.reason_chars,
    )
    if plan.kind == "night" and summary["events_in_window"] == 0:
        # Silence is not news at night — but it is journalled, so "nothing was sent" is
        # distinguishable from "the watcher never ran".
        _journal("suppressed", chat_id="*", reason=f"skipped:no-events:{plan.kind}")
        logger.info("kanban mission summary: nothing to send — 0 events in %.0fs window (%s → %s)",
                    plan.window_end - plan.window_start, _fmt(plan.window_start), _fmt(plan.window_end))
        return "skipped:no-events"

    issues = group_issues(summary)
    # The owner's channels live on the profile whose bot owns their chat, which on a multiplexing
    # host is NOT the launch profile: resolving it here is what turns a dead telegram leg
    # (``telegram=no-adapter``) into a real delivery to the owner.
    owner_profile = await asyncio.to_thread(owner_delivery_profile, runner)
    legs = await deliver_summary(runner, issues, kind=plan.kind, profile=owner_profile)
    landed = [leg for leg in legs if leg["ok"]]
    for leg in legs:
        _journal("delivered" if leg["ok"] else "suppressed",
                 chat_id=f"{leg['platform']}:{leg['chat_id'] or '-'}",
                 reason=f"{'delivered' if leg['ok'] else 'failed'}:{plan.kind}:issue={plan.issue_no}",
                 detail=leg["detail"])
    if not landed:
        logger.warning("kanban mission summary: %s issue #%d reached no channel (%s); ledger not advanced",
                       plan.kind, plan.issue_no, "; ".join(f"{l['platform']}={l['detail']}" for l in legs))
        return "failed:no-leg"

    new_state = dict(state)
    new_state["last_sent_epoch"] = plan.window_end
    new_state["last_kind"] = plan.kind
    if plan.kind == "night":
        tonight = night_date(moment, settings)
        same_night = str(state.get("night_date") or "") == tonight
        new_state["night_date"] = tonight
        new_state["night_sends"] = (int(state.get("night_sends") or 0) if same_night else 0) + 1
    else:
        new_state["morning_sent_on"] = moment.date().isoformat()
        new_state["night_date"] = night_date(moment, settings)
        new_state["night_sends"] = 0
    write_state(ledger, new_state)
    logger.info("kanban mission summary: %s issue #%d sent to %s (%d missions, %d events)",
                plan.kind, plan.issue_no, ",".join(f"{l['platform']}:{l['chat_id']}" for l in landed),
                summary["missions_total"], summary["events_in_window"])
    return f"sent:{plan.kind}:#{plan.issue_no}:legs={len(landed)}"


def load_settings_from_config() -> MissionSummarySettings:
    """``kanban.mission_summary`` through the same loader the kanban watchers use."""
    try:
        from hermes_cli.config import load_config

        cfg = load_config()
        return MissionSummarySettings.load(cfg.get("kanban", {}) if isinstance(cfg, dict) else {})
    except Exception as exc:  # health: allow BLE001 -- an unreadable config keeps the defaults
        logger.warning("kanban mission summary: cannot load config (%s); using defaults", exc)
        return MissionSummarySettings()


__all__ = [
    "VERIFICATION_SQL",
    "MissionSummarySettings",
    "collect_summary",
    "deliver_summary",
    "group_issues",
    "load_settings_from_config",
    "plan_tick",
    "read_state",
    "render_chat_issue",
    "render_summary",
    "run_mission_summary_tick",
    "state_path",
    "write_state",
]

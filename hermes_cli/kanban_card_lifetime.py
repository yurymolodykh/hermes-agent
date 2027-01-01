"""Lifetime budget of a card: how many attempts it has already had.

The per-run caps bound one attempt and nothing bounds the card. ``reclaim_task``
documents "fresh retry budget"; ``unblock``, ``reassign`` and ``complete`` reset
``consecutive_failures``; and a review round-trip closes a *normal* run, so the failure
breaker never sees it. A card that cannot finish therefore has no ceiling at all —
``t_d5be3b9a`` ran 13 times (4 review round-trips, 4 budget stops, 3 operator reclaims)
and ended with ``consecutive_failures = 0``, holding the only weekday slot.

This module adds the missing ceiling, counted from ``task_runs`` rather than stored: no
schema change, nothing to keep in sync, and the numbers already exist. Before a spawn,
``escalate_if_stuck`` asks whether this card has had more attempts than one card should.

The action is **analysis, not parking** (owner ruling 02.12.2026): ``triage`` is not
served by the dispatcher, so a card parked there waits for a human, which is exactly
what the owner asked to avoid while a machine decision is possible. Instead the gate

1. creates a *разбор* card for ``kanban.analysis_profile`` (default
   ``01-orchestrator``) with priority 900 and its own hard wall
   (``kanban.analysis_max_runtime_seconds``, default 1800 s),
2. makes that card a PARENT of the stuck card and puts the stuck card in ``todo``, so
   closing the analysis card promotes the stuck card back to ``ready`` with no human
   touch,
3. records ``routed_to_analysis`` (payload ``{reason, stats, analysis_card}``) on the
   stuck card and an ``analysis_of`` event on the analysis card.

The loop "analysis → the same error → analysis" is bounded by counting
``routed_to_analysis`` events since the card's last rebuild: after
``kanban.analysis_max_rounds`` (default 2) rounds the next trip is a real ``triage``.
Only then does a human enter.

A fourth axis — total machine hours — is added to the three attempt counters. A card
that spent ``kanban.card_max_machine_hours`` (default 4) of wall clock across its runs is
not unlucky either; it is too big, and its analysis card carries an explicit
"split along a seam" instruction.

The count restarts at the card's last *rebuild* — a body edit or a previous triage
hand-off — because that is the moment the author claims the shape changed. Without that
anchor a rebuilt card could never run again; with it, the marker has to be earned by an
edit, not asserted once.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

# A card that cannot finish inside three attempts is not unlucky, it is misshapen.
RUNS_LIMIT = 3
# Two budget stops mean the same card hit the same wall twice: the estimate is wrong.
BUDGET_STOPS_LIMIT = 2
# Two returns from review mean the acceptance surface is wrong, not the work.
REVIEW_RETURNS_LIMIT = 2

# Analysis routing defaults; every one of them is overridable under ``kanban:``.
ANALYSIS_PROFILE = "01-orchestrator"
ANALYSIS_MAX_ROUNDS = 2
ANALYSIS_MAX_RUNTIME_SECONDS = 1800
CARD_MAX_MACHINE_HOURS = 4.0
# The analysis card outranks ordinary work: it unblocks a lane, it does not queue for one.
ANALYSIS_PRIORITY = 900

COMMENT_TAG = "**card-lifetime**"
ANALYSIS_COMMENT_TAG = "**card-analysis**"
_BUDGET_ERROR_PREFIX = "Iteration budget exhausted"
# Where the analysis worker reads the decision rules (diagnosis A1–A5, five-line output).
PROTOCOL_REFERENCE = "/home/hermes/.hermes/durable/kanban/orchestrator-auto-triage.md"

_ABSENT = object()


def _kanban_section() -> dict:
    """``config.yaml`` ``kanban:`` section, or ``{}`` when config can't be loaded."""
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly()
        section = cfg.get("kanban") if isinstance(cfg, dict) else None
        return section if isinstance(section, dict) else {}
    except Exception:  # health: allow BLE001 -- a config read must never take the board down
        return {}


def _cfg_value(name: str, default: Any) -> Any:
    """One ``kanban.<name>`` override, falling back to *default* on anything unusable."""
    value = _kanban_section().get(name, _ABSENT)
    if value is _ABSENT or value is None:
        return default
    return value


def _cfg_int(name: str, default: int) -> int:
    value = _cfg_value(name, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning("kanban.%s=%r is not an integer; using %s", name, value, default)
        return default


def _cfg_float(name: str, default: float) -> float:
    value = _cfg_value(name, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        logger.warning("kanban.%s=%r is not a number; using %s", name, value, default)
        return default


@dataclass(frozen=True)
class AnalysisSettings:
    """The four knobs the gate reads, resolved once per call."""

    profile: str
    max_rounds: int
    max_runtime_seconds: int
    card_max_machine_hours: float


def analysis_settings() -> AnalysisSettings:
    profile = str(_cfg_value("analysis_profile", ANALYSIS_PROFILE) or ANALYSIS_PROFILE).strip()
    return AnalysisSettings(
        profile=profile or ANALYSIS_PROFILE,
        max_rounds=max(0, _cfg_int("analysis_max_rounds", ANALYSIS_MAX_ROUNDS)),
        max_runtime_seconds=max(60, _cfg_int("analysis_max_runtime_seconds", ANALYSIS_MAX_RUNTIME_SECONDS)),
        card_max_machine_hours=max(0.0, _cfg_float("card_max_machine_hours", CARD_MAX_MACHINE_HOURS)),
    )


@dataclass(frozen=True)
class Escalation:
    """What the gate did with a stuck card.

    ``kind`` is ``"analysis"`` (routed to a разбор card, card back in ``todo``) or
    ``"triage"`` (the analysis budget is spent, a human must look). ``analysis_card`` is
    the new card's id for the analysis route and ``None`` otherwise.
    """

    kind: str
    reason: str
    analysis_card: Optional[str] = None


def _anchor(conn: sqlite3.Connection, task_id: str) -> int:
    """Unix time of the card's last rebuild: latest body edit or triage hand-off."""
    row = conn.execute(
        "SELECT MAX(COALESCE(created_at, 0)) AS anchor FROM task_events "
        "WHERE task_id = ? AND (kind = 'sent_to_triage' "
        "OR (kind = 'edited' AND payload LIKE '%body%'))",
        (task_id,),
    ).fetchone()
    return int((row["anchor"] if row else 0) or 0)


def lifetime_stats(conn: sqlite3.Connection, task_id: str) -> dict:
    """Attempts since the card's last rebuild (and since the gate went live).

    The activation cutoff keeps the board's history out of the count: a card that
    looped before the gate existed is not retroactively broken, but a card that loops
    after it trips within three runs.

    ``machine_seconds`` is the wall clock the card has actually consumed: the sum of
    ``ended_at - started_at`` over the same runs the ``runs`` axis counts (infrastructure
    deaths are excluded — open runs and clock skew contribute zero, never a negative).
    """
    from hermes_cli.kanban_db_sizing import GATE_SINCE

    anchor = max(_anchor(conn, task_id), int(GATE_SINCE))
    # A spawn the *host* refused never reached the card: the worker never started, no
    # model call was made, and the same refusal will repeat the next tick. Counting it
    # would send a perfectly shaped card to ``triage`` for a broken host. A ``blocked``
    # row is the same kind of non-attempt — it is the record of a wait (a dependency,
    # an input), and three waits in a row say nothing about the card's shape. A
    # ``key_slot_wait`` row is the capacity axis of the same rule: the worker never even
    # reserved a key, so nothing about the card was measured. ``worktree_wait`` is the
    # same axis on the workspace side: the host deferred the spawn at the live-worktree
    # ceiling (``worktree_ceiling_wait``, zero machine seconds), the card goes back to
    # ``ready`` and the next tick re-attempts it — counting it burned three deferrals
    # on ``t_03e1fd34`` and sent a healthy card through two разбор rounds for nothing.
    # ``rate_limited`` row is the same again on the provider axis: the worker died on a
    # quota wall within a second or two, before its first step, so the card's shape is
    # unmeasured. ``t_b90416f0`` was routed to a разбор by three such deaths in one
    # night, and the разбор could only answer "external blocker" — a whole round spent
    # on a form-of-the-card verdict the evidence never supported. The wave is still
    # visible: ``rate_limited`` is counted separately below and travels in the event. A
    # ``scheduled`` row is the planned pulse of a pulse card parking itself through
    # ``kanban_schedule``: the card is NOT stuck (its work went on between pulses), and
    # three heartbeats must not spend a разбор round (``t_39581aa4``).
    row = conn.execute(
        "SELECT "
        "SUM(CASE WHEN outcome IN ('spawn_failed', 'blocked', 'rate_limited', 'key_slot_wait', 'worktree_wait', 'scheduled') "
        "OR json_extract(COALESCE(metadata, '{}'), '$.infrastructure') = 1 "
        "THEN 0 ELSE 1 END) AS runs, "
        "SUM(CASE WHEN status = 'reclaimed' THEN 1 ELSE 0 END) AS reclaimed, "
        "SUM(CASE WHEN outcome = 'timed_out' OR error LIKE ? THEN 1 ELSE 0 END) AS budget_stops, "
        "SUM(CASE WHEN outcome = 'changes_requested' THEN 1 ELSE 0 END) AS review_returns, "
        "SUM(CASE WHEN outcome = 'rate_limited' THEN 1 ELSE 0 END) AS rate_limited, "
        "SUM(CASE WHEN outcome IN ('spawn_failed', 'blocked', 'rate_limited', 'key_slot_wait', 'worktree_wait', 'scheduled') "
        "OR json_extract(COALESCE(metadata, '{}'), '$.infrastructure') = 1 "
        "THEN 0 WHEN ended_at IS NOT NULL AND ended_at > started_at "
        "THEN ended_at - started_at ELSE 0 END) AS machine_seconds, "
        "COUNT(*) AS analysis_rounds "
        "FROM task_runs WHERE task_id = ? AND started_at >= ?",
        (_BUDGET_ERROR_PREFIX + "%", task_id, anchor),
    ).fetchone()
    stats = {
        "anchor": anchor,
        "runs": int(row["runs"] or 0),
        "reclaimed": int(row["reclaimed"] or 0),
        "budget_stops": int(row["budget_stops"] or 0),
        "review_returns": int(row["review_returns"] or 0),
        # Telemetry only, never an escalation axis: a quota wall measures the provider,
        # not the card. The quota axis has its own supervisor (the dispatch cooldown).
        "rate_limited": int(row["rate_limited"] or 0),
        "machine_seconds": int(row["machine_seconds"] or 0),
    }
    # Analysis rounds are counted from the event log, not from runs: a round happens
    # without any run of the stuck card (that is the whole point of it).
    rounds = conn.execute(
        "SELECT COUNT(*) AS n, MAX(created_at) AS last_at FROM task_events WHERE task_id = ? "
        "AND kind = 'routed_to_analysis' AND created_at >= ?",
        (task_id, anchor),
    ).fetchone()
    stats["analysis_rounds"] = int(rounds["n"] if rounds else 0)
    routed_at = int((rounds["last_at"] if rounds else 0) or 0)
    stats["analysis_routed_at"] = routed_at
    # Did the executor actually work on the card again after the last разбор was routed?
    # Closing the analysis card promotes the stuck card back to ``ready``; the runs since
    # the anchor are the SAME evidence the last round was spent on, so routing again on it
    # would be a duplicate разбор (t_b7c09bc2: routed @1798253536, analysis closed, routed
    # again @1798254467 with 0 new runs). The same non-technical predicate as the ``runs``
    # axis: host deferrals and infra deaths are not work on the card.
    fresh = conn.execute(
        "SELECT COUNT(*) AS n FROM task_runs WHERE task_id = ? AND started_at > ? "
        "AND NOT (outcome IN ('spawn_failed', 'blocked', 'rate_limited', 'key_slot_wait', 'worktree_wait', 'scheduled') "
        "OR COALESCE(json_extract(metadata, '$.infrastructure'), 0) = 1) "
        "AND started_at >= ?",
        (task_id, routed_at, anchor),
    ).fetchone()
    stats["runs_after_analysis"] = int(fresh["n"] if fresh else 0)
    return stats


def escalation_reason(stats: dict, *, card_max_machine_hours: Optional[float] = None) -> Optional[str]:
    """Why this card must not be spawned again, or None when it may.

    One line per breached threshold, so the operator sees which axis tripped instead of
    a single "too many attempts".
    """
    reasons: list[str] = []
    if stats["runs"] >= RUNS_LIMIT:
        reasons.append(f"прогонов с последней пересборки: {stats['runs']} (порог {RUNS_LIMIT})")
    if stats["budget_stops"] >= BUDGET_STOPS_LIMIT:
        reasons.append(
            f"остановов по бюджету: {stats['budget_stops']} (порог {BUDGET_STOPS_LIMIT})"
        )
    if stats["review_returns"] >= REVIEW_RETURNS_LIMIT:
        reasons.append(
            f"возвратов из ревью: {stats['review_returns']} (порог {REVIEW_RETURNS_LIMIT})"
        )
    if card_max_machine_hours is not None:
        limit_seconds = int(card_max_machine_hours * 3600)
        if limit_seconds > 0 and int(stats.get("machine_seconds") or 0) >= limit_seconds:
            hours = int(stats.get("machine_seconds") or 0) / 3600.0
            reasons.append(
                f"машинных часов на карточку: {hours:.1f} (порог {card_max_machine_hours:g})"
            )
    return "; ".join(reasons) or None


def machine_hours_tripped(stats: dict, card_max_machine_hours: float) -> bool:
    """True when the machine-time axis alone is over the line."""
    limit_seconds = int(card_max_machine_hours * 3600)
    return limit_seconds > 0 and int(stats.get("machine_seconds") or 0) >= limit_seconds


def _comment_body(stats: dict, reason: str) -> str:
    return (
        f"{COMMENT_TAG} карточка исчерпала бюджет попыток.\n"
        "\n"
        f"- {reason}\n"
        f"- прогонов: {stats['runs']}, остановов по бюджету: {stats['budget_stops']}, "
        f"возвратов из ревью: {stats['review_returns']}, снятий оператором: {stats['reclaimed']}, "
        f"машинных часов: {int(stats.get('machine_seconds') or 0) / 3600.0:.1f}\n"
        "\n"
        "Счётчик сбрасывается правкой тела: пересоберите карточку (одна проверяемая\n"
        "поставка, ≤4 критерия, фиксированная голова) и верните её в `todo`.\n"
        "Повторный запуск на том же теле вернёт ту же остановку."
    )


def _triage_comment_body(stats: dict, reason: str, rounds: int) -> str:
    return (
        f"{COMMENT_TAG} исчерпан лимит разборов: {rounds} шт. (порог {rounds}) — "
        "карточка ждёт человека.\n"
        "\n"
        f"- {reason}\n"
        f"- прогонов: {stats['runs']}, остановов по бюджету: {stats['budget_stops']}, "
        f"возвратов из ревью: {stats['review_returns']}, снятий оператором: {stats['reclaimed']}, "
        f"машинных часов: {int(stats.get('machine_seconds') or 0) / 3600.0:.1f}\n"
        "\n"
        "Автоматический разбор уже пробовал решить карточку и не преуспел: тот же дефект\n"
        "вернулся. Нужно решение владельца — пересобрать карточку, сменить объём или\n"
        "отменить работу. Счётчик сбрасывается правкой тела карточки."
    )


def _last_run(conn: sqlite3.Connection, task_id: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT outcome, error, profile, ended_at, metadata FROM task_runs WHERE task_id = ? "
        "ORDER BY started_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()


# The run outcomes that mean the *provider / transport / host* refused the attempt, not the
# card. ``lifetime_stats`` already leaves them out of the ``runs`` count; this is the same
# axis applied to the *latest* run so the gate does not send a card to разбор at the exact
# moment the provider is failing (the разбор would only hit the same wall). Mirrors the
# infrastructure set the breaker exempts in ``kanban_auto_continue``.
_PROVIDER_REFUSAL_OUTCOMES = frozenset({
    "rate_limited", "interrupted", "owner_lost", "persisted_without_ack",
    "key_slot_wait", "code_skew", "spawn_failed",
})

# The title prefix every разбор card carries (``_record_analysis``), used only as a fallback
# when the ``analysis_of`` event marker is absent; the event is the primary signal.
_ANALYSIS_TITLE_PREFIX = "Разбор застрявшей"


def _is_analysis_card(conn: sqlite3.Connection, task_id: str) -> bool:
    """A карточка-разбор is a leaf in the разбор graph, never a parent of another one.

    Detected by the ``analysis_of`` event the routing writes (metadata), not by its body
    text: a разбор's body quotes the stuck card, so body matching would tag doppelgangers.
    The title prefix is only a fallback for cards that predate the event.
    """
    marker = conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? AND kind = 'analysis_of' LIMIT 1",
        (task_id,),
    ).fetchone()
    if marker is not None:
        return True
    row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
    title = (row["title"] if row else "") or ""
    return title.lstrip().startswith(_ANALYSIS_TITLE_PREFIX)


def _last_run_is_provider_refusal(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when the card's most recent run died on the provider/transport, not the work.

    ``outcome`` is the durable signal (``rate_limited``, ``interrupted`` for a lost
    worker, ``owner_lost``, ``persisted_without_ack``, a host ``spawn_failed``…); the
    ``metadata.infrastructure`` flag is the same claim for runs that predate named
    outcomes. A refusal at the *latest* attempt means the разбор would open under the
    same wall — pointless work, so the gate backs off instead.
    """
    last = _last_run(conn, task_id)
    if last is None:
        return False
    outcome = (last["outcome"] or "")
    if outcome in _PROVIDER_REFUSAL_OUTCOMES:
        return True
    metadata = last["metadata"]
    try:
        import json

        return bool(json.loads(metadata or "{}").get("infrastructure"))
    except Exception:  # health: allow BLE001 -- a malformed metadata never escalates a card
        return False


def _note_skipped(
    conn: sqlite3.Connection, task_id: str, skip: str, author: str, reason: Optional[str],
) -> None:
    """Record why the gate declined to create a разбор, without touching the card's lane.

    ``skip`` is one of ``"analysis_card"`` (глубина 1), ``"provider_refusal"`` or
    ``"no_new_run"`` (the previous разбор's evidence has not changed — no executor run
    since the last ``routed_to_analysis``). The card stays in its lane (back to the queue)
    and the attempt counters are untouched; the event is the journal AC1 reads to see
    *which* of the skip reasons applied.
    """
    from hermes_cli.kanban_db import _append_event

    last = _last_run(conn, task_id)
    _append_event(
        conn, task_id, "analysis_skipped",
        {
            "skip": skip,
            "reason": reason,
            "last_outcome": (last["outcome"] if last else None),
        },
    )


def analysis_body(
    task_id: str,
    *,
    title: str,
    assignee: str,
    stats: dict,
    reason: str,
    split_required: bool,
) -> str:
    """The analysis card's body: the measurements, and what its worker must produce.

    Everything the analysis worker needs to decide without re-measuring is written here;
    the decision procedure itself lives in the protocol file, not in the body.
    """
    now = int(stats.get("anchor") or 0)
    lines = [
        f"# Разбор застрявшей карточки `{task_id}`",
        "",
        f"Карточка `{task_id}` — «{title}» — не закрывается: гейт жизни остановил её",
        "до очередного спавна. Нужен диагноз и одно действие, без человека, если возможно.",
        "",
        "## Замеры (с последней пересборки)",
        "",
        f"- прогонов: **{stats['runs']}** (порог {RUNS_LIMIT})",
        f"- остановов по бюджету итераций: **{stats['budget_stops']}** (порог {BUDGET_STOPS_LIMIT})",
        f"- возвратов из ревью: **{stats['review_returns']}** (порог {REVIEW_RETURNS_LIMIT})",
        f"- снятий оператором: {stats['reclaimed']}",
        f"- смертей по квоте провайдера (не попытки): {int(stats.get('rate_limited') or 0)}",
        f"- машинных часов (сумма длительностей прогонов): "
        f"**{int(stats.get('machine_seconds') or 0) / 3600.0:.1f}** "
        f"(порог {analysis_settings().card_max_machine_hours:g})",
        f"- кругов разбора до этого: {stats.get('analysis_rounds', 0)}",
        f"- причина срабатывания: {reason}",
        "",
        "## Контекст карточки",
        "",
        f"- исполнитель: `{assignee}`",
    ]
    last = stats.get("last_run")
    if last is not None:
        error = (last["error"] or "").strip().replace("\n", " ")[:300]
        lines.append(f"- последний outcome: `{last['outcome'] or '—'}`")
        lines.append(f"- последняя ошибка (300 симв.): {error or '—'}")
    else:
        lines.append("- последний outcome: — (прогонов с последней пересборки нет)")
    lines += [
        f"- протокол разбора (обязателен): `{PROTOCOL_REFERENCE}`",
        "",
    ]
    if split_required:
        lines += [
            "## Предписание: деление по шву",
            "",
            "Порог машинного времени пройден, то есть карточка объёмнее, чем один круг.",
            "Решение — разделить её по шву на 2–3 карточки-ребёнка, у каждой свой выход и",
            "свои критерии; родитель (эта застрявшая карточка) продолжает жить как",
            "сводящая, а не как исполнитель. Разбор не выполняет работу исполнителя.",
            "",
        ]
    lines += [
        "## Обязательный выход",
        "",
        "Комментарий в застрявшую карточку из пяти строк:",
        "```",
        "РАЗБОР: диагноз <A1..A5>",
        "ПРИЧИНА: <одна строка с наблюдаемым признаком>",
        "РЕШЕНИЕ: <что сделано с карточкой>",
        "ИСПОЛНИТЕЛЬ: <профиль и что именно от него требуется>",
        "ПРОВЕРКА: <как будет видно, что это сработало>",
        "```",
        "Затем закрой СВОЮ карточку-разбор с тем же текстом в summary. Область прав этой",
        "карточки-разбора — своя карточка + ровно связанная застрявшая (её id в событии",
        "`analysis_of`); поступай с ней доступными действиями. Решение исполняет исполнитель",
        "застрявшей карточки (правка тела, смена исполнителя, деление — его действия);",
        "застрявшая вернётся в работу, как только эта карточка будет закрыта. Работу исполнителя",
        "не выполнять, новых карточек верхнего уровня не создавать.",
        "",
        f"<sub>гейт жизни карточки, снимок {now}</sub>" if now else "",
    ]
    return "\n".join(line for line in lines if line is not None)


def _card_assignee(conn: sqlite3.Connection, task_id: str) -> str:
    row = conn.execute("SELECT assignee FROM tasks WHERE id = ?", (task_id,)).fetchone()
    value = row["assignee"] if row is not None else None
    return value if isinstance(value, str) else ""


def open_analysis_parent(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """The id of an analysis card still gating ``task_id``, or None.

    A card already waiting behind an open разбор must not be routed a second time: its
    gate re-fires on every tick until the analysis closes, and each re-fire would spawn
    another analysis card for the same offence (measured before the guard: a card in
    ``todo`` accumulated one analysis card per dispatcher tick).
    """
    row = conn.execute(
        "SELECT p.id FROM task_links l JOIN tasks p ON p.id = l.parent_id "
        "WHERE l.child_id = ? AND p.status NOT IN ('done', 'archived') "
        "  AND EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = p.id "
        "              AND e.kind = 'analysis_of') "
        "ORDER BY p.created_at DESC, p.id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return row["id"] if row is not None else None


def _record_analysis(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    reason: str,
    stats: dict,
    assignee: str,
    author: str,
) -> str:
    """Create the analysis card, re-point the stuck card at it, return the new id.

    Everything happens under one write transaction (``create_task`` nests itself under a
    savepoint), so a failure leaves neither a half-linked card nor a stuck card in a lane
    whose gate just fired.
    """
    from hermes_cli.kanban_db import _append_event, _link, create_task, write_txn

    settings = analysis_settings()
    title_row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
    card_title = (title_row["title"] if title_row else "") or ""
    stats = dict(stats)
    stats["last_run"] = _last_run(conn, task_id)
    body = analysis_body(
        task_id,
        title=card_title,
        assignee=assignee,
        stats=stats,
        reason=reason,
        split_required=machine_hours_tripped(stats, settings.card_max_machine_hours),
    )
    analysis_card = create_task(
        conn,
        title=f"Разбор застрявшей карточки {task_id}: «{card_title[:80]}»",
        body=body,
        assignee=settings.profile,
        created_by=author,
        creator_task_id=task_id,
        priority=ANALYSIS_PRIORITY,
        max_runtime_seconds=settings.max_runtime_seconds,
        # A разбор reads the board and edits its cards; it writes no code, so it must not
        # claim a worktree (and must not inherit a project's one).
        workspace_kind="scratch",
    )
    # The analysis card is the PARENT: closing it is what promotes the stuck card back.
    _link(conn, analysis_card, task_id)
    cur = conn.execute(
        "UPDATE tasks SET status = 'todo' "
        "WHERE id = ? AND status IN ('ready', 'todo') AND current_run_id IS NULL",
        (task_id,),
    )
    if cur.rowcount != 1:
        # The stuck card moved under us (someone claimed it). The analysis card is a
        # real, unlinked card at this point — keep the board consistent by parking it
        # rather than deleting work the dispatcher may already have picked up.
        raise RuntimeError(f"card {task_id} left the lane while routing to analysis")
    _append_event(
        conn, task_id, "routed_to_analysis",
        {"reason": reason, "stats": {k: v for k, v in stats.items() if k != "last_run"},
         "analysis_card": analysis_card},
    )
    _append_event(
        conn, analysis_card, "analysis_of",
        {"analysis_of": task_id, "reason": reason,
         "runs": stats["runs"], "budget_stops": stats["budget_stops"],
         "review_returns": stats["review_returns"],
         "rate_limited": int(stats.get("rate_limited") or 0),
         "machine_seconds": int(stats.get("machine_seconds") or 0)},
    )
    return analysis_card


def escalate_if_stuck(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    author: str = "lifetime-gate",
    assignee: Optional[str] = None,
) -> Optional[Escalation]:
    """Route an over-attempted card to analysis (or ``triage`` when rounds are spent).

    Called from the dispatch lane before the claim, so the card stops occupying a spawn
    slot without producing a worker. Fail-open on any internal error: a bookkeeping bug
    must not take the board down.
    """
    try:
        settings = analysis_settings()
        stats = lifetime_stats(conn, task_id)
        reason = escalation_reason(stats, card_max_machine_hours=settings.card_max_machine_hours)
        if reason is None:
            return None
        if not isinstance(assignee, str) or not assignee:
            assignee = _card_assignee(conn, task_id)

        # A card already waiting behind an open разбор has nothing left to do this tick:
        # it sits in ``todo`` and the parent's completion is what reactivates it. Without
        # this the gate would create one analysis card per tick for the same offence.
        if open_analysis_parent(conn, task_id) is not None:
            return None

        # Глубина 1: a карточка-разбор is a leaf in the разбор graph and must never get a
        # child разбор of its own. The 10.12 incident shows what depth costs: ``t_536a5c73``
        # → ``t_642fd0cc`` → ``t_636066cc``, a fresh full run at every level under provider
        # load, each answering "external blocker". The card stays in its lane; only its own
        # rounds counter (``max_rounds``) may later send it to a human.
        if _is_analysis_card(conn, task_id):
            _note_skipped(conn, task_id, "analysis_card", author, reason)
            return None

        # Пропуск при отказе провайдера: the card's most recent run died on the provider /
        # transport (quota, a lost worker, a host refusal). Opening a разбор now would only
        # grant it the same wall — the card returns to the queue and its attempt counters are
        # untouched, so the refusal does not consume a budget. The reason travels in the
        # ``analysis_skipped`` event (routed again once the provider recovers).
        if _last_run_is_provider_refusal(conn, task_id):
            _note_skipped(conn, task_id, "provider_refusal", author, reason)
            return None

        rounds = int(stats.get("analysis_rounds") or 0)
        if rounds >= settings.max_rounds:
            return _send_to_triage(conn, task_id, stats, reason, rounds, author)

        # No evidence has changed since the last разбор: closing the analysis card
        # promotes the stuck card back to ``ready`` without a single new run, and the
        # gate would fire again on the same counters, burning a round on a duplicate
        # разбор (t_b7c09bc2: routed @1798253536, analysis closed, routed again
        # @1798254467 with 0 new runs). A fresh analysis round needs at least one
        # non-technical executor run after the previous ``routed_to_analysis``; the card
        # is then spawned normally and its next attempt is what the gate measures.
        if int(stats.get("analysis_routed_at") or 0) > 0 and int(stats.get("runs_after_analysis") or 0) == 0:
            _note_skipped(conn, task_id, "no_new_run", author, reason)
            return None

        from hermes_cli.kanban_db import write_txn

        with write_txn(conn):
            analysis_card = _record_analysis(
                conn, task_id, reason=reason, stats=stats, assignee=assignee, author=author,
            )
        _note_analysis(conn, task_id, stats, reason, analysis_card, author)
        return Escalation(kind="analysis", reason=reason, analysis_card=analysis_card)
    except Exception:  # health: allow BLE001 -- fail-open is the contract
        logger.exception("card lifetime gate failed open for %s", task_id)
        return None


def _note_analysis(
    conn: sqlite3.Connection, task_id: str, stats: dict, reason: str, analysis_card: str,
    author: str,
) -> None:
    """One comment per analysis round on the stuck card, naming the card that decides."""
    from hermes_cli.kanban_db import add_comment

    body = (
        f"{ANALYSIS_COMMENT_TAG} карточка передана на разбор `{analysis_card}` (профиль "
        f"`{analysis_settings().profile}`) и ждёт его закрытия.\n"
        "\n"
        f"- {reason}\n"
        f"- прогонов: {stats['runs']}, остановов по бюджету: {stats['budget_stops']}, "
        f"возвратов из ревью: {stats['review_returns']}, "
        f"машинных часов: {int(stats.get('machine_seconds') or 0) / 3600.0:.1f}\n"
        f"- кругов разбора: {stats.get('analysis_rounds', 0)} → "
        f"{int(stats.get('analysis_rounds', 0)) + 1} из "
        f"{analysis_settings().max_rounds}\n"
        "\n"
        "Человек не требуется: по закрытии карточки-разбора эта карточка вернётся в работу."
    )
    already = conn.execute(
        "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1",
        (task_id, f"%{ANALYSIS_COMMENT_TAG}%`{analysis_card}`%"),
    ).fetchone()
    if already is None:
        add_comment(conn, task_id, author, body)


def _send_to_triage(
    conn: sqlite3.Connection, task_id: str, stats: dict, reason: str, rounds: int, author: str,
) -> Optional[Escalation]:
    """The analysis budget is spent: park the card for a human, once."""
    from hermes_cli.kanban_db import _append_event, add_comment, write_txn

    with write_txn(conn):
        cur = conn.execute(
            "UPDATE tasks SET status = 'triage' "
            "WHERE id = ? AND status IN ('ready', 'todo') AND current_run_id IS NULL",
            (task_id,),
        )
        if cur.rowcount != 1:
            return None
        _append_event(conn, task_id, "sent_to_triage",
                      {"reason": reason, "analysis_limit_reached": rounds, **stats})
    body = _triage_comment_body(stats, reason, rounds)
    if conn.execute(
        "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1",
        (task_id, COMMENT_TAG + "%"),
    ).fetchone() is None:
        add_comment(conn, task_id, author, body)
    return Escalation(kind="triage", reason=reason)


__all__ = [
    "ANALYSIS_COMMENT_TAG",
    "ANALYSIS_MAX_ROUNDS",
    "ANALYSIS_MAX_RUNTIME_SECONDS",
    "ANALYSIS_PRIORITY",
    "ANALYSIS_PROFILE",
    "BUDGET_STOPS_LIMIT",
    "CARD_MAX_MACHINE_HOURS",
    "COMMENT_TAG",
    "REVIEW_RETURNS_LIMIT",
    "RUNS_LIMIT",
    "AnalysisSettings",
    "Escalation",
    "analysis_body",
    "analysis_settings",
    "escalate_if_stuck",
    "escalation_reason",
    "lifetime_stats",
    "machine_hours_tripped",
]

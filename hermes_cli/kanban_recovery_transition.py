"""Flag-gated bridge: the standard recovery entry runs ``block_triage.run_transition``.

Behind ``kanban.recovery_transition`` (default off) so the live board keeps the
committed ``recovery_decision`` behaviour until the operator turns it on. When on,
``hermes kanban unblock TASK --recover-block EVENT_ID`` builds the episode/board
from the board itself, calls ``run_transition`` and persists one decision row per
evaluation in ``task_events`` (``kind='recovery_decision'``). Only the model's
claim-class actions mutate the card (via ``kb.unblock_task``); every other action
leaves card state untouched.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Optional

from block_triage import recover
from block_triage.diagnose import Board, Episode, diagnose

# Model actions that mean "the card may be released for a new attempt".
_RELEASE_ACTIONS = frozenset({"claim", "clarify", "retry_assignee", "probe"})
# Model actions that already ran and are durable in the decision log.
_MARKED_ACTIONS = frozenset({"claim", "clarify", "probe", "interne_work", "retry_assignee"})


def enabled() -> bool:
    """``kanban.recovery_transition``; read-only, default off."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = (load_config_readonly() or {}).get("kanban") or {}
        return bool(cfg.get("recovery_transition", False))
    except Exception:  # health: allow BLE001 -- unreadable config must keep the default path
        return False


def _decision_rows(conn: sqlite3.Connection, task_id: Optional[str] = None) -> list[dict]:
    """Persisted decision rows (all cards, or one) in chronological order."""
    if task_id is None:
        rows = conn.execute(
            "SELECT payload FROM task_events WHERE kind = 'recovery_decision' ORDER BY id ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'recovery_decision' "
            "ORDER BY id ASC", (task_id,),
        ).fetchall()
    out = []
    for row in rows:
        try:
            out.append(json.loads(row[0] or "{}"))
        except (TypeError, ValueError):
            continue
    return out


def _episode_from_row(row: dict, fallback_task: str) -> Episode:
    return Episode(
        task_id=row.get("card") or fallback_task,
        kind=row.get("kind") or "transient",
        reason=row.get("reason") or "",
        area=row.get("area") or "unclassified",
        evidence_locator=row.get("evidence_locator") or "",
        input_version=row.get("input_version") or "",
        assignee=row.get("assignee"),
    )


def _board_from_db(conn: sqlite3.Connection, task_id: str, evidence: Optional[str],
                   history_rows: list[dict]) -> Board:
    from hermes_cli import kanban_db as kb

    # An operator's --repair-evidence is the one admitted source locator for this
    # evaluation; without it the episode has "нет источника" and the model either
    # asks the owner once (АВ-4) or records a clarification (АВ-1).
    sources = {evidence} if evidence else set()
    routes = set(kb.list_profiles_on_disk())
    parents = {}
    rows = conn.execute(
        "SELECT t.id, t.status FROM tasks t JOIN task_links l ON l.parent_id = t.id "
        "WHERE l.child_id = ?", (task_id,),
    ).fetchall()
    if rows:
        parents[task_id] = [(r[0], r[1]) for r in rows]
    history = [
        _episode_from_row(r, task_id) for r in history_rows
        if (r.get("card") or task_id) != task_id
    ]
    return Board(sources=sources, routes=routes, parents=parents, history=history)


def _restored_log(task_rows: list[dict]) -> recover.DecisionLog:
    """DecisionLog seeded from this card's persisted decisions (idempotency across runs)."""
    from block_triage.diagnose import Verdict, diagnose as _diagnose

    log = recover.DecisionLog()
    for p in task_rows:
        ep = _episode_from_row(p, p.get("card") or "")
        verdict = _diagnose(ep, Board(sources={ep.evidence_locator},
                                      routes={p.get("assignee")} if p.get("assignee") else set()))
        action = p.get("modelled_action")
        if action in _MARKED_ACTIONS and (action not in _RELEASE_ACTIONS | {"probe"} or p.get("action") == "resumed"):
            log.mark(ep, verdict)
        if p.get("modelled_action") == "ask_owner":
            log._episode_owner_asked.add(ep.task_id)
    return log


def _input_contract_rows(conn: sqlite3.Connection, task_id: str) -> Optional[list]:
    """Contract rows for this card when the board carries the contract signal.

    The ``synthetic_input_contract`` table is created by the schema migration and
    filled only by synthetic probes; a board where it is absent (pre-migration)
    or has no row for this card has no contract signal at all, so the caller
    keeps the pre-ОС-08 parent gate. ``None`` means "no signal".
    """
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='synthetic_input_contract'"
    ).fetchone()
    if has_table is None:
        return None
    rows = conn.execute(
        "SELECT producer, path, validator, verdict, reviewer FROM synthetic_input_contract "
        "WHERE child_id = ?", (task_id,),
    ).fetchall()
    return rows or None


def _contract_input_ok(rows: list) -> bool:
    """Every declared edge's input is confirmed by a validator or an independent review."""
    from pathlib import Path

    return all(
        (path and validator == "text-valid" and Path(path).is_file()
         and Path(path).read_text() == "valid")
        or (reviewer == "independent-verified" and verdict and verdict.strip())
        for _p, path, validator, verdict, reviewer in rows
    )


def _record_needs_input(conn: sqlite3.Connection, kb, task_id: str, event_id: int,
                        parents_done: bool) -> None:
    """Journal the contract refusal and keep the card parked as ``blocked``."""
    conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (task_id,))
    kb._append_event(conn, task_id, "recovery_decision", {
        "block_event": event_id, "action": "needs_input",
        "reason": "input_not_confirmed" if parents_done else "parent_not_done",
        "detail": "вход не подтверждён" if parents_done else "незавершённый родитель"})


def recover_block_transition(
    conn: sqlite3.Connection, task_id: str, event_id: int, evidence: Optional[str],
) -> str:
    """Standard entry: evaluate the blocked event through ``run_transition``."""
    from hermes_cli import kanban_db as kb

    with kb.write_txn(conn):
        task = kb.get_task(conn, task_id)
        if task is None:
            return "unknown_task"
        task_rows = _decision_rows(conn, task_id)
        matching = [p for p in task_rows if p.get("block_event") == event_id]
        latest_block = conn.execute(
            "SELECT id, payload FROM task_events WHERE task_id = ? "
            "AND kind IN ('blocked', 'block_loop_detected', 'dependency_wait') "
            "ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if latest_block is None or latest_block[0] != event_id:
            return "stale_block"
        if task.status not in {"blocked", "todo", "triage"} and not matching:
            return "stale_block"
        payload = json.loads(latest_block[1] or "{}")
        reason = payload.get("reason") or ""
        kind = payload.get("kind")
        area = payload.get("area") or kind or "unclassified"
        # ОС-08 input contract (synthetic probes only): the gate switches on only
        # when the board carries the contract signal for this card. A board without
        # the table, or a card without a contract row, keeps the pre-ОС-08 parent
        # gate exactly as before the merge.
        contracts = _input_contract_rows(conn, task_id)
        parents_done = kb._parents_satisfied(conn, task_id)
        if contracts is None:
            parents_ok = parents_done
        else:
            parents = {row[0] for row in conn.execute(
                "SELECT parent_id FROM task_links WHERE child_id=?", (task_id,)
            )}
            producers = [row[0] for row in contracts]
            missing_contract = (not parents or set(producers) != parents
                                or len(producers) != len(parents)
                                or any(not p or (not validator and not reviewer)
                                       for p, path, validator, verdict, reviewer in contracts))
            inputs_ok = _contract_input_ok(contracts)
            if missing_contract or (parents_done and not inputs_ok):
                _record_needs_input(conn, kb, task_id, event_id, parents_done)
                return "needs_input"
            parents_ok = parents_done and inputs_ok
        episode = Episode(
            task_id=task_id, kind=kind or "transient", reason=reason, area=area,
            evidence_locator=evidence or "",
            # Stable per (cause, gate state): a same-cause repeat must be recognised
            # as ``repeat_noop`` and keep ONE incident ID in the journal (АВ-3).
            input_version=f"{recover.normalize_cause(reason)}|parents={'ok' if parents_ok else 'open'}",
            assignee=task.assignee,
        )
        board = _board_from_db(conn, task_id, evidence, _decision_rows(conn))
        verdict = diagnose(episode, board)
        queue = recover.Queue(routes=board.routes)
        card = recover.Card(id=task_id, assignee=task.assignee, parent_result_gate=parents_ok)
        queue.cards[task_id] = card
        log = _restored_log(task_rows)
        decision = recover.run_transition(
            episode, verdict, board, queue, recover.Access(actor="operator", can_act=True),
            log, real_assignee=task.assignee, caught_input=episode.input_version,
        )
        effect = _apply_effect(conn, kb, task, task_id, decision.action)
        kb._append_event(conn, task_id, "recovery_decision", {
            "episode": decision.episode, "card": task_id, "index": decision.index,
            "incident": decision.incident, "ok": decision.ok, "note": decision.note,
            "modelled_action": decision.action, "action": effect,
            "clarification": card.clarification, "clarification_ref": card.clarification_ref,
            "cause": verdict.cause, "next_step": verdict.next_step, "checks": verdict.checks,
            "kind": kind or "transient", "reason": reason, "area": area,
            "evidence_locator": episode.evidence_locator,
            "input_version": episode.input_version, "block_event": event_id,
            "evidence": kb.redact_review_value(evidence), "assignee": task.assignee,
        })
        return effect


def _apply_effect(conn: sqlite3.Connection, kb, task, task_id: str, action: str) -> str:
    """Turn a model action into the board effect plus its journal label."""
    if action not in _RELEASE_ACTIONS:
        # Refusals/skips are recorded as such; the rest leave card state alone.
        return "refused" if action in {"deny", "skip"} else "unchanged"
    if (not task.assignee or not kb._parents_satisfied(conn, task_id)
            or kb.kanban_db_sizing.gate_on_promotion(conn, task_id) is not None):
        return "gate_refused"
    if task.status in {"ready", "running", "review"}:
        # The board already released the card (e.g. the parent closed and the
        # promotion swept it): nothing to mutate, the claim is open.
        return "resumed"
    if task.status == "todo":
        ok, _ = kb.promote_task(conn, task_id, actor="operator", reason="recovery_transition")
        return "resumed" if ok else "gate_refused"
    if kb.unblock_task(conn, task_id, _recovery_txn=True):
        return "resumed"
    return "gate_refused"

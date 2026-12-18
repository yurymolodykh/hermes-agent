"""Board-backed, explicitly requested recovery of a transient block."""
from __future__ import annotations

import json
import sqlite3

from block_triage import recover


def transition_enabled() -> bool:
    """``kanban.recovery_transition`` (default off): route the entry through ``run_transition``."""
    from hermes_cli.kanban_recovery_transition import enabled
    return enabled()


def recover_block(
    conn: sqlite3.Connection, task_id: str, event_id: int, evidence: str | None,
) -> str:
    """Serialize decision, duplicate detection and normal unblock on one board."""
    from hermes_cli import kanban_db as kb

    with kb.write_txn(conn):
        events = kb.get_task(conn, task_id)
        if events is None:
            return "unknown_task"
        previous = [json.loads(row[0]) for row in conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'recovery_decision'",
            (task_id,),
        )]
        matching = [p for p in previous if p["block_event"] == event_id]
        if any(p["action"] == "resumed" for p in matching):
            return "already_recorded"
        block = conn.execute(
            "SELECT id, payload FROM task_events WHERE task_id = ? AND kind = 'blocked' "
            "ORDER BY id DESC LIMIT 1", (task_id,),
        ).fetchone()
        if events.status != "blocked" or block is None or block[0] != event_id:
            return "stale_block"
        payload = json.loads(block[1] or "{}")
        decision = recover.recovery_decision(payload.get("reason") or "", payload.get("kind"), evidence)
        action = decision["action"]
        if action == "resume":
            if (not events.assignee or not kb._parents_satisfied(conn, task_id)
                    or kb.kanban_db_sizing.gate_on_promotion(conn, task_id) is not None):
                action = "gate_refused"
            elif kb.unblock_task(conn, task_id, _recovery_txn=True):
                action = "resumed"
            else:
                action = "gate_refused"
        if any(p["action"] == action for p in matching):
            return "already_recorded" if action == "unchanged" else action
        kb._append_event(conn, task_id, "recovery_decision", {
            **decision, "block_event": event_id, "action": action,
            "evidence": kb.redact_review_value(evidence), "assignee": events.assignee,
        })
        return action

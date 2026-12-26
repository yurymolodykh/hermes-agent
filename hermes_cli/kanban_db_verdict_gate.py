"""Reviewer verdict gate: an explicit negative verdict routes the card to rework.

Extracted verbatim from ``hermes_cli/kanban_db.py`` (facade) to keep that file
under its ``FILE_LINES`` ratchet while the semantic-acceptance route landed
there. Behaviour is unchanged; ``kanban_db`` re-exports these names at its tail
so ``gateway/kanban_stamp.py`` and the tests keep importing them from the facade.

Sibling rule: this module late-imports the facade inside functions (never at
module level) because the facade imports this module at its tail.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

# Clear refusal markers that unambiguously direct a reviewer verdict toward
# rejection / rework. Scan only ever fires on a reviewer-claimed run and only
# on the verdict section, never on card body or general implementer prose.
_NEGATIVE_VERDICT_MARKERS = (
    "не принято", "не принят", "отклонено", "rejected", "verdict: rejected",
    "не засчитано", "вердикт: отказ", "возврат на доработку", "на доработку",
)
# Positive-approval markers. A refusal marker PLUS an explicit approval is a
# contradictory / ambiguous signal and never blocks a close.
_POSITIVE_VERDICT_MARKERS = (
    "принято", "принят", "approved", "accepted", "засчитано", "verdict: approved",
)
_VERDICT_FILE_HINTS = ("verdict", "вердикт")


def _is_review_claimed_active_run(conn: sqlite3.Connection, task_id: str) -> bool:
    """Whether the card is in a reviewer's active run (claimed from ``review``)."""
    from hermes_cli.kanban_db import _json_dict, _latest_event, _row_get

    row = conn.execute(
        "SELECT status, current_run_id FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    if row is None or row["status"] != "running" or row["current_run_id"] is None:
        return False
    claimed = _latest_event(conn, task_id, "claimed", row["current_run_id"])
    return _json_dict(_row_get(claimed, "payload")).get("source_status") == "review"


def classify_review_verdict(text: Optional[str]) -> str:
    """Classify a reviewer-verdict section: ``"negative" | "ambiguous" | "positive"``.

    Pure and never raising: empty/``None`` input is ``"positive"`` (no refusal
    signal). A refusal marker alone is ``"negative"``; a refusal marker that
    appears alongside an explicit approval is ``"ambiguous"`` (mixed signal that
    must never block a close).
    """
    if not text:
        return "positive"
    low = text.lower()
    has_neg = any(m in low for m in _NEGATIVE_VERDICT_MARKERS)
    if not has_neg:
        return "positive"
    # A positive marker only counts when it survives the refusal phrasing — a
    # refusal like "не принято"/"не принят"/"не засчитано" already negates the
    # embedded approval ("принят"/"засчитано"), so it is NOT an approval and must
    # not turn a pure refusal into a contradiction. Strip each negated approval
    # before checking the positive markers.
    remainder = low
    for neg in ("не принято", "не принят", "не засчитано"):
        remainder = remainder.replace(neg, " ")
    has_pos = any(m in remainder for m in _POSITIVE_VERDICT_MARKERS)
    if has_pos:
        return "ambiguous"
    return "negative"


def _verdict_file_paths(metadata: Any, conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Verdict-file paths named on the handoff (metadata) or attached to the card."""
    from hermes_cli.kanban_db import _cleaned_artifact_paths

    paths: list[str] = []
    if isinstance(metadata, dict):
        for p in _cleaned_artifact_paths(metadata):
            if any(h in os.path.basename(p).lower() for h in _VERDICT_FILE_HINTS):
                paths.append(p)
    if not paths:
        stored = conn.execute(
            "SELECT filename, stored_path FROM task_attachments WHERE task_id = ?",
            (task_id,),
        ).fetchall()
        for r in stored:
            if any(h in (r["filename"] or "").lower() for h in _VERDICT_FILE_HINTS):
                if r["stored_path"]:
                    paths.append(r["stored_path"])
    return paths


def _apply_review_verdict_gate(
    conn: sqlite3.Connection, task_id: str, *, verdict: Optional[str],
    summary: Optional[str], result: Optional[str], metadata: Optional[dict],
    expected_run_id: Optional[int],
):
    """Route a reviewer-claimed completion to rework when the verdict rejects.

    Returns a ``bool`` when the gate settled the card itself (routed to rework);
    ``None`` means run the normal completion path. Never raises and never blocks
    a close: ambiguity writes a warning event and falls through.
    """
    from hermes_cli.kanban_db import _append_event, request_changes, write_txn

    if not _is_review_claimed_active_run(conn, task_id):
        return None
    texts = [
        t for t in (verdict, summary, result)
        if isinstance(t, str) and t.strip()
    ]
    for p in _verdict_file_paths(metadata, conn, task_id):
        try:
            texts.append(Path(p).read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
    if not texts:
        return None
    cls = classify_review_verdict("\n".join(texts))
    if cls == "ambiguous":
        with write_txn(conn):
            _append_event(
                conn, task_id, "verdict_ambiguous",
                {"note": "Verdict mixes refusal and approval; closed normally."},
            )
        return None
    if cls == "negative":
        reason = _first_nonblank(verdict, summary, result) or "Вердикт ревьюера: результат не принят."
        ok, _detail = request_changes(
            conn, task_id, reason=reason, expected_run_id=expected_run_id,
        )
        return bool(ok)
    return None


def _first_nonblank(*values: Any) -> Optional[str]:
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


__all__ = [
    "_NEGATIVE_VERDICT_MARKERS",
    "_POSITIVE_VERDICT_MARKERS",
    "_VERDICT_FILE_HINTS",
    "_apply_review_verdict_gate",
    "_first_nonblank",
    "_is_review_claimed_active_run",
    "_verdict_file_paths",
    "classify_review_verdict",
]

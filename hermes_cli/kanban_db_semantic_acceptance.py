"""kanban_db_semantic_acceptance — маршрут содержательной приёмки на доске.

Содержательная приёмка — отдельная карточка с маркером `СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА`
(`semantic_acceptance.MARKER`): она читает замороженную поставку и выпускает
файл вердикта `VERDICT-*.md` (§3 спецификации). Исход вердикта решает, что
происходит с карточкой приёмки при завершении (`complete_task`):

* `CONTENT_ACCEPTED` / `WITHDRAWN` — приёмка закрыта, обычный путь завершения;
* `RETURNED` (технически исправный, но неполный результат; дефект в блокирующем
  классе; открытый `conflict`/`needs_source`; непроверенные цитаты) — карточка
  НЕ закрывается как `done`: она уходит на возврат (`request_changes`, когда
  приёмка идёт из `review`) либо останавливается в `blocked` с названным
  перечнем дефектов;
* `INPUT_NOT_READY` (нет заморозки, `sha256`, независимого приёмщика или PASS
  технической приёмки) — карточка блокируется с названным условием (`[!]`),
  вердикт не выпускается;
* `STALE_REVISION` (файл-предмет изменился после вердикта; повторная проверка
  относится к другой редакции) — возврат: нужен новый `sha256` и новое
  замораживание.

Состояние контура — событие `semantic_acceptance` в `task_events` + файл вердикта;
колонки доски (`kanban_workflow.py`) не меняются (§10 п.1).

Модуль — sibling `kanban_db` (facade): `kanban_db` импортирует отсюда
`_apply_semantic_acceptance_gate`; обратные ссылки берутся внутри функций.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional

from hermes_cli import semantic_acceptance as sa


def _verdict_texts(metadata: Any, conn: sqlite3.Connection, task_id: str) -> list[str]:
    """Тексты вердикта карточки приёмки: файлы из artifacts и вложения карточки."""
    texts: list[str] = []
    attachments = conn.execute(
        "SELECT filename, stored_path FROM task_attachments WHERE task_id = ?", (task_id,),
    ).fetchall()
    for path in sa.verdict_text_paths(
        metadata, [(r["filename"], r["stored_path"]) for r in attachments],
    ):
        text = sa.read_verdict(path)
        if text:
            texts.append(text)
    return texts


def _blocked_reason(outcome: str, blockers: list[str]) -> str:
    head = {
        sa.OUTCOME_RETURNED: "Содержательная приёмка: НЕ ПРИНЯТО —",
        sa.OUTCOME_NOT_READY: "Содержательная приёмка: ВХОД НЕ ГОТОВ —",
        sa.OUTCOME_STALE: "Содержательная приёмка: РЕДАКЦИЯ УСТАРЕЛА —",
    }.get(outcome, "Содержательная приёмка: —")
    return head + "\n" + "\n".join(f"— {b}" for b in blockers)


def _apply_semantic_acceptance_gate(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    verdict: Optional[str],
    summary: Optional[str],
    result: Optional[str],
    metadata: Optional[dict],
    expected_run_id: Optional[int],
) -> Optional[bool]:
    """Решить судьбу карточки содержательной приёмки по её вердикту.

    Возвращает ``True``/``False``, когда гейт сам закрыл вопрос (возврат на
    доработку / остановка), и ``None``, когда карточка идёт обычным путём
    завершения. Карточка без маркера `СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА` не затрагивается.
    """
    from hermes_cli.kanban_db import (
        _append_event, _canonical_assignee, _json_dict, block_task,
        request_changes, write_txn,
    )

    row = conn.execute(
        "SELECT body, status, assignee FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    if row is None or not sa.is_semantic_card(row["body"]):
        return None
    body = row["body"] or ""
    declared_subject = sa.declared_subject(body)

    texts = _verdict_texts(metadata, conn, task_id)
    if not texts:
        # Вердикт мог прийти прозой хендоффа (verdict/summary/result).
        prose = [t for t in (verdict, summary, result) if isinstance(t, str) and t.strip()]
        if prose:
            texts = ["\n".join(prose)]

    previous = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'semantic_acceptance' "
        "ORDER BY id DESC LIMIT 1", (task_id,),
    ).fetchone()
    fixed_sha = _json_dict(previous["payload"]).get("sha256") if previous is not None else None

    if not texts:
        # Приёмка завершается, не выпустив вердикта: ни PASS, ни RETURNED — вход не готов.
        blockers = ["файл вердикта VERDICT-*.md не передан в артефактах завершения"]
        with write_txn(conn):
            _append_event(conn, task_id, "semantic_acceptance", {
                "outcome": sa.OUTCOME_NOT_READY, "blockers": blockers,
                "subject": declared_subject, "settled": False,
            })
        return block_task(conn, task_id, reason=_blocked_reason(sa.OUTCOME_NOT_READY, blockers),
                          kind="needs_input", expected_run_id=expected_run_id)

    parsed = sa.check_verdict(
        "\n".join(texts),
        subject_path=declared_subject or None,
        expected_sha256=fixed_sha,
    )

    with write_txn(conn):
        _append_event(conn, task_id, "semantic_acceptance", {
            "outcome": parsed.outcome,
            "sha256": parsed.sha256,
            "subject": parsed.subject or declared_subject,
            "acceptor": _canonical_assignee(parsed.acceptor),
            "author": parsed.author,
            "blockers": parsed.blockers,
            "defects": parsed.defects,
            "classes": parsed.classes,
            "settled": parsed.settled,
        })

    if parsed.outcome in (sa.OUTCOME_ACCEPTED, sa.OUTCOME_WITHDRAWN):
        return None  # обычное завершение карточки приёмки

    reason = _blocked_reason(parsed.outcome, parsed.blockers)

    if parsed.outcome != sa.OUTCOME_NOT_READY:
        # RETURNED / STALE_REVISION: приёмка не закрывается как done. Когда она
        # идёт из review — штатный возврат исполнителю; отдельная карточка
        # приёмки останавливается с названным перечнем дефектов.
        ok, _detail = request_changes(
            conn, task_id, reason=reason, expected_run_id=expected_run_id,
        )
        if ok:
            return True

    return block_task(conn, task_id, reason=reason, kind="needs_input",
                      expected_run_id=expected_run_id)


__all__ = ["_apply_semantic_acceptance_gate"]

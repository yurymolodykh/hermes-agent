"""Гейт «объявленный ВЫХОД не потерян» в ``complete_task`` (t_6ffd488e).

Карточка, объявляющая в теле ``ВЫХОД: /абсолютный/путь``, обещает этот файл
как результат поставки. Закрытие без передачи пути в артефактах завершения
теряло результат молча (t_7a38d454: completed-событие без artifacts, а файл
вердикта лежал на диске). Гейт отклоняет такое закрытие с понятной ошибкой;
карточка остаётся в рабочем статусе и повторима.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def conn(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as c:
        yield c


def _running_task(conn, body: str) -> str:
    tid = kb.create_task(conn, title="deliverable card", body=body, assignee="coder")
    assert kb.claim_task(conn, tid, claimer=kb._claimer_id()) is not None
    return tid


def _event_kinds(conn, tid: str) -> list[str]:
    return [
        r["kind"]
        for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ? ORDER BY id", (tid,)
        ).fetchall()
    ]


def test_declared_output_missing_blocks_completion(conn, tmp_path):
    """(а) ВЫХОД объявлен, файл есть, artifacts пусты → отказ, путь в ошибке."""
    report = tmp_path / "report.md"
    report.write_text("вердикт\n")
    tid = _running_task(conn, f"## Цель\nсобрать отчёт\nВЫХОД: {report}")
    with pytest.raises(kb.DeclaredOutputMissingError) as excinfo:
        kb.complete_task(conn, tid, summary="готово, отчёт в теле сообщения")
    message = str(excinfo.value)
    assert str(report) in message
    assert "не передан в артефактах завершения" in message
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["status"] == "running"  # карточка осталась в рабочем статусе
    kinds = _event_kinds(conn, tid)
    assert "completion_blocked_declared_output" in kinds
    assert "completed" not in kinds


def test_declared_output_passed_completes(conn, tmp_path):
    """(б) тот же путь передан в artifacts → завершено."""
    report = tmp_path / "report.md"
    report.write_text("вердикт\n")
    tid = _running_task(conn, f"ВЫХОД: {report}")
    assert kb.complete_task(
        conn, tid, summary="готово", metadata={"artifacts": [str(report)]},
    ) is True
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()["status"] == "done"


def test_declared_output_missing_file_does_not_gate(conn, tmp_path):
    """(в) ВЫХОД указывает на несуществующий файл → завершено без гейта."""
    tid = _running_task(conn, f"ВЫХОД: {tmp_path / 'never-written.md'}")
    assert kb.complete_task(conn, tid, summary="файл не создавался") is True
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()["status"] == "done"


def test_prose_output_line_does_not_gate(conn):
    """(г) ВЫХОД без абсолютного пути → завершено без гейта."""
    tid = _running_task(
        conn, "ВЫХОД: вердикт в итоговом сообщении (таблица «критерий → доказательство»)."
    )
    assert kb.complete_task(conn, tid, summary="вердикт в summary") is True
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()["status"] == "done"


def test_relative_output_path_does_not_gate(conn, tmp_path, monkeypatch):
    """Относительный путь не гейтится, даже если файл есть в cwd."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "report.md").write_text("x\n")
    tid = _running_task(conn, "ВЫХОД: report.md")
    assert kb.complete_task(conn, tid, summary="относительный путь") is True


def test_declared_output_with_prose_suffix_still_gates(conn, tmp_path):
    """«ВЫХОД: /path — пояснение» гейтится по пути до пояснения."""
    report = tmp_path / "report.md"
    report.write_text("x\n")
    tid = _running_task(conn, f"ВЫХОД: {report} — итоговый отчёт")
    with pytest.raises(kb.DeclaredOutputMissingError):
        kb.complete_task(conn, tid, summary="готово")
    assert kb.complete_task(
        conn, tid, summary="готово", metadata={"artifacts": [str(report)]},
    ) is True


def test_soft_finish_close_is_not_blocked(conn, tmp_path):
    """Принудительное закрытие по мягкому порогу не блокируется: воркера нет."""
    report = tmp_path / "report.md"
    report.write_text("x\n")
    tid = _running_task(conn, f"ВЫХОД: {report}")
    assert kb.complete_task(
        conn, tid, summary="бюджет исчерпан",
        metadata={"soft_finish_forced": True, "forced_close_reason": "soft_finish_grace_expired"},
    ) is True


def test_force_operator_override_is_not_blocked(conn, tmp_path):
    """Явный обход оператора (force=True) не блокируется."""
    report = tmp_path / "report.md"
    report.write_text("x\n")
    tid = _running_task(conn, f"ВЫХОД: {report}")
    assert kb.complete_task(conn, tid, summary="закрыто оператором", force=True) is True

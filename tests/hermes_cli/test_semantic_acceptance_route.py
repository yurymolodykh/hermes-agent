"""Отдельный маршрут содержательной приёмки (t_e0bae0ed).

Спецификация: `analysis/semantic-acceptance-spec.md` (§3 форма вердикта и три
исхода, §4 классы СД-1…СД-8, §6 переходы, §10 контракт внедрения п.4).

Три обязательных сценария карточки — каждый тестом:
1. технически исправный, но НЕПОЛНЫЙ результат → содержательный возврат (RETURNED);
2. полный результат с проверенными выводами → содержательный PASS (CONTENT_ACCEPTED);
3. повторная проверка относится к зафиксированной редакции: файл изменился после
   вердикта → проверка отказывает и требует нового sha256 (STALE_REVISION).

Плюс маршрут на доске: карточка `СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА` при RETURNED не
закрывается как `done`.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import semantic_acceptance as sa

MARKER = "СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА: <предмет>\n"


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


def _verdict(
    sha: str,
    *,
    req_status: str = "выполнено",
    c1: str = "чисто",
    defects: bool = False,
    итог: str = "принято",
    acceptor: str = "09-independent-reviewer",
    author: str = "03-software-engineer",
    tech: str = "PASS",
    quotes: str = "0 из 0",
) -> str:
    """Вердикт формы §3; значения по умолчанию — «принято по всем классам»."""
    defects_block = ""
    if defects:
        defects_block = (
            "## Реестр дефектов\n\n"
            "| Класс | Цитата | Команда проверки | Источник нормы | Следствие | Исправление |\n"
            "|---|---|---|---|---|---|\n"
            "| СД-1 | «Т-3 тесты» | `grep -c 'def test'` → 0 | §10 п.4 | тесты не написаны | "
            "добавить три сценария |\n\n"
        )
    return (
        "# VERDICT-<предмет>\n\n"
        f"Предмет: /abs/delivery.md   sha256: {sha}   редакция: 1 (заморожена 27.12.2026)\n"
        f"Приёмщик: {acceptor}   Автор результата: {author}\n"
        f"Техническая приёмка: {tech}\n\n"
        "## Таблица 1 — покрытие требований\n\n"
        "| Требование | Статус | Локатор |\n|---|---|---|\n"
        "| Т-1 маршрут приёмки | выполнено | kanban_db_semantic_acceptance.py |\n"
        f"| Т-2 три исхода | {req_status} | — |\n\n"
        "## Таблица 2 — классы СД\n\n"
        "| Класс | Статус |\n|---|---|\n"
        f"| СД-1 | {c1} |\n"
        "| СД-2 | чисто |\n| СД-3 | чисто |\n| СД-4 | чисто |\n| СД-5 | чисто |\n"
        "| СД-6 | не применимо: код |\n| СД-7 | не применимо: один источник |\n| СД-8 | чисто |\n\n"
        + defects_block
        + f"Проверено цитат: {quotes}\n\n"
        f"Итог: {итог}\n"
    )


# --- сценарий 1: технически исправный, но неполный → RETURNED -----------------


def test_incomplete_but_technically_valid_result_is_returned():
    """Требование заказа без покрытия (СД-1) — возврат, а не CONTENT_ACCEPTED."""
    sha = "a" * 64
    text = _verdict(sha, req_status="не выполнено", c1="дефект",
                    defects=True, итог="не принято", quotes="1 из 1")
    v = sa.check_verdict(text)
    assert v.outcome == sa.OUTCOME_RETURNED
    assert any("СД-1" in b for b in v.blockers)
    assert v.outcome != sa.OUTCOME_ACCEPTED


def test_partial_coverage_is_returned_as_sd2():
    """След есть, но покрыт частично — СД-2 тоже блокирующий."""
    v = sa.check_verdict(_verdict("b" * 64, req_status="частично выполнено"))
    assert v.outcome == sa.OUTCOME_RETURNED
    assert any("СД-2" in b for b in v.blockers)


# --- сценарий 2: полный результат с проверенными выводами → PASS -------------


def test_complete_result_with_verified_findings_is_accepted():
    v = sa.check_verdict(_verdict("c" * 64))
    assert v.outcome == sa.OUTCOME_ACCEPTED
    assert v.blockers == []
    assert v.sha256 == "c" * 64
    assert v.acceptor == "09-independent-reviewer"
    assert v.author == "03-software-engineer"


# --- сценарий 3: повторная проверка только по зафиксированной редакции -------


def test_recheck_of_changed_file_refuses_and_requires_new_sha(tmp_path):
    subject = tmp_path / "delivery.md"
    subject.write_text("редакция 1\n", encoding="utf-8")
    sha1 = hashlib.sha256(subject.read_bytes()).hexdigest()

    # Первая проверка по зафиксированной редакции — принята.
    assert sa.check_verdict(_verdict(sha1), subject_path=subject).outcome == sa.OUTCOME_ACCEPTED

    # Файл изменился после вердикта: тот же вердикт больше не годится.
    subject.write_text("редакция 2\n", encoding="utf-8")
    v = sa.check_verdict(_verdict(sha1), subject_path=subject)
    assert v.outcome == sa.OUTCOME_STALE
    assert any("sha256" in b for b in v.blockers)


def test_recheck_against_other_fixed_revision_is_stale():
    v = sa.check_verdict(_verdict("d" * 64), expected_sha256="e" * 64)
    assert v.outcome == sa.OUTCOME_STALE


# --- инварианты отрицания: «не принято» не читается как «принято» -----------


def test_negated_outcome_and_status_are_not_read_as_approval():
    assert sa._classify_outcome("не принято") == sa.OUTCOME_RETURNED
    assert sa._classify_outcome("не принят") == sa.OUTCOME_RETURNED
    assert sa._classify_outcome("принято") == sa.OUTCOME_ACCEPTED
    assert sa._normalize_status("не выполнено") == "missing"
    assert sa._normalize_status("частично выполнено") == "partial"
    assert sa._normalize_status("выполнено") == "done"


# --- вход не готов: нет заморозки / независимости / PASS техприёмки ----------


def test_entry_gate_blocks_when_acceptor_is_the_author():
    v = sa.check_verdict(_verdict("f" * 64, acceptor="03-software-engineer",
                                  author="03-software-engineer"))
    assert v.outcome == sa.OUTCOME_NOT_READY
    assert v.settled is False
    assert any("независимость" in b for b in v.blockers)


def test_entry_gate_blocks_without_frozen_revision_marker():
    text = _verdict("1" * 64).replace("(заморожена 27.12.2026)", "")
    v = sa.check_verdict(text)
    assert v.outcome == sa.OUTCOME_NOT_READY
    assert any("заморозк" in b for b in v.blockers)


def test_entry_gate_blocks_without_technical_pass():
    v = sa.check_verdict(_verdict("2" * 64, tech="FAIL"))
    assert v.outcome == sa.OUTCOME_NOT_READY
    assert any("техническая приёмка" in b for b in v.blockers)


# --- маршрут на доске: карточка СОДЕРЖАТЕЛЬНАЯ-ПРИЁМКА ----------------------


def _semantic_card(conn, subject: Path, sha: str) -> tuple[str, int]:
    # Класс объявлен: карточка приёмки без строки КЛАСС-КАРТОЧКИ не создаётся
    # (t_3b6b17af, гейт конвейера постановки).
    body = (
        "КЛАСС-КАРТОЧКИ: acceptance\n"
        + MARKER.replace("<предмет>", str(subject))
        + f"ПРЕДМЕТ: {subject}\n\n## Что сделать\nСодержательная приёмка поставки.\n"
    )
    tid = kb.create_task(conn, title="содержательная приёмка", assignee="09-independent-reviewer",
                         body=body)
    claim = kb.claim_task(conn, tid, claimer="09-independent-reviewer:test")
    assert claim is not None
    return tid, claim.current_run_id


def _verdict_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "VERDICT-delivery.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_board_returned_verdict_does_not_close_card(kanban_home, tmp_path):
    """Вердикт «не принято» на карточке приёмки не даёт `done`."""
    conn = kbc.connect()
    try:
        subject = tmp_path / "delivery.md"
        subject.write_text("редакция 1\n", encoding="utf-8")
        sha = hashlib.sha256(subject.read_bytes()).hexdigest()
        tid, run_id = _semantic_card(conn, subject, sha)
        vf = _verdict_file(tmp_path, _verdict(sha, req_status="не выполнено", c1="дефект",
                                              defects=True, итог="не принято", quotes="1 из 1"))
        ok = kb.complete_task(conn, tid, summary="приёмка завершена, вердикт во вложении",
                              metadata={"artifacts": [str(vf)]}, expected_run_id=run_id)
        assert ok is True
        assert kb.get_task(conn, tid).status != "done"
        events = conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'semantic_acceptance' "
            "ORDER BY id DESC LIMIT 1", (tid,),
        ).fetchone()
        assert events is not None
        assert sa.OUTCOME_RETURNED in events["payload"]
    finally:
        conn.close()


def test_board_accepted_verdict_closes_card(kanban_home, tmp_path):
    conn = kbc.connect()
    try:
        subject = tmp_path / "delivery.md"
        subject.write_text("редакция 1\n", encoding="utf-8")
        sha = hashlib.sha256(subject.read_bytes()).hexdigest()
        tid, run_id = _semantic_card(conn, subject, sha)
        vf = _verdict_file(tmp_path, _verdict(sha))
        ok = kb.complete_task(conn, tid, summary="приёмка пройдена: вердикт принят",
                              metadata={"artifacts": [str(vf)]}, expected_run_id=run_id)
        assert ok is True
        assert kb.get_task(conn, tid).status == "done"
    finally:
        conn.close()


def test_board_review_claimed_return_records_semantic_event_and_returns_to_implementer(
    kanban_home, tmp_path
):
    """Review-claimed приёмка: событие `semantic_acceptance` пишется ДО review-гейта,
    а возврат идёт исполнителю (`changes_requested`), а не теряется в review-гейте."""
    conn = kbc.connect()
    try:
        subject = tmp_path / "delivery.md"
        subject.write_text("редакция 1\n", encoding="utf-8")
        sha = hashlib.sha256(subject.read_bytes()).hexdigest()
        body = (
            MARKER.replace("<предмет>", str(subject))
            + f"ПРЕДМЕТ: {subject}\n\n## Что сделать\nСодержательная приёмка поставки.\n"
        )
        tid = kb.create_task(conn, title="приёмка из review", assignee="03-software-engineer",
                             body=body)
        claim = kb.claim_task(conn, tid, claimer="03-software-engineer:test")
        assert kb.request_review(conn, tid, summary="на приёмку",
                                 metadata={"artifacts": [str(subject)]},
                                 reviewer="09-independent-reviewer",
                                 expected_run_id=claim.current_run_id)
        review_run = kb.claim_review_task(conn, tid, claimer="09-independent-reviewer:test")
        assert review_run is not None
        vf = _verdict_file(tmp_path, _verdict(sha, req_status="не выполнено", c1="дефект",
                                              defects=True, итог="не принято", quotes="1 из 1"))
        ok = kb.complete_task(conn, tid, summary="вердикт во вложении",
                              metadata={"artifacts": [str(vf)]},
                              expected_run_id=review_run.current_run_id)
        assert ok is True
        task = kb.get_task(conn, tid)
        assert task is not None
        assert task.status == "ready"
        assert task.assignee == "03-software-engineer"
        kinds = [r["kind"] for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ? ORDER BY id", (tid,))]
        assert "semantic_acceptance" in kinds
        assert kinds.index("semantic_acceptance") < kinds.index("changes_requested")
    finally:
        conn.close()


def test_declared_subject_wins_over_verdict_header_for_staleness(kanban_home, tmp_path):
    """Предмет проверки — путь из тела карточки; шапка вердикта с чужим путём не спасает."""
    conn = kbc.connect()
    try:
        subject = tmp_path / "delivery.md"
        subject.write_text("редакция 1\n", encoding="utf-8")
        sha = hashlib.sha256(subject.read_bytes()).hexdigest()
        tid, run_id = _semantic_card(conn, subject, sha)
        # Файл изменился после выпуска вердикта; в шапке вердикта — чужой путь.
        subject.write_text("редакция 2\n", encoding="utf-8")
        text = _verdict(sha).replace("/abs/delivery.md", "/abs/other.md")
        vf = _verdict_file(tmp_path, text)
        assert kb.complete_task(conn, tid, summary="принято",
                                metadata={"artifacts": [str(vf)]}, expected_run_id=run_id) is True
        row = conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'semantic_acceptance' "
            "ORDER BY id DESC LIMIT 1", (tid,),
        ).fetchone()
        assert sa.OUTCOME_STALE in row["payload"]
        assert str(subject) in row["payload"]
    finally:
        conn.close()


def test_board_plain_card_is_untouched_by_semantic_route(kanban_home):
    """Карточка без маркера приёмки идёт обычным путём."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="обычная карточка", assignee="worker")
        kb.claim_task(conn, tid, claimer="worker:test")
        assert kb.complete_task(conn, tid, summary="Вердикт: не принято, но это не приёмка.") is True
        assert kb.get_task(conn, tid).status == "done"
    finally:
        conn.close()

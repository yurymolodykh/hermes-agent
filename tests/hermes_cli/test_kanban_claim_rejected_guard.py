"""ГАРАНТ против claim-rejected (t_32a7df41).

Инцидент: карточка в ветке миссии без ключа требования создавалась в ready, каждый тик
диспетчера получала claim_rejected md_enforcement_missing_key (725 записей за 43 ч у
t_6710f2cf) и стояла молча. Здесь закреплены оба поведения:

(а) создание карточки в ветке миссии без ключа отказано на create_task с текстом-подсказкой;
(б) серия из >=5 отказов одной причины за 15 минут пишет РОВНО ОДИН сигнал claim_loop_detected;
(в) карточка с ключом (покрытым манифестом) стартует как раньше.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_claim_signal as kcs
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_md_enforcement as kme


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _manifest_requirement(key: str) -> dict:
    return {"requirements": [{"key": key, "title": "Требование"}]}


def _mission_parent(conn, tmp_path: Path, *, key: str = "ДП-14") -> str:
    """Родитель миссии с вложенным mission-manifest.json, покрывающим ``key``."""
    parent = kb.create_task(conn, title="миссия", assignee="worker", idempotency_key="MISSION")
    manifest = tmp_path / "mission-manifest.json"
    manifest.write_text(json.dumps(_manifest_requirement(key), ensure_ascii=False), encoding="utf-8")
    kb.add_attachment(
        conn, parent, filename="mission-manifest.json",
        stored_path=str(manifest), content_type="application/json",
        size=manifest.stat().st_size, uploaded_by="test",
    )
    return parent


def test_creating_mission_branch_card_without_key_is_refused(kanban_home, tmp_path):
    """(а) Карточка в ветке миссии без ключа → отказ на создании с текстом-подсказкой."""
    with kbc.connect() as conn:
        parent = _mission_parent(conn, tmp_path)
        with pytest.raises(ValueError) as excinfo:
            kb.create_task(conn, title="без ключа", assignee="worker", parents=[parent])
    text = str(excinfo.value)
    assert "без ключа требования" in text
    assert "mission-manifest.json" in text
    assert parent in text
    # Карточка не создана.
    with kbc.connect() as conn:
        rows = conn.execute("SELECT COUNT(*) AS n FROM tasks WHERE title = 'без ключа'").fetchone()
    assert rows["n"] == 0


def test_triage_card_in_mission_branch_is_allowed_without_key(kanban_home, tmp_path):
    """triage допускается: тело и ключ проставит спецификатор."""
    with kbc.connect() as conn:
        parent = _mission_parent(conn, tmp_path)
        tid = kb.create_task(
            conn, title="в triage", assignee="worker", parents=[parent], triage=True,
        )
        assert kb.get_task(conn, tid).status == "triage"


def test_creating_mission_branch_card_with_key_succeeds(kanban_home, tmp_path):
    """(в) Путь с ключом не меняется: создаётся и стартует."""
    with kbc.connect() as conn:
        parent = _mission_parent(conn, tmp_path, key="ДП-14")
        assert kb.complete_task(conn, parent, summary="миссия готова")
        tid = kb.create_task(
            conn, title="с ключом", assignee="worker", parents=[parent],
            idempotency_key="ДП-14",
        )
        task = kb.claim_task(conn, tid)
        assert task is not None
        assert task.status == "running"


def test_card_without_mission_manifest_is_not_refused(kanban_home, tmp_path):
    """Вне ветки миссии (нет манифеста) поведение прежнее — карточка создаётся без ключа."""
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="обычный родитель", assignee="worker")
        tid = kb.create_task(conn, title="обычный ребёнок", assignee="worker", parents=[parent])
        assert kb.get_task(conn, tid) is not None


def _mission_card_without_key(conn, tmp_path):
    parent = _mission_parent(conn, tmp_path)
    # создаём в triage (минуя отказ на создании), затем возвращаем в ready руками
    tid = kb.create_task(conn, title="готовый без ключа", assignee="worker",
                         parents=[parent], triage=True)
    conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
    conn.commit()
    return tid


def test_repeated_md_enforcement_rejections_emit_one_signal(kanban_home, tmp_path):
    """(б) >=5 claim_rejected md_enforcement_missing_key за 15 мин → ровно один сигнал."""
    with kbc.connect() as conn:
        tid = _mission_card_without_key(conn, tmp_path)
        for _ in range(4):
            assert kb.claim_task(conn, tid) is None
        signals = [e for e in kb.list_events(conn, tid) if e.kind == kcs.CLAIM_LOOP_EVENT_KIND]
        assert signals == [], "порог 5 не достигнут — сигнала быть не должно"

        assert kb.claim_task(conn, tid) is None  # пятый отказ
        signals = [e for e in kb.list_events(conn, tid) if e.kind == kcs.CLAIM_LOOP_EVENT_KIND]
        assert len(signals) == 1
        payload = signals[0].payload
        assert payload["reason"] == "md_enforcement_missing_key"
        assert payload["count"] == 5

        # шестой-седьмой отказ той же причины — второго сигнала нет
        assert kb.claim_task(conn, tid) is None
        assert kb.claim_task(conn, tid) is None
        signals = [e for e in kb.list_events(conn, tid) if e.kind == kcs.CLAIM_LOOP_EVENT_KIND]
        assert len(signals) == 1


def test_old_rejections_outside_the_window_do_not_count(kanban_home, tmp_path):
    """Отказы старше 15 минут в окно не входят — сигнала нет."""
    with kbc.connect() as conn:
        tid = _mission_card_without_key(conn, tmp_path)
        for _ in range(4):
            assert kb.claim_task(conn, tid) is None
        # сдвигаем все 4 старые записи за окно
        past = int(time.time()) - kcs.CLAIM_REJECTED_SIGNAL_WINDOW_SECONDS - 60
        conn.execute(
            "UPDATE task_events SET created_at = ? WHERE task_id = ? AND kind = 'claim_rejected'",
            (past, tid),
        )
        conn.commit()
        assert kb.claim_task(conn, tid) is None  # 1 свежий отказ
        signals = [e for e in kb.list_events(conn, tid) if e.kind == kcs.CLAIM_LOOP_EVENT_KIND]
        assert signals == []


def test_signal_dedup_is_per_reason(kanban_home, tmp_path):
    """Один сигнал НА ПРИЧИНУ: другая причина получает свой сигнал."""
    with kbc.connect() as conn:
        tid = _mission_card_without_key(conn, tmp_path)
        # прямое наполнение журнала через _append_event для чистоты замера
        with kb.write_txn(conn):
            for _ in range(5):
                kb._append_event(conn, tid, "claim_rejected", {"reason": "reason_a"})
            assert kcs.signal_repeated_claim_rejections(conn, tid, "reason_a") is True
            assert kcs.signal_repeated_claim_rejections(conn, tid, "reason_a") is False
            for _ in range(5):
                kb._append_event(conn, tid, "claim_rejected", {"reason": "reason_b"})
            assert kcs.signal_repeated_claim_rejections(conn, tid, "reason_b") is True
        signals = [e for e in kb.list_events(conn, tid) if e.kind == kcs.CLAIM_LOOP_EVENT_KIND]
        assert sorted(e.payload["reason"] for e in signals) == ["reason_a", "reason_b"]

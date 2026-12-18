#!/usr/bin/env python3
"""Тесты линтера формы графа живых миссий (t_a694a51b).

ДЕФЕКТ, который воспроизводится. 16.12.2026 в миссии `t_500775a4` приёмка,
терминальная проверка и выдача были поставлены с `parents=[живая миссия]` вместо
цепочки «сборка → независимая приёмка → выдача». Граф чинили руками через 20
минут; до этого доска выглядела «живой», а работа стояла — карточки ждали
родителя, который не завершится никогда.

Все тесты работают на ВРЕМЕННОЙ sqlite-базе по схеме `tasks`/`task_links`/
`task_events`; боевая доска не читается и не пишется.

Запуск:
  /usr/bin/python3 -m pytest -q mission_graph_lint/test_mission_graph_lint.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "mission_graph_lint.py"
if not SCRIPT.exists():  # в живом каталоге скрипт лежит уровнем выше тестов
    SCRIPT = HERE.parent / "mission_graph_lint.py"

SCHEMA = """
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, assignee TEXT,
    status TEXT NOT NULL, priority INTEGER DEFAULT 0, created_by TEXT,
    created_at INTEGER NOT NULL, started_at INTEGER, completed_at INTEGER,
    workspace_kind TEXT NOT NULL DEFAULT 'scratch', workspace_path TEXT,
    branch_name TEXT, project_id TEXT, claim_lock TEXT, claim_expires INTEGER,
    tenant TEXT, result TEXT, idempotency_key TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0, worker_pid INTEGER,
    worker_started_at INTEGER, last_failure_error TEXT,
    max_runtime_seconds INTEGER, last_heartbeat_at INTEGER,
    current_run_id INTEGER, workflow_template_id TEXT, current_step_key TEXT,
    skills TEXT, model_override TEXT, provider_override TEXT,
    reasoning_effort TEXT, max_retries INTEGER,
    goal_mode INTEGER NOT NULL DEFAULT 0, goal_max_turns INTEGER,
    session_id TEXT, block_kind TEXT, block_recurrences INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE task_links (
    parent_id TEXT NOT NULL, child_id TEXT NOT NULL,
    PRIMARY KEY (parent_id, child_id)
);
CREATE TABLE task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
    run_id INTEGER, kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL
);
"""


def load_module():
    spec = importlib.util.spec_from_file_location("mission_graph_lint", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = load_module()


def new_board(tmp_path) -> str:
    db = str(tmp_path / f"kanban-{uuid.uuid4().hex[:8]}.db")
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.commit()
    con.close()
    return db


def add(db, tid, title, status="todo", block_kind=None, created_at=None,
        started_at=None, idempotency_key=None):
    con = sqlite3.connect(db)
    con.execute(
        "insert into tasks (id,title,status,assignee,created_at,started_at,block_kind,"
        "idempotency_key) values (?,?,?,?,?,?,?,?)",
        (tid, title, status, "01-orchestrator",
         int(created_at if created_at is not None else time.time()),
         started_at, block_kind, idempotency_key),
    )
    con.commit()
    con.close()


def link(db, parent, child):
    con = sqlite3.connect(db)
    con.execute("insert or ignore into task_links (parent_id,child_id) values (?,?)",
                (parent, child))
    con.commit()
    con.close()


def wait_event(db, tid, minutes_ago=90):
    con = sqlite3.connect(db)
    con.execute("insert into task_events (task_id,kind,payload,created_at) values (?,?,?,?)",
                (tid, "dependency_wait", json.dumps({"reason": "parent_not_done"}),
                 int(time.time() - minutes_ago * 60)))
    con.commit()
    con.close()


def run_cli(db, *extra):
    p = subprocess.run([sys.executable, str(SCRIPT), "--db", db, *extra],
                       capture_output=True, text=True, timeout=120, check=False)
    return p.returncode, p.stdout, p.stderr


# ── фикстура дефекта 16.12 ─────────────────────────────────────────────────────

def broken_mission(db):
    """Миссия + рабочая волна, приёмка/терминальная/выдача висят на миссии."""
    add(db, "t_mission", "Миссия: аудит платформы Hermes", "todo")
    add(db, "t_d1", "Д1 — Шлюз: падения и лимиты", "done")
    add(db, "t_w2", "W2 — Сборка: сводка диагностики и план", "todo")
    add(db, "t_w3", "W3 — Независимая приёмка по реестру требований", "todo")
    add(db, "t_term", "Терминальная проверка соответствия миссии", "todo")
    add(db, "t_w4", "W4 — Выдача отчёта владельцу", "todo")
    link(db, "t_d1", "t_w2")
    # дефект (а): все рабочие карточки поставлены ребёнком живой миссии
    for c in ("t_w2", "t_w3", "t_term", "t_w4"):
        link(db, "t_mission", c)


def clean_mission(db):
    """Та же миссия после ремонта: обратное ребро последняя волна → миссия."""
    add(db, "t_mission", "Миссия: аудит платформы Hermes", "todo")
    add(db, "t_d1", "Д1 — Шлюз: падения и лимиты", "done")
    add(db, "t_w2", "W2 — Сборка: сводка диагностики и план", "done")
    add(db, "t_w3", "W3 — Независимая приёмка по реестру требований", "done")
    add(db, "t_term", "Терминальная проверка соответствия миссии", "done")
    add(db, "t_w4", "W4 — Выдача отчёта владельцу", "todo")
    link(db, "t_d1", "t_w2")
    link(db, "t_w2", "t_w3")
    link(db, "t_w3", "t_term")
    link(db, "t_term", "t_w4")
    link(db, "t_w4", "t_mission")   # правильная форма: волна → миссия


# ── критерий [1]: классы дефектов с id карточек ───────────────────────────────

def test_defect_a_mission_is_parent_of_live_card(tmp_path):
    db = new_board(tmp_path)
    broken_mission(db)
    rc, out, _ = run_cli(db)
    assert rc == 1, out
    rows = [l for l in out.splitlines() if "[a]" in l]
    assert rows, out
    for cid in ("t_w2", "t_w4"):
        assert any(cid in l for l in rows), out
        assert any("t_mission" in l for l in rows)


def test_defect_b_no_build_accept_deliver_chain(tmp_path):
    db = new_board(tmp_path)
    broken_mission(db)
    rc, out, _ = run_cli(db)
    assert rc == 1, out
    rows = [l for l in out.splitlines() if "[b]" in l]
    assert rows, out
    assert any("t_w4" in l for l in rows), out          # выдача не ребёнок приёмки
    assert any("t_w3" in l for l in rows), out          # названа приёмка


def test_defect_b_chain_without_terminal_check_is_caught(tmp_path):
    """Приёмка и выдача висят на миссии — прямой цепочки нет, должен быть [b]."""
    db = new_board(tmp_path)
    add(db, "t_mission", "Миссия: без цепочки", "todo")
    add(db, "t_build", "Сборка итоговой сводки", "done")
    add(db, "t_acc", "Независимая приёмка сводки", "todo")
    add(db, "t_dlv", "Выдача отчёта владельцу", "todo")
    for c in ("t_build", "t_acc", "t_dlv"):
        link(db, "t_mission", c)
    rc, out, _ = run_cli(db)
    assert rc == 1, out
    assert any("[b]" in l and "t_dlv" in l for l in out.splitlines()), out


def test_defect_c_dependency_wait_with_mission_parent(tmp_path):
    db = new_board(tmp_path)
    add(db, "t_mission", "Миссия: ожидание", "todo")
    add(db, "t_child", "W5 — Сборка хвоста", "todo", block_kind="dependency")
    link(db, "t_mission", "t_child")
    wait_event(db, "t_child", minutes_ago=90)
    rc, out, _ = run_cli(db, "--stale-min", "45")
    assert rc == 1, out
    rows = [l for l in out.splitlines() if "[c]" in l]
    assert rows and any("t_child" in l and "t_mission" in l for l in rows), out


def test_defect_c_respects_threshold(tmp_path):
    db = new_board(tmp_path)
    add(db, "t_mission", "Миссия: ожидание", "todo")
    add(db, "t_child", "W5 — Сборка хвоста", "todo", block_kind="dependency")
    link(db, "t_mission", "t_child")
    wait_event(db, "t_child", minutes_ago=5)
    _rc, out, _ = run_cli(db, "--stale-min", "45")
    assert not any("[c]" in l for l in out.splitlines()), out


# ── критерий [2]: чистый граф → rc=0 ──────────────────────────────────────────

def test_clean_graph_returns_zero(tmp_path):
    db = new_board(tmp_path)
    clean_mission(db)
    rc, out, err = run_cli(db)
    assert rc == 0, out + err
    assert "ДЕФЕКТ" not in out
    json_rc, json_out, _ = run_cli(db, "--json")
    assert json_rc == 0
    report = json.loads(json_out)
    assert report["defects"] == 0


def test_closed_mission_is_not_linted(tmp_path):
    db = new_board(tmp_path)
    add(db, "t_mission", "Миссия: закрытая", "done")
    add(db, "t_child", "W4 — Выдача отчёта владельцу", "todo")
    link(db, "t_mission", "t_child")
    rc, out, _ = run_cli(db)
    assert rc == 0, out


def test_unreadable_db_returns_two(tmp_path):
    rc, out, err = run_cli(str(tmp_path / "нет-такой-базы.db"))
    assert rc == 2, out + err


# ── read-only: линтер не правит доску ─────────────────────────────────────────

def test_linter_never_writes(tmp_path):
    db = new_board(tmp_path)
    broken_mission(db)

    def snapshot():
        con = sqlite3.connect(db)
        try:
            return (sorted(con.execute("select * from tasks").fetchall()),
                    sorted(con.execute("select * from task_links").fetchall()),
                    con.execute("select count(*) from task_events").fetchone())
        finally:
            con.close()

    before = snapshot()
    for _ in range(2):
        run_cli(db)
    assert snapshot() == before

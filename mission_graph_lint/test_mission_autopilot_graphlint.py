#!/usr/bin/env python3
"""Тест интеграции линтера графа в тик автопилота миссий (t_a694a51b, критерий [3]).

Проверяется поведение, а не текст: настоящий `mission_autopilot.run_graph_lint()`
на временной sqlite-доске с дефектным графом. Создание карточки перехвачено (в
тесте не должно быть живых записей на доску), но ключ дедупликации и тело
карточки — те, что уйдут в `hermes kanban create`.

Запуск:
  /usr/bin/python3 -m pytest -q mission_graph_lint/test_mission_autopilot_graphlint.py
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUTOPILOT_CANDIDATES = [
    Path("/home/hermes/.hermes/profiles/01-orchestrator/scripts/mission_autopilot.py"),
    HERE.parent / "mission_autopilot.py",
]
AUTOPILOT = next((p for p in AUTOPILOT_CANDIDATES if p.exists()), None)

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
CREATE TABLE task_links (parent_id TEXT NOT NULL, child_id TEXT NOT NULL,
                         PRIMARY KEY (parent_id, child_id));
CREATE TABLE task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
    run_id INTEGER, kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL
);
"""


def load_autopilot():
    spec = importlib.util.spec_from_file_location("mission_autopilot", AUTOPILOT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def board(tmp_path, broken: bool) -> str:
    db = str(tmp_path / "kanban.db")
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    rows = [("t_mission", "Миссия: аудит платформы Hermes", "todo"),
            ("t_w2", "W2 — Сборка: сводка диагностики", "done"),
            ("t_w3", "W3 — Независимая приёмка по реестру", "done"),
            ("t_w4", "W4 — Выдача отчёта владельцу", "todo")]
    for tid, title, status in rows:
        con.execute("insert into tasks (id,title,status,created_at) values (?,?,?,?)",
                    (tid, title, status, int(time.time())))
    links = [("t_mission", "t_w4"), ("t_mission", "t_w3")] if broken else [
        ("t_w2", "t_w3"), ("t_w3", "t_w4"), ("t_w4", "t_mission")]
    con.executemany("insert into task_links values (?,?)", links)
    con.commit()
    con.close()
    return db


def test_tick_creates_one_card_per_mission(tmp_path, monkeypatch):
    mod = load_autopilot()
    db = board(tmp_path, broken=True)
    made = []

    def fake_create_card(db_path, title, body, key, priority, dry):
        made.append({"db": db_path, "title": title, "body": body, "key": key})
        return {"id": f"card{len(made)}", "title": title}

    monkeypatch.setattr(mod, "create_card", fake_create_card)
    said = mod.run_graph_lint(db, dry=False)
    assert len(made) == 1, made
    assert made[0]["key"] == "graphlint:t_mission"
    assert "t_mission" in made[0]["title"]
    assert "t_w4" in made[0]["body"]          # дефект назван id карточки
    assert said and "ГРАФ" in said[0]


def test_second_tick_does_not_duplicate(tmp_path, monkeypatch):
    """Повторный тик на той же дефектной доске: ключ тот же — дубля нет."""
    mod = load_autopilot()
    db = board(tmp_path, broken=True)
    made = []

    def fake_create_card(db_path, title, body, key, priority, dry):
        keys = {m["key"] for m in made}
        if key in keys:            # поведение настоящего create(): вернуть существующий id
            return {"id": "card1", "title": title, "deduplicated": True}
        made.append({"key": key, "title": title, "body": body})
        return {"id": "card1", "title": title}

    monkeypatch.setattr(mod, "create_card", fake_create_card)
    mod.run_graph_lint(db, dry=False)
    mod.run_graph_lint(db, dry=False)
    assert len(made) == 1, made


def test_clean_board_says_nothing(tmp_path, monkeypatch):
    mod = load_autopilot()
    db = board(tmp_path, broken=False)
    made = []
    monkeypatch.setattr(mod, "create_card",
                        lambda *a, **k: made.append(a) or {"id": "x"})
    assert mod.run_graph_lint(db, dry=False) == []
    assert made == []


def test_unreachable_db_reports_but_does_not_crash(tmp_path, monkeypatch):
    mod = load_autopilot()
    made = []
    monkeypatch.setattr(mod, "create_card", lambda *a, **k: made.append(a) or {"id": "x"})
    said = mod.run_graph_lint(str(tmp_path / "нет.db"), dry=False)
    assert said and "ЛИНТЕР ГРАФА" in said[0]
    assert made == []

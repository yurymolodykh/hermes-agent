"""Автоархив нестартованных карточек (ремонт по аудиту platform-audit-2026-12).

Обещания:
  * карточка в предстартовом статусе (todo/ready/triage) без единого прогона
    и старше порога — уходит в архив;
  * `blocked` не архивируется никогда: карточка ждёт решения человека (t_e39b6baa);
  * свежая нестартованная, стартовавшая, в работе, done и уже archived не
    архивируются;
  * архивация переиспользует существующий kanban_db.archive_task;
  * честная метрика закрытия считается как done + archived (не только done).
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from hermes_cli import kanban_archive_stale as kstale
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_stats as kstats


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "test-worker")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from hermes_cli import kanban_db_connect as kbc
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    conn = kbc.connect()
    yield conn
    conn.close()
    kb._INITIALIZED_PATHS.clear()


def _seed(conn, task_id, status, age_hours, has_run=False):
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES (?,?,?,?)",
        (task_id, f"t_{task_id}", status, now - int(age_hours * 3600)),
    )
    if has_run:
        conn.execute(
            "INSERT INTO task_runs (task_id, status, started_at) VALUES (?, 'closed', ?)",
            (task_id, now - 3600),
        )
    conn.commit()


def test_find_never_started_selects_only_stale_prestart(board):
    _seed(board, "old_stale", "ready", age_hours=60)
    _seed(board, "old_todo", "todo", age_hours=72)
    _seed(board, "old_blocked", "blocked", age_hours=80)
    _seed(board, "fresh", "ready", age_hours=10)
    _seed(board, "started", "ready", age_hours=60, has_run=True)
    _seed(board, "inrun", "running", age_hours=60, has_run=True)
    _seed(board, "done1", "done", age_hours=10, has_run=True)
    _seed(board, "archv", "archived", age_hours=10)

    ids = kstale.find_never_started(board, older_than_seconds=24 * 3600)
    assert sorted(ids) == ["old_stale", "old_todo"]


def test_archive_never_started_archives_stale_and_keeps_others(board):
    _seed(board, "old_stale", "ready", age_hours=60)
    _seed(board, "old_todo", "todo", age_hours=72)
    _seed(board, "fresh", "ready", age_hours=10)
    _seed(board, "started", "ready", age_hours=60, has_run=True)

    res = kstale.archive_never_started(board, older_than_seconds=24 * 3600)
    assert sorted(res["archived"]) == ["old_stale", "old_todo"]

    statuses = {row["id"]: row["status"]
               for row in board.execute("SELECT id, status FROM tasks")}
    assert statuses["old_stale"] == "archived"
    assert statuses["old_todo"] == "archived"
    assert statuses["fresh"] == "ready"
    assert statuses["started"] == "ready"


def test_closure_counts_counts_done_plus_archived(board):
    _seed(board, "a", "done", age_hours=10, has_run=True)
    _seed(board, "b", "archived", age_hours=10)
    _seed(board, "c", "ready", age_hours=10)
    cc = kstats.closure_counts(board)
    assert cc["done"] == 1
    assert cc["archived"] == 1
    assert cc["terminally_closed"] == 2
    assert cc["total"] == 3

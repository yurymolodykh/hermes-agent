"""Блокированная карточка и карточка на приёмке не покидают доску молча.

Регрессия t_e39b6baa (карточка t_ee0155b3): карточка в ``blocked``/``needs_input``
была молча архивирована из дашборда 30.12.2026 14:02:45 — у ``archive_task`` не
было охранителя статуса, и попытка не оставила следа. Обещания:

  * ``archive_task`` на ``blocked``/``review`` бросает ``ArchiveProtectedError``,
    карточка остаётся в статусе, а попытка записана событием ``archive_refused``;
  * явный ``force=True`` (решение человека) архивирует как раньше;
  * ``done``/``todo`` архивируются без ``force`` (без регресса);
  * уборка нестартованных (``archive_never_started``) не трогает ``blocked``.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_archive_stale as kstale
from hermes_cli import kanban_db as kb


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


def _seed(conn, task_id, status, *, block_kind=None, age_hours=0):
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks (id, title, status, block_kind, created_at) VALUES (?,?,?,?,?)",
        (task_id, f"card {task_id}", status, block_kind, now - int(age_hours * 3600)),
    )
    conn.commit()


def _events(conn, task_id, kind):
    return [
        json.loads(r["payload"]) if r["payload"] else {}
        for r in conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = ?",
            (task_id, kind),
        ).fetchall()
    ]


def _status(conn, task_id):
    return conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()["status"]


def test_blocked_card_archive_is_refused_and_recorded(board):
    _seed(board, "wait_owner", "blocked", block_kind="needs_input")
    with pytest.raises(kb.ArchiveProtectedError, match="waits on a human decision"):
        kb.archive_task(board, "wait_owner")
    assert _status(board, "wait_owner") == "blocked"
    refusals = _events(board, "wait_owner", "archive_refused")
    assert len(refusals) == 1
    assert refusals[0]["status"] == "blocked"
    assert refusals[0]["block_kind"] == "needs_input"
    # Отказ не оставил архива и не породил событий архивации.
    assert not _events(board, "wait_owner", "archived")


def test_review_card_archive_is_refused(board):
    _seed(board, "on_acceptance", "review")
    with pytest.raises(kb.ArchiveProtectedError):
        kb.archive_task(board, "on_acceptance")
    assert _status(board, "on_acceptance") == "review"
    assert len(_events(board, "on_acceptance", "archive_refused")) == 1


def test_force_archives_protected_cards(board):
    _seed(board, "wait_owner", "blocked", block_kind="needs_input")
    _seed(board, "on_acceptance", "review")
    assert kb.archive_task(board, "wait_owner", force=True) is True
    assert kb.archive_task(board, "on_acceptance", force=True) is True
    assert _status(board, "wait_owner") == "archived"
    assert _status(board, "on_acceptance") == "archived"


def test_unprotected_statuses_archive_without_force(board):
    _seed(board, "plain_todo", "todo")
    _seed(board, "finished", "done")
    assert kb.archive_task(board, "plain_todo") is True
    assert kb.archive_task(board, "finished") is True


def test_stale_sweep_never_archives_blocked(board):
    """Уборка нестартованных не трогает blocked-карточку даже старше порога."""
    _seed(board, "old_blocked", "blocked", block_kind="needs_input", age_hours=80)
    _seed(board, "old_todo", "todo", age_hours=72)
    res = kstale.archive_never_started(board, older_than_seconds=24 * 3600)
    assert res["archived"] == ["old_todo"]
    assert "old_blocked" not in res["archived"]
    # Уборка не архивирует blocked; статус карточки меняет только штатная
    # механика доски (recompute_ready), но не архивация.
    assert _status(board, "old_blocked") != "archived"


def test_dashboard_patch_archive_blocked_refused_with_reason(board):
    """Путь инцидента: PATCH дашборда без force_archive -> 409 с причиной; с ним -> 200."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    plugin_file = (
        Path(__file__).resolve().parents[2] / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
    )
    spec = importlib.util.spec_from_file_location(
        "hermes_dashboard_plugin_archive_guard_test", plugin_file
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    app = FastAPI()
    app.include_router(mod.router, prefix="/k")
    client = TestClient(app)

    _seed(board, "incident", "blocked", block_kind="needs_input")
    r = client.patch("/k/tasks/incident", json={"status": "archived"})
    assert r.status_code == 409
    assert "waits on a human decision" in r.text
    assert _status(board, "incident") == "blocked"

    r = client.patch("/k/tasks/incident", json={"status": "archived", "force_archive": True})
    assert r.status_code == 200
    assert _status(board, "incident") == "archived"

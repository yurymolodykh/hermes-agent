"""Dashboard PATCH of an out-of-band priority answers 400, not 500.

Same board guard as the CLI case (``trg_priority_band_upd`` RAISEs ABORT): the dashboard
route used to let ``sqlite3.IntegrityError`` escape ``_set_priority``, which the ASGI layer
reported as an unhandled 500 with a stack in the log. A refused value is a domain refusal —
the caller sent a value the board's band forbids — so it maps to 400 with the trigger's own
words, while an in-band value still applies.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

LOW, HIGH = 102, 125


@pytest.fixture
def banded_board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    with kbc.connect_closing() as conn:
        conn.execute(
            f"""
            CREATE TRIGGER trg_priority_band_upd
            AFTER UPDATE OF priority ON tasks
            WHEN new.priority < {LOW} OR new.priority > {HIGH}
            BEGIN
              SELECT RAISE(ABORT, 'kanban: priority out of band {LOW}..{HIGH} (requested value not applied)');
            END
            """
        )
        conn.commit()
        task_id = kb.create_task(conn, title="band probe", priority=110)
    return task_id


@pytest.fixture
def client():
    repo_root = Path(__file__).resolve().parents[2]
    plugin_file = repo_root / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("kanban_plugin_priority_band_test", plugin_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/kanban")
    return TestClient(app, raise_server_exceptions=False)


def test_dashboard_patch_refuses_out_of_band_priority(banded_board, client):
    response = client.patch(f"/api/plugins/kanban/tasks/{banded_board}", json={"priority": HIGH + 5})

    assert response.status_code == 400, response.text
    assert "priority out of band" in response.text
    with kbc.connect_closing() as conn:
        task = kb.get_task(conn, banded_board)
        events = kb.list_events(conn, banded_board)
    assert task is not None and task.priority == 110  # refusal kept the prior value
    assert not [e for e in events if e.kind == "reprioritized"]


def test_dashboard_patch_applies_in_band_priority(banded_board, client):
    response = client.patch(f"/api/plugins/kanban/tasks/{banded_board}", json={"priority": HIGH - 5})

    assert response.status_code == 200, response.text
    assert response.json()["task"]["priority"] == HIGH - 5
    with kbc.connect_closing() as conn:
        assert kb.get_task(conn, banded_board).priority == HIGH - 5

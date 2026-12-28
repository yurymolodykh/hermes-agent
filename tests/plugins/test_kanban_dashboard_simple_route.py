"""Дашборд-API ``POST /api/plugins/kanban/tasks`` и короткий маршрут простых задач (t_98c4b560).

Контракт шва — тот же, что в CLI (``hermes_cli/kanban.py:_cmd_create``):

* простой вход → одна карточка по специальной форме с пином Qwen 4, ответ несёт блок
  ``simple_route`` (``class``, ``split``, ``created_ids``);
* составной вход → первичная + остальные карточки нарезки, каждая со своей формой и пином,
  ``created_ids`` перечисляет все;
* сложный вход → создаётся как раньше, без override и без блока ``simple_route``;
* отказ гейта специальной формы → HTTP 400 с текстом отказа (до создания карточки);
* ``force_form=true`` → карточка создаётся, на ней событие ``form_gate_overridden``;
* без авторизации смонтированный дашборд-API отвечает 401 (авторизация не ослаблена).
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
from hermes_cli.simple_card_form import FORM_MARKER, check_simple_card_form
from hermes_cli.simple_route import SIMPLE_ROUTE_MODEL, SIMPLE_ROUTE_PROVIDER

SIMPLE_TITLE = "Перевести абзац"
SIMPLE_BODY = "Переведи этот абзац с английского на русский"
COMPOUND_TITLE = "Подготовить документы"
COMPOUND_BODY = (
    "Переведи договор с английского на русский\n"
    "Извлеки поля ФИО и номер паспорта из документа"
)
COMPLEX_TITLE = "Архитектура микросервиса"
COMPLEX_BODY = "Разработай архитектуру микросервиса и напиши код деплоя"

TASKS_URL = "/api/plugins/kanban/tasks"


def _load_plugin_api():
    """Загрузить ``plugins/kanban/dashboard/plugin_api.py`` тем же способом, что и дашборд."""
    repo_root = Path(__file__).resolve().parents[2]
    plugin_file = repo_root / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
    name = "hermes_kanban_plugin_simple_route_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, plugin_file)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    yield home
    kb._INITIALIZED_PATHS.clear()


@pytest.fixture
def client(kanban_home):
    app = FastAPI()
    app.include_router(_load_plugin_api().router, prefix="/api/plugins/kanban")
    return TestClient(app)


def _row(task_id: str) -> dict:
    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT title, body, model_override, provider_override FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else {}


def _event_kinds(task_id: str) -> list[str]:
    conn = kbc.connect()
    try:
        return [e.kind for e in kb.list_events(conn, task_id)]
    finally:
        conn.close()


def test_simple_input_gets_special_form_and_qwen4_pin(client):
    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 200, r.text
    data = r.json()
    route = data.get("simple_route")
    assert route is not None, data
    assert route["class"] == "translation"
    assert route["split"] is False
    assert len(route["created_ids"]) == 1
    assert route["created_ids"][0] == data["task"]["id"]

    row = _row(data["task"]["id"])
    assert row["model_override"] == SIMPLE_ROUTE_MODEL
    assert row["provider_override"] == SIMPLE_ROUTE_PROVIDER
    assert FORM_MARKER in row["body"]
    assert check_simple_card_form(row["title"], row["body"])["blocked"] is False


def test_compound_input_creates_primary_plus_split_cards(client):
    r = client.post(TASKS_URL, json={"title": COMPOUND_TITLE, "body": COMPOUND_BODY})
    assert r.status_code == 200, r.text
    data = r.json()
    route = data["simple_route"]
    assert route["split"] is True
    created = route["created_ids"]
    assert len(created) == 2, route
    assert created[0] == data["task"]["id"]
    assert len(set(created)) == 2
    for tid in created:
        row = _row(tid)
        assert row["model_override"] == SIMPLE_ROUTE_MODEL
        assert row["provider_override"] == SIMPLE_ROUTE_PROVIDER
        assert FORM_MARKER in row["body"]
        assert check_simple_card_form(row["title"], row["body"])["blocked"] is False
    # Первичная карточка ответа — первая из нарезки, а не исходный заголовок запроса.
    assert _row(created[0])["title"] != COMPOUND_TITLE


def test_complex_input_is_created_without_override(client):
    r = client.post(TASKS_URL, json={"title": COMPLEX_TITLE, "body": COMPLEX_BODY})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "simple_route" not in data
    row = _row(data["task"]["id"])
    assert row["title"] == COMPLEX_TITLE
    assert row["model_override"] is None
    assert row["provider_override"] is None
    assert FORM_MARKER not in (row["body"] or "")


def test_form_gate_refusal_is_400_and_creates_nothing(client, monkeypatch):
    from hermes_cli import simple_card_form

    monkeypatch.setattr(
        simple_card_form, "check_simple_card_form",
        lambda title, body: {"rc": 1, "verdict": "FAIL", "blocked": True,
                             "text": "пустые поля специальной формы: «Критерий»",
                             "missing": ["Критерий"]},
    )
    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 400, r.text
    assert "специальную форму" in r.json()["detail"]

    conn = kbc.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    finally:
        conn.close()


def test_force_form_creates_card_with_overridden_event(client, monkeypatch):
    from hermes_cli import simple_card_form

    monkeypatch.setattr(
        simple_card_form, "check_simple_card_form",
        lambda title, body: {"rc": 1, "verdict": "FAIL", "blocked": True,
                             "text": "критерий ненаблюдаем", "missing": []},
    )
    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY,
                                     "force_form": True})
    assert r.status_code == 200, r.text
    task_id = r.json()["task"]["id"]
    assert "form_gate_overridden" in _event_kinds(task_id)


def test_unauthenticated_post_to_mounted_dashboard_api_is_401():
    """Смонтированный дашборд (реальный ``web_server.app`` с токен-гейтом) — 401 без сессии."""
    from hermes_cli import web_server

    prev_required = getattr(web_server.app.state, "auth_required", None)
    prev_host = getattr(web_server.app.state, "bound_host", None)
    web_server.app.state.auth_required = False
    web_server.app.state.bound_host = None
    try:
        anon = TestClient(web_server.app)
        r = anon.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
        assert r.status_code == 401, r.text
    finally:
        for name, prev in (("auth_required", prev_required), ("bound_host", prev_host)):
            if prev is None:
                if hasattr(web_server.app.state, name):
                    delattr(web_server.app.state, name)
            else:
                setattr(web_server.app.state, name, prev)

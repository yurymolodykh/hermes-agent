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


# --- Д-2e (t_0e9d6fd3): дефекты шва маршрута по вердикту Д-2c ------------------

LONG_PREFIX = (
    "Перевод и извлечение реквизитов из договоров поставки подрядчикам по проекту (партия"
)
LONG_TITLE = LONG_PREFIX + " договоров, приложение №1)"


def _all_rows() -> list[dict]:
    conn = kbc.connect()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT id, title, assignee, model_override, body FROM tasks").fetchall()]
    finally:
        conn.close()


def test_simple_input_keeps_caller_title_verbatim(client):
    """Д-2а F1: заголовок вызывающего — идентификатор заказа, маршрут его не подменяет."""
    assert len(LONG_TITLE) > 80
    r = client.post(TASKS_URL, json={"title": LONG_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 200, r.text
    task = r.json()["task"]
    assert task["title"] == LONG_TITLE
    assert _row(task["id"])["title"] == LONG_TITLE
    assert _row(task["id"])["model_override"] == SIMPLE_ROUTE_MODEL


def test_two_long_titles_sharing_prefix_create_two_distinct_cards(client):
    """Д-2а F1: общий 77-симв. префикс заголовков не схлопывает два POST в один id."""
    r1 = client.post(TASKS_URL, json={"title": LONG_PREFIX + " №1)", "body": SIMPLE_BODY})
    r2 = client.post(TASKS_URL, json={"title": LONG_PREFIX + " №2)", "body": SIMPLE_BODY})
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    id1, id2 = r1.json()["task"]["id"], r2.json()["task"]["id"]
    assert id1 != id2
    assert len(_all_rows()) == 2
    assert _row(id1)["title"] == LONG_PREFIX + " №1)"
    assert _row(id2)["title"] == LONG_PREFIX + " №2)"


def test_split_cards_do_not_grab_foreign_live_card(client):
    """Д-2а F2: карточка нарезки — новая работа; чужая живая карточка не забирается."""
    conn = kbc.connect()
    try:
        foreign = kb.create_task(
            conn, title="Извлеки поля ФИО и номер паспорта из документа",
            body="чужая живая карточка", assignee="writer")
        foreign_before = dict(conn.execute(
            "SELECT title, body, assignee, model_override FROM tasks WHERE id = ?",
            (foreign,)).fetchone())
    finally:
        conn.close()

    r = client.post(TASKS_URL, json={"title": "Подготовить два документа", "body": COMPOUND_BODY})
    assert r.status_code == 200, r.text
    created = r.json()["simple_route"]["created_ids"]
    assert len(created) == 2 and foreign not in created
    assert len(set(created)) == 2
    # Чужая карточка не тронута, а карточки нарезки — новые, с различителем «(i/n)».
    conn = kbc.connect()
    try:
        foreign_after = dict(conn.execute(
            "SELECT title, body, assignee, model_override FROM tasks WHERE id = ?",
            (foreign,)).fetchone())
    finally:
        conn.close()
    assert foreign_after == foreign_before
    assert len(_all_rows()) == 3
    titles = sorted(_row(tid)["title"] for tid in created)
    assert titles == sorted([
        "Переведи договор с английского на русский (1/2)",
        "Извлеки поля ФИО и номер паспорта из документа (2/2)",
    ])
    for tid in created:
        assert _row(tid)["model_override"] == SIMPLE_ROUTE_MODEL


def test_partial_split_failure_rolls_back_whole_block(client, monkeypatch):
    """Д-2а F3: сбой 2-й карточки нарезки → HTTP 400 и НИ ОДНОЙ карточки в БД (нет сироты)."""
    real_create = kb.create_task
    calls = {"n": 0}

    def flaky(conn, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("искусственный сбой создания 2-й карточки")
        return real_create(conn, *args, **kwargs)

    monkeypatch.setattr(kb, "create_task", flaky)
    r = client.post(TASKS_URL, json={"title": "Подготовить два документа", "body": COMPOUND_BODY})
    assert r.status_code == 400, r.text
    assert calls["n"] == 2
    assert _all_rows() == []


def test_classifier_exception_falls_back_to_legacy_create(client, monkeypatch):
    """Д-2а F4: исключение классификатора — fail-open на легаси-путь, а не 500 на все POST."""
    from hermes_cli import simple_route

    def boom(*args, **kwargs):
        raise RuntimeError("классификатор сломан")

    monkeypatch.setattr(simple_route, "decide_simple_route", boom)
    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "simple_route" not in data
    assert _row(data["task"]["id"])["title"] == SIMPLE_TITLE
    assert _row(data["task"]["id"])["model_override"] is None


def test_form_gate_exception_falls_back_to_legacy_create(client, monkeypatch):
    """Д-2а F4: исключение гейта формы — тоже fail-open (не 500 и не тихий отказ)."""
    from hermes_cli import simple_card_form

    def boom(*args, **kwargs):
        raise RuntimeError("гейт сломан")

    monkeypatch.setattr(simple_card_form, "check_simple_card_form", boom)
    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 200, r.text
    assert "simple_route" not in r.json()


def test_split_titles_keep_distinguisher_within_title_limit():
    """Д-2а F1: различитель «(i/n)» не срезается при усечении длинного заголовка нарезки."""
    simple_route_mod = _load_plugin_api()._simple_route
    t1 = simple_route_mod._split_title(LONG_PREFIX + "…", 1, 2)
    t2 = simple_route_mod._split_title(LONG_PREFIX + "…", 2, 2)
    assert t1 != t2
    assert len(t1) <= 80 and len(t2) <= 80
    assert t1.endswith(" (1/2)") and t2.endswith(" (2/2)")
    # Уже снабжённый различителем заголовок не удваивает его.
    assert simple_route_mod._split_title(t1, 1, 2) == t1


def test_split_replay_with_same_idempotency_key_does_not_duplicate(client):
    """Повтор составного POST с тем же idempotency_key возвращает первичную карточку без новой нарезки."""
    payload = {"title": "Подготовить два документа", "body": COMPOUND_BODY,
               "idempotency_key": "split-replay-key"}
    r1 = client.post(TASKS_URL, json=payload)
    assert r1.status_code == 200, r1.text
    first_ids = r1.json()["simple_route"]["created_ids"]
    assert len(first_ids) == 2
    r2 = client.post(TASKS_URL, json=payload)
    assert r2.status_code == 200, r2.text
    assert r2.json()["task"]["id"] == first_ids[0]
    assert r2.json()["simple_route"]["created_ids"] == [first_ids[0]]
    assert len(_all_rows()) == 2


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


def test_single_simple_input_duplicate_title_is_409_not_foreign_200(client):
    """Д-2f Н-4: одиночный вход с уже занятым заголовком — 409, а не 200 с чужой карточкой."""
    conn = kbc.connect()
    try:
        foreign = kb.create_task(
            conn, title=SIMPLE_TITLE, body="чужая живая карточка", assignee="writer")
        before = dict(conn.execute(
            "SELECT title, body, assignee, model_override FROM tasks WHERE id = ?",
            (foreign,)).fetchone())
    finally:
        conn.close()

    r = client.post(TASKS_URL, json={"title": SIMPLE_TITLE, "body": SIMPLE_BODY})
    assert r.status_code == 409, r.text
    assert foreign in r.json()["detail"]
    conn = kbc.connect()
    try:
        after = dict(conn.execute(
            "SELECT title, body, assignee, model_override FROM tasks WHERE id = ?",
            (foreign,)).fetchone())
        count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    finally:
        conn.close()
    assert after == before
    assert count == 1

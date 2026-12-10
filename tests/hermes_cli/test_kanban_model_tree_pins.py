"""Дерево карточек живёт на одной модели: ``kanban.model_tree_pins``.

Проверяется то, что обещано владельцу (решение 10.12.2026):
  * задача, поставленная из чата с выбранной моделью из таблицы, даёт карточку,
    закреплённую за этой моделью и её провайдером;
  * дочерняя карточка, которую ставит исполнитель, наследует закрепление родителя —
    модель не меняется внутри дерева;
  * карточка такой модели получает вдвое больший предохранитель по времени
    (``time_multiplier``), а строковый бюджет прогона поднимается вместе с ним;
  * таблица читается из общего корневого конфига, поэтому работает для всех
    пользователей и профилей; профиль может переопределить запись у себя;
  * никакой настройки — никакого закрепления: поведение прежнее.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

MODEL = "halogen-qwen3.8-flash-next"


def _write_config(path: Path, table: dict) -> None:
    """Минимальный YAML руками: тестовое окружение не обязано иметь PyYAML."""
    import json as _json

    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["kanban:", "  model_tree_pins:"]
    if not table:
        lines[-1] += " {}"
    for model, value in table.items():
        value = {"time_multiplier": value} if isinstance(value, (int, float)) else value
        lines.append(f"    {_json.dumps(model)}:")
        for key, item in value.items():
            lines.append(f"      {key}: {_json.dumps(item)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def hermes_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    return home


# --- таблица и её источник ---------------------------------------------------

def test_table_is_read_from_the_shared_root_config(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    assert pins.pin_for(MODEL) == {"model": MODEL, "provider": "halogen", "time_multiplier": 2.0}
    assert pins.pin_for("deepseek-v4-flash") is None


def test_profile_entry_overrides_the_shared_one(hermes_home, monkeypatch):
    from hermes_cli import kanban_model_pins as pins
    from hermes_constants import get_default_hermes_root

    root = get_default_hermes_root()
    _write_config(Path(root) / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    profile_home = Path(root) / "profiles" / "probe"
    _write_config(profile_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 3}})
    monkeypatch.setenv("HERMES_HOME", str(profile_home))
    assert pins.time_multiplier_for(MODEL) == 3.0


def test_shorthand_number_is_a_multiplier(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: 2})
    entry = pins.pin_for(MODEL)
    assert entry is not None and entry["time_multiplier"] == 2.0


def test_broken_config_means_no_pin(hermes_home, monkeypatch):
    from hermes_cli import kanban_model_pins as pins

    (hermes_home / "config.yaml").write_text("kanban: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(pins, "session_route", lambda sid: (MODEL, "halogen"))
    assert pins.pin_table() == {}
    assert pins.resolve_card_pin(session_id="local-chat") is None


# --- что получает карточка ---------------------------------------------------

def test_explicit_listed_model_is_pinned_with_its_provider(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    pin = pins.resolve_card_pin(model=MODEL)
    assert pin == {"model": MODEL, "provider": "halogen", "time_multiplier": 2.0, "source": "explicit"}


def test_explicit_model_outside_the_table_keeps_the_default_time_limit(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    pin = pins.resolve_card_pin(model="gemma-4-26b")
    assert pin is not None
    assert pin["time_multiplier"] == 1.0 and pin["provider"] is None


def test_child_inherits_the_parent_card_pin(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    pin = pins.resolve_card_pin(parent_model=MODEL, parent_provider="halogen")
    assert pin is not None
    assert pin["model"] == MODEL and pin["provider"] == "halogen" and pin["source"] == "parent"


def test_child_inherits_a_pin_the_table_no_longer_lists(hermes_home):
    """Дерево не должно рассыпаться, если модель убрали из таблицы между карточками."""
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {})
    pin = pins.resolve_card_pin(parent_model=MODEL, parent_provider="halogen")
    assert pin is not None
    assert pin["model"] == MODEL and pin["provider"] == "halogen" and pin["time_multiplier"] == 1.0


def test_session_model_of_the_chat_produces_the_pin(hermes_home, monkeypatch):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    monkeypatch.setattr(pins, "session_route", lambda sid: (MODEL, "halogen"))
    pin = pins.resolve_card_pin(session_id="local-chat")
    assert pin == {"model": MODEL, "provider": "halogen", "time_multiplier": 2.0, "source": "session"}


def test_a_chat_on_another_model_changes_nothing(hermes_home, monkeypatch):
    from hermes_cli import kanban_model_pins as pins

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    monkeypatch.setattr(pins, "session_route", lambda sid: ("deepseek-v4-flash", "letovo"))
    assert pins.resolve_card_pin(session_id="local-chat") is None


def test_session_route_reads_the_state_db(hermes_home):
    from hermes_cli import kanban_model_pins as pins

    conn = sqlite3.connect(hermes_home / "state.db")
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, model_config TEXT)")
    conn.execute("INSERT INTO sessions VALUES (?,?,?)",
                 ("local-chat", MODEL, json.dumps({"provider": "halogen"})))
    conn.commit()
    conn.close()
    assert pins.session_route("local-chat") == (MODEL, "halogen")
    assert pins.session_route("нет-такой") == (None, None)


def test_fuse_and_run_budget_are_multiplied(hermes_home):
    from hermes_cli import kanban_model_pins as pins
    from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS

    _write_config(hermes_home / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    assert pins.fuse_seconds(MODEL) == 2 * DEFAULT_MAX_RUNTIME_SECONDS
    assert pins.fuse_seconds("deepseek-v4-flash") is None
    assert pins.lifted_run_budget(10800, MODEL) == 21600.0
    assert pins.lifted_run_budget(10800, "deepseek-v4-flash") is None
    assert pins.lifted_run_budget(None, MODEL) is None


# --- инструмент постановки ---------------------------------------------------

@pytest.fixture
def board(hermes_home, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: hermes_home.parent)
    from hermes_cli import kanban_db as kb

    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    yield hermes_home
    kb._INITIALIZED_PATHS.clear()


def _row(task_id: str):
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect()
    try:
        return conn.execute(
            "SELECT model_override, provider_override, max_runtime_seconds FROM tasks WHERE id = ?",
            (task_id,)).fetchone()
    finally:
        conn.close()


def test_card_from_a_pinned_chat_is_pinned_and_gets_the_long_fuse(board, monkeypatch):
    from hermes_cli import kanban_model_pins as pins
    from tools import kanban_tools as kt
    from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS

    _write_config(board / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    monkeypatch.setattr(pins, "session_route", lambda sid: (MODEL, "halogen"))
    out = json.loads(kt._handle_create({"title": "проба дерева", "assignee": "peer",
                                        "session_id": "local-chat"}))
    assert out["ok"] is True
    model_override, provider_override, wall = _row(out["task_id"])
    assert (model_override, provider_override) == (MODEL, "halogen")
    assert wall == 2 * DEFAULT_MAX_RUNTIME_SECONDS


def test_child_card_of_a_pinned_parent_keeps_the_model(board, monkeypatch):
    """Исполнитель карточки ставит дочку: модель наследуется от родителя, а не от очереди."""
    from hermes_cli import kanban_model_pins as pins
    from tools import kanban_tools as kt

    _write_config(board / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    monkeypatch.setattr(pins, "session_route", lambda sid: (MODEL, "halogen"))
    parent = json.loads(kt._handle_create({"title": "родитель", "assignee": "peer",
                                           "session_id": "local-chat"}))["task_id"]
    # Дальше сессия ставит дочку уже как исполнитель этой карточки.
    monkeypatch.setenv("HERMES_KANBAN_TASK", parent)
    monkeypatch.setattr(pins, "session_route", lambda sid: ("deepseek-v4-flash-local", "deepseek-kb"))
    child = json.loads(kt._handle_create({"title": "дочка", "assignee": "peer",
                                          "parents": [parent]}))["task_id"]
    model_override, provider_override, _wall = _row(child)
    assert (model_override, provider_override) == (MODEL, "halogen")


def test_unpinned_chat_leaves_the_card_exactly_as_before(board, monkeypatch):
    from hermes_cli import kanban_model_pins as pins
    from tools import kanban_tools as kt
    from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS

    _write_config(board / "config.yaml", {MODEL: {"provider": "halogen", "time_multiplier": 2}})
    monkeypatch.setattr(pins, "session_route", lambda sid: ("deepseek-v4-flash", "letovo"))
    out = json.loads(kt._handle_create({"title": "обычная", "assignee": "peer",
                                        "session_id": "local-chat"}))
    model_override, provider_override, wall = _row(out["task_id"])
    assert model_override is None and provider_override is None
    assert wall == DEFAULT_MAX_RUNTIME_SECONDS

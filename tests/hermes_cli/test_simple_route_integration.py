"""Интеграционные тесты короткого маршрута простых задач (карточка t_95ce53e4).

Проверяют контракт миссии: простые атомарные задачи автоматически классифицируются,
создаются по специальной форме (Цель/Вход/Результат/Локатор/Критерий) с пином Qwen 4;
сложные, неоднозначные и многорезультатные (в режиме декомпозиции) остаются на обычном
пути. Покрыты все реальные точки входа: инструмент ``kanban_create`` (ручная/агентская),
CLI ``hermes kanban create`` (ручная) и декомпозиция ``decompose_triage_task``
(ручная + авто-декомпозиция диспетчера).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.kanban_db_graph import decompose_triage_task
from hermes_cli.simple_card_form import (
    FORM_MARKER,
    check_simple_card_form,
    parse_simple_card_form,
)
from hermes_cli.simple_route import (
    SIMPLE_ROUTE_MODEL,
    SIMPLE_ROUTE_PROVIDER,
    decide_simple_route,
)

#: Все заявленные простые классы — по одному положительному примеру на класс.
SIMPLE_EXAMPLES = [
    ("web_search", "Найди в интернете курс доллара на сегодня"),
    ("ocr", "Распознай текст с изображения скана договора"),
    ("field_extraction", "Извлеки поля ФИО и номер паспорта из документа"),
    ("translation", "Переведи этот абзац с английского на русский"),
    ("summarization", "Кратко изложи основную мысль статьи"),
    ("formatting", "Преобразуй эти данные в формат JSON"),
]

COMPLEX_EXAMPLES = [
    "Разработай архитектуру микросервиса и напиши код деплоя",
    "Сначала собери данные, затем проанализируй и подготовь отчёт",
]

AMBIGUOUS_EXAMPLES = [
    "Сделай что-нибудь с этим документом, не знаю даже",
]

FORM_FIELDS = ("Цель", "Вход", "Результат", "Локатор", "Критерий")


@pytest.fixture
def board(tmp_path, monkeypatch):
    """Одноразовая доска: HERMES_HOME во временном каталоге, БД инициализирована."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    yield home
    kb._INITIALIZED_PATHS.clear()


def _row(task_id: str):
    conn = kbc.connect()
    try:
        return conn.execute(
            "SELECT title, body, model_override, provider_override FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    finally:
        conn.close()


# --- решение маршрутизации (чистая логика) ----------------------------------


@pytest.mark.parametrize("expected_cls, example", SIMPLE_EXAMPLES)
def test_atomic_route_simple_class_gets_form_and_qwen4_pin(expected_cls, example):
    """Каждый заявленный класс → специальная форма + пин Qwen 4, гейт формы PASS."""
    decision = decide_simple_route(example, None)
    assert decision.accepted is True
    assert decision.cls == expected_cls
    assert len(decision.cards) == 1
    card = decision.cards[0]
    assert card.model_override == SIMPLE_ROUTE_MODEL
    assert card.provider_override == SIMPLE_ROUTE_PROVIDER
    gate = check_simple_card_form(card.title, card.body)
    assert gate["blocked"] is False, gate["text"]
    fields = parse_simple_card_form(card.body)
    assert all(fields.get(name) for name in FORM_FIELDS)


@pytest.mark.parametrize("example", COMPLEX_EXAMPLES + AMBIGUOUS_EXAMPLES)
def test_atomic_route_complex_or_ambiguous_not_routed(example):
    """Сложный/неоднозначный вход не получает ни форму, ни пин — обычная декомпозиция."""
    decision = decide_simple_route(example, None)
    assert decision.accepted is False
    assert decision.cards == ()


def test_atomic_route_compound_input_splits_into_independent_cards():
    """Составной вход из независимых результатов режется на отдельные карточки."""
    compound = (
        "Переведи договор с английского на русский\n"
        "Извлеки поля ФИО и номер паспорта из документа"
    )
    decision = decide_simple_route("Подготовить документы", compound)
    assert decision.accepted is True
    assert decision.split is True
    assert len(decision.cards) == 2
    for card in decision.cards:
        assert check_simple_card_form(card.title, card.body)["blocked"] is False
        assert card.model_override == SIMPLE_ROUTE_MODEL


def test_atomic_route_same_class_results_group_into_one_card():
    """Одинаковый класс (один вид результата) — одна карточка, канон plan_simple_cards."""
    same = "Переведи договор с английского\nПереведи инструкцию с немецкого"
    decision = decide_simple_route("Перевести документы", same)
    assert decision.accepted is True
    assert len(decision.cards) == 1


def test_atomic_route_explicit_caller_model_wins_over_route_pin():
    """Явный пин вызывающего — его собственный выбор, маршрут его не перекрывает."""
    decision = decide_simple_route(
        "Переведи текст", None,
        explicit_model="halogen-qwen3.8-flash-next", explicit_provider="halogen",
    )
    assert decision.accepted is True
    assert decision.cards[0].model_override == "halogen-qwen3.8-flash-next"
    assert decision.cards[0].provider_override == "halogen"


def test_atomic_route_decompose_mode_keeps_multi_result_on_normal_lane():
    """allow_split=False: многорезультатный вход остаётся на обычной декомпозиции."""
    compound = (
        "Переведи договор с английского на русский\n"
        "Извлеки поля ФИО и номер паспорта из документа"
    )
    decision = decide_simple_route("Подготовить документы", compound, allow_split=False)
    assert decision.accepted is False
    assert "multi_result" in decision.reason


# --- точка входа 1: инструмент kanban_create (ручная/агентская) -------------


def test_tool_handler_routes_simple_task_to_special_form(board):
    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": "Перевести абзац",
        "body": "Переведи этот абзац с английского на русский",
        "assignee": "03-software-engineer",
    }))
    assert out["ok"] is True
    assert out.get("simple_route", {}).get("class") == "translation"
    row = _row(out["task_id"])
    assert row["model_override"] == SIMPLE_ROUTE_MODEL
    assert row["provider_override"] == SIMPLE_ROUTE_PROVIDER
    assert FORM_MARKER in row["body"]
    assert check_simple_card_form(row["title"], row["body"])["blocked"] is False


def test_tool_handler_leaves_complex_task_on_normal_lane(board):
    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": "Архитектура микросервиса",
        "body": "Разработай архитектуру микросервиса и напиши код деплоя",
        "assignee": "03-software-engineer",
    }))
    assert out["ok"] is True
    assert "simple_route" not in out
    row = _row(out["task_id"])
    assert row["model_override"] is None
    assert row["provider_override"] is None
    assert FORM_MARKER not in (row["body"] or "")


def test_tool_handler_splits_compound_simple_input(board):
    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": "Подготовить документы",
        "body": ("Переведи договор с английского на русский\n"
                 "Извлеки поля ФИО и номер паспорта из документа"),
        "assignee": "03-software-engineer",
    }))
    assert out["ok"] is True
    created = out.get("simple_route", {}).get("created_ids", [])
    assert len(created) == 2, out
    for tid in created:
        row = _row(tid)
        assert row["model_override"] == SIMPLE_ROUTE_MODEL
        assert FORM_MARKER in row["body"]


# --- точка входа 2: CLI hermes kanban create (ручная) ------------------------


def _cli_namespace(**overrides) -> argparse.Namespace:
    base = dict(
        title="x", body=None, body_file=None, assignee="03-software-engineer",
        created_by=None, workspace=None, branch=None, project=None, tenant=None,
        priority=0, parent=None, triage=False, idempotency_key=None,
        max_runtime=None, skills=None, max_retries=None, model_override=None,
        provider_override=None, reasoning_effort=None, goal_mode=False,
        goal_max_turns=None, completion_contract=None, initial_status="running",
        force_form=False, json=False, no_notify=True, notify_platform=None,
        notify_chat_id=None, notify_thread_id=None,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def test_cli_create_routes_simple_task_to_special_form(board):
    from hermes_cli import kanban as kanban_cli

    rc = kanban_cli._cmd_create(_cli_namespace(
        title="Перевести абзац",
        body="Переведи этот абзац с английского на русский",
    ))
    assert rc == 0
    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT id, title, body, model_override, provider_override FROM tasks "
            "WHERE title LIKE 'Перевести%'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["model_override"] == SIMPLE_ROUTE_MODEL
    assert row["provider_override"] == SIMPLE_ROUTE_PROVIDER
    assert FORM_MARKER in row["body"]


def test_cli_create_leaves_complex_task_on_normal_lane(board):
    from hermes_cli import kanban as kanban_cli

    rc = kanban_cli._cmd_create(_cli_namespace(
        title="Архитектура микросервиса",
        body="Разработай архитектуру микросервиса и напиши код деплоя",
    ))
    assert rc == 0
    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT body, model_override, provider_override FROM tasks "
            "WHERE title = 'Архитектура микросервиса'"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["model_override"] is None
    assert row["provider_override"] is None
    assert FORM_MARKER not in (row["body"] or "")


# --- точка входа 3: декомпозиция (ручная + авто-декомпозиция диспетчера) -----


def test_decompose_simple_child_gets_form_and_qwen4_pin(board):
    with kbc.connect() as conn:
        root = kb.create_task(conn, title="rough idea", triage=True)
        child_ids = decompose_triage_task(
            conn, root, root_assignee="orchestrator",
            children=[
                {"title": "Перевести договор",
                 "body": "Переведи договор с английского на русский",
                 "assignee": "03-software-engineer"},
                {"title": "Архитектура",
                 "body": "Разработай архитектуру микросервиса и напиши код деплоя",
                 "assignee": "03-software-engineer"},
            ],
            author="decomposer",
        )
    assert child_ids is not None and len(child_ids) == 2
    simple_row = _row(child_ids[0])
    assert simple_row["model_override"] == SIMPLE_ROUTE_MODEL
    assert simple_row["provider_override"] == SIMPLE_ROUTE_PROVIDER
    assert FORM_MARKER in simple_row["body"]
    assert check_simple_card_form(simple_row["title"], simple_row["body"])["blocked"] is False
    complex_row = _row(child_ids[1])
    assert complex_row["model_override"] is None
    assert complex_row["provider_override"] is None
    assert FORM_MARKER not in (complex_row["body"] or "")


def test_decompose_simple_child_keeps_explicit_child_pin(board):
    """Явный пин ребёнка сильнее пина маршрута."""
    with kbc.connect() as conn:
        root = kb.create_task(conn, title="rough idea", triage=True)
        child_ids = decompose_triage_task(
            conn, root, root_assignee="orchestrator",
            children=[
                {"title": "Перевести договор",
                 "body": "Переведи договор с английского на русский",
                 "assignee": "03-software-engineer",
                 "model_override": "halogen-qwen3.8-flash-next",
                 "provider_override": "halogen"},
            ],
            author="decomposer",
        )
    assert child_ids is not None and len(child_ids) == 1
    row = _row(child_ids[0])
    assert row["model_override"] == "halogen-qwen3.8-flash-next"
    assert row["provider_override"] == "halogen"
    # Форма применяется, пин — явный.
    assert FORM_MARKER in row["body"]

# --- Д-2f Н-1 (t_609e3159): CLI-шов сохраняет заголовок вызывающего ----------

CLI_LONG_PREFIX = (
    "Перевод и извлечение реквизитов из договоров поставки подрядчикам по проекту (партия"
)


def test_cli_create_keeps_caller_title_verbatim_for_simple_task(board):
    """Н-1: ``hermes kanban create`` не переписывает заголовок вызывающего заголовком формы."""
    from hermes_cli import kanban as kanban_cli

    caller_title = CLI_LONG_PREFIX + " договоров, приложение №1 к заявке)"
    assert len(caller_title) > 80
    rc = kanban_cli._cmd_create(_cli_namespace(
        title=caller_title,
        body="Переведи этот абзац с английского на русский",
    ))
    assert rc == 0
    conn = kbc.connect()
    try:
        row = conn.execute(
            "SELECT id, title, model_override FROM tasks WHERE title = ?",
            (caller_title,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["title"] == caller_title
    assert row["model_override"] == SIMPLE_ROUTE_MODEL


def test_cli_create_two_long_orders_sharing_prefix_do_not_collapse(board):
    """Н-1: два разных длинных заказа через CLI — две карточки, а не одна чужая."""
    from hermes_cli import kanban as kanban_cli

    title_a = CLI_LONG_PREFIX + " договоров, приложение №1 к заявке)"
    title_b = CLI_LONG_PREFIX + " договоров, приложение №2 к заявке)"
    assert len(title_a) > 80 and len(title_b) > 80 and title_a != title_b
    assert kanban_cli._cmd_create(_cli_namespace(
        title=title_a, body="Переведи этот абзац с английского на русский")) == 0
    assert kanban_cli._cmd_create(_cli_namespace(
        title=title_b, body="Переведи этот абзац с английского на русский")) == 0
    conn = kbc.connect()
    try:
        rows = conn.execute("SELECT id, title FROM tasks ORDER BY created_at").fetchall()
    finally:
        conn.close()
    assert [r["title"] for r in rows] == [title_a, title_b]
    assert len({r["id"] for r in rows}) == 2


# --- Д-2h (t_53ac6c53): CLI plain-дубль заголовка — явный сигнал, не чужая карточка ---


def _foreign_live_card(title: str = "Перевести абзац") -> str:
    """Живая чужая карточка (assignee=writer) на временной доске."""
    conn = kbc.connect()
    try:
        return kb.create_task(conn, title=title,
                              body="чужая живая карточка", assignee="writer")
    finally:
        conn.close()


#: Подставной card-fit.py с фиксированным rc (тот же драйвер, что в
#: ``tests/hermes_cli/test_card_form_gate.py``): rc=2 → SPLIT → гейт заблокирован.
FAKE_CARD_FIT = """import sys
rc = int(sys.argv[1])
sys.stdin.read()
print("fake card-fit: rc=%d" % rc)
sys.exit(rc)
"""


@pytest.fixture
def fake_card_fit(tmp_path, monkeypatch):
    def _make(rc: int) -> None:
        driver = tmp_path / f"card-fit-fake-{rc}.py"
        driver.write_text(FAKE_CARD_FIT, encoding="utf-8")
        script = tmp_path / "card-fit.py"
        script.write_text(
            f"#!{sys.executable}\nimport runpy, sys\n"
            f"sys.argv = [{str(driver)!r}, {rc!r}] + sys.argv[1:]\n"
            f"runpy.run_path({str(driver)!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(script))
    return _make


def _foreign_snapshot(foreign: str) -> dict:
    conn = kbc.connect()
    try:
        return dict(conn.execute(
            "SELECT title, body, assignee, status, origin_platform, origin_chat_id "
            "FROM tasks WHERE id = ?", (foreign,)).fetchone())
    finally:
        conn.close()


def test_cli_create_plain_duplicate_title_json_signals_dedup_not_foreign_card(board, capsys):
    """Д-2h: plain-дубль заголовка (split=False) в CLI --json — ``deduped: true``,
    ``created_ids`` без чужого id, rc ненулевой; чужая карточка не изменена."""
    from hermes_cli import kanban as kanban_cli

    foreign = _foreign_live_card()
    before = _foreign_snapshot(foreign)

    rc = kanban_cli._cmd_create(_cli_namespace(
        title="Перевести абзац",
        body="Переведи этот абзац с английского на русский",
        json=True,
    ))
    out = capsys.readouterr().out

    assert rc != 0, f"plain-дубль не должен возвращать rc=0 (получено {rc})"
    payload = json.loads(out)
    assert payload.get("deduped") is True
    assert payload.get("duplicate_of") == foreign
    assert payload.get("created_ids") == []
    assert foreign not in (payload.get("simple_route") or {}).get("created_ids", [])

    assert _foreign_snapshot(foreign) == before, "чужая карточка изменена путём дедупа"
    conn = kbc.connect()
    try:
        n_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    finally:
        conn.close()
    assert n_tasks == 1, "plain-дубль не должен создавать новую строку"
    # Н-1 вердикта t_ba153980: событие form_gate_overridden и notify-подписка здесь
    # недостижимы (force_form=False, no_notify=True в _cli_namespace) — контракт
    # «на чужую карточку они не пишутся» проверяется в
    # test_cli_create_plain_duplicate_force_form_and_notify_leave_foreign_card_untouched,
    # где обе ветки достижимы.


def test_cli_create_plain_duplicate_force_form_and_notify_leave_foreign_card_untouched(
        board, capsys, fake_card_fit):
    """Д-2i (Н-1 вердикта t_ba153980): дубль с ``--force-form`` и notify-адресом —
    обе ветки, вакуумные в json-кейсе Д-2h, здесь достижимы: общий гейт заблокирован
    (подставной card-fit rc=2 → SPLIT), ``force_form=True`` его обходит, адрес подписки
    задан явно. Контракт: раз создания не было — событие ``form_gate_overridden``
    на чужую карточку не записано, notify-подписка не повешена, чужая карточка не изменена."""
    from hermes_cli import kanban as kanban_cli

    # Заголовок вне короткого маршрута (иначе маршрут подменил бы тело формой и
    # сработал бы простой гейт, который по построению PASS) — блокирует общий порог.
    foreign = _foreign_live_card(title="Архитектура микросервиса")
    before = _foreign_snapshot(foreign)
    fake_card_fit(2)

    rc = kanban_cli._cmd_create(_cli_namespace(
        title="Архитектура микросервиса",
        body="Разработай архитектуру микросервиса и напиши код деплоя",
        json=True, force_form=True, no_notify=False,
        notify_platform="telegram", notify_chat_id="111",
    ))
    out = capsys.readouterr().out

    assert rc != 0, f"plain-дубль не должен возвращать rc=0 (получено {rc})"
    payload = json.loads(out)
    assert payload.get("deduped") is True
    assert payload.get("duplicate_of") == foreign
    assert payload.get("created_ids") == []
    assert payload.get("notify_subscribed") is False

    assert _foreign_snapshot(foreign) == before, "чужая карточка изменена путём дедупа"
    conn = kbc.connect()
    try:
        n_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        events = [r["kind"] for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ?", (foreign,)).fetchall()]
        subs = conn.execute(
            "SELECT COUNT(*) FROM kanban_notify_subs WHERE task_id = ?", (foreign,)).fetchone()[0]
    finally:
        conn.close()
    assert n_tasks == 1, "plain-дубль не должен создавать новую строку"
    assert "form_gate_overridden" not in events, "событие обхода гейта не пишется на чужую карточку"
    assert subs == 0, "заказчик не подписывается на чужую карточку"


def test_cli_create_plain_duplicate_title_plain_output_names_foreign_card(board, capsys):
    """Д-2h: в обычном выводе — строка «дубль существующей карточки <id>» и ненулевой rc."""
    from hermes_cli import kanban as kanban_cli

    foreign = _foreign_live_card()

    rc = kanban_cli._cmd_create(_cli_namespace(
        title="Перевести абзац",
        body="Переведи этот абзац с английского на русский",
    ))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc != 0
    assert f"дубль существующей карточки {foreign}" in text
    assert "Created" not in text

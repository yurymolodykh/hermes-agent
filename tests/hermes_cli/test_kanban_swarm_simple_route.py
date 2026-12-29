"""Короткий маршрут простых задач для пользовательских worker-spec свима (карточка t_dd016a65).

Проверяет шов в ``_create_swarm_uncommitted``:
  * простой атомарный worker spec → worker-карточка по специальной форме с пинами Qwen 4;
  * составной (многорезультатный) worker spec → без маршрута (как прежде): нарезка
    воркера сломала бы топологию графа (verifier ждёт фиксированный список worker_ids);
  * служебные узлы root/verifier/synthesizer → без пинов и без специальной формы.
"""

from __future__ import annotations

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.kanban_swarm import SwarmWorkerSpec, create_swarm
from hermes_cli.simple_card_form import FORM_MARKER, check_simple_card_form
from hermes_cli.simple_route import SIMPLE_ROUTE_MODEL, SIMPLE_ROUTE_PROVIDER, decide_simple_route

SIMPLE_TITLE = "Перевести абзац"
SIMPLE_BODY = "Переведи этот абзац с английского на русский"
COMPOUND_BODY = (
    "Переведи договор с английского на русский\n"
    "Извлеки поля ФИО и номер паспорта из документа"
)


def _make_swarm(tmp_path, workers):
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        created = create_swarm(
            conn,
            goal="Map the target market and produce a decision memo.",
            workers=workers,
            verifier_assignee="reviewer",
            synthesizer_assignee="writer",
        )
        root = kb.get_task(conn, created.root_id)
        worker_cards = [kb.get_task(conn, tid) for tid in created.worker_ids]
        verifier = kb.get_task(conn, created.verifier_id)
        synthesizer = kb.get_task(conn, created.synthesizer_id)
    finally:
        conn.close()
    return created, root, worker_cards, verifier, synthesizer


def test_simple_atomic_worker_spec_gets_form_and_qwen4_pins(tmp_path):
    created, _root, workers, _verifier, _synthesizer = _make_swarm(
        tmp_path,
        [SwarmWorkerSpec(profile="translator", title=SIMPLE_TITLE, body=SIMPLE_BODY)],
    )
    assert len(created.worker_ids) == 1
    card = workers[0]
    assert card is not None
    assert card.model_override == SIMPLE_ROUTE_MODEL
    assert card.provider_override == SIMPLE_ROUTE_PROVIDER
    assert FORM_MARKER in (card.body or "")
    assert created.root_id in (card.body or "")  # context_suffix дописан как прежде
    assert check_simple_card_form(card.title, card.body)["blocked"] is False


def test_compound_worker_spec_stays_off_route(tmp_path):
    """Многорезультатный worker spec: классификатор принял, но карточек 2 — guard удерживает вне маршрута."""
    decision = decide_simple_route("Подготовить документы", COMPOUND_BODY)
    assert decision.accepted is True and len(decision.cards) == 2  # предпосылка теста
    created, _root, workers, verifier, _synthesizer = _make_swarm(
        tmp_path,
        [SwarmWorkerSpec(profile="translator", title="Подготовить документы", body=COMPOUND_BODY)],
    )
    assert len(created.worker_ids) == 1
    card = workers[0]
    assert card is not None
    assert card.model_override is None
    assert card.provider_override is None
    assert FORM_MARKER not in (card.body or "")
    assert card.title == "Подготовить документы"
    assert COMPOUND_BODY in (card.body or "")
    assert created.verifier_id
    assert verifier is not None


def test_service_nodes_stay_out_of_route(tmp_path):
    """root/verifier/synthesizer — служебные узлы: без пинов и без специальной формы."""
    created, root, workers, verifier, synthesizer = _make_swarm(
        tmp_path,
        [SwarmWorkerSpec(profile="translator", title=SIMPLE_TITLE, body=SIMPLE_BODY)],
    )
    assert root is not None and verifier is not None and synthesizer is not None
    for node in (root, verifier, synthesizer):
        assert node.model_override is None, node.id
        assert node.provider_override is None, node.id
        assert FORM_MARKER not in (node.body or ""), node.id
    # Топология не изменилась: root → worker → verifier → synthesizer.
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        worker_id = created.worker_ids[0]
        assert kb.parent_ids(conn, worker_id) == [created.root_id]
        assert kb.parent_ids(conn, created.verifier_id) == [created.worker_ids[0]]
        assert kb.parent_ids(conn, created.synthesizer_id) == [created.verifier_id]
    finally:
        conn.close()
    # Простой воркер при этом маршрутизирован.
    simple = workers[0]
    assert simple is not None
    assert simple.model_override == SIMPLE_ROUTE_MODEL


# --- Д-2e (t_0e9d6fd3): Д-2б F1 — заголовок узла свима ----------------------

LONG_PREFIX = (
    "Перевод и извлечение реквизитов из договоров поставки подрядчикам по проекту (партия"
)


def _seed_card(tmp_path, title: str) -> str:
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        return kb.create_task(conn, title=title, body="чужая живая карточка", assignee="writer")
    finally:
        conn.close()


def test_workers_sharing_long_prefix_keep_spec_title_and_distinct_ids(tmp_path):
    """Д-2б F1: заголовок worker-узла = spec.title; два spec с общим префиксом — два разных id."""
    titles = [LONG_PREFIX + " №1)", LONG_PREFIX + " №2)"]
    created, _root, workers, verifier, _synth = _make_swarm(tmp_path, [
        SwarmWorkerSpec(profile="translator", title=titles[0], body=SIMPLE_BODY),
        SwarmWorkerSpec(profile="translator", title=titles[1],
                        body="Переведи эту главу с английского на русский"),
    ])
    assert len(created.worker_ids) == 2
    assert len(set(created.worker_ids)) == 2
    cards = [w for w in workers if w is not None]
    assert len(cards) == 2
    assert [w.title for w in cards] == titles
    assert all(w.model_override == SIMPLE_ROUTE_MODEL for w in cards)
    assert verifier is not None
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        assert set(kb.parent_ids(conn, created.verifier_id)) == set(created.worker_ids)
        for wid in created.worker_ids:
            assert kb.parent_ids(conn, wid) == [created.root_id]
    finally:
        conn.close()


def test_worker_does_not_grab_foreign_card_with_routed_title(tmp_path):
    """Д-2б F1: занятый усечённый заголовок маршрута не делает worker чужой карточкой."""
    spec_title = (LONG_PREFIX + " договоров, приложение №1 к заявке)")
    decision = decide_simple_route(spec_title, SIMPLE_BODY)
    assert decision.accepted is True and len(decision.cards) == 1  # предпосылка теста
    route_title = decision.cards[0].title
    assert route_title != spec_title  # маршрут усекает заголовок формы
    foreign = _seed_card(tmp_path, route_title)

    created, _root, workers, _verifier, _synth = _make_swarm(tmp_path, [
        SwarmWorkerSpec(profile="translator", title=spec_title, body=SIMPLE_BODY),
    ])
    card = workers[0]
    assert card is not None
    assert created.worker_ids == [card.id]
    assert card.id != foreign
    assert card.title == spec_title
    assert card.assignee == "translator"
    assert card.model_override == SIMPLE_ROUTE_MODEL
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        assert kb.parent_ids(conn, card.id) == [created.root_id]
        foreign_card = kb.get_task(conn, foreign)
        assert foreign_card is not None and foreign_card.assignee == "writer"
    finally:
        conn.close()


def test_duplicate_worker_id_is_swarm_error(tmp_path):
    """Д-2б F1: дубль заголовка worker-spec → ValueError свима, граф не наполовину не создан."""
    import pytest

    with pytest.raises(ValueError, match="не создана"):
        _make_swarm(tmp_path, [
            SwarmWorkerSpec(profile="translator", title=LONG_PREFIX + " №1)", body=SIMPLE_BODY),
            SwarmWorkerSpec(profile="translator", title=LONG_PREFIX + " №1)",
                            body="Переведи эту главу с английского на русский"),
        ])
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    finally:
        conn.close()


def test_worker_colliding_with_foreign_live_card_is_swarm_error(tmp_path):
    """Д-2б F1: совпадение с существующей карточкой — ошибка свима, не тихий чужой id."""
    import pytest

    foreign = _seed_card(tmp_path, SIMPLE_TITLE)
    with pytest.raises(ValueError, match=foreign):
        _make_swarm(tmp_path, [
            SwarmWorkerSpec(profile="translator", title=SIMPLE_TITLE, body=SIMPLE_BODY),
        ])


def test_swarm_route_classifier_exception_falls_back_to_legacy_spec(tmp_path, monkeypatch):
    """Д-2б/F4-класс: исключение классификатора не ломает создание свима — узел без маршрута."""
    from hermes_cli import simple_route

    def boom(*args, **kwargs):
        raise RuntimeError("классификатор сломан")

    monkeypatch.setattr(simple_route, "decide_simple_route", boom)
    created, _root, workers, _verifier, _synth = _make_swarm(tmp_path, [
        SwarmWorkerSpec(profile="translator", title=SIMPLE_TITLE, body=SIMPLE_BODY),
    ])
    assert len(created.worker_ids) == 1
    card = workers[0]
    assert card is not None
    assert card.model_override is None
    assert (card.body or "").startswith(SIMPLE_BODY)  # тело spec + context_suffix
    assert FORM_MARKER not in (card.body or "")


# --- Д-2f Н-2 (t_609e3159): служебные узлы свима не схлопываются с worker-ом ---


def test_worker_titled_like_verifier_does_not_swallow_verifier_node(tmp_path):
    """Н-2: worker с заголовком по умолчанию verifier'а — ошибка свима, не дубль id."""
    import pytest

    with pytest.raises(ValueError, match="verifier"):
        _make_swarm(tmp_path, [
            SwarmWorkerSpec(
                profile="reviewer", title="Verify swarm outputs",
                body="Review every worker handoff and answer."),
        ])
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        # Частичный граф откачен: ни root, ни worker не остались в живых.
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    finally:
        conn.close()


def test_synthesizer_colliding_with_existing_card_is_swarm_error(tmp_path):
    """Н-2: synthesizer, совпавший с чужой живой карточкой по заголовку, — ошибка свима."""
    import pytest

    foreign = _seed_card(tmp_path, "Synthesize swarm outputs")
    with pytest.raises(ValueError, match="synthesizer"):
        _make_swarm(tmp_path, [
            SwarmWorkerSpec(profile="translator", title=SIMPLE_TITLE, body=SIMPLE_BODY),
        ])
    conn = kbc.connect(tmp_path / "kanban.db")
    try:
        again = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE id = ?", (foreign,)).fetchone()[0]
    finally:
        conn.close()
    assert again == 1

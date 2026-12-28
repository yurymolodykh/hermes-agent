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

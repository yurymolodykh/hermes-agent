"""Triage is repaired by a mechanism, not by waiting for the owner.

Owner ruling 12.12.2026 (durable/kanban/orchestrator-auto-triage.md §6): a card the
lifetime gate sent to ``triage`` gets a decision card; the ``ТРИАЖ-АВТОПРАВКА`` marker
is applied automatically inside the §6 boundaries, everything else escalates to the
owner with one question. Cards a human filed directly into ``triage`` are out of scope.

Pinned here (the acceptance list of the ruling):

1. one decision card per ``sent_to_triage`` card — a repeat tick creates no second one;
2. a card created straight in ``triage`` is untouched;
3. ``triage_repair: false`` → the tick does nothing;
4. marker "да" → prescription block into the body, the card returns to work, event
   ``triage_auto_repaired``;
5. the same card back in ``triage`` after the repair → no second repair, escalation,
   no new decision card;
6. marker "нет" / no marker / 3 files / changed criterion → the card stays in
   ``triage``, one ``ВОПРОС ВЛАДЕЛЬЦУ`` comment, one ``triage_escalated_owner`` event;
7. depth 1: a failed decision card is an analysis card and gets no decision card itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_triage_repair as trr

YES_MARKER = (
    "ТРИАЖ-АВТОПРАВКА: да\n"
    "ФАЙЛЫ: hermes_cli/foo.py\n"
    "КРИТЕРИЙ: без изменений\n"
    "РЕШЕНИЕ: заменить foo на bar в gather()"
)


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from hermes_cli import kanban_card_lifetime as kbl
    from hermes_cli import kanban_db_sizing as kbs

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(kbs, "GATE_SINCE", 0)
    # Config isolation: the mechanism's own contract, not the host's kanban section.
    monkeypatch.setattr(kbl, "_kanban_section", lambda: {"analysis_max_rounds": 2})
    # The mandate is read live from the protocol file; the suite forbids touching the
    # real home, so point the reference at a fixture protocol with a §6 of its own.
    protocol = home / "protocol.md"
    protocol.write_text(
        "§1–5 пропуск\n\n## 6. Автоправка\nТЕСТ-МАНДАТ §6\n\n## 7. Другое\nне мандат\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(trr, "PROTOCOL_REFERENCE", str(protocol))
    kb.init_db()
    return home


def _machine_triage(conn, task_id: str) -> None:
    """Put ``task_id`` in triage the way the lifetime gate does: status + event."""
    conn.execute("UPDATE tasks SET status = 'triage' WHERE id = ?", (task_id,))
    kb._append_event(
        conn, task_id, "sent_to_triage",
        {"reason": "test", "analysis_limit_reached": 2},
    )
    conn.commit()


def _events(conn, task_id: str, kind: str) -> list:
    return conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ?",
        (task_id, kind),
    ).fetchall()


def _decision_cards(conn, task_id: str) -> list:
    """Cards linked as parents of ``task_id`` whose ``analysis_of`` names it as a
    triage-repair target — the mechanism's own decision cards only."""
    return conn.execute(
        "SELECT p.id FROM task_links l JOIN tasks p ON p.id = l.parent_id "
        "WHERE l.child_id = ? AND EXISTS (SELECT 1 FROM task_events e "
        "  WHERE e.task_id = p.id AND e.kind = 'analysis_of' "
        "  AND json_extract(e.payload, '$.analysis_of') = ? "
        "  AND json_extract(e.payload, '$.analysis_kind') = 'triage_repair')",
        (task_id, task_id),
    ).fetchall()


def _comments(conn, task_id: str) -> list:
    return conn.execute(
        "SELECT body FROM task_comments WHERE task_id = ?", (task_id,)
    ).fetchall()


def _triaged_card(conn, title: str = "застрявшая карточка") -> str:
    tid = kb.create_task(
        conn, title=title, assignee="03-software-engineer",
        created_by="operator-01", body="старое тело",
    )
    _machine_triage(conn, tid)
    return tid


def _close_decision_card(conn, card_id: str, *, summary: str | None = None, result: str | None = None) -> None:
    kb.claim_task(conn, card_id)
    kb.complete_task(conn, card_id, summary=summary, result=result)


def test_one_decision_card_per_triaged_card(kanban_home: Path) -> None:
    """Repeat ticks never duplicate the decision card; the routing is journaled once."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)

        assert trr.triage_repair_tick(conn) == 1
        cards = _decision_cards(conn, tid)
        assert len(cards) == 1
        card_id = cards[0]["id"]

        card = kb.get_task(conn, card_id)
        assert card is not None and card.body is not None
        assert card.assignee == "01-orchestrator"
        assert "## Мандат" in card.body and "ТЕСТ-МАНДАТ §6" in card.body
        assert "не мандат" not in card.body, "only §6 goes into the mandate block"
        assert card_id in kb.parent_ids(conn, tid)
        assert kb.get_task(conn, tid).status == "triage", "the stuck card waits for its decision"

        routed = _events(conn, tid, "triage_repair_routed")
        assert len(routed) == 1
        assert json.loads(routed[0]["payload"])["analysis_card"] == card_id
        aev = json.loads(_events(conn, card_id, "analysis_of")[0]["payload"])
        assert aev["analysis_of"] == tid and aev["analysis_kind"] == "triage_repair"

        assert trr.triage_repair_tick(conn) == 0, "an open decision card blocks a second one"
        assert len(_decision_cards(conn, tid)) == 1
        assert len(_events(conn, tid, "triage_repair_routed")) == 1


def test_card_filed_directly_into_triage_is_untouched(kanban_home: Path) -> None:
    """The mechanism owns only machine triage (``sent_to_triage``); the human path stays
    on specify/decompose — the boundary the owner ruling draws."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="создана сразу в триаже", assignee="01-orchestrator",
            created_by="operator-01", triage=True,
        )
        assert trr.triage_repair_tick(conn) == 0
        assert kb.get_task(conn, tid).status == "triage"
        assert not _decision_cards(conn, tid)
        assert not _events(conn, tid, "triage_repair_routed")


def test_disabled_toggle_makes_the_tick_a_noop(kanban_home: Path) -> None:
    """``kanban.triage_repair: false`` → the tick returns 0 and writes nothing."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        tasks_before = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]

        assert trr.triage_repair_tick(conn, enabled=False) == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"] == tasks_before
        assert not _events(conn, tid, "triage_repair_routed")


def test_toggle_resolved_from_config_controls_the_tick(kanban_home: Path) -> None:
    """L3: the disable path through ``_resolve_triage_repair_settings`` (the live config
    read the dispatcher uses), not just the ``enabled=False`` argument directly."""
    from gateway.kanban_watchers_common import _resolve_triage_repair_settings

    assert _resolve_triage_repair_settings(lambda: {"kanban": {"triage_repair": False}}) == (
        False, 1, 2,
    )
    assert _resolve_triage_repair_settings(lambda: {"kanban": {}}) == (True, 1, 2)
    assert _resolve_triage_repair_settings(lambda: {"kanban": {"triage_repair": True,
        "triage_repair_max_rounds": 3, "triage_repair_per_tick": 5}}) == (True, 3, 5)
    # A config read error fails safe to disabled.
    def _boom() -> dict:
        raise RuntimeError("config unreadable")
    assert _resolve_triage_repair_settings(_boom) == (False, 1, 2)


def test_yes_marker_applies_the_prescription(kanban_home: Path) -> None:
    """Marker "да" inside the §6 boundaries → prescription block into the body, the
    card returns to work, event ``triage_auto_repaired``."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]
        _close_decision_card(conn, card_id, summary=YES_MARKER)

        assert trr.triage_repair_tick(conn) == 1

        task = kb.get_task(conn, tid)
        assert task is not None
        assert task.status in ("todo", "ready"), task.status
        assert "старое тело" in task.body
        assert "## ПРЕДПИСАНИЕ (автоправка 1)" in task.body
        assert "РЕШЕНИЕ: заменить foo на bar в gather()" in task.body
        assert "ФАЙЛЫ: hermes_cli/foo.py" in task.body

        repaired = _events(conn, tid, "triage_auto_repaired")
        assert len(repaired) == 1
        payload = json.loads(repaired[0]["payload"])
        assert payload["analysis_card"] == card_id
        assert payload["files"] == ["hermes_cli/foo.py"]
        assert payload["round"] == 1


def test_second_failure_after_repair_escalates_without_a_second_repair(kanban_home: Path) -> None:
    """The budget is one auto-repair between body rebuilds; the same defect back in
    triage escalates — no second repair, no new decision card."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]
        _close_decision_card(conn, card_id, summary=YES_MARKER)
        assert trr.triage_repair_tick(conn) == 1

        _machine_triage(conn, tid)  # the same defect again, no body rebuild
        assert trr.triage_repair_tick(conn) == 1

        repaired_task = kb.get_task(conn, tid)
        assert repaired_task is not None and repaired_task.status == "triage"
        assert len(_decision_cards(conn, tid)) == 1, "no second decision card"
        assert len(_events(conn, tid, "triage_auto_repaired")) == 1, "no second repair"
        assert len(_events(conn, tid, "triage_escalated_owner")) == 1
        assert any(
            c["body"].startswith(trr.ESCALATION_PREFIX) for c in _comments(conn, tid)
        )
        # The escalation is final between rebuilds: a third tick writes nothing more.
        assert trr.triage_repair_tick(conn) == 0
        assert len(_events(conn, tid, "triage_escalated_owner")) == 1


@pytest.mark.parametrize("marker,expect_question", [
    (
        "ТРИАЖ-АВТОПРАВКА: нет\nВОПРОС ВЛАДЕЛЬЦУ: какой профиль назначить?",
        "какой профиль назначить?",
    ),
    ("обычный итог разбора без какого-либо маркера", trr._UNRECOGNIZED_QUESTION),
    (
        "ТРИАЖ-АВТОПРАВКА: да\nФАЙЛЫ: a.py, b.py, c.py\nКРИТЕРИЙ: без изменений\nРЕШЕНИЕ: всё переписать",
        trr._UNRECOGNIZED_QUESTION,
    ),
    (
        "ТРИАЖ-АВТОПРАВКА: да\nФАЙЛЫ: a.py\nКРИТЕРИЙ: изменён\nРЕШЕНИЕ: сузить объём",
        trr._UNRECOGNIZED_QUESTION,
    ),
])
def test_fail_safe_escalation_keeps_the_card_in_triage(
    kanban_home: Path, marker: str, expect_question: str,
) -> None:
    """"нет", a missing marker and out-of-boundary "да" all escalate: the card stays in
    ``triage`` untouched, one comment, one event."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]
        _close_decision_card(conn, card_id, summary=marker)

        status_before = kb.get_task(conn, tid).status
        assert trr.triage_repair_tick(conn) == 1

        task = kb.get_task(conn, tid)
        assert task is not None
        assert task.status == status_before == "triage"
        assert not _events(conn, tid, "triage_auto_repaired")
        escalated = _events(conn, tid, "triage_escalated_owner")
        assert len(escalated) == 1
        assert json.loads(escalated[0]["payload"])["question"] == expect_question
        owner_comments = [
            c["body"] for c in _comments(conn, tid)
            if c["body"].startswith(trr.ESCALATION_PREFIX)
        ]
        assert len(owner_comments) == 1
        assert expect_question in owner_comments[0]


def test_marker_read_from_last_comment_when_summary_carries_none(kanban_home: Path) -> None:
    """The §6 contract: the marker lives in the summary, at its absence in the last
    comment of the decision card."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]
        _close_decision_card(conn, card_id, result="готово")
        conn.execute("UPDATE task_runs SET summary = NULL WHERE task_id = ?", (card_id,))
        kb.add_comment(conn, card_id, "01-orchestrator", YES_MARKER)
        conn.commit()

        assert trr.triage_repair_tick(conn) == 1
        assert kb.get_task(conn, tid).status in ("todo", "ready")
        assert len(_events(conn, tid, "triage_auto_repaired")) == 1


def test_escalated_and_pending_cards_do_not_starve_a_fresh_one(kanban_home: Path) -> None:
    """D1: ``per_tick`` counts actions, not scanned cards. Already-escalated cards and
    cards with an open decision card must not consume the slot of a fresh one — the
    fresh card gets its decision card on the first tick."""
    with kbc.connect() as conn:
        # Two cards already escalated (they stay in triage forever) ...
        escalated_1 = _triaged_card(conn, title="эскалированная 1")
        assert trr.triage_repair_tick(conn) == 1
        c1 = _decision_cards(conn, escalated_1)[0]["id"]
        _close_decision_card(conn, c1, summary="ТРИАЖ-АВТОПРАВКА: нет\nВОПРОС ВЛАДЕЛЬЦУ: кто?")
        assert trr.triage_repair_tick(conn) == 1  # escalates escalated_1

        escalated_2 = _triaged_card(conn, title="эскалированная 2")
        assert trr.triage_repair_tick(conn) == 1
        c2 = _decision_cards(conn, escalated_2)[0]["id"]
        _close_decision_card(conn, c2, summary="ТРИАЖ-АВТОПРАВКА: нет\nВОПРОС ВЛАДЕЛЬЦУ: кто?")
        assert trr.triage_repair_tick(conn) == 1  # escalates escalated_2

        # ... plus one fresh card. With per_tick=2 the fresh one must still get a
        # decision card on the next tick; the escalated pair is filtered before LIMIT.
        fresh = _triaged_card(conn, title="свежая")
        assert trr.triage_repair_tick(conn, per_tick=2) == 1
        assert len(_decision_cards(conn, fresh)) == 1
        assert len(_events(conn, fresh, "triage_repair_routed")) == 1


def test_open_decision_cards_do_not_starve_a_fresh_one(kanban_home: Path) -> None:
    """D1: two cards with still-open decision cards (pending), plus a fresh one —
    per_tick=2 must route the fresh one instead of spending both slots on the pending."""
    with kbc.connect() as conn:
        pending_1 = _triaged_card(conn, title="ожидающая 1")
        pending_2 = _triaged_card(conn, title="ожидающая 2")
        assert trr.triage_repair_tick(conn, per_tick=2) == 2
        assert len(_decision_cards(conn, pending_1)) == 1
        assert len(_decision_cards(conn, pending_2)) == 1

        fresh = _triaged_card(conn, title="свежая открытая")
        assert trr.triage_repair_tick(conn, per_tick=2) == 1
        assert len(_decision_cards(conn, fresh)) == 1
        assert len(_events(conn, fresh, "triage_repair_routed")) == 1
        assert len(_events(conn, pending_1, "triage_repair_routed")) == 1, "pending stays pending"


def test_decision_card_in_triage_escalates_the_stuck_card(kanban_home: Path) -> None:
    """D2: if the decision card itself falls to triage, the stuck card must not wait
    behind it forever — it escalates to the owner without a new decision card."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]

        _machine_triage(conn, card_id)  # the decision card itself went to triage
        assert trr.triage_repair_tick(conn) == 1

        task = kb.get_task(conn, tid)
        assert task is not None and task.status == "triage", "stuck card stays in triage"
        assert len(_decision_cards(conn, tid)) == 1, "no new decision card"
        escalated = _events(conn, tid, "triage_escalated_owner")
        assert len(escalated) == 1
        assert json.loads(escalated[0]["payload"])["question"] == trr._DECISION_TRIAGED_QUESTION
        assert any(
            c["body"].startswith(trr.ESCALATION_PREFIX) for c in _comments(conn, tid)
        )
        # Escalated now: the next tick writes nothing more for this card.
        assert trr.triage_repair_tick(conn) == 0
        assert len(_events(conn, tid, "triage_escalated_owner")) == 1


def test_failed_decision_card_gets_no_decision_card_of_its_own(kanban_home: Path) -> None:
    """Depth 1: a decision card is an analysis card; sent to triage it must not spawn a
    nested decision card (the same leaf rule as the lifetime gate) — and per D2 the
    stuck card behind it escalates instead of waiting forever."""
    with kbc.connect() as conn:
        tid = _triaged_card(conn)
        assert trr.triage_repair_tick(conn) == 1
        card_id = _decision_cards(conn, tid)[0]["id"]

        _machine_triage(conn, card_id)
        assert trr.triage_repair_tick(conn) == 1, "the stuck card escalates (D2)"
        assert not _decision_cards(conn, card_id)
        assert not _events(conn, card_id, "triage_repair_routed")
        failed_card = kb.get_task(conn, card_id)
        assert failed_card is not None and failed_card.status == "triage"
        # The stuck card is escalated to the owner; it stays in triage.
        stuck = kb.get_task(conn, tid)
        assert stuck is not None and stuck.status == "triage"
        assert len(_events(conn, tid, "triage_escalated_owner")) == 1


def test_marker_parser_boundaries() -> None:
    """The parser unit: "да" is only "да" when every §6 line holds; anything else is
    "нет" (fail-safe)."""
    assert trr.parse_marker(YES_MARKER).yes is True
    assert trr.parse_marker("").yes is False
    assert trr.parse_marker(None).yes is False
    assert trr.parse_marker("ТРИАЖ-АВТОПРАВКА: может быть").yes is False
    assert trr.parse_marker("ТРИАЖ-АВТОПРАВКА: да\nФАЙЛЫ: a.py\nКРИТЕРИЙ: без изменений").yes is False
    assert trr.parse_marker(
        "ТРИАЖ-АВТОПРАВКА: да\nФАЙЛЫ: \nКРИТЕРИЙ: без изменений\nРЕШЕНИЕ: x"
    ).yes is False
    two_files = trr.parse_marker(
        "ТРИАЖ-АВТОПРАВКА: да\nФАЙЛЫ: a.py, tests/test_a.py\nКРИТЕРИЙ: без изменений\nРЕШЕНИЕ: x"
    )
    assert two_files.yes is True and two_files.files == ["a.py", "tests/test_a.py"]

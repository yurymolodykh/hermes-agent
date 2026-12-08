"""The blocking card-size gate, end to end on a temp board.

The advisory (``test_kanban_promotion_sizing.py``) measures a card and says nothing
else. The gate answers the next question — may this card enter ``ready`` at all — and
this file pins all four routes a card can take into the lane it might not leave:
promotion by the dispatcher's tick, promotion by an operator, birth already ``ready``,
and a body edited after the card was sized. The fifth test pins the lifetime rule that
takes a card out of the lane after it has spent its budget.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hermes_cli import kanban_card_lifetime as kbl
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_sizing as kbs

BIG = "## Приёмка\n" + "".join(f"- критерий {i}\n" for i in range(9))
SMALL = "## Приёмка\n- один критерий\n- второй критерий\n"
OVERRIDE = BIG + "\nРАЗМЕР-ОБОСНОВАНИЕ: одна поставка, резать нечего\n"


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated board with the gate live for every card created in the test."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(kbs, "GATE_SINCE", 0)
    kb.init_db()
    return home


def _gate_comments(conn, task_id: str) -> list:
    return [
        r for r in conn.execute(
            "SELECT body FROM task_comments WHERE task_id = ? AND body LIKE ?",
            (task_id, kbs.GATE_COMMENT_TAG + "%"),
        )
    ]


def test_dispatcher_tick_does_not_promote_an_oversized_card(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="parent", assignee="03-software-engineer")
        child = kb.create_task(
            conn, title="child", body=BIG, assignee="03-software-engineer",
            parents=[parent],
        )
        # Behind an open parent the ``todo`` is honest: the wait is real.
        assert kb.get_task(conn, child).status == "todo"

        kb.claim_task(conn, parent)
        assert kb.complete_task(conn, parent, summary="done")

        card = kb.get_task(conn, child)
        assert card.status != "todo", "the gate must not leave the card looking like a parent wait"
        assert card.status == "blocked"
        assert card.block_kind == "needs_input"
        assert kbs.promotion_refusal(conn, child) is not None
        assert len(_gate_comments(conn, child)) == 1

        # The park is sticky: a plain tick never promotes it back into the lane.
        kb.recompute_ready(conn)
        assert kb.get_task(conn, child).status == "blocked"
        assert len(_gate_comments(conn, child)) == 1, "one note per card"


def test_operator_promote_is_refused_with_the_reason(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="cli card", body=BIG, assignee="03-software-engineer",
            initial_status="blocked",
        )
        ok, err = kb.promote_task(conn, tid, actor="operator")

        assert not ok
        assert "card size gate" in err and "split" in err
        card = kb.get_task(conn, tid)
        assert card.status == "blocked"
        assert card.block_kind is None, "an operator's own 'blocked' was never the gate's"


def test_a_card_born_ready_is_parked_not_left_in_todo(kanban_home: Path) -> None:
    """The CLI default resolves to ``ready`` with no open parents; it must not slip by."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="cli big card", body=BIG, assignee="03-software-engineer",
            created_by="operator-01",
        )
        card = kb.get_task(conn, tid)
        assert card.status == "blocked"
        assert card.block_kind == "needs_input"
        assert len(_gate_comments(conn, tid)) == 1


def test_a_card_that_fits_is_untouched(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="cli small card", body=SMALL, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "ready"
        assert _gate_comments(conn, tid) == []


def test_override_marker_opens_the_gate(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="deliberate", body=OVERRIDE, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "ready"
        assert _gate_comments(conn, tid) == []


def test_editing_a_body_back_over_the_line_demotes_the_card(kanban_home: Path) -> None:
    """The fattening-after-creation hole: ``t_d5be3b9a`` was edited six minutes in."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="grows later", body=SMALL, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "ready"

        assert kb.edit_task(conn, tid, body=BIG)

        assert kb.get_task(conn, tid).status == "todo"
        assert len(_gate_comments(conn, tid)) == 1


def test_editing_the_body_back_within_the_threshold_releases_the_park(kanban_home: Path) -> None:
    """The judgement is on record and stale after an edit; narrowing must release it."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="narrowed later", body=BIG, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "blocked"
        assert len(_gate_comments(conn, tid)) == 1

        assert kb.edit_task(conn, tid, body=SMALL)

        card = kb.get_task(conn, tid)
        assert card.status == "todo", "not 'blocked': the gate no longer holds it"
        assert card.block_kind is None
        assert _gate_comments(conn, tid) == [], (
            "a ``todo`` card carrying the tag is what 'silently delayed' means"
        )
        kb.recompute_ready(conn)
        assert kb.get_task(conn, tid).status == "ready"


def test_the_override_marker_releases_a_parked_card(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="exception written down", body=BIG,
            assignee="03-software-engineer", created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "blocked"

        assert kb.edit_task(conn, tid, body=OVERRIDE)

        assert kb.get_task(conn, tid).status == "todo"
        kb.recompute_ready(conn)
        assert kb.get_task(conn, tid).status == "ready"


def test_unblock_refuses_a_parked_card_that_still_does_not_fit(kanban_home: Path) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="still big", body=BIG, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "blocked"

        # A blind unblock would hand the same oversized card to a worker one click
        # later: the park is re-examined, not waved through.
        assert kb.unblock_task(conn, tid) is False
        assert kb.get_task(conn, tid).status == "blocked"
        assert kbs.parked_by_gate(conn, tid)

        # Narrowing the card IS the answer to the refusal, and it releases on its own.
        kb.edit_task(conn, tid, body=SMALL)
        assert kb.get_task(conn, tid).status == "todo"
        assert not kbs.parked_by_gate(conn, tid)
        kb.recompute_ready(conn)
        assert kb.get_task(conn, tid).status == "ready"


def test_a_human_needs_input_block_is_never_released_by_an_edit(kanban_home: Path) -> None:
    """The gate only retires its own park: an operator's question keeps its answer."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="needs a decision", body=SMALL, assignee="03-software-engineer",
            created_by="operator-01",
        )
        assert kb.get_task(conn, tid).status == "ready"
        assert kb.block_task(conn, tid, reason="какой провайдер?", kind="needs_input")

        kb.edit_task(conn, tid, body=SMALL + "\nдополнение\n")

        card = kb.get_task(conn, tid)
        assert card.status == "blocked"
        assert card.block_kind == "needs_input"


def test_a_card_that_used_its_lifetime_budget_is_routed_to_analysis(kanban_home: Path) -> None:
    """Three runs on the same card is a misshapen card, not a stuck worker."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="repeat offender", body=SMALL, assignee="03-software-engineer",
            created_by="operator-01",
        )
        now = int(time.time())
        for i in range(kbl.RUNS_LIMIT):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid, "03-software-engineer", "failed", "timed_out", now - 100 + i,
                 now - 50 + i, "Iteration budget exhausted (180/180)"),
            )
        conn.commit()
        assert kbl.lifetime_stats(conn, tid)["runs"] >= kbl.RUNS_LIMIT

        escalation = kbl.escalate_if_stuck(conn, tid)

        assert escalation is not None, "the lifetime rule must fire on the third run"
        # The action is a разбор card, not a park: the routing itself is pinned in
        # test_kanban_card_lifetime_analysis.py.
        assert escalation.kind == "analysis"
        assert kb.get_task(conn, tid).status == "todo"
        assert escalation.analysis_card in kb.parent_ids(conn, tid)
        assert kbl.escalate_if_stuck(conn, tid) is None, "escalation happens once"


def test_editing_the_body_restarts_the_lifetime_clock(kanban_home: Path) -> None:
    """A rebuilt card earns a fresh budget; the edit is the operator's reset."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="rebuilt", body=SMALL, assignee="03-software-engineer",
            created_by="operator-01",
        )
        now = int(time.time())
        for i in range(kbl.RUNS_LIMIT):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid, "03-software-engineer", "failed", "timed_out", now - 100 + i,
                 now - 50 + i, "Iteration budget exhausted (180/180)"),
            )
        conn.commit()

        kb.edit_task(conn, tid, body=SMALL + "\nПЕРЕСБОРКА: сузили тело\n")
        conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (now, tid))
        conn.commit()

        assert kbl.escalate_if_stuck(conn, tid) is None


def test_a_wide_review_return_is_noted_once(kanban_home: Path) -> None:
    """More than four edit items is new volume, not a fix: say so where it is read."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="returned", body=SMALL,
                             assignee="03-software-engineer")

        assert kbs.count_return_items("- одно\n- два\n1. три\n2) четыре") == 4
        assert kbs.count_return_items("переделай по-человечески") == 0

        assert kbs.note_wide_return(conn, tid, kbs.RETURN_ITEM_LIMIT + 2, author="09")
        assert not kbs.note_wide_return(conn, tid, 9, author="09"), "one note per card"

        notes = [
            r for r in conn.execute(
                "SELECT body FROM task_comments WHERE task_id = ? AND body LIKE ?",
                (tid, kbs.WIDE_RETURN_COMMENT_TAG + "%"),
            )
        ]
        assert len(notes) == 1
        assert str(kbs.RETURN_ITEM_LIMIT + 2) in notes[0][0]


def test_a_wait_is_not_an_attempt(kanban_home: Path) -> None:
    """Three dependency waits are not three runs: a waiting card must still start."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="waiter", body=SMALL,
                             assignee="03-software-engineer")
        now = int(time.time())
        for i in range(kbl.RUNS_LIMIT):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at)"
                " VALUES (?, ?, 'blocked', 'blocked', ?)",
                (tid, "03-software-engineer", now + i),
            )
        conn.commit()

        assert kbl.lifetime_stats(conn, tid)["runs"] == 0
        assert kbl.escalate_if_stuck(conn, tid) is None
        assert kb.get_task(conn, tid).status != "triage"


def _record_return_to_work(conn, task_id: str, kind: str) -> None:
    """Write the event a разбор/ревью leaves when it hands the card back to work."""
    conn.execute(
        "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
        (task_id, kind, '{"implementer": "03-software-engineer"}', int(time.time())),
    )
    conn.commit()


@pytest.mark.parametrize(
    "event_kind",
    ["changes_requested", "routed_to_analysis"],
    ids=["review-return", "analysis-return"],
)
def test_a_card_a_razbor_returned_to_work_is_not_reblocked_on_promotion(
    kanban_home: Path, event_kind: str,
) -> None:
    """The gate is an authoring-time check, not a re-block of accepted work.

    A card behind an open parent sits honest in ``todo``; the разбор hands it back to
    work (``changes_requested`` for a review, ``routed_to_analysis`` for a карточка-разбор).
    Once the parent closes and the dispatcher tick promotes it, the form must not park it
    again — the body did not change, so the authoring judgement was already made.
    """
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="parent", assignee="03-software-engineer")
        child = kb.create_task(
            conn, title="returned oversized", body=BIG,
            assignee="03-software-engineer", parents=[parent],
        )
        assert kb.get_task(conn, child).status == "todo"

        _record_return_to_work(conn, child, event_kind)
        assert kbs.returned_to_work(conn, child)
        # The body is still over the line — the pure authoring refusal stands.
        assert kbs.promotion_refusal(conn, child) is not None
        # …but promotion of an already-returned card is exempt from re-gating.
        assert kbs.gate_on_promotion(conn, child) is None

        kb.claim_task(conn, parent)
        assert kb.complete_task(conn, parent, summary="done")

        kb.recompute_ready(conn)
        card = kb.get_task(conn, child)
        assert card.status == "ready", (
            "a card a разбор returned to work must not be re-blocked by the form gate"
        )
        assert card.block_kind is None
        assert _gate_comments(conn, child) == []


def test_a_returned_and_fattened_card_is_not_form_reparked_on_promotion(kanban_home: Path) -> None:
    """Point 3: the ONLY form path for a board card is body-edit; no blank form-block
    of a card a разбор returned to work — the lifetime gate governs a genuinely
    oversized one, not a repeat form verdict.
    """
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="parent", assignee="03-software-engineer")
        child = kb.create_task(
            conn, title="returned then fattened", body=SMALL,
            assignee="03-software-engineer", parents=[parent],
        )
        _record_return_to_work(conn, child, "changes_requested")

        # The author writes a fix into the body — the form's authoring path still judges
        # it (it may be demoted), but promotion of this already-returned card is not a
        # form-block of working work.
        kb.edit_task(conn, child, body=BIG)
        assert kb.get_task(conn, child).status == "todo"

        kb.claim_task(conn, parent)
        assert kb.complete_task(conn, parent, summary="done")
        kb.recompute_ready(conn)

        card = kb.get_task(conn, child)
        assert card.status != "blocked", (
            "a card a разбор returned to work must not be re-parked by the form on promotion"
        )
        assert not kbs.parked_by_gate(conn, child)

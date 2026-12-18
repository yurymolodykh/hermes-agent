"""The refiner (`specified`) ↔ gate seam: a rewritten body is not re-blocked on promotion.

The automatic triage refiner (``kanban_specify``) fleshes a one-liner into a full spec
through ``specify_triage_task``, leaving a ``specified`` event. Under the fixed counting the
refiner's reformulated body (input locators are not surfaces, and one file absolute +
relative is one surface) does not cross a threshold, so it must not be parked ``blocked``
one dispatcher tick later. This mirrors ``returned_to_work`` (П3, t_efaf2f35).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_sizing as kbs

# A body the refiner produces: TWO write files, several input locators, one relative+absolute
# pair of the same file. Under the OLD counting this was 6 "surfaces" -> split; under the
# fixed counting it is 2 -> ok. The composition of work is unchanged by a reformulation.
REFINED_BODY = (
    "## ВХОД\n"
    "- `inputs/sample_A.md`\n"
    "- `inputs/registry_B.yaml`\n"
    "- `inputs/plan_C.json`\n"
    "- `inputs/annex_D.md`\n"
    "- соответствующие реестры в `durable/policies/`\n"
    "## Работы\n"
    "- собрать файлы из раздела ВЫХОД\n"
    "## Критерии приёмки\n"
    "1. скрипт печатает число записей.\n"
    "2. реестр собирается из репозитория-первоисточника.\n"
    "## ВЫХОД\n"
    "- `/home/hermes/.hermes/durable/policies/REGISTRY.md`\n"
    "- `durable/policies/REGISTRY.md`\n"
    "- `/home/hermes/.hermes/durable/policies/policy_registry_check.py`\n"
)


def _record_refiner_rewrite(conn, task_id: str, body: bool = True) -> None:
    """The event ``specify_triage_task`` leaves when the refiner rewrote the body."""
    fields = ["body"] if body else ["title"]
    conn.execute(
        "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
        (task_id, "specified", json.dumps({"changed_fields": fields}), int(time.time())),
    )
    conn.commit()


def _gate_comments(conn, task_id: str) -> list:
    return [
        r for r in conn.execute(
            "SELECT body FROM task_comments WHERE task_id = ? AND body LIKE ?",
            (task_id, kbs.GATE_COMMENT_TAG + "%"),
        )
    ]


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(kbs, "GATE_SINCE", 0)
    kb.init_db()
    return home


def test_refiner_rewrote_body_is_true_for_a_body_rewrite(kanban_home: Path) -> None:
    """``specified`` with ``changed_fields`` containing ``body`` marks a body rewrite."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="triage idea", assignee="03-software-engineer")
        _record_refiner_rewrite(conn, tid, body=True)
        assert kbs.refiner_rewrote_body(conn, tid)
        # A ``specified`` event that did not touch the body is NOT a rewrite.
        _record_refiner_rewrite(conn, tid, body=False)
        # (last event wins for the *rewrite* marks; a later non-body event no longer marks)
        assert not kbs.refiner_rewrote_body(conn, tid)


def test_refiner_rewritten_body_that_reformulates_is_not_blocked_on_promotion(
    kanban_home: Path,
) -> None:
    """The composition-unchanged reformulation stays in work through a full tick.

    The refiner rewrites a triage one-liner (behind an open parent, ``todo``) into
    ``REFINED_BODY`` — two write files, four inputs, one abs+rel pair of the same file.
    Under the fixed counting this is 2 surfaces (not 6), so the authoring gate says the
    body fits; the ``specified`` ``body`` rewrite records that judgement at write time, and
    promotion must not re-block it. (t_efaf2f35 criterion 3.)
    """
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="parent", assignee="03-software-engineer")
        child = kb.create_task(
            conn, title="child", body=REFINED_BODY, assignee="03-software-engineer",
            parents=[parent],
        )
        assert kb.get_task(conn, child).status == "todo"

        # The body fits under the fixed counting: the pure authoring refusal is None,
        # and the refiner rewrite marks it as already judged at write time.
        _record_refiner_rewrite(conn, child, body=True)
        assert kbs.refiner_rewrote_body(conn, child)
        assert kbs.gate_on_promotion(conn, child) is None

        # A full dispatcher tick: the parent closes, ``recompute_ready`` promotes.
        kb.claim_task(conn, parent)
        assert kb.complete_task(conn, parent, summary="done")
        kb.recompute_ready(conn)

        card = kb.get_task(conn, child)
        assert card.status == "ready", (
            "a refiner-reformulated body with unchanged composition must not be "
            "re-blocked by the form gate on promotion"
        )
        assert card.block_kind is None
        assert _gate_comments(conn, child) == []

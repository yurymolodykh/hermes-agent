"""A DB guard's refusal must read as one line, not a traceback.

The board carries a priority-band trigger (``trg_priority_band_upd``) that answers an
out-of-band ``UPDATE`` with ``RAISE(ABORT, 'kanban: priority out of band …')``. SQLite
delivers that as ``sqlite3.IntegrityError``; unhandled it reached the operator as a
traceback out of ``kanban_db.edit_task``. The refusal itself is correct and must stay
(card t_3893e8a0 proved rc=1, the field unchanged and no ``reprioritized`` event), so
these tests pin both halves: a clean one-line refusal for a value outside the band, and
an unchanged success path inside it.

The live board's triggers are not touched here: the test builds its own board under a
temporary ``HERMES_KANBAN_HOME`` and installs the same two triggers on that copy.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

LOW, HIGH = 102, 125

# Verbatim shape of the live pair (02-hermes-platform, priority-band.md §8): INSERT clamps
# to the nearest edge, UPDATE refuses so a requested value is never silently replaced.
_BAND_DDL = (
    f"""
    CREATE TRIGGER trg_priority_band_ins
    AFTER INSERT ON tasks
    WHEN new.priority < {LOW} OR new.priority > {HIGH}
    BEGIN
      UPDATE tasks SET priority = CASE WHEN new.priority < {LOW} THEN {LOW} ELSE {HIGH} END
       WHERE id = new.id;
    END
    """,
    f"""
    CREATE TRIGGER trg_priority_band_upd
    AFTER UPDATE OF priority ON tasks
    WHEN new.priority < {LOW} OR new.priority > {HIGH}
    BEGIN
      SELECT RAISE(ABORT, 'kanban: priority out of band {LOW}..{HIGH} (requested value not applied)');
    END
    """,
)


@pytest.fixture
def banded_board(tmp_path, monkeypatch):
    """An isolated board carrying the live priority-band triggers."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    with kbc.connect_closing() as conn:
        for ddl in _BAND_DDL:
            conn.execute(ddl)
        conn.commit()
    return home


def _edit(task_id: str, *extra: str) -> int:
    """Drive the real ``hermes kanban edit`` parser into ``_cmd_edit``."""
    root = argparse.ArgumentParser(prog="hermes")
    kc.build_parser(root.add_subparsers())
    args = root.parse_args(["kanban", "edit", task_id, *extra])
    return kc.kanban_command(args)


def _card() -> str:
    with kbc.connect_closing() as conn:
        return kb.create_task(conn, title="band probe", priority=110)


def _state(task_id: str):
    with kbc.connect_closing() as conn:
        task = kb.get_task(conn, task_id)
        events = kb.list_events(conn, task_id)
    assert task is not None
    return task.priority, [(e.kind, (e.payload or {}).get("priority")) for e in events]


def test_edit_refuses_out_of_band_priority_as_one_line(banded_board, capsys):
    task_id = _card()

    rc = _edit(task_id, "--priority", str(HIGH + 5))

    captured = capsys.readouterr()
    assert rc == 1
    # One readable line naming the band, and no stack: the operator reads the reason,
    # not the call chain out of kanban_db.
    assert "Traceback" not in captured.err
    assert "sqlite3.IntegrityError" not in captured.err
    assert "priority out of band" in captured.err
    assert captured.err.count("\n") == 1, captured.err
    assert f"kanban edit: priority out of band {LOW}..{HIGH}" in captured.err
    # The refusal is whole: prior value kept, no reprioritized event recorded.
    priority, events = _state(task_id)
    assert priority == 110
    assert ("reprioritized", HIGH + 5) not in events
    assert not [e for e in events if e[0] == "reprioritized"]


def test_edit_applies_in_band_priority(banded_board, capsys):
    task_id = _card()

    rc = _edit(task_id, "--priority", str(HIGH - 5))

    captured = capsys.readouterr()
    assert rc == 0, captured.err
    priority, events = _state(task_id)
    assert priority == HIGH - 5
    assert ("reprioritized", HIGH - 5) in events

"""A tick on a named board must hand that board to the spawn path.

Regression: ``run_tick(conn, board, ...)`` accepted the board, but forwarded it
only to the split phase; ``locked_tick`` was called without it, so the tick ran
with ``board=None``. A worker spawned from a tick on board ``owned`` then got
``HERMES_KANBAN_BOARD=default`` and the default board's ``kanban.db`` in its
environment, and the gateway owner refused its claim (``invalid_kanban_claim``).
"""

from __future__ import annotations

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / ".hermes"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.setattr(kbd, "_profile_exists_fn", lambda: (lambda name: True))
    kb.create_board("owned")
    return root


def test_tick_forwards_named_board_to_spawn(home):
    with kbc.connect(board="owned") as conn:
        tid = kb.create_task(conn, title="board probe", assignee="w")
        conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", ("/tmp/ws", tid))
        conn.commit()
        seen: list[tuple[str, str | None]] = []

        result = kbd.dispatch_once(
            conn, board="owned", max_spawn=1,
            spawn_fn=lambda task, workspace, board=None: seen.append((task.id, board)) or 4242,
        )

    assert [s[0] for s in result.spawned] == [tid]
    assert seen == [(tid, "owned")], "the tick must pass its board to spawn_fn (env pinning)"

"""Regression: finalize_origin must bind a card's origin from its OWN
kanban_notify_subs routing columns (`s.platform`, ...), not from the `tasks`
columns being written (which do not exist on the subscription row).

The pre-fix subquery selected `origin_platform`/`origin_chat_id`/... — names
that only exist on `tasks`. SQLite legally resolves an unqualified missing
name to the outer `tasks` row (NULL there), so every sub-select returned NULL
and the UPDATE stamped every freshly created card ``origin_platform='unknown'``,
silencing its completed/blocked delivery (t_7633e079, 371 cards).
"""

import sqlite3
import pytest

from pathlib import Path
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "kanban"))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    kb.init_db()
    return home


def _clear_origin(conn, tid):
    """Reset the card's binding the way a deferred creation leaves it before
    the creating surface subscribes the session chat."""
    conn.execute(
        "UPDATE tasks SET origin_platform=NULL, origin_chat_id=NULL, "
        "origin_thread_id=NULL, origin_user_id=NULL, origin_session_id=NULL "
        "WHERE id=?",
        (tid,),
    )


def _origin(conn, tid):
    row = conn.execute(
        "SELECT origin_platform, origin_chat_id, origin_thread_id, origin_user_id "
        "FROM tasks WHERE id=?",
        (tid,),
    ).fetchone()
    return (row["origin_platform"], row["origin_chat_id"],
            row["origin_thread_id"], row["origin_user_id"])


def test_finalize_origin_binds_from_subscription(kanban_home):
    """A card with a real (non-fallback) subscription takes its origin address
    from the subscription's routing columns."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="origin bind task", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat-42",
            thread_id="thread-7", user_id="user-9",
        )
        # Add a fallback-only sub AFTER the real one: delivery addresses still
        # resolve to the first non-fallback sub, never the owner mirror.
        _clear_origin(conn, tid)
        kb.finalize_origin(conn, tid)
        assert _origin(conn, tid) == (
            "telegram", "chat-42", "thread-7", "user-9",
        )
    finally:
        conn.close()


def test_finalize_origin_normalizes_empty_thread_id(kanban_home):
    """An empty thread_id normalises to NULL the same way normalize_origin does."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="origin empty thread", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1",
                           thread_id="")
        _clear_origin(conn, tid)
        kb.finalize_origin(conn, tid)
        assert _origin(conn, tid) == ("telegram", "chat-1", None, None)
    finally:
        conn.close()


def test_finalize_origin_only_owner_home_fallback_stamps_unknown(kanban_home):
    """A card whose only subscription is the owner_home_fallback mirror stays
    'unknown' (never guesses an address)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="origin fallback only", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="mirror",
            delivery_metadata={"owner_home_fallback": True},
        )
        _clear_origin(conn, tid)
        kb.finalize_origin(conn, tid)
        assert _origin(conn, tid)[0] == "unknown"
    finally:
        conn.close()

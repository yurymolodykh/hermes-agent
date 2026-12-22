"""Regression for t_549a3d6d: a mission/card closing must reach the session VISIBLY.

Two defects, one complaint (owner 22.12.2026, session ``local-f2fad…``):

1. The mission terminal stamps ``kanban_event_kinds=["mission_terminal"]`` on its closing wake,
   but the closed wake-kind gate (``automation_board_metadata``) rejected the unknown kind with
   ``invalid_params`` — the wake never passed, three attempts burned, and the summary only ever
   landed as a passive row.
2. That passive row was written as the machinery kind ``internal_notification`` and left the
   session row's activity clock untouched, so nothing visible appeared in the session and the
   chat never surfaced in the list.
"""

import asyncio
import sqlite3
import time

import pytest

from gateway.response_filters import MACHINERY_DISPLAY_KINDS
from gateway.session_automation import RuntimeStoreError, automation_board_metadata
from gateway.wake import KANBAN_PASSIVE_DISPLAY_KIND, persist_kanban_passive_delivery


def test_mission_terminal_wake_kind_passes_the_board_gate():
    """The closing wake's kind is a valid producer claim: the gate accepts the structured
    reference instead of raising ``invalid_params`` (the exact failure logged for t_9d89e846)."""
    descriptor = automation_board_metadata(
        {"kanban_card_id": "t_9d89e846", "kanban_event_kinds": ["mission_terminal"]})
    assert descriptor == {"kanban_card_id": "t_9d89e846",
                          "kanban_event_kinds": ["mission_terminal"]}
    from gateway.session_automation import automation_board_reference
    assert automation_board_reference(descriptor) == ("t_9d89e846", ("mission_terminal",))


def test_unknown_wake_kind_is_still_refused():
    """The gate stays closed: a kind no producer stamps is still a malformed claim."""
    with pytest.raises(RuntimeStoreError, match="invalid_params"):
        automation_board_metadata(
            {"kanban_card_id": "t_9d89e846", "kanban_event_kinds": ["not_a_real_kind"]})


class _RealDbStore:
    """A session store over a real ``SessionDB``: the two writes the passive delivery path makes,
    mapped through the same canonical kwargs the live transcript drain uses."""

    def __init__(self, db):
        self._db = db

    def append_to_transcript(self, session_id, message):
        from gateway.session_transcript import transcript_append_kwargs
        self._db.append_message(**transcript_append_kwargs(session_id, message))

    def touch_session_activity(self, session_id):
        self._db.touch_session_activity(session_id)


def _session_row(db_path, session_id):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT message_count, last_activity_at FROM sessions WHERE id=?",
                            (session_id,)).fetchone()
    finally:
        conn.close()


def _message_rows(db_path, session_id):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(
            "SELECT role, content, display_kind, active FROM messages"
            " WHERE session_id=? ORDER BY id", (session_id,))]
    finally:
        conn.close()


def test_closing_an_ended_local_session_lands_a_visible_message_and_surfaces_it(tmp_path):
    """Acceptance: closing a mission/card for an ENDED local-channel session must leave a visible
    message (not only an ``internal_notification`` machinery row) in the history, and must update
    the session row's ``message_count``/``last_activity_at``."""
    from hermes_state import SessionDB

    sid = "local-f2fad-test"
    db_path = tmp_path / "state.db"
    with SessionDB(db_path=db_path) as db:
        db.create_session(sid, source="local")
        db.end_session(sid, "user_closed")
        # Pin the clock in the past so the delivery's stamp is observable.
        past = time.time() - 3600
        db._write_sql("UPDATE sessions SET last_activity_at=? WHERE id=?", (past, sid))
        before = _session_row(db_path, sid)
        assert before[1] == pytest.approx(past, abs=2)

        runner = type("R", (), {"session_store": _RealDbStore(db)})()
        asyncio.run(persist_kanban_passive_delivery(
            runner, text="Миссия закрыта: все карточки выполнены", session_id=sid))

        rows = _message_rows(db_path, sid)
        closing = [r for r in rows if r["content"] == "Миссия закрыта: все карточки выполнены"]
        assert closing, "the closing did not land in the session history at all"
        row = closing[-1]
        # Visible: a real message kind, not the silent machinery row the complaint was about.
        assert row["display_kind"] == KANBAN_PASSIVE_DISPLAY_KIND
        assert row["display_kind"] not in MACHINERY_DISPLAY_KINDS
        assert row["display_kind"] not in ("internal_notification", "hidden")
        assert row["active"] == 1

        after = _session_row(db_path, sid)
        assert after[0] == before[0] + 1, "message_count was not bumped"
        assert after[1] > before[1], "last_activity_at was not advanced by the delivery"


def test_passive_closing_row_does_not_pin_owner_attention(tmp_path):
    """The visible closing row rides ``role='user'``; the owner-attention tier-1 rule must still
    treat it as an echo, not as the owner speaking — otherwise one delivery pins every later
    delivery to the chat it just wrote into."""
    from gateway.wake import _owner_last_message_chat

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
                 " timestamp REAL, display_kind TEXT, active INTEGER DEFAULT 1,"
                 " _compressed_summary INTEGER DEFAULT 0)")
    # Chat A's newest user row is a passive Kanban closing; chat B's is the owner's real message.
    conn.execute("INSERT INTO messages (session_id, role, timestamp, display_kind)"
                 " VALUES ('A', 'user', 200.0, ?)", (KANBAN_PASSIVE_DISPLAY_KIND,))
    conn.execute("INSERT INTO messages (session_id, role, timestamp, display_kind)"
                 " VALUES ('B', 'user', 100.0, NULL)")
    assert _owner_last_message_chat(conn, ["A", "B"]) == ("B", "owner-last-message")

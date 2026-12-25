import time

import pytest

from hermes_state import SessionDB


@pytest.fixture
def db(tmp_path):
    database = SessionDB(tmp_path / "state.db")
    try:
        yield database
    finally:
        database.close()


def _last_read(db, sid):
    row = db._conn.execute(
        "SELECT last_read_at FROM sessions WHERE id = ?", (sid,)
    ).fetchone()
    return row["last_read_at"] if row is not None else None


def _row(db, sid):
    rows = db.list_sessions_rich(include_archived=True)
    return next(s for s in rows if s["id"] == sid)


def test_untracked_sessions_are_read(db):
    """NULL watermark = never tracked = read, so shipping the column doesn't
    badge a user's entire pre-feature history at once."""
    db.create_session(session_id="s1", source="cli")
    db.append_message(session_id="s1", role="user", content="hi")

    assert _last_read(db, "s1") is None
    assert _row(db, "s1")["unread"] is False


def test_mark_read_then_new_activity_flips_back_to_unread(db):
    db.create_session(session_id="s1", source="cli")
    db.append_message(session_id="s1", role="user", content="hi")

    assert db.set_session_read("s1") is True
    assert _row(db, "s1")["unread"] is False

    # New activity postdating the watermark makes it unread again without
    # any write on the message path.
    time.sleep(0.01)
    db.append_message(session_id="s1", role="assistant", content="reply")
    assert _row(db, "s1")["unread"] is True


def test_mark_unread_explicitly(db):
    db.create_session(session_id="s1", source="cli")
    db.append_message(session_id="s1", role="user", content="hi")
    db.set_session_read("s1")

    assert db.set_session_read("s1", read=False) is True
    assert _last_read(db, "s1") == 0.0
    assert _row(db, "s1")["unread"] is True


def test_missing_session_returns_false(db):
    assert db.set_session_read("nope") is False


def _compression_pair(db: SessionDB):
    base = time.time() - 100
    db.create_session("root", source="cli")
    db.create_session("tip", source="cli", parent_session_id="root")
    db._conn.execute(
        "UPDATE sessions SET started_at = ?, ended_at = ?, end_reason = 'compression', message_count = 1 WHERE id = 'root'",
        (base, base + 10),
    )
    db._conn.execute(
        "UPDATE sessions SET started_at = ?, message_count = 1 WHERE id = 'tip'",
        (base + 20,),
    )
    db._conn.commit()


def test_reading_compression_tip_stamps_whole_lineage(db):
    _compression_pair(db)

    assert db.set_session_read("tip") is True

    root_read = _last_read(db, "root")
    assert root_read is not None and root_read > 0
    assert root_read == _last_read(db, "tip")

    # The projected conversation row (root surfaced as tip) derives read.
    rows = db.list_sessions_rich(order_by_last_active=True)
    assert [s["id"] for s in rows] == ["tip"]
    assert rows[0]["unread"] is False


def test_marking_root_unread_marks_projected_conversation(db):
    _compression_pair(db)
    db.set_session_read("tip")

    assert db.set_session_read("root", read=False) is True

    rows = db.list_sessions_rich(order_by_last_active=True)
    assert [s["id"] for s in rows] == ["tip"]
    assert rows[0]["unread"] is True


# --- machine rows must not raise the badge (owner report 23.12: «захожу и новых
# сообщений не вижу» — a badge fired by a row the transcript never paints) ---


def _read_exchange(db, sid="s1"):
    """A read session whose exchange predates the read watermark."""
    base = time.time()
    db.create_session(session_id=sid, source="cli")
    db.append_message(session_id=sid, role="user", content="вопрос", timestamp=base - 100)
    db.append_message(session_id=sid, role="assistant", content="ответ", timestamp=base - 99)
    db.set_session_read(sid)
    assert _row(db, sid)["unread"] is False


def test_machine_notification_after_read_keeps_session_read(db):
    _read_exchange(db)
    db.append_message("s1", "user", "[kanban] Task t_x status changed.",
                      display_kind="internal_notification", timestamp=time.time() + 100)
    db.append_message("s1", "assistant", "process finished",
                      display_kind="process_complete", timestamp=time.time() + 101)
    db.append_message("s1", "assistant", "delegation done",
                      display_kind="async_delegation_complete", timestamp=time.time() + 102)
    assert _row(db, "s1")["unread"] is False


def test_tool_empty_and_hidden_rows_after_read_keep_session_read(db):
    _read_exchange(db)
    db.append_message("s1", "tool", '{"ok": true}', tool_call_id="call_1", timestamp=time.time() + 100)
    db.append_message("s1", "assistant", "", timestamp=time.time() + 101)  # tool-call-only turn
    db.append_message("s1", "session_meta", "", timestamp=time.time() + 102)
    db.append_message("s1", "assistant", "scaffold", display_kind="hidden", timestamp=time.time() + 103)
    assert _row(db, "s1")["unread"] is False


def test_activity_heartbeat_without_message_keeps_session_read(db):
    """Mid-turn ``touch_session_activity`` (before any message row lands) must not badge."""
    _read_exchange(db)
    db.touch_session_activity("s1", ts=time.time() + 100, description="tool running")
    assert _row(db, "s1")["unread"] is False


def test_visible_reply_after_read_unreads_then_reread_clears(db):
    _read_exchange(db)
    db.append_message("s1", "assistant", "новый видимый ответ")  # lands after the read stamp
    assert _row(db, "s1")["unread"] is True
    db.set_session_read("s1")
    assert _row(db, "s1")["unread"] is False


def test_compression_tip_visible_reply_unreads_projected_conversation(db):
    """A visible reply on the live tip badges the projected conversation row."""
    _compression_pair(db)
    db.set_session_read("tip")
    db.append_message("tip", "assistant", "ответ после ротации", timestamp=time.time() + 100)
    rows = db.list_sessions_rich(order_by_last_active=True)
    assert [s["id"] for s in rows] == ["tip"]
    assert rows[0]["unread"] is True


# --- a passive Kanban notice raises the unread badge ONLY when the owner has to act
# (mission closing / question = category ``result``); a routine card closure arrives as
# ``diagnostic`` and stays a chat line without a badge (owner 24.12: факт изменения
# статуса карточки — не сигнал, значок только «нужно решение» и «миссия завершена») ---


def _kanban_notice(db, sid, *, category="diagnostic", metadata=...):
    if metadata is ...:
        metadata = {"notification_category": category, "message_uid": "uid-x"}
    db.append_message(
        sid, "user", "карточка t_x закрыта", display_kind="kanban_notice",
        display_metadata=metadata,
    )


def test_kanban_notice_diagnostic_does_not_make_session_unread(db):
    _read_exchange(db)
    _kanban_notice(db, "s1", category="diagnostic")
    assert _row(db, "s1")["unread"] is False


def test_kanban_notice_result_makes_session_unread(db):
    _read_exchange(db)
    _kanban_notice(db, "s1", category="result")
    row = _row(db, "s1")
    assert row["unread"] is True
    assert row["last_visible_message_at"] == pytest.approx(time.time(), abs=5)
    db.set_session_read("s1")
    assert _row(db, "s1")["unread"] is False


def test_kanban_notice_without_display_metadata_does_not_make_session_unread(db):
    _read_exchange(db)
    _kanban_notice(db, "s1", metadata=None)
    _kanban_notice(db, "s1", category="diagnostic", metadata={"other_key": 1})
    assert _row(db, "s1")["unread"] is False


def test_ordinary_message_still_makes_session_unread(db):
    """The Kanban rule must not narrow the rule for a real human message."""
    _read_exchange(db)
    db.append_message("s1", "user", "обычное сообщение человеку")
    assert _row(db, "s1")["unread"] is True


def test_kanban_notice_diagnostic_still_visible_in_transcript(db):
    """The row stays in the conversation; only the badge rule changed."""
    _read_exchange(db)
    _kanban_notice(db, "s1", category="diagnostic")
    msgs = db.get_messages("s1")
    assert any(m.get("display_kind") == "kanban_notice" for m in msgs)

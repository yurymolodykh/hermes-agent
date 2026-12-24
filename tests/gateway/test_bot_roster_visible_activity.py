"""The roster carries a VISIBLE-content stamp so the desktop cannot badge on machine rows.

The desktop Bot Mode poll (``apps/desktop/src/plugins/hermes-bots/roster-actions.ts``) is the
only unread signal a canonical Bot Chat has — Bot Chats are hidden from the session list the
backend's own unread watermark iterates. The poll compared raw ``last_active`` against its
watermark, so an ``internal_notification`` / cron-summary row or a mid-turn heartbeat raised the
unread dot with nothing to read (t_434c0711, follow-up to t_3c68fc5f which fixed the same class
of bug in the session-list projection). Both roster producers now surface
``last_visible_message_at`` — the newest row the transcript paints, same SQL as
``hermes_state_session_list.session_unread`` — and the poll badges off that.

Both producers are covered: the unified gateway's ``_read_bot_sessions`` here, and the legacy
``profiles.list`` producer (``tui_gateway.methods_profiles``) in
``tests/tui_gateway/test_profiles_list_canonical_session.py``.
"""
import time

import pytest

from gateway.session_group_controls import _read_bot_sessions
from hermes_state import SessionDB


@pytest.fixture
def db(tmp_path):
    store = SessionDB(db_path=tmp_path / 'state.db')
    yield store
    store.close()


def _bot_chat(db, sid='local-botchat', *, hidden=1):
    """A canonical Bot Chat row (title is the identity; local- chat_id satisfies _LOCAL_CHAT)."""
    db.create_session(sid, source='gui', chat_id=sid, user_id='uid:desk')
    with db._lock:
        db._conn.execute('UPDATE sessions SET title=?, hidden=? WHERE id=?', ('Bot Chat', hidden, sid))
        db._conn.commit()
    return sid


def _visible_then_machine(db, sid, base):
    """One visible exchange, then a machine row and a heartbeat that move raw activity only."""
    db.append_message(sid, 'user', 'видимый вопрос', timestamp=base - 100)
    db.append_message(sid, 'assistant', 'видимый ответ', timestamp=base - 99)
    db.append_message(sid, 'user', '[kanban] Task t_x status changed.',
                      display_kind='internal_notification', timestamp=base + 50)
    with db._lock:
        db._conn.execute('UPDATE sessions SET last_activity_at=? WHERE id=?', (base + 60, sid))
        db._conn.commit()


# --- unified gateway producer (gateway/session_group_controls._read_bot_sessions) ---


def test_unified_canonical_row_separates_visible_from_raw_activity(db):
    base = time.time()
    _bot_chat(db)
    _visible_then_machine(db, 'local-botchat', base)

    canonical = _read_bot_sessions(db, 'uid:desk', True)['canonical_session']

    assert canonical is not None
    assert canonical['last_active'] == pytest.approx(base + 60)  # raw: heartbeat wins
    assert canonical['last_visible_message_at'] == pytest.approx(base - 99)  # the reply, not the machine row


def test_unified_canonical_row_has_no_visible_stamp_for_machine_only_chat(db):
    base = time.time()
    _bot_chat(db)
    db.append_message('local-botchat', 'user', 'heartbeat only',
                      display_kind='internal_notification', timestamp=base)
    with db._lock:
        db._conn.execute('UPDATE sessions SET last_activity_at=? WHERE id=?', (base, 'local-botchat'))
        db._conn.commit()

    canonical = _read_bot_sessions(db, 'uid:desk', True)['canonical_session']

    assert canonical['last_active'] == pytest.approx(base)
    assert canonical['last_visible_message_at'] is None


def test_unified_last_session_carries_visible_stamp(db):
    base = time.time()
    db.create_session('local-chat', source='gui', chat_id='local-chat', user_id='uid:desk')
    db.append_message('local-chat', 'user', 'вопрос', timestamp=base - 100)
    db.append_message('local-chat', 'tool', '{"ok": true}', tool_call_id='call_1', timestamp=base + 50)
    with db._lock:
        db._conn.execute('UPDATE sessions SET last_activity_at=? WHERE id=?', (base + 60, 'local-chat'))
        db._conn.commit()

    last = _read_bot_sessions(db, 'uid:desk', True)['last_session']

    assert last['id'] == 'local-chat'
    assert last['last_active'] == pytest.approx(base + 60)
    assert last['last_visible_message_at'] == pytest.approx(base - 100)

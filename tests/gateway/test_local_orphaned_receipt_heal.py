"""A local receipt whose row is in no store is retired ONCE, not refused on every boot.

#t_f4c494b3: nine local sessions were refused ``stored identity mismatch`` on every gateway boot
(eighteen warnings in six hours, one per receipt per boot, forever). The receipt lived in the
launch store while its row came from a profile store's split; nothing retired the receipt and
``_BOOT_RECEIPTS_SQL`` re-selected it each time (a LEFT JOIN's NULL ``ended_at`` reads as "open").

Two things must hold: the two causes are told apart in the log, and the orphan is healed once —
with a durable trail — so the next boot is silent and a receipt whose row exists is untouched.
"""
import logging
from types import SimpleNamespace

import pytest

from gateway.session_contract import SessionActor, SessionRef
from hermes_state_local import ORPHANED_PREFIX, POLICY_PREFIX

_CAPS = frozenset({'session:create', 'session:read', 'session:submit'})


@pytest.fixture
def authority_for(tmp_path, monkeypatch):
    from gateway import run
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setattr(run, '_load_gateway_config', lambda: {'platform_toolsets': {'cli': []}})

    async def build(instance_id='owner'):
        store = SessionStore(tmp_path / 'sessions', GatewayConfig())
        runner = SimpleNamespace(session_store=store, _session_db=store._db, adapters={}, _draining=False,
                                 _cached_agent_for=lambda route: None,
                                 _adapter_for_source=lambda source: None)
        return await initialize_session_authority(runner, profile_id=str(tmp_path), instance_id=instance_id)
    return build


def _create(authority, request_id):
    from gateway.session_local import create_local_session
    actor = SessionActor('owner', authority.profile_id, _CAPS, 'socket')
    return create_local_session(authority, actor, {
        'request_id': request_id, 'source': 'gui', 'cwd': '/', 'model': 'm', 'toolsets': []})


def _orphan(authority, sid):
    """Delete *sid*'s row, keeping its receipt: exactly the launch-store split this heals."""
    def write(conn):
        conn.execute('DELETE FROM messages WHERE session_id=?', (sid,))
        conn.execute('DELETE FROM sessions WHERE id=?', (sid,))
    authority.db._execute_write(write)


def _trail(authority, sid):
    raw = authority.db.get_meta(ORPHANED_PREFIX + sid)
    return None if raw is None else __import__('json').loads(raw)


def _boot(authority_for):
    import asyncio
    return asyncio.get_event_loop().run_until_complete(authority_for())


@pytest.mark.asyncio
async def test_a_receipt_without_its_row_is_healed_once_and_the_next_boot_is_silent(authority_for, caplog):
    first = await authority_for()
    gone, kept = _create(first, 'gone').session_id, _create(first, 'kept').session_id
    _orphan(first, gone)

    # The next boot heals it: one INFO line with the reason, no refusal, and a durable trail.
    with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
        second = await authority_for('second')
    healed = [r for r in caplog.records if gone in r.getMessage() and 'retired the orphaned receipt' in r.getMessage()]
    assert len(healed) == 1 and healed[0].levelno == logging.INFO
    assert not [r for r in caplog.records if 'receipt refused' in r.getMessage()]
    assert second.db.get_meta(POLICY_PREFIX + gone) is None
    assert _trail(second, gone)['reason'] == 'row_missing' and _trail(second, gone)['target'] == gone
    # The healthy receipt and its row are untouched.
    assert kept in second.sessions and second.db.get_meta(POLICY_PREFIX + kept) is not None
    assert second.db.get_session(kept) is not None


@pytest.mark.asyncio
async def test_the_healed_receipt_is_not_selected_on_the_following_boot(authority_for, caplog):
    first = await authority_for()
    gone = _create(first, 'gone').session_id
    _orphan(first, gone)
    await authority_for('second')  # heals

    with caplog.at_level(logging.WARNING, logger='gateway.session_local_recovery'):
        third = await authority_for('third')
    assert _trail(third, gone) is not None, 'the trail is idempotent, not rewritten away'
    assert third.db.get_meta(POLICY_PREFIX + gone) is None
    assert not [r for r in caplog.records if gone in r.getMessage()]


@pytest.mark.asyncio
async def test_the_two_causes_are_told_apart(authority_for):
    """A missing row and a repointed row are different failures with different consequences."""
    from gateway.session_local_recovery import _checked_entry, owned_receipt
    authority = await authority_for()
    gone = _create(authority, 'gone').session_id
    receipt, source, route, _entry = owned_receipt(authority, gone)
    _orphan(authority, gone)
    with pytest.raises(ValueError, match='stored row missing'):
        _checked_entry(authority, receipt, source, route)

    moved = _create(authority, 'moved').session_id
    receipt, source, route, entry = owned_receipt(authority, moved)
    authority.db._execute_write(lambda conn: conn.execute(
        "UPDATE sessions SET chat_id='someone-else' WHERE id=?", (entry.session_id,)))
    with pytest.raises(ValueError, match='stored identity mismatch'):
        _checked_entry(authority, receipt, source, route)


@pytest.mark.asyncio
async def test_a_receipt_whose_row_exists_but_ended_still_restores_on_first_touch(authority_for):
    """Regression: the guard must not stop boot from restoring an ordinary ended session."""
    from hermes_state_local import end_idle_local_session
    first = await authority_for()
    ended = _create(first, 'finished').session_id
    assert end_idle_local_session(first.db, epoch=first.epoch, session_id=ended, target_id=ended, reason='cli_close')

    second = await authority_for('second')
    assert second.db.get_meta(POLICY_PREFIX + ended) is not None, 'an ended row keeps its receipt'
    ref = SessionRef(second.profile_id, ended)
    second.authorize(SessionActor('owner', second.profile_id, _CAPS, 'socket'), ref, 'session:read')
    assert ended in second.sessions

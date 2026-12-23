"""A cron ``deliver: bot-chat`` beat still lands after the local Bot Chat forks on ``session_reset``.

The cron producer pins the Bot Chat's compression tip (``tools/bot_live_delivery.py::_bot_chat_tip``),
and the compression chain deliberately never crosses a ``session_reset`` boundary (#114271). A
context-overflow auto-reset moves the local receipt's target and the route entry onto a fresh child
but leaves the canonical title on the closed parent — so the pin kept naming the closed parent
forever and the door's pin check refused every beat with ``admission_conflict``: 58 failed runs on
the live profile until an operator moved the title by hand. The door accepts a pin naming any
segment of the resolved target's local lineage: the same logical chat, whatever physical segment
the producer last saw.
"""
from pathlib import Path

import pytest

from tests.gateway import test_peer_dm_bot_chat_headless as _headless_gateway

headless = _headless_gateway.headless
_local_owner = _headless_gateway._local_owner


async def _beat(authority, key, *, pin):
    """The cron producer's door: ``bot_relay.deliver`` pinned to the Bot Chat tip the producer
    discovered first (``find_canonical_live_owner``), exactly as ``tools/bot_live_delivery`` sends it."""
    from gateway.session_bot import deliver
    from tools.bot_live_delivery import _bot_chat_tip
    home = Path(authority.db.db_path).parent.resolve()
    pinned = _bot_chat_tip(home) if pin else None
    return await deliver(_local_owner(authority), dict(id=key * 32, profile='default',
                                        message='cron beat', **({'session_id': pinned} if pinned else {})))


@pytest.mark.asyncio
async def test_the_beat_after_a_reset_fork_is_admitted(headless):
    from tests.waiting import async_wait_until
    authority = headless.authority
    db = authority.db
    first = await _beat(authority, 'a', pin=False)
    parent = first['session_id']
    assert str(db.get_session(parent)['chat_id']).startswith('local-'), first

    # The context-overflow auto-reset's own step (``SessionStore.reset_session`` on the local lane):
    # the receipt's target and the route entry move to a fresh child, the parent closes with
    # ``session_reset``, and the canonical title stays on the closed parent.
    child = authority.runner.session_store.reset_session(authority.sessions[parent].route).session_id
    assert child != parent
    assert db.get_session(parent)['end_reason'] == 'session_reset'
    assert db.get_session_by_title('Bot Chat')['id'] == parent

    # The producer's anchor is still the closed parent: the compression tip stops at the reset edge,
    # so the next beat pins the row the door no longer resolves.
    from tools.bot_live_delivery import _bot_chat_tip
    assert _bot_chat_tip(Path(db.db_path).parent.resolve()) == parent

    # The next beat must land on the live child, not be refused ``admission_conflict`` forever.
    second = await _beat(authority, 'b', pin=True)
    assert second['status'] in ('queued', 'claimed', 'settled'), second
    # The beat queues to the logical owner (the FIFO's key) and runs to completion against the
    # live child — the physical target the route entry has named since the reset.
    await async_wait_until(lambda: len(headless.executed) == 2, timeout=10, interval=.05,
                           what='the second beat executed')
    assert authority.runner.session_store.lookup_by_session_key(
        authority.sessions[parent].route).session_id == child
    await async_wait_until(lambda: db._read_all(
        "SELECT status FROM session_admissions WHERE request_id=?", ('bot:' + 'b' * 32,))[0]['status']
        == 'terminal', timeout=10, interval=.05, what='the second beat admission settled')

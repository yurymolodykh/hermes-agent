"""A card wake's admission identity is the card event it announces, not a fresh uuid4.

Defect (t_add695ed / t_9869dc9e): ``admit_route_wake`` built
``["kanban-wake", <route>, <uuid4 hex>]``, so re-delivering the SAME ``crashed`` event of one
card was a second admission and a second transcript row — the owner got three identical
"Task … crashed (worker exited)" notices for one crash. A wake now carries the producing event's
own name (``"<task_id>:<highest event id>"``), so the (principal, target, request) key collapses
the retry onto the admission it already created.
"""
import json

import pytest

from tests.gateway.test_session_end_delegations import _local, _record_turns


def _automation_rows(authority, ref):
    from hermes_state_runtime import list_session_admissions
    return [r for r in list_session_admissions(authority.db, session_id=ref.session_id, pending_only=False)
            if r['principal_id'].startswith('automation:')]


async def _wake(runner, authority, ref, text, event_key):
    from gateway.platforms.event import MessageEvent  # noqa: F401  (import parity with the path used)
    from gateway.session_automation import admit_route_wake
    live = authority.sessions[ref.session_id]
    adapter = runner._delivery_adapter_for(live.source)
    return await admit_route_wake(runner, adapter, live.source, text, 'kanban-wake',
                                  {'notification_category': 'diagnostic'}, event_key=event_key)


_CRASH = 'Task t_286d73d4 crashed (worker exited); dispatcher will retry.'


@pytest.mark.asyncio
async def test_same_card_event_wakes_once(tmp_path, monkeypatch):
    """Two deliveries of one card event → one admission, one turn."""
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        seen = _record_turns(runner)
        assert await _wake(runner, authority, ref, _CRASH, 't_286d73d4:70798') is True
        assert await _wake(runner, authority, ref, _CRASH, 't_286d73d4:70798') is True
        rows = _automation_rows(authority, ref)
        identities = [json.loads(r['request_id']) for r in rows]
        assert len(rows) == 1, f'the retry admitted a duplicate: {identities}'
        assert identities == [['kanban-wake',
                               runner.session_store.lookup_by_session_key(authority.sessions[ref.session_id].route).session_key,
                               't_286d73d4:70798']]
        await authority._drain(ref)
        assert seen == [_CRASH], f'a duplicate wake ran a second turn: {seen}'
    finally:
        authority.db.close()


@pytest.mark.asyncio
async def test_distinct_card_events_both_wake(tmp_path, monkeypatch):
    """A genuinely new event of the same card is not collapsed into the previous wake."""
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        assert await _wake(runner, authority, ref, _CRASH, 't_286d73d4:70798') is True
        assert await _wake(runner, authority, ref, _CRASH, 't_286d73d4:70811') is True
        assert len(_automation_rows(authority, ref)) == 2
    finally:
        authority.db.close()


@pytest.mark.asyncio
async def test_other_wake_producers_keep_a_per_occurrence_identity(tmp_path, monkeypatch):
    """Without ``event_key`` the tail stays a fresh uuid4: no automation is silently deduplicated."""
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        for _ in range(2):
            assert await _wake(runner, authority, ref, _CRASH, None) is True
        identities = [json.loads(r['request_id'])[2] for r in _automation_rows(authority, ref)]
        assert len(identities) == 2 and len(set(identities)) == 2, identities
    finally:
        authority.db.close()

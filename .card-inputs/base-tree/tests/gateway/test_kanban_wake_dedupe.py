"""A route wake's identity is derived from the CARD EVENT, not from a fresh uuid4.

The defect this pins (diagnosis t_add695ed, 27.11.2026): one ``crashed`` event produced three
identical notifications. The notifier's cursor was at the card's maximum event id and no new
``task_events`` row existed, so the copies came from the ADMISSION, not the claim:
``admit_route_wake`` built ``["kanban-wake", route, uuid.uuid4().hex]``, so re-delivering the same
card event looked like a brand-new message (``messages.display_identity`` unique every time).

The wake identity is now ``["kanban-wake", route, "<task>:<upper event id of the batch>"]``: a
repeat of the same batch is an exact replay of the same admission (returned, not re-created) and
writes no second transcript row. A genuinely newer event still admits.

Runs the real local-chat route, SessionAuthority FIFO and drain over SQLite.
"""
import asyncio
import json

import pytest

from tests.gateway.test_session_end_delegations import _local, _record_turns


def _automation_rows(authority, ref):
    from hermes_state_runtime import list_session_admissions
    return [r for r in list_session_admissions(authority.db, session_id=ref.session_id, pending_only=False)
            if r['principal_id'].startswith('automation:')]


def _wake_rows(authority, runner, ref, marker):
    target = runner.session_store.lookup_by_session_key(authority.sessions[ref.session_id].route).session_id
    return [m for m in authority.db.get_messages(target) if marker in str(m.get('content'))]


async def _wake(runner, authority, ref, text, event_key):
    from gateway.session_automation import admit_route_wake
    live = authority.sessions[ref.session_id]
    adapter = runner._delivery_adapter_for(live.source)
    return await admit_route_wake(runner, adapter, live.source, text, 'kanban-wake',
                                  {'notification_category': 'diagnostic'}, event_key=event_key)


@pytest.mark.asyncio
async def test_the_same_card_event_wakes_once(tmp_path, monkeypatch):
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        marker = 'Task t_286d73d4 crashed (worker exited); dispatcher will retry.'
        key = 't_286d73d4:70798'
        assert await _wake(runner, authority, ref, marker, key) is True
        assert await _wake(runner, authority, ref, marker, key) is True  # the notifier's retry
        rows = _automation_rows(authority, ref)
        assert len(rows) == 1, f'a repeated card event must reuse its admission, got {len(rows)}'
        assert json.loads(rows[0]['request_id']) == ['kanban-wake', authority.sessions[ref.session_id].route, key]

        seen = _record_turns(runner)
        await authority._drain(ref)
        # A local automation turn persists no transcript row of its own input (the same contract
        # test_session_end_delegations pins for a /loop tick: `TICK` is absent from get_messages),
        # so the one-turn proof is the drain's execution list; the retry must add no second row.
        notes = _wake_rows(authority, runner, ref, marker)
        assert not notes, f'automation input must not be re-written to the transcript, got {len(notes)}'
        assert seen == [marker]
    finally:
        authority.db.close()


@pytest.mark.asyncio
async def test_a_newer_card_event_still_wakes(tmp_path, monkeypatch):
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        first = 'Task t_286d73d4 crashed (worker exited); dispatcher will retry.'
        second = 'Task t_286d73d4 timed out; dispatcher will retry.'
        assert await _wake(runner, authority, ref, first, 't_286d73d4:70798') is True
        assert await _wake(runner, authority, ref, second, 't_286d73d4:70810') is True
        assert len(_automation_rows(authority, ref)) == 2
        seen = _record_turns(runner)
        await authority._drain(ref)
        assert seen == [first, second], 'a distinct event id is a distinct wake'
    finally:
        authority.db.close()


@pytest.mark.asyncio
async def test_without_a_dedupe_key_the_wake_keeps_its_random_identity(tmp_path, monkeypatch):
    """Non-card producers (and callers that name no event) keep the uuid4 identity."""
    runner, authority, ref, _actor = await _local(tmp_path, monkeypatch)
    try:
        assert await _wake(runner, authority, ref, 'tick', None) is True
        assert await _wake(runner, authority, ref, 'tick', None) is True
        identities = [json.loads(row['request_id'])[2] for row in _automation_rows(authority, ref)]
        assert len(set(identities)) == 2, identities
    finally:
        authority.db.close()

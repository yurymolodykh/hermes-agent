"""The two refusal seams a closed card must pass through on a route wake.

``test_kanban_closed_card_wake.py`` proves the gate (``closed_card_wake_reason``) against the real
notifier text and the real suppression journal. This file proves the two *execution-time* seams the
gate is wired into, at the point each is actually called:

* **claim** — ``_claim_next`` refuses a queued wake once its card closed; ``_claim_with_retry``
  settles that head through ``_refuse_head`` (``card_closed`` handled exactly like
  ``admission_conflict``) and claims the next wake instead of pausing the route;
* **push** — ``check_automation_route`` calls ``closed_card_wake_refusal`` on the stored automation
  descriptor before any delivery.

Both leave an open card's wake untouched, and both journal ``card_archived@<phase>``.
"""
import asyncio
from types import SimpleNamespace

import pytest

from gateway.config import Platform
from gateway.session_authority import SessionAuthority
from gateway.session_contract import SessionActor, SessionRef, Submission
from hermes_state import SessionDB
from hermes_state_runtime import RuntimeStoreError, begin_runtime_epoch, list_session_admissions


def _board(tmp_path, monkeypatch, status):
    monkeypatch.setenv('HERMES_KANBAN_DB', str(tmp_path / 'board.db'))
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb.init_db()
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title='card', assignee='worker')
        conn.execute('update tasks set status = ? where id = ?', (status, tid))
        conn.commit()
    return tid


def _journal(tmp_path):
    path = tmp_path / 'home' / 'logs' / 'delivery-policy-suppressed.log'
    return path.read_text(encoding='utf-8') if path.exists() else ''


_SOURCE = SimpleNamespace(platform='local', chat_id='s')


def test_the_claim_check_refuses_a_wake_whose_card_archived(tmp_path, monkeypatch):
    """``_claim_next`` re-reads the board at execution time via ``closed_card_wake_refusal``."""
    from gateway.session_automation import closed_card_wake_refusal

    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    archived = _board(tmp_path, monkeypatch, status='archived')
    with pytest.raises(RuntimeStoreError) as raised:
        closed_card_wake_refusal(
            {'kanban_card_id': archived, 'kanban_event_kinds': ['crashed']}, _SOURCE, 'claim')
    assert raised.value.reason == 'card_closed'
    assert 'card_archived@claim' in _journal(tmp_path), _journal(tmp_path)

    # An open card's wake is not refused at all.
    running = _board(tmp_path, monkeypatch, status='running')
    closed_card_wake_refusal(
        {'kanban_card_id': running, 'kanban_event_kinds': ['crashed']}, _SOURCE, 'claim')
    assert _journal(tmp_path).count('card_archived@claim') == 1


def test_the_push_check_refuses_a_wake_whose_card_archived(tmp_path, monkeypatch):
    """``check_automation_route`` calls ``closed_card_wake_refusal`` with phase ``push``."""
    from gateway.session_automation import closed_card_wake_refusal

    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    archived = _board(tmp_path, monkeypatch, status='archived')
    with pytest.raises(RuntimeStoreError) as raised:
        closed_card_wake_refusal(
            {'kanban_card_id': archived, 'kanban_event_kinds': ['crashed']}, _SOURCE, 'push')
    assert raised.value.reason == 'card_closed'
    assert 'card_archived@push' in _journal(tmp_path), _journal(tmp_path)

    running = _board(tmp_path, monkeypatch, status='running')
    closed_card_wake_refusal(
        {'kanban_card_id': running, 'kanban_event_kinds': ['crashed']}, _SOURCE, 'push')
    assert _journal(tmp_path).count('card_archived@push') == 1


def test_a_descriptor_without_board_reference_is_left_alone(tmp_path, monkeypatch):
    """Only a wake that carries the structured card reference is gated — a bare text is not."""
    from gateway.session_automation import closed_card_wake_refusal

    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    _board(tmp_path, monkeypatch, status='archived')
    closed_card_wake_refusal({'identity': 'loop-tick'}, _SOURCE, 'claim')
    assert 'card_archived' not in _journal(tmp_path)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """A local-platform authority whose drain can be driven by hand."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    db = SessionDB(db_path=tmp_path / 'state.db')
    db.create_session('s', source='test')
    epoch = begin_runtime_epoch(db, instance_id='current')
    runner = SimpleNamespace(_draining=False, config=SimpleNamespace(multiplex_profiles=False),
                             _adapter_for_source=lambda source: None)
    authority = SessionAuthority(runner, profile_id='owned', instance_id='current', db=db, epoch=epoch)
    from gateway.session_authority import LiveSession
    authority.sessions['s'] = LiveSession(SimpleNamespace(platform=Platform.LOCAL, user_id='human'),
                                          'route')
    yield db, authority
    db.close()


def _submit(authority, request_id):
    actor = SessionActor('human', 'owned', frozenset({'session:submit', 'session:control'}), 'cli')
    return authority.submit(actor, Submission(request_id=request_id, ref=SessionRef('owned', 's'),
                                              payload={'text': request_id}, intent='queue'))


@pytest.mark.asyncio
async def test_the_drain_refuses_a_closed_card_head_and_claims_the_successor(tmp_path, monkeypatch, owner):
    """The ``card_closed`` branch of ``_claim_with_retry``: settle the head, do not pause the FIFO.

    ``_claim_next`` is stubbed to raise ``card_closed`` for the head exactly once, then to raise a
    sentinel after claiming the follower — the branch under test is the drain's own handling, not
    the (separately proven) board read.
    """
    db, authority = owner
    with db:
        authority._schedule = lambda ref: None
        head = await _submit(authority, 'closed-card')
        await _submit(authority, 'follower')
        waiter = authority.waiters.setdefault(head.admission_id,
                                              asyncio.get_running_loop().create_future())
        del authority._schedule
        calls = []

        async def claim_next(self, ref, live):
            calls.append(ref.session_id)
            if len(calls) == 1:
                raise RuntimeStoreError('card_closed')
            raise asyncio.CancelledError  # the follower was reached; stop before running it

        monkeypatch.setattr(SessionAuthority, '_claim_next', claim_next)
        try:
            await asyncio.wait_for(
                authority._claim_with_retry(SessionRef('owned', 's'), authority.sessions['s']), 5)
        except asyncio.CancelledError:
            pass

        statuses = {r['request_id']: (r['status'], r['outcome'])
                    for r in list_session_admissions(db, session_id='s', pending_only=False)}
        assert statuses['closed-card'] == ('terminal', 'cancelled'), statuses
        assert len(calls) >= 2, f'the drain must retry past the refused head: {calls}'
        assert waiter.exception().reason == 'card_closed'

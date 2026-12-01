"""A board wake must not reach the route once its card is closed.

Measured incident (t_d0b34c64): a wake queued while the card was open was delivered 43 minutes
after the card went `archived`. The wake text carries the card id and the event kind
(`[kanban] Task <id> <status>.`), so both admission and claim re-read the board and drop the wake.
`completed` stays deliverable on a `done` card: that is the receipt a person reads.
"""
import asyncio

import pytest


def _board(tmp_path, monkeypatch, status=None):
    """A real board DB with one card, its status forced to `status`."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_KANBAN_DB', str(tmp_path / 'board.db'))
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb.init_db()
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title='closed card', assignee='worker')
        if status is not None:
            conn.execute('update tasks set status = ? where id = ?', (status, tid))
            conn.commit()
    return tid


def _wake_text(task_id, kind):
    return f'[kanban] Task {task_id} {kind}.\nTitle: closed card\nAssignee: @worker\nBoard: default\n'


@pytest.mark.parametrize('kind', ['crashed', 'timed_out', 'gave_up', 'review_requested',
                                 'changes_requested', 'auto_continued', 'completed'])
def test_archived_card_takes_no_wake_at_all(tmp_path, monkeypatch, kind):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='archived')
    assert closed_card_wake_reason(_wake_text(tid, kind)) == (tid, kind, 'archived')


@pytest.mark.parametrize('kind', ['crashed', 'timed_out', 'gave_up', 'review_requested',
                                 'changes_requested', 'auto_continued'])
def test_done_card_drops_the_failure_kinds(tmp_path, monkeypatch, kind):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='done')
    assert closed_card_wake_reason(_wake_text(tid, kind)) == (tid, kind, 'done')


def test_done_card_still_delivers_the_completion_receipt(tmp_path, monkeypatch):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='done')
    assert closed_card_wake_reason(_wake_text(tid, 'completed')) is None


@pytest.mark.parametrize('status', ['running', 'ready', 'todo', 'blocked', 'review'])
def test_an_open_card_takes_every_wake(tmp_path, monkeypatch, status):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status=status)
    assert closed_card_wake_reason(_wake_text(tid, 'crashed')) is None


def test_unknown_card_and_foreign_text_are_left_alone(tmp_path, monkeypatch):
    from gateway.session_automation import closed_card_wake_reason
    _board(tmp_path, monkeypatch, status='archived')
    assert closed_card_wake_reason(_wake_text('t_ffffffff', 'crashed')) is None
    assert closed_card_wake_reason('Goal continuation, not a board wake') is None
    assert closed_card_wake_reason('') is None


def test_unreadable_board_keeps_the_wake(tmp_path, monkeypatch):
    """Fail-open: a missing/locked board must never swallow a wake or stall the route."""
    from gateway.session_automation import closed_card_wake_reason
    monkeypatch.setenv('HERMES_KANBAN_DB', str(tmp_path / 'absent' / 'board.db'))
    assert closed_card_wake_reason(_wake_text('t_5c1d0a01', 'crashed')) is None


@pytest.mark.asyncio
async def test_admission_drops_a_wake_for_an_archived_card(tmp_path, monkeypatch):
    """End-to-end on the real runner/authority: nothing is queued, nothing runs, journal says why."""
    _board(tmp_path, monkeypatch, status='archived')
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_automation import admit_route_wake
    from hermes_state_runtime import list_session_admissions
    from plugins.platforms.discord.adapter import DiscordAdapter

    monkeypatch.setenv('DISCORD_ALLOWED_USERS', '42')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    runner = GatewayRunner(GatewayConfig())
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token='fixture-token', typing_indicator=False))

    async def send(chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id='sent')

    monkeypatch.setattr(adapter, 'send', send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    authority = await initialize_session_authority(runner, profile_id='default', instance_id='owner')
    runner._wire_adapter_handlers(adapter)
    source = adapter.build_source(chat_id='42', chat_type='dm', user_id='42')
    executed = []

    async def turn(event, source, quick_key, run_generation):
        executed.append(event.text)
        return 'reply'

    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    # The route must exist before a wake can borrow its provenance: one human turn commits it.
    from gateway.platforms.event import MessageEvent
    await adapter.handle_message(MessageEvent(text='hello', source=source, message_id='m1'))
    assert executed == ['hello']

    tid = _board(tmp_path, monkeypatch, status='archived')
    assert await admit_route_wake(runner, adapter, source, _wake_text(tid, 'crashed'),
                                  'kanban-wake') is True
    await asyncio.sleep(0.2)
    assert executed == ['hello'], 'a wake for an archived card must not run a turn'
    queued = [row for row in list_session_admissions(authority.db, pending_only=False)
              if row['status'] == 'queued']
    assert queued == []

    log = tmp_path / 'home' / 'logs' / 'delivery-policy-suppressed.log'
    assert log.exists(), 'the drop must be journalled, not silent'
    assert 'card_archived@admit' in log.read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_admission_still_runs_a_wake_for_an_open_card(tmp_path, monkeypatch):
    _board(tmp_path, monkeypatch, status='running')
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_automation import admit_route_wake
    from plugins.platforms.discord.adapter import DiscordAdapter

    monkeypatch.setenv('DISCORD_ALLOWED_USERS', '42')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    runner = GatewayRunner(GatewayConfig())
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token='fixture-token', typing_indicator=False))

    async def send(chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id='sent')

    monkeypatch.setattr(adapter, 'send', send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    await initialize_session_authority(runner, profile_id='default', instance_id='owner')
    runner._wire_adapter_handlers(adapter)
    source = adapter.build_source(chat_id='42', chat_type='dm', user_id='42')
    executed = []

    async def turn(event, source, quick_key, run_generation):
        executed.append(event.text)
        return 'reply'

    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)
    from gateway.platforms.event import MessageEvent
    await adapter.handle_message(MessageEvent(text='hello', source=source, message_id='m1'))
    tid = _board(tmp_path, monkeypatch, status='running')
    assert await admit_route_wake(runner, adapter, source, _wake_text(tid, 'crashed'),
                                  'kanban-wake') is True
    for _ in range(100):
        if len(executed) > 1:
            break
        await asyncio.sleep(0.05)
    assert len(executed) == 2 and _wake_text(tid, 'crashed') in executed[1]

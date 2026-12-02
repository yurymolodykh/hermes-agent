"""A board wake must not reach the route once its card is closed.

Measured incident (t_d0b34c64): a wake queued while the card was open was delivered 43 minutes
after the card went `archived`. The wake text carries the card id and the event kind
(`[kanban] Task <id> <status>.`), so both admission and claim re-read the board and drop the wake.
`completed` stays deliverable on a `done` card: that is the receipt a person reads.
"""
import pytest
from types import SimpleNamespace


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
async def test_admission_drops_a_wake_for_an_archived_card(tmp_path, monkeypatch, caplog):
    """The production path as it runs in the gateway: the wake is dropped, nothing is admitted,
    and the drop is journalled — the three things the incident needed."""
    from gateway import session_authorities, session_detached, session_local_recovery
    from gateway.session_automation import admit_route_wake

    tid = _board(tmp_path, monkeypatch, status='archived')
    admitted = []

    class Authority:
        db = object()

        async def admit_automation(self, adapter, event, identity):
            admitted.append(event.text)

    monkeypatch.setattr(session_authorities, 'active_authority', lambda runner: Authority())
    monkeypatch.setattr(session_detached, 'route_entry',
                        lambda authority, key: SimpleNamespace(session_id='s1'))
    monkeypatch.setattr(session_local_recovery, 'restore_completion_route',
                        lambda runner, key: None)

    class Runner:
        def _session_key_for_source(self, source):
            return 'route-key'

    source = SimpleNamespace(platform='discord', chat_id='42')
    assert await admit_route_wake(Runner(), None, source, _wake_text(tid, 'crashed'),
                                  'kanban-wake') is True
    assert admitted == [], 'a wake for an archived card must never reach the FIFO'
    log = tmp_path / 'home' / 'logs' / 'delivery-policy-suppressed.log'
    assert log.exists(), 'the drop must be journalled, not silent'
    assert 'card_archived@admit' in log.read_text(encoding='utf-8')


@pytest.mark.asyncio
async def test_admission_still_admits_a_wake_for_an_open_card(tmp_path, monkeypatch):
    from gateway import session_authorities, session_detached, session_local_recovery
    from gateway.config import Platform
    from gateway.session_automation import admit_route_wake

    tid = _board(tmp_path, monkeypatch, status='running')
    admitted = []

    class Authority:
        db = object()
        sessions = {'42': SimpleNamespace(route='route-key', source=None)}

        async def admit_automation(self, adapter, event, identity):
            admitted.append(event.text)

    monkeypatch.setattr(session_authorities, 'active_authority', lambda runner: Authority())
    monkeypatch.setattr(session_detached, 'route_entry',
                        lambda authority, key: SimpleNamespace(session_id='s1'))
    monkeypatch.setattr(session_detached, 'detached_route_of', lambda source: None)
    monkeypatch.setattr(session_detached, 'detached_live', lambda authority, key: None)
    monkeypatch.setattr(session_local_recovery, 'restore_completion_route',
                        lambda runner, key: None)

    class Runner:
        def _session_key_for_source(self, source):
            return 'route-key'

    class Source:
        platform = Platform.LOCAL
        chat_id = '42'
        user_id = None

    assert await admit_route_wake(Runner(), None, Source(), _wake_text(tid, 'crashed'),
                                  'kanban-wake') is True
    assert admitted == [_wake_text(tid, 'crashed')], 'an open card must keep its wake'
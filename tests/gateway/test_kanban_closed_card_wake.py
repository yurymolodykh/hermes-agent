"""A board wake must not reach the route once its card is closed.

Measured incidents:
* t_d0b34c64 — a wake queued while the card was open was delivered 43 minutes after `archived`.
* t_38ac8796 — `crashed` on an `archived` card WAS delivered: the gate read the wake text with a
  regex that only matched the single word `completed`, while every other kind renders as a whole
  sentence out of the locale (`crashed (worker exited); dispatcher will retry`).

Two things change here:

* the card id and the event kinds travel as STRUCTURED data on the wake
  (``kanban_card_id`` / ``kanban_event_kinds``), so the gate never has to guess from prose;
* the text fallback is checked against the strings the notifier really sends — built through
  ``agent.i18n`` from ``locales/*.yaml`` and the ``kanban.wake.message`` template — instead of a
  hand-written literal that drifted from production.

`completed` stays deliverable on a `done` card: that is the receipt a person reads.
"""
import pytest
from types import SimpleNamespace

from gateway.config import Platform
from gateway.run import GatewayRunner  # module level: a test-time import re-runs hermes_bootstrap


#: Every kind the notifier can put into a wake (`_WAKE_KINDS` in the notifier).
_WAKE_KINDS = ('completed', 'crashed', 'gave_up', 'timed_out', 'blocked',
               'review_requested', 'changes_requested', 'block_loop_detected')


def _board(tmp_path, monkeypatch, status=None, task_id=None):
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


def _wake_text(task_id, kinds=('crashed',), lang=None):
    """The text the notifier really sends, built the way ``build_wake_text`` builds it."""
    from agent.i18n import t
    extra = {'lang': lang} if lang else {}
    status = t('gateway.kanban.wake.status_joiner', **extra).join(
        t(f'gateway.kanban.wake.{kind}', **extra) for kind in kinds)
    return t('gateway.kanban.wake.message', task_id=task_id, status=status, title='closed card',
             assignee='worker', board='default', **extra)


@pytest.mark.parametrize('lang', ['en', 'ru'])
@pytest.mark.parametrize('kind', _WAKE_KINDS)
def test_the_text_fallback_recognises_every_kind_the_notifier_sends(tmp_path, monkeypatch, kind, lang):
    """Regression for the t_38ac8796 defect: the pre-fix regex matched `completed` only."""
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='archived')
    text = _wake_text(tid, kinds=(kind,), lang=lang)
    reason = closed_card_wake_reason(text)
    assert reason is not None, f'a {kind!r} wake on an archived card was not recognised: {text!r}'
    assert reason[0] == tid
    assert reason[1] == (kind,)
    assert reason[2] == 'archived'


@pytest.mark.parametrize('kind', _WAKE_KINDS)
def test_the_structured_reference_needs_no_text_parsing(tmp_path, monkeypatch, kind):
    """The production path: id and kind come from the event metadata, the text is not inspected."""
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='archived')
    assert closed_card_wake_reason('not even a board wake', card_id=tid,
                                   kinds=(kind,)) == (tid, (kind,), 'archived')


def test_the_structured_reference_wins_over_a_misleading_text(tmp_path, monkeypatch):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='archived')
    other = _board(tmp_path, monkeypatch, status='running')
    reason = closed_card_wake_reason(f'[kanban] Task {other} crashed.',
                                     card_id=tid, kinds=('crashed',))
    assert reason == (tid, ('crashed',), 'archived')


def test_a_mixed_batch_keeps_the_completion_receipt(tmp_path, monkeypatch):
    """One message carrying `crashed` and `completed` on a `done` card is the receipt: deliver it."""
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='done')
    assert closed_card_wake_reason(_wake_text(tid, kinds=('crashed', 'completed')),
                                   card_id=tid, kinds=('crashed', 'completed')) is None


#: Kinds a `done` card still drops: machine flow that no longer matters once the card closed.
#: `blocked` / `block_loop_detected` are NOT here — on `done` they still say something a person
#: must decide, and the shipped `_SUPPRESSED_ON_DONE` set does not list them.
_SUPPRESSED_ON_DONE = ('crashed', 'gave_up', 'timed_out', 'review_requested', 'changes_requested')


@pytest.mark.parametrize('kind', _SUPPRESSED_ON_DONE)
def test_a_done_card_drops_the_failure_kinds(tmp_path, monkeypatch, kind):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='done')
    assert closed_card_wake_reason(_wake_text(tid, kinds=(kind,)),
                                   card_id=tid, kinds=(kind,)) == (tid, (kind,), 'done')


def test_a_done_card_still_delivers_the_completion_receipt(tmp_path, monkeypatch):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='done')
    assert closed_card_wake_reason(_wake_text(tid, kinds=('completed',)),
                                   card_id=tid, kinds=('completed',)) is None


@pytest.mark.parametrize('status', ['running', 'ready', 'todo', 'blocked', 'review'])
def test_an_open_card_takes_every_wake(tmp_path, monkeypatch, status):
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status=status)
    assert closed_card_wake_reason(_wake_text(tid), card_id=tid, kinds=('crashed',)) is None


def test_unknown_card_and_foreign_text_are_left_alone(tmp_path, monkeypatch):
    from gateway.session_automation import closed_card_wake_reason
    _board(tmp_path, monkeypatch, status='archived')
    assert closed_card_wake_reason(_wake_text('t_ffffffff')) is None
    assert closed_card_wake_reason('Goal continuation, not a board wake') is None
    assert closed_card_wake_reason('') is None


def test_foreign_prose_inside_a_wake_shape_is_never_swallowed(tmp_path, monkeypatch):
    """A text that only resembles a wake (`[kanban] Task <id> ...`) but carries a wording the
    locale does not define must not be treated as a closed-card reference."""
    from gateway.session_automation import closed_card_wake_reason
    tid = _board(tmp_path, monkeypatch, status='archived')
    assert closed_card_wake_reason(f'[kanban] Task {tid} review the diff yourself.') is None
    assert closed_card_wake_reason(f'[kanban] Task {tid} crashed because I said so.') is None


def test_an_unreadable_board_keeps_the_wake(tmp_path, monkeypatch):
    """Fail-open: a missing/locked board must never swallow a wake or stall the route."""
    from gateway.session_automation import closed_card_wake_reason
    monkeypatch.setenv('HERMES_KANBAN_DB', str(tmp_path / 'absent' / 'board.db'))
    assert closed_card_wake_reason(_wake_text('t_5c1d0a01')) is None


@pytest.mark.asyncio
async def test_admission_drops_a_wake_for_an_archived_card(tmp_path, monkeypatch):
    """The gateway path: the wake is dropped, nothing is admitted, and the drop is journalled."""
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
    assert await admit_route_wake(
        Runner(), None, source, _wake_text(tid), 'kanban-wake',
        {'kanban_card_id': tid, 'kanban_event_kinds': ['crashed']}) is True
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

    text = _wake_text(tid)
    assert await admit_route_wake(
        Runner(), None, Source(), text, 'kanban-wake',
        {'kanban_card_id': tid, 'kanban_event_kinds': ['crashed']}) is True
    assert admitted == [text], 'an open card must keep its wake'


# ---------------------------------------------------------------------------
# AC1 in the gateway's own words: `crashed` + `archived` through the real notifier and the real
# authority route — no row in `messages`, a `card_archived` line in the policy journal; the same
# wake on a `running` card is delivered. RED before the fix (the text-only gate missed `crashed`).
# ---------------------------------------------------------------------------

async def _one_notifier_tick(monkeypatch, runner):
    import asyncio
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await runner._kanban_notifier_watcher(interval=1)


def _subscribed_crashed_card(tmp_path, monkeypatch, status):
    """A real card with a real `notify+wake` subscription and a `crashed` event booked *before*
    the archive — the wake is queued while the card is open (`crashed` at 469, `archived` at 570)
    and the card is closed by the time delivery checks it. That is the closed-card-wake scenario.

    The event deliberately precedes the closure: a failure booked *after* it is the separate
    `_is_stale` echo, handled (and left untouched) by the notifier's own gate.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "board.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="crashed card", assignee="worker",
                             session_id="agent:main:telegram:dm:42")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="42", user_id="42",
                           chat_type="dm", delivery_mode="notify+wake")
        # Setting-chat binding = the chat the card was created in (owner rule 14.12.2026).
        conn.execute(
            "UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = '42' WHERE id = ?",
            (tid,),
        )
        conn.commit()
        # Subscribe first, then book the failure (a new sub starts caught up to MAX(event id)).
        kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, ?, 'crashed', NULL, ?)", (tid, run_id, 1_795_209_469))
        if status == "archived":
            conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                         "VALUES (?, NULL, 'archived', NULL, ?)", (tid, 1_795_209_570))
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
        conn.commit()
        return tid
    finally:
        conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,delivered", [("archived", False), ("running", True)])
async def test_crashed_wake_reaches_the_real_notifier_gate(tmp_path, monkeypatch, status, delivered):
    """The incident: `crashed` on an archived card must be dropped and journalled, never delivered."""
    tid = _subscribed_crashed_card(tmp_path, monkeypatch, status)
    sent, handled = [], []

    class Adapter:
        supports_async_delivery = True
        platform = Platform.TELEGRAM

        async def send(self, chat_id, text, metadata=None):
            sent.append(text)

        async def handle_message(self, event):
            handled.append(event.text)
            event._gateway_accepted = True

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {Platform.TELEGRAM: Adapter()}
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()

    await _one_notifier_tick(monkeypatch, runner)

    from agent.i18n import t as _t
    from gateway.owner_delivery_policy import suppression_log_path
    log = suppression_log_path()
    guidance = _t("gateway.kanban.wake.guidance")
    if delivered:
        assert handled, "a crashed wake on a running card must be delivered"
        assert not log.exists() or tid not in log.read_text(encoding="utf-8")
    else:
        assert not handled, f"a crashed wake on an archived card must not be delivered: {handled}"
        # The plain event ping is a different channel from the *wake* this card is about; what must
        # never happen is a wake (the composer text carrying the wake guidance) reaching the route.
        assert not [text for text in sent if guidance in text], (
            f"a wake for an archived card must not be posted: {sent}"
        )
        assert log.exists(), f"the drop must be journalled in {log}, not silent"
        rows = [line for line in log.read_text(encoding="utf-8").splitlines() if tid in line]
        assert rows, f"the suppression journal must name the dropped card: {log.read_text(encoding='utf-8')}"
        import json as _json
        assert any(_json.loads(row).get("reason", "").startswith("card_archived@") for row in rows), \
            f"the journal row must say card_archived@<phase>: {rows}"
        assert any(_json.loads(row).get("event_kind", "").startswith("crashed") for row in rows), \
            f"the journal row must name the event kind: {rows}"


def _subscribed_completed_card(tmp_path, monkeypatch, status):
    """The same real card, but its one event is the `completed` receipt the worker left.

    AC2: a `completed` wake is the message a person reads after the work finished — it is
    delivered even when the card is already `archived`. Only the failure/flow kinds are dropped.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "board.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="completed card", assignee="worker",
                             session_id="agent:main:telegram:dm:42")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="42", user_id="42",
                           chat_type="dm", delivery_mode="notify+wake")
        # Setting-chat binding = the chat the card was created in (owner rule 14.12.2026).
        conn.execute(
            "UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = '42' WHERE id = ?",
            (tid,),
        )
        conn.commit()
        kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, ?, 'completed', ?, ?)",
                     (tid, run_id, '{"summary": "done once", "artifacts": []}', 1_795_209_469))
        if status == "archived":
            conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                         "VALUES (?, NULL, 'archived', NULL, ?)", (tid, 1_795_209_570))
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
        conn.commit()
        return tid
    finally:
        conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["archived", "done"])
async def test_the_completion_receipt_is_delivered_on_a_closed_card(tmp_path, monkeypatch, status):
    """AC2: `completed` on `archived` (and on `done`) reaches the chat — it is the receipt."""
    _subscribed_completed_card(tmp_path, monkeypatch, status)
    sent, handled = [], []

    class Adapter:
        supports_async_delivery = True
        platform = Platform.TELEGRAM

        async def send(self, chat_id, text, metadata=None):
            sent.append(text)

        async def handle_message(self, event):
            handled.append(event.text)
            event._gateway_accepted = True

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {Platform.TELEGRAM: Adapter()}
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()

    await _one_notifier_tick(monkeypatch, runner)

    # The passive notification (the artifact/summary card) is what a person reads: it must land.
    # A `completed` wake additionally *waking* the agent is a separate turn the policy may mute;
    # that mute is journalled, but the receipt itself is never dropped.
    assert sent, f"the completion receipt on a {status} card must be delivered: {sent!r}"
    assert any("done once" in str(text) or "completed" in str(text) for text in sent), sent

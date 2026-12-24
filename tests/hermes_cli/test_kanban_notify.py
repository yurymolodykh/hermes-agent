import asyncio
import json
import sqlite3
import pytest

from pathlib import Path
from types import SimpleNamespace
from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn
from unittest.mock import AsyncMock, MagicMock, patch

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # The board root does NOT follow ``HERMES_HOME`` (shared across profiles by
    # design), so pin it to a temp dir ourselves and drop any inherited DB/board
    # pins. Without this the test resolves to the operator's live board whenever
    # the outer ``tests/conftest.py`` sandbox is absent (sparse checkout, ad-hoc
    # probe) and writes rows there (t_e0c9e1ce / 20.12 "CLI notify probe").
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "kanban"))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    # Allow the kanban notifier path-validator to upload artifacts the
    # tests write under ``tmp_path``. Without this, every artifact-delivery
    # test silently drops files because ``tmp_path`` isn't inside the
    # default ``MEDIA_DELIVERY_SAFE_ROOTS`` cache dirs.
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(tmp_path))
    kb.init_db()
    return home

def test_notify_sub_delivery_mode_persists_and_last_write_wins(kanban_home):
    """delivery_mode persists; an explicit re-subscribe is last-write-wins, a
    ``None`` re-subscribe leaves the existing mode untouched, an unknown value
    is ignored, and none of this clobbers the notifier_profile owner."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="mode sub task", assignee="worker1")
        # Fresh sub without a mode -> defaults to "notify".
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            notifier_profile="owner-a",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1
        assert subs[0]["delivery_mode"] == "notify"
        assert subs[0]["notifier_profile"] == "owner-a"

        # Explicit re-subscribe changes the mode (last-write-wins) and must NOT
        # overwrite the existing owner (owner self-heals only when unset).
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            notifier_profile="owner-b", delivery_mode="wake",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1
        assert subs[0]["delivery_mode"] == "wake"
        assert subs[0]["notifier_profile"] == "owner-a"

        # A None re-subscribe leaves the existing mode untouched.
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["delivery_mode"] == "wake"

        # An unknown mode is ignored (treated like None: no clobber).
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            delivery_mode="bogus",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["delivery_mode"] == "wake"
    finally:
        conn.close()

def test_notify_subscribe_cli_records_discord_multiplex_anchors(kanban_home):
    """The CLI must persist thread route anchors without dropping existing metadata."""
    import argparse

    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="thread route", assignee="worker")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="discord", chat_id="thread",
            thread_id="thread", delivery_metadata={"chat_type": "thread", "existing": "keep"},
        )

    parser = argparse.ArgumentParser()
    kc.build_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args([
        "kanban", "notify-subscribe", tid, "--platform", "discord", "--chat-id", "thread",
        "--thread-id", "thread", "--chat-type", "thread", "--parent-chat-id", "parent",
        "--guild-id", "guild",
    ])
    assert kc.kanban_command(args) == 0

    with kbc.connect() as conn:
        sub = kbn.list_notify_subs(conn, tid)[0]
    assert sub["delivery_metadata"] == {
        "chat_type": "thread", "existing": "keep", "parent_chat_id": "parent", "guild_id": "guild",
    }

def test_notify_sub_chat_type_persists_and_last_write_wins(kanban_home):
    """chat_type persists, defaults to 'dm', an explicit re-subscribe is
    last-write-wins, and a None re-subscribe leaves it untouched. The
    active-wake path replays this field so the woken turn keys to the
    operator's real channel."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="chat_type sub", assignee="worker1")
        # Fresh sub without chat_type -> defaults to "dm".
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["chat_type"] == "dm"

        # Explicit re-subscribe corrects the recorded chat_type (last-write-wins).
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            chat_type="group",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["chat_type"] == "group"

        # A None re-subscribe (here changing only the mode) must NOT clobber
        # the recorded chat_type.
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            delivery_mode="wake",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["chat_type"] == "group"
        assert subs[0]["delivery_mode"] == "wake"
    finally:
        conn.close()

def test_notify_sub_user_id_backfills_legacy_senderless_rows(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="legacy sub", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        assert kbn.list_notify_subs(conn, tid)[0]["user_id"] is None

        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1", user_id="640466638",
        )
        subs = kbn.list_notify_subs(conn, tid)
    finally:
        conn.close()

    assert subs[0]["user_id"] == "640466638"

def test_notify_sub_user_id_alt_persists_and_backfills_legacy_rows(kanban_home):
    """user_id_alt is persisted with the notify subscription routing tuple and
    can backfill a pre-existing row created before the alt id was known."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="alt sub", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            user_id="open-id",
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert subs[0]["user_id"] == "open-id"
        assert subs[0]["user_id_alt"] is None

        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            user_id="open-id", user_id_alt="union-id",
        )
        subs = kbn.list_notify_subs(conn, tid)
    finally:
        conn.close()

    assert subs[0]["user_id"] == "open-id"
    assert subs[0]["user_id_alt"] == "union-id"

@pytest.mark.asyncio
async def test_notifier_notify_plus_wake_sends_and_wakes(kanban_home):
    """notify+wake delivers the passive message AND wakes the agent; a plain
    notify sub only sends. The agent is woken only for the notify+wake sub."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()
    try:
        passive_tid = kb.create_task(conn, title="passive task", assignee="worker1")
        active_tid = kb.create_task(conn, title="active task", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=passive_tid, platform="telegram", chat_id="chat1")
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'chat1' WHERE id = ?", (passive_tid,))
        conn.commit()
        kbn.add_notify_sub(
            conn, task_id=active_tid, platform="telegram", chat_id="chat1",
            delivery_mode="notify+wake",
        )
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'chat1' WHERE id = ?", (active_tid,))
        conn.commit()
        kb.block_task(conn, passive_tid, reason="passive block")
        kb.block_task(conn, active_tid, reason="active block")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}

    fake_adapter = MagicMock()
    sent_msgs: list[str] = []

    async def _send(chat_id, msg, metadata=None):
        sent_msgs.append(msg)

    fake_adapter.send = AsyncMock(side_effect=_send)
    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    wake_mock = AsyncMock()
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # Both subs still get a passive send (notify AND notify+wake send).
    assert len(sent_msgs) == 2
    assert any("passive block" in m for m in sent_msgs)
    assert any("active block" in m for m in sent_msgs)
    # Only the notify+wake sub woke the agent, exactly once.
    wake_mock.assert_awaited_once()
    assert active_tid in wake_mock.await_args.kwargs["text"]

@pytest.mark.asyncio
async def test_notifier_plain_notify_never_wakes_even_with_session_id(kanban_home):
    """Plain/default notify must remain passive even when the task carries a
    creator session_id. This guards against the older unconditional wake path
    that forged adapter.handle_message events after every terminal delivery."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="legacy passive task",
            assignee="worker1",
            session_id="origin-session-id",
        )
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'chat1' WHERE id = ?", (tid,))
        conn.commit()
        kb.block_task(conn, tid, reason="plain notify block")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    fake_adapter = MagicMock()
    fake_adapter.send = AsyncMock()
    fake_adapter.handle_message = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    wake_mock = AsyncMock()
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    fake_adapter.send.assert_awaited_once()
    wake_mock.assert_not_awaited()
    fake_adapter.handle_message.assert_not_awaited()

@pytest.mark.asyncio
async def test_notifier_notify_wake_does_not_wake_on_status_event(kanban_home):
    """notify+wake wakes on terminal outcomes, not on dashboard status churn.

    A ``status`` event is a ``service:status``-class event. The owner delivery
    policy (default: Telegram gets decisions and final deliverables only —
    ``gateway/owner_delivery_policy.OwnerDeliveryConfig``) suppresses it, so the
    notifier neither sends a ping nor wakes for status churn. The cursor still
    advances past the claimed status inside the same claim transaction, so the
    event never re-fires.
    """
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="status-only task", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            delivery_mode="notify+wake",
        )
        kb._append_event(conn, tid, kind="status", payload={"status": "review"})
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    fake_adapter = MagicMock()
    fake_adapter.send = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    wake_mock = AsyncMock()
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    fake_adapter.send.assert_not_awaited()
    wake_mock.assert_not_awaited()

    # The subscribed Telegram chat still holds its subscription (status is
    # non-terminal), and the cursor moved past the suppressed status event so it
    # will not re-fire.
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
    finally:
        conn.close()
    assert len(subs) == 1
    assert int(subs[0]["last_event_id"]) > 0


@pytest.mark.asyncio
async def test_notifier_wake_forwards_persisted_chat_type_and_user_id(kanban_home):
    """The active-wake call must carry the subscription's persisted chat_type and
    user_id so ``deliver_wake`` resolves the operator's real (e.g. group)
    session instead of a hardcoded one."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="group wake", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="grp1",
            user_id="op-42", chat_type="group", delivery_mode="wake",
            notifier_profile="owner-profile",
        )
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'grp1' WHERE id = ?", (tid,))
        conn.commit()
        kb.block_task(conn, tid, reason="group block")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    fake_adapter = MagicMock()
    fake_adapter.send = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: fake_adapter}
    runner._profile_adapters = {"owner-profile": {Platform.TELEGRAM: fake_adapter}}
    runner._authorization_adapter = lambda platform, profile=None: fake_adapter

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    wake_mock = AsyncMock()
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    wake_mock.assert_awaited_once()
    source = wake_mock.await_args.kwargs["source"]
    assert source.chat_type == "group"
    assert source.user_id == "op-42"
    assert source.profile == "owner-profile"

@pytest.mark.asyncio
async def test_notifier_wake_only_skips_send_and_advances_cursor(kanban_home):
    """wake-only: NO passive send, the agent is woken exactly once, and the
    cursor advances so repeated ticks do not re-wake."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="wake only task", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat1",
            delivery_mode="wake",
        )
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'chat1' WHERE id = ?", (tid,))
        conn.commit()
        kb.block_task(conn, tid, reason="wake only block")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}

    fake_adapter = MagicMock()
    fake_adapter.send = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    wake_mock = AsyncMock()
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # wake-only never uses the passive transport...
    fake_adapter.send.assert_not_awaited()
    # ...and wakes the agent exactly once across several ticks (proves the
    # cursor advanced; otherwise it would re-wake on every poll).
    wake_mock.assert_awaited_once()
    assert tid in wake_mock.await_args.kwargs["text"]

    # The subscription survives (blocked is non-terminal) but its cursor moved
    # past the blocked event.
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
    finally:
        conn.close()
    assert len(subs) == 1
    assert int(subs[0]["last_event_id"]) > 0

@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ["gave_up", "crashed", "timed_out"])
async def test_notifier_unsubs_after_abnormal_events(kind, kanban_home):
    """
    Event kinds gave_up / crashed / timed_out do NOT delete the subscription. The
    dispatcher may respawn the task and fire the same event kind again (e.g. a
    worker that crashes, gets reclaimed, and crashes a second time); the user
    must hear about the second event too. Subscriptions are removed only when
    the task hits a truly final status (done / archived) — see the comment on
    TERMINAL_KINDS in gateway/run.py and PR #21398.

    On the owner policy's covered platforms (default: Telegram) these ``service:``
    events are suppressed from delivery (nothing is pinged for a crash/give-up
    on Telegram), but the claim still advances the cursor inside the same write
    txn as the read, so the same event won't re-fire while the subscription
    survives.
    """
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    conn = kbc.connect()

    try:
        tid = kb.create_task(conn, title=f"test {kind} task", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        kb._append_event(conn, tid, kind=kind)
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}

    fake_adapter = MagicMock()
    fake_adapter.send = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # The owner policy suppresses the ``service:{kind}`` event on Telegram, so the
    # user is deliberately not pinged for an abnormal attempt.
    fake_adapter.send.assert_not_awaited()

    # ...but the subscription survives so a respawn-then-same-event cycle
    # reaches the user too. The cursor (last_event_id) advanced inside
    # the same write txn as the claim, so the same event won't re-fire.
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
    finally:
        conn.close()
    assert len(subs) == 1, (
        f"Subscription should survive {kind!r} so the next cycle of the "
        f"same event reaches the user; got {subs!r}"
    )
    assert int(subs[0]["last_event_id"]) >= 1, (
        "Cursor should have advanced past the delivered event "
        "(claim_unseen_events_for_sub advances atomically inside the "
        "same write txn as the read)."
    )

@pytest.mark.asyncio
async def test_notifier_wakes_origin_for_review_and_keeps_subscription(kanban_home):
    """A review handoff keeps the subscription (review is non-final), and the
    ``review_requested`` event is a ``service:`` event that the owner delivery
    policy suppresses on Telegram — nothing is pinged for it and no wake fires,
    while the cursor advances so it does not re-fire. Delivery of the handoff
    happens on the final/completed outcome, not on the review request."""
    from gateway.config import Platform
    from gateway.run import GatewayRunner

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="review handoff", assignee="builder")
        kbn.add_notify_sub(
            conn,
            task_id=task_id,
            platform="telegram",
            chat_id="chat1",
        )
        task = kb.claim_task(conn, task_id, claimer="builder:1")
        assert task is not None
        assert kb.request_review(
            conn,
            task_id,
            summary="Implementation and tests ready.",
            reviewer="reviewer",
            expected_run_id=task.current_run_id,
        )

    runner = object.__new__(GatewayRunner)
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    # This legacy subscription has no notifier-profile stamp. Current gateway
    # ownership rules intentionally expose such rows only to the singleton
    # dispatcher owner, which this focused watcher harness represents.
    runner._kanban_dispatcher_lock_handle = object()
    delivered: list[str] = []

    async def _send(chat_id, message, metadata=None):
        delivered.append(message)

    adapter = MagicMock()
    adapter.name = "telegram"
    adapter.send = AsyncMock(side_effect=_send)
    runner.adapters = {Platform.TELEGRAM: adapter}

    real_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_seconds):
        nonlocal tick_count
        await real_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # review_requested is a service: event — suppressed on Telegram by the owner
    # delivery policy (default: Telegram gets decisions and final deliverables
    # only), so no ping and no delivery for a non-final review request.
    assert delivered == []
    with kbc.connect() as conn:
        assert kbn.list_notify_subs(conn), "review is non-final; subscription must survive"

@pytest.mark.asyncio
async def test_gateway_create_autosubscribes_on_explicit_board(kanban_home):
    """`/kanban --board <slug> create ...` must subscribe on that board.

    The gateway handler currently auto-subscribes after `/kanban create`,
    but the create detection must still work when the shared `--board`
    flag appears before the subcommand, and the subscription must land in
    that board's DB rather than the ambient/default board.
    """
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    kb.create_board("projx")

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    source = SimpleNamespace(
        platform=Platform.TELEGRAM,
        chat_id="chat1",
        chat_type="dm",
        thread_id="20197",
        user_id="u1",
    )
    event = SimpleNamespace(
        text='/kanban --board projx create "hello" --assignee alice',
        source=source,
        message_id="462",
        reply_to_message_id=None,
    )

    out = await GatewayRunner._handle_kanban_command(runner, event)

    assert "subscribed" in out.lower()

    conn = kbc.connect(board="projx")
    try:
        subs = kbn.list_notify_subs(conn)
        tasks = kb.list_tasks(conn)
    finally:
        conn.close()

    assert [t.title for t in tasks] == ["hello"]
    assert len(subs) == 1
    assert subs[0]["chat_id"] == "chat1"
    assert subs[0]["thread_id"] == "20197"
    assert subs[0]["delivery_metadata"] == {
        "chat_type": "dm",
        "direct_messages_topic_id": "20197",
        "telegram_dm_topic_reply_fallback": True,
        "telegram_reply_to_message_id": "462",
        "thread_id": "20197",
    }

    conn = kbc.connect(board="default")
    try:
        assert kbn.list_notify_subs(conn) == []
    finally:
        conn.close()

@pytest.mark.parametrize(
    "chat_type,thread_id,thread_sessions_per_user",
    [
        # Isolated group/channel: no thread, so the participant id is appended
        # to the key when group_sessions_per_user is on.
        ("channel", None, False),
        # Thread with per-user isolation on: the participant id is still
        # appended, so the alt id must survive the round-trip here too.
        ("group", "th-42", True),
    ],
)
@pytest.mark.asyncio
async def test_gateway_autosubscribe_roundtrips_user_id_alt_for_session_key(
    kanban_home, chat_type, thread_id, thread_sessions_per_user,
):
    """The gateway `/kanban create` auto-subscribe must persist ``user_id_alt``
    so a replayed wake rebuilds the *same* session key as the original event.

    ``build_session_key`` keys the participant on ``user_id_alt or user_id``
    (Signal UUID / Feishu union_id carry the canonical participant in the alt
    slot). If the subscription row drops ``user_id_alt``, the replayed source
    falls back to ``user_id`` and lands in a different session — the woken turn
    answers into a parallel conversation. Drive the real handler and compare the
    key built from the original source with the key rebuilt from the persisted
    row.
    """
    from gateway.run import GatewayRunner
    from gateway.config import Platform
    from gateway.session import SessionSource, build_session_key

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    # user_id != user_id_alt is the whole point: the alt id is the canonical
    # participant, so dropping it silently corrupts the session key.
    source = SimpleNamespace(
        platform=Platform.TELEGRAM,
        chat_id="chat1",
        chat_type=chat_type,
        thread_id=thread_id,
        user_id="open-id",
        user_id_alt="union-id",
    )
    event = SimpleNamespace(
        text='/kanban create "hello" --assignee alice',
        source=source,
    )

    out = await GatewayRunner._handle_kanban_command(runner, event)
    assert "subscribed" in out.lower()

    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn)
    finally:
        conn.close()
    assert len(subs) == 1
    row = subs[0]
    assert row["user_id"] == "open-id"
    assert row["user_id_alt"] == "union-id"

    original = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="chat1",
        chat_type=chat_type,
        thread_id=thread_id,
        user_id="open-id",
        user_id_alt="union-id",
    )
    # Reconstruct exactly as the wake path does: from the persisted row.
    replayed = SessionSource(
        platform=Platform(row["platform"]),
        chat_id=row["chat_id"],
        chat_type=row["chat_type"],
        thread_id=row["thread_id"] or None,
        user_id=row["user_id"],
        user_id_alt=row["user_id_alt"],
    )

    original_key = build_session_key(
        original, thread_sessions_per_user=thread_sessions_per_user
    )
    replayed_key = build_session_key(
        replayed, thread_sessions_per_user=thread_sessions_per_user
    )
    assert original_key == replayed_key
    # Regression guard: the canonical alt id — not the raw user_id — is what
    # keys the participant. Proves the alt id actually reached the key.
    assert "union-id" in replayed_key
    assert "open-id" not in replayed_key

@pytest.mark.asyncio
async def test_notifier_artifact_delivery_skips_missing_files(kanban_home, tmp_path, monkeypatch):
    """Missing artifact paths are silently skipped — they may have been
    referenced by name only. The notifier must not crash and must still
    deliver any artifacts that do exist."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway.run import GatewayRunner
    from gateway.config import Platform
    from tools import kanban_tools as kt

    # Allow ``tmp_path`` through the media-delivery safety filter. See the
    # companion test for the full explanation.
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(tmp_path))

    real_pdf = tmp_path / "real.pdf"
    real_pdf.write_bytes(b"%PDF-fake")

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="t", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        conn.execute("UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'chat1' WHERE id = ?", (tid,))
        conn.commit()
        # A dispatcher-spawned worker completes a card it holds a run on: bind the
        # run id like the dispatcher does, or the ownership CAS refuses (#116239).
        assert kb.claim_task(conn, tid) is not None
        run_id = kb._current_run_id(conn, tid)
    finally:
        conn.close()

    import os
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    os.environ["HERMES_KANBAN_TASK"] = tid
    try:
        kt._handle_complete({
            "summary": "one real, one ghost",
            "artifacts": [str(real_pdf), "/tmp/definitely-does-not-exist.pdf"],
        })
    finally:
        os.environ.pop("HERMES_KANBAN_TASK", None)

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()

    fake_adapter = MagicMock()
    fake_adapter.name = "telegram"

    documents_uploaded: list = []

    async def _send(chat_id, msg, metadata=None):
        runner._running = False

    async def _send_document(chat_id, file_path, metadata=None, **_kw):
        documents_uploaded.append(file_path)

    fake_adapter.send = AsyncMock(side_effect=_send)
    fake_adapter.send_document = AsyncMock(side_effect=_send_document)
    fake_adapter.send_multiple_images = AsyncMock()
    from gateway.platforms.base import BasePlatformAdapter
    fake_adapter.extract_local_files = BasePlatformAdapter.extract_local_files

    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep

    async def _fast_sleep(_):
        await _orig_sleep(0)

    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # Only the real file was uploaded.
    assert len(documents_uploaded) == 1
    assert "real.pdf" in documents_uploaded[0]

@pytest.mark.asyncio
async def test_notifier_uploads_review_handoff_artifacts(kanban_home, tmp_path, monkeypatch):
    """A review handoff's files are uploaded from the durable staged copy —
    not the scratch original the reviewer's completion is about to delete."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from hermes_cli import kanban_db_workspace as kbw
    from gateway.run import GatewayRunner
    from gateway.config import Platform

    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(tmp_path))

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="review handoff", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat1")
        ws = kbw.resolve_workspace(kb.get_task(conn, tid))
        kbw.set_workspace_path(conn, tid, ws)
        scratch = ws / "report.pdf"
        scratch.write_bytes(b"%PDF-fake")
        kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        # The summary names the scratch original, which still exists at
        # handoff time: it must not ride along as a second upload.
        assert kb.request_review(
            conn, tid, summary=f"ready for review: {scratch}",
            metadata={"artifacts": [str(scratch)]}, expected_run_id=run_id)
        handoff = [e for e in kb.list_events(conn, tid) if e.kind == "review_requested"][-1]
        attachments = kb.list_attachments(conn, tid)
    finally:
        conn.close()
    staged_path = handoff.payload["artifacts"][0]
    assert staged_path != str(scratch), "handoff must name the staged copy, not the scratch original"
    assert scratch.exists(), "scratch original survives until the reviewer completes"
    assert staged_path == attachments[0].stored_path

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()

    fake_adapter = MagicMock()
    fake_adapter.name = "telegram"

    documents_uploaded: list = []

    async def _send(chat_id, msg, metadata=None):
        runner._running = False

    async def _send_document(chat_id, file_path, metadata=None, **_kw):
        documents_uploaded.append(file_path)

    fake_adapter.send = AsyncMock(side_effect=_send)
    fake_adapter.send_document = AsyncMock(side_effect=_send_document)
    fake_adapter.send_multiple_images = AsyncMock()
    from gateway.platforms.base import BasePlatformAdapter
    fake_adapter.extract_local_files = BasePlatformAdapter.extract_local_files

    runner.adapters = {Platform.TELEGRAM: fake_adapter}

    _orig_sleep = asyncio.sleep
    tick_count = 0

    async def _fast_sleep(_):
        nonlocal tick_count
        await _orig_sleep(0)
        tick_count += 1
        if tick_count >= 3:
            runner._running = False

    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # ``review_requested`` is a ``service:`` event, so the owner delivery policy
    # suppresses it on Telegram: the notifier uploads nothing and sends nothing
    # for a non-final review request. The handoff's staged copy is what a later
    # completion/decision delivery uploads from — verified above at the DB layer.
    assert documents_uploaded == []
    fake_adapter.send.assert_not_awaited()
    assert str(scratch) not in documents_uploaded

# ---------------------------------------------------------------------------
# Migration backfill: pre-delivery_mode gateway subscriptions keep active wake.
#
# Before the delivery_mode column existed, the notifier woke the originating
# session unconditionally whenever the task carried a session_id — so every
# pre-existing gateway subscription had de facto active wake. The column's
# 'notify' DEFAULT alone would silently disable that on upgrade. The migration
# backfills first-add rows: gateway platforms -> 'notify+wake', tui -> 'notify'.
# ---------------------------------------------------------------------------

def test_migration_backfills_legacy_gateway_subs_to_notify_wake(kanban_home):
    from hermes_cli.kanban_db_connect import _migrate_add_optional_columns

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="legacy sub upgrade")
        # Simulate a pre-delivery_mode database: drop the column entirely,
        # then insert legacy-shaped rows (one gateway, one tui).
        conn.execute("ALTER TABLE kanban_notify_subs DROP COLUMN delivery_mode")
        conn.execute(
            "INSERT INTO kanban_notify_subs "
            "(task_id, platform, chat_id, thread_id, created_at) "
            "VALUES (?, 'telegram', 'legacy-chat', '', 1)",
            (task_id,),
        )
        conn.execute(
            "INSERT INTO kanban_notify_subs "
            "(task_id, platform, chat_id, thread_id, created_at) "
            "VALUES (?, 'tui', 'tui-session-1', '', 1)",
            (task_id,),
        )
        # Re-run the idempotent migration: first-add of delivery_mode must
        # backfill gateway rows to notify+wake and leave tui rows on notify.
        _migrate_add_optional_columns(conn)
        rows = {
            r["platform"]: r["delivery_mode"]
            for r in conn.execute(
                "SELECT platform, delivery_mode FROM kanban_notify_subs "
                "WHERE task_id = ?",
                (task_id,),
            )
        }
    assert rows["telegram"] == "notify+wake", (
        "Legacy gateway subscription lost active wake across the upgrade"
    )
    assert rows["tui"] == "notify"

def test_migration_backfill_runs_only_on_first_add(kanban_home):
    from hermes_cli.kanban_db_connect import _migrate_add_optional_columns

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="explicit downgrade survives")
        kbn.add_notify_sub(
            conn,
            task_id=task_id,
            platform="telegram",
            chat_id="chat-x",
            delivery_mode="notify",
        )
        # Column already exists -> re-running the migration must NOT touch
        # the user's explicit 'notify' choice.
        _migrate_add_optional_columns(conn)
        row = conn.execute(
            "SELECT delivery_mode FROM kanban_notify_subs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    assert row["delivery_mode"] == "notify"

# ---------------------------------------------------------------------------
# Issue #73030: _inherit_notify_subs (link_tasks / decompose path) must copy
# EVERY routing column — chat_type, user_id_alt, delivery_mode, and
# delivery_metadata. Before the fix it copied only platform/chat/thread/user/
# profile, so a DM-originated child completion fell back to chat_type='group'
# and woke a fresh group-scoped session instead of the originating DM, and
# Telegram DM-topic subs lost their persisted reply-fallback metadata.
# ---------------------------------------------------------------------------

def _add_full_parent_sub(kb, conn, parent):
    kbn.add_notify_sub(
        conn, task_id=parent, platform="telegram", chat_id="chat1",
        thread_id="topic1", user_id="user1", user_id_alt="alt-1",
        chat_type="dm", notifier_profile="default",
        delivery_mode="notify+wake",
        delivery_metadata={"reply_fallback": "general", "topic_name": "ops"},
    )

def _assert_full_inherited_sub(subs):
    assert len(subs) == 1
    s = subs[0]
    assert s["platform"] == "telegram"
    assert s["chat_id"] == "chat1"
    assert s["thread_id"] == "topic1"
    assert s["user_id"] == "user1"
    assert s["user_id_alt"] == "alt-1", "user_id_alt dropped during inheritance"
    assert s["chat_type"] == "dm", (
        "chat_type dropped during inheritance — wake would key to a "
        "group-scoped session instead of the originating DM (issue #73030)"
    )
    assert s["delivery_mode"] == "notify+wake"
    md = s["delivery_metadata"]
    assert md and md.get("reply_fallback") == "general", (
        "delivery_metadata dropped during inheritance (issue #73030)"
    )

def test_link_tasks_inherits_all_routing_columns(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        # Pre-existing child, linked after the fact — exercises
        # _inherit_notify_subs directly (not the create_task parents path).
        child = kb.create_task(conn, title="existing child", assignee="w1")
        kb.link_tasks(conn, parent, child)
        subs = kbn.list_notify_subs(conn, child)
    finally:
        conn.close()
    _assert_full_inherited_sub(subs)

def test_create_with_parents_inherits_delivery_metadata(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        child = kb.create_task(
            conn, title="graph child", assignee="w1", parents=[parent],
        )
        subs = kbn.list_notify_subs(conn, child)
    finally:
        conn.close()
    _assert_full_inherited_sub(subs)

# ---------------------------------------------------------------------------
# A card *born* in a needs-attention state (blocked in the same transaction as
# created — the size-gate/initial_status path) must not have its ``blocked``
# decision swallowed by the "new subs start caught up to MAX(id)" watermark.
# Without the fix the born ``blocked`` event id <= the initial cursor, so the
# notifier never claims it → no delivery and no ``stale:decision:status=...``
# suppression row: the card "просто исчезло" (t_1e3f4d3a).
# ---------------------------------------------------------------------------

def _blocked_event_id(conn, tid):
    return conn.execute(
        "SELECT id FROM task_events WHERE task_id = ? AND kind = 'blocked' "
        "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()[0]

def test_inherited_sub_for_born_blocked_card_leaves_decision_claimable(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        # Born parked: ``initial_status='blocked'`` appends a ``blocked`` event
        # inside the same transaction that inherits (and thus subscribes) the
        # child — exactly the seam where the caught-up watermark used to claim
        # the decision before the notifier ever saw it.
        child = kb.create_task(
            conn, title="born blocked child", assignee="w1",
            parents=[parent], initial_status="blocked",
        )
        blocked_ev = _blocked_event_id(conn, child)
        subs = kbn.list_notify_subs(conn, child)
        assert len(subs) == 1
        assert int(subs[0]["last_event_id"]) < blocked_ev, (
            "a born-blocked card's subscription must leave its ``blocked`` "
            f"decision claimable; cursor {subs[0]['last_event_id']} >= blocked "
            f"event {blocked_ev}"
        )
        # The notifier's claim must surface the born ``blocked`` decision.
        _, claimed_cursor, events = kbn.claim_unseen_events_for_sub(
            conn, task_id=child, platform="telegram", chat_id="chat1",
            thread_id="topic1", kinds=["blocked"],
        )
        assert [ev.kind for ev in events] == ["blocked"], (
            "the born ``blocked`` decision must be claimed exactly once "
            f"({[ev.kind for ev in events]})"
        )
        assert claimed_cursor >= blocked_ev, "claim must settle the cursor past the decision"
    finally:
        conn.close()

def test_inherited_sub_for_open_child_stays_caught_up(kanban_home):
    """Control: a normally-created (running) child keeps the caught-up guarantee."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        child = kb.create_task(conn, title="plain child", assignee="w1", parents=[parent])
        max_ev = conn.execute(
            "SELECT MAX(id) FROM task_events WHERE task_id = ?", (child,)).fetchone()[0]
        subs = kbn.list_notify_subs(conn, child)
        assert int(subs[0]["last_event_id"]) >= max_ev, (
            "a normal child must keep the caught-up watermark so no history replays"
        )
        _, _, events = kbn.claim_unseen_events_for_sub(
            conn, task_id=child, platform="telegram", chat_id="chat1",
            thread_id="topic1", kinds=["blocked"],
        )
        assert events == []
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Late-subscription swallow (t_1d4fff59 / t_923fe40a, 14.12.2026): a card born
# ``blocked`` whose subscription is inherited/created only AFTER the card moved
# past the decision gets a caught-up watermark above the ``blocked`` event.
# The event is then claimable by nobody — it must surface through the
# ``sub-born-above-event`` collector branch so the suppression journal gets a
# reason row instead of silence ("просто исчезло").
# ---------------------------------------------------------------------------

def _collector_rows(conn, tid, event_id):
    from hermes_cli import kanban_db_notify as kbn
    kbn._ensure_unsubscribed_terminal_table(conn)
    return [r for r in kbn.unsubscribed_terminal_events(conn)
            if r["task_id"] == tid and r["event_id"] == event_id]

def test_late_inherited_sub_above_resolved_block_surfaces_for_suppression(kanban_home):
    """t_923fe40a live repro: born blocked → unblocked → subscription arrives late."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        child = kb.create_task(
            conn, title="born blocked, linked late", assignee="w1",
            initial_status="blocked",
        )
        blocked_ev = _blocked_event_id(conn, child)
        assert kb.unblock_task(conn, child)
        kb.link_tasks(conn, parent, child)  # late inheritance: sub born above the block
        subs = kbn.list_notify_subs(conn, child)
        assert subs, "link_tasks must inherit the parent subscription"
        assert int(subs[0]["last_event_id"]) >= blocked_ev, (
            "the late subscription is born above the resolved block"
        )
        rows = _collector_rows(conn, child, blocked_ev)
        assert rows, (
            "a blocked event no subscription can claim must surface for "
            "suppression journaling, not vanish"
        )
        assert rows[0]["reason"] == "sub-born-above-event", rows[0]
    finally:
        conn.close()

def test_late_sub_while_card_still_blocked_keeps_decision_claimable(kanban_home):
    """Control: a subscription created while the card is STILL blocked anchors below
    the decision (t_1e3f4d3a fix) — claimable, so the collector must not journal it."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        child = kb.create_task(
            conn, title="born blocked, late sub", assignee="w1", initial_status="blocked",
        )
        blocked_ev = _blocked_event_id(conn, child)
        kbn.add_notify_sub(
            conn, task_id=child, platform="telegram", chat_id="chat9",
            user_id="u9", user_id_alt="alt9",
        )
        subs = kbn.list_notify_subs(conn, child)
        assert int(subs[0]["last_event_id"]) < blocked_ev, (
            "the still-blocked anchor must keep the decision claimable"
        )
        assert _collector_rows(conn, child, blocked_ev) == []
    finally:
        conn.close()

def test_claimed_decision_is_not_collected_as_born_above(kanban_home):
    """The claim is the fork into delivery or stale suppression; once a subscription
    claimed the decision, the collector must never journal it as born-above."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        parent = kb.create_task(conn, title="root", assignee=None)
        _add_full_parent_sub(kb, conn, parent)
        child = kb.create_task(
            conn, title="born blocked child", assignee="w1",
            parents=[parent], initial_status="blocked",
        )
        blocked_ev = _blocked_event_id(conn, child)
        _, _, events = kbn.claim_unseen_events_for_sub(
            conn, task_id=child, platform="telegram", chat_id="chat1",
            thread_id="topic1", kinds=["blocked"],
        )
        assert [ev.kind for ev in events] == ["blocked"]
        assert _collector_rows(conn, child, blocked_ev) == [], (
            "a claimed decision has a trail; the collector must not re-journal it"
        )
    finally:
        conn.close()

def test_decision_predating_subscription_is_not_collected(kanban_home):
    """Control for the pre-date guard: a subscription that existed when the block
    fired and has since moved its watermark past it (claimed-and-delivered, incl.
    rows predating claim-marking) must not be journalled."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="live card", assignee="w1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat5",
            user_id="u5", user_id_alt="alt5",
        )
        # The subscription must PRE-DATE the block event for the guard to apply;
        # inside one test second the epoch-second timestamps would be equal.
        conn.execute(
            "UPDATE kanban_notify_subs SET created_at = created_at - 3600 WHERE task_id = ?",
            (tid,),
        )
        conn.commit()
        kb.block_task(conn, tid, reason="need input", kind="needs_input")
        blocked_ev = _blocked_event_id(conn, tid)
        # Simulate the watermark having advanced past the decision (claim/delivery).
        conn.execute(
            "UPDATE kanban_notify_subs SET last_event_id = "
            "(SELECT MAX(id) FROM task_events WHERE task_id = ?) WHERE task_id = ?",
            (tid, tid),
        )
        conn.commit()
        assert _collector_rows(conn, tid, blocked_ev) == []
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Stale done-subscription GC (purge_stale_done_notify_subs)
# ---------------------------------------------------------------------------

def _make_done_task_with_sub(kb, conn, *, title, chat_id):
    tid = kb.create_task(conn, title=title, assignee="worker1")
    kbn.add_notify_sub(
        conn, task_id=tid, platform="telegram", chat_id=chat_id,
        notifier_profile="default",
    )
    assert kb.complete_task(conn, tid, summary="done")
    return tid

def _backdate_task(kb, conn, tid, *, days):
    """Push a task's entire event history + completion into the past."""
    past = int(__import__("time").time()) - days * 86400
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE task_events SET created_at = ? WHERE task_id = ?",
            (past, tid),
        )
        conn.execute(
            "UPDATE tasks SET completed_at = ?, created_at = ? WHERE id = ?",
            (past, past, tid),
        )

def test_gc_purges_stale_done_sub_keeps_fresh_one(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        stale = _make_done_task_with_sub(kb, conn, title="old done", chat_id="c-stale")
        fresh = _make_done_task_with_sub(kb, conn, title="new done", chat_id="c-fresh")
        _backdate_task(kb, conn, stale, days=45)

        purged = kbn.purge_stale_done_notify_subs(conn, max_age_days=30)

        assert purged == 1
        assert kbn.list_notify_subs(conn, stale) == []
        # A done task inside the retention window keeps its subscription —
        # it may still be reopened for review corrections.
        assert len(kbn.list_notify_subs(conn, fresh)) == 1
    finally:
        conn.close()

def test_gc_honors_configured_retention_days(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    # The watcher reads kanban.done_sub_retention_days from config; the
    # shipped default must exist and drive the sweep when passed through.
    default_days = DEFAULT_CONFIG["kanban"]["done_sub_retention_days"]
    assert isinstance(default_days, int) and default_days > 0

    conn = kbc.connect()
    try:
        tid = _make_done_task_with_sub(kb, conn, title="ten days old", chat_id="c-10d")
        _backdate_task(kb, conn, tid, days=10)

        # Under the shipped default (>= 30d) a 10-day-old done task is fresh.
        assert kbn.purge_stale_done_notify_subs(conn, max_age_days=default_days) == 0
        assert len(kbn.list_notify_subs(conn, tid)) == 1

        # A tighter user-configured retention purges the same row.
        assert kbn.purge_stale_done_notify_subs(conn, max_age_days=7) == 1
        assert kbn.list_notify_subs(conn, tid) == []

        # Zero (and below) disables the sweep entirely.
        tid2 = _make_done_task_with_sub(kb, conn, title="ancient", chat_id="c-anc")
        _backdate_task(kb, conn, tid2, days=3650)
        assert kbn.purge_stale_done_notify_subs(conn, max_age_days=0) == 0
        assert len(kbn.list_notify_subs(conn, tid2)) == 1
    finally:
        conn.close()

def test_gc_spares_reopened_task_even_when_old(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = _make_done_task_with_sub(kb, conn, title="reopened", chat_id="c-reopen")
        _backdate_task(kb, conn, tid, days=90)
        # Reopen: the task leaves ``done``, so even with an ancient event
        # history the GC must not touch its subscription.
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
            kb._append_event(conn, tid, "status", {"status": "ready"})
        # Backdate the reopen event too — status alone must protect it.
        _backdate_task(kb, conn, tid, days=90)

        assert kbn.purge_stale_done_notify_subs(conn, max_age_days=30) == 0
        assert len(kbn.list_notify_subs(conn, tid)) == 1
    finally:
        conn.close()

def _set_task_status(kb, conn, tid, status):
    """Force a task into ``status`` with a matching status event."""
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
        kb._append_event(conn, tid, "status", {"status": status})

def test_gc_purges_blocked_task_that_never_done(kanban_home):
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="stuck blocked", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="telegram", chat_id="c-blocked",
            notifier_profile="default",
        )
        _set_task_status(kb, conn, tid, "blocked")
        _backdate_task(kb, conn, tid, days=45)

        purged = kbn.purge_stale_done_notify_subs(conn, max_age_days=30)

        assert purged == 1
        assert kbn.list_notify_subs(conn, tid) == []
    finally:
        conn.close()


# --- one DM subscription per person (duplicate-delivery regression) ---------

def _raw_dm_sub(conn, task_id, user_id, chat_id, *, platform="local", created_at=1000,
                last_event_id=0, last_ping_event_id=0, chat_type="dm", notifier_profile=None,
                user_id_alt=None):
    """Insert a subscription row directly, bypassing add_notify_sub's collapsing,
    to reproduce a board written by an older build that accumulated duplicates."""
    with kb.write_txn(conn):
        conn.execute(
            "INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, user_id, "
            "user_id_alt, chat_type, notifier_profile, delivery_mode, created_at, last_event_id, "
            "last_ping_event_id) "
            "VALUES (?, ?, ?, '', ?, ?, ?, ?, 'notify+wake', ?, ?, ?)",
            (task_id, platform, chat_id, user_id, user_id_alt, chat_type, notifier_profile,
             created_at, last_event_id, last_ping_event_id),
        )


def test_add_notify_sub_keeps_one_dm_row_per_person(kanban_home):
    """A second DM chat for the same person on the same task must not create a
    second row: that row is what delivered the same crash twice. Group subs of
    the same person stay — there the chat is the audience."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="dm dedupe", assignee="worker1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-old",
                           user_id="uid:1001", chat_type="dm", delivery_mode="notify+wake")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-new",
                           user_id="uid:1001", chat_type="dm", delivery_mode="notify+wake")
        subs = kbn.list_notify_subs(conn, tid)
        assert [s["chat_id"] for s in subs] == ["local-new"], "the newest DM chat must win"

        # A group sub for the same person is a different audience and survives.
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="group-1",
                           user_id="uid:1001", chat_type="group")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="group-2",
                           user_id="uid:1001", chat_type="group")
        chats = sorted(s["chat_id"] for s in kbn.list_notify_subs(conn, tid))
        assert chats == ["group-1", "group-2", "local-new"]

        # A different person on the same task is untouched.
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-other",
                           user_id="uid:2002", chat_type="dm")
        assert len(kbn.list_notify_subs(conn, tid)) == 4
    finally:
        conn.close()


def test_add_notify_sub_collapses_alt_identity_row(kanban_home):
    """A person identified only by ``user_id_alt`` (Signal UUID / Feishu union_id)
    is still the same person: a re-subscribe that carries the numeric id must
    collapse the legacy alt-only row instead of leaving two deliveries."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="alt identity", assignee="worker1")
        _raw_dm_sub(conn, tid, None, "local-old", user_id_alt="uuid-sig-1", created_at=1000,
                    last_event_id=7)
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-new",
                           user_id_alt="uuid-sig-1", user_id="uid:1001",
                           chat_type="dm", delivery_mode="notify+wake")
        subs = kbn.list_notify_subs(conn, tid)
        assert [s["chat_id"] for s in subs] == ["local-new"], "alt-only row must collapse"
        assert int(subs[0]["last_event_id"]) == 7, "watermark from the alt row must survive"

        # And a later alt-only subscribe collapses the numeric-id row back.
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-sig",
                           user_id_alt="uuid-sig-1", chat_type="dm")
        assert [s["chat_id"] for s in kbn.list_notify_subs(conn, tid)] == ["local-sig"]

        # A row with NO identity at all is never collapsed with anything.
        _raw_dm_sub(conn, tid, None, "local-anon-a", created_at=1)
        _raw_dm_sub(conn, tid, None, "local-anon-b", created_at=2)
        assert kbn.list_duplicate_dm_notify_subs(conn) == []
        assert {"local-anon-a", "local-anon-b"} <= {s["chat_id"] for s in kbn.list_notify_subs(conn, tid)}
    finally:
        conn.close()


def test_add_notify_sub_widens_cursor_when_collapsing_dm(kanban_home):
    """Collapsing two DM rows must not replay or skip: the surviving row keeps the
    group's highest delivered-event watermark."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="cursor widen", assignee="worker1")
        _raw_dm_sub(conn, tid, "uid:1001", "local-a", created_at=1000, last_event_id=10,
                    last_ping_event_id=10)
        _raw_dm_sub(conn, tid, "uid:1001", "local-b", created_at=2000, last_event_id=15,
                    last_ping_event_id=12)
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-b",
                           user_id="uid:1001", chat_type="dm")
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1
        assert int(subs[0]["last_event_id"]) == 15
        assert int(subs[0]["last_ping_event_id"]) == 12
    finally:
        conn.close()


def test_collapse_duplicate_dm_notify_subs_cleans_history_without_losing_anyone(kanban_home):
    """The one-shot cleanup: historical duplicates are collapsed, every person
    keeps a subscription, group rows are untouched, and a second run is a no-op."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="history dup", assignee="worker1")
        # Three sessions of one person, plus one session of another person.
        for i, chat in enumerate(("local-s1", "local-s2", "local-s3")):
            _raw_dm_sub(conn, tid, "uid:1001", chat, created_at=1000 + i,
                        last_event_id=100 + i)
        _raw_dm_sub(conn, tid, "uid:2002", "local-x", created_at=1000)
        # A legitimate multi-chat group audience for the same person.
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="g1",
                           user_id="uid:1001", chat_type="group")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="g2",
                           user_id="uid:1001", chat_type="group")

        before = kbn.list_notify_subs(conn, tid)
        dup_groups = kbn.list_duplicate_dm_notify_subs(conn)
        assert len(dup_groups) == 1
        assert dup_groups[0]["keep"]["chat_id"] == "local-s3"
        assert len(dup_groups[0]["redundant"]) == 2

        outcome = kbn.collapse_duplicate_dm_notify_subs(conn)
        assert outcome == {"groups": 1, "deleted": 2}

        after = kbn.list_notify_subs(conn, tid)
        # Nobody lost a subscription.
        assert {(s["user_id"], s["platform"]) for s in before} == {
            (s["user_id"], s["platform"]) for s in after}
        assert sorted((s["platform"], s["chat_id"]) for s in after) == [
            ("local", "local-s3"), ("local", "local-x"),
            ("telegram", "g1"), ("telegram", "g2"),
        ]
        kept = next(s for s in after if s["chat_id"] == "local-s3")
        assert int(kept["last_event_id"]) == 102, "the widest watermark must survive"

        # Idempotent: nothing left to collapse.
        assert kbn.collapse_duplicate_dm_notify_subs(conn) == {"groups": 0, "deleted": 0}
    finally:
        conn.close()


def test_dm_dedupe_survivor_prefers_setting_chat_then_active_then_newest(kanban_home):
    """The chat that survives a duplicate DM group is the one the card was created
    from; without it the most recently ACTIVE row, and only then the newest row.
    Two people on one card stay two deliveries (different person = different key)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="dm survivor rule", assignee="worker1")
        _raw_dm_sub(conn, tid, "uid:1001", "local-origin", created_at=1000)
        _raw_dm_sub(conn, tid, "uid:1001", "local-active", created_at=2000, last_ping_event_id=9)
        _raw_dm_sub(conn, tid, "uid:1001", "local-newest", created_at=3000)
        conn.execute("UPDATE tasks SET origin_platform='local', origin_chat_id='local-origin' WHERE id=?", (tid,))
        conn.commit()

        group = kbn.list_duplicate_dm_notify_subs(conn)[0]
        assert group["keep"]["chat_id"] == "local-origin", "setting chat must win"
        assert group["keep_reason"] == "origin_chat"

        # No setting chat in the group -> the active row wins over a newer passive one.
        conn.execute("UPDATE tasks SET origin_chat_id='local-missing' WHERE id=?", (tid,))
        conn.commit()
        group = kbn.list_duplicate_dm_notify_subs(conn)[0]
        assert group["keep"]["chat_id"] == "local-active"
        assert group["keep_reason"] == "active_newest"

        # No active row -> newest created_at wins.
        conn.execute("UPDATE kanban_notify_subs SET last_ping_event_id=0 WHERE task_id=?", (tid,))
        conn.commit()
        group = kbn.list_duplicate_dm_notify_subs(conn)[0]
        assert group["keep"]["chat_id"] == "local-newest"

        outcome = kbn.collapse_duplicate_dm_notify_subs(conn)
        assert outcome == {"groups": 1, "deleted": 2}
        assert [s["chat_id"] for s in kbn.list_notify_subs(conn, tid)] == ["local-newest"]
        assert kbn.collapse_duplicate_dm_notify_subs(conn) == {"groups": 0, "deleted": 0}
    finally:
        conn.close()


def test_dm_dedupe_delivers_once_per_person_and_keeps_two_people(kanban_home, monkeypatch):
    """One person with two DM rows on a card receives ONE delivery per tick; two
    different people on the same card each receive their own."""
    from gateway import kanban_watchers_notifier as kwn

    def _delivery(chat_id, user_id, created_at=1000):
        return {"sub": {"task_id": "t1", "platform": "local", "chat_id": chat_id,
                        "thread_id": "", "user_id": user_id, "chat_type": "dm",
                        "created_at": created_at}, "events": [], "board": "default"}

    seeded = [
        _delivery("local-a", "uid:1001", 1000),
        _delivery("local-b", "uid:1001", 2000),
        _delivery("local-c", "uid:2002", 1500),
    ]

    collector = object.__new__(kwn._Collector)
    collector.deliveries = list(seeded)
    collector._dedupe_dm_deliveries()

    kept = sorted((d["sub"]["user_id"], d["sub"]["chat_id"]) for d in collector.deliveries)
    assert kept == [("uid:1001", "local-b"), ("uid:2002", "local-c")], kept


def test_notifier_tick_merges_events_of_collapsed_dm_deliveries(kanban_home, monkeypatch):
    """Collapsing duplicate DM deliveries must not strand already-claimed events.

    Each row claims its own events and atomically moves its own cursor, so a row
    that is dropped after the claim has already consumed its slice: if its events
    were not carried over, they would never be delivered again (both cursors are
    past them) — silence instead of a notice. Two rows with DIFFERENT cursors
    (101..160 vs 151..160) must therefore yield one delivery with 60 distinct
    events, ascending, and a cursor span wide enough to rewind over all of them.

    Mutation: drop the event merge in ``_dedupe_dm_deliveries`` (keep only the
    survivor's own ``events``) and this reddens with 10 events instead of 60.
    """
    from gateway import kanban_watchers_notifier as kwn

    class _Ev:
        def __init__(self, ev_id, kind="crashed"):
            self.id = ev_id
            self.kind = kind

    def _delivery(chat_id, created_at, ev_ids, old_cursor, cursor):
        return {"sub": {"task_id": "t1", "platform": "local", "chat_id": chat_id,
                        "thread_id": "", "user_id": "uid:1001", "chat_type": "dm",
                        "created_at": created_at},
                "events": [_Ev(i) for i in ev_ids], "old_cursor": old_cursor,
                "cursor": cursor, "categories": {i: ("decision", "test") for i in ev_ids},
                "board": "default"}

    seeded = [
        _delivery("local-old", 1000, range(101, 161), 100, 160),
        _delivery("local-new", 2000, range(151, 161), 150, 160),
    ]

    class _Kb:
        DEFAULT_BOARD = "default"

        def kanban_db_path(self, slug):
            from pathlib import Path
            return Path("/tmp/unused-kanban.db")

    collector = object.__new__(kwn._Collector)
    collector.kb = _Kb()
    collector.active_platforms = {"local"}
    collector.deliveries = list(seeded)
    monkeypatch.setattr(kwn, "_list_boards", lambda kb: [{"slug": "default"}])
    collector.collect_board = lambda slug: None

    deliveries = collector.collect()

    assert len(deliveries) == 1, deliveries
    kept = deliveries[0]
    assert kept["sub"]["chat_id"] == "local-new", "newest channel survives"
    ids = [ev.id for ev in kept["events"]]
    assert ids == list(range(101, 161)), f"all 60 claimed events must survive, got {len(ids)}"
    assert kept["old_cursor"] == 100
    assert kept["cursor"] == 160
    assert set(kept["categories"]) == set(range(101, 161))


def test_notifier_tick_delivers_one_message_per_person_even_with_stale_duplicate_rows(
    kanban_home, monkeypatch
):
    """The delivery seam: two DM rows of one person on one task, both carrying an
    unseen event, must yield ONE delivery in a tick.

    Mutation: delete the ``self._dedupe_dm_deliveries()`` call at the end of
    ``_Collector.collect`` (or make it a no-op) and this test reddens with two
    deliveries for ``uid:1001``. It drives ``collect()`` itself, so the call site
    is what is under test — not just the helper.
    """
    from gateway import kanban_watchers_notifier as kwn

    def _delivery(chat_id, created_at):
        return {"sub": {"task_id": "t1", "platform": "local", "chat_id": chat_id,
                        "thread_id": "", "user_id": "uid:1001", "chat_type": "dm",
                        "created_at": created_at}, "events": [], "board": "default"}

    seeded = [
        _delivery("local-old", 1000),
        _delivery("local-new", 2000),
        {"sub": {"task_id": "t1", "platform": "telegram", "chat_id": "g1", "thread_id": "",
                 "user_id": "uid:1001", "chat_type": "group", "created_at": 1500},
         "events": [], "board": "default"},
        {"sub": {"task_id": "t1", "platform": "local", "chat_id": "local-other",
                 "thread_id": "", "user_id": "uid:2002", "chat_type": "dm",
                 "created_at": 1200}, "events": [], "board": "default"},
    ]

    class _Kb:
        DEFAULT_BOARD = "default"

        def kanban_db_path(self, slug):
            from pathlib import Path
            return Path("/tmp/unused-kanban.db")

    collector = object.__new__(kwn._Collector)
    collector.kb = _Kb()
    collector.active_platforms = {"local"}
    collector.deliveries = list(seeded)

    monkeypatch.setattr(kwn, "_list_boards", lambda kb: [{"slug": "default"}])
    # collect_board is the DB walk; the seeded rows stand in for what it would append.
    collector.collect_board = lambda slug: None

    deliveries = collector.collect()

    kept = [(d["sub"]["platform"], d["sub"]["chat_id"]) for d in deliveries]
    assert sorted(kept) == [
        ("local", "local-new"),
        ("local", "local-other"),
        ("telegram", "g1"),
    ], kept


# ---------------------------------------------------------------------------
# Creation-time delivery guarantee (t_8459d964): a card whose terminal events
# would go nowhere must never be created silently.
# ---------------------------------------------------------------------------

@pytest.fixture
def no_session_context(monkeypatch):
    """Simulate a creating surface without a chat (CLI, cron, sessionless tool):
    clear the session env so ``_creating_context_has_channel`` sees nothing."""
    for var in (
        "HERMES_SESSION_PLATFORM", "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_orphan_card_without_binding_is_marked_unknown(kanban_home, no_session_context):
    """A sessionless card with no subscribed ancestor gets NO delivery address
    and the explicit 'unknown' binding marker — never a guessed chat (the old
    owner-home fallback is cancelled: results go only to the setting chat)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="orphan mission root", assignee="worker1")
        assert kbn.list_notify_subs(conn, tid) == []
        task = kb.get_task(conn, tid)
        assert task.origin_platform == "unknown"
        assert task.origin_chat_id is None
    finally:
        conn.close()


def test_bound_card_without_context_subscribes_its_binding(kanban_home, no_session_context):
    """A card that carries a setting-chat binding but no ambient chat gets
    exactly that address subscribed — the binding is the delivery address."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="bound root", assignee="worker1",
            origin={"platform": "telegram", "chat_id": "125805788",
                    "thread_id": "42", "user_id": "tg:owner"},
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert [(s["platform"], s["chat_id"], s["thread_id"], s["delivery_mode"])
                for s in subs] == [("telegram", "125805788", "42", "notify")]
        task = kb.get_task(conn, tid)
        assert (task.origin_platform, task.origin_chat_id, task.origin_thread_id,
                task.origin_user_id) == ("telegram", "125805788", "42", "tg:owner")
    finally:
        conn.close()


def test_inheritance_gap_closes_from_nearest_subscribed_ancestor(kanban_home, no_session_context):
    """Direct-parent inheritance alone misses a chain whose middle is empty
    (ancestor subscribed AFTER the middle card was created — the overnight
    mute-tree shape). The BFS up ``task_links`` closes the gap."""
    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="root")
        mid = kb.create_task(conn, title="mid")
        kb.link_tasks(conn, root, mid)  # linked before the sub existed: mid stays empty
        kbn.add_notify_sub(conn, task_id=root, platform="telegram", chat_id="root-chat")
        leaf = kb.create_task(conn, title="leaf", parents=[mid])
        subs = kbn.list_notify_subs(conn, leaf)
        assert [s["chat_id"] for s in subs] == ["root-chat"]
    finally:
        conn.close()


def test_live_board_refuses_card_without_any_route(kanban_home, no_session_context, monkeypatch):
    """Negative control: live board, no chat, no ancestor sub, no binding
    → creation FAILS with the reason, and no silent card is left behind."""
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    conn = kbc.connect()
    try:
        with pytest.raises(ValueError, match="no delivery route"):
            kb.create_task(conn, title="mute card", assignee="worker1")
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    finally:
        conn.close()


def test_live_board_bound_card_gets_binding_not_error(kanban_home, no_session_context, monkeypatch):
    """Positive live control: with a setting-chat binding, the same
    sessionless creation succeeds via the binding route and the route is
    journalled as a ``delivery_route`` event."""
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="night mission root", assignee="worker1",
            origin={"platform": "telegram", "chat_id": "125805788"},
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert [(s["platform"], s["chat_id"], s["delivery_mode"]) for s in subs] == [
            ("telegram", "125805788", "notify"),
        ]
        kinds = [
            r["kind"] for r in conn.execute(
                "SELECT kind FROM task_events WHERE task_id = ?", (tid,)
            ).fetchall()
        ]
        assert "delivery_route" in kinds
    finally:
        conn.close()


def test_creating_context_with_chat_defers_to_surface(kanban_home, monkeypatch):
    """A creating context that HAS a chat is the surface's job
    (``_maybe_auto_subscribe``): the guarantee neither duplicates the address
    nor refuses, even on a live board with no binding."""
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "telegram")
    monkeypatch.setenv("HERMES_SESSION_CHAT_ID", "chat-77")
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="chat-created card", assignee="worker1")
        assert kbn.list_notify_subs(conn, tid) == []
    finally:
        conn.close()


def test_legacy_owner_home_fallback_dropped_when_real_parent_arrives(kanban_home, no_session_context):
    """A legacy fallback row (pre-rule residue) is removed when a real route
    arrives (parent linked), so the owner doesn't receive duplicate copies of
    every event."""
    conn = kbc.connect()
    try:
        orphan = kb.create_task(conn, title="orphan")
        # Seed the legacy row the cancelled fallback used to write.
        conn.execute(
            "INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, "
            "chat_type, delivery_mode, delivery_metadata, created_at, last_event_id) "
            "VALUES (?, 'telegram', '125805788', '', 'dm', 'notify', "
            "'{\"owner_home_fallback\":true}', 1, 0)",
            (orphan,),
        )
        root = kb.create_task(conn, title="later parent")
        kbn.add_notify_sub(conn, task_id=root, platform="telegram", chat_id="real-chat")
        kb.link_tasks(conn, root, orphan)
        subs = kbn.list_notify_subs(conn, orphan)
        assert [s["chat_id"] for s in subs] == ["real-chat"]
    finally:
        conn.close()


def test_decomposed_children_inherit_root_route(kanban_home, no_session_context):
    """Decomposed children are linked with the root UNDER them — no parent
    lineage to inherit — so the guarantee must route them from the root."""
    from hermes_cli.kanban_db_graph import decompose_triage_task
    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="triage root", triage=True)
        kbn.add_notify_sub(conn, task_id=root, platform="telegram", chat_id="root-chat")
        kids = decompose_triage_task(
            conn, root, root_assignee="orchestrator",
            children=[{"title": "kid one"}, {"title": "kid two"}],
        )
        assert kids
        for kid in kids:
            assert [s["chat_id"] for s in kbn.list_notify_subs(conn, kid)] == ["root-chat"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Setting-chat binding (t_2d0b36a3): stamped at creation, inherited by
# children, never a guessed address.
# ---------------------------------------------------------------------------

def test_origin_stamped_from_request_context(kanban_home, monkeypatch):
    """A card created from a chat context carries the full binding, filled at
    creation from the request context — desktop and Telegram alike."""
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "telegram")
    monkeypatch.setenv("HERMES_SESSION_CHAT_ID", "chat-55")
    monkeypatch.setenv("HERMES_SESSION_THREAD_ID", "7")
    monkeypatch.setenv("HERMES_SESSION_USER_ID", "tg:owner")
    conn = kbc.connect()
    try:
        origin = kb.resolve_origin_from_session_env()
        tg = kb.create_task(conn, title="tg card", origin=origin)
        monkeypatch.setenv("HERMES_SESSION_PLATFORM", "local")
        monkeypatch.setenv("HERMES_SESSION_CHAT_ID", "local-desktop")
        desk = kb.create_task(
            conn, title="desktop card", origin=kb.resolve_origin_from_session_env(),
        )
        tg_row = conn.execute(
            "SELECT origin_platform, origin_chat_id, origin_thread_id, origin_user_id "
            "FROM tasks WHERE id = ?", (tg,),
        ).fetchone()
        desk_row = conn.execute(
            "SELECT origin_platform, origin_chat_id FROM tasks WHERE id = ?", (desk,),
        ).fetchone()
        assert tuple(tg_row) == ("telegram", "chat-55", "7", "tg:owner")
        assert tuple(desk_row) == ("local", "local-desktop")
    finally:
        conn.close()


def test_child_inherits_parent_binding_not_freshest_chat(kanban_home, no_session_context, monkeypatch):
    """A child created from a card inherits the parent's binding even when the
    creating context sits in a DIFFERENT chat — never 'the freshest chat'."""
    conn = kbc.connect()
    try:
        parent = kb.create_task(
            conn, title="parent",
            origin={"platform": "telegram", "chat_id": "origin-chat", "thread_id": "9"},
        )
        monkeypatch.setenv("HERMES_SESSION_PLATFORM", "local")
        monkeypatch.setenv("HERMES_SESSION_CHAT_ID", "some-other-chat")
        child = kb.create_task(
            conn, title="child", parents=[parent], creator_task_id=parent,
        )
        row = conn.execute(
            "SELECT origin_platform, origin_chat_id, origin_thread_id FROM tasks WHERE id = ?",
            (child,),
        ).fetchone()
        assert tuple(row) == ("telegram", "origin-chat", "9")
    finally:
        conn.close()


def test_backfill_recovers_and_marks_unknown(kanban_home, monkeypatch, tmp_path):
    """Backfill before/after: session-recoverable cards get the session's chat,
    subscription-only cards get their recorded address, parent-linked cards
    inherit, and nothing recoverable is marked 'unknown' — never a computed
    'similar' chat."""
    from hermes_cli import kanban_db_connect as kbc_mod
    conn = kbc.connect()
    try:
        # Legacy rows: origin columns NULL (pre-binding shape).
        with_session = kb.create_task(conn, title="has session", session_id="sess-tg-1")
        with_sub = kb.create_task(conn, title="has sub")
        kbn.add_notify_sub(conn, task_id=with_sub, platform="telegram",
                           chat_id="sub-chat", thread_id="3")
        parent = kb.create_task(conn, title="bound parent")
        child = kb.create_task(conn, title="bare child")
        kb.link_tasks(conn, parent, child)
        orphan = kb.create_task(conn, title="nothing to recover")
        # A legacy owner-home fallback row must NOT count as an address.
        fallback_card = kb.create_task(conn, title="fallback residue")
        conn.execute(
            "INSERT INTO kanban_notify_subs (task_id, platform, chat_id, thread_id, "
            "chat_type, delivery_mode, delivery_metadata, created_at, last_event_id) "
            "VALUES (?, 'telegram', 'guessed-home', '', 'dm', 'notify', "
            "'{\"owner_home_fallback\":true}', 1, 0)",
            (fallback_card,),
        )
        # Simulate the pre-binding shape: wipe what creation stamped, then put
        # the parent's binding back (a card bound before the wipe stays bound).
        conn.execute("UPDATE tasks SET origin_platform = NULL, origin_chat_id = NULL, "
                     "origin_thread_id = NULL, origin_user_id = NULL, "
                     "origin_session_id = NULL")
        conn.execute(
            "UPDATE tasks SET origin_platform='telegram', origin_chat_id='p-chat' "
            "WHERE id = ?", (parent,),
        )
        # A state.db holding the creating session of ``with_session``.
        state = sqlite3.connect(tmp_path / "state.db")
        state.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, "
                      "chat_id TEXT, thread_id TEXT, user_id TEXT)")
        state.execute("INSERT INTO sessions VALUES ('sess-tg-1', 'telegram', "
                      "'sess-chat', '5', 'tg:owner')")
        state.commit()
        state.close()
        monkeypatch.setattr(kbc_mod, "_origin_state_db_candidates", lambda: [tmp_path / "state.db"])
        kbc_mod._backfill_task_origins(conn)

        def row(tid):
            r = conn.execute(
                "SELECT origin_platform, origin_chat_id, origin_thread_id, origin_user_id "
                "FROM tasks WHERE id = ?", (tid,),
            ).fetchone()
            return tuple(r)

        assert row(with_session) == ("telegram", "sess-chat", "5", "tg:owner")
        assert row(with_sub) == ("telegram", "sub-chat", "3", None)
        assert row(child)[1] == "p-chat"          # inherited from the bound parent
        assert row(orphan) == ("unknown", None, None, None)
        assert row(fallback_card) == ("unknown", None, None, None)  # never the guessed home
        # Idempotent: a second pass is a no-op.
        kbc_mod._backfill_task_origins(conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE origin_platform IS NULL"
        ).fetchone()[0] == 0
    finally:
        conn.close()

# Foreign needs-attention decision → owner home-channel fallback (t_d29c2d86)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_notifier_foreign_blocked_decision_reaches_owner_telegram(kanban_home):
    """A blocked needs-attention decision whose origin chat is NOT the subscribing
    chat must reach the OWNER's home Telegram channel in notify+wake mode instead of
    being dropped. The suppression journal records ``foreign_creator:fallback:`` AND the
    delivery journal records the copy actually sent — "suppressed" and "delivered" can
    never be confused (regression for "блокировка гаснет молча")."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway import kanban_watchers_notifier as kwn
    from gateway.config import Platform
    from gateway.owner_delivery_policy import delivery_log_path, suppression_log_path
    from gateway.run import GatewayRunner

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="foreign block", assignee="worker1")
        # Desktop ``local`` chat that is NOT the card's creating conversation.
        kbn.add_notify_sub(
            conn, task_id=tid, platform="local", chat_id="local-desktop",
            chat_type="dm", delivery_mode="notify+wake",
        )
        # The card's setting-chat binding is a different (telegram) conversation,
        # so the subscribing local chat is foreign to it (owner rule 14.12.2026).
        conn.execute(
            "UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'creator-chat' "
            "WHERE id = ?", (tid,),
        )
        conn.commit()
        kb.block_task(conn, tid, reason="needs a decision")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}

    # Desktop ``local`` adapter: push-capable but NOT passive (its send() is a no-op),
    # exactly the live channel where the decision used to vanish.
    local_adapter = MagicMock()
    local_adapter.send = AsyncMock()
    local_adapter.delivers_passively = False
    local_adapter.supports_async_delivery = True
    # The owner's Telegram adapter (the fallback transport).
    telegram_adapter = MagicMock()
    telegram_adapter.send = AsyncMock()
    runner.adapters = {Platform.LOCAL: local_adapter, Platform.TELEGRAM: telegram_adapter}
    # ``_adapter_for_subscription`` resolves the channel's durable route through this; a local
    # card-watcher route must resolve so the subscription is collected at all.
    runner._authorization_adapter = lambda platform, profile: local_adapter

    wake_mock = AsyncMock()
    _orig_sleep = asyncio.sleep
    ticks = 0

    async def _fast_sleep(_):
        nonlocal ticks
        await _orig_sleep(0)
        ticks += 1
        if ticks >= 3:
            runner._running = False

    # The card was created in a different (telegram) conversation, so the subscribing
    # local chat is foreign to it. The owner's home route resolves via identity.
    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         patch("gateway.wake.deliver_wake", new=wake_mock), \
         \
         patch("gateway.kanban_owner_mirror.owner_telegram_chat_ids",
               return_value=["125805788"]), \
         patch("gateway.kanban_owner_mirror._telegram_adapter",
               return_value=telegram_adapter):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    # notify+wake reached the owner's Telegram home chat: a passive message landed...
    telegram_adapter.send.assert_awaited()
    owner_chat = telegram_adapter.send.await_args.args[0]
    assert str(owner_chat) == "125805788", "the owner fallback must target the owner's home chat"
    # ...and the owner's own session was woken for the decision.
    wake_mock.assert_awaited_once()
    assert tid in wake_mock.await_args.kwargs["text"]

    # Both journal rows exist side by side: suppressed-with-fallback-route AND delivered.
    supp = suppression_log_path().read_text(encoding="utf-8") if suppression_log_path().exists() else ""
    jour = delivery_log_path().read_text(encoding="utf-8") if delivery_log_path().exists() else ""
    assert "foreign_creator:fallback:telegram:125805788" in supp, "suppressed row must carry the fallback route"
    assert "foreign_creator:fallback:" in supp
    assert "125805788" in jour, "delivery journal must record the copy actually sent"


@pytest.mark.asyncio
async def test_notifier_foreign_blocked_decision_no_fallback_route_is_loud(kanban_home):
    """When the owner's fallback route is unavailable (no identity chat / no telegram
    adapter), a foreign needs-attention decision keeps a loud trace: a suppression row
    with ``foreign_creator:fallback:unavailable`` (never a silent drop)."""
    import hermes_cli.kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    from gateway import kanban_watchers_notifier as kwn
    from gateway.config import Platform
    from gateway.owner_delivery_policy import suppression_log_path
    from gateway.run import GatewayRunner

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="foreign block no route", assignee="worker1")
        kbn.add_notify_sub(
            conn, task_id=tid, platform="local", chat_id="local-desktop",
            chat_type="dm", delivery_mode="notify+wake",
        )
        # The card's setting-chat binding is a different (telegram) conversation,
        # so the subscribing local chat is foreign to it (owner rule 14.12.2026).
        conn.execute(
            "UPDATE tasks SET origin_platform = 'telegram', origin_chat_id = 'creator-chat' "
            "WHERE id = ?", (tid,),
        )
        conn.commit()
        kb.block_task(conn, tid, reason="needs a decision")
    finally:
        conn.close()

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._running = True
    runner._kanban_sub_fail_counts = {}

    local_adapter = MagicMock()
    local_adapter.send = AsyncMock()
    local_adapter.delivers_passively = False
    local_adapter.supports_async_delivery = True
    runner.adapters = {Platform.LOCAL: local_adapter}
    # ``_adapter_for_subscription`` resolves the channel's durable route through this; a local
    # card-watcher route must resolve so the subscription is collected at all.
    runner._authorization_adapter = lambda platform, profile: local_adapter

    _orig_sleep = asyncio.sleep
    ticks = 0

    async def _fast_sleep(_):
        nonlocal ticks
        await _orig_sleep(0)
        ticks += 1
        if ticks >= 3:
            runner._running = False

    with patch("gateway.run.asyncio.sleep", side_effect=_fast_sleep), \
         \
         patch("gateway.kanban_owner_mirror.owner_telegram_chat_ids",
               return_value=[]):
        await asyncio.wait_for(
            runner._kanban_notifier_watcher(interval=1),
            timeout=10.0,
        )

    supp = suppression_log_path().read_text(encoding="utf-8") if suppression_log_path().exists() else ""
    assert "foreign_creator:fallback:unavailable" in supp, (
        "an unavailable fallback route must leave a loud suppression row, not a silent drop")


# ---------------------------------------------------------------------------
# ensure_person_channels — the person gets BOTH channels or the reason (t_e9e14f27)
# ---------------------------------------------------------------------------

class _PersonRegistry:
    """Owner-shaped registry: Telegram stored as a BARE number beside scope labels."""

    _PEOPLE = {
        "person/yury": ("person/yury", "uid:1001", "cron-owner", "125805788", "basic:yury"),
        "person/quiet": ("person/quiet", "uid:77"),
    }

    def person_of(self, subject):
        text = str(subject or "").strip()
        for slug, stamps in self._PEOPLE.items():
            if text == slug or text in stamps:
                return slug
        return None

    def subjects_of(self, subject):
        slug = self.person_of(subject)
        if slug is None:
            return ()
        return tuple(dict.fromkeys((slug, *self._PEOPLE[slug])))


@pytest.fixture
def person_registry(monkeypatch):
    import hermes_acl_bindings as hb
    from hermes_cli import kanban_customer as kc

    fake = _PersonRegistry()
    monkeypatch.setattr(hb, "load_cached", lambda: fake)
    monkeypatch.setattr(kc, "notifier_profile_for", lambda platform, user_id="", chat_id="": "01-orchestrator")
    return fake


def test_ensure_person_channels_subscribes_telegram_beside_local(kanban_home, tmp_path, person_registry):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="person channels", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-1", user_id="uid:1001")
        journal = tmp_path / "journal.jsonl"

        res = kbn.ensure_person_channels(conn, task_id=tid, subject="uid:1001", journal=journal)
        assert res["person"] == "person/yury"
        assert res["missing"] == []
        subs = kbn.list_notify_subs(conn, tid)
        tg = [s for s in subs if s["platform"] == "telegram"]
        assert [(s["chat_id"], s["user_id"], s["delivery_mode"]) for s in tg] == [
            ("125805788", "125805788", "notify")]
        assert tg[0]["notifier_profile"] == "01-orchestrator"
        # Both channels present: nothing to journal.
        assert not journal.exists()

        # Idempotent: a second call adds no rows (add_notify_sub is upsert-by-key).
        before = len(kbn.list_notify_subs(conn, tid))
        res2 = kbn.ensure_person_channels(conn, task_id=tid, subject="uid:1001", journal=journal)
        assert len(kbn.list_notify_subs(conn, tid)) == before
        # t_106855bb (F7): "written" counts NEW rows — an upsert re-write of an
        # existing row is not a write.
        assert res2["written"] == 0
    finally:
        conn.close()


def test_ensure_person_channels_journals_the_missing_telegram_address(kanban_home, tmp_path, person_registry):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="quiet person", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-1", user_id="uid:77")
        journal = tmp_path / "journal.jsonl"

        res = kbn.ensure_person_channels(conn, task_id=tid, subject="person/quiet", journal=journal)
        assert res["written"] == 0
        assert res["missing"] == ["telegram"]
        rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        assert rows == [r for r in rows if r["task_id"] == tid]
        assert rows[0]["verdict"] == "refused"
        assert rows[0]["reason"] == "no-telegram-address"
        assert rows[0]["subject"] == "person/quiet"
    finally:
        conn.close()


def test_ensure_person_channels_journals_the_missing_local_channel(kanban_home, tmp_path, person_registry):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="telegram-born card", assignee="worker")
        journal = tmp_path / "journal.jsonl"

        res = kbn.ensure_person_channels(conn, task_id=tid, subject="uid:1001", journal=journal)
        # The Telegram sub was written; the desktop chat is unknown for this card — journalled.
        assert res["missing"] == ["local"]
        assert any(s["platform"] == "telegram" for s in kbn.list_notify_subs(conn, tid))
        rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        assert [r["reason"] for r in rows] == ["no-local-address"]
    finally:
        conn.close()


def test_ensure_person_channels_surface_label_stays_silent(kanban_home, tmp_path, person_registry):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="surface card", assignee="worker")
        journal = tmp_path / "journal.jsonl"

        res = kbn.ensure_person_channels(conn, task_id=tid, subject="dashboard", journal=journal)
        assert res == {"written": 0, "person": "", "missing": []}
        assert kbn.list_notify_subs(conn, tid) == []
        assert not journal.exists()
    finally:
        conn.close()


def test_ensure_person_channels_refuses_an_unregistered_bare_number(kanban_home, tmp_path, person_registry):
    # t_106855bb (F4): delivery_addresses' ``(text,)`` fallback hands any bare number
    # out as a Telegram address; the person guard must stop it BEFORE a subscription is
    # written — a number no registry record names belongs to no person to notify.
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="stray number", assignee="worker")
        journal = tmp_path / "journal.jsonl"

        res = kbn.ensure_person_channels(conn, task_id=tid, subject="999999999", journal=journal)
        assert res == {"written": 0, "person": "", "missing": []}
        assert kbn.list_notify_subs(conn, tid) == []
        assert not journal.exists()
    finally:
        conn.close()


def test_child_card_sliced_by_a_worker_subscribes_the_tree_roots_person(
        kanban_home, tmp_path, person_registry, monkeypatch):
    """A worker-sliced child names the worker as creator; the PERSON rides on the
    origin stamps inherited from the tree root — the child's customer subscription
    must follow the root's requester, not the worker label (t_e9e14f27)."""
    import tools.kanban_tools as kt

    for var in ("HERMES_SESSION_ACTOR_ID", "HERMES_SESSION_USER_ID",
                "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="root ordered by the owner", assignee="01-orchestrator",
                              created_by="uid:1001",
                              origin={"platform": "local", "chat_id": "local-1", "user_id": "uid:1001"})
        child = kb.create_task(conn, title="child sliced by the worker", assignee="04-web-researcher",
                               created_by="01-orchestrator", parents=[root])
        # The dispatcher-owned child carries the root's origin binding, not a human session.
        conn.execute(
            "UPDATE tasks SET origin_platform=?, origin_chat_id=?, origin_user_id=?"
            " WHERE id = ?",
            ("local", "local-1", "uid:1001", child))
        conn.commit()

        written = kt._subscribe_card_customer(conn, child)
        assert written >= 1
        subs = kbn.list_notify_subs(conn, child)
        assert any(s["platform"] == "telegram" and s["chat_id"] == "125805788" for s in subs)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# t_324c99a1: undeliverable addressees — a routed telegram address gets a
# personal stamp; an unroutable one gets an explicit delivery-journal refusal,
# never a silent ``default`` row that no notifier lane claims (owner rule 23.12).
# ---------------------------------------------------------------------------

_KS_TG = "320318064"
_KS_PROFILE = "01-ksenia-kozlovskaya"
_ORCH_PROFILE = "01-orchestrator"
_OWNER_TG = "125805788"
_GHOST_TG = "999999999"

_ROUTING_CFG = f"""
gateway:
  profile_routes:
    - platform: telegram
      user_id: "{_KS_TG}"
      profile: {_KS_PROFILE}
kanban:
  orchestrator_profile: {_ORCH_PROFILE}
"""

_NO_ROUTING_CFG = "model:\n  default: some-model\n"


def _customer_home(tmp_path, monkeypatch, config_text):
    """A temp HERMES_HOME with the profile tree the resolver scans."""
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "config.yaml").write_text(config_text, encoding="utf-8")
    for name in (_KS_PROFILE, _ORCH_PROFILE):
        pdir = home / "profiles" / name
        pdir.mkdir(parents=True)
        (pdir / "config.yaml").write_text("", encoding="utf-8")
    (home / "profiles" / _ORCH_PROFILE / ".env").write_text(
        f"TELEGRAM_HOME_CHANNEL={_OWNER_TG}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return home


def _bind_person(monkeypatch, slug, tg_id):
    """One bindings-registry person reachable on ``tg:<tg_id>``."""
    import json as _json

    import hermes_acl_bindings as hb

    path = hb.bindings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json.dumps({
        "schema": hb.SCHEMA,
        "written_at": "2026-12-23T00:00:00+00:00",
        "written_by": "admin",
        "persons": [{
            "slug": slug, "display_name": slug, "shared": False,
            "profiles": [], "subjects": [f"tg:{tg_id}"],
            "owner": slug, "source": "admin",
        }],
    }), encoding="utf-8")
    hb.reset_cache()
    monkeypatch.setattr(hb, "reset_cache", lambda: None)  # keep the fixture registry pinned


def test_notify_targets_routed_telegram_address_gets_personal_stamp(tmp_path, monkeypatch):
    """Acceptance 3a: a route for the telegram address stamps the PERSONAL profile."""
    from hermes_cli.kanban_customer import notify_targets

    _customer_home(tmp_path, monkeypatch, _ROUTING_CFG)
    _bind_person(monkeypatch, "person/ksenia.kozlovskaya", _KS_TG)
    targets = notify_targets("person/ksenia.kozlovskaya", task_id="t_routed")
    assert [(t["chat_id"], t["notifier_profile"]) for t in targets] == [(_KS_TG, _KS_PROFILE)]
    assert all(t["notifier_profile"] != "default" for t in targets)


def test_notify_targets_unroutable_address_journals_refusal_not_default(tmp_path, monkeypatch):
    """Acceptance 3b: an address no route/home/orchestrator owns yields a journal row
    naming subject, platform and chat — not a ``default`` row without a trace."""
    import json as _json

    from hermes_cli.kanban_customer import notify_targets

    home = _customer_home(tmp_path, monkeypatch, _NO_ROUTING_CFG)
    _bind_person(monkeypatch, "person/ghost", _GHOST_TG)
    targets = notify_targets("person/ghost", task_id="t_ghost")
    assert targets == [], "an unroutable address must be refused, never stamped default"
    journal = home / "logs" / "notify-delivery.jsonl"
    rows = [_json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert rows, "the refusal must leave a delivery-journal row, not silence"
    row = rows[-1]
    assert row["verdict"] == "refused"
    assert row["reason"].startswith("no-notifier-profile-for-address")
    assert row["platform"] == "telegram"
    assert row["chat_id"] == _GHOST_TG
    assert row["subject"] == "person/ghost"
    assert row["task_id"] == "t_ghost"

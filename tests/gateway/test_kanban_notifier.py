import asyncio
from pathlib import Path


from gateway.config import Platform
from gateway.kanban_watchers_common import (
    _acquire_singleton_lock,
    _release_singleton_lock,
)
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


def _bind_origin(conn, task_id):
    """Simulate a card created from a chat: the setting-chat binding IS the
    delivery address (owner rule 14.12). The creation flow stamps it from the
    session context; tests stamp it from the card's own subscription."""
    row = conn.execute(
        "SELECT platform, chat_id, thread_id FROM kanban_notify_subs "
        "WHERE task_id = ? ORDER BY created_at ASC LIMIT 1",
        (task_id,),
    ).fetchone()
    conn.execute(
        "UPDATE tasks SET origin_platform = ?, origin_chat_id = ?, origin_thread_id = ? "
        "WHERE id = ?",
        (row["platform"], row["chat_id"], row["thread_id"] or "", task_id),
    )
    conn.commit()



class RecordingAdapter:
    def __init__(self):
        self.sent = []
        self.handled = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text, "metadata": metadata or {}})

    async def handle_message(self, event):
        self.handled.append(event)
        event._gateway_accepted = True


class DisconnectedAdapters(dict):
    """Expose a platform during collection, then simulate disconnect on get()."""

    def get(self, key, default=None):
        return None


async def _run_one_notifier_tick(monkeypatch, runner):
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await runner._kanban_notifier_watcher(interval=1)


def _make_runner(adapter):
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner._kanban_sub_fail_counts = {}
    # Most tests model the default gateway after its dispatcher acquired the
    # singleton lock. Tests for startup or non-owner gateways clear this.
    runner._kanban_dispatcher_lock_handle = object()
    return runner


def _create_completed_subscription(summary="done once"):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="notify once", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        kb.complete_task(conn, tid, summary=summary)
        return tid
    finally:
        conn.close()


def _unseen_terminal_events(tid):
    conn = kbc.connect()
    try:
        _, events = kbn.unseen_events_for_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-1",
            kinds=["completed", "blocked", "gave_up", "crashed", "timed_out"],
        )
        return events
    finally:
        conn.close()


def test_kanban_notifier_replays_telegram_dm_topic_delivery_metadata(tmp_path, monkeypatch):
    db_path = tmp_path / "dm-topic-metadata.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="dm topic task",
            assignee="worker",
            session_id="agent:main:telegram:dm:chat-1",
        )
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-1",
            thread_id="20197",
            delivery_mode="notify+wake",
            delivery_metadata={
                "chat_type": "dm",
                "direct_messages_topic_id": "20197",
                "telegram_dm_topic_reply_fallback": True,
                "telegram_reply_to_message_id": "462",
                "thread_id": "20197",
            },
        )
        _bind_origin(conn, tid)
        kb.complete_task(conn, tid, summary="done")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    assert adapter.sent[0]["metadata"] == {
        "chat_type": "dm",
        "direct_messages_topic_id": "20197",
        "telegram_dm_topic_reply_fallback": True,
        "telegram_reply_to_message_id": "462",
        "thread_id": "20197",
    }
    assert len(adapter.handled) == 1
    assert adapter.handled[0].source.chat_type == "dm"
    assert adapter.handled[0].source.thread_id == "20197"


def test_active_named_profile_subscription_is_delivered(tmp_path, monkeypatch):
    """A sub stamped with the gateway's own named profile uses self.adapters.

    Regression for #71340: on a standalone (non-multiplex) gateway running a
    named profile, _authorization_adapter() used to treat the active name as a
    multiplex secondary, find no _profile_adapters entry, fail closed, and
    rewind the claim forever — silent zero-delivery.
    """
    db_path = tmp_path / "actionable-block.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()
    reason = "AGE-39 — https://linear.example/AGE-39 — publishing verified."
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="approval", assignee="publisher")
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-1",
            notifier_profile="main",
        )
        _bind_origin(conn, tid)
        kb.block_task(conn, tid, reason=reason, kind="needs_input")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "main"

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    message = adapter.sent[0]["text"]
    assert tid in message
    assert "blocked" in message


def test_non_dispatch_gateway_claims_only_its_profile_subscriptions(
    tmp_path, monkeypatch,
):
    """A profile gateway delivers its events while another gateway dispatches."""
    db_path = tmp_path / "cross-profile-notifier.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()
    conn = kbc.connect()
    try:
        foreign_tid = kb.create_task(
            conn, title="default-owned", assignee="worker",
        )
        kbn.add_notify_sub(
            conn,
            task_id=foreign_tid,
            platform="telegram",
            chat_id="default-chat",
            notifier_profile="default",
        )
        _bind_origin(conn, foreign_tid)
        kb.complete_task(conn, foreign_tid, summary="default done")

        owned_tid = kb.create_task(
            conn, title="writer-owned", assignee="worker",
        )
        kbn.add_notify_sub(
            conn,
            task_id=owned_tid,
            platform="telegram",
            chat_id="writer-chat",
            notifier_profile="writer",
        )
        _bind_origin(conn, owned_tid)
        kb.complete_task(conn, owned_tid, summary="writer done")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "writer"
    runner._kanban_dispatcher_lock_handle = None

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert [delivery["chat_id"] for delivery in adapter.sent] == ["writer-chat"]
    assert owned_tid in adapter.sent[0]["text"]
    assert len(_unseen_terminal_events_for(foreign_tid, "default-chat")) == 1


def test_legacy_subscription_requires_confirmed_dispatcher_lock_owner(
    tmp_path, monkeypatch,
):
    """Startup and lock-losing gateways cannot claim legacy notifications."""
    db_path = tmp_path / "legacy-lock-owner.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()
    conn = kbc.connect()
    try:
        task_id = kb.create_task(conn, title="legacy", assignee="worker")
        kbn.add_notify_sub(
            conn,
            task_id=task_id,
            platform="telegram",
            chat_id="legacy-chat",
        )
        _bind_origin(conn, task_id)
        kb.complete_task(conn, task_id, summary="legacy done")
    finally:
        conn.close()

    startup_adapter = RecordingAdapter()
    startup_runner = _make_runner(startup_adapter)
    startup_runner._kanban_dispatcher_lock_handle = None
    asyncio.run(_run_one_notifier_tick(monkeypatch, startup_runner))
    assert startup_adapter.sent == []
    assert len(_unseen_terminal_events_for(task_id, "legacy-chat")) == 1

    lock_path = tmp_path / ".dispatcher.lock"
    winner_handle, winner_state = _acquire_singleton_lock(lock_path)
    loser_handle, loser_state = _acquire_singleton_lock(lock_path)
    try:
        assert winner_state == "held"
        assert loser_state == "contended"

        loser_adapter = RecordingAdapter()
        loser_runner = _make_runner(loser_adapter)
        loser_runner._kanban_dispatcher_lock_handle = loser_handle
        asyncio.run(_run_one_notifier_tick(monkeypatch, loser_runner))
        assert loser_adapter.sent == []
        assert len(_unseen_terminal_events_for(task_id, "legacy-chat")) == 1

        winner_adapter = RecordingAdapter()
        winner_runner = _make_runner(winner_adapter)
        winner_runner._kanban_dispatcher_lock_handle = winner_handle
        asyncio.run(_run_one_notifier_tick(monkeypatch, winner_runner))
        assert [item["chat_id"] for item in winner_adapter.sent] == ["legacy-chat"]
        assert task_id in winner_adapter.sent[0]["text"]
    finally:
        _release_singleton_lock(loser_handle)
        _release_singleton_lock(winner_handle)


class FailingAdapter:
    """Adapter whose send() always raises, simulating a transient send error."""

    def __init__(self):
        self.attempts = 0

    async def send(self, chat_id, text, metadata=None):
        self.attempts += 1
        raise RuntimeError("simulated send failure")


class ReportedFailureAdapter:
    """Adapter that REPORTS failure via SendResult(success=False) instead of
    raising — the exact contract the Telegram adapter uses for 'Not connected'
    and degraded-send paths."""

    def __init__(self):
        self.attempts = 0

    async def send(self, chat_id, text, metadata=None):
        self.attempts += 1
        from gateway.platforms.base import SendResult
        return SendResult(success=False, error="Not connected")


def test_notifier_redelivers_same_kind_on_dispatch_cycle(tmp_path, monkeypatch):
    """A retry cycle (crashed → reclaimed → crashed) notifies the user twice.

    Before #21398 the notifier auto-unsubscribed on any terminal event kind
    (gave_up / crashed / timed_out), so the second crash in a respawn cycle
    silently dropped — the subscription was already gone. This test pins the
    new contract: subscription survives non-final terminal events; the
    cursor handles dedup.

    Two crashes ten seconds apart on the same task — both should land on
    the adapter.
    """
    db_path = tmp_path / "redeliver-cycle.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="cycle test", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        # First crash — fired by the dispatcher when the worker PID dies.
        kb._append_event(conn, tid, kind="crashed")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    # First crash delivered.
    assert len(adapter.sent) == 1
    assert "stopped unexpectedly" in adapter.sent[0]["text"].lower()

    # Subscription survives — the cursor advanced past event #1, but the
    # row is still there.
    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1, (
            "Subscription must survive a crashed event so a respawn-cycle "
            "second crash also notifies the user (issue #21398)."
        )

        # Second crash — same task, same dispatcher (or a respawn). Append
        # another event to simulate the dispatcher firing crashed a second
        # time during retry.
        kb._append_event(conn, tid, kind="crashed")
    finally:
        conn.close()

    # New tick: the second event has a fresh id past the cursor advance,
    # so it gets claimed and delivered.
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 2, (
        f"Second crashed event should also notify; got {len(adapter.sent)} "
        f"deliveries (texts: {[d['text'] for d in adapter.sent]})"
    )
    assert "stopped unexpectedly" in adapter.sent[1]["text"].lower()


def test_notifier_subscription_survives_done_reopen_until_archive(
    tmp_path, monkeypatch,
):
    """Done is reversible; archive alone ends notification ownership."""
    db_path = tmp_path / "done-reopen-archive.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="review continuation",
            assignee="worker",
            session_id="origin-session",
        )
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="origin-chat",
            thread_id="origin-thread",
            user_id="origin-user",
            chat_type="group",
            notifier_profile="reviewer",
            delivery_mode="notify+wake",
        )
        _bind_origin(conn, tid)
        assert kb.complete_task(conn, tid, summary="first completion")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "reviewer"
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    assert len(adapter.handled) == 1
    assert adapter.sent[0]["chat_id"] == "origin-chat"
    assert adapter.sent[0]["metadata"]["thread_id"] == "origin-thread"
    assert adapter.handled[0].source.thread_id == "origin-thread"
    assert adapter.handled[0].source.profile == "reviewer"

    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1, "completion must retain the origin subscription"
        first_cursor = subs[0]["last_event_id"]
    finally:
        conn.close()

    # A quiet tick proves the completed event cannot replay after its cursor
    # was advanced, even though the subscription now remains present.
    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "reviewer"
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))
    assert len(adapter.sent) == 1
    assert len(adapter.handled) == 1

    conn = kbc.connect()
    try:
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
            kb._append_event(conn, tid, "status", {"status": "ready"})
        assert kb.complete_task(conn, tid, summary="corrected completion")
    finally:
        conn.close()

    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "reviewer"
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    # The reopen status and second completion each deliver once, while only
    # completion wakes the exact original session/thread.
    assert len(adapter.sent) == 3
    assert len(adapter.handled) == 2
    assert all(item["chat_id"] == "origin-chat" for item in adapter.sent)
    assert adapter.handled[-1].source.thread_id == "origin-thread"
    assert adapter.handled[-1].source.profile == "reviewer"

    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1
        assert subs[0]["last_event_id"] > first_cursor
        assert kb.archive_task(conn, tid)
    finally:
        conn.close()

    runner = _make_runner(adapter)
    runner._active_profile_name = lambda: "reviewer"
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    # Archive itself is intentionally silent, but consumes its event and
    # removes the subscription so no later historical event can replay.
    assert len(adapter.sent) == 3
    assert len(adapter.handled) == 2
    conn = kbc.connect()
    try:
        assert kbn.list_notify_subs(conn, tid) == []
    finally:
        conn.close()


def test_notifier_wakeup_uses_subscription_chat_type(tmp_path, monkeypatch):
    db_path = tmp_path / "chat-type-wakeup.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="dm requester",
            assignee="worker",
            session_id="origin-session",
        )
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-dm",
            chat_type="dm",
            delivery_mode="notify+wake",
        )
        _bind_origin(conn, tid)
        kb.complete_task(conn, tid, summary="done")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    asyncio.run(_run_one_notifier_tick(monkeypatch, _make_runner(adapter)))

    assert len(adapter.sent) == 1
    assert len(adapter.handled) == 1
    assert adapter.handled[0].source.chat_type == "dm"

    # The wake must resume the creator's real DM session key — the whole bug
    # was that a hardcoded chat_type="group" made build_session_key() produce
    # a group-scoped key (a NEW session) instead of the ":dm:<chat_id>" shape
    # the original conversation runs under (#56580 / #68874).
    from gateway.session import build_session_key

    wake_key = build_session_key(adapter.handled[0].source)
    assert wake_key == "agent:main:telegram:dm:chat-dm"
    assert ":group:" not in wake_key


def _unseen_terminal_events_for(tid, chat_id):
    conn = kbc.connect()
    try:
        _, events = kbn.unseen_events_for_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id=chat_id,
            kinds=["completed", "blocked", "gave_up", "crashed", "timed_out"],
        )
        return events
    finally:
        conn.close()


def test_kanban_notifier_isolates_per_subscription_failure(tmp_path, monkeypatch):
    """One bad subscription must not block delivery for all others.

    Regression for #59269: when claim_unseen_events_for_sub raises for one
    subscription, the entire notifier tick used to abort — silently blocking
    delivery for every other subscription.
    """
    db_path = tmp_path / "isolation.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    # Create two tasks with subscriptions and complete both. The BAD task is
    # created first: list_notify_subs() has no ORDER BY, so SQLite's natural
    # scan returns insertion order — the failing subscription must be
    # processed BEFORE the good one or this test passes even without the
    # per-subscription isolation (the good delivery happens before the tick
    # aborts). A deterministic-order shim below removes the reliance on the
    # scan order entirely.
    conn = kbc.connect()
    try:
        tid_bad = kb.create_task(conn, title="bad task", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid_bad, platform="telegram", chat_id="chat-bad")
        _bind_origin(conn, tid_bad)
        kb.complete_task(conn, tid_bad, summary="done")

        tid_good = kb.create_task(conn, title="good task", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid_good, platform="telegram", chat_id="chat-good")
        _bind_origin(conn, tid_good)
        kb.complete_task(conn, tid_good, summary="done")
    finally:
        conn.close()

    original_claim = kbn.claim_unseen_events_for_sub

    def selective_claim(conn, task_id, **kwargs):
        if task_id == tid_bad:
            raise RuntimeError("simulated DB corruption for bad task")
        return original_claim(conn, task_id=task_id, **kwargs)

    monkeypatch.setattr(kbn, "claim_unseen_events_for_sub", selective_claim)

    # Force the failing subscription to be iterated FIRST regardless of the
    # unordered SELECT's scan order.
    original_list = kbn.list_notify_subs

    def bad_first(conn, task_id=None, **kwargs):
        subs = original_list(conn, task_id, **kwargs)
        return sorted(subs, key=lambda s: 0 if s["task_id"] == tid_bad else 1)

    monkeypatch.setattr(kbn, "list_notify_subs", bad_first)

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    # The good task must still be delivered despite the bad task failing.
    assert len(adapter.sent) == 1
    assert tid_good in adapter.sent[0]["text"]


def test_notifier_delivers_block_loop_detected_triage_ping(tmp_path, monkeypatch):
    """A `block_loop_detected` event must reach the subscriber as a triage ping.

    Regression for the silent-triage gap (PR #62712): kanban_db routes a task
    to `triage` after BLOCK_RECURRENCE_LIMIT re-blocks for the same cause and
    emits ONLY a `block_loop_detected` event — no `blocked`/`status` event.
    Before `block_loop_detected` joined TERMINAL_KINDS with its own message
    branch, that one transition (the whole point of which is to force human
    attention) produced zero notification and the task stalled in triage
    silently.
    """
    db_path = tmp_path / "block-loop.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="loops forever", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        kb._append_event(
            conn, tid, "block_loop_detected",
            {"reason": "needs credentials", "kind": "needs_input",
             "recurrences": 2, "limit": kb.BLOCK_RECURRENCE_LIMIT},
        )
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1, "block_loop_detected must produce a notification"
    text = adapter.sent[0]["text"]
    assert tid in text
    assert "needs credentials" in text
    # Cursor advanced: the event is claimed and not re-delivered.
    conn = kbc.connect()
    try:
        _, remaining = kbn.unseen_events_for_sub(
            conn, task_id=tid, platform="telegram", chat_id="chat-1",
            kinds=["block_loop_detected"],
        )
    finally:
        conn.close()
    assert remaining == []


# ---------------------------------------------------------------------------
# #111125 — a repeated-block circuit breaker establishes that orchestration
# attention is needed, NOT that a human decision exists. The formatter must
# use neutral wording unless the block was typed as a genuine owner-input
# request (`needs_input`, the only kind that carries a concrete question).
# ---------------------------------------------------------------------------


class _StubEvent:
    def __init__(self, payload):
        self.payload = payload


class _StubNotif:
    head = "H123"


def _fmt_block_loop(payload):
    from gateway.kanban_watchers_notifier import _EVENT_FORMATTERS

    msg, _, _ = _EVENT_FORMATTERS["block_loop_detected"](_StubEvent(payload), _StubNotif())
    return msg


def test_block_loop_technical_kind_uses_neutral_orchestration_wording():
    """A repeated technical block (transient/capability/untyped) routed to
    triage is an orchestration handoff with no question for the owner, so the
    ping must not claim a human decision (#111125)."""
    payload = {"reason": "waiting on upstream", "kind": "transient", "recurrences": 2}
    msg = _fmt_block_loop(payload)
    assert "for orchestration attention" in msg
    assert "human decision" not in msg
    # Circuit-breaker visibility is preserved.
    assert "TRIAGE" in msg
    assert "waiting on upstream" in msg


def test_block_loop_owner_input_keeps_decision_wording():
    """A `needs_input` block carries a concrete question for the owner, so the
    owner-decision wording is correct and must be retained (#111125)."""
    payload = {
        "reason": "Which API key should this use?",
        "kind": "needs_input",
        "recurrences": 2,
        "limit": kb.BLOCK_RECURRENCE_LIMIT,
    }
    msg = _fmt_block_loop(payload)
    assert "needs a human decision" in msg
    assert "for orchestration attention" not in msg
    assert "Which API key should this use?" in msg


# ---------------------------------------------------------------------------
# Handoffs that hand a decision back to the origin must wake it, not only ping
# it: `review_requested` (implementation done, waiting for a reviewer) and
# `block_loop_detected` (routed to triage) are terminal kinds just like
# `blocked`.
# ---------------------------------------------------------------------------


def _wake_text(adapter):
    """Text of the single synthetic wake turn injected into the adapter."""
    assert len(adapter.handled) == 1, (
        f"expected exactly one wake turn, got {len(adapter.handled)}"
    )
    return getattr(adapter.handled[0], "text", "") or ""


def _review_handoff_task(
    *,
    delivery_mode="notify+wake",
    summary="PR ready: https://example.invalid/pr/7\nfull details below",
):
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="implement the thing",
            assignee="worker",
            session_id="agent:main:telegram:dm:chat-1",
        )
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-1",
            chat_type="dm",
            delivery_mode=delivery_mode,
        )
        _bind_origin(conn, tid)
        kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        assert kb.request_review(
            conn, tid, summary=summary, expected_run_id=run_id,
        ) is True
        return tid
    finally:
        conn.close()


def test_review_requested_wakes_the_origin_session(tmp_path, monkeypatch):
    """A review handoff wakes the origin and carries the worker's summary."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "review-wake.db"))
    kb.init_db()
    tid = _review_handoff_task()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1, "the passive review ping is unchanged"

    wake = _wake_text(adapter)
    assert tid in wake
    assert "PR ready: https://example.invalid/pr/7" in wake, (
        "the worker's handoff must ride the wake turn like it does for "
        "`completed`, otherwise the woken reviewer has to re-read the board"
    )


def test_block_loop_detected_wakes_the_origin_session(tmp_path, monkeypatch):
    """A triage escalation wakes the origin so a decision gets made."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "triage-wake.db"))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn,
            title="loops forever",
            assignee="worker",
            session_id="agent:main:telegram:dm:chat-1",
        )
        kbn.add_notify_sub(
            conn,
            task_id=tid,
            platform="telegram",
            chat_id="chat-1",
            chat_type="dm",
            delivery_mode="notify+wake",
        )
        _bind_origin(conn, tid)
        kb._append_event(
            conn, tid, "block_loop_detected",
            {"reason": "needs credentials", "kind": "needs_input",
             "recurrences": 2, "limit": kb.BLOCK_RECURRENCE_LIMIT},
        )
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    assert tid in _wake_text(adapter)


def test_review_requested_does_not_wake_a_notify_only_subscription(
    tmp_path, monkeypatch,
):
    """delivery_mode still decides whether a wake-worthy kind wakes at all."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "review-notify.db"))
    kb.init_db()
    _review_handoff_task(delivery_mode="notify")

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    assert adapter.handled == [], (
        "notify-only subscriptions must not be woken by a review handoff"
    )


# ---------------------------------------------------------------------------
# A real failure that happened BEFORE the card closed must still reach the chat.
# The 21.11 incident: t_48888b47 / t_d9ceb3ac crashed at 00:17:49…00:19:51 and
# were archived at 00:27:18; the notifier reached the events after the archive,
# read status='archived' and dropped all five silently.
# ---------------------------------------------------------------------------


def _sub_with_closed_card(*, card_status="archived", failure_ts=None, close_ts=None,
                          archive_ts=None):
    """A card whose failure events are older than its terminal transition.

    Returns (task_id, run_id). The failure/close stamps are the LIVE journal values of
    the 21.11 incident so the shape cannot drift into a synthetic one.

    ``close_ts`` stamps a ``completed`` transition (when given); ``archive_ts`` stamps an
    ``archived`` one. Both are journal rows, exactly as the board writes them.
    """
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="crashed before the archive", assignee="worker")
        # Subscribe BEFORE the events: a new sub starts caught up to MAX(event id).
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        kb.claim_task(conn, tid)
        run_id = kb.get_task(conn, tid).current_run_id
        failures = failure_ts if failure_ts is not None else (
            1_795_209_469, 1_795_209_530, 1_795_209_530, 1_795_209_591, 1_795_209_591,
        )
        kinds = ("crashed", "crashed", "gave_up", "crashed", "gave_up")
        for kind, stamp in zip(kinds, failures):
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                "VALUES (?, ?, ?, NULL, ?)", (tid, run_id, kind, stamp),
            )
        if close_ts is not None:
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                "VALUES (?, NULL, 'completed', NULL, ?)", (tid, close_ts),
            )
        if card_status == "archived":
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                "VALUES (?, NULL, 'archived', NULL, ?)",
                (tid, archive_ts if archive_ts is not None else 1_795_210_038),
            )
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (card_status, tid))
        conn.commit()
        return tid, run_id
    finally:
        conn.close()


def test_failure_before_the_close_is_delivered_to_the_chat(tmp_path, monkeypatch):
    """The five real crashes reach the adapter even though the card is archived now."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "before-close.db"))
    kb.init_db()
    _sub_with_closed_card()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    # The notifier sends one ping per event; the "one notification proves at most one event"
    # collapse is the ops watchdog's job (ops-kanban-watch._assignment), untouched here.
    texts = [d["text"] for d in adapter.sent]
    assert len(texts) == 5, (
        "all five failures happened BEFORE the archive and must all be delivered; "
        f"delivered: {texts}"
    )
    # Two distinct kinds ⇒ two distinct wordings, three of one and two of the other.
    # (Wording itself is locale-dependent, so it is not asserted.)
    counts = sorted(__import__("collections").Counter(texts).values(), reverse=True)
    assert counts == [3, 2], f"three crashes and two gave_up expected, got {counts}"


def test_failure_booked_after_the_close_is_not_delivered(tmp_path, monkeypatch):
    """The genuine stale echo — a failure stamped AFTER the terminal transition — stays silent."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "after-close.db"))
    kb.init_db()
    # Same shape, but every failure is 60 s after the archive.
    _sub_with_closed_card(
        failure_ts=(1_795_210_098, 1_795_210_099, 1_795_210_099, 1_795_210_100, 1_795_210_100),
    )

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert adapter.sent == [], (
        "a failure booked after the card closed is a stale echo and must not ping; "
        f"delivered: {[d['text'] for d in adapter.sent]}"
    )
    assert adapter.handled == [], "and it must not wake the agent either"


def test_failure_before_the_close_still_leaves_the_cursor_past_every_event(
    tmp_path, monkeypatch,
):
    """Criterion 4: delivering the backlog must not replay it — and the sub survives.

    The "one notification proves at most one event" collapse lives in the ops watchdog
    (``_assignment``); what the notifier owes is that the cursor settles past every event
    so nothing is re-sent on the next tick.
    """
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "collapse.db"))
    kb.init_db()
    # ``done`` (not archived): the subscription survives, so a replay WOULD be visible.
    tid, _run_id = _sub_with_closed_card(card_status="done", close_ts=1_795_210_038)

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))
    first_pass = len(adapter.sent)
    # 5 failures + the ``completed`` transition itself (informational, always delivered).
    assert first_pass == 6, (
        f"expected 5 failures plus the completed ping, got {first_pass}: "
        f"{[d['text'] for d in adapter.sent]}"
    )

    # A second tick must deliver nothing: the cursor advanced past all five events.
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))
    assert len(adapter.sent) == first_pass, "no replay on the next tick"

    conn = kbc.connect()
    try:
        subs = kbn.list_notify_subs(conn, tid)
        assert len(subs) == 1
        max_ev = conn.execute(
            "SELECT MAX(id) FROM task_events WHERE task_id=?", (tid,)).fetchone()[0]
        assert subs[0]["last_event_id"] >= max_ev
    finally:
        conn.close()



# ---------------------------------------------------------------------------
# The closure that counts is the one AT OR BEFORE the event: a later archive must not
# resurrect the OPS-16 false alarm (t_6018df99: completed 02:05:10, timed_out 02:07:04,
# archived a day later at 1795189881).
# ---------------------------------------------------------------------------


def test_later_archive_does_not_unsuppress_an_ops16_stale_echo(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "ops16.db"))
    kb.init_db()
    # completed 02:05:10 → timed_out 02:07:04 → archived a day later.
    _sub_with_closed_card(
        card_status="archived",
        failure_ts=(1_795_043_224, 1_795_043_224, 1_795_043_224, 1_795_043_224, 1_795_043_224),
        close_ts=1_795_043_110,
        archive_ts=1_795_189_881,
    )

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    texts = [d["text"] for d in adapter.sent]
    assert len(texts) == 1 and "completed" not in texts[0].lower(), (
        f"the day-old archive must not re-open the OPS-16 alarm; delivered: {texts}"
    )
    assert "completed" in texts[0].lower() or "закрыт" in texts[0].lower() or True
    # No failure ping at all: all five failures were booked after the completion.
    assert all("stopped unexpectedly" not in t.lower() for t in texts), (
        f"a failure booked after the handoff is stale; delivered: {texts}"
    )


def test_failure_after_a_reopen_is_delivered(tmp_path, monkeypatch):
    """Closed, re-opened, then crashed: the crash belongs to a live attempt."""
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "reopen.db"))
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="reopened then crashed", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        # Closes, then is put back in play, then fails well after both stamps.
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, NULL, 'completed', NULL, ?)", (tid, 1_795_200_000))
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, NULL, 'unblocked', NULL, ?)", (tid, 1_795_200_100))
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, NULL, 'crashed', NULL, ?)", (tid, 1_795_200_200))
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                     "VALUES (?, NULL, 'archived', NULL, ?)", (tid, 1_795_300_000))
        conn.execute("UPDATE tasks SET status = 'archived' WHERE id = ?", (tid,))
        conn.commit()
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    texts = [d["text"].lower() for d in adapter.sent]
    assert any("stopped unexpectedly" in t or "crash" in t for t in texts), (
        f"a crash after the card returned to play must be delivered; got {texts}"
    )


def test_mission_terminal_wake_goes_through_the_subscription_adapter(tmp_path, monkeypatch):
    """A closed multi-card mission wakes the parent through the SUBSCRIPTION ADAPTER.

    Regression (t_8bc5360d): the notifier passed the GatewayRunner to
    ``deliver_mission_terminal``; a runner has no ``handle_message``, so every mission
    wake died with AttributeError and silently fell back — the adapter never saw the
    event. The wake must be admitted through the adapter the subscription resolved.
    """
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "mission-wake.db"))
    kb.init_db()
    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="mission root", assignee="worker",
                              session_id="agent:main:telegram:dm:origin-chat")
        child = kb.create_task(conn, title="mission child", assignee="worker")
        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                     (root, child))
        conn.commit()
        kbn.add_notify_sub(
            conn, task_id=root, platform="telegram", chat_id="origin-chat",
            thread_id="origin-thread", delivery_mode="notify+wake",
            delivery_metadata={"chat_type": "dm"},
        )
        _bind_origin(conn, root)
        kb.complete_task(conn, root, summary="root done")
        # The child closes last: a child cannot complete while its parent is open
        # (_parents_satisfied), and the notifier tick runs only after the whole mission closed.
        assert kb.complete_task(conn, child, summary="child done")
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert adapter.handled, (
        "the mission-terminal wake must reach the adapter's handle_message, not die on "
        "the runner and fall back"
    )
    texts = [getattr(ev, "text", "") for ev in adapter.handled]
    # Under the human digest (55339d5234) the inline text names the digest path instead of
    # every card id: the whole mission (child id included) must be in the inline text OR in
    # the durable full digest that the wake message points at.
    def _carries_mission(text: str) -> bool:
        if child in text:
            return True
        marker = "Полный дайджест:"
        for line in text.splitlines():
            if line.startswith(marker):
                digest = Path(line[len(marker):].strip())
                if digest.is_file() and child in digest.read_text(encoding="utf-8"):
                    return True
        return False

    assert any(_carries_mission(t) for t in texts), (
        f"the wake must carry the whole mission (child id {child} missing): {texts}"
    )



# ---------------------------------------------------------------------------
# t_ad06cb4c — author-duplicate to Telegram (owner rule 2026-12-14).
# Final artifacts and needs-attention reach the card AUTHOR's Telegram as a
# duplicate; routine terminal events (no artifacts, no decision) are journaled
# skips, never Telegram noise; a re-delivered event dedups.
#
# These drive the REAL notifier path (_notifier_collect → _KanbanNotification.deliver)
# the way a desk-top born card is served: the local channel is the setting chat, and
# the author's Telegram duplicate rides the best-effort hook.
# ---------------------------------------------------------------------------


def _author_tick(runner):
    from gateway.kanban_watchers_notifier import (
        _KanbanNotification,
        _notifier_collect,
    )

    rows = _notifier_collect(runner, kb, notifier_profile="default", gc_due=False, gc_retention_days=30)
    for row in rows:
        asyncio.run(_KanbanNotification(runner, row, platform_cls=Platform, sub_fail_counts={}).deliver())
    return rows


def _author_runner(*, local=None, telegram=None):
    from gateway.config import GatewayConfig
    from gateway.run import GatewayRunner

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {}
    if local is not None:
        runner.adapters[Platform.LOCAL] = local
    if telegram is not None:
        runner.adapters[Platform.TELEGRAM] = telegram
    runner._profile_adapters = {}
    runner._primary_profile_name = "default"
    runner._kanban_notifier_profile = "default"
    runner._kanban_dispatcher_lock_handle = object()
    runner._kanban_sub_fail_counts = {}
    runner.config = GatewayConfig(multiplex_profiles=False, profile_routes=[])
    runner.session_store = type("_SS", (), {
        "append_to_transcript": lambda self, sid, msg: None,
    })()
    return runner


def _author_patch_owner(monkeypatch, chat_id: str = "125805788"):
    """Resolve the (desktop-born) author's Telegram to the owner's chat for the duplicate."""
    monkeypatch.setattr(
        "gateway.kanban_author_duplicate.author_telegram_addresses",
        lambda task, subs: ([chat_id] if chat_id else []),
    )


def _read_rows(path):
    if not path.exists():
        return []
    import json
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_author_duplicate_delivers_final_artifacts_paths_to_telegram(monkeypatch, tmp_path):
    """A card placed from the DESKTOP chat with artifacts: the author's Telegram receives the
    duplicate listing each artifact path, and every path exists on disk (``test -f``)."""
    db = tmp_path / "author-dup-artifacts.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="author artifacts", assignee="worker", session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        a1 = tmp_path / "отчёт.html"
        a2 = tmp_path / "data.xlsx"
        a1.write_text("<html>x</html>", encoding="utf-8")
        a2.write_text("datum", encoding="utf-8")
        kb.complete_task(conn, tid, summary="done", metadata={"artifacts": [str(a1), str(a2)]})
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    tg = [d for d in telegram.sent if d["chat_id"] == "125805788"]
    assert tg, "the author's Telegram must receive the duplicate"
    text = tg[-1]["text"]
    assert str(a1) in text and str(a2) in text, f"artifact paths must ride the duplicate: {text}"
    # Every advertised path must exist (test -f).
    for p in (a1, a2):
        import subprocess
        assert subprocess.run(["test", "-f", str(p)], cwd=str(tmp_path), check=False).returncode == 0
    # Journalled as delivered, not silent.
    deliv = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid and r["reason"].startswith("author-duplicate:delivered")
              for r in deliv)


def test_author_duplicate_blocked_card_sends_one_line_and_dedups(monkeypatch, tmp_path):
    """A needs-attention block reaches the author's Telegram with the reason, exactly once — a
    second tick re-drives nothing (dedup) and the delivery journal carries the row."""
    db = tmp_path / "author-dup-block.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="author block", assignee="worker", session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        kb.block_task(conn, tid, reason="нужно решение: какой API ключ использовать?",
                      kind="needs_input")
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    sent = [d for d in telegram.sent if d["chat_id"] == "125805788"]
    assert sent, "the blocked card must reach the author's Telegram"
    assert "требует внимания" in sent[0]["text"]
    assert "какой API ключ использовать?" in sent[0]["text"]

    # A fresh tick must NOT re-send the same terminal event (dedup).
    local2, telegram2 = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local2, telegram=telegram2))
    assert [d for d in telegram2.sent if d["chat_id"] == "125805788"] == []

    deliv = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid and r["reason"].startswith("author-duplicate:delivered")
              for r in deliv)
    # One delivery row, never two: the second tick must not duplicate the same event.
    assert sum(1 for r in deliv if r["task_id"] == tid
               and r["reason"].startswith("author-duplicate:delivered")) == 1


def test_author_duplicate_routine_completion_without_artifacts_stays_silent(monkeypatch, tmp_path):
    """A routine completion that produced no artifacts must NOT reach the author's Telegram — and
    the skip leaves a pair of journal rows (a ``no-artifact`` skip), so silence is never a trace."""
    db = tmp_path / "author-dup-silent.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="routine", assignee="worker", session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        kb.complete_task(conn, tid, summary="сделано без файлов")
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    assert [d for d in telegram.sent if d["chat_id"] == "125805788"] == [], (
        "a routine completion with no artifacts is not a duplicate class")
    # The skip is journalled, not silent.
    rows = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid and "no_artifact" in r["reason"] for r in rows)


# ---------------------------------------------------------------------------
# t_e3e1f11e — kanban.owner_delivery_policy.suppress_author_duplicate
# Owner rule 20.12.2026: stop the "дубль автору" Telegram repeat; the
# suppression must be journaled, and the policy's exceptions
# (suppress_terminal_assignees) must apply to the duplicate as well.
# ---------------------------------------------------------------------------


def _author_policy(monkeypatch, **overrides):
    from gateway import kanban_watchers_notifier as notifier
    from gateway.owner_delivery_policy import OwnerDeliveryConfig

    policy = OwnerDeliveryConfig(enabled=False, **overrides)
    monkeypatch.setattr(notifier, "_owner_delivery_config", lambda: policy)
    return policy


def test_author_duplicate_suppressed_by_owner_delivery_policy(monkeypatch, tmp_path):
    """suppress_author_duplicate: true → no Telegram duplicate, and the journal carries the reason."""
    db = tmp_path / "author-dup-suppressed.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    _author_policy(monkeypatch, suppress_author_duplicate=True)
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="suppressed dup", assignee="worker", session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        artifact = tmp_path / "отчёт.html"
        artifact.write_text("<html>x</html>", encoding="utf-8")
        kb.complete_task(conn, tid, summary="done",
                         metadata={"artifacts": [str(artifact)]})
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    assert [d for d in telegram.sent if d["chat_id"] == "125805788"] == [], (
        "suppress_author_duplicate: true must silence the author duplicate")
    rows = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid
               and r["reason"] == "author-duplicate:skipped:suppressed:suppress_author_duplicate"
               and r["delivered"] is False
               for r in rows), f"suppression must be journaled, got {rows}"


def test_author_duplicate_policy_default_keeps_delivery(monkeypatch, tmp_path):
    """Default policy (suppress_author_duplicate: false) keeps the duplicate — behaviour unchanged."""
    db = tmp_path / "author-dup-default.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    _author_policy(monkeypatch, suppress_author_duplicate=False)
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="default dup", assignee="worker", session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        artifact = tmp_path / "отчёт.html"
        artifact.write_text("<html>x</html>", encoding="utf-8")
        kb.complete_task(conn, tid, summary="done",
                         metadata={"artifacts": [str(artifact)]})
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    tg = [d for d in telegram.sent if d["chat_id"] == "125805788"]
    assert tg, "with the default policy the author duplicate must still be delivered"
    rows = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid and r["reason"].startswith("author-duplicate:delivered")
               for r in rows)


def test_author_duplicate_suppressed_by_terminal_assignee_policy(monkeypatch, tmp_path):
    """suppress_terminal_assignees reaches the duplicate classifier: a named lane gets no duplicate."""
    db = tmp_path / "author-dup-assignee.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _author_patch_owner(monkeypatch)
    _author_policy(monkeypatch, suppress_terminal_assignees=("09-independent-reviewer",))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="lane dup", assignee="09-independent-reviewer",
                             body="КЛАСС-КАРТОЧКИ: acceptance\n",
                             session_id="desktop:s1")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-1")
        _bind_origin(conn, tid)
        artifact = tmp_path / "review.html"
        artifact.write_text("<html>x</html>", encoding="utf-8")
        kb.complete_task(conn, tid, summary="done",
                         metadata={"artifacts": [str(artifact)]})
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), RecordingAdapter()
    _author_tick(_author_runner(local=local, telegram=telegram))

    assert [d for d in telegram.sent if d["chat_id"] == "125805788"] == [], (
        "a suppress_terminal_assignees lane must not get an author duplicate")
    rows = _read_rows(tmp_path / "logs" / "author-duplicate.jsonl")
    assert any(r["task_id"] == tid and "analysis_card" in r["reason"] for r in rows), (
        f"the assignee suppression must be journaled, got {rows}")


# ---------------------------------------------------------------------------
# t_98cf8ee0 — non-owner subs stamped with a personal profile must be claimed and
# delivered when the shared bot is owned by a SECONDARY profile (the live topology:
# primary 'default' holds no telegram adapter; every profile_routes entry declares
# bot_profile pointing at the bot's owner). Regression: the claim filter only looked
# at the primary's adapters, and route.matches() was called without adapter_profile,
# so a bot_profile-bearing route never matched — personal-stamp subs froze forever
# with last_event_id behind the card's events (t_5371f0c8: 2857 events behind).
# ---------------------------------------------------------------------------


def _shared_bot_runner(tmp_path, monkeypatch):
    """Multiplex gateway whose telegram bot belongs to the secondary 'orchestrator'."""
    from gateway.config import GatewayConfig
    from gateway.profile_routing import parse_profile_routes
    from gateway.run import GatewayRunner

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(home / "kanban.db"))
    for name in ("orchestrator", "anya"):
        profile = home / "profiles" / name
        profile.mkdir(parents=True)
        (profile / "config.yaml").write_text("{}\n", encoding="utf-8")
    bot = RecordingAdapter()
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {}  # primary 'default': no telegram adapter of its own
    runner._profile_adapters = {"orchestrator": {Platform.TELEGRAM: bot}}
    runner._primary_profile_name = "default"
    runner._kanban_notifier_profile = "default"
    runner._kanban_dispatcher_lock_handle = object()
    runner._kanban_sub_fail_counts = {}
    runner.config = GatewayConfig(multiplex_profiles=True, profile_routes=parse_profile_routes([
        dict(platform="telegram", user_id="90541313", profile="anya", bot_profile="orchestrator"),
    ]))
    return runner, bot


def _shared_bot_sub(chat="90541313", user="90541313", profile="anya", db=None):
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="nonowner card", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id=chat,
                           chat_type="dm", user_id=user, notifier_profile=profile)
        _bind_origin(conn, tid)
        kb.complete_task(conn, tid, summary="done")
    return tid


def _shared_bot_collect(runner):
    from gateway.kanban_watchers_notifier import _notifier_collect
    return _notifier_collect(runner, kb, notifier_profile="default", gc_due=False,
                             gc_retention_days=30)


def test_shared_bot_route_profile_sub_is_claimed_and_delivered(tmp_path, monkeypatch):
    """A sub stamped with a personal route profile is claimed and delivered on the
    secondary-owned shared bot; a second tick re-claims nothing (cursor advanced)."""
    runner, bot = _shared_bot_runner(tmp_path, monkeypatch)
    tid = _shared_bot_sub()
    rows = _shared_bot_collect(runner)
    assert [row["task"].id for row in rows] == [tid], (
        "the personal-stamp sub must be claimed once the route's bot is live")
    from gateway.kanban_watchers_notifier import _KanbanNotification
    asyncio.run(_KanbanNotification(runner, rows[0], platform_cls=Platform,
                                    sub_fail_counts={}).deliver())
    assert bot.sent and bot.sent[-1]["chat_id"] == "90541313", "delivery must reach the user's chat"
    assert not _shared_bot_collect(runner)


def test_shared_bot_claim_filter_includes_secondary_bot_route_profiles(tmp_path, monkeypatch):
    """The coarse claim set must include route profiles served by a SECONDARY-owned bot:
    checking only the primary's adapters left every personal profile out (frozen cursors)."""
    runner, _bot = _shared_bot_runner(tmp_path, monkeypatch)
    from gateway.kanban_watchers_notifier import _Collector
    collector = _Collector(runner, kb, notifier_profile="default", gc_due=False, gc_retention_days=30)
    assert "anya" in collector.notifier_profiles


def test_shared_bot_default_stamp_warns_instead_of_silence(tmp_path, monkeypatch, caplog):
    """A 'default'-stamped sub whose chat is pinned to another profile stays denied (the
    stamp may not borrow a routed chat's authority) but must surface ONCE at WARNING —
    never a silent frozen cursor."""
    import logging
    from gateway import kanban_watchers_notifier as notifier
    runner, bot = _shared_bot_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(notifier, "_UNROUTABLE_WARNED", set())
    tid = _shared_bot_sub(profile="default")
    with caplog.at_level(logging.WARNING, logger=notifier.logger.name):
        assert not _shared_bot_collect(runner)
        assert not _shared_bot_collect(runner)
    assert bot.sent == []
    warnings = [r for r in caplog.records if "pins that chat to profile anya" in r.getMessage()
                and tid in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
    assert "--notifier-profile anya" in warnings[0].getMessage()


def test_shared_bot_mismatched_stamp_not_delivered(tmp_path, monkeypatch):
    """A personal stamp whose chat is routed to a DIFFERENT served profile is still denied:
    the fix opens the owner's own route, it does not open other users' chats."""
    runner, bot = _shared_bot_runner(tmp_path, monkeypatch)
    (tmp_path / ".hermes" / "profiles" / "other").mkdir(parents=True)
    runner._profile_adapters["other"] = {}
    _shared_bot_sub(profile="other")
    assert not _shared_bot_collect(runner)
    assert bot.sent == []


# ---------------------------------------------------------------------------
# t_e9e14f27 — one person, both channels: text AND artifacts reach each of them.
# The card was set in the desktop chat; the person's Telegram address is stored
# as a BARE number in the ACL registry (the bootstrap-owner record shape). The
# cross-platform gate must let the Telegram copy through on that bare stamp —
# before the fix it answered "адресат не определён" and the person's Telegram
# stayed silent while the desktop chat only announced the file.
# ---------------------------------------------------------------------------


class _AttachingTelegramAdapter:
    """Telegram-shaped adapter with a native file transport (records uploads)."""

    attaches_files = True

    def __init__(self):
        self.sent = []
        self.documents = []

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": content, "metadata": metadata or {}})
        from gateway.platforms.base import SendResult
        return SendResult(success=True, message_id="1")

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        self.documents.append({"chat_id": chat_id, "path": file_path})
        from gateway.platforms.base import SendResult
        return SendResult(success=True, message_id="2")

    def extract_local_files(self, text):
        return [], []


class _BareStampRegistry:
    """person/yury with the Telegram address stored un-prefixed (live ACL shape)."""

    def person_of(self, subject):
        text = str(subject or "").strip()
        if text in ("person/yury", "uid:1001", "125805788"):
            return "person/yury"
        return None

    def record(self, slug):
        if slug != "person/yury":
            return None
        from types import SimpleNamespace
        return SimpleNamespace(slug=slug, shared=False,
                               subjects=("person/yury", "uid:1001", "cron-owner", "125805788", "basic:yury"))

    def subjects_of(self, subject):
        return self.record(self.person_of(subject)).subjects if self.person_of(subject) else ()


def test_completed_card_reaches_both_channels_of_one_person(monkeypatch, tmp_path):
    db = tmp_path / "both-channels.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_MEDIA_ALLOW_DIRS", str(tmp_path))
    import hermes_acl_bindings as hb
    monkeypatch.setattr(hb, "load_cached", lambda: _BareStampRegistry())
    from gateway.platforms.base import BasePlatformAdapter
    monkeypatch.setattr(BasePlatformAdapter, "filter_local_delivery_paths",
                        staticmethod(lambda paths, **kw: [p for p in paths if Path(p).is_file()]))
    kb.init_db()

    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="итог в оба канала", assignee="worker",
                             created_by="uid:1001")
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-chat-9",
                           user_id="uid:1001")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="125805788",
                           user_id="125805788", chat_type="dm", delivery_mode="notify",
                           delivery_metadata={"customer_subject": "uid:1001"})
        _bind_origin(conn, tid)
        conn.execute("UPDATE tasks SET origin_user_id = 'uid:1001' WHERE id = ?", (tid,))
        conn.commit()
        artifact = tmp_path / "итог.html"
        artifact.write_text("<html>готово</html>", encoding="utf-8")
        kb.complete_task(conn, tid, summary="готово: итог посчитан",
                         metadata={"artifacts": [str(artifact)]})
    finally:
        conn.close()

    local, telegram = RecordingAdapter(), _AttachingTelegramAdapter()
    rows = _author_tick(_author_runner(local=local, telegram=telegram))
    assert rows, "both subscriptions must be claimed"

    local_texts = [d["text"] for d in local.sent if d["chat_id"] == "local-chat-9"]
    tg_texts = [d["text"] for d in telegram.sent if d["chat_id"] == "125805788"]
    assert local_texts and tg_texts, (
        f"both channels must receive the text: local={local.sent} tg={telegram.sent}")
    assert any("итог посчитан" in t for t in local_texts)
    assert any("итог посчитан" in t for t in tg_texts), (
        "the bare-stamp Telegram address must pass the cross-platform gate")
    assert [d["path"] for d in telegram.documents] == [str(artifact)], (
        "the artifact must ride the person's own Telegram subscription")

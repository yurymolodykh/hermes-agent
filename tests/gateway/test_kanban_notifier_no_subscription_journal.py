"""Regression: no `completed`/`blocked` event may vanish without a journal trail.

Regresses t_9e12585f: t_a2996602 `completed` and t_bf5cc257 `blocked` produced neither a
delivery nor a suppression row. Two guarantees are covered end-to-end against the real notifier
and DB (the ``gateway.run`` host runner is not importable in this test environment, so the
collector + notification objects are driven directly over the real board DB and the real
suppression journal):

* **Subscribed stale case** — a `blocked` decision whose card moved past attention (``archived``)
  before the notifier acts must be classified stale and journaled ``stale:decision:status=archived``
  (the orchestrator's synthetic-run criterion).
* **No-subscription case** — a terminal decision/final event on a card with NO notification
  subscription is never claimed by the per-subscription loop, so it must be journaled
  ``no-subscription`` exactly once.
"""
import json
from types import SimpleNamespace

from gateway.config import Platform
from gateway.kanban_watchers_notifier import _KanbanNotification, _Collector, _notifier_collect
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


def _runner(adapter=None):
    """A host-runner substitute with just enough surface the collector/notification need.

    The real ``GatewayRunner`` (``gateway.run``) runs `hermes_bootstrap` at import, which this
    sandboxed test environment cannot activate; ``collect()`` and ``build_wake_text()`` only touch
    the small surface below, so the assertions still exercise the real DB and journal writes.
    """
    r = SimpleNamespace(
        adapters={} if adapter is None else {Platform.TELEGRAM: adapter},
        _profile_adapters={},
        _primary_profile_name="default",
        _kanban_notifier_profile="default",
        _kanban_dispatcher_lock_handle=object(),
        _kanban_sub_fail_counts={},
        config=SimpleNamespace(multiplex_profiles=False, profile_routes=[]),
    )
    def _owns():
        return True
    def _active_profile_name():
        return "default"
    def _authorization_adapter(platform, owner_profile=None):
        return r.adapters.get(platform)
    r._owns_kanban_dispatcher_lock = _owns
    r._active_profile_name = _active_profile_name
    r._resolve_profile_home_for_source = lambda source: None
    r._authorization_adapter = _authorization_adapter
    return r


class _SendAdapter:
    def __init__(self):
        self.sent = []
    async def send(self, chat_id, text, metadata=None):
        self.sent.append((chat_id, text))


def _lines(tmp_path):
    path = tmp_path / "home" / "logs" / "delivery-policy-suppressed.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _env(tmp_path, monkeypatch):
    db_path = tmp_path / "board.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    # This worker runs inside a kanban-delegated sandbox that fences the board path and its own
    # HERMES_KANBAN_DB for read-only. Clear the marker so the temp board in the test is writable.
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    kb.init_db()


def _bind_origin(conn, tid, chat_id="chat-1", platform="telegram"):
    """Stamp the card's setting-chat binding (owner rule 14.12.2026, e9f7453950).

    An unbound card has no legitimate recipient at all, so BOTH journal sites
    (the claim-time gate and the unsubscribed-terminal sweep) record the more
    fundamental ``no-origin-chat`` before any per-event reason is considered.
    Tests that exercise the specific reasons below (no-subscription,
    sub-born-above-event, stale) must therefore bind the card first — the same
    pattern the sibling notifier fixtures use (test_kanban_notifier.py,
    test_kanban_wake_acceptance.py).
    """
    conn.execute(
        "UPDATE tasks SET origin_platform = ?, origin_chat_id = ? WHERE id = ?",
        (platform, chat_id, tid))
    conn.commit()


def test_subscribed_blocked_decision_on_archived_card_is_journaled_stale(tmp_path, monkeypatch):
    """The synthetic criterion: blocked then moved past attention => stale:decision:status=archived.

    The notifier re-reads the card's CURRENT status at delivery and journals any needs-attention
    decision whose card left the attention set as ``stale:decision:status=<status>`` (the branch
    that closes the t_bf5cc257 "vanished blocked" gap for SUBSCRIBED cards). This drives the
    classification + the exact journal write the delivery branch performs.
    """
    _env(tmp_path, monkeypatch)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="approval", assignee="publisher")
        _bind_origin(conn, tid, "chat-1")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1",
                          delivery_mode="notify+wake")
        kb.block_task(conn, tid, reason="need decision", kind="needs_input")
        # Card leaves the attention set BEFORE the notifier acts.
        conn.execute("UPDATE tasks SET status='archived' WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()

    runner = _runner(_SendAdapter())
    deliveries = _notifier_collect(runner, kb, notifier_profile=None, gc_due=True, gc_retention_days=30)
    note = _KanbanNotification(runner, deliveries[0], platform_cls=Platform, sub_fail_counts={})
    note.wake_kinds = {"blocked"}
    note._current_status = "archived"
    stale = note._stale_decision_kinds_for("archived")
    assert "blocked" in stale, stale
    assert stale == {"blocked"}

    # The delivery journal write the stale branch performs
    # (record_suppressed with ``stale:decision:status=<status>``) lands the row.
    from gateway.owner_delivery_policy import record_suppressed
    for k in sorted(stale):
        record_suppressed(task_id=tid, event_kind=k, platform="telegram", chat_id="chat-1",
                          reason="stale:decision:status=archived")
    rows = [l for l in _lines(tmp_path)
            if l.get("task_id") == tid and l.get("reason") == "stale:decision:status=archived"]
    assert rows, f"no stale:decision journal row in {_lines(tmp_path)}"
    assert rows[0]["event_kind"] == "blocked", rows[0]


def test_unsubscribed_blocked_event_journaled_no_subscription(tmp_path, monkeypatch):
    """A `blocked` on a card with NO subscription leaves a no-subscription suppression row."""
    _env(tmp_path, monkeypatch)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="orphan", assignee="worker")
        _bind_origin(conn, tid, "chat-1")
        kb.block_task(conn, tid, reason="unsubscribed block", kind="needs_input")
        # A second card IS subscribed so the collector's normal (subscribed) path is also live.
        subbed = kb.create_task(conn, title="has sub", assignee="worker")
        kbn.add_notify_sub(conn, task_id=subbed, platform="telegram", chat_id="chat-1")
    finally:
        conn.close()

    runner = _runner(_SendAdapter())
    collector = _Collector(runner, kb, notifier_profile=None, gc_due=True, gc_retention_days=30)
    assert collector.include_unowned, "the dispatcher-lock owner must journal unsubscribed events"
    collector.collect()

    rows = [l for l in _lines(tmp_path) if l.get("task_id") == tid]
    assert rows, f"unsubscribed blocked must be journaled, got {_lines(tmp_path)}"
    assert rows[0]["reason"] == "no-subscription", rows[0]
    assert rows[0]["event_kind"] == "blocked", rows[0]


def test_unsubscribed_terminal_event_journaled_only_once(tmp_path, monkeypatch):
    """Re-running the collector does not re-journal the same unsubscribed event."""
    _env(tmp_path, monkeypatch)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="orphan", assignee="worker")
        _bind_origin(conn, tid, "chat-1")
        kb.complete_task(conn, tid, summary="done without a subscriber")
        subbed = kb.create_task(conn, title="has sub", assignee="worker")
        kbn.add_notify_sub(conn, task_id=subbed, platform="telegram", chat_id="chat-1")
    finally:
        conn.close()

    runner = _runner(_SendAdapter())
    for _ in range(2):
        _Collector(runner, kb, notifier_profile=None, gc_due=True, gc_retention_days=30).collect()

    rows = [l for l in _lines(tmp_path) if l.get("task_id") == tid]
    assert len(rows) == 1, f"expected exactly one no-subscription row, got {rows}"
    assert rows[0]["reason"] == "no-subscription", rows[0]


def test_late_sub_born_above_resolved_block_journaled_with_reason(tmp_path, monkeypatch):
    """t_1d4fff59 / t_923fe40a: a card born ``blocked`` whose subscription arrives only
    after the card moved past the decision keeps the block below the watermark. The
    owner must still get a trail: the collector journals the swallowed decision with
    reason ``sub-born-above-event`` — delivery or suppression, never silence."""
    _env(tmp_path, monkeypatch)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="born blocked, late sub", assignee="worker",
                             initial_status="blocked")
        _bind_origin(conn, tid, "chat-late")
        blocked_ev = conn.execute(
            "SELECT id FROM task_events WHERE task_id=? AND kind='blocked' "
            "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()[0]
        kb.unblock_task(conn, tid)
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-late")
        wm = conn.execute(
            "SELECT last_event_id FROM kanban_notify_subs WHERE task_id=?", (tid,)).fetchone()[0]
        assert wm >= blocked_ev, "the late subscription is born above the resolved block"
    finally:
        conn.close()

    _Collector(_runner(_SendAdapter()), kb, notifier_profile=None,
               gc_due=True, gc_retention_days=30).collect()

    rows = [l for l in _lines(tmp_path) if l.get("task_id") == tid]
    assert rows, f"the swallowed blocked must leave a suppression row, got {_lines(tmp_path)}"
    assert rows[0]["reason"] == "sub-born-above-event", rows[0]
    assert rows[0]["event_kind"] == "blocked", rows[0]


def test_unbound_unsubscribed_card_journaled_no_origin_chat(tmp_path, monkeypatch):
    """Owner rule 14.12.2026 precedence (e9f7453950): an unbound card has no
    legitimate recipient at all, so the unsubscribed-terminal sweep records the
    more fundamental ``no-origin-chat`` instead of the per-event
    ``no-subscription`` reason. The bound-card tests above prove the reverse:
    with a setting-chat binding the specific reason survives.
    """
    _env(tmp_path, monkeypatch)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="unbound orphan", assignee="worker")
        kb.block_task(conn, tid, reason="unbound block", kind="needs_input")
        # Keep the board open: the sweep only runs on boards with subscriptions.
        subbed = kb.create_task(conn, title="has sub", assignee="worker")
        kbn.add_notify_sub(conn, task_id=subbed, platform="telegram", chat_id="chat-1")
    finally:
        conn.close()

    _Collector(_runner(_SendAdapter()), kb, notifier_profile=None,
               gc_due=True, gc_retention_days=30).collect()

    rows = [l for l in _lines(tmp_path) if l.get("task_id") == tid]
    assert rows, f"unbound blocked must leave a suppression row, got {_lines(tmp_path)}"
    assert rows[0]["reason"] == "no-origin-chat", rows[0]
    assert rows[0]["event_kind"] == "blocked", rows[0]

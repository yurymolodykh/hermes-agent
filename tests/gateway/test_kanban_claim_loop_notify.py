"""claim_loop_detected доставляется ОДНИМ видимым уведомлением, без пробуждения сессии.

t_32a7df41: серия отказов claim_rejected одной причины (>=5 за 15 мин) пишет одно событие
claim_loop_detected; notifier обязан доставить его как обычный пинг (класс failed), не
поднимая live-сессию автора (kind отсутствует в _WAKE_KINDS).
"""

from __future__ import annotations

import asyncio

import pytest

from gateway.config import Platform
from gateway.kanban_watchers_notifier import TERMINAL_KINDS, _WAKE_KINDS
from gateway.owner_delivery_policy import classify_kanban_event
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


class RecordingAdapter:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text, "metadata": metadata or {}})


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
    runner._kanban_dispatcher_lock_handle = object()
    return runner


def _bind_origin(conn, task_id):
    row = conn.execute(
        "SELECT platform, chat_id, thread_id FROM kanban_notify_subs "
        "WHERE task_id = ? ORDER BY created_at ASC LIMIT 1", (task_id,),
    ).fetchone()
    conn.execute(
        "UPDATE tasks SET origin_platform = ?, origin_chat_id = ?, origin_thread_id = ? "
        "WHERE id = ?", (row["platform"], row["chat_id"], row["thread_id"] or "", task_id),
    )
    conn.commit()


def test_claim_loop_detected_is_terminal_ping_but_not_a_wake():
    assert "claim_loop_detected" in TERMINAL_KINDS
    assert "claim_loop_detected" not in _WAKE_KINDS
    assert classify_kanban_event(kind="claim_loop_detected", payload={"reason": "x"}) == (
        "failed", "failed:claim_loop_detected",
    )


def test_claim_loop_detected_delivers_exactly_one_visible_ping(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "claim-loop.db"))
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="без ключа", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        _bind_origin(conn, tid)
        # Ровно один сигнал серии, как его пишет kanban_claim_signal.
        kb._append_event(conn, tid, "claim_loop_detected", {
            "reason": "md_enforcement_missing_key", "count": 5, "window_seconds": 900,
        })
    finally:
        conn.close()

    adapter = RecordingAdapter()
    runner = _make_runner(adapter)
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(adapter.sent) == 1
    text = adapter.sent[0]["text"]
    assert tid in text
    assert "md_enforcement_missing_key" in text
    assert "5" in text
    # Никакого пробуждения сессии автора: _WAKE_KINDS не содержит этот kind.
    assert getattr(runner, "_kanban_wake_dispatched", None) in (None, [])

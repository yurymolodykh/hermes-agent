"""Tests for gateway/wake.py — background wake delivery.

Two strategies:
* push-capable adapters keep the synthetic MessageEvent / handle_message path;
* the stateless API server (supports_async_delivery=False) self-POSTs
  /v1/chat/completions with the RAW session id in X-Hermes-Session-Id, so the
  wake turn resumes the REAL session instead of a parallel invisible one
  keyed by build_session_key().
"""

import asyncio

import pytest

from gateway.config import Platform
from gateway.session import SessionSource
from gateway.wake import deliver_wake, adapter_supports_push


class PushAdapter:
    """Default adapter shape — no supports_async_delivery attribute."""

    def __init__(self):
        self.handled = []

    async def handle_message(self, event):
        self.handled.append(event)


class ApiServerLikeAdapter:
    supports_async_delivery = False

    def __init__(self, host="0.0.0.0", port=0, key="test-key", model="hermes"):
        self._host = host
        self._port = port
        self._api_key = key
        self._model_name = model

    async def handle_message(self, event):  # pragma: no cover — must NOT be hit
        raise AssertionError("non-push adapter must not receive handle_message wakes")


def _source():
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="chat-1",
        chat_type="group",
    )


def test_adapter_supports_push_default_true():
    assert adapter_supports_push(PushAdapter()) is True
    assert adapter_supports_push(ApiServerLikeAdapter()) is False


async def _serve(handler):
    """Spin an in-process aiohttp server on an ephemeral loopback port."""
    from aiohttp import web

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


def test_deliver_wake_non_push_self_posts_raw_session_id(monkeypatch):
    """The self-post carries the RAW session id header + bearer auth and a
    single user message with stream=false — the exact entry point real
    gateway turns use."""
    from aiohttp import web

    seen = {}

    async def handler(request):
        seen["session_id"] = request.headers.get("X-Hermes-Session-Id")
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = await request.json()
        return web.json_response({"choices": [{"message": {"content": "ok"}}]})

    async def run():
        runner, port = await _serve(handler)
        try:
            adapter = ApiServerLikeAdapter(host="0.0.0.0", port=port, key="sekrit")
            await deliver_wake(adapter, text="task done — wake", session_id="raw-sid-42")
        finally:
            await runner.cleanup()

    asyncio.run(run())
    assert seen["session_id"] == "raw-sid-42"
    assert seen["auth"] == "Bearer sekrit"
    assert seen["body"]["stream"] is False
    assert seen["body"]["messages"] == [
        {"role": "user", "content": "task done — wake"}
    ]


def test_deliver_wake_retries_429_then_succeeds(monkeypatch):
    """HTTP 429 (max_concurrent_runs cap) is transient — retried with backoff."""
    from aiohttp import web

    import gateway.wake as wake_mod

    monkeypatch.setattr(wake_mod, "_RETRY_DELAYS_SECONDS", (0.01, 0.01, 0.01))
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return web.json_response({"error": "busy"}, status=429)
        return web.json_response({"choices": []})

    async def run():
        runner, port = await _serve(handler)
        try:
            adapter = ApiServerLikeAdapter(port=port)
            await deliver_wake(adapter, text="x", session_id="sid")
        finally:
            await runner.cleanup()

    asyncio.run(run())
    assert calls["n"] == 2


def test_persist_delegation_delivery_appends_delivery_row(tmp_path):
    """#85957: the delegation completion lands in the session transcript as a
    display_kind=async_delegation_complete delivery row (real SessionDB), and
    NO self-post / agent turn is involved."""
    from pathlib import Path

    from gateway.wake import persist_delegation_delivery
    from hermes_state import SessionDB

    db = SessionDB(db_path=Path(tmp_path) / "state.db")
    sid = "raw-hq-sid"
    db.create_session(sid, source="api_server")
    db.append_message(sid, "user", content="please confirm before writing")
    db.append_message(sid, "assistant", content="awaiting confirmation",
                      finish_reason="stop")

    class DbAdapter(ApiServerLikeAdapter):
        def _ensure_session_db(self):
            return db

    evt = {
        "type": "async_delegation",
        "delegation_id": "deleg_x",
        "results": [{"status": "completed"}, {"status": "failed"}],
        "total_duration_seconds": 12.5,
    }
    asyncio.run(persist_delegation_delivery(
        DbAdapter(), text="[ASYNC DELEGATION BATCH COMPLETE — deleg_x]",
        session_id=sid, evt=evt,
    ))

    rows = db.get_messages(sid)
    assert len(rows) == 3
    delivery = rows[-1]
    assert delivery["role"] == "user"
    assert delivery["display_kind"] == "async_delegation_complete"
    meta = delivery["display_metadata"]
    assert meta["delegation_id"] == "deleg_x"
    assert meta["task_count"] == 2
    assert meta["failed_count"] == 1
    assert meta["duration_seconds"] == 12.5


def test_persist_delegation_delivery_raises_without_db():
    """DB unavailable must RAISE so the durable claim is released for retry."""
    from gateway.wake import persist_delegation_delivery

    class NoDbAdapter(ApiServerLikeAdapter):
        def _ensure_session_db(self):
            return None

    with pytest.raises(RuntimeError, match="SessionDB unavailable"):
        asyncio.run(persist_delegation_delivery(
            NoDbAdapter(), text="x", session_id="sid",
        ))


def test_persist_kanban_passive_delivery_writes_a_display_row_without_a_turn(tmp_path):
    """The desktop passive path records the Kanban final event as a ``display_kind`` transcript
    row (shown by the app without entering the dialog) and never queues a wake. This is the
    mechanism that keeps a completed card from running a turn in a live conversation."""
    from gateway.wake import KANBAN_PASSIVE_DISPLAY_KIND, persist_kanban_passive_delivery

    appended = {}

    class FakeStore:
        def append_to_transcript(self, session_id, message):
            appended["session_id"] = session_id
            appended["message"] = message

    class FakeRunner:
        session_store = FakeStore()

    asyncio.run(persist_kanban_passive_delivery(
        FakeRunner(), text="готово: отчёт собран", session_id="local-live-chat",
    ))
    assert appended["session_id"] == "local-live-chat"
    assert appended["message"]["content"] == "готово: отчёт собран"
    assert appended["message"]["display_kind"] == KANBAN_PASSIVE_DISPLAY_KIND
    # It is a PASSIVE display row: it must never look like a real user reply and never be a wake.
    assert appended["message"]["role"] == "user"
    assert appended["message"]["display_kind"] != "user"


def test_persist_kanban_passive_delivery_raises_without_session_or_store():
    """A missing target session or session store must RAISE so the claim is rewound, never
    silently counted as delivered (the delivery journal is the accounting)."""
    from gateway.wake import persist_kanban_passive_delivery
    import asyncio

    with pytest.raises(ValueError, match="session id required"):
        asyncio.run(persist_kanban_passive_delivery(SimpleRunnerStore(), text="x", session_id=""))


class SimpleRunnerStore:
    session_store = None


@pytest.mark.asyncio
async def test_kanban_passive_delivery_publishes_interim_to_an_open_viewer(tmp_path):
    """Requirement 1: with a live viewer on the session's stream, ``persist_kanban_passive_delivery``
    fans an ``message.interim`` frame (text + the row's message_uid) into the OPEN window without
    running an agent turn, after the durable write."""
    import queue as _queue
    from types import SimpleNamespace

    from gateway import run_api
    from gateway.session_authority import LiveSession, SessionAuthority
    from gateway.session_contract import SessionRef
    from gateway.session_controls import AuthorityConnection
    from gateway.wake import KANBAN_PASSIVE_DISPLAY_KIND, persist_kanban_passive_delivery
    from hermes_state import SessionDB
    from hermes_state_runtime import begin_runtime_epoch

    durable = []

    class RecordingStore:
        def append_to_transcript(self, session_id, message):
            durable.append((session_id, message))

    with SessionDB(db_path=tmp_path / 'state.db') as db:
        db.create_session('chat-key', source='test')
        epoch = begin_runtime_epoch(db, instance_id='owner')
        authority = SessionAuthority(SimpleNamespace(_draining=False), profile_id='owned',
                                    instance_id='owner', db=db, epoch=epoch)
        authority.sessions['chat-key'] = LiveSession(None, 'route')
        viewer = _queue.Queue()
        conn = AuthorityConnection(authority, SimpleNamespace(
            write=lambda f: (viewer.put(f), True)[1]), {'user_id': 'viewer-1'})
        await conn.resume(SessionRef('owned', 'chat-key'), {})

        runner = SimpleNamespace(session_store=RecordingStore(), session_authority=authority)
        original = getattr(run_api, '_ACTIVE_RUNNER', None)
        run_api._ACTIVE_RUNNER = runner
        try:
            await persist_kanban_passive_delivery(
                runner, text='готово: отчёт собран', session_id='chat-key',
            )
        finally:
            run_api._ACTIVE_RUNNER = original

        # The durable row landed first, carrying the correlation id.
        assert durable and durable[0][0] == 'chat-key'
        assert durable[0][1]['display_kind'] == KANBAN_PASSIVE_DISPLAY_KIND
        assert durable[0][1]['role'] == 'user'
        message_uid = durable[0][1]['display_metadata']['message_uid']
        assert message_uid and len(message_uid) == 32

        # The open viewer received the interim frame with text + the same id, within 2 s.
        frame = await asyncio.to_thread(viewer.get, True, 2.0)
        params = frame['params']
        assert params['type'] == 'message.interim'
        assert params['payload'] == {'text': 'готово: отчёт собран', 'message_uid': message_uid}
        # One publish -> one durable row, one frame: the fan-out inserted no second row.
        assert len(durable) == 1


@pytest.mark.asyncio
async def test_kanban_passive_delivery_closed_window_persists_and_replays_once(tmp_path):
    """Requirements 2 & 3: with NO open viewer the row is still written with no error, and the
    published frame lives in the session's replay exactly once (a viewer catches one copy; the
    durable row count by message_uid stays 1)."""
    from types import SimpleNamespace

    from gateway import run_api
    from gateway.session_authority import LiveSession, SessionAuthority
    from gateway.wake import persist_kanban_passive_delivery
    from hermes_state import SessionDB
    from hermes_state_runtime import begin_runtime_epoch

    durable = []

    class RecordingStore:
        def append_to_transcript(self, session_id, message):
            durable.append((session_id, message))

    with SessionDB(db_path=tmp_path / 'state.db') as db:
        db.create_session('chat-key', source='local')
        epoch = begin_runtime_epoch(db, instance_id='owner')
        authority = SessionAuthority(SimpleNamespace(_draining=False), profile_id='owned',
                                    instance_id='owner', db=db, epoch=epoch)
        authority.sessions['chat-key'] = LiveSession(None, 'route')
        live = authority.sessions['chat-key']
        # No viewer attached: the stream has no live subscriber. Persistence must still succeed,
        # with no error and no wake.
        runner = SimpleNamespace(session_store=RecordingStore(), session_authority=authority)
        original = getattr(run_api, '_ACTIVE_RUNNER', None)
        run_api._ACTIVE_RUNNER = runner
        try:
            await persist_kanban_passive_delivery(runner, text='итог', session_id='chat-key')
        finally:
            run_api._ACTIVE_RUNNER = original

        assert len(durable) == 1
        message_uid = durable[0][1]['display_metadata']['message_uid']

        # The replay ring holds the published frame exactly once; a viewer reads one copy.
        epoch_now, _seq = live.event_stream.watermark()
        replay = live.event_stream.since(epoch_now, 0)
        interim = [f for f in replay['events']
                  if f['type'] == 'message.interim'
                  and f['payload'].get('message_uid') == message_uid]
        assert len(interim) == 1
        assert interim[0]['payload']['text'] == 'итог'
        # Replay never re-inserts the durable row: the message_uid appears exactly once.
        assert durable[0][1]['display_metadata']['message_uid'] == message_uid
        assert len(durable) == 1



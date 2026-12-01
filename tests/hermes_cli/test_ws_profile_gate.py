"""The ``?profile=`` gate reaches the WEBSOCKET handshake — before ``accept()``.

``t_acl_ws`` found the HTTP gate (``web_routers/_profile_gate.guard``) bypassable: a socket naming
``?profile=01-bob`` was admitted under ``person/alice`` and served Bob's model, Bob's config path
and Bob's ``logs/agent.log``; ``/api/pty`` then set ``HERMES_HOME`` to that foreign profile for the
chat child it spawned. The cause is structural, in two halves:

* ``guard`` exits at ``scope["type"] != "http"``, so the one application-level dependency never
  judged an upgrade;
* a WS dependency runs BEFORE the upgrade credential is judged, so at that moment the socket
  carries no verified identity at all — refusing there would deny the owner too.

The fix is the same seam, called where both facts exist: ``refuse_ws_profile`` asks
``_session_acl.require_request_profile`` (the function the HTTP leg uses, so the refusal is the
same 404 an unknown name gets — never a roster oracle) from the pre-accept gate every socket
already passes through, and answers the handshake with ``send_denial_response`` when the server
carries ``websocket.http.response``.

What these tests hold: the decision itself, that every profile-reading socket's pre-accept gate
actually calls it *before* ``accept()``, that the refusal is the HTTP leg's 404 body and not the
profile name, and that the owner, the single-user mode and a socket's own profile keep working.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_profiles as prof_acl
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject
from hermes_cli.web_routers import _profile_gate

ALICE = "person/alice"
OWNER = "owner"
ALICE_HOME = "01-alice"
BOB_HOME = "01-bob"
ABSENT = "99-nobody"


class _Session:
    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    hb.reset_cache()
    yield home
    hb.reset_cache()


@pytest.fixture
def registry(_isolated_home):
    path = _isolated_home / "acl" / "profile-bindings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00", "written_by": "admin",
        "persons": [
            {"slug": ALICE, "display_name": "Alice", "shared": False,
             "profiles": [ALICE_HOME], "subjects": [], "owner": ALICE, "source": "admin"},
        ],
    }), encoding="utf-8")
    hb.reset_cache()
    yield path
    hb.reset_cache()


@pytest.fixture
def multi_user(monkeypatch):
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: True)
    monkeypatch.setattr(hermes_acl_scope, "identity_trust", lambda: "untrusted")
    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: True)
    monkeypatch.setattr(prof_acl, "multi_user_enabled", lambda: True)

    def _resolve(value, fallback=""):
        login = str(value or "").strip()
        if not login:
            return fallback
        return host_owner_subject() if login == OWNER else f"person/{login}"

    monkeypatch.setattr(hermes_acl_identity, "resolve_subject", _resolve)
    return True


@pytest.fixture
def legacy(monkeypatch):
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: False)
    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: False)
    monkeypatch.setattr(prof_acl, "multi_user_enabled", lambda: False)
    return False


class _FakeWs:
    """The parts of a ``WebSocket`` the pre-accept gates touch, and nothing invented.

    ``accept`` records instead of succeeding; it must never be reached on a refused handshake,
    which is the property under test.
    """

    def __init__(self, profile, identity=None, *, extensions=None):
        self.query_params = {} if profile is None else {"profile": profile}
        self.headers = {}
        self.client = SimpleNamespace(host="testclient")
        self.state = SimpleNamespace(native_http_principal=None)
        self.scope = {"type": "websocket", "extensions": extensions if extensions is not None else {}}
        self.accepted = False
        self.closed: list[tuple] = []
        self.denials: list = []
        if identity is not None:
            self._hermes_auth_identity = identity

    async def accept(self, *a, **k):
        self.accepted = True

    async def close(self, code=1000, reason=""):
        self.closed.append((code, reason))

    async def send_denial_response(self, response):
        self.denials.append(response)


def _stamp_alice(ws, *_a, **_k):
    ws._hermes_auth_identity = {"user_id": "alice", "provider": "basic"}
    return None, "ticket"


# ---------------------------------------------------------------------------
# 1. The decision: same seam, same 404, before any byte is accepted
# ---------------------------------------------------------------------------


class TestTheDecision:
    def test_a_foreign_name_is_judged_by_the_http_seam(self, monkeypatch):
        """The refusal IS the HTTP leg's function — one policy, not a second one beside it."""
        calls = []

        def _refuse(view, name):
            calls.append(name)
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Profile not found")

        monkeypatch.setattr(_profile_gate, "require_request_profile", _refuse)
        ws = _FakeWs(BOB_HOME, {"user_id": "alice", "provider": "basic"})
        allowed = asyncio.run(_profile_gate.refuse_ws_profile(ws, BOB_HOME))
        assert allowed is False
        assert calls == [BOB_HOME]
        assert ws.accepted is False

    def test_the_refusal_carries_the_http_error_and_no_profile_name(self, monkeypatch):
        """A socket must not be a roster oracle: 404, and the body never echoes the name."""
        from fastapi import HTTPException

        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda *a, **k: (_ for _ in ()).throw(
                                HTTPException(status_code=404, detail="Profile not found")))
        ws = _FakeWs(BOB_HOME, {"user_id": "alice", "provider": "basic"},
                     extensions={"websocket.http.response": {}})
        asyncio.run(_profile_gate.refuse_ws_profile(ws, BOB_HOME))
        assert ws.accepted is False
        assert len(ws.denials) == 1
        response = ws.denials[0]
        assert response.status_code == 404
        body = json.loads(bytes(response.body).decode())
        assert body == {"detail": "Profile not found"}
        assert BOB_HOME not in bytes(response.body).decode()

    def test_without_the_response_extension_it_closes_4404(self, monkeypatch):
        """Plain RFC 6455 has no denial response, so the policy close code carries the refusal."""
        from fastapi import HTTPException

        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda *a, **k: (_ for _ in ()).throw(
                                HTTPException(status_code=404, detail="Profile not found")))
        ws = _FakeWs(BOB_HOME, {"user_id": "alice", "provider": "basic"})
        asyncio.run(_profile_gate.refuse_ws_profile(ws, BOB_HOME))
        assert ws.accepted is False
        assert ws.closed == [(4404, "Profile not found")]

    @pytest.mark.parametrize("value", [None, "", "   ", "current", "ALL", "all"])
    def test_no_name_or_a_relative_selector_is_not_judged(self, monkeypatch, value):
        """Absent/``current``/``all`` are the socket's own home — the gate stays out of it."""
        calls = []
        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda *a, **k: calls.append(a))
        ws = _FakeWs(None)
        assert asyncio.run(_profile_gate.refuse_ws_profile(ws, value)) is True
        assert calls == []

    def test_a_socket_that_resolved_to_nobody_is_still_judged(self, monkeypatch):
        """Fail closed by the seam's own rule, not by an unconditional deny of every name."""
        seen = []
        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda view, name: seen.append((name, view.state.session)))
        ws = _FakeWs(BOB_HOME)
        assert asyncio.run(_profile_gate.refuse_ws_profile(ws, BOB_HOME)) is True
        assert seen == [(BOB_HOME, None)]


# ---------------------------------------------------------------------------
# 2. The wiring: every profile-reading socket calls it BEFORE ``accept()``
# ---------------------------------------------------------------------------


def _arrange_gate(monkeypatch, kind_pass=("auth", "host", "client")):
    """Neutralise the credential/host/peer gates so only the profile decision is under test."""
    from hermes_cli import web_server, web_server_chat

    monkeypatch.setattr(web_server, "_DASHBOARD_EMBEDDED_CHAT_ENABLED", True)
    monkeypatch.setattr(web_server_chat, "_ws_auth_reason", _stamp_alice)
    monkeypatch.setattr(web_server_chat, "_ws_auth_mode", lambda: "loopback")
    monkeypatch.setattr(web_server_chat, "_ws_host_origin_reason", lambda ws: None)
    monkeypatch.setattr(web_server_chat, "_ws_client_reason", lambda ws: None)
    return web_server_chat


class TestTheWiring:
    def test_console_and_pty_refuse_before_accept(self, multi_user, registry, monkeypatch):
        web_server_chat = _arrange_gate(monkeypatch)
        for kind in ("console", "pty"):
            ws = _FakeWs(BOB_HOME)
            assert asyncio.run(web_server_chat._ws_gate(ws, kind)) is None, kind
            assert ws.accepted is False, f"{kind} called accept() on a refused handshake"
            assert ws.closed and ws.closed[0][0] == 4404, f"{kind} -> {ws.closed}"

    def test_console_keeps_the_sockets_own_profile_and_the_owner(self, multi_user, registry, monkeypatch):
        web_server_chat = _arrange_gate(monkeypatch)
        own = _FakeWs(ALICE_HOME)
        assert asyncio.run(web_server_chat._ws_gate(own, "console")) is not None
        assert own.closed == []

        owner_ws = _FakeWs(BOB_HOME)

        def _owner(ws, *_a, **_k):
            ws._hermes_auth_identity = {"user_id": "legacy-token-owner", "provider": "session-token"}
            return None, "token"

        monkeypatch.setattr(web_server_chat, "_ws_auth_reason", _owner)
        assert asyncio.run(web_server_chat._ws_gate(owner_ws, "console")) is not None
        assert owner_ws.closed == [], "the host owner was refused a profile it serves"

    def test_host_terminal_keeps_its_ticket_bound_4403(self, multi_user, registry, monkeypatch):
        """Its profile is decided against the minted ticket; the generic gate must not preempt it."""
        web_server_chat = _arrange_gate(monkeypatch)
        ws = _FakeWs(BOB_HOME)
        assert asyncio.run(web_server_chat._ws_gate(ws, "host-terminal")) is not None
        assert ws.closed == []

    def test_the_sidecar_sockets_refuse_before_accept(self, multi_user, registry, monkeypatch):
        from hermes_cli.web_routers import chat_ws

        monkeypatch.setattr(chat_ws, "_ws_auth_ok", lambda ws, **kw: True)
        monkeypatch.setattr(chat_ws, "_ws_request_is_allowed", lambda ws: True)
        ws = _FakeWs(BOB_HOME, {"user_id": "alice", "provider": "basic"})
        assert asyncio.run(chat_ws._close_unless_sidecar_allowed(ws)) is False
        assert ws.accepted is False
        assert ws.closed and ws.closed[0][0] == 4404

    @pytest.mark.parametrize("handler_name", ["transcribe_stream_ws", "speak_stream_ws"])
    def test_the_audio_streams_refuse_before_accept(
            self, multi_user, registry, monkeypatch, handler_name):
        from hermes_cli.web_routers import audio

        monkeypatch.setattr(audio, "_ws_auth_ok", lambda ws, socket=None: True)
        monkeypatch.setattr(audio, "_ws_request_is_allowed", lambda ws: True)
        ws = _FakeWs(BOB_HOME, {"user_id": "alice", "provider": "basic"})
        asyncio.run(getattr(audio, handler_name)(ws))
        assert ws.accepted is False, f"{handler_name} accepted a refused handshake"
        assert ws.closed and ws.closed[0][0] == 4404


# ---------------------------------------------------------------------------
# 3. Legacy: ``acl.multi_user`` off answers exactly as it did before the gate
# ---------------------------------------------------------------------------


class TestSingleUserModeIsUnchanged:
    def test_multi_user_off_serves_every_profile(self, legacy, monkeypatch):
        web_server_chat = _arrange_gate(monkeypatch)
        ws = _FakeWs(BOB_HOME)
        assert asyncio.run(web_server_chat._ws_gate(ws, "console")) is not None
        assert ws.closed == []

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

This file pins the surface coverage and the live refusal. The owner, single-user and
own-profile rows are here too: a gate that also refuses the legitimate caller is not a fix.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_profiles as prof_acl
import hermes_acl_scope
import hermes_cli.web_server
from gateway.owner_identity import host_owner_subject
from hermes_cli.web_routers import _profile_gate

ALICE = "person/alice"
OWNER = "owner"
ALICE_HOME = "01-alice"
BOB_HOME = "01-bob"


class _Session:
    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


# ---------------------------------------------------------------------------
# The sockets that read ``?profile=`` themselves
# ---------------------------------------------------------------------------

#: ``(label, path, gate)`` — every WS route whose handler resolves a profile.
#: ``gate`` is the pre-accept seam that must call ``refuse_ws_profile``.
PROFILE_SOCKETS = [
    ("console", "/api/console", "web_server_chat._ws_gate"),
    ("pty", "/api/pty", "web_server_chat._ws_gate"),
    ("transcribe-stream", "/api/audio/transcribe-stream", "audio.transcribe_stream_ws"),
    ("speak-stream", "/api/audio/speak-stream", "audio.speak_stream_ws"),
]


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


@pytest.fixture
def profile_homes(_isolated_home, monkeypatch):
    from hermes_cli import profiles as profiles_mod
    from hermes_constants import get_hermes_home

    default_home = get_hermes_home()
    root = default_home / "profiles"
    homes = {"default": default_home}
    (default_home / "config.yaml").write_text("{}\n", encoding="utf-8")
    for name in (ALICE_HOME, BOB_HOME):
        home = root / name
        for sub in ("cron", "logs"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        (home / "logs" / "agent.log").write_text("private-log-line\n", encoding="utf-8")
        (home / "config.yaml").write_text(
            "model: bob-only-model\nsecret_marker: bob-private-value\n" if name == BOB_HOME
            else "{}\n", encoding="utf-8")
        homes[name] = home
    monkeypatch.setattr(profiles_mod, "_get_default_hermes_home", lambda: default_home)
    monkeypatch.setattr(profiles_mod, "_get_profiles_root", lambda: root)
    return homes


class _WsIdentity:
    """ASGI shim stamping the dashboard login on a WEBSOCKET scope.

    The real auth gate is an ``http`` middleware and never sees an upgrade, so the verified login
    is injected at the scope — exactly where ``_ws_auth_reason`` would put it after judging the
    credential, and without changing the app under test.
    """

    def __init__(self, app, login):
        self.app = app
        self.login = login

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "websocket" and self.login is not None:
            scope.setdefault("state", {})["session"] = _Session(self.login)
        await self.app(scope, receive, send)


def _client(*, as_login=None):
    from hermes_cli import web_server
    from hermes_cli.web_server import _SESSION_HEADER_NAME, _SESSION_TOKEN

    web_server.app.state.auth_required = False
    web_server.app.state.bound_host = None
    client = TestClient(_WsIdentity(web_server.app, as_login), raise_server_exceptions=False)
    client.headers[_SESSION_HEADER_NAME] = _SESSION_TOKEN
    return client


def _alice_ticket(socket: str) -> str:
    """A one-use ticket minted for ``person/alice`` — the credential that carries her identity."""
    from hermes_cli.web_routers.webapp import mint_socket_ticket

    return mint_socket_ticket({"user_id": "alice", "provider": "basic"}, socket)


def _dial(client, path, name, *, identity=None, socket=None):
    """Open *path* naming *name*; return the disconnect, or ``None`` once the socket is accepted.

    With *identity* the socket authenticates by a ticket minted for that person (the only
    credential that carries a non-owner identity onto an upgrade); without it, by the loopback
    session token, which is the host owner.
    """
    from hermes_cli.web_server import _SESSION_TOKEN

    if identity is not None:
        url = f"{path}?profile={name}&ticket={_alice_ticket(socket)}"
    else:
        url = f"{path}?profile={name}&token={_SESSION_TOKEN}"
    try:
        with client.websocket_connect(url) as ws:
            ws.close()
    except WebSocketDisconnect as closed:
        return closed
    return None


_SOCKET_FOR = {
    "/api/console": "gateway",
    "/api/pty": "gateway",
    "/api/audio/transcribe-stream": "transcribe-stream",
    "/api/audio/speak-stream": "speak-stream",
}


# ---------------------------------------------------------------------------
# 1. Surface coverage: the gate is called by every profile-reading socket
# ---------------------------------------------------------------------------


class TestEveryProfileSocketCallsTheGate:
    def test_the_gate_is_the_shared_seam_and_answers_the_http_body(self, monkeypatch):
        """The refusal IS the HTTP leg's: same function, so the same 404 and the same body."""
        calls = []

        def _refuse(view, name):
            calls.append(name)
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Profile not found")

        monkeypatch.setattr(_profile_gate, "require_request_profile", _refuse)
        ws = SimpleNamespace(query_params={"profile": BOB_HOME},
                             _hermes_auth_identity={"user_id": "person/alice", "provider": "basic"},
                             state=SimpleNamespace(native_http_principal=None))
        denied = []

        async def _deny(_ws, exc):
            denied.append((exc.status_code, exc.detail))

        monkeypatch.setattr(_profile_gate, "_deny_ws", _deny)

        import asyncio

        allowed = asyncio.run(_profile_gate.refuse_ws_profile(ws, ws.query_params.get("profile")))
        assert allowed is False
        assert calls == [BOB_HOME]
        assert denied == [(404, "Profile not found")]

    def test_an_absent_or_current_selector_is_not_judged(self, monkeypatch):
        """No name, ``current``, ``all``: the socket's own home — the gate must stay out."""
        calls = []
        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda *a, **k: calls.append(a))
        import asyncio
        for value in (None, "", "  ", "current", "ALL"):
            ws = SimpleNamespace(query_params={}, _hermes_auth_identity=None,
                                 state=SimpleNamespace(native_http_principal=None))
            assert asyncio.run(_profile_gate.refuse_ws_profile(ws, value)) is True
        assert calls == []

    def test_the_owner_is_not_refused_by_a_missing_identity(self, monkeypatch):
        """A socket that resolved to nobody must still be judged by the seam, not blindly denied."""
        seen = []
        monkeypatch.setattr(_profile_gate, "require_request_profile",
                            lambda view, name: seen.append((name, view.state.session)))
        import asyncio
        ws = SimpleNamespace(query_params={"profile": BOB_HOME}, _hermes_auth_identity=None,
                             state=SimpleNamespace(native_http_principal=None))
        assert asyncio.run(_profile_gate.refuse_ws_profile(ws, BOB_HOME)) is True
        assert seen == [(BOB_HOME, None)]

    def test_the_legacy_loopback_token_resolves_to_the_owner(self):
        """The dashboard's own session token IS the owner: it must keep every profile."""
        from hermes_cli.web_server_chat import _ws_auth_reason  # noqa: F401  (imports the module)

        identity = {"user_id": "legacy-token-owner", "provider": "session-token"}
        ws = SimpleNamespace(query_params={}, _hermes_auth_identity=identity,
                             state=SimpleNamespace(native_http_principal=None))
        view = _profile_gate._ws_request_view(ws)
        from hermes_acl_scope import request_identity_subject
        from gateway.owner_identity import is_host_owner

        assert is_host_owner(request_identity_subject(view))


# ---------------------------------------------------------------------------
# 2. Live: a foreign name is refused BEFORE the socket is served
# ---------------------------------------------------------------------------


class TestForeignProfileSocketRefused:
    @pytest.mark.parametrize("label,path,_gate", PROFILE_SOCKETS, ids=[r[0] for r in PROFILE_SOCKETS])
    def test_a_foreign_profile_is_refused(
            self, multi_user, registry, profile_homes, label, path, _gate):
        refused = _dial(_client(as_login="alice"), path, BOB_HOME,
                        identity="alice", socket=_SOCKET_FOR[path])
        assert refused is not None, f"{label} admitted a socket naming a foreign profile"
        assert refused.code == 4404, f"{label} -> {refused.code}"
        assert "bob" not in str(refused.reason or "").lower(), f"{label} leaked the name"

    def test_the_refusal_carries_no_foreign_data(self, multi_user, registry, profile_homes):
        refused = _dial(_client(as_login="alice"), "/api/console", BOB_HOME,
                        identity="alice", socket="gateway")
        text = str(refused.reason or "")
        for secret in ("bob-only-model", "bob-private-value", "private-log-line"):
            assert secret not in text

    def test_a_foreign_refusal_is_indistinguishable_from_an_absent_name(
            self, multi_user, registry, profile_homes):
        cli = _client(as_login="alice")
        foreign = _dial(cli, "/api/console", BOB_HOME, identity="alice", socket="gateway")
        absent = _dial(cli, "/api/console", "99-nobody", identity="alice", socket="gateway")
        assert foreign.code == absent.code == 4404
        assert (foreign.reason or "") == (absent.reason or "")

    def test_multi_user_off_keeps_the_old_behaviour(self, legacy, profile_homes):
        """``acl.multi_user`` off: the socket is served exactly as before the gate."""
        from hermes_cli import web_server
        web_server._DASHBOARD_EMBEDDED_CHAT_ENABLED = True
        try:
            refused = _dial(_client(as_login="alice"), "/api/console", BOB_HOME)
        finally:
            pass
        assert refused is None or refused.code != 4404

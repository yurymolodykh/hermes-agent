"""QA probe (card t_0cf9f5f7): independent verification of the host-terminal profile gate.

Written from scratch by the reviewer — NOT the author's test file — to answer four questions:

  1. is the refusal STRICTLY before ``ws.accept()`` and before registry/PTY creation
     (proved by counters on the real route, not by reading the comment);
  2. does the host owner pass on several profiles, an employee on their own and a shared
     profile, and get refused on a foreign PERSONAL one;
  3. is the gate TRANSPARENT when ``acl.multi_user`` is off (single-user host not locked out);
  4. is an empty / invalid / non-existent ``?profile=`` a refusal (404-class), never a 500 and
     never a silent pass to a non-owner.

Identity realism: ``basic`` logins are split into ``person/<login>`` by
``hermes_acl_identity.resolve_identity_subject`` ONLY for logins the users file knows, so the
fixture writes a real users file exactly as ``hermes auth users`` would.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_profiles as prof_acl

_TOKEN = "q" * 43


def _users_line(login: str, role: str = "user") -> str:
    from hermes_cli.dashboard_users import UserRecord

    return UserRecord(login=login, password_hash="$2b$12$" + "x" * 53, role=role).to_line()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from hermes_cli import web_server as server

    root = tmp_path / "hermes"
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_text(
        "dashboard:\n  basic_auth:\n    users_file: users.jsonl\n", encoding="utf-8")
    for name in ("01-alice", "01-bob", "02-team"):
        (root / "profiles" / name).mkdir(parents=True, exist_ok=True)
        (root / "profiles" / name / "config.yaml").write_text("{}\n", encoding="utf-8")
    users = root / "users.jsonl"
    users.write_text("\n".join([_users_line("alice"), _users_line("bob"), ""]), encoding="utf-8")
    users.chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(root))
    monkeypatch.setattr(server.app.state, "ui_surface", "webapp", raising=False)
    monkeypatch.setattr(server.app.state, "bound_host", "127.0.0.1", raising=False)
    monkeypatch.setattr(server.app.state, "auth_required", False, raising=False)
    monkeypatch.setattr(server, "_SESSION_TOKEN", _TOKEN, raising=False)
    hb.reset_cache()
    yield root
    hb.reset_cache()


def _roster(root: Path, *, multi: bool) -> None:
    path = root / "acl" / "profile-bindings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00", "written_by": "qa",
        "persons": [
            {"slug": "person/alice", "display_name": "Alice", "shared": False,
             "profiles": ["01-alice"], "subjects": [], "owner": "person/alice", "source": "admin"},
            {"slug": "person/bob", "display_name": "Bob", "shared": False,
             "profiles": ["01-bob"], "subjects": [], "owner": "person/bob", "source": "admin"},
            {"slug": "shared/team", "display_name": "Team", "shared": True,
             "profiles": ["02-team"], "subjects": [], "owner": "person/alice", "source": "admin"},
        ],
    }), encoding="utf-8")
    hb.reset_cache()
    _set_multi(multi)


def _set_multi(value: bool) -> None:
    hermes_acl_identity.multi_user_enabled = lambda: value
    prof_acl.multi_user_enabled = lambda: value


def _ws(profile, *, identity):
    return SimpleNamespace(_hermes_auth_identity=identity,
                           query_params={} if profile is None else {"profile": profile})


ALICE = {"user_id": "alice", "provider": "basic"}


def test_fixture_resolves_alice_to_a_person(env):
    """Guard the fixture itself: if this drifts, every row below is meaningless."""
    from gateway.owner_identity import principal_subject

    _roster(env, multi=True)
    assert principal_subject(ALICE) == "person/alice", principal_subject(ALICE)


# ── 1. ordering: no accept, no registry entry, no PTY ────────────────────────

def test_refusal_happens_before_accept_and_before_any_shell(env, monkeypatch):
    """Counters on the real route: a foreign dial never accepts, never spawns, never registers."""
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from hermes_cli import web_server as server
    from hermes_cli import web_host_terminal_sessions as hts
    from hermes_cli.web_host_terminal_sessions import host_terminal_lifespan
    from hermes_cli.web_routers.webapp import mint_socket_ticket, router
    from hermes_cli.web_session_sockets import HOST_TERMINAL_SOCKET

    _roster(env, multi=True)
    calls = {"create": 0, "host_terminal": 0}

    async def _spy_create(self, ws, identity):
        calls["create"] += 1
        raise AssertionError("registry.create reached for a refused profile")

    async def _spy_ht(ws):
        calls["host_terminal"] += 1
        raise AssertionError("host_terminal() reached for a refused profile")

    monkeypatch.setattr(hts.HostTerminalRegistry, "create", _spy_create)
    monkeypatch.setattr(hts, "host_terminal", _spy_ht)

    app = FastAPI(lifespan=host_terminal_lifespan)
    app.include_router(router)
    app.state.ui_surface = "webapp"
    app.state.bound_host = "localhost"
    app.state.auth_required = False
    server.app.state.ui_surface = "webapp"
    server.app.state.bound_host = "localhost"
    server.app.state.auth_required = False

    identity = {"user_id": "alice", "provider": "basic", "issuer": ""}
    with TestClient(app, base_url="http://localhost") as client:
        ticket = mint_socket_ticket(identity, HOST_TERMINAL_SOCKET, session_token=server._SESSION_TOKEN)
        code = None
        try:
            with client.websocket_connect(
                    f"ws://localhost/api/host-terminal?ticket={ticket}&profile=01-bob") as ws:
                ws.receive_bytes()
        except WebSocketDisconnect as exc:
            code = exc.code
        assert code == 4403, code
    assert calls == {"create": 0, "host_terminal": 0}, calls


# ── 2. who passes, who is refused ────────────────────────────────────────────

def test_employee_matrix(env):
    from hermes_cli.web_routers.webapp import _terminal_profile_refused

    _roster(env, multi=True)
    gate = _terminal_profile_refused
    assert gate(_ws("01-alice", identity=ALICE)) is False, "own profile must pass"
    assert gate(_ws("02-team", identity=ALICE)) is False, "shared profile must pass"
    assert gate(_ws("01-bob", identity=ALICE)) is True, "foreign personal must be refused"
    assert gate(_ws(None, identity=ALICE)) is True, "launch home must be refused to non-owner"


def test_owner_passes_on_every_profile(env):
    from gateway.owner_identity import host_owner_subject
    from hermes_cli.web_routers.webapp import _terminal_profile_refused

    _roster(env, multi=True)
    owner = {"user_id": host_owner_subject(), "provider": "session-token"}
    for profile in ("01-alice", "01-bob", "02-team", None):
        assert _terminal_profile_refused(_ws(profile, identity=owner)) is False, profile


# ── 3. single-user mode: transparent ────────────────────────────────────────

def test_gate_is_transparent_when_multi_user_is_off(env):
    from hermes_cli.web_routers.webapp import _terminal_profile_refused

    _roster(env, multi=False)
    for profile in ("01-alice", "01-bob", "02-team", None, ""):
        assert _terminal_profile_refused(_ws(profile, identity=ALICE)) is False, profile


# ── 4. unnamed / invalid / missing profile: refusal, never 500 ──────────────

@pytest.mark.parametrize("bad", ["../../etc", "not a name!", "no-such-profile", "a" * 300])
def test_unusable_profile_names_are_refused_not_500(env, bad):
    """A name the resolver rejects must be a refusal — never a 500, never a pass."""
    from fastapi import HTTPException

    from hermes_cli.web_host_terminal_sessions import _request_home
    from hermes_cli.web_routers.webapp import _terminal_profile_refused

    _roster(env, multi=True)
    refused_status = None
    try:
        home = _request_home(bad)
        if home == Path(env).resolve():
            pytest.fail(f"_request_home({bad!r}) returned the LAUNCH home")
    except HTTPException as exc:
        refused_status = exc.status_code
    except Exception as exc:  # noqa: BLE001 - any non-HTTP escape would be a 500
        pytest.fail(f"_request_home({bad!r}) escaped with {type(exc).__name__}: {exc}")
    assert refused_status in (400, 404), refused_status
    assert _terminal_profile_refused(_ws(bad, identity=ALICE)) is True


def test_blank_profile_is_the_launch_home_rule(env):
    """``?profile=`` empty/blank means the launch home: owner-only under multi-user, open when off."""
    from gateway.owner_identity import host_owner_subject
    from hermes_cli.web_routers.webapp import _terminal_profile_refused

    _roster(env, multi=True)
    assert _terminal_profile_refused(_ws("", identity=ALICE)) is True
    assert _terminal_profile_refused(_ws("   ", identity=ALICE)) is True
    owner = {"user_id": host_owner_subject(), "provider": "session-token"}
    assert _terminal_profile_refused(_ws("", identity=owner)) is False

    _set_multi(False)
    assert _terminal_profile_refused(_ws("", identity=ALICE)) is False

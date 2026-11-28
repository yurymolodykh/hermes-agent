"""An unreadable identity store is an OUTAGE (503 + retry), never an expired session (401).

On 2026-11-28 the gateway answered 401 ``invalid_or_expired_session`` for 218 requests while the
server was healthy: ``dashboard-users.jsonl`` was mode 0644, ``UsersFilePermissionError`` made
``hermes_acl_identity.credential_valid`` fail closed, ``basic``'s ``verify_session`` returned
``None``, and the gate reported that as "your session lapsed" — so a client with a perfectly good
session was sent to the login page.

These tests pin the split: the same credential with a broken users file must produce a 5xx that
carries ``{"error": "identity_store_unavailable"}``; a readable file that merely lacks the record
must stay an ordinary rejection (401), i.e. the fix does not swallow genuine refusals.
"""
from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from hermes_cli import dashboard_users as users_mod
from hermes_cli import web_server
from hermes_cli.dashboard_auth import clear_providers, register_provider
from hermes_cli.dashboard_auth.base import IdentityStoreUnavailable, ProviderError
from hermes_cli.dashboard_auth.cookies import SESSION_AT_COOKIE
from hermes_cli.dashboard_auth.request_utils import (
    IDENTITY_STORE_UNAVAILABLE,
    provider_outage_response,
    unreachable_response,
)

SECRET = b"test-secret-not-for-production"


def _record(login: str = "ann", gen: int = 1, *, disabled: bool = False) -> str:
    return json.dumps({
        "login": login, "display_name": "Ann", "password_hash": "scrypt$1$1$1$x$y",
        "role": "user", "aliases": [], "telegram_id": "", "disabled": disabled,
        "gen": gen, "created_at": "",
    }, ensure_ascii=False)


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    """A multi-user install whose users file is *tmp_path*/dashboard-users.jsonl.

    ``hermes_acl_identity`` resolves the store from config, so the two functions that read it are
    patched: ``multi_user_enabled`` (the flag the layer sits behind) and ``users_store`` (the
    file it consults). Yields ``(path, write)``.
    """
    path = tmp_path / "dashboard-users.jsonl"
    store = users_mod.UserStore(path)
    import hermes_acl_identity

    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: True)
    monkeypatch.setattr(hermes_acl_identity, "users_store", lambda: store)

    def write(text: str, mode: int = 0o600) -> None:
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)

    yield path, write


@pytest.fixture
def provider(users_file):
    from plugins.dashboard_auth.basic import BasicAuthProvider

    prov = BasicAuthProvider(username="ann", password_hash="scrypt$16384$8$1$c2FsdA==$aGFzaA==",
                             secret=SECRET, ttl_seconds=3600)
    return prov


# ── provider level: raise, do not reject ────────────────────────────────


def test_broken_users_file_raises_identity_store_unavailable(provider, users_file):
    """verify_session must RAISE (-> 503), not return None (-> 401)."""
    _path, write = users_file
    write(_record(), mode=0o644)  # group/world readable: check_permissions refuses it
    token = provider._mint_session("ann", from_file=True, generation=1).access_token

    with pytest.raises(IdentityStoreUnavailable):
        provider.verify_session(access_token=token)


def test_broken_users_file_does_not_read_as_revoked(provider, users_file):
    """credential_status says ``unavailable`` — "revoked" would clear the cookies."""
    _path, write = users_file
    write(_record(), mode=0o644)
    token = provider._mint_session("ann", from_file=True, generation=1).access_token

    status, detail = provider.credential_status(token)

    assert status == "unavailable"
    assert "users_file" in detail


def test_missing_record_is_still_a_plain_rejection(provider, users_file):
    """A readable file that no longer holds the record stays an ordinary refusal."""
    _path, write = users_file
    write(_record("bob"), mode=0o600)
    token = provider._mint_session("ann", from_file=True, generation=1).access_token

    assert provider.verify_session(access_token=token) is None


def test_disabled_account_is_still_a_plain_rejection(provider, users_file):
    _path, write = users_file
    write(_record("ann", disabled=True), mode=0o600)
    token = provider._mint_session("ann", from_file=True, generation=1).access_token

    assert provider.verify_session(access_token=token) is None


def test_refresh_with_broken_store_raises_instead_of_expiring(provider, users_file):
    _path, write = users_file
    write(_record(), mode=0o644)
    session = provider._mint_session("ann", from_file=True, generation=1)

    with pytest.raises(IdentityStoreUnavailable):
        provider.refresh_session(refresh_token=session.refresh_token)


# ── HTTP shape of the 503 ───────────────────────────────────────────────


def test_outage_response_names_the_identity_store():
    response = provider_outage_response(IdentityStoreUnavailable("basic"))

    assert response.status_code == 503
    body = json.loads(response.body)
    assert body["error"] == IDENTITY_STORE_UNAVAILABLE
    assert "unavailable" in body["detail"].lower()


def test_plain_provider_outage_keeps_no_error_code():
    response = provider_outage_response(ProviderError("nous"))

    assert response.status_code == 503
    assert "error" not in json.loads(response.body)


def test_unreachable_response_carries_a_machine_readable_error_when_asked():
    response = unreachable_response("basic", error=IDENTITY_STORE_UNAVAILABLE, detail="x")
    body = json.loads(response.body)

    assert response.status_code == 503
    assert body["error"] == IDENTITY_STORE_UNAVAILABLE


# ── end to end through the gated app ───────────────────────────────────


@pytest.fixture
def gated_client(provider):
    clear_providers()
    register_provider(provider)
    prev = (getattr(web_server.app.state, "bound_host", None),
            getattr(web_server.app.state, "bound_port", None),
            getattr(web_server.app.state, "auth_required", None))
    web_server.app.state.bound_host = "fly-app.fly.dev"
    web_server.app.state.bound_port = 443
    web_server.app.state.auth_required = True
    yield TestClient(web_server.app, base_url="https://fly-app.fly.dev")
    clear_providers()
    (web_server.app.state.bound_host, web_server.app.state.bound_port,
     web_server.app.state.auth_required) = prev


def test_gated_request_with_broken_store_answers_503_not_401(gated_client, provider, users_file):
    """The regression: a healthy server with an unreadable file must not say "session expired"."""
    _path, write = users_file
    write(_record(), mode=0o644)
    token = provider._mint_session("ann", from_file=True, generation=1).access_token
    gated_client.cookies.set(SESSION_AT_COOKIE, token)

    r = gated_client.get("/api/auth/me")

    assert r.status_code == 503, r.text
    assert r.json().get("error") == IDENTITY_STORE_UNAVAILABLE
    assert "login_url" not in r.json()

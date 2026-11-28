"""An unreadable identity store is an OUTAGE (503 + retry), never an expired session (401).

The gateway answered 401 ``invalid_or_expired_session`` for 218 requests on 2026-11-28 while the
server was healthy: ``dashboard-users.jsonl`` was mode 0644, ``UsersFilePermissionError`` made
``hermes_acl_identity.credential_valid`` fail closed, ``basic``'s ``verify_session`` returned
``None``, and the gate reported that as "your session lapsed" — a client then sends a perfectly
valid user to the login page.

These tests pin the split: the same credential, with a broken users file, must produce a 5xx
carrying ``{"error": "identity_store_unavailable"}``; with a users file that merely lacks the
record it must still be an ordinary revocation/expiry (401), i.e. the fix does not swallow
genuine rejections.
"""
from __future__ import annotations

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from hermes_cli import web_server
from hermes_cli.dashboard_auth import clear_providers, register_provider
from hermes_cli.dashboard_auth.base import IdentityStoreUnavailable
from hermes_cli.dashboard_auth.cookies import SESSION_AT_COOKIE
from hermes_cli.dashboard_auth.request_utils import (
    IDENTITY_STORE_UNAVAILABLE,
    provider_outage_response,
    unreachable_response,
)
from tests.hermes_cli.conftest_dashboard_auth import StubAuthProvider


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    """A multi-user install whose users file lives in *tmp_path*; yields ``(path, write)``."""
    path = tmp_path / "dashboard-users.jsonl"

    def write(text: str, mode: int = 0o600) -> None:
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)

    monkeypatch.setenv("HERMES_DASHBOARD_USERS_FILE", str(path))
    import hermes_acl_identity

    hermes_acl_identity.reset_users_store()
    yield path, write
    hermes_acl_identity.reset_users_store()


def _record(login: str = "ann", gen: int = 1, *, disabled: bool = False) -> str:
    return json.dumps({
        "login": login, "display_name": "Ann", "password_hash": "scrypt$1$1$1$x$y",
        "role": "user", "aliases": [], "telegram_id": "", "disabled": disabled,
        "gen": gen, "created_at": "",
    }, ensure_ascii=False)


@pytest.fixture
def basic_provider(users_file):
    from plugins.dashboard_auth.basic import BasicAuthProvider

    provider = BasicAuthProvider(username="ann", password_hash="scrypt$16384$8$1$c2FsdA==$aGFzaA==",
                                secret="test-secret-not-for-prod", session_ttl_seconds=3600)
    register_provider(provider)
    return provider


def test_broken_users_file_raises_identity_store_unavailable(basic_provider, users_file):
    """verify_session must RAISE (-> 503), not return None (-> 401)."""
    _path, write = users_file
    # Group/world readable: check_permissions refuses the file outright.
    write(_record(), mode=0o644)

    token = basic_provider._mint_session("ann", from_file=True, generation=1).access_token

    with pytest.raises(IdentityStoreUnavailable):
        basic_provider.verify_session(access_token=token)


def test_broken_users_file_does_not_read_as_revoked(basic_provider, users_file):
    """credential_status must say ``unavailable`` — "revoked" would clear the cookies."""
    _path, write = users_file
    write(_record(), mode=0o644)
    token = basic_provider._mint_session("ann", from_file=True, generation=1).access_token

    status, detail = basic_provider.credential_status(token)

    assert status == "unavailable"
    assert "users_file" in detail


def test_missing_record_is_still_a_rejection(basic_provider, users_file):
    """A readable file that no longer holds the record stays an ordinary refusal."""
    _path, write = users_file
    write(_record("bob"), mode=0o600)
    token = basic_provider._mint_session("ann", from_file=True, generation=1).access_token

    with pytest.raises(Exception) as excinfo:
        basic_provider.verify_session(access_token=token)

    assert not isinstance(excinfo.value, IdentityStoreUnavailable)


def test_refresh_with_broken_store_raises_instead_of_expiring(basic_provider, users_file):
    _path, write = users_file
    write(_record(), mode=0o644)
    session = basic_provider._mint_session("ann", from_file=True, generation=1)

    with pytest.raises(IdentityStoreUnavailable):
        basic_provider.refresh_session(refresh_token=session.refresh_token)


# ── HTTP shape of the 503 ────────────────────────────────────────────────


def test_outage_response_names_the_identity_store():
    response = provider_outage_response(IdentityStoreUnavailable("basic"))

    assert response.status_code == 503
    body = json.loads(response.body)
    assert body["error"] == IDENTITY_STORE_UNAVAILABLE
    assert "unavailable" in body["detail"].lower()


def test_plain_provider_outage_keeps_no_error_code():
    from hermes_cli.dashboard_auth.base import ProviderError

    response = provider_outage_response(ProviderError("nous"))

    assert response.status_code == 503
    assert "error" not in json.loads(response.body)


def test_unreachable_response_can_carry_a_machine_readable_error():
    response = unreachable_response("basic", error=IDENTITY_STORE_UNAVAILABLE, detail="x")
    body = json.loads(response.body)

    assert response.status_code == 503
    assert body["error"] == IDENTITY_STORE_UNAVAILABLE


# ── end to end through the gated app ────────────────────────────────────


@pytest.fixture
def gated_client_with_store(basic_provider):
    clear_providers()
    register_provider(basic_provider)
    prev = (getattr(web_server.app.state, "bound_host", None),
            getattr(web_server.app.state, "bound_port", None),
            getattr(web_server.app.state, "auth_required", None))
    web_server.app.state.bound_host = "fly-app.fly.dev"
    web_server.app.state.bound_port = 443
    web_server.app.state.auth_required = True
    client = TestClient(web_server.app, base_url="https://fly-app.fly.dev")
    yield client
    web_server.app.state.bound_host, web_server.app.state.bound_port, \
        web_server.app.state.auth_required = prev


def test_gated_request_with_broken_store_answers_503_not_401(gated_client_with_store,
                                                            basic_provider, users_file):
    """The regression: a healthy server with an unreadable file must not say "session expired"."""
    _path, write = users_file
    write(_record(), mode=0o644)
    token = basic_provider._mint_session("ann", from_file=True, generation=1).access_token
    gated_client_with_store.cookies.set(SESSION_AT_COOKIE, token)

    r = gated_client_with_store.get("/api/auth/me")

    assert r.status_code == 503, r.text
    assert r.json().get("error") == IDENTITY_STORE_UNAVAILABLE
    assert "login_url" not in r.json()

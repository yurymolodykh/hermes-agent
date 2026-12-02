"""The central ``?profile=`` gate — installed once, inherited by every surface.

``t_0fe405d5`` accepted ``0078eec2b3ec`` and still found EIGHT dashboard routes reading and
writing another person's profile under ACL: ``/api/config`` (read AND overwrite), ``/api/env``,
``/api/status``, ``/api/tools/toolsets`` and ``/api/logs`` all took ``?profile=`` on trust. The
seam that refuses them already existed in ``_session_acl``; those files simply never called it —
and a census of the live app shows 201 of 397 routes declare ``profile`` across 27 modules, so
"every author remembers" is not a property this codebase can hold.

The fix under test is structural: ``web_server.app`` carries ONE application-level dependency
(``web_routers/_profile_gate.guard``) that FastAPI attaches to every ``APIRoute`` — including
routers included later — so a route is gated by being mounted, not by its author's memory.

Two kinds of test:

* :class:`TestGateCoversEverySurface` — the structural claim: every profile-declaring route in the
  REAL app carries the guard, none of the 196 others does (no body is read for them).
* :class:`TestProfileSurfacesRefuseForeign` — the acceptance's eight rows, live: a non-owner's
  read of a foreign profile answers 404 (the same miss an absent name gets), a write answers
  404/403 and leaves ``sha256`` unchanged, the caller's own profile still answers 200, a SHARED
  runtime reads but refuses its write with ``403 profile_read_only``, and ``acl.multi_user`` off
  keeps every legacy answer.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.routing import APIRoute
from starlette.requests import HTTPConnection
from starlette.testclient import TestClient

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_profiles as prof_acl
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject
from hermes_cli.web_routers import _profile_gate

ALICE = "person/alice"
BOB = "person/bob"
OWNER_LOGIN = "owner"
ALICE_ROOT = "01-alice"
BOB_ROOT = "01-bob"
SHARED = "02-shared-runtime"

ALICE_DOC = {
    "slug": ALICE, "display_name": "Alice", "shared": False,
    "profiles": [ALICE_ROOT], "subjects": [], "owner": ALICE, "source": "admin",
}
BOB_DOC = {
    "slug": BOB, "display_name": "Bob", "shared": False,
    "profiles": [BOB_ROOT], "subjects": [], "owner": BOB, "source": "admin",
}
SHARED_DOC = {
    "slug": "shared/service", "display_name": "Shared", "shared": True,
    "profiles": [SHARED], "subjects": [], "owner": "admin", "source": "admin",
}

SECRET_YAML = "model: bob-only-model\nsecret_marker: bob-private-value\n"
SECRET_ENV = "BOB_PRIVATE_TOKEN=bob-token-value\n"


class _Session:
    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # /api/tools/toolsets discovers bundled toolset manifests relative to the CWD: run in the
    # temp tree, or a CWD under ``~/.hermes`` trips the suite's real-home I/O guard (a test bug,
    # not a 500 the route would give a real caller).
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    # /api/tools/toolsets probes the pm package store for a Chromium build, which resolves
    # manifests up the tree from the checkout (outside the isolated home). Pin it to "not
    # installed": the route's answer under test is its profile scope, not its browser row.
    import pm
    monkeypatch.setattr(pm, "installed_package", lambda *a, **k: None)
    hb.reset_cache()
    yield home
    hb.reset_cache()


@pytest.fixture
def registry(_isolated_home):
    path = _isolated_home / "acl" / "profile-bindings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00", "written_by": "admin",
        "persons": [ALICE_DOC, BOB_DOC, SHARED_DOC],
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
        return host_owner_subject() if login == OWNER_LOGIN else f"person/{login}"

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
    """``default`` + Alice + Bob + one SHARED runtime, each with config.yaml/.env/logs."""
    from hermes_cli import profiles as profiles_mod
    from hermes_constants import get_hermes_home

    default_home = get_hermes_home()
    root = default_home / "profiles"
    homes = {"default": default_home}
    for home in (default_home,):
        (home / "config.yaml").write_text("{}\n", encoding="utf-8")
        (home / "logs").mkdir(parents=True, exist_ok=True)
    for name in (ALICE_ROOT, BOB_ROOT, SHARED):
        home = root / name
        (home / "cron").mkdir(parents=True, exist_ok=True)
        (home / "logs").mkdir(parents=True, exist_ok=True)
        (home / "logs" / "agent.log").write_text("private-log-line\n", encoding="utf-8")
        (home / "config.yaml").write_text(
            SECRET_YAML if name == BOB_ROOT else "{}\n", encoding="utf-8")
        (home / ".env").write_text(
            SECRET_ENV if name == BOB_ROOT else "OTHER_KEY=other\n", encoding="utf-8")
        homes[name] = home

    monkeypatch.setattr(profiles_mod, "_get_default_hermes_home", lambda: default_home)
    monkeypatch.setattr(profiles_mod, "_get_profiles_root", lambda: root)
    return homes


def _app():
    from hermes_cli.web_server import app
    return app


class _IdentityOnly:
    """ASGI shim that stamps the dashboard login the way the auth gate would.

    The real app is built at import time and cannot take new middleware once started, so the
    verified identity is injected at the ASGI scope instead — the same place a middleware writes
    it (``Request.state`` reads ``scope["state"]``), with no change to the app under test.
    """

    def __init__(self, app, login):
        self.app = app
        self.login = login

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and self.login is not None:
            state = scope.setdefault("state", {})
            state["session"] = _Session(self.login)
            state.setdefault("native_http_principal", None)
        await self.app(scope, receive, send)


def _client(*, as_login=None):
    """The REAL application — the gate is in the app, so nothing is mounted by hand here."""
    from hermes_cli.web_server import _SESSION_HEADER_NAME, _SESSION_TOKEN

    client = TestClient(_IdentityOnly(_app(), as_login), raise_server_exceptions=False)
    client.headers[_SESSION_HEADER_NAME] = _SESSION_TOKEN
    return client


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# The structural claim: the gate is on every profile-declaring route
# ---------------------------------------------------------------------------


class TestGateCoversEverySurface:
    def test_every_profile_declaring_route_carries_the_gate(self):
        """A surface is protected by being mounted — not by calling the seam itself."""
        app = _app()
        ungated = []
        total = 0
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            in_query, in_body = _profile_gate.declared_profile_params(route)
            if not (in_query or in_body):
                continue
            total += 1
            if _profile_gate.guard not in [d.call for d in route.dependant.dependencies]:
                ungated.append((route.path, sorted(route.methods)))
        assert total > 150, f"the census expects ~201 profile surfaces, found {total}"
        assert ungated == [], f"routes accepting ?profile= without the gate: {ungated}"

    def test_a_route_without_profile_does_not_ask_the_policy(self, monkeypatch):
        """The ~196 routes without ``profile`` must not pay a policy call or a body read."""
        calls = []
        monkeypatch.setattr(
            _profile_gate, "require_request_profile",
            lambda *a, **k: calls.append(a),
        )
        client = _client(as_login="alice")
        resp = client.get("/api/health")
        assert resp.status_code in (200, 401), resp.text
        assert calls == []

    def test_the_gate_is_installed_on_the_application_router(self):
        """The single installation point: app-level dependencies, so later includes inherit it."""
        app = _app()
        installed = [getattr(d, "dependency", None) for d in app.router.dependencies]
        assert _profile_gate.guard in installed

    def test_self_scoped_session_routes_stay_out_of_the_hard_refusal(self):
        """The session fan-out answers a foreign name with the caller's own rows (200), not 404."""
        assert _profile_gate._self_scoped("/api/sessions")
        assert _profile_gate._self_scoped("/api/profiles/sessions")
        assert _profile_gate._self_scoped("/api/sessions/abc/messages")
        assert not _profile_gate._self_scoped("/api/config")
        assert not _profile_gate._self_scoped("/api/session-notes")


# ---------------------------------------------------------------------------
# The acceptance's eight rows, live under a non-owner with ACL on
# ---------------------------------------------------------------------------

#: ``(label, method, path, json_body)`` — the eight confirmed holes from the card.
FOREIGN_ROWS = [
    ("GET /api/config", "GET", "/api/config", None),
    ("GET /api/config/raw", "GET", "/api/config/raw", None),
    ("GET /api/env", "GET", "/api/env", None),
    ("GET /api/status", "GET", "/api/status", None),
    ("GET /api/tools/toolsets", "GET", "/api/tools/toolsets", None),
    ("GET /api/logs", "GET", "/api/logs", None),
    ("GET /api/model/info", "GET", "/api/model/info", None),
]


class TestProfileSurfacesRefuseForeign:
    @pytest.mark.parametrize("label,method,path,body", FOREIGN_ROWS, ids=[r[0] for r in FOREIGN_ROWS])
    def test_reading_a_foreign_profile_is_404(
            self, multi_user, registry, profile_homes, label, method, path, body):
        resp = _client(as_login="alice").request(
            method, path, params={"profile": BOB_ROOT}, json=body)
        assert resp.status_code == 404, f"{label} -> {resp.status_code} {resp.text[:200]}"
        for secret in ("bob-private-value", "bob-only-model", "bob-token-value", "private-log-line"):
            assert secret not in resp.text, f"{label} leaked {secret!r}"

    @pytest.mark.parametrize("label,method,path,body", FOREIGN_ROWS, ids=[r[0] for r in FOREIGN_ROWS])
    def test_the_own_profile_still_answers(
            self, multi_user, registry, profile_homes, label, method, path, body):
        resp = _client(as_login="alice").request(
            method, path, params={"profile": ALICE_ROOT}, json=body)
        assert resp.status_code == 200, f"{label} own profile -> {resp.status_code} {resp.text[:300]}"

    def test_the_foreign_refusal_matches_an_absent_name(
            self, multi_user, registry, profile_homes):
        cli = _client(as_login="alice")
        foreign = cli.get("/api/config", params={"profile": BOB_ROOT})
        absent = cli.get("/api/config", params={"profile": "99-nobody"})
        assert foreign.status_code == absent.status_code == 404
        assert set(foreign.json()) == set(absent.json()) == {"detail"}

    def test_put_config_into_a_foreign_profile_is_refused_and_the_file_untouched(
            self, multi_user, registry, profile_homes):
        """The P0 row: the dashboard form used to OVERWRITE another profile's config.yaml."""
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before_size, before_sha = target.stat().st_size, _sha(target)
        resp = _client(as_login="alice").put(
            "/api/config", params={"profile": BOB_ROOT},
            json={"config": {"model": "hijacked"}},
        )
        assert resp.status_code == 404, resp.text
        assert target.stat().st_size == before_size
        assert _sha(target) == before_sha, "a foreign config.yaml must not be overwritten"

    def test_put_config_with_the_profile_in_the_body_is_refused_too(
            self, multi_user, registry, profile_homes):
        """The body is not a bypass: ``ConfigUpdate.profile`` is gated as well."""
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before = _sha(target)
        resp = _client(as_login="alice").put(
            "/api/config", json={"config": {"model": "hijacked"}, "profile": BOB_ROOT})
        assert resp.status_code == 404, resp.text
        assert _sha(target) == before

    def test_writing_a_shared_profile_is_403_profile_read_only(
            self, multi_user, registry, profile_homes):
        resp = _client(as_login="alice").put(
            "/api/env", params={"profile": SHARED},
            json={"key": "SOME_KEY", "value": "v"},
        )
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"] == "profile_read_only"

    def test_reading_a_shared_profile_is_allowed(self, multi_user, registry, profile_homes):
        resp = _client(as_login="alice").get("/api/env", params={"profile": SHARED})
        assert resp.status_code == 200, resp.text

    def test_the_owner_reads_and_writes_any_profile(self, multi_user, registry, profile_homes):
        cli = _client(as_login=OWNER_LOGIN)
        assert cli.get("/api/config", params={"profile": BOB_ROOT}).status_code == 200
        assert cli.get("/api/env", params={"profile": BOB_ROOT}).status_code == 200

    @pytest.mark.parametrize("blank", ["{}", "{}\n", "{ }\n\n", "---\n{}\n", "# nothing here\n{}"],
                             ids=["empty", "empty-nl", "spaces", "document", "comment"])
    def test_an_empty_mapping_never_blanks_a_config(
            self, multi_user, registry, profile_homes, blank):
        """``PUT /api/config/raw`` with ``{}`` truncated a live config to 3 bytes.

        The profile then could not boot (``AuthError: Unknown provider 'custom:letovo'``) and its
        worker failed nine times. Emptying a config is a delete; the raw editor is not one, so the
        write is refused with a reason and the file keeps its bytes — for the caller's OWN profile
        too, where the profile gate has nothing to say.
        """
        target = profile_homes[ALICE_ROOT] / "config.yaml"
        before_size, before_sha = target.stat().st_size, _sha(target)
        resp = _client(as_login="alice").put(
            "/api/config/raw", params={"profile": ALICE_ROOT}, json={"yaml_text": blank})
        assert resp.status_code == 400, resp.text
        assert "empty" in resp.json()["detail"].lower()
        assert target.stat().st_size == before_size
        assert _sha(target) == before_sha, "an empty mapping must not reach config.yaml"

    def test_a_non_empty_mapping_still_writes(self, multi_user, registry, profile_homes):
        """The refusal is narrow: a one-key document is an ordinary edit and must land."""
        target = profile_homes[ALICE_ROOT] / "config.yaml"
        resp = _client(as_login="alice").put(
            "/api/config/raw", params={"profile": ALICE_ROOT},
            json={"yaml_text": "ui:\n  theme: dark\n"})
        assert resp.status_code == 200, resp.text
        assert "theme: dark" in target.read_text(encoding="utf-8")

    def test_the_owner_is_refused_an_empty_mapping_too(self, multi_user, registry, profile_homes):
        """Not an ACL rule: no caller may blank a config through the raw editor."""
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before = _sha(target)
        resp = _client(as_login=OWNER_LOGIN).put(
            "/api/config/raw", params={"profile": BOB_ROOT}, json={"yaml_text": "{}"})
        assert resp.status_code == 400, resp.text
        assert _sha(target) == before

    def test_an_empty_mapping_is_refused_with_acl_off(self, legacy, profile_homes):
        """Single-user mode is no exception: this protects the profile, not a person."""
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before = _sha(target)
        resp = _client(as_login="alice").put(
            "/api/config/raw", params={"profile": BOB_ROOT}, json={"yaml_text": "{}"})
        assert resp.status_code == 400, resp.text
        assert _sha(target) == before

    def test_a_repeated_query_parameter_cannot_smuggle_a_foreign_name(
            self, multi_user, registry, profile_homes):
        """``?profile=01-alice&profile=01-bob``: every value is checked, not just the first."""
        resp = _client(as_login="alice").get("/api/config", params=[("profile", ALICE_ROOT),
                                                                  ("profile", BOB_ROOT)])
        assert resp.status_code == 404, resp.text

    def test_an_omitted_profile_is_not_refused(self, multi_user, registry, profile_homes):
        """No name sent = the caller's own effective home; the gate must stay out of the way."""
        resp = _client(as_login="alice").get("/api/config")
        assert resp.status_code == 200, resp.text

    def test_the_session_fan_out_keeps_its_own_answer(self, multi_user, registry, profile_homes):
        """A foreign name there answers 200 with the caller's rows — the gate must not 404 it."""
        resp = _client(as_login="alice").get(
            "/api/profiles/sessions", params={"profile": BOB_ROOT})
        assert resp.status_code == 200, resp.text

    def test_the_public_status_probe_needs_no_profile(self, multi_user, registry, profile_homes):
        """Healthcheck: no ``?profile=``, no identity — still 200 (PUBLIC_API_PATHS)."""
        resp = _client().get("/api/status")
        assert resp.status_code == 200, resp.text


class TestSingleUserModeUnchanged:
    @pytest.mark.parametrize("label,method,path,body", FOREIGN_ROWS, ids=[r[0] for r in FOREIGN_ROWS])
    def test_acl_off_keeps_every_call_successful(
            self, legacy, profile_homes, label, method, path, body):
        resp = _client(as_login="alice").request(
            method, path, params={"profile": BOB_ROOT}, json=body)
        assert resp.status_code == 200, f"{label} with acl off -> {resp.status_code} {resp.text[:200]}"

    def test_acl_off_keeps_the_foreign_write(self, legacy, profile_homes):
        resp = _client(as_login="alice").put(
            "/api/config", params={"profile": BOB_ROOT}, json={"config": {"model": "legacy"}})
        assert resp.status_code == 200, resp.text


class TestAnonymousHealthcheck:
    """Card item 5: ``/api/status`` without a login must keep the healthcheck alive and leak nothing."""

    def test_anonymous_status_stays_up_and_carries_no_foreign_data(self, multi_user, profile_homes, _isolated_home):
        from hermes_cli.web_server import _SESSION_HEADER_NAME

        anon = TestClient(_IdentityOnly(_app(), None), raise_server_exceptions=False)
        anon.headers.pop(_SESSION_HEADER_NAME, None)
        resp = anon.get("/api/status")
        assert resp.status_code == 200, f"the healthcheck must not need rights: {resp.text[:200]}"
        body = resp.text
        for secret in ("bob-private-value", "alice-private", str(_isolated_home / "profiles")):
            assert secret not in body, f"anonymous /api/status leaked {secret!r}"

    def test_anonymous_status_refuses_a_named_profile(self, multi_user, profile_homes):
        from hermes_cli.web_server import _SESSION_HEADER_NAME

        anon = TestClient(_IdentityOnly(_app(), None), raise_server_exceptions=False)
        anon.headers.pop(_SESSION_HEADER_NAME, None)
        resp = anon.get("/api/status", params={"profile": BOB_ROOT})
        assert resp.status_code == 404, resp.text[:200]
        assert "bob-private-value" not in resp.text

    def test_anonymous_logs_needs_a_login(self, multi_user, profile_homes):
        from hermes_cli.web_server import _SESSION_HEADER_NAME

        anon = TestClient(_IdentityOnly(_app(), None), raise_server_exceptions=False)
        anon.headers.pop(_SESSION_HEADER_NAME, None)
        resp = anon.get("/api/logs")
        assert resp.status_code == 401, resp.text[:200]


class TestGateNeedsSomethingToDecideWith:
    """On an auth-OFF bind the gate must judge by the owner's own credential, not by "nobody".

    ``app.state.auth_required`` is the bit the auth middleware keys on: when it is False (the
    Desktop-owned loopback backend, ``_desktop_loopback_auth_exempt``) nothing stamps
    ``request.state.session``, so a gate reading the bare request sees an anonymous caller and
    answers 404 — for the owner's OWN profile too (``webapp._require_profile_for_principal``
    warns about exactly this). The bind's credential is the per-spawn session token, which is the
    deployment owner's own; the gate reads it as such, exactly as ``_ticket_principal`` does.

    Deliberately NOT a blanket stand-down when auth is off. ``/api/status`` is public, so
    "auth off ⇒ nobody can be judged" would hand a named foreign profile to any local process —
    ``TestAnonymousHealthcheck::test_anonymous_status_refuses_a_named_profile`` pins that shut.
    An unauthenticated caller with no credential is still refused; only a provable owner passes.

    Four states, all decided by the application flag and the credential — never by the client
    address (``is_loopback`` is not consulted):

    * auth off, owner's session token   → the owner's tab keeps working (the D1 regression)
    * auth off, no credential           → refused 404 (fail closed, unchanged)
    * auth on,  no subject              → refused 404 (fail closed, unchanged)
    * auth on,  a FOREIGN subject       → refused 404; the OWNER's subject → allowed
    """

    def _run(self, monkeypatch, *, auth_required, subject, token=False,
             query=(("profile", BOB_ROOT),)):
        from starlette.requests import Request

        from hermes_cli import web_server
        from hermes_cli.web_server import app

        # Starlette's ``State`` raises on ``delattr`` of an absent key, so a monkeypatch of an
        # attribute the app never set cannot be undone; write and restore it by hand instead.
        had = hasattr(app.state, "auth_required")
        previous = getattr(app.state, "auth_required", None)
        app.state.auth_required = auth_required
        route = next(r for r in app.routes
                     if isinstance(r, APIRoute) and getattr(r, "path", "") == "/api/config")
        headers = []
        if token:
            headers.append((b"x-hermes-session-token", web_server._SESSION_TOKEN.encode()))
        scope = {
            "type": "http", "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": "/api/config", "raw_path": b"/api/config",
            "query_string": urlencode(query).encode(), "headers": headers,
            "app": app, "route": route, "root_path": "", "server": ("testserver", 80),
            "state": {"native_http_principal": None},
        }
        if subject is not None:
            scope["state"]["session"] = _Session(subject)
        try:
            return asyncio.run(_profile_gate.guard(HTTPConnection(scope), Request(scope)))
        finally:
            if had:
                app.state.auth_required = previous
            else:
                app.state._state.pop("auth_required", None)

    def test_auth_gate_off_lets_the_owner_through_on_their_own_credential(
            self, multi_user, registry, profile_homes, monkeypatch):
        # The owner's own tab: the loopback bind presents only the page's session token, and the
        # gate must not 404 it (it did before this fix — the D1 regression).
        self._run(monkeypatch, auth_required=False, subject=None, token=True,
                  query=(("profile", ALICE_ROOT),))
        self._run(monkeypatch, auth_required=False, subject=None, token=True)

    def test_auth_gate_off_with_no_credential_is_still_fail_closed(
            self, multi_user, registry, profile_homes, monkeypatch):
        from fastapi import HTTPException

        # A local process with no credential must not be handed another person's profile: this is
        # the same 404 /api/status gives an anonymous caller.
        with pytest.raises(HTTPException) as refused:
            self._run(monkeypatch, auth_required=False, subject=None)
        assert refused.value.status_code == 404

    def test_auth_gate_on_without_a_subject_is_still_fail_closed(
            self, multi_user, registry, profile_homes, monkeypatch):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as refused:
            self._run(monkeypatch, auth_required=True, subject=None)
        assert refused.value.status_code == 404

    def test_auth_gate_on_refuses_a_foreign_subject_and_admits_the_owner(
            self, multi_user, registry, profile_homes, monkeypatch):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as refused:
            self._run(monkeypatch, auth_required=True, subject="alice")
        assert refused.value.status_code == 404
        # The same profile, named by the owner: admitted on the same seam.
        self._run(monkeypatch, auth_required=True, subject=OWNER_LOGIN,
                  query=(("profile", BOB_ROOT),))

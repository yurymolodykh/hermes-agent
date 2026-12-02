"""``?profile=`` outside the session routes — the ONE gate (config / analytics / cron).

The acceptance of ``t_c9de874e`` proved the session surface is owner-scoped but
found that ``?profile=`` was still taken on trust everywhere else: under one
person's dashboard login, ``GET/PUT /api/config/raw?profile=<someone else>``
returned and then OVERWROTE their ``config.yaml`` (P0), ``POST
/api/cron/jobs?profile=01-orchestrator`` planted a job in that profile (P0), and
``GET /api/cron/jobs`` / ``/api/analytics/usage|models`` handed back their jobs
and their token aggregates (P1).

Every one of those routes now asks ``hermes_cli.web_routers._session_acl``:

* a NAMED foreign profile answers **404**, byte-identical to an unknown name —
  the refusal shape ``hermes_acl_profiles.require_visible`` already gives the
  profile-management routes, so it is not a roster oracle;
* a registry-SHARED profile (``shared/service``) is readable by anybody, and
  WRITABLE only by the host owner (``require_writable`` -> 403);
* a person's own profile works, and an OMITTED ``?profile=`` resolves to their
  own root instead of the process's launch home;
* ``acl.multi_user`` off keeps every legacy answer, byte for byte.

Nothing here touches a real ``config.yaml`` or ``jobs.json``: each test owns a
``tmp_path`` HERMES_HOME, and the write tests assert the file bytes are
unchanged after a refused PUT (the acceptance's ``sha256``/``stat`` criterion).
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hermes_acl_identity
import hermes_acl_bindings as hb
import hermes_acl_profiles as prof_acl
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject
from hermes_state import SessionDB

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


class _Session:
    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


# ---------------------------------------------------------------------------
# fixtures — identity mode, registry, profile homes on disk
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    from pathlib import Path

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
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
    """``default`` + Alice + Bob + one SHARED runtime, each with a config.yaml."""
    from hermes_cli import profiles as profiles_mod
    from hermes_constants import get_hermes_home

    default_home = get_hermes_home()
    root = default_home / "profiles"
    homes = {"default": default_home}
    (default_home / "config.yaml").write_text("{}\n", encoding="utf-8")
    for name in (ALICE_ROOT, BOB_ROOT, SHARED):
        home = root / name
        (home / "cron").mkdir(parents=True, exist_ok=True)
        body = SECRET_YAML if name == BOB_ROOT else "{}\n"
        (home / "config.yaml").write_text(body, encoding="utf-8")
        homes[name] = home

    # A live profile has a state.db; without one the analytics routes answer the
    # 503 "store is not initialized" and the scope question would never be reached.
    for home in homes.values():
        db = SessionDB(db_path=home / "state.db")
        db.create_session(f"{home.name}-session", source="cli", model="m")
        db.close()

    monkeypatch.setattr(profiles_mod, "_get_default_hermes_home", lambda: default_home)
    monkeypatch.setattr(profiles_mod, "_get_profiles_root", lambda: root)
    return homes


def _app() -> FastAPI:
    """All three routers, no auth gate: the identity is stamped by the middleware below."""
    from hermes_cli.web_routers import analytics, cron

    app = FastAPI()
    app.include_router(analytics.router)
    app.include_router(cron.router)
    return app


def _client_as(login: str) -> TestClient:
    app = _app()

    @app.middleware("http")
    async def _stamp(request, call_next):
        request.state.session = _Session(login, "basic", "")
        return await call_next(request)

    return TestClient(app)


def _client_anon() -> TestClient:
    return TestClient(_app())


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# H2 — GET /api/config/raw?profile=<foreign>
# ---------------------------------------------------------------------------


class TestConfigRawRead:
    def test_a_foreign_profile_is_404_and_leaks_no_yaml(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get("/api/config/raw", params={"profile": BOB_ROOT})
        assert r.status_code == 404
        assert "bob-private-value" not in r.text
        assert "bob-only-model" not in r.text

    def test_the_refusal_is_identical_to_an_absent_name(self, multi_user, registry, profile_homes):
        cli = _client_as("alice")
        foreign = cli.get("/api/config/raw", params={"profile": BOB_ROOT})
        absent = cli.get("/api/config/raw", params={"profile": "99-nobody"})
        assert foreign.status_code == absent.status_code == 404
        # Same refusal SHAPE (a 404 about "this profile"); the name itself is echoed,
        # which is what makes a foreign name indistinguishable from an absent one.
        assert set(foreign.json()) == set(absent.json()) == {"detail"}
        assert foreign.text != "" and "bob-private-value" not in foreign.text

    def test_the_own_profile_is_readable(self, multi_user, registry, profile_homes):
        (profile_homes[ALICE_ROOT] / "config.yaml").write_text("model: alice-model\n", encoding="utf-8")
        r = _client_as("alice").get("/api/config/raw", params={"profile": ALICE_ROOT})
        assert r.status_code == 200
        assert "alice-model" in r.json()["yaml"]

    def test_a_shared_profile_is_readable(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get("/api/config/raw", params={"profile": SHARED})
        assert r.status_code == 200

    def test_an_omitted_profile_is_the_callers_own_root_not_the_launch_profile(
            self, multi_user, registry, profile_homes):
        """The launch home is the owner's; leaving it in place leaked their config.yaml."""
        (profile_homes[ALICE_ROOT] / "config.yaml").write_text("model: alice-model\n", encoding="utf-8")
        r = _client_as("alice").get("/api/config/raw")
        assert r.status_code == 200
        assert r.json()["path"].endswith(f"{ALICE_ROOT}/config.yaml")
        assert "bob-private-value" not in r.text

    def test_the_owner_reads_any_profile(self, multi_user, registry, profile_homes):
        r = _client_as(OWNER_LOGIN).get("/api/config/raw", params={"profile": BOB_ROOT})
        assert r.status_code == 200 and "bob-private-value" in r.json()["yaml"]

    def test_acl_off_keeps_every_read(self, legacy, profile_homes):
        r = _client_as("alice").get("/api/config/raw", params={"profile": BOB_ROOT})
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# H1 — PUT /api/config/raw?profile=<foreign>  (P0: the file was overwritten)
# ---------------------------------------------------------------------------


class TestConfigRawWrite:
    def test_a_foreign_profile_is_refused_and_the_file_is_untouched(
            self, multi_user, registry, profile_homes):
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before_size, before_sha = target.stat().st_size, _sha(target)
        r = _client_as("alice").put(
            "/api/config/raw", params={"profile": BOB_ROOT},
            json={"yaml_text": "model: hijacked\n"},
        )
        assert r.status_code == 404
        assert target.stat().st_size == before_size
        assert _sha(target) == before_sha, "a foreign config.yaml must not be overwritten"

    def test_the_body_profile_field_is_gated_too(self, multi_user, registry, profile_homes):
        """``RawConfigUpdate`` carries its own ``profile`` — the body is not a bypass."""
        target = profile_homes[BOB_ROOT] / "config.yaml"
        before = _sha(target)
        r = _client_as("alice").put(
            "/api/config/raw",
            json={"yaml_text": "model: hijacked\n", "profile": BOB_ROOT},
        )
        assert r.status_code == 404
        assert _sha(target) == before

    def test_writing_a_shared_profile_is_403_read_only(self, multi_user, registry, profile_homes):
        """Using a shared runtime is not reconfiguring it."""
        target = profile_homes[SHARED] / "config.yaml"
        before = _sha(target)
        r = _client_as("alice").put(
            "/api/config/raw", params={"profile": SHARED},
            json={"yaml_text": "model: mine-now\n"},
        )
        assert r.status_code == 403
        assert r.json()["detail"] == "profile_read_only"
        assert _sha(target) == before

    def test_writing_the_own_profile_works(self, multi_user, registry, profile_homes):
        target = profile_homes[ALICE_ROOT] / "config.yaml"
        r = _client_as("alice").put(
            "/api/config/raw", params={"profile": ALICE_ROOT},
            json={"yaml_text": "model: alice-new\n"},
        )
        assert r.status_code == 200, r.text
        assert "alice-new" in target.read_text(encoding="utf-8")

    def test_the_owner_writes_any_profile(self, multi_user, registry, profile_homes):
        r = _client_as(OWNER_LOGIN).put(
            "/api/config/raw", params={"profile": BOB_ROOT},
            json={"yaml_text": "model: owner-set\n"},
        )
        assert r.status_code == 200

    def test_acl_off_keeps_every_write(self, legacy, profile_homes):
        r = _client_as("alice").put(
            "/api/config/raw", params={"profile": BOB_ROOT},
            json={"yaml_text": "model: legacy\n"},
        )
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# H3 — GET /api/analytics/usage|models?profile=<foreign>
# ---------------------------------------------------------------------------


class TestAnalyticsScope:
    def test_usage_for_a_foreign_profile_is_404(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get(
            "/api/analytics/usage", params={"days": 7, "profile": BOB_ROOT})
        assert r.status_code == 404

    def test_models_for_a_foreign_profile_is_404(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get(
            "/api/analytics/models", params={"days": 7, "profile": BOB_ROOT})
        assert r.status_code == 404

    def test_usage_for_the_own_profile_answers(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get(
            "/api/analytics/usage", params={"days": 7, "profile": ALICE_ROOT})
        assert r.status_code == 200, r.text

    def test_usage_for_a_shared_profile_is_readable(self, multi_user, registry, profile_homes):
        r = _client_as("alice").get(
            "/api/analytics/usage", params={"days": 7, "profile": SHARED})
        assert r.status_code == 200

    def test_the_owner_reads_any_usage(self, multi_user, registry, profile_homes):
        r = _client_as(OWNER_LOGIN).get(
            "/api/analytics/usage", params={"days": 7, "profile": BOB_ROOT})
        assert r.status_code == 200

    def test_acl_off_keeps_the_unscoped_read(self, legacy, profile_homes):
        r = _client_as("alice").get(
            "/api/analytics/usage", params={"days": 7, "profile": BOB_ROOT})
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# H4 — GET /api/cron/jobs?profile=<foreign>
# ---------------------------------------------------------------------------


def _seed_job(profile_homes, name: str, key: str) -> None:
    """Write one job into a profile's store, in the on-disk ``{"jobs": [...]}`` shape."""
    jobs_file = profile_homes[name] / "cron" / "jobs.json"
    jobs_file.write_text(json.dumps({"jobs": [{
        "id": f"{key}-job-id", "name": f"{key}-job", "prompt": f"{key}-private-prompt",
        "schedule": "every 1h", "enabled": True,
    }]}), encoding="utf-8")


class TestCronList:
    def test_a_foreign_profile_is_404_and_returns_no_jobs(self, multi_user, registry, profile_homes):
        _seed_job(profile_homes, BOB_ROOT, "bob")
        r = _client_as("alice").get("/api/cron/jobs", params={"profile": BOB_ROOT})
        assert r.status_code == 404
        assert "bob-private-prompt" not in r.text

    def test_the_own_profile_lists_its_jobs(self, multi_user, registry, profile_homes):
        _seed_job(profile_homes, ALICE_ROOT, "alice")
        r = _client_as("alice").get("/api/cron/jobs", params={"profile": ALICE_ROOT})
        assert r.status_code == 200
        assert any(j.get("prompt") == "alice-private-prompt" for j in r.json()), r.text

    def test_all_is_narrowed_to_the_callers_visible_profiles(self, multi_user, registry, profile_homes):
        _seed_job(profile_homes, BOB_ROOT, "bob")
        _seed_job(profile_homes, ALICE_ROOT, "alice")
        r = _client_as("alice").get("/api/cron/jobs", params={"profile": "all"})
        assert r.status_code == 200
        prompts = [j.get("prompt") for j in r.json()]
        assert "alice-private-prompt" in prompts
        assert "bob-private-prompt" not in prompts, "a person's 'all' must skip foreign stores"

    def test_the_owner_still_fans_out_across_profiles(self, multi_user, registry, profile_homes):
        _seed_job(profile_homes, BOB_ROOT, "bob")
        _seed_job(profile_homes, ALICE_ROOT, "alice")
        r = _client_as(OWNER_LOGIN).get("/api/cron/jobs", params={"profile": "all"})
        assert r.status_code == 200
        prompts = [j.get("prompt") for j in r.json()]
        assert {"alice-private-prompt", "bob-private-prompt"} <= set(prompts)

    def test_acl_off_keeps_the_fan_out(self, legacy, profile_homes):
        _seed_job(profile_homes, BOB_ROOT, "bob")
        r = _client_as("alice").get("/api/cron/jobs", params={"profile": "all"})
        assert r.status_code == 200
        assert any(j.get("prompt") == "bob-private-prompt" for j in r.json())


# ---------------------------------------------------------------------------
# H5 — POST /api/cron/jobs?profile=<foreign>  (P0: a job appeared there)
# ---------------------------------------------------------------------------


class TestCronCreate:
    def test_a_foreign_profile_is_refused_and_its_store_is_untouched(
            self, multi_user, registry, profile_homes):
        target = profile_homes[BOB_ROOT] / "cron" / "jobs.json"
        target.write_text(json.dumps({"jobs": []}), encoding="utf-8")
        before = _sha(target)
        r = _client_as("alice").post(
            "/api/cron/jobs", params={"profile": BOB_ROOT},
            json={"prompt": "planted", "schedule": "every 1h"},
        )
        assert r.status_code == 404
        assert _sha(target) == before
        assert json.loads(target.read_text(encoding="utf-8")) == {"jobs": []}

    def test_creating_in_a_shared_profile_is_403(self, multi_user, registry, profile_homes):
        """Planting a job in a shared runtime is reconfiguring it."""
        r = _client_as("alice").post(
            "/api/cron/jobs", params={"profile": SHARED},
            json={"prompt": "planted", "schedule": "every 1h"},
        )
        assert r.status_code == 403
        assert r.json()["detail"] == "profile_read_only"

    def test_creating_in_the_own_profile_works(self, multi_user, registry, profile_homes):
        r = _client_as("alice").post(
            "/api/cron/jobs", params={"profile": ALICE_ROOT},
            json={"prompt": "own job", "schedule": "every 1h"},
        )
        assert r.status_code == 200, r.text
        stored = json.loads((profile_homes[ALICE_ROOT] / "cron" / "jobs.json").read_text(encoding="utf-8"))
        jobs = stored["jobs"] if isinstance(stored, dict) else stored
        assert any(j.get("prompt") == "own job" for j in jobs)

    def test_the_owner_creates_anywhere(self, multi_user, registry, profile_homes):
        r = _client_as(OWNER_LOGIN).post(
            "/api/cron/jobs", params={"profile": BOB_ROOT},
            json={"prompt": "owner job", "schedule": "every 1h"},
        )
        assert r.status_code == 200

    def test_acl_off_keeps_every_create(self, legacy, profile_homes):
        (profile_homes[BOB_ROOT] / "cron").mkdir(parents=True, exist_ok=True)
        r = _client_as("alice").post(
            "/api/cron/jobs", params={"profile": BOB_ROOT},
            json={"prompt": "legacy job", "schedule": "every 1h"},
        )
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# the guard itself — no HTTP needed
# ---------------------------------------------------------------------------


class TestGuardPolicy:
    """``_session_acl``'s helpers, exercised directly so the rule has unit coverage."""

    def _request(self, login):
        from hermes_cli.web_routers import _session_acl

        return SimpleNamespace(state=SimpleNamespace(session=_Session(login, "basic", "")))

    def test_a_foreign_name_is_refused(self, multi_user, registry):
        from fastapi import HTTPException
        from hermes_cli.web_routers import _session_acl

        with pytest.raises(HTTPException) as exc:
            _session_acl.require_request_profile(self._request("alice"), BOB_ROOT)
        assert exc.value.status_code == 404

    def test_own_and_shared_and_none_are_allowed(self, multi_user, registry):
        from hermes_cli.web_routers import _session_acl

        req = self._request("alice")
        for name in (ALICE_ROOT, SHARED, None, "", "all"):
            assert _session_acl.require_request_profile(req, name) == name

    def test_a_no_request_call_is_unscoped(self, multi_user, registry):
        from hermes_cli.web_routers import _session_acl

        assert _session_acl.require_request_profile(None, BOB_ROOT) == BOB_ROOT

    def test_the_write_guard_refuses_a_shared_profile(self, multi_user, registry):
        from fastapi import HTTPException
        from hermes_cli.web_routers import _session_acl

        with pytest.raises(HTTPException) as exc:
            _session_acl.require_request_profile_write(self._request("alice"), SHARED)
        assert exc.value.status_code == 403

    def test_scoped_names_are_own_plus_shared(self, multi_user, registry, profile_homes):
        from hermes_cli.web_routers import _session_acl

        names = _session_acl.scoped_profile_names(self._request("alice"))
        assert names is not None
        assert ALICE_ROOT in names and SHARED in names and BOB_ROOT not in names

    def test_scoped_names_are_none_for_the_owner(self, multi_user, registry, profile_homes):
        from hermes_cli.web_routers import _session_acl

        assert _session_acl.scoped_profile_names(self._request(OWNER_LOGIN)) is None

    def test_scoped_names_are_none_when_scoping_is_off(self, legacy, profile_homes):
        from hermes_cli.web_routers import _session_acl

        assert _session_acl.scoped_profile_names(self._request("alice")) is None

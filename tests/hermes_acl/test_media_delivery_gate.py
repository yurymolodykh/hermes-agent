"""MEDIA delivery is per-PERSON: a link the recipient cannot open is never sent (L2-c).

The hole this pins down: the outbound validator (``validate_media_delivery_path``) is a DENYLIST.
It answers "may the gateway disclose this host file at all" — not "may THIS person read it". So an
assistant answering inside another person's chat could attach the owner's personal file
(``profiles/01-orchestrator/SOUL.md``), and the recipient got 403 at download time: a broken link
instead of a deliverable (the root of the incident this card comes from).

Two answers are acceptable and both are tested here:

* the file is COPIED into the recipient's own inbox (``{HERMES_HOME}/delivery/<subject-slug>/``),
  which is a file root for that person alone — the returned path is the copy, it downloads for
  them (200 through the real files router), never answers a third verified user with these bytes
  (403, or at most that person's own same-named file under the 08.12 redirect, f6e4031d1b),
  answers 401 to an anonymous tab, and the SOURCE is left untouched;
* the handover is impossible — then the path is DROPPED with a readable reason in ``dropped``,
  never offered as a link.

A delivery with NO recipient at all (a cron tick, a kanban watcher, a background run) is not a
policy decision: the path comes back unchanged, as it did before the per-person gate existed.

And the no-op contract: with ``acl.multi_user`` off — and for the host owner — the same path comes
back unchanged and nothing is copied.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_results as results_acl
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject

ALICE = "person/alice"
BOB = "person/bob"
CAROL = "person/carol"
OWNER_LOGIN = "owner"
ALICE_ROOT = "01-alice"
BOB_ROOT = "01-bob"
CAROL_ROOT = "01-carol"
SHARED = ("02-hermes-platform", "03-software-engineer")

ALICE_DOC = {
    "slug": ALICE, "display_name": "Alice", "shared": False,
    "profiles": [ALICE_ROOT], "subjects": [], "owner": ALICE, "source": "admin",
}
BOB_DOC = {
    "slug": BOB, "display_name": "Bob", "shared": False,
    "profiles": [BOB_ROOT], "subjects": [], "owner": BOB, "source": "admin",
}
CAROL_DOC = {
    "slug": CAROL, "display_name": "Carol", "shared": False,
    "profiles": [CAROL_ROOT], "subjects": [], "owner": CAROL, "source": "admin",
}
SHARED_DOC = {
    "slug": "shared/service", "display_name": "Shared", "shared": True,
    "profiles": list(SHARED), "subjects": [], "owner": "admin", "source": "admin",
}


class _Session:
    """The verified dashboard login (``request.state.session``) the auth gate attaches."""

    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


class _Source:
    """A ``SessionSource`` stand-in: the delivery gate reads ``user_id`` off it."""

    def __init__(self, user_id, chat_id="chat-1"):
        self.user_id, self.chat_id = user_id, chat_id


def _request_as(login):
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    request.state.session = _Session(login)
    return request


def _owner_request():
    return _request_as(OWNER_LOGIN)


# ---------------------------------------------------------------------------
# fixtures: same shape as tests/hermes_cli/test_results_route_scope.py
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
    hb.reset_cache()
    yield home
    hb.reset_cache()


@pytest.fixture
def registry(_isolated_home):
    path = _isolated_home / "acl" / "profile-bindings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00", "written_by": "admin",
        "persons": [ALICE_DOC, BOB_DOC, CAROL_DOC, SHARED_DOC],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    hb.reset_cache()
    yield path
    hb.reset_cache()


@pytest.fixture
def multi_user(monkeypatch):
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: True)
    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: True)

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
    return False


@pytest.fixture
def profile_homes(_isolated_home, monkeypatch):
    from hermes_cli import profiles as profiles_mod
    from hermes_constants import get_hermes_home

    default_home = get_hermes_home()
    root = default_home / "profiles"
    homes = {"default": default_home}
    (default_home / "config.yaml").write_text("{}\n", encoding="utf-8")
    for name in (ALICE_ROOT, BOB_ROOT, CAROL_ROOT, *SHARED):
        home = root / name
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.yaml").write_text("{}\n", encoding="utf-8")
        (home / "secret.txt").write_text(f"only {name} reads this", encoding="utf-8")
        homes[name] = home
    monkeypatch.setattr(profiles_mod, "_get_default_hermes_home", lambda: default_home)
    monkeypatch.setattr(profiles_mod, "_get_profiles_root", lambda: root)
    # The exchange is a real directory: every VERIFIED person has it as a root.
    (_isolated_home / "shared").mkdir(exist_ok=True)
    return homes


@pytest.fixture
def fs_client_factory(profile_homes, monkeypatch):
    """A real files router behind the REAL auth gate (``web_server.auth_middleware``).

    An authenticated client carries the deployment session token exactly as the dashboard does,
    so the acceptance probe answers for all three roles on one stack: recipient 200, third
    verified user 403 (the multi-user boundary), anonymous 401 (the auth gate).
    """
    from hermes_cli import web_server
    from hermes_cli.web_routers import files as files_router

    def build(login):
        app = FastAPI()

        @app.middleware("http")
        async def _stamp(request, call_next):
            request.state.session = _Session(login) if login else None
            return await call_next(request)

        app.middleware("http")(web_server.auth_middleware)
        app.include_router(files_router.router)
        client = TestClient(app)
        if login:
            client.headers[web_server._SESSION_HEADER_NAME] = web_server._SESSION_TOKEN
        return client

    monkeypatch.delenv("HERMES_DASHBOARD_FILES_ROOT", raising=False)
    monkeypatch.setattr(
        "hermes_cli.web_server_files._default_hermes_root_is_opt_data", lambda: False)
    return build


# ---------------------------------------------------------------------------
# the policy function itself
# ---------------------------------------------------------------------------


class TestPathAllowedForSubject:
    def test_a_neighbours_file_is_refused(self, multi_user, registry, profile_homes):
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        assert results_acl.path_allowed_for_subject(ALICE, foreign) is False

    def test_an_own_file_is_allowed(self, multi_user, registry, profile_homes):
        own = profile_homes[ALICE_ROOT] / "secret.txt"
        assert results_acl.path_allowed_for_subject(ALICE, own) is True

    def test_the_exchange_is_allowed_to_a_verified_person(self, multi_user, registry,
                                                         profile_homes, _isolated_home):
        assert results_acl.path_allowed_for_subject(
            ALICE, _isolated_home / "shared" / "person_alice" / "x.txt") is True

    def test_an_empty_subject_is_refused_under_multi_user(self, multi_user, registry,
                                                          profile_homes):
        # Fail closed: no identity is not "everybody".
        assert results_acl.path_allowed_for_subject("", profile_homes[BOB_ROOT] / "secret.txt") is False

    def test_with_scoping_off_anything_is_allowed(self, legacy, profile_homes):
        assert results_acl.path_allowed_for_subject(
            ALICE, profile_homes[BOB_ROOT] / "secret.txt") is True

    def test_the_host_owner_is_never_scoped(self, multi_user, registry, profile_homes):
        owner = host_owner_subject()
        assert results_acl.scoped_subject(owner) is False
        assert results_acl.path_allowed_for_subject(
            owner, profile_homes[BOB_ROOT] / "secret.txt") is True


# ---------------------------------------------------------------------------
# the delivery seam
# ---------------------------------------------------------------------------


def _filter(path, source, monkeypatch, actor="", subject=None):
    """Run the real MEDIA filter with the turn's actor stubbed."""
    from gateway.platforms import base as base_mod

    monkeypatch.setattr("hermes_acl_scope.caller_subject", lambda: actor)
    dropped: list = []
    kwargs = {} if subject is None else {"subject": subject}
    out = base_mod.BasePlatformAdapter.filter_media_delivery_paths(
        [(str(path), False)], dropped=dropped, source=source, **kwargs)
    return out, dropped


class TestMediaDeliveryGate:
    def test_a_foreign_personal_file_is_copied_into_the_recipients_inbox(
            self, multi_user, registry, profile_homes, monkeypatch, _isolated_home):
        """Д1+Д2: the recipient gets a path THEY can download; the source is never touched."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        original = foreign.read_text(encoding="utf-8")
        out, dropped = _filter(foreign, _Source(ALICE), monkeypatch)

        assert dropped == [], "a successful handover is a delivery, not a drop"
        assert out, "the path must survive as a deliverable"
        delivered = Path(out[0][0]).resolve()
        assert delivered != foreign.resolve()
        assert delivered.parent == (_isolated_home / "delivery" / "person_alice").resolve(), \
            "the copy lives in the recipient's own inbox, never in the team exchange"
        assert delivered.read_text(encoding="utf-8") == original
        # Д1: the producer's file is still there, byte for byte — the old MOVE deleted it.
        assert foreign.exists(), "the handover must never remove the original"
        assert foreign.read_text(encoding="utf-8") == original
        assert not (_isolated_home / "shared").exists() or not any(
            (_isolated_home / "shared").rglob("secret.txt")), \
            "a private file must not be published in the team exchange"

    def test_the_copy_downloads_for_that_person(
            self, multi_user, registry, profile_homes, monkeypatch, fs_client_factory):
        """Acceptance 3 (live): the link alice receives answers 200 for alice, same bytes."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, _ = _filter(foreign, _Source(ALICE), monkeypatch)
        delivered = out[0][0]

        response = fs_client_factory("alice").get(
            "/api/fs/download", params={"path": delivered})
        assert response.status_code == 200
        assert response.content == foreign.read_bytes()

    def test_a_third_user_cannot_download_the_copy(
            self, multi_user, registry, profile_homes, monkeypatch, fs_client_factory):
        """Д2: the delivered copy is NOT readable by a third verified person — at the byte level.

        The status code alone no longer tells the whole story: the 08.12 owner rule (f6e4031d1b,
        t_8f822292) redirects an out-of-roots download to the requester's OWN same-named file
        when they own one — and this fixture gives every person a ``secret.txt`` — so a third
        person may see 200, but only ever their own bytes. The invariant that may never move is
        that the recipient's copy never crosses. Both branches are pinned:
        * a name the third person does NOT own anywhere in their roots: hard 403 (the fallback
          answers None and the original refusal stands);
        * a name they DO own: 200 with their own bytes, never the recipient's copy.
        """
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, _ = _filter(foreign, _Source(ALICE), monkeypatch)
        delivered = out[0][0]
        copy_bytes = Path(delivered).read_bytes()

        assert fs_client_factory("alice").get(
            "/api/fs/download", params={"path": delivered}).content == copy_bytes

        # Rewrite bob's own file AFTER the copy was made: if bob's request answers 200 it must
        # be HIS file (the 08.12 redirect), never the copy sitting in alice's inbox — the copy
        # holds bob's own bytes, so only a divergence proves which file was actually served.
        (profile_homes[BOB_ROOT] / "secret.txt").write_text(
            "bob rewrote his own file", encoding="utf-8")
        bob_now = (profile_homes[BOB_ROOT] / "secret.txt").read_bytes()
        response = fs_client_factory("bob").get(
            "/api/fs/download", params={"path": delivered})
        assert response.status_code != 200 or response.content == bob_now, (
            "bob was served the copy from alice's inbox, not his own file")

        response = fs_client_factory("carol").get(
            "/api/fs/download", params={"path": delivered})
        assert response.status_code != 200 or response.content != copy_bytes, (
            "carol received the recipient's copy bytes")
        if response.status_code == 200:
            assert response.content == (
                profile_homes[CAROL_ROOT] / "secret.txt").read_bytes(), (
                "carol's 200 must be her OWN same-named file (08.12 redirect), nothing else")

        # A name nobody else owns keeps the hard refusal for every third person.
        unique = profile_homes[BOB_ROOT] / "bob-only-report.txt"
        unique.write_text("bob only", encoding="utf-8")
        out2, _ = _filter(unique, _Source(ALICE), monkeypatch)
        delivered2 = out2[0][0]
        assert fs_client_factory("carol").get(
            "/api/fs/download", params={"path": delivered2}).status_code == 403

    def test_the_copy_is_refused_to_an_anonymous_caller(
            self, multi_user, registry, profile_homes, monkeypatch, fs_client_factory):
        """Acceptance 3: an unauthenticated tab gets 401 on the delivered copy, not the bytes."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, _ = _filter(foreign, _Source(ALICE), monkeypatch)
        delivered = out[0][0]

        assert fs_client_factory("alice").get(
            "/api/fs/download", params={"path": delivered}).status_code == 200
        assert fs_client_factory(None).get(
            "/api/fs/download", params={"path": delivered}).status_code == 401

    def test_the_delivered_copy_matches_the_source_md5(
            self, multi_user, registry, profile_homes, monkeypatch, fs_client_factory):
        """Acceptance 3: the recipient's download is byte-identical to what was delivered."""
        import hashlib

        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, _ = _filter(foreign, _Source(ALICE), monkeypatch)
        delivered = out[0][0]
        response = fs_client_factory("alice").get(
            "/api/fs/download", params={"path": delivered})

        assert response.status_code == 200
        assert hashlib.md5(response.content).hexdigest() == \
            hashlib.md5(foreign.read_bytes()).hexdigest()

    def test_the_original_foreign_path_still_refuses_her(
            self, multi_user, registry, profile_homes, monkeypatch, fs_client_factory):
        """The counter-example: the neighbour's bytes never answer the source path.

        Pre-08.12 this was a bare 403. The owner rule (f6e4031d1b, t_8f822292) redirects an
        out-of-roots request to the requester's own same-named file when they own one — this
        fixture gives alice a ``secret.txt`` too — so the invariant is the BYTES: alice may get
        a 200, but only ever her own file; bob's content never crosses. With no same-named file
        of her own the original hard refusal stands (the fallback answers None).
        """
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        bob_bytes = foreign.read_bytes()
        response = fs_client_factory("alice").get(
            "/api/fs/download", params={"path": str(foreign)})
        assert response.status_code != 200 or response.content != bob_bytes, \
            "the neighbour's bytes crossed the boundary"
        if response.status_code == 200:
            assert response.content == (
                profile_homes[ALICE_ROOT] / "secret.txt").read_bytes(), \
                "a 200 here must be alice's OWN same-named file (08.12 redirect)"
        (profile_homes[ALICE_ROOT] / "secret.txt").unlink()
        assert fs_client_factory("alice").get(
            "/api/fs/download", params={"path": str(foreign)}).status_code == 403

    def test_an_own_file_is_delivered_unchanged_and_not_copied(self, multi_user, registry,
                                                               profile_homes, monkeypatch):
        own = profile_homes[ALICE_ROOT] / "secret.txt"
        out, dropped = _filter(own, _Source(ALICE), monkeypatch)
        assert dropped == []
        assert Path(out[0][0]).resolve() == own.resolve()
        assert own.exists()

    def test_the_same_path_twice_delivers_one_copy(self, multi_user, registry, profile_homes,
                                                   monkeypatch, _isolated_home):
        """Д4: a duplicate path in one turn is not a second, differently-named deliverable."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        first, dropped_first = _filter(foreign, _Source(ALICE), monkeypatch)
        second, dropped_second = _filter(foreign, _Source(ALICE), monkeypatch)
        assert dropped_first == [] and dropped_second == []
        assert Path(first[0][0]).resolve() == Path(second[0][0]).resolve()
        inbox = _isolated_home / "delivery" / "person_alice"
        assert sorted(p.name for p in inbox.iterdir()) == ["secret.txt"]
        assert foreign.exists()

    def test_a_different_file_with_the_same_name_gets_its_own_copy(
            self, multi_user, registry, profile_homes, monkeypatch, _isolated_home):
        """The collision that IS real: another content under the same name keeps both copies."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        first, _ = _filter(foreign, _Source(ALICE), monkeypatch)
        other = profile_homes[SHARED[0]] / "secret.txt"
        second, _ = _filter(other, _Source(ALICE), monkeypatch)
        assert Path(first[0][0]).resolve() != Path(second[0][0]).resolve()
        assert Path(first[0][0]).read_text() == foreign.read_text()
        assert Path(second[0][0]).read_text() == other.read_text()

    def test_an_impossible_handover_is_a_reasoned_drop(
            self, multi_user, registry, profile_homes, monkeypatch, _isolated_home):
        """Acceptance 1b: no copy possible -> a dropped entry with a readable reason, no 403 link."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        # Make the delivery folder unusable: a FILE where the subject's folder must be.
        blocked = _isolated_home / "delivery" / "person_alice"
        blocked.parent.mkdir(parents=True, exist_ok=True)
        blocked.write_text("not a directory", encoding="utf-8")

        out, dropped = _filter(foreign, _Source(ALICE), monkeypatch)
        assert out == []
        assert len(dropped) == 1
        assert dropped[0]["path"] == str(foreign.resolve())
        assert dropped[0]["reason"] and "403" not in dropped[0]["reason"]
        assert foreign.exists(), "a failed handover must not lose the file"

    def test_the_actor_wins_over_the_source(self, multi_user, registry, profile_homes, monkeypatch):
        """The turn's actor decides when both are known (a folded send is not the recipient)."""
        own = profile_homes[ALICE_ROOT] / "secret.txt"
        out, _ = _filter(own, _Source(BOB), monkeypatch, actor=ALICE)
        assert Path(out[0][0]).resolve() == own.resolve()

    def test_no_recipient_delivers_as_before(self, multi_user, registry, profile_homes,
                                             monkeypatch, _isolated_home):
        """Д3: an actorless seam (cron tick, background run) must NOT drop a normal MEDIA file."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, dropped = _filter(foreign, None, monkeypatch, actor="")
        assert dropped == [], "no actor is not a policy refusal"
        assert [Path(p).resolve() for p, _ in out] == [foreign.resolve()]
        assert not (_isolated_home / "delivery").exists(), "nothing was copied for nobody"

    def test_an_explicit_empty_subject_overrides_a_stale_actor(
            self, multi_user, registry, profile_homes, monkeypatch):
        """A seam that knows it has no recipient says so instead of inheriting an ambient actor."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, dropped = _filter(foreign, None, monkeypatch, actor=ALICE, subject="")
        assert dropped == []
        assert [Path(p).resolve() for p, _ in out] == [foreign.resolve()]

    def test_an_explicit_subject_names_a_kanban_customer(self, multi_user, registry,
                                                          profile_homes, monkeypatch):
        """A kanban handoff has no turn actor: its card recipient is passed explicitly."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, dropped = _filter(foreign, None, monkeypatch, actor="", subject=ALICE)
        assert dropped == []
        assert Path(out[0][0]).resolve().parent.name == "person_alice"
        assert foreign.exists()

    def test_scoping_off_leaves_the_path_alone(self, legacy, profile_homes, monkeypatch):
        """Acceptance 2: ``multi_user=false`` is a no-op — same path, nothing copied."""
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, dropped = _filter(foreign, _Source(ALICE), monkeypatch)
        assert dropped == []
        assert Path(out[0][0]).resolve() == foreign.resolve()
        assert foreign.exists()

    def test_the_host_owner_keeps_the_same_path(self, multi_user, registry, profile_homes,
                                                monkeypatch):
        """Acceptance 2: the owner's ``file_roots() is None`` answer is honoured end to end."""
        owner = host_owner_subject()
        foreign = profile_homes[BOB_ROOT] / "secret.txt"
        out, dropped = _filter(foreign, _Source(owner), monkeypatch, actor=owner)
        assert dropped == []
        assert Path(out[0][0]).resolve() == foreign.resolve()
        assert foreign.exists()

"""A session list with no ``?profile=`` answers from the CALLER's own store (МПД Т5).

The hole: ``GET /api/sessions`` (and every sibling route) resolved an omitted ``profile`` to the
home the backend launched with. On the shared host that is the ROOT ``state.db``, so a signed-in
person's sidebar read somebody else's store: their own conversations live in
``profiles/01-<login>/state.db`` and never appeared, and the page came back empty rather than
wrong (the row scope was doing its job on the wrong file).

The rule pinned here is ONE default, resolved in ``_session_acl.session_profile``:

* a person naming no profile gets their own orchestrator root — the same answer
  ``hermes_acl_results.resolve_profile`` already gives the results surfaces;
* a NAMED profile is untouched, including the foreign-name refusal (0 rows, never another's);
* ``acl.multi_user`` off, the host owner, and a caller owning no profile stay exactly as before.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject
from hermes_state import SessionDB

ALICE = "person/alice"
BOB = "person/bob"
OWNER_LOGIN = "owner"
ALICE_ROOT = "01-alice"
BOB_ROOT = "01-bob"
SHARED_ROOT = "02-hermes-platform"
#: The stamp the host owner's agent writes into a shared profile's store (live: ``uid:1001``).
SHARED_OWNER_STAMP = "uid:1001"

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
    "profiles": [SHARED_ROOT], "subjects": [], "owner": "admin", "source": "admin",
}


class _Session:
    """The verified dashboard login the auth gate attaches (``request.state.session``)."""

    def __init__(self, user_id, provider="basic", issuer=""):
        self.user_id, self.provider, self.issuer = user_id, provider, issuer


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("hermes_state.DEFAULT_DB_PATH", home / "state.db")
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

    def _resolve(value, fallback=""):
        login = str(value or "").strip()
        if not login:
            return fallback
        return host_owner_subject() if login == OWNER_LOGIN else f"person/{login}"

    monkeypatch.setattr(hermes_acl_identity, "resolve_subject", _resolve)
    return True


def _profile_home(root: Path, name: str) -> Path:
    """A live named profile home: the identity marker every enumerator looks for."""
    home = root / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    return home


def _seed(db_path: Path, rows) -> None:
    db = SessionDB(db_path=db_path)
    try:
        for sid, owner, title, *rest in rows:
            source = rest[0] if rest else "desktop"
            db.create_session(sid, source=source, user_id=owner)
            db._conn.execute(
                "UPDATE sessions SET started_at = ?, title = ?, model = ? WHERE id = ?",
                (int(time.time()), title, "m", sid))
            db.append_message(sid, role="user", content=f"hello from {title}")
            db._conn.commit()
            db.end_session(sid, "done")
    finally:
        db.close()


@pytest.fixture
def homes(_isolated_home, registry):
    """Root store + Alice's and Bob's own stores, each seeded with its own rows.

    Alice ALSO has rows in the root store: a row scope alone would show them, so the listing
    below proves the STORE was switched, not merely filtered. Those rows are ``person/alice``
    stamped on purpose — the defect is the wrong file, and keeping a visible row in the wrong
    file is what makes "0 sessions" impossible to mistake for a pass.
    """
    root_db = _isolated_home / "state.db"
    alice_home = _profile_home(_isolated_home, ALICE_ROOT)
    bob_home = _profile_home(_isolated_home, BOB_ROOT)
    shared_home = _profile_home(_isolated_home, SHARED_ROOT)
    _seed(root_db, [
        ("root-owner-1", host_owner_subject(), "owner chat"),
        ("root-alice-1", ALICE, "alice chat left in the root store"),
    ])
    _seed(alice_home / "state.db", [("alice-1", ALICE, "alice own chat"),
                                    ("alice-2", ALICE, "alice second chat")])
    _seed(bob_home / "state.db", [("bob-1", BOB, "bob own chat")])
    # A SHARED profile's rows are stamped with whoever happened to run the turn there — on the
    # live host that is the owner's ``uid:1001``. Since the rule is "own stamps OR machine rows"
    # (МПД step 5), team work is the machine-authored part: card runs and cron ticks. A named
    # colleague's own chat in the common runtime stays visible to them alone.
    _seed(shared_home / "state.db", [("shared-1", SHARED_OWNER_STAMP, "team card run", "kanban"),
                                     ("shared-2", SHARED_OWNER_STAMP, "team cron tick", "cron")])
    return {"root": root_db, "alice": alice_home / "state.db", "bob": bob_home / "state.db",
            "shared": shared_home / "state.db"}


def _app():
    from hermes_cli.web_routers import profiles as profiles_routes
    from hermes_cli.web_routers.sessions import list_router, manage_router, search_router

    app = FastAPI()
    # The session routers first, then the profiles fan-out: both must answer a stale ``?profile=``
    # the same way, so the fixture mounts the same surface a browser talks to.
    for router in (list_router, search_router, manage_router,
                   profiles_routes.sessions_router, profiles_routes.router):
        app.include_router(router)
    return app


def _client(*, as_login=None):
    client = TestClient(_app())
    if as_login is not None:
        @client.app.middleware("http")
        async def _stamp(request, call_next):
            request.state.session = _Session(as_login)
            return await call_next(request)
    return client


def _ids(cli, path):
    body = cli.get(path).json()
    return {row["id"] for row in body["sessions"]}, body


# ────────────────────────────────────────────────────────────────────────────
# The defect: no ?profile= reads the caller's own store
# ────────────────────────────────────────────────────────────────────────────


def test_unprofiled_list_reads_the_callers_own_store(homes, multi_user, registry):
    """RED before the fix: this returned Alice's ROOT rows (or nothing at all)."""
    with _client(as_login="alice") as cli:
        ids, body = _ids(cli, "/api/sessions?limit=50")
    assert ids == {"alice-1", "alice-2"}
    assert "root-alice-1" not in ids
    assert {row["profile"] for row in body["sessions"]} == {ALICE_ROOT}


def test_unprofiled_list_never_shows_another_person(homes, multi_user, registry):
    with _client(as_login="bob") as cli:
        ids, body = _ids(cli, "/api/sessions?limit=50")
    assert ids == {"bob-1"}
    assert {row["profile"] for row in body["sessions"]} == {BOB_ROOT}


def test_unprofiled_stats_and_search_use_the_same_store(homes, multi_user, registry):
    """The other unprofiled reads must not answer from a different file than the list."""
    with _client(as_login="alice") as cli:
        assert cli.get("/api/sessions/stats").json()["total"] == 2
        hits = cli.get("/api/sessions/search?q=hello").json()["results"]
    assert {hit["session_id"] for hit in hits} == {"alice-1", "alice-2"}


def test_unprofiled_detail_opens_a_row_of_the_callers_own_store(homes, multi_user, registry):
    with _client(as_login="alice") as cli:
        assert cli.get("/api/sessions/alice-1").status_code == 200
        # A row that exists in the ROOT store but not in hers is a genuine miss, not a hit.
        assert cli.get("/api/sessions/root-alice-1").status_code == 404


# ────────────────────────────────────────────────────────────────────────────
# The boundaries that must NOT move
# ────────────────────────────────────────────────────────────────────────────


def test_named_profile_is_still_honoured(homes, multi_user, registry):
    with _client(as_login="alice") as cli:
        ids, _ = _ids(cli, f"/api/sessions?limit=50&profile={ALICE_ROOT}")
    assert ids == {"alice-1", "alice-2"}


def test_foreign_profile_answers_from_the_callers_own_store(homes, multi_user, registry):
    """A stale/foreign ``?profile=`` is answered from the caller's OWN store, never Bob's.

    The sidebar case: a client that kept another session's ``?profile=`` asked for a store this
    person may not read. Refusing it outright left the sidebar empty on every reload, so the
    name is narrowed to the caller's own root — the same answer an OMITTED profile gives. The
    row scope still runs: nothing of Bob's is reachable by list or by id.
    """
    with _client(as_login="alice") as cli:
        ids, body = _ids(cli, f"/api/sessions?limit=50&profile={BOB_ROOT}")
        assert cli.get(f"/api/sessions/bob-1?profile={BOB_ROOT}").status_code == 404
    assert ids == {"alice-1", "alice-2"}
    assert {row["profile"] for row in body["sessions"]} == {ALICE_ROOT}


def test_foreign_and_unprofiled_answers_are_the_same_request(homes, multi_user, registry):
    """The redirect exists so a stale tab shows what a fresh one shows — literally the same rows."""
    with _client(as_login="alice") as cli:
        stale, _ = _ids(cli, f"/api/sessions?limit=50&profile={BOB_ROOT}")
        fresh, _ = _ids(cli, "/api/sessions?limit=50")
        missing, missing_body = _ids(cli, "/api/sessions?limit=50&profile=01-no-such-profile")
        assert cli.get("/api/profiles/sessions?profile=01-no-such-profile").status_code == 200
    assert stale == fresh
    assert missing == fresh
    assert missing_body["total"] == len(fresh)


def test_foreign_profile_on_the_sidebar_route_is_answered_not_404(homes, multi_user, registry):
    """The fan-out routes 404'd on a name that was never on disk; they now use the same seam."""
    with _client(as_login="alice") as cli:
        response = cli.get(f"/api/profiles/sessions?profile={BOB_ROOT}")
    assert response.status_code == 200


def test_acl_off_keeps_the_launch_store(homes, monkeypatch, registry):
    """The shipped single-user default is untouched: the root store, as before."""
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: False)
    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: False)
    with _client() as cli:
        ids, _ = _ids(cli, "/api/sessions?limit=50")
    assert ids == {"root-owner-1", "root-alice-1"}


def test_owner_keeps_the_launch_store(homes, multi_user, registry):
    """The host owner's dashboard is unchanged — the launch store, and only its own rows.

    ``root-alice-1`` is stamped ``person/alice``, which is NOT an owner stamp even in the root
    store: the owner's row scope excluded it before this change too (verified against the
    pre-fix default), so the invariant is "same answer as before", not "every root row".
    """
    with _client(as_login=OWNER_LOGIN) as cli:
        ids, _ = _ids(cli, "/api/sessions?limit=50")
    assert ids == {"root-owner-1"}


def test_person_without_a_registry_profile_keeps_the_fail_closed_answer(homes, multi_user,
                                                                      _isolated_home):
    """No registry record → no own store → unchanged behaviour, and never a 404 for the list."""
    import hermes_acl_bindings as bindings

    path = _isolated_home / "acl" / "profile-bindings.json"
    path.write_text(json.dumps({
        "schema": bindings.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00",
        "written_by": "admin", "persons": [BOB_DOC],
    }), encoding="utf-8")
    bindings.reset_cache()
    with _client(as_login="alice") as cli:
        response = cli.get("/api/sessions?limit=50")
    assert response.status_code == 200
    ids = {row["id"] for row in response.json()["sessions"]}
    # Her stamps still admit her root rows; the store is simply not redirected.
    assert ids == {"root-alice-1"}


def test_unverified_caller_is_unchanged_and_closed(homes, multi_user, registry):
    with _client() as cli:
        body = cli.get("/api/sessions?limit=50").json()
    assert body["sessions"] == []


# ────────────────────────────────────────────────────────────────────────────
# A SHARED profile is a team RUNTIME, not a container of everybody's conversations
# ────────────────────────────────────────────────────────────────────────────
#
# The policy (МПД step 5) is "the profile is shared; the correspondence is not". The registry says
# which profiles are shared (``shared/service``), so row filtering consults that fact: a shared
# profile answers with the caller's OWN stamps plus MACHINE-authored rows (kanban, cron) — never
# with a colleague's human conversation, even in the same store. The host owner is not narrowed.


def test_shared_profile_machine_rows_are_readable_by_any_verified_person(homes, multi_user, registry):
    """Team work stays team work: card runs and cron ticks open for every verified person."""
    with _client(as_login="alice") as cli:
        ids, body = _ids(cli, f"/api/sessions?limit=50&profile={SHARED_ROOT}")
    assert ids == {"shared-1", "shared-2"}
    # Each row stays in its own profile — the listing never re-labels them into Alice's.
    assert {row["profile"] for row in body["sessions"]} == {SHARED_ROOT}
    assert body["total"] == 2


def test_shared_profile_answers_the_same_machine_rows_for_every_person(homes, multi_user, registry):
    """Machine work is one answer, not one answer per viewer."""
    with _client(as_login="bob") as cli:
        bob_ids, _ = _ids(cli, f"/api/sessions?limit=50&profile={SHARED_ROOT}")
    assert bob_ids == {"shared-1", "shared-2"}


def test_a_colleagues_human_chat_in_the_shared_store_stays_out(homes, multi_user, registry):
    """The profile is shared; the correspondence is not (МПД step 5).

    A ``desktop``/``local`` row another person wrote in the common runtime is a human
    conversation: Alice must not see it there, and must not see it even from her own profile.
    """
    db = SessionDB(db_path=homes["shared"])
    try:
        db.create_session("shared-bob-talk", source="desktop", user_id=BOB)
        conn = db._conn
        assert conn is not None
        conn.execute("UPDATE sessions SET started_at = ?, title = ?, model = ? WHERE id = ?",
                     (int(time.time()), "bob private chat", "m", "shared-bob-talk"))
        conn.commit()
        db.end_session("shared-bob-talk", "done")
    finally:
        db.close()
    with _client(as_login="alice") as cli:
        ids, _ = _ids(cli, f"/api/sessions?limit=50&profile={SHARED_ROOT}")
        assert cli.get(f"/api/sessions/shared-bob-talk?profile={SHARED_ROOT}").status_code == 404
    assert ids == {"shared-1", "shared-2"}


def test_shared_profile_row_opens_by_id(homes, multi_user, registry):
    with _client(as_login="alice") as cli:
        assert cli.get(f"/api/sessions/shared-1?profile={SHARED_ROOT}").status_code == 200
        assert cli.get(f"/api/sessions/shared-1/messages?profile={SHARED_ROOT}").status_code == 200


def test_shared_profile_list_does_not_leak_personal_rows(homes, multi_user, registry):
    """Opening the shared store must not become a way into anybody's personal profile."""
    with _client(as_login="alice") as cli:
        ids, _ = _ids(cli, f"/api/sessions?limit=50&profile={SHARED_ROOT}")
        # Negative controls: a personal store of another person stays closed, by list and by id.
        # Naming Bob's root narrows to Alice's own store (never Bob's), so the LIST is non-empty
        # by design while Bob's rows — and his store — stay out of reach entirely.
        foreign_ids, foreign_body = _ids(cli, f"/api/sessions?limit=50&profile={BOB_ROOT}")
        assert cli.get(f"/api/sessions/bob-1?profile={BOB_ROOT}").status_code == 404
        assert cli.get(f"/api/sessions/bob-1?profile={SHARED_ROOT}").status_code == 404
    assert ids == {"shared-1", "shared-2"}
    assert foreign_ids == {"alice-1", "alice-2"}
    assert {row["profile"] for row in foreign_body["sessions"]} == {ALICE_ROOT}


def test_shared_profile_named_by_a_reader_is_not_replaced(homes, multi_user, registry):
    """Acceptance 3: team-shared work stays exactly the store that was asked for."""
    with _client(as_login="alice") as cli:
        ids, body = _ids(cli, f"/api/sessions?limit=50&profile={SHARED_ROOT}")
        rows, _ = _ids(cli, f"/api/sessions?limit=50")
    assert ids == {"shared-1", "shared-2"}
    assert {row["profile"] for row in body["sessions"]} == {SHARED_ROOT}
    assert ids != rows  # the shared answer is NOT silently swapped for her personal one


def test_shared_profile_shows_an_unverified_caller_only_machine_rows(homes, multi_user, registry):
    """Fail closed for HUMAN rows: no verified identity, no owner scope, no personal transcript.

    Known divergence from the written contract (limitation О-1, card ``t_a5bc8eec``): the contract
    in ``hermes_acl_scope.py`` says an empty scope means "no rows", while a registry-shared store
    currently answers with its MACHINE rows (``SharedRowScope(stamps=())``). Those rows carry no
    human author, so this is a widening of team material only — pinned here so the wave does not
    label the behaviour accidental, and so О-1 owns changing it.
    """
    with _client() as cli:
        body = cli.get(f"/api/sessions?limit=50&profile={SHARED_ROOT}").json()
    # Machine rows only: nothing of Alice's or Bob's own conversation is reachable anonymously.
    assert {row["id"] for row in body["sessions"]} <= {"shared-1", "shared-2"}
    assert {row["id"] for row in body["sessions"]}.isdisjoint({"alice-1", "alice-2", "bob-1"})

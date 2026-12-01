"""A registry-SHARED profile is a team RUNTIME, not a container of everybody's conversations.

The owner's rule (МПД step 5, restated for this card): the profile is shared; the
correspondence is not. In a shared profile a person sees

* their own rows (their own chat in the common runtime), and
* machine-authored rows — kanban card runs, cron ticks, one-shot runs (no human author
  to protect, whoever's OS account happened to run them),

and NOT a colleague's human conversation, even though it sits in the same store.

The host owner is never narrowed: the shared runtime is theirs.

These tests pin the row rule at the two seams that decide it — ``row_scope`` (the SQL arm
walked by every listing/count/usage query) and ``row_outside`` (the single-row gate of the
detail/export routes) — plus the shared-scope object itself.
"""

from __future__ import annotations

import pytest

from hermes_state_owner_scope import MACHINE_SOURCES, SharedRowScope, owner_arm

ALICE = "person/alice"
BOB = "person/bob"
SHARED = "02-hermes-platform"
PERSONAL = "01-alice"


@pytest.fixture
def registry(monkeypatch):
    """A registry where ``02-hermes-platform`` is shared and ``01-alice`` is alice's own."""
    from hermes_cli.web_routers import _session_acl as session_acl

    monkeypatch.setattr(session_acl, "profile_is_shared", lambda profile: profile == SHARED)
    monkeypatch.setattr(session_acl, "scope_is_host_owner", lambda scope: False)
    return session_acl


@pytest.fixture
def as_host_owner(registry, monkeypatch):
    """Make the caller the host owner's stamp set."""
    monkeypatch.setattr(registry, "scope_is_host_owner", lambda scope: "uid:1001" in tuple(scope or ()))
    return registry


# ---------------------------------------------------------------------------
# the scope object: the SQL arm it renders
# ---------------------------------------------------------------------------


class TestSharedRowScopeArm:
    def test_own_stamps_or_machine_sources(self):
        scope = SharedRowScope(stamps=(ALICE, "tg:111"))
        sql, params = owner_arm("s.user_id", scope, "s.source")
        assert sql == (
            "(COALESCE(s.user_id, '') IN (?, ?) "
            "OR COALESCE(s.source, '') IN (?, ?, ?, ?))"
        )
        assert params == [ALICE, "tg:111", *MACHINE_SOURCES]

    def test_an_empty_scope_admits_machine_rows_only(self):
        # Fail closed: no identity is never "everything" — the machine seam is not a person.
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=()), "s.source")
        assert "s.user_id" not in sql
        assert params == list(MACHINE_SOURCES)

    def test_machine_sources_come_from_what_is_actually_stored(self):
        # Enumerated from the live stores on 2026-12-01 (kanban 1153 / oneshot 145 / cron 86 /
        # api_server 5 rows); `local`, `telegram`, `gui`, `tui`, `desktop` are HUMAN sources and
        # must never be whitelisted. See the card report for the counted evidence.
        assert set(MACHINE_SOURCES) == {"kanban", "cron", "oneshot", "api_server"}
        for human in ("local", "telegram", "gui", "tui", "desktop", "probe"):
            assert human not in MACHINE_SOURCES

    def test_a_plain_scope_is_still_the_exact_in_list(self):
        sql, params = owner_arm("s.user_id", [ALICE, BOB])
        assert sql == "COALESCE(s.user_id, '') IN (?, ?)"
        assert params == [ALICE, BOB]


# ---------------------------------------------------------------------------
# row_scope: what a listing of a shared store is allowed to walk
# ---------------------------------------------------------------------------


class TestRowScope:
    def test_acl_off_stays_unscoped(self, registry):
        assert registry.row_scope(None, SHARED) is None

    def test_a_personal_profile_keeps_the_exact_scope(self, registry):
        assert registry.row_scope([ALICE], PERSONAL) == [ALICE]
        assert registry.row_scope([], PERSONAL) == []

    def test_a_shared_profile_yields_the_row_rule_not_the_store(self, registry):
        scope = registry.row_scope([ALICE], SHARED)
        assert isinstance(scope, SharedRowScope)
        assert scope.stamps == (ALICE,)
        # Not ``None``: the whole store is NOT in scope for a non-owner.
        assert scope is not None

    def test_the_host_owner_keeps_the_whole_shared_store(self, as_host_owner):
        assert as_host_owner.row_scope(["uid:1001"], SHARED) is None

    def test_the_host_owner_is_still_narrowed_in_a_personal_profile(self, as_host_owner):
        # Multi-user must not promote the host owner to a universal reader of personal
        # stores: their own stamps decide there, exactly as before.
        assert as_host_owner.row_scope(["uid:1001"], PERSONAL) == ["uid:1001"]

    def test_an_empty_scope_in_a_shared_profile_still_yields_the_rule(self, registry):
        scope = registry.row_scope([], SHARED)
        assert isinstance(scope, SharedRowScope) and scope.stamps == ()


# ---------------------------------------------------------------------------
# row_outside: the single-row gate agrees with the listing
# ---------------------------------------------------------------------------


class TestRowOutside:
    def test_own_row_is_visible(self, registry):
        row = {"user_id": ALICE, "source": "local"}
        assert registry.row_outside(row, [ALICE], SHARED) is False

    def test_a_colleagues_conversation_stays_out(self, registry):
        row = {"user_id": BOB, "source": "local"}
        assert registry.row_outside(row, [ALICE], SHARED) is True

    def test_a_machine_row_is_visible(self, registry):
        row = {"user_id": "uid:1001", "source": "kanban"}
        assert registry.row_outside(row, [ALICE], SHARED) is False

    def test_a_machine_row_with_no_source_is_not_guessed_in(self, registry):
        # An unlabelled row with a foreign stamp is not machine work by default.
        row = {"user_id": BOB}
        assert registry.row_outside(row, [ALICE], SHARED) is True

    def test_the_host_owner_reads_every_row_of_the_shared_store(self, as_host_owner):
        row = {"user_id": BOB, "source": "local"}
        assert as_host_owner.row_outside(row, ["uid:1001"], SHARED) is False

    def test_a_personal_profile_is_unchanged(self, registry):
        assert registry.row_outside({"user_id": ALICE}, [ALICE], PERSONAL) is False
        assert registry.row_outside({"user_id": BOB}, [ALICE], PERSONAL) is True

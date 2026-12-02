"""A registry-SHARED profile is a team RUNTIME, not a container of everybody's conversations.

The owner's rule (МПД step 5, restated for this card): the profile is shared; the
correspondence is not. In a shared profile a person sees

* their own rows (their own chat in the common runtime), and
* machine-authored rows — kanban card runs and cron ticks, which carry no human author to
  protect, whoever's OS account happened to run them,

and NOT a colleague's human conversation, even though it sits in the same store. A one-shot
run or a dashboard (``api_server``) chat is a HUMAN source: it is visible to its own stamp
holder only, never to a colleague.

The host owner is never narrowed: the shared runtime is theirs.

These tests pin the row rule at the two seams that decide it — ``row_scope`` (the SQL arm
walked by every listing/count/usage query) and ``row_outside`` (the single-row gate of the
detail/export routes) — plus the shared-scope object itself.
"""

from __future__ import annotations

import pytest

from hermes_state_owner_scope import (
    HUMAN_SOURCES_NEVER_MACHINE,
    MACHINE_SOURCES,
    SharedRowScope,
    classified_sources,
    owner_arm,
    unclassified_sources,
)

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
        machine_marks = ", ".join("?" for _ in MACHINE_SOURCES)
        assert sql == (
            "(COALESCE(s.user_id, '') IN (?, ?) "
            f"OR COALESCE(s.source, '') IN ({machine_marks}))"
        )
        assert params == [ALICE, "tg:111", *MACHINE_SOURCES]

    def test_an_empty_scope_admits_machine_rows_only(self):
        # Fail closed: no identity is never "everything" — the machine seam is not a person.
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=()), "s.source")
        assert "s.user_id" not in sql
        assert params == list(MACHINE_SOURCES)

    def test_machine_sources_come_from_evidence_not_from_names(self):
        # Counted read-only across every live store on 2026-12-02 (root + all profile stores,
        # ``sessions``): kanban 1043 rows all stamped ``uid:1001`` (the dispatcher's worker
        # account), cron 108 rows all stamped ``cron-owner``. Both carry no human author.
        # ``probe`` (1 row, empty stamp, id ``probe-ops13-note-1``) is an operational probe run
        # against the store, not a person's conversation — see hermes_state_owner_scope.
        assert set(MACHINE_SOURCES) == {"kanban", "cron", "probe"}

    def test_human_sources_are_never_whitelisted(self):
        # Each of these writes rows with a HUMAN stamp — or, for api_server, a stamp (``api``)
        # that does not even identify the person. Whichever it is, the source is somebody's
        # conversation and must obey the ordinary "own stamp" rule, not the machine seam.
        # ``local`` 175, ``telegram`` 65, ``gui`` 20, ``tui`` 4, ``desktop`` 2 rows live;
        # ``oneshot`` 125 and ``api_server`` 46 are the two the defect re-opened.
        for human in HUMAN_SOURCES_NEVER_MACHINE:
            assert human not in MACHINE_SOURCES, f"{human} must not be a machine source"
        for human in ("local", "telegram", "gui", "tui", "desktop", "oneshot", "api_server"):
            assert human not in MACHINE_SOURCES

    def test_the_two_lists_do_not_intersect(self):
        # A source in both lists would make the machine seam and the human rule contradict each
        # other; the test pins the disjointness that the evidence comments claim.
        assert set(MACHINE_SOURCES) & set(HUMAN_SOURCES_NEVER_MACHINE) == set()

    def test_probe_is_classified_as_machine(self):
        # L1 of the card: ``probe`` used to be in NEITHER list ("neutral by omission"). It is now
        # pinned as a machine source, so the policy is total, not partial.
        assert "probe" in MACHINE_SOURCES

    def test_every_live_source_is_classified(self):
        # The completeness test: take the sources a store actually holds and assert none falls
        # through the policy gap. Uses a realistic fixture set (every source seen live on
        # 2026-12-02); a new unclassified source fails here.
        live = {"kanban", "local", "oneshot", "cron", "telegram", "api_server", "gui",
                "tui", "desktop", "probe"}
        assert unclassified_sources(live) == []
        assert set(live) <= classified_sources()
        # And a genuinely unknown source IS caught (the red condition of the guard).
        assert unclassified_sources(live | {"brand_new_surface"}) == ["brand_new_surface"]


    def test_a_plain_scope_is_still_the_exact_in_list(self):
        sql, params = owner_arm("s.user_id", [ALICE, BOB])
        assert sql == "COALESCE(s.user_id, '') IN (?, ?)"
        assert params == [ALICE, BOB]


# ---------------------------------------------------------------------------
# the two sources the defect re-opened: excluded one by one
# ---------------------------------------------------------------------------


class TestFormerlyWhitelistedHumanSources:
    """``oneshot`` and ``api_server`` used to be machine sources; a colleague could read them.

    Each test names ONE source, so a mutation that puts it back reddens exactly that test.
    """


    def test_a_foreign_oneshot_row_is_not_visible(self, registry):
        # A one-shot chat the owner ran by hand: stamped ``uid:1001``, i.e. a person's row.
        row = {"user_id": "uid:1001", "source": "oneshot"}
        assert registry.row_outside(row, [ALICE], SHARED) is True

    def test_a_foreign_api_server_row_is_not_visible(self, registry):
        # The dashboard chat: stamped ``api`` — not an identity at all, so nobody can claim it.
        row = {"user_id": "api", "source": "api_server"}
        assert registry.row_outside(row, [ALICE], SHARED) is True

    def test_a_kanban_row_is_still_visible(self, registry):
        # The machine seam must keep working: a card run has no human author to protect.
        row = {"user_id": "uid:1001", "source": "kanban"}
        assert registry.row_outside(row, [ALICE], SHARED) is False

    def test_a_cron_row_is_still_visible(self, registry):
        row = {"user_id": "cron-owner", "source": "cron"}
        assert registry.row_outside(row, [ALICE], SHARED) is False

    def test_the_owner_still_sees_own_oneshot(self, registry):
        # Excluding a source from the MACHINE list does not hide a person's OWN row: the
        # ordinary "own stamp" arm still admits it.
        row = {"user_id": ALICE, "source": "oneshot"}
        assert registry.row_outside(row, [ALICE], SHARED) is False

    def test_the_sql_arm_never_names_a_human_source(self):
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=(ALICE,)), "s.source")
        for human in HUMAN_SOURCES_NEVER_MACHINE:
            assert human not in params, f"{human} leaked into the machine SQL arm"
            assert human not in sql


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

    def test_acl_off_walks_the_whole_store_whatever_the_sources(self):
        # Criterion 4 of the card: single-user mode must not lose a row. ``None`` is the
        # unscoped call — the legacy query, byte-identical, no source list involved.
        assert owner_arm("s.user_id", None) == ("", [])
        assert owner_arm("s.user_id", None, "s.source") == ("", [])
        # And MACHINE_SOURCES cannot shorten it: the list is never consulted unscoped.
        assert "kanban" not in owner_arm("s.user_id", None)[0]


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

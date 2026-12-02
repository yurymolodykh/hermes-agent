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
    stamp_trim_sql,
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
        # The stamp normalisation is asked of the module, not re-spelled here: a test that copies
        # the expression cannot notice when the module's normalisation changes.
        stamp_expr = stamp_trim_sql("s.user_id")
        assert sql.startswith(
            f"(COALESCE(s.user_id, '') IN (?, ?) "
            f"OR (COALESCE(s.source, '') IN ({machine_marks}) AND "
        )
        # The machine half is NARROWED by "this stamp names no person": the narrower claim wins.
        assert f"{stamp_expr} IN (" in sql.split(" OR ")[1]
        assert "substr(LOWER(" in sql
        assert "LIKE" not in sql, "prefix matching must not depend on case_sensitive_like"
        assert params[:2] == [ALICE, "tg:111"]
        assert params[2:2 + len(MACHINE_SOURCES)] == list(MACHINE_SOURCES)
        assert "uid:" in params and "cron-owner" in params

    def test_an_empty_scope_admits_machine_rows_only(self):
        # Fail closed: no identity is never "everything" — the machine seam is not a person.
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=()), "s.source")
        assert sql.startswith("(COALESCE(s.source, '') IN (")
        assert "AND" in sql and "substr(LOWER(" in sql
        assert params[:len(MACHINE_SOURCES)] == list(MACHINE_SOURCES)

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


# ---------------------------------------------------------------------------
# the human stamp is the NARROWER claim: it always beats the machine source
# ---------------------------------------------------------------------------
#
# О-3 of the acceptance of ``t_45040aed``: the rule used to be "source first", so a row with a
# machine ``source`` AND a person's ``user_id`` was admitted to everybody's shared-profile
# listing. Live count of such rows on 2026-12-01: 0, so nothing is hidden today — but one future
# producer is enough. The two directions below are pinned in BOTH seams (the SQL arm executed
# against a real table, and the single-row gate), and the stamp classifier is executed against
# the SQL predicate so a future edit cannot move one without the other.


def _scope_table(sql: str, params, rows) -> list[str]:
    """Run the arm against a real ``sessions``-shaped table; return the visible ids."""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT, source TEXT)")
        conn.executemany(
            "INSERT INTO sessions (id, user_id, source) VALUES (?, ?, ?)",
            [(sid, stamp, source) for sid, stamp, source in rows],
        )
        cursor = conn.execute(f"SELECT id FROM sessions s WHERE {sql} ORDER BY id", params)
        return [row[0] for row in cursor.fetchall()]
    finally:
        conn.close()


#: One table, every combination the two rules can meet in. Ids say what the row is.
ROWS = (
    ("machine-no-stamp", "uid:1001", "kanban"),      # the dispatcher's own run
    ("machine-cron", "cron-owner", "cron"),          # the scheduler
    ("machine-human", BOB, "kanban"),                # <- О-3: machine source, a PERSON's stamp
    ("machine-human-tg", "tg:777", "cron"),          # <- О-3 through the other machine source
    ("human-own", ALICE, "local"),
    ("human-foreign", BOB, "local"),
    ("machine-bare-api", "api", "kanban"),           # anonymous dashboard principal on kanban
    ("machine-empty-stamp", "", "cron"),             # unlabelled legacy machine row
)


class TestHumanStampBeatsMachineSource:
    def test_a_machine_run_stamped_by_a_person_is_not_the_teams(self, registry):
        """(a) machine source + a HUMAN author -> a colleague does not see the row, its owner does."""
        foreign = {"user_id": BOB, "source": "kanban"}
        assert registry.row_outside(foreign, [ALICE], SHARED) is True
        # The person it is stamped with still sees it: the ordinary own-stamp arm admits it.
        assert registry.row_outside(foreign, [BOB], SHARED) is False
        # Both machine sources, and a Telegram-shaped stamp, behave the same way.
        assert registry.row_outside({"user_id": "tg:777", "source": "cron"}, [ALICE], SHARED) is True

    def test_a_machine_run_with_a_service_stamp_is_still_visible(self, registry):
        """(b) machine source + a SERVICE stamp -> the team sees it (the rule must not flip over)."""
        assert registry.row_outside({"user_id": "uid:1001", "source": "kanban"}, [ALICE], SHARED) is False
        assert registry.row_outside({"user_id": "cron-owner", "source": "cron"}, [ALICE], SHARED) is False
        assert registry.row_outside({"user_id": "api", "source": "kanban"}, [ALICE], SHARED) is False
        assert registry.row_outside({"user_id": "", "source": "cron"}, [ALICE], SHARED) is False

    def test_the_listing_sql_answers_the_same_way(self):
        """The SQL arm (executed against a real table) hides the human-stamped machine rows too."""
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=(ALICE,)), "s.source")
        visible = _scope_table(sql, params, ROWS)
        assert "machine-human" not in visible, "О-3: a machine row with a person's stamp leaked to the team"
        assert "machine-human-tg" not in visible
        assert "human-foreign" not in visible
        # Own row and every service-stamped machine row stay visible.
        assert set(visible) == {
            "human-own", "machine-no-stamp", "machine-cron", "machine-bare-api",
            "machine-empty-stamp",
        }

    def test_the_listing_and_the_gate_give_one_answer_for_every_python_whitespace(self, registry):
        """PROPERTY, not samples: for EVERY character ``str.strip`` removes, listing == gate.

        The defect this pins has been reproduced twice from a hand-written sample: SQL compared a
        normalised-by-hand column while Python used ``str.strip``, so a service stamp padded with a
        character the list forgot (``' uid:1001'``, then ``'\\xa0uid:1001'``) vanished from the
        listing while the detail route happily opened it. Samples cannot close a class; the loop
        below enumerates the class itself, so a future whitespace code point cannot slip through.
        """
        from hermes_state_owner_scope import STAMP_WHITESPACE

        whitespace = [chr(code) for code in range(0x110000) if chr(code).isspace()]
        # The module's class IS the standard library's class — not a subset someone typed out.
        assert tuple(whitespace) == STAMP_WHITESPACE
        cases = []  # (stamp, must_stay_visible): a service stamp padded with it, and a person's
        for ch in whitespace:
            cases += [
                (f"{ch}uid:1001", True),
                (f"uid:1001{ch}", True),
                (f"{ch}uid:1001{ch}", True),
                (f"{ch}api", True),
                (f"{ch}cron-owner", True),
                (f"{ch}", True),
                (f"{ch}person/bob", False),
                (f"person/bob{ch}", False),
            ]
        for stamp, must_stay_visible in cases:
            rows = [("r", stamp, "kanban")]
            sql, params = owner_arm("s.user_id", SharedRowScope(stamps=(ALICE,)), "s.source")
            listed = _scope_table(sql, params, rows) == ["r"]
            gate_open = registry.row_outside({"user_id": stamp, "source": "kanban"}, [ALICE],
                                             SHARED) is False
            assert listed == gate_open, (
                f"{stamp!r}: listing says visible={listed}, gate says openable={gate_open}"
            )
            assert listed is must_stay_visible, (
                f"{stamp!r} (codepoint {ord(stamp.strip()[:1] or stamp[:1]):#06x}): expected "
                f"visible={must_stay_visible}, got {listed}"
            )

    def test_an_unidentified_caller_also_gets_no_human_stamped_machine_row(self):
        """The fail-closed empty scope keeps the same narrowing (machine + nobody, not machine)."""
        sql, params = owner_arm("s.user_id", SharedRowScope(stamps=()), "s.source")
        visible = _scope_table(sql, params, ROWS)
        assert set(visible) == {
            "machine-no-stamp", "machine-cron", "machine-bare-api", "machine-empty-stamp",
        }

    def test_the_stamp_classifier_and_the_sql_predicate_cannot_disagree(self):
        """Both readings of "no person" executed over the same stamps — one table, one answer."""
        import sqlite3

        from hermes_state_owner_scope import is_human_stamp, service_stamp_sql

        stamps = sorted({stamp for _sid, stamp, _source in ROWS} | {
            "system", "tool", "system:tick", "svc:gateway", "service:cron", "cron:nightly",
            "uid:0", "person/alice", "tg:543447681", "449439313", "basic:yury", "cron-ownering",
            # Edge values: the SQL arm used to compare untrimmed text while Python stripped it,
            # so a service stamp with stray whitespace read as a PERSON in SQL (row hidden from
            # the listing) and as MACHINE in Python (row openable by id) — the two seams of one
            # rule gave two answers for one row.
            " uid:1001", "uid:1001 ", " uid:1001 ", "uid:1001\t", "\tapi", "api ", " system ",
            "cron-owner ", "\nsystem:tick ", ' "" ', " SYSTEM ", "System:backup",
        })
        sql, params = service_stamp_sql("stamp")
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE t (stamp TEXT)")
            conn.executemany("INSERT INTO t VALUES (?)", [(stamp,) for stamp in stamps])
            by_sql = {row[0] for row in conn.execute(f"SELECT stamp FROM t WHERE {sql}", params)}
        finally:
            conn.close()
        by_python = {stamp for stamp in stamps if not is_human_stamp(stamp)}
        assert by_sql == by_python, (
            "the SQL predicate and is_human_stamp disagree: "
            f"sql-only={sorted(by_sql - by_python)} python-only={sorted(by_python - by_sql)}"
        )
        # And the classification itself, so the expectation is stated rather than derived.
        assert {
            "", "api", "system", "tool", "cron-owner", "uid:1001", "uid:0",
            "system:tick", "svc:gateway", "service:cron", "cron:nightly",
        } <= by_python
        # Whitespace never changes the verdict: a padded service stamp is still the service's.
        for padded in (" uid:1001", "uid:1001 ", " uid:1001 ", "uid:1001\t", "\tapi", "api ",
                       " system ", "cron-owner ", "\nsystem:tick ", "System:backup"):
            assert padded in by_python, f"{padded!r} must still read as the runtime's own stamp"
        # The exact arm is case-SENSITIVE, as Python is: "SYSTEM" is not "system". An
        # unrecognised stamp therefore stays with its author (fail-closed), in BOTH arms.
        for human in (ALICE, BOB, "tg:777", "person/alice", "449439313", "basic:yury",
                      "cron-ownering", '""', " SYSTEM "):
            assert is_human_stamp(human) is True, f"{human!r} must count as a person"
            assert human not in by_sql, f"{human!r} leaked into the SQL 'no person' arm"

    def test_the_stamp_classifier_and_the_sql_predicate_agree_on_every_python_whitespace(self):
        """The SQL predicate and ``is_human_stamp`` answer the same for EVERY ``str.isspace()`` char.

        The previous version of this check fed a remembered sample (space, tab, newline), which is
        exactly how an NBSP- or ideographic-space-padded service stamp read as MACHINE in Python
        (row openable by id) and as a PERSON in SQL (row missing from the listing). The class is
        enumerated here, so the two arms cannot be built from different definitions of whitespace.
        """
        import sqlite3

        from hermes_state_owner_scope import is_human_stamp, service_stamp_sql

        from hermes_state_owner_scope import STAMP_WHITESPACE

        whitespace = [chr(code) for code in range(0x110000) if chr(code).isspace()]
        assert tuple(whitespace) == STAMP_WHITESPACE, "the module's whitespace class drifted"
        stamps = []
        for ch in whitespace:
            stamps += [f"{ch}uid:1001", f"uid:1001{ch}", f"{ch}uid:1001{ch}", f"{ch}api",
                       f"api{ch}", f"{ch}cron-owner", f"{ch}person/bob", f"person/bob{ch}", f"{ch}"]
        sql, params = service_stamp_sql("stamp")
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE TABLE t (stamp TEXT)")
            conn.executemany("INSERT INTO t VALUES (?)", [(stamp,) for stamp in stamps])
            by_sql = {row[0] for row in conn.execute(f"SELECT stamp FROM t WHERE {sql}", params)}
        finally:
            conn.close()
        by_python = {stamp for stamp in stamps if not is_human_stamp(stamp)}
        assert by_sql == by_python, (
            "the SQL predicate and is_human_stamp disagree on a Python-whitespace character: "
            f"sql-only={sorted(by_sql - by_python)} python-only={sorted(by_python - by_sql)}"
        )
        # Direction, stated rather than derived: padded SERVICE stamps are the runtime's,
        # padded PERSON stamps stay the person's.
        for ch in whitespace:
            for stamp in (f"{ch}uid:1001", f"uid:1001{ch}", f"{ch}api", f"{ch}cron-owner"):
                assert stamp in by_python, f"{stamp!r} must read as the runtime's own stamp"
            for stamp in (f"{ch}person/bob", f"person/bob{ch}"):
                assert is_human_stamp(stamp) is True, f"{stamp!r} must stay a person's row"
                assert stamp not in by_sql, f"{stamp!r} leaked into the SQL 'no person' arm"

    def test_an_unrecognised_stamp_is_treated_as_a_person(self):
        """Fail-closed: a new principal nobody listed loses team visibility, it does not gain it."""
        from hermes_state_owner_scope import is_human_stamp

        for unknown in ("person/new.colleague", "oauth:xyz", "tg:1", "123456"):
            assert is_human_stamp(unknown) is True

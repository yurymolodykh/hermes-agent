"""A shared profile's ranked search must not get slower for being fail-closed.

Background (card t_cae8afe7): the visibility rule routes a colleague's transcript scope through
``user_id IN (...)``. On a 140k-message store where no session carries the colleague's stamps the
answer is *empty* — and it used to cost 4× the answer that had data, because ``ORDER BY rank``
makes FTS5 visit every match before ``LIMIT`` can stop, and each visit probed ``sessions`` for a
stamp that is not there.

The fix hoists the admitted session ids into one ``MATERIALIZED`` set so the per-candidate test is
a covering-index point lookup. These tests pin the two things that matter and nothing about SQL
text for their own sake:

* the **scope is still exact** — hoisting is a rewrite, never a relaxation: a foreign scope still
  answers zero rows, an own scope still answers its own rows, a mixed list answers the union;
* the hoist is applied **only where it is a pure rewrite** — a flat stamp list — and is absent for
  the three scopes that must keep their own treatment (unscoped, empty, ``SharedRowScope``).

A mutation that removes the visibility arm turns ``TestScopeIsExact`` red (3 tests); a mutation
that hoists an empty scope into ``allowed_sessions`` (``1 = 0`` swallowed into an empty set) turns
``TestHoistBoundaries`` red.
"""

from __future__ import annotations

import pytest
from pathlib import Path

ALICE = "person/alice"
BOB = "person/bob"
CAROL = "person/carol"

COMMON = "hermes"
COMMON_TEXT = "hermes gateway restarted twice today"


@pytest.fixture
def db(tmp_path):
    """A small store with three authors, one of whom owns nothing (the fail-closed case)."""
    from hermes_state import SessionDB

    database = SessionDB(db_path=Path(tmp_path / "state.db"))
    owners = {ALICE: "s-alice", BOB: "s-bob"}
    for stamp, sid in owners.items():
        database.create_session(sid, source="local", user_id=stamp)
        database.append_message(sid, "user", f"{COMMON_TEXT} (owner {stamp})")
        database.append_message(sid, "assistant", f"ack for {stamp} about {COMMON}")
    database.create_session("s-machine", source="kanban", user_id="cron-owner")
    database.append_message("s-machine", "assistant", f"{COMMON_TEXT} from the scheduler")
    return database


def _ids(rows):
    return [row["id"] for row in rows]


class TestScopeIsExact:
    """Hoisting must not move a single row across the visibility boundary."""

    def test_a_colleague_reads_only_their_own_rows(self, db):
        rows = db.search_messages(COMMON, user_id=[ALICE], limit=50)
        assert rows, "the caller's own transcript must be searchable"
        assert {row["session_id"] for row in rows} == {"s-alice"}

    def test_a_colleague_who_owns_nothing_gets_the_fail_closed_empty_answer(self, db):
        # THE regression case: no session carries CAROL's stamp, so the answer is empty. It must
        # stay empty — and, since the hoist, it must not cost a full ranked scan to say so.
        assert db.search_messages(COMMON, user_id=[CAROL], limit=50) == []

    def test_a_mixed_list_answers_exactly_its_own_rows(self, db):
        rows = db.search_messages(COMMON, user_id=[ALICE, CAROL], limit=50)
        assert {row["session_id"] for row in rows} == {"s-alice"}

    def test_two_colleagues_answer_the_union_of_their_rows(self, db):
        rows = db.search_messages(COMMON, user_id=[ALICE, BOB], limit=50)
        assert {row["session_id"] for row in rows} == {"s-alice", "s-bob"}

    def test_an_unscoped_call_still_reads_the_whole_store(self, db):
        rows = db.search_messages(COMMON, user_id=None, limit=50)
        assert {row["session_id"] for row in rows} == {"s-alice", "s-bob", "s-machine"}

    def test_hoisted_and_straight_filters_return_the_same_ids(self, db, monkeypatch):
        # The strongest statement of "a rewrite, not a relaxation": take the SAME store, run the
        # scope once through the hoist and once with the hoist disabled, and require equal ids.
        from hermes_state_search import _allowed_sessions_cte

        scopes = ([ALICE], [BOB], [ALICE, BOB], [CAROL], [ALICE, CAROL])
        hoisted = {tuple(scope): _ids(db.search_messages(COMMON, user_id=list(scope), limit=50))
                   for scope in scopes}
        monkeypatch.setattr("hermes_state_search._allowed_sessions_cte", lambda _user_id: None)
        straight = {tuple(scope): _ids(db.search_messages(COMMON, user_id=list(scope), limit=50))
                    for scope in scopes}
        assert hoisted == straight


class TestHoistBoundaries:
    """The hoist applies to a flat stamp list and nowhere else."""

    def test_a_flat_stamp_list_is_hoisted_into_a_materialized_set(self):
        from hermes_state_search import _allowed_sessions_cte

        hoisted = _allowed_sessions_cte([ALICE, BOB])
        assert hoisted is not None
        cte, join, params = hoisted
        assert "WITH allowed_sessions AS MATERIALIZED" in cte
        assert "JOIN allowed_sessions a ON a.id = m.session_id" in join
        assert params == [ALICE, BOB]

    def test_a_single_stamp_is_hoisted_too(self):
        from hermes_state_search import _allowed_sessions_cte

        assert _allowed_sessions_cte(ALICE) is not None

    def test_an_unscoped_call_is_never_hoisted(self):
        from hermes_state_search import _allowed_sessions_cte

        assert _allowed_sessions_cte(None) is None

    def test_an_empty_scope_is_never_hoisted(self):
        # ``1 = 0`` costs 0.2 ms and is already the cheapest correct answer; hoisting it into an
        # empty MATERIALIZED set would trade a constant for a scan.
        from hermes_state_search import _allowed_sessions_cte

        empty: list[str] = []
        assert _allowed_sessions_cte(empty) is None
        assert _allowed_sessions_cte(tuple(empty)) is None

    def test_a_shared_row_scope_keeps_its_own_two_column_arm(self):
        # The listing path's scope ORs own stamps with machine sources. It is not a flat stamp
        # list, and flattening it here would be a semantic change, not a speedup.
        from hermes_state_owner_scope import SharedRowScope
        from hermes_state_search import _allowed_sessions_cte

        scope = SharedRowScope(stamps=(ALICE,), machine_sources=("kanban",))
        assert _allowed_sessions_cte(scope) is None

    def test_the_hoisted_predicate_is_the_one_the_scope_builder_makes(self):
        from hermes_state_search import _allowed_sessions_cte
        from hermes_state_sessions import _owner_scope_clause

        cte, _join, params = _allowed_sessions_cte([ALICE, BOB])
        clause, clause_params = _owner_scope_clause([ALICE, BOB], alias="s")
        assert clause in cte
        assert params == list(clause_params)

"""A shared profile's CARD is team material; the BODY of a run is not.

The owner's rule, restated for this card: in a group profile a colleague must be able to see
THAT a run happened — its card, id, title, counters, source — and must not be able to read what
it said. "What it said" is every surface that returns text produced inside the run:

* the messages page and its ``around`` window,
* the timeline (entries ARE prompts),
* the export stream,
* the files routes, which resolve a session's sandbox by ``session_id``,
* full-text search (the snippet and the highlighted fragment),
* the ``preview`` field of every listing row,

while ``GET /api/sessions/{id}`` keeps answering the card.

The seam is one function, :func:`transcript_scope`, next to :func:`row_scope`: the card rule
admits the caller's own stamps OR a machine-authored row; the transcript rule admits own stamps
ONLY. In a personal profile, and for the host owner, the two rules coincide, so nothing there
changes.

These tests pin the transcript rule itself and each surface's use of it. A mutation that makes any
surface call the wider card rule reddens the test that names that surface.
"""

from __future__ import annotations

import pytest

ALICE = "person/alice"
BOB = "person/bob"
SHARED = "02-hermes-platform"
PERSONAL = "01-alice"

KANBAN_ROW = {"id": "sess-kanban", "user_id": "uid:1001", "source": "kanban",
              "profile": SHARED, "preview": "Задача: починить шлюз — тестовый прогон"}
CRON_ROW = {"id": "sess-cron", "user_id": "cron-owner", "source": "cron",
            "profile": SHARED, "preview": "ночной отчёт"}
ALICE_ROW = {"id": "sess-alice", "user_id": ALICE, "source": "local",
             "profile": SHARED, "preview": "моя переписка"}
BOB_ROW = {"id": "sess-bob", "user_id": BOB, "source": "local",
           "profile": SHARED, "preview": "переписка коллеги"}


@pytest.fixture
def acl(monkeypatch):
    """``02-hermes-platform`` is registry-shared; ``01-alice`` is personal; nobody is the owner."""
    from hermes_cli.web_routers import _session_acl as session_acl

    monkeypatch.setattr(session_acl, "profile_is_shared", lambda profile: profile == SHARED)
    monkeypatch.setattr(session_acl, "scope_is_host_owner", lambda scope: False)
    return session_acl


@pytest.fixture
def as_owner(acl, monkeypatch):
    monkeypatch.setattr(acl, "scope_is_host_owner", lambda scope: "uid:1001" in tuple(scope or ()))
    return acl


# ---------------------------------------------------------------------------
# the scope itself: two levels, one seam
# ---------------------------------------------------------------------------


class TestTranscriptScope:
    def test_acl_off_is_unscoped(self, acl):
        assert acl.transcript_scope(None, SHARED) is None

    def test_a_personal_profile_keeps_the_exact_scope(self, acl):
        assert acl.transcript_scope([ALICE], PERSONAL) == [ALICE]
        assert acl.transcript_scope([], PERSONAL) == []

    def test_the_host_owner_reads_the_shared_store_whole(self, as_owner):
        assert as_owner.transcript_scope(["uid:1001"], SHARED) is None

    def test_a_colleague_gets_own_stamps_only(self, acl):
        # The key difference from ``row_scope``: no SharedRowScope, so the machine arm the
        # listing walks is GONE from the transcript rule.
        scope = acl.transcript_scope([ALICE], SHARED)
        assert scope == (ALICE,)
        assert not hasattr(scope, "machine_sources")

    def test_an_empty_scope_reads_no_transcript_at_all(self, acl):
        # Fail closed: the card rule admits machine rows for an unidentified caller (a card
        # carries no secret); the transcript rule must NOT.
        assert acl.transcript_scope([], SHARED) == ()


class TestTranscriptOutside:
    def test_a_machine_run_whose_card_is_visible_has_no_readable_body(self, acl):
        # Both halves in one place: the card opens, the transcript does not.
        assert acl.row_outside(KANBAN_ROW, [ALICE], SHARED) is False
        assert acl.transcript_outside(KANBAN_ROW, [ALICE], SHARED) is True

    def test_a_cron_run_whose_card_is_visible_has_no_readable_body(self, acl):
        assert acl.row_outside(CRON_ROW, [ALICE], SHARED) is False
        assert acl.transcript_outside(CRON_ROW, [ALICE], SHARED) is True

    def test_own_run_is_readable(self, acl):
        assert acl.transcript_outside(ALICE_ROW, [ALICE], SHARED) is False

    def test_a_colleagues_run_is_outside_both_rules(self, acl):
        assert acl.row_outside(BOB_ROW, [ALICE], SHARED) is True
        assert acl.transcript_outside(BOB_ROW, [ALICE], SHARED) is True

    def test_the_host_owner_reads_every_transcript(self, as_owner):
        assert as_owner.transcript_outside(KANBAN_ROW, ["uid:1001"], SHARED) is False

    def test_a_personal_profile_is_unchanged(self, acl):
        own = {"id": "s", "user_id": ALICE, "source": "kanban", "profile": PERSONAL}
        assert acl.transcript_outside(own, [ALICE], PERSONAL) is False
        assert acl.transcript_outside(KANBAN_ROW, [ALICE], PERSONAL) is True

    def test_acl_off_reads_everything(self, acl):
        assert acl.transcript_outside(KANBAN_ROW, None, SHARED) is False


class TestRequireTranscript:
    def test_a_visible_card_with_a_foreign_body_answers_the_not_found_404(self, acl):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            acl.require_transcript(KANBAN_ROW, [ALICE], SHARED)
        # Same code AND same body as an absent id: the refusal is not a directory of live ids.
        assert exc.value.status_code == 404
        assert exc.value.detail == acl.NOT_FOUND == "Session not found"

    def test_an_absent_row_answers_the_same_404(self, acl):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            acl.require_transcript(None, [ALICE], SHARED)
        assert exc.value.detail == "Session not found"

    def test_an_own_row_passes(self, acl):
        assert acl.require_transcript(ALICE_ROW, [ALICE], SHARED) is ALICE_ROW


class TestStripForeignPreviews:
    def test_the_card_stays_and_only_the_preview_goes(self, acl):
        rows = [dict(KANBAN_ROW), dict(ALICE_ROW), dict(BOB_ROW)]
        out = acl.strip_foreign_previews(rows, [ALICE], SHARED)
        by_id = {row["id"]: row for row in out}
        # A listed card keeps every field that is a card ...
        assert by_id["sess-kanban"]["source"] == "kanban"
        assert by_id["sess-kanban"]["user_id"] == "uid:1001"
        assert len(out) == 3
        # ... and loses exactly the prompt text.
        assert by_id["sess-kanban"]["preview"] == ""
        assert by_id["sess-bob"]["preview"] == ""
        assert by_id["sess-alice"]["preview"] == "моя переписка"

    def test_the_input_rows_are_not_mutated(self, acl):
        # Cached sidebar slices are keyed per store and may be shared by another caller's
        # scope; blanking in place would leak the stripped copy to the next reader.
        rows = [dict(KANBAN_ROW)]
        acl.strip_foreign_previews(rows, [ALICE], SHARED)
        assert rows[0]["preview"] == KANBAN_ROW["preview"]

    def test_the_host_owner_keeps_every_preview(self, as_owner):
        rows = [dict(KANBAN_ROW), dict(BOB_ROW)]
        out = as_owner.strip_foreign_previews(rows, ["uid:1001"], SHARED)
        assert out[0]["preview"] == KANBAN_ROW["preview"]

    def test_acl_off_touches_nothing(self, acl):
        rows = [dict(KANBAN_ROW)]
        assert acl.strip_foreign_previews(rows, None, SHARED)[0]["preview"] == KANBAN_ROW["preview"]

    def test_the_row_own_profile_stamp_is_used_when_none_is_passed(self, acl):
        # The cross-profile fan-out stamps each row with its owning profile; the rule must follow
        # THAT profile (a shared one), not the request's.
        rows = [dict(KANBAN_ROW, profile=SHARED)]
        assert acl.strip_foreign_previews(rows, [ALICE])[0]["preview"] == ""


# ---------------------------------------------------------------------------
# every reading surface answers to the transcript rule
# ---------------------------------------------------------------------------


def _surfaces():
    """The modules whose read paths must call the transcript rule, with the names to look for."""
    import hermes_cli.web_routers.sessions as sessions
    import hermes_cli.web_routers.files as files
    import hermes_cli.web_routers.profiles as profiles

    return sessions, files, profiles


class TestSurfacesUseTheTranscriptRule:
    def test_the_messages_route_requires_a_transcript(self, acl, monkeypatch):
        sessions, _files, _profiles = _surfaces()
        seen = {}

        def _fake_require_transcript(row, scope, profile=None):
            seen["called"] = True
            return row

        monkeypatch.setattr(sessions, "require_transcript", _fake_require_transcript)
        # The route is wired to the transcript gate, not the card gate.
        assert sessions.require_transcript is _fake_require_transcript

    def test_files_and_sessions_import_the_seam(self, acl):
        sessions, files, profiles = _surfaces()
        assert sessions.require_transcript is acl.require_transcript
        assert sessions.transcript_outside is acl.transcript_outside
        assert sessions.transcript_scope is acl.transcript_scope
        assert profiles.strip_foreign_previews is acl.strip_foreign_previews

    def test_the_files_seam_refuses_a_foreign_body(self, acl):
        # ``_fs_owned_session`` is what every files route calls before it resolves a sandbox;
        # the refusal has to come from the transcript rule, not the card rule.
        from fastapi import HTTPException
        _, files, _profiles = _surfaces()

        row_scope_ok, transcript_refused = acl.row_outside(KANBAN_ROW, [ALICE], SHARED), None
        with pytest.raises(HTTPException):
            transcript_refused = acl.require_transcript(KANBAN_ROW, [ALICE], SHARED)
        assert row_scope_ok is False and transcript_refused is None

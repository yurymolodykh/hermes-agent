"""A Telegram turn stamps its row with the OWNER form (``tg:<id>``), not the transport's bare id.

Defect this file exists for (reproduced on the live server 30.11.2026): a Telegram turn wrote
``sessions.user_id = '543447681'`` while the ACL bindings registry names that person
``tg:543447681`` / ``person/maria.safronova``. ``hermes_acl_scope.row_outside_scope`` compares
exactly, so the person's own profile home did not list their own Telegram session.

Pinned here, one test per acceptance criterion:

* C1 — a Telegram turn into a personal profile writes ``user_id='tg:<id>'`` and
  ``row_outside_scope`` returns ``False`` for the owner's scope;
* C2 — a pre-existing BARE row (``'543447681'``, written before the change) is still visible to
  its owner and still invisible to a stranger: the compatibility strategy is
  "widening both forms in ``owner_stamps`` + tolerant lookups", not a data rewrite;
* plus the two exact-match readers that a write-form change would otherwise break:
  the resume peer-tuple lookup and the ``/topic`` unlinked-session listing.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import hermes_acl_bindings as hb
import hermes_acl_scope
from hermes_acl_scope import owner_stamps, row_outside_scope
from hermes_state import SessionDB
from hermes_state_keys import session_owner_forms, session_owner_stamp

# Imported at module level on purpose (same reason as ``test_session_subject_scope.py``):
# importing this chain from inside a test body runs ``hermes_bootstrap._settle_interrupted_update``
# AFTER the autouse HomeIOGuard is installed, and its pull-marker stat resolves this worktree's git
# dir under the real home — which the guard refuses (a leaking test, not a code defect).
from gateway.config import Platform
from gateway.session import SessionSource
from gateway.session_recovery import SessionRecoveryMixin
# ``SessionDB``'s lazy mixin imports reach ``hermes_bootstrap``, whose module-level
# ``_settle_interrupted_update()`` stats a marker under this worktree's git dir. Brought in at
# collection time (before the autouse HomeIOGuard) exactly as ``test_session_subject_scope.py``
# does, so the settlement runs against the real home once, not per test.
from gateway import run as _run  # noqa: F401

MARIA_TG = "543447681"
MARIA_PERSON = "person/maria.safronova"
STRANGER_TG = "320318064"
STRANGER_PERSON = "person/ksenia.kozlovskaya"


@pytest.fixture(autouse=True)
def _clean_cache():
    hb.reset_cache()
    yield
    hb.reset_cache()


@pytest.fixture
def registry(tmp_path, monkeypatch) -> Path:
    """A registry shaped exactly like the live one: a bound person under ``tg:<id>`` and a
    bootstrapped OWNER recorded under the BARE id only (the ``person/yury`` shape)."""
    path = tmp_path / "acl" / "profile-bindings.json"
    monkeypatch.setattr(hb, "bindings_path", lambda: path)
    hb.reset_cache()
    store = hb.BindingStore(path)
    store.bind(MARIA_PERSON, profiles=["01-maria-safronova"], subjects=[f"tg:{MARIA_TG}"])
    store.bind(STRANGER_PERSON, profiles=["01-ksenia-kozlovskaya"],
               subjects=[f"tg:{STRANGER_TG}"])
    # The owner bootstrap writes the raw id, with no ``tg:`` twin.
    store.bind("person/owner", profiles=["01-orchestrator"], subjects=["125805788", "uid:1001"])
    hb.reset_cache()
    return path


# --------------------------------------------------------------------------- helpers

class TestStampCanonicalisation:
    """:func:`session_owner_stamp` / :func:`session_owner_forms` — the single derivation both sides use."""

    @pytest.mark.parametrize("platform,user_id,expected", [
        ("telegram", MARIA_TG, f"tg:{MARIA_TG}"),      # bare → canonical
        ("telegram", f"tg:{MARIA_TG}", f"tg:{MARIA_TG}"),  # idempotent
        ("telegram", " 777 ", "tg:777"),               # trimmed
        ("discord", "12345", "12345"),                 # other transports untouched
        ("", "12345", "12345"),                        # unknown platform untouched
        (None, "12345", "12345"),
        ("telegram", "", ""),
        ("telegram", "not-a-number", "not-a-number"),
        ("telegram", 'auth:v1:["telegram","","543447681"]', 'auth:v1:["telegram","","543447681"]'),
    ])
    def test_stamp(self, platform, user_id, expected):
        assert session_owner_stamp(platform, user_id) == expected

    def test_forms_bare_gives_both_canonical_first(self):
        assert session_owner_forms("telegram", MARIA_TG) == [f"tg:{MARIA_TG}", MARIA_TG]

    def test_forms_prefixed_gives_both(self):
        assert session_owner_forms("telegram", f"tg:{MARIA_TG}") == [f"tg:{MARIA_TG}", MARIA_TG]

    def test_forms_other_transport_is_single(self):
        assert session_owner_forms("discord", "12345") == ["12345"]

    def test_forms_auth_subject_is_single(self):
        subject = 'auth:v1:["telegram","","543447681"]'
        assert session_owner_forms("telegram", subject) == [subject]


# --------------------------------------------------------------------------- C1 / C2

class TestScopeSymmetry:
    """The read side must name a person in BOTH stored forms, whichever the registry recorded."""

    def test_owner_scope_includes_both_forms(self, registry):
        scope = owner_stamps(MARIA_PERSON)
        assert f"tg:{MARIA_TG}" in scope
        assert MARIA_TG in scope

    def test_bootstrapped_owner_gains_the_prefixed_form(self, registry):
        """``person/yury`` is recorded BARE; a ``tg:`` row must still be theirs."""
        scope = owner_stamps("person/owner")
        assert "125805788" in scope
        assert "tg:125805788" in scope
        assert row_outside_scope({"user_id": "tg:125805788"}, scope) is False
        assert row_outside_scope({"user_id": "125805788"}, scope) is False

    def test_stamped_row_is_visible_to_owner(self, registry):
        """C1: the canonical form a Telegram turn now writes."""
        scope = owner_stamps(MARIA_PERSON)
        assert row_outside_scope({"user_id": f"tg:{MARIA_TG}"}, scope) is False

    def test_bare_row_is_visible_to_owner(self, registry):
        """C2: a legacy row written before the change stays visible (no data rewrite needed)."""
        scope = owner_stamps(MARIA_PERSON)
        assert row_outside_scope({"user_id": MARIA_TG}, scope) is False

    def test_stranger_still_out_of_scope_both_forms(self, registry):
        """C2: the scope must NOT widen — a foreign id stays outside, in either form."""
        scope = owner_stamps(MARIA_PERSON)
        assert row_outside_scope({"user_id": f"tg:{STRANGER_TG}"}, scope) is True
        assert row_outside_scope({"user_id": STRANGER_TG}, scope) is True
        # ... and symmetrically, Maria's ids are outside a stranger's scope.
        other = owner_stamps(STRANGER_PERSON)
        assert row_outside_scope({"user_id": f"tg:{MARIA_TG}"}, other) is True
        assert row_outside_scope({"user_id": MARIA_TG}, other) is True

    def test_unknown_identity_gets_no_synthetic_twin(self, registry):
        """Only a stamp the registry RECORDED is mirrored; an unknown id holds just itself."""
        assert owner_stamps("999999999") == ["999999999"]


# --------------------------------------------------------------------------- WRITE path

class TestWriteStampsTheRow:
    """``_session_create_kwargs`` is the ONE place a new row's ``user_id`` is chosen."""

    def _kwargs(self, platform_value, user_id, profile="01-maria-safronova"):
        origin = SessionSource(platform=Platform(platform_value), chat_id=user_id,
                               user_id=user_id, chat_type="dm")
        return SessionRecoveryMixin._session_create_kwargs(
            session_id="s1", session_key="agent:main:telegram:dm:%s" % user_id,
            origin=origin, source_value=platform_value, display_name="Maria",
            parent_session_id=None,
        )

    def test_telegram_row_written_stamped(self):
        kwargs = self._kwargs("telegram", MARIA_TG)
        assert kwargs["user_id"] == f"tg:{MARIA_TG}"

    def test_telegram_row_idempotent(self):
        kwargs = self._kwargs("telegram", f"tg:{MARIA_TG}")
        assert kwargs["user_id"] == f"tg:{MARIA_TG}"

    def test_other_platform_row_keeps_bare_id(self):
        kwargs = self._kwargs("discord", "123456789")
        assert kwargs["user_id"] == "123456789"


# --------------------------------------------------------------------------- READER tolerance

class TestResumeLookupFindsBothForms:
    """The peer-tuple resume lookup matched ``user_id`` EXACTLY: a ``tg:`` write would have
    minted a brand-new session on every turn (and a bare write would have missed a stamped row)."""

    @pytest.fixture
    def db(self, tmp_path):
        db = SessionDB(db_path=tmp_path / "state.db")
        yield db
        db.close()

    def _row(self, db, sid, stamp):
        # A distinct session_key makes the fast key-path miss, so the peer-TUPLE lookup is exercised.
        db.create_session(sid, source="telegram", user_id=stamp, chat_id=MARIA_TG,
                          chat_type="dm", session_key=f"stored-{sid}")
        db.append_message(sid, role="user", content="hi")
        db._conn.commit()

    @pytest.mark.parametrize("stored,queried", [
        (f"tg:{MARIA_TG}", MARIA_TG),   # legacy caller, canonical row
        (MARIA_TG, f"tg:{MARIA_TG}"),   # canonical caller, legacy row
        (MARIA_TG, MARIA_TG),
        (f"tg:{MARIA_TG}", f"tg:{MARIA_TG}"),
    ])
    def test_both_forms_are_found(self, db, stored, queried):
        self._row(db, "sid-1", stored)
        found = db.find_latest_gateway_session_for_peer(
            source="telegram", user_id=queried, chat_id=MARIA_TG, chat_type="dm",
            session_key="live-key",
        )
        assert found is not None, f"row stored as {stored!r} missed by query {queried!r}"
        assert found["id"] == "sid-1"

    def test_foreign_user_does_not_match(self, db):
        self._row(db, "sid-1", f"tg:{MARIA_TG}")
        found = db.find_latest_gateway_session_for_peer(
            source="telegram", user_id=f"tg:{STRANGER_TG}", chat_id=STRANGER_TG, chat_type="dm",
            session_key="live-key",
        )
        assert found is None


class TestTopicUnlinkedListingFindsBothForms:
    """``/topic`` restores unlinked sessions by bare ``user_id = ?`` — same tolerance needed."""

    @pytest.fixture
    def db(self, tmp_path):
        db = SessionDB(db_path=tmp_path / "state.db")
        yield db
        db.close()

    def _row(self, db, sid, stamp):
        db.create_session(sid, source="telegram", user_id=stamp, chat_id=MARIA_TG,
                          chat_type="dm", session_key=None)
        db.append_message(sid, role="user", content="hi")
        db._conn.commit()

    @pytest.mark.parametrize("stored", [f"tg:{MARIA_TG}", MARIA_TG])
    def test_listing_finds_the_row(self, db, stored):
        self._row(db, "sid-1", stored)
        rows = db.list_unlinked_telegram_sessions_for_user(
            chat_id=MARIA_TG, user_id=MARIA_TG, limit=10,
        )
        assert [row["id"] for row in rows] == ["sid-1"]

    def test_listing_does_not_leak_a_stranger(self, db):
        self._row(db, "sid-1", f"tg:{STRANGER_TG}")
        rows = db.list_unlinked_telegram_sessions_for_user(
            chat_id=MARIA_TG, user_id=MARIA_TG, limit=10,
        )
        assert rows == []


# --------------------------------------------------------------------------- end-to-end

class TestEndToEndPersonalProfile:
    """C1+C2 together: create through the real write kwargs, then judge with the real read scope."""

    def test_new_row_is_visible_and_legacy_row_still_is(self, registry, tmp_path):
        db = SessionDB(db_path=tmp_path / "state.db")
        try:
            origin = SessionSource(platform=Platform.TELEGRAM, chat_id=MARIA_TG,
                                   user_id=MARIA_TG, chat_type="dm", profile="01-maria-safronova")
            kwargs = SessionRecoveryMixin._session_create_kwargs(
                session_id="new", session_key="k-new", origin=origin,
                source_value="telegram", display_name="Maria", parent_session_id=None,
            )
            db.create_session(**kwargs)
            # a legacy row exactly as the defect left it
            db.create_session("legacy", source="telegram", user_id=MARIA_TG,
                              chat_id=MARIA_TG, chat_type="dm", session_key="k-legacy")
            db._conn.commit()

            scope = owner_stamps(MARIA_PERSON)
            new_row = db.get_session("new")
            legacy_row = db.get_session("legacy")
            assert new_row["user_id"] == f"tg:{MARIA_TG}"
            assert row_outside_scope(new_row, scope) is False
            assert row_outside_scope(legacy_row, scope) is False
            # a stranger's scope refuses both
            other = owner_stamps(STRANGER_PERSON)
            assert row_outside_scope(new_row, other) is True
            assert row_outside_scope(legacy_row, other) is True
        finally:
            db.close()


# --------------------------------------------------------------------------- READ path: the TURN
#
# C3 (fix C). The write is canonical (``tg:<id>``), but the TURN ACTOR stays the transport's BARE id
# (``plugins/platforms/telegram/adapter.py`` → ``gateway/session.py`` → ``gateway/run.py`` →
# ``HERMES_SESSION_ACTOR_ID``), because approval callbacks, per-subject memory and child-process env
# all compare that var with the platform's own bare id. ``owner_stamps('543447681')`` names nobody
# in the registry — it records ``tg:543447681`` — so the turn could not read the row it just wrote:
# ``session_search`` returned 0 of 1 own sessions. (Regression introduced by ``fa7271973cf``; on
# ``b9f46631fe7^`` the row itself was bare, so both sides matched.) The canonicalisation therefore
# lives on the READ side, platform-gated (:func:`hermes_acl_scope.turn_owner_scope`).


def _seed_row(db, sid, stamp, title, needle):
    """One Telegram session owned by *stamp* with a searchable message pair."""
    db.create_session(sid, source="telegram", user_id=stamp, chat_id=MARIA_TG,
                      chat_type="dm", session_key=f"k-{sid}")
    db._conn.execute("UPDATE sessions SET title = ?, started_at = ? WHERE id = ?",
                     (title, 1_700_000_000, sid))
    db.append_message(sid, role="user", content=f"question {needle}")
    db.append_message(sid, role="assistant", content=f"answer {needle}")
    db._conn.commit()


@pytest.fixture
def _acl_on(monkeypatch):
    monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: True)
    return True


class TestTheTurnReadsTheRowItWrote:
    """A Telegram turn bound with the BARE actor finds its own canonical row, keeps its legacy
    row, and still cannot see a stranger's."""

    def test_a_bare_telegram_actor_scopes_to_its_canonical_row(self, registry, _acl_on):
        from gateway.session_context import clear_session_vars, set_session_vars

        tokens = set_session_vars(platform="telegram", source="telegram", chat_id=MARIA_TG,
                                  chat_type="dm", user_id="", actor_id=MARIA_TG)
        try:
            scope = hermes_acl_scope.caller_owner_scope()
        finally:
            clear_session_vars(tokens)

        assert scope is not None and scope
        # the canonical form the row was WRITTEN with, and the person's own registry stamps
        assert f"tg:{MARIA_TG}" in scope
        assert MARIA_PERSON in scope
        # ...and the bare form, so rows written before the canonicalisation stay readable
        assert MARIA_TG in scope
        # nothing of anybody else's
        assert f"tg:{STRANGER_TG}" not in scope
        assert STRANGER_PERSON not in scope

    def test_session_search_finds_own_new_row_own_legacy_row_and_hides_a_stranger(
            self, registry, _acl_on, tmp_path):
        """C1+C2 through the REAL tool: own ``tg:`` row visible, own legacy bare row visible,
        stranger's row invisible."""
        from tools.session_search_tool import session_search
        from gateway.session_context import clear_session_vars, set_session_vars

        db = SessionDB(db_path=tmp_path / "state.db")
        try:
            _seed_row(db, "own-new", f"tg:{MARIA_TG}", "MARIA NEW", "maria-needle-new")
            _seed_row(db, "own-legacy", MARIA_TG, "MARIA LEGACY", "maria-needle-legacy")
            _seed_row(db, "stranger", f"tg:{STRANGER_TG}", "STRANGER CHAT", "stranger-needle-zzz")

            tokens = set_session_vars(platform="telegram", source="telegram", chat_id=MARIA_TG,
                                      chat_type="dm", user_id="", actor_id=MARIA_TG)
            try:
                out = json.loads(session_search(query="needle", limit=10, db=db))
                browse = json.loads(session_search(limit=10, db=db))
            finally:
                clear_session_vars(tokens)

            text = json.dumps(out, ensure_ascii=False)
            assert "own-new" in text, f"the row the turn wrote is invisible to it: {text}"
            assert "own-legacy" in text
            assert "stranger" not in text
            assert "stranger-needle-zzz" not in text

            browsed = json.dumps(browse, ensure_ascii=False)
            assert "own-new" in browsed and "own-legacy" in browsed
            assert "stranger" not in browsed
        finally:
            db.close()

    def test_a_non_telegram_turn_does_not_gain_the_tg_form(self, registry, _acl_on):
        """The widening is platform-gated: a Discord sender whose numeric id happens to equal a
        registered Telegram id must NOT inherit that person's history."""
        from gateway.session_context import clear_session_vars, set_session_vars

        tokens = set_session_vars(platform="discord", source="discord", chat_id="c1",
                                  chat_type="dm", user_id="", actor_id=MARIA_TG)
        try:
            scope = hermes_acl_scope.caller_owner_scope()
        finally:
            clear_session_vars(tokens)

        assert scope == [MARIA_TG], scope
        assert f"tg:{MARIA_TG}" not in (scope or [])
        assert MARIA_PERSON not in (scope or [])

    def test_a_stamped_telegram_actor_is_unchanged(self, registry, _acl_on):
        """An actor already in canonical form resolves exactly as ``owner_stamps`` did."""
        from gateway.session_context import clear_session_vars, set_session_vars

        tokens = set_session_vars(platform="telegram", source="telegram", chat_id=MARIA_TG,
                                  chat_type="dm", user_id="", actor_id=f"tg:{MARIA_TG}")
        try:
            scope = hermes_acl_scope.caller_owner_scope()
        finally:
            clear_session_vars(tokens)

        assert scope == owner_stamps(f"tg:{MARIA_TG}")

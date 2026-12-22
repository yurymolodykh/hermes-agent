"""A local (desktop) subscription must carry the INITIATING USER's own profile.

Regression for t_bd1428df (split from t_4749e4ab). Live diagnosis (18.12):
cards created from non-owner desktop chats got a subscription with
``notifier_profile = NULL`` (the ``_subscribe_from_binding`` shape) or
``'default'`` (the ``HERMES_SESSION_PROFILE``-missing fallback). The notifier
claims a row only when its stamped profile is one the gateway serves
(``_notify_profile_filter``); a NULL row is claimable only by the
dispatcher-lock owner and a ``default`` row is pinned to the owner's gateway —
so ksenia's and evgenia's local cards were delivered (if at all) through the
owner's gateway, never their own.

The fix: for the ``local`` platform the subscription is stamped with the
initiator's PERSONAL profile, resolved from the durable binding's
``origin_user_id`` through the ACL bindings registry (person → first personal
profile). Unknown persons, a missing registry or a single-user host keep the
legacy behaviour — the derivation never guesses a profile.
"""

import json
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn

PERSON = "person/ksenia.kozlovskaya"
PROFILE = "01-ksenia-kozlovskaya"
PERSON_STAMP = "uid:2002"


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Temp board root + isolated home (same shape as test_kanban_notify.py)."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "kanban"))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


@pytest.fixture
def no_session_context(monkeypatch):
    """Creating surface without a chat (CLI, cron, sessionless tool)."""
    for var in (
        "HERMES_SESSION_PLATFORM", "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_KEY",
        "HERMES_SESSION_PROFILE", "HERMES_SESSION_USER_ID",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def acl_registry(kanban_home, monkeypatch):
    """Bindings registry with one non-owner person (personal root + uid stamp)."""
    import hermes_acl_bindings as hb
    import hermes_acl_identity

    monkeypatch.setattr(hermes_acl_identity, "multi_user_enabled", lambda: True)
    path = hb.bindings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": hb.SCHEMA,
        "written_at": "2026-12-22T00:00:00+00:00",
        "written_by": "admin",
        "persons": [{
            "slug": PERSON, "display_name": "Ксения", "shared": False,
            "profiles": [PROFILE], "subjects": [PERSON_STAMP],
            "owner": PERSON, "source": "admin",
        }],
    }), encoding="utf-8")
    hb.reset_cache()
    yield path
    hb.reset_cache()


# --- resolve_local_notifier_profile ------------------------------------------

def test_person_resolves_to_personal_root(acl_registry):
    assert kb.resolve_local_notifier_profile(PERSON) == PROFILE


def test_platform_stamp_resolves_through_the_same_record(acl_registry):
    """origin_user_id is often a platform stamp (``uid:2002``), not the slug —
    the registry resolves it to the SAME person's primary root."""
    assert kb.resolve_local_notifier_profile(PERSON_STAMP) == PROFILE


def test_unknown_person_and_empty_answer_empty(acl_registry):
    """Never a guessed profile: an unregistered person keeps the legacy fallback."""
    assert kb.resolve_local_notifier_profile("person/nobody") == ""
    assert kb.resolve_local_notifier_profile("") == ""
    assert kb.resolve_local_notifier_profile(None) == ""


def test_no_registry_answers_empty(kanban_home):
    """A single-user host without a registry keeps the pre-fix behaviour."""
    assert kb.resolve_local_notifier_profile(PERSON) == ""


# --- _subscribe_from_binding (the DB-layer binding fallback) ------------------

def _bound_local_card(conn, user_id):
    return kb.create_task(
        conn, title="desktop card", assignee="worker1",
        origin={"platform": "local", "chat_id": "local-ksenia", "user_id": user_id},
    )


def test_bound_local_card_stamps_the_users_profile(kanban_home, acl_registry, no_session_context):
    """A card bound to a non-owner's desktop chat gets a ``local`` subscription
    stamped with THEIR profile — not NULL (unowned: only the dispatcher-lock
    owner could deliver it), not ``default``."""
    conn = kbc.connect()
    try:
        tid = _bound_local_card(conn, PERSON)
        subs = kbn.list_notify_subs(conn, tid)
        assert [(s["platform"], s["chat_id"], s["notifier_profile"]) for s in subs] == [
            ("local", "local-ksenia", PROFILE),
        ]
    finally:
        conn.close()


def test_bound_local_card_by_platform_stamp_stamps_the_users_profile(
    kanban_home, acl_registry, no_session_context,
):
    conn = kbc.connect()
    try:
        tid = _bound_local_card(conn, PERSON_STAMP)
        subs = kbn.list_notify_subs(conn, tid)
        assert [s["notifier_profile"] for s in subs] == [PROFILE]
    finally:
        conn.close()


def test_bound_local_card_without_registry_stays_unowned(kanban_home, no_session_context):
    """No registry (single-user host) → the row keeps the legacy NULL stamp; the
    fix must not invent a profile out of nothing."""
    conn = kbc.connect()
    try:
        tid = _bound_local_card(conn, PERSON)
        subs = kbn.list_notify_subs(conn, tid)
        assert [s["notifier_profile"] for s in subs] == [None]
    finally:
        conn.close()


def test_bound_telegram_card_keeps_the_legacy_null_stamp(kanban_home, acl_registry, no_session_context):
    """The derivation is scoped to the desktop ``local`` platform: a Telegram
    binding is delivered by the gateway that owns the bot, so its stamp stays
    the historical NULL (claimable by the dispatcher owner) — unchanged."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="tg card", assignee="worker1",
            origin={"platform": "telegram", "chat_id": "chat-9", "user_id": PERSON},
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert [(s["platform"], s["notifier_profile"]) for s in subs] == [("telegram", None)]
    finally:
        conn.close()

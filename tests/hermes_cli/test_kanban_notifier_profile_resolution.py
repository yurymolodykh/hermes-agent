"""The notifier stamp of a subscription is resolved by DESTINATION, not by platform.

Regression for t_e3b108b2. Live diagnosis (22.12): 87 telegram rows in
``kanban_notify_subs`` carried ``notifier_profile='default'`` (or NULL). On this
multiplex host the telegram bot lives in the orchestrator's adapter map, so a
``default`` row is claimed by a lane whose route guard refuses the personal chat —
ksenia's cards delivered nothing to 320318064 (delivery-journal proof in the card).
The stamp must name the profile that owns the address: a ``gateway.profile_routes``
entry pinned to the user/chat first, then the profile whose ``home_channel`` IS the
chat, then the orchestrator, and ``default`` only when nothing personal owns the chat.
"""

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn
from hermes_cli.kanban_customer import notifier_profile_for, notify_targets

KSENIA = "320318064"
KS_PROFILE = "01-ksenia-kozlovskaya"
MAKSIM = "449439313"
MA_PROFILE = "01-maksim-matrosov"
OWNER_CHAT = "125805788"
ORCH = "01-orchestrator"
GROUP_CHAT = "-100500"

ROUTING_CONFIG = f"""
gateway:
  profile_routes:
    - platform: telegram
      user_id: "{KSENIA}"
      profile: {KS_PROFILE}
    - platform: telegram
      chat_id: "{GROUP_CHAT}"
      profile: {MA_PROFILE}
kanban:
  orchestrator_profile: {ORCH}
"""


def _make_home(tmp_path, monkeypatch, config_text):
    home = tmp_path / ".hermes"
    home.mkdir()
    if config_text is not None:
        (home / "config.yaml").write_text(config_text, encoding="utf-8")
    for name in (KS_PROFILE, MA_PROFILE, ORCH):
        pdir = home / "profiles" / name
        pdir.mkdir(parents=True)
        # A directory is a live profile only with an identity marker (named_profile_is_live).
        (pdir / "config.yaml").write_text("", encoding="utf-8")
    # The orchestrator's bot declares the owner's chat as its own home channel —
    # the fact the home-channel scan must answer without any profile_routes entry.
    (home / "profiles" / ORCH / ".env").write_text(
        f"TELEGRAM_BOT_TOKEN=x\nTELEGRAM_HOME_CHANNEL={OWNER_CHAT}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.delenv("HERMES_SESSION_PROFILE", raising=False)
    return home


@pytest.fixture
def routing_home(tmp_path, monkeypatch):
    return _make_home(tmp_path, monkeypatch, ROUTING_CONFIG)


@pytest.fixture
def kanban_home(routing_home, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(routing_home / "kanban"))
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return routing_home


# --- resolver: profile_routes by address --------------------------------------

def test_personal_chat_resolves_to_personal_profile(routing_home):
    """Acceptance: chat 320318064 → 01-ksenia-kozlovskaya (user_id-pinned route)."""
    assert notifier_profile_for("telegram", user_id=KSENIA, chat_id=KSENIA) == KS_PROFILE


def test_group_chat_resolves_by_chat_id_route(routing_home):
    assert notifier_profile_for("telegram", chat_id=GROUP_CHAT) == MA_PROFILE


def test_platform_only_lookup_no_longer_hijacks_other_users(routing_home):
    """The old bug: the FIRST route for the platform stamped every chat of every
    other user with that one user's profile. An address the routes do not name must
    never land on a personal profile."""
    assert notifier_profile_for("telegram") != KS_PROFILE
    assert notifier_profile_for("telegram", user_id="777", chat_id="777") != KS_PROFILE


def test_disabled_route_is_not_an_answer(routing_home, monkeypatch):
    (routing_home / "config.yaml").write_text(
        ROUTING_CONFIG.replace("      profile: 01-ksenia-kozlovskaya",
                               "      enabled: false\n      profile: 01-ksenia-kozlovskaya"),
        encoding="utf-8",
    )
    assert notifier_profile_for("telegram", user_id=KSENIA, chat_id=KSENIA) == ORCH


# --- resolver: home channel, orchestrator, explicit fallback -------------------

def test_home_channel_chat_answers_its_owning_profile(routing_home):
    """No route names the owner's chat; the orchestrator's TELEGRAM_HOME_CHANNEL does."""
    assert notifier_profile_for("telegram", chat_id=OWNER_CHAT) == ORCH


def test_unknown_chat_falls_back_to_orchestrator_not_default(routing_home):
    """A chat no personal profile owns gets the EXPLICIT catch-all, not a silent
    ``default`` row that no notifier lane claims."""
    assert notifier_profile_for("telegram", user_id="999999", chat_id="999999") == ORCH


def test_without_orchestrator_config_the_answer_is_default(tmp_path, monkeypatch):
    home = _make_home(
        tmp_path, monkeypatch,
        ROUTING_CONFIG.replace(f"kanban:\n  orchestrator_profile: {ORCH}\n", ""),
    )
    assert notifier_profile_for("telegram", user_id="999999", chat_id="999999") == "default"
    assert home.is_dir()


def test_dead_profile_candidate_is_skipped(routing_home):
    """A route naming a deleted profile must not produce a silent dead row."""
    (routing_home / "config.yaml").write_text(
        ROUTING_CONFIG.replace(f"      profile: {KS_PROFILE}", "      profile: 01-ghost"),
        encoding="utf-8",
    )
    assert notifier_profile_for("telegram", user_id=KSENIA, chat_id=KSENIA) == ORCH


# --- resolver: the worker-profile config gap ------------------------------------

def test_worker_profile_config_without_routes_still_finds_the_default_home_layer(
    tmp_path, monkeypatch,
):
    """A worker profile's own config carries neither profile_routes nor the
    orchestrator key — reading only it is what answered ``default`` for every
    worker-created subscription. The default home's config must still be consulted."""
    _make_home(tmp_path, monkeypatch, "model:\n  default: some-model\n")
    # The default home here IS the worker home (single tmp home), so emulate the
    # split: point the default root at a second home that carries the routing truth.
    default_home = tmp_path / "default-home"
    default_home.mkdir()
    (default_home / "config.yaml").write_text(ROUTING_CONFIG, encoding="utf-8")
    for name in (KS_PROFILE, ORCH):
        pdir = default_home / "profiles" / name
        pdir.mkdir(parents=True)
        (pdir / "config.yaml").write_text("", encoding="utf-8")
    (default_home / "profiles" / ORCH / ".env").write_text(
        f"TELEGRAM_HOME_CHANNEL={OWNER_CHAT}\n", encoding="utf-8")
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "get_default_hermes_root",
                        lambda **kw: default_home)
    assert notifier_profile_for("telegram", user_id=KSENIA, chat_id=KSENIA) == KS_PROFILE


# --- creation sites --------------------------------------------------------------

def test_notify_targets_stamps_the_personal_profile(kanban_home, monkeypatch):
    """The dashboard customer path stamps the personal profile, not default."""
    import json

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
            "slug": "person/ksenia.kozlovskaya", "display_name": "Ксения", "shared": False,
            "profiles": [KS_PROFILE], "subjects": [f"tg:{KSENIA}"],
            "owner": "person/ksenia.kozlovskaya", "source": "admin",
        }],
    }), encoding="utf-8")
    hb.reset_cache()
    try:
        targets = notify_targets("person/ksenia.kozlovskaya")
        assert [(t["chat_id"], t["notifier_profile"]) for t in targets] == [
            (KSENIA, KS_PROFILE)
        ]
    finally:
        hb.reset_cache()


def test_telegram_binding_stamps_the_personal_profile(kanban_home):
    """A card bound to a personal telegram chat gets its subscription stamped with
    the owning profile — the NULL lane is claimable only by the dispatcher-lock owner
    and delivered nothing (the 50 NULL rows of the complaint)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="tg card", assignee="worker1",
            origin={"platform": "telegram", "chat_id": KSENIA, "user_id": KSENIA},
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert [(s["platform"], s["chat_id"], s["notifier_profile"]) for s in subs] == [
            ("telegram", KSENIA, KS_PROFILE)
        ]
    finally:
        conn.close()


def test_telegram_binding_without_any_route_stays_unowned(tmp_path, monkeypatch):
    """Nothing personal owns the chat and no orchestrator is configured → the row
    keeps the legacy NULL stamp; the resolver never guesses a profile."""
    home = _make_home(tmp_path, monkeypatch, None)
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home / "kanban"))
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(
            conn, title="tg card", assignee="worker1",
            origin={"platform": "telegram", "chat_id": "999999", "user_id": "999999"},
        )
        subs = kbn.list_notify_subs(conn, tid)
        assert [s["notifier_profile"] for s in subs] == [None]
    finally:
        conn.close()

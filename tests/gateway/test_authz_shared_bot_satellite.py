"""A shared-bot satellite is recognized when its route names the NAMED primary bot, not only ``default``.

``gateway.profile_routes`` can set ``bot_profile`` to the profile that actually owns the bot — here the
primary (``01-orchestrator``) — instead of leaving it unset/``default``. Before the fix
``_is_shared_bot_satellite`` only matched routes whose ``bot_profile is None``, so such a satellite got
``{}`` from ``_adapters_for_profile`` and every delivery path wrote
``telegram-adapter-unavailable`` (owner-mirror, notifications, cron, wake).

The credential boundary is preserved: a profile with ITS OWN bot on the platform (including one that
failed to connect) still never borrows the primary's bot.
"""

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter
from gateway.profile_routing import parse_profile_routes


class _Stub(BasePlatformAdapter):
    pass


_Stub.__abstractmethods__ = frozenset()


def _stub(platform, runner, label, owner=None):
    adapter = _Stub.__new__(_Stub)
    adapter.platform, adapter.gateway_runner, adapter.label = platform, runner, label
    adapter.config = PlatformConfig(enabled=True, extra={})
    adapter._pending_messages, adapter._active_sessions = {}, {}
    if owner:
        adapter.set_owner_profile(owner)
    return adapter


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """Primary owns a Telegram bot; a route targets ``spy`` through that primary bot (named)."""
    from gateway.run import GatewayRunner

    home = tmp_path / "hh"
    for name in ("spy", "owns_own"):
        (home / "profiles" / name).mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(multiplex_profiles=True)
    runner.config.platforms = {p: PlatformConfig(enabled=True, extra={}) for p in (Platform.TELEGRAM,)}
    runner.config.profile_routes = parse_profile_routes([
        # bot_profile names the primary bot owner, not ``default``.
        {"name": "spy-tg", "platform": "telegram", "profile": "spy", "chat_id": "1",
         "bot_profile": "01-orchestrator"},
        {"name": "owns-tg", "platform": "telegram", "profile": "owns_own", "chat_id": "2",
         "bot_profile": "01-orchestrator"},
    ])
    runner._primary_profile_name = "01-orchestrator"
    runner._profile_failed_platforms = {}
    primary_tg = _stub(Platform.TELEGRAM, runner, "PRIMARY_TELEGRAM")
    runner.adapters = {Platform.TELEGRAM: primary_tg}
    # Each secondary starts with the ``{}`` placeholder (no bot of its own connected).
    runner._profile_adapters = {"spy": {}, "owns_own": {}}
    runner._profile_bot_platforms = {}
    served = [("01-orchestrator", home), ("spy", home / "profiles" / "spy"),
              ("owns_own", home / "profiles" / "owns_own")]
    with patch("hermes_cli.profiles.profiles_to_serve", return_value=served), \
            patch("hermes_cli.profiles.get_profile_dir",
                  side_effect=lambda n: home if n == "01-orchestrator" else home / "profiles" / n), \
            patch("hermes_cli.profiles.profile_exists", return_value=True):
        yield SimpleNamespace(runner=runner, home=home, primary_tg=primary_tg)


def test_satellite_through_named_primary_bot_gets_the_primary_map(rig):
    r = rig.runner
    # The profile IS a shared-bot satellite even though the route names a non-default primary bot.
    assert r._is_shared_bot_satellite("spy") is True
    # It must deliver through the primary's adapter map, not the empty placeholder.
    assert r._adapters_for_profile("spy") == {Platform.TELEGRAM: rig.primary_tg}


def test_satellite_with_own_failed_bot_stays_closed(rig):
    r = rig.runner
    # ``owns_own`` has its own Telegram bot that failed to connect: still a credential boundary.
    r._profile_bot_platforms["owns_own"] = {Platform.TELEGRAM}
    assert r._is_shared_bot_satellite("owns_own") is False
    # Closed: the empty map is not traded for the primary bot's credentials.
    assert r._adapters_for_profile("owns_own") == {}

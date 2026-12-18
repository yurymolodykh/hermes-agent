"""A signed-in person whose browser names a profile they do not own must still get a session.

Reproduces the live ``profile_mismatch`` a user hit when a stale default profile id stayed in the
browser: the create named ``01-orchestrator`` while the verified native grant belonged to the
person's own home. The person's own home must win; a profile they CAN read keeps the strict 403.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from hermes_cli import web_server_sessions as web_sessions


class _DB:
    def __init__(self, home: Path) -> None:
        self.db_path = str(home / "state.db")


def _authority(home: Path):
    return SimpleNamespace(profile_id=str(home), db=_DB(home), epoch=1)


@pytest.fixture()
def homes(tmp_path):
    own = tmp_path / "profiles" / "01-maria-safronova"
    other = tmp_path / "profiles" / "01-orchestrator"
    own.mkdir(parents=True)
    other.mkdir(parents=True)
    return own, other


def _request(native, launch):
    state = SimpleNamespace(native_http_principal=native, session=None)
    app_state = SimpleNamespace(session_authority=launch, gateway_runner=object())
    return SimpleNamespace(state=state, app=SimpleNamespace(state=app_state))


def test_own_home_wins_over_an_unreadable_profile_name(homes, monkeypatch):
    own_home, other_home = homes
    launch, own = _authority(other_home), _authority(own_home)

    monkeypatch.setattr(
        "hermes_cli.web_server_cron._cron_profile_home",
        lambda profile: (profile, other_home),
    )
    monkeypatch.setattr(
        "gateway.session_authorities.authority_for_home",
        lambda runner, home: own if Path(home) == own_home else launch,
    )
    monkeypatch.setattr("hermes_acl_profiles.allows", lambda subject, profile: False)

    request = _request({"subject": "person/maria.safronova", "profile_id": str(own_home)}, launch)
    authority, actor = web_sessions._session_mutation_context(request, "01-orchestrator")

    assert authority is own
    assert actor.profile_id == str(own_home)


def test_a_readable_foreign_profile_keeps_the_strict_refusal(homes, monkeypatch):
    own_home, other_home = homes
    launch, own = _authority(other_home), _authority(own_home)

    monkeypatch.setattr(
        "hermes_cli.web_server_cron._cron_profile_home",
        lambda profile: (profile, other_home),
    )
    monkeypatch.setattr(
        "gateway.session_authorities.authority_for_home",
        lambda runner, home: own if Path(home) == own_home else launch,
    )
    monkeypatch.setattr("hermes_acl_profiles.allows", lambda subject, profile: True)

    request = _request({"subject": "person/maria.safronova", "profile_id": str(own_home)}, launch)
    with pytest.raises(HTTPException) as excinfo:
        web_sessions._session_mutation_context(request, "01-orchestrator")

    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "profile_mismatch"

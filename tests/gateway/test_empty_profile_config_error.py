"""An emptied profile ``config.yaml`` must name itself, not report a missing provider.

01.12.2026: ``profiles/03-software-engineer/config.yaml`` was overwritten with ``{}`` by a
full-document config write. Every managed-worker spawn then died on
``AuthError: Unknown provider 'custom:letovo'`` — nine Kanban runs in nine minutes, because the
sentence named the wrong subsystem and the card looked retryable.
"""

import json
import textwrap

import pytest


@pytest.fixture()
def empty_home(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    backups = home / "backups" / "config"
    backups.mkdir(parents=True)
    (backups / "config.yaml.good.20260101-000000").write_text(
        textwrap.dedent("""
            model:
              default: deepseek-v4-flash
              provider: letovo
            providers:
              letovo:
                base_url: https://llm.example.invalid/openai
        """),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _policy_with(provider, model):
    """A policy whose frozen route names a provider the empty config cannot supply."""
    from gateway.session_policy import build_policy

    config = {
        "model": {"provider": provider, "default": model},
        "providers": {},
        "custom_providers": [],
    }
    return build_policy(
        {"source": "cli", "cwd": "/tmp", "model": model, "provider": provider},
        config,
        private_secrets={},
    )


def test_empty_profile_config_names_the_file_and_the_backup(empty_home):
    from hermes_cli.auth import AuthError
    from gateway.session_worker_construct import worker_route

    policy = _policy_with("custom:letovo", "deepseek-v4-flash")
    construct = {
        "api_key": None,
        "fallback_model": None,
        "ephemeral_system_prompt": None,
        "prefill_messages": None,
    }
    with pytest.raises(AuthError) as caught:
        worker_route(policy, construct)

    message = str(caught.value)
    assert str(empty_home / "config.yaml") in message, (
        "the operator needs the exact path"
    )
    assert "backups/config/config.yaml.good.20260101-000000" in message, (
        "a usable backup must be named"
    )
    assert "Unknown provider" not in message, "the provider layer is not what failed"
    assert caught.value.code == "empty_profile_config"
    # An emptied file cannot heal between two spawns: park the card after one attempt.
    assert caught.value.relogin_required is True


def test_empty_profile_config_books_the_terminal_provider_exit(empty_home):
    """The dispatcher parks a terminal-provider crash on the first occurrence."""
    from hermes_cli.auth import AuthError
    from hermes_cli.turn_exit import credential_failure_flags, turn_exit_code
    from gateway.session_worker_construct import _config_emptied_error

    flags = credential_failure_flags(_config_emptied_error(AuthError("nope")))
    assert flags == {"credentials_rate_limited": False, "credentials_terminal": True}
    from hermes_cli.kanban_db import KANBAN_TERMINAL_PROVIDER_EXIT_CODE

    assert (
        turn_exit_code(None, kanban_worker=True, **flags)
        == KANBAN_TERMINAL_PROVIDER_EXIT_CODE
    )


def test_the_empty_good_copy_is_not_offered_as_the_restore_source(empty_home):
    """``config.yaml.good.<ts>`` is rewritten on every successful load — including the empty one.

    The newest copy is then the emptied file itself. Recommending it would send the operator
    straight back into the wall, so the hint must point at a copy that still declares a route.
    """
    newest = empty_home / "backups" / "config" / "config.yaml.good.20260102-000000"
    newest.write_text("{}\n", encoding="utf-8")

    from hermes_cli.auth import AuthError
    from gateway.session_worker_construct import _config_emptied_error

    message = str(_config_emptied_error(AuthError("nope")))
    assert "20260102-000000" not in message, "the empty copy is not a restore source"
    assert "config.yaml.good.20260101-000000" in message, "the older usable copy is"


def test_intact_config_error_is_not_rewritten(tmp_path, monkeypatch):
    """A healthy config must never have its own provider error replaced by the empty-file text."""
    home = tmp_path / "healthy"
    home.mkdir()
    (home / "config.yaml").write_text(
        json.dumps(
            {
                "model": {"provider": "letovo", "default": "deepseek-v4-flash"},
                "providers": {
                    "letovo": {"base_url": "https://llm.example.invalid/openai"}
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(home))

    from hermes_cli.auth import AuthError
    from gateway.session_worker_construct import _config_emptied_error

    original = AuthError("Unknown provider 'custom:letovo'.")
    assert _config_emptied_error(original) is original

"""Regression: a relative HERMES_HOME must never materialize a home skeleton.

Incident 2026-12-25 05:12:16: a process with cwd=platform tree and HERMES_HOME="p" (a bare
profile name) reached ``ensure_hermes_home()`` and created an untracked Hermes-home ``p/``
(default SOUL.md + the full ``_HERMES_HOME_SUBDIRS`` skeleton) inside the git checkout, which
failed the nightly-restart fitness gate. ``ensure_hermes_home()`` now refuses a relative home
with an explicit error. Read-only consumers of a relative home (webapp launcher page URI,
vault login reader) keep their documented contract — creation is the damage, so the refusal
lives at the materialization point.
"""

from pathlib import Path

import pytest

from hermes_cli.config import ensure_hermes_home
from hermes_constants import reset_hermes_home_override, set_hermes_home_override


def test_relative_env_home_is_refused_and_never_created(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HERMES_HOME", "p")
    with pytest.raises(ValueError, match="absolute path"):
        ensure_hermes_home()
    assert not (tmp_path / "p").exists(), "relative home skeleton leaked into cwd"


def test_relative_override_is_refused_and_never_created(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    token = set_hermes_home_override("p")
    try:
        with pytest.raises(ValueError, match="absolute path"):
            ensure_hermes_home()
    finally:
        reset_hermes_home_override(token)
    assert not (tmp_path / "p").exists(), "relative override skeleton leaked into cwd"


def test_absolute_home_still_materializes(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    ensure_hermes_home()
    assert (home / "sessions").is_dir()


def test_existing_relative_home_still_supported(tmp_path, monkeypatch):
    """A relative home that ALREADY exists keeps working (webapp/vault contract): only
    creating a new relative home under cwd is refused."""
    (tmp_path / "root").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HERMES_HOME", "root")
    ensure_hermes_home()
    assert (tmp_path / "root" / "sessions").is_dir()

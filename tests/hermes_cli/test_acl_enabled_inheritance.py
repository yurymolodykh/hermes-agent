"""``acl.enabled`` is a deployment flag: a profile home inherits the root's answer.

The defect (measured on the live install): inside a profile-scoped context the switch reported
False while the root said True —

    root home      : /home/hermes/.hermes          acl_enabled: True  | multi_user: True
    profile home   : .../profiles/01-orchestrator   acl_enabled: False | multi_user: True

``hermes_acl_identity.multi_user_enabled()`` already inherited from the root; ``acl_enabled()``
read only the process home. Its ``config.yaml`` has no ``acl`` section, so every per-profile
process — a profile-scoped socket, an ``owner_scope``d worker, the sidebar's per-profile store
fan-out — turned owner scoping OFF for the store it was serving, and the listing degraded to
"every row of every profile". That is the mechanism behind the reported leak.

An explicit value in the profile's own file still wins: a per-profile override is a deliberate
act, and the shipped ``DEFAULT_CONFIG`` already carries the section, so the merged read cannot
tell "off" from "unset" — only the user layer can.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

import hermes_acl_scope


@pytest.fixture
def root(monkeypatch, tmp_path):
    """A root with ``profiles/01-maria``; ``HERMES_HOME`` starts at the root."""
    home = tmp_path / "root"
    (home / "profiles" / "01-maria").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _write(path: Path, body: str) -> None:
    path.write_text(textwrap.dedent(body), encoding="utf-8")


def _profile_mode(root: Path, monkeypatch) -> Path:
    profile_home = root / "profiles" / "01-maria"
    monkeypatch.setenv("HERMES_HOME", str(profile_home))
    return profile_home


def test_the_root_flag_is_read_from_the_root(root):
    _write(root / "config.yaml", "acl:\n  enabled: true\n")
    assert hermes_acl_scope.acl_enabled() is True


def test_a_profile_without_an_acl_section_inherits_the_root(root, monkeypatch):
    """The defect: this answered False inside a profile-scoped process."""
    _write(root / "config.yaml", "acl:\n  enabled: true\n")
    profile_home = _profile_mode(root, monkeypatch)
    _write(profile_home / "config.yaml", "model:\n  name: x\n")
    assert hermes_acl_scope.acl_enabled() is True


def test_a_profile_that_says_off_still_wins_over_the_root(root, monkeypatch):
    _write(root / "config.yaml", "acl:\n  enabled: true\n")
    profile_home = _profile_mode(root, monkeypatch)
    _write(profile_home / "config.yaml", "acl:\n  enabled: false\n")
    assert hermes_acl_scope.acl_enabled() is False


def test_nobody_asking_means_off(root, monkeypatch):
    """Legacy default intact: neither file mentions the flag."""
    _write(root / "config.yaml", "{}\n")
    profile_home = _profile_mode(root, monkeypatch)
    _write(profile_home / "config.yaml", "{}\n")
    assert hermes_acl_scope.acl_enabled() is False


def test_a_profile_home_whose_root_has_no_flag_stays_off(root, monkeypatch):
    profile_home = _profile_mode(root, monkeypatch)
    _write(profile_home / "config.yaml", "{}\n")
    assert hermes_acl_scope.acl_enabled() is False


def test_the_two_switches_agree_in_a_profile_home(root, monkeypatch):
    """Regression guard for the split the defect came from: enabled and multi_user disagreeing."""
    import hermes_acl_identity

    _write(root / "config.yaml", "acl:\n  enabled: true\n  multi_user: true\n")
    profile_home = _profile_mode(root, monkeypatch)
    _write(profile_home / "config.yaml", "model:\n  name: x\n")
    assert hermes_acl_scope.acl_enabled() is hermes_acl_identity.multi_user_enabled() is True

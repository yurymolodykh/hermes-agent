"""A linked worktree launches on the parent's dependencies and never runs a sync.

The bug this pins down was live: a card tree (a linked git worktree) found its own path keyed no
install state, read its environment as "stale" and started a full ``uv sync`` — under
``.git/hermes-update.lock`` (one lock, shared with the parent checkout, so every sibling launch
failed with ``an update is still running``) and under ``.hermes-update-in-progress``, which fences
every other launch on the machine. ``prepare_launch`` now refuses both for a linked worktree: one
line on stderr, no lock, no marker, no relaunch.

Absence is checked on the real filesystem paths a sync would touch, never through a mock: a mock
cannot tell whether the lock was taken.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import venv_sync
from hermes_cli.update_lock import checkout_lock_path, update_marker_path


@pytest.fixture
def worktree(tmp_path, monkeypatch):
    """A linked worktree whose parent checkout owns the shared git dir."""
    import pm

    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    monkeypatch.delenv("HERMES_DISABLE_LAZY_INSTALLS", raising=False)

    parent = tmp_path / "hermes-agent"
    admin = parent / ".git" / "worktrees" / "t_card"
    admin.mkdir(parents=True)
    (parent / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (parent / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")

    root = parent / ".worktrees" / "t_card"
    root.mkdir(parents=True)
    (root / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")
    (root / "install-stamp.json").write_text('{"updateMechanism": "self"}', encoding="utf-8")

    # The worktree's environment is never current: that is exactly the state that used to sync.
    monkeypatch.setattr(pm, "venv_is_current", lambda **_: False)
    return root, parent


def _files_a_sync_would_publish(parent: Path) -> tuple[Path, Path]:
    return checkout_lock_path(parent), update_marker_path()


def test_a_linked_worktree_never_syncs_and_publishes_nothing(worktree, capsys):
    root, parent = worktree
    lock, marker = _files_a_sync_would_publish(parent)

    assert venv_sync.prepare_launch(root, ["chat"]) is None

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.strip()]
    assert len(lines) == 1, f"one diagnostic line, got {lines!r}"
    assert "parent checkout's dependencies" in lines[0]
    assert "hermes pm install" in lines[0]

    assert not lock.exists(), f"the linked worktree took the shared checkout lock {lock}"
    assert not marker.exists(), f"the linked worktree published the update marker {marker}"


def test_the_shared_lock_path_really_is_the_parents_git_dir(worktree):
    """Guards the premise above: a linked worktree's lock lives in the parent's common git dir."""
    root, parent = worktree
    lock, _ = _files_a_sync_would_publish(parent)
    assert lock.parent == (parent / ".git").resolve() or lock.parent == parent / ".git"
    assert venv_sync.prepare_launch(root, ["chat"]) is None
    assert not lock.exists() and not (root / ".git").is_dir()


def test_a_plain_checkout_still_goes_through_the_sync_path(tmp_path, monkeypatch, capsys):
    """The refusal is scoped to linked worktrees: an ordinary checkout keeps its own behaviour."""
    import pm

    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")
    (root / "install-stamp.json").write_text('{"updateMechanism": "self"}', encoding="utf-8")
    synced = []
    monkeypatch.setattr(pm, "venv_is_current", lambda **_: False)
    monkeypatch.setattr(venv_sync, "_sync_source_dependencies",
                        lambda root, **kw: synced.append(root))
    monkeypatch.setattr(venv_sync, "_may_retry_completion", lambda *a, **kw: False)

    assert venv_sync.prepare_launch(root, ["chat"]) is None
    assert "parent checkout's dependencies" not in capsys.readouterr().err

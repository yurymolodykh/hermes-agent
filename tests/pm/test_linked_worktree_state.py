"""A linked worktree borrows its parent checkout's install state, and never claims its own.

Every card tree and every ``hermes -w`` tree is a *linked* git worktree: the same product tree at
another ``HEAD``. Its path-derived install key names no state of its own, so before this fix a launch
there looked "stale", took the shared checkout update lock and rebuilt the whole environment under a
marker that fences every other launch on the machine (``source-update completion failed`` for every
sibling worker). ``install_state_dir`` answers with the parent's state instead, and
``linked_worktree_parent`` is what tells the two shapes apart without a git process.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pm.environments import install_key, install_state_dir, installs_root, linked_worktree_parent


def _checkout(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    (root / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")
    return root


def _linked(parent: Path, name: str = "card") -> Path:
    """*parent*'s linked worktree: ``.git`` is a file pointing at ``<parent>/.git/worktrees/<name>``."""
    admin = parent / ".git" / "worktrees" / name
    admin.mkdir(parents=True, exist_ok=True)
    root = parent / ".worktrees" / name
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")
    return root


def _state(root: Path, *, facts: bool = True) -> Path:
    state = installs_root() / install_key(root)
    state.mkdir(parents=True, exist_ok=True)
    if facts:
        (state / "facts.json").write_text(json.dumps({"schema": 1, "packages": {}}), encoding="utf-8")
    return state


class TestInstallStateDir:
    def test_a_worktree_with_its_own_facts_uses_its_own_state(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        _state(parent)
        own = _state(worktree)
        assert install_state_dir(worktree) == own

    def test_a_worktree_without_state_borrows_the_parent_states(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        shared = _state(parent)
        # The worktree has no facts of its own: nothing under its key, not even the directory.
        assert not (installs_root() / install_key(worktree)).exists()
        assert install_state_dir(worktree) == shared
        assert install_state_dir(worktree) != installs_root() / install_key(worktree)

    def test_a_plain_checkout_uses_its_own_state(self, tmp_path):
        root = _checkout(tmp_path / "hermes-agent")
        # Even with a parent-looking sibling, a plain checkout resolves only through its own key.
        _state(tmp_path, facts=True)
        own = _state(root, facts=False)
        assert install_state_dir(root) == own

    def test_an_empty_state_dir_is_not_state(self, tmp_path):
        """A leftover directory with no facts.json must not stop the borrow: it holds no environment."""
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        shared = _state(parent)
        _state(worktree, facts=False)
        assert install_state_dir(worktree) == shared


class TestLinkedWorktreeParent:
    def test_git_file_pointing_at_the_admin_dir_names_the_parent(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent, "t_abc")
        assert linked_worktree_parent(worktree) == parent

    def test_a_relative_gitdir_is_resolved_against_the_worktree(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent, "t_rel")
        rel = os.path.relpath(parent / ".git" / "worktrees" / "t_rel", worktree)
        (worktree / ".git").write_text(f"gitdir: {rel}\n", encoding="utf-8")
        assert linked_worktree_parent(worktree) == parent

    def test_a_git_directory_is_a_normal_checkout(self, tmp_path):
        assert linked_worktree_parent(_checkout(tmp_path / "hermes-agent")) is None

    def test_garbage_in_the_git_file_is_not_a_worktree(self, tmp_path):
        root = tmp_path / "broken"
        root.mkdir()
        (root / ".git").write_text("not a gitdir line\n", encoding="utf-8")
        assert linked_worktree_parent(root) is None
        (root / ".git").write_text("gitdir: /tmp/elsewhere\n", encoding="utf-8")
        assert linked_worktree_parent(root) is None

    def test_a_tree_without_dot_git_has_no_parent(self, tmp_path):
        root = tmp_path / "plain"
        root.mkdir()
        assert linked_worktree_parent(root) is None


@pytest.mark.platforms("posix")
def test_a_borrowing_worktree_reads_the_parents_environment_in_a_fresh_process(tmp_path):
    """The answer survives the process boundary: PM's pre-import launcher reads it too."""
    import subprocess
    import sys

    parent = _checkout(tmp_path / "hermes-agent")
    worktree = _linked(parent)
    shared = _state(parent)
    code = (
        "import sys; from pathlib import Path; from pm.environments import install_state_dir; "
        "print(install_state_dir(Path(sys.argv[1])))"
    )
    done = subprocess.run([sys.executable, "-c", code, str(worktree)], cwd=Path(__file__).resolve().parents[2],
                          capture_output=True, text=True, timeout=120, check=False,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).resolve() == shared.resolve()

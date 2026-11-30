"""A linked worktree reads its parent checkout's installs through a link under its OWN key.

Every card tree and every ``hermes -w`` tree is a *linked* git worktree: the same product tree at
another ``HEAD``. Its path-derived install key names no state of its own, so before this fix a launch
there looked "stale", took the shared checkout update lock and rebuilt the whole environment under a
marker that fences every other launch on the machine (``source-update completion failed`` for every
sibling worker).

The answer is a LINK, not a borrowed answer: ``install_state_dir`` always names the tree's own key,
because that directory is also where a sync writes (``facts.json``, ``environments/``, ``inputs/``,
publication and repair markers) — borrowing it outright would let one ``HEAD`` rewrite the live
checkout's dependency record. :func:`ensure_worktree_install_link` publishes the link that makes a
worktree read the parent's committed environment, and ``linked_worktree_parent`` is what tells the
two shapes apart without a git process.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pm.environments import (
    ensure_worktree_install_link,
    install_key,
    install_state_dir,
    installs_root,
    linked_worktree_parent,
)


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

    def test_a_worktree_without_state_still_names_its_own_key(self, tmp_path):
        """Borrowing is never inferred here: this path is also where a sync writes."""
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        shared = _state(parent)
        own = installs_root() / install_key(worktree)
        assert not own.exists()
        assert install_state_dir(worktree) == own
        assert install_state_dir(worktree) != shared

    def test_a_plain_checkout_uses_its_own_state(self, tmp_path):
        root = _checkout(tmp_path / "hermes-agent")
        # Even with a parent-looking sibling, a plain checkout resolves only through its own key.
        _state(tmp_path, facts=True)
        own = _state(root, facts=False)
        assert install_state_dir(root) == own

    def test_an_empty_state_dir_is_not_state(self, tmp_path):
        """A leftover directory with no facts.json holds no environment, so nothing is shared yet."""
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        shared = _state(parent)
        _state(worktree, facts=False)
        assert install_state_dir(worktree) == installs_root() / install_key(worktree)
        assert install_state_dir(worktree) != shared


class TestEnsureWorktreeInstallLink:
    def test_a_worktree_without_state_is_linked_to_the_parents_state(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        shared = _state(parent)
        own = installs_root() / install_key(worktree)

        assert ensure_worktree_install_link(worktree) == own
        assert own.is_symlink(), "the bridge must be a link under the tree's own key"
        assert own.resolve() == shared.resolve()
        assert (own / "facts.json").is_file()

    def test_an_existing_correct_link_is_left_alone(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        _state(parent)
        own = ensure_worktree_install_link(worktree)
        assert own is not None
        inode = own.lstat().st_ino
        assert ensure_worktree_install_link(worktree) == own
        assert own.lstat().st_ino == inode

    def test_a_worktree_with_its_own_facts_is_not_relinked(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        _state(parent)
        own = _state(worktree)
        assert ensure_worktree_install_link(worktree) == own
        assert not own.is_symlink()

    def test_a_plain_checkout_gets_no_link(self, tmp_path):
        root = _checkout(tmp_path / "hermes-agent")
        _state(root.parent)
        assert ensure_worktree_install_link(root) is None
        assert not (installs_root() / install_key(root)).exists()

    def test_a_parent_without_a_committed_environment_links_nothing(self, tmp_path):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        _state(parent, facts=False)
        assert ensure_worktree_install_link(worktree) is None
        assert not (installs_root() / install_key(worktree)).exists()

    def test_an_unwritable_state_root_is_reported_not_raised(self, tmp_path, monkeypatch):
        parent = _checkout(tmp_path / "hermes-agent")
        worktree = _linked(parent)
        _state(parent)

        def refuse(self, target, target_is_directory=False):
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(Path, "symlink_to", refuse)
        assert ensure_worktree_install_link(worktree) is None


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
def test_a_linked_worktree_reads_the_parents_environment_in_a_fresh_process(tmp_path):
    """The link survives the process boundary: PM's pre-import launcher reads it too."""
    import subprocess
    import sys

    parent = _checkout(tmp_path / "hermes-agent")
    worktree = _linked(parent)
    shared = _state(parent)
    own = ensure_worktree_install_link(worktree)
    assert own is not None
    code = (
        "import sys; from pathlib import Path; from pm.environments import install_state_dir; "
        "print(install_state_dir(Path(sys.argv[1])))"
    )
    done = subprocess.run([sys.executable, "-c", code, str(worktree)], cwd=Path(__file__).resolve().parents[2],
                          capture_output=True, text=True, timeout=120, check=False,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
    assert done.returncode == 0, done.stderr
    # The key is the tree's own; what it RESOLVES to is the parent's committed state.
    assert Path(done.stdout.strip()) == own
    assert Path(done.stdout.strip()).resolve() == shared.resolve()

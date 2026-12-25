"""A linked worktree inherits its parent checkout's activation stamps.

A card worktree never has an install of its own: ``hermes_worktree_env``
composes the PARENT's committed environment with the worktree as import root.
The stamps beside the sentinel therefore name the parent, so
``hermes_activation_current`` must validate them against the parent (owner +
input mtimes) and only require the worktree's own dependency inputs to be
content-identical to the parent's. The old code validated the stamps against
the worktree itself, so the parent-composed sentinel always read as "not this
tree's" and every ``run_tests.sh`` re-exec in a card worktree ended in
"did not produce a current environment" (t_8ffec39b).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from pm.environments import ACTIVATION_INPUTS, activation_input_mtimes, record_activation_inputs
from tests.pm.activation_support import bash, posix

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd),
         "-c", "user.name=Test User", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    )


def _parent_checkout(tmp_path: Path) -> Path:
    """A repo-shaped parent checkout with a recorded install (stamps + sentinel)."""
    root = tmp_path / "parent"
    for name in ACTIVATION_INPUTS:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# {name}\n", encoding="utf-8")
    (root / "state").mkdir()
    (root / "state" / "facts.json").touch()
    _git(root, "init", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "init")
    record_activation_inputs(
        root / "state" / "inputs", activation_input_mtimes(root), root,
        test_environment=True,
    )
    return root


def _linked_worktree(parent: Path) -> Path:
    wt = parent / ".worktrees" / "card"
    wt.parent.mkdir()
    _git(parent, "worktree", "add", "-b", "wt/card", str(wt))
    return wt


def _activation_current(root: Path, sentinel: Path) -> str:
    """Source the real scripts/_activation.sh and ask it if the inherited
    environment is current for *root*."""
    env = {**os.environ, "__HERMES_ACTIVATED": posix(sentinel)}
    script = (
        f'. "{posix(REPO_ROOT)}/scripts/_activation.sh"; '
        f'hermes_activation_current "{posix(root)}" && echo CURRENT || echo STALE'
    )
    run = subprocess.run(
        [bash(), "-c", script], capture_output=True, text=True,
        env=env, timeout=60, check=False,
    )
    assert run.returncode == 0, run.stderr
    return run.stdout.strip()


def test_worktree_reads_parent_owned_stamps_as_current(tmp_path: Path) -> None:
    """The parent-composed sentinel must read as current inside the worktree.

    The stamps name the parent and match the parent's inputs; the worktree's
    inputs are content-identical (fresh checkout). The old owner check against
    the worktree itself made this STALE and forced a re-exec failure.
    """
    parent = _parent_checkout(tmp_path)
    wt = _linked_worktree(parent)
    assert _activation_current(wt, parent / "state" / "facts.json") == "CURRENT"


def test_worktree_with_diverged_inputs_is_stale(tmp_path: Path) -> None:
    """Content equality is the whole inheritance contract: a worktree that
    changed a dependency input must NOT inherit the parent's environment."""
    parent = _parent_checkout(tmp_path)
    wt = _linked_worktree(parent)
    (wt / "uv.lock").write_text("# diverged\n", encoding="utf-8")
    assert _activation_current(wt, parent / "state" / "facts.json") == "STALE"

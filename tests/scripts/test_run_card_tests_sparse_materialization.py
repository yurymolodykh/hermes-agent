"""``scripts/run_card_tests.sh`` must materialize a PARTIAL sparse ``tests/`` tree.

Kanban card worktrees are sparse checkouts with ``tests/`` excluded; the runner
is the sanctioned entry point that re-adds ``tests`` on first use. The old guard
keyed on the absence of ``tests/__init__.py``, but provisioning re-adds a
conftest-support subset that *includes* that file — so a partial tree (fixtures
and test modules still skip-worktree) slipped through and collection died with
``ModuleNotFoundError`` on the first excluded import (t_e59c5833: tests/pm
importing ``tests.fakes.main_era_venv`` / ``tests.termux_fixtures``). The guard
must key on skip-worktree entries under ``tests/`` instead.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "run_card_tests.sh"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd),
         "-c", "user.name=Test User", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    )


def test_partial_sparse_tests_tree_is_materialized(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "tests").mkdir()
    script = repo / "scripts" / "run_card_tests.sh"
    shutil.copyfile(SCRIPT, script)
    script.chmod(0o755)
    (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main", str(repo)],
                   check=True, capture_output=True, text=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")

    wt = repo / ".worktrees" / "t_card"
    wt.parent.mkdir()
    _git(repo, "worktree", "add", "-b", "wt/t_card", str(wt))
    # Emulate provisioning's conftest-support subset: the runner and
    # tests/__init__.py are present, the test module stays skip-worktree.
    _git(wt, "sparse-checkout", "set", "scripts/run_card_tests.sh", "tests/__init__.py")
    assert (wt / "tests" / "__init__.py").exists()      # the old guard's blind spot
    assert not (wt / "tests" / "test_ok.py").exists()   # still excluded

    # The runner execs the parent checkout's venv python; a linked worktree with
    # no scripts/_activation.sh resolves the parent to itself, so a .venv
    # symlink to the running interpreter is enough to exercise the real script.
    pydir = wt / ".venv" / "bin"
    pydir.mkdir(parents=True)
    os.symlink(sys.executable, pydir / "python")

    # Run the worktree's own copy of the runner (that is how a card invokes it:
    # HERE resolves to the worktree, and the parent venv is inherited from there).
    result = subprocess.run(
        [str(wt / "scripts" / "run_card_tests.sh"), "tests/test_ok.py"],
        cwd=wt, capture_output=True, text=True, timeout=300, check=False,
    )
    assert (wt / "tests" / "test_ok.py").exists(), result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr

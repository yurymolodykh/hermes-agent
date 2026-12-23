"""The executing code's identity is a fact about the executing tree (t_99792240).

The gateway runs an immutable PM-install generation (no ``.git``). While
``_resolve_repo_dir`` fell back to ``<HERMES_HOME>/hermes-agent``, ``/api/health``
reported the neighbouring checkout's HEAD and the activation reconciliation
(ops-code-activate, gw-restart-planned) always read "match" — even when the
gateway executed an older generation. The executing tree reports its own git,
its own stamp, or unknown — never a neighbouring tree's identity.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from hermes_cli import version_info
from hermes_cli.version_info import (
    _reset_version_info_cache,
    _resolve_repo_dir,
    executing_tree_root,
    get_version_info,
)

# The fixture's own git ignores the developer's config (signing, hooks), and
# commits need an identity without touching the real one.
GIT_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(repo, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        capture_output=True, text=True, check=True, env=GIT_ENV,
    )
    return proc.stdout.strip()


def _make_checkout(path, marker: str) -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    (path / "f.txt").write_text(marker, encoding="utf-8")
    _git(path, "add", "f.txt")
    _git(path, "commit", "-q", "-m", marker)
    return _git(path, "rev-parse", "HEAD")


def _fake_exec_tree(tmp_path, name: str):
    """A tree that stands in for the executing code (no ``.git`` unless added)."""
    tree = tmp_path / name
    (tree / "hermes_cli").mkdir(parents=True)
    (tree / "hermes_cli" / "version_info.py").write_text("", encoding="utf-8")
    return tree


def setup_function():
    _reset_version_info_cache()


def test_tree_without_git_never_reports_a_neighbouring_checkout(tmp_path, monkeypatch):
    """The card contract: no ``.git`` + neighbour with another HEAD → not the neighbour.

    Before the fix this returned the neighbour's HEAD, so ``/api/health`` said
    "match" while the gateway ran a generation the checkout no longer names.
    """
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    # The neighbour exists precisely to prove it is NOT used as identity anymore.
    _make_checkout(tmp_path / "home" / "hermes-agent", "neighbour")
    exec_tree = _fake_exec_tree(tmp_path, "generation")
    monkeypatch.setattr(version_info, "__file__",
                        str(exec_tree / "hermes_cli" / "version_info.py"))
    # The old fallback path: prove it is dead even with a valid process home.
    monkeypatch.setattr("hermes_constants.get_process_hermes_home", lambda: tmp_path / "home")
    monkeypatch.setattr(version_info, "_resolve_stamp_file", lambda: None)

    assert _resolve_repo_dir() is None
    info = get_version_info()
    assert info.commit is None
    assert info.source == "unknown"


def test_executing_tree_reports_its_own_head_not_the_neighbour(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    neighbour_head = _make_checkout(tmp_path / "home" / "hermes-agent", "neighbour")
    exec_tree = _fake_exec_tree(tmp_path, "gen")
    own_head = _make_checkout(exec_tree, "own")
    monkeypatch.setattr(version_info, "__file__",
                        str(exec_tree / "hermes_cli" / "version_info.py"))
    monkeypatch.setattr("hermes_constants.get_process_hermes_home", lambda: tmp_path / "home")
    monkeypatch.setattr(version_info, "_resolve_stamp_file", lambda: None)

    assert _resolve_repo_dir() == exec_tree.resolve()
    info = get_version_info()
    assert info.commit == own_head
    assert info.commit != neighbour_head


def test_stamped_tree_without_git_reports_the_stamp(tmp_path, monkeypatch):
    """A generation carrying a build stamp reports the stamped commit, not a neighbour."""
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    neighbour_head = _make_checkout(tmp_path / "home" / "hermes-agent", "neighbour")
    exec_tree = _fake_exec_tree(tmp_path, "generation")
    stamp = {"schemaVersion": 2, "commit": "b" * 40, "source": "local",
             "updateMechanism": "external", "builtAt": "2026-12-23T00:00:00+00:00"}
    (exec_tree / "install-stamp.json").write_text(json.dumps(stamp), encoding="utf-8")
    monkeypatch.setattr(version_info, "__file__",
                        str(exec_tree / "hermes_cli" / "version_info.py"))
    monkeypatch.setattr("hermes_constants.get_process_hermes_home", lambda: tmp_path / "home")
    monkeypatch.setattr(version_info, "_resolve_stamp_file",
                        lambda: exec_tree / "install-stamp.json")

    info = get_version_info()
    assert info.commit == "b" * 40
    assert info.commit != neighbour_head


def test_executing_tree_root_is_the_module_tree():
    """``executing_tree_root`` names the tree the module was imported from."""
    from pathlib import Path

    assert executing_tree_root() == Path(version_info.__file__).resolve().parent.parent

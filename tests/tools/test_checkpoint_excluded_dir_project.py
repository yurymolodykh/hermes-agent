"""A working directory under an excluded directory must never become a store
project, even when it was captured *before* the directory was excluded.

Reproduces the profile case: ``cache/`` is in the store's ``info/exclude`` yet a
``cache/scratch`` directory was registered as a project (git's ``add -A`` only
honours ``info/exclude`` for *new* paths, not one already tracked).  Gate: the
guards below fail on unmodified ``main`` (no ``_excluded_dir``) and pass after
the fix.
"""

import os

import pytest

from tools.checkpoint_manager import (
    CheckpointManager,
    _project_hash,
    _store_path,
)
import tools.checkpoint_manager as _cm


@pytest.fixture()
def home(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir()
    (home / "config.yaml").write_text("checkpoints:\n  enabled: true\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("tools.checkpoint_manager.CHECKPOINT_BASE", home / "checkpoints")
    monkeypatch.setattr(
        "tools.checkpoint_manager.selected_git_env",
        lambda base=None: dict(base if base is not None else os.environ),
    )
    return home


def _ensure_exclude(store, extra_line):
    """Append a directory exclusion line to the store's info/exclude."""
    exclude = store / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8-sig") if exclude.exists() else ""
    if not existing.endswith("\n"):
        existing += "\n"
    exclude.write_text(existing + extra_line + "\n", encoding="utf-8")


def _project_registered(store, workdir):
    meta = store / "projects" / f"{_project_hash(str(workdir))}.json"
    return meta.exists()


class TestExcludedWorkingDirNeverProject:
    def test_ancestor_directory_exclusion_is_detected(self, home):
        # cache/ is in the store DEFAULT_EXCLUDES, but make it explicit so the
        # assertion stands even if the defaults change.
        _ensure_exclude(_store_path(), "cache/")
        scratch = home / "cache" / "scratch"
        scratch.mkdir(parents=True)
        (scratch / "data.bin").write_bytes(b"\x00" * 10)
        assert _cm._excluded_dir(_store_path(), str(scratch)), \
            "prerequisite: cache/scratch must be recognisable as an excluded dir"

    def test_excluded_workdir_captured_before_exclusion_is_dropped_and_skipped(self, home):
        store = _store_path()
        # Workdir under an excluded directory.
        scratch = home / "cache" / "scratch"
        scratch.mkdir(parents=True)
        (scratch / "data.bin").write_bytes(b"\x00" * 10)
        # It was captured BEFORE cache/ was excluded: write the exclusion now,
        # with the project already registered.
        _ensure_exclude(store, "cache/")
        _cm._touch_project(store, str(scratch))
        assert _project_registered(store, scratch), "precondition: project captured earlier"

        mgr = CheckpointManager(enabled=True, max_snapshots=50)
        result = mgr.ensure_checkpoint(str(scratch), "re-snapshot after exclusion")

        assert _cm._excluded_dir(store, str(scratch)), "workdir is under an excluded dir"
        assert not _project_registered(store, scratch), \
            "excluded workdir must not stay (or become) a store project"
        assert result is False, "snapshot of an excluded workdir must be a skip, not taken"

    def test_first_snapshot_of_excluded_workdir_does_not_register(self, home):
        store = _store_path()
        scratch = home / "cache" / "scratch"
        scratch.mkdir(parents=True)
        (scratch / "data.bin").write_bytes(b"\x00" * 10)
        _ensure_exclude(store, "cache/")

        mgr = CheckpointManager(enabled=True, max_snapshots=50)
        result = mgr.ensure_checkpoint(str(scratch), "first")

        assert not _project_registered(store, scratch), \
            "a never-registered excluded workdir must not become a project"
        assert result is False

    def test_outside_exclusion_workdir_is_still_checkpointed(self, home):
        store = _store_path()
        project = home / "work" / "notes"
        project.mkdir(parents=True)
        (project / "a.py").write_text("x = 1\n")
        mgr = CheckpointManager(enabled=True, max_snapshots=50)
        assert mgr.ensure_checkpoint(str(project), "ctl") is True
        assert _project_registered(store, project)

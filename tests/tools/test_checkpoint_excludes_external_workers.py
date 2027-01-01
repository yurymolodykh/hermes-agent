"""Worker output under ``cron/external-workers/`` never reaches a checkpoint snapshot
(tools/checkpoint_manager.py).

Why this file exists
--------------------
The external-worker runner writes ``*.stdout`` / ``*.stderr`` under
``cron/external-workers/`` and its retention deletes those files in parallel with the
checkpoint's ``git add -A``.  Git enumerates the directory, the file is deleted before
git gets to stat it, and the whole add fails with ``fatal: unable to stat
'cron/external-workers/f03ecfdd....stderr'`` — which surfaced as "Checkpoints are NOT
being taken" for the whole profile (observed 01.01.2027 on card t_ccca8be8).  The
vanished-path retry in ``tools/checkpoint_locks.py`` cannot save this: retention
recreates the file before the existence gate runs.

The fix makes the path invisible to git: ``cron/external-workers/`` joins the volatile
excludes in ``DEFAULT_EXCLUDES``, so ``git add`` never stats it in the first place.
The contract below is behavioural, not a list-membership check: worker output never
appears in the snapshot tree, and sibling ``cron/`` state (``jobs.json``) is still
captured — the exclusion is scoped to the runner's directory, not to all of ``cron/``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import tools.checkpoint_manager as checkpoints
from tools.checkpoint_manager import _project_hash, _ref_name, _run_git, _store_path


@pytest.fixture()
def base(tmp_path, monkeypatch):
    """Isolated checkpoint base — never writes to ~/.hermes/."""
    root = tmp_path / "checkpoints"
    monkeypatch.setattr(checkpoints, "CHECKPOINT_BASE", root)
    monkeypatch.setattr(checkpoints, "_SKIPS_NOTED", set())
    return root


@pytest.fixture()
def manager(base):
    mgr = checkpoints.CheckpointManager(enabled=True, max_snapshots=50, max_total_size_mb=0)
    seen: list[str] = []
    mgr.notice_callback = seen.append
    mgr.notices = seen
    return mgr


@pytest.fixture()
def project(tmp_path):
    d = tmp_path / "project"
    d.mkdir()
    (d / "main.py").write_text("print('hello')\n", encoding="utf-8")
    return d


def _tree(base: Path, project: Path) -> list[str]:
    """File names in the latest snapshot commit of ``project``."""
    store = _store_path(base)
    ok, out, err = _run_git(
        ["ls-tree", "-r", "--name-only", _ref_name(_project_hash(str(project)))],
        store, str(project),
    )
    assert ok, err
    return out.splitlines()


def _worker_output(project: Path) -> Path:
    ext = project / "cron" / "external-workers"
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "f03ecfdd.stderr").write_text("worker stderr\n", encoding="utf-8")
    (ext / "f03ecfdd.stdout").write_text("worker stdout\n", encoding="utf-8")
    return ext


# =========================================================================
# 1. Worker output present at snapshot time → never staged
# =========================================================================

def test_worker_output_is_never_staged(base, manager, project):
    """``cron/external-workers/`` is invisible to ``git add``; sibling cron state is not.

    The exclusion must be scoped: ``cron/jobs.json`` is real profile state a rollback
    should restore, so an over-broad ``cron/`` exclusion would be its own bug.
    """
    _worker_output(project)
    (project / "cron" / "jobs.json").write_text("{}\n", encoding="utf-8")

    assert manager.ensure_checkpoint(str(project), "worker output present") is True
    assert manager._last_failure is None, manager._last_failure
    assert manager.notices == [], manager.notices

    tree = _tree(base, project)
    assert "main.py" in tree
    assert "cron/jobs.json" in tree
    assert not any(p.startswith("cron/external-workers/") for p in tree), tree


# =========================================================================
# 2. A store that captured the output on an older build drops it — even when the
#    files are already gone (the retention race of the incident).
# =========================================================================

def test_store_that_captured_worker_output_drops_it_after_retention(base, manager, project):
    """Pre-fix build captured the runner output; retention then deletes the files.

    The next checkpoint must succeed (the incident's failure mode was ``git add``
    stat-ing a vanished path) and must drop the captured paths from the snapshot —
    ``_unstage_excluded`` removes them from the index without ever reading the files.
    """
    ext = _worker_output(project)
    with pytest.MonkeyPatch.context() as old_build:
        old_build.setattr(
            checkpoints, "DEFAULT_EXCLUDES",
            [p for p in checkpoints.DEFAULT_EXCLUDES if "external-workers" not in p],
        )
        assert manager.ensure_checkpoint(str(project), "old build captured output") is True
        assert "cron/external-workers/f03ecfdd.stderr" in _tree(base, project)

    # Retention deletes the runner output, exactly as it does in parallel with git add.
    import shutil
    shutil.rmtree(ext)
    (project / "main.py").write_text("print('again')\n", encoding="utf-8")

    manager.new_turn()
    assert manager.ensure_checkpoint(str(project), "after retention deleted the output") is True
    assert manager._last_failure is None, manager._last_failure
    assert manager.notices == [], manager.notices

    tree = _tree(base, project)
    assert "main.py" in tree
    assert not any(p.startswith("cron/external-workers/") for p in tree), tree

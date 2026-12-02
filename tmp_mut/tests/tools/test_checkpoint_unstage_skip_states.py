"""A vanished workspace is a *skip*, an uncreated store is a *skip with another name*, a git
refusal is a *failure* — three states, three outcomes (tools/checkpoint_manager.py).

Why this file exists
--------------------
Cards carried ``unstage excluded failed — working directory not found`` notices: the card's
workspace directory had already been removed (or was never created), the run went on, and at
the unstage step ``_run_git`` refused to start because its ``cwd`` was gone.  That is *not* a
lock defect and not a checkpoint refusal: there is no tree to snapshot, so no rollback point
was ever possible, and "Checkpoints are NOT being taken ... not rollback-able until it is
fixed" was a false alarm that masked nothing but itself.

The fix names the state instead of collapsing it:

* workspace gone                     → ``skipped`` / ``workspace gone``, one journal line, no notice;
* store not created (no ``HEAD``)    → ``skipped`` / ``store not created``, no notice;
* store exists but git rejects it    → ``failed`` with git's own stderr, notice as before;
* workspace and store fine, git refuses → ``failed`` with git's own stderr, notice as before.

The store cases are the ones that matter for honesty: a skip may cover only "there is
nothing to do", never "something is broken" — a broken store used to vanish into a journal
line no code path reads.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import tools.checkpoint_manager as checkpoints
from tools.checkpoint_locks import journal_path


@pytest.fixture()
def base(tmp_path, monkeypatch):
    """Isolated checkpoint base — never writes to ~/.hermes/."""
    root = tmp_path / "checkpoints"
    monkeypatch.setattr(checkpoints, "CHECKPOINT_BASE", root)
    # The skip journal is deduplicated per process; a leftover key from an earlier test
    # would silently swallow the line this test is asserting on.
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


def _journal(base: Path) -> list[dict]:
    path = journal_path(base)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# =========================================================================
# 1. Workspace directory gone → skip with a named reason, no traceback, no notice
# =========================================================================

def test_missing_workspace_is_a_named_skip_not_a_failure(base, manager, tmp_path, caplog):
    gone = tmp_path / "never-created"

    assert manager.ensure_checkpoint(str(gone), "card whose workspace is gone") is False

    # Not a failure: nothing is recorded for the card notice channel.
    assert manager._last_failure is None, manager._last_failure
    assert manager.notices == [], manager.notices

    # Exactly one journal line, and it says *why* — a bare "skipped" would be as unreadable
    # as the old "working directory not found".
    skips = [r for r in _journal(base) if r.get("action") == "skipped"]
    assert len(skips) == 1, _journal(base)
    assert skips[0]["reason"] == "workspace gone"
    assert skips[0]["working_dir"] == str(gone)
    # The skip happens before the first git call, so not even a "working directory not found"
    # error line is left behind in the log — that record is what the card used to carry.
    assert "working directory not found" not in caplog.text
    assert "Traceback" not in caplog.text


def test_removed_workspace_is_skipped_too(base, manager, project):
    """The card's directory existed when the run started and was deleted mid-run."""
    manager.ensure_checkpoint(str(project), "first snapshot")
    assert [r for r in _journal(base) if r.get("action")] == []  # nothing journalled for a normal take

    import shutil
    shutil.rmtree(project)
    manager.new_turn()  # a later turn of the same run

    assert manager.ensure_checkpoint(str(project), "after the directory vanished") is False
    assert manager._last_failure is None
    assert manager.notices == []
    skips = [r for r in _journal(base) if r.get("action") == "skipped"]
    assert [r["reason"] for r in skips] == ["workspace gone"]


# =========================================================================
# 2. A store that has not been created yet → skip with its own reason
# =========================================================================

def test_store_not_created_is_skipped_with_its_own_reason(base, manager, project):
    """No ``HEAD`` yet means the store was never created here — nothing to stage into.

    ``_init_store`` normally creates the store, so an absent store is a *fresh* card, not a
    skip: it must be snapshotted and must produce neither a failure nor a skip line.  The
    predicate still names this state ("store not created") because the pre-flight form has to
    answer for the window before ``_init_store`` runs; the honest requirement on the routine
    path is the one asserted below.
    """
    store = checkpoints._store_path(base)
    assert not store.exists()

    assert checkpoints._checkpoint_skip_reason(store, project) == "store not created"

    # Routine path: an absent store is created and snapshotted — no failure, no skip line.
    assert manager.ensure_checkpoint(str(project), "first snapshot of a brand-new store") is True
    assert manager._last_failure is None, manager._last_failure
    assert manager.notices == [], manager.notices
    assert [r for r in _journal(base) if r.get("action") == "skipped"] == []


def test_workspace_without_its_own_git_repository_still_snapshots(base, manager, tmp_path):
    """A scratch card has no ``.git``; checkpoints stage through ``GIT_DIR=<store>``.

    Turning "not a git repository *directory*" into a skip would silently stop snapshots for
    every scratch card, so that case must keep working — only the *store* must be a repo.
    """
    scratch = tmp_path / "scratch-card"
    scratch.mkdir()
    (scratch / "note.md").write_text("work\n", encoding="utf-8")
    assert not (scratch / ".git").exists()

    assert manager.ensure_checkpoint(str(scratch), "scratch card") is True
    assert [row["reason"] for row in manager.list_checkpoints(str(scratch))] == ["scratch card"]


# =========================================================================
# 2b. A store that exists but which git rejects is a FAILURE, not a skip
# =========================================================================

@pytest.mark.parametrize("damage", ["remove_objects", "corrupt_head"])
def test_damaged_store_fails_loudly_instead_of_skipping(base, manager, project, damage):
    """``HEAD`` present but the store unusable → git's own refusal reaches the card.

    A store with ``HEAD`` was accepted by ``_init_store``, so every later rejection (objects
    directory removed by a disk cleanup, corrupt ``HEAD``, unmounted volume, partial restore)
    is a dead checkpoint stream that needs a human.  Enumerating breakage modes would go
    stale, so the decision is handed to git: the refusal must land in ``_last_failure`` and
    in the card notice, and must *not* be journalled as a routine skip — a skip line in a
    write-only journal is exactly the silent death this stage exists to prevent.
    """
    import shutil

    store = checkpoints._store_path(base)
    assert checkpoints._init_store(store, str(project)) is None
    assert manager.ensure_checkpoint(str(project), "first snapshot") is True
    manager.new_turn()

    if damage == "remove_objects":
        shutil.rmtree(store / "objects")
    else:
        (store / "HEAD").write_text("not a ref\n", encoding="utf-8")
    assert (store / "HEAD").exists()

    assert manager.ensure_checkpoint(str(project), f"after {damage}") is False

    failure = manager._last_failure
    assert failure is not None, "a damaged store must not be reported as a routine skip"
    assert failure["stage"] == "unstage excluded", failure
    # git's own stderr, not a stand-in message: the card must be able to tell why.
    assert "fatal:" in failure["error"], failure
    assert manager.notices, "the card must be told, not just the journal"
    assert f"after {damage}" not in manager.notices[0]  # it is a failure notice, not a skip line
    assert "Checkpoints are NOT being taken" in manager.notices[0], manager.notices
    assert failure["error"] in manager.notices[0], (failure, manager.notices)
    assert [r for r in _journal(base) if r.get("action") == "skipped"] == []


# =========================================================================
# 2c. A store deleted AFTER _init_store is a FAILURE, not "store not created"
# =========================================================================

def test_store_deleted_after_init_fails_instead_of_reporting_not_created(base, manager, project, monkeypatch):
    """The store existed when the snapshot started, so losing it mid-take is a refusal.

    ``_unstage_excluded`` runs *after* ``_init_store``, which already guaranteed ``HEAD``; the
    tree the card wanted to snapshot was there, so a rollback was still possible.  Asking the
    skip predicate for the store again at that point would collapse this window into
    ``skipped / store not created`` — journal only, no card notice — and hide a real failure.
    """
    import shutil

    assert checkpoints._init_store(checkpoints._store_path(base), str(project)) is None
    assert manager.ensure_checkpoint(str(project), "first snapshot") is True
    manager.new_turn()

    store = checkpoints._store_path(base)
    original = checkpoints._dir_file_count

    def remove_store_after_init(path):
        # Runs inside _take() after _init_store: the store is gone from here on.
        count = original(path)
        if store.exists():
            shutil.rmtree(store)
        return count

    monkeypatch.setattr(checkpoints, "_dir_file_count", remove_store_after_init)

    assert manager.ensure_checkpoint(str(project), "after the store vanished") is False

    failure = manager._last_failure
    assert failure is not None, "a store lost mid-take must not be reported as a routine skip"
    assert failure["stage"] == "unstage excluded", failure
    assert "fatal:" in failure["error"], failure
    assert manager.notices, "the card must be told, not just the journal"
    assert "fatal:" in manager.notices[0], manager.notices
    assert failure["error"] in manager.notices[0], (failure, manager.notices)
    assert [r for r in _journal(base) if r.get("action") == "skipped"] == []


# =========================================================================
# 3. A real git refusal is never suppressed
# =========================================================================

def test_real_git_refusal_still_fails_loudly(base, manager, project, monkeypatch):
    """Workspace present, store a real repo, git refuses → failure with git's own stderr."""
    original = checkpoints._run_git

    def refuse_unstage(args, *rest, **kwargs):
        if list(args)[:2] == ["ls-files", "--cached"] and any(
            str(a).startswith("--exclude-from=") for a in args
        ):
            return False, "", "fatal: index file corrupt"
        return original(args, *rest, **kwargs)

    monkeypatch.setattr(checkpoints, "_run_git", refuse_unstage)

    assert manager.ensure_checkpoint(str(project), "real refusal") is False

    failure = manager._last_failure
    assert failure is not None
    assert failure["stage"] == "unstage excluded"
    assert "index file corrupt" in failure["error"]
    assert manager.notices and "unstage excluded failed" in manager.notices[0]
    # And it is *not* journalled as a skip.
    assert [r for r in _journal(base) if r.get("action") == "skipped"] == []


def test_repeated_turns_journal_the_skip_once(base, manager, project):
    """A vanished workspace is hit on every turn; the journal must not fill with it.

    One fact, one line: a line per turn reads as a recurring failure and drowns the genuine
    refusals the journal exists to surface.
    """
    manager.ensure_checkpoint(str(project), "first snapshot")
    import shutil
    shutil.rmtree(project)

    for turn in range(3):
        manager.new_turn()
        assert manager.ensure_checkpoint(str(project), f"turn {turn}") is False

    skips = [r for r in _journal(base) if r.get("action") == "skipped"]
    assert len(skips) == 1, skips
    assert skips[0]["reason"] == "workspace gone"
    assert manager._last_failure is None
    assert manager.notices == []


def test_skip_reason_helper_distinguishes_all_three_states(base, project, tmp_path):
    """The three-way predicate itself, without going through a whole snapshot."""
    store = checkpoints._store_path(base)
    assert checkpoints._checkpoint_skip_reason(store, tmp_path / "absent") == "workspace gone"
    # Store not yet initialised → not created (still a skip, but with its own name).
    assert checkpoints._checkpoint_skip_reason(store, project) == "store not created"
    # A real store, a real directory → proceed.
    assert checkpoints._init_store(store, str(project)) is None
    assert checkpoints._checkpoint_skip_reason(store, project) is None
    # A store git will reject is NOT a skip here: the decision belongs to git's own refusal.
    (store / "objects").rename(store / "objects-away")
    assert checkpoints._checkpoint_skip_reason(store, project) is None
    (store / "objects-away").rename(store / "objects")

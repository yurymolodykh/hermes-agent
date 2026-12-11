"""Real history retention and failure propagation at the public pruning callers."""
from __future__ import annotations

import os

import pytest

import tools.checkpoint_manager as checkpoints
from tools import checkpoint_maintenance


@pytest.fixture
def history(tmp_path, monkeypatch):
    base = tmp_path / "checkpoints"
    monkeypatch.setattr(checkpoints, "CHECKPOINT_BASE", base)
    project = min((tmp_path / name for name in ("project-a", "project-b")),
                  key=lambda path: checkpoints._project_hash(str(path)))
    project.mkdir()
    manager = checkpoints.CheckpointManager(enabled=True, max_total_size_mb=0)
    blob = project / "old.bin"
    blob.write_bytes(os.urandom(1_300_000))
    assert manager.ensure_checkpoint(str(project), "large-oldest")
    blob.unlink()
    for index in range(5):
        (project / "small.txt").write_text(str(index), encoding="utf-8")
        manager.new_turn()
        assert manager.ensure_checkpoint(str(project), f"small-{index}")
    return base, project, manager


def test_auto_maintenance_logs_a_size_cap_reclaim_without_dropping_entries(history, caplog, monkeypatch):
    """A size-cap reclaim that deletes no project entry must still reach the journal.

    ``enforce_size`` trims the oldest commit of an existing project and repacks: the store
    shrinks, ``bytes_freed`` is positive, and both deletion counters stay zero. The old
    ``if total > 0`` gate logged nothing at all there, so an operator could not tell "the
    chore never ran" from "the chore freed megabytes" (profile 09: 152.6 -> 139.5 MiB).
    The line is causally neutral on purpose: a deferred ``.gc-pending`` reclaim frees bytes
    too, so the wording must not claim the size cap ran.
    """
    import logging

    base, _project, _ = history
    store = checkpoints._store_path(base)
    caplog.set_level(logging.DEBUG, logger="tools.checkpoint_maintenance")
    assert checkpoints._dir_size_bytes(store) > 1024 * 1024

    out = checkpoint_maintenance.maybe_auto_prune_checkpoints(
        retention_days=0, min_interval_hours=0, checkpoint_base=base, max_total_size_mb=1,
    )

    result = out["result"]
    assert out["skipped"] is False
    assert result["errors"] == 0
    assert result["deleted_orphan"] == 0 and result["deleted_stale"] == 0  # nothing dropped
    assert result["bytes_freed"] > 0                                      # but space was freed
    assert checkpoints._dir_size_bytes(store) <= 1024 * 1024
    assert "auto-maintenance: reclaimed" in caplog.text
    assert "no entries dropped" in caplog.text
    # The cause is not asserted: neither the cap nor a gc may be claimed by name.
    assert "size cap enforced" not in caplog.text
    # The deletion wording stays reserved for runs that actually dropped something.
    assert "auto-maintenance: pruned" not in caplog.text


def test_auto_maintenance_stays_quiet_at_info_when_the_store_is_under_the_cap(history, caplog):
    """Negative control: a run with nothing to reclaim must not add INFO noise per tick."""
    import logging

    base, _, _ = history
    caplog.set_level(logging.DEBUG, logger="tools.checkpoint_maintenance")

    out = checkpoint_maintenance.maybe_auto_prune_checkpoints(
        retention_days=0, min_interval_hours=0, checkpoint_base=base, max_total_size_mb=500,
    )

    result = out["result"]
    assert result["errors"] == 0
    assert result["deleted_orphan"] == 0 and result["deleted_stale"] == 0
    assert result["bytes_freed"] == 0
    info_records = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert info_records == []
    assert "nothing to reclaim" in caplog.text  # (б) is still distinguishable at DEBUG


def test_auto_maintenance_does_not_blame_the_cap_for_a_deferred_gc(history, caplog):
    """A reclaim that lands a deferred ``.gc-pending`` repack freed bytes, but no cap ran.

    Live profiles 02 and 08 sit *under* their cap with a stranded ``.gc-pending`` and still
    shrink on the next chore; the journal must not report that as an enforced size cap.
    """
    import logging

    from tools.checkpoint_pruning import GC_PENDING_NAME

    base, _, _ = history
    store = checkpoints._store_path(base)
    # A deferred repack only frees something when loose objects are waiting to be pruned:
    # a killed ``git gc`` strands the replaced objects and marks the store.
    loose = store / "unreferenced.bin"
    loose.write_bytes(os.urandom(2_000_000))
    ok, _, err = checkpoints._run_git(["hash-object", "-w", "-t", "blob", str(loose)],
                                      store, str(base))
    assert ok, err
    loose.unlink()
    (store / GC_PENDING_NAME).touch()
    caplog.set_level(logging.DEBUG, logger="tools.checkpoint_maintenance")

    out = checkpoint_maintenance.maybe_auto_prune_checkpoints(
        retention_days=0, min_interval_hours=0, checkpoint_base=base,
        max_total_size_mb=0,  # the cap is off entirely
    )

    result = out["result"]
    assert result["errors"] == 0
    assert result["deleted_orphan"] == 0 and result["deleted_stale"] == 0
    assert not (store / GC_PENDING_NAME).exists()  # the deferred gc did run
    assert result["bytes_freed"] > 0
    assert "auto-maintenance: reclaimed" in caplog.text
    assert "no entries dropped" in caplog.text
    assert "size cap" not in caplog.text


def test_auto_maintenance_keeps_the_pruned_wording_when_entries_are_dropped(history, caplog):
    """Backwards compatibility: a run that deletes entries keeps the ``pruned`` line the
    status parsers key on, and does not emit the size-cap line."""
    import json
    import logging

    base, project, _ = history
    store = checkpoints._store_path(base)
    meta = checkpoints._project_meta_path(store, checkpoints._project_hash(str(project)))
    state = json.loads(meta.read_text(encoding="utf-8"))
    state["last_touch"] = 1  # stale by any retention window
    meta.write_text(json.dumps(state), encoding="utf-8")
    caplog.set_level(logging.DEBUG, logger="tools.checkpoint_maintenance")

    out = checkpoint_maintenance.maybe_auto_prune_checkpoints(
        retention_days=1, min_interval_hours=0, delete_orphans=False,
        checkpoint_base=base, max_total_size_mb=0,
    )

    result = out["result"]
    assert result["deleted_stale"] == 1
    assert "auto-maintenance: pruned 1 entry(ies)" in caplog.text
    assert "reclaimed" in caplog.text
    # The no-drop line is a different state: it must not appear next to a deletion.
    assert "no entries dropped" not in caplog.text
    assert "size cap enforced" not in caplog.text


def test_auto_maintenance_does_not_claim_the_cap_was_enforced_after_an_error(history, caplog, monkeypatch):
    """A run that freed bytes but reported an error must not log a success-shaped line:
    ``enforce_size`` returning False already logged its own warning."""
    import logging

    base, _, _ = history
    caplog.set_level(logging.DEBUG, logger="tools.checkpoint_maintenance")
    original = checkpoint_maintenance.prune_checkpoints

    def erroring_prune(**kwargs):
        result = original(**kwargs)
        result["errors"] += 1
        return result

    monkeypatch.setattr(checkpoint_maintenance, "prune_checkpoints", erroring_prune)

    checkpoint_maintenance.maybe_auto_prune_checkpoints(
        retention_days=0, min_interval_hours=0, checkpoint_base=base, max_total_size_mb=1,
    )

    # Neither the cap nor a reclaim is claimed: the run failed, and "nothing to reclaim"
    # would be a lie when bytes did move.
    assert "size cap enforced" not in caplog.text
    assert "no entries dropped" not in caplog.text
    assert "nothing to reclaim" not in caplog.text
    assert "reclaim incomplete" in caplog.text


def test_maintenance_size_cap_retains_every_snapshot_after_the_only_large_one(history):
    base, project, manager = history
    store = checkpoints._store_path(base)
    assert checkpoints._dir_size_bytes(store) > 1024 * 1024
    result = checkpoint_maintenance.prune_checkpoints(retention_days=0, checkpoint_base=base, max_total_size_mb=1)
    assert result["errors"] == 0
    assert [row["reason"] for row in manager.list_checkpoints(str(project))] == [f"small-{i}" for i in reversed(range(5))]
    assert checkpoints._dir_size_bytes(store) <= 1024 * 1024
    assert (project / "small.txt").read_text(encoding="utf-8") == "4"


def test_snapshot_over_cap_drops_one_round_and_leaves_the_gc_to_the_prune(history):
    """A checkpoint never waits on ``git gc``: over the cap it rewrites the ref once and marks
    the store gc-pending; the periodic prune reclaims the objects and clears the marker."""
    from tools.checkpoint_pruning import GC_PENDING_NAME

    base, project, manager = history
    store = checkpoints._store_path(base)
    manager.max_total_size_mb = 1
    gc_calls = []
    original = checkpoints._run_git

    def count_gc(args, *rest, **kwargs):
        if args[0] == "gc":
            gc_calls.append(args)
        return original(args, *rest, **kwargs)

    (project / "new.txt").write_text("new snapshot", encoding="utf-8")
    manager.new_turn()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(checkpoints, "_run_git", count_gc)
        assert manager.ensure_checkpoint(str(project), "newest")
    assert gc_calls == []
    assert (store / GC_PENDING_NAME).exists()
    assert [row["reason"] for row in manager.list_checkpoints(str(project))] == \
        ["newest"] + [f"small-{i}" for i in reversed(range(5))]
    # Objects are still in the pack until the prune runs.
    assert checkpoints._dir_size_bytes(store) > 1024 * 1024

    result = checkpoint_maintenance.prune_checkpoints(retention_days=0, checkpoint_base=base, max_total_size_mb=1)
    assert result["errors"] == 0
    assert not (store / GC_PENDING_NAME).exists()
    assert checkpoints._dir_size_bytes(store) <= 1024 * 1024
    assert (project / "small.txt").read_text(encoding="utf-8") == "4"


def test_reclaim_stops_before_touching_another_projects_history(history):
    base, first, manager = history
    # Real ref sorting chooses the first victim. Pick the other project so
    # this is a discriminating reclaim-before-next-project assertion.
    other = next(first.parent / name for name in ("project-a", "project-b") if first.name != name)
    other.mkdir()
    for index in range(3):
        (other / "small.txt").write_text(str(index), encoding="utf-8")
        manager.new_turn()
        assert manager.ensure_checkpoint(str(other), f"other-{index}")
    before = manager.list_checkpoints(str(other))
    result = checkpoint_maintenance.prune_checkpoints(retention_days=0, checkpoint_base=base, max_total_size_mb=1)
    assert result["errors"] == 0
    assert manager.list_checkpoints(str(other)) == before
    assert len(manager.list_checkpoints(str(first))) == 5


@pytest.mark.parametrize("failure", ["gc", "reflog", "for-each-ref", "rev-list", "log", "update-ref", "delete-ref"])
def test_maintenance_stops_on_failed_git_without_losing_a_second_snapshot(history, monkeypatch, failure):
    import json

    base, project, manager = history
    original = checkpoint_maintenance._run_git
    rewrites = []
    retention = 0
    if failure == "delete-ref":
        meta = checkpoints._project_meta_path(checkpoints._store_path(base), checkpoints._project_hash(str(project)))
        state = json.loads(meta.read_text(encoding="utf-8"))
        state["last_touch"] = 1
        meta.write_text(json.dumps(state), encoding="utf-8")
        retention = 1

    def fail_one(args, *rest, **kwargs):
        if args[0] == failure or (failure == "delete-ref" and args[:2] == ["update-ref", "-d"]):
            return False, "", "injected Git failure"
        result = original(args, *rest, **kwargs)
        if args[0] == "update-ref" and result[0]:
            rewrites.append(args)
        return result

    with monkeypatch.context() as patcher:
        patcher.setattr(checkpoint_maintenance, "_run_git", fail_one)
        result = checkpoint_maintenance.prune_checkpoints(retention_days=retention, checkpoint_base=base, max_total_size_mb=1)
    assert result["errors"] > 0
    assert len(rewrites) <= 1
    assert len(manager.list_checkpoints(str(project))) >= 5
    if failure == "delete-ref":
        assert meta.is_file()
        assert result["deleted_stale"] == 0


def test_snapshot_pruning_stops_at_a_failed_count_rewrite(history, monkeypatch, caplog):
    """A count trim that cannot rewrite its ref aborts the take-path pruning before the size
    round runs — never a partial history, never a second rewrite on top of a failed one."""
    _, project, manager = history
    manager.max_snapshots = 5
    manager.max_total_size_mb = 1
    (project / "later.txt").write_text("newest", encoding="utf-8")
    manager.new_turn()
    original = checkpoints._run_git
    changed_refs = []

    def refuse_rewrite(args, *rest, **kwargs):
        # The rewrite re-creates commits under their original dates; the snapshot's own
        # commit-tree carries no extra_env.
        if args[0] == "commit-tree" and kwargs.get("extra_env"):
            return False, "", "injected rewrite failure"
        result = original(args, *rest, **kwargs)
        if args[0] == "update-ref" and result[0]:
            changed_refs.append(args)
        return result

    monkeypatch.setattr(checkpoints, "_run_git", refuse_rewrite)
    assert manager.ensure_checkpoint(str(project), "latest")
    assert len(changed_refs) == 1  # The new checkpoint only; the trim failed before update-ref.
    assert "injected rewrite failure" in caplog.text
    store = checkpoints._store_path(checkpoints.CHECKPOINT_BASE)
    ref = checkpoints._ref_name(checkpoints._project_hash(str(project)))
    ok, out, _ = original(["rev-list", "--count", ref], store, str(project))
    assert ok and int(out) == 7  # Nothing trimmed: the failed rewrite left history whole.


def test_restore_keeps_its_target_alive_while_taking_the_safety_snapshot(history):
    _, project, manager = history
    target = manager.list_checkpoints(str(project))[-1]["hash"]
    manager.max_snapshots = 1
    (project / "small.txt").write_text("changed before restore", encoding="utf-8")
    result = manager.restore(str(project), target)
    assert result["success"], result
    assert (project / "old.bin").stat().st_size == 1_300_000


def test_reclaim_repacks_the_whole_pack_at_most_once_per_interval(history):
    """t_4a61a6e7: a whole-pack ``git gc`` (hundreds of MiB on a live checkpoint store) must
    never run again within ``repack_interval_seconds``. The first ``reclaim`` repacks and
    stamps the marker; the next is throttled (``.gc-pending`` kept so the work is reclaimed
    later); once the marker ages past the interval it repacks again. The card's attribution
    measured up to 12 whole-pack rewrites in 10 min under load; this is the regression that
    bounds it to one per interval."""
    import time

    from tools.checkpoint_pruning import REPACK_MARKER_NAME, REPACK_MIN_INTERVAL_SECONDS, Pruner

    base, _, _ = history
    store = checkpoints._store_path(base)
    gc_calls = []
    original = checkpoints._run_git

    def count_gc(args, *rest, **kwargs):
        if args[0] == "gc":
            gc_calls.append(args)
        return original(args, *rest, **kwargs)

    # The spy must be handed to the constructor: ``Pruner`` is a frozen dataclass that
    # captures ``run_git`` at construction, so monkeypatching the module attribute after
    # the object exists leaves the original function bound and the counter empty
    # (review round 1, defect D1).
    pruner = Pruner(count_gc, store, str(base), checkpoints._GIT_TIMEOUT,
                    checkpoints._dir_size_bytes, checkpoints._REFS_PREFIX,
                    repack_interval_seconds=REPACK_MIN_INTERVAL_SECONDS)

    marker = store / REPACK_MARKER_NAME
    assert not marker.exists()
    # Ensure there is something for gc to actually prune so a real repack happens.
    loose = store / "garbage.bin"
    loose.write_bytes(os.urandom(1_000_000))
    ok, _, err = checkpoints._run_git(["hash-object", "-w", "-t", "blob", str(loose)], store, str(base))
    assert ok, err
    pruner.reclaim()
    assert gc_calls == [["gc", "--prune=now", "--quiet"]]  # first reclaim repacks
    assert marker.exists()

    pruner.reclaim()
    assert len(gc_calls) == 1  # throttled: no second repack within the interval

    at = time.time() - REPACK_MIN_INTERVAL_SECONDS - 60
    marker.write_text(str(at), encoding="utf-8")  # the code ages the marker by its content
    pruner.reclaim()
    assert len(gc_calls) == 2  # repacks again once the interval has elapsed


def test_enforce_size_does_not_hollow_snapshots_while_the_repack_is_throttled(history):
    """t_4a61a6e7 D2: a snapshot cut only frees a byte once a whole-pack ``git gc`` prunes it,
    and that repack is bounded to one per interval. While the repack is throttled, an over-cap
    ``enforce_size`` must delete nothing — the review reproduction showed the old loop hollowing
    every project 8,8 -> 1,1 per call while the pack never moved. The honest answer over the cap
    with a spent repack budget is ``False`` with the snapshot set untouched."""
    from tools.checkpoint_pruning import REPACK_MARKER_NAME, REPACK_MIN_INTERVAL_SECONDS, Pruner

    base, first, manager = history
    other = next(first.parent / name for name in ("project-a", "project-b") if first.name != name)
    other.mkdir()
    for index in range(3):
        (other / "small.txt").write_text(str(index), encoding="utf-8")
        manager.new_turn()
        assert manager.ensure_checkpoint(str(other), f"other-{index}")

    store = checkpoints._store_path(base)
    gc_calls = []
    original = checkpoints._run_git

    def count_gc(args, *rest, **kwargs):
        if args[0] == "gc":
            gc_calls.append(args)
        return original(args, *rest, **kwargs)

    pruner = Pruner(count_gc, store, str(base), checkpoints._GIT_TIMEOUT,
                    checkpoints._dir_size_bytes, checkpoints._REFS_PREFIX,
                    repack_interval_seconds=REPACK_MIN_INTERVAL_SECONDS)

    def snapshot_counts():
        refs = pruner._git(["for-each-ref", "--format=%(refname)", pruner.refs_prefix]).splitlines()
        return {ref: len(pruner._commits(ref)) for ref in refs}

    before = snapshot_counts()
    assert len(before) == 2 and all(count > 1 for count in before.values())
    # Unreachable cap (a bare Git store never shrinks below a few hundred KiB): forces the
    # over-cap path without pretending the store can fit today.
    cap = 1024

    # Pass 1: the repack is due — at most one snapshot is cut, behind one real whole-pack gc.
    assert pruner.enforce_size(cap) is False  # honest: the unreachable cap is not met
    after_first = snapshot_counts()
    assert len(gc_calls) == 1
    assert (store / REPACK_MARKER_NAME).exists()
    assert sum(before.values()) - sum(after_first.values()) <= 1

    # Pass 2 on the same interval: the repack is spent, so every snapshot still waiting for
    # that gc survives untouched — no hollowing, no second repack, still an honest False.
    assert pruner.enforce_size(cap) is False
    assert snapshot_counts() == after_first
    assert len(gc_calls) == 1

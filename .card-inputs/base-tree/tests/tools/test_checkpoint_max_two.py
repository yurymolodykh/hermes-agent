"""Proof for the shipped ``checkpoints.max_snapshots: 2`` rollout (card t_a5c59dbc).

Two properties, both exercised through the real take path (``ensure_checkpoint``):

1. The count budget keeps exactly the two newest snapshots per project ref — the ref is
   per project directory (``refs/hermes/<sha256(abs path)[:16]>``), so "no more than 2"
   bounds one project's history, not the whole store.
2. A store over ``max_total_size_mb`` evicts the oldest snapshot on every take instead of
   letting history accumulate; the floor is one snapshot per project, and the deferred
   periodic prune reclaims the freed objects until the store is under the quota.
"""
from __future__ import annotations

import os

import pytest

import tools.checkpoint_manager as checkpoints


def _rev_count(store, project, ref) -> int:
    ok, out, _ = checkpoints._run_git(["rev-list", "--count", ref], store, str(project))
    assert ok, out
    return int(out)


def _blob(store, project, commit, path) -> str:
    ok, out, _ = checkpoints._run_git(["show", f"{commit}:{path}"], store, str(project))
    assert ok, out
    return out


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = tmp_path / "checkpoints"
    monkeypatch.setattr(checkpoints, "CHECKPOINT_BASE", base)
    return base


def test_five_checkpoints_keep_exactly_the_two_newest(home, tmp_path):
    """Five sequential checkpoints in one ref leave exactly two: the newest pair."""
    project = tmp_path / "project"
    project.mkdir()
    manager = checkpoints.CheckpointManager(enabled=True, max_snapshots=2)

    (project / "f.txt").write_text("v0", encoding="utf-8")
    assert manager.ensure_checkpoint(str(project), "v0")
    for index in range(1, 5):
        (project / "f.txt").write_text(f"v{index}", encoding="utf-8")
        manager.new_turn()
        assert manager.ensure_checkpoint(str(project), f"v{index}")

    rows = manager.list_checkpoints(str(project))
    assert [row["reason"] for row in rows] == ["v4", "v3"]

    store = checkpoints._store_path(home)
    ref = checkpoints._ref_name(checkpoints._project_hash(str(project)))
    assert _rev_count(store, project, ref) == 2
    # The survivors are the newest two by content, not two arbitrary commits.
    assert _blob(store, project, rows[0]["hash"], "f.txt").strip() == "v4"
    assert _blob(store, project, rows[1]["hash"], "f.txt").strip() == "v3"


def test_quota_evicts_the_oldest_instead_of_accumulating(home, tmp_path):
    """Over ``max_total_size_mb`` every take drops the oldest snapshot; history never grows.

    The take path defers ``git gc`` (the pack keeps the freed bytes until the periodic
    prune), so while the store stays over the quota each take must keep evicting the
    oldest snapshot instead of accumulating — down to the floor of one per project.
    """
    project = tmp_path / "project"
    project.mkdir()
    manager = checkpoints.CheckpointManager(enabled=True, max_snapshots=100, max_total_size_mb=1)

    blob = project / "old.bin"
    blob.write_bytes(os.urandom(1_300_000))
    assert manager.ensure_checkpoint(str(project), "large-oldest")
    blob.unlink()

    store = checkpoints._store_path(home)
    ref = checkpoints._ref_name(checkpoints._project_hash(str(project)))
    counts = []
    for index in range(3):
        (project / "small.txt").write_text(str(index), encoding="utf-8")
        manager.new_turn()
        assert manager.ensure_checkpoint(str(project), f"small-{index}")
        counts.append(_rev_count(store, project, ref))

    # The first over-cap take evicted the large oldest snapshot; the pack still holds it
    # (gc deferred), so each later take evicted the next oldest instead of accumulating.
    # The floor of one snapshot per project held throughout.
    assert counts == [1, 1, 1]
    assert [row["reason"] for row in manager.list_checkpoints(str(project))] == ["small-2"]

    # The quota is honoured end-to-end: the periodic prune repacks and the store lands
    # under the cap.
    from tools import checkpoint_maintenance

    result = checkpoint_maintenance.prune_checkpoints(
        retention_days=0, checkpoint_base=home, max_total_size_mb=1,
    )
    assert result["errors"] == 0
    assert checkpoints._dir_size_bytes(store) <= 1024 * 1024

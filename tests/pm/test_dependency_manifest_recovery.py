"""A lost dependency manifest is restored from the install's record; repair says why when it cannot.

Regression for the silent no-op behind the 15.12.2026 gateway crash loop: a tree that lost
``pyproject.toml`` made ``recover_if_needed`` return False without a word, so ``hermes pm
repair`` — the only remedy the crash loop pointed at — failed silently while the supervisor
respawned the doomed start. The last committed sync now records the manifest beside the
facts; a repair restores what the tree lost, and refuses out loud when there is no record.
"""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A project tree with a manifest and an isolated install state."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    root = tmp_path / "tree"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname="t"\nversion="1"\n', encoding="utf-8")
    (root / "uv.lock").write_text("# the lock\n", encoding="utf-8")
    return root


def test_record_then_restore_roundtrip(tree):
    from pm.recovery import dependency_manifest_dir, record_dependency_manifest, restore_dependency_manifest

    record_dependency_manifest(tree)
    assert (dependency_manifest_dir(tree) / "pyproject.toml").is_file()
    assert (dependency_manifest_dir(tree) / "uv.lock").is_file()

    (tree / "pyproject.toml").unlink()
    (tree / "uv.lock").unlink()
    assert sorted(restore_dependency_manifest(tree)) == ["pyproject.toml", "uv.lock"]
    assert (tree / "pyproject.toml").read_text(encoding="utf-8") == '[project]\nname="t"\nversion="1"\n'
    assert (tree / "uv.lock").read_text(encoding="utf-8") == "# the lock\n"

    # A file the tree still holds is never overwritten, and a second restore is a no-op.
    (tree / "uv.lock").write_text("# mine\n", encoding="utf-8")
    assert restore_dependency_manifest(tree) == []
    assert (tree / "uv.lock").read_text(encoding="utf-8") == "# mine\n"


def test_record_skips_files_the_tree_lacks(tree):
    from pm.recovery import dependency_manifest_dir, record_dependency_manifest, restore_dependency_manifest

    (tree / "uv.lock").unlink()
    record_dependency_manifest(tree)
    assert (dependency_manifest_dir(tree) / "pyproject.toml").is_file()
    assert not (dependency_manifest_dir(tree) / "uv.lock").exists()
    # Nothing is missing from the tree, so nothing may be invented for it.
    assert restore_dependency_manifest(tree) == []


def test_explicit_repair_restores_the_lost_manifest_and_repairs(tree, monkeypatch, capsys):
    from hermes_cli._early_recovery import recover_if_needed
    from pm.recovery import record_dependency_manifest

    record_dependency_manifest(tree)
    (tree / "pyproject.toml").unlink()
    (tree / "uv.lock").unlink()

    calls: list[Path] = []

    def fake_repair(root):
        # The repair must see the manifest back in place — that is the whole point.
        assert (Path(root) / "pyproject.toml").is_file()
        assert (Path(root) / "uv.lock").is_file()
        calls.append(Path(root))

    monkeypatch.setattr("pm.recovery.repair_dependencies", fake_repair)
    assert recover_if_needed(tree, argv=["pm", "repair"], explicit=True) is True
    assert calls == [tree]
    assert "restored it from the copy recorded" in capsys.readouterr().err


def test_startup_restores_the_manifest_and_repairs_without_being_asked(tree, monkeypatch, capsys):
    """The card's promise: a lost environment comes back on the next start, not on command."""
    from hermes_cli._early_recovery import recover_if_needed
    from pm.recovery import record_dependency_manifest

    record_dependency_manifest(tree)
    (tree / "pyproject.toml").unlink()
    (tree / "uv.lock").unlink()

    calls: list[Path] = []
    monkeypatch.setattr("pm.recovery.repair_dependencies", lambda root: calls.append(Path(root)))
    assert recover_if_needed(tree, argv=["gateway", "run"]) is True
    assert calls == [tree]


def test_explicit_repair_without_a_record_reports_why(tree, capsys):
    from hermes_cli._early_recovery import recover_if_needed

    (tree / "pyproject.toml").unlink()
    assert recover_if_needed(tree, argv=["pm", "repair"], explicit=True) is False
    err = capsys.readouterr().err
    assert "pyproject.toml is missing" in err
    assert "recorded no dependency manifest" in err


def test_startup_without_a_record_stays_silent(tree, capsys):
    """Non-explicit recovery must not add noise to a launch the activation error already reports."""
    from hermes_cli._early_recovery import recover_if_needed

    (tree / "pyproject.toml").unlink()
    assert recover_if_needed(tree, argv=["chat"]) is False
    assert capsys.readouterr().err == ""

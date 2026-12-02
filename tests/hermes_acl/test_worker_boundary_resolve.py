"""``acl.enabled`` resolves the same way in every terminal launch path — including a frozen worker.

The defect (card ``t_96f623ee``): ``LocalEnvironment._run_bash`` applied the Landlock boundary while
the same code inside a managed worker did not. The worker binds a frozen config snapshot
(``agent.managed_worker._bind_worker_config``), ``load_user_config_effective`` answered that snapshot
for EVERY path, and the snapshot is built from the merged config — so it always carries the shipped
``acl: {enabled: false}``. ``_deployment_flag`` therefore saw "the profile says false" everywhere and
the root's ``true`` was never inherited: the boundary silently vanished in every worker.

Two things must hold, and they pull in opposite directions:

* a snapshot whose ``acl.enabled`` is just the shipped default (the profile file never mentions it)
  must NOT count as a profile decision — the root's value is inherited, exactly as outside a worker;
* a profile that explicitly writes ``acl.enabled: false`` must still win — its file is the only place
  that can tell those two apart, because the snapshot cannot.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def homes(monkeypatch, tmp_path):
    """A root home with ``acl.enabled: true`` and a profile home that states nothing."""
    root = tmp_path / "root"
    profile = root / "profiles" / "01-maria"
    profile.mkdir(parents=True)
    (root / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    (profile / "config.yaml").write_text("model:\n  name: x\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(profile))
    return root, profile


def _merged_snapshot(profile: Path) -> dict:
    """What ``build_policy`` freezes for a worker: the merged config, defaults included."""
    cfg = {
        "acl": {"enabled": False, "multi_user": False, "identity_trust": "untrusted",
                "identity_header": "X-Hermes-User-Id", "bindings_file": ""},
        "model": {"name": "x"},
    }
    return cfg


def _run_in_worker(snapshot: dict, home: Path, tmp_path: Path) -> dict:
    """Bind *snapshot* before any runtime import (the worker's contract), then report the flag."""
    script = tmp_path / "worker_flag.py"
    script.write_text(
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
            """
            import json, os
            from agent.safe_worker_policy import _bind_worker_config
            _bind_worker_config(json.loads(os.environ["SNAP"]))
            import hermes_acl_scope as scope
            from hermes_acl.policy import acl_enabled as policy_enabled
            print(json.dumps({
                "user_layer": scope._user_layer_flag("acl", "enabled"),
                "scope": scope.acl_enabled(),
                "policy": policy_enabled(),
            }))
            """
        ),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_PYTEST")}
    env.update(HOME=str(home.parent.parent), HERMES_HOME=str(home),
               PYTHONPATH=str(ROOT), SNAP=json.dumps(snapshot))
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_silent_profile_inherits_the_root_inside_a_frozen_worker(homes, tmp_path):
    """The defect: the shipped default in the snapshot used to answer False here."""
    root, profile = homes
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["user_layer"] is None, result
    assert result["scope"] is True, result
    assert result["policy"] is True, result


def test_an_explicit_false_in_the_profile_still_wins_inside_a_frozen_worker(homes, tmp_path):
    """A snapshot cannot tell "default" from "chosen": the real file has to decide, and it says false."""
    root, profile = homes
    (profile / "config.yaml").write_text("acl:\n  enabled: false\nmodel:\n  name: x\n", encoding="utf-8")
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["user_layer"] is False, result
    assert result["scope"] is False, result
    assert result["policy"] is False, result


def test_an_explicit_true_in_the_profile_wins_over_a_false_root(tmp_path, monkeypatch):
    """The mirror case: inheritance must not override a deliberate per-profile "on"."""
    root = tmp_path / "root"
    profile = root / "profiles" / "01-maria"
    profile.mkdir(parents=True)
    (root / "config.yaml").write_text("acl:\n  enabled: false\n", encoding="utf-8")
    (profile / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(profile))
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["scope"] is True, result


def test_ordinary_processes_are_unchanged(homes):
    """No snapshot bound: the same answers the pre-existing inheritance tests pin."""
    import hermes_acl_scope

    root, profile = homes
    assert hermes_acl_scope._user_layer_flag("acl", "enabled") is None
    assert hermes_acl_scope.acl_enabled() is True


def test_the_snapshot_still_answers_for_its_own_home(homes):
    """The frozen snapshot IS this process's user layer: other keys must read it, not the file."""
    from hermes_cli.config_effective import load_user_config_effective

    root, profile = homes
    (profile / "config.yaml").write_text("model:\n  name: from-file\n", encoding="utf-8")
    snapshot = {"model": {"name": "from-snapshot"}}
    script = profile.parent.parent / "own_home.py"
    script.write_text(
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
            """
            import json, os
            from agent.safe_worker_policy import _bind_worker_config
            _bind_worker_config(json.loads(os.environ["SNAP"]))
            from hermes_cli.config_effective import load_user_config_effective
            print(json.dumps(load_user_config_effective().get("model")))
            """
        ),
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_PYTEST")}
    env.update(HOME=str(root.parent), HERMES_HOME=str(profile), PYTHONPATH=str(ROOT),
               SNAP=json.dumps(snapshot))
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    model = json.loads(done.stdout.strip().splitlines()[-1])
    # the effective layer canonicalises a root-level name into ``default``
    assert "from-snapshot" in json.dumps(model), model
    assert "from-file" not in json.dumps(model), model

"""Regression: a relative HERMES_HOME must never materialize a home skeleton.

Incident 2026-12-25 05:12:16: a process with cwd=platform tree and HERMES_HOME="p" (a bare
profile name) reached ``ensure_hermes_home()`` and created an untracked Hermes-home ``p/``
(default SOUL.md + the full ``_HERMES_HOME_SUBDIRS`` skeleton) inside the git checkout, which
failed the nightly-restart fitness gate. ``ensure_hermes_home()`` now refuses a relative home
with an explicit error. Read-only consumers of a relative home (webapp launcher page URI,
vault login reader) keep their documented contract — creation is the damage, so the refusal
lives at the materialization point.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_cli.config import ensure_hermes_home
from hermes_constants import (
    get_scratch_dir,
    reset_hermes_home_override,
    set_hermes_home_override,
)


def test_relative_env_home_is_refused_and_never_created(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HERMES_HOME", "p")
    with pytest.raises(ValueError, match="absolute path"):
        ensure_hermes_home()
    assert not (tmp_path / "p").exists(), "relative home skeleton leaked into cwd"


def test_relative_override_is_refused_and_never_created(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    token = set_hermes_home_override("p")
    try:
        with pytest.raises(ValueError, match="absolute path"):
            ensure_hermes_home()
    finally:
        reset_hermes_home_override(token)
    assert not (tmp_path / "p").exists(), "relative override skeleton leaked into cwd"


def test_absolute_home_still_materializes(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    ensure_hermes_home()
    assert (home / "sessions").is_dir()


def test_existing_relative_home_still_supported(tmp_path, monkeypatch):
    """A relative home that ALREADY exists keeps working (webapp/vault contract): only
    creating a new relative home under cwd is refused."""
    (tmp_path / "root").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HERMES_HOME", "root")
    ensure_hermes_home()
    assert (tmp_path / "root" / "sessions").is_dir()


def test_relative_home_equal_to_cwd_is_refused_and_cwd_untouched(tmp_path, monkeypatch):
    """``HERMES_HOME="."`` — ``Path('.')`` is relative but ``is_dir()`` is true, so the
    plain existence check lets it through and the FULL skeleton lands in cwd. The guard
    must also refuse a relative home that resolves to the cwd itself."""
    monkeypatch.chdir(tmp_path)
    before = sorted(os.listdir(tmp_path))  # harness sandbox entries (hermes_test)
    monkeypatch.setenv("HERMES_HOME", ".")
    with pytest.raises(ValueError, match="absolute path"):
        ensure_hermes_home()
    assert sorted(os.listdir(tmp_path)) == before, "skeleton scattered into cwd via HERMES_HOME=."


def test_get_scratch_dir_never_creates_relative_home(tmp_path, monkeypatch):
    """The boot hook (hermes_bootstrap → export_scratch_tmp_env → get_scratch_dir) runs
    BEFORE ensure_hermes_home's refusal, so its mkdir was the first write that recreated
    the stray home the guard then accepted (is_dir() flipped true). get_scratch_dir must
    return the path for a relative base without creating anything."""
    monkeypatch.chdir(tmp_path)
    scratch = get_scratch_dir("p")
    assert scratch == Path("p") / "cache" / "scratch"
    assert not (tmp_path / "p").exists(), "boot scratch mkdir created a relative home in cwd"


def test_boot_with_relative_home_creates_no_home_skeleton(tmp_path):
    """End-to-end boot path of the 25.12 incident: ``python -m hermes_cli.main --version``
    with HERMES_HOME=p in an empty cwd must exit 0 and leave the cwd COMPLETELY empty —
    neither the boot hook (hermes_bootstrap → export_scratch_tmp_env → get_scratch_dir),
    nor ensure_hermes_home, nor the passive update-check cache writer
    (hermes_cli/source_check.py ``_write_cache`` → ``p/source-checks/``) may create a home
    relative to cwd. Every writer of the class is covered: the cwd must hold nothing at all."""
    repo_root = Path(__file__).resolve().parents[2]
    cwd = tmp_path / "work"
    cwd.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k not in {"HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR", "TMP", "TEMP"}}
    env["HERMES_HOME"] = "p"
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "--version"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    leftovers = sorted(os.listdir(cwd))
    assert not leftovers, f"boot materialized {leftovers} in cwd (incident t_9e3f41b3 writer class)"


def _run_status_in_empty_cwd(tmp_path, hermes_home):
    """Run ``python -m hermes_cli.main status`` in an empty cwd with the given HERMES_HOME."""
    repo_root = Path(__file__).resolve().parents[2]
    cwd = tmp_path / "work"
    cwd.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k not in {"HERMES_HOME", "HERMES_SCRATCH_DIR", "TMPDIR", "TMP", "TEMP"}}
    env["HERMES_HOME"] = hermes_home
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "status"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=180,
    )
    return proc, sorted(os.listdir(cwd))


def test_status_with_relative_home_creates_nothing_in_cwd(tmp_path):
    """``hermes status`` path: setup_logging() runs at module import BEFORE ensure_hermes_home's
    refusal and used to mkdir ``p/logs`` — is_dir() flipped true, the guard passed and the full
    skeleton landed in cwd. The whole CLI entry must leave the cwd empty (either a refusal with
    rc != 0 or a clean exit), never a directory."""
    proc, leftovers = _run_status_in_empty_cwd(tmp_path, "p")
    assert not leftovers, (
        f"hermes status materialized {leftovers} in cwd (setup_logging pre-guard writer class): "
        f"rc={proc.returncode} stdout={proc.stdout[-500:]!r} stderr={proc.stderr[-500:]!r}"
    )
    if proc.returncode != 0:
        assert "HERMES_HOME must be an absolute path" in proc.stderr


def test_status_with_dot_home_creates_nothing_in_cwd(tmp_path):
    """``HERMES_HOME=.``: the guard refuses, but setup_logging ran first and left ``logs/``
    (agent.log, errors.log) in cwd. The refusal must leave the cwd untouched."""
    proc, leftovers = _run_status_in_empty_cwd(tmp_path, ".")
    assert not leftovers, (
        f"hermes status with HERMES_HOME=. left {leftovers} in cwd: "
        f"rc={proc.returncode} stdout={proc.stdout[-500:]!r} stderr={proc.stderr[-500:]!r}"
    )
    if proc.returncode != 0:
        assert "HERMES_HOME must be an absolute path" in proc.stderr

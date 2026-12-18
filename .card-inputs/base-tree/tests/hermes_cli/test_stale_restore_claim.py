"""A restore claim naming a dead process is dropped; a live one is left alone.

The claim is an OS lock, so a killed launch's lock is already gone — but its FILE stays in
``.git/``, and every launch (older launchers, an operator, the Desktop's diagnosis) reads it as
"a source update is unfinished". Live instance: ``.git/hermes-update-pull.claim`` with
``pid=2087041`` from 26.11, mapping to no process, warning on every CLI call.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from hermes_cli import _early_recovery as er


@pytest.fixture
def git_dir(tmp_path) -> Path:
    path = tmp_path / "repo" / ".git"
    path.mkdir(parents=True)
    return path


def _claim(git_dir: Path, pid: int) -> Path:
    path = git_dir / er._RESTORE_CLAIM
    path.write_text(f"pid={pid}\n", encoding="utf-8")
    return path


def _dead_pid() -> int:
    """A pid that is certainly not running: a child that already exited and was reaped."""
    import subprocess
    import sys

    child = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"],
                           capture_output=True, text=True, timeout=60, check=False)
    assert child.returncode == 0, child.stderr
    pid = int(child.stdout.strip())
    assert not er._pid_is_running(pid)
    return pid


def test_a_claim_naming_a_dead_pid_is_dropped_with_one_line(git_dir, capsys):
    claim = _claim(git_dir, _dead_pid())
    assert er.reclaim_stale_restore_claim(git_dir) is True
    assert not claim.exists(), "the dead claim is still on disk"
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.strip()]
    assert len(lines) == 1, lines
    assert "restore claim" in lines[0] and "is gone" in lines[0]


def test_a_claim_naming_a_live_pid_is_left_in_place(git_dir):
    claim = _claim(git_dir, os.getpid())
    assert er.reclaim_stale_restore_claim(git_dir) is False
    assert claim.is_file()
    assert claim.read_text(encoding="utf-8") == f"pid={os.getpid()}\n"


def test_a_claim_naming_a_live_process_is_left_in_place_too(git_dir):
    """Not just our own pid: any running process's claim is a real holder, not a leftover."""
    import subprocess
    import sys
    import time

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        deadline = time.monotonic() + 30
        while not er._pid_is_running(child.pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        claim = _claim(git_dir, child.pid)
        assert er.reclaim_stale_restore_claim(git_dir) is False
        assert claim.is_file()
    finally:
        child.kill()
        child.wait(timeout=60)


def test_a_claim_with_no_pid_is_never_guessed_away(git_dir):
    claim = git_dir / er._RESTORE_CLAIM
    claim.write_text("", encoding="utf-8")
    assert er.reclaim_stale_restore_claim(git_dir) is False
    assert claim.is_file()
    claim.write_text("pid=not-a-number\n", encoding="utf-8")
    assert er.reclaim_stale_restore_claim(git_dir) is False
    assert claim.is_file()


def test_no_claim_file_is_a_no_op(git_dir):
    assert er.reclaim_stale_restore_claim(git_dir) is False
    assert not (git_dir / er._RESTORE_CLAIM).exists()


def test_a_claim_another_launch_currently_holds_is_never_removed(git_dir):
    """A live holder's flock outranks the pid line: never unlink a claim someone is inside."""
    import fcntl

    if not hasattr(fcntl, "flock"):  # pragma: no cover - posix only
        pytest.skip("no flock on this platform")
    claim = _claim(git_dir, _dead_pid())  # a stale pid, but this process holds the lock
    fd = os.open(claim, os.O_RDWR)
    try:
        assert er._lock_fd(fd, True)
        assert er.reclaim_stale_restore_claim(git_dir) is False
        assert claim.is_file()
    finally:
        er._lock_fd(fd, False)
        os.close(fd)


def test_the_launch_path_drops_the_stale_claim_before_taking_it(git_dir, capsys):
    """The repair costs nothing when the tree is whole: a stale claim does not block a restore."""
    claim = _claim(git_dir, _dead_pid())
    with er._restore_claim(git_dir) as claimed:
        assert claimed is True
        assert claim.is_file(), "the claim this launch holds must exist while it holds it"
        assert claim.read_text(encoding="utf-8") == f"pid={os.getpid()}\n"
    assert "restore claim" in capsys.readouterr().err

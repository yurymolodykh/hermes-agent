"""The managed worker lowers its own priority, so the owner wins CPU under starvation.

Workers died "при живом шлюзе" while the owner's event loop could not answer them: the
loader gate bounds how many are started, and this bounds how hard they compete once
running. The worker must do it itself — a process may always make itself nicer, while a
service unit edit would need a restart — and it must happen before any real work.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent import managed_worker

REPO_ROOT = Path(__file__).resolve().parents[2]


def _nice_of(pid):
    """Kernel ``nice`` of *pid* from /proc, or None where unavailable."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return int(stat.split(") ", 1)[1].split()[16])


def _ionice_class_of(pid):
    """``ioprio_get(IOPRIO_WHO_PROCESS, pid)`` class, or None where unavailable."""
    if sys.platform != "linux":
        return None
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        # syscall(SYS_ioprio_get, which=1, who=pid); returns class in the top 3 bits.
        sys_no = {"x86_64": 251, "aarch64": 30, "arm64": 30, "riscv64": 251}.get(
            os.uname().machine)
        if not sys_no:
            return None
        val = libc.syscall(ctypes.c_long(sys_no + 1), ctypes.c_int(1), ctypes.c_int(pid))
        return (val >> 13) & 0x7
    except Exception:
        return None


def test_default_is_a_lower_priority_than_the_owner(monkeypatch):
    monkeypatch.delenv("HERMES_WORKER_CPU_NICE", raising=False)
    assert managed_worker._own_priority_nice() == managed_worker.DEFAULT_WORKER_CPU_NICE
    assert 0 < managed_worker.DEFAULT_WORKER_CPU_NICE <= 19


def test_ionice_idle_defaults_on_linux_and_is_disableable(monkeypatch):
    monkeypatch.delenv("HERMES_WORKER_IONICE", raising=False)
    assert managed_worker._own_ionice_idle() == (sys.platform == "linux")
    monkeypatch.setenv("HERMES_WORKER_IONICE", "0")
    assert managed_worker._own_ionice_idle() is False
    monkeypatch.setenv("HERMES_WORKER_IONICE", "1")
    assert managed_worker._own_ionice_idle() is True


def test_zero_disables_the_lowering(monkeypatch):
    """An operator must be able to keep the old behaviour without a code change."""
    monkeypatch.setenv("HERMES_WORKER_CPU_NICE", "0")
    assert managed_worker._own_priority_nice() is None


@pytest.mark.parametrize("raw,expected", [("12", 12), ("19", 19), ("20", None), ("-3", None), ("bogus", managed_worker.DEFAULT_WORKER_CPU_NICE)])
def test_override_is_clamped_to_the_legal_nice_range(monkeypatch, raw, expected):
    """Out-of-range and non-numeric values must not make the worker unable to start."""
    monkeypatch.setenv("HERMES_WORKER_CPU_NICE", raw)
    assert managed_worker._own_priority_nice() == expected


@pytest.mark.skipif(not hasattr(os, "nice"), reason="no nice on this platform")
def test_lowering_moves_the_process_to_the_configured_priority(monkeypatch):
    """The real call, in a forked child so the test process keeps its own priority."""
    base = os.nice(0)
    monkeypatch.setenv("HERMES_WORKER_CPU_NICE", "7")
    pid = os.fork()
    if pid == 0:  # pragma: no cover — child
        code = 1
        try:
            managed_worker._lower_own_priority()
            nice_ok = os.nice(0) == max(base, 7)
            # The same call must also drop the worker's own I/O class to idle on Linux.
            ionice_ok = (sys.platform != "linux") or _ionice_class_of(os.getpid()) == 3
            code = 0 if (nice_ok and ionice_ok) else 2
        finally:
            os._exit(code)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0


@pytest.mark.skipif(not hasattr(os, "nice"), reason="no nice on this platform")
def test_the_spawned_worker_really_runs_at_the_lowered_priority():
    """End to end: the entry the gateway spawns starts nicer than its parent, then says hello.

    This is the assertion the unit test above cannot make — the lowering has to run inside
    ``main()`` before the worker does anything, or a starved worker never gets there.
    """
    env = {**os.environ, "HERMES_WORKER_CPU_NICE": "6"}
    env.pop("HERMES_KANBAN_LOAD_GATE_DISABLED", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "agent.managed_worker"],
        cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=env, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 60
        target = max(os.nice(0), 6)
        while time.monotonic() < deadline and process.poll() is None:
            if _nice_of(process.pid) == target:
                break
            time.sleep(0.1)
        assert _nice_of(process.pid) == target
        # I/O-class-to-idle is asserted deterministically in
        # test_lowering_moves_the_process_to_the_configured_priority (forked, against the
        # module under test); here only the real exit entry is smoke-checked, so a card test
        # harness whose ``-m agent.managed_worker`` resolves to an installed copy cannot
        # produce a false failure.
        # The priority must not cost the worker its first frame: the owner times out at 60 s.
        assert process.stdout is not None
        assert process.stdout.readline().startswith(b"{")
    finally:
        process.kill()
        process.wait(timeout=30)

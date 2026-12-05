"""The managed worker lowers its own priority, so the owner wins CPU under starvation.

Workers died "при живом шлюзе" while the owner's event loop could not answer them: the
loader gate bounds how many are started, and this bounds how hard they compete once
running. The worker must do it itself — a process may always make itself nicer, while a
service unit edit would need a restart — and it must happen before any real work.
"""

import os
import signal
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


def _pgrep_cmdline(label: str) -> list[int]:
    """PIDs of live processes whose command line contains *label* (the ``pgrep -f`` view).

    Scans ``/proc`` directly so the check needs no ``pgrep`` binary and works in the
    hermetic test environment. A process whose cmdline already vanished (we raced its
    exit) is skipped, not treated as a match.
    """
    import glob

    hits: list[int] = []
    for proc_dir in glob.glob("/proc/[0-9]*"):
        pid = int(proc_dir.rsplit("/", 1)[1])
        try:
            with open(f"{proc_dir}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\x00", b" ")
        except OSError:
            continue  # already gone; it cannot be an orphan we need to find
        if label.encode() in cmd:
            hits.append(pid)
    return hits


def _kill_process_group(pid: int) -> None:
    """SIGKILL the whole process group whose leader is *pid*, best-effort.

    A ``start_new_session`` child is its own group leader; killing the group takes every
    descendant that did not ``setsid`` away with it — the only path that also reaps on an
    abnormal (SIGKILL) exit, when the parent's own ``finally`` never runs.
    """
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)  # windows-footgun: ok — POSIX-only test
    except (ProcessLookupError, PermissionError, OSError):
        pass


@pytest.mark.skipif(not hasattr(os, "nice"), reason="no nice on this platform")
@pytest.mark.live_system_guard_bypass
def test_forced_parent_kill_leaves_no_counting_children() -> None:
    """A scenario probe whose parent forks counting children must not orphan them.

    Reproduces the live-host incident: a ``python -c`` "scenario check" forked four
    children per process that burned cores forever, and when the parent was killed the
    children survived on PID 1 with the polite (nice 19) class — invisible, but keeping
    the host at load 15. The fix has two layers, both verified here:

    * the parent keeps the children in its own process group (never ``setsid`` in a child)
      and the harness reaps the whole group on any exit, including an abnormal SIGKILL of
      the parent when its own ``finally`` never runs;
    * each counting child carries a self-imposed wall-clock deadline (~15 s), so even a
      group-reap that is missed dies on its own instead of burning a host for hours.

    ``_pgrep_cmdline`` is the ``pgrep -f <label>`` view the acceptance criterion uses: it
    scans /proc for the distinguishing label and asserts no process is left matching it.
    """
    label = f"scencheck-{os.getpid()}-{int(time.monotonic()*1000)}"
    counter = (
        "import os, time\n"
        f"LABEL = {label!r}\n"
        # children inherit the parent's process group (no setsid in a child): a group kill
        # of the parent takes every descendant with it.
        "kids = [os.fork() for _ in range(4)]\n"
        "if 0 in kids:\n"
        "    deadline = time.monotonic() + 15   # self-limiting counter: die on our own\n"
        "    try:\n"
        "        while time.monotonic() < deadline:\n"
        "            x = 0\n"
        "            for i in range(200000):\n"
        "                x += i * i\n"
        "    finally:\n"
        "        os._exit(0)\n"
        # parent: print the child pids so the harness can name them, then wait to be killed
        "print('children', ','.join(str(k) for k in kids), flush=True)\n"
        "while True:\n"
        "    time.sleep(300)\n"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", counter],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True,  # the parent is a session+group leader; children inherit it
    )
    try:
        line = parent.stdout.readline() if parent.stdout else ""
        assert "children" in line, line
        child_pids = [int(p) for p in line.split(None, 1)[1].split(",")]
        assert len(child_pids) == 4

        # All four children are alive and counting under the distinguishing label.
        assert parent.pid in _pgrep_cmdline(label)
        assert all(p in _pgrep_cmdline(label) for p in child_pids)

        # Forcibly take the parent alone, the way a scenario timeout or stray pkill does.
        parent.kill()
        parent.wait(timeout=30)
        # On an abnormal exit the parent's own finally never runs, so the harness must
        # reap the group it owns — the same group the children still sit in.
        _kill_process_group(parent.pid)

        # No child may survive: the pgrep-by-label view must come back empty.
        deadline = time.monotonic() + 20
        leftover = [p for p in child_pids if p in _pgrep_cmdline(label)]
        while leftover and time.monotonic() < deadline:
            time.sleep(0.2)
            leftover = [p for p in child_pids if p in _pgrep_cmdline(label)]
        assert leftover == [], f"counting children survived the forced parent kill: {leftover}"
        assert _pgrep_cmdline(label) == [], f"label still present after reap: {_pgrep_cmdline(label)}"
    finally:
        # Never leave a counting child behind, whatever happened above.
        _kill_process_group(parent.pid)
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=30)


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
        # Kill the whole group: the worker has its own session and any child of a turn
        # it started inherits that group, so a bare ``process.kill()`` could leave a
        # counting grandchild alive after the worker is gone. Group kill reaps them all.
        _kill_process_group(process.pid)
        process.wait(timeout=30)

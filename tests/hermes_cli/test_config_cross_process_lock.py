"""Two ``hermes config set`` PROCESSES must not lose each other's key (lost update).

``_CONFIG_LOCK`` is a ``threading.RLock``: it serializes threads inside one process only. Two CLI
runs each read ``config.yaml``, mutate their own copy and atomically replace the file, so the second
replace silently drops the first run's key::

    P1 read  {witness: {...}}            P2 read  {witness: {...}}
    P1 set providers.proc_a             P2 set providers.proc_b
    P1 replace {witness, proc_a}        P2 replace {witness, proc_b}   <- proc_a erased

``hermes_cli.config_write_lock`` adds the cross-process half: ``<config>.lock`` held across the whole
read-modify-write cycle, reentrant per thread, through ``hermes_cli.auth._file_lock`` (flock/msvcrt).

The race test runs the real CLI in two subprocesses and asserts nothing is lost. It fails on the
pre-fix tree (each process also *replaces* the other's unread marker key, so at least one key from
the 40 writes is missing).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
import hermes_yaml as yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SETS_PER_PROCESS = 20

# Each worker sets its OWN key SETS_PER_PROCESS times (also re-setting a shared counter), so any
# stale-document replace loses data. A plain `config set` of one key 20 times is a no-op after the
# first, which would hide a lost update; writing a per-iteration key keeps every write meaningful.
_WORKER = textwrap.dedent(
    """
    import json, sys
    from hermes_cli.config import set_config_value

    name, count, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    for i in range(count):
        # mode "preload": read the doc first, wait, then write — the widest lost-update window.
        if mode == "preload":
            from hermes_cli.config import require_readable_config_before_write, get_config_path
            require_readable_config_before_write(get_config_path())
        set_config_value(f"providers.{name}.step_{i}", str(i))
    print(json.dumps({"ok": True, "name": name}))
    """
)


@pytest.fixture
def race_home(tmp_path: Path) -> Path:
    """A private ``HERMES_HOME`` with a witness section no writer is allowed to drop."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("", encoding="utf-8")
    # ``_config_version`` and the witness section are load-bearing state no writer may drop.
    (home / "config.yaml").write_text(
        "_config_version: 1\nwitness:\n  keep: true\ndoomed:\n  marker: keep\n", encoding="utf-8"
    )
    return home


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        HERMES_HOME=str(home),
        PYTHONPATH=str(REPO_ROOT),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def _spawn(name: str, home: Path, mode: str = "plain") -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", _WORKER, name, str(SETS_PER_PROCESS), mode],
        cwd=str(REPO_ROOT),
        env=_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_two_processes_writing_the_same_config_lose_nothing(race_home: Path):
    procs = [_spawn("proc_a", race_home), _spawn("proc_b", race_home)]
    outs = []
    for proc in procs:
        out, err = proc.communicate(timeout=300)
        assert proc.returncode == 0, err
        outs.append(json.loads(out.strip().splitlines()[-1]))
    assert [o["name"] for o in outs] == ["proc_a", "proc_b"]

    on_disk = yaml.safe_load((race_home / "config.yaml").read_text(encoding="utf-8"))
    providers = on_disk["providers"]
    for name in ("proc_a", "proc_b"):
        written = {f"step_{i}": str(i) for i in range(SETS_PER_PROCESS)}
        missing = written.keys() - providers[name].keys()
        assert not missing, f"{name}: lost writes {sorted(missing)}"
    assert on_disk["witness"] == {"keep": True}
    assert on_disk["_config_version"] == 1


def test_wide_window_two_processes_reading_before_either_writes(race_home: Path):
    """The preload mode reads the document up front, so both processes hold the same stale base:
    without the lock the second replace erases everything the first wrote."""
    procs = [
        _spawn("proc_a", race_home, "preload"),
        _spawn("proc_b", race_home, "preload"),
    ]
    for proc in procs:
        _out, err = proc.communicate(timeout=300)
        assert proc.returncode == 0, err

    on_disk = yaml.safe_load((race_home / "config.yaml").read_text(encoding="utf-8"))
    providers = on_disk.get("providers") or {}
    assert len(providers.get("proc_a") or {}) == SETS_PER_PROCESS
    assert len(providers.get("proc_b") or {}) == SETS_PER_PROCESS


def test_lock_is_reentrant_for_the_same_thread(race_home: Path, monkeypatch):
    """``save_config`` re-takes the lock from inside an already-held one (its own cycle, then the
    write seam, then ``atomic_config_replace``): a depth-only re-entry, never a self-deadlock."""
    monkeypatch.setenv("HERMES_HOME", str(race_home))
    from hermes_cli.config import get_config_path, load_config, save_config
    from hermes_cli.config_write_lock import config_lock_path, config_write_lock

    path = get_config_path()
    assert config_lock_path(path) == path.with_name("config.yaml.lock")

    cfg = load_config()
    cfg["providers"] = {"nested": {"value": "1"}}
    with config_write_lock(path, timeout_seconds=2):
        # Would block for the 2 s timeout and raise TimeoutError if re-entry were not depth-only.
        save_config(cfg)

    on_disk = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert on_disk["providers"]["nested"]["value"] == "1"


_UNSET_SLOW_WRITE_WORKER = textwrap.dedent(
    """
    import json, sys, time
    from hermes_cli import config as cfgmod

    delay = float(sys.argv[1])
    original = cfgmod._write_user_config

    def slow_write(config_path, user_config):
        # The snapshot is already taken and mutated; announce it, then hold the widest window.
        print("snapshot-taken", flush=True)
        time.sleep(delay)
        original(config_path, user_config)

    cfgmod._write_user_config = slow_write
    cfgmod.unset_config_value("doomed.marker")
    print(json.dumps({"ok": True, "unset": "doomed.marker"}))
    """
)


def _spawn_set(name: str, home: Path) -> subprocess.Popen:
    """A process that runs ``set_config_value`` for its OWN per-iteration keys, under the lock."""
    return subprocess.Popen(
        [sys.executable, "-c", _WORKER, name, str(SETS_PER_PROCESS), "plain"],
        cwd=str(REPO_ROOT),
        env=_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_unset_does_not_erase_a_concurrent_set(race_home: Path):
    """Process A ``set`` vs process B ``unset`` of a DIFFERENT key: B's stale snapshot must not
    erase A's writes.

    ``unset_config_value`` used to read the document outside ``config_write_lock`` and write its
    own copy back at the end; a concurrent ``config set`` that finished in between was lost. The
    unset worker announces its snapshot and pauses before the write, so A's whole run lands inside
    that window deterministically — on the pre-fix tree every one of A's keys disappears.
    """
    unsetter = subprocess.Popen(
        [sys.executable, "-c", _UNSET_SLOW_WRITE_WORKER, "2.0"],
        cwd=str(REPO_ROOT),
        env=_env(race_home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert unsetter.stdout is not None
        # B holds its in-memory snapshot from here on; only now does A start writing.
        assert unsetter.stdout.readline().strip() == "snapshot-taken"
        setter = _spawn_set("proc_a", race_home)
        set_out, set_err = setter.communicate(timeout=300)
        assert setter.returncode == 0, set_err
        assert json.loads(set_out.strip().splitlines()[-1])["name"] == "proc_a"
        unset_out, unset_err = unsetter.communicate(timeout=300)
        assert unsetter.returncode == 0, unset_err
        assert json.loads(unset_out.strip().splitlines()[-1])["ok"] is True
    finally:
        if unsetter.poll() is None:
            unsetter.kill()
            unsetter.communicate(timeout=30)

    on_disk = yaml.safe_load((race_home / "config.yaml").read_text(encoding="utf-8"))
    written = {f"step_{i}": str(i) for i in range(SETS_PER_PROCESS)}
    missing = written.keys() - (on_disk.get("providers", {}).get("proc_a") or {}).keys()
    assert not missing, f"a concurrent set lost its keys to a stale unset write: {sorted(missing)}"
    # B's own work still happened, and the load-bearing state survived both writers.
    assert "marker" not in (on_disk.get("doomed") or {})
    assert on_disk["witness"] == {"keep": True}
    assert on_disk["_config_version"] == 1


def test_held_lock_by_another_process_times_out_with_the_config_path(race_home: Path):
    """An artificial holder in a separate process makes the writer wait, then raise a message that
    names the config path — the operator needs to know WHICH file is contended."""
    holder = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from hermes_cli.auth import _file_lock
        import threading
        lock_path = Path(sys.argv[1])
        with _file_lock(lock_path, threading.local(), 5, "holder"):
            print("held", flush=True)
            time.sleep(30)
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder, str(race_home / "config.yaml.lock")],
        cwd=str(REPO_ROOT),
        env=_env(race_home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "held"
        from hermes_cli.config_write_lock import config_write_lock

        # Through the writer's own wrapper, so the message the CLI shows is the one asserted;
        # the wait is ~1 s (``_file_lock`` floors the timeout) rather than the 15 s a live run uses.
        with pytest.raises(TimeoutError) as excinfo:
            with config_write_lock(race_home / "config.yaml", timeout_seconds=0.2):
                pass
        assert "config.yaml.lock" in str(excinfo.value)
    finally:
        proc.kill()
        proc.communicate(timeout=30)


def test_write_still_works_without_a_kernel_lock(race_home: Path, monkeypatch):
    """On a filesystem without ``flock`` (or an interpreter without ``fcntl``/``msvcrt``)
    ``_file_lock`` degrades to the depth-only guard — a write must still succeed, not raise."""
    from hermes_cli import auth

    monkeypatch.setenv("HERMES_HOME", str(race_home))
    monkeypatch.setattr(auth, "fcntl", None)
    monkeypatch.setattr(auth, "msvcrt", None)
    from hermes_cli.config import get_config_path, load_config, save_config

    cfg = load_config()
    cfg["providers"] = {"noflock": {"value": "yes"}}
    save_config(cfg)

    on_disk = yaml.safe_load(get_config_path().read_text(encoding="utf-8"))
    assert on_disk["providers"]["noflock"]["value"] == "yes"
    assert on_disk["witness"] == {"keep": True}


def test_whole_cycle_wrapper_does_not_invert_the_lock_order(race_home: Path, monkeypatch):
    """A whole-cycle ``config_write_lock`` around a read that takes ``_CONFIG_LOCK`` must not
    invert the lock order against the ``save_config`` side.

    ``write_platform_config_field(raw=False)`` reads through ``load_config()``, which takes the
    in-process ``_CONFIG_LOCK``. An inverted wrapper holds the cross-process ``<config>.lock`` flock
    and then waits for ``_CONFIG_LOCK``; the plugins.py shape (``with config_mod._CONFIG_LOCK:``
    then a read + ``save_config``) holds ``_CONFIG_LOCK`` and waits for the flock inside
    ``save_config`` — an ABBA that stalls a writer for the whole 15 s flock timeout.
    ``config_write_lock`` now takes ``_CONFIG_LOCK`` FIRST, so both sides share one order.

    Deterministic, no scheduler race: the save side is paused *after* ``save_config`` acquired
    ``_CONFIG_LOCK`` but *before* it takes the flock; the platform writer runs into that window.
    Inverted, the writer grabs the free flock and blocks on ``_CONFIG_LOCK``, so the save side then
    times out on the flock. Fixed, the writer blocks on ``_CONFIG_LOCK`` and carries no flock, so
    both complete in order.
    """
    from hermes_cli import config as cfgmod

    monkeypatch.setenv("HERMES_HOME", str(race_home))
    monkeypatch.setenv("HOME", str(race_home))

    real_lock = cfgmod.config_write_lock
    save_holds_config_lock = threading.Event()
    platform_entering = threading.Event()
    results: dict[str, object] = {}

    def timed_lock(path, **kwargs):
        # A short timeout makes a real inversion fail fast instead of hanging 15 s; the lock order,
        # which is what this test is about, is unaffected.
        kwargs.setdefault("timeout_seconds", 3)
        if threading.current_thread().name == "save-side":
            # save_config already holds _CONFIG_LOCK here; give the platform writer its window.
            save_holds_config_lock.set()
            platform_entering.wait(5)
            time.sleep(0.5)
        return real_lock(path, **kwargs)

    def save_side():
        # Exactly the plugins_state.py / onboarding_run.py shape: the caller holds _CONFIG_LOCK
        # across its read-modify-write and then calls save_config, which re-enters it (RLock) and
        # only afterwards takes the flock.
        try:
            with cfgmod._CONFIG_LOCK:
                cfg = cfgmod.load_config()
                cfg.setdefault("probeplat", {})["from_plugin"] = True
                cfgmod.save_config(cfg)
            results["save"] = "ok"
        except BaseException as exc:
            results["save"] = f"{type(exc).__name__}: {exc}"

    def platform_side():
        try:
            cfgmod.write_platform_config_field("probeplat", "enabled", True)
            results["platform"] = "ok"
        except BaseException as exc:
            results["platform"] = f"{type(exc).__name__}: {exc}"

    monkeypatch.setattr(cfgmod, "config_write_lock", timed_lock)

    save_thread = threading.Thread(target=save_side, name="save-side", daemon=True)
    save_thread.start()
    assert save_holds_config_lock.wait(5), "save side never reached the flock"

    platform_thread = threading.Thread(target=platform_side, name="platform-side", daemon=True)
    platform_thread.start()
    platform_entering.set()

    save_thread.join(20)
    platform_thread.join(20)
    assert not save_thread.is_alive(), f"save side hung; results={results}"
    assert not platform_thread.is_alive(), f"whole-cycle writer hung; results={results}"

    assert results.get("save") == "ok", f"save side hit the inverted lock order: {results}"
    assert results.get("platform") == "ok", results

    on_disk = yaml.safe_load((race_home / "config.yaml").read_text(encoding="utf-8"))
    assert on_disk["probeplat"]["from_plugin"] is True
    assert on_disk["platforms"]["probeplat"]["enabled"] is True

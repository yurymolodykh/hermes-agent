"""``config set`` PROCESS A vs ``config unset`` PROCESS B must not lose A's key.

``config set`` was given a cross-process lock over its whole read-modify-write cycle
(``config_write_lock``) but ``unset_config_value`` kept reading the document OUTSIDE the lock and
then writing its own possibly-stale snapshot back. A concurrent ``set`` that lands between that
read and that write is silently erased::

    B read  {witness, doomed: {marker}, ...}      A set providers.proc_a.step_0  (under the lock)
    B unset doomed.marker                          A set providers.proc_a.step_1  ... step_N
    B replace {witness, ...}   <- stale: proc_a erased, its own lock already released

The unset worker widens exactly that window (it sleeps between its read and its write), so the
test is deterministic and does not depend on scheduler timing: on the pre-fix tree B's stale
replace always lands after A's writes, on the fixed tree A blocks on the lock instead.

The lock is reentrant, so ``_write_user_config`` → ``atomic_config_replace`` re-taking it from the
same thread stays a depth-only re-entry (no self-deadlock, no 15 s wait).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import hermes_yaml as yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SETS_BY_A = 10

# Process A: plain ``config set`` of its own key per iteration, under the cross-process lock.
_SET_WORKER = textwrap.dedent(
    """
    import json, sys
    from hermes_cli.config import set_config_value

    count = int(sys.argv[1])
    for i in range(count):
        set_config_value(f"providers.proc_a.step_{i}", str(i))
    print(json.dumps({"ok": True, "wrote": count}))
    """
)

# Process B: ``config unset`` of a DIFFERENT key. ``_write_user_config`` is wrapped to announce
# that B has already read (and mutated) its snapshot, then sleep — the widest lost-update window.
_UNSET_WORKER = textwrap.dedent(
    """
    import json, sys, time
    from hermes_cli import config as cfgmod

    delay = float(sys.argv[1])
    original = cfgmod._write_user_config

    def slow_write(config_path, user_config):
        print("snapshot-taken", flush=True)
        time.sleep(delay)
        original(config_path, user_config)

    cfgmod._write_user_config = slow_write
    cfgmod.unset_config_value("doomed.marker")
    print(json.dumps({"ok": True, "unset": "doomed.marker"}))
    """
)


@pytest.fixture
def race_home(tmp_path: Path) -> Path:
    """A private ``HERMES_HOME`` with a witness section and the key process B will unset."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("", encoding="utf-8")
    (home / "config.yaml").write_text(
        "_config_version: 1\nwitness:\n  keep: true\ndoomed:\n  marker: keep\n",
        encoding="utf-8",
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


def _popen(code: str, *args: str, home: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", code, *args],
        cwd=str(REPO_ROOT),
        env=_env(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_unset_does_not_erase_a_concurrent_set(race_home: Path):
    """B unset one key while A set its own: B must not write a snapshot older than A's writes."""
    unsetter = _popen(_UNSET_WORKER, "2.0", home=race_home)
    assert unsetter.stdout is not None
    try:
        # B holds its in-memory snapshot from here on; only now does A start writing.
        assert unsetter.stdout.readline().strip() == "snapshot-taken"
        setter = _popen(_SET_WORKER, str(SETS_BY_A), home=race_home)
        set_out, set_err = setter.communicate(timeout=300)
        assert setter.returncode == 0, set_err
        assert json.loads(set_out.strip().splitlines()[-1])["wrote"] == SETS_BY_A
        unset_out, unset_err = unsetter.communicate(timeout=300)
        assert unsetter.returncode == 0, unset_err
        assert json.loads(unset_out.strip().splitlines()[-1])["ok"] is True
    finally:
        if unsetter.poll() is None:
            unsetter.kill()
            unsetter.communicate(timeout=30)

    on_disk = yaml.safe_load((race_home / "config.yaml").read_text(encoding="utf-8"))
    written = {f"step_{i}": str(i) for i in range(SETS_BY_A)}
    missing = written.keys() - (on_disk.get("providers", {}).get("proc_a") or {}).keys()
    assert not missing, f"set lost its keys to a stale unset write: {sorted(missing)}"
    # B's own work still happened, and the load-bearing state survived both writers.
    assert "marker" not in (on_disk.get("doomed") or {})
    assert on_disk["witness"] == {"keep": True}
    assert on_disk["_config_version"] == 1

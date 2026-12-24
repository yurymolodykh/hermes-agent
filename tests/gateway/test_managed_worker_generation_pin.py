"""A managed worker keeps the gateway's dependency generation across a facts.json switch.

The gap (probe t_cbd09f29): the worker re-reads ``facts.json`` at its own boot
(``hermes_bootstrap`` -> ``pm.environments.activate_dependencies``), so a generation PM commits
between the gateway's start and the worker's spawn left the worker on a generation the live
gateway itself was not running. The gateway now pins the generation it activated at boot into
``HERMES_PINNED_DEPENDENCY_GENERATION`` and activation honours it.

The subprocess tests build a throwaway install-state with two generations, activate gen-a as the
"gateway", switch ``facts.json`` to gen-b, then spawn a "worker" that activates with the pin set
to gen-a — the exact shape the gateway's spawn produces. On the base revision the pin is ignored
and the worker lands on gen-b, so these tests fail there and pass here.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CODE_ROOT = Path(__file__).resolve().parents[2]

# The worker's activation contract, run in a fresh interpreter: honour the pin, then report which
# generation's site-packages ended up importable. Mirrors agent/managed_worker.py's first-import
# order (bootstrap runs before third-party imports) without importing the whole worker.
_CHILD = r"""
import os, sys
sys.path.insert(0, os.environ["_PIN_TEST_ROOT"])
from pathlib import Path
import hermes_constants
hermes_constants._HERMES_HOME_OVERRIDE.set(os.environ["_PIN_TEST_HOME"])
from pm.environments import activate_dependencies
activate_dependencies(Path(os.environ["_PIN_TEST_CHECKOUT"]))
print("GENA_IN_SYSPATH=" + str(any("gen-a" in p for p in sys.path)))
print("GENB_IN_SYSPATH=" + str(any("gen-b" in p for p in sys.path)))
try:
    import marker_gen_a  # noqa: F401
    print("IMPORT_GENA=ok")
except Exception:
    print("IMPORT_GENA=fail")
try:
    import marker_gen_b  # noqa: F401
    print("IMPORT_GENB=ok")
except Exception:
    print("IMPORT_GENB=fail")
"""


def _make_install_state(tmp_path):
    """A temp install-state with two committed-capable generations, gen-a committed first."""
    home = tmp_path / "home"
    home.mkdir()
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    from hermes_constants import get_default_hermes_root
    from pm import environments as env
    py = f"python{sys.version_info.major}.{sys.version_info.minor}"
    state = get_default_hermes_root(home=home) / "installs" / env.install_key(checkout)
    generations = {}
    for name in ("gen-a", "gen-b"):
        gen = state / "environments" / name
        (gen / "lib" / py / "site-packages").mkdir(parents=True)
        (gen / "pyvenv.cfg").write_text(f"home = {sys.executable}\nversion = 3.14.0\n")
        (gen / ".lease-managed").touch()
        (gen / "lib" / py / "site-packages" / f"marker_{name.replace('-', '_')}.py").write_text("X = 1\n")
        generations[name] = gen
    facts = state / "facts.json"

    def commit(gen):
        facts.write_text(json.dumps({"packages": {"venv": {"environment": str(gen)}}}))

    return home, checkout, generations, commit


def _spawn_worker(home, checkout, generations, *, pin, inherit_pythonpath):
    """Run the child activation in a fresh interpreter, mirroring the gateway's spawn."""
    env = {k: v for k, v in os.environ.items()
           if k in {"PATH", "SYSTEMROOT", "LOCALAPPDATA", "HOME", "TMPDIR"}}
    env["_PIN_TEST_ROOT"] = str(CODE_ROOT)
    env["_PIN_TEST_HOME"] = str(home)
    env["_PIN_TEST_CHECKOUT"] = str(checkout)
    if pin:
        env["HERMES_PINNED_DEPENDENCY_GENERATION"] = str(generations["gen-a"].resolve())
    if inherit_pythonpath:
        # A single-profile worker inherits the gateway's PYTHONPATH (gen-a); a routed worker's
        # env is rebuilt without it. Both must land on gen-a once the pin is honoured.
        env["PYTHONPATH"] = os.pathsep.join(
            [str(checkout), str(generations["gen-a"] / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")])
    proc = subprocess.run([sys.executable, "-P", "-c", _CHILD], cwd=str(CODE_ROOT), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-2000:]
    out = proc.stdout.decode()
    return {line.split("=", 1)[0]: line.split("=", 1)[1] for line in out.strip().splitlines()}


def test_worker_keeps_gateway_generation_after_facts_switch(tmp_path):
    """Both facets in one: with the pin set to the gateway's gen-a and facts.json switched to
    gen-b, the worker activates gen-a — gen-a is importable and gen-b's site-packages is absent
    from sys.path. On the base revision the pin is ignored and the worker follows gen-b."""
    home, checkout, generations, commit = _make_install_state(tmp_path)
    commit(generations["gen-a"])
    # The "gateway" booted on gen-a; PM then committed gen-b while it stayed alive.
    commit(generations["gen-b"])
    result = _spawn_worker(home, checkout, generations, pin=True, inherit_pythonpath=True)
    assert result["IMPORT_GENA"] == "ok", f"worker dropped the gateway's generation: {result}"
    assert result["GENA_IN_SYSPATH"] == "True", f"gateway generation missing from sys.path: {result}"
    assert result["GENB_IN_SYSPATH"] == "False", f"foreign generation leaked into sys.path: {result}"
    assert result["IMPORT_GENB"] == "fail", f"foreign generation importable: {result}"


def test_pinned_worker_without_inherited_pythonpath_keeps_gateway_generation(tmp_path):
    """A routed worker's env is rebuilt without the gateway's PYTHONPATH; the pin alone must still
    hold it on gen-a (the marker is the only channel that survives the scrub)."""
    home, checkout, generations, commit = _make_install_state(tmp_path)
    commit(generations["gen-a"])
    commit(generations["gen-b"])
    result = _spawn_worker(home, checkout, generations, pin=True, inherit_pythonpath=False)
    assert result["IMPORT_GENA"] == "ok", f"routed worker dropped the gateway's generation: {result}"
    assert result["GENB_IN_SYSPATH"] == "False", f"foreign generation leaked into sys.path: {result}"


def test_without_pin_worker_follows_committed_generation(tmp_path):
    """Guard for the mechanism: with no pin (a non-gateway spawn) activation still follows the
    committed facts.json — the pin is what changes the outcome, not a blanket freeze."""
    home, checkout, generations, commit = _make_install_state(tmp_path)
    commit(generations["gen-a"])
    commit(generations["gen-b"])
    result = _spawn_worker(home, checkout, generations, pin=False, inherit_pythonpath=False)
    assert result["IMPORT_GENB"] == "ok", f"unpinned worker must follow facts.json: {result}"


def test_pin_worker_generation_marks_spawn_env(monkeypatch):
    """The spawn site stamps the gateway's activated generation into the child env for both the
    inherited (None) and the rebuilt (dict) shapes; with nothing activated it is a no-op."""
    from gateway import session_managed_worker as worker
    from pm import environments as env

    monkeypatch.setattr(env, "_activated_generation", "/installs/key/environments/gen-a", raising=True)
    pinned_none = worker._pin_worker_generation(None)
    assert pinned_none is not None, "inherited-env spawn must copy os.environ"
    assert "PATH" in pinned_none
    assert pinned_none[env.PINNED_GENERATION_ENV] == "/installs/key/environments/gen-a"
    pinned_dict = worker._pin_worker_generation({"HERMES_HOME": "/home/child"})
    assert pinned_dict is not None
    assert pinned_dict[env.PINNED_GENERATION_ENV] == "/installs/key/environments/gen-a"
    assert pinned_dict["HERMES_HOME"] == "/home/child", "rebuilt env must keep its own entries"

    monkeypatch.setattr(env, "_activated_generation", None, raising=True)
    assert worker._pin_worker_generation(None) is None, "no activated generation must be a no-op"
    assert worker._pin_worker_generation({"A": "1"}) == {"A": "1"}

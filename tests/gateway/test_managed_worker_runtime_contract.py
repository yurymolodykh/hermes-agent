"""Managed-worker launch contract on the current trunk (ported from fix/managed-worker-*).

The branch series (tip 31442b2b79) pinned a stdin dependency-pin mechanism
(``pm.environments.pin_worker_dependencies``) that never landed on trunk, so its tests
cannot be ported verbatim. These three pin the guarantees the trunk implementation
actually provides:

(a) ``gateway/session_managed_worker.py`` ``_spawn_registered_worker`` launches the
    worker as ``sys.executable -P -c _WORKER_ENTRY <code-root>`` — the code root is the
    only path the entry trusts — and a real child imports ``agent.managed_worker`` and
    answers with its ``hello`` frame.
(b) A routed worker's env never carries Hermes-owned PYTHONPATH entries
    (``_worker_env`` -> ``build_subprocess_env(scrub_secrets=True)`` ->
    ``_strip_hermes_owned_pythonpath``); user entries survive byte-for-byte.
(c) Under ``-P`` with no PYTHONPATH in the environment at all, ``hermes_bootstrap``
    (the first import of ``agent.managed_worker``) runs and third-party dependencies
    resolve — the worker finds its dependencies without PYTHONPATH.
"""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace


def test_worker_spawns_under_dash_p_with_code_root_and_imports_managed_worker(tmp_path, monkeypatch):
    """(a) The production spawn path: -P, the code root as the entry's argument, and a
    real child that imports agent.managed_worker and answers hello."""
    from gateway import session_managed_worker as worker
    from gateway import session_worker_spawn

    code_root = Path(worker.__file__).resolve().parents[1]
    seen = {}
    real_popen = subprocess.Popen

    async def capture_spawn(spawn, *args, **kwargs):
        seen['argv'] = list(args[0])
        seen['kwargs'] = kwargs
        return spawn(*args, **kwargs)

    monkeypatch.setattr(session_worker_spawn, 'acquire_process', capture_spawn)
    # No systemd scope wrapper in the test lane; the argv shape is the contract under test.
    monkeypatch.setattr(worker, '_restart_safe_managed_argv', lambda argv, session_id: argv)
    from gateway import session_managed_worker_log
    monkeypatch.setattr(session_managed_worker_log, 'worker_log_path', lambda profile_id: None)

    home = tmp_path / 'profile'
    home.mkdir()
    authority = SimpleNamespace(profile_id=str(home), _managed_workers={}, _managed_spawning={},
                                pending_stop_causes={})
    ref = SimpleNamespace(session_id='managed:contract', admission_id='admission', turn_generation=1)
    row = {'task_id': 'task', 'session_id': 'managed:contract', 'turn_id': 'turn',
           'turn_generation': 1, 'generation': 1}

    async def scenario():
        spawned = await worker._spawn_registered_worker(authority, ref, row)
        assert spawned is not None
        managed, process = spawned
        try:
            return await managed.next_frame(30, ack=0), process
        finally:
            process.kill()
            process.wait()

    try:
        hello, process = asyncio.run(scenario())
    finally:
        seen.get('kwargs')  # keep the captured kwargs reachable for the asserts below

    argv = seen['argv']
    assert argv[0] == sys.executable
    # -P: the interpreter ignores PYTHONPATH and user site; only the entry's own insert counts.
    assert argv[1] == '-P'
    assert argv[2] == '-c'
    assert argv[3] == worker._WORKER_ENTRY
    assert argv[4] == str(code_root)
    assert Path(seen['kwargs']['cwd']) == code_root
    # The real child imported agent.managed_worker under -P and identified itself.
    assert hello['type'] == 'hello'
    assert 'pid' in hello and 'birth' in hello
    if os.name == 'posix':
        assert hello['pid'] == process.pid


def test_routed_worker_env_never_carries_hermes_owned_pythonpath(tmp_path, monkeypatch):
    """(b) The routed worker's env drops Hermes-owned PYTHONPATH entries (repo root and
    runtime site-packages) — the owner's dependency generation never reaches it via env;
    user entries are preserved byte-for-byte."""
    from gateway import session_managed_worker as worker
    import tools.environments.local as local_env
    from tools.environments.local_pythonpath import _get_hermes_site_packages

    child_home = tmp_path / 'profiles' / 'child'
    child_home.mkdir(parents=True)
    monkeypatch.setattr(local_env, '_is_routed_home', lambda path: True)

    repo_root = str(Path(worker.__file__).resolve().parents[1])
    owned = [repo_root, *[str(p) for p in _get_hermes_site_packages({})]]
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join([*owned, '/opt/user-lib']))

    env = worker._worker_env(SimpleNamespace(profile_id=str(child_home)))
    assert env is not None, 'a routed authority must get its own env, never the launch environ'
    entries = env.get('PYTHONPATH', '').split(os.pathsep)
    assert not (set(entries) & set(owned)), f'Hermes-owned PYTHONPATH leaked to a routed worker: {entries}'
    assert '/opt/user-lib' in entries, 'user PYTHONPATH entries must survive byte-for-byte'
    assert env['HERMES_HOME'] == str(child_home)


def test_worker_finds_dependencies_without_pythonpath_via_bootstrap():
    """(c) Mirrors the worker's first-import contract (agent/managed_worker.py:10) under
    the same launch shape as production (-P, code root as argv[1]) with NO PYTHONPATH in
    the environment: hermes_bootstrap runs (observable via its socket marker) and a
    third-party dependency the worker itself needs (psutil, used by hello()) imports."""
    code_root = Path(__file__).resolve().parents[2]
    probe = (
        'import sys\n'
        'sys.path.insert(0, sys.argv.pop(1))\n'
        'import hermes_bootstrap\n'
        'import socket\n'
        'assert getattr(socket.create_connection, "_hermes_happy_eyeballs", False), "hermes_bootstrap did not run"\n'
        'import psutil\n'
        'print("ok")\n'
    )
    env = {k: v for k, v in os.environ.items() if k in {'PATH', 'SYSTEMROOT', 'LOCALAPPDATA', 'HOME', 'TMPDIR'}}
    assert 'PYTHONPATH' not in env
    proc = subprocess.run([sys.executable, '-P', '-c', probe, str(code_root)],
                          cwd=str(code_root), env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=120)
    assert proc.returncode == 0, proc.stderr.decode(errors='replace')[-2000:]
    assert proc.stdout.decode().strip().endswith('ok')

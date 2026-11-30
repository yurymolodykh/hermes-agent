"""Detached restart launch (POSIX setsid chain + the Windows watcher) for GatewayRunner.

Split out of ``gateway/run_shutdown.py``: the Windows watcher program, its env shaping
(``_restart_watcher_env``: the host multiplexer's spawned-child env, not ``os.environ.copy()``)
and the two launch paths. Behaviour is unchanged — the names stay the same so
``GatewayShutdownMixin._restart_watcher_env()`` keeps answering for the existing tests.

Bound onto ``GatewayRunner`` through ``GatewayShutdownMixin``'s bases.
"""

from __future__ import annotations

import logging
import os
import shlex
import sys
from pathlib import Path

logger = logging.getLogger("gateway.run")

# Windows has no bash/setsid chain: a tiny detached Python watcher waits for the gateway PID to
# exit (bounded), then spawns ``hermes gateway restart``.
_WINDOWS_RESTART_WATCHER = """
import os, subprocess, sys, time
from hermes_cli._subprocess_compat import windows_detach_flags_without_breakaway
pid = int(sys.argv[1])
restart_after_s = float(sys.argv[2])
cmd = sys.argv[3:]
deadline = time.monotonic() + restart_after_s

def _alive(p):
    # On Windows, os.kill(pid, 0) is NOT a no-op — it maps to
    # GenerateConsoleCtrlEvent(0, pid) (bpo-14484). Use the
    # Win32 handle-based existence check instead.
    if os.name == 'nt':
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.restype = ctypes.c_uint
        k32.GetLastError.restype = ctypes.c_uint
        h = k32.OpenProcess(0x1000 | 0x100000, False, int(p))
        if not h:
            return k32.GetLastError() != 87
        try:
            return k32.WaitForSingleObject(h, 0) == 0x102
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(p), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

while time.monotonic() < deadline:
    if not _alive(pid):
        break
    time.sleep(0.2)
subprocess.Popen(
    cmd,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    creationflags=windows_detach_flags_without_breakaway(),
)
""".strip()


class GatewayRestartLaunchMixin:
    """Detached restart launch: env shaping, the Windows watcher and the POSIX setsid chain."""

    # Restart orchestration
    @staticmethod
    def _restart_watcher_env() -> dict:
        """Watcher env minus ``_HERMES_GATEWAY`` (else the CLI's self-restart guard refuses; gateway stays down).

        The host multiplexer is respawned with ``host_gateway_child_env`` (default-root
        secrets via ``served_profile_child_env``, not ``os.environ.copy()``). A standalone
        named-profile gateway keeps that profile's home — only a multiplexer, or a process
        already on the default root, is the host.
        """
        from gateway.config_loader import drop_bridged_env
        from hermes_constants import get_default_hermes_root, get_hermes_home
        from tools.environments.local import host_gateway_child_env, served_profile_child_env

        home = get_hermes_home()
        try:
            on_default = home.resolve() == get_default_hermes_root().resolve()
        except Exception:
            on_default = False
        # ``resolve_multiplex_mode`` settles the default-on/unset decision before
        # restart. Carry that runtime identity instead of re-reading raw config:
        # ``None`` is the normal pre-resolution value for a named launcher.
        from agent.secret_scope import is_multiplex_active
        settled_multiplex = is_multiplex_active()
        multiplex = False
        if not on_default and not settled_multiplex:
            # Second settled source: the live host gateway's OWN published record
            # (its settled served set). Only when NO settled identity exists may the
            # raw config re-read stand — it reads the UNSET flag as False, which is
            # wrong exactly when this process IS the default-on host (#120305).
            try:
                from gateway import host_rendezvous as hr
                record = hr.read_record(hr.ROLE_GATEWAY)
                if record is not None and hr.record_names_live_owner(record) and len(record.profiles) > 1:
                    multiplex = True
            except Exception:
                multiplex = False
        if not on_default and not settled_multiplex and not multiplex:
            try:
                from gateway.config import load_gateway_config
                multiplex = bool(load_gateway_config().multiplex_profiles)
            except Exception:
                multiplex = False
        if on_default or settled_multiplex or multiplex:
            watcher_env = host_gateway_child_env()
        else:
            watcher_env = served_profile_child_env(
                target_home=home, inherit_credentials=True,
            )
        watcher_env = drop_bridged_env(watcher_env)
        watcher_env.pop("_HERMES_GATEWAY", None)
        return watcher_env

    @staticmethod
    def _spawn_windows_restart_watcher(hermes_cmd: list, current_pid: int, restart_after_s: float) -> None:
        """Spawn the detached Windows watcher (``python -c``), retrying once without job breakaway."""
        import subprocess
        from hermes_cli._subprocess_compat import (
            windows_detach_flags_without_breakaway, windows_detach_popen_kwargs
        )
        watcher_env = GatewayRestartLaunchMixin._restart_watcher_env()
        # host_gateway_child_env does not copy the parent dotenv. The watcher
        # still has to run inside the venv this process is using, or the
        # respawn cannot import hermes.
        if not watcher_env.get("VIRTUAL_ENV"):
            inherited = os.environ.get("VIRTUAL_ENV")
            if inherited:
                watcher_env["VIRTUAL_ENV"] = inherited
        project_root = Path(__file__).resolve().parent.parent
        # Console python under CREATE_NO_WINDOW: nothing flashes. NOT pythonw.exe — a console-less
        # watcher makes every console-subsystem descendant allocate a visible conhost (#54220/#56747).
        # The watcher runs sys.executable (console python) under the CREATE_NO_WINDOW detach kwargs below:
        # it owns one hidden console, inherited by the `hermes gateway restart` child, so nothing flashes.
        # See #54220, #56747.
        from hermes_cli._launchers import runtime_command
        watcher_argv = runtime_command(project_root,
            [str(current_pid), str(restart_after_s), *hermes_cmd, "gateway", "restart"],
            code=_WINDOWS_RESTART_WATCHER)
        watcher_python = watcher_argv[0]
        popen_kwargs = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=watcher_env)
        # Break away from the parent CLI's job object or be reaped when the CLI exits; a job without
        # BREAKAWAY_OK rejects CREATE_BREAKAWAY_FROM_JOB (OSError) — retry once without the bit.
        try:
            subprocess.Popen(watcher_argv, **popen_kwargs, **windows_detach_popen_kwargs())  # detached-spawn: ok — restart watcher, must outlive the gateway it restarts
        except OSError:
            try:
                subprocess.Popen(
                    watcher_argv, **popen_kwargs, creationflags=windows_detach_flags_without_breakaway(),
                )
            except OSError as exc:
                # Both spawns failed. Log only the interpreter basename and numeric errno — never
                # argv, env, watcher source, or str(exc) (may carry a full path) — and return.
                winerror = getattr(exc, "winerror", None)
                logger.warning(
                    "Detached restart watcher was not started after the "
                    "no-breakaway retry (%s; %s=%r). The gateway will not "
                    "be respawned by this restart attempt.", os.path.basename(watcher_python),
                    "winerror" if winerror is not None else "errno",
                    winerror if winerror is not None else exc.errno,
                )

    async def _launch_detached_restart_command(self) -> None:
        from gateway.run import _resolve_hermes_bin
        import shutil
        import subprocess
        hermes_cmd = _resolve_hermes_bin()
        if not hermes_cmd:
            logger.error("Could not locate hermes binary for detached /restart")
            return
        if self._detached_restart_helper_started:
            return
        self._detached_restart_helper_started = True
        current_pid = os.getpid()
        restart_after_s = max(float(getattr(self, "_restart_drain_timeout", 0.0) or 0.0) + 5.0, 5.0)
        if sys.platform == "win32":
            GatewayRestartLaunchMixin._spawn_windows_restart_watcher(hermes_cmd, current_pid, restart_after_s)
            return
        cmd = " ".join(shlex.quote(part) for part in hermes_cmd)
        shell_cmd = (
            f"deadline=$(( $(date +%s) + {int(restart_after_s)} )); "
            f"while kill -0 {current_pid} 2>/dev/null && [ $(date +%s) -lt $deadline ]; do sleep 0.2; done; "
            f"{cmd} gateway restart"
        )
        setsid_bin = shutil.which("setsid")
        argv = [setsid_bin, "bash", "-lc", shell_cmd] if setsid_bin else ["bash", "-lc", shell_cmd]
        subprocess.Popen(  # noqa: ASYNC220 -- fire-and-forget spawn; Popen returns immediately and callers need the Popen object
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=GatewayRestartLaunchMixin._restart_watcher_env(), start_new_session=True,  # detached-spawn: ok — restart watcher, must outlive the gateway it restarts
        )


"""Where the gateway's EPHEMERAL presence markers live (RAM by default).

The three markers this module names — ``dashboard_clients.heartbeat``, ``gateway.heartbeat`` and
``gateway.lifecycle.json`` — carry nothing but "alive as of <time>" / ``phase: running``: a 300-byte
rewrite every 30s, forever, on an idle box. That small-file churn is pure disk noise, so by the
owner's decision (08.12) they live in memory instead.

Default location: ``/run/user/<uid>/hermes-state`` — the per-user tmpfs every systemd-logind session
already has. It is lost on reboot, which is exactly right for a presence marker: the panel shows
"no clients" until a client touches it again, and the gateway re-stamps its own markers at boot.
Everything that CARRIES data keeps its disk path and never goes through here — ``pending.json``
queues, databases, logs.

Resolution order (a missing runtime dir must never break a boot, acceptance criterion 7):
  1. ``gateway.ephemeral_state_dir`` in config.yaml, when absolute, wins outright; ``disk``/``off``
     forces the old ``<HERMES_HOME>/state`` layout.
  2. RAM: ``<runtime root>/hermes-state`` for the process's own (native) home;
     ``<runtime root>/hermes-state/<profile>`` for any other home, so two gateways on one host can
     never read each other's liveness markers.
  3. Disk: no per-user runtime dir (containers without logind, Windows, a foreign
     ``XDG_RUNTIME_DIR``), an uncreatable one, or a test sandbox — degrading to the old path is
     always correct, just noisier.

The directory is created on demand, so wiping ``/run`` (or rebooting) only ages the markers until
the gateway rewrites them.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: Sub-directory of the per-user runtime dir. Named, not hashed: the supported topology is one
#: gateway per user serving every profile, so one presence location per user is the whole need.
RUNTIME_STATE_DIRNAME = "hermes-state"

#: ``<section>.<key>`` in config.yaml that overrides the location (absolute path, or ``disk``).
CONFIG_SECTION = "gateway"
CONFIG_KEY = "ephemeral_state_dir"

#: Values meaning "keep the markers on disk" — the pre-08.12 layout, an explicit opt-out.
_DISK_VALUES = frozenset({"disk", "off", "false", "no", "none", "0"})

#: Environment override, same meaning as ``gateway.ephemeral_state_dir`` (an absolute dir, or
#: ``disk``/``off``). Env wins: it is how an operator pins the layout per service unit.
ENV_OVERRIDE = "HERMES_EPHEMERAL_STATE_DIR"

#: The presence markers that moved to RAM. Only these; queues and databases keep their own paths.
MARKER_DASHBOARD_CLIENT = "dashboard_clients.heartbeat"
MARKER_GATEWAY_HEARTBEAT = "gateway.heartbeat"
MARKER_LIFECYCLE_SENTINEL = "gateway.lifecycle.json"

#: ``[config signature, value]`` memo for the config.yaml override (one entry per process is enough:
#: one gateway serves every profile and reads one config file).
_CONFIG_OVERRIDE_CACHE: list = [None, None]


def _process_home() -> Path:
    """The process's own Hermes home (never a task/profile override)."""
    from hermes_constants import get_hermes_home, get_process_hermes_home

    return get_process_hermes_home() if os.environ.get("HERMES_HOME", "").strip() else get_hermes_home()


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return path


def _config_override() -> str:
    """``gateway.ephemeral_state_dir`` from the USER config layer (absent ⇒ ``""``).

    Presence-sensitive read (``load_user_config_effective``: no ``DEFAULT_CONFIG`` merge) so an
    absent key stays distinguishable from an explicit one. Never raises — a broken config degrades
    to the default location instead of taking the heartbeat down.

    Memoised on the config file's signature: this sits on every heartbeat write and every dashboard
    touch, which is far more often than the file changes.
    """
    try:
        from hermes_cli.config import cfg_get, get_config_path
        from hermes_cli.config_effective import load_user_config_effective

        stat, cached = _CONFIG_OVERRIDE_CACHE
        path = get_config_path()
        try:
            info = path.stat()
            signature = (str(path), info.st_mtime_ns, info.st_size, info.st_ino)
        except OSError:
            signature = (str(path), None, None, None)
        if cached is not None and stat == signature:
            return cached
        value = cfg_get(load_user_config_effective(), CONFIG_SECTION, CONFIG_KEY, default="")
        result = str(value or "").strip()
        _CONFIG_OVERRIDE_CACHE[:] = [signature, result]
        return result
    except Exception:
        logger.debug("ephemeral state dir: config read failed", exc_info=True)
        return ""


def _runtime_root() -> Optional[Path]:
    """``$XDG_RUNTIME_DIR`` (ours, absolute) or ``/run/user/<uid>``; ``None`` when unusable.

    A ``XDG_RUNTIME_DIR`` leaked from another user (``su``/``sudo -u`` out of a root shell points at
    ``/run/user/0``, mode 0700) is refused rather than trusted — the same rule the user-systemd
    helper applies before it runs ``systemctl --user``.
    """
    if sys.platform == "win32" or os.name != "posix":
        return None
    raw = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    candidate = Path(raw) if raw and os.path.isabs(raw) else Path(f"/run/user/{os.getuid()}")
    try:
        info = candidate.stat()
    except OSError:
        return None
    if not candidate.is_dir() or info.st_uid != os.getuid():  # windows-footgun: ok — POSIX branch
        return None
    return candidate


def _native_home() -> Optional[Path]:
    try:
        from hermes_constants import account_default_hermes_home

        return _resolved(account_default_hermes_home())
    except Exception:
        return None


def _home_slug(home: Path) -> str:
    """Stable directory name for a NON-native home (profile name, else a short path hash)."""
    try:
        from hermes_constants import profile_name_for_home

        name = profile_name_for_home(str(home))
        if name:
            return name
    except Exception:
        pass
    return "h" + hashlib.sha256(str(_resolved(home)).encode("utf-8")).hexdigest()[:12]


def _ram_dir(home: Path) -> Optional[Path]:
    """``<runtime root>/hermes-state[/<home>]``, created on demand; ``None`` when RAM is unusable.

    A test sandbox always lands on the disk layout (``HERMES_TEST_ISOLATION``): a suite must never
    stamp the live markers of the account it runs under.
    """
    if os.environ.get("HERMES_TEST_ISOLATION"):
        return None
    root = _runtime_root()
    if root is None:
        return None
    target = root / RUNTIME_STATE_DIRNAME
    native = _native_home()
    if native is not None and _resolved(home) != native:
        target = target / _home_slug(home)
    try:
        target.mkdir(mode=0o775, exist_ok=True)
    except OSError:
        logger.debug("ephemeral state dir: cannot create %s, falling back to disk", target, exc_info=True)
        return None
    return target


def _disk_dir(home: Optional[Path]) -> Path:
    return (home if home is not None else _process_home()) / "state"


def state_dir(home: Optional[Path] = None) -> Path:
    """Directory holding the ephemeral markers for *home* (RAM when available, else disk)."""
    target_home = _process_home() if home is None else Path(home)
    override = os.environ.get(ENV_OVERRIDE, "").strip() or _config_override()
    if override:
        if override.lower() in _DISK_VALUES:
            return _disk_dir(target_home)
        configured = Path(override).expanduser()
        if configured.is_absolute():
            return configured
        logger.debug("ephemeral state dir: %r is not absolute, ignored", override)
    ram = _ram_dir(target_home)
    return ram if ram is not None else _disk_dir(target_home)


def marker_path(name: str, home: Optional[Path] = None) -> Path:
    """Path of one ephemeral marker file (``name`` is a bare file name)."""
    return state_dir(home) / name

"""Fail-fast guard for the critical api_server at gateway boot.

The gateway treats a configured platform that can't start non-retryably as *parked*: it reports
``degraded`` and keeps serving its other platforms, because local clients and cron still need it.
api_server is the one exception — it is the public, load-bearing surface the gateway exists to
serve. When it fails non-retryably at boot (its port is held by a foreign process, or its key is
rejected), a park-and-stay-DEGRADED gateway would silently keep every local client and cron while
the public API is gone; that silence hid this exact outage (api_server lost the bind race for 8642
and ran DEGRADED for half an hour).

So the api_server fails fast: it routes to the fatal-config path (exit 78), which the supervisors map
to a PERMANENT stop (systemd ``RestartPreventExitStatus=78``, s6 78->125) — a loud ``failed`` event
with a clear reason, not a crash-loop. The api_server's own ``_BIND_ATTEMPTS`` already absorbed a
restart predecessor still holding the port, so a failure reaching this guard is a real,
operator-fixable conflict.

This module is kept separate from ``run_startup.py`` so the growth of that file stays within its
ratchet cap; the decision itself is a pure function over the startup error list, and the gateway
hook is a single delegation.
"""
from __future__ import annotations

import logging

from gateway.config import Platform

logger = logging.getLogger(__name__)


def api_server_startup_fail_reason(startup_nonretryable_errors: list) -> str | None:
    """Return the joinable reason when the api_server is among the non-retryable startup failures.

    Only the api_server's non-retryable failures are fail-fast; every other platform parks.
    Matches by the stable platform value prefix, the same shape these error lists are already
    consumed by elsewhere (``f"{platform.value}: {message}"``).
    """
    _fatal = [
        _line for _line in startup_nonretryable_errors
        if _line.startswith(f"{Platform.API_SERVER.value}:")
    ]
    return "; ".join(_fatal) if _fatal else None


def fail_fast_api_server(runner, startup_nonretryable_errors: list) -> bool:
    """Fail fast (return True) when the critical api_server failed non-retryably at boot.

    ``runner`` is the startup mixin: on a hit it logs an ERROR and routes to the fatal-config exit
    78 path, which the supervisors turn into a PERMANENT stop — a loud ``failed`` event, not a silent
    park into a DEGRADED gateway.
    """
    reason = api_server_startup_fail_reason(startup_nonretryable_errors)
    if not reason:
        return False
    from gateway.restart import GATEWAY_FATAL_CONFIG_EXIT_CODE

    logger.error(
        "api_server failed to start non-retryably at boot; the gateway exits %d instead of "
        "running DEGRADED hidden (fix the conflict, then start the service again): %s",
        GATEWAY_FATAL_CONFIG_EXIT_CODE, reason,
    )
    runner._startup_fail_fatal_config(reason)
    return True

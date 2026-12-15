"""Preflight gate for rewriting the gateway systemd unit onto a committed dependency environment.

Regression for the 15.12.2026 incident (t_18b6c3e2): the gateway crash-looped with
``no dependency environment is committed for this install`` after the unit's ``ExecStart`` was
rewritten to point at an install/generation whose dependency environment had never been
committed. The unit pins ``<environment>/workspace/.hermes/bin/hermes`` from the committed
selection, so pointing it at an un-committed generation just resurrects the crash on the next
start. This gate runs *before* the unit is rewritten and refuses the rewrite when the target
install has no committed environment — only ``hermes pm repair`` fixes that.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from pm.environments import committed_environment_ok

logger = logging.getLogger(__name__)


def preflight_unit_rewrite_target(project_root: Path, system: bool) -> bool:
    """Return ``True`` when it is safe to rewrite the gateway unit onto *project_root*.

    On refusal the reason is logged and printed (``run 'hermes pm repair'``) and ``False`` is
    returned so the caller leaves the existing unit untouched — the rewrite must not happen.
    """
    ok, why = committed_environment_ok(project_root)
    if ok:
        return True
    scope = "system" if system else "user"
    logger.warning("Refusing to rewrite the gateway %s service: %s", scope, why)
    print(f"⚠ Refusing to rewrite the gateway {scope} service: {why}", file=sys.stderr)
    return False


def _systemd_cli_bits(system: bool) -> tuple[str, str, str]:
    """``("sudo ", " --system", "")`` in system scope, ``("", "", "--user ")`` in user scope."""
    return ("sudo ", " --system", "") if system else ("", "", "--user ")

"""Refuse to start a worker whose code on disk is not the code the gateway is serving.

Why
---
The gateway is a long-lived process: it imports its modules once at boot and keeps serving
them. A worker spawned *after* ``hermes update`` swaps the checkout on disk starts as a new
``sys.executable -m`` and imports whatever is on disk now. When the update moves the checkout
to another history (a release tag, a stray ``git checkout``), the worker and the gateway no
longer speak the same RPC contract.

Incident 26.11.2026 03:05-03:20 MSK is exactly that: the gateway kept running
``da0f60614069`` while workers booted off ``8fc03744473``. ``usage.main`` from the new worker
carried ``prompt_cache_clock``, which the old gateway's ``_worker_usage`` did not allow
(``hermes_state_runtime.py:885`` -> ``invalid_params``), every receipt rolled back, and the
worker died 60 s into its turn with "Hermes не смог сохранить этот разговор". Five cards were
blocked on the retry limit for a host-side condition.

This module is the gate. It compares the commit this process booted from with the commit the
running owner reports (``identify``'s ``code_sha``, stamped at the owner's boot), and refuses
to do any work when they differ.

Design rules
------------
* **Never a false positive.** An unknown SHA on either side (no git install, unreadable
  checkout, an owner too old to report one) is *not* skew: the gate passes. A gate that can
  refuse a healthy host is worse than the failure it guards.
* **Nothing is started to answer.** The gate only reads the advertised endpoint and the
  checkout; it never ensures, starts or restarts a gateway.
* **The message says what to do.** The refusal names both commits and the one action that
  fixes it (restart the gateway onto the code on disk), so a human reading a card's log is
  not left guessing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class CodeSkew:
    """The worker's code and the owner's code disagree; nothing may run."""

    disk_sha: str
    gateway_sha: str
    gateway_pid: Optional[int] = None

    @property
    def message(self) -> str:
        """One line a human can act on, naming both commits and the fix."""
        who = f" (gateway pid {self.gateway_pid})" if self.gateway_pid else ""
        return (
            "code on disk does not match the running gateway — restart needed: "
            f"worker code {self.disk_sha[:10]}, gateway{who} code {self.gateway_sha[:10]}. "
            "A worker must not run against a gateway that serves other code: its persistence "
            "RPCs are refused and the turn dies. Restart the gateway so it boots the checkout "
            "on disk (`hermes gateway restart`), or put the checkout back on the gateway's "
            "commit, then re-run this worker."
        )


def disk_code_sha() -> Optional[str]:
    """The commit the checkout on disk has *now* (what this process would import)."""
    try:
        from hermes_cli.version_info import installed_commit_sha

        return installed_commit_sha()
    except Exception:
        return None


def gateway_code_sha(home=None):
    """``(sha, pid)`` the running owner boots from; ``(None, None)`` when unknown.

    Reads the advertised endpoint only: a gate runs on every worker start, so it must never
    start, ensure or restore a gateway as a side effect of asking.
    """
    try:
        from hermes_constants import get_hermes_home
        from hermes_cli.gateway_runtime import discover_gateway_endpoint

        found = discover_gateway_endpoint(home or get_hermes_home(), timeout=5)
        endpoint = found.endpoint
        if endpoint is None or not getattr(endpoint, "code_sha", None):
            return None, None
        return endpoint.code_sha, _endpoint_pid(endpoint)
    except Exception:
        return None, None


def _endpoint_pid(endpoint) -> Optional[int]:
    """The owner's PID, when the advertised endpoint carries one (it need not)."""
    pid = getattr(endpoint, "pid", None)
    return pid if isinstance(pid, int) and pid > 0 else None


_UNSET: Any = object()


def check_code_skew(home=None, *, disk_sha: Any = _UNSET,
                    gateway_sha: Any = _UNSET) -> Optional[CodeSkew]:
    """``CodeSkew`` when this worker's code diverged from the owner's, else ``None``.

    ``disk_sha``/``gateway_sha`` let a caller (a probe, a test) supply both sides; the default
    reads the checkout and the advertised owner. Pass ``None`` for either to state "unknown":
    an unknown side is never skew.
    """
    if disk_sha is _UNSET:
        if os.environ.get("HERMES_SKIP_CODE_SKEW_GATE"):
            # An explicit, documented escape for a host that knows it is mid-update. It is an
            # env opt-out, never a silent fallback: the refusal is what a healthy host sees.
            return None
        disk_sha = disk_code_sha()
    if gateway_sha is _UNSET:
        gateway_sha, pid = gateway_code_sha(home)
    else:
        pid = None
    if not disk_sha or not gateway_sha:
        return None
    if _same_commit(disk_sha, gateway_sha):
        return None
    # Different SHAs are the normal state between an ordinary forward commit and the next gateway
    # restart. Only a DIVERGED history is skew: that is the one shape whose RPC contracts differ.
    if _diverged(disk_sha, gateway_sha) is not True:
        return None
    return CodeSkew(disk_sha=disk_sha, gateway_sha=gateway_sha, gateway_pid=pid)


def _same_commit(left: str, right: str) -> bool:
    """Compare commits by the shorter of their two spellings (a SHA may be abbreviated)."""
    a, b = left.strip().lower(), right.strip().lower()
    if not a or not b:
        return True
    width = min(len(a), len(b))
    return a[:width] == b[:width]


def _diverged(left: str, right: str) -> Optional[bool]:
    """``True`` when the two commits sit on unrelated histories, ``None`` when unknowable.

    Inequality alone is not skew. A checkout that simply moved forward on its own branch
    (``da0f`` -> ``ec39`` on ``feature/multiuser-access``) is the normal picture between two
    gateway restarts, and refusing it would block every worker on a healthy host. What broke
    the host on 26.11.2026 was *divergence*: ``8fc03744473`` shares no ancestor with the
    ``da0f60614069`` the gateway boots, so the two sides implement different RPC contracts.
    An abbreviated SHA, a missing repo or a git error all answer ``None`` (fail open).
    """
    try:
        from hermes_cli.version_info import _resolve_repo_dir  # noqa: PLC2701 — the one resolver

        repo = _resolve_repo_dir()
        if repo is None:
            return None
        import subprocess

        def _is_ancestor(a: str, b: str) -> Optional[bool]:
            r = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b],
                               capture_output=True, timeout=10)
            if r.returncode == 0:
                return True
            if r.returncode == 1:
                return False
            return None  # unknown revision / broken repo

        one_way = _is_ancestor(left, right)
        if one_way is None:
            return None
        if one_way:
            return False
        other_way = _is_ancestor(right, left)
        if other_way is None:
            return None
        return not other_way
    except Exception:
        return None

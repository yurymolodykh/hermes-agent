"""Prove HERMES_ACL_SHIM_REPORT reaches the child and the shim's report reaches the log.

Runs the REAL LocalEnvironment path with the boundary forced ON, then checks the worker log
line carrying the applied facts, plus the post-run cleanup of the per-call report directory.
Touches no config and starts no service.
"""

import logging
import os
import sys

sys.path.insert(0, os.getcwd())

from hermes_acl import policy

_real_build = policy.build_terminal_spec


def _permissive_spec(**kwargs):
    return _real_build(**kwargs)


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _report_dirs():
    return {n for n in os.listdir("/tmp") if n.startswith("hermes-acl-report-")}


def main() -> int:
    from tools.environments.local import LocalEnvironment

    policy.acl_enabled = lambda: True
    policy.build_terminal_spec = _permissive_spec
    handler = _Capture()
    log = logging.getLogger("tools.environments.local")
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    before = _report_dirs()
    try:
        env = LocalEnvironment(cwd=os.getcwd(), env={}, timeout=60)
        result = env.execute("true")
    finally:
        log.removeHandler(handler)
    print("--- child output ---")
    print((result.get("output") or "").strip() or "(empty)")
    applied = [l for l in handler.lines if l.startswith("acl shim applied:")]
    print("--- worker log ---")
    for line in applied:
        print(line)
    leftovers = sorted(_report_dirs() - before)
    print(f"leftover report dirs: {leftovers}")
    if not applied:
        print("FAIL: the applied report never reached the worker log")
        return 1
    if '"net_enabled"' not in applied[0] or '"fs_handled"' not in applied[0]:
        print("FAIL: log line does not carry net_enabled/fs_handled")
        return 1
    if leftovers:
        print("FAIL: per-call report dirs were not cleaned up")
        return 1
    print("PASS: HERMES_ACL_SHIM_REPORT consumed by the shim, applied facts logged, dir cleaned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

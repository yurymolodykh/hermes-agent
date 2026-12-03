"""Prove HERMES_ACL_SHIM_REPORT is in the exact env handed to the terminal's child process.

The native/Python shim reads the variable and unsets it before execve (by design — the child
must not inherit it), so looking for it inside the command's own ``env`` would be the wrong
probe. This captures the env dict at the ``subprocess.Popen`` call instead: that is the
environment the child is spawned with.

Also records the literal hint text a worker would see. Touches no config, starts no service.
"""

import os
import sys

sys.path.insert(0, os.getcwd())

from hermes_acl import policy

_real_build = policy.build_terminal_spec
captured = {}


_real_popen = None


def _popen_spy(*args, **kwargs):
    argv = list(args[0]) if args else list(kwargs.get("args") or [])
    if "--spec" in [str(a) for a in argv]:
        captured["env"] = dict(kwargs.get("env") or {})
        captured["argv"] = argv
        raise RuntimeError("probe: terminal spawn intercepted, no child started")
    return _real_popen(*args, **kwargs)  # the shim build / login snapshot pass through


def main() -> int:
    from tools.environments import local as local_mod
    from tools.terminal_hints import annotate_failure

    global _real_popen
    policy.acl_enabled = lambda: True
    policy.build_terminal_spec = _real_build
    _real_popen = local_mod.subprocess.Popen
    local_mod.subprocess.Popen = _popen_spy
    try:
        env = local_mod.LocalEnvironment(cwd=os.getcwd(), env={}, timeout=30)
        try:
            env._run_bash("true")
        except RuntimeError:
            pass
    finally:
        local_mod.subprocess.Popen = _real_popen

    var = captured.get("env", {}).get("HERMES_ACL_SHIM_REPORT", "")
    print(f"hermes-acl-shim in argv: {any('hermes-acl-shim' in a for a in captured.get('argv', []))}")
    print(f"HERMES_ACL_SHIM_REPORT = {var!r}")
    if not var:
        print("FAIL: the variable is not in the child spawn env")
        return 1
    if not os.path.isdir(os.path.dirname(var)):
        print("FAIL: the report directory does not exist")
        return 1

    print("\n--- literal text a worker sees on a ru denial ---")
    print(annotate_failure("grep -rn x durable/", 2, "grep: /home/hermes/.hermes/x: Отказано в доступе"))
    print("\n--- literal text on an en denial ---")
    print(annotate_failure("rg x /home/hermes/.hermes/tools", 2,
                           "hermes-acl-shim: exec /home/hermes/.hermes/tools/ripgrep/rg: Permission denied"))
    print("\nPASS: variable present in the child spawn environment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

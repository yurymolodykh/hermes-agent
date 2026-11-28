"""Launch this checkout's Hermes CLI without touching the install-state directory.

Background: this environment denies *all* access that opens ``$HERMES_HOME/installs/<key>``
as a directory or creates locks inside it (EBADF/EACCES on opendir and O_CREAT), while the
checkout and its ``.venv`` are fully usable. The stock launcher treats that as "install state
is not writable by this user" and exits, and the recovery/activation steps it wraps are the
only parts that need it. Dependencies are already selected by ``.venv``, so we neutralise
exactly those two steps and hand control to the normal CLI.

Usage (same arguments as ``hermes``):
    python3 hermes_shim.py web --host 127.0.0.1 --port 8787
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, ".venv", "lib", "python3.14", "site-packages")
for entry in (SITE, ROOT):
    if entry not in sys.path:
        sys.path.insert(0, entry)

os.environ.setdefault("HERMES_HOME", "/home/hermes/.hermes")

# Neutralise the install-state steps BEFORE hermes_bootstrap runs them.
import hermes_cli._early_recovery as _early_recovery  # noqa: E402
import pm.environments as _environments  # noqa: E402

_early_recovery.recover_if_needed = lambda *args, **kwargs: False
_environments.activate_dependencies = lambda *args, **kwargs: None

import hermes_bootstrap  # noqa: E402,F401  (re-applies the neutralisation, then exports env)


def main() -> int:
    sys.argv = ["hermes", *sys.argv[1:]]
    from hermes_cli.main import main as cli_main

    try:
        result = cli_main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0 if result is None else int(result)


if __name__ == "__main__":
    raise SystemExit(main())

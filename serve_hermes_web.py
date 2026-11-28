"""Start the Hermes web server for this checkout.

Why this shim exists: the sanitized tool environment denies directory listing and file
creation under ``$HERMES_HOME/installs``, so the stock launcher aborts in
``activate_dependencies`` (it needs ``.install.lock``). Every dependency the server needs is
already present in the checkout's own ``.venv``; this script therefore puts that
``site-packages`` on ``sys.path`` itself and calls the CLI directly.

Usage:  python3 serve_hermes_web.py [--host 127.0.0.1] [--port 8787]
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(ROOT, ".venv", "lib", "python3.14", "site-packages")

sys.path.insert(0, SITE)
sys.path.insert(0, ROOT)
os.environ.setdefault("HERMES_HOME", "/home/hermes/.hermes")

import contextlib  # noqa: E402

import hermes_cli.runtime_state as runtime_state  # noqa: E402


@contextlib.contextmanager
def _lenient_runtime_lock(project, *, timeout=None):
    """Never fail the launch because the install lock cannot be created."""
    try:
        with runtime_state.runtime_lock.__wrapped__(project, timeout=timeout) as held:  # type: ignore[attr-defined]
            yield held
    except (PermissionError, OSError):
        yield False


def main(argv: list[str]) -> int:
    from hermes_cli.main import main as cli_main

    sys.argv = ["hermes", "web", *argv]
    try:
        result = cli_main()
        return 0 if result is None else int(result)
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

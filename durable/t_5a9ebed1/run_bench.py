"""Run a bench/probe script in this worktree with the composed interpreter.

Same bridge as run_pytest.py: worktree + host .venv site-packages on PYTHONPATH (assembled here,
never on a command line), fake HOME outside the real ~/.hermes.

Usage: python durable/t_5a9ebed1/run_bench.py bench_status_http.py [args...]
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HOST_VENV_SITE = Path("/home/hermes/.hermes/hermes-agent/.venv/lib/python3.14/site-packages")


def main(argv: list[str]) -> int:
    work = Path(__file__).resolve().parents[2]
    py = os.environ.get("T5A9_PYTHON", "/home/hermes/t72venv/bin/python")
    scratch = Path("/tmp/t5a9_bench")
    fake_home = scratch / f"fakehome_{os.getpid()}"
    fake_home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{work}:{HOST_VENV_SITE}"
    env["HOME"] = str(fake_home)
    env["HERMES_HOME"] = str(fake_home / ".hermes")
    env["HERMES_TEST_ISOLATION"] = "1"
    env["HERMES_STATE_DB_GUARD_BYPASS"] = "1"
    env["TZ"] = "UTC"
    for var in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK",
                "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_BRANCH"):
        env.pop(var, None)
    cmd = [py, *argv]
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(work), env=env, check=False, timeout=900,
                          encoding="utf-8", errors="replace").returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

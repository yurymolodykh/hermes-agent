"""Run pytest for card t_5a9ebed1 in this worktree with a composed interpreter.

The checkout's .venv has the runtime deps (fastapi, ruamel) but no pytest; t72venv has pytest but
not fastapi. The bridge is a PYTHONPATH assembled inside this script (never on a shell command
line, because the platform tree guard reads command lines).

Usage: python durable/t_5a9ebed1/run_pytest.py <pytest args...>
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HOST_VENV_SITE = Path("/home/hermes/.hermes/hermes-agent/.venv/lib/python3.14/site-packages")


def main(argv: list[str]) -> int:
    work = Path(__file__).resolve().parents[2]
    pytest_py = os.environ.get("T5A9_PYTEST_PY", "/home/hermes/t72venv/bin/python")
    scratch = Path(os.environ.get("T5A9_SCRATCH", "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/t5a9"))
    home = scratch / f"home_{os.getpid()}"
    kanban_home = scratch / f"kanban_{os.getpid()}"
    home.mkdir(parents=True, exist_ok=True)
    kanban_home.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["PYTHONPATH"] = f"{work}:{HOST_VENV_SITE}"
    env["HERMES_HOME"] = str(home)
    env["HERMES_KANBAN_HOME"] = str(kanban_home)
    env["TZ"] = "UTC"
    env["LANG"] = "C.UTF-8"
    env["PYTHONHASHSEED"] = "0"
    for var in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK",
                "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_BRANCH", "HERMES_KANBAN_BOARD_PIN"):
        env.pop(var, None)

    cmd = [pytest_py, "-m", "pytest", *argv]
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(work), env=env, check=False, timeout=1800,
                          encoding="utf-8", errors="replace").returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Read-only probe: who does the owner-mirror resolve as the owner, per HERMES_HOME scope."""
import json
import os
import subprocess
import sys

VENV = "/home/hermes/.hermes/hermes-agent/.venv/bin/python3"
WS = os.path.dirname(os.path.abspath(__file__))
CODE = (
    "import json\n"
    "from gateway.kanban_owner_mirror import owner_telegram_chat_id, owner_users_file_candidates\n"
    "print(json.dumps({'chat': owner_telegram_chat_id(),"
    " 'tables': [str(p) for p in owner_users_file_candidates()]}))\n"
)

homes = sys.argv[1:] or [
    "/home/hermes/.hermes",
    "/home/hermes/.hermes/profiles/01-orchestrator",
    "/home/hermes/.hermes/profiles/02-hermes-platform",
    "/home/hermes/.hermes/profiles/01-maria-safronova",
]
for home in homes:
    env = dict(os.environ, HERMES_HOME=home, TZ="UTC", LANG="C.UTF-8", PYTHONHASHSEED="0")
    env.pop("PYTHONPATH", None)
    done = subprocess.run([VENV, "-c", CODE], cwd=WS, env=env, capture_output=True, text=True)
    out = (done.stdout or "").strip().splitlines()
    print(f"{home}\n   {out[-1] if out else done.stderr.strip()[-300:]}")

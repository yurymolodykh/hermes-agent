"""Measured attempts until the board stops re-spawning an empty-profile-config crash.

Two scenarios on the SAME board code, differing only in what the worker books:

  A. BASE (fe162873dffe): the worker passed ``AuthError(code='invalid_provider')`` through
     unchanged -> ``credential_failure_flags`` says "not terminal" -> exit 1 -> plain crash.
  B. THIS BRANCH: ``_config_emptied_error`` marks it ``relogin_required`` -> exit 78 ->
     the dispatcher's terminal-provider path parks the card.

Run:  HERMES_HOME=$(mktemp -d) python3 probe_attempts_until_park.py
The count printed for A is the loop the incident showed (nine runs, each ~62 s).
"""

import json
import os
import tempfile
from pathlib import Path

home = Path(tempfile.mkdtemp(prefix="probe-attempts-", dir="/tmp"))
os.environ["HERMES_HOME"] = str(home)
os.environ["HERMES_KANBAN_HOME"] = str(home)
os.environ.pop("HERMES_KANBAN_DB", None)
# This probe owns its whole temporary board home; the inherited worker fence would
# otherwise force every connection read-only (it fences the real /home/hermes/.hermes).
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ["HERMES_KANBAN_CRASH_GRACE_SECONDS"] = "0"

from gateway import session_kanban
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_dispatch as _kbd
from hermes_cli.auth import AuthError
from hermes_cli.kanban_db_connect import connect_closing

kb._pid_alive = lambda _pid: False
kb.kanban_db_path().parent.mkdir(parents=True, exist_ok=True)
kb.init_db()

BASE_ERROR = AuthError(
    "Unknown provider 'custom:letovo'. Check 'hermes model' for available "
    "providers, or run 'hermes doctor' to diagnose config issues.",
    code="invalid_provider",
)
BRANCH_ERROR = AuthError(
    "config профиля пуст: /x/config.yaml содержит {} — ни model, ни providers.",
    code="empty_profile_config",
    relogin_required=True,
    retryable=False,
)


def measure(label, error, max_attempts=12):
    with connect_closing(kb.kanban_db_path()) as conn:
        tid = kb.create_task(conn, title=label, assignee="a", max_retries=9)
        host = kb._claimer_id().split(":", 1)[0]
        for attempt in range(1, max_attempts + 1):
            task = kb.claim_task(conn, tid, claimer=f"{host}:w{attempt}")
            if task is None:
                print(
                    f"{label}: claim refused at attempt {attempt} (card no longer ready)"
                )
                break
            pid = 73000 + attempt
            conn.execute("UPDATE tasks SET worker_pid=? WHERE id=?", (pid, tid))
            conn.commit()
            with kb.write_txn(conn):
                kb._append_event(
                    conn,
                    tid,
                    "worker_bound",
                    {"pid": os.getpid(), "claim_lock": task.claim_lock},
                    run_id=task.current_run_id,
                )
            frame = {
                "policy": {
                    "kanban_json": json.dumps(
                        {
                            "db": str(kb.kanban_db_path()),
                            "task_id": tid,
                            "run_id": task.current_run_id,
                            "claim_lock": task.claim_lock,
                        }
                    )
                }
            }
            session_kanban.record_start_failure(frame, error)
            _kbd.detect_crashed_workers(conn)
            cur = kb.get_task(conn, tid)
            assert cur is not None
            if cur.status != "ready":
                print(
                    f"{label}: stopped after {attempt} attempt(s) -> status={cur.status}, "
                    f"consecutive_failures={cur.consecutive_failures}"
                )
                print(f"   reason: {(cur.last_failure_error or '')[:120]}")
                return attempt
        cur = kb.get_task(conn, tid)
        assert cur is not None
        print(
            f"{label}: still {cur.status} after {max_attempts} attempts "
            f"(consecutive_failures={cur.consecutive_failures}) — this is the loop"
        )
        return max_attempts


print("scenario A — base worker (exit 1, plain crash):")
measure("base", BASE_ERROR)
print("scenario B — this branch (exit 78, terminal provider):")
measure("branch", BRANCH_ERROR)

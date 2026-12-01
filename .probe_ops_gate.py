"""Probe 2: run the copied-board completion and dump repo states at gate time."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="probe2-"))
HOME = WORK / ".hermes"
HOME.mkdir()
shutil.copy2("/home/hermes/.hermes/kanban.db", HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_code_guards as g

SHA = "a8617332f6a8cb02cc45fb195b02db802bd1aa42"
orig = g._commit_state


def spy(repo, commit):
    state = orig(repo, commit)
    print(f"  _commit_state({repo}, {commit[:10]}) -> {state}")
    return state


g._commit_state = spy

db = HOME / "kanban.db"
conn = sqlite3.connect(db, timeout=30)
conn.row_factory = sqlite3.Row
tid = "t_e7b45598"
conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL WHERE id=?", (tid,))
conn.commit()
print("claim:", kb.claim_task(conn, tid, claimer=kb._claimer_id()) is not None)
try:
    ok = kb.complete_task(conn, tid, result=f"Коммит {SHA} влит.", metadata={}, force=True)
    print("ACCEPTED", ok, conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0])
except Exception as exc:  # noqa: BLE001
    print("REFUSED:", type(exc).__name__, str(exc)[:300])
    print("status:", conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0])

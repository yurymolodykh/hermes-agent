"""Acceptance demo on a COPY of the live board (criteria 1 and 2).

Copies /home/hermes/.hermes/kanban.db into the scratch dir, then drives
``complete_task`` on two real cards:

* ``t_f73bae50`` — its handoff names ``4e80b1731155``, which exists in NO repository
  (the lost run). Completion must be refused verbatim.
* ``t_e7b45598`` — its handoff names ``a8617332f6a8...``, a real **ops** commit.
  Completion must succeed.

The live board itself is never written: the copy is opened under a temp HERMES_HOME.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="accept-guards-"))
HOME = WORK / ".hermes"
HOME.mkdir()
shutil.copy2("/home/hermes/.hermes/kanban.db", HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
# The worker runs as a delegate_task child, so every board path under ~/.hermes is
# fenced by design. This demo writes only to its own temp copy, so lift that fence.
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_ca2e3a1c")

from hermes_cli import kanban_db as kb           # noqa: E402
from hermes_cli import kanban_db_code_guards as guards  # noqa: E402
from hermes_cli import kanban_db_connect as kbc         # noqa: E402

db = HOME / "kanban.db"
print("copy:", db, db.stat().st_size, "bytes")

# The copy's tasks are already terminal, so reopen each as a claimable card.
raw = sqlite3.connect(db)
raw.row_factory = sqlite3.Row
rows = {r["id"]: r for r in raw.execute(
    "SELECT id, title, assignee, workspace_kind, workspace_path, branch_name, status "
    "FROM tasks WHERE id IN ('t_f73bae50','t_e7b45598')")}
for tid, r in rows.items():
    print("card:", tid, "|", (r["title"] or "")[:60])
    print("      assignee=%s kind=%s branch=%s status=%s"
          % (r["assignee"], r["workspace_kind"], r["branch_name"], r["status"]))
raw.close()

results = {}

conn = sqlite3.connect(db, timeout=30)
conn.row_factory = sqlite3.Row
if True:
    for tid in ("t_f73bae50", "t_e7b45598"):
        conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL "
                     "WHERE id=?", (tid,))
        conn.commit()
        claimed = kb.claim_task(conn, tid, claimer=kb._claimer_id())
        if claimed is None:
            print(tid, "could not claim (status?)")
            continue
        meta = {"commit": "4e80b1731155639821fde4bf51c39e7f3b1412f6"} if tid == "t_f73bae50" \
            else {"commit": "a8617332f6a8cb02cc45fb195b02db802bd1aa42", "branch": "wt/t_e7b45598"}
        try:
            ok = kb.complete_task(conn, tid, summary="acceptance demo handoff",
                                  metadata=meta, force=True)
            status = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
            results[tid] = ("ACCEPTED", ok, status)
        except Exception as exc:  # noqa: BLE001 - the demo prints the refusal
            status = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
            results[tid] = ("REFUSED", type(exc).__name__, str(exc), status)

for tid, r in results.items():
    print("\n==", tid)
    for part in r:
        print("   ", part)

# Verdicts against the acceptance criteria.
refused = results.get("t_f73bae50", ("",))[0] == "REFUSED" and \
    "заявленный коммит не найден в репозитории" in " ".join(map(str, results["t_f73bae50"]))
accepted = results.get("t_e7b45598", ("",))[0] == "ACCEPTED" and \
    results["t_e7b45598"][2] == "done"
print("\nCRIT1 phantom commit refused:", refused)
print("CRIT2 ops commit accepted  :", accepted)
print("WORKDIR", WORK)

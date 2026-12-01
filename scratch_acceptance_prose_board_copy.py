"""Acceptance on a COPY of the live board: the prose claim gate (card criterion 4).

Copies /home/hermes/.hermes/kanban.db into a temp HERMES_HOME and drives the real
``complete_task`` on two real cards, replaying each card's *own* handoff text:

* ``t_f73bae50`` — the lost run. Its run metadata named
  ``4e80b1731155639821fde4bf51c39e7f3b1412f6``; the live card reported that sha in the
  handoff, and the sha exists in NO repository (checked below with git). Replayed with the
  metadata ``commit`` keys removed and the sha in the handoff *prose* — exactly the hole
  this card closes. Must be REFUSED, status unchanged, event written.
* ``t_e7b45598`` — a legitimate card whose commit ``a8617332f6a8…`` lives in the ops
  checkout. Replayed with the sha named in prose. Must close (done).

The live board is never written: only the temp copy is opened.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="accept-prose-"))
HOME = WORK / ".hermes"
HOME.mkdir()
LIVE_DB = Path("/home/hermes/.hermes/kanban.db")
shutil.copy2(LIVE_DB, HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db as kb                        # noqa: E402
from hermes_cli import kanban_db_code_guards as guards      # noqa: E402

db = HOME / "kanban.db"
print("live copy:", db, db.stat().st_size, "bytes")
print("ops checkout:", guards._ops_root())

PHANTOM = "4e80b1731155639821fde4bf51c39e7f3b1412f6"
OPS_SHA = "a8617332f6a8cb02cc45fb195b02db802bd1aa42"

# Fact check, independent of the gate: the phantom is nowhere, the ops sha is on a ref.
for label, sha in (("phantom", PHANTOM), ("ops", OPS_SHA)):
    print(f"git cat-file -t {label} {sha}:",
          guards._git(guards._ops_root(), "cat-file", "-t", sha).stdout.strip() or "(missing)")

raw = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
raw.row_factory = sqlite3.Row
runs = {}
for tid in ("t_f73bae50", "t_e7b45598"):
    row = raw.execute("SELECT status, summary, metadata FROM task_runs "
                      "WHERE task_id = ? ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
    runs[tid] = (row["summary"], json.loads(row["metadata"] or "{}"))
    meta = raw.execute("SELECT assignee, workspace_path, branch_name FROM tasks "
                       "WHERE id = ?", (tid,)).fetchone()
    print(f"card {tid}: assignee={meta['assignee']} branch={meta['branch_name']} "
          f"run_commit={runs[tid][1].get('commit')}")
raw.close()

# Replay: same real handoff text, with the sha named in prose (the metadata commit keys
# removed so the *prose* path is what has to fire).
replay = {
    "t_f73bae50": (runs["t_f73bae50"][0]
                   + f"\n\nКоммит {PHANTOM}, ветка wt/t_47ab94e6."),
    "t_e7b45598": (runs["t_e7b45598"][0]
                   + f"\n\nКоммит {OPS_SHA} (ops), ветка wt/t_e7b45598."),
}

conn = sqlite3.connect(db, timeout=30)
conn.row_factory = sqlite3.Row
out = {}
for tid in ("t_f73bae50", "t_e7b45598"):
    conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL "
                 "WHERE id=?", (tid,))
    conn.commit()
    before = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    if kb.claim_task(conn, tid, claimer=kb._claimer_id()) is None:
        print(tid, "could not claim, status:", before)
        continue
    meta = {k: v for k, v in runs[tid][1].items()
            if k not in ("commit", "commit_sha", "commits")}
    try:
        ok = kb.complete_task(conn, tid, summary=None, result=replay[tid],
                              metadata=meta, force=True)
        status = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        out[tid] = ("ACCEPTED", ok, status)
    except Exception as exc:  # noqa: BLE001 - the demo prints the refusal verbatim
        status = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        out[tid] = ("REFUSED", type(exc).__name__, str(exc), status)

for tid, r in out.items():
    print("\n==", tid)
    for part in r:
        print("   ", part)
    kinds = [e[0] for e in conn.execute(
        "SELECT kind FROM task_events WHERE task_id=? ORDER BY id", (tid,))]
    print("    events tail:", kinds[-4:], "| blocked_missing_commit:",
          "completion_blocked_missing_commit" in kinds)
conn.close()

refused = (out.get("t_f73bae50", ("",))[0] == "REFUSED"
           and "заявленный коммит не найден в репозитории" in " ".join(map(str, out["t_f73bae50"]))
           and out["t_f73bae50"][-1] != "done")
accepted = out.get("t_e7b45598", ("",))[0] == "ACCEPTED" and out["t_e7b45598"][2] == "done"
print("\nCRIT4a live prose phantom refused:", refused)
print("CRIT4b live legit ops commit closes :", accepted)
print("WORKDIR", WORK)

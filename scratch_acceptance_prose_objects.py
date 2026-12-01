"""Acceptance on a COPY of the live board: false-refusal class found by the reviewer.

Two honest handoffs that name a *non-commit* object beside a claim marker:

* ``merge-коммит <sha>, дерево <tree>``  — a real ops commit and its tree.
* ``sha <blob> (blob содержимого AGENTS.md)`` — a real blob id as byte evidence.

Both must close the card. Each scenario runs on its own fresh copy of
/home/hermes/.hermes/kanban.db; the live board is never written.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)
LIVE_DB = Path("/home/hermes/.hermes/kanban.db")
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_code_guards as guards

OPS_SHA = "a8617332f6a8cb02cc45fb195b02db802bd1aa42"
TID = "t_e7b45598"

ops = guards._ops_root()
print("ops checkout:", ops)
tree = guards._git(ops, "rev-parse", f"{OPS_SHA}^{{tree}}").stdout.strip()
blob = guards._git(ops, "rev-parse", f"{OPS_SHA}:ACCEPTANCE-cron-journal.md").stdout.strip()
for label, sha in (("commit", OPS_SHA), ("tree", tree), ("blob", blob)):
    print(f"git cat-file -t {label} {sha}:", guards._git(ops, "cat-file", "-t", sha).stdout.strip()
          or "(missing)")

raw = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
raw.row_factory = sqlite3.Row
meta = json.loads(raw.execute("SELECT metadata FROM task_runs WHERE task_id = ? "
                              "ORDER BY id DESC LIMIT 1", (TID,)).fetchone()["metadata"] or "{}")
raw.close()


def run(prose: str):
    work = Path(tempfile.mkdtemp(prefix="accept-prose-obj-"))
    home = work / ".hermes"
    home.mkdir()
    shutil.copy2(LIVE_DB, home / "kanban.db")
    conn = sqlite3.connect(home / "kanban.db", timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL "
                 "WHERE id=?", (TID,))
    conn.commit()
    assert kb.claim_task(conn, TID, claimer=kb._claimer_id()) is not None
    clean = {k: v for k, v in meta.items() if k not in ("commit", "commit_sha", "commits")}
    try:
        ok = kb.complete_task(conn, TID, summary=None, result=prose, metadata=clean,
                              force=True)
        status = conn.execute("SELECT status FROM tasks WHERE id=?",
                              (TID,)).fetchone()[0]
        outcome = ("ACCEPTED", ok, status)
    except Exception as exc:  # noqa: BLE001 - the refusal class is the point
        status = conn.execute("SELECT status FROM tasks WHERE id=?",
                              (TID,)).fetchone()[0]
        outcome = ("REFUSED", type(exc).__name__, str(exc), status)
    conn.close()
    return outcome


cases = {
    "tree beside merge commit": f"Слияние выполнено: merge-коммит {OPS_SHA}, дерево {tree}. Тесты 73 passed.",
    "blob as byte evidence": f"Файлы совпадают побайтово: sha {blob} (blob содержимого AGENTS.md).",
}
ok = {}
for name, prose in cases.items():
    result = run(prose)
    ok[name] = result[0] == "ACCEPTED" and result[2] == "done"
    print(f"\n== {name}")
    print("   ", result)

print("\nCRIT4c tree-beside-merge closes:", ok["tree beside merge commit"])
print("CRIT4d blob-sha closes          :", ok["blob as byte evidence"])
print("ALL:", all(ok.values()))

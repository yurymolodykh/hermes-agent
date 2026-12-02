"""Reviewer: for cards whose only telegram sub is a colleague, what did the journal say?"""
import json
import sqlite3
from pathlib import Path

db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row
CARDS = ["t_ec44f190", "t_30bf5465", "t_b01c9936", "t_5be118f7"]

for cid in CARDS:
    row = db.execute("SELECT id, status, created_by, result FROM tasks WHERE id=?", (cid,)).fetchone()
    subs = db.execute("SELECT platform, chat_id, user_id FROM kanban_notify_subs WHERE task_id=?", (cid,)).fetchall()
    print(f"--- {cid} status={row['status']} created_by={row['created_by']} subs={[dict(s) for s in subs]}")

for log in ("delivery-journal.log", "notify-delivery.jsonl"):
    for prof in ("01-orchestrator", "02-hermes-platform"):
        p = Path("/home/hermes/.hermes/profiles") / prof / "logs" / log
        if not p.exists():
            continue
        hits = [l for l in p.read_text(encoding="utf-8", errors="replace").splitlines()
                if any(c in l for c in CARDS)]
        if hits:
            print(f"== {prof}/{log}: {len(hits)} rows")
            for h in hits[-12:]:
                print("  ", h[:260])

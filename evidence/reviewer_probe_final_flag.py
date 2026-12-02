"""Reviewer: in real completed payloads, are off-whitelist artifacts marked ``final`` (allowed)?"""
import json
import sqlite3
from collections import Counter
from pathlib import Path

ALLOWED = {".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm", ".png", ".jpg",
           ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt"}

db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row
local_tasks = {r["task_id"] for r in db.execute(
    "SELECT DISTINCT task_id FROM kanban_notify_subs WHERE platform <> 'telegram'")}

stats = Counter()
samples = []
for e in db.execute("SELECT task_id, payload FROM task_events WHERE kind='completed' "
                    "ORDER BY created_at DESC LIMIT 800"):
    if e["task_id"] not in local_tasks:
        continue
    try:
        arts = json.loads(e["payload"] or "{}").get("artifacts") or []
    except Exception:
        continue
    for a in arts:
        if isinstance(a, str):
            path, final = a, False
        else:
            path, final = (a.get("path") or ""), bool(a.get("final"))
        if not path:
            continue
        off = Path(path).suffix.lower() not in ALLOWED
        stats[("off" if off else "on", "final" if final else "plain")] += 1
        if off and not final and len(samples) < 12:
            samples.append((e["task_id"], Path(path).name))
print(dict(stats))
print("off-whitelist AND not marked final (would be refused by the gate):")
for s in samples:
    print("  ", s)

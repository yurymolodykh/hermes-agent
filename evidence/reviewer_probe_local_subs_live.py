"""Reviewer: do `local`/desktop subscriptions exist in production, and do such cards carry artifacts?"""
import json
import sqlite3
from collections import Counter

db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row

print("subscriptions by platform:", dict(Counter(
    r["platform"] for r in db.execute("SELECT platform FROM kanban_notify_subs"))))

local_tasks = [r["task_id"] for r in db.execute(
    "SELECT DISTINCT task_id FROM kanban_notify_subs WHERE platform NOT IN ('telegram')")]
print("cards with a non-telegram subscription:", len(local_tasks), local_tasks[:10])

events = db.execute(
    "SELECT task_id, payload, created_at FROM task_events WHERE kind='completed' ORDER BY created_at DESC LIMIT 800"
).fetchall()
hit = []
for e in events:
    if e["task_id"] in set(local_tasks):
        try:
            p = json.loads(e["payload"] or "{}")
        except Exception:
            p = {}
        arts = p.get("artifacts") or []
        if arts:
            hit.append((e["task_id"], [a.rsplit(".", 1)[-1] for a in arts][:8]))
print("completed events on those cards WITH artifacts:", len(hit))
for h in hit[:10]:
    print("  ", h)

# All completed events, extension histogram: how many carry service-type extensions at all?
ext = Counter()
for e in events:
    try:
        p = json.loads(e["payload"] or "{}")
    except Exception:
        continue
    for a in (p.get("artifacts") or []):
        ext[str(a).rsplit(".", 1)[-1].lower()] += 1
print("artifact extensions across last 800 completed events:", dict(ext.most_common(12)))

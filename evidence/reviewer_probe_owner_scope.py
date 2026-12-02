"""Reviewer: how often would a completed card's artifacts reach only NON-owner chats?"""
import json
import sqlite3

db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row

OWNER = "125805788"

rows = db.execute("""
    SELECT e.task_id, e.payload, e.created_at
    FROM task_events e
    WHERE e.kind = 'completed' AND e.payload IS NOT NULL
    ORDER BY e.created_at DESC LIMIT 600
""").fetchall()

subs = {}
for s in db.execute("SELECT task_id, platform, chat_id, user_id FROM kanban_notify_subs"):
    subs.setdefault(s["task_id"], []).append(s)

only_colleague = []
with_owner = []
for r in rows:
    try:
        p = json.loads(r["payload"])
    except Exception:
        continue
    arts = p.get("artifacts") or []
    if not arts:
        continue
    s = subs.get(r["task_id"], [])
    tg = [x for x in s if x["platform"] == "telegram"]
    if not tg:
        continue
    owner_subs = [x for x in tg if str(x["chat_id"]) == OWNER or str(x["user_id"]) == OWNER]
    if owner_subs:
        with_owner.append(r["task_id"])
    else:
        only_colleague.append((r["task_id"], sorted({str(x["chat_id"]) for x in tg}), r["created_at"], len(arts)))

print("completed-with-artifacts cards sampled:", len(with_owner) + len(only_colleague))
print("owner telegram sub present:", len(with_owner))
print("telegram subs but NO owner sub (owner copy depends on the mirror):", len(only_colleague))
for item in only_colleague[:15]:
    print("  ", item)

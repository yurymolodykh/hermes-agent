"""Reviewer: did the live mirror already send non-whitelisted extensions to the owner's Telegram?"""
import json
import sqlite3
from pathlib import Path

db = sqlite3.connect("/home/hermes/.hermes/kanban.db")
db.row_factory = sqlite3.Row

rows = []
for p in Path("/home/hermes/.hermes/profiles").glob("*/logs/notify-delivery.jsonl"):
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        if str(r.get("reason", "")).startswith("owner-mirror:delivered"):
            rows.append((p.parent.parent.name, r))
print("mirror delivered rows:", len(rows))

ALLOWED = {".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm", ".png", ".jpg",
           ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt"}
bad = []
for prof, r in rows:
    tid = r.get("task_id")
    ev = db.execute("SELECT payload FROM task_events WHERE task_id=? AND kind='completed' "
                    "ORDER BY created_at DESC LIMIT 1", (tid,)).fetchone()
    if not ev:
        continue
    try:
        arts = json.loads(ev["payload"] or "{}").get("artifacts") or []
    except Exception:
        arts = []
    paths = [a if isinstance(a, str) else (a.get("path") or "") for a in arts]
    off = [x for x in paths if Path(x).suffix.lower() not in ALLOWED]
    if off:
        bad.append((tid, prof, [Path(x).name for x in off], r.get("ts")))
print("delivered mirrors whose card carries off-whitelist artifacts:", len(bad))
for b in bad[:20]:
    print("  ", b)

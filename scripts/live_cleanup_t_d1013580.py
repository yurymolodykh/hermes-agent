"""One-shot live cleanup of duplicate DM notify subs (task t_d1013580).

Backs up the whole kanban_notify_subs table, collapses duplicate DM rows,
then proves that no (task, user) pair lost its last subscription.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_notify_dedupe")
sys.path.insert(0, str(REPO))

DB = Path.home() / ".hermes" / "kanban.db"
OUT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_notify_dedupe")

conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row

IS_DM = "(COALESCE(chat_type,'dm') = 'dm' AND COALESCE(thread_id,'') = '')"

# ---- backup: every row of the table, verbatim ----
rows = [dict(r) for r in conn.execute("SELECT * FROM kanban_notify_subs ORDER BY rowid")]
backup = OUT / f"notify-subs-backup-{time.strftime('%Y%m%d-%H%M%S')}.json"
backup.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"backup: {backup}  rows={len(rows)}")

before_pairs = {(r["task_id"], r["user_id"]) for r in rows if r["user_id"]}
groups = [dict(r) for r in conn.execute(
    "SELECT task_id, platform, user_id, COUNT(*) n FROM kanban_notify_subs "
    "WHERE user_id IS NOT NULL AND user_id != '' AND " + IS_DM +
    " GROUP BY task_id, LOWER(platform), user_id HAVING n > 1 "
    "ORDER BY task_id, platform, user_id")]
print(f"duplicate DM groups before: {len(groups)}")
detail = []
for g in groups:
    cond = "task_id=? AND LOWER(platform)=LOWER(?) AND user_id=? AND " + IS_DM
    params = (g["task_id"], g["platform"], g["user_id"])
    subs = [dict(r) for r in conn.execute(
        "SELECT chat_id, thread_id, created_at, last_event_id, last_ping_event_id, "
        "delivery_mode, notifier_profile FROM kanban_notify_subs WHERE " + cond +
        " ORDER BY created_at DESC, rowid DESC", params)]
    detail.append({"task_id": g["task_id"], "platform": g["platform"], "user_id": g["user_id"],
                   "keep": subs[0], "redundant": subs[1:]})
(OUT / "notify-dupes-before.json").write_text(json.dumps(detail, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
print(f"duplicate rows to delete: {sum(len(d['redundant']) for d in detail)}")
conn.close()

# ---- mutate through the real code path ----
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn

w = kbc.connect()
try:
    outcome = kbn.collapse_duplicate_dm_notify_subs(w)
    print("outcome:", outcome)
    again = kbn.collapse_duplicate_dm_notify_subs(w)
    print("idempotent second run:", again)
    left = [dict(r) for r in w.execute(
        "SELECT task_id, platform, user_id, COUNT(*) n FROM kanban_notify_subs "
        "WHERE user_id IS NOT NULL AND user_id != '' AND " + IS_DM +
        " GROUP BY task_id, LOWER(platform), user_id HAVING n > 1")]
    after_rows = [dict(r) for r in w.execute("SELECT task_id, user_id FROM kanban_notify_subs")]
finally:
    w.close()

after_pairs = {(r["task_id"], r["user_id"]) for r in after_rows if r["user_id"]}
lost = sorted(before_pairs - after_pairs)
print("groups with duplicates AFTER:", len(left))
print("total rows after:", len(after_rows))
print("(task,user) pairs before/after:", len(before_pairs), len(after_pairs))
print("pairs that LOST their subscription:", len(lost), lost[:10])

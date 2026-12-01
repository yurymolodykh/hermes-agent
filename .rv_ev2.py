
import sqlite3
c=sqlite3.connect("file:/home/hermes/.hermes/kanban.db?mode=ro",uri=True)
c.row_factory=sqlite3.Row
for row in c.execute("SELECT id,kind,run_id,payload,created_at FROM task_events WHERE task_id='t_5457afb8' AND kind IN ('claimed','review_requested','changes_requested','completion_blocked_missing_commit') ORDER BY id DESC LIMIT 6"):
    print(dict(row))

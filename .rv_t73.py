
import sqlite3, json
c=sqlite3.connect("file:/home/hermes/.hermes/kanban.db?mode=ro",uri=True); c.row_factory=sqlite3.Row
r=c.execute("SELECT id,status,assignee,workspace_path,workspace_kind,result FROM tasks WHERE id='t_f73bae50'").fetchone()
print(dict(r))
for row in c.execute("SELECT id,run_id,kind,substr(coalesce(payload,''),1,600) FROM task_events WHERE task_id='t_f73bae50' AND kind IN ('completed','completion_blocked_missing_commit') ORDER BY id DESC LIMIT 3"):
    print(row["kind"], row["id"], row["payload"])
print("--- runs ---")
for row in c.execute("SELECT id,status,outcome,substr(coalesce(summary,''),1,700) FROM task_runs WHERE task_id='t_f73bae50' ORDER BY id DESC LIMIT 3"):
    print(dict(row))

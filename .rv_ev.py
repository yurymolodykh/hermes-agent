
import sqlite3
c=sqlite3.connect("file:/home/hermes/.hermes/kanban.db?mode=ro",uri=True)
print(c.execute("SELECT id,status,assignee,current_run_id FROM tasks WHERE id='t_5457afb8'").fetchone())
for row in c.execute("SELECT id,kind,run_id,substr(coalesce(payload,''),1,130),created_at FROM task_events WHERE task_id='t_5457afb8' ORDER BY id DESC LIMIT 10"):
    print(row)

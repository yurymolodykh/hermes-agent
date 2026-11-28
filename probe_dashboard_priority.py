"""Run the dashboard PATCH priority path against a banded board (probe before writing the test)."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parent
tmp = Path(tempfile.mkdtemp())
import os
(tmp / ".hermes").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(tmp / ".hermes")
os.environ["HERMES_KANBAN_HOME"] = str(tmp / ".hermes")
os.environ["HERMES_KANBAN_DB"] = str(tmp / ".hermes" / "kanban.db")
os.environ.pop("HERMES_KANBAN_BOARD", None)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

kb.init_db()
with kbc.connect_closing() as conn:
    conn.execute("""CREATE TRIGGER trg_priority_band_upd AFTER UPDATE OF priority ON tasks
      WHEN new.priority < 102 OR new.priority > 125
      BEGIN SELECT RAISE(ABORT, 'kanban: priority out of band 102..125 (requested value not applied)'); END""")
    conn.commit()
    tid = kb.create_task(conn, title="dash probe", priority=110)

spec = importlib.util.spec_from_file_location("kanban_plugin_probe", root / "plugins/kanban/dashboard/plugin_api.py")
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)
app = FastAPI()
app.include_router(mod.router, prefix="/api/plugins/kanban")
client = TestClient(app)
r = client.patch(f"/api/plugins/kanban/tasks/{tid}", json={"priority": 130})
print("out-of-band:", r.status_code, r.text[:300])
r2 = client.patch(f"/api/plugins/kanban/tasks/{tid}", json={"priority": 120})
print("in-band:", r2.status_code, r2.json().get("task", {}).get("priority") if r2.status_code == 200 else r2.text[:200])
with kbc.connect_closing() as conn:
    print("db priority:", kb.get_task(conn, tid).priority)

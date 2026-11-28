"""Live probe: the gate's real cross-board count against the live kanban DB."""
import logging
import sys

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_286d73d4")
logging.basicConfig(level=logging.INFO, format="%(message)s")

import gateway.run_shutdown_kanban_gate as g
from hermes_cli import kanban_db as kb

boards = kb.list_boards(include_archived=False)
print("boards:", [m.get("slug") for m in boards])
print("count across dispatch boards:", g.running_task_count_all_boards())
from gateway.restart import restart_gate_settings
print("settings:", restart_gate_settings())

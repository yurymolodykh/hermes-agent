"""Sweep 2: false-refusal check with per-card workspace repos (read-only copy)."""
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="sweep2-"))
HOME = WORK / ".hermes"
HOME.mkdir()
shutil.copy2("/home/hermes/.hermes/kanban.db", HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
for k in ("HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_cli import kanban_db_code_guards as g
from hermes_cli.kanban_db_boards import read_board_metadata
from hermes_cli.config import load_config_readonly

guard = ((load_config_readonly().get("kanban") or {}).get("code_card_guards") or {})
profiles = set(g.code_profiles(guard))
board_default = (read_board_metadata(None).get("default_workdir") or "") or None
print("board default:", board_default)
db = HOME / "kanban.db"
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT t.id, t.assignee, t.result, t.workspace_path, r.summary FROM tasks t "
    "LEFT JOIN task_runs r ON r.task_id = t.id AND r.id = "
    "(SELECT MAX(id) FROM task_runs WHERE task_id = t.id)"
).fetchall()
scanned = claimed = 0
bad = []
for row in rows:
    if (row["assignee"] or "").strip() not in profiles:
        continue
    scanned += 1
    claims = [c for f, t in (("result", row["result"]), ("summary", row["summary"]))
              for c in g.reported_prose_commits(t, f)]
    if not claims:
        continue
    claimed += 1
    repos = g.candidate_repos(row["workspace_path"], board_default, (), live_board=True)
    if not repos:
        print("  (no repos)", row["id"])
        continue
    for c in claims:
        st = {str(r): g._commit_state(r, c.commit) for r in repos}
        if all(v == "missing" for v in st.values()):
            bad.append((row["id"], c.commit, c.field, c.where[:90], [str(r) for r in repos]))
print(f"scanned={scanned} cards_with_claim={claimed} would_refuse={len(bad)}")
for b in bad:
    print("  REFUSE", b[0], b[1], f"[{b[2]}]", b[3], "| repos:", b[4])
print("WORKDIR", WORK)

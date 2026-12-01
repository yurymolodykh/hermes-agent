"""False-refusal sweep: which historical handoffs would the prose gate newly refuse?

Read-only over a COPY of the live board. For every code-profile card, parse its handoff
prose exactly as the gate does and check each claimed 40-hex id against every candidate
repository. A hit here means the new gate would have broken an honest card.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="sweep-prose-"))
HOME = WORK / ".hermes"
HOME.mkdir()
shutil.copy2("/home/hermes/.hermes/kanban.db", HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db_code_guards as guards  # noqa: E402
from hermes_cli.config import load_config_readonly    # noqa: E402

guard = ((load_config_readonly().get("kanban") or {}).get("code_card_guards") or {})
profiles = set(guards.code_profiles(guard))
repos = guards.candidate_repos(None, None, (), live_board=True)
print("code profiles:", sorted(profiles))
print("candidate repos:", repos)

db = HOME / "kanban.db"
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT t.id, t.assignee, t.result, r.summary FROM tasks t "
    "LEFT JOIN task_runs r ON r.task_id = t.id AND r.id = "
    "  (SELECT MAX(id) FROM task_runs WHERE task_id = t.id)"
).fetchall()

scanned = claimed = 0
refusals = []
for row in rows:
    if (row["assignee"] or "").strip() not in profiles:
        continue
    scanned += 1
    claims = []
    for field, text in (("result", row["result"]), ("summary", row["summary"])):
        claims.extend(guards.reported_prose_commits(text, field))
    if not claims:
        continue
    claimed += 1
    for claim in claims:
        states = {str(r): guards._commit_state(r, claim.commit) for r in repos}
        if all(s == "missing" for s in states.values()):
            refusals.append((row["id"], claim.commit, claim.field, claim.where))

print(f"code-profile cards scanned: {scanned}; cards with a prose claim: {claimed}")
print("new refusals (would-be false positives):", len(refusals))
for item in refusals:
    print("  REFUSE", item[0], item[1], f"[{item[2]}]", item[3][:110])
print("WORKDIR", WORK)

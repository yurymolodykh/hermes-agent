"""Probe: why does the ops commit read as missing inside a copied-board run?"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="probe-ops-"))
HOME = WORK / ".hermes"
HOME.mkdir()
shutil.copy2("/home/hermes/.hermes/kanban.db", HOME / "kanban.db")
os.environ["HERMES_HOME"] = str(HOME)
os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
os.environ.pop("HERMES_KANBAN_DB", None)
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard")

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_code_guards as g

SHA = "a8617332f6a8cb02cc45fb195b02db802bd1aa42"
ops = g._ops_root()
print("ops:", ops)
print("candidates:", g.candidate_repos(None, None, (), live_board=True))
print("state:", g._commit_state(ops, SHA))
p = g._git(ops, "cat-file", "-e", f"{SHA}^{{commit}}")
print("cat-file rc:", p.returncode, "stderr:", (p.stderr or "")[:300])
p2 = g._git(ops, "cat-file", "-t", SHA)
print("cat-file -t:", p2.returncode, (p2.stdout or "").strip(), (p2.stderr or "")[:200])

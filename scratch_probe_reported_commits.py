"""One-off probe: do completed cards' declared commits exist in either repo?"""
import json
import re
import sqlite3
import subprocess

c = sqlite3.connect("/home/hermes/.hermes/kanban.db")
c.row_factory = sqlite3.Row
repos = [
    "/home/hermes/.hermes/hermes-agent",
    "/home/hermes/workspaces/01-orchestrator/ops",
]


def exists(sha):
    for r in repos:
        p = subprocess.run(["git", "-C", r, "cat-file", "-e", sha + "^{commit}"],
                           capture_output=True, text=True)
        if p.returncode == 0:
            return r
    return None


rows = c.execute(
    "select task_id,metadata,summary from task_runs where metadata like '%commit%' "
    "order by id desc limit 60").fetchall()
miss, hit = [], []
for r in rows:
    try:
        m = json.loads(r["metadata"] or "{}")
    except Exception:
        continue
    sha = m.get("commit") or m.get("commit_sha")
    if not sha or not re.fullmatch(r"[0-9a-f]{7,64}", str(sha)):
        continue
    e = exists(str(sha))
    (hit if e else miss).append((r["task_id"], str(sha)[:12], e or "-"))
print("HIT", len(hit), "MISS", len(miss))
for x in miss:
    print("MISS", x)
for x in hit[:15]:
    print("HIT", x)

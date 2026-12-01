"""Probe: for cards whose declared commit exists, is the declared branch still there?"""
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


def git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    return p.returncode, (p.stdout or "").strip()


def repo_with(sha):
    for r in repos:
        if git(r, "cat-file", "-e", sha + "^{commit}")[0] == 0:
            return r
    return None


rows = c.execute(
    "select task_id,metadata from task_runs where metadata like '%commit%' "
    "order by id desc limit 60").fetchall()
for r in rows:
    try:
        m = json.loads(r["metadata"] or "{}")
    except Exception:
        continue
    sha = str(m.get("commit") or m.get("commit_sha") or "")
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha):
        continue
    repo = repo_with(sha)
    if repo is None:
        print(r["task_id"], "commit MISSING")
        continue
    branch = (m.get("branch") or m.get("base_branch") or "").strip()
    if not branch:
        print(r["task_id"], "ok, no branch claim")
        continue
    exists = git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    anc = exists and git(repo, "merge-base", "--is-ancestor", sha, branch)[0] == 0
    print(r["task_id"], repo.split("/")[-1], "branch", branch,
          "exists" if exists else "MISSING", "ancestor" if anc else ("-"))

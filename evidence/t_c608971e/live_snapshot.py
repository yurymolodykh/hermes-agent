#!/usr/bin/env python3
"""Снимок живого состояния доставки (только чтение, общего дерева не меняет)."""
from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from pathlib import Path

REPO = "/home/hermes/.hermes/hermes-agent"
JOURNAL = Path("/home/hermes/.hermes/profiles/01-orchestrator/logs/delivery-journal.log")


def sh(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True).stdout.strip()


def main() -> None:
    out: dict[str, object] = {}
    out["health"] = json.loads(
        urllib.request.urlopen("http://127.0.0.1:9120/api/health", timeout=5).read().decode()
    )
    out["live_head"] = sh("git", "-C", REPO, "log", "--oneline", "-1")
    out["live_branch"] = sh("git", "-C", REPO, "rev-parse", "--abbrev-ref", "HEAD")
    branch_sha = sh("git", "-C", REPO, "rev-parse", "wt/t_01ca29df")
    out["branch_sha"] = branch_sha
    anc = subprocess.run(["git", "-C", REPO, "merge-base", "--is-ancestor", "wt/t_01ca29df", "HEAD"])
    out["branch_merged_into_live"] = anc.returncode == 0
    out["live_head_has_fix"] = "source_attachment_outcome" in sh(
        "git", "-C", REPO, "show", "HEAD:gateway/kanban_owner_mirror.py")
    rows = [json.loads(l) for l in JOURNAL.read_text(encoding="utf-8").splitlines() if l.strip()]
    out["journal_total_rows"] = len(rows)
    by_reason: dict[str, int] = {}
    for r in rows:
        key = re.sub(r":\d+_artifact\(s\)$", "", r.get("reason", ""))
        by_reason[key] = by_reason.get(key, 0) + 1
    out["journal_reason_counts"] = by_reason
    out["journal_last_row"] = rows[-1] if rows else None
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

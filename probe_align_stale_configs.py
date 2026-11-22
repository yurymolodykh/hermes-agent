"""Align the declared stale thresholds with the lease ceiling, one delivery, with backups.

Card t_93130d4b item 2: profiles declare ``providers.<p>.stale_timeout_seconds: 900`` and
``agent.local_stream_stale_timeout: 900`` while the session-turn lease is 300s and the code ceiling
is 240s. A declared value that can never take effect is a lie in the config: the lease kills the
run first. The measured justification for 240s is in REPORT-stream-stale-vs-lease.md §2 (worst
inter-turn-chunk silence 17.5s, i.e. a 13x margin).

This script only rewrites the two keys, line by line (no YAML round-trip, so comments and ordering
survive), and refuses to run twice for the same value.
"""
import glob
import os
import re
import shutil
import sys
import time

CEILING = 240
TARGETS = [("letovo", CEILING), ("deepseek-kb", CEILING)]
BACKUP_SUFFIX = time.strftime(".bak-stale240-%Y%m%dT%H%M%S")

PROFILE_CONFIGS = sorted(glob.glob("/home/hermes/.hermes/profiles/*/config.yaml"))
# The root config's letovo pair is 100/110 — already under the ceiling and self-consistent
# (socket read 100s fires first), so it is deliberately NOT rewritten here.
ROOT_CONFIG = None


def rewrite(path: str) -> list[str]:
    lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
    changed = []
    provider = None
    for i, line in enumerate(lines):
        m = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", line)
        if m:
            provider = m.group(1)
            continue
        if re.match(r"^\S", line):
            provider = None
            continue
        if provider and re.match(r"^    stale_timeout_seconds:\s*\d+\s*$", line):
            want = dict(TARGETS).get(provider)
            if want is None:
                continue
            new = f"    stale_timeout_seconds: {want}\n"
            if line != new:
                lines[i] = new
                changed.append(f"{path}:{i + 1} {provider}.stale_timeout_seconds "
                               f"{line.strip().split(': ')[1]} -> {want}")
        if re.match(r"^  local_stream_stale_timeout:\s*\d+\s*$", line):
            new = f"  local_stream_stale_timeout: {CEILING}\n"
            if line != new:
                lines[i] = new
                changed.append(f"{path}:{i + 1} agent.local_stream_stale_timeout "
                               f"{line.strip().split(': ')[1]} -> {CEILING}")
    if changed:
        shutil.copy2(path, path + BACKUP_SUFFIX)
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
    return changed


def main() -> int:
    changed = []
    paths = PROFILE_CONFIGS + ([ROOT_CONFIG] if ROOT_CONFIG else [])
    for path in paths:
        changed += rewrite(path)
    for line in changed:
        print(line)
    print(f"files_changed={len({c.split(':')[0] for c in changed})} lines_changed={len(changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

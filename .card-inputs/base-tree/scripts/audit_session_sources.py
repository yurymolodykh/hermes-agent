"""Read-only audit: every `sessions.source` in every live store, classified or not.

Prints one line per source (rows, stamped rows) and a final verdict: how many distinct
sources were found, how many of them the owner-scope policy classifies, and which ones it
does not. Reads with ``mode=ro``; writes nothing.
"""
from __future__ import annotations

import collections
import glob
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hermes_state_owner_scope import (  # noqa: E402
    HUMAN_SOURCES_NEVER_MACHINE, MACHINE_SOURCES, unclassified_sources,
)


def _stores() -> list[str]:
    root = os.path.expanduser("~/.hermes/state.db")
    files = [root] if os.path.exists(root) else []
    files += sorted(glob.glob(os.path.expanduser("~/.hermes/profiles/*/state.db")))
    return [f for f in files if os.path.exists(f) and os.path.getsize(f) > 0]


def main() -> int:
    agg: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for path in _stores():
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15)
            try:
                rows = con.execute(
                    "SELECT source, COUNT(*), COUNT(user_id) FROM sessions GROUP BY source"
                ).fetchall()
            finally:
                con.close()
        except sqlite3.Error as exc:  # a store without the schema (or unreadable) is skipped
            print(f"# skip {path}: {exc}")
            continue
        for source, count, stamped in rows:
            agg[str(source)][0] += count
            agg[str(source)][1] += stamped

    for source in sorted(agg, key=lambda s: -agg[s][0]):
        count, stamped = agg[source]
        print(f"{source:<14} rows={count:<7} stamped={stamped}")

    missing = unclassified_sources(agg)
    print(f"\ndistinct sources: {len(agg)}")
    print(f"machine: {list(MACHINE_SOURCES)}")
    print(f"human/never-machine: {list(HUMAN_SOURCES_NEVER_MACHINE)}")
    print(f"classified: {len(agg) - len(missing)}/{len(agg)}")
    if missing:
        print(f"UNCLASSIFIED: {missing}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Read-only probe: does the live kanban board have any fully-closed missions?

Runs ``gateway.kanban_mission_terminal`` in a SEPARATE process against the live board
(``HERMES_KANBAN_DB`` / ``<home>/kanban.db``) purely read-only (``PRAGMA query_only``). It never
writes a row, never claims, never wakes — it only *reports* what a closed mission would have
delivered, so the acceptance probe ("прогон модуля отдельным процессом на живой доске
(read-only) даёт непустой итог") can be run unattended and its output attached.

Usage:
    python3 scripts/kanban_mission_terminal_probe.py [--db PATH] [--json]

Exit code 0 when at least one fully-closed mission was found and non-empty output produced.
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Allow running as ``python3 scripts/kanban_mission_terminal_probe.py`` from the repo root: make
# the repo root importable so ``gateway``/``hermes_cli`` resolve regardless of CWD.
_SELF = Path(__file__).resolve()
_ROOT = _SELF.parent.parent  # <repo>/scripts -> <repo>
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=None, help="Board kanban.db path (default: HERMES_KANBAN_DB / <home>/kanban.db)")
    ap.add_argument("--json", action="store_true", help="Emit full JSON of every closed mission")
    args = ap.parse_args()

    from hermes_cli.kanban_db import kanban_db_path
    from gateway.kanban_mission_terminal import (
        DIGEST_HUMAN, artifacts_dir_path, connect_ro, collect_mission, render_mission,
    )

    db = Path(args.db) if args.db else kanban_db_path()
    if not db or not os.path.exists(str(db)):
        print(f"PROBE: no board db at {db}", file=sys.stderr)
        return 2

    artifacts_dir = artifacts_dir_path()
    roots = _find_mission_roots(str(db))
    closed = []
    for root in roots:
        conn = connect_ro(db)
        try:
            summary = collect_mission(conn, root)
            if summary["terminal"]:
                closed.append(summary)
        finally:
            conn.close()

    if args.json:
        print(json.dumps(closed, ensure_ascii=False, indent=2))
    else:
        for summary in closed:
            # The desktop ``local`` итог: human mode (compact report + full-digest file), the
            # acceptance probe mirrors exactly what the ``local`` channel would deliver.
            print(render_mission(summary, artifacts_path=artifacts_dir, digest=DIGEST_HUMAN))
            print("-" * 40)

    if args.json:
        print(f"PROBE: {len(roots)} mission root(s), {len(closed)} fully-closed.", file=sys.stderr)
    else:
        print(f"PROBE: mission roots={len(roots)} fully-closed={len(closed)} "
              f"cards={sum(len(c['cards']) for c in closed)} artifacts={sum(len(c['artifacts']) for c in closed)}")
    return 0 if closed else 1


def _find_mission_roots(db: str) -> list[str]:
    """Every card with no open ancestor — the candidate mission roots. Read-only."""
    from gateway.kanban_mission_terminal import connect_ro

    conn = connect_ro(db)
    try:
        ids = [r[0] for r in conn.execute("SELECT id FROM tasks")]
    finally:
        conn.close()
    from gateway.kanban_watchers_notifier import has_open_ancestor

    conn = connect_ro(db)
    try:
        return [tid for tid in ids if not has_open_ancestor(conn, tid)]
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

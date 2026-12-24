#!/usr/bin/env python3
"""One-time backfill: every open card reaches its person on BOTH channels.

t_e9e14f27. For each open card whose requester resolves to a person (or to a
concrete address), make sure the card carries:

* a ``local`` subscription for the setting chat — only when the card was born
  on the local channel and the subscription is missing (the origin binding is
  the address; nothing is invented for cards born elsewhere);
* a ``telegram`` subscription for the person's ACL-resolved address — a bare
  numeric stamp counts (the owner's bootstrap record predates ``tg:``).

Cards whose requester cannot be resolved at all (empty ``origin_user_id`` and a
``created_by`` label that names no person) are LISTED, never guessed.

The run is idempotent (subscriptions are upsert-by-key; a second run reports
zero new rows) and takes a consistent snapshot of the database first.

Usage:
    python scripts/kanban_backfill_person_channels.py [--db PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_cli import kanban_customer as kc
from hermes_cli import kanban_db_notify as kbn

OPEN_STATUSES_SQL = "status NOT IN ('done', 'archived')"


def _db_path(conn: sqlite3.Connection) -> Path:
    row = conn.execute("PRAGMA database_list").fetchone()
    return Path(row[2])


def _backup(db: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = db.with_name(f"{db.name}.bak-person-channels-{stamp}")
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def _sub_keys(conn: sqlite3.Connection, task_id: str) -> set[tuple[str, str]]:
    return {(str(s.get("platform") or ""), str(s.get("chat_id") or ""))
            for s in kbn.list_notify_subs(conn, task_id)}


def backfill(db_path: Path, *, dry_run: bool, journal: Optional[Path]) -> dict:
    report: dict = {"db": str(db_path), "dry_run": dry_run,
                    "cards_scanned": 0, "cards_changed": 0, "subs_added": 0,
                    "gaps_journalled": {}, "unresolved": [], "local_added": [],
                    "telegram_added": []}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT id, origin_user_id, origin_platform, origin_chat_id, created_by "
            f"FROM tasks WHERE {OPEN_STATUSES_SQL} ORDER BY id"
        ).fetchall()
        for row in rows:
            report["cards_scanned"] += 1
            task_id = row["id"]
            subject = (row["origin_user_id"] or "").strip() or (row["created_by"] or "").strip()
            person = kc.person_subject(subject) if subject else ""
            if not subject or not (person or kc.notify_targets(subject)):
                report["unresolved"].append({
                    "task_id": task_id,
                    "origin_user_id": row["origin_user_id"] or "",
                    "origin_platform": row["origin_platform"] or "",
                    "created_by": row["created_by"] or "",
                })
                continue
            before = _sub_keys(conn, task_id)
            if dry_run:
                # Report what WOULD be written without touching the database.
                if "local" not in {p for p, _ in before} and row["origin_platform"] == "local" \
                        and (row["origin_chat_id"] or "").strip():
                    report["local_added"].append(task_id)
                if person:  # ensure_person_channels writes telegram subs only for a registry person
                    for target in kc.notify_targets(subject):
                        if (target["platform"], target["chat_id"]) not in before:
                            report["telegram_added"].append(task_id)
                continue
            # The setting-chat subscription first: the origin binding IS the address.
            if "local" not in {p for p, _ in before} and row["origin_platform"] == "local" \
                    and (row["origin_chat_id"] or "").strip():
                kbn.add_notify_sub(
                    conn, task_id=task_id, platform="local",
                    chat_id=row["origin_chat_id"].strip(),
                    user_id=(row["origin_user_id"] or "").strip(),
                    notifier_profile=kc.notifier_profile_for(
                        "local", row["origin_user_id"] or "", row["origin_chat_id"].strip()),
                )
                report["local_added"].append(task_id)
            res = kbn.ensure_person_channels(conn, task_id=task_id, subject=subject, journal=journal)
            after = _sub_keys(conn, task_id)
            added = after - before
            if added:
                report["cards_changed"] += 1
                report["subs_added"] += len(added)
                for platform, chat in sorted(added):
                    (report["telegram_added"] if platform == "telegram" else report["local_added"]).append(task_id)
            for platform in res["missing"]:
                report["gaps_journalled"][platform] = report["gaps_journalled"].get(platform, 0) + 1
        if not dry_run:
            conn.commit()
    finally:
        conn.close()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=None, help="kanban.db path (default: the default board)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--journal", default=None,
                        help="gap journal path (default: <hermes home>/kanban/backfill-person-channels.jsonl)")
    args = parser.parse_args()

    if args.db:
        db = Path(args.db)
    else:
        from hermes_cli import kanban_db as kb
        db = kb.kanban_db_path()
    journal = Path(args.journal) if args.journal else None
    if journal is None and not args.dry_run:
        from hermes_constants import get_hermes_home
        journal = get_hermes_home() / "kanban" / "backfill-person-channels.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)

    backup_path = None if args.dry_run else _backup(db)
    report = backfill(db, dry_run=args.dry_run, journal=journal)
    report["backup"] = str(backup_path) if backup_path else None
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

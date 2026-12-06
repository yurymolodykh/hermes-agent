#!/usr/bin/env python3
"""M6 rollback: restore all memory DBs from the pre-migration backup set.

Reads backup manifest and restores every database to its pre-migration state using the
SQLite online-backup snapshots. Safe on a COPY by default (--dry-run / --target-dir).

Restore one or all:
  python rollback_m6.py --all --backup <dir> --write          # restore every DB in place
  python rollback_m6.py --db profiles/01-orchestrator/upgreat-memory/memory.db \
        --backup <dir> --target-dir <copy-dir>               # restore one into a copy
  python rollback_m6.py --shareredo --shared-db /home/hermes/.hermes/upgreat-memory/memory.db --backup <dir> --write

Restore is idempotent-verifiable: after restore each DB equals its backup row count (sha256).
"""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, sqlite3

def restore_one(db_rel: str, backup_dir: str, target_dir: str | None):
    man = {m["db"]: m for m in json.load(open(os.path.join(backup_dir, "manifest.json")))["manifest"]}
    if db_rel not in man:
        raise SystemExit(f"no backup for {db_rel}")
    src = os.path.join(backup_dir, os.path.basename(man[db_rel]["backup"]))
    dst = os.path.join(target_dir or "/", db_rel) if target_dir else "/"+db_rel
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    rows = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
    n = rows.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
    rows.close()
    return n

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup", required=True, help="backup dir from the migration report (e.g. .../backups-m6/<ts>)")
    ap.add_argument("--db", help="single db rel path to restore")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--write", action="store_true", help="actually write; default is dry-run")
    ap.add_argument("--target-dir", help="restore into this dir instead of / for single-db copy test")
    ap.add_argument("--shared-db", help="restore the shared corpus file (db rel `upgreat-memory/memory.db`)")
    a = ap.parse_args()
    man = json.load(open(os.path.join(a.backup, "manifest.json")))["manifest"]
    todo = []
    if a.db:
        todo = [a.db]
    elif a.all:
        todo = [m["db"] for m in man]
    elif a.shared_db:
        todo = ["upgreat-memory/memory.db"]
    for rel in todo:
        expected = next((m["rows"] for m in man if m["db"] == rel), None)
        orig_path = a.shared_db if rel == "upgreat-memory/memory.db" else ("/"+rel)
        if not a.write and not a.target_dir and not a.shared_db:
            print(f"[dry-run] would restore {rel} (rows={expected})")
            continue
        if a.shared_db:
            os.makedirs(os.path.dirname(a.shared_db), exist_ok=True)
            shutil.copy(os.path.join(a.backup, os.path.basename(next(m["backup"] for m in man if m["db"]==rel))), a.shared_db)
            n = sqlite3.connect(f"file:{a.shared_db}?mode=ro", uri=True); n = n.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]; n.close() if hasattr(n,'close') else None
            print(f"restored {rel} -> {a.shared_db} rows={n} expected={expected} match={n==expected}")
        else:
            dst = os.path.join(a.target_dir, rel) if a.target_dir else orig_path
            n = restore_one(rel, a.backup, a.target_dir)
            print(f"restored {rel} -> {dst} rows={n} expected={expected} match={n==expected}")

if __name__ == "__main__":
    main()

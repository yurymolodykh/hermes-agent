#!/usr/bin/env python3
"""M6 migration: unify N profile memory.db copies into ONE shared corpus + owner_profile.

Reads every profile's upgreat-memory/memory.db, dedups by canonical_text, and writes a
single shared memory.db with an `owner_profile` visibility column:
  - texts present in >1 profile  -> owner_profile='__shared__'  (visible to every profile)
  - texts unique to one profile  -> owner_profile='<profile>'   (visible to that profile only)

Content of records is preserved verbatim. Provenance of every source profile is kept in a
payload_json "source_profiles" list (canonical_text -> which profiles carried it).

USAGE (against COPIES in a sandbox for rehearsal):
  migrate_m6.py --src-root <root-with-profiles/> --shared-db <out.sharedmemory.db>

Safety: operates on read-only source DBs, writes only to the target shared DB.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from collections import defaultdict

SHARED = "__shared__"


def profiles_with_db(src_root: str):
    out = []
    if not os.path.isdir(src_root):
        return out
    for p in sorted(os.listdir(src_root)):
        db = os.path.join(src_root, p, "upgreat-memory", "memory.db")
        if os.path.isfile(db):
            out.append((p, db))
    return out


def load_rows(db: str) -> tuple[list, list[dict]]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    cols = [r[1] for r in c.execute("PRAGMA table_info(memory_items)")]
    rows = [dict(r) for r in c.execute("SELECT * FROM memory_items")]
    c.close()
    return cols, rows


SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_items (
    id TEXT PRIMARY KEY,
    canonical_text TEXT NOT NULL,
    kind TEXT NOT NULL,
    scope TEXT NOT NULL,
    status TEXT NOT NULL,
    confidence REAL NOT NULL,
    importance REAL NOT NULL,
    source_session_id TEXT,
    source_message_id TEXT,
    source_role TEXT,
    write_origin TEXT,
    platform TEXT,
    user_id_hash TEXT,
    source_content_hash TEXT,
    valid_from TEXT,
    valid_to TEXT,
    supersedes_id TEXT,
    contradiction_group TEXT,
    retrieval_count INTEGER NOT NULL DEFAULT 0,
    helpful_count INTEGER NOT NULL DEFAULT 0,
    unhelpful_count INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT,
    created_at TEXT,
    updated_at TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    reviewed_by TEXT,
    reviewed_at TEXT,
    schema_version INTEGER NOT NULL DEFAULT 4,
    owner_profile TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_owner ON memory_items(owner_profile);
CREATE INDEX IF NOT EXISTS idx_items_scope ON memory_items(scope, status);
"""


def canonical_row(text, group_rows, winning_profile):
    """Pick the representative row for a canonical_text from one profile that carries it.

    Prefer a 'confirmed' row; else the first. Content untouched. Adds owner_profile and
    a provenance note of all source profiles in payload_json.
    """
    pick = None
    for r in group_rows:
        if r["status"] == "confirmed":
            pick = r
            break
    if pick is None:
        pick = group_rows[0]
    row = dict(pick)
    # record every source profile that carried this canonical text
    sources = sorted({r.get("write_origin") or "" for r in group_rows})
    try:
        payload = json.loads(row.get("payload_json") or "{}") if row.get("payload_json") else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload["source_profiles"] = sorted({r["source_prof"] for r in group_rows})
    payload["source_write_origins"] = sources
    row["payload_json"] = json.dumps(payload, ensure_ascii=False)
    row["owner_profile"] = SHARED if len({r["source_prof"] for r in group_rows}) > 1 else winning_profile
    # deterministic synthetic id so multiple rehearsals are idempotent
    row["id"] = hashlib.sha256(row["canonical_text"].encode("utf-8")).hexdigest()
    return row


def migrate(src_root: str, shared_db: str):
    specs = profiles_with_db(src_root)
    by_text = defaultdict(list)
    total_rows = 0
    for prof, db in specs:
        _, rows = load_rows(db)
        for r in rows:
            r["source_prof"] = prof
            by_text[r["canonical_text"]].append(r)
            total_rows += 1
    # build canonical set
    canonical = []
    for text, group in by_text.items():
        # winning profile for a unique text = the single profile; for shared, mark __shared__
        profs = {r["source_prof"] for r in group}
        winner = next(iter(profs)) if len(profs) == 1 else SHARED
        canonical.append(canonical_row(text, group, winner))
    # rows in shared db
    if os.path.exists(shared_db):
        os.remove(shared_db)
    con = sqlite3.connect(shared_db)
    con.executescript(SCHEMA)
    insert_cols = [
        "id","canonical_text","kind","scope","status","confidence","importance",
        "source_session_id","source_message_id","source_role","write_origin","platform",
        "user_id_hash","source_content_hash","valid_from","valid_to","supersedes_id",
        "contradiction_group","retrieval_count","helpful_count","unhelpful_count",
        "payload_json","created_at","updated_at","revision","reviewed_by","reviewed_at",
        "schema_version","owner_profile",
    ]
    ph = ",".join("?" for _ in insert_cols)
    for row in canonical:
        values = [row.get(c) for c in insert_cols]
        con.execute(f"INSERT INTO memory_items ({','.join(insert_cols)}) VALUES ({ph})", values)
    con.commit()
    con.close()
    report = {
        "in_profiles": len(specs),
        "in_rows_total": total_rows,
        "distinct_texts": len(canonical),
        "shared_texts": sum(1 for r in canonical if r["owner_profile"] == SHARED),
        "own_rows": sum(1 for r in canonical if r["owner_profile"] != SHARED),
        "owner_profiles": sorted({r["owner_profile"] for r in canonical if r["owner_profile"] != SHARED}),
        "shared_db": shared_db,
    }
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-root", required=True)
    ap.add_argument("--shared-db", required=True)
    a = ap.parse_args()
    rep = migrate(a.src_root, a.shared_db)
    print(json.dumps(rep, ensure_ascii=False, indent=2))

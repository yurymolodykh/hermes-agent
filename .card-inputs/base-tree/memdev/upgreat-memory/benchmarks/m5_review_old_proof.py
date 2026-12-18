"""Standalone execution proof for M5 (pytest unavailable: no network + no pytest in env).
Exercises the real store.py / memory_operator.py code paths directly and asserts.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from store import MemoryStore, _SCHEMA_VERSION
from memory_operator import review_old

tmp = Path(tempfile.mkdtemp())
db = tmp / "memory.db"
store = MemoryStore(db)
old = datetime.now(UTC) - timedelta(days=40)

assert _SCHEMA_VERSION == 5, _SCHEMA_VERSION
assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 5
cols = {r[1] for r in store._conn.execute("PRAGMA table_info(memory_items)")}
assert {"invalid_at", "invalidated_by"} <= cols, cols
sql = store._conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_items'").fetchone()["sql"]
assert "invalidated" in sql
print("OK migration v5: invalid_at/invalidated_by columns + widened status CHECK")

# A core_import fact whose live source no longer matches -> provable staleness
src = tmp / "gateway.yaml"
src.write_text("host: 198.51.100.7\n", encoding="utf-8")
stale_id = store.add(
    "the gateway host is 192.0.2.10", kind="fact", scope="profile:p:user:u", status="confirmed",
    provenance={"source_session_id": "s0", "source_message_id": "", "source_role": "user", "write_origin": "core_import"},
    payload={"source_file": str(src), "source_locator": f"{src}#host", "source_file_sha256": "x" * 64},
).get("id")
with sqlite3.connect(str(db)) as c:
    c.execute("UPDATE memory_items SET updated_at=? WHERE id=?", (old.isoformat(), stale_id))

# A current environment fact (no counter-evidence) untouched 40 days
cur_id = store.add(
    "the host OS is Ubuntu 22.04", kind="environment", scope="profile:p:user:u", status="confirmed",
    provenance={"source_session_id": "s0", "source_message_id": "turn:1:sha256:" + "a" * 64, "source_role": "user", "write_origin": "memory_extended"},
).get("id")
with sqlite3.connect(str(db)) as c:
    c.execute("UPDATE memory_items SET updated_at=? WHERE id=?", (old.isoformat(), cur_id))

# A preference (owner) untouched 40 days -> manual, must not be invalidated
pref_id = store.add(
    "prefer concise answers", kind="preference", scope="profile:p:user:u", status="confirmed",
    provenance={"source_session_id": "s0", "source_message_id": "turn:1:sha256:" + "b" * 64, "source_role": "user", "write_origin": "memory_extended"},
).get("id")
with sqlite3.connect(str(db)) as c:
    c.execute("UPDATE memory_items SET updated_at=? WHERE id=?", (old.isoformat(), pref_id))

# A fresh fact (must NOT be selected)
fresh_id = store.add(
    "fresh fact today", kind="fact", scope="profile:p:user:u", status="confirmed",
    provenance={"source_session_id": "s0", "source_message_id": "turn:1:sha256:" + "c" * 64, "source_role": "user", "write_origin": "memory_extended"},
).get("id")

selected = store.review_old_records(min_days=14)
sel_ids = {r["id"] for r in selected}
assert stale_id in sel_ids and cur_id in sel_ids and pref_id in sel_ids, sel_ids
assert fresh_id not in sel_ids
print("OK review_old_records selects 3 old confirmed; fresh excluded; reviewed>0")

report = review_old(store, min_days=14, apply=True, reviewer="gardener:c1afda6c556d")
by_id = {r["id"]: r for r in report["records"]}
assert report["reviewed"] == 3, report["reviewed"]
dec_stale = by_id[stale_id]["decision"] == "stale" and by_id[stale_id]["status_after"] == "invalidated"
dec_cur = by_id[cur_id]["decision"] == "current" and by_id[cur_id]["status_after"] == "confirmed"
dec_pref = by_id[pref_id]["decision"] == "manual" and by_id[pref_id]["status_after"] == "confirmed"
assert dec_stale and dec_cur and dec_pref, by_id
# verify statuses actually landed in DB
assert store.get(str(stale_id))["status"] == "invalidated"
assert store.get(str(stale_id))["invalid_at"] and store.get(str(stale_id))["invalidated_by"] == "gardener:c1afda6c556d"
assert store.get(str(pref_id))["status"] == "confirmed"
assert store.get(str(cur_id))["importance"] > 0.5
assert store.get(str(cur_id))["revision"] >= 2
db_integrity = store._conn.execute("PRAGMA integrity_check").fetchone()[0]
print(json.dumps({
    "min_days": 14, "apply": True, "reviewed": report["reviewed"],
    "schema_version": 5, "integrity": db_integrity,
    "records": report["records"],
}, ensure_ascii=False, indent=2))
assert db_integrity == "ok"
print("\nALL CHECKS PASSED")

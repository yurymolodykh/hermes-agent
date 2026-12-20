"""Export→restore contract: every row written by add() must carry the current
schema_version, so export_jsonl → import_jsonl (operator restore) round-trips.

Regression for the defect where add() left ``schema_version`` to the baked-in
column DEFAULT (4) while import_jsonl requires ``_SCHEMA_VERSION`` (5): any row
added after the v5 migration made the whole export unimportable
("memory item has invalid status or schema version").
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from store import MemoryStore, _SCHEMA_VERSION

_PROV = {
    "source_session_id": "sess-1",
    "source_message_id": "turn:1:sha256:aaaa",
    "source_role": "user",
    "write_origin": "operator",
    "platform": "test",
}
_SCOPE = "profile:test:user:aaaa"


def _seed(store: MemoryStore) -> MemoryStore:
    store.add("Contract fact one.", kind="fact", scope=_SCOPE, provenance=_PROV)
    second = store.add("Contract fact two.", kind="fact", scope=_SCOPE, provenance=_PROV)
    store.confirm(second["id"], reviewer="tester")
    return store


def _versions(store: MemoryStore) -> list[int]:
    return [row["schema_version"] for row in
            store._conn.execute("SELECT schema_version FROM memory_items")]


def test_add_stamps_current_schema_version(tmp_path):
    """Rows written by add() carry the current schema version, not the column default."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        versions = _versions(store)
        assert versions, "seed wrote no rows"
        assert all(v == _SCHEMA_VERSION for v in versions), versions
    finally:
        store.close()


def test_export_import_roundtrip_after_add(tmp_path):
    """export_jsonl → import_jsonl into an empty store succeeds on add()-written rows."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        exp = store.export_jsonl(tmp_path / "export.jsonl")
        assert exp["count"] == 2
    finally:
        store.close()
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
        assert imp["imported"] == 2
        assert target._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        target.close()


def test_migration_repairs_legacy_v4_rows(tmp_path):
    """Reopening a store re-stamps rows left at the stale column default (4),
    so a DB carrying pre-fix rows is still exportable and restorable."""
    path = tmp_path / "src.db"
    store = _seed(MemoryStore(path))
    store._conn.execute("UPDATE memory_items SET schema_version=4")
    store._conn.commit()
    store.close()

    reopened = MemoryStore(path)
    try:
        assert set(_versions(reopened)) == {_SCHEMA_VERSION}
        exp = reopened.export_jsonl(tmp_path / "export2.jsonl")
        target = MemoryStore(tmp_path / "restored2.db")
        try:
            imp = target.import_jsonl(tmp_path / "export2.jsonl", expected_sha256=exp["sha256"])
            assert imp["imported"] == 2
        finally:
            target.close()
    finally:
        reopened.close()

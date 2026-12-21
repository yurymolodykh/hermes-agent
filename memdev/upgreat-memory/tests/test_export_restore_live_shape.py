"""Export→restore contract for live-DB shapes found on the host (t_e8b1b7fe).

Two blockers made a real memory.db unrestorable even after the schema_version fix:

1. ``record_recall_abstained`` journals ``recall_abstained`` audit events under the
   ``__abstained__`` sentinel, which has no memory_items row; older writer variants
   also left audit events for items that were later purged/rescoped. The audit log
   is an append-only journal without an FK: orphan references (sentinel included)
   restore and are reported via ``audits_orphaned`` instead of rejecting the export.

2. A live DB carried a legacy ``owner_profile`` column written by an abandoned
   host-local provider variant (no source in this repo). ``SELECT *`` export leaked
   it into the JSONL and import's exact-field check rejected it. The canonical schema
   is the code's: export emits only ``_MEMORY_ITEM_COLUMNS``; import requires those
   fields and ignores extras, so legacy-shaped DBs and legacy exports both restore.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from store import _ABSTAINED_ID, _MEMORY_ITEM_COLUMNS, _SCHEMA_VERSION, MemoryStore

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


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _rewrite(path: Path, records: list[dict]) -> str:
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
    path.write_text(data, encoding="utf-8", newline="\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_fresh_schema_matches_canonical_columns(tmp_path):
    """The store's own schema is exactly the canonical export column set."""
    store = MemoryStore(tmp_path / "src.db")
    try:
        columns = [r[1] for r in store._conn.execute("PRAGMA table_info(memory_items)")]
        assert set(columns) == set(_MEMORY_ITEM_COLUMNS)
    finally:
        store.close()


def test_abstained_audit_events_roundtrip(tmp_path):
    """recall_abstained events under the __abstained__ sentinel export and import."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store.record_recall_abstained(best_score=0.1, mode="prefetch")
        store.record_recall_abstained(best_score=0.2, mode="prefetch", actor="operator")
        exp = store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
        assert imp["imported"] == 2
        assert imp["audits_imported"] == exp["audit_count"]
        sentinels = target._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE memory_id=?", (_ABSTAINED_ID,)
        ).fetchone()[0]
        assert sentinels == 2
        assert target._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        target.close()


def test_orphan_audit_reference_is_preserved_and_reported(tmp_path):
    """Audit events for items that no longer exist (purge/rescope relics) restore
    and are reported via audits_orphaned; the sentinel is not counted as orphan."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store.record_recall_abstained(best_score=0.1, mode="prefetch")
        exp = store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    records = _records(tmp_path / "export.jsonl")
    records.append({"type": "audit_event", "data": {
        "memory_id": "ghost-id", "event": "recalled", "actor": "tester",
        "reason": None, "details_json": "{}", "at": "2026-12-21T00:00:00+00:00",
    }})
    sha = _rewrite(tmp_path / "export.jsonl", records)
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=sha)
        assert imp["audits_orphaned"] == 1
        assert imp["audits_imported"] == exp["audit_count"] + 1
        assert target._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE memory_id='ghost-id'").fetchone()[0] == 1
        assert target._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE memory_id=?", (_ABSTAINED_ID,)).fetchone()[0] == 1
    finally:
        target.close()


def test_audit_event_without_memory_id_rejected(tmp_path):
    """An audit event with an empty memory_id is corrupt, not an orphan."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    records = _records(tmp_path / "export.jsonl")
    records.append({"type": "audit_event", "data": {
        "memory_id": "", "event": "recalled", "actor": "tester",
        "reason": None, "details_json": "{}", "at": "2026-12-21T00:00:00+00:00",
    }})
    sha = _rewrite(tmp_path / "export.jsonl", records)
    target = MemoryStore(tmp_path / "restored.db")
    try:
        import pytest

        with pytest.raises(ValueError, match="audit event requires memory_id"):
            target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=sha)
    finally:
        target.close()


def test_legacy_valid_to_inversion_repaired_on_open(tmp_path):
    """A row with valid_to <= valid_from (legacy second-precision artifact) is
    clamped to valid_from + 1µs on open and journaled, so the export restores."""
    path = tmp_path / "src.db"
    store = _seed(MemoryStore(path))
    row = store.add("Expiring fact.", kind="fact", scope=_SCOPE, provenance=_PROV)
    store._conn.execute(
        "UPDATE memory_items SET valid_to=substr(valid_from,1,19)||'+00:00' WHERE id=?",
        (row["id"],),
    )
    store._conn.commit()
    store.close()

    reopened = MemoryStore(path)
    try:
        fixed = reopened._conn.execute(
            "SELECT valid_from, valid_to FROM memory_items WHERE id=?", (row["id"],)
        ).fetchone()
        start = MemoryStore.parse_timestamp(fixed["valid_from"], field="valid_from")
        end = MemoryStore.parse_timestamp(fixed["valid_to"], field="valid_to")
        assert end > start
        assert (end - start).total_seconds() < 0.001
        assert reopened._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE memory_id=? AND event='repaired'",
            (row["id"],),
        ).fetchone()[0] == 1
        exp = reopened.export_jsonl(tmp_path / "export.jsonl")
        target = MemoryStore(tmp_path / "restored.db")
        try:
            imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
            assert imp["imported"] == 3
        finally:
            target.close()
    finally:
        reopened.close()


def test_dangling_supersession_restores_and_is_reported(tmp_path):
    """A superseded row whose replacement was purged (dangling supersedes_id)
    restores and is counted via supersessions_dangling."""
    path = tmp_path / "src.db"
    store = MemoryStore(path)
    try:
        old = store.add("Old fact.", kind="fact", scope=_SCOPE, status="confirmed", provenance=_PROV)
        new = store.add("New fact.", kind="fact", scope=_SCOPE, status="confirmed", provenance=_PROV)
        store.supersede(old["id"], new["id"], reason="replaced", actor="tester")
        store._conn.execute("DELETE FROM memory_items WHERE id=?", (new["id"],))
        store._conn.commit()
        exp = store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
        assert imp["imported"] == 1
        assert imp["supersessions_dangling"] == 1
    finally:
        target.close()


def test_nonutc_timestamps_normalized_on_open(tmp_path):
    """Rows written with a non-UTC offset (host-local variant artifact) are
    normalized to UTC on open so the export restores."""
    path = tmp_path / "src.db"
    store = _seed(MemoryStore(path))
    store._conn.execute(
        "UPDATE memory_items SET updated_at='2026-12-05T17:38:45.301889+03:00'"
    )
    store._conn.commit()
    store.close()

    reopened = MemoryStore(path)
    try:
        values = {row[0] for row in reopened._conn.execute(
            "SELECT updated_at FROM memory_items")}
        assert values == {"2026-12-05T14:38:45.301889+00:00"}
        exp = reopened.export_jsonl(tmp_path / "export.jsonl")
        target = MemoryStore(tmp_path / "restored.db")
        try:
            imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
            assert imp["imported"] == 2
        finally:
            target.close()
    finally:
        reopened.close()


def test_supersession_chain_and_invalidation_restore(tmp_path):
    """A superseded row whose target was later invalidated or re-superseded
    (legitimate status evolution) restores; the target status is historical."""
    path = tmp_path / "src.db"
    store = MemoryStore(path)
    try:
        a = store.add("Fact A.", kind="fact", scope=_SCOPE, status="confirmed", provenance=_PROV)
        b = store.add("Fact B.", kind="fact", scope=_SCOPE, status="confirmed", provenance=_PROV)
        d = store.add("Fact D.", kind="fact", scope=_SCOPE, status="confirmed", provenance=_PROV)
        store.supersede(a["id"], b["id"], reason="replaced", actor="tester")
        store.supersede(b["id"], d["id"], reason="replaced again", actor="tester")
        store.invalidate(d["id"], reviewer="tester", reason="wrong", locator="turn:9:sha256:bbbb")
        exp = store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
        assert imp["imported"] == 3
        assert imp["supersessions_dangling"] == 0
    finally:
        target.close()


def test_legacy_extra_column_export_is_canonical(tmp_path):
    """A DB carrying a legacy extra column exports only canonical fields."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store._conn.execute("ALTER TABLE memory_items ADD COLUMN owner_profile TEXT")
        store._conn.execute("UPDATE memory_items SET owner_profile='01-orchestrator'")
        store._conn.commit()
        exp = store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    items = [r["data"] for r in _records(tmp_path / "export.jsonl") if r["type"] == "memory_item"]
    assert len(items) == exp["count"] == 2
    for row in items:
        assert set(row) == set(_MEMORY_ITEM_COLUMNS), "export leaked non-canonical fields"
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=exp["sha256"])
        assert imp["imported"] == 2
    finally:
        target.close()


def test_legacy_export_with_extra_field_imports(tmp_path):
    """An export written by the old SELECT * code (extra owner_profile field) restores."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    records = _records(tmp_path / "export.jsonl")
    for record in records:
        if record["type"] == "memory_item":
            record["data"]["owner_profile"] = "__shared__"
    sha = _rewrite(tmp_path / "export.jsonl", records)
    target = MemoryStore(tmp_path / "restored.db")
    try:
        imp = target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=sha)
        assert imp["imported"] == 2
        texts = {row[0] for row in target._conn.execute("SELECT canonical_text FROM memory_items")}
        assert texts == {"Contract fact one.", "Contract fact two."}
    finally:
        target.close()


def test_import_still_rejects_missing_canonical_field(tmp_path):
    """Tolerance for extra fields must not weaken the missing-field rejection."""
    store = _seed(MemoryStore(tmp_path / "src.db"))
    try:
        store.export_jsonl(tmp_path / "export.jsonl")
    finally:
        store.close()
    records = _records(tmp_path / "export.jsonl")
    for record in records:
        if record["type"] == "memory_item":
            record["data"].pop("confidence")
    sha = _rewrite(tmp_path / "export.jsonl", records)
    target = MemoryStore(tmp_path / "restored.db")
    try:
        import pytest

        with pytest.raises(ValueError, match="unexpected or missing fields"):
            target.import_jsonl(tmp_path / "export.jsonl", expected_sha256=sha)
    finally:
        target.close()

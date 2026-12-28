"""E3: миграция памяти v5→v6 — раздельный last_recalled_at, селектор ревизии, ротация журнала.

Тесты работают только во временных каталогах; прод-код читается как v5-эталон
(загрузка модуля из /home/hermes/.hermes/plugins/upgreat-memory), v6 — из e3/plugin.
"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

PROD_PLUGIN = Path("/home/hermes/.hermes/plugins/upgreat-memory")
V6_PLUGIN = Path(__file__).resolve().parents[1] / "plugin"


def _load(name: str, directory: Path):
    sys.path.insert(0, str(directory))
    try:
        spec = importlib.util.spec_from_file_location(name, directory / "store.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(directory))


v5 = _load("store_v5", PROD_PLUGIN)
v6 = _load("store_v6", V6_PLUGIN)

PROV = {"source_session_id": "t-e3", "source_message_id": "m-e3",
        "source_role": "user", "write_origin": "operator"}


def _iso(dt: datetime) -> str:
    return dt.isoformat()


@pytest.fixture()
def v5_db(tmp_path):
    """v5-база: запись, подтверждение, recall (в v5 он портит updated_at), абстиненция,
    старые volatile/статусные события в журнале (вставлены прямым SQL)."""
    db = tmp_path / "v5.db"
    s = v5.MemoryStore(db)
    a = s.add("Факт A для миграции", scope="e3:test", provenance=PROV)
    b = s.add("Факт B без recall", scope="e3:test", provenance=PROV)
    s.confirm(a["id"], reviewer="tester")
    s.confirm(b["id"], reviewer="tester")
    s.record_retrieval([a["id"]], mode="hybrid", scores={a["id"]: 0.9})
    s.record_recall_abstained(best_score=0.0, mode="hybrid")
    old = _iso(datetime.now(UTC) - timedelta(days=30))
    with s._conn:
        # старые volatile-события (будут свёрнуты ротацией)
        for _ in range(3):
            s._conn.execute(
                "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,'{}')",
                (a["id"], "recalled", "prefetch", "old recall", old))
        # старое статусное событие (ротация обязана сохранить)
        s._conn.execute(
            "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,'{}')",
            (b["id"], "confirmed", "tester", "old status event", old))
    snap = {
        "a_updated_at": s.get(a["id"])["updated_at"],
        "a_retrieval_count": s.get(a["id"])["retrieval_count"],
        "user_version": s._conn.execute("PRAGMA user_version").fetchone()[0],
    }
    s.close()
    return db, a["id"], b["id"], snap


def test_v5_baseline_is_v5(v5_db):
    db, _, _, snap = v5_db
    assert snap["user_version"] == 5
    assert v5._SCHEMA_VERSION == 5
    assert v6._SCHEMA_VERSION == 6


def test_migration_backfills_last_recalled_at_without_touching_updated_at(tmp_path, v5_db):
    db, a_id, b_id, snap = v5_db
    s = v6.MemoryStore(db)
    try:
        assert s._conn.execute("PRAGMA user_version").fetchone()[0] == 6
        assert s._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert s._conn.execute("SELECT COUNT(*) FROM memory_items WHERE schema_version<>6").fetchone()[0] == 0
        a, b = s.get(a_id), s.get(b_id)
        # updated_at не изменился миграцией
        assert a["updated_at"] == snap["a_updated_at"]
        # last_recalled_at восстановлен из журнала recalled
        assert a["last_recalled_at"] is not None
        # у never-recalled записи NULL
        assert b["last_recalled_at"] is None
        # колонка есть в схеме
        cols = {r[1] for r in s._conn.execute("PRAGMA table_info(memory_items)")}
        assert "last_recalled_at" in cols
        assert {"day", "event", "memory_id", "count"} <= {
            r[1] for r in s._conn.execute("PRAGMA table_info(audit_rollup)")}
    finally:
        s.close()


def test_record_retrieval_does_not_touch_updated_at(tmp_path):
    db = tmp_path / "v6.db"
    s = v6.MemoryStore(db)
    try:
        item = s.add("Факт про recall-телеметрию", scope="e3:test", provenance=PROV)
        s.confirm(item["id"], reviewer="tester")
        before = s.get(item["id"])
        s.record_retrieval([item["id"]], mode="hybrid", scores={item["id"]: 0.8})
        after = s.get(item["id"])
        assert after["updated_at"] == before["updated_at"], "recall не должен менять updated_at"
        assert after["last_recalled_at"] is not None
        assert after["retrieval_count"] == before["retrieval_count"] + 1
        events = [e["event"] for e in s.audit_events(item["id"])]
        assert "recalled" in events
    finally:
        s.close()


def test_revision_selector_uses_reviewed_at(tmp_path):
    db = tmp_path / "v6.db"
    s = v6.MemoryStore(db)
    try:
        old = _iso(datetime.now(UTC) - timedelta(days=30))
        fresh = _iso(datetime.now(UTC))
        # A: никогда не ревьюился, updated_at старый → в очереди
        a = s.add("Факт A без ревизии", scope="e3:test", status="confirmed", provenance=PROV)
        # B: давно не ревьюился, но updated_at свежий (recall-шум v5) → в очереди (фикс E3)
        b = s.add("Факт B свежий updated_at", scope="e3:test", status="confirmed", provenance=PROV)
        # C: недавно ревьюился → вне очереди
        c = s.add("Факт C свежая ревизия", scope="e3:test", status="confirmed", provenance=PROV)
        with s._conn:
            s._conn.execute("UPDATE memory_items SET updated_at=? WHERE id=?", (old, a["id"]))
            s._conn.execute("UPDATE memory_items SET reviewed_at=?, updated_at=? WHERE id=?", (old, fresh, b["id"]))
            s._conn.execute("UPDATE memory_items SET reviewed_at=? WHERE id=?", (fresh, c["id"]))
        ids = {row["id"] for row in s.review_old_records(min_days=14)}
        assert a["id"] in ids
        assert b["id"] in ids, "селектор по reviewed_at обязан вернуть запись со свежим updated_at"
        assert c["id"] not in ids
    finally:
        s.close()


def test_rotation_keeps_status_events_and_is_idempotent(tmp_path):
    db = tmp_path / "v6.db"
    s = v6.MemoryStore(db)
    try:
        item = s.add("Факт под ротацию", scope="e3:test", provenance=PROV)
        s.confirm(item["id"], reviewer="tester")
        old = _iso(datetime.now(UTC) - timedelta(days=30))
        recent = _iso(datetime.now(UTC) - timedelta(days=1))
        with s._conn:
            for _ in range(4):
                s._conn.execute(
                    "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,'{}')",
                    (item["id"], "recalled", "prefetch", "old", old))
            s._conn.execute(
                "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,'{}')",
                (item["id"], "recalled", "prefetch", "recent", recent))
            s._conn.execute(
                "INSERT INTO audit_log(memory_id,event,actor,reason,at,details_json) VALUES(?,?,?,?,?,'{}')",
                (item["id"], "invalidated", "tester", "old status kept", old))
        before = s._conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        res = s.rotate_audit_log(retention_days=7)
        assert res["deleted"] == 4
        assert res["audit_after"] == before - 4 + 1  # +1 событие audit_rotated
        # статусные события целы
        kept = s._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE event='invalidated'").fetchone()[0]
        assert kept == 1
        # свежие volatile целы
        fresh_kept = s._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE event='recalled'").fetchone()[0]
        assert fresh_kept == 1
        # свёртка в rollup
        roll = s._conn.execute(
            "SELECT day, count FROM audit_rollup WHERE event='recalled' AND memory_id=?",
            (item["id"],)).fetchall()
        assert sum(r["count"] for r in roll) == 4
        # событие ротации в журнале
        rot = s._conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE event='audit_rotated'").fetchone()[0]
        assert rot == 1
        # идемпотентность
        res2 = s.rotate_audit_log(retention_days=7)
        assert res2["deleted"] == 0
    finally:
        s.close()


def test_export_import_v6_roundtrip_with_rollup(tmp_path, v5_db):
    db, _, _, _ = v5_db
    s = v6.MemoryStore(db)
    try:
        s.rotate_audit_log(retention_days=7)
        exp = s.export_jsonl(tmp_path / "exp.jsonl")
        assert exp["rollup_count"] >= 1
        tgt = v6.MemoryStore(str(tmp_path / "target.db"))
        try:
            rep = tgt.import_jsonl(exp["path"], expected_sha256=exp["sha256"])
            assert rep["imported"] == 2
            assert rep["rollups_imported"] == exp["rollup_count"]
            assert tgt._conn.execute("PRAGMA user_version").fetchone()[0] == 6
            assert tgt._conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE memory_id='__abstained__'").fetchone()[0] >= 1
            assert tgt._conn.execute("SELECT SUM(count) FROM audit_rollup").fetchone()[0] == \
                s._conn.execute("SELECT SUM(count) FROM audit_rollup").fetchone()[0]
        finally:
            tgt.close()
    finally:
        s.close()


def test_v5_export_rejected_by_v6_import(tmp_path, v5_db):
    """Даунгрейд-защита: v5-экспорт не принимается v6-импортом (явный schema gate)."""
    db, _, _, _ = v5_db
    s5 = v5.MemoryStore(db)
    exp = s5.export_jsonl(tmp_path / "v5exp.jsonl")
    s5.close()
    tgt = v6.MemoryStore(str(tmp_path / "target.db"))
    try:
        with pytest.raises(ValueError):
            tgt.import_jsonl(exp["path"], expected_sha256=exp["sha256"])
    finally:
        tgt.close()

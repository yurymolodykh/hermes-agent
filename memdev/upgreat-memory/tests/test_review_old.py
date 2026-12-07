"""Biweekly semantic review of old facts (M5): selection of 14+ day untouched
confirmed records, the per-record decision with a live-source locator, and the
verdict application (invalidate stale / mark_current current / manual for owner
preference+convention). No TTL-by-time: staleness is decided by evidence, not age.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from store import MemoryStore, _SCHEMA_VERSION


def _fresh_store(tmp_path):
    db = Path(tmp_path) / "memory.db"
    return MemoryStore(db)


def _confirm(store, text, *, kind="fact", scope="profile:t:user:u", updated_at=None,
             write_origin="memory_extended", source_message_id="turn:1:sha256:" + "a" * 64,
             payload=None, contradiction_group=None):
    row = store.add(
        text, kind=kind, scope=scope, status="confirmed", importance=0.5,
        provenance={"source_session_id": "s-0", "source_message_id": source_message_id,
                    "source_role": "user", "write_origin": write_origin},
        payload=payload,
    )
    if contradiction_group:
        store._conn.execute(
            "UPDATE memory_items SET contradiction_group=?, updated_at=? WHERE id=?",
            (contradiction_group, updated_at or (datetime.now(UTC) - timedelta(days=30)).isoformat(), row["id"]),
        )
    elif updated_at:
        store._conn.execute(
            "UPDATE memory_items SET updated_at=? WHERE id=?", (updated_at, row["id"])
        )
    return row["id"]


def test_migration_v5_has_invalidation_columns_and_status(tmp_path):
    store = _fresh_store(tmp_path)
    assert _SCHEMA_VERSION == 5
    cols = {r[1] for r in store._conn.execute("PRAGMA table_info(memory_items)")}
    assert {"invalidated_by", "invalid_at"} <= cols
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 5
    # the CHECK now allows 'invalidated'
    sql = store._conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_items'"
    ).fetchone()["sql"]
    assert "invalidated" in sql


def test_invalidate_sets_status_invalid_at_by_and_journal(tmp_path):
    store = _fresh_store(tmp_path)
    mid = _confirm(store, "the old Windows host was used for X")
    with sqlite3.connect(str(store.path)) as c:
        c.execute(
            "UPDATE memory_items SET updated_at=? WHERE id=?",
            ((datetime.now(UTC) - timedelta(days=40)).isoformat(), mid),
        )
    out = store.invalidate(mid, reviewer="gardener:c1afda6c556d", reason="source gone", locator="/tmp/gone.txt")
    assert out["status"] == "invalidated"
    assert out["invalid_at"]
    assert out["invalidated_by"] == "gardener:c1afda6c556d"
    ev = store._conn.execute("SELECT event,reason,actor FROM audit_log WHERE memory_id=?", (mid,)).fetchall()
    assert any(e["event"] == "invalidated" for e in ev)


def test_mark_current_bumps_importance_and_revision(tmp_path):
    store = _fresh_store(tmp_path)
    mid = _confirm(store, "the host OS is Ubuntu 22.04", updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat())
    out = store.mark_current(mid, reviewer="gardener:c1afda6c556d", reason="verified")
    assert out["importance"] > 0.5
    assert out["revision"] >= 2


def test_review_old_selects_only_old_confirmed(tmp_path):
    store = _fresh_store(tmp_path)
    old = _confirm(store, "old untouched fact", updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat())
    fresh = _confirm(store, "fresh fact", updated_at=datetime.now(UTC).isoformat())
    rows = store.review_old_records(min_days=14)
    ids = {r["id"] for r in rows}
    assert old in ids
    assert fresh not in ids


def test_review_old_manual_for_preference_convention_even_apply(tmp_path):
    # Owner preference/convention must not be auto-invalidated: --apply leaves status confirmed.
    from memory_operator import review_old
    store = _fresh_store(tmp_path)
    mid = _confirm(store, "prefer concise answers", kind="preference", updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat())
    res = review_old(store, min_days=14, apply=True, reviewer="gardener:c1afda6c556d")
    assert res["reviewed"] == 1
    rec = res["records"][0]
    assert rec["decision"] == "manual"
    assert store.get(mid)["status"] == "confirmed"  # not invalidated


def test_review_old_stale_when_core_import_source_gone(tmp_path):
    from memory_operator import review_old
    store = _fresh_store(tmp_path)
    source = Path(tmp_path) / "profile-global.jsonl"
    source.write_text("{\"fact\": \"the OLD host value is 192.0.2.10\"}\n", encoding="utf-8")
    mid = _confirm(
        store,
        "the OLD host value is 192.0.2.10",
        write_origin="core_import",
        source_message_id="",
        payload={"source_file": str(source), "source_locator": f"{source}#host",
                 "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        updated_at=(datetime.now(UTC) - timedelta(days=40)).isoformat(),
    )
    # simulate the live source changing, detaching the fact from its basis
    source.write_text("{\"fact\": \"the NEW host value is 198.51.100.7\"}\n", encoding="utf-8")
    res = review_old(store, min_days=14, apply=True, reviewer="gardener:c1afda6c556d")
    rec = next(r for r in res["records"] if r["id"] == mid)
    assert rec["decision"] == "stale"
    assert rec["status_after"] == "invalidated"
    assert store.get(mid)["status"] == "invalidated"


def test_review_old_current_when_source_still_matches(tmp_path):
    from memory_operator import review_old
    store = _fresh_store(tmp_path)
    source = Path(tmp_path) / "live.jsonl"
    source.write_text("the host OS is Ubuntu 22.04\n", encoding="utf-8")
    mid = _confirm(
        store,
        "the host OS is Ubuntu 22.04",
        write_origin="core_import",
        source_message_id="",
        payload={"source_file": str(source), "source_locator": f"{source}#os",
                 "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat(),
    )
    res = review_old(store, min_days=14, apply=True, reviewer="gardener:c1afda6c556d")
    rec = next(r for r in res["records"] if r["id"] == mid)
    assert rec["decision"] == "current"
    with sqlite3.connect(str(store.path)) as c:
        status = c.execute("SELECT status FROM memory_items WHERE id=?", (mid,)).fetchone()[0]
    assert status == "confirmed"

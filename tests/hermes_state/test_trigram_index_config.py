"""sessions.trigram_index=false drops the optional trigram FTS family and keeps search alive.

The trigram index is ~1.5x the base FTS index on disk and is updated on every message write.
Operators may disable it (state.db slimming); CJK/substring search then falls back to the LIKE
scan — the same degraded path as a missing trigram tokenizer. Re-enabling recreates the family
on the next open.
"""
import sqlite3

import pytest

from hermes_state import SessionDB


def _tri_objects(db):
    con = sqlite3.connect(db.db_path)
    try:
        return [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'messages_fts_trigram%'")]
    finally:
        con.close()


@pytest.fixture()
def trigram_config(tmp_path, monkeypatch):
    """Point load_config at a switchable sessions.trigram_index for one SessionDB open."""
    import hermes_state_fts as fts

    def set_enabled(on):
        monkeypatch.setattr(fts, "_TRIGRAM_INDEX_CFG", on)

    return set_enabled


def test_disabled_config_drops_existing_index_and_search_still_works(tmp_path, trigram_config):
    db = SessionDB(tmp_path / "state.db")
    assert "messages_fts_trigram" in _tri_objects(db)  # default: created
    db.create_session("s1", source="cli")
    db.append_message("s1", role="user", content="триграммный индекс выключают ради экономии места")
    trigram_config(False)
    db2 = SessionDB(tmp_path / "state.db")
    assert _tri_objects(db2) == []
    assert db2._trigram_available is False
    rows = db2.search_messages("триграммный индекс", limit=5)
    assert any("триграммный" in (r.get("snippet") or r.get("content") or "") for r in rows)


def test_reenabled_config_recreates_index(tmp_path, trigram_config):
    trigram_config(False)
    db = SessionDB(tmp_path / "state.db")
    assert _tri_objects(db) == []
    trigram_config(True)
    db2 = SessionDB(tmp_path / "state.db")
    assert "messages_fts_trigram" in _tri_objects(db2)

"""Retention archive: >60-day messages move to a sidecar store and restore byte-identically.

Contract (owner policy 2026-12-08): conversation history is kept at most 60 days in the
working store, but old rows are never destroyed — they go to a per-profile archive that one
command restores, and search answers over the archive while marking results as archival.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from hermes_state import SessionDB
from hermes_state_archive import RETENTION_DAYS_DEFAULT, _canonical_row_sha256


@pytest.fixture()
def store(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s1", source="cli")
    now = time.time()
    rows = [
        # (role, content, age_days)
        ("user", "fresh message about apples", 1),
        ("assistant", "fresh answer about apples", 1),
        ("user", "ancient note about bananas", 61),
        ("assistant", "ancient reply about bananas", 75),
        ("tool", "ancient tool output pears", 90),
    ]
    with db._lock:
        for role, content, age in rows:
            db._conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
                ("s1", role, content, now - age * 86400),
            )
        db._conn.commit()
    return db, now


def _rows(db) -> dict[int, dict]:
    cols = [r[1] for r in db._conn.execute("PRAGMA table_info(messages)").fetchall()]
    out = {}
    for r in db._conn.execute(f"SELECT {', '.join(cols)} FROM messages ORDER BY id").fetchall():
        out[r[0]] = dict(zip(cols, r))
    return out


def test_archive_moves_old_rows_and_shrinks(store):
    db, _now = store
    before = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    dry = db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400, dry_run=True)
    assert dry["candidates"] == 3
    assert dry["archived"] == 0
    rep = db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    assert rep["archived"] == 3
    after = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    assert after == before - 3
    # the two most recent rows survive; the three ancient ones are gone from the live table
    left = db._conn.execute("SELECT content FROM messages ORDER BY id").fetchall()
    assert all("ancient" not in c[0] for c in left)
    assert len(left) == 2
    st = db.archive_status()
    assert st["exists"] and st["archived_messages"] == 3
    assert st["periods"] and st["journal"][0]["action"] == "archive"


def test_restore_is_byte_identical(store):
    db, _now = store
    pre = {mid: _canonical_row_sha256(row) for mid, row in _rows(db).items()
           if "ancient" in (row["content"] or "")}
    assert len(pre) == 3
    db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    assert not any("ancient" in (r["content"] or "") for r in _rows(db).values())
    rr = db.restore_archive_messages(all_periods=True)
    assert rr["ok"] and rr["restored"] == 3
    restored = _rows(db)
    for mid, sha in pre.items():
        assert mid in restored
        assert _canonical_row_sha256(restored[mid]) == sha
    assert db.archive_status()["archived_messages"] == 0


def test_archive_search_marks_results_archival(store):
    db, _now = store
    db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    res = db.search_archive_messages("bananas")
    assert res["archived"] is True
    assert res["results"], "archive search found nothing"
    for r in res["results"]:
        assert r["archived"] is True
        assert r["archive_path"].endswith("archive.db")
    # an archived-only term must not surface from the live store
    assert db.search_messages("bananas") == []


def test_archive_is_not_empty_when_nothing_old(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s", source="cli")
    with db._lock:
        db._conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
            ("s", "user", "recent", time.time()),
        )
        db._conn.commit()
    rep = db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    assert rep["archived"] == 0
    # no archive store is created for an empty pass
    assert not db.archive_status()["exists"]


def test_restore_recreates_pruned_parent_session(store):
    """Messages are archived at 60 days, sessions pruned at 90: a rollback must still work."""
    db, _now = store
    db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    # prune the whole session the way the store does: its messages go first, then the row
    with db._lock:
        db._conn.execute("PRAGMA foreign_keys=ON")
        db._conn.execute("DELETE FROM messages WHERE session_id = 's1'")
        db._conn.execute("DELETE FROM sessions WHERE id = 's1'")
        db._conn.commit()
    assert db._conn.execute("SELECT 1 FROM sessions WHERE id='s1'").fetchone() is None
    rr = db.restore_archive_messages(all_periods=True)
    assert rr["ok"] and rr["restored"] == 3
    assert db._conn.execute("SELECT 1 FROM sessions WHERE id='s1'").fetchone() is not None


def test_restore_of_two_pruned_sessions_sharing_a_title_placeholder(tmp_path):
    """Two pruned sessions must BOTH come back (defect t_8b3c7682).

    `sessions.title` sits under a partial UNIQUE index (idx_sessions_title_unique), so two LIVE
    sessions can never share a title. But when retention prunes both session rows, the restore
    placeholder for each used a fixed label, so the second placeholder was silently swallowed by
    INSERT OR IGNORE -> its session row never existed -> the restore died with
    `FOREIGN KEY constraint failed`. Each placeholder now embeds its own session_id, so both
    distinct sessions restore in a row.
    """
    db = SessionDB(db_path=tmp_path / "state.db")
    now = time.time()
    for sid, title in (("sv1", "Plan Review Alpha"), ("sv2", "Plan Review Beta")):
        db.create_session(sid, source="cli")
        with db._lock:
            db._conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, sid))
            db._conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
                (sid, "user", f"old note {sid}", now - 70 * 86400),
            )
            db._conn.commit()
    rep = db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    assert rep["archived"] == 2
    # prune BOTH sessions entirely, as retention does for sessions at 90 days
    with db._lock:
        for sid in ("sv1", "sv2"):
            db._conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            db._conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        db._conn.commit()
    rr = db.restore_archive_messages(all_periods=True)
    assert rr["ok"] and rr["restored"] == 2
    assert db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    titles = {r[0]: r[1] for r in db._conn.execute(
        "SELECT id, title FROM sessions WHERE id IN ('sv1','sv2')").fetchall()}
    assert set(titles) == {"sv1", "sv2"}
    assert titles["sv1"] != titles["sv2"]


def test_archive_failure_never_deletes(tmp_path, monkeypatch):
    """Retention order: a failed archive write must NOT delete any working-store row.

    The retention chain archives BEFORE deleting; if the archive is unavailable (the write
    raises), the rows must stay in place. This is the fail-closed guarantee the owner asked
    for — data is never dropped without first landing in the archive.
    """
    import hermes_state_archive as hsa

    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s", source="cli")
    now = time.time()
    with db._lock:
        db._conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
            ("s", "user", "ancient keeper", now - 80 * 86400),
        )
        db._conn.commit()

    def _boom(*a, **k):
        raise OSError("simulated unavailable archive (disk/perm)")

    monkeypatch.setattr(hsa.SessionRetentionArchiveMixin, "_append_block", _boom)
    before = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    with pytest.raises(OSError):
        db.archive_messages_to_store(older_than_s=RETENTION_DAYS_DEFAULT * 86400)
    after = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    assert after == before, "archive failure must not delete working rows"
    assert db._conn.execute(
        "SELECT content FROM messages WHERE id = (SELECT MAX(id) FROM messages)"
    ).fetchone()[0] == "ancient keeper"



def test_cli_dry_run_prints_candidate_count_not_archived(store, capsys):
    """The `--dry-run` surface prints the *candidate* count (the store returns `candidates`,
    with `archived` pinned to 0), not the always-zero `archived` field (defect t_f830824c)."""
    import argparse

    from hermes_cli.session_archive_cmd import _cmd_archive_messages

    db, _now = store
    _cmd_archive_messages(db, argparse.Namespace(days=RETENTION_DAYS_DEFAULT, dry_run=True))
    out = capsys.readouterr().out
    assert "Would archive 3 message(s)" in out
    assert "60 days" in out  # retention default window echoed back
    assert db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 5


def test_cli_real_archive_still_prints_archived_and_sizes(store, capsys):
    """The real archive path keeps printing the actually-moved count and before/after sizes."""
    import argparse

    from hermes_cli.session_archive_cmd import _cmd_archive_messages

    db, _now = store
    _cmd_archive_messages(db, argparse.Namespace(days=RETENTION_DAYS_DEFAULT, dry_run=False))
    out = capsys.readouterr().out
    assert "Archived 3 message(s) into archive" in out
    assert "Working store size:" in out
    assert db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2

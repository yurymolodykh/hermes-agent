"""Live search must tell the user that some matches moved to the archive.

Regression for the silent-loss defect: after messages are archived out of the live
store, a live search on a phrase that now only lives in the archive would return
fewer results with no indication. This pins three invariants:

1. The live discovery search surface reports how many matches are in the archive
   (explicit note), and still returns the fresh live matches when some remain.
2. The live ``messages_fts`` index no longer contains the archived rows (proven by a
   direct token query against messages_fts before/after the transfer).
3. When a phrase lives ONLY in the archive, live search says so instead of returning
   an empty, unexplained result.
"""
import json
import time

from hermes_state import SessionDB
from tools.session_search_tool import session_search


def _seed(db, now):
    """Two sessions: one fresh (stays live), one old/archivable that holds the needles."""
    db.create_session("s_live", source="cli")
    db._conn.execute("UPDATE sessions SET started_at = ? WHERE id = ?", (now - 60, "s_live"))
    db.append_message("s_live", role="user", content="protocol handshake fresh")
    db.append_message("s_live", role="assistant", content="protocol helper is live and fine")
    db._conn.commit()
    # Old session >60 days old, holding the archive-only needles.
    db.create_session("s_old", source="cli")
    db._conn.execute("UPDATE sessions SET started_at = ? WHERE id = ?", (now - 200 * 86400, "s_old"))
    db.append_message("s_old", role="user", content="protocol canaryproto old handshake",
                      timestamp=now - 200 * 86400)
    db.append_message("s_old", role="assistant", content="protocol archaeology from long ago",
                      timestamp=now - 200 * 86400)
    db._conn.commit()


def _fts_has_token(db, token):
    """Direct probe of the LIVE full-text index: does `token` appear in messages_fts?"""
    row = db._conn.execute("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH ?", (token,)).fetchone()
    return int(row[0]) > 0


def _archive(db, now):
    # The cutoff is `time.time() - older_than_s`; a cutoff just under the old messages
    # (archivable at >200 days, fresh kept) so the old rows move and the fresh stay.
    report = db.archive_messages_to_store(older_than_s=199 * 86400)
    assert report.get("archived", 0) >= 2, report
    return report


def test_live_search_reports_archived_matches_while_still_finding_fresh(tmp_path):
    now = int(time.time())
    db = SessionDB(tmp_path / "state.db")
    _seed(db, now)
    # Before archival the live FTS contains the to-be-archived needle.
    assert _fts_has_token(db, "canaryproto")
    _archive(db, now)
    # After transfer the live FTS must NOT contain the archived rows (criterion 2).
    assert not _fts_has_token(db, "canaryproto"), \
        "live messages_fts must not contain archived rows after transfer"

    # Live search on the now-archived needle must report the archive (criterion 1).
    result = json.loads(session_search(query="canaryproto", db=db))
    assert result.get("archive_matches", 0) > 0, \
        "live search must report that matches live in the archive, got: " + json.dumps(result)
    # A sibling term still in the live store is still found fresh (criterion 1 tail).
    live = json.loads(session_search(query="protocol", db=db))
    assert any(r.get("session_id") == "s_live" for r in live["results"]), "fresh live match missing"


def test_live_search_no_live_hits_but_archive_has_them_says_so(tmp_path):
    now = int(time.time())
    db = SessionDB(tmp_path / "state.db")
    _seed(db, now)
    _archive(db, now)
    # Query a phrase that lives ONLY in the archived rows now.
    result = json.loads(session_search(query="archaeology", db=db))
    assert result["archive_matches"] > 0
    text = json.dumps(result)
    assert "archive" in text.lower(), "live search must mention the archive, got: " + text

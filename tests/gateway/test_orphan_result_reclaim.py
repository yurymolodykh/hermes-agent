"""Orphan result reclaim is idempotent and never touches a live or tombstone-paired result.

``prune_retired_tombstones`` reclaims a result only through its paired terminal_admission
tombstone (written on the delete/retire path). A result whose admission settled but was never
deleted has no tombstone yet is legitimate (its ``session_admissions`` row lives on). Only a
result with no tombstone, no live admission row and no recently-active session is a genuine
orphan. ``prune_orphan_results`` reclaims exactly those, stably.
"""
import json
import time

from hermes_state_terminal import RESULT_PREFIX, ADMISSION_PREFIX
from hermes_state_mutation_retirement import orphan_result_keys, prune_orphan_results


def _mk():
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE state_meta(key TEXT PRIMARY KEY, value TEXT)")
    con.execute("CREATE TABLE session_admissions(admission_id TEXT PRIMARY KEY)")
    con.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, last_activity_at REAL)")
    return con


def _result(value):
    return (RESULT_PREFIX + value, json.dumps({"result": {"session_id": value}}))


def test_orphan_prune_touches_only_a_genuine_orphan():
    con = _mk()
    now = time.time()
    con.execute("INSERT INTO sessions VALUES('old', ?)", (now - 30 * 86400,))
    con.execute("INSERT INTO state_meta VALUES(?,?)", _result("old"))            # genuine orphan
    con.execute("INSERT INTO session_admissions VALUES('live1')")
    con.execute("INSERT INTO state_meta VALUES(?,?)", _result("live1"))          # live admission
    con.execute("INSERT INTO state_meta VALUES(?,?)", (ADMISSION_PREFIX + "dead1", "{}"))
    con.execute("INSERT INTO state_meta VALUES(?,?)", _result("dead1"))          # tombstone-paired
    con.execute("INSERT INTO sessions VALUES('new', ?)", (now - 3600,))
    con.execute("INSERT INTO state_meta VALUES(?,?)", _result("new"))            # recent session
    con.commit()

    assert orphan_result_keys(con, older_than=7 * 86400) == [RESULT_PREFIX + "old"]
    assert prune_orphan_results(con, older_than=7 * 86400) == [RESULT_PREFIX + "old"]
    con.commit()
    # idempotent: a second pass finds nothing
    assert orphan_result_keys(con, older_than=7 * 86400) == []
    remaining = {r[0] for r in con.execute("SELECT key FROM state_meta WHERE key LIKE ?",
                                          (RESULT_PREFIX + '%',))}
    assert remaining == {RESULT_PREFIX + "live1", RESULT_PREFIX + "dead1", RESULT_PREFIX + "new"}
    con.close()

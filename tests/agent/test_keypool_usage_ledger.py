"""Per-key usage ledger (ЛЕТОВО-БАЛАНС 1/5): key_id/key_role reach session_model_usage.

Covers the three contracts the ledger rests on:
1. ``update_token_counts`` / ``record_auxiliary_usage`` persist ``key_id``/``key_role``
   into ``session_model_usage`` with COALESCE last-known-wins semantics (NULL keeps the
   stored attribution, a real id re-stamps it).
2. ``usage_key_audit`` maps a wire credential to its pool key (exact secret match,
   non-pool route -> None, pool route without a pool key -> (0, "")).
3. The worker RPC accepts the nullable ``key_id`` without failing the whole receipt.
"""

import json
import sqlite3

import pytest

from hermes_state import SessionDB


@pytest.fixture()
def db(tmp_path):
    session_db = SessionDB(db_path=tmp_path / "test_state.db")
    yield session_db
    session_db.close()


@pytest.fixture()
def pool_home(tmp_path, monkeypatch):
    """A key-pool file with two card keys and one background key, via $HERMES_KANBAN_KEYPOOL."""
    cfg = {
        "enabled": True,
        "base_url": "https://llm.letovo.site/openai",
        "provider": "letovo",
        "background_key_id": 1,
        "background_key_ids": [1],
        "max_cards_per_key": 1,
        "keys": [
            {"id": 1, "label": "bg", "role": "background", "api_key": "sk-bg-secret"},
            {"id": 2, "label": "c2", "role": "card", "api_key": "sk-card-two"},
            {"id": 3, "label": "c3", "role": "card", "api_key": "sk-card-three"},
        ],
    }
    path = tmp_path / "kanban-keypool.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("HERMES_KANBAN_KEYPOOL", str(path))
    return path


def _model_rows(db, session_id):
    with db._lock:
        rows = db._conn.execute(
            "SELECT model, task, key_id, key_role, input_tokens, output_tokens, api_call_count"
            " FROM session_model_usage WHERE session_id = ? ORDER BY key_id, task",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _seed(db, session_id="s1"):
    db.create_session(session_id=session_id, source="cli", model="m")


class TestLedgerWrite:
    def test_key_id_persisted_on_delta(self, db):
        _seed(db)
        db.update_token_counts("s1", input_tokens=10, output_tokens=5, api_call_count=1,
                               model="m", billing_provider="letovo",
                               billing_base_url="https://llm.letovo.site/openai",
                               key_id=3, key_role="card")
        rows = _model_rows(db, "s1")
        assert len(rows) == 1
        assert rows[0]["key_id"] == 3 and rows[0]["key_role"] == "card"

    def test_null_keeps_stored_attribution(self, db):
        _seed(db)
        db.update_token_counts("s1", input_tokens=10, api_call_count=1, model="m",
                               billing_provider="letovo", key_id=2, key_role="card")
        db.update_token_counts("s1", input_tokens=5, api_call_count=1, model="m",
                               billing_provider="letovo")  # no key info: keep key 2
        rows = _model_rows(db, "s1")
        assert rows[0]["key_id"] == 2 and rows[0]["key_role"] == "card"
        assert rows[0]["input_tokens"] == 15

    def test_zero_marker_overwrites(self, db):
        _seed(db)
        db.update_token_counts("s1", input_tokens=10, api_call_count=1, model="m",
                               billing_provider="letovo", key_id=4, key_role="card")
        db.update_token_counts("s1", input_tokens=1, api_call_count=1, model="m",
                               billing_provider="letovo", key_id=0, key_role="")
        rows = _model_rows(db, "s1")
        assert rows[0]["key_id"] == 0 and rows[0]["key_role"] == ""

    def test_aux_usage_records_key(self, db):
        _seed(db)
        db.record_auxiliary_usage("s1", task="vision", model="v", billing_provider="letovo",
                                  input_tokens=7, output_tokens=2, key_id=1, key_role="background")
        rows = _model_rows(db, "s1")
        assert rows[0]["task"] == "vision" and rows[0]["key_id"] == 1

    def test_coalesced_deltas_keep_last_key_and_sum(self, db):
        """Two queued deltas with different keys must not merge into one UPDATE that
        loses a stamp: tokens sum, attribution ends at the last key."""
        _seed(db)
        db.queue_token_counts("s1", input_tokens=10, api_call_count=1, model="m",
                              billing_provider="letovo", key_id=2, key_role="card")
        db.queue_token_counts("s1", input_tokens=20, api_call_count=1, model="m",
                              billing_provider="letovo", key_id=3, key_role="card")
        db.flush_token_counts()
        rows = _model_rows(db, "s1")
        assert len(rows) == 1
        assert rows[0]["input_tokens"] == 30
        assert rows[0]["key_id"] == 3


class TestUsageKeyAudit:
    def test_secret_match_returns_key(self, pool_home):
        from agent.kanban_key_pool_ledger import usage_key_audit
        assert usage_key_audit("sk-card-three", "https://llm.letovo.site/openai") == (3, "card")
        assert usage_key_audit("sk-bg-secret", "https://llm.letovo.site/openai/") == (1, "background")

    def test_non_pool_route_is_none(self, pool_home):
        from agent.kanban_key_pool_ledger import usage_key_audit
        assert usage_key_audit("sk-card-three", "https://api.openai.com/v1") is None

    def test_pool_route_without_pool_key_is_zero(self, pool_home):
        from agent.kanban_key_pool_ledger import usage_key_audit
        assert usage_key_audit("sk-env-other", "https://llm.letovo.site/openai") == (0, "")

    def test_unknown_credential_is_none(self, pool_home):
        from agent.kanban_key_pool_ledger import usage_key_audit
        assert usage_key_audit(None, "https://llm.letovo.site/openai") is None
        assert usage_key_audit("", "https://llm.letovo.site/openai") is None

    def test_disabled_pool_is_none(self, pool_home):
        cfg = json.loads(pool_home.read_text(encoding="utf-8"))
        cfg["enabled"] = False
        pool_home.write_text(json.dumps(cfg), encoding="utf-8")
        from agent.kanban_key_pool_ledger import usage_key_audit
        assert usage_key_audit("sk-card-three", "https://llm.letovo.site/openai") is None


class TestWorkerRpcAcceptsKeyId:
    def test_key_id_int_and_none_pass(self, db):
        from hermes_state_runtime import _worker_usage
        _seed(db)
        with db._lock:
            _worker_usage(db, db._conn, "s1", {"input_tokens": 1, "api_call_count": 1,
                                               "model": "m", "key_id": 5, "key_role": "card"})
            _worker_usage(db, db._conn, "s1", {"input_tokens": 1, "api_call_count": 1,
                                               "model": "m", "key_id": None})

    def test_bad_key_id_refused(self, db):
        from hermes_state_runtime import RuntimeStoreError, _worker_usage
        _seed(db)
        with db._lock, pytest.raises(RuntimeStoreError):
            _worker_usage(db, db._conn, "s1", {"input_tokens": 1, "api_call_count": 1,
                                               "model": "m", "key_id": "five"})
        with db._lock, pytest.raises(RuntimeStoreError):
            _worker_usage(db, db._conn, "s1", {"input_tokens": 1, "api_call_count": 1,
                                               "model": "m", "key_id": True})


class TestReportScript:
    def test_report_groups_and_reconciles(self, tmp_path):
        """A seeded store + pool file: the report prints one row per pool key, the
        no-key line, and the reconciliation pair is equal."""
        import importlib.util
        import pathlib
        repo = pathlib.Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location(
            "keypool_usage_report", repo / "scripts" / "keypool_usage_report.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        home = tmp_path / "home"
        (home / "profiles" / "p1").mkdir(parents=True)
        pool = {
            "enabled": True, "base_url": "https://llm.letovo.site/openai", "provider": "letovo",
            "background_key_id": 1, "keys": [
                {"id": i, "label": f"k{i}", "role": "background" if i in (1, 6, 7, 8) else "card",
                 "api_key": f"sk-{i}"} for i in range(1, 9)],
        }
        (home / "kanban-keypool.json").write_text(json.dumps(pool), encoding="utf-8")

        import time
        now = time.time()
        db_path = home / "profiles" / "p1" / "state.db"
        sdb = SessionDB(db_path=db_path)
        try:
            sdb.create_session(session_id="a", source="kanban", model="m")
            sdb.update_token_counts("a", input_tokens=100, api_call_count=2, model="m",
                                    billing_provider="letovo",
                                    billing_base_url="https://llm.letovo.site/openai",
                                    key_id=2, key_role="card")
            sdb.update_token_counts("a", input_tokens=40, api_call_count=1, model="m",
                                    billing_provider="letovo",
                                    billing_base_url="https://llm.letovo.site/openai")  # no key
            # Old-schema store (no key_id column) must still count into the total.
            legacy = home / "state.db"
            conn = sqlite3.connect(legacy)
            conn.execute("""CREATE TABLE session_model_usage (
                session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT,
                billing_mode TEXT, task TEXT, api_call_count INTEGER, input_tokens INTEGER,
                output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                reasoning_tokens INTEGER, estimated_cost_usd REAL, actual_cost_usd REAL,
                cost_status TEXT, cost_source TEXT, first_seen REAL, last_seen REAL,
                PRIMARY KEY (session_id, model, billing_provider, billing_base_url, billing_mode, task))""")
            conn.execute("INSERT INTO session_model_usage VALUES "
                         "('l','m','letovo','https://llm.letovo.site/openai','','',1,7,0,0,0,0,0,0,NULL,NULL,?,?)",
                         (now - 60, now))
            conn.commit()
            conn.close()
        finally:
            sdb.close()

        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = mod.main(["--hours", "72", "--home", str(home)])
        out = buf.getvalue()
        assert rc == 0
        for kid in range(1, 9):
            assert f"\n{kid:<6} " in out, f"row for key {kid} missing:\n{out}"
        assert "вызовов без key_id: 1" in out
        assert "147" in out  # 100 + 40 + 7 all present in totals
        assert "РАВНО" in out

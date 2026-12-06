"""Telemetry: retrieval counts, recall/abstention journal entries, feedback, weekly digest.

These cover the "usage becomes visible" requirement: every real issuance bumps
``retrieval_count`` and writes a ``recalled`` journal event; a conscious abstention
writes ``recall_abstained`` WITHOUT touching counters; ``memory_extended action=feedback``
votes on an id issued in this session; and ``weekly_unused_retrieval`` returns the
top-retrieved and top-never-retrieved lists for the digest.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# provider.py and its siblings live in ROOT; the ``agent`` package lives at the
# hermes-agent checkout root (provider imports agent.memory_provider).
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from provider import UpGreatMemoryProvider


def _fresh_provider(tmp_path, config=None):
    home = Path(tmp_path) / "home"
    cfg = {"disable_embeddings": True, "prefetch_max_chars": 4000, "prefetch_top_k": 5}
    if config:
        cfg.update(config)
    provider = UpGreatMemoryProvider(config=cfg)
    provider.initialize("sess-1", hermes_home=str(home), agent_identity="testagent")
    return provider, provider._store


def _seed(store, texts, scope=None):
    """Add confirmed items so they are eligible for retrieval."""
    scope = scope or "profile:testagent:user:abc123"
    ids = []
    for text in texts:
        row = store.add(
            text, kind="fact", scope=scope, status="confirmed", importance=0.9, valid_to="2099-01-01T00:00:00+00:00",
            provenance={"source_session_id": "s-0", "source_message_id": "turn:1:sha256:" + "a" * 64, "source_role": "user", "write_origin": "memory_extended"},
        )
        ids.append(row["id"])
    return ids, scope


def test_prefetch_issues_increment_retrieval_and_logs_recalled(tmp_path):
    provider, store = _fresh_provider(tmp_path, {"disable_embeddings": True})
    _ids, scope = _seed(store, ["prefer Python for tooling", "the team loves Moscow", "validation uses Pydantic"])
    provider._scope = scope
    provider.on_turn_start(1, "what language for tooling")
    text = provider.prefetch("what language for tooling")
    assert "Python" in text
    total = store._conn.execute("SELECT SUM(retrieval_count) FROM memory_items").fetchone()[0]
    assert total is not None and total > 0
    recalled = store._conn.execute("SELECT COUNT(*) FROM audit_log WHERE event='recalled'").fetchone()[0]
    assert recalled > 0
    # each recorded recalled row carries mode + score
    row = store._conn.execute("SELECT details_json FROM audit_log WHERE event='recalled' LIMIT 1").fetchone()[0]
    details = json.loads(row)
    assert "mode" in details and "score" in details


def test_abstention_does_not_inflate_counts_but_logs_each(tmp_path):
    provider, store = _fresh_provider(tmp_path, {"disable_embeddings": True})
    _ids, scope = _seed(store, ["prefer Python for tooling"])
    provider._scope = scope
    before = store._conn.execute("SELECT SUM(retrieval_count) FROM memory_items").fetchone()[0]
    provider.on_turn_start(1, "prefer Python for tooling")
    # an issued query first
    provider.prefetch("prefer Python for tooling")
    issued_total = store._conn.execute("SELECT SUM(retrieval_count) FROM memory_items").fetchone()[0]
    assert issued_total == before + 1
    # now 10 alien queries (no match) -> pure abstentions
    for n in range(10):
        provider.on_turn_start(100 + n, f"entirely unrelated topic number {n}")
        out = provider.prefetch(f"entirely unrelated topic number {n}")
        assert out == ""
    after = store._conn.execute("SELECT SUM(retrieval_count) FROM memory_items").fetchone()[0]
    assert after == issued_total  # unchanged by abstention
    abstained = store._conn.execute("SELECT COUNT(*) FROM audit_log WHERE event='recall_abstained'").fetchone()[0]
    assert abstained == 10


def test_feedback_only_for_issued_ids(tmp_path):
    provider, store = _fresh_provider(tmp_path, {"disable_embeddings": True})
    ids, scope = _seed(store, ["prefer Python for tooling", "the team loves Moscow"])
    provider._scope = scope
    provider.on_turn_start(1, "prefer Python for tooling")
    out = provider.prefetch("prefer Python for tooling")
    assert "Python" in out
    issued_id = provider._last_issued_ids[0]
    resp = json.loads(provider.handle_tool_call("memory_extended", {"action": "feedback", "memory_id": issued_id, "helpful": True}))
    assert resp["helpful_count"] == 1
    # unhelpful on the same id
    resp = json.loads(provider.handle_tool_call("memory_extended", {"action": "feedback", "memory_id": issued_id, "helpful": False}))
    assert resp["unhelpful_count"] == 1
    # non-issued id is refused
    other = next(i for i in ids if i != issued_id)
    resp = json.loads(provider.handle_tool_call("memory_extended", {"action": "feedback", "memory_id": other, "helpful": True}))
    assert "error" in resp and "issued in this session" in resp["error"]


def test_weekly_digest_top_and_never(tmp_path):
    provider, store = _fresh_provider(tmp_path, {"disable_embeddings": True})
    # Distinct seeds with unique tokens so a query retrieves exactly its own record —
    # the digest test measures *counters*, not ranking overlap.
    ids, scope = _seed(store, [
        "alphaquark протокол шифрования на средах",
        "betaquark тепломассообмен в пятницу",
        "gammaquark резонанс туннеля понедельником",
        "deltaquark конденсация десятков галлонов",
        "epsilonquark обратная связь ночью",
    ])
    provider._scope = scope
    # issue alphaquark three times and betaquark twice; the rest are never issued
    for k in range(3):
        provider.on_turn_start(k + 1, "alphaquark протокол шифрования")
        provider.prefetch("alphaquark протокол шифрования")
    for k in range(2):
        provider.on_turn_start(20 + k, "betaquark тепломассообмен")
        provider.prefetch("betaquark тепломассообмен")
    digest = store.weekly_unused_retrieval(since="2000-01-01T00:00:00+00:00")
    top = digest["top_retrieved"]
    assert len(top) == 2
    assert top[0]["week_retrieved"] == 3  # alphaquark
    assert top[1]["week_retrieved"] == 2  # betaquark
    never = digest["never_retrieved"]
    assert len(never) == 3
    assert all(r["retrieval_count"] == 0 for r in never)
    assert {r["id"] for r in never} == {ids[2], ids[3], ids[4]}


def test_digest_caps_at_ten(tmp_path):
    provider, store = _fresh_provider(tmp_path, {"disable_embeddings": True})
    _, scope = _seed(store, [f"unique-fact-{i}" for i in range(25)])
    provider._scope = scope
    digest = store.weekly_unused_retrieval(since="2000-01-01T00:00:00+00:00")
    assert len(digest["top_retrieved"]) == 0
    assert len(digest["never_retrieved"]) == 10

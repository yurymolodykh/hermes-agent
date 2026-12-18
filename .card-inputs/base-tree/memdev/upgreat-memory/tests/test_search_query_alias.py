"""Regression: memory_extended search tolerates both `content` and `query` aliases.

The model-facing tool contract has drifted: some consumers declare the search text
in `query` while the provider's ``_TOOL_SCHEMA`` uses `content`. ``search`` must read
``content`` then ``query`` (``content`` wins when both are non-empty); an empty value
in both is a caller error with a readable message, never a silent ``count: 0``.
``propose`` keeps requiring ``content`` (unchanged).

Unit-level, no live DB, no ONNX model: a seeded throwaway MemoryStore plus the numpy
embedder, following ``test_retrieval_v2.py``. Run directly: ``python3 tests/test_search_query_alias.py``.
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks"
for p in (ROOT, BENCH):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from numpy_embedder import NumpyTfidfEmbedder
from provider import UpGreatMemoryProvider
from store import MemoryStore

_ITEMS = [
    {"id": "a1", "text": "Команда предпочитает Python для инструментов"},
    {"id": "a2", "text": "Локальный сервис проверяется сквозным сценарием клиента"},
]


def _seed(tmp_path) -> str:
    sd = tmp_path / "upgreat-memory"
    sd.mkdir(parents=True, exist_ok=True)
    st = MemoryStore(sd / "memory.db")
    uh = hashlib.sha256(b"u").hexdigest()[:16]
    scope = f"profile:p:user:{uh}"
    for it in _ITEMS:
        st.add(
            it["text"], kind="fact", scope=scope, status="confirmed", importance=0.9,
            valid_from="2020-01-01T00:00:00+00:00", valid_to="2099-01-01T00:00:00+00:00",
            provenance={
                "source_session_id": "s", "source_message_id": f"turn:1:sha256:{'a' * 64}",
                "source_role": "user", "write_origin": "memory_extended",
            },
        )
    st.close()
    return scope


def _provider(tmp_path):
    root = tmp_path / "home"
    root.mkdir(parents=True, exist_ok=True)
    _seed(root)
    emb = NumpyTfidfEmbedder()
    emb.fit([{"id": it["id"], "canonical_text": it["text"], "search_text": it["text"]} for it in _ITEMS],
            lambda r: r["search_text"])
    provider = UpGreatMemoryProvider(config={"embedder": emb, "retrieval_v2": False})
    provider.initialize("p", hermes_home=str(root), platform="cli", agent_identity="p", user_id="u")
    return provider


def _ids(result: dict) -> list:
    return [row["id"] for row in result.get("results", [])]


def _call(provider, args) -> dict:
    return json.loads(provider.handle_tool_call("memory_extended", args))


def test_search_content_and_query_return_same_ids_same_order(tmp_path):
    provider = _provider(tmp_path)
    text = "команда предпочитает python для инструментов"
    by_content = _call(provider, {"action": "search", "content": text, "top_k": 3})
    by_query = _call(provider, {"action": "search", "query": text, "top_k": 3})
    provider.shutdown()
    # Same field-name alias -> identical id set, identical order, and non-empty.
    assert "error" not in by_content, by_content
    assert by_content["count"] > 0
    assert _ids(by_content) == _ids(by_query)
    assert _ids(by_content)


def test_search_content_wins_when_both_present(tmp_path):
    provider = _provider(tmp_path)
    only_query = _call(provider, {"action": "search", "query": "сквозным сценарием клиента", "top_k": 3})
    both = _call(provider, {"action": "search", "content": "команда предпочитает python",
                           "query": "сквозным сценарием клиента", "top_k": 3})
    only_content = _call(provider, {"action": "search", "content": "команда предпочитает python", "top_k": 3})
    provider.shutdown()
    # `content` has priority: when the two aliases disagree, the result follows content.
    assert _ids(both) == _ids(only_content)
    assert _ids(both) != _ids(only_query)


def test_search_empty_is_readable_error_not_silent_zero(tmp_path):
    provider = _provider(tmp_path)
    empty = _call(provider, {"action": "search"})
    whitespace = _call(provider, {"action": "search", "content": "   "})
    provider.shutdown()
    assert "error" in empty and "empty" in empty["error"]
    assert "count" not in empty
    assert "error" in whitespace and "empty" in whitespace["error"]


def test_propose_query_only_refused_readable(tmp_path):
    provider = _provider(tmp_path)
    res = _call(provider, {"action": "propose", "query": "не тот канонический факт"})
    provider.shutdown()
    assert res.get("error")


def test_propose_content_in_primary_after_turn_start_creates_record(tmp_path):
    provider = _provider(tmp_path)
    import hashlib as _h
    provider.on_turn_start(7, "пользовательское сообщение хода")
    res = _call(provider, {"action": "propose", "content": "прочный факт о предпочтении среды"})
    provider.shutdown()
    assert "error" not in res, res
    assert res.get("id")
    assert res.get("source_message_id") == f"turn:7:sha256:{_h.sha256('пользовательское сообщение хода'.encode()).hexdigest()}"


def _run_all():
    fns = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = failed = 0
    for name, fn in fns:
        try:
            fn(Path(tempfile.mkdtemp(prefix="ugm-qalias-")))
            print(f"PASS {name}")
            passed += 1
        except Exception:
            print(f"FAIL {name}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed")


if __name__ == "__main__":
    _run_all()

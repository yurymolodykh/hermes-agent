#!/usr/bin/env python3
"""Тесты E6-слоя: флаги отката, сущности, реранкер, профиль, soft-deadline.

Запуск: python3 tests/test_e6.py  (или pytest tests/test_e6.py)
"""
import os
import sys
from pathlib import Path

WS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for p in ("/home/hermes/.hermes/lib/runtime-pylibs", "/home/hermes/.hermes/hermes-agent", str(WS / "plugin")):
    if p not in sys.path:
        sys.path.insert(0, p)

import retrieval as RT


def test_entity_extraction_baseline_vs_v2():
    # baseline: ТВ-40 (2+ цифр) ловится, планёрка-К и Вега-9 — нет
    assert "тв-40" in {e.casefold() for e in RT._extract_entities("Что такое ТВ-40?")}
    assert not {e.casefold() for e in RT._extract_entities("Что такое планёрка-К?")}
    assert not {e.casefold() for e in RT._extract_entities("Где лежит проект Вега-9?")}
    # v2: ловит все три
    for q, want in (
        ("Что такое планёрка-К?", "планёрка-к"),
        ("Где лежит проект Вега-9?", "вега-9"),
        ("Что такое коробка-Д?", "коробка-д"),
        ("Что такое ТВ-40 у Марины Гостевой?", "тв-40"),
    ):
        assert want in {e.casefold() for e in RT._extract_entities_v2(q)}, q


def test_token_sim_and_coverage():
    assert RT._token_sim("вега", "вега") == 1.0
    # общая основа >= 4 символов (стем "синицын" vs "синицына")
    assert RT._token_sim("синицын", "синицына") > 0.8
    assert RT._token_sim("вега", "проект") == 0.0
    assert RT._token_sim("abc", "abd") == 0.0  # < 4 символов — никакого сходства
    cov = RT._query_coverage(["бюджет", "вега"], {"бюджет", "вега", "проект"})
    assert abs(cov - 1.0) < 1e-9
    assert RT._query_coverage([], {"x"}) == 0.0


def _items():
    return [
        {"id": "a", "canonical_text": "У проекта Вега-9 бюджет четыреста тысяч монет.", "scope": "s"},
        {"id": "b", "canonical_text": "Алекс Синицын живёт в вымышленном городе Квартово.", "scope": "s"},
        {"id": "c", "canonical_text": "Марина Гостева любит презентации не длиннее двенадцати слайдов.", "scope": "s"},
    ]


def test_reranker_gate_accept_and_abstain():
    r = RT.HybridRetriever(None)
    items = _items()
    rrf = {0: 1 / 60, 1: 1 / 62, 2: 1 / 63}
    bm = [7.0, 1.0, 0.5]
    sem = [0.6, 0.3, 0.2]
    ent = [1.0, 0.0, 0.0]
    rows = r._rerank_candidates(
        "Какой бюджет у проекта Вега-9?", items, [0, 1, 2], rrf, bm, sem, ent,
        top_k=5, max_chars=1200, floor=0.5, margin=0.1, weights=(1.0, 3.0, 0.6, 1.0),
        recency_enabled=False, recency_alpha=0.0, recency_tau_days=30.0,
        importance_beta=0.0, now_ts=None,
    )
    assert rows and rows[0]["id"] == "a"
    assert rows[0]["coverage"] >= 0.5
    # вопрос без покрытия → воздержание
    rows2 = r._rerank_candidates(
        "Какой номер банковской карты у Алекса Синицына?", items, [0, 1, 2], rrf, bm, sem, ent,
        top_k=5, max_chars=1200, floor=0.5, margin=0.1, weights=(1.0, 3.0, 0.6, 1.0),
        recency_enabled=False, recency_alpha=0.0, recency_tau_days=30.0,
        importance_beta=0.0, now_ts=None,
    )
    assert rows2 == []


def test_retrieval_flag_off_is_baseline(monkeypatch=None):
    """Флаги E6=false → search_v2 идёт baseline-веткой (z-gate), без E6-ключей."""
    import provider as P

    cfg = {"retrieval_rerank": False, "recency_enabled": False, "entity_lookup": False,
           "profile_block_enabled": False}
    prov = P.UpGreatMemoryProvider(config=cfg)
    assert prov._e6_search_kwargs() == {}
    assert prov._e6_enabled() is False
    cfg_on = dict(cfg, retrieval_rerank=True)
    prov2 = P.UpGreatMemoryProvider(config=cfg_on)
    kw = prov2._e6_search_kwargs()
    assert kw["rerank_enabled"] is True and "rerank_floor" in kw
    assert prov2.config["entity_lookup"] is False and kw["entity_lookup"] is False


def test_profile_block_derived_only_flagged_confirmed():
    import sqlite3, tempfile
    import provider as P
    import store as S

    tmp = Path(tempfile.mkdtemp(prefix="e6prof-"))
    db = tmp / "memory.db"
    st = S.MemoryStore(db)
    scope = "profile:01-orchestrator:user:abc"
    prov_ok = {"source_message_id": "msg-1", "source_role": "user"}

    def add(text, kind):
        row = st.add(text, kind=kind, scope=scope, status="candidate", importance=0.7,
                     provenance=dict(prov_ok))
        return row["id"]

    add("Алекс любит PDF-отчёты.", "preference")
    add("Алекс — системный инженер.", "identity")
    old = add("Старая запись.", "preference")
    new = add("Другая запись.", "preference")
    add("Алекс работает над проектом.", "fact")
    for r in list(st._conn.execute("SELECT id FROM memory_items WHERE status='candidate'")):
        try:
            st.confirm(r[0], reviewer="test")
        except Exception:
            pass
    st.supersede(old, new, reason="test", actor="test")
    st.close()

    prov = P.UpGreatMemoryProvider(config={"profile_block_enabled": False})
    prov._store = S.MemoryStore(db)
    prov._scope = scope
    prov._global_scope = "profile:01-orchestrator:global"
    assert prov.build_user_profile_block() == ""
    prov.config["profile_block_enabled"] = True
    block = prov.build_user_profile_block()
    assert "PDF-отчёты" in block and "системный инженер" in block
    assert "Старая запись" not in block and "проект" not in block
    assert "id=" in block
    assert "USER.md" not in block
    prov._store.close()


def test_latency_deadline_abstains_when_exceeded():
    import provider as P
    prov = P.UpGreatMemoryProvider(config={"latency_deadline_ms": 0.0001})
    prov.config["latency_deadline_ms"] = 0.0001
    # прямой вызов _search требует инициализированный store; проверяем ветку через
    # подмену: search_v2 спит дольше deadline
    class Slow:
        def search_v2(self, *a, **k):
            import time as _t
            _t.sleep(0.01)
            return [{"id": "x", "canonical_text": "t"}]
    class St:
        def searchable_items_all(self):
            return []
    prov._store = St()
    prov._retriever = Slow()
    prov._embedder = None
    prov._scope = "s"
    prov._global_scope = "g"
    assert prov._search("q") == []
    prov.config["latency_deadline_ms"] = 0
    assert prov._search("q") == [{"id": "x", "canonical_text": "t"}]


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:
                fails += 1
                print("FAIL", name, type(exc).__name__, exc)
    print("FAILED:", fails)
    sys.exit(1 if fails else 0)

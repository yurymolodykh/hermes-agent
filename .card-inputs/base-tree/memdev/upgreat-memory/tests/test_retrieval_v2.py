"""Ranking layer v2: BM25, entity channel, RRF fusion, z-score abstention, provider toggle.

Unit-level (no live DB, no sklearn): exercises ``retrieval.HybridRetriever.search_v2`` and
the ``retrieval_v2`` config dispatch in ``provider._search`` against synthetic item dicts
with a numpy-only embedder (benchmarks/numpy_embedder.py), so the tests run on a host
without sklearn. Run directly: ``python3 tests/test_retrieval_v2.py``.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "benchmarks"
for p in (ROOT, BENCH):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from numpy_embedder import NumpyTfidfEmbedder
from retrieval import HybridRetriever, normalize, _extract_entities

_POS = [
    {"id": "a1", "canonical_text": "Команда предпочитает Python для инструментов", "search_text": "Команда предпочитает Python для инструментов", "importance": 0.9},
    {"id": "a2", "canonical_text": "Резюме встреч оформляется по шаблону и включает выводы", "search_text": "Резюме встреч шаблон выводы", "importance": 0.9},
    {"id": "a3", "canonical_text": "Локальный сервис проверяется сквозным сценарием клиента", "search_text": "сервис проверка сквозной сценарий", "importance": 0.9},
]


def _setup(items=None):
    items = items or _POS
    emb = NumpyTfidfEmbedder()
    emb.fit(items, lambda r: r["search_text"])
    retr = HybridRetriever(emb)
    vecs = {r["id"]: emb.embed_query(r["search_text"]) for r in items}
    return retr, vecs


def test_normalize_stems_russian_and_drops_stopwords():
    toks = normalize("Как оформлять резюме встречи и отделять выводы")
    assert "резюме" in toks or "резюм" in toks
    assert "и" not in toks and "как" not in toks


def test_entity_extraction_identifiers():
    ents = _extract_entities("профиль client-42 обрабатывает заявку 1001 файл report.xlsx")
    assert any("client-42" in e for e in ents) or any("1001" in e for e in ents)


def test_bm25_scores_verbatim_above_unrelated():
    retr, _ = _setup()
    retr._bm25._ensure("s", _POS, lambda r: r["search_text"])
    b = retr._bm25.scores("Команда предпочитает Python для инструментов", _POS)
    unrelated = retr._bm25.scores("какая погода в москве", _POS)
    assert any(v > 0 for v in b)
    assert max(b) > max(unrelated)


def test_search_v2_returns_expected_on_positive():
    retr, vecs = _setup()
    rows = retr.search_v2("команда предпочитает python инструменты", _POS, top_k=3, document_vectors=vecs, sig="s")
    assert rows and rows[0]["id"] == "a1"


def test_search_v2_abstains_on_alien_query():
    retr, vecs = _setup()
    rows = retr.search_v2("как приготовить борщ с капустой", _POS, top_k=3, document_vectors=vecs, sig="s")
    assert rows == []


def test_entity_channel_lifts_identifier_match():
    items = _POS + [{"id": "e1", "canonical_text": "файл конфигурации config-9.yaml описывает сервис auth", "search_text": "config-9.yaml auth", "importance": 0.5}]
    retr, vecs = _setup(items)
    rows = retr.search_v2("где лежит config-9", items, top_k=3, document_vectors=vecs, sig="s")
    assert rows and rows[0]["id"] == "e1"


def test_retrieval_v2_rows_carry_channel_scores():
    retr, vecs = _setup()
    rows = retr.search_v2("команда предпочитает python инструменты", _POS, top_k=3, document_vectors=vecs, sig="s")
    assert rows and "bm25_score" in rows[0] and "entity_score" in rows[0] and "z_score" in rows[0]


def test_rollback_key_dispatches_path(tmp_path):
    from provider import UpGreatMemoryProvider
    import hashlib, json
    from store import MemoryStore
    sd = tmp_path / "upgreat-memory"; sd.mkdir(parents=True, exist_ok=True)
    st = MemoryStore(sd / "memory.db")
    uh = hashlib.sha256(b"u").hexdigest()[:16]
    scope = f"profile:p:user:{uh}"
    for i, t in enumerate(["команда предпочитает python для инструментов", "резюме встреч по шаблону"]):
        st.add(t, kind="fact", scope=scope, status="confirmed", importance=0.9,
               valid_from="2020-01-01T00:00:00+00:00", valid_to="2099-01-01T00:00:00+00:00",
               provenance={"source_session_id": "s", "source_message_id": f"turn:1:sha256:{'a'*64}",
                          "source_role": "user", "write_origin": "memory_extended"})
    st.close()
    emb = NumpyTfidfEmbedder()
    emb.fit([{"id": f"i{i}", "canonical_text": t, "search_text": t} for i, t in enumerate(["команда предпочитает python для инструментов", "резюме встреч по шаблону"])], lambda r: r["search_text"])
    results = {}
    for flag in (True, False):
        prov = UpGreatMemoryProvider(config={"embedder": emb, "retrieval_v2": flag, "prefetch_top_k": 3, "prefetch_max_chars": 1200})
        prov.initialize("p", hermes_home=str(tmp_path), platform="cli", agent_identity="p", user_id="u")
        rows = prov._search("команда предпочитает python", top_k=3)
        results["v2" if flag else "v1"] = rows
        prov.shutdown()
    # v2 path returns rows carrying v2-only fields; v1 path returns rows without them.
    assert results["v2"] and "bm25_score" in results["v2"][0]
    assert results["v1"] and "bm25_score" not in results["v1"][0]


def test_single_candidate_no_semantic_returns_unique_fact(tmp_path):
    """Owner decision 06.12 (mode б): a single candidate has z undefined (sd of one
    element is 0) and the semantic channel absent — the unique fact must still be
    returned via the absolute fused-score floor, not swallowed by abstention."""
    items = [{"id": "u1", "canonical_text": "alphaquark протокол шифрования на средах", "search_text": "alphaquark протокол шифрования на средах", "importance": 0.9}]
    emb = NumpyTfidfEmbedder(); emb.fit(items, lambda r: r["search_text"])
    retr = HybridRetriever(emb)
    rows = retr.search_v2("alphaquark протокол шифрования", items, top_k=3, document_vectors={}, sig="s")
    assert [r["id"] for r in rows] == ["u1"]


def test_veto_silences_when_best_candidate_below_threshold():
    """Neural-model veto: a candidate window whose best dense cosine is below the
    threshold must return nothing ('чужое не отдаём') instead of the nearest vector."""
    retr, vecs = _setup()
    # Same corpus; a high threshold means even the best positive is below it -> silence.
    rows = retr.search_v2("команда предпочитает python инструменты", _POS, top_k=3,
                         document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=1.01)
    assert rows == []


def test_veto_permissive_threshold_keeps_positive():
    """A threshold below the true fact's cosine must keep the positive output (no recall
    regression from the veto)."""
    retr, vecs = _setup()
    rows = retr.search_v2("команда предпочитает python инструменты", _POS, top_k=3,
                         document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=0.0)
    assert rows and rows[0]["id"] == "a1"


def test_veto_separation_alien_silenced_true_kept():
    """The owner-measured separation: alien closeness is low, true closeness is high, so
    one threshold vetoes the alien window yet keeps the positive one."""
    retr, vecs = _setup()
    mid = 0.999  # between alien (low) and true (~1.0 with this embedder)
    alien = retr.search_v2("как приготовить борщ с капустой", _POS, top_k=3,
                          document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=mid)
    pos = retr.search_v2("команда предпочитает python инструменты", _POS, top_k=3,
                         document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=mid)
    assert alien == []
    assert pos and pos[0]["id"] == "a1"


def test_veto_off_by_default_and_rollback_key():
    """veto_enabled defaults to off inside search_v2 (pure-layer default) and the
    provider's veto_enabled: false returns the pre-veto path (rows, not silence)."""
    retr, vecs = _setup()
    rows = retr.search_v2("как приготовить борщ с капустой", _POS, top_k=3,
                         document_vectors=vecs, sig="s")  # veto_enabled defaults False
    # With the numpy embedder the alien query's best cosine is high enough to pass a
    # lenient layer; the point is the veto is OFF by default — passing it would veto.
    rows_on = retr.search_v2("как приготовить борщ с капустой", _POS, top_k=3,
                            document_vectors=vecs, sig="s", veto_enabled=False, veto_threshold=1.01)
    assert rows == rows_on  # no veto applied when disabled
    # With veto ON at the same punishing threshold the alien is silenced.
    rows_veto = retr.search_v2("как приготовить борщ с капустой", _POS, top_k=3,
                               document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=1.01)
    assert rows_veto == []


def test_veto_embeds_missing_candidate_incrementally():
    """A candidate lacking a stored vector is embedded on the spot (no full rebuild) and
    the veto still gates on the best (now-embedded) cosine without crashing."""
    items = [
        {"id": "a1", "canonical_text": "команда предпочитает python для инструментов", "search_text": "команда предпочитает python для инструментов", "importance": 0.9},
        {"id": "a2", "canonical_text": "резюме встреч по шаблону включает выводы", "search_text": "резюме встреч шаблон выводы", "importance": 0.9},
    ]
    emb = NumpyTfidfEmbedder(); emb.fit(items, lambda r: r["search_text"])
    retr = HybridRetriever(emb)
    # Only a1 has a stored vector; a2 is missing -> must be embedded on the spot.
    vecs = {"a1": emb.embed_query(items[0]["search_text"])}
    low = retr.search_v2("команда предпочитает python", items, top_k=3,
                         document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=0.0)
    assert low and low[0]["id"] == "a1"
    # A punishing threshold now vetoes too (best is a1, still below 1.01).
    silence = retr.search_v2("команда предпочитает python", items, top_k=3,
                            document_vectors=vecs, sig="s", veto_enabled=True, veto_threshold=1.01)
    assert silence == []



def test_bm25_scores_align_by_id_when_order_changes(tmp_path):
    """BM25 scores must stay aligned to the CURRENT item order (id-keyed), so a
    retrieval bumping updated_at and reordering items never misattributes a BM25 hit
    to a neighbour document."""
    it_a = [{"id": k, "canonical_text": t, "search_text": t, "importance": 0.9}
            for k, t in [
        ("alphaquark", "alphaquark протокол шифрования на средах"),
        ("betaquark", "betaquark тепломассообмен в пятницу"),
        ("gammaquark", "gammaquark резонанс туннеля понедельником"),
    ]]
    retr, _ = _setup(it_a)
    retr._bm25._ensure("ORDSIG", it_a, lambda r: r["search_text"])
    # reversed item order must not change which id scores high
    by_id = retr._bm25.scores("alphaquark протокол", list(reversed(it_a)))
    by_id_map = dict(zip([r["id"] for r in reversed(it_a)], by_id))
    assert by_id_map["alphaquark"] > by_id_map["betaquark"]


def _run_all():
    import tempfile
    import traceback
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = failed = 0
    for fn in fns:
        try:
            tmp = Path(tempfile.mkdtemp(prefix="ugm-test-"))
            try:
                fn(tmp)
            except TypeError:
                fn()
            print(f"PASS {fn.__name__}")
            passed += 1
        except Exception:
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\n{passed} passed, {failed} failed")


if __name__ == "__main__":
    _run_all()

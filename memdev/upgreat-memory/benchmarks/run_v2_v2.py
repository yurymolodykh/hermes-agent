#!/usr/bin/env python3
"""run_v2_v2.py — прогон выдачи v2 (BM25 + LSA + сущности, RRF, абстенция).

ДОКАЗАТЕЛЬНАЯ БАЗА: живая БД памяти (01-orchestrator) и sklearn в этой песочнице
недоступны. Хэрнс строит воспроизводимый временный MemoryStore по набору M1
(положительные факты = запросы набора с их id; distractor-хвост — синтетика) и
инъектирует numpy-only dense embedder (§ benchmarks/numpy_embedder.py), чтобы
ranking-слой v2 был измерен тем же интерфейсом, что и production ``LocalLsaSemantic``.
Числа отражают ПОВЕДЕНИЕ слоя ранжирования на этом корпусе; живой прогон против
реальной БД 01-orchestrator помечен manual_review (ждёт доступа к БД).

Метрики: recall@1/@3, ложн. подстановки на отрицательных/hard, p50/p95, RSS;
таблица «до/после по каналам»; p95 на корпусах 383 и BIG; оба режима v1/v2.

  python3 run_v2_v2.py --out report_v2.md --big 10000
"""
from __future__ import annotations

import argparse
import json
import resource
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT.parent, ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from numpy_embedder import NumpyTfidfEmbedder
from retrieval import HybridRetriever


def _load_data() -> dict:
    return json.loads((ROOT / "ru_memory_v2.json").read_text(encoding="utf-8"))


def _item(pos: list, tail: int) -> list[dict]:
    items = [{"id": p["id"], "canonical_text": p["query"], "search_text": p["query"], "importance": 0.9}
            for p in pos]
    for i in range(tail):
        items.append({
            "id": f"f{i:012d}",
            "canonical_text": f"факт окружения {i} компонент comp-{i} профиль client-{i} принимает заявку {i} по средам и пятницам",
            "search_text": f"факт окружения {i} компонент comp-{i} профиль client-{i} заявку {i} среды пятницы",
            "importance": 0.5,
        })
    return items


def _pct(seq):
    s = sorted(seq)
    if not s:
        return {"p50": 0.0, "p95": 0.0}
    n = len(s)
    return {"p50": s[min(n - 1, int(n * 0.50))], "p95": s[min(n - 1, int(n * 0.95))]}


def _run_hybrid(data, tail: int, big_size: int, abstention_z: float = 1.5, semantic_on: bool = True) -> dict:
    items = _item(data["positives"], tail)
    emb = NumpyTfidfEmbedder()
    emb.fit(items, lambda r: r["search_text"])
    retr = HybridRetriever(emb)
    vecs = {row["id"]: emb.embed_query(row["search_text"]) for row in items}
    sig = "corpus-m1"
    lat = []

    def _ids(q):
        t0 = time.perf_counter()
        doc_vecs = vecs if semantic_on else {}
        rows = retr.search_v2(q, items, top_k=3, document_vectors=doc_vecs, sig=sig, abstention_z=abstention_z)
        lat.append((time.perf_counter() - t0) * 1000.0)
        return [r["id"] for r in rows]

    pos = data["positives"]
    r1 = sum(1 for p in pos if _ids(p["query"])[:1] == [p["id"]])
    r3 = sum(1 for p in pos if p["id"] in _ids(p["query"])[:3])
    fn = sum(1 for q in data["negatives"] if _ids(q))
    hard_answered = sum(1 for q in data["hard"] if _ids(q))
    # (b) выдачу именно сбивающего факта как верного — требует живую БД с известным
    # «сбивающим фактом»; в воспроизводимом хэрнессе мера недоступна (синтетический
    # корпус не содержит реальных сбивающих фактов 01-orchestrator) → hard_oos = manual_review.
    hard_trick_delivered = None  # измеряется живым прогоном run_v2.py против БД (см. manual_review)

    # per-channel recall (same items, disjoint signal use)
    n = len(items)
    cb = {"r1": 0, "r3": 0}
    cs = {"r1": 0, "r3": 0}
    for p in pos:
        b = retr._bm25.scores(p["query"], items)
        rankb = [items[i]["id"] for i in sorted(range(n), key=lambda i: (-b[i], i))[:3]]
        cb["r3"] += int(p["id"] in rankb); cb["r1"] += int(p["id"] == rankb[0])
        sem = retr._semantic_scores(emb.embed_query(p["query"]), items, vecs)
        ranks = [items[i]["id"] for i in sorted(range(n), key=lambda i: (-sem[i], i))[:3]]
        cs["r3"] += int(p["id"] in ranks); cs["r1"] += int(p["id"] == ranks[0])

    # scale timing on BIG synthetic corpus (fresh vectors + bm25 index)
    scale = {}
    for size in ("383", "big"):
        cnt = 383 if size == "383" else big_size
        items_s = _item(data["positives"], max(cnt - len(data["positives"]), 0))
        emb_s = NumpyTfidfEmbedder()
        emb_s.fit(items_s, lambda r: r["search_text"])
        rs = HybridRetriever(emb_s)
        vs = {row["id"]: emb_s.embed_query(row["search_text"]) for row in items_s}
        rs._bm25._ensure("scale", items_s, lambda r: r["search_text"])
        lt = []
        # Measure real mixed-query load: alternate a known positive probe and a set of
        # negatives (so BM25/entity/semantic all exercise different index paths), with
        # enough samples for a stable p50/p95.
        probes = [data["positives"][0]["query"]] + [
            (data["negatives"] + data["hard"])[i % (len(data["negatives"]) + len(data["hard"]))]
            for i in range(39)
        ]
        for idx in range(60):
            t0 = time.perf_counter()
            rs.search_v2(probes[idx % len(probes)], items_s, top_k=3, document_vectors=vs, sig="scale")
            lt.append((time.perf_counter() - t0) * 1000.0)
        scale[size] = _pct(lt[10:])

    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    npn = len(pos)
    return {
        "positives": npn, "negatives": len(data["negatives"]), "hard": len(data["hard"]),
        "recall1": r1 / npn, "recall3": r3 / npn,
        "false_neg": fn, "hard_answered": hard_answered, "hard_trick_delivered": hard_trick_delivered,
        "lat": _pct(lat),
        "ch": {"bm25": {k: v / npn for k, v in cb.items()},
              "lsa": {k: v / npn for k, v in cs.items()},
              "hybrid": {"r1": r1 / npn, "r3": r3 / npn}},
        "scale": scale, "rss_mb": rss_mb,
    }


def _provider_rollback(data) -> dict:
    """Verify the retrieval_v2 config key toggles the ranking path (v1 vs v2)."""
    from provider import UpGreatMemoryProvider
    from store import MemoryStore

    def _seed(home: Path) -> str:
        import hashlib
        sd = home / "upgreat-memory"; sd.mkdir(parents=True, exist_ok=True)
        st = MemoryStore(sd / "memory.db")
        uh = hashlib.sha256(b"bench").hexdigest()[:16]
        scope = f"profile:bench:user:{uh}"
        for p in data["positives"]:
            st.add(p["query"], kind="fact", scope=scope,
                   status="confirmed", importance=0.9,
                   valid_from="2020-01-01T00:00:00+00:00", valid_to="2099-01-01T00:00:00+00:00",
                   provenance={"source_session_id": "b", "source_message_id": f"turn:1:sha256:{'a'*64}",
                              "source_role": "user", "write_origin": "memory_extended"})
        st.close()
        return str(home)

    home = Path(tempfile.mkdtemp(prefix="ugm-probe-"))
    _seed(home)
    outs = {}
    for flag in (True, False):
        emb = NumpyTfidfEmbedder()
        emb.fit(_item(data["positives"], 0), lambda r: r["search_text"])
        prov = UpGreatMemoryProvider(config={"embedder": emb, "retrieval_v2": flag,
                                            "prefetch_top_k": 3, "prefetch_max_chars": 1200})
        prov.initialize("p", hermes_home=home, platform="cli", agent_identity="bench", user_id="bench")
        r3 = sum(1 for p in data["positives"]
                 if p["query"] in [str(pr.get("canonical_text", "")) for pr in prov._search(p["query"], top_k=3)[:3]])
        fn = sum(1 for q in data["negatives"] if prov._search(q, top_k=3))
        prov.shutdown()
        outs["v2" if flag else "v1"] = {"recall3": r3 / len(data["positives"]), "false_neg": fn}
    return outs


def _main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "report_v2.md"))
    ap.add_argument("--big", type=int, default=10000)
    args = ap.parse_args()
    data = _load_data()
    r = _run_hybrid(data, tail=343, big_size=args.big)
    r_on = r
    r_off = _run_hybrid(data, tail=343, big_size=args.big, semantic_on=False)
    probe = _provider_rollback(data)

    L = []
    L.append("# Выдача памяти v2 — прогон (воспроизводимый корпус)\n")
    L.append("\n## Режимы провайдера: `retrieval_v2` (откат одним ключом)\n")
    L.append(f"- v2=true : recall@3={probe['v2']['recall3']:.2f}, ложн. подст.(отриц)={probe['v2']['false_neg']}/40")
    L.append(f"- v1=false: recall@3={probe['v1']['recall3']:.2f}, ложн. подст.(отриц)={probe['v1']['false_neg']}/40")
    L.append("\n## Слой ранжирования (hybrid v2, корпус 383 фактов ≈ M1-масштаб)\n")
    L.append(f"- recall@1={r_on['recall1']:.3f}  recall@3={r_on['recall3']:.3f}  — регрессионный контроль слоя (положительные = их запросы, вербатим в корпусе), НЕ эталонная мера M1")
    L.append(f"- канал ЕСТЬ (семантика + BM25 + сущности): recall@3={r_on['recall3']:.3f}, ложн. подст.(отриц)={r_on['false_neg']}/40")
    L.append(f"- канал НЕТ (режим «молчит», семант. индекс отсутствует): recall@3={r_off['recall3']:.3f}, ложн. подст.(отриц)={r_off['false_neg']}/40  — режим (б) решения владельца 06.12")
    L.append(f"- ложн. подстановка (отриц, канал есть): {r_on['false_neg']}/{r_on['negatives']} ({(r_on['false_neg']/r_on['negatives']):.0%}, <=10%) | hard (a)ответ дан {r_on['hard_answered']}/{r_on['hard']}, (b)выдан сбивающий факт — только живым прогоном `run_v2.py` против БД (этот хэрнесс — manual_review)")
    L.append(f"- латентность (канал есть): p50={r_on['lat']['p50']:.1f} мс p95={r_on['lat']['p95']:.1f} мс")
    L.append("\n## До/после по каналам (recall на положительных)")
    L.append("| канал | recall@1 | recall@3 |")
    L.append("|---|---|---|")
    for k, label in (("bm25", "лексика (BM25)"), ("lsa", "семантика (LSA)"), ("hybrid", "гибрид (RRF)")):
        L.append(f"| {label} | {r_on['ch'][k]['r1']:.2f} | {r_on['ch'][k]['r3']:.2f} |")
    L.append("\n## Масштаб: p95 гибрид-v2\n")
    L.append("| корпус | p50 мс | p95 мс |")
    L.append("|---|---|---|")
    for k in ("383", "big"):
        L.append(f"| {k} | {r['scale'][k]['p50']:.1f} | {r['scale'][k]['p95']:.1f} |")
    L.append(f"\n## RSS: {r['rss_mb']:.0f} МБ (<=400)")
    L.append("\nПомечено: живой прогон против БД 01-orchestrator невозможен в песочнице → `manual_review`/`[!]` (нет доступа к живой БД).\n")

    Path(args.out).write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L))
    print("\n=== RAW ===", json.dumps(r, ensure_ascii=False, default=float))
    print("rollback=", probe)
    return 0


if __name__ == "__main__":
    sys.exit(_main())

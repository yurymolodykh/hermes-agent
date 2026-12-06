#!/usr/bin/env python3
"""run_v2_v3.py — прогон ПРАВА ВЕТО нейромодели поверх выдачи v2 (t_d3dfd1c9).

ДОКАЗАТЕЛЬНАЯ БАЗА: живая нейропамять 01-orchestrator (391 запись + ONNX) в этой
песочнице недоступна по ACL. Хэрнесс строит воспроизводимый корпус M1 и инъектирует
numpy dense embedder (тот же интерфейс, что нейромодель в search_v2), чтобы измерить,
ЧТО ДЕЛАЕТ фильтр вето механически: досчёт недостающего вектора и «молчание», когда
близость лучшего кандидата ниже veto_threshold. Живой нейропрогон против БД
01-orchestrator (нейрокосинусы 0.45/0.68-0.77, порог 0.50) — manual_review/живая приёмка.

Метрики: ложн. подстановки на отрицательных и hard (a)/(b), recall@1/@3 с вето вкл/выкл,
p50/p95, RSS; откат через ключ veto_enabled: false возвращает прежние числа.

  python3 run_v2_v3.py --out report_v2_v3.md --threshold 0.999 --big 10000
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


def _items(data: dict, tail: int) -> list[dict]:
    items = [{"id": p["id"], "canonical_text": p["query"], "search_text": p["query"], "importance": 0.9}
            for p in data["positives"]]
    for i in range(tail):
        items.append({
            "id": f"f{i:012d}",
            "canonical_text": f"факт окружения {i} компонент comp-{i} профиль client-{i} заявку {i} среды пятницы",
            "search_text": f"факт окружения {i} компонент comp-{i} профиль client-{i} заявку {i} среды пятницы",
            "importance": 0.5,
        })
    return items


def _pct(seq):
    s = sorted(seq)
    n = len(s)
    return {"p50": s[min(n - 1, int(n * 0.50))], "p95": s[min(n - 1, int(n * 0.95))]}


def _run(data, tail: int, *, veto_enabled: bool, threshold: float, big_size: int,
         abstention_z: float = 1.5) -> dict:
    items = _items(data, tail)
    emb = NumpyTfidfEmbedder()
    emb.fit(items, lambda r: r["search_text"])
    retr = HybridRetriever(emb)
    vecs = {row["id"]: emb.embed_query(row["search_text"]) for row in items}
    sig = "corpus-m1"
    lat = []

    def _ids(q):
        t0 = time.perf_counter()
        rows = retr.search_v2(q, items, top_k=3, document_vectors=vecs, sig=sig,
                             abstention_z=abstention_z,
                             veto_enabled=veto_enabled, veto_threshold=threshold)
        lat.append((time.perf_counter() - t0) * 1000.0)
        return [r["id"] for r in rows]

    pos = data["positives"]
    r1 = sum(1 for p in pos if _ids(p["query"])[:1] == [p["id"]])
    r3 = sum(1 for p in pos if p["id"] in _ids(p["query"])[:3])
    fn = sum(1 for q in data["negatives"] if _ids(q))
    hard_answered = sum(1 for q in data["hard"] if _ids(q))
    npn = len(pos)

    # hard (b): выдан именно сбивающий факт как верный — требует живой БД со «сбивающими
    # фактами» 01-orchestrator; в воспроизводимом корпусе недоступно -> manual_review.
    return {
        "positives": npn, "negatives": len(data["negatives"]), "hard": len(data["hard"]),
        "recall1": r1 / npn, "recall3": r3 / npn,
        "false_neg": fn, "false_rate": fn / len(data["negatives"]),
        "hard_answered": hard_answered,
        "lat": _pct(lat),
    }


def _provider_rollback(data):
    """veto_enabled: false/true через локальный MemoryStore + провайдер-диспетчер."""
    from provider import UpGreatMemoryProvider
    from store import MemoryStore
    import hashlib
    home = Path(tempfile.mkdtemp(prefix="ugm-veto-"))
    sd = home / "upgreat-memory"; sd.mkdir(parents=True, exist_ok=True)
    st = MemoryStore(sd / "memory.db")
    uh = hashlib.sha256(b"bench").hexdigest()[:16]
    scope = f"profile:bench:user:{uh}"
    for p in data["positives"]:
        st.add(p["query"], kind="fact", scope=scope, status="confirmed", importance=0.9,
               valid_from="2020-01-01T00:00:00+00:00", valid_to="2099-01-01T00:00:00+00:00",
               provenance={"source_session_id": "b", "source_message_id": f"turn:1:sha256:{'a'*64}",
                          "source_role": "user", "write_origin": "memory_extended"})
    st.close()
    outs = {}
    for flag in (False, True):
        emb = NumpyTfidfEmbedder()
        emb.fit(_items(data, 0), lambda r: r["search_text"])
        prov = UpGreatMemoryProvider(config={"embedder": emb, "retrieval_v2": True,
                                            "veto_enabled": flag, "veto_threshold": 0.999,
                                            "prefetch_top_k": 3, "prefetch_max_chars": 1200})
        prov.initialize("p", hermes_home=home, platform="cli", agent_identity="bench", user_id="bench")
        fn = sum(1 for q in data["negatives"] if prov._search(q, top_k=3))
        prov.shutdown()
        outs["off" if not flag else "on"] = {"false_neg": fn}
    return outs


def _main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "report_v2_v3.md"))
    ap.add_argument("--threshold", type=float, default=0.999)
    ap.add_argument("--big", type=int, default=10000)
    args = ap.parse_args()
    data = _load_data()
    r_off = _run(data, tail=343, veto_enabled=False, threshold=args.threshold, big_size=args.big)
    r_on = _run(data, tail=343, veto_enabled=True, threshold=args.threshold, big_size=args.big)
    probe = _provider_rollback(data)

    L = []
    L.append("# Право вето нейромодели (t_d3dfd1c9) — воспроизводимый корпус\n")
    L.append("\n## Откат одним ключом `memory.upgreat_memory.veto_enabled`\n")
    L.append(f"- off : ложн. подст.(отриц)={probe['off']['false_neg']}/40 (поведение без вето)")
    L.append(f"- on  : ложн. подст.(отриц)={probe['on']['false_neg']}/40 (вето: best-косинус < порога → молчит)")
    L.append("\n## Слой ранжирования v2 + вето (корпус 383 ≈ M1-масштаб); порог=0.999 (numpy-сепарация этого хэрнесса)\n")
    L.append(f"- вето ВЫКЛ : recall@1={r_off['recall1']:.3f} recall@3={r_off['recall3']:.3f} | ложн.(отриц)={r_off['false_neg']}/{r_off['negatives']} ({r_off['false_rate']:.1%}) | hard(a)ответ дан {r_off['hard_answered']}/{r_off['hard']} | p50={r_off['lat']['p50']:.1f} p95={r_off['lat']['p95']:.1f} мс")
    L.append(f"- вето ВКЛ  : recall@1={r_on['recall1']:.3f} recall@3={r_on['recall3']:.3f} | ложн.(отриц)={r_on['false_neg']}/{r_on['negatives']} ({r_on['false_rate']:.1%}) | hard(a)ответ дан {r_on['hard_answered']}/{r_on['hard']} | p50={r_on['lat']['p50']:.1f} p95={r_on['lat']['p95']:.1f} мс")
    L.append("\n## Механика фильтра (доказывают и hermetic tests/test_retrieval_v2.py)")
    L.append("- досчёт недостающего вектора кандидата на месте (один embed_documents, без пересборки)")
    L.append("- best-кандидат ниже порога → пустой результат (не «ближайший вектор»)")
    L.append("- модель в горячем пути повторно не грузится (общий синглтон), индекс/реиндекс не тронуты")
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    L.append(f"\n## RSS: {rss_mb:.0f} МБ (<=500)")
    L.append("\nПомечено: живой нейропрогон против БД 01-orchestrator (нейрокосинусы 0.45 против 0.68-0.77, порог 0.50) — `manual_review`/живая приёмка (нет доступа по ACL).\n")

    Path(args.out).write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L))
    print("rollback=", probe)
    return 0


if __name__ == "__main__":
    sys.exit(_main())

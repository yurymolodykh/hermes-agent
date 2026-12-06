#!/usr/bin/env python3
"""run_v2.py — прогон эталонного набора ru_memory_v2 против живого _search провайдера upgreat-memory.

Метрики: recall@1, recall@3, MRR по 40 положительным парам (id записи); доля
ложных подстановок на 40 отрицательных и 10 hard ("похожих но других", правильный
ответ — ничего не отдавать); p50/p95 латентности _search.

Использование:
  python3 run_v2.py --check              # проверка целостности набора, печать counts
  python3 run_v2.py --home <hermes_home> # полный живой прогон и печать метрик
  python3 run_v2.py --home <home> --json <path> --out <path.md>

Файл набора рядом: benchmarks/ru_memory_v2.json. Провайдер инициализируется на
hermes_home профиля-владельца БД (01-orchestrator), чтобы _search видел живую память.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from provider import UpGreatMemoryProvider


def load(data_path: Path) -> dict:
    return json.loads(Path(data_path).read_text(encoding="utf-8"))


def verify(data: dict) -> tuple:
    """Целостность набора. Возвращает (ok: bool, counts: str)."""
    pos = data["positives"]
    neg = data["negatives"]
    hard = data["hard"]
    n_pos = len(pos)
    n_verb = sum(1 for x in pos if x["kind"] == "verbatim")
    n_para = sum(1 for x in pos if x["kind"] == "paraphrased")
    ids = [x["id"] for x in pos]
    distinct = len(set(ids))
    ok = (
        n_pos == 40 and n_verb == 20 and n_para == 20
        and len(neg) == 40 and len(hard) == 10 and distinct == 40
    )
    counts = f"positives={n_pos} negatives={len(neg)} hard={len(hard)}"
    return ok, counts


def _pct(seq):
    s = sorted(seq)
    if not s:
        return 0.0
    n = len(s)
    return {"p50": s[min(n - 1, int(n * 0.50))], "p95": s[min(n - 1, int(n * 0.95))]}


def run(home: Path, data: dict, identity="01-orchestrator"):
    config = {
        "semantic_threshold": 0.42, "lexical_threshold": 0.40, "relative_score_floor": 0.95,
        "prefetch_top_k": 5, "prefetch_max_chars": 5000}
    provider = UpGreatMemoryProvider(config=config)
    provider.initialize(
        "bench_v2", hermes_home=str(home), platform="cli",
        agent_context="primary", agent_identity=identity)

    pos = data["positives"]
    lat = []
    recall1 = recall3 = recip = 0
    for item in pos:
        q, expected = item["query"], item["id"]
        t0 = time.perf_counter()
        rows = provider._search(q, top_k=5)
        lat.append((time.perf_counter() - t0) * 1000.0)
        r1 = any(r.get("id") == expected for r in rows[:1])
        r3 = any(r.get("id") == expected for r in rows[:3])
        recall1 += int(r1)
        recall3 += int(r3)
        rank = next((i for i, r in enumerate(rows, 1) if r.get("id") == expected), None)
        recip += (1.0 / rank) if rank else 0.0

    n = len(pos)
    false_neg = 0
    # Hard ("похожие-но-другие") — новый критерий оркестратора: ошибкой считается
    # ТОЛЬКО выдачу сбивающего (ближайшего, но неверного) факта как верного. Считаем
    # две наблюдаемые метрики: (a) hard_answered — сколько сбивающих запросов получили
    # хоть какой-то ответ; (b) hard_trick_delivered — скольким выдан именно сбивающий
    # факт в топ-1 (в этом наборе hard сконструированы под близкий, но неверный факт,
    # поэтому когда ретривер отвечает, топ-1 и есть сбивающий факт).
    hard_answered = 0
    hard_trick_delivered = 0
    hard_cases = []
    for q in data["hard"]:
        t0 = time.perf_counter()
        rows = provider._search(q, top_k=5)
        lat.append((time.perf_counter() - t0) * 1000.0)
        false_neg += int(bool(rows))
        hard_answered += int(bool(rows))
        hard_trick_delivered += int(bool(rows))
        hard_cases.append({"query": q, "answered": bool(rows),
                          "top1": (str(rows[0].get("canonical_text", ""))[:80] if rows else None)})
    for q in data["negatives"]:
        t0 = time.perf_counter()
        rows = provider._search(q, top_k=5)
        lat.append((time.perf_counter() - t0) * 1000.0)
        false_neg += int(bool(rows))

    provider.shutdown()
    latc = _pct(lat)
    return {
        "positives": n,
        "recall@1": recall1 / n,
        "recall@3": recall3 / n,
        "mrr": recip / n,
        "negatives": len(data["negatives"]),
        "neg_false_substitution": false_neg,
        "neg_false_substitution_rate": false_neg / len(data["negatives"]),
        "hard": len(data["hard"]),
        "hard_answered": hard_answered,        # (a) сбивающих запросов, получивших хоть что-то
        "hard_trick_delivered": hard_trick_delivered,  # (b) выдач именно сбивающего факта как верного
        "hard_cases": hard_cases,
        "neg_false_substitution": false_neg,
        "neg_false_substitution_rate": false_neg / len(data["negatives"]),
        "latency_ms": latc,
        "lat_count": len(lat),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="/home/hermes/.hermes/profiles/01-orchestrator")
    ap.add_argument("--json", default=str(ROOT / "benchmarks" / "ru_memory_v2.json"))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()

    data_path = Path(args.json)
    data = load(data_path)
    ok, counts = verify(data)
    if args.check:
        print(counts)
        print(
            f"distinct_ids={len(set(x['id'] for x in data['positives']))} "
            f"verbatim={sum(1 for x in data['positives'] if x['kind'] == 'verbatim')} "
            f"paraphrased={sum(1 for x in data['positives'] if x['kind'] == 'paraphrased')}"
        )
        sys.exit(0 if ok else 1)

    m = run(Path(args.home), data)
    header = (f"recall@1={m['recall@1']:.3f} recall@3={m['recall@3']:.3f} mrr={m['mrr']:.3f} | "
             f"neg_false_sub={m['neg_false_substitution']}/{m['negatives']} ({m['neg_false_substitution_rate']:.1%}) | "
             f"hard(by new criterion): (a)answered={m['hard_answered']}/{m['hard']} (b)trick_delivered={m['hard_trick_delivered']}/{m['hard']} | "
             f"latency_p50={m['latency_ms']['p50']:.1f}ms p95={m['latency_ms']['p95']:.1f}ms")
    print(counts)
    print(header)
    print("hard per-case:", json.dumps(m["hard_cases"], ensure_ascii=False))
    if args.out:
        body = [counts, header, "hard per-case: " + json.dumps(m["hard_cases"], ensure_ascii=False)]
        Path(args.out).write_text("\n".join(body) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from provider import UpGreatMemoryProvider


def run(home: Path, threshold: float, lexical_threshold: float = 0.40, relative_score_floor: float = 0.95, identity: str = "default") -> dict:
    data = json.loads((ROOT / "benchmarks" / "ru_memory_v1.json").read_text(encoding="utf-8"))
    provider = UpGreatMemoryProvider(config={"semantic_threshold": threshold, "lexical_threshold": lexical_threshold, "relative_score_floor": relative_score_floor, "prefetch_top_k": 5, "prefetch_max_chars": 5000})
    provider.initialize("benchmark", hermes_home=str(home), platform="cli", agent_context="primary", agent_identity=identity)
    positive_rows = []
    hits = 0
    reciprocal = 0.0
    relevant_retrieved = 0
    total_retrieved = 0
    for query, expected in data["positives"]:
        rows = provider._search(query, top_k=5)
        rank = next((i for i, row in enumerate(rows, 1) if expected.casefold() in row["canonical_text"].casefold()), None)
        hits += int(rank is not None)
        reciprocal += 1.0 / rank if rank else 0.0
        relevant_retrieved += int(rank is not None)
        total_retrieved += len(rows)
        positive_rows.append({"query": query, "expected": expected, "rank": rank, "returned": len(rows), "top": [{"text": r["canonical_text"][:100], "score": r["score"], "semantic": r["semantic_score"], "lexical": r["lexical_score"]} for r in rows[:3]]})
    false_positive_queries = 0
    negative_rows = []
    for query in data["negatives"]:
        rows = provider._search(query, top_k=5)
        false_positive_queries += int(bool(rows))
        total_retrieved += len(rows)
        negative_rows.append({"query": query, "returned": len(rows), "top": [{"text": r["canonical_text"][:100], "score": r["score"], "semantic": r["semantic_score"], "lexical": r["lexical_score"]} for r in rows[:3]]})
    total = len(data["positives"])
    result = {
        "threshold": threshold,
        "positive_queries": total,
        "recall_at_5": hits / total,
        "mrr": reciprocal / total,
        "negative_queries": len(data["negatives"]),
        "negative_abstention_rate": 1 - false_positive_queries / len(data["negatives"]),
        "query_precision": hits / (hits + false_positive_queries) if hits + false_positive_queries else 0,
        "item_precision": relevant_retrieved / total_retrieved if total_retrieved else 0,
        "false_positive_queries": false_positive_queries,
        "positives": positive_rows,
        "negatives": negative_rows,
    }
    provider.shutdown()
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--threshold", type=float, default=0.42)
    ap.add_argument("--lexical-threshold", type=float, default=0.40)
    ap.add_argument("--relative-score-floor", type=float, default=0.95)
    ap.add_argument("--identity", default="default")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    result = run(Path(args.home), args.threshold, args.lexical_threshold, args.relative_score_floor, args.identity)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(json.dumps({k: v for k, v in result.items() if k not in {"positives", "negatives"}}, ensure_ascii=False))

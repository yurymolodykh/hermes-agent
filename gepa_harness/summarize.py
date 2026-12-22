"""Сводка по runs/: таблица вердиктов, holdout до/после, расход — для отчёта.

Использование: summarize.py <runs_dir> [<datasets_dir>]
Печатает markdown-таблицу и JSON-агрегат (среднее время/токены на навык).
"""
from __future__ import annotations

import json
import os
import sys

def main() -> int:
    runs = sys.argv[1]
    rows, agg = [], {"n": 0, "wall_s": 0.0, "total_tokens": 0, "requests": 0,
                     "accepted": 0, "rejected": 0, "error": 0}
    for sid in sorted(os.listdir(runs)):
        rp = os.path.join(runs, sid, "report.json")
        if not os.path.exists(rp):
            continue
        r = json.load(open(rp, encoding="utf-8"))
        u = r.get("usage") or {}
        hb = r.get("holdout_before") or {}
        ha = r.get("holdout_after") or {}
        v = r.get("verdict") or "error"
        rows.append({
            "id": sid, "verdict": v, "gate": r.get("gate_status", "-"),
            "before": round(hb.get("score") or 0.0, 3),
            "after": round(ha.get("score") or 0.0, 3),
            "wall_s": r.get("wall_s"), "tokens": u.get("total_tokens"),
            "requests": u.get("requests"), "reason": (r.get("verdict_reason") or "")[:120],
        })
        agg["n"] += 1
        agg["wall_s"] += r.get("wall_s") or 0
        agg["total_tokens"] += u.get("total_tokens") or 0
        agg["requests"] += u.get("requests") or 0
        if v == "принят":
            agg["accepted"] += 1
        elif v == "отклонён":
            agg["rejected"] += 1
        else:
            agg["error"] += 1

    print("| навык | вердикт | gate | holdout до | holdout после | время, с | токены | запросы |")
    print("|---|---|---|---|---|---|---|---|")
    for x in rows:
        print(f"| {x['id']} | {x['verdict']} | {x['gate']} | {x['before']} | "
              f"{x['after']} | {x['wall_s']} | {x['tokens']} | {x['requests']} |")
    n = max(1, agg["n"])
    print("\nAGGREGATE:", json.dumps({
        **agg,
        "wall_s": round(agg["wall_s"], 1),
        "per_skill_wall_s": round(agg["wall_s"] / n, 1),
        "per_skill_tokens": round(agg["total_tokens"] / n),
        "per_skill_requests": round(agg["requests"] / n, 1),
    }, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    sys.exit(main())

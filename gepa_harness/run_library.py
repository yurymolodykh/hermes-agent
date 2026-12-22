"""Запуск пилота/ночного прогона: параллельные воркеры по навыкам, сводка.

Использование:
  run_library.py skills.csv datasets_dir runs_dir --workers 2 --max-metric-calls 24
         [--time-cap 600] [--token-cap 150000] [--skip-done]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("skills_csv")          # header: id,path,dataset_json
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-metric-calls", type=int, default=24)
    ap.add_argument("--time-cap", type=int, default=600)
    ap.add_argument("--token-cap", type=int, default=150000)
    ap.add_argument("--skip-done", action="store_true")
    a = ap.parse_args()

    rows = [r for r in csv.DictReader(open(a.skills_csv))]
    all_usage = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0,
                 "total_tokens": 0, "judge_calls": 0}
    lock = threading.Lock()
    jobs = []

    def work(row):
        skill_dir = row["path"]
        ds = row["dataset_json"]
        out_dir = os.path.join(os.environ.get("GEPA_RUNS", "runs"), row["id"])
        rep = os.path.join(out_dir, "report.json")
        cmd = [sys.executable, os.path.join(os.path.dirname(__file__), "run_skill.py"),
               skill_dir, "--dataset", ds, "--out", out_dir,
               "--max-metric-calls", str(a.max_metric_calls),
               "--time-cap", str(a.time_cap), "--token-cap", str(a.token_cap)]
        if a.skip_done and os.path.exists(rep):
            return row["id"], "skipped", None, None
        proc = subprocess.run(cmd, capture_output=True, text=True)
        try:
            rep = json.load(open(os.path.join(out_dir, "report.json")))
            u = rep.get("usage") or {}
            with lock:
                for k in all_usage:
                    all_usage[k] += u.get(k, 0)
            return row["id"], rep.get("verdict") or "error", \
                rep.get("holdout_before", {}).get("score"), rep.get("holdout_after", {}).get("score")
        except Exception as exc:
            return row["id"], f"error:{type(exc).__name__}", None, None

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for row in rows:
            jobs.append(ex.submit(work, row))
        for fut in jobs:
            sid, verdict, before, after = fut.result()
            print(f"{sid}\t{verdict}\tbefore={before}\tafter={after}", flush=True)

    wall = time.time() - t0
    summary = {
        "skills_total": len(rows),
        "wall_s": round(wall, 1),
        "usage": all_usage,
        "per_skill_est_s": round(wall / max(1, len(rows)), 1),
        "per_skill_est_tokens": round(all_usage["total_tokens"] / max(1, len(rows))),
    }
    os.makedirs("logs", exist_ok=True)
    with open("logs/pilot_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("=== SUMMARY ===", json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()

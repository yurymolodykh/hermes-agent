"""Параллельная генерация проверочных наборов по CSV навыков (докатка: готовые пропускаются).

Использование: gen_all.py pilot30.csv --workers 3 [--tasks 12]
CSV-колонки: id,path,dataset_json
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("skills_csv")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--tasks", type=int, default=12)
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.skills_csv)))
    todo = [r for r in rows if not os.path.exists(r["dataset_json"])]
    print(f"всего {len(rows)}, генерируем {len(todo)} (готовые пропущены)", flush=True)
    t0 = time.time()
    ok = fail = 0

    def work(row):
        cmd = [sys.executable, os.path.join(HERE, "gen_dataset.py"),
               row["path"], "--out", row["dataset_json"], "--tasks", str(a.tasks)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode == 0:
            print(f"OK   {row['id']}: {p.stdout.strip()[:160]}", flush=True)
        else:
            print(f"FAIL {row['id']}: {(p.stderr or p.stdout)[-300:]}", flush=True)
        return p.returncode == 0

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for r in ex.map(work, todo):
            ok += int(r)
            fail += int(not r)

    print(json.dumps({"ok": ok, "fail": fail, "wall_s": round(time.time() - t0, 1)}))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

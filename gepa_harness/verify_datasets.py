#!/usr/bin/env python3
"""Проверка наборов: train и holdout не пересекаются (критерий 2).

Читает все datasets/<id>.json и проверяет для каждого навыка, что множества
input/id train и holdout не пересекаются, и что каждый набор имеет >=6 программных
(checker != rubric) задач. Возвращает rc=0 при полной чистоте, 1 при любом нарушении.

Использование: verify_datasets.py <datasets_dir>
"""
from __future__ import annotations

import json
import os
import sys


def check(path: str) -> int:
    rc = 0
    files = sorted(f for f in os.listdir(path) if f.endswith(".json"))
    if not files:
        print(f"нет json в {path}")
        return 1
    for f in files:
        ds = json.load(open(os.path.join(path, f), encoding="utf-8"))
        tr = ds.get("train", [])
        ho = ds.get("holdout", [])
        tr_keys = {t.get("id") for t in tr} | {t.get("input", "").strip().lower() for t in tr}
        ho_keys = {t.get("id") for t in ho} | {t.get("input", "").strip().lower() for t in ho}
        overlap = tr_keys & ho_keys
        prog = sum(1 for t in tr + ho if t.get("checker", {}).get("type") != "rubric")
        n = ds.get("n_tasks", len(tr) + len(ho))
        ok = not overlap and len(tr) > 0 and len(ho) > 0 and prog >= 10 * 0.6
        if not ok:
            rc = 1
        print(f"{f}: n={n} train={len(tr)} holdout={len(ho)} "
              f"overlap={'ЕСТЬ!' if overlap else 'нет'} prog={prog} "
              f"{'OK' if ok else 'FAIL'}")
    return rc


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else "datasets"
    sys.exit(check(d))

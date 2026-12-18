#!/usr/bin/env python3
"""Анализ measurements.json: сводка по колонкам + список на целевую пробу."""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
CAND = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
M = json.load(open(os.path.join(HERE, "measurements.json")))

def rowmap(d):
    if not d or "cols" not in d: return {}
    return {k: v for k, v in zip(d["cols"], d.get("row", []))}

probes = []
for t in sorted(M):
    cands = CAND[t]
    tot = rowmap(M[t].get("total"))
    smp = rowmap(M[t].get("sample"))
    if not tot or "err" in M[t]["total"]:
        print(f"### {t}: TOTAL ERR: {M[t]['total'].get('err','')[:120]}")
        continue
    total = int(tot["total"])
    print(f"### {t} (rows={total}, sample={smp.get('sample_n','?')})")
    for i, c in enumerate(cands):
        a = f"c{i}"
        tn = int(tot.get(f"{a}_nn", "0") or 0)
        sn = int(smp.get(f"{a}_nn", "0") or 0)
        if "err" in M[t]["sample"]:
            print(f"  {c['column']}: SAMPLE ERR")
            continue
        def g(k): return int(smp.get(f"{a}_{k}", "0") or 0)
        den = max(sn, 1)
        fmt = " ".join(f"{k}={g(k)}/{sn}" for k in ("email","phone","snils","fio","fio_multi","init","cyr","star","masklike"))
        print(f"  {c['column']:22s} [{c['type'][:18]:18s}] cats={'/'.join(c['cats']):8s} direct={int(c['direct_fio'])} total_nn={tn:8d} sample_nn={sn:3d} {fmt} mask={smp.get(f'{a}_mask','')}")
        if sn == 0 and tn > 0:
            probes.append((t, c["column"], tn))
print("\n=== PROBES NEEDED (sample empty, table non-empty):", len(probes))
for p in probes: print(" ", p)

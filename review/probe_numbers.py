"""Probe 6: recompute medians/derived numbers from the author's JSON artifacts."""
import json
import pathlib
import statistics

D = pathlib.Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_6c16a6cb/durable/t_a61becbc")
curve = json.loads((D / "ab-curve.json").read_text())
pool = json.loads((D / "probe-pool.json").read_text())

print("=== ab-curve.json: recompute declared medians from raw rep samples ===")
bad = []
for mode, routes in curve["per_mode"].items():
    for route, d in routes.items():
        rec_p50 = statistics.median(d["n8_p50_ms"])
        rec_max = statistics.median(d["n8_max_ms"])
        ok1 = abs(rec_p50 - d["n8_p50_median"]) < 1e-9
        ok2 = abs(rec_max - d["n8_max_median"]) < 1e-9
        if not (ok1 and ok2):
            bad.append((mode, route, rec_p50, d["n8_p50_median"], rec_max, d["n8_max_median"]))
        print(f"  {mode:9s} {route:9s} p50 recomputed={rec_p50:8.1f} declared={d['n8_p50_median']:8.1f} "
              f"{'OK' if ok1 else 'MISMATCH'} | max recomputed={rec_max:8.1f} declared={d['n8_max_median']:8.1f} "
              f"{'OK' if ok2 else 'MISMATCH'}")

print("\n=== consistency: per_mode medians vs per_rep rows ===")
per_rep = {}
for row in curve["per_rep"]:
    per_rep.setdefault(row["mode"], {}).setdefault(row["rep"], row["routes"])
for mode in curve["per_mode"]:
    for route in curve["per_mode"][mode]:
        vals = [per_rep[mode][r][route]["p50"] for r in sorted(per_rep[mode])]
        declared = curve["per_mode"][mode][route]["n8_p50_ms"]
        print(f"  {mode:9s} {route:9s} per_rep={vals} vs n8_p50_ms={declared} "
              f"{'OK' if vals == declared else 'MISMATCH'}")

# REPORT claim: status inline 48.9 / threaded 44.5, sessions 274.1/255.4, messages 93.8/89.2, search 871.6/949.6
print("\n=== REPORT claims (from parent metadata) vs artifact ===")
claims = {
    ("inline", "messages"): 93.8, ("inline", "search"): 871.6,
    ("inline", "sessions"): 274.1, ("inline", "status"): 48.9,
    ("threaded", "messages"): 89.2, ("threaded", "search"): 949.6,
    ("threaded", "sessions"): 255.4, ("threaded", "status"): 44.5,
}
for (mode, route), claimed in claims.items():
    actual = curve["per_mode"][mode][route]["n8_p50_median"]
    print(f"  {mode:9s} {route:9s} report={claimed:8.1f} artifact={actual:8.1f} "
          f"{'OK' if abs(claimed-actual)<1e-9 else 'MISMATCH'}")

print("\n=== probe-pool.json arithmetic ===")
print("  burst:", pool["burst"], "= sum(codes) =", sum(pool["codes"].values()),
      "OK" if pool["burst"] == sum(pool["codes"].values()) else "MISMATCH")
print("  workers:", pool["workers"], " max_queue_depth:", pool["offload_after"]["max_queue_depth"],
      " -> burst-workers =", pool["burst"] - pool["workers"])
print("  all 200s:", pool["codes"].get("200") == pool["burst"])
print("  counter submitted:", pool["offload_after"]["submitted"], "== burst:",
      pool["offload_after"]["submitted"] == pool["burst"])
print("  queue settled to 0:", pool["offload_after"]["queue_depth"] == 0)
print("  offload_before submitted==0:", pool["offload_before"]["submitted"] == 0)
print("  lat_p50 < lat_max:", pool["lat_p50_ms"] <= pool["lat_max_ms"])
print("  burst_wall >= lat_max:", pool["burst_wall_ms"] >= pool["lat_max_ms"])
print("  avg_wait sanity (p50/workers-ish):", pool["offload_after"]["avg_wait_ms"])
print("\nmismatches in curve medians:", bad if bad else "none")

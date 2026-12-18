# -*- coding: utf-8 -*-
"""Compatibility + rollback verification harness (card t_750e94f2).

Loads OLD (original.py) and NEW (diagnose.py) as separate modules under distinct
names, runs both on a fixed synthetic dataset, compares verdicts with emphasis
on incident_id continuity (history) and rollback determinism. Pure stdlib, no
network, no writes to any live system. Files are loaded by explicit path.
"""
import importlib.util
import hashlib
import json
import os
import sys

WS = "/home/hermes/.hermes/hermes-agent/.worktrees/t_750e94f2/candidate_release/candidate"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


OLD = load("diag_old", os.path.join(WS, "original.py"))
NEW = load("diag_new", os.path.join(WS, "diagnose.py"))

# ---------- fixed synthetic dataset ----------
# Each case: explicit, fixed inputs. No randomness.
# reason strings chosen to exercise: token count > 3, ё->е, punctuation, empty,
# different areas, shared failure across cards, repeats with same/different version.
CASES = [
    # card, kind, reason, area, locator, version, assignee
    ("a1", "transient", "Сбой диска",                    "storage", "fix://s1", "v1", "worker"),
    ("a2", "transient", "Ошибка записи диска номер один", "storage", "fix://s1", "v1", "worker"),
    ("a3", "transient", "ошибка записи диска номер один!", "storage", "fix://s1", "v1", "worker"),
    ("a4", "transient", "Ошибка записи диска номер два",  "storage", "fix://s1", "v1", "worker"),
    ("a5", "transient", "сбой диска ёлочка",              "storage", "fix://s1", "v1", "worker"),
    ("b1", "transient", "Сбой диска",                     "network", "fix://s1", "v1", "worker"),
    ("c1", "dependency", "не готова зависимость parent-X", "api",     "fix://s1", "v1", "worker"),
    ("d1", "needs_input", "неясная постановка или гейт",   "api",     "fix://s1", "v1", None),
    ("e1", "transient", "",                               "storage", "fix://missing", "v1", "nobody"),
    ("f1", "transient", "Сбой диска",                     "storage", "fix://missing", "v1", "worker"),
]

# Board used for shared-failure / history linkage checks.
base_sources = {"fix://s1"}
base_routes = {"worker"}
# history: prior episode on a different card, same reason+area (shared failure),
# and a prior episode on the SAME card (repeat).
history = [
    # (task_id, kind, reason, area, locator, version, assignee)
    ("a0", "transient", "Сбой диска", "storage", "fix://s1", "v1", "worker"),
]

from diag_old import Episode as EOLD, Board as BOLD
from diag_new import Episode as ENEW, Board as BNEW


def run_all(mod):
    res = []
    Ep, Bd = mod.Episode, mod.Board
    board = Bd(sources=set(base_sources), routes=set(base_routes),
              parents={"c1": [("p9", "running")]},
              history=[Ep(*h) for h in history])
    for (card, kind, reason, area, loc, ver, assignee) in CASES:
        ep = Ep(card, kind, reason, area, loc, ver, assignee)
        v = mod.diagnose(ep, board)
        res.append({
            "card": card, "cause": v.cause, "incident_id": v.incident_id,
            "new_work": v.new_work, "checks": v.checks,
            "norm": mod.normalize_cause(reason),
            "next_step": v.next_step,
        })
    return res


old_res = run_all(OLD)
new_res = run_all(NEW)

out = {
    "old": old_res,
    "new": new_res,
}

# ---------- compatibility diff ----------
diff = []
for o, n in zip(old_res, new_res):
    keys = ["cause", "new_work", "incident_id"]
    changed = {k: {"old": o[k], "new": n[k]} for k in keys if o[k] != n[k]}
    checks_diff = {k: {"old": o["checks"].get(k), "new": n["checks"].get(k)}
                   for k in set(o["checks"]) | set(n["checks"])
                   if o["checks"].get(k) != n["checks"].get(k)}
    norm_diff = {"old": o["norm"], "new": n["norm"]} if o["norm"] != n["norm"] else None
    if changed or checks_diff or norm_diff:
        diff.append({"card": o["card"], "changed": changed,
                     "checks_diff": checks_diff, "norm_diff": norm_diff})

out["compat_diff"] = diff

# ---------- incident_id compatibility statistics ----------
# For each card, is old incident_id == new incident_id?
id_compat = {o["card"]: {"old_id": o["incident_id"], "new_id": n["incident_id"],
                         "equal": o["incident_id"] == n["incident_id"]}
             for o, n in zip(old_res, new_res)}
n_id_equal = sum(1 for v in id_compat.values() if v["equal"])
out["incident_id_compat"] = {
    "equal_total": n_id_equal, "total": len(id_compat), "detail": id_compat}

# ---------- rollback determinism ----------
# Determinism check: running the SAME module twice on the SAME inputs yields
# identical verdicts (a precondition for a safe swap / rollback without drift).
def digest(res_list):
    h = hashlib.sha256()
    h.update(json.dumps(res_list, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return h.hexdigest()

old_d1 = run_all(OLD)
old_d2 = run_all(OLD)
new_d1 = run_all(NEW)
new_d2 = run_all(NEW)
out["rollback_determinism"] = {
    "old_run1": digest(old_d1), "old_run2": digest(old_d2),
    "old_same": old_d1 == old_d2,
    "new_run1": digest(new_d1), "new_run2": digest(new_d2),
    "new_same": new_d1 == new_d2,
}

# ---------- module-level test suites (both versions) ----------
# Re-run the shipped 4 unit tests against each version.
import unittest
def run_suite(mod, path):
    # Reload test module bound to this diagnose impl via sys.modules alias.
    spec = importlib.util.spec_from_file_location("diag_under_test", path)
    t = importlib.util.module_from_spec(spec)
    sys.modules["diag_under_test"] = t
    import types
    # patch 'diagnose' name inside test module by re-import under that alias
    sys.modules["diagnose"] = mod
    spec.loader.exec_module(t)
    stream = __import__("io").StringIO()
    r = unittest.TextTestRunner(stream=stream, verbosity=1).run(
        unittest.defaultTestLoader.loadTestsFromModule(t))
    return r.wasSuccessful(), r.testsRun, stream.getvalue()

sv_old, n_old, txt_old = run_suite(OLD, os.path.join(WS, "test_diagnose.py"))
sv_new, n_new, txt_new = run_suite(NEW, os.path.join(WS, "test_diagnose.py"))
out["suite"] = {
    "old_success": sv_old, "old_tests": n_old,
    "new_success": sv_new, "new_tests": n_new,
}

print(json.dumps(out, ensure_ascii=False, indent=2))

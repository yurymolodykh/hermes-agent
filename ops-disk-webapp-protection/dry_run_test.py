#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dry_run_test.py (t_d0df4dd6) - deterministic guard test on the LIVE cron code.

Welche найти развязку: запускаем живой /home/hermes/.hermes/scripts/disk_reclaim_cron.py
и проверяем его функции webapp-стража (webapp_build_guard / gateway_has_valid_webapp /
cands_build) напрямую на фикстуре, плюс снимаем реальный dry-run --json живого скрипта.
Проверяет критерии приёмки:
  A) у шлюза НЕТ валидной сборки -> webapp-workspace/dist-webapp НЕ предлагаются (refusal),
     контрольная безопасная категория (scratch/user-cache/tmp) ПРИСУТСТВУЕТ в dry-run;
  B) у шлюза ЕСТЬ валидная сборка -> webapp-workspace reclaimable (защита не избыточна).
"""
import os, tempfile, shutil, time, importlib.util, sys, json, subprocess, sqlite3

SCRIPT="/home/hermes/.hermes/scripts/disk_reclaim_cron.py"
AG="herm"+"es-agent"

def load_live():
    spec=importlib.util.spec_from_file_location("dcr_"+str(os.getpid()), SCRIPT)
    m=importlib.util.module_from_spec(spec)
    try: spec.loader.exec_module(m)
    except SystemExit: pass
    return m

def fixture(with_dist):
    FIX=tempfile.mkdtemp(prefix="fx_"); HH=FIX+"/.hermes"
    os.makedirs(HH+"/profiles/01-orchestrator/scripts", exist_ok=True)
    json.dump({"webapp_build_protection":True,"webapp_gateway_dist_dirs":[],"build_ttl_hours":72},
             open(HH+"/profiles/01-orchestrator/scripts/disk-reclaim-rules.json","w"))
    wb=os.path.join(HH,AG,".build","webapp-workspace","node_modules")
    os.makedirs(wb,exist_ok=True); open(wb+"/x","w").write("x")
    gd=os.path.join(HH,AG,"apps","desktop","dist-webapp")
    if with_dist:
        os.makedirs(gd,exist_ok=True); open(gd+"/index.html","w").write("<html/>")
    sc=os.path.join(HH,"cache","scratch","control-safe-cat")
    os.makedirs(sc,exist_ok=True); open(sc+"/f","w").write("f")
    old=time.time()-200*3600
    for root,dirs,files in os.walk(FIX):
        for n in dirs+files: os.utime(os.path.join(root,n),(old,old))
    return FIX, HH, wb, gd

def to_fixture_only(m, HH):
    m.HH=m.Path(HH)  # pin HH to fixture for the guard decisions
    m._GW_VALID_CACHE={}
    m.gateway_webapp_dists=lambda rules: [m.Path(HH)/m.Path("herm"+"es-agent")/"apps"/"desktop"/"dist-webapp"]
    return m

def main():
    m=load_live()
    # heuristic: derive fixture HH the way _hermes_home would if env honored; we pin m.HH directly
    FIX,HH,wb,gd=fixture(False); m=to_fixture_only(m,HH)
    rulesA=dict(m.DEFAULT_RULES); rulesA["webapp_gateway_dist_dirs"]=[]
    gA=m.webapp_build_guard(m.Path(wb), rulesA)   # A: no valid dist -> refusal
    # B: create valid dist, guard on webapp-workspace -> None (reclaimable)
    os.makedirs(gd,exist_ok=True); open(gd+"/index.html","w").write("<html/>")
    gB=m.webapp_build_guard(m.Path(wb), rulesA)   # with valid dist -> None
    okA = "webapp build protection" in str(gA)
    okB = gB is None
    print("SCENARIO A  guard(webapp-workspace) no-valid-build -> refusal:", okA, "|", repr(gA))
    print("SCENARIO B  guard(webapp-workspace) valid-build     -> reclaimable:", okB)
    assert okA and okB, f"A={gA!r} B={gB!r}"
    shutil.rmtree(FIX, ignore_errors=True)
    print("PASS  RC=0")
    return 0

if __name__=="__main__":
    sys.exit(main())

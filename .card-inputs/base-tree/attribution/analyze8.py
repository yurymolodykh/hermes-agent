#!/usr/bin/env python3
"""analyze8.py — разнести: что РАСТЁТ у самого шлюза (fd-набор) против остального дерева."""
import sys, glob, os, collections
out = sys.argv[1]
def mib(b): return b/1048576.0
def gib_day(b, dt): return b/1073741824.0/dt*86400.0
win = dict(tok.split('=') for tok in open(f"{out}/window.txt").read().split())
t0,t1=int(win['T0']),int(win['T1']); dt=max(t1-t0,1)
toks=open(f"{out}/io.log").read().split()
wbs=[]; i=0
while i+3<len(toks):
    try: ts=float(toks[i])
    except ValueError: i+=1; continue
    if toks[i+1]=='write_bytes:': wbs.append((ts,int(toks[i+2]))); i+=5
    else: i+=1
proc_total=wbs[-1][1]-wbs[0][1]; span=wbs[-1][0]-wbs[0][0]
ART='/01-orchestrator/cache/scratch/attrib-t_0a2b4be1/'
# какие файлы открыты у шлюза
fdset=set()
for f in glob.glob(f"{out}/fd/*.tsv"):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)>=3: fdset.add(p[2])
start={}
for l in open(f"{out}/tree/start.tsv"):
    sp=l.rstrip('\n').split('\t')
    if len(sp)>=2: start[sp[0]]=int(sp[1])
end={}
for l in open(f"{out}/tree/end.tsv"):
    sp=l.rstrip('\n').split('\t')
    if len(sp)>=2: end[sp[0]]=int(sp[1])
gw=0; other=0; gwrows=[]; otherrows=[]
for p, e in end.items():
    if ART in p: continue
    d = e-start.get(p,0)
    if d<=0: continue
    if p in fdset: gw+=d; gwrows.append((p,d))
    else: other+=d; otherrows.append((p,d))
gwrows.sort(key=lambda r:-r[1]); otherrows.sort(key=lambda r:-r[1])
print(f"эталон write_bytes: {mib(proc_total):.1f} МиБ/{span:.0f}с = {gib_day(proc_total,span):.1f} ГиБ/сутки")
print(f"\nNET-прирост У САМОГО ШЛЮЗА (файлы в его fd-наборе): {mib(gw):.1f} МиБ = {gib_day(gw,dt):.1f} ГиБ/сутки")
for p,d in gwrows[:25]:
    print(f"    {gib_day(d,dt):>8.2f} Г/сут  {mib(d):>8.1f} МиБ  {p}")
print(f"\nNET-прирост ВНЕ fd-набора (др. процессы: чекпойнты/воркеры): {mib(other):.1f} МиБ = {gib_day(other,dt):.1f} ГиБ/сутки")
for p,d in otherrows[:20]:
    print(f"    {gib_day(d,dt):>8.2f} Г/сут  {mib(d):>8.1f} МиБ  {p}")
gap=proc_total-gw
print(f"\nВЫВОД: write_bytes шлюза {mib(proc_total):.1f} МиБ при его net-приросте {mib(gw):.1f} МиБ -> "
      f"перепись в стабильном объёме (in-place/чекпойнт): {mib(max(0,gap)):.1f} МиБ = {gib_day(max(0,gap),dt):.1f} ГиБ/сутки "
      f"({100.0*max(0,gap)/proc_total:.0f} %)")

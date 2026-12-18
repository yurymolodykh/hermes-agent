#!/usr/bin/env python3
"""analyze4.py — WAL/база: серия размеров по дереву (new_*.tsv) и fd, оценка переписи."""
import sys, glob, os, collections
out = sys.argv[1]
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
print(f"эталон: {proc_total/1048576:.1f} МиБ/{span:.0f}с = {gib_day(proc_total,span):.1f} ГиБ/сутки\n")

# серии размеров по времени из new_*.tsv (каждый новый файл = рост WAL до текущего размера)
# файл, встреченный в нескольких new_* с бо´льшим размером = в него писали
rows=[]
for f in sorted(glob.glob(f"{out}/tree/new_*.tsv")):
    ts=int(os.path.basename(f).split('_')[1].split('.')[0])
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)<3: continue
        path,size=p[0],int(p[1])
        rows.append((ts,path,size))
# накопленная дельта роста для каждого пути (появления с растущим размером)
# WAL: после чекпойнта размер сбрасывается -> считаем сумму положительных шагов между соседними t
per=collections.defaultdict(list)
for ts,path,size in rows:
    per[path].append((ts,size))
print("=== ТОП активных файлов: сумма положительных приростов размера между обходами (реальная запись) ===")
res=[]
for path,snaps in per.items():
    snaps.sort()
    g=sum(max(0,snaps[i][1]-snaps[i-1][1]) for i in range(1,len(snaps)))
    mx=max(s for _,s in snaps)
    res.append((path,g,mx,len(snaps)))
res.sort(key=lambda r:-r[1])
tot=sum(r[1] for r in res)
print(f"сумма '+' приростов по всем путям: {tot/1048576:.1f} МиБ")
for path,g,mx,n in res[:30]:
    if g>0:
        print(f"  {gib_day(g,dt):>8.2f} Г/сут  +{g/1048576:>8.1f} МиБ  max={mx}  n={n}  {path}")
print("\n(примечание: '+' прирост по дереву фиксирует WAL-перепись только когда WAL успел вырасти "
      "до чекпойнта; если чекпойнт чаще интервала обхода 30с — часть переписи в интервалах теряется)")

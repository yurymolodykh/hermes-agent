#!/usr/bin/env python3
"""analyze6.py — траектория размеров WAL и state.db по 50 fd-срезам (чекпойнт-циклы)."""
import glob, collections
files=[p for p in glob.glob('fd/*.tsv')]
# для ключевых WAL
want_sub=['state.db-wal']
per=collections.defaultdict(list)
for f in sorted(files):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)<4: continue
        path=p[2]
        if 'state.db-wal' in path or path.endswith('kanban.db-wal'):
            sm=p[3].split()
            if len(sm)<2: continue
            per[path].append((float(p[0]),int(sm[0])))
for path,snaps in per.items():
    snaps.sort()
    # количество полных чекпойнт-перезаписей: резких падений размера
    drops=0; grows=0; maxdrop=0
    for i in range(1,len(snaps)):
        d=snaps[i][1]-snaps[i-1][1]
        if d<0: drops+=1; maxdrop=max(maxdrop,-d)
        if d>0: grows+=1
    hi=max(s for _,s in snaps); lo=min(s for _,s in snaps)
    print(f"{path.split('/profiles/')[-1] if '/profiles/' in path else path}")
    print(f"   samples={len(snaps)}  hi={hi}  lo={lo}  drops={drops}  grows={grows}  maxdrop={maxdrop}")

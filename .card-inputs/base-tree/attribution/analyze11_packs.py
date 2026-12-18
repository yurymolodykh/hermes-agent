import collections
import glob

per = collections.defaultdict(set)
size = {}
import sys
DATA = (sys.argv[1] if len(sys.argv) > 1 else "data").rstrip("/")
for f in sorted(glob.glob(f"{DATA}/tree/*.tsv")):
    for line in open(f):
        p = line.rstrip("\n").split("\t")
        if len(p) != 3 or not p[0].endswith(".pack"):
            continue
        per[p[0]].add(p[2])
        size[p[0]] = int(p[1])
rows = []
for p, m in per.items():
    rw = max(0, len(m) - 1) * size[p]
    rows.append((rw, size[p], len(m), p))
rows.sort(reverse=True)
total = sum(r[0] for r in rows)
print(f"pack-файлов с перезаписью: {sum(1 for r in rows if r[0])}; различных .pack в снимках: {len(rows)}")
print(f"суммарная перезапись pack за окно: {total / 1048576:.1f} МиБ")
for rw, sz, nm, p in rows[:6]:
    if rw:
        print(f"  {p.split('profiles/')[-1].split('/checkpoints')[0]:26s} {sz / 1048576:8.1f} МиБ × {nm - 1:2d} перезапись = {rw / 1048576:9.1f} МиБ")

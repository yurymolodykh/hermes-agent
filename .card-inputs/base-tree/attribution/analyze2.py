#!/usr/bin/env python3
"""analyze2.py — атрибуция через WAL-переписи + tree-дельта (фикс io.log в одну строку)."""
import sys, os, glob, collections, itertools

out = sys.argv[1]
def mib(b): return b / 1048576.0
def gib_day(b, dt): return b / 1073741824.0 / dt * 86400.0

# --- окно ---
win = dict(tok.split('=') for tok in open(f"{out}/window.txt").read().split())
t0, t1 = int(win['T0']), int(win['T1'])
dt = max(t1-t0, 1)

# --- эталон процесса: write_bytes из io.log (вся строка — токены через пробел) ---
toks = open(f"{out}/io.log").read().split()
# последовательность: ts write_bytes: N cancelled_write_bytes: N [repeat] — 5 токенов/сэмпл
wbs = []
i = 0
while i+3 < len(toks):
    try:
        ts = float(toks[i])
    except ValueError:
        i += 1; continue
    if toks[i+1] == 'write_bytes:':
        wbn = int(toks[i+2]); wbs.append((ts, wbn)); i += 5
    else:
        i += 1
wb_ts_first, wb_first = wbs[0]
wb_ts_last, wb_last = wbs[-1]
proc_total = wb_last - wb_first
proc_span = wb_ts_last - wb_ts_first

print("=== ЭТАЛОН ПРОЦЕССА (write_bytes) ===")
print(f"window: T0={t0} T1={t1} dt={dt}s  samples={win.get('samples')}")
print(f"io.log span: {wb_ts_first:.0f}..{wb_ts_last:.0f} = {proc_span:.0f}s")
print(f"write_bytes delta: {proc_total/1e6:.1f} МБ = {mib(proc_total):.1f} МиБ за {proc_span:.0f}с")
print(f"  = {proc_total/proc_span/1048576:.3f} МиБ/с = {gib_day(proc_total, proc_span):.1f} ГиБ/сутки")

# --- fd-снимки: path -> {ts: maxsize} ---
print("\n=== WAL/БАЗЫ: прирост размера по fd (переписи, усечение чекпойнтом) ===")
per = collections.defaultdict(dict)
for f in sorted(glob.glob(f"{out}/fd/*.tsv"), key=lambda p: int(os.path.basename(p).split('.')[0])):
    for line in open(f):
        p = line.rstrip('\n').split('\t')
        if len(p) < 5: continue
        ts, path, size = p[0], p[2], p[3]
        try: size = int(size); ts = float(ts)
        except ValueError: continue
        if size > per[path].get(ts, -1): per[path][ts] = size

# отсортируем пути по суммарному приросту
growth_rows = []
for path, snaps in per.items():
    ss = sorted(snaps)
    # положительные приращения между тс (WAL растёт между чекпойнтами)
    g = sum(max(0, snaps[b]-snaps[a]) for a,b in itertools.pairwise(ss))
    # и общий диапазон (макс-мин) как оценка остаточной переписи
    rng = snaps[ss[-1]] - snaps[ss[0]] if len(ss)>=2 else 0
    growth_rows.append((path, g, rng, len(ss)))
growth_rows.sort(key=lambda r: -r[1])

# из всех путей покажем те, что с ненулевым ростом или большие
fd_total_growth = sum(r[1] for r in growth_rows)
print(f"Сумма позитивных приращений по fd: {mib(fd_total_growth):.1f} МиБ")
for path, g, rng, n in growth_rows[:40]:
    if g > 0:
        print(f"  {gib_day(g,dt):>9.2f} Г/сут  +{mib(g):>9.1f} МиБ/окно  (rng={rng} b, n={n})  {path}")
print("  ... (только >0)")

# --- tree дельты start->end для touch-файлов ---
print("\n=== ФАЙЛЫ МИМО fd: net дельта start->end (у только-писавшихся) ===")
start = {}
for l in open(f"{out}/tree/start.tsv"):
    sp = l.rstrip('\n').split('\t')
    if len(sp)>=2: start[sp[0]]=int(sp[1])
end = {}
for l in open(f"{out}/tree/end.tsv"):
    sp = l.rstrip('\n').split('\t')
    if len(sp)>=2: end[sp[0]]=int(sp[1])
touched = set()
for f in glob.glob(f"{out}/tree/new_*.tsv"):
    for l in open(f):
        if '\t' in l: touched.add(l.split('\t')[0])

tree_rows = []
for p in touched:
    if p in per: continue
    d = end.get(p,0) - start.get(p,0)
    s0 = start.get(p)
    if d > 0:
        tree_rows.append((p, d, 'tree+'))
    elif d < 0:
        tree_rows.append((p, -d, 'tree-del'))
    elif s0 is None and p in end:
        tree_rows.append((p, end[p], 'tree-new'))
tree_rows.sort(key=lambda r: -r[1])
tree_total = sum(r[1] for r in tree_rows)
print(f"Сумма |дельта| по touch-файлам: {mib(tree_total):.1f} МиБ; {len(tree_rows)} файлов")
for path, b, src in tree_rows[:50]:
    print(f"  {gib_day(b,dt):>9.2f} Г/сут  {mib(b):>9.1f} МиБ/окно  {src:<8} {path}")

# --- журнал ---
j = int(open(f"{out}/journal_bytes_interval.txt").read().strip() or 0)
print(f"\n=== журнал службы ===\njournal_bytes за окно: {j} Б = {gib_day(j,dt):.2f} Г/сут; disk-usage: " +
      open(f"{out}/journal_disk_usage_start.txt").read().strip().split()[0])

explained = fd_total_growth + tree_total + j
print("\n=== СВОДКА ===")
print(f"эталон write_bytes: {mib(proc_total):.1f} МиБ/окно")
print(f"объяснено (fd-рост+tree-дельта+journal): {mib(explained):.1f} МиБ ({100.0*explained/proc_total:.0f} %)")
print(f"необъяснено: {mib(max(0,proc_total-explained)):.1f} МиБ ({100.0*max(0,proc_total-explained)/proc_total:.0f} %) — "
      f"перепись в WAL/снимки, размер файла не растёт (чекпойнт усекает)")

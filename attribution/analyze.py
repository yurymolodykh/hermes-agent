#!/usr/bin/env python3
"""analyze.py OUTDIR — таблица атрибуции из снимков sample.sh.

Логика:
- fd-снимки: для каждого пути на каждый момент берём max size среди fd,
  суммируем только ПОЛОЖИТЕЛЬНЫЕ приращения (рост WAL/db между чекпойнтами;
  усечение WAL при чекпойнте даёт недооценку — сверяем с io.log).
- io.log: write_bytes процесса = эталон полного потока за окно.
- tree/new_*.tsv: файлы, писанные мимо открытых fd (краткосрочные open/write/close).
- journal_bytes_interval.txt: поток журнала службы за окно.
Вывод: таблица файл -> МиБ/окно -> ГиБ/сутки, сумма против эталона, % необъяснённого.
"""
import sys, os, glob, collections, itertools

out = sys.argv[1]

def mib(b): return b / 1048576.0
def gib_day(b, dt): return b / 1073741824.0 / dt * 86400.0

# окно
win = dict(l.strip().split('=') for l in open(f"{out}/window.txt") if '=' in l)
t0, t1 = int(win['T0']), int(win['T1'])
dt = max(t1 - t0, 1)

# эталон процесса
io = [l.split() for l in open(f"{out}/io.log") if l.strip()]
wb = [(float(l[0]), int(l[1].split(':')[1])) for l in io if l[1].startswith('write_bytes')]
proc_total = wb[-1][1] - wb[0][1] if len(wb) >= 2 else 0

# fd-снимки: path -> [(ts, maxsize)]
per = collections.defaultdict(dict)
for f in sorted(glob.glob(f"{out}/fd/*.tsv"), key=lambda p: int(os.path.basename(p).split('.')[0])):
    for line in open(f):
        parts = line.rstrip('\n').split('\t')
        if len(parts) < 5: continue
        ts, fd, path, size, mtime = parts[0], parts[1], parts[2], parts[3], parts[4]
        try: size = int(size)
        except ValueError: continue
        ts = float(ts)
        if size > per[path].get(ts, -1): per[path][ts] = size

rows = []
for path, snaps in per.items():
    ts_sorted = sorted(snaps)
    growth = sum(max(0, snaps[b] - snaps[a]) for a, b in itertools.pairwise(ts_sorted))
    if growth > 0:
        rows.append((path, growth, 'fd'))
# дерево: приращения net start->end для файлов, помеченных в new_*
start = {l.split('\t')[0]: int(l.split('\t')[1]) for l in open(f"{out}/tree/start.tsv") if '\t' in l}
end = {l.split('\t')[0]: int(l.split('\t')[1]) for l in open(f"{out}/tree/end.tsv") if '\t' in l}
touched = set()
for f in glob.glob(f"{out}/tree/new_*.tsv"):
    for l in open(f):
        if '\t' in l: touched.add(l.split('\t')[0])
for p in touched:
    if p in per: continue
    d = end.get(p, 0) - start.get(p, 0)
    if d > 0: rows.append((p, d, 'tree'))
    elif p not in start and p in end: rows.append((p, end[p], 'tree-new'))

try:
    journal = int(open(f"{out}/journal_bytes_interval.txt").read().strip())
except Exception:
    journal = 0
if journal: rows.append(('journalctl --user -u hermes-gateway', journal, 'journal'))

rows.sort(key=lambda r: -r[1])
explained = sum(r[1] for r in rows)
print(f"окно: {dt} с; процесс (write_bytes): {mib(proc_total):.1f} МиБ = {gib_day(proc_total, dt):.1f} ГиБ/сутки")
print(f"{'ГиБ/сутки':>10}  {'МиБ/окно':>10}  src    файл")
for path, b, src in rows:
    if b < 1048576 * 0.01: continue
    print(f"{gib_day(b, dt):>10.2f}  {mib(b):>10.2f}  {src:<6} {path}")
print(f"{'-'*60}")
print(f"{gib_day(explained, dt):>10.2f}  {mib(explained):>10.2f}  ИТОГО объяснено")
if proc_total:
    print(f"необъяснённое: {mib(max(0, proc_total-explained)):.1f} МиБ "
          f"({100.0*max(0, proc_total-explained)/proc_total:.1f} % потока процесса)")

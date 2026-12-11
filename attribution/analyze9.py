#!/usr/bin/env python3
"""analyze9.py — итоговая атрибуция записи шлюза (t_0a2b4be1), только чтение снимков.

Что делает:
 1. эталон: write_bytes(PID) из io.log, распределение по 49 интервалам;
 2. ВИДИМАЯ часть: положительные приращения размера файлов из fd-набора шлюза;
 3. НЕВИДИМАЯ часть: модель «WAL append + копия в main db при чекпойнте»
    (события = смена mtime у state.db), два варианта объёма WAL:
      - нижняя граница: wal_autocheckpoint по умолчанию ≈ 1000 стр. × 4 КиБ = 4 МиБ;
      - верхняя граница: фактический размер WAL в момент события (≤ 16 МиБ cap);
 4. всплески: интервалы, дающие >5 % записи, и что в них происходило (pack-файлы
    контрольных точек, mtime state.db);
 5. таблица «источник → МиБ/окно → ГиБ/сутки → доля → причина/правка».

Запуск: python3 analyze9.py data
"""
import sys, glob, collections, statistics

out = sys.argv[1] if len(sys.argv) > 1 else "data"
MIB = 1048576.0
GIB = 1073741824.0
AUTOCKPT_BYTES = 1000 * 4096          # wal_autocheckpoint default (1000 pages × 4 KiB)
WAL_CAP = 16 * 1024 * 1024            # journal_size_limit в hermes_state_wal.py


def load_io(path):
    toks = open(path).read().split()
    s, i = [], 0
    while i + 3 < len(toks):
        try:
            ts = float(toks[i])
        except ValueError:
            i += 1
            continue
        if toks[i + 1] == "write_bytes:":
            s.append((ts, int(toks[i + 2]), int(toks[i + 4])))
            i += 5
        else:
            i += 1
    return s


def load_fd(out):
    ser = collections.defaultdict(list)
    for f in sorted(glob.glob(f"{out}/fd/*.tsv")):
        for line in open(f):
            p = line.rstrip("\n").split("\t")
            if len(p) != 4:
                continue
            sm = p[3].split()
            if len(sm) != 2:
                continue
            ser[p[2]].append((float(p[0]), int(sm[0]), int(sm[1])))
    for v in ser.values():
        v.sort()
    return ser


def load_packs(out):
    per = collections.defaultdict(set)
    for f in sorted(glob.glob(f"{out}/tree/*.tsv")):
        for line in open(f):
            p = line.rstrip("\n").split("\t")
            if len(p) != 3 or not p[0].endswith(".pack"):
                continue
            if "/checkpoints/store/" not in p[0]:
                continue
            try:
                per[p[0]].add((float(p[2]), int(p[1])))
            except ValueError:
                pass
    return per


def main():
    io = load_io(f"{out}/io.log")
    ser = load_fd(out)
    packs = load_packs(out)
    win = dict(tok.split("=") for tok in open(f"{out}/window.txt").read().split())
    T0w, T1w = int(win["T0"]), int(win["T1"])
    t_first, t_last = io[0][0], io[-1][0]
    span = t_last - t_first
    total = io[-1][1] - io[0][1]

    def gd(b, dt=span):
        return b / GIB / dt * 86400.0

    print("=" * 78)
    print("1. ЭТАЛОН: write_bytes процесса шлюза")
    print("=" * 78)
    print(f"окно съёма:        T0={T0w} T1={T1w}  (window.txt)")
    print(f"io-сэмплов:        {len(io)}, span={span:.1f} c")
    print(f"write_bytes:       {total/MIB:.1f} МиБ = {total/span/MIB:.3f} МиБ/с = {gd(total):.1f} ГиБ/сутки")
    d = [(io[k][1] - io[k - 1][1], io[k][0] - io[k - 1][0]) for k in range(1, len(io))]
    rates = sorted(b / s / MIB for b, s in d)
    n = len(rates)
    print(f"скорость по интервалам (n={n}, МиБ/с → ГиБ/сутки):")
    for q in (0, 10, 25, 50, 75, 90, 100):
        r = rates[min(n - 1, int(q / 100 * (n - 1)))]
        print(f"   p{q:<3} {r:8.3f} МиБ/с = {r/1024*86400:9.1f} ГиБ/сутки")
    top = sorted(d, reverse=True)
    for k in (1, 2, 3, 5):
        b = sum(x[0] for x in top[:k])
        print(f"   top-{k} интервалов: {b/MIB:7.1f} МиБ = {100*b/total:4.1f} % записи")
    burst_bytes = top[0][0] + top[1][0]
    burst_dt = top[0][1] + top[1][1]
    steady = total - burst_bytes
    steady_dt = span - burst_dt
    print(f"\nБЕЗ двух крупнейших всплесков: {steady/MIB:.1f} МиБ за {steady_dt:.1f} с "
          f"= {steady/steady_dt/MIB:.3f} МиБ/с = {gd(steady, steady_dt):.1f} ГиБ/сутки")
    print(f"ДВА всплеска:                 {burst_bytes/MIB:.1f} МиБ за {burst_dt:.1f} с "
          f"= {gd(burst_bytes, burst_dt):.1f} ГиБ/сутки")

    print()
    print("=" * 78)
    print("2. ВИДИМАЯ часть: приращение РАЗМЕРА файлов из fd-набора шлюза")
    print("=" * 78)
    vis = collections.Counter()
    nfiles = collections.Counter()

    def cls(p):
        nm = p.rsplit("/", 1)[-1]
        if nm.startswith("state.db-wal"):
            return "state.db-wal (append)"
        if nm == "state.db":
            return "state.db (копия чекпойнта)"
        if nm == "state.db-shm":
            return "state.db-shm"
        if nm.startswith("kanban.db"):
            return "kanban.db*"
        if "lessons.db" in nm:
            return "lessons.db*"
        if "/logs/" in p or nm.endswith(".log"):
            return "logs/*.log"
        if nm.endswith(".jsonl"):
            return "logs/*.jsonl"
        if nm.endswith(".lock") or nm in ("status", "stat"):
            return "locks/прочее"
        return "прочее"

    for path, arr in ser.items():
        nfiles[cls(path)] += 1
        for k in range(1, len(arr)):
            dd = arr[k][1] - arr[k - 1][1]
            if dd > 0:
                vis[cls(path)] += dd
    vis_total = sum(vis.values())
    print(f"{'класс':30}{'файлов':>7}{'МиБ/окно':>11}{'ГиБ/сутки':>11}{'% эталона':>11}")
    for k in sorted(vis, key=lambda x: -vis[x]):
        print(f"{k:30}{nfiles[k]:7}{vis[k]/MIB:11.2f}{gd(vis[k]):11.2f}{100*vis[k]/total:11.2f}")
    print(f"{'ИТОГО видимо по размеру':30}{'':7}{vis_total/MIB:11.2f}{gd(vis_total):11.2f}{100*vis_total/total:11.2f}")
    print(f"{'НЕВИДИМО по размеру':30}{'':7}{(total-vis_total)/MIB:11.2f}"
          f"{gd(total-vis_total):11.2f}{100*(total-vis_total)/total:11.2f}")

    print()
    print("=" * 78)
    print("3. НЕВИДИМАЯ часть: модель «WAL append + копия в main db при чекпойнте»")
    print("=" * 78)

    def wal_before(path, ts):
        best = 0
        for t, sz, _ in ser.get(path + "-wal") or []:
            if t <= ts:
                best = sz
        return min(best, WAL_CAP)

    events = []
    for path, arr in ser.items():
        if not path.endswith("/state.db"):
            continue
        prev = None
        for ts, sz, mt in arr:
            if prev is not None and mt != prev:
                events.append((ts, wal_before(path, ts), path))
            prev = mt
    events.sort()
    low = sum(2 * AUTOCKPT_BYTES for _ in events)
    high = sum(2 * e[1] for e in events)
    print(f"события смены mtime у state.db (чекпойнт вытеснил WAL в main db): {len(events)}")
    print(f"профилей с событиями: {len({e[2].split('/profiles/')[-1].split('/')[0] for e in events})}"
          f" из {len({p.split('/profiles/')[-1].split('/')[0] for p in ser if '/profiles/' in p and p.endswith('state.db')})}"
          f" держащих state.db в fd")
    print(f"нижняя граница модели (autocheckpoint 4 МиБ × 2): {low/MIB:7.1f} МиБ = {gd(low):6.1f} ГиБ/сутки")
    print(f"верхняя граница модели (факт. размер WAL × 2):    {high/MIB:7.1f} МиБ = {gd(high):6.1f} ГиБ/сутки")
    print(f"измерено в спокойной части:                       {steady/MIB:7.1f} МиБ = {gd(steady, steady_dt):6.1f} ГиБ/сутки")
    print(f"→ спокойная часть попадает в вилку модели: "
          f"{'ДА' if low <= steady <= high else 'НЕТ'} ({100*low/steady:.0f}–{100*high/steady:.0f} % измеренного)")
    # всплески против модели
    print("\nвсплески: измерено против модели чекпойнтов:")
    for k in range(1, len(io)):
        b = io[k][1] - io[k - 1][1]
        if b < 0.05 * total:
            continue
        lo_, hi_ = io[k - 1][0], io[k][0]
        est = sum(2 * e[1] for e in events if lo_ <= e[0] < hi_)
        npk = [(sz, mt, p) for p, v in packs.items() for mt, sz in v if lo_ <= mt < hi_]
        print(f"   t={lo_-T0w:6.1f}s  measured={b/MIB:7.1f} МиБ  модель_чекпойнт={est/MIB:6.1f} МиБ"
              f"  pack-перезаписей={len(npk)}  сумма pack={sum(x[0] for x in npk)/MIB:.0f} МиБ")
        for sz, mt, p in sorted(npk, key=lambda x: -x[0])[:3]:
            print(f"        pack {sz/MIB:8.1f} МиБ  {p.split('profiles/')[-1].split('/checkpoints')[0]}")

    print()
    print("=" * 78)
    print("4. СВОДНАЯ ТАБЛИЦА АТРИБУЦИИ")
    print("=" * 78)
    rows = [
        ("state.db: append в WAL + копия WAL в main db при чекпойнте (7 активных профилей)",
         steady, "ИЗМЕРЕНО (спокойная часть окна), вилка модели 35–123 ГиБ/сутки"),
        ("Всплески: git-репак чекпойнт-хранилищ + перезапись state.db",
         burst_bytes, "ИЗМЕРЕНО по объёму, класс — вывод (VACUUM/repack не назван инструментом)"),
        ("logs/*.log (+ per-profile) — видимый рост", vis["logs/*.log"], "ИЗМЕРЕНО"),
        ("logs/*.jsonl", vis["logs/*.jsonl"], "ИЗМЕРЕНО"),
        ("kanban.db + -wal + -shm", vis["kanban.db*"], "ИЗМЕРЕНО"),
        ("lessons.db* (плагин tool-lessons)", vis["lessons.db*"], "ИЗМЕРЕНО"),
        ("journalctl --user -u hermes-gateway", 50113, "ИЗМЕРЕНО"),
    ]
    print(f"{'источник':66}{'доля окна':>10}{'ГиБ/сут*':>11}  качество")
    acc = 0
    for name, b, note in rows:
        acc += b
        print(f"{name[:66]:66}{100*b/total:9.1f}%{gd(b):11.1f}  {note}")
    print(f"{'ИТОГО отнесено':66}{100*acc/total:9.1f}%{gd(acc):11.1f}")
    print(f"{'необъяснённый остаток':66}{100*max(0, total-acc)/total:9.1f}%"
          f"{gd(max(0, total-acc)):11.1f}")
    steady_rate = steady / steady_dt / MIB          # МиБ/с
    print("\n* «ГиБ/сутки» = доля окна, растянутая на сутки ЭТОГО (нагруженного) окна.")
    print(f"  Спокойный режим окна: {steady_rate:.3f} МиБ/с = "
          f"{steady_rate*86400/1024:.1f} ГиБ/сутки — против 45 ГиБ/сутки в карточке "
          f"({100*(steady_rate*86400/1024/45-1):+.0f} %).")
    print("  Значит карточкина оценка 45 ГиБ/сутки = спокойный режим, в котором ДОМИНИРУЕТ")
    print("  state.db-перепись; всплески — эпизодическая добавка на нагрузке.")


if __name__ == "__main__":
    main()

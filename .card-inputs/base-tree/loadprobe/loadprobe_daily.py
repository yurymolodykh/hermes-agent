#!/usr/bin/env python3
"""
loadprobe_daily.py — суточная сводка замера нагрузки (04:40).

Читает data/loadprobe-YYYY-MM-DD.csv за указанные сутки и пишет summary/loadprobe-summary-<day>.md.

Содержит (критерии 3 и 4):
  - медиану и пик по часам для CPU шлюза и load;
  - топ-3 источника по CPU (из data/sources-<day>.tsv);
  - число окон обслуживания и потерянных минут (по событиям type=maintenance);
  - каждый пик load > 8 подписан соседним маркером события (events/events-<day>.tsv)
    либо пометкой «без маркера»;
  - сравнение двух предыдущих суток к этой, если они есть (критерий 4): медианы
    CPU шлюза и load, число строк.

Сводка — по суткам, закрывающимся в 04:40 МСК следующего дня, если day=auto:
собирает срез [04:40 вчера, 04:40 сегодня], чтобы «сутки» совпадали с окном 04:40.

События (пишутся операторами/другими заданиями в events/events-<day>.tsv):
    ISO_TIME;type;note
    type ∈ {loadtest_start, loadtest_end, maintenance, work_refusal, manual}
"""

import argparse
import datetime
import json
import statistics
from collections import defaultdict
from pathlib import Path

DATA_DIR = Path("/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe")
CSV_HEADER = "time;cpu_gate_s;cpu_workers_s;procs_per_s;load1;load5;load15;mem_free_kb;swap_used_kb;live_runs;gate_rss_kb"
PEAK_THRESHOLD = 8.0


def parse_rows(csv_path):
    rows = []
    if not csv_path.exists():
        return rows
    with open(csv_path) as fh:
        fh.readline()  # header
        for line in fh:
            line = line.strip()
            if not line:
                continue
            p = line.split(";")
            if len(p) < 11:
                continue
            try:
                rows.append({
                    "t": p[0],
                    "gate": float(p[1]),
                    "workers": float(p[2]),
                    "load1": float(p[4]),
                    "load5": float(p[5]),
                    "load15": float(p[6]),
                })
            except ValueError:
                continue
    return rows


def load_events(events_path):
    ev = []
    if not events_path.exists():
        return ev
    with open(events_path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(";")
            if len(parts) >= 3:
                ev.append({"t": parts[0], "type": parts[1], "note": parts[2]})
            elif len(parts) == 2:
                ev.append({"t": parts[0], "type": parts[1], "note": ""})
    return ev


def hourly_stats(rows):
    hourly = defaultdict(list)
    for r in rows:
        try:
            hour = r["t"][11:13]
        except Exception:
            continue
        hourly[hour].append(r)
    out = {}
    for h in sorted(hourly):
        gate = [x["gate"] for x in hourly[h]]
        load = [x["load1"] for x in hourly[h]]
        out[h] = {
            "rows": len(gate),
            "gate_median": statistics.median(gate),
            "gate_peak": max(gate),
            "gate_peak_t": max(hourly[h], key=lambda x: x["gate"])["t"],
            "load_peak": max(load),
            "load_peak_t": max(hourly[h], key=lambda x: x["load1"])["t"],
        }
    return out


def marker_type(etype):
    return {
        "loadtest_start": "нагруз. тест: начало",
        "loadtest_end": "нагруз. тест: конец",
        "maintenance": "окно обслуживания",
        "work_refusal": "отказ в выдаче работы",
        "manual": "ручная пометка",
    }.get(etype, etype)


def _parse_ts(s):
    """fromisoformat с нормализацией суффикса +HHMM -> +HH:MM (нужно для py3.10)."""
    import re
    s = re.sub(r"(?P<tz>[+-]\d{2})(\d{2})$", r"\g<tz>:\2", s)
    dt = datetime.datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
    return dt


def nearest_marker(ev, ts):
    """Ближайшее событие к ts в пределах 15 минут слева/справа, либо None."""
    best = None
    best_d = 15 * 60 + 1
    try:
        t0 = _parse_ts(ts)
    except ValueError:
        return None
    for e in ev:
        try:
            te = _parse_ts(e["t"])
        except ValueError:
            continue
        d = abs((te - t0).total_seconds())
        if d < best_d:
            best_d = d
            best = (e, int(d))
    if best is not None:
        return best  # (event, gap_seconds)
    return None


def top_sources(day):
    """Топ-3 источника по CPU из data/sources-<day>.tsv (сумма delta_usec)."""
    sp = DATA_DIR / "data" / f"sources-{day}.tsv"
    acc = defaultdict(int)
    if sp.exists():
        with open(sp) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                parts = line.split("\t")
                if len(parts) == 3:
                    try:
                        acc[parts[1]] += int(parts[2])
                    except ValueError:
                        pass
    total = sum(acc.values())
    top = sorted(acc.items(), key=lambda kv: -kv[1])[:3]
    return top, total


def maintenance_stats(ev):
    """Число окон обслуживания и потерянных минут по событиям type=maintenance."""
    windows = [e for e in ev if e["type"] == "maintenance"]
    # потерянные минуты: пытка восстановить из note формата 'N мин' при возможности
    lost = 0
    for e in windows:
        note = e.get("note", "")
        # формат note: 'до T;N мин' или любой текст; число минут берём из %-доли
        for tok in note.replace(";", " ").split():
            tok = tok.strip()
            if tok.endswith("мин") or tok.endswith("м"):
                try:
                    lost += int(tok.rstrip("минм"))
                except ValueError:
                    pass
    return len(windows), lost


def prune_old(day, keep_days=30):
    """Ротация: удалить data/sources/summary/check старше keep_days от day."""
    import datetime as _dt
    rm = []
    try:
        base = _dt.datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return rm
    cutoff = base - _dt.timedelta(days=keep_days)
    for sub in ("data", "sources", "summary", "check"):
        d = DATA_DIR / sub
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.is_file():
                # имя файла начинается с YYYY-MM-DD
                stem = f.name.split(".")[0].replace("loadprobe-", "").replace("sources-", "").replace("loadprobe-summary-", "")
                try:
                    fd = _dt.datetime.strptime(stem, "%Y-%m-%d")
                except ValueError:
                    continue
                if fd < cutoff:
                    f.unlink(missing_ok=True)
                    rm.append(str(f))
    return rm


def build_summary(day, prev_days=()):
    csv_path = DATA_DIR / "data" / f"loadprobe-{day}.csv"
    rows = parse_rows(csv_path)
    ev = load_events(DATA_DIR / "events" / f"events-{day}.tsv")
    hourly = hourly_stats(rows)
    top, src_total = top_sources(day)
    n_windows, lost_min = maintenance_stats(ev)

    L = []
    L.append(f"# Сводка нагрузки платформы: {day}")
    L.append("")
    L.append(f"- строк в CSV: **{len(rows)}**")
    L.append(f"- событий в журнале: **{len(ev)}**; окон обслуживания: **{n_windows}**; потерянных минут: **{lost_min}**")
    L.append("")
    L.append("## CPU шлюза по часам (CPU-секунды за 30-секундное окно) и load")
    L.append("| час | строк | CPU медиана | CPU пик | load медиана | load пик |")
    L.append("|---|---|---|---|---|---|")
    for h, s in hourly.items():
        L.append(f"| {h}:00 | {s['rows']} | {s['gate_median']:.3f} | {s['gate_peak']:.3f} | "
                 f"{s['gate_peak_t']} | {s['load_peak']:.2f} ({s['load_peak_t']}) |")
    L.append("")
    L.append("## Пики load>%g" % PEAK_THRESHOLD)
    if rows:
        peaks = [r for r in rows if r["load1"] > PEAK_THRESHOLD]
        if not peaks:
            L.append("- пиков load>%g за сутки не было" % PEAK_THRESHOLD)
        for r in peaks:
            m = nearest_marker(ev, r["t"])
            if m:
                e, gap = m
                L.append(f"- {r['t']}: load1={r['load1']:.2f} → маркер: {marker_type(e['type'])} ({e['t']}, ~{gap // 60} мин) {e['note']}")
            else:
                L.append(f"- {r['t']}: load1={r['load1']:.2f} → **без маркера**")
    L.append("")
    L.append("## Топ-3 источника CPU (сумма за сутки)")
    if top:
        for name, c in top:
            pct = (100.0 * c / src_total) if src_total else 0.0
            L.append(f"- {name}: {c/1e6:.2f} с ({pct:.1f}%)")
    else:
        L.append("- данных нет")
    L.append("")
    if prev_days:
        L.append("## Сравнение суток (критерий 4): %s против %s" % (", ".join(prev_days), day))
        L.append("| сутки | строк | CPU медиана | CPU пик | load1 медиана | load1 пик |")
        L.append("|---|---|---|---|---|---|")
        for d in (*prev_days, day):
            r = parse_rows(DATA_DIR / "data" / f"loadprobe-{d}.csv")
            if not r:
                L.append(f"| {d} | 0 | — | — | — | — |")
                continue
            g = [x["gate"] for x in r]
            ld = [x["load1"] for x in r]
            L.append(f"| {d} | {len(r)} | {statistics.median(g):.3f} | {max(g):.3f} | "
                     f"{statistics.median(ld):.2f} | {max(ld):.2f} |")
        L.append("")

    body = "\n".join(L) + "\n"
    out = DATA_DIR / "summary" / f"loadprobe-summary-{day}.md"
    out.write_text(body)
    return out, len(rows)


def auto_day_boundary():
    """Срезы суток [04:40 вчера, 04:40 сегодня). При day=auto закрываем вчерашний срез."""
    now = datetime.datetime.now()
    # если вызвано в 04:40 — сводка за вчера
    target = now.replace(hour=4, minute=40, second=0, microsecond=0)
    if now < target:
        target -= datetime.timedelta(days=1)
    day = target.strftime("%Y-%m-%d")
    prev_days = [(target - datetime.timedelta(days=k)).strftime("%Y-%m-%d") for k in (1, 2)]
    return day, prev_days


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="auto", help="YYYY-MM-DD, по умолчанию auto (вчера к 04:40)")
    args = ap.parse_args()
    if args.day == "auto":
        day, prev_days = auto_day_boundary()
    else:
        day = args.day
        base = datetime.datetime.strptime(day, "%Y-%m-%d")
        prev_days = [(base - datetime.timedelta(days=k)).strftime("%Y-%m-%d") for k in (1, 2)]
    out, n = build_summary(day, prev_days)
    pruned = prune_old(day)
    print(f"SUMMARY_OK {out} rows={n} pruned={len(pruned)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

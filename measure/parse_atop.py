#!/usr/bin/env python3
"""Parse atop raw dumps: join per-sample WRDSK table (-d) with PID->cmdline map (-c file)."""
import re, sys, json, collections

def human2kb(v):
    v = v.strip()
    m = re.fullmatch(r'([\d.]+)([KMGT]?B?)', v)
    if not m: return None
    n = float(m.group(1)); u = m.group(2).rstrip('B')
    mul = {'': 1/1024, 'K': 1, 'M': 1024, 'G': 1024*1024, 'T': 1024*1024*1024}[u]
    return n * mul  # KiB

def parse_d(fn):
    """returns list of samples: {ts, procs: [(pid, rdkb, wrkb, wccanc, dsk%, cmd16)]}"""
    samples = []
    cur = None
    in_dsk = False
    for line in open(fn, encoding='utf-8', errors='replace'):
        m = re.match(r'ATOP - \S+\s+(\d{4}/\d\d/\d\d)\s+(\d\d:\d\d:\d\d)', line)
        if m:
            cur = {'ts': m.group(1)+' '+m.group(2), 'procs': []}
            samples.append(cur)
            in_dsk = False
            continue
        if 'RDDSK' in line and 'WRDSK' in line:
            in_dsk = True
            continue
        if in_dsk:
            m = re.match(r'\s*(\d+)\s+-\s+([\d.]+[KMGT]?B?)\s+([\d.]+[KMGT]?B?)\s+([\d.]+[KMGT]?B?)\s+(\d+)%\s+(\S+)', line)
            if m:
                pid, rd, wr, wc, dsk, cmd = m.groups()
                cur['procs'].append((pid, human2kb(rd), human2kb(wr), human2kb(wc), int(dsk), cmd))
            elif line.strip() == '' and cur['procs']:
                in_dsk = False
    return samples

def parse_cmdmap(fn):
    """from -c dump: sample ts -> {pid: cmdline}"""
    maps = {}
    cur = None
    for line in open(fn, encoding='utf-8', errors='replace'):
        m = re.match(r'ATOP - \S+\s+(\d{4}/\d\d/\d\d)\s+(\d\d:\d\d:\d\d)', line)
        if m:
            cur = m.group(1)+' '+m.group(2)
            maps[cur] = {}
            continue
        if cur is None: continue
        m = re.match(r'\s*(\d+)\s+-\s+\w\s+[\d.]+%\s+(.*)', line)
        if m:
            pid, cmd = m.groups()
            maps[cur][pid] = cmd.strip()
    return maps

if __name__ == '__main__':
    dfile, cfile, out = sys.argv[1], sys.argv[2], sys.argv[3]
    samples = parse_d(dfile)
    cmdmap = parse_cmdmap(cfile)
    out_rows = []
    for s in samples:
        cm = cmdmap.get(s['ts'], {})
        procs = []
        for pid, rd, wr, wc, dsk, cmd16 in s['procs']:
            procs.append({'pid': pid, 'rd_kb': rd, 'wr_kb': wr, 'wcancel_kb': wc,
                          'dsk_pct': dsk, 'cmd': cm.get(pid, cmd16)[:200]})
        procs.sort(key=lambda p: -(p['wr_kb'] or 0))
        out_rows.append({'ts': s['ts'], 'top': procs[:15],
                         'sum_wr_kb': sum(p['wr_kb'] or 0 for p in procs)})
    json.dump(out_rows, open(out, 'w'), ensure_ascii=False)
    # print hourly top writers summary
    agg = collections.defaultdict(lambda: collections.defaultdict(float))
    for r in out_rows:
        h = r['ts'].split(' ')[1][:2]
        for p in r['top']:
            key = re.sub(r'/\S*/', '', p['cmd'].split()[0])[:40] or p['cmd'][:40]
            agg[h][p['pid']+':'+key] += p['wr_kb'] or 0
    for h in sorted(agg):
        top = sorted(agg[h].items(), key=lambda x: -x[1])[:5]
        tot = sum(agg[h].values())
        print(f"--- {h}:00 total {tot/1024/1024:.1f} GiB")
        for k, v in top:
            print(f"    {v/1024/1024:7.2f} GiB  {k}")

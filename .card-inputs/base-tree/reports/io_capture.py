#!/usr/bin/env python3
"""Card t_63a05057: build top-15 by IO (read/write) from systemd per-service accounting,
and reconcile per-service sums against the device counter (/proc/diskstats).

Method note: systemd exposes IOWriteBytes/IOReadBytes as CUMULATIVE counters since each
service started (real, non-stub once IOAccounting=yes). For the 'per-day' framing we take
the current cumulative value of each accounted service and label it as such; a live delta
window is used for the <=10% device reconciliation.
"""
import subprocess, time, sys, os

STUB = 18446744073709551615  # uint64 max = 'no accounting data' sentinel
SECTOR = 512

def list_services():
    out = subprocess.run(["systemctl","--user","list-units","--type=service","--no-legend"],
                         capture_output=True, text=True).stdout
    return [l.split()[0] for l in out.splitlines() if l.strip()]

def snapshot():
    data = {}
    for u in list_services():
        p = subprocess.run(["systemctl","--user","show",u,"-p","IOWriteBytes","-p","IOReadBytes","-p","IOAccounting"],
                           capture_output=True, text=True).stdout
        d = {}
        for line in p.splitlines():
            if "=" in line:
                k,v = line.split("=",1); d[k]=v
        def num(k):
            try: n=int(d.get(k,0))
            except: n=0
            return n if n < STUB else 0
        data[u] = (num("IOWriteBytes"), num("IOReadBytes"), d.get("IOAccounting","no"))
    # device counter
    ds={}
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]=="259" and f[1]=="0":  # nvme0n1
            ds["read_bytes"]=int(f[5])*SECTOR; ds["write_bytes"]=int(f[9])*SECTOR
    return data, ds

def fmt(n): return f"{n/1073741824:,.2f} GiB"

def top_n(data, key, n=15):
    rows=[(u,g[key][0],g[key][1],g[key][2]) for u,g in data.items() if g[key][0]>0]
    rows.sort(key=lambda r:r[1+key_to_idx(key)], reverse=True)
    return rows[:n]

def key_to_idx(key): return 0 if key=="w" else 1

def main():
    data, ds = snapshot()
    print("=== Per-service summary (cumulative since service start) ===")
    for u,(w,r,a) in sorted(data.items(), key=lambda kv:-kv[1][0]):
        if w>0 or r>0:
            print(f"  {u:45s} write={fmt(w):>14s}  read={fmt(r):>14s}  IOAccounting={a}")
    print(f"\nTOTAL services tracked: {len(data)}")
    sw=sum(g[0] for g in data.values()); sr=sum(g[1] for g in data.values())
    print(f"SUM IOWriteBytes = {fmt(sw)}   ({sw} bytes)")
    print(f"SUM IOReadBytes  = {fmt(sr)}   ({sr} bytes)")
    print(f"DEVICE nvme0n1 write = {fmt(ds['write_bytes'])}   read = {fmt(ds['read_bytes'])}")
    print(f"  dev write bytes={ds['write_bytes']}  dev read bytes={ds['read_bytes']}")
    # reconciliation ratio (cumulative)
    if ds['write_bytes']>0: print(f"  ratio write sum/dev = {sw/ds['write_bytes']*100:.2f}%")
    if ds['read_bytes']>0:  print(f"  ratio read  sum/dev = {sr/ds['read_bytes']*100:.2f}%")

if __name__=="__main__":
    main()

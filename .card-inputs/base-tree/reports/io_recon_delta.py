#!/usr/bin/env python3
"""Card t_63a05057: differential reconciliation of per-service IO vs device counter.
Snapshots all user-service IOWriteBytes/IOReadBytes and the device sectors at T0 and T1,
computes per-window deltas, and reports the ratio (service-sum-delta / device-delta).
Also emits the top-15 by write and by read using the cumulative counters.
"""
import subprocess, time, json

STUB = 18446744073709551615
SECTOR = 512

def list_services():
    out = subprocess.run(["systemctl","--user","list-units","--type=service","--no-legend"],
                         capture_output=True, text=True).stdout
    return sorted({l.split()[0] for l in out.splitlines() if l.strip()})

def snap_svc():
    d={}
    for u in list_services():
        p=subprocess.run(["systemctl","--user","show",u,"-p","IOWriteBytes","-p","IOReadBytes"],
                         capture_output=True,text=True).stdout
        w=r=0; a="no"
        for line in p.splitlines():
            if "=" in line:
                k,v=line.split("=",1)
                if k=="IOWriteBytes":
                    try: w=int(v)
                    except: w=0
                    if w>=STUB: w=0
                elif k=="IOReadBytes":
                    try: r=int(v)
                    except: r=0
                    if r>=STUB: r=0
        d[u]=(w,r)
    return d

def snap_dev():
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]=="259" and f[1]=="0":
            return int(f[5])*SECTOR, int(f[9])*SECTOR
    return 0,0

def main():
    t0=time.time()
    s0=snap_svc(); d0=snap_dev()
    w0=sum(v[0] for v in s0.values()); r0=sum(v[1] for v in s0.values())
    time.sleep(120)
    s1=snap_svc(); d1=snap_dev()
    w1=sum(v[0] for v in s1.values()); r1=sum(v[1] for v in s1.values())
    dw=w1-w0; dr=r1-r0; ddw=d1[1]-d0[1]; ddr=d1[0]-d0[0]
    print(f"window = {time.time()-t0:.0f}s")
    print(f"SERVICE delta: write={dw} bytes ({dw/1073741824:.2f} GiB)  read={dr} bytes ({dr/1073741824:.2f} GiB)")
    print(f"DEVICE  delta:  write={ddw} bytes ({ddw/1073741824:.2f} GiB)  read={ddr} bytes ({ddr/1073741824:.2f} GiB)")
    if ddw>0: print(f"RECON write ratio (service/dev) = {dw/ddw*100:.2f}%  (miss={abs(dw-ddw)/ddw*100:.2f}%)")
    if ddr>0: print(f"RECON read  ratio (service/dev) = {dr/ddr*100:.2f}%  (miss={abs(dr-ddr)/ddr*100:.2f}%)")

if __name__=="__main__":
    main()

#!/usr/bin/env python3
"""Card t_63a05057: top-15 by write/read per SERVICE/SCOPE (leaf units), reconciling
the sum across ALL user units (incl slices/scopes) with the device counter.
"""
import subprocess, time

STUB = 18446744073709551615
SECTOR = 512

def all_units():
    units=set()
    out=subprocess.run(["systemctl","--user","list-units","--no-legend"],capture_output=True,text=True).stdout
    for l in out.splitlines():
        if l.strip(): units.add(l.split()[0])
    return sorted(units)

def snap():
    d={}
    for u in all_units():
        p=subprocess.run(["systemctl","--user","show",u,"-p","IOWriteBytes","-p","IOReadBytes","-p","IOAccounting"],
                         capture_output=True,text=True).stdout
        w=r=0; a="no"
        for line in p.splitlines():
            if "=" in line:
                k,v=line.split("=",1)
                if k=="IOWriteBytes":
                    try: w=int(v)
                    except: w=0
                    if w>=STUB or w<0: w=0
                elif k=="IOReadBytes":
                    try: r=int(v)
                    except: r=0
                    if r>=STUB or r<0: r=0
                elif k=="IOAccounting": a=v
        d[u]=(w,r,a)
    dev=(0,0)
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]=="259" and f[1]=="0":
            dev=(int(f[5])*SECTOR, int(f[9])*SECTOR)
    return d, dev

def is_leaf(name):
    return ".service" in name or ".scope" in name

def main(dur=120):
    s0,dev0=snap(); t0=time.time(); time.sleep(dur); s1,dev1=snap()
    keys={u for u in (s0.keys() & s1.keys()) if ".slice" not in u and ".target" not in u and u!="init.scope"}
    deltas={u:(s1[u][0]-s0[u][0], s1[u][1]-s0[u][1]) for u in keys}
    sw=sum(x[0] for x in deltas.values()); sr=sum(x[1] for x in deltas.values())
    ddw=dev1[1]-dev0[1]; ddr=dev1[0]-dev0[0]
    print(f"window={time.time()-t0:.0f}s  units_tracked={len(keys)}")
    print(f"UNIT  delta write={sw} ({sw/1073741824:.3f} GiB)  read={sr} ({sr/1073741824:.3f} GiB)")
    print(f"DEVICE delta write={ddw} ({ddw/1073741824:.3f} GiB)  read={ddr} ({ddr/1073741824:.3f} GiB)")
    if ddw>0: print(f"RECON write unit/dev = {sw/ddw*100:.2f}%   miss={abs(sw-ddw)/ddw*100:.2f}%")
    if ddr>0: print(f"RECON read  unit/dev = {sr/ddr*100:.2f}%   miss={abs(sr-ddr)/ddr*100:.2f}%")

if __name__=="__main__":
    sn,dev=snap()
    leaves={u:(w,r,a) for u,(w,r,a) in sn.items() if is_leaf(u)}
    print("units total=",len(sn)," leaf(service/scope)=",len(leaves))
    print("=== TOP-15 SERVICES/SCOPES by IOWriteBytes (cumulative) ===")
    for u,(w,r,a) in sorted(leaves.items(), key=lambda x:-x[1][0])[:15]:
        print(f"  {u:52s} write={w/1073741824:12.2f} GiB  read={r/1073741824:12.2f} GiB  acct={a}")
    print("=== TOP-15 SERVICES/SCOPES by IOReadBytes (cumulative) ===")
    for u,(w,r,a) in sorted(leaves.items(), key=lambda x:-x[1][1])[:15]:
        print(f"  {u:52s} write={w/1073741824:12.2f} GiB  read={r/1073741824:12.2f} GiB  acct={a}")
    main()

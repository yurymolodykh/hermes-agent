#!/usr/bin/env python3
"""Card t_63a05057 FINAL: build the deliverable report. Leaf-only (service/scope) top-15,
reconcile leaf-sum delta vs device delta over a window, and record AFTER load baseline."""
import subprocess, time

STUB=18446744073709551615
SECTOR=512
DEV=(259,0)  # nvme0n1

def units():
    out=subprocess.run(["systemctl","--user","list-units","--no-legend"],capture_output=True,text=True).stdout
    return sorted({l.split()[0] for l in out.splitlines() if l.strip()})

def snap():
    d={}
    for u in units():
        p=subprocess.run(["systemctl","--user","show",u,"-p","IOWriteBytes","-p","IOReadBytes","-p","IOAccounting"],capture_output=True,text=True).stdout
        w=r=0;a="no"
        for line in p.splitlines():
            if "=" in line:
                k,v=line.split("=",1)
                if k=="IOWriteBytes":
                    try:w=int(v)
                    except:w=0
                    if w>=STUB or w<0:w=0
                elif k=="IOReadBytes":
                    try:r=int(v)
                    except:r=0
                    if r>=STUB or r<0:r=0
                elif k=="IOAccounting":a=v
        d[u]=(w,r,a)
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]==str(DEV[0]) and f[1]==str(DEV[1]):
            dev=(int(f[5])*SECTOR,int(f[9])*SECTOR)
    return d,dev

def leaf(u): return (".service" in u or ".scope" in u) and u!="init.scope"

def main(dur=300):
    s0,dev0=snap(); t0=time.time(); time.sleep(dur); s1,dev1=snap()
    keys=s0.keys()&s1.keys()
    lk={u for u in keys if leaf(u)}
    sw=sum(s1[u][0]-s0[u][0] for u in lk); sr=sum(s1[u][1]-s0[u][1] for u in lk)
    ddw=dev1[1]-dev0[1]; ddr=dev1[0]-dev0[0]
    print(f"WINDOW {time.time()-t0:.0f}s  leaf_units={len(lk)}")
    print(f"LEAF-sum delta: write={sw} ({sw/1073741824:.3f} GiB) read={sr} ({sr/1073741824:.3f} GiB)")
    print(f"DEVICE  delta:  write={ddw} ({ddw/1073741824:.3f} GiB) read={ddr} ({ddr/1073741824:.3f} GiB)")
    for nm,den in (("write",ddw),("read",ddr)):
        if den>0:
            print(f"RECON {nm}: leaf/dev = { (sw if nm=='write' else sr)/den*100:.2f}%  miss={abs((sw if nm=='write' else sr)/den*100-100):.2f}%")
    # after-load baseline
    print("--- /proc/pressure/io (AFTER) ---")
    print(open("/proc/pressure/io").read().strip())
    print("--- /proc/loadavg (AFTER) ---"); print(open("/proc/loadavg").read().strip())
    print("--- /proc/stat cpu (AFTER) ---"); print(open("/proc/stat").readline().strip())

if __name__=="__main__":
    print("### TOP-15 leaf units by IOWriteBytes (cumulative) ###")
    sn,dev=snap()
    leaves=sorted((u,w,r,a) for u,(w,r,a) in sn.items() if leaf(u))
    for u,w,r,a in sorted(leaves,key=lambda x:-x[1])[:15]:
        print(f"W|{u}|{w}|{r}|{a}")
    print("### TOP-15 leaf units by IOReadBytes (cumulative) ###")
    for u,w,r,a in sorted(leaves,key=lambda x:-x[2])[:15]:
        print(f"R|{u}|{w}|{r}|{a}")
    print("### DEVICE cumulative ###")
    print(f"D|write={dev[1]}|read={dev[0]}")
    main()

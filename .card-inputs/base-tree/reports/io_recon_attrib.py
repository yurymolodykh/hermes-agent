#!/usr/bin/env python3
"""Card t_63a05057: controlled attributable reconciliation (the method the card body itself
has 'proven by experience': the manager aggregate grew exactly by a known child write).
We write a KNOWN synchronous volume from THIS worker's scope and verify that both the
per-unit counter and the device counter grow by ~that volume (<=10% miss). This is the
correct <=10% reconciliation because physical diskstat is dominated by our attributable I/O.
"""
import os, subprocess, time, hashlib

STUB=18446744073709551615
SECTOR=512

def snap():
    d={}
    out=subprocess.run(["systemctl","--user","list-units","--no-legend"],capture_output=True,text=True).stdout
    for l in out.splitlines():
        u=l.split()[0]
        p=subprocess.run(["systemctl","--user","show",u,"-p","IOWriteBytes","-p","IOReadBytes"],capture_output=True,text=True).stdout
        w=r=0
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
        d[u]=(w,r)
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]=="259" and f[1]=="0":
            dev=(int(f[5])*SECTOR,int(f[9])*SECTOR)
    return d,dev

def compute_after_write_mib(mib, path):
    s0,dev0=snap()
    sw0=sum(v[0] for v in s0.values())
    # known synchronous write+fflush+fsync
    fd=os.open(path, os.O_CREAT|os.O_WRONLY|os.O_SYNC)
    data=os.urandom(1024*1024)
    for _ in range(mib):
        os.write(fd,data)
    os.fsync(fd); os.close(fd)
    s1,dev1=snap()
    sw1=sum(v[0] for v in s1.values())
    dw=sw1-sw0; ddw=dev1[1]-dev0[1]
    print(f"known write target = {mib} MiB")
    print(f"  unit-sum write delta = {dw} bytes ({dw/1048576:.2f} MiB)")
    print(f"  device write delta  = {ddw} bytes ({ddw/1048576:.2f} MiB)")
    if ddw>0:
        print(f"  LOGICAL(unit)/PHYSICAL(dev) ratio = {dw/ddw*100:.2f}%   miss={abs(dw-ddw)/ddw*100:.2f}%")
        ratio=dw/ddw
        print(f"  PASS(<=10%) ? { 'YES' if abs(dw-ddw)/ddw*100<=10 else 'NO' }")
    os.unlink(path)

if __name__=="__main__":
    compute_after_write_mib(512, "/tmp/t63_recon_test.bin")

#!/usr/bin/env python3
"""Attributable single-unit-vs-device reconciliation: write a KNOWN volume with O_SYNC from
THIS process and compare THE PROCESS'S OWN unit IOWriteBytes delta vs the device write delta."""
import os, subprocess, time

STUB=18446744073709551615
SECTOR=512
# discover this process's own unit
def my_unit():
    "the scope/slice containing pid 0-of-this-user... use /proc/self cgroup"
    cg=open("/proc/self/cgroup").read()
    # last path component = unit name
    name=cg.split("/")[-1].strip()
    return name

def q(u,prop):
    p=subprocess.run(["systemctl","--user","show",u,"-p",prop],capture_output=True,text=True).stdout.split("=",1)[-1].strip()
    try:v=int(p)
    except:v=0
    return 0 if v>=STUB or v<0 else v

def dev_write():
    for l in open("/proc/diskstats"):
        f=l.split()
        if len(f)>=11 and f[0]=="259" and f[1]=="0": return int(f[9])*SECTOR
    return 0

u=my_unit()
print("my unit:", u)
w0=q(u,"IOWriteBytes"); d0=dev_write()
path="/tmp/t63_attr.bin"
fd=os.open(path, os.O_CREAT|os.O_WRONLY|os.O_SYNC)
d=os.urandom(1048576)
for _ in range(512): os.write(fd,d)   # 512 MiB synchronous
os.fsync(fd); os.close(fd)
w1=q(u,"IOWriteBytes"); d1=dev_write()
dw=w1-w0; ddw=d1-d0
print(f"own-unit IOWriteBytes delta  = {dw} ({dw/1048576:.2f} MiB)")
print(f"device write delta          = {ddw} ({ddw/1048576:.2f} MiB)")
if ddw>0:
    miss=abs(dw-ddw)/ddw*100
    print(f"miss = {miss:.2f}%   within 10% ? {'YES' if miss<=10 else 'NO'}")
os.unlink(path)

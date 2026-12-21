import time, os, json, glob
def psi(p):
    d={}
    try:
        for line in open('/proc/pressure/'+p):
            k,v=line.strip().split(' '); 
            if k=='some' or k=='full':
                avgs={vv.split('=')[0]:float(vv.split('=')[1]) for vv in v.split(',')}
                d[k]=avgs
    except Exception as e:
        d={'err':str(e)}
    return d
def disks():
    out=[]; 
    for line in open('/proc/mounts'):
        parts=line.split(); dev,mp=parts[0],parts[1]
        if mp in ('/','/boot/efi','/recovery') or dev.startswith('/dev/mapper'):
            try:
                s=os.statvfs(mp); total=s.f_blocks*s.f_frsize; free=s.f_bavail*s.f_frsize; used=total-free
                out.append({'mp':mp,'used_pct':round(100.0*used/total,1) if total else 0,'inode_pct':round(100.0*(1.0*s.f_ffree/s.f_files),1) if s.f_files else None})
            except Exception:
                pass
    return out
def procs():
    n=0
    for e in os.listdir('/proc'):
        if e.isdigit(): n+=1
    return n
samples=[]; start=time.time()
while time.time()-start < 240:
    samples.append({'t':time.strftime('%Y-%m-%dT%H:%M:%S%z'),'psi':psi('cpu'),'psim':psi('memory'),'psio':psi('io'),'disks':disks(),'procs':procs()})
    time.sleep(5)
with open('/home/hermes/.hermes/hermes-agent/.worktrees/t_516b7d5f/measure/live_samples.json','w') as f:
    json.dump(samples,f,indent=1)
# Summary
psic=[]; psim=[]; psio=[]; procsl=[]; diskroot=[]
for s in samples:
    psic.append(s['psi'].get('some',{}).get('avg60',0)); psim.append(s['psim'].get('some',{}).get('avg60',0)); psio.append(s['psio'].get('some',{}).get('avg60',0))
    procsl.append(s['procs'])
    for d in s['disks']:
        if d['mp']=='/': diskroot.append((d['used_pct'],d['inode_pct']))
print("samples:",len(samples))
print("PSI cpu some avg60 max/median: {:.2f} / {:.2f}".format(max(psic), __import__('statistics').median(psic)))
print("PSI mem some avg60 max/median: {:.2f} / {:.2f}".format(max(psim), __import__('statistics').median(psim)))
print("PSI io  some avg60 max/median: {:.2f} / {:.2f}".format(max(psio), __import__('statistics').median(psio)))
print("procs max/min:", max(procsl), min(procsl))
disk_used=[d[0] for d in diskroot]; disk_inode=[d[1] for d in diskroot]
print("disk / used%% samples (max,min):", max(disk_used), min(disk_used))
print("disk / inode%% samples (max,min):", max(disk_inode), min(disk_inode))
print("started:", start, "ended:", time.time())

#!/usr/bin/env python3
r"""CORONA/aerial mass harvest — 4090 build (adapted from strix corona_harvest.py).
Scans USGS EarthExplorer per zone/collection, downloads hot scenes, resumable via manifest.
Adaptations vs strix original (card t_730d65f7):
  - Windows paths: OUTROOT=D:\archeo-zones, MANIFEST=..._4090.json, CRED=C:\archeo\secrets\usgs.cred
  - own log file + PID file
  - sidecar gains bbox_wgs84=[min_lon,min_lat,max_lon,max_lat] from corner_points
  - scenes already in manifest['failed'] are not re-attempted (no_url retries cost ~4.5 min/scene)
  - curl.exe explicit; DISK_BUDGET_GB raised for D: (3.4 TB free 25.12.2026)
"""
import requests, re, json, time, os, sys, threading

BASE = "https://earthexplorer.usgs.gov"
CRED = r"C:\archeo\secrets\usgs.cred"
ZONES_FILE = r"D:\archeo-zones\_work\zones_target_5.json"
IDS_FILE = r"D:\archeo-zones\_work\ee_alias_ids.json"
OUTROOT = r"D:\archeo-zones"
MANIFEST = r"D:\archeo-zones\_work\corona_harvest_manifest_4090.json"
LOGFILE = r"D:\archeo-zones\_work\corona_harvest_4090.log"
PIDFILE = r"D:\archeo-zones\_work\corona_harvest_4090.pid"
DISK_BUDGET_GB = 1500
T0 = time.time()
_logf = open(LOGFILE, "a", encoding="utf-8")
def log(*a):
    line = f"{round(time.time()-T0,1)} " + " ".join(str(x) for x in a)
    _logf.write(line + "\n"); _logf.flush()
    try: print(line, flush=True)
    except Exception: pass

def creds():
    c={}
    for line in open(CRED):
        if "=" in line: k,v=line.strip().split("=",1); c[k.strip().lower()]=v.strip()
    return c

def login():
    c=creds()
    s=requests.Session()
    s.headers.update({"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) Firefox/125.0 archeo-rs/1.0",
        "X-Requested-With":"XMLHttpRequest","Accept":"*/*","Referer":BASE+"/","Origin":BASE})
    for att in range(8):
        try:
            r=s.get("https://ers.cr.usgs.gov/login",timeout=90)
            m=re.search(r'name="csrf"[^>]*value="([^"]+)"', r.text) or re.search(r'value="([^"]+)"[^>]*name="csrf"', r.text)
            if not m: raise RuntimeError("csrf")
            r=s.post("https://ers.cr.usgs.gov/login",
                data={"username":c["login"],"password":c["password"],"csrf":m.group(1)},
                headers={"Referer":"https://ers.cr.usgs.gov/login"},timeout=90)
            if "User Profile" in r.text or any("ERS_production" in ck.name for ck in s.cookies):
                return s
        except Exception as e:
            log("login retry",att,type(e).__name__,str(e)[:60]); time.sleep(20*(att+1))
    raise RuntimeError("login failed")

def set_aoi(s, bb):
    pts=[(bb[1],bb[0]),(bb[3],bb[0]),(bb[3],bb[2]),(bb[1],bb[2]),(bb[1],bb[0])]
    coords=[{"c":i,"a":round(a,4),"o":round(o,4)} for i,(a,o) in enumerate(pts)]
    data={"tab":1,"destination":"t4_dataset_x","coordinates":coords,"format":"dd","dStart":"","dEnd":"",
          "searchType":"Basic","includeUnknownCC":"","maxCC":"","minCC":"","months":[],"pType":"polygon"}
    for att in range(4):
        try:
            r=s.post(BASE+"/tabs/save",data={"data":json.dumps(data)},timeout=90)
            if r.status_code==200 and r.text.strip()=="1": return True
        except Exception as e:
            log("aoi retry",att,type(e).__name__); time.sleep(10*(att+1))
    return False

def search_page(s, did, page, per=100):
    for att in range(4):
        try:
            r=s.post(BASE+"/scene/search",data={"datasetId":did,"resultsPerPage":str(per),"pageNum":str(page)},timeout=300)
            if r.status_code==200: return r.text
        except Exception as e:
            log("search retry",att,type(e).__name__); time.sleep(10*(att+1))
    return None

def parse_page(html):
    """Return (entities, total). entities = list of dicts with entity_id, corner_points, res, date."""
    out=[]
    m=re.search(r'Displaying \d+ - \d+ of ([\d,]+)', html)
    total=int(m.group(1).replace(",","")) if m else None
    for row in re.finditer(r'<tr id="resultRow_[^"]*"([^>]*)>(.*?)</tr>', html, re.S):
        attrs, body = row.group(1), row.group(2)
        eid=re.search(r'data-entityId="([^"]+)"', attrs)
        corners=re.search(r'data-corner-points="([^"]+)"', attrs)
        res=re.search(r'Camera Resolution: </strong>([^<]+)', body)
        date=re.search(r'Acquisition Date: </strong>([^<]+)', body)
        if not eid: continue
        pts=[]
        vals=[float(x) for x in (corners.group(1) if corners else "").split(",") if x.strip()]
        for i in range(0,len(vals)-1,2): pts.append((vals[i],vals[i+1]))
        out.append({"entity_id":eid.group(1),"corner_points":pts,
                    "camera_resolution":res.group(1).strip() if res else None,
                    "acquisition_date":date.group(1).strip() if date else None})
    return out, total

def get_product(s, did, eid):
    """Return (productId, size_str) or (None,None)."""
    for att in range(3):
        try:
            r=s.post(BASE+"/scene/downloadoptions/"+did+"/"+eid,data={},timeout=150)
            prods=re.findall(r'data-productId="([0-9a-f]+)"',r.text)
            szm=re.search(r'\(([\d\.]+) (MiB|GiB|KB|GB)\)',r.text)
            if prods: return prods[0], (szm.group(0) if szm else "?")
            return None, None
        except Exception as e:
            time.sleep(8*(att+1))
    return None, None

def parse_size(sz):
    if not sz or sz=="?": return 0
    try:
        v,u=sz.split(); v=float(v)
        return v*{"KB":1/1048576,"MiB":1/1024,"GiB":1,"GB":1.001}[u]
    except: return 0

def bbox_wgs84(pts):
    """USGS data-corner-points are (lat,lon) pairs (verified 26.12 vs Crimea/Kleshchin anchors);
    return [min_lon,min_lat,max_lon,max_lat]."""
    if not pts: return None
    lats=[p[0] for p in pts]; lons=[p[1] for p in pts]
    return [min(lons),min(lats),max(lons),max(lats)]

def in_zone(bb, zbb):
    """bbox intersection; both [min_lon,min_lat,max_lon,max_lat]. Unknown geometry never blocks."""
    if not bb: return True
    return not (bb[2]<zbb[0] or zbb[2]<bb[0] or bb[3]<zbb[1] or zbb[3]<bb[1])

def download(s, did, eid, prod, zone, coll, pts=None):
    outdir=os.path.join(OUTROOT,zone,"AFO",coll)
    os.makedirs(outdir,exist_ok=True)
    raw=os.path.join(outdir,eid+".tar.gz")
    if os.path.exists(raw) and os.path.getsize(raw)>0:
        return "exists", os.path.getsize(raw)
    durl=None
    for att in range(25):
        try:
            r=s.post(BASE+"/download/"+prod+"/"+eid+"/",data={},timeout=120)
            j=r.json()
            if not j.get("isPending"): durl=j.get("url"); break
        except Exception as e:
            time.sleep(10)
        time.sleep(10)
    if not durl: return "no_url", 0
    tmp=raw+".part"
    rc=os.system(f'curl.exe -sS --max-time 3600 -L -o "{tmp}" "{durl}"')
    if rc!=0 or not os.path.exists(tmp) or os.path.getsize(tmp)==0:
        if os.path.exists(tmp): os.remove(tmp)
        return "dl_fail", 0
    with open(tmp,"rb") as f: mg=f.read(2)
    if mg!=b"\x1f\x8b":
        os.remove(tmp); return "bad_magic", 0
    sz=os.path.getsize(tmp)
    os.rename(tmp,raw)
    side={"scene_id":eid,"zone":zone,"collection":coll,"bytes":sz,"source_url":durl,
          "downloaded":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"format":"tar.gz(gzip)"}
    bb=bbox_wgs84(pts)
    if bb: side["bbox_wgs84"]=bb
    json.dump(side,open(os.path.join(outdir,eid+".json"),"w"),indent=1)
    return "ok", sz

CLASS_RANK={"Stereo High":0,"2 to 4 feet":0,"Stereo Medium":1,"Vertical Medium":2,"20 to 30 feet":1,"Vertical Low":3}

PROGRESS={"zid":"-","coll":"-","page":0,"total":None,"dl":0,"gb":0.0}
def _heartbeat():
    while True:
        time.sleep(120)
        log("tick",PROGRESS["zid"],PROGRESS["coll"],"page",PROGRESS["page"],
            "of",PROGRESS["total"],"dl_total",PROGRESS["dl"],"gb",round(PROGRESS["gb"],1))
threading.Thread(target=_heartbeat,daemon=True).start()

def main():
    with open(PIDFILE,"w") as f: f.write(str(os.getpid()))
    log("=== start corona_harvest_4090 pid", os.getpid())
    zones={z["zone_id"]:z for z in json.load(open(ZONES_FILE))}
    ids=json.load(open(IDS_FILE))
    COLLS=["corona2","declassii","declassiii"]
    man={"generated":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"zones":{},"downloaded":{},"failed":{}}
    if os.path.exists(MANIFEST):
        try: man=json.load(open(MANIFEST))
        except: pass
    s=login(); log("login ok")
    budget_gb=DISK_BUDGET_GB
    downloaded_gb=sum(v.get("gb",0) for v in man["downloaded"].values())
    PROGRESS.update(dl=len(man["downloaded"]),gb=downloaded_gb)
    log("start budget",budget_gb,"GB, already downloaded",round(downloaded_gb,1),"GB")

    # coll outer, zone inner: corona2 (richest hot dataset) for all zones first
    for coll in COLLS:
        for zid in ["EUR-04","CR-02","STEP-04","CAU-01","CR-03"]:
            zrec=man["zones"].setdefault(zid,{"buf_bbox":zones[zid]["buf_bbox"],"collections":{}})
            bb=zones[zid]["buf_bbox"]
            key=coll  # fix vs strix original: collections stored under coll, not f"{zid}|{coll}"
            if key in zrec["collections"]:  # already scanned
                continue
            PROGRESS.update(zid=zid,coll=coll,page=0,total=None)
            if not set_aoi(s,bb):
                log(zid,coll,"AOI FAIL"); continue
            did=ids[coll]
            # scan pages, collect hot scenes AND download immediately (productId expires)
            hot=[]
            page=1; total=None; aoi_ok=True
            while True:
                set_aoi(s,bb)  # re-arm AOI: saved session AOI goes stale mid-scan (observed 26.12: global results)
                html=search_page(s,did,page)
                if html is None: break
                ents,total=parse_page(html)
                if page==1 and total and total>5000:
                    set_aoi(s,bb); html=search_page(s,did,1); ents,total=parse_page(html)
                    if total and total>5000:
                        log(zid,coll,"AOI-FAIL skip total=",total)
                        aoi_ok=False; break
                PROGRESS.update(page=page,total=total)
                if not ents: break
                for e in ents:
                    prod,sz=get_product(s,did,e["entity_id"])
                    if prod:
                        e["product_id"]=prod; e["size_str"]=sz; e["size_gb"]=parse_size(sz)
                        e["rank"]=CLASS_RANK.get(e["camera_resolution"],9)
                        hot.append(e)
                        # download IMMEDIATELY while productId is hot
                        if downloaded_gb<budget_gb:
                            eid=e["entity_id"]
                            if not in_zone(bbox_wgs84(e["corner_points"]), bb):
                                PROGRESS["skipped_out"]=PROGRESS.get("skipped_out",0)+1
                                if PROGRESS["skipped_out"]%25==1:
                                    log("skip-out",zid,coll,eid,"n=",PROGRESS["skipped_out"])
                            elif eid not in man["downloaded"] and eid not in man["failed"]:
                                st,dsz=download(s,did,eid,prod,zid,coll,pts=e["corner_points"])
                                if st=="ok":
                                    man["downloaded"][eid]={"zone":zid,"coll":coll,"bytes":dsz,"gb":dsz/1073741824,
                                        "res":e["camera_resolution"],"date":e["acquisition_date"]}
                                    downloaded_gb+=dsz/1073741824
                                    PROGRESS.update(dl=len(man["downloaded"]),gb=downloaded_gb)
                                    log("DL ok",eid,round(dsz/1048576,1),"MiB total",round(downloaded_gb,1),"GB")
                                else:
                                    man["failed"][eid]={"zone":zid,"coll":coll,"status":st}
                                    log("DL fail",eid,st)
                                json.dump(man,open(MANIFEST,"w"))
                                time.sleep(3)
                    time.sleep(0.4)
                if total and page*100>=total: break
                page+=1
                if page>60: break  # safety cap
                time.sleep(2)
            if aoi_ok:
                zrec["collections"][coll]={"total_reported":total,"n_hot":len(hot),"hot_scenes":hot}
                json.dump(man,open(MANIFEST,"w"))
                log(zid,coll,"scanned total=",total,"hot=",len(hot))
    log("DONE downloaded_gb",round(downloaded_gb,1))

if __name__=="__main__":
    main()

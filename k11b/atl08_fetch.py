#!/usr/bin/env python3
"""K11b: fetch ICESat-2 ATL08 profile (OpenAltimetry public API, no account)
and render an along-track elevation profile plot with numpy+PIL (no external
requests at render time; the only network call is the one OpenAltimetry fetch).

Deliverables per run (into OUT dir):
  atl08_profile_<track>_<date>.png   -- plot: x=along-track distance, y=elevation,
                                        участок (test point window) marked
  atl08_<track>_<date>.csv           -- source profile points (lat, lon, elev_m, dist_km)
  atl08_meta.json                    -- provenance: product, trackId, date, beams, source
"""
import argparse, csv, json, os, math, sys, urllib.request

API = "https://openaltimetry.earthdatacloud.nasa.gov/data"

def http_get(url, timeout=150):
    req = urllib.request.Request(url, headers={"User-Agent": "hermes-k11b/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(a))

def list_tracks(minx, miny, maxx, maxy):
    u = f"{API}/api/icesat2/getTracks?minx={minx}&miny={miny}&maxx={maxx}&maxy={maxy}&outputFormat=json"
    j = json.loads(http_get(u))
    return j["output"]["track"]

def list_dates(track):
    u = f"{API}/api/v2/icesat2/collections/ATL08/tracks/{track}/dates"
    j = json.loads(http_get(u, 60))
    return j["dates"]

def fetch_profile(track, date, minx, miny, maxx, maxy):
    u = (f"{API}/api/icesat2/atl08?date={date}&trackId={track}"
         f"&minx={minx}&miny={miny}&maxx={maxx}&maxy={maxy}"
         f"&outputFormat=json&client=hermes-k11b")
    j = json.loads(http_get(u, 180))
    return j

def build_points(j, point_lat, point_lon, window_m):
    """Return list of dicts {lat, lon, elev, dist_km, in_window} for all beams,
    dedup by sorted along-track order; mark points within window_m of the site."""
    pts = []
    for s in j.get("series", []):
        beam = s["beam"]
        for (lat, lon, elev, canopy) in s["lat_lon_elev_canopy"]:
            pts.append({"lat": lat, "lon": lon, "elev": elev, "beam": beam})
    if not pts:
        return []
    # order by along-track: sort by distance from first point (track is monotone-ish)
    pts.sort(key=lambda p: haversine_km(pts[0]["lat"], pts[0]["lon"], p["lat"], p["lon"]))
    # cumulative distance
    for i, p in enumerate(pts):
        if i == 0:
            p["dist_km"] = 0.0
        else:
            p["dist_km"] = pts[i-1]["dist_km"] + haversine_km(
                pts[i-1]["lat"], pts[i-1]["lon"], p["lat"], p["lon"])
        p["in_window"] = haversine_km(p["lat"], p["lon"], point_lat, point_lon) * 1000 <= window_m
    return pts

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--point", default="31.80,54.50")
    ap.add_argument("--window-m", type=float, default=1500.0)
    ap.add_argument("--bbox", default="31.60,54.30,32.00,54.70")
    ap.add_argument("--date", default=None, help="prefer this date (YYYY-MM-DD); else newest in list")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    lon0, lat0 = map(float, args.point.split(","))
    minx, miny, maxx, maxy = map(float, args.bbox.split(","))
    tracks = list_tracks(minx, miny, maxx, maxy)
    if not tracks:
        print("NO_TRACKS")
        return 2
    track = tracks[0]
    dates = list_dates(track)
    if args.date and args.date in dates:
        date = args.date
    else:
        date = dates[-1]  # newest
    j = fetch_profile(track, date, minx, miny, maxx, maxy)
    pts = build_points(j, lat0, lon0, args.window_m)
    os.makedirs(args.out, exist_ok=True)
    # write CSV
    csv_path = os.path.join(args.out, f"atl08_{track}_{date}.csv")
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["lat","lon","elev_m","dist_km","in_window","beam"])
        w.writeheader()
        for p in pts:
            w.writerow(p)
    meta = {"product": j.get("product"), "trackId": j.get("trackId"),
            "date": date, "point": [lon0, lat0], "window_m": args.window_m,
            "n_points": len(pts), "source": "OpenAltimetry (NASA ICESat-2 ATL08, no account)",
            "beams": [s["beam"] for s in j.get("series", [])]}
    with open(os.path.join(args.out, f"atl08_{track}_{date}_meta.json"), "w") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    print(json.dumps(meta, ensure_ascii=False))
    print("CSV:", csv_path)
    return 0

if __name__ == "__main__":
    sys.exit(main())

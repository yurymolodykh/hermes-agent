#!/usr/bin/env python3
"""K11b: render ATL08 along-track elevation profile from CSV (numpy+PIL, offline).
Reads output/atl08_<track>_<date>.csv, draws elevation vs along-track distance,
marks the участок (window band projected at the track point nearest the site),
axis labels, date, track. No network at render time.
"""
import argparse, csv, math, os
import numpy as np
from PIL import Image, ImageDraw, ImageFont

def hk(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2-lat1); dl = math.radians(lon2-lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(a))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--window", type=float, default=1500.0)
    ap.add_argument("--track", required=True)
    ap.add_argument("--date", required=True)
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.csv)))
    lat = np.array([float(r["lat"]) for r in rows])
    lon = np.array([float(r["lon"]) for r in rows])
    elev = np.array([float(r["elev_m"]) for r in rows])
    dist = np.array([float(r["dist_km"]) for r in rows])

    # nearest track point to site
    d2 = (lat-a.lat)**2 + (lon-a.lon)**2
    b_idx = int(np.argmin(d2))
    sdist = float(dist[b_idx])
    # focus window around the site projection
    focus_km = 60.0
    lo, hi = sdist - focus_km, sdist + focus_km
    mask = (dist >= lo) & (dist <= hi)
    x = dist[mask]; y = elev[mask]
    ymin, ymax = float(y.min()), float(y.max())
    pad = max((ymax-ymin)*0.14, 2.0)
    ymin, ymax = ymin-pad, ymax+pad
    xmin, xmax = float(x.min()), float(x.max())
    near_km = hk(lat[b_idx], lon[b_idx], a.lat, a.lon)

    W, H = 1500, 920
    M = {"l": 120, "r": 70, "t": 100, "b": 80}
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    fp = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    f_tit = ImageFont.truetype(fp, 30); f_ax = ImageFont.truetype(fp, 26)
    f_tk = ImageFont.truetype(fp, 20); f_cap = ImageFont.truetype(fp, 19)
    px, py = W-M["l"]-M["r"], H-M["t"]-M["b"]
    dr.rectangle([M["l"], M["t"], M["l"]+px, M["t"]+py], outline="#333333")
    X = lambda v: M["l"] + (v-xmin)/(xmax-xmin)*px
    Y = lambda v: M["t"] + py - (v-ymin)/(ymax-ymin)*py
    for g in range(8):
        vx = xmin + (xmax-xmin)*g/7
        dr.line([X(vx), M["t"], X(vx), M["t"]+py], fill="#e6e6e6")
        dr.text((X(vx)-10, M["t"]+py+8), f"{vx:.0f}", font=f_tk, fill="#444")
    for gg in range(6):
        vy = ymin + (ymax-ymin)*gg/5
        dr.line([M["l"], Y(vy), M["l"]+px, Y(vy)], fill="#e6e6e6")
        dr.text((M["l"]-58, Y(vy)-10), f"{vy:.0f}", font=f_tk, fill="#444")
    dr.text((M["l"]+px//2-70, M["t"]+py+10), "расстояние вдоль трека, км", font=f_ax, fill="#000")
    dr.text((10, M["t"]+py//2-10), "высота рельефа, м", font=f_ax, fill="#000")
    bx0, bx1 = sdist - a.window/1000, sdist + a.window/1000
    dr.rectangle([X(max(bx0,xmin)), M["t"], X(bx1), M["t"]+py], fill="#fff0c2", outline="#e0b84a")
    dr.text((X(bx0)+6, M["t"]+6), f"участок ({a.lon:.2f}, {a.lat:.2f}) ±{a.window:.0f} м", font=f_cap, fill="#7a5c00")
    line = [(X(x[i]), Y(y[i])) for i in range(len(x))]
    if len(line) > 1:
        dr.line(line, fill="#1f5fa8", width=3)
    dr.text((M["l"], 20), f"Профиль рельефа вдоль трека ICESat-2 ATL08 — трек {a.track}, дата {a.date}", font=f_tit, fill="#000")
    dr.text((M["l"], 62), f"OpenAltimetry (NASA ICESat-2 ATL08, без аккаунта) · ближайшая точка трека к участку ≈ {near_km:.1f} км · точек {len(x)}", font=f_cap, fill="#444")
    img.save(a.out)
    print("WROTE", a.out, os.path.getsize(a.out), "pts", len(x), "near_km", round(near_km,2))

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""K11b: build the combined report.html — K11 gallery + ATL08 lidar profiles +
archival frames, all offline, with captions «канал / дата / разрешение / источник / лицензия»,
and a «Что не удалось показать» section. No external requests at open time.
Writes report.html next to the assets in the same dir.
"""
import os, html

RD = os.path.dirname(os.path.abspath(__file__))
def sz(f):
    p = os.path.join(RD, f)
    return os.path.getsize(p) if os.path.exists(p) else 0

def esc(s): return html.escape(s)

def fig(src, alt, cap):
    return (f"<figure><img class='img' src='{src}' alt='{esc(alt)}' loading='lazy'>"
            f"<figcaption>{esc(cap)} · {sz(src)} Б</figcaption></figure>")

# ---- data items (caption: канал / дата / разрешение / источник / лицензия) ----
gallery = [
    ("copdem30_hillshade_az315.png",
     "copdem30 / «рельеф» / 26.9 м/пик / Copernicus (EU ESA) / лицензия Copernicus (free/open) — отмывка азимут 315°"),
    ("copdem30_hillshade_az45.png",
     "copdem30 / «рельеф» / 26.9 м/пик / Copernicus (EU ESA) / лицензия Copernicus (free/open) — отмывка азимут 45°"),
    ("copdem30_hillshade_az135.png",
     "copdem30 / «рельеф» / 26.9 м/пик / Copernicus (EU ESA) / лицензия Copernicus (free/open) — отмывка азимут 135°"),
    ("copdem30_hillshade_az225.png",
     "copdem30 / «рельеф» / 26.9 м/пик / Copernicus (EU ESA) / лицензия Copernicus (free/open) — отмывка азимут 225°"),
    ("landsat_2026-09-10.png",
     "landsat / 2026-09-10 / 30.0 м/пик / USGS Landsat 8-9 (Planetary Computer STAC) / USGS (public domain)"),
    ("landsat_2026-10-20.png",
     "landsat / 2026-10-20 / 30.0 м/пик / USGS Landsat 8-9 (Planetary Computer STAC) / USGS (public domain)"),
    ("landsat_2026-10-28.png",
     "landsat / 2026-10-28 / 30.0 м/пик / USGS Landsat 8-9 (Planetary Computer STAC) / USGS (public domain)"),
]
atl08 = [
    ("atl08_profile_1013_2024-08-22.png",
     "atl08 (ICESat-2 ATL08) / 2024-08-22 / ~1.0 м/пик вдоль трека (трек 1013, ближайшая точка ~2.65 км) / NASA ICESat-2 ATL08 через OpenAltimetry (без аккаунта) / NASA (общественное достояние)"),
    ("atl08_profile_1013_2026-08-19.png",
     "atl08 (ICESat-2 ATL08) / 2026-08-19 / ~1.0 м/пик вдоль трека (трек 1013, ближайшая точка ~12.1 км) / NASA ICESat-2 ATL08 через OpenAltimetry (без аккаунта) / NASA (общественное достояние)"),
]
archival = [
    ("arch_tugx819sk_ex20_1.jpg",
     "архив (немецкая аэрофотосъёмка) / 1941-07-05 / масштаб 1:30000 / NARA RG 373, серия German Flown Aerial Photographs, кадр TUGX 819 SK, Exposure 20 (NAID 502663732, Красный Бор) / Access & Use: Unrestricted"),
    ("arch_tugx819sk_ex20_2.jpg",
     "архив (немецкая аэрофотосъёмка) / 1941-07-05 / масштаб 1:30000 / NARA RG 373, кадр TUGX 819 SK, Exposure 20 (NAID 502663732, Красный Бор) — 2-й скан / Access & Use: Unrestricted"),
    ("arch_tugx818_ex101_1.jpg",
     "архив (немецкая аэрофотосъёмка) / 1943-10-14 / масштаб 1:13500 / NARA RG 373, кадр TUGX 818, Exposure 101 (NAID 502663683, Смоленск) / Access & Use: Unrestricted"),
]

# full-res files kept alongside
data_files = ["atl08_1013_2024-08-22.csv"]

def block(title, items, pair=False):
    out = [f"<h2>{title}</h2>"]
    if pair:
        out.append("<div class='pair'>")
    for src, cap in items:
        out.append(fig(src, cap, cap))
    if pair:
        out.append("</div>")
    return "\n".join(out)

fail_items = [
    ("sentinel1 / 2026-12-09",
     "нет покрытия на участок (54.50, 31.80): сцена lon 29.870..33.824, lat 51.368..53.850 — точка южнее сцены"),
    ("sentinel2 / 2026-12-05, 2026-12-07",
     "нет покрытия на участок (54.50, 31.80): внешний охват сцены по геопривязке"),
]

HEAD = """<!doctype html><html lang='ru'><head><meta charset='utf-8'>
<title>Снимки по участку + лидар ATL08 + архивные кадры</title>
<style>body{font-family:sans-serif;max-width:1100px;margin:24px auto;color:#222}h2{border-bottom:2px solid #999;padding-bottom:4px}.img{max-width:100%;border:1px solid #ccc;cursor:zoom-in;display:block}figcaption{font-size:12px;color:#444;margin:4px 0 14px}figure{margin:10px 0}.pair{display:flex;gap:10px;flex-wrap:wrap}.pair figure{flex:1;min-width:300px}.fail{border-left:4px solid #b33;padding:6px 10px;margin:6px 0}.oknote{border-left:4px solid #3a7;padding:6px 10px;margin:6px 0}ul.files{font-size:12px;color:#333}code{background:#f2f2f2;padding:0 4px}</style>
<script>document.addEventListener('click',function(e){var t=e.target;if(t && (t.className==='img'||t.tagName==='IMG')){var lb=document.getElementById('lb');lb.style.display='flex';lb.style.flexDirection='column';lb.querySelector('img').src=t.currentSrc||t.src;lb.querySelector('.cap').textContent=t.alt||t.getAttribute('alt')||'';}else if(e.target&&e.target.id==='lb'){e.target.style.display='none';}});</script></head><body><div id='lb'><img alt=''><div class='cap'></div></div>
"""

body = [HEAD]
body.append("<h1>Снимки по участку + профиль лидара ATL08 + архивные кадры</h1>")
body.append("<p>Точка: 31.80, 54.50 · окно 1500 м</p>")
body.append("<p>Каналы: спутниковые снимки (K11), профиль рельефа вдоль трека ICESat-2 (K11b), архивная аэрофотосъёмка (K7). Все файлы локальные — отчёт открывается без сети.</p>")

body.append(block("Лидар — профиль рельефа вдоль трека ICESat-2 (ATL08)", atl08, pair=False))
body.append(block("Галерея спутниковых снимков", gallery))
body.append("<h2>Исторические архивные кадры (аэрофотосъёмка)</h2>")
body.append("<p>Кадры из Национального архива США (NARA), серия German Flown Aerial Photographs (RG 373). Лицензия Unrestricted — скачивание разрешено по паспорту доступа. Полноразмерные сканы сохранены на диске.</p>")
for src, cap in archival:
    body.append(fig(src, cap, cap))
body.append("<h2>Файлы на диске (рядом с отчётом)</h2><ul class='files'>")
for d in gallery + atl08 + archival + data_files:
    name = d[0] if isinstance(d, tuple) else d
    body.append(f"<li><code>{name}</code> — {sz(name)} Б</li>")
body.append("</ul>")
body.append("<h2>Что не удалось показать</h2>")
for k, reason in fail_items:
    body.append(f"<div class='fail'><b>{esc(k)}</b>: {esc(reason)}</div>")
body.append("</body></html>")

path = os.path.join(RD, "report.html")
with open(path, "w") as f:
    f.write("\n".join(body))
print("WROTE", path, os.path.getsize(path))

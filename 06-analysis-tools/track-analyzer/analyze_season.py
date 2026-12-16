#!/usr/bin/env python3
"""
Trophy-Raids Season GPX Analyzer
Parses all GPX tracks in a directory, computes motorsport speed-zone breakdowns,
detects winching/bog-down/repair episodes, groups multi-day events, and generates:
  1. Interactive HTML dashboard (Leaflet map + speed-colored tracks + episode markers + charts)
  2. Markdown analytical report for MkDocs
"""

import os
import sys
import glob
import json
import math
import statistics
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(r"c:\Users\User\Documents\trophy-raids")
RAW_DIR = ROOT / "05-races-and-stages" / "past-races-raw"
OUT_DIR = ROOT / "05-races-and-stages" / "2025-2026-season-analysis"

# Speed zones (km/h)
ZONES = [
    ("stop",   0.0,  0.8,  "Стоп / ремонт / размотка (<0.8 км/ч)",      "#ef4444"),
    ("winch",  0.8,  4.5,  "Лебежение / тяжёлое болото (0.8–4.5)",      "#f97316"),
    ("swamp",  4.5, 12.0,  "Ковёр / колея / лес (4.5–12)",              "#eab308"),
    ("forest",12.0, 25.0,  "Лесные дороги / просеки (12–25)",           "#22c55e"),
    ("fast",  25.0, 200.0, "Быстрые перегоны / грейдер (>25)",          "#3b82f6"),
]


def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(min(1.0, a)))


def parse_time(s):
    if not s:
        return None
    return datetime.fromisoformat(s.strip().replace("Z", "+00:00"))


def parse_gpx(filepath: Path):
    tree = ET.parse(filepath)
    root = tree.getroot()
    ns = {"g": root.tag.split("}")[0].strip("{")} if "}" in root.tag else {}
    trkpts = root.findall(".//g:trkpt", ns) if ns else root.findall(".//trkpt")

    pts = []
    for p in trkpts:
        lat = float(p.attrib["lat"])
        lon = float(p.attrib["lon"])
        t_el = p.find("g:time", ns) if ns else p.find("time")
        ele_el = p.find("g:ele", ns) if ns else p.find("ele")
        t = parse_time(t_el.text) if (t_el is not None and t_el.text) else None
        ele = float(ele_el.text) if (ele_el is not None and ele_el.text) else None
        pts.append((lat, lon, t, ele))

    if len(pts) < 2:
        return None

    # Compute raw segments
    segs = []
    gap_count = 0
    gap_time = 0.0
    for i in range(1, len(pts)):
        lat1, lon1, t1, e1 = pts[i - 1]
        lat2, lon2, t2, e2 = pts[i]
        d = haversine(lat1, lon1, lat2, lon2)
        dt = (t2 - t1).total_seconds() if (t1 and t2) else 0.0
        if dt <= 0:
            continue
        if dt > 300:
            gap_count += 1
            gap_time += dt
            continue
        v = (d / dt) * 3.6
        if v > 130:
            continue
        segs.append({
            "lat1": lat1, "lon1": lon1,
            "lat2": lat2, "lon2": lon2,
            "t1": t1, "t2": t2,
            "d": d, "dt": dt, "v": v,
            "ele": e2
        })

    if not segs:
        return None

    # Sampling rate stats
    dts = [s["dt"] for s in segs]
    med_dt = statistics.median(dts) if dts else 0.0
    avg_dt = statistics.mean(dts) if dts else 0.0

    # Smooth speeds (3-point moving median) for robust max speed & episode detection
    raw_v = [s["v"] for s in segs]
    smooth_v = []
    for i in range(len(raw_v)):
        lo = max(0, i - 2)
        hi = min(len(raw_v), i + 3)
        smooth_v.append(statistics.median(raw_v[lo:hi]))
    for s, sv in zip(segs, smooth_v):
        s["sv"] = sv

    total_dist = sum(s["d"] for s in segs)
    active_time = sum(s["dt"] for s in segs)
    t_start_msk = segs[0]["t1"] + timedelta(hours=3)
    t_end_msk = segs[-1]["t2"] + timedelta(hours=3)
    wall_time = (segs[-1]["t2"] - segs[0]["t1"]).total_seconds()

    # Speed zones
    zone_sec = {z[0]: 0.0 for z in ZONES}
    zone_dist = {z[0]: 0.0 for z in ZONES}
    for s in segs:
        sv = s["sv"]
        for key, vmin, vmax, _, _ in ZONES:
            if vmin <= sv < vmax:
                zone_sec[key] += s["dt"]
                zone_dist[key] += s["d"]
                break

    moving_time = active_time - zone_sec["stop"]
    avg_speed = (total_dist / 1000.0) / (active_time / 3600.0) if active_time > 0 else 0.0
    moving_avg = (total_dist / 1000.0) / (moving_time / 3600.0) if moving_time > 0 else 0.0
    max_speed = max(smooth_v) if smooth_v else 0.0

    # Detect ALL slow episodes (sv < 2.5 km/h), split into:
    # - photo_stops: 0.5–4.5 min (штатное взятие точки / фото / перецепка)
    # - real_problems: >= 5 min (реальные залипы / тяжёлое лебежение / ремонт)
    raw_episodes = []
    cur = None
    blip_time = 0.0
    for idx, s in enumerate(segs):
        is_slow = s["sv"] < 2.5
        if is_slow:
            if cur is None:
                cur = {"start_idx": idx, "end_idx": idx, "dt": s["dt"], "d": s["d"], "stop_dt": s["dt"] if s["sv"] < 0.8 else 0.0}
                blip_time = 0.0
            else:
                cur["end_idx"] = idx
                cur["dt"] += s["dt"] + blip_time
                cur["d"] += s["d"]
                if s["sv"] < 0.8:
                    cur["stop_dt"] += s["dt"]
                blip_time = 0.0
        else:
            if cur is not None:
                blip_time += s["dt"]
                if blip_time > 25.0:
                    if cur["dt"] >= 30.0:
                        raw_episodes.append(cur)
                    cur = None
                    blip_time = 0.0
    if cur is not None and cur["dt"] >= 30.0:
        raw_episodes.append(cur)

    photo_stops_cnt = 0
    photo_stops_min = 0.0
    parsed_episodes = []
    for ep in raw_episodes:
        dur_min = ep["dt"] / 60.0
        if dur_min < 5.0:
            photo_stops_cnt += 1
            photo_stops_min += dur_min
            continue
        s0 = segs[ep["start_idx"]]
        t0 = s0["t1"] + timedelta(hours=3)
        dist_m = ep["d"]
        avg_ep_v = (dist_m / 1000.0) / (ep["dt"] / 3600.0) if ep["dt"] > 0 else 0.0
        if dist_m < 25.0 and avg_ep_v < 0.35:
            kind = "Длинный стоп / ремонт / старт-финиш"
            color = "#ef4444"
        else:
            kind = "Залип / лебежение рывками"
            color = "#f97316"
        parsed_episodes.append({
            "time_msk": t0.strftime("%H:%M"),
            "dur_min": round(dur_min, 1),
            "dist_m": round(dist_m),
            "avg_v": round(avg_ep_v, 2),
            "stop_pct": round(100.0 * ep["stop_dt"] / ep["dt"]) if ep["dt"] > 0 else 0,
            "kind": kind,
            "color": color,
            "lat": round(s0["lat1"], 5),
            "lon": round(s0["lon1"], 5),
        })
    parsed_episodes.sort(key=lambda x: x["dur_min"], reverse=True)

    # Downsample polyline for smooth HTML map rendering (max ~900 segments per track)
    step = max(1, len(segs) // 900)
    map_segs = []
    for i in range(0, len(segs), step):
        s = segs[i]
        sv = s["sv"]
        col = ZONES[-1][4]
        for _, vmin, vmax, _, c in ZONES:
            if vmin <= sv < vmax:
                col = c
                break
        map_segs.append([
            round(s["lat1"], 5), round(s["lon1"], 5),
            round(s["lat2"], 5), round(s["lon2"], 5),
            col, round(sv, 1)
        ])

    return {
        "file": filepath.name,
        "date": t_start_msk.strftime("%Y-%m-%d"),
        "start_msk": t_start_msk.strftime("%Y-%m-%d %H:%M"),
        "end_msk": t_end_msk.strftime("%H:%M"),
        "points": len(pts),
        "med_dt": round(med_dt, 1),
        "avg_dt": round(avg_dt, 1),
        "photo_stops_cnt": photo_stops_cnt,
        "photo_stops_min": round(photo_stops_min, 1),
        "dist_km": round(total_dist / 1000.0, 2),
        "active_min": round(active_time / 60.0, 1),
        "wall_min": round(wall_time / 60.0, 1),
        "gap_count": gap_count,
        "gap_min": round(gap_time / 60.0, 1),
        "avg_v": round(avg_speed, 1),
        "moving_v": round(moving_avg, 1),
        "max_v": round(max_speed, 1),
        "start_lat": round(segs[0]["lat1"], 4),
        "start_lon": round(segs[0]["lon1"], 4),
        "zones_min": {k: round(v / 60.0, 1) for k, v in zone_sec.items()},
        "zones_pct": {k: round(100.0 * v / active_time, 1) if active_time > 0 else 0.0 for k, v in zone_sec.items()},
        "zones_km": {k: round(v / 1000.0, 2) for k, v in zone_dist.items()},
        "episodes": parsed_episodes[:15],
        "episodes_total": len(parsed_episodes),
        "map_segs": map_segs,
    }


KNOWN_EVENTS = {
    "2025-11-02": "Закрытие сезона ЛО (Приозерский р-н, Моторное)",
    "2026-05-01": "Ч-т СЗФО «Ленинград-Трофи 2026» (Моторное, ЛО)",
    "2026-06-01": "1-й этап ЧР 2026 / Ладога-Трофи (Инема / Лодейное Поле)",
    "2026-07-18": "Этап СЗФО / ЛО (Волосовский / Лужский р-н)",
    "2026-08-22": "Вечерний выезд / тренировка (Моторное, ЛО)",
    "2026-10-03": "Чемпионат СПб и ЛО 2026 (Моторное, ЛО)",
    "2026-10-17": "Финал (3-й этап) ЧР 2026 (Тамбовская обл.)",
}


def group_events(tracks):
    events = []
    for t in tracks:
        dt_obj = datetime.strptime(t["date"], "%Y-%m-%d")
        placed = False
        for ev in events:
            last = ev["tracks"][-1]
            last_dt = datetime.strptime(last["date"], "%Y-%m-%d")
            day_diff = abs((dt_obj - last_dt).days)
            geo_km = haversine(t["start_lat"], t["start_lon"], last["start_lat"], last["start_lon"]) / 1000.0
            if day_diff <= 2 and geo_km < 60:
                ev["tracks"].append(t)
                placed = True
                break
        if not placed:
            events.append({"tracks": [t]})
    for i, ev in enumerate(events, 1):
        dates = sorted({x["date"] for x in ev["tracks"]})
        d_str = dates[0] if len(dates) == 1 else f"{dates[0]} … {dates[-1]}"
        known = KNOWN_EVENTS.get(dates[0], f"Выезд #{i}")
        ev["id"] = i
        ev["title"] = f"{known} ({d_str})"
        ev["lat"] = ev["tracks"][0]["start_lat"]
        ev["lon"] = ev["tracks"][0]["start_lon"]
        for x in ev["tracks"]:
            x["event_id"] = i
            x["event_title"] = ev["title"]
    return events


def generate_html(tracks, events, out_path: Path):
    # Prepare lightweight JSON payload for browser
    payload = {
        "zones": [{"key": z[0], "label": z[3], "color": z[4]} for z in ZONES],
        "events": [{"id": e["id"], "title": e["title"], "lat": e["lat"], "lon": e["lon"], "count": len(e["tracks"])} for e in events],
        "tracks": tracks,
    }

    total_km = round(sum(t["dist_km"] for t in tracks), 1)
    total_h = round(sum(t["active_min"] for t in tracks) / 60.0, 1)
    total_stop_h = round(sum(t["zones_min"]["stop"] for t in tracks) / 60.0, 1)
    total_winch_h = round(sum(t["zones_min"]["winch"] for t in tracks) / 60.0, 1)
    total_swamp_h = round(sum(t["zones_min"]["swamp"] for t in tracks) / 60.0, 1)
    stop_pct = round(100.0 * total_stop_h / total_h, 1) if total_h else 0
    winch_pct = round(100.0 * total_winch_h / total_h, 1) if total_h else 0

    html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Анализ 13 треков (2025–2026) — Трофи-рейды ЧР 2027</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  :root {{
    --bg: #0f172a; --card: #1e293b; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ padding: 14px 20px; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; }}
  header h1 {{ margin: 0; font-size: 1.15rem; }}
  header .sub {{ color: var(--muted); font-size: 0.85rem; }}
  .container {{ max-width: 1440px; margin: 0 auto; padding: 16px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 16px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }}
  .kpi .val {{ font-size: 1.45rem; font-weight: 700; color: var(--accent); }}
  .kpi .lbl {{ font-size: 0.78rem; color: var(--muted); margin-top: 2px; }}
  .layout {{ display: grid; grid-template-columns: 360px 1fr; gap: 16px; }}
  @media (max-width: 960px) {{ .layout {{ grid-template-columns: 1fr; }} }}
  .panel {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }}
  .track-list {{ max-height: 540px; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }}
  .track-item {{ padding: 10px 12px; border-radius: 8px; border: 1px solid var(--border); cursor: pointer; background: #0f172a; transition: border-color 0.15s; }}
  .track-item:hover, .track-item.active {{ border-color: var(--accent); background: #1e293b; }}
  .track-item .t-title {{ font-weight: 600; font-size: 0.88rem; display: flex; justify-content: space-between; }}
  .track-item .t-meta {{ font-size: 0.76rem; color: var(--muted); margin-top: 3px; }}
  .bar {{ display: flex; height: 8px; border-radius: 4px; overflow: hidden; margin-top: 6px; background: #334155; }}
  #map {{ height: 500px; border-radius: 8px; border: 1px solid var(--border); }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 10px; font-size: 0.78rem; color: var(--muted); }}
  .legend span {{ display: inline-flex; align-items: center; gap: 5px; }}
  .dot {{ width: 10px; height: 10px; border-radius: 50%; display: inline-block; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; margin-top: 10px; }}
  th, td {{ padding: 7px 8px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; }}
  tr.ep-row {{ cursor: pointer; }}
  tr.ep-row:hover {{ background: rgba(245, 158, 11, 0.12); }}
  .pill {{ display: inline-block; padding: 2px 7px; border-radius: 99px; font-size: 0.72rem; font-weight: 600; color: #fff; }}
  .detail-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 8px; margin: 10px 0; }}
  .mini {{ background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }}
  .mini b {{ font-size: 1.05rem; color: var(--text); }}
  .mini div {{ font-size: 0.72rem; color: var(--muted); }}
</style>
</head>
<body>
<header>
  <div>
    <h1>🗺️ Анализ 13 треков (2025–2026) — Трофи-рейды</h1>
    <div class="sub">Распределение времени по скоростям, зоны лебежения (0.8–4.5 км/ч) и точки длинных простоев (&ge;3 мин)</div>
  </div>
  <div class="sub">Кликните по треку слева или по эпизоду в таблице, чтобы приблизить точку на карте</div>
</header>

<div class="container">
  <div class="kpi-grid">
    <div class="kpi"><div class="val">{len(tracks)}</div><div class="lbl">Треков ({len(events)} выездов)</div></div>
    <div class="kpi"><div class="val">{total_km} км</div><div class="lbl">Суммарная дистанция</div></div>
    <div class="kpi"><div class="val">{total_h} ч</div><div class="lbl">Активного времени</div></div>
    <div class="kpi"><div class="val">{total_stop_h} ч ({stop_pct}%)</div><div class="lbl">Стоп / ремонт / размотка (&lt;0.8 км/ч)</div></div>
    <div class="kpi"><div class="val">{total_winch_h} ч ({winch_pct}%)</div><div class="lbl">Лебежение / болото (0.8–4.5 км/ч)</div></div>
    <div class="kpi"><div class="val">{total_swamp_h} ч</div><div class="lbl">Ковёр / колея (4.5–12 км/ч)</div></div>
  </div>

  <div class="layout">
    <div class="panel">
      <div style="font-weight:700; margin-bottom:8px;">Список треков</div>
      <div class="track-list" id="trackList"></div>
    </div>

    <div style="display:flex; flex-direction:column; gap:16px;">
      <div class="panel">
        <div id="trackHeader" style="font-weight:700; font-size:1rem; margin-bottom:8px;">Выберите трек</div>
        <div class="detail-grid" id="trackStats"></div>
        <div id="map"></div>
        <div class="legend" id="legend"></div>
      </div>

      <div class="panel">
        <div style="font-weight:700; margin-bottom:4px;">Реальные залипы и длинные простои на выбранном треке (&ge; 5 мин, &lt; 2.5 км/ч)</div>
        <div class="sub">Короткие остановки 0.5–5 мин (поиск точки, выставление машины, фото) отфильтрованы как штатные. Клик по строке — зум на карте.</div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr><th>Время (МСК)</th><th>Длит.</th><th>Пройдено</th><th>Ср. ск.</th><th>Тип</th><th>Координаты</th></tr>
            </thead>
            <tbody id="epTable"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
const DATA = {json.dumps(payload, ensure_ascii=False)};

const map = L.map('map').setView([56.0, 38.0], 6);
const osm = L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{ maxZoom: 18, attribution: '&copy; OSM' }});
const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ maxZoom: 18, attribution: '&copy; Esri' }});
osm.addTo(map);
L.control.layers({{ 'Карта OSM': osm, 'Спутник Esri': sat }}).addTo(map);

let activeLayer = L.layerGroup().addTo(map);

// Legend
const legEl = document.getElementById('legend');
DATA.zones.forEach(z => {{
  legEl.innerHTML += `<span><i class="dot" style="background:${{z.color}}"></i>${{z.label}}</span>`;
}});

function renderList(selectedIdx) {{
  const list = document.getElementById('trackList');
  list.innerHTML = '';
  DATA.tracks.forEach((t, idx) => {{
    const barHtml = DATA.zones.map(z => `<div style="width:${{t.zones_pct[z.key]}}%;background:${{z.color}}" title="${{z.label}}: ${{t.zones_pct[z.key]}}%"></div>`).join('');
    const div = document.createElement('div');
    div.className = 'track-item' + (idx === selectedIdx ? ' active' : '');
    div.innerHTML = `
      <div class="t-title"><span>${{t.start_msk}}</span><span style="color:#f59e0b">${{t.dist_km}} км</span></div>
      <div class="t-meta">${{t.event_title}} · ${{Math.round(t.active_min)}} мин · ср. ${{t.avg_v}} км/ч · стоп ${{t.zones_pct.stop}}% · лебёдка ${{t.zones_pct.winch}}%</div>
      <div class="t-meta" style="opacity:0.75">${{t.file}}</div>
      <div class="bar">${{barHtml}}</div>
    `;
    div.onclick = () => selectTrack(idx);
    list.appendChild(div);
  }});
}}

function selectTrack(idx) {{
  renderList(idx);
  const t = DATA.tracks[idx];
  document.getElementById('trackHeader').textContent = `${{t.event_title}} — ${{t.file}} (${{t.start_msk}}–${{t.end_msk}} МСК)`;

  const stats = document.getElementById('trackStats');
  stats.innerHTML = `
    <div class="mini"><b>${{t.dist_km}} км</b><div>Дистанция</div></div>
    <div class="mini"><b>${{(t.active_min/60).toFixed(2)}} ч</b><div>Активное время (${{t.active_min}} мин)</div></div>
    <div class="mini"><b>${{t.avg_v}} / ${{t.moving_v}} км/ч</b><div>Ср. общая / в движении</div></div>
    <div class="mini"><b>${{t.max_v}} км/ч</b><div>Макс. (фильтр.)</div></div>
    <div class="mini"><b style="color:#ef4444">${{t.zones_min.stop}} мин (${{t.zones_pct.stop}}%)</b><div>Стоп (&lt;0.8 км/ч)</div></div>
    <div class="mini"><b style="color:#f97316">${{t.zones_min.winch}} мин (${{t.zones_pct.winch}}%)</b><div>Лебежение (0.8–4.5)</div></div>
    <div class="mini"><b style="color:#eab308">${{t.photo_stops_cnt}} шт (${{t.photo_stops_min}} м)</b><div>Штатные фото-стопы (0.5–5м)</div></div>
    <div class="mini"><b style="color:#ef4444">${{t.episodes_total}}</b><div>Реальных залипов &ge; 5 мин</div></div>
    <div class="mini"><b>${{t.med_dt}} с / ${{t.avg_dt}} с</b><div>Шаг GPS (медиана / ср.)</div></div>
  `;

  activeLayer.clearLayers();
  const bounds = [];
  t.map_segs.forEach(s => {{
    const line = L.polyline([[s[0], s[1]], [s[2], s[3]]], {{ color: s[4], weight: 4, opacity: 0.9 }});
    line.bindTooltip(`${{s[5]}} км/ч`);
    line.addTo(activeLayer);
    bounds.push([s[0], s[1]]);
  }});

  // Start / End markers
  if (t.map_segs.length) {{
    const s0 = t.map_segs[0];
    const sN = t.map_segs[t.map_segs.length - 1];
    L.circleMarker([s0[0], s0[1]], {{ radius: 7, color: '#fff', fillColor: '#22c55e', fillOpacity: 1 }}).bindPopup('<b>СТАРТ</b><br>' + t.start_msk).addTo(activeLayer);
    L.circleMarker([sN[2], sN[3]], {{ radius: 7, color: '#fff', fillColor: '#3b82f6', fillOpacity: 1 }}).bindPopup('<b>ФИНИШ</b><br>' + t.end_msk).addTo(activeLayer);
  }}

  // Episode markers + table
  const tbody = document.getElementById('epTable');
  tbody.innerHTML = '';
  if (!t.episodes.length) {{
    tbody.innerHTML = '<tr><td colspan="6" style="color:#94a3b8">Длинных затыков &ge; 3 мин не зафиксировано</td></tr>';
  }}
  t.episodes.forEach(ep => {{
    const m = L.circleMarker([ep.lat, ep.lon], {{ radius: 7, color: '#fff', weight: 1.5, fillColor: ep.color, fillOpacity: 0.95 }})
      .bindPopup(`<b>${{ep.kind}}</b><br>Время: ${{ep.time_msk}} МСК<br>Длительность: <b>${{ep.dur_min}} мин</b><br>Пройдено: ${{ep.dist_m}} м (${{ep.avg_v}} км/ч)`)
      .addTo(activeLayer);
    const tr = document.createElement('tr');
    tr.className = 'ep-row';
    tr.innerHTML = `
      <td>${{ep.time_msk}}</td>
      <td><b>${{ep.dur_min}} мин</b></td>
      <td>${{ep.dist_m}} м</td>
      <td>${{ep.avg_v}} км/ч</td>
      <td><span class="pill" style="background:${{ep.color}}">${{ep.kind}}</span></td>
      <td>${{ep.lat}}, ${{ep.lon}}</td>
    `;
    tr.onclick = () => {{ map.setView([ep.lat, ep.lon], 16); m.openPopup(); }};
    tbody.appendChild(tr);
  }});

  if (bounds.length) map.fitBounds(bounds, {{ padding: [24, 24] }});
}}

selectTrack(0);
</script>
</body>
</html>
"""
    out_path.write_text(html, encoding="utf-8")


def generate_markdown(tracks, events, out_path: Path):
    total_km = sum(t["dist_km"] for t in tracks)
    total_min = sum(t["active_min"] for t in tracks)
    total_h = total_min / 60.0
    z_totals = {z[0]: sum(t["zones_min"][z[0]] for t in tracks) for z in ZONES}
    z_pcts = {k: (100.0 * v / total_min if total_min else 0.0) for k, v in z_totals.items()}

    # Top 10 longest episodes across the entire season
    all_eps = []
    for t in tracks:
        for ep in t["episodes"]:
            all_eps.append({**ep, "date": t["date"], "file": t["file"], "event": t["event_title"]})
    all_eps.sort(key=lambda x: x["dur_min"], reverse=True)

    # Winch ROI estimate: 27V gives ~1.7-2.0x speed on moderate swamp mat; conservatively 35-45% time reduction on half of winch zone
    winch_min = z_totals["winch"]
    save_lo = round(winch_min * 0.25)
    save_hi = round(winch_min * 0.40)

    lines = [
        "# Анализ 13 треков прошлых гонок (сезон 2025–2026)",
        "",
        "Автоматический разбор всех 13 GPX-треков из `past-races-raw/`: распределение времени по скоростным зонам, карта затыков, простоев и лебежений.",
        "",
        "## Интерактивный дашборд (карта + все 13 треков + точки затыков)",
        "",
        "* [🗺️ Открыть интерактивный отчёт на весь экран](season-2025-2026-report.html){ target=\"_blank\" }",
        "",
        "<iframe src=\"season-2025-2026-report.html\" width=\"100%\" height=\"760\" style=\"border: 1px solid #444; border-radius: 8px; background: #0f172a;\"></iframe>",
        "",
        "---",
        "",
        "## 1. Сводка по всем 13 трекам (где реально теряется время)",
        "",
        f"* **Всего проанализировано:** **{len(tracks)} треков** ({len(events)} выездов/этапов)",
        f"* **Суммарная дистанция:** **{total_km:.1f} км**",
        f"* **Суммарное активное время:** **{total_h:.1f} ч** ({total_min:.0f} мин)",
        "",
        "| Скоростная зона | Время (ч / мин) | Доля времени | Инженерный смысл |",
        "| :--- | :---: | :---: | :--- |",
        f"| **Стоп / ремонт / размотка** (< 0.8 км/ч) | **{z_totals['stop']/60:.1f} ч** ({z_totals['stop']:.0f} мин) | **{z_pcts['stop']:.1f}%** | Главный резерв времени: ремонты, размотка/перецепка троса, паузы, навигация |",
        f"| **Лебежение / тяжёлое болото** (0.8–4.5 км/ч) | **{z_totals['winch']/60:.1f} ч** ({z_totals['winch']:.0f} мин) | **{z_pcts['winch']:.1f}%** | **Прямая зона эффекта овервольтажа 27 В** и 50-метрового троса |",
        f"| **Ковёр / колея / лес** (4.5–12 км/ч) | **{z_totals['swamp']/60:.1f} ч** ({z_totals['swamp']:.0f} мин) | **{z_pcts['swamp']:.1f}%** | Работа подвески, веса и габаритов машины |",
        f"| **Лесные дороги / просеки** (12–25 км/ч) | **{z_totals['forest']/60:.1f} ч** ({z_totals['forest']:.0f} мин) | **{z_pcts['forest']:.1f}%** | Темп пилота и энергоёмкость подвески |",
        f"| **Быстрые перегоны** (> 25 км/ч) | **{z_totals['fast']/60:.1f} ч** ({z_totals['fast']:.0f} мин) | **{z_pcts['fast']:.1f}%** | Лиазоны и грейдеры |",
        "",
        "---",
        "",
        "## 2. Таблица всех 13 треков (соревнования ЧР / СЗФО, частота GPS, фото-стопы vs залипы ≥5 мин)",
        "",
        "| Соревнование (по дате и GPS) | Дата и старт (МСК) | Шаг GPS (мед/ср) | Дист., км | Актив. время | Ср. ск. | Штат. стопы (0.5–5м) | Залипы ≥5м | 0.8–4.5 км/ч (ковёр/леб.) | Файл |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]

    for t in tracks:
        lines.append(
            f"| {t['event_title']} | {t['start_msk']}–{t['end_msk']} | {t['med_dt']}с / {t['avg_dt']}с | **{t['dist_km']}** | {t['active_min']:.0f} мин | "
            f"{t['avg_v']} | {t['photo_stops_cnt']} шт ({t['photo_stops_min']:.0f}м) | **{t['episodes_total']}** | "
            f"{t['zones_pct']['winch']}% ({t['zones_min']['winch']:.0f}м) | `{t['file']}` |"
        )

    lines += [
        "",
        "---",
        "",
        "## 3. Топ-12 самых длинных реальных залипов и простоев (≥ 5 мин)",
        "",
        "| Дата | Время (МСК) | Длит., мин | Пройдено, м | Ср. ск., км/ч | Классификация | Координаты |",
        "| :--- | :---: | :---: | :---: | :---: | :--- | :--- |",
    ]

    for ep in all_eps[:12]:
        lines.append(
            f"| {ep['date']} | {ep['time_msk']} | **{ep['dur_min']}** | {ep['dist_m']} | {ep['avg_v']} | {ep['kind']} | `{ep['lat']}, {ep['lon']}` |"
        )

    lines += [
        "",
        "---",
        "",
        "## 4. Методические пояснения и выводы для ЧР 2027",
        "",
        "1. **Штатные остановки (0.5–5 мин) vs реальные проблемы (≥ 5 мин):** короткие остановки на 1–3 минуты — это штатный поиск точки в локации, выставление машины и фотофиксация. В список проблем и маркеров на карте вынесены только **залипы ≥ 5 минут**.",
        "2. **Зона `0.8–4.5 км/ч` на болоте (два разных режима):**",
        "   - *Ровное движение* — аккуратный проход ковра на ручном газе (часто оба члена экипажа идут рядом, чтобы максимально облегчить машину и не порвать ковёр).",
        "   - *Движение рывками с паузами* — реальное лебежение с перецепками/переякориванием. Именно на этих участках овервольтаж **27 В** (в сочетании с новым 50-метровым тросом) даёт прямой выигрыш по времени.",
        "3. **Частота записи GPS:** на большинстве треков шаг составляет **3–5 секунд (медиана)**, средний **4–8 секунд** (при простоях навигатор прореживает точки). Для анализа темпа СУ этого достаточно, а для точного разбора лебежения рывками идеально дополнится логом ESP32.",
    ]

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(RAW_DIR.glob("*.gpx"))
    tracks = []
    for f in files:
        res = parse_gpx(f)
        if res:
            tracks.append(res)
    tracks.sort(key=lambda x: x["start_msk"])
    events = group_events(tracks)

    generate_html(tracks, events, OUT_DIR / "season-2025-2026-report.html")
    generate_markdown(tracks, events, OUT_DIR / "index.md")

    print(f"Analyzed {len(tracks)} tracks across {len(events)} events.")
    for t in tracks:
        print(
            f"Ev#{t['event_id']} | {t['start_msk']} | {t['dist_km']:6.2f} km | {t['active_min']:5.1f}m | "
            f"avg {t['avg_v']:4.1f} | max {t['max_v']:4.1f} | stop {t['zones_pct']['stop']:4.1f}% | "
            f"winch {t['zones_pct']['winch']:4.1f}% | eps {t['episodes_total']:2d} | {t['file']}"
        )


if __name__ == "__main__":
    main()

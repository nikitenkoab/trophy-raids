#!/usr/bin/env python3
"""
Final ChR 2026 (Tambov, 18.10.2026) Multi-Class Interactive Telemetry Viewer
Features:
  - Metric scale bar on map
  - Fixed zoom/pan when toggling crews (+ manual "На нас" button)
  - Color-by selector: Crew / Speed (km/h) / Onboard Voltage (V) with dynamic legend
  - Dynamic stop/bogdown duration slider (1..30 min) + speed-mode filter (pure stop vs slow bogdown)
  - Hover on stop marker -> exact start -> end time (MSK), duration, distance, min->end voltage
  - Hover on any track point -> exact MSK time, speed, voltage, km from start
  - Click A -> B on a track -> exact swamp transit time, distance, avg speed, voltage drop & recovery
  - Classes ordered: TR1 (top), TR2, Abs
"""

import csv
import json
import math
import statistics
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"c:\Users\User\Documents\trophy-raids")
USHA_GPX = ROOT / "05-races-and-stages" / "past-races-raw" / "track_20261018_082644.gpx"
MON_DIR = ROOT / "05-races-and-stages" / "chr-monitoring-raw" / "tracks"
OUT_DIR = ROOT / "05-races-and-stages" / "2026-10-chr-final-tambov-tr1"

PALETTE = [
    "#06b6d4", "#22c55e", "#ec4899", "#a855f7", "#3b82f6",
    "#ef4444", "#14b8a6", "#eab308", "#84cc16", "#f43f5e",
    "#38bdf8", "#fb923c", "#c084fc", "#34d399", "#facc15",
]

PRIORITY_COLORS = {
    "18_Ушаков": "#f59e0b",
    "17_Шишлов": "#06b6d4",
    "12_Мишагин": "#22c55e",
    "14_Дьячков": "#ec4899",
    "40_Ульянов": "#a855f7",
    "41_Орлов": "#3b82f6",
    "15_Нестерович": "#ef4444",
    "19_Казаков": "#14b8a6",
    "42_Рымар": "#eab308",
    "10_Романов": "#84cc16",
    "13_Харламов": "#94a3b8",
}

CLASS_ORDER = {"ТР1": 0, "ТР2": 1, "Абс": 2}


def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(min(1.0, a)))


def fmt_msk(t_unix):
    d = datetime.fromtimestamp(t_unix, tz=timezone.utc) + timedelta(hours=3)
    return d.strftime("%H:%M:%S")


def load_ushakov_gpx():
    root = ET.parse(USHA_GPX).getroot()
    ns = {"g": root.tag.split("}")[0].strip("{")} if "}" in root.tag else {}
    trkpts = root.findall(".//g:trkpt", ns) if ns else root.findall(".//trkpt")
    pts = []
    for p in trkpts:
        lat = float(p.attrib["lat"])
        lon = float(p.attrib["lon"])
        te = p.find("g:time", ns) if ns else p.find("time")
        if te is None or not te.text:
            continue
        dt_utc = datetime.fromisoformat(te.text.strip().replace("Z", "+00:00"))
        pts.append((lat, lon, int(dt_utc.timestamp()), None))
    return pts


def load_csv_crew(filepath: Path):
    with open(filepath, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows or len(rows) < 50:
        return None
    cls = rows[0]["class"].strip()
    crew_id = f"{rows[0]['number']}_{rows[0]['pilot']}"
    pts = []
    for r in rows:
        try:
            lat = float(r["lat"])
            lon = float(r["lon"])
            t = int(r["t_unix"])
            pwr = float(r["pwr_ext"]) if r.get("pwr_ext") else None
            if pwr is not None and pwr <= 3.0:
                pwr = None
            pts.append((lat, lon, t, pwr))
        except Exception:
            continue
    return crew_id, cls, pts


def extract_episodes(segs, svs, v_thresh, min_sec=60.0):
    raw_eps = []
    cur = None
    blip = 0.0
    for idx, (s, sv) in enumerate(zip(segs, svs)):
        if sv < v_thresh:
            if cur is None:
                cur = {"i0": idx, "i1": idx, "dt": s[7], "d": s[6]}
                blip = 0.0
            else:
                cur["i1"] = idx
                cur["dt"] += s[7] + blip
                cur["d"] += s[6]
                blip = 0.0
        else:
            if cur is not None:
                blip += s[7]
                if blip > 25.0:
                    if cur["dt"] >= min_sec:
                        raw_eps.append(cur)
                    cur = None
                    blip = 0.0
    if cur is not None and cur["dt"] >= min_sec:
        raw_eps.append(cur)

    res = []
    for ep in raw_eps:
        s0 = segs[ep["i0"]]
        s1 = segs[ep["i1"]]
        ep_pwrs = [segs[k][9] for k in range(ep["i0"], ep["i1"] + 1) if segs[k][9] is not None]
        p_min = round(min(ep_pwrs), 2) if ep_pwrs else None
        p_end = round(ep_pwrs[-1], 2) if ep_pwrs else None
        res.append({
            "t0": fmt_msk(s0[4]),
            "t1": fmt_msk(s1[5]),
            "dur": round(ep["dt"] / 60.0, 1),
            "dist": round(ep["d"]),
            "lat": round(s0[0], 5),
            "lon": round(s0[1], 5),
            "pmin": p_min,
            "pend": p_end,
        })
    res.sort(key=lambda x: x["dur"], reverse=True)
    return res


def analyze_points(crew_id, cls, pts, color, is_ours=False, win_start=None, win_end=None):
    segs = []
    pwrs = []
    low_v_sec = 0.0
    cum_d = 0.0
    for i in range(1, len(pts)):
        lat1, lon1, t1, p1 = pts[i - 1]
        lat2, lon2, t2, p2 = pts[i]
        dt = t2 - t1
        if dt <= 0 or dt > 300:
            continue
        d = haversine(lat1, lon1, lat2, lon2)
        v = (d / dt) * 3.6
        if v > 120:
            continue
        cum_d += d
        if p2 is not None:
            pwrs.append(p2)
            if p2 < 12.0:
                low_v_sec += dt
        segs.append((lat1, lon1, lat2, lon2, t1, t2, d, dt, v, p2, cum_d))

    if not segs:
        return None

    raw_v = [s[8] for s in segs]
    svs = [statistics.median(raw_v[max(0, i - 2):min(len(raw_v), i + 3)]) for i in range(len(raw_v))]

    total_dist = sum(s[6] for s in segs)
    active_sec = sum(s[7] for s in segs)

    win_dist = 0.0
    win_sec = 0.0
    win_stop = 0.0
    if win_start and win_end:
        for s, sv in zip(segs, svs):
            if win_start <= s[4] <= win_end:
                win_dist += s[6]
                win_sec += s[7]
                if sv < 0.8:
                    win_stop += s[7]

    # Full-resolution slow episodes >= 1.0 min (both <0.8 pure stop and <2.5 slow bogdown)
    eps_slow = extract_episodes(segs, svs, v_thresh=2.5, min_sec=60.0)
    eps_stop = extract_episodes(segs, svs, v_thresh=0.8, min_sec=60.0)

    photo_eps = [e for e in eps_slow if e["dur"] < 5.0]
    bog_eps = [e for e in eps_slow if e["dur"] >= 5.0]

    target_n = 520 if (cls == "ТР1" or is_ours) else 340
    step = max(1, len(segs) // target_n)
    tpts = []
    for i in range(0, len(segs), step):
        s = segs[i]
        tpts.append([
            round(s[2], 5),
            round(s[3], 5),
            s[5],
            round(svs[i], 1),
            round(s[9], 2) if s[9] is not None else None,
            round(s[10] / 1000.0, 2),
        ])
    last = segs[-1]
    tpts.append([
        round(last[2], 5),
        round(last[3], 5),
        last[5],
        round(svs[-1], 1),
        round(last[9], 2) if last[9] is not None else None,
        round(last[10] / 1000.0, 2),
    ])

    t0_msk = datetime.fromtimestamp(segs[0][4], tz=timezone.utc) + timedelta(hours=3)
    tN_msk = datetime.fromtimestamp(segs[-1][5], tz=timezone.utc) + timedelta(hours=3)
    pwr_sorted = sorted(pwrs)
    p5 = round(pwr_sorted[int(0.05 * len(pwr_sorted))], 2) if pwr_sorted else None

    return {
        "crew": crew_id,
        "cls": cls,
        "is_ours": is_ours,
        "color": color,
        "start_msk": t0_msk.strftime("%H:%M"),
        "end_msk": tN_msk.strftime("%H:%M"),
        "dist_km": round(total_dist / 1000.0, 1),
        "active_min": round(active_sec / 60.0, 0),
        "avg_v": round((total_dist / 1000.0) / (active_sec / 3600.0), 1) if active_sec else 0.0,
        "photo_cnt": len(photo_eps),
        "photo_min": round(sum(e["dur"] for e in photo_eps), 1),
        "bog_cnt": len(bog_eps),
        "bog_total_min": round(sum(e["dur"] for e in bog_eps), 1),
        "bog_max_min": bog_eps[0]["dur"] if bog_eps else 0.0,
        "eps_slow": eps_slow[:45],
        "eps_stop": eps_stop[:45],
        "win_dist_km": round(win_dist / 1000.0, 1),
        "win_avg_v": round((win_dist / 1000.0) / (win_sec / 3600.0), 1) if win_sec else 0.0,
        "win_stop_pct": round(100.0 * win_stop / win_sec, 1) if win_sec else 0.0,
        "pwr_min": round(min(pwrs), 2) if pwrs else None,
        "pwr_p5": p5,
        "pwr_med": round(statistics.median(pwrs), 2) if pwrs else None,
        "pwr_low_min": round(low_v_sec / 60.0, 1) if pwrs else None,
        "tpts": tpts,
    }


def generate_html(crews, win_str, out_path: Path):
    default_on = ["18_Ушаков", "17_Шишлов", "12_Мишагин", "14_Дьячков"]
    html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Финал ЧР 2026 (Тамбов, 18.10): №18 Ушаков/Никитенко vs ТР1 / ТР2 / Абс</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --border:#334155; --text:#f1f5f9; --muted:#94a3b8; --accent:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); }}
  header {{ padding:12px 18px; border-bottom:1px solid var(--border); }}
  header h1 {{ margin:0; font-size:1.1rem; }}
  header .sub {{ color:var(--muted); font-size:0.82rem; margin-top:4px; }}
  .wrap {{ max-width:1480px; margin:0 auto; padding:14px; display:flex; flex-direction:column; gap:14px; }}
  .grid {{ display:grid; grid-template-columns:310px 1fr; gap:14px; }}
  @media (max-width:960px) {{ .grid {{ grid-template-columns:1fr; }} }}
  .panel {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:12px; }}
  #map {{ height:590px; border-radius:8px; border:1px solid var(--border); }}
  .crew-scroll {{ max-height:470px; overflow-y:auto; padding-right:4px; }}
  .cls-hdr {{ display:flex; justify-content:space-between; align-items:center; font-size:0.78rem; font-weight:700; color:var(--accent); text-transform:uppercase; letter-spacing:0.04em; margin:10px 0 6px; padding-bottom:3px; border-bottom:1px solid var(--border); }}
  .crew-chk {{ display:flex; align-items:center; gap:7px; padding:5px 8px; margin-bottom:4px; border-radius:6px; background:#0f172a; border:1px solid var(--border); cursor:pointer; font-size:0.81rem; }}
  .crew-chk.ours {{ border-color:var(--accent); background:rgba(245,158,11,0.14); font-weight:700; }}
  .swatch {{ width:11px; height:11px; border-radius:50%; flex-shrink:0; }}
  .btn {{ cursor:pointer; border:none; border-radius:6px; padding:5px 9px; font-size:0.76rem; font-weight:600; background:#334155; color:#fff; margin-right:5px; margin-bottom:5px; }}
  .btn:hover {{ background:#475569; }}
  .btn-amber {{ background:#f59e0b; color:#111; }}
  .btn-amber:hover {{ background:#fbbf24; }}
  .controls-bar {{ display:flex; flex-wrap:wrap; align-items:center; gap:12px; margin-bottom:10px; padding:8px 11px; border-radius:8px; background:#0f172a; border:1px solid var(--border); font-size:0.81rem; }}
  .controls-bar select, .controls-bar input[type="range"] {{ background:#1e293b; color:#f1f5f9; border:1px solid #475569; border-radius:5px; padding:3px 6px; font-size:0.8rem; }}
  .measure-bar {{ margin-bottom:10px; padding:7px 11px; border-radius:8px; background:#0f172a; border:1px solid var(--border); font-size:0.81rem; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; }}
  .legend {{ display:flex; flex-wrap:wrap; gap:10px; margin-top:8px; font-size:0.77rem; color:var(--muted); min-height:18px; }}
  .legend span {{ display:inline-flex; align-items:center; gap:5px; }}
  .dot {{ width:10px; height:10px; border-radius:50%; display:inline-block; }}
  .hover-tip {{ font-family:ui-monospace,Consolas,monospace; font-size:0.77rem; line-height:1.35; }}
  table {{ width:100%; border-collapse:collapse; font-size:0.79rem; }}
  th, td {{ padding:6px 8px; border-bottom:1px solid var(--border); text-align:left; white-space:nowrap; }}
  th {{ color:var(--muted); font-weight:600; }}
  tr.ours-row {{ background:rgba(245,158,11,0.14); font-weight:700; }}
  tr.cls-sep td {{ background:#0f172a; color:var(--accent); font-weight:700; font-size:0.78rem; text-transform:uppercase; padding:7px 8px; }}
  .bad {{ color:#ef4444; font-weight:700; }}
  .good {{ color:#22c55e; font-weight:700; }}
</style>
</head>
<body>
<header>
  <h1>🏁 Финал ЧР 2026 (Тамбов, 18.10): №18 Ушаков/Никитенко vs ТР1, ТР2 и Абсолют</h1>
  <div class="sub">Линейка масштаба · раскраска треков по экипажу / скорости / бортсети (В) · динамический порог простоев · замер участка А → Б</div>
</header>
<div class="wrap">
  <div class="grid">
    <div class="panel">
      <div style="font-weight:700; margin-bottom:6px;">Экипажи на карте (зум фиксирован)</div>
      <div>
        <button class="btn btn-amber" onclick="fitUs()">🎯 На нас</button>
        <button class="btn" onclick="setTopTR1()">Топ-4 ТР1</button>
        <button class="btn" onclick="setClass('ТР1', true)">Все ТР1</button>
        <button class="btn" onclick="setAll(false)">Сброс</button>
      </div>
      <div class="crew-scroll" id="crewList"></div>
    </div>

    <div class="panel">
      <div class="controls-bar">
        <label>🎨 Цвет треков:
          <select id="colorMode" onchange="redraw()">
            <option value="crew">По экипажу</option>
            <option value="speed">⚡ По скорости (км/ч)</option>
            <option value="voltage">🔋 По напряжению (В)</option>
          </select>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
          <input type="checkbox" id="showStops" checked onchange="redraw()" /> Простои:
        </label>
        <label>Тип:
          <select id="stopType" onchange="redraw()">
            <option value="slow">Залип / медленно (&lt;2.5 км/ч)</option>
            <option value="stop">Чистая стоянка (&lt;0.8 км/ч)</option>
          </select>
        </label>
        <label style="display:inline-flex;align-items:center;gap:6px;">
          От <b id="minStopVal" style="color:#f59e0b;min-width:44px;display:inline-block;">5 мин</b>
          <input type="range" id="minStopSlider" min="1" max="30" step="1" value="5" oninput="onSliderChange(this.value)" />
        </label>
      </div>

      <div class="measure-bar">
        <span id="measureText">📏 <b>Замер участка (въезд → выезд из болота):</b> кликните 2 точки на одном треке</span>
        <button class="btn" style="margin:0" onclick="clearMeasure()">Сбросить</button>
      </div>

      <div id="map"></div>
      <div class="legend" id="colorLegend"></div>
    </div>
  </div>

  <div class="panel" style="overflow-x:auto;">
    <div style="font-weight:700; margin-bottom:6px;">Сводная таблица по классам (окно {win_str} МСК + полный день + бортовое напряжение)</div>
    <table>
      <thead>
        <tr>
          <th>Экипаж</th>
          <th>Окно {win_str}: км</th>
          <th>Окно: ср. ск.</th>
          <th>Окно: стоп%</th>
          <th>Полн. день (МСК)</th>
          <th>Полн.: км</th>
          <th>Фото (1–5м)</th>
          <th>Залипы &ge;5м (всего / макс)</th>
          <th>Бортсеть (min / 5% / med)</th>
          <th>&lt;12 В</th>
        </tr>
      </thead>
      <tbody id="cmpBody"></tbody>
    </table>
  </div>
</div>

<script>
const CREWS = {json.dumps(crews, ensure_ascii=False)};
const DEFAULT_ON = new Set({json.dumps(default_on, ensure_ascii=False)});
const selected = new Set(DEFAULT_ON);

const map = L.map('map').setView([52.98, 41.78], 11);
const osm = L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{ maxZoom:18, attribution:'&copy; OSM' }});
const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ maxZoom:18, attribution:'&copy; Esri' }});
osm.addTo(map);
L.control.layers({{ 'Карта OSM': osm, 'Спутник Esri': sat }}).addTo(map);
L.control.scale({{ metric: true, imperial: false, maxWidth: 220, position: 'bottomleft' }}).addTo(map);

let trackLayer = L.layerGroup().addTo(map);
let stopLayer = L.layerGroup().addTo(map);
let measureGroup = L.layerGroup().addTo(map);
let hoverMarker = null;
let measureA = null;

function fmtTimeMSK(tUnix) {{
  const d = new Date((tUnix + 3 * 3600) * 1000);
  return d.toISOString().substr(11, 8);
}}

function fmtDur(sec) {{
  sec = Math.abs(Math.round(sec));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return h > 0 ? `${{h}} ч ${{m}} м ${{s}} с` : `${{m}} м ${{s}} с`;
}}

function speedColor(v) {{
  if (v < 0.8) return '#ef4444';
  if (v < 4.5) return '#f97316';
  if (v < 12.0) return '#eab308';
  if (v < 25.0) return '#22c55e';
  return '#3b82f6';
}}

function voltageColor(v) {{
  if (v === null || v === undefined) return '#64748b';
  if (v < 12.0) return '#ef4444';
  if (v < 12.8) return '#f97316';
  if (v < 13.5) return '#eab308';
  if (v < 14.2) return '#22c55e';
  return '#06b6d4';
}}

function updateLegend(mode) {{
  const el = document.getElementById('colorLegend');
  if (mode === 'speed') {{
    el.innerHTML = `
      <span><i class="dot" style="background:#ef4444"></i>&lt;0.8 км/ч (стоп)</span>
      <span><i class="dot" style="background:#f97316"></i>0.8–4.5 (лебёдка/болото)</span>
      <span><i class="dot" style="background:#eab308"></i>4.5–12 (ковёр/лес)</span>
      <span><i class="dot" style="background:#22c55e"></i>12–25 (дорога)</span>
      <span><i class="dot" style="background:#3b82f6"></i>&gt;25 (перегон)</span>`;
  }} else if (mode === 'voltage') {{
    el.innerHTML = `
      <span><i class="dot" style="background:#ef4444"></i>&lt;12.0 В (сильная просадка!)</span>
      <span><i class="dot" style="background:#f97316"></i>12.0–12.8 В (под нагрузкой)</span>
      <span><i class="dot" style="background:#eab308"></i>12.8–13.5 В (заряд слабый)</span>
      <span><i class="dot" style="background:#22c55e"></i>13.5–14.2 В (норма)</span>
      <span><i class="dot" style="background:#06b6d4"></i>&gt;14.2 В (отличный заряд)</span>
      <span><i class="dot" style="background:#64748b"></i>нет данных (GPX)</span>`;
  }} else {{
    el.innerHTML = `<span>Цвет трека соответствует экипажу в списке слева · Наведите на любой кружок простоя, чтобы увидеть <b>время начала → конца</b> и длительность</span>`;
  }}
}}

function nearestPoint(crew, latlng) {{
  let bestIdx = 0, bestD = Infinity;
  const pts = crew.tpts;
  for (let i = 0; i < pts.length; i++) {{
    const dLat = pts[i][0] - latlng.lat;
    const dLon = pts[i][1] - latlng.lng;
    const d2 = dLat * dLat + dLon * dLon;
    if (d2 < bestD) {{ bestD = d2; bestIdx = i; }}
  }}
  return bestIdx;
}}

function pointTooltipHtml(c, idx) {{
  const p = c.tpts[idx];
  const pwr = p[4] !== null ? `<b>${{p[4].toFixed(2)}} В</b>` : 'нет в GPX';
  return `<div class="hover-tip">
    <b style="color:${{c.color}}">${{c.crew}} [${{c.cls}}]</b><br/>
    🕒 Время (МСК): <b>${{fmtTimeMSK(p[2])}}</b><br/>
    ⚡ Скорость: <b>${{p[3]}} км/ч</b><br/>
    🔋 Бортсеть: ${{pwr}}<br/>
    📍 От старта: <b>${{p[5]}} км</b>
  </div>`;
}}

function handleTrackClick(c, latlng) {{
  const idx = nearestPoint(c, latlng);
  const pt = c.tpts[idx];
  if (!measureA || measureA.crew.crew !== c.crew) {{
    measureGroup.clearLayers();
    measureA = {{ crew: c, idx }};
    L.circleMarker([pt[0], pt[1]], {{ radius: 7, color: '#fff', weight: 2, fillColor: '#22c55e', fillOpacity: 1 }})
      .bindTooltip('Точка А (въезд)', {{ permanent: true, direction: 'top' }}).addTo(measureGroup);
    document.getElementById('measureText').innerHTML =
      `📏 <b>${{c.crew}}</b> · Точка А: <b>${{fmtTimeMSK(pt[2])}} МСК</b> (${{pt[5]}} км${{pt[4] ? ', ' + pt[4] + ' В' : ''}}) — кликните Точку Б (выезд) на этом же треке`;
  }} else {{
    const i1 = Math.min(measureA.idx, idx);
    const i2 = Math.max(measureA.idx, idx);
    const p1 = c.tpts[i1], p2 = c.tpts[i2];
    const dt = p2[2] - p1[2];
    const distKm = Math.max(0, p2[5] - p1[5]);
    const avgV = dt > 0 ? (distKm / (dt / 3600)).toFixed(1) : '0.0';

    let pwrInfo = '';
    const subPwr = [];
    for (let k = i1; k <= i2; k++) {{ if (c.tpts[k][4] !== null) subPwr.push(c.tpts[k][4]); }}
    if (subPwr.length) {{
      const pMin = Math.min(...subPwr).toFixed(2);
      const pMax = Math.max(...subPwr).toFixed(2);
      pwrInfo = ` · 🔋 <b>${{p1[4]}} В → min ${{pMin}} В → ${{p2[4]}} В</b> (max ${{pMax}} В)`;
    }}

    const segCoords = [];
    for (let k = i1; k <= i2; k++) segCoords.push([c.tpts[k][0], c.tpts[k][1]]);
    L.polyline(segCoords, {{ color: '#ffffff', weight: 6, opacity: 0.9, dashArray: '6,6' }}).addTo(measureGroup);
    L.circleMarker([p2[0], p2[1]], {{ radius: 7, color: '#fff', weight: 2, fillColor: '#ef4444', fillOpacity: 1 }})
      .bindTooltip('Точка Б (выезд)', {{ permanent: true, direction: 'top' }}).addTo(measureGroup);

    document.getElementById('measureText').innerHTML =
      `✅ <b>${{c.crew}}</b> (${{fmtTimeMSK(p1[2])}} → ${{fmtTimeMSK(p2[2])}}): время <b>${{fmtDur(dt)}}</b> · путь <b>${{(distKm*1000).toFixed(0)}} м</b> · ср. <b>${{avgV}} км/ч</b>${{pwrInfo}}`;
    measureA = null;
  }}
}}

function clearMeasure() {{
  measureA = null;
  measureGroup.clearLayers();
  document.getElementById('measureText').innerHTML = '📏 <b>Замер участка (въезд → выезд из болота):</b> кликните 2 точки на одном треке';
}}

function renderControls() {{
  const el = document.getElementById('crewList');
  el.innerHTML = '';
  ['ТР1', 'ТР2', 'Абс'].forEach(cls => {{
    const group = CREWS.filter(c => c.cls === cls);
    if (!group.length) return;
    const hdr = document.createElement('div');
    hdr.className = 'cls-hdr';
    hdr.innerHTML = `<span>Класс ${{cls}} (${{group.length}})</span>
      <span><a href="#" style="color:#94a3b8;text-decoration:none;margin-right:6px" onclick="event.preventDefault();setClass('${{cls}}',true)">вкл</a>
      <a href="#" style="color:#94a3b8;text-decoration:none" onclick="event.preventDefault();setClass('${{cls}}',false)">выкл</a></span>`;
    el.appendChild(hdr);
    group.forEach(c => {{
      const lbl = document.createElement('label');
      lbl.className = 'crew-chk' + (c.is_ours ? ' ours' : '');
      const checked = selected.has(c.crew) ? 'checked' : '';
      lbl.innerHTML = `<input type="checkbox" ${{checked}} onchange="toggleCrew('${{c.crew}}', this.checked)" />
        <span class="swatch" style="background:${{c.color}}"></span>
        <span style="flex:1">${{c.crew}}${{c.is_ours ? ' (МЫ)' : ''}}</span>
        <span style="color:#94a3b8;font-size:0.73rem">${{c.dist_km}} км</span>`;
      el.appendChild(lbl);
    }});
  }});
}}

function renderTable() {{
  const tb = document.getElementById('cmpBody');
  tb.innerHTML = '';
  ['ТР1', 'ТР2', 'Абс'].forEach(cls => {{
    const group = CREWS.filter(c => c.cls === cls);
    if (!group.length) return;
    const sep = document.createElement('tr');
    sep.className = 'cls-sep';
    sep.innerHTML = `<td colspan="10">Класс ${{cls}} (${{group.length}} экипажей)</td>`;
    tb.appendChild(sep);
    group.forEach(c => {{
      const pwrStr = c.pwr_med ? `${{c.pwr_min}} / ${{c.pwr_p5}} / ${{c.pwr_med}} В` : 'нет в GPX';
      const pwrCls = c.pwr_min !== null && c.pwr_min < 11.8 ? 'bad' : (c.pwr_min !== null && c.pwr_min >= 12.3 ? 'good' : '');
      const lowStr = c.pwr_low_min !== null ? `${{c.pwr_low_min}} мин` : '—';
      const tr = document.createElement('tr');
      if (c.is_ours) tr.className = 'ours-row';
      tr.innerHTML = `
        <td><span class="swatch" style="display:inline-block;background:${{c.color}};margin-right:6px;vertical-align:middle"></span>${{c.crew}}${{c.is_ours ? ' ★' : ''}}</td>
        <td><b>${{c.win_dist_km}}</b></td>
        <td><b>${{c.win_avg_v}} км/ч</b></td>
        <td>${{c.win_stop_pct}}%</td>
        <td>${{c.start_msk}}–${{c.end_msk}}</td>
        <td>${{c.dist_km}}</td>
        <td>${{c.photo_cnt}} шт (${{c.photo_min}}м)</td>
        <td>${{c.bog_cnt}} шт (${{c.bog_total_min}}м / макс ${{c.bog_max_min}}м)</td>
        <td class="${{pwrCls}}">${{pwrStr}}</td>
        <td class="${{c.pwr_low_min > 5 ? 'bad' : ''}}">${{lowStr}}</td>
      `;
      tb.appendChild(tr);
    }});
  }});
}}

function toggleCrew(id, on) {{
  if (on) selected.add(id); else selected.delete(id);
  redraw();
}}
function setClass(cls, on) {{
  CREWS.filter(c => c.cls === cls).forEach(c => {{ if (on) selected.add(c.crew); else selected.delete(c.crew); }});
  renderControls(); redraw();
}}
function setAll(on) {{
  selected.clear();
  if (on) CREWS.forEach(c => selected.add(c.crew));
  renderControls(); redraw();
}}
function setTopTR1() {{
  selected.clear();
  DEFAULT_ON.forEach(id => selected.add(id));
  renderControls(); redraw();
}}
function fitUs() {{
  const us = CREWS.find(c => c.is_ours);
  if (us && us.tpts.length) map.fitBounds(us.tpts.map(p => [p[0], p[1]]), {{ padding: [24, 24] }});
}}
function onSliderChange(val) {{
  document.getElementById('minStopVal').textContent = `${{val}} мин`;
  redrawStopsOnly();
}}

function attachTrackEvents(pl, c) {{
  pl.on('mousemove', e => {{
    const idx = nearestPoint(c, e.latlng);
    const pt = c.tpts[idx];
    if (!hoverMarker) {{
      hoverMarker = L.circleMarker([pt[0], pt[1]], {{ radius: 6, color: '#fff', weight: 2, fillColor: c.color, fillOpacity: 1, interactive: false }}).addTo(map);
    }} else {{
      hoverMarker.setLatLng([pt[0], pt[1]]).setStyle({{ fillColor: c.color }});
    }}
    pl.unbindTooltip();
    pl.bindTooltip(pointTooltipHtml(c, idx), {{ sticky: true, direction: 'top', offset: [0, -10] }}).openTooltip(e.latlng);
  }});
  pl.on('mouseout', () => {{
    if (hoverMarker) {{ map.removeLayer(hoverMarker); hoverMarker = null; }}
  }});
  pl.on('click', e => {{
    L.DomEvent.stopPropagation(e);
    handleTrackClick(c, e.latlng);
  }});
}}

function redrawStopsOnly() {{
  stopLayer.clearLayers();
  if (!document.getElementById('showStops').checked) return;
  const minDur = parseFloat(document.getElementById('minStopSlider').value);
  const stopType = document.getElementById('stopType').value;

  CREWS.forEach(c => {{
    if (!selected.has(c.crew)) return;
    const list = stopType === 'stop' ? c.eps_stop : c.eps_slow;
    list.forEach(b => {{
      if (b.dur < minDur) return;
      const r = Math.min(13, Math.max(5, 4 + Math.sqrt(b.dur)));
      const pwrLine = b.pmin !== null ? `<br/>🔋 Бортсеть: <b>min ${{b.pmin}} В → выезд ${{b.pend}} В</b>` : '';
      const tip = `<div class="hover-tip">
        <b style="color:${{c.color}}">${{c.crew}} [${{c.cls}}]</b><br/>
        ⏱️ Простой: <b>${{b.dur}} мин</b><br/>
        🕒 Начало → Конец: <b>${{b.t0}} → ${{b.t1}} МСК</b><br/>
        📍 Сдвиг за время простоя: <b>${{b.dist}} м</b>${{pwrLine}}
      </div>`;
      L.circleMarker([b.lat, b.lon], {{ radius: r, color: '#fff', weight: 1.4, fillColor: c.color, fillOpacity: 0.92 }})
        .bindTooltip(tip, {{ direction: 'top', offset: [0, -8] }})
        .bindPopup(tip)
        .addTo(stopLayer);
    }});
  }});
}}

function redraw() {{
  trackLayer.clearLayers();
  if (hoverMarker) {{ map.removeLayer(hoverMarker); hoverMarker = null; }}
  const mode = document.getElementById('colorMode').value;
  updateLegend(mode);

  CREWS.forEach(c => {{
    if (!selected.has(c.crew)) return;
    const weight = c.is_ours ? 5 : 3.2;
    const opacity = c.is_ours ? 1.0 : 0.85;

    if (mode === 'crew') {{
      const pl = L.polyline(c.tpts.map(p => [p[0], p[1]]), {{ color: c.color, weight, opacity }});
      attachTrackEvents(pl, c);
      pl.addTo(trackLayer);
    }} else {{
      // Group consecutive points with the same color bucket into fast runs
      const pts = c.tpts;
      let runCoords = [[pts[0][0], pts[0][1]]];
      let runColor = mode === 'speed' ? speedColor(pts[0][3]) : voltageColor(pts[0][4]);
      for (let i = 1; i < pts.length; i++) {{
        const col = mode === 'speed' ? speedColor(pts[i][3]) : voltageColor(pts[i][4]);
        runCoords.push([pts[i][0], pts[i][1]]);
        if (col !== runColor || i === pts.length - 1) {{
          const pl = L.polyline(runCoords, {{ color: runColor, weight, opacity }});
          attachTrackEvents(pl, c);
          pl.addTo(trackLayer);
          runCoords = [[pts[i][0], pts[i][1]]];
          runColor = col;
        }}
      }}
    }}
  }});

  redrawStopsOnly();
}}

renderControls();
renderTable();
redraw();
fitUs(); // Initial zoom only once
</script>
</body>
</html>
"""
    out_path.write_text(html, encoding="utf-8")


def generate_markdown(crews, win_str, out_path: Path):
    tr1 = [c for c in crews if c["cls"] == "ТР1"]
    tr2 = [c for c in crews if c["cls"] == "ТР2"]
    ab = [c for c in crews if c["cls"] == "Абс"]

    lines = [
        "# Финал ЧР 2026 (Тамбов, 18.10): №18 Ушаков/Никитенко vs ТР1, ТР2 и Абсолют",
        "",
        f"Прямое сопоставление вашего GPX (`track_20261018_082644.gpx`, **{win_str} МСК**) с телеметрией **{len(crews)-1} экипажей** онлайн-мониторинга (**ТР1: {len(tr1)-1}**, **ТР2: {len(tr2)}**, **Абсолют: {len(ab)}**).",
        "",
        "## Интерактивная карта телеметрии",
        "",
        "* **Линейка масштаба** (в левом нижнем углу карты, в метрах/километрах).",
        "* **Фиксированный зум:** включение/выключение экипажей не меняет масштаб (кнопка **🎯 На нас** центрирует на ваш трек).",
        "* **Раскраска треков:** переключение **По экипажу / ⚡ По скорости / 🔋 По напряжению (В)** с динамической легендой.",
        "* **Регулятор простоев:** ползунок **от 1 до 30 мин** + выбор типа (**Залип <2.5 км/ч** или **Чистая стоянка <0.8 км/ч**). Наведение на любой кружок простоя сразу показывает **длительность, время начала → конца (МСК), сдвиг и просадку/выход АКБ**.",
        "* **Замер участка А → Б:** кликните 2 точки на одном треке (въезд и выезд из болота) для точного расчёта времени, скорости и восстановления АКБ.",
        "",
        "* [🗺️ Открыть интерактивную карту на весь экран](tr1-tambov-comparison.html){ target=\"_blank\" }",
        "",
        "<iframe src=\"tr1-tambov-comparison.html\" width=\"100%\" height=\"860\" style=\"border: 1px solid #444; border-radius: 8px; background: #0f172a;\"></iframe>",
        "",
        "---",
        "",
        "## Сводная таблица (ТР1 сверху, ниже ТР2 и Абсолют)",
        "",
        f"| Класс | Экипаж | Окно {win_str}: км | Окно: ср. ск. | Окно: стоп% | Полн. день (МСК) | Полн.: км | Фото (1–5м) | Залипы ≥5м (всего / макс) | Бортсеть (min / 5% / med) | <12 В |",
        "| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for c in crews:
        name = f"**{c['crew']} (МЫ)**" if c["is_ours"] else c["crew"]
        pwr = f"{c['pwr_min']} / {c['pwr_p5']} / {c['pwr_med']} В" if c["pwr_med"] else "нет в GPX"
        low = f"{c['pwr_low_min']} мин" if c["pwr_low_min"] is not None else "—"
        lines.append(
            f"| {c['cls']} | {name} | **{c['win_dist_km']}** | **{c['win_avg_v']} км/ч** | {c['win_stop_pct']}% | "
            f"{c['start_msk']}–{c['end_msk']} | {c['dist_km']} | {c['photo_cnt']} шт ({c['photo_min']}м) | "
            f"{c['bog_cnt']} шт ({c['bog_total_min']}м / макс {c['bog_max_min']}м) | {pwr} | {low} |"
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    usha_pts = load_ushakov_gpx()
    win_start = usha_pts[0][2]
    win_end = usha_pts[-1][2]
    t0 = datetime.fromtimestamp(win_start, tz=timezone.utc) + timedelta(hours=3)
    t1 = datetime.fromtimestamp(win_end, tz=timezone.utc) + timedelta(hours=3)
    win_str = f"{t0.strftime('%H:%M')}–{t1.strftime('%H:%M')}"

    crews = []
    crews.append(analyze_points("18_Ушаков", "ТР1", usha_pts, PRIORITY_COLORS["18_Ушаков"], is_ours=True, win_start=win_start, win_end=win_end))

    color_idx = 0
    for f in sorted(MON_DIR.glob("*.csv")):
        loaded = load_csv_crew(f)
        if not loaded:
            continue
        cid, cls, pts = loaded
        col = PRIORITY_COLORS.get(cid, PALETTE[color_idx % len(PALETTE)])
        color_idx += 1
        res = analyze_points(cid, cls, pts, col, is_ours=False, win_start=win_start, win_end=win_end)
        if res:
            crews.append(res)

    crews.sort(key=lambda c: (CLASS_ORDER.get(c["cls"], 9), 0 if c["is_ours"] else 1, -c["win_dist_km"]))

    html_path = OUT_DIR / "tr1-tambov-comparison.html"
    generate_html(crews, win_str, html_path)
    generate_markdown(crews, win_str, OUT_DIR / "index.md")

    sz_kb = html_path.stat().st_size / 1024.0
    print(f"Generated {len(crews)} crews | HTML size: {sz_kb:.0f} KB")


if __name__ == "__main__":
    main()

"""
Live scan map — watch features appear on a Leaflet map as scrape.py runs.

Starts a local HTTP server that serves a Leaflet.js page and a
/api/features endpoint. The browser polls every 2 seconds and draws new
parcels, buildings, kvartals, and streets as scrape.py flushes them to disk.

No extra pip dependencies — stdlib http.server + Leaflet from CDN.

HOW TO RUN
----------
    # terminal 1 — start the live map (opens browser automatically):
    python3 cadastral/viz/live_map.py --watch data/cadastral

    # terminal 2 — run the scan as normal:
    python3 cadastral/pipeline/scrape.py --district Октябрьский \
        --max-tiles 2000000 --workers 12 --rate 10

    # watch a finished scan (no scan running, just browse the data):
    python3 cadastral/viz/live_map.py --watch data/cadastral --no-open

    # custom port if 7432 is taken:
    python3 cadastral/viz/live_map.py --watch data/cadastral --port 8080
"""

import argparse
import json
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.projection import webmercator_to_lonlat

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

LAYER_FILES = {
    "parcels":   "parcels.jsonl",
    "buildings": "buildings.jsonl",
    "kvartals":  "kvartals.jsonl",
    "streets":   "streets.jsonl",
}

# Max features returned per layer per poll — caps the first response when
# opening the map mid-scan; subsequent polls catch up at the same rate.
MAX_PER_POLL = 3000

_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Cadastral Live Scan</title>
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <style>
    *{margin:0;padding:0;box-sizing:border-box}
    body{font-family:monospace;background:#0f0f1a;color:#d0d0e0;height:100vh;display:flex}
    #map{flex:1}
    #panel{width:260px;min-width:260px;background:#161628;display:flex;flex-direction:column;padding:16px;gap:12px;overflow-y:auto}
    h1{font-size:12px;letter-spacing:2px;color:#7aa2f7;text-transform:uppercase}
    .layer{display:flex;flex-direction:column;gap:2px}
    .lhead{display:flex;align-items:center;gap:6px;font-size:10px;color:#555;text-transform:uppercase;letter-spacing:1px}
    .dot{width:8px;height:8px;border-radius:50%;flex-shrink:0}
    .lcount{font-size:28px;font-weight:bold;color:#e0e0f0;line-height:1}
    .lrate{font-size:10px;color:#444;height:12px}
    hr{border:none;border-top:1px solid #222}
    #status{font-size:10px;color:#444;margin-top:auto}
    .pulse{color:#4ade80}
    .err{color:#f87171}
  </style>
</head>
<body>
<div id="map"></div>
<div id="panel">
  <h1>⬡ Live Scan</h1>
  <div class="layer">
    <div class="lhead"><span class="dot" style="background:#3b82f6"></span>Parcels</div>
    <div class="lcount" id="cnt-parcels">0</div>
    <div class="lrate" id="rate-parcels"></div>
  </div>
  <div class="layer">
    <div class="lhead"><span class="dot" style="background:#ef4444"></span>Buildings</div>
    <div class="lcount" id="cnt-buildings">0</div>
    <div class="lrate" id="rate-buildings"></div>
  </div>
  <div class="layer">
    <div class="lhead"><span class="dot" style="background:#22c55e"></span>Kvartals</div>
    <div class="lcount" id="cnt-kvartals">0</div>
    <div class="lrate" id="rate-kvartals"></div>
  </div>
  <div class="layer">
    <div class="lhead"><span class="dot" style="background:#6b7280"></span>Streets</div>
    <div class="lcount" id="cnt-streets">0</div>
    <div class="lrate" id="rate-streets"></div>
  </div>
  <hr>
  <div id="status">connecting…</div>
</div>
<script>
const map = L.map('map', {preferCanvas: true}).setView([42.87, 74.59], 13);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
  attribution: '© OpenStreetMap contributors', maxZoom: 19
}).addTo(map);

const STYLES = {
  parcels:   {color:'#3b82f6', weight:1, fillOpacity:0.15, fillColor:'#3b82f6'},
  buildings: {color:'#ef4444', weight:1, fillOpacity:0.30, fillColor:'#ef4444'},
  kvartals:  {color:'#22c55e', weight:1.5, fillOpacity:0.06, fillColor:'#22c55e'},
  streets:   {color:'#6b7280', weight:1.5, fill:false},
};

const groups = {};
for (const k of Object.keys(STYLES)) {
  groups[k] = L.featureGroup().addTo(map);
}

const counts  = {parcels:0, buildings:0, kvartals:0, streets:0};
const offsets = {parcels:0, buildings:0, kvartals:0, streets:0};
const prevCounts = {parcels:0, buildings:0, kvartals:0, streets:0};
let fittedOnce = false;
let lastPollTime = Date.now();
// separate tracking for the active flood-fill round file
let roundOffset = 0;
let roundName = '';

function fmt(n){ return n.toLocaleString(); }

function addFeatures(layer, features) {
  for (const feat of features) {
    try {
      L.geoJSON(feat, {style: STYLES[layer]}).addTo(groups[layer]);
    } catch(e) {}
  }
  counts[layer] += features.length;
  document.getElementById('cnt-' + layer).textContent = fmt(counts[layer]);
}

function fitAll() {
  const layers = Object.values(groups).filter(g => g.getLayers().length > 0);
  if (!layers.length) return;
  try {
    const bounds = layers.map(g => g.getBounds()).reduce((a,b) => a.extend(b));
    if (bounds.isValid()) map.fitBounds(bounds, {padding:[30,30]});
  } catch(e) {}
}

async function poll() {
  const qs = Object.entries(offsets).map(([k,v]) => k+'='+v).join('&')
    + '&kvartals_r=' + roundOffset + '&kvartals_round=' + encodeURIComponent(roundName);
  const now = Date.now();
  lastPollTime = now;
  try {
    const r = await fetch('/api/features?' + qs);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const data = await r.json();
    let anyNew = false;
    for (const [layer, features] of Object.entries(data.features)) {
      if (features.length > 0) { addFeatures(layer, features); anyNew = true; }
      offsets[layer] = data.offsets[layer];
    }
    // update round tracking — reset offset if a new round started
    if (data.round_name !== roundName) { roundOffset = 0; roundName = data.round_name; }
    else { roundOffset = data.round_offset; }
    if (anyNew && !fittedOnce) { fitAll(); fittedOnce = true; }

    // rates
    for (const layer of Object.keys(counts)) {
      const delta = counts[layer] - prevCounts[layer];
      prevCounts[layer] = counts[layer];
      const el = document.getElementById('rate-' + layer);
      el.textContent = delta > 0 ? '+' + fmt(delta) + ' this poll' : '';
    }

    const total = Object.values(counts).reduce((a,b)=>a+b,0);
    const time  = new Date().toLocaleTimeString();
    const roundLabel = data.round_name ? `<br><span style="color:#94a3b8">round: ${data.round_name}</span>` : '';
    document.getElementById('status').innerHTML =
      `<span class="pulse">●</span> ${fmt(total)} total · ${time}` + roundLabel +
      (data.catching_up ? '<br><span style="color:#fbbf24">catching up…</span>' : '');
  } catch(e) {
    document.getElementById('status').innerHTML =
      '<span class="err">● disconnected</span><br>' + e.message;
  }
  setTimeout(poll, 2000);
}

poll();
</script>
</body>
</html>
"""


def _ring_ll(ring: list) -> list:
    """EPSG:3857 ring -> GeoJSON [lon, lat] pairs."""
    return [[lon, lat] for lon, lat in (webmercator_to_lonlat(x, y) for x, y in ring)]


def _to_geojson(feature: dict) -> dict | None:
    """Convert a scraper feature (EPSG:3857) to a minimal GeoJSON feature (EPSG:4326)."""
    geom = feature.get("geometry")
    if not geom:
        return None
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not gtype or not coords:
        return None  # null/empty geometry (e.g. some rural land parcels) — nothing to draw
    try:
        if gtype == "MultiPolygon":
            new_coords = [[_ring_ll(ring) for ring in poly] for poly in coords]
        elif gtype == "Polygon":
            new_coords = [_ring_ll(ring) for ring in coords]
        elif gtype == "MultiLineString":
            new_coords = [_ring_ll(line) for line in coords]
        elif gtype == "LineString":
            new_coords = _ring_ll(coords)
        else:
            return None
    except Exception:
        return None
    return {"type": "Feature", "geometry": {"type": gtype, "coordinates": new_coords}, "properties": {}}


def _read_features(path: Path, offset: int, cap: int,
                   skip_codes: set | None = None) -> tuple[list, int, bool]:
    """Read up to `cap` new features from `path` starting at line `offset`.

    skip_codes: optional set of kvartalcod strings to skip (dedup against master).
    Returns (features, new_offset, catching_up).
    """
    if not path.exists():
        return [], offset, False
    features: list[dict] = []
    line_num = 0
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if line_num >= offset:
                    if len(features) < cap:
                        s = line.strip()
                        if s:
                            try:
                                raw = json.loads(s)
                                if skip_codes is not None:
                                    code = raw.get("properties", {}).get("kvartalcod")
                                    if code and code in skip_codes:
                                        line_num += 1
                                        continue
                                converted = _to_geojson(raw)
                                if converted:
                                    features.append(converted)
                            except json.JSONDecodeError:
                                pass
                line_num += 1
    except OSError:
        return [], offset, False

    consumed = min(line_num - offset, cap)
    new_offset = offset + consumed
    catching_up = line_num > new_offset
    return features, new_offset, catching_up


def _read_kvartal_codes(path: Path) -> set:
    """Read all kvartalcod values from a kvartals JSONL file."""
    codes: set = set()
    if not path.exists():
        return codes
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if s:
                    try:
                        code = json.loads(s).get("properties", {}).get("kvartalcod")
                        if code:
                            codes.add(code)
                    except json.JSONDecodeError:
                        pass
    except OSError:
        pass
    return codes


def _active_round_file(watch_dir: Path) -> Path | None:
    """Return the highest-numbered round_N/kvartals.jsonl, or None if none exist."""
    rounds = sorted(watch_dir.glob("round_*/kvartals.jsonl"),
                    key=lambda p: int(p.parent.name.split("_")[1]))
    return rounds[-1] if rounds else None


class _Handler(BaseHTTPRequestHandler):
    watch_dir: Path  # set on the class before serving

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send(200, "text/html; charset=utf-8", _HTML.encode())
        elif parsed.path == "/api/features":
            self._serve_features(parse_qs(parsed.query))
        else:
            self._send(404, "text/plain", b"not found")

    def _serve_features(self, qs: dict) -> None:
        result: dict[str, list] = {}
        new_offsets: dict[str, int] = {}
        any_catching_up = False
        for layer, filename in LAYER_FILES.items():
            offset = int((qs.get(layer) or ["0"])[0])
            feats, new_off, catching_up = _read_features(
                self.watch_dir / filename, offset, MAX_PER_POLL
            )
            result[layer] = feats
            new_offsets[layer] = new_off
            if catching_up:
                any_catching_up = True

        # For kvartals, also read the active round file (flood-fill writes
        # to round_N/kvartals.jsonl while the round is running; master only
        # gets updated after the round completes and results are merged).
        # Dedup against master so round re-discoveries don't show as new.
        round_path = _active_round_file(self.watch_dir)
        round_name = round_path.parent.name if round_path else ""
        round_offset = 0
        if round_path:
            client_round = (qs.get("kvartals_round") or [""])[0]
            if client_round == round_name:
                round_offset = int((qs.get("kvartals_r") or ["0"])[0])
            master_codes = _read_kvartal_codes(self.watch_dir / "kvartals.jsonl")
            round_feats, round_offset, round_catching = _read_features(
                round_path, round_offset, MAX_PER_POLL, skip_codes=master_codes
            )
            result["kvartals"].extend(round_feats)
            if round_catching:
                any_catching_up = True

        body = json.dumps(
            {
                "features": result,
                "offsets": new_offsets,
                "catching_up": any_catching_up,
                "round_name": round_name,
                "round_offset": round_offset,
            },
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # silence request logs
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--watch", type=Path, default=DATA_DIR / "cadastral",
                    help="directory containing the per-layer JSONL files (default: data/cadastral)")
    ap.add_argument("--port", type=int, default=7432,
                    help="local port to serve on (default: 7432)")
    ap.add_argument("--no-open", action="store_true",
                    help="don't open the browser automatically")
    args = ap.parse_args()

    watch_dir = args.watch.resolve()
    if not watch_dir.exists():
        print(f"watch dir does not exist yet: {watch_dir}")
        print("  (that's OK — the map will show data as soon as scrape.py creates it)")

    # Bind the watch dir to the handler class (one server, one dir).
    class Handler(_Handler):
        pass
    Handler.watch_dir = watch_dir

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"live map   → {url}")
    print(f"watching   → {watch_dir}")
    print(f"Ctrl+C to stop")

    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
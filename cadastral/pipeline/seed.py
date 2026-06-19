"""
Settlement seed for the masked country scan — Tier-1 discovery mask.

The whole-Kyrgyzstan problem: a full 20m grid over the country's bounding
rectangle is ~1 billion point queries, but ~80-90% of that rectangle is
uninhabited mountain with no cadastral data. The fix (see darek.tiles
generate_masked_tiles / scrape --mask) is to scan only inside a mask polygon
set. This script builds the FIRST such mask: a square buffer around every
populated place OpenStreetMap knows about. Scanning inside those buffers
discovers the real kvartals, which then become the authoritative mask for the
final scan (seed -> discover/flood-fill -> final scan).

Source: OpenStreetMap via the Overpass API — free, no key, but rate-limited
and it 406s without a User-Agent (so we send one and back off on errors). One
query returns every place node inside Kyrgyzstan:

    node["place"~"city|town|village|hamlet"](area "KG")  -> ~1,859 points

Overpass returns lon/lat (EPSG:4326). The scraper works in EPSG:3857, so each
point is reprojected (darek.projection.lonlat_to_3857) then expanded into an
axis-aligned square. Bigger places get a bigger square (a city sprawls
kilometres; a hamlet does not), so the buffer roughly tracks the real built-up
footprint. Output is one GeoJSON Feature per line whose `geometry` is a Polygon
in EPSG:3857 — exactly the shape darek.tiles.build_mask() reads.

This is a generated artifact: you never hand-edit settlements.jsonl. Re-run the
script to refresh it. Cross-border buffer spill (a frontier village's square
poking into a neighbour) is harmless — the darek server simply returns nothing
there, so those tiles come back empty and cost almost nothing; no clipping
needed.

HOW TO RUN
----------
    # default: fetch all KG place nodes -> data/seed/settlements.jsonl
    python3 cadastral/pipeline/seed.py

    # then feed it straight to the discovery scan:
    python3 cadastral/pipeline/scrape.py \
        --mask data/seed/settlements.jsonl \
        --layers "Квартал (насел. пункт)" --step 250 --output-dir data/seed_discovery ...

    # bigger/smaller buffers without editing the per-type table:
    python3 cadastral/pipeline/seed.py --scale 1.5      # 50% wider everywhere
    python3 cadastral/pipeline/seed.py --radius 1000    # flat 1km half-width, all types
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.projection import lonlat_to_3857

# Public Overpass mirrors, tried in order — if one is rate-limiting or down we
# fall through to the next before giving up.
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)

# Overpass 406s a request with no User-Agent and is happier with a descriptive
# one; reuse the same identity the rest of the project sends to OSM services.
USER_AGENT = "AtlasDWH/1.0 (cadastral seed)"

# Half-width (metres) of the square buffer per OSM place class. A city's
# built-up area sprawls kilometres while a hamlet is a few hundred metres
# across, so a flat radius either misses city edges or wastes tiles around
# hamlets. These are deliberately generous on the big end: over-covering a city
# only adds empty-return tiles at its fringe, while UNDER-covering means the
# flood-fill stage has to do more work to reach the missed kvartals. Tune with
# --scale (multiplies all of them) or override uniformly with --radius.
PLACE_RADII = {
    "city": 6000,
    "town": 3000,
    "village": 1500,
    "hamlet": 800,
}
DEFAULT_RADIUS = 1500  # fallback half-width for an unrecognised place= value

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _square(cx: float, cy: float, half: float) -> dict:
    """Axis-aligned square (closed ring, EPSG:3857) centred on (cx, cy)."""
    return {
        "type": "Polygon",
        "coordinates": [[
            [cx - half, cy - half],
            [cx + half, cy - half],
            [cx + half, cy + half],
            [cx - half, cy + half],
            [cx - half, cy - half],
        ]],
    }


def build_query(place_types: list[str], country: str) -> str:
    """Overpass QL: every place node of the given classes inside `country`."""
    classes = "|".join(place_types)
    return (
        "[out:json][timeout:180];"
        f'area["ISO3166-1"="{country}"][admin_level=2]->.kg;'
        f'node["place"~"^({classes})$"](area.kg);'
        "out body;"
    )


def fetch_overpass(query: str, retries: int = 4, pause: float = 5.0) -> list[dict]:
    """POST the query to each mirror with backoff; return the `elements` list.

    Overpass returns 429 (rate limit) / 504 (gateway timeout under load) often
    enough that a single shot is unreliable, so we retry with exponential
    backoff and rotate mirrors. Raises RuntimeError only if every endpoint
    fails every attempt.
    """
    data = urllib.parse.urlencode({"data": query}).encode()
    last_err: Exception | None = None
    for endpoint in OVERPASS_ENDPOINTS:
        for attempt in range(retries):
            try:
                req = urllib.request.Request(
                    endpoint, data=data, headers={"User-Agent": USER_AGENT}
                )
                with urllib.request.urlopen(req, timeout=200) as resp:
                    payload = json.loads(resp.read().decode())
                elements = payload.get("elements", [])
                if elements:
                    print(f"  overpass: {len(elements)} elements from {endpoint}")
                    return elements
                # Empty but valid -> usually a soft rate-limit; retry/rotate.
                last_err = RuntimeError("empty elements (soft rate-limit?)")
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError,
                    json.JSONDecodeError) as exc:
                last_err = exc
            wait = pause * (attempt + 1)
            print(f"  overpass retry ({endpoint.split('//')[1].split('/')[0]}, "
                  f"attempt {attempt + 1}/{retries}): {last_err} -> sleep {wait:.0f}s")
            time.sleep(wait)
    raise RuntimeError(f"all Overpass endpoints failed; last error: {last_err}")


def seed(out_path: Path, place_types: list[str], country: str,
         scale: float, flat_radius: float | None) -> int:
    """Fetch place nodes, buffer each into a square, write settlements.jsonl."""
    query = build_query(place_types, country)
    print(f"querying Overpass for place nodes in {country}: {place_types}")
    elements = fetch_overpass(query)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    written = 0
    with out_path.open("w", encoding="utf-8") as fh:
        for el in elements:
            if el.get("type") != "node":
                continue
            lon, lat = el.get("lon"), el.get("lat")
            if lon is None or lat is None:
                continue
            tags = el.get("tags", {})
            place = tags.get("place", "")
            half = flat_radius if flat_radius is not None else \
                PLACE_RADII.get(place, DEFAULT_RADIUS) * scale
            cx, cy = lonlat_to_3857(lon, lat)
            feature = {
                "type": "Feature",
                "properties": {
                    "osm_id": el.get("id"),
                    "place": place,
                    "name": tags.get("name"),
                    "name_ru": tags.get("name:ru"),
                    "lon": lon,
                    "lat": lat,
                    "half_m": half,
                },
                "geometry": _square(cx, cy, half),
            }
            fh.write(json.dumps(feature, ensure_ascii=False) + "\n")
            written += 1
            counts[place or "(none)"] = counts.get(place or "(none)", 0) + 1

    print(f"wrote {written} settlement buffers -> {out_path}")
    for place in sorted(counts):
        print(f"    {place:<12} {counts[place]}")
    return written


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    default_out = DATA_DIR / "seed" / "settlements.jsonl"
    ap.add_argument("--out", type=Path, default=default_out,
                    help=f"output JSONL path (default: {default_out})")
    ap.add_argument("--place-types", default="city,town,village,hamlet",
                    help="comma-separated OSM place= classes to seed")
    ap.add_argument("--country", default="KG",
                    help="ISO3166-1 alpha-2 code of the country area (default: KG)")
    ap.add_argument("--scale", type=float, default=1.0,
                    help="multiply every per-type buffer half-width by this factor")
    ap.add_argument("--radius", type=float, default=None,
                    help="flat half-width (m) for ALL place types, ignoring the per-type table")
    args = ap.parse_args()

    place_types = [p.strip() for p in args.place_types.split(",") if p.strip()]
    seed(args.out, place_types, args.country, args.scale, args.radius)


if __name__ == "__main__":
    main()

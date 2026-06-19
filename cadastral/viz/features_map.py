"""
Render scraped cadastral JSONL (from pipeline/scrape.py) as an interactive
folium map for visual sanity-checking — not for production use.

Reprojection EPSG:3857 -> EPSG:4326 lives in darek.projection (no pyproj
dependency, just the standard Web Mercator inverse formula). This script draws:
  - parcels/buildings (MultiPolygon) as colored polygons
  - kvartals (Polygon) as outlined polygons
  - streets (MultiLineString) as colored lines

HOW TO RUN
----------
  python3 cadastral/viz/features_map.py
      Reads JSONL from data/cadastral/ (pipeline/scrape.py's default output
      dir) and writes data/cadastral/map.html — open it in a browser.

  python3 cadastral/viz/features_map.py --input-dir data/cadastral_test --output map.html
"""

import argparse
import json
import sys
from pathlib import Path

import folium

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.projection import feature_to_latlon_geoms, webmercator_to_lonlat

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

LAYER_FILES = {
    "Участки ЕНИ": "parcels.jsonl",
    "Здания ЕНИ": "buildings.jsonl",
    "Улицы": "streets.jsonl",
    "Квартал (насел. пункт)": "kvartals.jsonl",
}

LAYER_COLOR = {
    "Участки ЕНИ": "blue",
    "Здания ЕНИ": "red",
    "Улицы": "black",
    "Квартал (насел. пункт)": "green",
}


def add_layer(fmap: folium.Map, path: Path, layer: str) -> int:
    if not path.exists():
        return 0
    color = LAYER_COLOR[layer]
    group = folium.FeatureGroup(name=layer)
    count = 0
    with path.open(encoding="utf-8") as f:
        for line in f:
            feature = json.loads(line)
            for latlon in feature_to_latlon_geoms(feature["geometry"]):
                if feature["geometry"]["type"] in ("MultiLineString", "LineString"):
                    folium.PolyLine(latlon, color=color, weight=2).add_to(group)
                else:
                    folium.Polygon(latlon, color=color, weight=1, fill=True, fill_opacity=0.3).add_to(group)
            count += 1
    group.add_to(fmap)
    return count


def build_map(input_dir: Path, output_path: Path) -> None:
    center = None
    fmap = folium.Map(tiles="OpenStreetMap")
    counts = {}
    for layer, filename in LAYER_FILES.items():
        path = input_dir / filename
        counts[layer] = add_layer(fmap, path, layer)
        if center is None and path.exists():
            with path.open(encoding="utf-8") as f:
                first = f.readline()
            if first:
                bbox = json.loads(first)["bbox"]
                lon, lat = webmercator_to_lonlat((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
                center = (lat, lon)

    if center is None:
        raise SystemExit(f"No features found in {input_dir} — nothing to map.")

    fmap.location = center
    fmap.fit_bounds([center])
    fmap.zoom_start = 14
    folium.LayerControl().add_to(fmap)
    fmap.save(str(output_path))

    print(f"Wrote {output_path}")
    for layer, count in counts.items():
        print(f"  {layer}: {count} features")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Render scraped cadastral JSONL as an interactive folium map.")
    parser.add_argument(
        "--input-dir",
        default=str(DATA_DIR / "cadastral"),
        help="directory containing the per-layer JSONL files",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="output HTML path (default: <input-dir>/map.html)",
    )
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    output_path = Path(args.output) if args.output else input_dir / "map.html"
    build_map(input_dir, output_path)

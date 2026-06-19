"""
Render a quick folium map of a RANDOM SAMPLE of buildings and parcels with a
center pin per feature — for eyeballing that scraped geometry/centroids land in
the right place.

Reuses the Web Mercator inverse (EPSG:3857 -> EPSG:4326) from darek.projection.
For each sampled feature it draws the polygon outline plus a marker at the
feature centroid, with a popup showing address / Код ЕНИ / etc.

HOW TO RUN
----------
  python3 cadastral/viz/pins_map.py --input-dir data/cadastral_probe_45_sustained
      Samples ~25 buildings + ~25 parcels and writes
      <input-dir>/pins_map.html

  python3 cadastral/viz/pins_map.py --input-dir data/... --sample 30 --output out.html
"""

import argparse
import json
import random
import sys
from pathlib import Path

import folium

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.projection import ring_to_latlon, webmercator_to_lonlat

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

LAYERS = {
    "Здания ЕНИ": {"file": "buildings.jsonl", "color": "red"},
    "Участки ЕНИ": {"file": "parcels.jsonl", "color": "blue"},
}

# property keys worth showing in the popup, in display order
POPUP_KEYS = ["Адрес", "Код ЕНИ", "Форма использования", "Целевое назначение", "Форма собственности"]


def outer_rings(geometry: dict) -> list[list[tuple[float, float]]]:
    """Outer ring(s) as lat/lon for MultiPolygon / Polygon."""
    gtype = geometry["type"]
    coords = geometry["coordinates"]
    if gtype == "MultiPolygon":
        return [ring_to_latlon(polygon[0]) for polygon in coords]
    if gtype == "Polygon":
        return [ring_to_latlon(coords[0])]
    return []


def center_latlon(feature: dict) -> tuple[float, float]:
    """Center pin coords from the feature bbox (in EPSG:3857)."""
    bbox = feature["bbox"]
    lon, lat = webmercator_to_lonlat((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    return lat, lon


def popup_html(layer: str, feature: dict, center: tuple[float, float]) -> str:
    props = feature.get("properties", {})
    rows = [f"<b>{layer}</b>"]
    for key in POPUP_KEYS:
        val = props.get(key)
        if val not in (None, ""):
            rows.append(f"{key}: {val}")
    rows.append(f"center: {center[0]:.6f}, {center[1]:.6f}")
    return "<br>".join(rows)


def load_sample(path: Path, n: int, rng: random.Random) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        features = [json.loads(line) for line in f if line.strip()]
    if len(features) <= n:
        return features
    return rng.sample(features, n)


def build_map(input_dir: Path, output_path: Path, sample: int, seed: int) -> None:
    rng = random.Random(seed)
    fmap = folium.Map(tiles="OpenStreetMap")
    all_points: list[tuple[float, float]] = []
    counts: dict[str, int] = {}

    for layer, cfg in LAYERS.items():
        group = folium.FeatureGroup(name=layer)
        features = load_sample(input_dir / cfg["file"], sample, rng)
        counts[layer] = len(features)
        for feature in features:
            for ring in outer_rings(feature["geometry"]):
                folium.Polygon(ring, color=cfg["color"], weight=1, fill=True, fill_opacity=0.2).add_to(group)
            center = center_latlon(feature)
            all_points.append(center)
            folium.Marker(
                center,
                popup=folium.Popup(popup_html(layer, feature, center), max_width=300),
                icon=folium.Icon(color=cfg["color"], icon="info-sign"),
            ).add_to(group)
        group.add_to(fmap)

    if not all_points:
        raise SystemExit(f"No features found in {input_dir} — nothing to map.")

    fmap.fit_bounds(all_points)
    folium.LayerControl().add_to(fmap)
    fmap.save(str(output_path))

    print(f"Wrote {output_path}")
    for layer, count in counts.items():
        print(f"  {layer}: {count} pins")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Map a random sample of buildings & parcels with center pins.")
    parser.add_argument(
        "--input-dir",
        default=str(DATA_DIR / "cadastral"),
        help="directory containing buildings.jsonl / parcels.jsonl",
    )
    parser.add_argument("--output", default=None, help="output HTML path (default: <input-dir>/pins_map.html)")
    parser.add_argument("--sample", type=int, default=25, help="max features to sample per layer (default: 25)")
    parser.add_argument("--seed", type=int, default=42, help="random seed for reproducible sampling")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    output_path = Path(args.output) if args.output else input_dir / "pins_map.html"
    build_map(input_dir, output_path, args.sample, args.seed)

"""
Visualize a SCAN MASK on an interactive map — see exactly what the masked scan
covers (and skips) before/after running it.

A mask is any polygon JSONL the pipeline uses:
  - data/seed/settlements.jsonl   (pipeline/seed.py — the seed buffers)
  - data/<disc>/kvartals.jsonl    (pipeline/flood.py — the discovered kvartals)

This draws two things on an OpenStreetMap basemap:
  1. the mask POLYGONS — the footprint that will be scanned (cities lit up,
     mountains dark). This is the "is my mask hugging where people live?" view.
  2. (optional, --show-tiles) the literal TILE GRID — the center points
     generate_masked_tiles() actually queries, so you can confirm spacing and
     that points land inside the polygons, not just near them.

Optionally (--wms) it overlays darek.kg's real cadastral imagery, so you can
eyeball whether the mask lands on actual parcels.

Scale note: a whole-country mask has thousands of polygons and millions of tile
points — too many to draw at once. So:
  - polygons render countrywide fine (squares/blocks are cheap),
  - --show-tiles REQUIRES a --bbox crop (a city-sized window); plotting a
    country of 20m points would freeze any browser. Crop, then inspect.

Reuses the EPSG:3857 -> EPSG:4326 inverse and ring conversion from
darek.projection, and the real generate_masked_tiles()/normalize_polys() from
the darek package — so what you see is exactly what the scanner will do, no
reimplementation drift.

HOW TO RUN
----------
    # whole-country footprint of the seed:
    python3 cadastral/viz/mask_map.py --mask data/seed/settlements.jsonl

    # discovered kvartals after a flood-fill run:
    python3 cadastral/viz/mask_map.py --mask data/kg_discovery/kvartals.jsonl

    # crop to a city window AND draw the actual scan grid + real cadastral imagery:
    python3 cadastral/viz/mask_map.py --mask data/kg_discovery/kvartals.jsonl \
        --bbox 8302655,5279266,8316847,5291913 --show-tiles --step 20 --wms
"""

import argparse
import json
import sys
from pathlib import Path

import folium

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.config import BASE_URL, MAP_FILE, STEP, TILE_SIZE
from darek.geometry import CoverIndex, normalize_polys, polys_bounds
from darek.projection import feature_to_latlon_geoms, webmercator_to_lonlat
from darek.tiles import generate_masked_tiles


def _feature_bounds(geom: dict | None):
    norm = normalize_polys(geom)
    return polys_bounds(norm) if norm else None


def _intersects(b, bbox) -> bool:
    return not (b[2] < bbox[0] or b[0] > bbox[2] or b[3] < bbox[1] or b[1] > bbox[3])


def _load_features(path: Path, bbox):
    """Mask features, optionally cropped to a bbox by bounds-intersection."""
    feats = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                feat = json.loads(line)
            except json.JSONDecodeError:
                continue
            if bbox is not None:
                b = _feature_bounds(feat.get("geometry"))
                if b is None or not _intersects(b, bbox):
                    continue
            feats.append(feat)
    return feats


def build_map(mask_path: Path, output_path: Path, bbox, show_tiles: bool,
              step: int, tile_cap: int, wms: bool, color: str) -> None:
    feats = _load_features(mask_path, bbox)
    if not feats:
        where = f" within --bbox {bbox}" if bbox else ""
        raise SystemExit(f"No mask polygons in {mask_path}{where} — nothing to map.")

    fmap = folium.Map(tiles="OpenStreetMap")
    all_points: list[tuple[float, float]] = []

    poly_group = folium.FeatureGroup(name=f"mask ({len(feats):,} polys)")
    for feat in feats:
        for ring in feature_to_latlon_geoms(feat["geometry"]):
            folium.Polygon(ring, color=color, weight=1, fill=True,
                           fill_opacity=0.15).add_to(poly_group)
            all_points.extend(ring)
    poly_group.add_to(fmap)

    tile_count = 0
    if show_tiles:
        if bbox is None:
            raise SystemExit("--show-tiles needs --bbox (a city-sized crop); plotting a "
                             "country of tile points would freeze the browser.")
        # Build the mask from only the cropped features, then run the REAL tile
        # generator and keep centers inside the bbox.
        idx = CoverIndex()
        for feat in feats:
            idx.add(feat.get("geometry"))
        centers = []
        for tile in generate_masked_tiles(idx, TILE_SIZE, step):
            xmin, ymin, xmax, ymax = (int(v) for v in tile.split(","))
            cx, cy = (xmin + xmax) // 2, (ymin + ymax) // 2
            if bbox[0] <= cx <= bbox[2] and bbox[1] <= cy <= bbox[3]:
                centers.append((cx, cy))
                if len(centers) > tile_cap:
                    raise SystemExit(
                        f"--show-tiles would draw >{tile_cap:,} points at step={step}m. "
                        f"Shrink --bbox, raise --step, or raise --tile-cap.")
        tile_group = folium.FeatureGroup(name=f"tiles @{step}m ({len(centers):,})")
        for cx, cy in centers:
            lon, lat = webmercator_to_lonlat(cx, cy)
            folium.CircleMarker((lat, lon), radius=1.5, color="#d00", weight=0,
                                fill=True, fill_opacity=0.8).add_to(tile_group)
        tile_group.add_to(fmap)
        tile_count = len(centers)

    if wms:
        folium.raster_layers.WmsTileLayer(
            url=BASE_URL, layers="Участки ЕНИ", fmt="image/png",
            transparent=True, version="1.3.0", name="darek parcels (WMS)",
            overlay=True, control=True, map=MAP_FILE,
        ).add_to(fmap)

    fmap.fit_bounds(all_points)
    folium.LayerControl().add_to(fmap)
    fmap.save(str(output_path))

    print(f"Wrote {output_path}")
    print(f"  mask polygons: {len(feats):,}")
    if show_tiles:
        print(f"  tile points:   {tile_count:,} @ {step}m")


def main() -> None:
    ap = argparse.ArgumentParser(description="Visualize a scan mask (polygons + optional tile grid) on a map.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mask", type=Path, required=True,
                    help="mask JSONL (settlements.jsonl / kvartals.jsonl)")
    ap.add_argument("--output", type=Path, default=None,
                    help="output HTML (default: <mask-dir>/<mask-stem>_map.html)")
    ap.add_argument("--bbox", default=None,
                    help="crop to EPSG:3857 'xmin,ymin,xmax,ymax' (required for --show-tiles)")
    ap.add_argument("--show-tiles", action="store_true",
                    help="overlay the actual masked tile centers (needs --bbox)")
    ap.add_argument("--step", type=int, default=STEP,
                    help=f"tile step in m for --show-tiles (default {STEP})")
    ap.add_argument("--tile-cap", type=int, default=20000,
                    help="refuse to draw more than this many tile points (default 20000)")
    ap.add_argument("--wms", action="store_true",
                    help="overlay darek.kg's real cadastral parcels (WMS)")
    ap.add_argument("--color", default="purple", help="mask polygon color")
    args = ap.parse_args()

    bbox = tuple(int(v) for v in args.bbox.split(",")) if args.bbox else None
    output = args.output or args.mask.parent / f"{args.mask.stem}_map.html"
    build_map(args.mask, output, bbox, args.show_tiles, args.step,
              args.tile_cap, args.wms, args.color)


if __name__ == "__main__":
    main()

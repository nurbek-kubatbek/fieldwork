"""
darek.kg WMS grid-scan scraper — core library.

GetFeatureInfo is a single-pixel point query (confirmed in
docs/darek_kg_investigation_v2.md for Участки ЕНИ): each request samples exactly
ONE point (the center pixel), so coverage is decided by how far apart those
points are — the grid STEP — not by the bbox window size. A single request
can query multiple layers at once (LAYERS/QUERY_LAYERS as a comma-joined
list) and returns whichever of them have a feature at that pixel — confirmed
live: one request returned both a parcel and a building feature together.
Features are routed into per-layer JSONL files. No transformation, no DB
writes — inspect the JSONL output before loading it into Postgres.

Two things are independent and must not be conflated:
  - The bbox WINDOW size (TILE_SIZE, 300m) sets the WMS scale denominator,
    bounded by Здания ЕНИ's MaxScaleDenominator=12000 (the tightest of the
    four layers). Keep it ≈300m.
  - The grid STEP sets sampling density / coverage. Stepping by the full
    window (the original bug) sampled one point per 90,000 m² while parcels
    are ~200-600 m², so most parcels were never hit.

Because coverage need differs per layer, the default is a TWO-TIER scan: a
dense fine pass (20m step) for the small layers (parcels, buildings, thin
street lines) and a separate coarse pass (300m step) for kvartals — large
surveyed block polygons the coarse grid already covered fully.

Requests are independent, so the scan runs a bounded pool of concurrent
workers under a single global rate ceiling (enforced across all threads).
Every pass is checkpointed: completed tiles are tracked in a compact per-pass
bitset on disk, so a run that dies on hour 40 of 50 resumes where it left off.

Layout:
  config      constants + the layer vocabulary (feature_layer, slug)
  projection  EPSG:4326 <-> 3857 + GeoJSON ring conversion
  geometry    point-in-polygon, CoverIndex (stdlib, no shapely)
  tiles       grid + masked-grid tile generation, build_mask
  wms         the network layer (RateLimiter, fetch_features)
  checkpoint  resume bitset / pass identity / dedup rebuild
  scan        scrape() — the worker-pool + checkpoint loop

The masked country workflow (skip the mountains): seed settlement buffers ->
discover kvartals (masked coarse pass) -> harvest parcels/buildings (masked
dense pass to the kvartal union). See pipeline/ for the entry points.
"""

from . import checkpoint, config, geometry, projection, tiles, wms
from .config import (
    DEFAULT_BBOX,
    DISTRICT_BBOXES,
    FINE_LAYERS,
    KVARTAL_LAYER,
    KVARTAL_STEP,
    KYRGYZSTAN_BBOX,
    STEP,
    TILE_SIZE,
    feature_layer,
    slug,
)
from .geometry import CoverIndex, covers_norm, normalize_polys, point_in_ring, polys_bounds
from .projection import (
    feature_to_latlon_geoms,
    lonlat_to_3857,
    ring_to_latlon,
    webmercator_to_lonlat,
)
from .scan import scrape
from .tiles import build_mask, generate_masked_tiles, generate_tiles, tile_count
from .wms import RateLimiter, fetch_features

__all__ = [
    "checkpoint", "config", "geometry", "projection", "tiles", "wms",
    "DEFAULT_BBOX", "DISTRICT_BBOXES", "FINE_LAYERS", "KVARTAL_LAYER",
    "KVARTAL_STEP", "KYRGYZSTAN_BBOX", "STEP", "TILE_SIZE",
    "feature_layer", "slug",
    "CoverIndex", "covers_norm", "normalize_polys", "point_in_ring", "polys_bounds",
    "feature_to_latlon_geoms", "lonlat_to_3857", "ring_to_latlon", "webmercator_to_lonlat",
    "scrape",
    "build_mask", "generate_masked_tiles", "generate_tiles", "tile_count",
    "RateLimiter", "fetch_features",
]

"""Tile-window generation: the dense rectangle grid and the masked variant.

A "tile" is an 'xmin,ymin,xmax,ymax' WMS query window. Its size (tile_size) only
sets the scale; the center spacing (step) is what decides coverage, since
GetFeatureInfo samples just the center pixel. build_mask turns a polygon JSONL
into a CoverIndex so generate_masked_tiles can visit only the points inside it.
"""

import json
import math
from pathlib import Path

from .geometry import CoverIndex, covers_norm


def generate_tiles(bbox: tuple[int, int, int, int], tile_size: int, step: int):
    """Yield 'xmin,ymin,xmax,ymax' query windows that sample bbox on a `step` grid.

    Each window is `tile_size` wide (for scale) but centers are only `step`
    apart, so consecutive windows overlap heavily. The caller queries the
    center pixel of each window, so the sampled points form a `step`-spaced
    grid — that spacing, not tile_size, is what determines coverage.
    """
    xmin, ymin, xmax, ymax = bbox
    half = tile_size // 2
    for cx in range(xmin, xmax, step):
        for cy in range(ymin, ymax, step):
            yield f"{cx - half},{cy - half},{cx + half},{cy + half}"


def tile_count(bbox: tuple[int, int, int, int], step: int) -> int:
    """Total tiles a (bbox, step) grid produces — computed, not materialized."""
    xmin, ymin, xmax, ymax = bbox
    return len(range(xmin, xmax, step)) * len(range(ymin, ymax, step))


def build_mask(path: Path) -> CoverIndex:
    """Load polygon features from a JSONL (one GeoJSON Feature per line) into a CoverIndex.

    Used as a scan MASK: only grid points inside one of these polygons are worth
    querying. Lines/points and unparsable lines are skipped. This is the same file
    format the scraper writes (kvartals.jsonl, settlements.jsonl, raions.jsonl), so a
    discovery pass's output is directly a later pass's mask.
    """
    idx = CoverIndex()
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                feat = json.loads(line)
            except json.JSONDecodeError:
                continue  # tolerate a torn last line from a hard crash
            idx.add(feat.get("geometry"))
    return idx


def generate_masked_tiles(mask: "CoverIndex", tile_size: int, step: int):
    """Yield 'xmin,ymin,xmax,ymax' windows whose CENTER lands inside `mask`, on a
    global `step` grid — the masked analogue of generate_tiles().

    generate_tiles() walks a dense rectangle; over a country-sized bbox that's ~1B
    tiles, almost all of them empty mountain. This instead visits ONLY the grid points
    inside the mask's polygons (settled/surveyed land), so cost scales with the masked
    area, not the bounding rectangle — the whole point of the mountain-skipping plan.

    Tiles sit on a single GLOBAL grid (centers at integer multiples of `step`,
    independent of any polygon's position), so a tile shared by two overlapping mask
    polygons has ONE identity and is emitted once. Polygons are visited in a
    deterministic order (sorted by bounds), so every tile keeps a stable position in
    the sequence — and therefore a stable resume-bitset index — as long as the mask is
    unchanged.

    SPEED: each candidate cell is point-in-polygon tested against ONLY the polygon
    currently being iterated (covers_norm on its own rings) — not the global CoverIndex.
    The cell is by construction inside that polygon's bbox, so this is one ray cast
    instead of a grid-hash lookup plus a ray cast per neighbouring polygon sharing the
    cell's 64m bucket. A covered cell is inside at least the polygon that owns it, so it
    is still emitted exactly once; `seen` is marked only on a HIT, so a cell that misses
    this polygon can still be claimed by an overlapping one. (Trade-off: a cell in a
    polygon's bbox but outside its irregular outline is re-tested by any other polygon
    whose bbox also spans it — negligible for tightly-fitted kvartals, which is the lever
    that makes the first build fast enough not to need its own process pool.)

    NOTE on scale: `seen` now holds one entry per EMITTED (covered) tile, ≈ masked_area /
    step² — fewer than before (non-covered bbox corners are no longer stored).
    """
    half = tile_size // 2
    seen: set[tuple[int, int]] = set()
    for norm, bounds in sorted(mask.iter_polys(), key=lambda nb: nb[1]):
        minx, miny, maxx, maxy = bounds
        for kx in range(math.ceil(minx / step), math.floor(maxx / step) + 1):
            cx = kx * step
            for ky in range(math.ceil(miny / step), math.floor(maxy / step) + 1):
                cell = (kx, ky)
                if cell in seen:
                    continue
                cy = ky * step
                if covers_norm(norm, cx, cy):
                    seen.add(cell)
                    yield f"{cx - half},{cy - half},{cx + half},{cy + half}"

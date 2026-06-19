"""Tile-window generation: the dense rectangle grid and the masked variant.

A "tile" is an 'xmin,ymin,xmax,ymax' WMS query window. Its size (tile_size) only
sets the scale; the center spacing (step) is what decides coverage, since
GetFeatureInfo samples just the center pixel. build_mask turns a polygon JSONL
into a CoverIndex so generate_masked_tiles can visit only the points inside it.
"""

import json
import math
from pathlib import Path

from .geometry import CoverIndex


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

    NOTE on scale: `seen` holds one entry per candidate tile, ≈ masked_area / step².
    Fine for discovery (≈250m step, small). For a dense (20m) country-wide kvartal mask
    that's tens of millions of entries; if memory bites there, a future variant can drop
    `seen` and accept duplicate tiles in bbox-overlap regions (harmless — feature dedup
    already collapses them), at the cost of a few redundant requests.
    """
    half = tile_size // 2
    seen: set[tuple[int, int]] = set()
    for _norm, bounds in sorted(mask.iter_polys(), key=lambda nb: nb[1]):
        minx, miny, maxx, maxy = bounds
        for kx in range(math.ceil(minx / step), math.floor(maxx / step) + 1):
            cx = kx * step
            for ky in range(math.ceil(miny / step), math.floor(maxy / step) + 1):
                cell = (kx, ky)
                if cell in seen:
                    continue
                seen.add(cell)
                cy = ky * step
                if mask.covers(cx, cy):
                    yield f"{cx - half},{cy - half},{cx + half},{cy + half}"

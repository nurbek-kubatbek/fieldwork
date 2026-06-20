"""CV-guided tile generation — "look at the map, then point at the parcels".

The masked grid scan (tiles.generate_masked_tiles) samples every `step` point inside
the kvartal polygons. That is catastrophic for the rural oblasts: a single region-2/7
kvartal can enclose ~1,800 km² of mostly-empty farmland, so a 20m grid over it is
millions of point queries, ~99% of which hit nothing. Region 2 alone is ~104M blind
requests (~27 days at the server's ~44 req/s ceiling).

This module replaces "sample everywhere" with "sample only where parcels actually are",
using the server's OWN rendering. WFS is disabled, but WMS GetMap is not: one GetMap
request returns a rendered PNG of a whole area. Parcels (Участки ЕНИ) and streets (Улицы)
draw as coloured linework on white; empty land is blank. So:

    GetMap the kvartal (tiled if huge) -> threshold the non-white linework
    -> dilate it by ~`dilate_m` so a 20m grid point always lands on a drawn parcel
    -> clip to the kvartal polygon -> emit ONLY those grid points as query tiles.

Why DILATED LINES, not filled interiors: parcels render as hollow outlines. Filling the
enclosed interiors (binary_fill_holes) works for small urban parcels but FAILS on the
giant rural ones — a parcel larger than the GetMap tile never closes into a fillable loop,
so its interior reads as blank and 25-35% of parcels are dropped (measured). The boundary
linework, by contrast, is always drawn, so dilating it catches every parcel via its edge.
Because GetFeatureInfo returns the WHOLE parcel un-clipped from one interior pixel, a hit
anywhere on that dilated boundary captures the entire parcel — the deep interior of a big
parcel never needs its own query (and `--skip-covered` then suppresses the redundant
boundary hits after the first).

Validated against the live server (parcel-loss measured per-distinct-parcel, not per-point):
    kvartal            span     reduction   true parcel loss
    2-01-02-0058       800m       1.1x          0.0%   (dense urban — nothing to skip)
    7-03-08-0010        7km       2.8x          0.0%
    2-05-04-0005        6km      41.9x          0.0%
    7-05-13-0001      140km     216.0x          0.0%   (the giant; 90 GetMap tiles)

The emitted tiles are the SAME 'xmin,ymin,xmax,ymax' bbox strings as generate_masked_tiles,
on the same global `step` grid, in deterministic order (kvartals sorted by bounds, then
row-major) — so scan.py's resume bitset, dedup and caching all work unchanged.
"""

import io
import json
import math
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from .config import BASE_URL, MAP_FILE, TILE_SIZE
from .geometry import normalize_polys, polys_bounds
from .wms import RateLimiter

# Layers used only to LOCATE features (decide where to query). Parcels give the parcel
# boundaries; streets are added so rural roads crossing empty land between settlements are
# not skipped. Buildings are omitted on purpose: they sit inside parcels (so the parcel
# linework already covers them) and they only render below 1:12,000, tighter than the
# probe scale. The real per-point harvest in scan.py still queries all three layers.
PROBE_LAYERS = "Участки ЕНИ,Улицы"

# Ground metres per pixel for the probe image. Must keep the scale denominator under
# Участки ЕНИ's MaxScaleDenominator (20,000) or parcels stop rendering: at WMS's 0.28mm
# nominal pixel, 5.0 m/px ≈ 1:17,857, safely under. Finer than needed only multiplies
# GetMap tiles; the dilated-line mask doesn't need sub-parcel resolution.
DEFAULT_MPP = 5.0
# How far (ground metres) to grow the drawn linework. Must be ≳ step/2 so no parcel
# boundary can fall between two 20m grid points and be missed; 25m gives margin.
DEFAULT_DILATE_M = 25.0
_THRESH = 248          # a pixel is "linework" if any RGB channel < this (catches faint AA edges)
_MAX_PX = 2048         # cap a single GetMap tile's pixel dimension (server-friendly)
_PAD = 0.04            # pad each kvartal bbox so edge features sit inside the imaged area


def _getmap(bbox, w, h, limiter, retries=3, timeout=40.0):
    """Fetch one GetMap PNG of `bbox` as an (H, W, 3) uint8 RGB array."""
    params = {
        "map": MAP_FILE, "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap",
        "LAYERS": PROBE_LAYERS, "STYLES": "", "CRS": "EPSG:3857",
        "BBOX": ",".join(str(v) for v in bbox), "WIDTH": w, "HEIGHT": h, "FORMAT": "image/png",
    }
    url = f"{BASE_URL}?{urllib.parse.urlencode(params)}"
    last = None
    for attempt in range(retries):
        if limiter is not None:
            limiter.wait()
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                return np.asarray(Image.open(io.BytesIO(resp.read())).convert("RGB"))
        except Exception as exc:  # noqa: BLE001 — network/decode errors are retryable
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"GetMap failed after {retries} attempts for bbox={bbox}: {last}")


def _kvartal_raster(norm, txmin, tymin, txmax, tymax, tw, th):
    """Rasterize the kvartal polygon into a tile-sized boolean mask (True = inside)."""
    kv = Image.new("1", (tw, th), 0)
    drw = ImageDraw.Draw(kv)
    for ext, holes in norm:
        drw.polygon([((x - txmin) / (txmax - txmin) * tw, (tymax - y) / (tymax - tymin) * th)
                     for x, y in ext], fill=1)
        for h in holes:
            drw.polygon([((x - txmin) / (txmax - txmin) * tw, (tymax - y) / (tymax - tymin) * th)
                         for x, y in h], fill=0)
    return np.asarray(kv, dtype=bool)


def _tile_cells(arr, norm, txmin, tymin, txmax, tymax, tw, th, step, dilate_px, per_parcel):
    """Pick the grid cells to query in one GetMap image. Returns a list of (kx, ky, cx, cy).

    LINE mode (per_parcel=False): every global-grid point that lands on the dilated
    linework — the proven-lossless mask.

    PER-PARCEL mode: the line set is THINNED. Each enclosed parcel (a white interior fully
    ringed by boundary lines, found via fill_holes + connected-component labelling) is
    collapsed to a SINGLE representative grid point near its centroid; that parcel's boundary
    points are then dropped (one hit returns the whole parcel un-clipped). Everything the
    segmentation does NOT positively enclose — large/open parcels whose ring exceeds the
    image, sub-grid parcels, streets — keeps its line points as FALLBACK. So per-parcel can
    only ever drop a boundary query once it has placed an interior query for that same
    parcel; a segmentation miss degrades to the line mask, never to a lost parcel.
    """
    nonwhite = arr.min(axis=2) < _THRESH
    kvm = _kvartal_raster(norm, txmin, tymin, txmax, tymax, tw, th)
    line_mask = ndimage.binary_dilation(nonwhite, iterations=dilate_px) & kvm
    if not line_mask.any():
        return []

    # global-grid points inside this window, mapped to pixels
    kxs = np.arange(math.ceil(txmin / step), math.floor(txmax / step) + 1)
    kys = np.arange(math.ceil(tymin / step), math.floor(tymax / step) + 1)
    if not len(kxs) or not len(kys):
        return []
    CX, CY = np.meshgrid(kxs * step, kys * step)
    KX, KY = np.meshgrid(kxs, kys)
    PX = ((CX - txmin) / (txmax - txmin) * tw).astype(int)
    PY = ((tymax - CY) / (tymax - tymin) * th).astype(int)
    ok = (PX >= 0) & (PX < tw) & (PY >= 0) & (PY < th)
    KXo, KYo, CXo, CYo, PXo, PYo = (a[ok] for a in (KX, KY, CX, CY, PX, PY))

    if not per_parcel:
        keep = line_mask[PYo, PXo]
        return list(zip(KXo[keep].tolist(), KYo[keep].tolist(), CXo[keep].tolist(), CYo[keep].tolist()))

    # enclosed parcels: interiors fully ringed by boundary lines
    closed = ndimage.binary_fill_holes(nonwhite) & kvm
    interior = closed & ~nonwhite
    labeled, n = ndimage.label(interior)
    on_line = line_mask[PYo, PXo]
    lab = labeled[PYo, PXo]

    out: list[tuple[int, int, int, int]] = []
    has_rep = np.zeros(n + 1, dtype=bool)
    if n:
        coms = ndimage.center_of_mass(interior, labeled, np.arange(1, n + 1))
        for L in np.unique(lab):
            if L == 0:
                continue
            sel = np.where(lab == L)[0]            # grid cells whose pixel is inside parcel L
            cr, cc = coms[L - 1]                    # parcel centroid (row, col)
            best = sel[np.argmin((PYo[sel] - cr) ** 2 + (PXo[sel] - cc) ** 2)]
            out.append((int(KXo[best]), int(KYo[best]), int(CXo[best]), int(CYo[best])))  # the centroid query
            has_rep[L] = True

    # parcels we gave a centroid -> drop their boundary points; grow to swallow the ring
    covered = ndimage.binary_dilation(has_rep[labeled], iterations=dilate_px + 2)
    fallback = on_line & ~covered[PYo, PXo]        # open/giant parcels, streets, tiny parcels
    out.extend(zip(KXo[fallback].tolist(), KYo[fallback].tolist(),
                   CXo[fallback].tolist(), CYo[fallback].tolist()))
    return out


def _kvartal_cells(norm, step, mpp, dilate_px, limiter, half, per_parcel):
    """Yield 'xmin,ymin,xmax,ymax' query tiles for one kvartal (line or per-parcel mode).

    Tiles the kvartal bbox so every GetMap image is ≤_MAX_PX at `mpp`. A per-kvartal `seen`
    dedups the heavy overlap between adjacent image tiles.
    """
    minx, miny, maxx, maxy = polys_bounds(norm)
    dx, dy = (maxx - minx) * _PAD, (maxy - miny) * _PAD
    minx, miny, maxx, maxy = minx - dx, miny - dy, maxx + dx, maxy + dy
    span_x, span_y = maxx - minx, maxy - miny
    ntx = max(1, math.ceil(span_x / (_MAX_PX * mpp)))
    nty = max(1, math.ceil(span_y / (_MAX_PX * mpp)))
    seen: set[tuple[int, int]] = set()

    for ix in range(ntx):
        txmin = minx + span_x * ix / ntx
        txmax = minx + span_x * (ix + 1) / ntx
        tw = min(_MAX_PX, max(16, round((txmax - txmin) / mpp)))
        for iy in range(nty):
            tymin = miny + span_y * iy / nty
            tymax = miny + span_y * (iy + 1) / nty
            th = min(_MAX_PX, max(16, round((tymax - tymin) / mpp)))

            arr = _getmap((txmin, tymin, txmax, tymax), tw, th, limiter)
            for kx, ky, cx, cy in _tile_cells(arr, norm, txmin, tymin, txmax, tymax,
                                              tw, th, step, dilate_px, per_parcel):
                cell = (kx, ky)
                if cell in seen:
                    continue
                seen.add(cell)
                yield f"{cx - half},{cy - half},{cx + half},{cy + half}"


def generate_cv_masked_tiles(
    mask_path: Path,
    tile_size: int,
    step: int,
    *,
    mpp: float = DEFAULT_MPP,
    dilate_m: float = DEFAULT_DILATE_M,
    rate: float = 10.0,
    per_parcel: bool = False,
    progress=None,
):
    """Yield query tiles for the parcels found by GetMap-probing each kvartal in `mask_path`.

    Drop-in for tiles.generate_masked_tiles: same bbox-string output on the same global
    `step` grid, deterministic order (kvartals sorted by bounds). `rate` throttles the
    GetMap requests (a true global req/s ceiling). `progress(done, total)` is called after
    each kvartal if given.

    per_parcel=False emits the dilated-linework mask (lossless, ~boundary-dense). per_parcel=True
    additionally collapses each enclosed parcel to one centroid query (far fewer requests in
    settled blocks), falling back to the line mask wherever a parcel isn't cleanly enclosed —
    so it never captures fewer parcels than the line mask.
    """
    half = tile_size // 2
    dilate_px = max(1, round(dilate_m / mpp))
    limiter = RateLimiter(rate)

    kvartals = []
    with mask_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                norm = normalize_polys(json.loads(line).get("geometry"))
            except json.JSONDecodeError:
                continue
            if norm:
                kvartals.append((polys_bounds(norm), norm))
    kvartals.sort(key=lambda nb: nb[0])  # deterministic order -> stable resume indices

    for i, (_bounds, norm) in enumerate(kvartals):
        yield from _kvartal_cells(norm, step, mpp, dilate_px, limiter, half, per_parcel)
        if progress is not None:
            progress(i + 1, len(kvartals))

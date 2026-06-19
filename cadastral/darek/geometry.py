"""Pure-Python point-in-polygon over un-clipped GeoJSON geometry.

§7 of the investigation: GetFeatureInfo returns the WHOLE feature polygon from
a single interior pixel hit, un-clipped to the query window. So once a layer's
polygon is known, every grid point that falls inside it is redundant for that
layer — we can answer "is this point covered?" locally and skip the HTTP round
trip. Implemented without shapely (keeps the scraper stdlib-only): ray casting
on the GeoJSON rings, plus a coarse grid-hash (CoverIndex) so each test only
checks the few polygons near the point, not all of them.

These helpers are the de-facto shared geometry API (the mask builder, the tile
generator, the flood-fill driver and the tests all use them), so they have
public names — only _COVER_CELL stays private.
"""

from collections import defaultdict

_COVER_CELL = 64  # grid-hash cell size in EPSG:3857 units (~parcel scale)


def point_in_ring(x: float, y: float, ring: list) -> bool:
    """Even-odd ray cast: is (x, y) inside the closed polyline `ring`?"""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def normalize_polys(geom: dict | None) -> list:
    """Flatten a GeoJSON geometry to [(exterior_ring, [hole_rings]), ...].

    Returns [] for non-area geometry (lines/points) — those can't cover a point.
    """
    if not geom:
        return []
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return []
    if gtype == "Polygon":
        rings_lists = [coords]
    elif gtype == "MultiPolygon":
        rings_lists = coords
    else:
        return []
    out = []
    for poly in rings_lists:
        if poly:
            out.append((poly[0], poly[1:]))  # exterior, holes
    return out


def polys_bounds(norm: list) -> tuple[float, float, float, float]:
    xs, ys = [], []
    for ext, _holes in norm:
        for pt in ext:
            xs.append(pt[0])
            ys.append(pt[1])
    return min(xs), min(ys), max(xs), max(ys)


def covers_norm(norm: list, x: float, y: float) -> bool:
    for ext, holes in norm:
        if point_in_ring(x, y, ext) and not any(point_in_ring(x, y, h) for h in holes):
            return True
    return False


class CoverIndex:
    """Grid-hashed set of known polygons answering covers(x, y) in ~O(1).

    Each polygon is bucketed into every grid cell its bounding box touches; a
    query only ray-casts the polygons in the point's own cell whose bbox also
    contains the point. Pure-Python, so candidate counts must stay small — the
    grid-hash guarantees that.
    """

    def __init__(self, cell: int = _COVER_CELL):
        self.cell = cell
        self.buckets: dict = defaultdict(list)
        self.polys: list = []  # every added polygon once, in insertion order

    def add(self, geom: dict | None) -> None:
        norm = normalize_polys(geom)
        if not norm:
            return
        bounds = polys_bounds(norm)
        item = (norm, bounds)
        self.polys.append(item)
        c = self.cell
        gx0, gy0 = int(bounds[0] // c), int(bounds[1] // c)
        gx1, gy1 = int(bounds[2] // c), int(bounds[3] // c)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                self.buckets[(gx, gy)].append(item)

    def covers(self, x: float, y: float) -> bool:
        c = self.cell
        items = self.buckets.get((int(x // c), int(y // c)))
        if not items:
            return False
        for norm, (minx, miny, maxx, maxy) in items:
            if minx <= x <= maxx and miny <= y <= maxy and covers_norm(norm, x, y):
                return True
        return False

    def iter_polys(self):
        """Yield (norm, bounds) for each added polygon exactly once (insertion order)."""
        return iter(self.polys)

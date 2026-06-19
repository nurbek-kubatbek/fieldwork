"""Unit check for generate_masked_tiles — validation step 1 of the masking plan.

Pure stdlib (matches the darek package's no-deps rule). Run directly:

    python3 cadastral/tests/test_masked_tiles.py

Asserts the three properties the masked scan relies on:
  1. every yielded tile's CENTER is inside the mask (never scans outside it),
  2. tiles are globally snapped + deduped (overlapping mask polygons -> one tile),
  3. order is deterministic (so resume-bitset indices are stable),
plus a sanity count, and a check against a REAL kvartal polygon if scraped data exists.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek.geometry import CoverIndex, covers_norm, normalize_polys
from darek.tiles import generate_masked_tiles

TILE = 300  # window size (irrelevant to coverage; only sets the bbox half-width)


def _square(minx, miny, maxx, maxy) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]],
    }


def _centers(tiles):
    """Tile 'xmin,ymin,xmax,ymax' -> (cx, cy) center."""
    out = []
    for t in tiles:
        xmin, ymin, xmax, ymax = (int(v) for v in t.split(","))
        out.append(((xmin + xmax) // 2, (ymin + ymax) // 2))
    return out


def test_single_square_count_and_containment():
    # Off-grid bounds (5..995) so no center lands exactly on an edge (ray-cast there
    # is ambiguous). step=100 -> kx in ceil(5/100)=1 .. floor(995/100)=9 -> 9 values.
    mask = CoverIndex()
    mask.add(_square(5, 5, 995, 995))
    tiles = list(generate_masked_tiles(mask, tile_size=TILE, step=100))

    assert len(tiles) == 81, f"expected 9x9=81 interior tiles, got {len(tiles)}"
    for cx, cy in _centers(tiles):
        assert 5 < cx < 995 and 5 < cy < 995, f"center ({cx},{cy}) outside the square"
        assert cx % 100 == 0 and cy % 100 == 0, "center not on the global step grid"
    # window half-width applied correctly
    xmin, ymin, xmax, ymax = (int(v) for v in tiles[0].split(","))
    assert xmax - xmin == TILE and ymax - ymin == TILE, "window size != tile_size"
    print(f"  ok: single square -> {len(tiles)} tiles, all centers inside & on grid")


def test_overlap_dedup_and_determinism():
    # Two overlapping squares; their bbox grids share the (300..600)x(300..600) region.
    mask = CoverIndex()
    mask.add(_square(5, 5, 605, 605))
    mask.add(_square(305, 305, 905, 905))
    tiles = list(generate_masked_tiles(mask, tile_size=TILE, step=100))

    assert len(tiles) == len(set(tiles)), "duplicate tiles emitted (global snap/dedup broken)"
    # determinism: identical sequence across runs
    again = list(generate_masked_tiles(mask, tile_size=TILE, step=100))
    assert tiles == again, "tile order not deterministic across runs"
    # exact union arithmetic: each 600m square -> 6x6=36 tiles, overlap 3x3=9, so 36+36-9=63.
    assert len(tiles) == 63, f"expected union 36+36-9=63, got {len(tiles)}"
    print(f"  ok: overlap -> {len(tiles)} unique tiles, deduped & deterministic")


def test_against_real_kvartal():
    data = Path(__file__).resolve().parents[2] / "data" / "cadastral_oktyabrsky" / "kvartals.jsonl"
    if not data.exists():
        print(f"  skip: real-kvartal check (no {data})")
        return
    with data.open(encoding="utf-8") as fh:
        feat = json.loads(fh.readline())
    geom = feat.get("geometry")
    norm = normalize_polys(geom)
    assert norm, "first kvartal has no polygon geometry"

    mask = CoverIndex()
    mask.add(geom)
    tiles = list(generate_masked_tiles(mask, tile_size=TILE, step=100))

    assert tiles, "real kvartal produced zero tiles"
    assert len(tiles) == len(set(tiles)), "duplicate tiles on a real kvartal"
    for cx, cy in _centers(tiles):
        assert covers_norm(norm, cx, cy), f"center ({cx},{cy}) not actually inside the kvartal"
    print(f"  ok: real kvartal '{feat.get('properties', {}).get('kvartalcod')}' -> "
          f"{len(tiles)} tiles, every center verified inside")


if __name__ == "__main__":
    print("generate_masked_tiles checks:")
    test_single_square_count_and_containment()
    test_overlap_dedup_and_determinism()
    test_against_real_kvartal()
    print("ALL PASSED")

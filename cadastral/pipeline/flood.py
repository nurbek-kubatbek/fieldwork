"""
Flood-fill kvartal discovery — Tier-2 of the masked country scan.

The seed (pipeline/seed.py -> settlements.jsonl) is only a GUESS at where
kvartals are: square buffers around OSM place points. It misses (a) the edges
of towns that sprawl past their buffer and (b) settlements OSM has no node for.
This driver turns that guess into the COMPLETE kvartal list by spreading
outward from kvartals it actually finds — the paint-bucket idea:

    round 0:  scan inside the SEED buffers          -> kvartals K0
    round 1:  buffer K0 outward, scan the new RING  -> new kvartals K1
    round 2:  buffer K1, scan their ring            -> new kvartals K2
    ...
    stop:     a round discovers ZERO new kvartals

Real kvartals are surveyed blocks that TOUCH their neighbours, so buffering a
found kvartal by ~300m is guaranteed to reach the next one over — the fill
can't skip a gap as long as blocks are contiguous. It follows a city's true
shape and stops dead at the mountain edge (past the last kvartal nothing is
returned, so nothing new to expand into). That's what makes coverage complete
rather than just "most", without ever grid-scanning empty mountain.

Honest caveat: a settlement that is BOTH absent from OSM and not contiguous
with any found kvartal can't be reached by spreading. Those are rare; catch
them later with a coarse sweep of KYRGYZSTAN_BBOX if you need true 100%.

HOW IT WORKS (mechanics)
------------------------
Each round is an independent darek.scrape() of the KVARTAL layer into
its own `round_N/` subdir (separate dir because scrape() truncates kvartals.jsonl
on a fresh pass — rounds must not share an output dir). The driver then:
  - reads round_N/kvartals.jsonl, keeps only kvartalcods not seen before,
  - appends those NEW features to the master `kvartals.jsonl`,
  - builds the next round's frontier mask = each NEW kvartal's bounding box
    expanded by --buffer metres (a precise polygon buffer needs a geometry lib;
    the bbox-buffer over-covers a little, which only adds cheap empty-return
    tiles and helps catch near-detached neighbours),
  - stops when a round adds nothing.
Expanding only the round's NEW kvartals (not all of them) keeps each round to a
thin frontier ring instead of re-scanning the whole accumulated interior.

Resume: scrape() resumes each round from its own on-disk bitset. The driver
adds round-level resume via `.flood_state.json` (which rounds finished, and the
codes each one discovered). Re-running after any interruption continues where it
stopped; the master kvartals.jsonl is rebuilt from disk, so dedup survives a
crash.

HOW TO RUN
----------
    # 1. build the seed first (one-off):
    python3 cadastral/pipeline/seed.py

    # 2. flood-fill from it (the long discovery run):
    python3 cadastral/pipeline/flood.py \
        --seed data/seed/settlements.jsonl \
        --out  data/kg_discovery \
        --workers 16 --rate 30

    # result: data/kg_discovery/kvartals.jsonl  (the authoritative, mountain-free
    # mask). Feed it to the final full-resolution parcel/building scan:
    python3 cadastral/pipeline/scrape.py --layers "Участки ЕНИ,Здания ЕНИ,Улицы" \
        --mask data/kg_discovery/kvartals.jsonl --output-dir data/kg --step 20 ...
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek import scrape
from darek.config import DEDUP_KEY_BY_LAYER, KVARTAL_LAYER, KYRGYZSTAN_BBOX
from darek.geometry import normalize_polys, polys_bounds

# kvartalcod is the dedup key for the kvartal layer; pull it from the config so
# the two never drift apart.
KVARTAL_KEY = DEDUP_KEY_BY_LAYER[KVARTAL_LAYER[0]]

# How far (m) to grow a found kvartal when building the next frontier. Kvartals
# run ~326m+ wide (see investigation §); 300m reliably reaches the adjacent
# block while keeping the ring thin. Must stay >= the discovery STEP or the
# frontier ring could fall between sample points.
DEFAULT_BUFFER = 300

# Coarse step for discovery — kvartals are large polygons, so we only need a
# sample inside each one, not the dense 20m parcel grid. 250m < the ~326m min
# kvartal width, so every kvartal gets at least one hit.
DEFAULT_STEP = 250

# Safety bound so a runaway fill can't loop forever; raise via --max-rounds.
DEFAULT_MAX_ROUNDS = 40

# Effectively uncapped per-round tile budget (discovery is mask-bounded, not
# bbox-bounded, so the mask already limits the work).
UNCAPPED = 100_000_000


def _code_of(feat: dict):
    c = feat.get("properties", {}).get(KVARTAL_KEY)
    return c.strip() if isinstance(c, str) else c


def _iter_features(path: Path):
    """Yield (code, raw_line, feature) for each JSONL line; skip blanks/garbage."""
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                feat = json.loads(s)
            except json.JSONDecodeError:
                continue
            yield _code_of(feat), line if line.endswith("\n") else line + "\n", feat


def _frontier_feature(geom: dict | None, buffer: float) -> dict | None:
    """A found kvartal -> its bbox expanded by `buffer`, as a mask Feature."""
    norm = normalize_polys(geom)
    if not norm:
        return None
    minx, miny, maxx, maxy = polys_bounds(norm)
    minx -= buffer; miny -= buffer; maxx += buffer; maxy += buffer
    return {
        "type": "Feature",
        "properties": {},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[
                [minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny],
            ]],
        },
    }


def _write_frontier(features: list[dict], out_path: Path, buffer: float) -> int:
    n = 0
    with out_path.open("w", encoding="utf-8") as fh:
        for feat in features:
            ff = _frontier_feature(feat.get("geometry"), buffer)
            if ff:
                fh.write(json.dumps(ff, ensure_ascii=False) + "\n")
                n += 1
    return n


def flood(out_dir: Path, seed_mask: Path, step: int, buffer: float,
          max_rounds: int, max_tiles: int, scrape_kwargs: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    master = out_dir / "kvartals.jsonl"
    state_path = out_dir / ".flood_state.json"

    # Rebuild the known-kvartal set from whatever's already on disk so a resumed
    # run never re-appends or re-expands a kvartal it found before.
    known: dict[str, dict] = {}
    for code, _line, feat in _iter_features(master):
        if code:
            known[code] = feat

    state = {"rounds": [], "done": False}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("done"):
        print(f"flood: already converged ({len(known):,} kvartals in {master}). "
              f"Delete {state_path.name} to force more rounds.")
        return

    completed = len(state["rounds"])
    if completed == 0:
        source_features: list[dict] | None = None  # round 0 expands the seed
    else:
        last_new = state["rounds"][-1]["new_codes"]
        source_features = [known[c] for c in last_new if c in known]
        print(f"flood: resuming at round {completed} "
              f"({len(known):,} known, expanding {len(source_features):,} from last round)")

    for rnd in range(completed, max_rounds):
        round_dir = out_dir / f"round_{rnd}"
        if rnd == 0:
            if not seed_mask.exists():
                raise SystemExit(f"--seed file not found: {seed_mask}")
            mask_path = seed_mask
            print(f"\n=== round 0: scanning seed {seed_mask.name} ===")
        else:
            if not source_features:
                print("flood: no kvartals to expand — stopping.")
                break
            mask_path = out_dir / f".frontier_r{rnd}.jsonl"
            nfront = _write_frontier(source_features, mask_path, buffer)
            print(f"\n=== round {rnd}: frontier of {nfront:,} buffers "
                  f"(from {len(source_features):,} new kvartals, +{buffer:.0f}m) ===")

        scrape(
            KVARTAL_LAYER, KYRGYZSTAN_BBOX, round_dir, max_tiles, step,
            pass_name="kvartals", mask_path=mask_path, **scrape_kwargs,
        )

        # Diff this round's kvartals against everything known, append the new
        # ones to the master file, and stage them as the next frontier source.
        new_features: list[dict] = []
        new_codes: list[str] = []
        with master.open("a", encoding="utf-8") as mfh:
            for code, line, feat in _iter_features(round_dir / "kvartals.jsonl"):
                if code and code not in known:
                    known[code] = feat
                    new_features.append(feat)
                    new_codes.append(code)
                    mfh.write(line)

        print(f"round {rnd}: +{len(new_codes):,} new kvartals "
              f"(total {len(known):,}) -> {master}")

        state["rounds"].append({"round": rnd, "new": len(new_codes),
                                "known": len(known), "new_codes": new_codes})
        if not new_codes:
            state["done"] = True
            state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            print(f"\nflood: CONVERGED — round {rnd} found nothing new. "
                  f"{len(known):,} kvartals total.")
            break
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        source_features = new_features
    else:
        print(f"\nflood: hit --max-rounds={max_rounds} before converging "
              f"({len(known):,} kvartals so far). Re-run to continue.")

    print(f"\nflood: master mask -> {master} ({len(known):,} kvartals)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=Path, required=True,
                    help="seed mask JSONL from pipeline/seed.py (round-0 mask)")
    ap.add_argument("--out", type=Path, required=True,
                    help="output dir; master kvartals.jsonl + per-round subdirs land here")
    ap.add_argument("--step", type=int, default=DEFAULT_STEP,
                    help=f"discovery grid step in m (default {DEFAULT_STEP})")
    ap.add_argument("--buffer", type=float, default=DEFAULT_BUFFER,
                    help=f"frontier growth per round in m (default {DEFAULT_BUFFER})")
    ap.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                    help=f"safety cap on rounds (default {DEFAULT_MAX_ROUNDS})")
    ap.add_argument("--max-tiles", type=int, default=UNCAPPED,
                    help="per-round tile cap (default effectively uncapped)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rate", type=float, default=5.0, help="global req/s ceiling")
    ap.add_argument("--no-skip-covered", action="store_true",
                    help="disable skipping tiles already inside a known kvartal "
                         "(skip-covered is ON by default — big win for large kvartal polygons)")
    ap.add_argument("--fresh", action="store_true",
                    help="ignore existing checkpoints in each round dir")
    args = ap.parse_args()

    scrape_kwargs = {
        "workers": args.workers,
        "rate": args.rate,
        "resume": not args.fresh,
        "skip_covered": not args.no_skip_covered,
    }
    flood(args.out, args.seed, args.step, args.buffer,
          args.max_rounds, args.max_tiles, scrape_kwargs)


if __name__ == "__main__":
    main()

"""
Multi-layer grid-scan scraper for darek.kg — CLI entry point.

>>> Full runbook (digit-split + --cv-mask workflow, resume, whole-country loop):
>>> cadastral/docs/RUNBOOK.md

Defaults to a small bbox and a low --max-tiles so a first run finishes in
seconds. Scaling up to a whole city/country is a deliberate, explicit choice
(see HOW TO RUN below) — raise --workers/--rate gradually and watch for
timeouts/429s, this is hitting a real government server.

HOW TO RUN
----------
  python3 cadastral/pipeline/scrape.py
      Default = TWO-TIER scan: a fine pass (20m step) over the small layers
      (parcels + buildings + streets) and a separate coarse pass (300m step)
      over kvartals, both into data/cadastral/. The split is deliberate —
      only the small layers need dense sampling; kvartals are large polygons
      the old coarse grid already covered (see FINE_LAYERS / KVARTAL_LAYER).

  python3 cadastral/pipeline/scrape.py --layers "Участки ЕНИ,Улицы"
      Explicit --layers forces a SINGLE combined pass at --step over exactly
      those layers (bypasses the two-tier default). Use this to re-scan just
      the layers you want; e.g. drop "Квартал (насел. пункт)" to leave an
      already-good kvartals.jsonl untouched.

  python3 cadastral/pipeline/scrape.py --district "Октябрьский" --max-tiles 2000000 \
          --workers 12 --rate 10
      Two-tier district scan, 12 concurrent workers capped at 10 req/s total.
      Window stays 300m (scale); the 20m fine STEP is what gives real
      parcel/building coverage. Large: fine requests ≈ bbox_area / step².
      Raise --step (e.g. 25-30) to thin it. If it dies, re-run the SAME
      command — it resumes from the on-disk checkpoint automatically.

  python3 cadastral/pipeline/scrape.py --fresh ...
      Ignore/overwrite any existing checkpoint and start the pass from zero
      (truncates the JSONL). Needed if you change --bbox/--step/--layers for
      the same --output-dir.

  MASKED COUNTRY WORKFLOW (skip the mountains — scan only settled/surveyed land):
    # Tier 1 — discover kvartals: coarse pass masked to settlement buffers
    python3 cadastral/pipeline/scrape.py --layers "Квартал (насел. пункт)" --step 250 \
        --mask data/kg/settlements.jsonl --output-dir data/kg --max-tiles 100000000
    # Tier 2 — dense parcel/building harvest masked to the discovered kvartal union
    python3 cadastral/pipeline/scrape.py --layers "Участки ЕНИ,Здания ЕНИ,Улицы" --step 20 \
        --mask data/kg/kvartals.jsonl --output-dir data/kg --max-tiles 100000000 \
        --workers 12 --rate 40
      --mask makes the scan visit only grid points INSIDE the mask polygons, so a
      country-sized run costs the masked area, not the bounding rectangle. --bbox is
      ignored when --mask is set. Resume refuses if the mask file changed — use --fresh.
      (cadastral/pipeline/seed.py builds settlements.jsonl; flood.py builds kvartals.jsonl.)

  CV-GUIDED MASK (--cv-mask) — skip the empty rural land INSIDE the kvartals too:
    python3 cadastral/pipeline/scrape.py --layers "Участки ЕНИ,Здания ЕНИ,Улицы" --step 20 \
        --mask data/kg_splits/digit_2/kvartals.jsonl --cv-mask --skip-covered \
        --output-dir data/kg_parcels/digit_2 --workers 16 --rate 40 --probe-rate 12
      A plain --mask still grid-samples every 20m point inside a kvartal — fatal for the
      rural oblasts, where one kvartal can enclose ~1,800 km² of empty farmland (region 2 ≈
      104M blind requests, ~27 days). --cv-mask instead GetMap-renders each kvartal and
      queries ONLY where parcels/streets actually draw, skipping blank land. Lossless
      (validated per-parcel: 0% loss incl. a 140km kvartal), 2–200x fewer requests
      depending on how rural the kvartal is. Pair with --skip-covered. See darek/probe.py.

Resume: every pass checkpoints completed tiles to .{pass}.progress (a compact
bitset) + .{pass}.meta.json in --output-dir. Re-running the same command picks
up where it left off. Resume refuses if bbox/step/layers/mask changed — use --fresh.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # find the darek package

from darek import scrape
from darek.config import (
    DEFAULT_BBOX,
    DISTRICT_BBOXES,
    FINE_LAYERS,
    KVARTAL_LAYER,
    KVARTAL_STEP,
    STEP,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-layer grid-scan scraper for darek.kg.")
    parser.add_argument(
        "--layers",
        default=None,
        help="comma-separated WMS layer names; if omitted, runs the two-tier default scan",
    )
    parser.add_argument(
        "--bbox",
        default=",".join(str(v) for v in DEFAULT_BBOX),
        help="xmin,ymin,xmax,ymax in EPSG:3857",
    )
    parser.add_argument(
        "--district",
        choices=sorted(DISTRICT_BBOXES),
        help="named district bbox from DISTRICT_BBOXES, overrides --bbox",
    )
    parser.add_argument("--max-tiles", type=int, default=50, help="safety cap on tiles scanned")
    parser.add_argument(
        "--step",
        type=int,
        default=STEP,
        help="fine-pass grid spacing in metres (coverage knob; lower = more complete, quadratically slower)",
    )
    parser.add_argument(
        "--kvartal-step",
        type=int,
        default=KVARTAL_STEP,
        help="coarse-pass grid spacing for kvartals (two-tier default only)",
    )
    parser.add_argument("--workers", type=int, default=8, help="concurrent in-flight requests")
    parser.add_argument("--rate", type=float, default=5.0, help="global request/sec ceiling across all workers")
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="ignore any checkpoint and restart from zero (truncates the JSONL)",
    )
    parser.add_argument(
        "--skip-covered",
        action="store_true",
        help="skip a request when its center is already inside a known polygon of "
        "every polygon layer in the pass (all-layers rule; never misses nested features)",
    )
    parser.add_argument(
        "--mask",
        default=None,
        help="path to a polygon JSONL (e.g. kvartals.jsonl / settlements.jsonl); when set, "
        "scan only grid points inside those polygons and IGNORE --bbox/--district for tile "
        "generation. Intended for explicit --layers passes (the country workflow).",
    )
    parser.add_argument(
        "--cv-mask",
        action="store_true",
        help="CV-guided tiles: GetMap-probe each --mask kvartal and query ONLY where parcels/"
        "streets actually render, skipping empty rural land (lossless; needs --mask). Pair "
        "with --skip-covered. Big win on the rural oblasts (digit_2/3/.. splits).",
    )
    parser.add_argument(
        "--cv-per-parcel",
        action="store_true",
        help="with --cv-mask: collapse each enclosed parcel to ONE centroid query instead of "
        "keeping its boundary points (big extra cut in dense blocks). Falls back to the line "
        "mask wherever a parcel isn't cleanly enclosed, so it never captures fewer parcels.",
    )
    parser.add_argument("--probe-mpp", type=float, default=5.0,
                        help="CV probe image resolution in m/px (<5.6 so parcels render)")
    parser.add_argument("--probe-dilate", type=float, default=25.0,
                        help="CV probe: grow drawn linework by this many metres (>= step/2)")
    parser.add_argument("--probe-rate", type=float, default=10.0,
                        help="CV probe: global GetMap requests/sec ceiling")
    parser.add_argument(
        "--output-dir",
        default=str(DATA_DIR / "cadastral"),
        help="directory for the per-layer JSONL files",
    )
    args = parser.parse_args()

    if args.cv_mask and args.mask is None:
        raise SystemExit("--cv-mask needs --mask (the kvartal polygons to probe)")
    if args.cv_per_parcel and not args.cv_mask:
        raise SystemExit("--cv-per-parcel only applies with --cv-mask")
    if args.cv_mask and not args.skip_covered:
        print("note: --cv-mask works best with --skip-covered (dedups the boundary hits "
              "that capture big parcels). Add it unless you have a reason not to.")

    bbox_values = DISTRICT_BBOXES[args.district] if args.district else tuple(int(v) for v in args.bbox.split(","))
    output_dir = Path(args.output_dir)
    mask_path = Path(args.mask) if args.mask else None
    if mask_path is not None and not mask_path.exists():
        raise SystemExit(f"--mask file not found: {mask_path}")
    common = dict(
        workers=args.workers,
        rate=args.rate,
        resume=not args.fresh,
        skip_covered=args.skip_covered,
        mask_path=mask_path,
        cv_mask=args.cv_mask,
        cv_per_parcel=args.cv_per_parcel,
        probe_mpp=args.probe_mpp,
        probe_dilate_m=args.probe_dilate,
        probe_rate=args.probe_rate,
    )

    if args.layers is not None:
        # Explicit override: one combined pass over exactly the named layers.
        layers_values = tuple(args.layers.split(","))
        print(f"== Custom pass: {', '.join(layers_values)} ==")
        if mask_path is not None:
            print(f"   mask:       {mask_path}")
        print(f"   output-dir: {output_dir}")
        print(f"   step:       {args.step}m  workers: {args.workers}  rate: {args.rate} req/s")
        scrape(layers_values, bbox_values, output_dir, args.max_tiles, args.step, pass_name="custom", **common)
    else:
        # Two-tier default: dense pass for the small layers, coarse pass for kvartals.
        print("== Fine pass (small layers) ==")
        scrape(FINE_LAYERS, bbox_values, output_dir, args.max_tiles, args.step, pass_name="fine", **common)
        print("\n== Coarse pass (kvartals) ==")
        scrape(KVARTAL_LAYER, bbox_values, output_dir, args.max_tiles, args.kvartal_step, pass_name="kvartals", **common)


if __name__ == "__main__":
    main()

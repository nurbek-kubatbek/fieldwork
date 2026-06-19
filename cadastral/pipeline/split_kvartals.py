"""
Split kvartals.jsonl by the first character of kvartalcod.

Reads the master kvartals file (data/kg_discovery/kvartals.jsonl by default)
and writes one subset file per first-digit group into
data/kg_splits/digit_{X}/kvartals.jsonl — so each group can be given to
scrape.py as an independent --mask, enabling parallel or sequential scans by
region code.

The source file is NEVER modified.

HOW TO RUN
----------
    # split the master file:
    python3 cadastral/pipeline/split_kvartals.py

    # then scan each split (run in separate terminals, or sequentially):
    python3 cadastral/pipeline/scrape.py \\
        --layers "Участки ЕНИ,Здания ЕНИ,Улицы" \\
        --mask data/kg_splits/digit_7/kvartals.jsonl \\
        --output-dir data/kg_parcels/digit_7 \\
        --step 20 --workers 16 --rate 30 --skip-covered

    # custom source:
    python3 cadastral/pipeline/split_kvartals.py \\
        --input data/kg_discovery/kvartals.jsonl \\
        --out-dir data/my_splits
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_INPUT = DATA_DIR / "kg_discovery" / "kvartals.jsonl"
DEFAULT_OUT_DIR = DATA_DIR / "kg_splits"


def _first_digit(kvartalcod: str) -> str:
    """Return first digit of kvartalcod (strips leading whitespace first)."""
    stripped = kvartalcod.strip()
    if not stripped:
        return "unknown"
    ch = stripped[0]
    if ch.isdigit():
        return ch
    return f"other_{ch}"


def split(input_path: Path, out_dir: Path) -> dict[str, int]:
    """Read input_path, write per-digit subsets under out_dir.

    Returns {digit: count} summary.
    """
    buckets: dict[str, list] = defaultdict(list)

    print(f"reading  {input_path}")
    total = 0
    with input_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                feat = json.loads(line)
            except json.JSONDecodeError:
                continue
            kc = feat.get("properties", {}).get("kvartalcod", "")
            key = _first_digit(kc)
            buckets[key].append(line)
            total += 1

    print(f"total    {total:,} kvartals  →  {len(buckets)} groups")

    counts: dict[str, int] = {}
    for key in sorted(buckets):
        lines = buckets[key]
        dest = out_dir / f"digit_{key}" / "kvartals.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8") as fh:
            for ln in lines:
                fh.write(ln + "\n")
        counts[key] = len(lines)
        print(f"  digit_{key}: {len(lines):,} kvartals  →  {dest}")

    return counts


def print_scan_commands(out_dir: Path, counts: dict[str, int]) -> None:
    print("\n--- scrape commands (one per split) ---")
    for key in sorted(counts):
        mask = out_dir / f"digit_{key}" / "kvartals.jsonl"
        out = out_dir.parent / "kg_parcels" / f"digit_{key}"
        cmd = (
            f"python3 cadastral/pipeline/scrape.py \\\n"
            f"    --layers \"Участки ЕНИ,Здания ЕНИ,Улицы\" \\\n"
            f"    --mask {mask} \\\n"
            f"    --output-dir {out} \\\n"
            f"    --step 20 --workers 16 --rate 30 --skip-covered"
        )
        print(f"\n# digit_{key}  ({counts[key]:,} kvartals)")
        print(cmd)
    print()


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT,
        help=f"master kvartals JSONL to split (default: {DEFAULT_INPUT})",
    )
    ap.add_argument(
        "--out-dir", type=Path, default=DEFAULT_OUT_DIR,
        help=f"directory to write digit_N/ subsets into (default: {DEFAULT_OUT_DIR})",
    )
    ap.add_argument(
        "--no-commands", action="store_true",
        help="suppress the printed scrape commands",
    )
    args = ap.parse_args()

    if not args.input.exists():
        sys.exit(f"input not found: {args.input}")

    counts = split(args.input, args.out_dir)

    if not args.no_commands:
        print_scan_commands(args.out_dir, counts)


if __name__ == "__main__":
    main()
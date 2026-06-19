"""
Checks scraped data quality:
  - JSONL records: required fields, empty/null values
  - Screenshot paths: whether the referenced image exists locally (by filename match)
  - Image files: size sanity (empty / suspiciously tiny)
"""

import json
import os
import collections

DATA_ROOT  = "data/scraped-data"
IMG_ROOTS  = [
    "data/scraped-images/20260518-newer",
    "data/scraped-images/20260519",
]

REQUIRED_FIELDS = ["title", "description", "price_usd", "price_som", "url", "screenshot_path"]


def collect_local_images(img_root: str) -> set[str]:
    names = set()
    for dirpath, _, files in os.walk(img_root):
        for f in files:
            names.add(f)
    return names


def check_images(img_root: str) -> dict:
    stats: dict[str, dict] = {}
    for dirpath, _, files in os.walk(img_root):
        for fname in files:
            fpath = os.path.join(dirpath, fname)
            source = os.path.relpath(dirpath, img_root).split(os.sep)[0]
            s = stats.setdefault(source, {"total": 0, "empty": 0, "tiny": 0, "valid": 0})
            s["total"] += 1
            size = os.path.getsize(fpath)
            if size == 0:
                s["empty"] += 1
            elif size < 1024:
                s["tiny"] += 1
            else:
                s["valid"] += 1
    return stats


def check_jsonl(path: str, local_images: set[str]) -> dict:
    total = 0
    corrupt = 0
    empty_fields: dict[str, int] = collections.defaultdict(int)
    img_found = 0
    img_missing = 0

    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            total += 1
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                corrupt += 1
                continue

            for field in REQUIRED_FIELDS:
                val = rec.get(field)
                if val is None or val == "" or val == []:
                    empty_fields[field] += 1

            sp = rec.get("screenshot_path")
            if sp:
                fname = sp.split("/")[-1]
                if fname in local_images:
                    img_found += 1
                else:
                    img_missing += 1

    return {
        "total": total,
        "corrupt": corrupt,
        "empty_fields": dict(empty_fields),
        "img_found": img_found,
        "img_missing": img_missing,
    }


def print_separator(char="=", width=62):
    print(char * width)


def main():
    # repo root (one level up from listings/), where data/ lives
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_root  = os.path.join(base, DATA_ROOT)
    img_roots  = [os.path.join(base, r) for r in IMG_ROOTS]

    print_separator()
    print("SCRAPER CONTENT CHECK")
    print_separator()

    # --- Images on disk ---
    print("\n[1] IMAGE FILES ON DISK")
    print_separator("-")
    total_imgs = 0
    for img_root in img_roots:
        folder = os.path.basename(img_root)
        img_stats = check_images(img_root)
        folder_total = sum(s["total"] for s in img_stats.values())
        total_imgs += folder_total
        print(f"  [{folder}]")
        for source, s in sorted(img_stats.items()):
            issues = []
            if s["empty"]: issues.append(f"{s['empty']} empty")
            if s["tiny"]:  issues.append(f"{s['tiny']} tiny(<1KB)")
            status = "OK" if not issues else "WARN: " + ", ".join(issues)
            print(f"    {source:12s}  {s['total']:5d} files  [{status}]")
        print(f"    {'subtotal':12s}  {folder_total:5d} files")
    print(f"  {'TOTAL':14s}  {total_imgs:5d} files")

    # --- JSONL records ---
    print("\n[2] JSONL RECORDS")
    print_separator("-")

    local_images: set[str] = set()
    for img_root in img_roots:
        local_images |= collect_local_images(img_root)

    grand_total = 0
    grand_found = 0
    grand_missing = 0

    for dirpath, _, files in sorted(os.walk(data_root)):
        for fname in sorted(files):
            if not fname.endswith(".jsonl"):
                continue
            fpath = os.path.join(dirpath, fname)
            rel   = os.path.relpath(fpath, data_root)
            r     = check_jsonl(fpath, local_images)

            grand_total   += r["total"]
            grand_found   += r["img_found"]
            grand_missing += r["img_missing"]

            img_pct = r["img_found"] / r["total"] * 100 if r["total"] else 0
            print(f"\n  {rel}")
            print(f"    Records  : {r['total']}")
            print(f"    Corrupt  : {r['corrupt']}")
            print(f"    Image match: {r['img_found']}/{r['total']} ({img_pct:.1f}%)  missing={r['img_missing']}")

            if r["empty_fields"]:
                print("    Empty/null fields:")
                for field, cnt in sorted(r["empty_fields"].items()):
                    pct = cnt / r["total"] * 100
                    flag = " <-- ALL MISSING" if cnt == r["total"] else ""
                    print(f"      {field:20s}: {cnt:4d} ({pct:.1f}%){flag}")
            else:
                print("    Empty/null fields: none")

    # --- Summary ---
    print()
    print_separator()
    print("SUMMARY")
    print_separator("-")
    print(f"  Total records       : {grand_total}")
    print(f"  Total local images  : {total_imgs}")
    img_coverage = grand_found / grand_total * 100 if grand_total else 0
    print(f"  Image coverage      : {grand_found}/{grand_total} ({img_coverage:.1f}%)")
    print(f"  Images not found    : {grand_missing}")
    print()


if __name__ == "__main__":
    main()
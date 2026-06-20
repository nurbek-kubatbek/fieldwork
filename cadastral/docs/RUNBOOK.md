# Cadastral scrape — runbook

How to harvest parcels / buildings / streets (`Участки ЕНИ`, `Здания ЕНИ`, `Улицы`)
from darek.kg for a region or all of Kyrgyzstan.

All commands run from the repo root inside the poetry env (`poetry install` once, then
`poetry shell` — or prefix with `poetry run`). Output JSONL lands in `data/` (git-ignored).

---

## TL;DR — scrape one digit split (e.g. region 2), the fast way

```bash
python3 cadastral/pipeline/scrape.py \
    --layers "Участки ЕНИ,Здания ЕНИ,Улицы" \
    --mask data/kg_splits/digit_2/kvartals.jsonl \
    --cv-mask --skip-covered \
    --output-dir data/kg_parcels/digit_2 \
    --step 20 --workers 16 --rate 40 --probe-rate 12
```

- `--cv-mask` is the key flag — see [Why --cv-mask](#why---cv-mask). Always pair with `--skip-covered`.
- Re-run the **exact same command** to resume after any interruption (Ctrl-C, crash, network).
- Watch it live in a second terminal: `python3 cadastral/viz/live_map.py --watch data/kg_parcels/digit_2`

---

## The data model: kvartals → splits → parcels

A **kvartal** is a surveyed block polygon; its `kvartalcod` (e.g. `2-05-04-0005`) starts with the
**region digit** (1 = Bishkek, 2–8 = the oblasts). The country workflow:

1. **seed** — square buffers around OSM settlements → `data/seed/settlements.jsonl`
2. **flood** — flood-fill outward from found kvartals → `data/kg_discovery/kvartals.jsonl` (the
   authoritative, mountain-free kvartal set)
3. **split** — break that master file into per-region files → `data/kg_splits/digit_{N}/kvartals.jsonl`
4. **scrape** — for each split, harvest parcels/buildings/streets inside its kvartals

Steps 1–3 are already done; their output is committed under `data/kg_discovery` / `data/kg_splits`.
You normally start at step 4. To rebuild from scratch:

```bash
python3 cadastral/pipeline/seed.py                                   # 1. settlements.jsonl
python3 cadastral/pipeline/flood.py --seed data/seed/settlements.jsonl \
    --out data/kg_discovery --workers 16 --rate 30                   # 2. kvartals.jsonl
python3 cadastral/pipeline/split_kvartals.py                         # 3. digit_{N}/ splits
```

`split_kvartals.py` also prints a ready-to-run scrape command per split.

---

## Why --cv-mask

A plain `--mask` grid-samples **every 20m point** inside a kvartal. That is fine for Bishkek
(small dense blocks) but catastrophic for the rural oblasts: one region-2/7 kvartal can enclose
~1,800 km² of mostly-empty farmland, so a 20m grid is millions of requests, ~99% hitting nothing.
digit_2 blind ≈ **104M requests ≈ 27 days** at the server's ~44 req/s ceiling.

`--cv-mask` instead asks the server to **render** each kvartal (WMS `GetMap`), then queries only
where parcels/streets actually draw — skipping blank land. Validated lossless (0% parcel loss,
measured per distinct parcel) across a dense block, a partial-rural kvartal, and the 140km giant.
Typical effect: ~1× on dense city blocks (nothing to skip) up to ~200× on rural kvartals.

It needs `--mask` (the kvartals to probe) and works best with `--skip-covered`.

---

## Flags that matter

| flag | what it does |
|---|---|
| `--layers "Участки ЕНИ,Здания ЕНИ,Улицы"` | the three harvest layers, one combined request per point |
| `--mask <kvartals.jsonl>` | scan only inside these polygons; ignores `--bbox` |
| `--cv-mask` | GetMap-probe each kvartal, query only where features render (the big win) |
| `--skip-covered` | skip a point already inside known polygons of every polygon layer (runtime dedup) |
| `--step 20` | sampling spacing in metres (coverage knob; lower = denser = quadratically slower) |
| `--workers 16` | concurrent in-flight requests |
| `--rate 40` | global requests/sec ceiling (server tops out ~44; be polite) |
| `--probe-rate 12` | GetMap requests/sec ceiling during the CV probe phase |
| `--fresh` | ignore checkpoint, restart the pass from zero (needed if you change bbox/step/layers/mask) |
| `--output-dir <dir>` | where the per-layer JSONL is written |

Do **not** use `--cv-per-parcel`: it collapses each parcel to one centroid query but loses ~14% of
parcels in dense blocks (touching parcels merge in the render). It is experimental and off by default.

---

## How resume works

Every pass checkpoints to `--output-dir`:
- `.custom.progress` — a 1-bit-per-tile bitset of completed tiles
- `.custom.meta.json` — pass identity (bbox, step, layers, mask + CV params); resume refuses if these changed
- `.custom.tiles` — the CV-probe result, cached so a resume never re-probes via GetMap

Re-running the same command picks up exactly where it stopped. Change `--step`/`--mask`/`--layers`
for the same `--output-dir` → pass `--fresh` (truncates output and restarts).

---

## Running all of Kyrgyzstan

Scrape each split independently (separate `--output-dir`), in separate terminals or sequentially.
digit_1 (Bishkek) is dense — small CV reduction but fast; digit_2–8 are rural — large reduction.

```bash
for d in 1 2 3 4 5 6 7 8; do
  python3 cadastral/pipeline/scrape.py \
      --layers "Участки ЕНИ,Здания ЕНИ,Улицы" \
      --mask "data/kg_splits/digit_${d}/kvartals.jsonl" \
      --cv-mask --skip-covered \
      --output-dir "data/kg_parcels/digit_${d}" \
      --step 20 --workers 16 --rate 40 --probe-rate 12
done
```

The CV probe runs first (a few thousand GetMap requests per split, then cached), prints the reduced
tile count, then the real harvest begins. To get a precise ETA before committing, run once and read
the printed `tiles: total=…` line — runtime ≈ total ÷ rate.

---

## Known data caveat

Rural/agricultural parcels often have `Код ЕНИ = null` but are real parcels. Dedup falls back to the
feature `id` so they are kept (see `darek.config.dedup_ident`). Data scraped before this fix
(e.g. an early digit_1 run) may be missing those parcels — re-scrape if completeness matters.
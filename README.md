# fieldwork

Standalone data-collection and QA scripts that feed the main projects.
Each script is self-contained and run directly from the repo root. Output
lands in `data/` (git-ignored — kept local, not committed).

## Layout

```
cadastral/   darek.kg cadastral (WMS) scraping + map rendering
listings/    real-estate listing / Instagram data QA + sampling
data/        scraped output and large datasets (mostly git-ignored; kg_discovery, kg_parcels, kg_splits committed)
```

## Setup

```bash
poetry install
poetry shell
```

## Scripts

### cadastral/

darek.kg WMS scraper for parcels / buildings / streets. **See
[`cadastral/docs/RUNBOOK.md`](cadastral/docs/RUNBOOK.md) for how to run a scrape** (the
digit-split + `--cv-mask` workflow, flags, resume, whole-country loop).

- **`pipeline/scrape.py`** — the scraper. Grid-samples the WMS `GetFeatureInfo` endpoint
  inside the masked kvartals and routes features into per-layer JSONL. Resumable. `--cv-mask`
  GetMap-probes each kvartal and queries only where features render (huge win on rural splits).
  ```bash
  python3 cadastral/pipeline/scrape.py --layers "Участки ЕНИ,Здания ЕНИ,Улицы" \
      --mask data/kg_splits/digit_2/kvartals.jsonl --cv-mask --skip-covered \
      --output-dir data/kg_parcels/digit_2 --step 20 --workers 16 --rate 40 --probe-rate 12
  python3 cadastral/pipeline/scrape.py --help
  ```
- **`pipeline/seed.py`**, **`pipeline/flood.py`**, **`pipeline/split_kvartals.py`** — the
  kvartal-discovery chain that produces the `data/kg_splits/digit_{N}/` masks (see RUNBOOK).
- **`viz/live_map.py`** — watch features appear on a Leaflet map as a scrape runs.
  ```bash
  python3 cadastral/viz/live_map.py --watch data/kg_parcels/digit_2
  ```
- **`docs/darek_kg_investigation_v2.md`** — research notes on the darek.kg WMS API.

### listings/

- **`check_contents.py`** — data-quality checks on scraped listings: required
  fields, empty values, and whether referenced screenshot images exist on
  disk. Reads from `data/scraped-data/` and `data/scraped-images/`.
  ```bash
  python3 listings/check_contents.py
  ```
- **`randomizer_posts.py`** — draws a random sample of N posts from a scraped
  JSONL dataset.
  ```bash
  python3 listings/randomizer_posts.py data/dataset_instagram-scraper_2025-09-26_11-58-13-759.jsonl 100
  ```
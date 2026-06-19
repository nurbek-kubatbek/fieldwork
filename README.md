# scripts

Standalone data-collection and QA scripts that feed the main projects.
Each script is self-contained and run directly from the repo root. Output
lands in `data/` (git-ignored — kept local, not committed).

## Layout

```
cadastral/   darek.kg cadastral (WMS) scraping + map rendering
listings/    real-estate listing / Instagram data QA + sampling
data/        scraped output and large datasets (git-ignored)
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt   # only folium, for cadastral/cadastr_map.py
```

## Scripts

### cadastral/

- **`cadastr_parser.py`** — darek.kg WMS grid-scan scraper. Samples the WMS
  `GetFeatureInfo` endpoint over a grid and routes features into per-layer
  JSONL files. Resumable via checkpoints. Writes to `data/cadastral/` by
  default; `--output-dir` to override.
  ```bash
  python3 cadastral/cadastr_parser.py            # default two-tier scan
  python3 cadastral/cadastr_parser.py --help
  ```
- **`cadastr_map.py`** — renders the scraped JSONL as an interactive folium
  map (`map.html`) for visual sanity-checking. Reads `data/cadastral/` by
  default.
  ```bash
  python3 cadastral/cadastr_map.py --input-dir data/cadastral_test
  ```
- **`darek_kg_investigation_v2.md`** — research notes on the darek.kg WMS API.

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
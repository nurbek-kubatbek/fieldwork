# darek.kg / ГИСАР — Investigation v2: Multi-Layer Scraping & ENI Matching Pipeline

This extends the original `darek_kg_map_investigation.md` (Google Drive) with everything
discovered hands-on while building the ENI matching pipeline scraper
(`cadastr_parser.py`) and the `apps/cadastral` Django app. Where the original doc
investigated *that the site could be scraped*, this doc covers *what's actually in the
data, how the four layers relate to each other, and the scraping/matching strategy
built on top of it*.

---

## Table of Contents

1. [Recap: What the Site Is](#1-recap-what-the-site-is)
2. [The Four Layers We Use](#2-the-four-layers-we-use)
3. [Scale Constraints Are Per-Layer, and They Matter](#3-scale-constraints-are-per-layer-and-they-matter)
4. [Multi-Layer Combined Queries](#4-multi-layer-combined-queries)
5. [The ENI Code Hierarchy](#5-the-eni-code-hierarchy)
6. [Field Schemas, As Actually Returned](#6-field-schemas-as-actually-returned)
7. [Geometry Behaviour](#7-geometry-behaviour)
8. [Data Quality Findings](#8-data-quality-findings)
9. [Confirmed Multi-Region Coverage](#9-confirmed-multi-region-coverage)
10. [Street Intersections Are Computable, Not Manual](#10-street-intersections-are-computable-not-manual)
11. [The Scraping Strategy](#11-the-scraping-strategy)
12. [The Django Side (apps/cadastral)](#12-the-django-side-appscadastral)
13. [Embeddings — Decided, Not Yet Wired](#13-embeddings--decided-not-yet-wired)
14. [Open Questions / Not Yet Investigated](#14-open-questions--not-yet-investigated)

---

## 1. Recap: What the Site Is

ГИСАР (Государственный Адресный Регистр — State Address Register of the Kyrgyz
Republic) is a QGIS Web Client 1 app serving the State Cadastre Agency's parcel,
building, street, and administrative-boundary data. Backend is QGIS Server
(`qgis_mapserv.fcgi.exe`) on Windows, fronted by an ASP.NET MVC app
(`darek.kg/Map/...`) for a handful of custom endpoints. Underlying DB is ArcSDE
(`sde.*` tables) — confirmed table names below per layer.

WMS endpoint (all scraping goes through this):
```
http://map.darek.kg/qgis/qgis_mapserv.fcgi.exe
```
Project file referenced in every request:
```
C:/OSGeo4W64/projects/ГИСАР/ГИСАР.qgz
```

WFS is explicitly disabled (`WFS="0"`) — `GetFeatureInfo` + `WITH_GEOMETRY=true` is the
only path to bulk geometry, and it's a **single-pixel point query**, not an area query.
Bulk collection means a grid-scan: walk a grid of small bboxes, query the center pixel
of each, dedup the results.

---

## 2. The Four Layers We Use

| Layer name (Russian) | DB table (`Abstract`) | What it is | Geometry type |
|---|---|---|---|
| `Участки ЕНИ` | `sde.eni` | Parcels (13-digit ENI code) | MultiPolygon |
| `Здания ЕНИ` | `sde.eni_zdanie` | Buildings (parcel code + suffix) | MultiPolygon |
| `Улицы` | `sde.ulicy` | Street centerlines | MultiLineString |
| `Квартал (насел. пункт)` | *(no Abstract advertised)* | Kvartal (block) boundaries, real surveyed polygons | Polygon |

These feed `apps/cadastral`'s `EniParcel`, `EniBuilding`, `EniStreet`, `EniKvartal`
models respectively. (There are 29 layers total on the server — administrative
boundaries, agricultural land, etc. — see the original investigation doc section 6 for
the full `GetCapabilities` list. Only these four are scraped for the matching pipeline
so far.)

---

## 3. Scale Constraints Are Per-Layer, and They Matter

Each layer only returns data within its own `MinScaleDenominator`/`MaxScaleDenominator`
window — query outside that range and `GetFeatureInfo` silently returns zero features,
**with no error**, which looks exactly like "nothing here" unless you already know to
suspect scale.

| Layer | Min | Max | bbox **window** that works (101×101px) |
|---|---|---|---|
| `Участки ЕНИ` | 100 | 20,000 | 500m (≈1:17,857) |
| `Здания ЕНИ` | 100 | **12,000** | 300m (≈1:10,700) — 500m window returns nothing |
| `Улицы` | 1 | 475,751 | Wide open — any reasonable window works |
| `Квартал (насел. пункт)` | 1 | 250,000 | Wide open — any reasonable window works |

**This is why the scraper uses a 300m bbox window**: it's the only size that satisfies
all four layers' constraints simultaneously (driven by `Здания ЕНИ`, the tightest).

⚠️ **The bbox window size is *only* about scale — it is NOT the sampling spacing.** This
column says "what window keeps a feature visible to the layer," not "how far apart to
place queries." Those are two independent knobs, and conflating them was a real bug — see
§11. Keep the window at ≈300m for scale; choose the *step* between queries separately.

---

## 4. Multi-Layer Combined Queries

Confirmed live: a single `GetFeatureInfo` request can query multiple layers at once by
comma-joining `LAYERS`/`QUERY_LAYERS`, and gets back whichever of them have a feature at
that pixel — in one HTTP round trip, not three.

```
LAYERS=Участки ЕНИ,Здания ЕНИ,Улицы
QUERY_LAYERS=Участки ЕНИ,Здания ЕНИ,Улицы
FEATURE_COUNT=10
```

Real confirmed response from one such request — two features, two different layers,
one call:
```json
{
  "features": [
    {"id": "Участки ЕНИ.7025757", "properties": {...}},
    {"id": "Здания ЕНИ.170154", "properties": {...}}
  ]
}
```

`cadastr_parser.py` uses this — a single request returns whatever layers have a feature
at that pixel, routed into per-layer JSONL by parsing the layer name out of each
feature's `id` (everything before the last `.`).

**Important consequence: request count is set by the grid (how many points you sample),
NOT by how many layers you list.** One `fetch` fires per sampled point regardless of
whether `LAYERS` names one layer or four. So adding a layer to a query is "free" in
request terms — it only makes each *response* larger. This is the lever behind the
two-tier strategy in §11: a layer that doesn't need dense sampling (kvartals) is better
pulled into its own coarse pass than carried through every fine-pass response, because
either way it costs the same fine-pass requests but carrying it bloats 100k+ responses
with the same large polygon.

---

## 5. The ENI Code Hierarchy

Confirmed by direct comparison of parcel and building codes scraped from the same
location:

```
1 - 01 - 06 - 0038 - 0092 - 02
└┬┘  └┬┘  └┬┘  └─┬─┘  └─┬─┘  └┬┘
 │    │    │     │      │     └─ building/unit suffix (2 digits)
 │    │    │     │      └─────── parcel number within kvartal
 │    │    │     └────────────── kvartal number within zone
 │    │    └──────────────────── cadastral zone / massiv within rayon
 │    └───────────────────────── rayon (district within the region)
 └────────────────────────────── region (oblast or city of republican significance)
```

**The first digit is the REGION code — it is NOT a constant "country prefix."** Each
of Kyrgyzstan's 7 oblasts plus the two cities of republican significance (Bishkek, Osh)
has its own leading digit, so it varies by where the property is. This is confirmed in
our own scraped data: an Oktyabrsky-district scan already contains two distinct region
codes — `1` (Bishkek, 4,976 parcel/building features) and `7` (87 features), the latter
because the scan's bounding rectangle spills over the city edge into the surrounding
oblast. So a code starting with anything other than `1` is normal, not a bug; never
assume or hard-code `1`. (Confirmed `1` = Bishkek and `7` = a separate region from the
data; the full first-digit → region table is not yet enumerated here — `EniRegionPrefix`
in `apps/cadastral` is the intended home for that mapping, see §12.)

- **9-digit kvartal code** = first 4 segments (`1-01-06-0038`) — `EniParcel.eni_kvartal_code` property
- **13-digit parcel code** = first 5 segments (`1-01-06-0038-0092`) — the parcel's own `eni_code`
- **Building code** = parcel code + 6th segment (`1-01-06-0038-0092-02`) — confirmed by querying both layers at the identical pixel and seeing the building code is *exactly* the parcel code with `-02` appended

This held in **3/3 directly compared samples**:

| Building code | Parcel code |
|---|---|
| `1-01-06-0038-0092-02` | `1-01-06-0038-0092` |
| `1-01-12-0014-0753-08` | `1-01-12-0014-0753` |
| `1-01-13-0013-0528-01` | `1-01-13-0013-0528` |

So `EniBuilding` doesn't store a separate parent-parcel field — `eni_parcel_code` is a
derived property (string-split, same pattern as `eni_kvartal_code`).

---

## 6. Field Schemas, As Actually Returned

### `Участки ЕНИ` (parcels)
```json
{
  "Код ЕНИ": "1-01-06-0039-0276",
  "Адрес": "ул. Леваневского д.76",
  "Форма использования": "Жилой дом",
  "Целевое назначение": "Жилое",
  "Форма собственности": "Частная",
  "Амнистирован": false,
  "GPS-съёмка": false,
  "Примечание": null,
  "Тип участка (1 - сельхоз)": null,
  "oid": 7025093
}
```

### `Здания ЕНИ` (buildings)
Same property *names* for the shared fields, except GPS field key is lowercase/English
here (`from_gps`) instead of the parcel layer's Russian key (`GPS-съёмка`) — an
inconsistency in the source data worth handling defensively in any loader (check both
keys, don't assume one):
```json
{
  "Код ЕНИ": "1-01-06-0038-0092-02",
  "Адрес": "пер. Партизанский д.8 кв.2",
  "Форма использования": "Часть дома",
  "Форма собственности": "Частная",
  "Целевое назначение": "Жилое",
  "from_gps": false,
  "oid": 170154
}
```
`Форма использования` values seen so far include `"Часть дома"` (part of a house) and
`"Многоквартирный дом"` (multi-unit apartment block) — potentially useful for sanity
checking that a listing claiming "apartment" actually lands on a multi-unit building.

### `Улицы` (streets)
Different schema entirely — no `Код ЕНИ`, has multilingual name fields and (mostly
empty) linkage fields:
```json
{
  "oid": 74615,
  "name_ru": "Матыева Э. (бывш. Строительн  ул.",
  "name_ky": "Матыева Э. (бывш. Строительн  ул.",
  "name_en": null,
  "raion_cod": "10",
  "kvartal_co": null,
  "ulicy_cod": null,
  "primechani": null
}
```
`(бывш. ...)` = "formerly ..." — many streets carry a Soviet-era former name in
parentheses; worth treating as an alias source for `EniStreet.aliases`.

### `Квартал (насел. пункт)` (kvartals)
The standout field is `kvartalcod` — it **is** the 9-digit kvartal code, directly,
confirmed across 5 samples (`1-01-05-0032`, `1-01-06-0031`, `1-01-06-0039`,
`1-01-06-0037`, `1-01-02-0011` — format matches `EniParcel.eni_kvartal_code` exactly).
This means `EniKvartal` doesn't need to be dissolved from parcel geometry — it can be
scraped directly, same as the other three layers:
```json
{
  "agriculture_area": null, "agriculture_count": null,
  "coate": null, "code": null,
  "date_ins": "2023-01-25T17:30:11.119",
  "gos_area": null, "gos_count": null,
  "kvartalcod": "1-01-05-0032",
  "living_area": null, "living_count": null,
  "manufacture_area": null, "manufacture_count": null,
  "municipal_area": null, "municipal_count": null,
  "name_en": " ", "name_ky": " ", "name_ru": " ",
  "oid": 17343,
  "primechani": " ",
  "private_area": null, "private_count": null,
  "social_area": null, "social_count": null,
  "uslcode": " "
}
```
Geometry is **`Polygon`, not `MultiPolygon`** — needs wrapping (`MultiPolygon(polygon)`)
to match `EniKvartal.geometry`'s field type. Every `*_area`/`*_count` stat field
(agriculture, living, social, municipal, manufacture, gos, private) was `null` in every
sample — looks like an unpopulated land-use breakdown, same empty-column pattern as
`kvartal_co`/`ulicy_cod` on streets (§8). `name_*`/`primechani` are blank (a literal
space, not `null`) — kvartals aren't named, which is expected. `date_ins` was identical
across all 5 samples, suggesting a one-time bulk digitization batch rather than
per-row maintenance.

---

## 7. Geometry Behaviour

- Always **EPSG:3857** (Web Mercator), regardless of layer.
- **Not clipped to the query tile.** Confirmed: a 500m×500m query tile returned a street
  geometry whose own bounding box was ~1925m×1895m — the *entire* street's linework came
  back, not a tile-sized fragment. This matters for `ST_Intersection`-based work: you get
  complete, continuous lines to compute against, not pieces needing reassembly across
  tile boundaries.
- `WITH_GEOMETRY=true` is a QGIS vendor extension to standard WMS `GetFeatureInfo` — not
  part of the WMS spec, specific to this server implementation.

---

## 8. Data Quality Findings

Checked across **9 real street samples** (Bishkek, two different sub-areas):

| Field | Observed |
|---|---|
| `name_ru` / `name_ky` | Always populated |
| `name_en` | **Always `null`** — don't rely on it |
| `kvartal_co` | **Always `null`** — the column exists but appears never populated by the registry. Don't use it for kvartal assignment; compute it via geometry instead (see §10/§12). |
| `ulicy_cod` | **Always `null`** in every sample — same caveat |
| `primechani` | **Always `null`** in street samples (parcels sometimes have it populated) |
| `raion_cod` | Populated and consistent (`"10"` across this whole sample area) — a real numeric district code, but needs its own lookup table to become a readable name. Not built yet — no current pipeline need for it. |

**Practical takeaway:** treat `EniStreet`'s district/kvartal linkage as something *we*
compute from geometry, never something the source data hands us directly.

---

## 9. Confirmed Multi-Region Coverage

Tested the scraper against two cities ~600km apart — both returned real, sensible data,
confirming the technique isn't Bishkek-specific:

- **Bishkek** (multiple sub-areas): parcels, buildings, and streets all scraped
  successfully; 4 real street crossings computed (see §10).
- **Osh**: 8 real streets scraped (`Джидалик`, `Мамат Торкулов`, `К.Досматов`, etc.) —
  confirms the server and this technique generalize beyond the capital.

(Note: the `GetCapabilities` bounding boxes advertised for `Здания ЕНИ` and `Улицы` are
nonsensical — `Улицы`'s claimed bbox spans roughly Kyrgyzstan to Japan. This is bogus
metadata in the server's capabilities document, not a real geographic restriction; don't
use it to bound a scan.)

---

## 10. Street Intersections Are Computable, Not Manual

Verified using GEOS (the same C library PostGIS's `ST_Intersection` wraps) against real
scraped street geometry, central Bishkek:

- 9 streets scraped → **4 genuine crossing pairs** found via `geometry.intersects()` +
  `.intersection()`
- One pair (`Алтымышева` × `Абдыкадырова`) crossed at **two separate points**
  (`MultiPoint`, not `Point`) — curving streets can cross the same street twice. Handled
  by taking the first point; documented as a known simplification.
- Point-in-polygon against a kvartal polygon then gives the **authoritative** kvartal for
  that crossing — unlike a single street (a line spanning many blocks, so "which
  kvartal" is inherently approximate for streets alone), a crossing is a single point,
  so this answer is exact.

This is why `Intersection.eni_kvartal` is exact while `EniStreet`'s would only ever be a
best-effort approximation if attempted (it isn't currently populated at all — see §12).

---

## 11. The Scraping Strategy

### 11.0 The window-vs-step bug (what the first full scan got wrong)

The first full Октябрьский scan looked complete by its own counts (800 parcels, 44
buildings, 28 streets, 106 kvartals) but rendered almost empty next to darek.kg's own
map — dense parcels everywhere on the source, ~15-20 scattered ones in our output. The
cause was **not** scale/zoom (the 300m window was fine); it was **sampling density**.

`GetFeatureInfo` samples exactly **one point per request** (the center pixel). The
original grid stepped by the *whole 300m window*, so it placed one query every
300m × 300m = 90,000 m². Urban parcels are ~200-600 m². That's one sample per
~150-450 parcels — so ~99% of parcels were never under a query point and never seen.
The 300m number was doing double duty: correct as a *window* (scale), wrong as a *step*
(coverage).

The fix decouples them:
- **Window** stays 300m (scale, §3).
- **Step** drops to ~20m — roughly the minimum width of the smallest parcel we want to
  catch. Because geometry comes back **un-clipped** (§7), a single interior pixel hit
  yields the *whole* parcel polygon, so the step only needs to be ≲ the smallest
  parcel's narrow dimension, not pixel-dense. Consecutive 300m windows now overlap
  heavily; dedup absorbs the overlap.

Cost is quadratic in `1/step` and unavoidable for point queries: minimum requests =
area / step². There is no batching trick — one request = one sampled point.

### 11.1 Two-tier scan (coverage need is per-layer)

Not every layer needs 20m. Parcels/buildings/streets do; kvartals are large surveyed
block polygons on a wide-open scale range that the *old* coarse grid already covered
completely (106 of them). And since request count is grid-bound, not layer-bound (§4),
carrying kvartals through the fine pass would add zero requests but bloat every one of
100k+ fine responses with the same big polygon. So:

1. **Fine pass — `Участки ЕНИ, Здания ЕНИ, Улицы` at 20m step**, 300m window. One
   combined request per point (parcels + buildings + streets together). This is the
   expensive pass and the one that actually fixes coverage.
2. **Coarse pass — `Квартал (насел. пункт)` at 300m step**, separate grid. Cheap; this
   is the previously-working behaviour, left intact.
3. Each response feature routed by layer (parsed from `id`) into its own dedup set:
   - Parcels/buildings dedup by `Код ЕНИ`
   - Streets dedup by `oid` (name isn't unique — multiple segments can share a name)
   - Kvartals dedup by `kvartalcod`
4. Written to four separate JSONL files — raw, untransformed `GetFeatureInfo` output.
   This is the archival artifact: scraping a whole city/country takes hours-to-days
   against a government server you don't control, so the raw dump is insurance against
   needing to re-scrape if a field-mapping bug surfaces later.
5. Scale up gradually: small test bbox (seconds) → one city → full country, under a
   global rate ceiling (be polite to a government server; ramp `--rate`/`--workers` and
   watch for 429s — see §11.2).
6. **No loader into Postgres yet, by design** — JSONL output is for inspection first.
   `apps/cadastral`'s models are ready to receive this data once a loader is built.

`cadastr_parser.py` runs this two-tier scan by default; an explicit `--layers` forces a
single combined pass at `--step` over exactly the named layers (e.g. drop the kvartal
layer to re-scan without touching an already-good `kvartals.jsonl`). See its
docstring/`HOW TO RUN` for exact CLI usage.

### 11.2 Concurrency and resume (making a multi-day scan survivable)

Point queries are independent, so the scan runs a **bounded pool of concurrent workers**
(`--workers`) under a **single global rate ceiling** (`--rate` req/s). The rate limiter
spaces request *starts* across all threads, so `--rate` is a true aggregate cap
regardless of worker count — politeness doesn't silently scale with `--workers`. The pool
is kept fed with only ~`workers × 4` in-flight futures at a time, so even a 10M-tile grid
never materializes as 10M `Future` objects. Tune up gradually and watch for timeouts /
HTTP 429; a sequential loop can't exceed ~4-6 req/s anyway (latency-bound), so concurrency
is the only way to actually reach 10+ req/s.

Each pass is **checkpointed and resumable** — non-negotiable for a scan measured in days:

- Every tile has a stable index in the deterministic grid. Completed indices live in a
  compact **bitset on disk** (`.{pass}.progress`, 1 bit/tile → 10M tiles = 1.25 MB),
  guarded by a `.{pass}.meta.json` recording `(bbox, tile_size, step, layers)`. Resume
  refuses if those changed (use `--fresh`), so you can't silently merge incompatible runs.
- A tile is marked done **only after its features are flushed + fsynced** (JSONL durable
  *before* the bitset bit flips). A crash can therefore at worst re-scan the handful of
  un-checkpointed in-flight tiles.
- On resume the per-layer dedup sets are **rebuilt from the existing JSONL**, so the
  overlapping 300m windows never write a feature twice even across a crash boundary.
- `fetch_features` **raises** on persistent failure (after retries) rather than returning
  `[]`, so a failed request is distinguishable from "queried, nothing here." Failed tiles
  are *not* checkpointed → they're retried on the next resume instead of leaving silent
  holes. (Verified end-to-end: a simulated mid-scan network death left 60/100 tiles
  unmarked; resume re-hit exactly those 60 and produced zero duplicate rows.)

### 11.3 Skip-covered (`--skip-covered`, all-layers rule)

Geometry comes back **un-clipped** (§7): one interior pixel hit yields the *whole* feature
polygon. So once a layer's polygon is known, every later grid point that lands inside it is
a redundant request for that layer — we can answer "is this point inside a known polygon?"
locally and skip the ~200 ms HTTP round trip for a microsecond point-in-polygon test.

Implemented **without shapely** to keep the scraper stdlib-only: even-odd ray casting on the
GeoJSON rings (`_point_in_ring`, handles holes + `MultiPolygon`), behind a coarse grid-hash
(`CoverIndex`, ~64-unit cells) so each test only checks the handful of polygons near the
point. Each newly-seen polygon feature is added to its layer's index as results arrive, and
the index is **rebuilt from the JSONL on resume** so skipping survives a crash.

The skip is governed by the **all-layers rule**: a tile is skipped only when its center is
already inside a known polygon of *every* polygon layer in the pass. This is the correctness
guarantee — a building nested inside an already-known parcel is **never** missed, because the
*building* layer must also already cover the point before we skip. Streets are excluded from
the rule entirely (a line never contains a point). Critical guard: if a pass has *no* polygon
layers, `all([])` would be `True` and skip everything — so skip is disabled unless at least
one polygon layer is present (verified: a streets-only pass with `--skip-covered` still fires
all tiles).

Honest expectation: the gain is **modest** (buildings are small and sparse, so few tiles
clear the all-layers bar — a yard inside a parcel but outside any building is still sampled).
A parcels-only skip would be far more aggressive but would miss buildings, so we don't do it.
Tightening `--bbox` / `--district` to the real district shape remains the bigger lever.
(Verified end-to-end with mocked geometry: all-layers skipping fired only on points inside
both the parcel *and* the building, features still deduped to one row each, and a crash +
resume rebuilt the cover index and finished with zero duplicates.)

---

## 12. The Django Side (`apps/cadastral`)

Models: `EniParcel`, `EniBuilding`, `EniStreet`, `EniKvartal`, `EniRegionPrefix`,
`EniAddressRecord`, `Landmark`, `Intersection` — see `apps/cadastral/models.py`.

**`IntersectionBuildService`** (`apps/cadastral/services.py`,
`python manage.py build_intersections`) implements §10's approach for real:
1. For every street, find others whose geometry intersects it (DB-level
   `geometry__intersects`, uses the spatial index — no O(n²) Python loop)
2. Compute the crossing point (handles the `MultiPoint` case)
3. Point-in-polygon against `EniKvartal` to get the real kvartal
4. `update_or_create` the `Intersection` row (street names sorted alphabetically so
   `(A,B)` and `(B,A)` don't create duplicate rows)

Verified end-to-end against real scraped Bishkek street data: produced correct
real-world coordinates (42.85–42.86°N, 74.56–74.57°E — genuinely central Bishkek) for all
4 known crossings.

**`EniKvartal.geometry`** is scraped directly from the `Квартал (насел. пункт)` layer
(confirmed reliable — see §6), not dissolved from parcel geometry. This is strictly
better than the dissolve approach: it doesn't depend on having complete parcel coverage
already scraped, and gives a real surveyed boundary rather than an artifact of whatever
parcels happen to be in the DB. The loader needs to wrap the returned `Polygon` into a
`MultiPolygon` to match the field type.

---

## 13. Embeddings — Decided, Not Yet Wired

- **Model**: Cohere `embed-multilingual-v3.0` — confirmed via Cohere's official supported-languages
  doc to explicitly support Kyrgyz (along with Kazakh, Uzbek, Tajik, Turkmen), unlike
  OpenAI's `text-embedding-3` models which don't publish a per-language support list at
  all.
- **Dimensions**: 1024 (Cohere's native output) — all four `VectorField`s
  (`EniAddressRecord`, `Landmark`, `Intersection`, `ResComplex`) migrated from 768 to
  1024 to match.
- **Where it runs**: a **separate repository** — clones/reads from this DB, calls the
  Cohere API, writes embeddings directly back into the real Postgres `embedding`
  columns. Not built in `asset_val_v`.
- **Keys that repo needs** to match rows correctly:

  | Model | Table | Match key | Text source | Embedding column |
  |---|---|---|---|---|
  | `EniAddressRecord` | `eni_address_records` | `eni_parcel` (unique) | `search_text` | `embedding` |
  | `Landmark` | `landmark` | `id` (no natural key yet) | `search_text` | `embedding` |
  | `Intersection` | `intersection` | `(street_a, street_b)` | `search_text` | `embedding` |
  | `ResComplex` | `res_complexes` | `id` | `search_text` | `embedding` |

---

## 14. Open Questions / Not Yet Investigated

- **`/Map/GetFlats?propcode=...`** (unit/flat-level data) — original investigation
  confirmed the endpoint returns `{"list": [...]}` but never expanded what's inside each
  list item. Given `Здания ЕНИ` already returns `"Часть дома"`/unit-level addresses in
  some cases, it's unclear how much additional value `GetFlats` would add — needs a real
  sample response before designing a schema around it.
- **`raion_cod` → district name mapping** — no lookup table built; not needed by anything
  yet.
- **Country-wide scrape timing/cost** — now dominated by the 20m fine step, not the
  window. The original "~16,200 tiles for Bishkek parcels at 500m" estimate is obsolete:
  it assumed step == window. At 20m step the math is `area / step²`. Measured for the
  Октябрьский bounding rectangle (~14.2km × 12.6km): **fine pass ≈ 449,000 requests**,
  coarse kvartal pass ≈ 2,100 requests. The per-area cost is ~225× the old 300m-step
  assumption. Levers: raise `--step` (25-30m drops requests ~1.6-2.3× at the cost of the
  smallest slivers), and (bigger win) **clip to the real district outline** instead of its
  bounding rectangle — a city bbox is full of non-cadastral emptiness (river, airport,
  parks; the botanical garden ate half a 900m test box) that you still pay per-tile for.

### 14.1 Measured throughput (2026-06-17) — the rate side is no longer guesswork

Server is a single **Apache/2.4.46 (Win64) + mod_fcgid + PHP 7.2.34** origin (same Windows
box as QGIS Server; `C:/OSGeo4W64` map path), **no CDN/proxy**, `Connection: close`, and
crucially **no rate-limit headers at all** (`X-RateLimit-*`, `RateLimit-*`, `Retry-After`
all absent). So there is no advertised ceiling and no `Retry-After` to obey — overload shows
up only as timeouts/resets/500s (which `fetch_features` raises → those tiles retry on
resume), never as a polite signal. Absence of headers ≠ permission to hammer: the modest
single-origin Windows stack argues for *more* care, not less.

Empirical probes against this server:

| Probe | Rate (set) | Achieved | Tiles | Failures | Notes |
|---|---|---|---|---|---|
| 900m fine test | 5 / 6w | 5.0 | 2,025 | 0 | first real coverage test |
| 3.4km Oktyabrsky | 20 / 24w | ~20 | 28,900 | 0 | 100% complete, ~24 min |
| Burst | 50 / 60w | **~45** | 625 | 0 | 14s burst, clean |
| **Sustained** | **45 / 60w** | **~44.4** | **15,706** | **0** | **6 min, throughput dead-flat start→finish — no cumulative degradation** |

Key facts established: throughput is **latency-capped at ~44 req/s** (raising `--rate` past
45 buys nothing — the burst hit only ~45 even with 60 workers), and ~44 req/s is **sustained-
clean for 6 minutes with zero failures and no degradation**. A multi-hour run is a different
regime (daily cron resets / connection-table limits could still bite at hour 1+), but the
resume checkpoint makes finding out cheap.

### 14.2 Whole-Bishkek estimate (at the proven ~44 req/s)

No exact Bishkek bbox exists in the code yet, so the tile count is a range from how tightly
the city rectangle is drawn: **~1.3–1.8M fine tiles** at 20m step.

| Rate | 1.3M tiles | 1.8M tiles |
|---|---|---|
| **~44 req/s (proven)** | **~8 h** | **~11 h** |
| 20 req/s | ~18 h | ~25 h |
| 10 req/s | ~36 h (1.5 d) | ~50 h (2 d) |

So at the validated rate, **whole Bishkek ≈ one overnight run (~8–11 h)** — the earlier
"1–2 days" figure was at the cautious 10 req/s. Tightening the bbox to real district
outlines (§14 lever above) is what would push it meaningfully under 8 h; rate can't, since
~44 is the latency ceiling.
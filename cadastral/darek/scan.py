"""The concurrent, resumable grid scan — the orchestrator that ties the package
together. Everything else (config, wms, geometry, tiles, checkpoint) is plumbing
this loop calls; with that plumbing moved out, scrape() reads as the worker pool
+ checkpoint loop it actually is.
"""

import json
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from .checkpoint import (
    getbit,
    mask_fingerprint,
    pass_meta,
    persist_bitset,
    rebuild_seen,
    setbit,
)
from .config import (
    POLYGON_LAYERS,
    STEP,
    TILE_SIZE,
    dedup_ident,
    feature_layer,
    slug,
)
from .geometry import CoverIndex
from .probe import generate_cv_masked_tiles
from .tiles import build_mask, generate_masked_tiles, generate_tiles, tile_count
from .wms import RateLimiter, fetch_features


def _fetch_tile(layers, idx, tile, limiter):
    """Worker body: returns (idx, features). Lets fetch_features raise so a failed
    tile is never marked done (it'll be retried on resume)."""
    return idx, fetch_features(layers, tile, limiter=limiter)


def _fmt_duration(seconds: float) -> str:
    if seconds == float("inf"):
        return "?"
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.0f}m"
    if seconds < 36 * 3600:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def scrape(
    layers: tuple[str, ...],
    bbox: tuple[int, int, int, int],
    output_dir: Path,
    max_tiles: int,
    step: int = STEP,
    *,
    workers: int = 8,
    rate: float = 5.0,
    resume: bool = True,
    pass_name: str | None = None,
    flush_every: int = 500,
    skip_covered: bool = False,
    mask_path: Path | None = None,
    cv_mask: bool = False,
    cv_per_parcel: bool = False,
    probe_mpp: float = 5.0,
    probe_dilate_m: float = 25.0,
    probe_rate: float = 10.0,
) -> None:
    """Concurrent, resumable grid scan of `bbox` for `layers`.

    Concurrency: a bounded pool of `workers` in-flight requests under a single
    global `rate` ceiling. Results are consumed single-threaded (the main loop),
    so dedup/file writes need no locks.

    mask_path: a polygon JSONL (kvartals.jsonl, settlements.jsonl, ...). When given,
    the scan visits ONLY grid points inside those polygons (via generate_masked_tiles)
    instead of the full `bbox` rectangle — so `bbox` is ignored for tile generation and
    cost scales with the masked area, not the rectangle. This is the lever that makes a
    whole-country scan tractable: mask the dense parcel pass to the kvartal union, mask
    kvartal discovery to settlement buffers. Composes with skip_covered (different jobs:
    mask = "is this point worth querying", skip_covered = "do we already have it").

    skip_covered: skip a grid point's request when its center already falls
    inside a known polygon of EVERY queried polygon layer (ALL-LAYERS rule, so
    nested features like buildings-in-parcels are never missed). Trades a
    microsecond local point-in-polygon test for a ~200ms HTTP round trip. Only
    helps where polygons fully tile the area; bbox-tightening is the bigger win.

    Resume: each tile has a stable index in the deterministic grid; completed
    indices live in a per-pass bitset on disk (`.{pass_name}.progress`) guarded
    by a `.{pass_name}.meta.json` of (bbox, step, tile_size, layers). A tile is
    marked done only AFTER its features are flushed+fsynced, so a crash can at
    worst re-scan a handful of un-checkpointed tiles (dedup makes that a no-op).
    """
    pass_name = pass_name or slug(layers[0])
    output_dir.mkdir(parents=True, exist_ok=True)

    # Masked scan: build the mask, fingerprint it for the resume guard, and
    # materialize the masked tile list once. Materializing (vs re-iterating the
    # generator) gives each tile a stable index for the bitset and lets us count
    # total up front. Memory is one bbox-string per masked tile — fine for
    # discovery; the dense-scale caveat is the same one noted on generate_masked_tiles.
    mask_fp: dict | None = None
    masked_tiles: list[str] | None = None
    if mask_path is not None:
        mask_fp = mask_fingerprint(mask_path)
        tiles_cache_path = output_dir / f".{pass_name}.tiles"
        # cache key captures everything that changes the tile list — including the CV-probe
        # params, so a --cv-mask run and a plain masked run never reuse each other's cache.
        cache_meta = {"mask_fp": mask_fp, "step": step, "tile_size": TILE_SIZE, "cv_mask": cv_mask}
        if cv_mask:
            cache_meta |= {"mpp": probe_mpp, "dilate_m": probe_dilate_m, "per_parcel": cv_per_parcel}
        cache_key = json.dumps(cache_meta, sort_keys=True)
        if tiles_cache_path.exists():
            with tiles_cache_path.open(encoding="utf-8") as _tf:
                if _tf.readline().rstrip("\n") == cache_key:
                    print(f"[{pass_name}] loading tile index from cache… ", end="", flush=True)
                    masked_tiles = [ln.rstrip("\n") for ln in _tf if ln.strip()]
                    print(f"{len(masked_tiles):,} tiles")
        if masked_tiles is None:
            if cv_mask:
                print(f"[{pass_name}] CV-probing {mask_path.name} via GetMap "
                      f"(mpp={probe_mpp} dilate={probe_dilate_m}m rate={probe_rate}/s"
                      f"{' per-parcel' if cv_per_parcel else ''})…", flush=True)

                def _prog(done, total):
                    print(f"\r  [{pass_name}] probed {done:,}/{total:,} kvartals…", end="", flush=True)

                masked_tiles = list(generate_cv_masked_tiles(
                    mask_path, TILE_SIZE, step,
                    mpp=probe_mpp, dilate_m=probe_dilate_m, rate=probe_rate,
                    per_parcel=cv_per_parcel, progress=_prog,
                ))
                print(f"\n  [{pass_name}] CV mask -> {len(masked_tiles):,} tiles")
            else:
                print(f"[{pass_name}] building tile index from mask {mask_path.name}… ", end="", flush=True)
                masked_tiles = list(generate_masked_tiles(build_mask(mask_path), TILE_SIZE, step))
                print(f"{len(masked_tiles):,} tiles")
            with tiles_cache_path.open("w", encoding="utf-8") as _tf:
                _tf.write(cache_key + "\n")
                _tf.write("\n".join(masked_tiles) + "\n")
        if not masked_tiles:
            print(f"[{pass_name}] --mask {mask_path} produced 0 in-mask tiles — nothing to scan.")

    if masked_tiles is not None:
        total = min(len(masked_tiles), max_tiles)
    else:
        total = min(tile_count(bbox, step), max_tiles)
    progress_path = output_dir / f".{pass_name}.progress"
    meta_path = output_dir / f".{pass_name}.meta.json"
    file_paths = {layer: output_dir / f"{slug(layer)}.jsonl" for layer in layers}
    seen: dict[str, set] = {layer: set() for layer in layers}
    meta_extra = (
        {"cv": {"mpp": probe_mpp, "dilate_m": probe_dilate_m, "per_parcel": cv_per_parcel}}
        if cv_mask else None
    )
    meta = pass_meta(bbox, step, layers, mask_fp, meta_extra)
    done = bytearray((total + 7) // 8)

    # --skip-covered uses only the polygon layers actually in this pass. The
    # bool(cover_layers) guard is essential: with no polygon layers the
    # all-layers rule would be all([]) == True and skip EVERY tile.
    cover_layers = [layer for layer in layers if layer in POLYGON_LAYERS]
    do_skip = skip_covered and bool(cover_layers)
    if skip_covered and not cover_layers:
        print(f"[{pass_name}] --skip-covered: no polygon layers in this pass, running without it.")
    cover: dict[str, CoverIndex] = {layer: CoverIndex() for layer in cover_layers} if do_skip else {}

    resuming = resume and progress_path.exists() and meta_path.exists()
    if resuming:
        existing = json.loads(meta_path.read_text(encoding="utf-8"))
        if existing != meta:
            raise SystemExit(
                f"[{pass_name}] {output_dir} holds a checkpoint for different settings:\n"
                f"  existing:  {existing}\n  requested: {meta}\n"
                f"Pass --fresh to overwrite it, or use a different --output-dir."
            )
        buf = progress_path.read_bytes()
        done[: len(buf)] = buf[: len(done)]
        rebuild_seen(file_paths, seen, cover if do_skip else None)
        file_mode = "a"
    else:
        file_mode = "w"  # truncate

    already = sum(bin(b).count("1") for b in done)
    files = {layer: file_paths[layer].open(file_mode, encoding="utf-8") for layer in layers}
    if not resuming:
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        persist_bitset(progress_path, done)

    src = f"mask={mask_path.name}" if masked_tiles is not None else f"bbox={bbox}"
    print(
        f"[{pass_name}] layers={layers} window={TILE_SIZE}m step={step}m "
        f"workers={workers} rate={rate}/s {src}\n"
        f"  tiles: total={total:,} done={already:,} remaining={total - already:,}"
    )

    limiter = RateLimiter(rate)
    newly_done: list[int] = []
    start = time.monotonic()
    fetched = 0  # requests actually sent this run
    skipped = 0  # tiles short-circuited by --skip-covered this run

    def flush() -> None:
        # Order matters: features durable BEFORE their tiles are marked done.
        for fh in files.values():
            fh.flush()
            os.fsync(fh.fileno())
        for idx in newly_done:
            setbit(done, idx)
        persist_bitset(progress_path, done)
        newly_done.clear()

    def report() -> None:
        elapsed = time.monotonic() - start
        rps = fetched / elapsed if elapsed > 0 else 0
        finalized = already + fetched + skipped
        eta = (total - finalized) / rps if rps > 0 else float("inf")
        counts = " | ".join(f"{slug(l)}={len(s)}" for l, s in seen.items())
        extra = f" skipped={skipped:,}" if do_skip else ""
        print(
            f"  [{pass_name}] {finalized:,}/{total:,} ({100 * finalized / total:.1f}%) "
            f"{rps:.1f} req/s ETA {_fmt_duration(eta)}{extra} | {counts}"
        )

    def flush_and_report() -> None:
        flush()
        report()

    def handle(idx: int, features: list[dict]) -> None:
        for feature in features:
            layer = feature_layer(feature)
            if layer not in seen:
                continue  # unexpected layer in response, ignore
            ident = dedup_ident(feature)
            if ident and ident not in seen[layer]:
                seen[layer].add(ident)
                files[layer].write(json.dumps(feature, ensure_ascii=False) + "\n")
                if do_skip and layer in cover:
                    cover[layer].add(feature.get("geometry"))
        newly_done.append(idx)

    def covered(tile: str) -> bool:
        # ALL-LAYERS rule: skip only if the tile center is already inside a
        # known polygon of every polygon layer in this pass.
        xmin, ymin, xmax, ymax = (int(v) for v in tile.split(","))
        cx, cy = (xmin + xmax) // 2, (ymin + ymax) // 2
        return all(cover[layer].covers(cx, cy) for layer in cover_layers)

    def remaining():
        source = masked_tiles if masked_tiles is not None else generate_tiles(bbox, TILE_SIZE, step)
        for idx, tile in enumerate(source):
            if idx >= total:
                break
            if not getbit(done, idx):
                yield idx, tile

    tiles_iter = remaining()
    in_flight: dict = {}

    def next_fetchable():
        """Next tile that actually needs a request, marking covered tiles done as it goes."""
        nonlocal skipped
        for idx, tile in tiles_iter:
            if do_skip and covered(tile):
                newly_done.append(idx)
                skipped += 1
                if len(newly_done) >= flush_every:
                    flush_and_report()
                continue
            return idx, tile
        return None

    def submit_next(ex) -> bool:
        nxt = next_fetchable()
        if nxt is None:
            return False
        idx, tile = nxt
        in_flight[ex.submit(_fetch_tile, layers, idx, tile, limiter)] = idx
        return True

    interrupted = False
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for _ in range(workers * 4):  # keep the pool fed without buffering 10M futures
                if not submit_next(ex):
                    break
            while in_flight:
                try:
                    done_futs, _ = wait(list(in_flight), return_when=FIRST_COMPLETED)
                except KeyboardInterrupt:
                    interrupted = True
                    print(f"\n[{pass_name}] interrupted — cancelling queued work...")
                    for fut in list(in_flight):
                        fut.cancel()
                    in_flight.clear()
                    break
                for fut in done_futs:
                    idx = in_flight.pop(fut)
                    try:
                        _, features = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        print(f"  ! tile idx={idx} failed, leaving it for resume: {exc}")
                    else:
                        handle(idx, features)
                    fetched += 1
                    if len(newly_done) >= flush_every:
                        flush_and_report()
                    submit_next(ex)
    finally:
        flush()
        for fh in files.values():
            fh.close()

    if interrupted:
        print(f"[{pass_name}] checkpoint saved — re-run the same command to resume.")
        raise KeyboardInterrupt
    print(f"[{pass_name}] done.")
    for layer, s in seen.items():
        print(f"  {layer}: {len(s):,} unique features -> {file_paths[layer]}")

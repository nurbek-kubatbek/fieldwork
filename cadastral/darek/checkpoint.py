"""Resume machinery: the per-pass progress bitset, the pass-identity guard, and
rebuilding dedup state from already-written JSONL.

A pass marks each completed tile in a compact on-disk bitset (.{pass}.progress)
guarded by a .{pass}.meta.json identity. On resume, the dedup sets (and the
--skip-covered CoverIndex) are rebuilt from the JSONL so overlapping windows
never re-emit a feature, even across a crash. These functions form the
checkpoint API used by scan.py, so they have public names.
"""

import json
import os
from pathlib import Path

from .config import TILE_SIZE, dedup_ident


def getbit(buf: bytearray, i: int) -> int:
    return (buf[i >> 3] >> (i & 7)) & 1


def setbit(buf: bytearray, i: int) -> None:
    buf[i >> 3] |= 1 << (i & 7)


def persist_bitset(path: Path, buf: bytearray) -> None:
    """Atomically write the progress bitset (temp + os.replace) so a crash mid-write
    can't corrupt it — a torn checkpoint would be worse than a slightly stale one."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(buf)
    os.replace(tmp, path)


def pass_meta(
    bbox: tuple[int, int, int, int],
    step: int,
    layers: tuple[str, ...],
    mask_fp: dict | None = None,
    extra: dict | None = None,
) -> dict:
    """Identity of a scan pass — resume only continues if these match exactly.

    `mask_fp` is added only when a mask is in play, so pre-mask checkpoints (which
    have no "mask" key) still resume against an unmasked run of the same settings.
    `extra` (e.g. the CV-probe params) is likewise folded in only when provided, so
    plain runs keep the exact same meta they had before and still resume.
    """
    meta = {"bbox": list(bbox), "tile_size": TILE_SIZE, "step": step, "layers": list(layers)}
    if mask_fp is not None:
        meta["mask"] = mask_fp
    if extra:
        meta |= extra
    return meta


def mask_fingerprint(path: Path) -> dict:
    """Cheap identity of a mask file for the resume guard: change it -> resume refuses.

    Uses size+mtime rather than a content hash so it stays O(1) on large masks; the
    cost of a false "changed" (e.g. an identical regeneration) is only that the user
    must pass --fresh, which is the safe direction."""
    st = path.stat()
    return {"path": str(path), "size": st.st_size, "mtime": int(st.st_mtime)}


def rebuild_seen(
    file_paths: dict[str, Path],
    seen: dict[str, set],
    cover: "dict[str, CoverIndex] | None" = None,
) -> None:
    """Repopulate per-layer dedup sets from already-written JSONL, so a resumed run
    doesn't re-write features a pre-crash tile already captured (windows overlap).

    If `cover` is given, each polygon feature is also re-added to its layer's
    CoverIndex, so --skip-covered resumes with the same coverage it crashed with.
    """
    for layer, path in file_paths.items():
        if not path.exists():
            continue
        idx = cover.get(layer) if cover else None
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    feat = json.loads(line)
                except json.JSONDecodeError:
                    continue  # tolerate a torn last line from a hard crash
                ident = dedup_ident(feat)  # same fallback as handle(): id when natural key is null
                if ident:
                    seen[layer].add(ident)
                    if idx is not None:
                        idx.add(feat.get("geometry"))

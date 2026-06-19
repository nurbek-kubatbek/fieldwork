"""The darek.kg WMS network layer: a global rate limiter and one GetFeatureInfo call.

Isolated so the rest of the package is testable offline (stub fetch_features /
RateLimiter). Pure stdlib urllib — no requests/httpx dependency.
"""

import json
import threading
import time
import urllib.parse
import urllib.request

from .config import BASE_URL, CENTER_PX, IMG_SIZE, MAP_FILE


class RateLimiter:
    """Thread-safe ceiling on the aggregate request-START rate (requests/sec).

    Workers call wait() right before firing a request; it spaces request starts
    at least 1/rate apart across ALL threads, so --rate is a true global
    ceiling independent of --workers (8 workers at rate=5 still average 5 req/s,
    not 40). rate<=0 disables throttling. The lock is held only to reserve a
    slot, not during the sleep, so workers don't serialize on each other.
    """

    def __init__(self, rate: float):
        self.min_interval = 1.0 / rate if rate and rate > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start_at = max(now, self._next)
            self._next = start_at + self.min_interval
        delay = start_at - now
        if delay > 0:
            time.sleep(delay)


def fetch_features(
    layers: tuple[str, ...],
    bbox_str: str,
    limiter: "RateLimiter | None" = None,
    timeout: float = 15.0,
    retries: int = 2,
) -> list[dict]:
    """Fire one combined GetFeatureInfo request across all `layers`. Returns the GeoJSON features list.

    Raises on persistent failure (after `retries` retries) so the caller can
    tell "queried, nothing here" (empty list) apart from "request failed" — the
    latter must NOT be checkpointed as done, or a transient blip would silently
    leave a permanent hole in coverage.
    """
    layers_param = ",".join(layers)
    params = {
        "map": MAP_FILE,
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "REQUEST": "GetFeatureInfo",
        "LAYERS": layers_param,
        "QUERY_LAYERS": layers_param,
        "INFO_FORMAT": "application/json",
        "WITH_GEOMETRY": "true",
        "I": CENTER_PX,
        "J": CENTER_PX,
        "WIDTH": IMG_SIZE,
        "HEIGHT": IMG_SIZE,
        "CRS": "EPSG:3857",
        "BBOX": bbox_str,
        "FEATURE_COUNT": "10",
    }
    url = f"{BASE_URL}?{urllib.parse.urlencode(params)}"
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        if limiter is not None:
            limiter.wait()
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data.get("features") or []
        except Exception as exc:  # noqa: BLE001 — network/parse errors are all retryable here
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"request failed after {retries + 1} attempts for bbox={bbox_str}: {last_exc}")

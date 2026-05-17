"""HTTP layer with on-disk cache + throttling.

Why a disk cache: parsing is the part we'll iterate on. Caching raw HTML means
re-running the pipeline after a parser change costs zero network traffic, and
ufcstats.com pages are immutable for completed events.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import requests

CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "html_cache"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
MIN_INTERVAL_SEC = 1.0   # 1 req/sec ceiling
_last_request_at = 0.0


def _cache_path(url: str) -> Path:
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()
    # shard so the directory listing stays manageable
    return CACHE_DIR / h[:2] / f"{h}.html"


def fetch(url: str, force: bool = False, timeout: int = 30) -> str:
    """Return HTML for `url`, reading from disk cache when available."""
    global _last_request_at
    path = _cache_path(url)
    if path.exists() and not force:
        return path.read_text(encoding="utf-8", errors="replace")

    # throttle
    delta = time.monotonic() - _last_request_at
    if delta < MIN_INTERVAL_SEC:
        time.sleep(MIN_INTERVAL_SEC - delta)

    last_err: Exception | None = None
    for attempt in range(4):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            _last_request_at = time.monotonic()
            r.raise_for_status()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(r.text, encoding="utf-8")
            return r.text
        except requests.RequestException as e:
            last_err = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"failed to fetch {url}: {last_err}")


if __name__ == "__main__":
    html = fetch("http://ufcstats.com/statistics/events/completed?page=all")
    print(f"events index: {len(html):,} bytes, cached at {_cache_path(html and '...')}")

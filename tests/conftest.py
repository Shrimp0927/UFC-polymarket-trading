"""Test scaffold.

Critical isolation properties enforced here:

1. **No production DB.** Every test gets a fresh SQLite DB in a temp dir.
   We override `db.DB_PATH` via monkeypatch so even modules that close over
   the constant get the temp path.

2. **No real network.** `fetch.fetch` is monkeypatched to read from the
   on-disk HTML cache only. If a test asks for a URL that isn't cached,
   the test fails loudly rather than silently going to the internet.

3. **Cached HTML fixtures** are reused from the live cache. They're stable
   for completed UFCStats pages — those pages don't change.
"""

from __future__ import annotations

import hashlib
import sys
import sqlite3
from pathlib import Path

import pytest

# Make `scripts/` importable as a flat package without a __init__.py.
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

# Reuse the production HTML cache as a read-only fixture source.
PROD_HTML_CACHE = Path(__file__).resolve().parent.parent / "data" / "html_cache"


# ---------- DB isolation ---------------------------------------------------

@pytest.fixture
def temp_db_path(tmp_path, monkeypatch):
    """Point db.DB_PATH at a fresh SQLite file for the test."""
    import db as db_module
    p = tmp_path / "test.sqlite"
    monkeypatch.setattr(db_module, "DB_PATH", p)
    return p


@pytest.fixture
def conn(temp_db_path):
    """A connected DB with the full schema applied."""
    import db as db_module
    c = db_module.connect(temp_db_path)
    yield c
    c.close()


# ---------- Network isolation: fetch() reads only from cache ---------------

@pytest.fixture
def offline_fetch(monkeypatch):
    """Replace fetch.fetch so it ONLY returns cached HTML. Loud failure
    on cache miss so tests don't accidentally hit the network."""
    import fetch as fetch_module

    def _cache_path(url: str) -> Path:
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return PROD_HTML_CACHE / h[:2] / f"{h}.html"

    def offline_fetch(url: str, force: bool = False, timeout: int = 30) -> str:
        path = _cache_path(url)
        if not path.exists():
            raise RuntimeError(
                f"offline_fetch: cache miss for {url}\n"
                f"  expected at {path}\n"
                f"  tests must NOT go to the network — add a fixture or "
                f"warm the cache."
            )
        return path.read_text(encoding="utf-8", errors="replace")

    monkeypatch.setattr(fetch_module, "fetch", offline_fetch)
    # Also patch the symbols already-imported by callers
    for mod_name in ("parse_events", "parse_event", "parse_fight",
                     "parse_fighter", "parse_bfo"):
        mod = sys.modules.get(mod_name)
        if mod and hasattr(mod, "fetch"):
            monkeypatch.setattr(mod, "fetch", offline_fetch)
    return offline_fetch


# ---------- Convenience: load a specific cached HTML file ------------------

def load_cached(url: str) -> str:
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()
    path = PROD_HTML_CACHE / h[:2] / f"{h}.html"
    return path.read_text(encoding="utf-8", errors="replace")


@pytest.fixture
def load_html():
    """Function fixture: load_html(url) → str."""
    return load_cached

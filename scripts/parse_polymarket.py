"""Polymarket Gamma API → markets table.

Each Gamma "market" is a binary contract with 2 outcomes. We write **one
markets row per outcome**, keyed by the outcome's `clobTokenId` (which is
what the CLOB price/trade APIs key on). The full Gamma JSON is stashed in
`raw_payload` so we can re-derive `market_type` later without re-fetching.

Matching to a `fight_uid` happens in Phase 2c (parse_polymarket isn't aware
of UFCStats — keeps the source code source-isolated).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from typing import Iterator

import requests

from db import connect

GAMMA_BASE = "https://gamma-api.polymarket.com"
SOURCE = "polymarket"
HEADERS = {"User-Agent": "Mozilla/5.0 (ufc-data-pipeline)"}
PAGE_SIZE = 100
PAGE_PAUSE_SEC = 0.4

# Question-text → market_type. Order matters: more specific patterns first.
# Anything that isn't tied to a single fight outcome (parlays, scheduling,
# champion-next markets) is labeled 'meta' / 'parlay' so analysis can filter
# them out cleanly.
_PATTERNS = [
    (re.compile(r"be decided by any other method", re.I),  "method_other"),
    (re.compile(r"win by ko\s*(?:/|or)\s*tko", re.I),      "method_ko_or_tko"),
    (re.compile(r"\bwin by ko\b", re.I),                   "method_ko"),
    (re.compile(r"\bwin by tko\b", re.I),                  "method_tko"),
    (re.compile(r"win by submission", re.I),               "method_sub"),
    (re.compile(r"win by points", re.I),                   "method_dec"),
    (re.compile(r"win by (?:unanimous|split|majority) decision", re.I), "method_dec"),
    (re.compile(r"win by decision", re.I),                 "method_dec"),
    (re.compile(r"go the distance|fight go the distance", re.I), "distance"),
    (re.compile(r"in round \d|win in round \d|round \d finish", re.I), "round_finish"),
    (re.compile(r"\bparlay\b", re.I),                      "parlay"),
    (re.compile(r"will .+ fight .+ (?:next|in \d{4}|by \w+)", re.I), "meta"),
    (re.compile(r"will .+ be the .*?(?:next|new|champion)", re.I), "meta"),
    (re.compile(r"date announced", re.I),                  "meta"),
    (re.compile(r"will .+ attend", re.I),                  "meta"),
    (re.compile(r"will .+ fight (?:happen|take place)", re.I), "scheduling"),
    (re.compile(r"canceled\?|cancelled\?", re.I),          "scheduling"),
    (re.compile(r"\bvs\.?\b", re.I),                       "moneyline"),  # catch-all
]


def _classify(question: str) -> str:
    for pat, label in _PATTERNS:
        if pat.search(question or ""):
            return label
    return "unknown"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _safe_json(text: str | None):
    """Polymarket double-encodes some array fields as JSON strings."""
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None


def iter_events(tag_slug: str = "ufc",
                page_size: int = PAGE_SIZE) -> Iterator[dict]:
    """Paginate through every event with the given tag."""
    offset = 0
    while True:
        url = (f"{GAMMA_BASE}/events"
               f"?tag_slug={tag_slug}&limit={page_size}&offset={offset}")
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                r = requests.get(url, headers=HEADERS, timeout=30)
                r.raise_for_status()
                batch = r.json()
                break
            except requests.RequestException as e:
                last_err = e
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"gamma fetch failed: {last_err}")

        if not batch:
            return
        for ev in batch:
            yield ev
        if len(batch) < page_size:
            return    # last page
        offset += page_size
        time.sleep(PAGE_PAUSE_SEC)


def _market_resolution(price_str: str | None, market_closed: bool) -> str | None:
    """For a single outcome: 'yes' if it won, 'no' if it lost, None otherwise."""
    if not market_closed:
        return None
    try:
        p = float(price_str)
    except (TypeError, ValueError):
        return None
    if p >= 0.999:
        return "yes"
    if p <= 0.001:
        return "no"
    return None        # ambiguous / 50-50 resolution


def upsert_market(conn, event: dict, market: dict) -> int:
    """Write one row per outcome. Returns number of rows touched."""
    outcomes = _safe_json(market.get("outcomes"))
    tokens   = _safe_json(market.get("clobTokenIds"))
    prices   = _safe_json(market.get("outcomePrices")) or []
    if not outcomes or not tokens or len(outcomes) != len(tokens):
        return 0

    question = market.get("question") or ""
    market_type = _classify(question)
    payload = json.dumps(
        {
            "polymarket_event": {
                "id": event.get("id"),
                "slug": event.get("slug"),
                "ticker": event.get("ticker"),
                "title": event.get("title"),
                "startDate": event.get("startDate"),
                "endDate": event.get("endDate"),
                "volume": event.get("volume"),
            },
            "polymarket_market": market,
        },
        separators=(",", ":"),
    )
    closed = bool(market.get("closed"))

    n = 0
    for i, (outcome, token_id) in enumerate(zip(outcomes, tokens)):
        price = prices[i] if i < len(prices) else None
        resolution = _market_resolution(price, closed)
        conn.execute(
            """
            INSERT INTO markets (
                venue, venue_market_id, market_type, selection,
                question_text, opens_at, closes_at,
                resolution, raw_payload, scraped_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (venue, venue_market_id, selection) DO UPDATE SET
                market_type   = excluded.market_type,
                question_text = excluded.question_text,
                opens_at      = excluded.opens_at,
                closes_at     = excluded.closes_at,
                resolution    = excluded.resolution,
                raw_payload   = excluded.raw_payload,
                scraped_at    = excluded.scraped_at
            """,
            (
                SOURCE,
                str(token_id),
                market_type,
                (outcome or "").strip().lower(),
                question,
                market.get("startDate"),
                market.get("endDate"),
                resolution,
                payload,
                _now(),
            ),
        )
        n += 1
    return n


def run(limit_events: int | None = None) -> None:
    conn = connect()
    n_events = n_markets = n_rows = 0
    for ev in iter_events():
        n_events += 1
        for m in ev.get("markets", []):
            rows = upsert_market(conn, ev, m)
            n_rows += rows
            n_markets += 1
        conn.commit()
        if n_events % 25 == 0:
            print(f"  ... {n_events} events / {n_markets} markets / {n_rows} rows")
        if limit_events and n_events >= limit_events:
            break
    conn.close()
    print(f"done: {n_events} events, {n_markets} markets, {n_rows} rows written")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-events", type=int, default=None)
    args = ap.parse_args()
    run(limit_events=args.limit_events)

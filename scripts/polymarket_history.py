"""Backfill price history per Polymarket token into `quotes`.

Polymarket's CLOB `/prices-history` endpoint returns `[{t, p}]` arrays — one
midpoint per timestamp. Known gotcha: **resolved markets only return data at
≥12-hour fidelity** (sub-12h granularity is empty). So we request
`fidelity=720` (12 minutes between samples — server rounds to 12h for closed
markets, gives us full resolution for live ones).

Resumability: a market is "done" if we already have ≥1 row in `quotes` for
its `market_uid` AND the latest `captured_at` is past its `closes_at`.
(For still-open markets we always refresh.)

Lock-tolerance: each market is a brief INSERT batch wrapped in
BEGIN IMMEDIATE with retries — so we can run while the UFCStats backfill
is still writing to other tables.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
import time

import requests

from db import connect

CLOB_BASE = "https://clob.polymarket.com"
SOURCE = "polymarket"
HEADERS = {"User-Agent": "Mozilla/5.0 (ufc-data-pipeline)"}
REQ_PAUSE_SEC = 0.3      # ~3 req/sec
FIDELITY_MIN = 720       # play nice with the 12h-min-on-resolved bug


def fetch_history(token_id: str, fidelity: int = FIDELITY_MIN) -> list[dict]:
    url = (f"{CLOB_BASE}/prices-history"
           f"?market={token_id}&interval=all&fidelity={fidelity}")
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            return r.json().get("history") or []
        except requests.RequestException as e:
            last_err = e
            time.sleep(2 ** attempt)
    print(f"  ! history fetch failed for {token_id[:20]}…: {last_err}",
          file=sys.stderr)
    return []


def _ts_to_iso(unix_t: int) -> str:
    return dt.datetime.fromtimestamp(unix_t, dt.timezone.utc) \
        .isoformat(timespec="seconds")


def _commit_with_retry(conn: sqlite3.Connection, rows: list[tuple],
                       insert_sql: str, attempts: int = 6) -> None:
    """Wrap a write batch in BEGIN IMMEDIATE; retry on `database is locked`."""
    for i in range(attempts):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(insert_sql, rows)
            conn.commit()
            return
        except sqlite3.OperationalError as e:
            try:
                conn.rollback()
            except sqlite3.OperationalError:
                pass
            if "locked" not in str(e).lower() or i == attempts - 1:
                raise
            time.sleep(0.5 * (2 ** i))


def already_done(conn: sqlite3.Connection, market_uid: int,
                 closes_at: str | None) -> bool:
    """Skip if we have history past the market's close time (i.e. resolved)."""
    if not closes_at:
        return False
    row = conn.execute(
        "SELECT MAX(captured_at) FROM quotes WHERE market_uid=?", (market_uid,)
    ).fetchone()
    if not row or not row[0]:
        return False
    # both are ISO-ish strings; lex compare works
    return row[0] >= closes_at[:19]


def run(limit_markets: int | None = None, only_market_type: str | None = None,
        refresh: bool = False) -> None:
    conn = connect()

    where = ["venue = 'polymarket'"]
    if only_market_type:
        where.append(f"market_type = '{only_market_type}'")
    sql = (f"SELECT market_uid, venue_market_id, closes_at, market_type, "
           f"       question_text "
           f"FROM markets WHERE {' AND '.join(where)} ORDER BY market_uid")
    markets = conn.execute(sql).fetchall()
    if limit_markets:
        markets = markets[:limit_markets]
    print(f"[clob-history] {len(markets)} polymarket markets to consider")

    skipped = 0
    fetched = 0
    empty = 0
    rows_written = 0

    insert_sql = (
        "INSERT OR REPLACE INTO quotes "
        "(market_uid, captured_at, mid) VALUES (?, ?, ?)"
    )

    for i, (market_uid, token_id, closes_at, mtype, q) in enumerate(markets, 1):
        if not refresh and already_done(conn, market_uid, closes_at):
            skipped += 1
            continue

        history = fetch_history(token_id)
        if not history:
            empty += 1
        else:
            rows = [(market_uid, _ts_to_iso(int(p["t"])), float(p["p"]))
                    for p in history if "t" in p and "p" in p]
            if rows:
                _commit_with_retry(conn, rows, insert_sql)
                fetched += 1
                rows_written += len(rows)

        if i % 100 == 0:
            print(f"  ... {i}/{len(markets)}  fetched={fetched} "
                  f"empty={empty} skipped={skipped} rows={rows_written}")
        time.sleep(REQ_PAUSE_SEC)

    print(f"[clob-history] done: fetched={fetched} markets, "
          f"{rows_written} quote rows, empty={empty}, skipped={skipped}")
    conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-markets", type=int, default=None)
    ap.add_argument("--market-type", default=None,
                    help="restrict to one market_type, e.g. 'moneyline'")
    ap.add_argument("--refresh", action="store_true",
                    help="re-fetch even if we already have closing data")
    args = ap.parse_args()
    run(limit_markets=args.limit_markets,
        only_market_type=args.market_type,
        refresh=args.refresh)


if __name__ == "__main__":
    main()

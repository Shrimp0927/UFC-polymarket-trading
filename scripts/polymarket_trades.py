"""Polymarket /trades scraper → trades_public.

Uses the public Data API:  GET https://data-api.polymarket.com/trades
  ?market=<conditionId>&limit=500&offset=<N>

One conditionId returns trades for both outcomes; we route each trade to the
correct `market_uid` via the trade's `asset` field (= token_id = our
`venue_market_id`).

Resumable: trades_public PK is (market_uid, venue_trade_id) and we use
`INSERT OR IGNORE`, so re-runs are no-ops on already-stored trades.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Iterator

import requests

from db import connect

DATA_API_BASE = "https://data-api.polymarket.com"
SOURCE = "polymarket"
HEADERS = {"User-Agent": "Mozilla/5.0 (ufc-data-pipeline)"}
PAGE_SIZE = 500
PAGE_PAUSE_SEC = 0.3


@dataclass
class _TradeRow:
    market_uid: int
    venue_trade_id: str
    trade_at: str           # ISO with tz
    price: float
    size: float
    side: str | None
    taker_address: str | None


def _ts_to_iso(unix_t: int) -> str:
    return dt.datetime.fromtimestamp(int(unix_t), dt.timezone.utc) \
        .isoformat(timespec="seconds")


def _trade_to_row(trade: dict, market_uid: int | None) -> _TradeRow | None:
    """Map one raw /trades record to a trades_public row. Returns None when
    the trade's asset doesn't map to any market we know about."""
    if market_uid is None:
        return None
    return _TradeRow(
        market_uid=market_uid,
        venue_trade_id=trade["transactionHash"],
        trade_at=_ts_to_iso(trade["timestamp"]),
        price=float(trade["price"]),
        size=float(trade["size"]),
        side=trade.get("side"),
        taker_address=trade.get("proxyWallet"),
    )


def iter_conditions(conn) -> Iterator[tuple[str, dict[str, int]]]:
    """For every distinct Polymarket conditionId in the markets table, yield
    `(conditionId, {asset_token_id: market_uid, ...})`. The asset map covers
    both outcomes for that condition.
    """
    rows = conn.execute(
        "SELECT market_uid, venue_market_id, raw_payload "
        "FROM markets WHERE venue=?", (SOURCE,)
    ).fetchall()
    groups: dict[str, dict[str, int]] = defaultdict(dict)
    for market_uid, token_id, payload in rows:
        try:
            cond = json.loads(payload)["polymarket_market"].get("conditionId")
        except (TypeError, ValueError, KeyError):
            continue
        if cond:
            groups[cond][token_id] = market_uid
    yield from groups.items()


def fetch_trades_for_condition(condition_id: str,
                               limit: int = PAGE_SIZE,
                               max_pages: int = 200) -> list[dict]:
    """Paginate /trades for one conditionId. Stops when a page is short."""
    out: list[dict] = []
    for page in range(max_pages):
        url = (f"{DATA_API_BASE}/trades"
               f"?market={condition_id}&limit={limit}&offset={page * limit}")
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                r = requests.get(url, headers=HEADERS, timeout=30)
                r.raise_for_status()
                batch = r.json() or []
                break
            except requests.RequestException as e:
                last_err = e
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"trades fetch failed: {last_err}")
        if not batch:
            return out
        out.extend(batch)
        if len(batch) < limit:
            return out
        time.sleep(PAGE_PAUSE_SEC)
    return out


def _write_rows(conn, rows: list[_TradeRow]) -> int:
    if not rows:
        return 0
    cur = conn.executemany(
        """INSERT OR IGNORE INTO trades_public
           (market_uid, venue_trade_id, trade_at, price, size, side,
            taker_address)
           VALUES (?,?,?,?,?,?,?)""",
        [(r.market_uid, r.venue_trade_id, r.trade_at, r.price, r.size,
          r.side, r.taker_address) for r in rows],
    )
    return cur.rowcount


def run(fetch_fn: Callable[..., list[dict]] | None = None,
        limit_conditions: int | None = None) -> None:
    """Walk conditions, fetch trades, write rows. `fetch_fn` overridable for
    tests."""
    if fetch_fn is None:
        fetch_fn = fetch_trades_for_condition
    conn = connect()
    conditions = list(iter_conditions(conn))
    if limit_conditions:
        conditions = conditions[:limit_conditions]
    print(f"[trades] {len(conditions)} polymarket conditions to consider")

    total_inserted = 0
    n_with_trades = 0
    for i, (cond, asset_map) in enumerate(conditions, 1):
        try:
            trades = fetch_fn(cond)
        except Exception as e:
            print(f"  ! {cond}: {e}", file=sys.stderr)
            continue
        if not trades:
            continue
        rows: list[_TradeRow] = []
        for tr in trades:
            row = _trade_to_row(tr, asset_map.get(tr.get("asset")))
            if row is not None:
                rows.append(row)
        inserted = _write_rows(conn, rows)
        if inserted:
            n_with_trades += 1
            total_inserted += inserted
        if i % 50 == 0:
            conn.commit()
            print(f"  ... {i}/{len(conditions)}  inserted={total_inserted}")
    conn.commit()
    print(f"[trades] done: {total_inserted} new rows across "
          f"{n_with_trades} conditions")
    conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-conditions", type=int, default=None)
    args = ap.parse_args()
    run(limit_conditions=args.limit_conditions)


if __name__ == "__main__":
    main()

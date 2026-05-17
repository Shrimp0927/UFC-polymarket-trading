"""Data-quality probes for the moneyline efficiency analysis.

- contamination_stats: how many of our "closing" quotes are at-or-after market close
- monthly_activity:    PM UFC market+event count per month (regime change visibility)
- regime_partition:    pre vs post the Nov-13-2025 TKO/Polymarket partnership
"""

from __future__ import annotations

from analysis.strategy import (
    fetch_resolved_pm_moneyline_rows,
    walk_forward_by_date,
)

# The TKO + Polymarket "Official Prediction Market Partner" announcement date.
PARTNERSHIP_DATE = "2025-11-13"


def contamination_stats(conn) -> dict:
    """Return % of latest PM moneyline quotes captured at-or-after market close.

    {'total': n, 'at_or_after_close': k, 'pct_at_or_after_close': 100*k/n}
    """
    sql = """
    WITH last_q AS (
        SELECT market_uid, MAX(captured_at) AS captured_at
        FROM quotes GROUP BY market_uid
    )
    SELECT (julianday(m.closes_at) - julianday(lq.captured_at)) * 24.0 AS hrs_before
    FROM markets m
    JOIN last_q lq ON lq.market_uid = m.market_uid
    WHERE m.venue='polymarket' AND m.market_type='moneyline'
      AND m.resolution IN ('yes','no')
      AND m.closes_at IS NOT NULL
    """
    hrs = [r[0] for r in conn.execute(sql) if r[0] is not None]
    total = len(hrs)
    after = sum(1 for h in hrs if h < 0)
    return {
        "total": total,
        "at_or_after_close": after,
        "pct_at_or_after_close": (after * 100.0 / total) if total else 0.0,
    }


def monthly_activity(conn) -> list[dict]:
    """Return PM moneyline market + distinct-event count per month."""
    sql = """
    SELECT strftime('%Y-%m', closes_at) AS ym,
           COUNT(*) AS n_markets,
           COUNT(DISTINCT json_extract(raw_payload,
                                       '$.polymarket_event.id')) AS n_events
    FROM markets
    WHERE venue='polymarket' AND market_type='moneyline'
      AND closes_at IS NOT NULL
    GROUP BY ym ORDER BY ym
    """
    return [{"yyyy_mm": ym, "n_markets": nm, "n_events": ne}
            for ym, nm, ne in conn.execute(sql)]


def monthly_trade_activity(conn) -> list[dict]:
    """Return PM moneyline trade count + dollar volume per month."""
    sql = """
    SELECT strftime('%Y-%m', t.trade_at) AS ym,
           COUNT(*) AS n_trades,
           SUM(t.size * t.price) AS dollar_vol
    FROM trades_public t
    JOIN markets m ON m.market_uid=t.market_uid
    WHERE m.venue='polymarket' AND m.market_type='moneyline'
    GROUP BY ym ORDER BY ym
    """
    return [{"yyyy_mm": ym, "n_trades": nt, "dollar_vol": dv or 0.0}
            for ym, nt, dv in conn.execute(sql)]


def regime_partition(conn, *, hours_before_close: float = 120
                     ) -> tuple[list, list]:
    """Split the resolved PM moneyline sample at Nov 13, 2025.

    Returns (pre_partnership, post_partnership) — each a list of
    (closes_at, mid, outcome) rows."""
    rows = fetch_resolved_pm_moneyline_rows(
        conn, hours_before_close=hours_before_close)
    return walk_forward_by_date(rows, split_date=PARTNERSHIP_DATE)

"""Strategy backtest — the naive favorite-buying moneyline strategy.

For each PM moneyline market whose closing-midpoint forecast ≥ threshold,
simulate buying 1 token at price = forecast + half_spread. Outcome pays $1
on yes, $0 on no.

All metrics in `StrategyResult` are derived in this file and tested in
tests/test_strategy.py. No claim in the findings deck should appear without
being reproducible from one of these functions.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Iterable

from analysis.stats import wilson_lcl


@dataclass
class StrategyResult:
    """Backtest result for one (threshold, cutoff, spread) configuration."""
    threshold:           float
    spread_cents:        float
    n_bets:              int
    wins:                int
    win_rate:            float
    win_rate_wilson_lcl: float
    avg_forecast:        float
    avg_fill_price:      float
    ev_per_token:        float           # win_rate − avg_fill
    ev_per_token_lcl:    float           # wilson_lcl − avg_fill   (pessimistic)
    mean_roi:            float           # mean of per-bet (pnl / capital)
    std_roi:             float
    sharpe_per_bet:      float           # mean_roi / std_roi
    total_pnl_unit_stake: float          # sum of (1 - fill) if win else -fill, per token
    total_capital_unit_stake: float      # sum of fill prices (capital risked per token)


# ---------- pure backtest --------------------------------------------------

def backtest_favorites(forecasts: list[float], outcomes: list[int],
                       *, threshold: float, spread_cents: float
                       ) -> StrategyResult | None:
    """Buy 1 token per forecast ≥ threshold at fill = forecast + half-spread.

    Returns None if no bets qualify."""
    half_spread = (spread_cents / 100.0) / 2.0
    bets = [(p, y) for p, y in zip(forecasts, outcomes) if p >= threshold]
    if not bets:
        return None
    n = len(bets)
    wins = sum(y for _, y in bets)
    win_rate = wins / n
    avg_fc = sum(p for p, _ in bets) / n
    avg_fill = avg_fc + half_spread
    # capped at 0.999 — you can't pay more than $1 for a $1-cap token
    avg_fill = min(0.999, avg_fill)

    # Per-bet pnls and ROI (for variance / sharpe)
    pnls = []           # dollar pnl per token (assumes 1 token bought)
    capitals = []       # capital at risk per token
    rois = []           # pnl / capital
    for p, y in bets:
        fill = min(0.999, p + half_spread)
        pnl_per_token = (1.0 - fill) if y == 1 else -fill
        pnls.append(pnl_per_token)
        capitals.append(fill)
        rois.append(pnl_per_token / fill)
    mean_roi = sum(rois) / n
    std_roi = statistics.pstdev(rois) if n >= 2 else 0.0
    sharpe = (mean_roi / std_roi) if std_roi > 0 else 0.0

    ev_token = win_rate - avg_fill
    win_lcl = wilson_lcl(wins, n)
    ev_lcl = win_lcl - avg_fill

    return StrategyResult(
        threshold=threshold,
        spread_cents=spread_cents,
        n_bets=n,
        wins=wins,
        win_rate=win_rate,
        win_rate_wilson_lcl=win_lcl,
        avg_forecast=avg_fc,
        avg_fill_price=avg_fill,
        ev_per_token=ev_token,
        ev_per_token_lcl=ev_lcl,
        mean_roi=mean_roi,
        std_roi=std_roi,
        sharpe_per_bet=sharpe,
        total_pnl_unit_stake=sum(pnls),
        total_capital_unit_stake=sum(capitals),
    )


def strategy_sweep(forecasts: list[float], outcomes: list[int],
                   *, thresholds: Iterable[float], spread_cents: float
                   ) -> list[StrategyResult]:
    """Run backtest_favorites at multiple thresholds; drop empty results."""
    out: list[StrategyResult] = []
    for t in thresholds:
        r = backtest_favorites(forecasts, outcomes, threshold=t,
                               spread_cents=spread_cents)
        if r is not None:
            out.append(r)
    return out


# ---------- walk-forward splits ------------------------------------------

def walk_forward_by_count(rows, n_splits: int = 2) -> list[list]:
    """Split a chronologically-sorted iterable into n_splits roughly-equal chunks.

    Extra rows go to the earlier chunks. Input must already be sorted oldest→newest.
    """
    rows = list(rows)
    n = len(rows)
    base, extra = divmod(n, n_splits)
    out: list[list] = []
    start = 0
    for i in range(n_splits):
        size = base + (1 if i < extra else 0)
        out.append(rows[start:start + size])
        start += size
    return out


def walk_forward_by_date(rows, *, split_date: str) -> tuple[list, list]:
    """Split rows into (pre, post) at the given ISO date.

    `rows` must have the date as the first element. `pre` is strictly BEFORE
    split_date; `post` is on or after."""
    pre, post = [], []
    for r in rows:
        date = r[0][:10] if isinstance(r[0], str) else r[0]
        if date < split_date:
            pre.append(r)
        else:
            post.append(r)
    return pre, post


def fetch_resolved_pm_moneyline_rows(conn, *, hours_before_close: float = 0
                                     ) -> list[tuple[str, float, int]]:
    """Pull (close_date, forecast_mid, outcome) rows sorted chronologically.
    Used as the canonical "ordered sample" for walk-forward analyses."""
    sql = """
    WITH eligible AS (
        SELECT q.market_uid, q.mid, q.captured_at, m.closes_at
        FROM quotes q JOIN markets m ON m.market_uid=q.market_uid
        WHERE m.venue='polymarket' AND m.market_type='moneyline'
          AND m.resolution IN ('yes','no') AND m.closes_at IS NOT NULL
          AND q.mid IS NOT NULL
          AND (julianday(m.closes_at) - julianday(q.captured_at)) * 24.0 >= ?
    ),
    latest AS (SELECT market_uid, MAX(captured_at) AS captured_at
               FROM eligible GROUP BY market_uid)
    SELECT m.closes_at, e.mid, m.resolution
    FROM eligible e JOIN latest l USING (market_uid)
    JOIN markets m ON m.market_uid = e.market_uid
    WHERE l.captured_at = e.captured_at
    ORDER BY m.closes_at
    """
    rows = []
    for closes_at, mid, res in conn.execute(sql, (hours_before_close,)):
        rows.append((closes_at, float(mid), 1 if res == "yes" else 0))
    return rows

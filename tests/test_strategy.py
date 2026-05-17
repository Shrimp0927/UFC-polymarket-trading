"""TDD for analysis.strategy — the naive-favorite backtest.

Pure-function tests with synthetic forecasts/outcomes; one integration test
seeded into the DB fixture for end-to-end.
"""

from __future__ import annotations

import math
import pytest


# ---------- backtest_favorites (pure) -------------------------------------

def test_backtest_favorites_basic_metrics():
    """3 winning bets at 0.85/0.90/0.95 with no spread → trivially computable."""
    from analysis.strategy import backtest_favorites
    forecasts = [0.85, 0.90, 0.95, 0.50, 0.30]
    outcomes  = [1,    1,    1,    1,    0]
    r = backtest_favorites(forecasts, outcomes, threshold=0.80, spread_cents=0.0)
    assert r.n_bets == 3
    assert r.wins == 3
    assert r.win_rate == 1.0
    assert math.isclose(r.avg_fill_price, 0.90)   # mean of 0.85,0.90,0.95
    assert math.isclose(r.ev_per_token, 0.10)     # 1.0 − 0.90


def test_backtest_favorites_applies_half_spread():
    """2¢ round-trip spread = 1¢ half added to fill."""
    from analysis.strategy import backtest_favorites
    forecasts = [0.80, 0.80, 0.80]
    outcomes  = [1, 1, 0]
    r = backtest_favorites(forecasts, outcomes, threshold=0.80, spread_cents=2.0)
    assert math.isclose(r.avg_fill_price, 0.81)   # 0.80 + 0.01 half-spread
    # win_rate = 2/3, ev = 2/3 - 0.81
    assert math.isclose(r.win_rate, 2/3)
    assert math.isclose(r.ev_per_token, 2/3 - 0.81)


def test_backtest_favorites_wilson_lcl_is_strictly_below_point_estimate():
    """The pessimistic EV (Wilson LCL of win rate) is always ≤ point EV."""
    from analysis.strategy import backtest_favorites
    forecasts = [0.80] * 50
    outcomes  = [1] * 47 + [0] * 3
    r = backtest_favorites(forecasts, outcomes, threshold=0.80, spread_cents=0.0)
    assert r.ev_per_token_lcl < r.ev_per_token
    # Wilson LCL of 47/50 is ~0.83; EV LCL = 0.83 - 0.80 ≈ +0.03
    assert -0.02 < r.ev_per_token_lcl < 0.05


def test_backtest_favorites_returns_none_when_no_bets():
    from analysis.strategy import backtest_favorites
    forecasts = [0.50, 0.60, 0.70]
    outcomes  = [1, 0, 1]
    assert backtest_favorites(forecasts, outcomes, threshold=0.99,
                              spread_cents=0.0) is None


def test_backtest_favorites_excludes_below_threshold():
    """Bets strictly below threshold are not included."""
    from analysis.strategy import backtest_favorites
    forecasts = [0.79, 0.80, 0.81]
    outcomes  = [1, 1, 1]
    r = backtest_favorites(forecasts, outcomes, threshold=0.80, spread_cents=0.0)
    assert r.n_bets == 2   # only 0.80 and 0.81 qualify (≥ threshold)


def test_backtest_favorites_per_bet_pnl_correct():
    """Per-bet $ pnl assuming $1 bet at fill price."""
    from analysis.strategy import backtest_favorites
    forecasts = [0.80, 0.80]
    outcomes  = [1, 0]
    r = backtest_favorites(forecasts, outcomes, threshold=0.80, spread_cents=0.0)
    # bet $0.80 each; win pays $1, lose pays $0
    # win: +$0.20, lose: -$0.80; total = -$0.60 over 2 bets
    # mean pnl per token = -0.30; mean ROI on capital = ?
    # avg capital risked = $0.80; mean pnl/capital = -0.30/0.80 = -0.375
    assert math.isclose(r.mean_roi, -0.375)


# ---------- strategy_sweep -----------------------------------------------

def test_strategy_sweep_returns_one_result_per_threshold():
    from analysis.strategy import strategy_sweep
    forecasts = [0.5] * 20 + [0.75] * 20 + [0.95] * 20
    outcomes  = [1, 0] * 30
    results = strategy_sweep(forecasts, outcomes,
                             thresholds=[0.5, 0.75, 0.95],
                             spread_cents=0.0)
    assert len(results) == 3
    assert [r.threshold for r in results] == [0.5, 0.75, 0.95]


def test_strategy_sweep_skips_empty_thresholds():
    """Thresholds with zero qualifying bets return None and are omitted from results."""
    from analysis.strategy import strategy_sweep
    forecasts = [0.5, 0.6, 0.7]
    outcomes  = [1, 0, 1]
    results = strategy_sweep(forecasts, outcomes,
                             thresholds=[0.5, 0.95],   # 0.95 has zero bets
                             spread_cents=0.0)
    assert len(results) == 1
    assert results[0].threshold == 0.5


# ---------- walk-forward splits ------------------------------------------

def test_walk_forward_by_count_returns_n_equal_chunks():
    from analysis.strategy import walk_forward_by_count
    rows = [(f"2024-01-{i:02d}", 0.5, 1) for i in range(1, 11)]
    halves = walk_forward_by_count(rows, n_splits=2)
    assert len(halves) == 2
    assert len(halves[0]) == 5
    assert len(halves[1]) == 5


def test_walk_forward_by_count_three_splits_uneven_handled():
    """11 rows into 3 splits → 4, 4, 3 (extras into earlier chunks)."""
    from analysis.strategy import walk_forward_by_count
    rows = [(f"2024-01-{i:02d}", 0.5, 1) for i in range(1, 12)]
    chunks = walk_forward_by_count(rows, n_splits=3)
    assert [len(c) for c in chunks] == [4, 4, 3]


def test_walk_forward_by_date_splits_at_threshold_inclusive():
    """split_date='2024-07-01' → pre is rows BEFORE that date, post is on or after."""
    from analysis.strategy import walk_forward_by_date
    rows = [
        ("2024-01-01", 0.5, 1),
        ("2024-06-30", 0.6, 0),
        ("2024-07-01", 0.7, 1),
        ("2024-12-01", 0.8, 1),
    ]
    pre, post = walk_forward_by_date(rows, split_date="2024-07-01")
    assert len(pre) == 2     # Jan 1 + June 30
    assert len(post) == 2    # July 1 + Dec 1


def test_walk_forward_by_date_handles_no_rows_on_each_side():
    from analysis.strategy import walk_forward_by_date
    rows = [("2024-01-01", 0.5, 1)]
    pre, post = walk_forward_by_date(rows, split_date="2099-01-01")
    assert len(pre) == 1 and len(post) == 0
    pre, post = walk_forward_by_date(rows, split_date="2000-01-01")
    assert len(pre) == 0 and len(post) == 1



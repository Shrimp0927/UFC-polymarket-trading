"""Pure stat helpers used by the Phase 4 efficiency probes.

No DB, no I/O. Every function is tested under tests/ against closed-form
cases (test_efficiency_stats.py and test_wilson.py).

Notation:
  p̂  forecast probability that outcome = 1
  y   realized binary outcome
  ō   base rate = mean(outcomes)
"""

from __future__ import annotations

import math
from collections import defaultdict


# ---------------------------------------------------------------------------

def brier_score(forecasts: list[float], outcomes: list[int]) -> float:
    """Mean squared error of binary probability forecasts."""
    if not forecasts or len(forecasts) != len(outcomes):
        raise ValueError("forecasts and outcomes must be non-empty and same length")
    return sum((p - y) ** 2 for p, y in zip(forecasts, outcomes)) / len(forecasts)


def murphy_decomposition(forecasts: list[float], outcomes: list[int],
                         n_bins: int = 10) -> dict:
    """Murphy's decomposition: Brier = reliability − resolution + uncertainty.

    - reliability ≥ 0 : calibration error within bins. Lower is better.
    - resolution  ≥ 0 : how much bin means depart from base rate. Higher is better.
    - uncertainty     : ō(1−ō), property of the data, not the forecaster.

    Also returns:
    - brier        : sum check (rel − res + unc).
    - brier_skill  : 1 − Brier / Uncertainty.
                     0 if forecaster ties the base-rate predictor;
                     1 for a perfect oracle; negative if worse than base rate.
    """
    if not forecasts or len(forecasts) != len(outcomes):
        raise ValueError("forecasts and outcomes must be non-empty and same length")
    N = len(forecasts)
    base_rate = sum(outcomes) / N
    uncertainty = base_rate * (1 - base_rate)

    bins: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for p, y in zip(forecasts, outcomes):
        b = min(n_bins - 1, max(0, int(p * n_bins)))
        bins[b].append((p, y))

    reliability = 0.0
    resolution = 0.0
    for items in bins.values():
        n_k = len(items)
        mean_p = sum(p for p, _ in items) / n_k
        mean_y = sum(y for _, y in items) / n_k
        reliability += (n_k / N) * (mean_p - mean_y) ** 2
        resolution  += (n_k / N) * (mean_y - base_rate) ** 2

    brier = reliability - resolution + uncertainty
    if uncertainty > 0:
        brier_skill = 1 - brier / uncertainty
    else:
        # Degenerate: outcomes are constant. Skill is undefined; report 0.
        brier_skill = 0.0
    return {
        "reliability":  reliability,
        "resolution":   resolution,
        "uncertainty":  uncertainty,
        "brier":        brier,
        "brier_skill":  brier_skill,
        "base_rate":    base_rate,
        "n":            N,
    }


# ---------------------------------------------------------------------------

def auc_roc(forecasts: list[float], outcomes: list[int]) -> float | None:
    """Area under ROC. Mann-Whitney U formulation handles ties cleanly.

    Returns None when one class is missing (AUC is undefined)."""
    pos = [p for p, y in zip(forecasts, outcomes) if y == 1]
    neg = [p for p, y in zip(forecasts, outcomes) if y == 0]
    if not pos or not neg:
        return None
    wins = 0.0
    for p_pos in pos:
        for p_neg in neg:
            if p_pos > p_neg:
                wins += 1.0
            elif p_pos == p_neg:
                wins += 0.5
    return wins / (len(pos) * len(neg))


# ---------------------------------------------------------------------------

def lag1_autocorr(values: list[float]) -> float | None:
    """Lag-1 autocorrelation of FIRST DIFFERENCES (returns).

    Martingale test: under EMH, price-changes are unpredictable from history;
    their lag-1 autocorrelation should be ≈ 0. A significantly non-zero rho
    means the price has momentum (rho>0) or mean-reversion (rho<0).

    Returns None if fewer than 3 returns are available (i.e., len(values) < 4).
    Returns 0.0 when variance is 0 (constant series).
    """
    if values is None or len(values) < 4:
        return None
    returns = [values[i + 1] - values[i] for i in range(len(values) - 1)]
    n = len(returns)
    mean_r = sum(returns) / n
    centered = [r - mean_r for r in returns]
    denom = sum(c * c for c in centered)
    if denom == 0:
        return 0.0
    numer = sum(centered[i] * centered[i + 1] for i in range(n - 1))
    return numer / denom


# ---------------------------------------------------------------------------

def tail_bucket_rates(
    forecasts: list[float],
    outcomes: list[int],
    favorite_thresholds: list[float],
    underdog_thresholds: list[float],
) -> dict:
    """Bucket calibration at the extremes.

    For each `favorite_threshold` t, count forecasts ≥ t and their realized rate.
    For each `underdog_threshold` t, count forecasts ≤ t and their realized rate.

    Returns a dict:
      {"favorites": {t: {"n", "wins", "realized_rate", "expected_min"}},
       "underdogs": {t: {"n", "wins", "realized_rate", "expected_max"}}}
    """
    favs: dict[float, dict] = {}
    for t in favorite_thresholds:
        bucket = [y for p, y in zip(forecasts, outcomes) if p >= t]
        n = len(bucket)
        wins = sum(bucket)
        favs[t] = {
            "n": n,
            "wins": wins,
            "realized_rate": (wins / n) if n else 0.0,
            "expected_min": t,
        }
    dogs: dict[float, dict] = {}
    for t in underdog_thresholds:
        bucket = [y for p, y in zip(forecasts, outcomes) if p <= t]
        n = len(bucket)
        wins = sum(bucket)
        dogs[t] = {
            "n": n,
            "wins": wins,
            "realized_rate": (wins / n) if n else 0.0,
            "expected_max": t,
        }
    return {"favorites": favs, "underdogs": dogs}


# ---------------------------------------------------------------------------
# Wilson confidence interval for binomial proportions
# ---------------------------------------------------------------------------
#
# Wilson is the standard small-n CI for a binomial proportion. The naive
# normal approximation (p ± z·√(p(1-p)/n)) collapses to width zero at p=0 or
# p=1, which is wrong. Wilson handles those edges cleanly — at 100%
# empirical the upper bound is 1, the lower bound stays strictly < 1.
#
# Default z=1.96 corresponds to a two-sided 95% CI (one-sided 97.5%).
# Pass z=1.645 for a one-sided 95% LCL (less pessimistic).

def _wilson(wins: int, n: int, z: float) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    if wins < 0 or wins > n:
        raise ValueError(f"wins ({wins}) must be in [0, n] where n={n}")
    p = wins / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    lo = max(0.0, center - half)
    hi = min(1.0, center + half)
    # Snap floating-point noise at the boundary so 0.9999...e0 → 1.0 and
    # 6.9e-18 → 0.0. Exactness matters for some downstream comparisons.
    _EPS = 1e-12
    if lo < _EPS:        lo = 0.0
    if hi > 1.0 - _EPS:  hi = 1.0
    return lo, hi


def wilson_lcl(wins: int, n: int, z: float = 1.96) -> float:
    """Lower bound of a 95% (two-sided) Wilson CI on the true success rate."""
    return _wilson(wins, n, z)[0]


def wilson_ucl(wins: int, n: int, z: float = 1.96) -> float:
    """Upper bound of a 95% (two-sided) Wilson CI on the true success rate."""
    return _wilson(wins, n, z)[1]


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Full Wilson CI (lower, upper)."""
    return _wilson(wins, n, z)


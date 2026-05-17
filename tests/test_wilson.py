"""TDD for Wilson confidence interval helpers in analysis.stats.

Closed-form tests against textbook values; degenerate cases (n=0, p=0, p=1).
"""

from __future__ import annotations

import math
import pytest


# ---------- wilson_lcl -----------------------------------------------------

def test_wilson_lcl_zero_wins_is_zero():
    """0 of n successes → LCL = 0 (Wilson reduces to 0 at the lower bound)."""
    from analysis.stats import wilson_lcl
    assert wilson_lcl(wins=0, n=100) == 0.0


def test_wilson_lcl_all_wins_below_one():
    """100% empirical does NOT imply true rate = 1 — this is the whole point."""
    from analysis.stats import wilson_lcl
    lcl = wilson_lcl(wins=44, n=44)
    assert 0.91 < lcl < 0.93, f"expected ~0.92 for 44/44, got {lcl}"


def test_wilson_lcl_n_33_all_wins_approx_0_89():
    """Textbook check at small n=33 with all wins."""
    from analysis.stats import wilson_lcl
    lcl = wilson_lcl(wins=33, n=33)
    assert 0.88 < lcl < 0.91


def test_wilson_lcl_half_half_at_100():
    """50/100 → 95% LCL ≈ 0.403 (well-known textbook value)."""
    from analysis.stats import wilson_lcl
    lcl = wilson_lcl(wins=50, n=100)
    assert 0.40 < lcl < 0.41


def test_wilson_lcl_zero_n_returns_zero():
    """Empty sample → return 0 (defined as 'no information')."""
    from analysis.stats import wilson_lcl
    assert wilson_lcl(wins=0, n=0) == 0.0


def test_wilson_lcl_relaxed_z_gives_higher_bound():
    """One-sided 95% (z=1.645) is less pessimistic than two-sided 95% (z=1.96)."""
    from analysis.stats import wilson_lcl
    strict = wilson_lcl(wins=44, n=44, z=1.96)
    loose  = wilson_lcl(wins=44, n=44, z=1.645)
    assert loose > strict


def test_wilson_lcl_invariant_to_rescaling():
    """The 95% LCL of 9/10 should be greater than the LCL of 90/100 (more data → narrower CI)."""
    from analysis.stats import wilson_lcl
    small = wilson_lcl(wins=9, n=10)
    large = wilson_lcl(wins=90, n=100)
    assert large > small


def test_wilson_lcl_negative_inputs_rejected():
    from analysis.stats import wilson_lcl
    with pytest.raises(ValueError):
        wilson_lcl(wins=-1, n=10)
    with pytest.raises(ValueError):
        wilson_lcl(wins=11, n=10)


# ---------- wilson_interval (both bounds) ---------------------------------

def test_wilson_interval_returns_lower_upper():
    """Should return (lower, upper) with lower < upper for non-degenerate cases."""
    from analysis.stats import wilson_interval
    lo, hi = wilson_interval(wins=70, n=100)
    assert 0 < lo < 0.70 < hi < 1
    # Standard 95% CI for 70/100 is roughly (0.605, 0.781)
    assert 0.60 < lo < 0.62
    assert 0.77 < hi < 0.79


def test_wilson_interval_perfect_rate_upper_is_one():
    """At 100% empirical, the upper bound is exactly 1.0."""
    from analysis.stats import wilson_interval
    _, hi = wilson_interval(wins=44, n=44)
    assert hi == 1.0


def test_wilson_interval_zero_rate_lower_is_zero():
    from analysis.stats import wilson_interval
    lo, _ = wilson_interval(wins=0, n=44)
    assert lo == 0.0

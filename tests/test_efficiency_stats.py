"""TDD for the pure stat helpers used by Phase 4 analysis.

These are deliberately closed-form: each test is a case where the answer
can be derived by hand, so the test is the spec.
"""

from __future__ import annotations

import math


# ---------- Brier score ----------------------------------------------------

def test_brier_perfect_oracle_is_zero():
    from analysis.stats import brier_score
    assert brier_score([1, 0, 1, 0], [1, 0, 1, 0]) == 0.0


def test_brier_constant_half_on_balanced_outcomes_is_quarter():
    from analysis.stats import brier_score
    assert brier_score([0.5] * 4, [1, 0, 1, 0]) == 0.25


def test_brier_worst_case_is_one():
    from analysis.stats import brier_score
    assert brier_score([0, 1, 0, 1], [1, 0, 1, 0]) == 1.0


def test_brier_raises_on_empty_or_mismatched():
    from analysis.stats import brier_score
    import pytest
    with pytest.raises(ValueError):
        brier_score([], [])
    with pytest.raises(ValueError):
        brier_score([0.5], [1, 0])


# ---------- Murphy decomposition: reliability − resolution + uncertainty ----

def test_murphy_identity_holds_brier_equals_rel_minus_res_plus_unc():
    """The defining algebraic identity. Must hold for any non-trivial input."""
    from analysis.stats import murphy_decomposition, brier_score
    forecasts = [0.1, 0.3, 0.5, 0.7, 0.9, 0.2, 0.4, 0.6, 0.8]
    outcomes  = [0,   0,   1,   1,   1,   0,   1,   1,   1]
    d = murphy_decomposition(forecasts, outcomes, n_bins=10)
    brier = brier_score(forecasts, outcomes)
    assert math.isclose(d["reliability"] - d["resolution"] + d["uncertainty"],
                        brier, abs_tol=1e-9)


def test_murphy_constant_predictor_has_zero_resolution():
    """A forecaster that always predicts the base rate cannot discriminate."""
    from analysis.stats import murphy_decomposition
    d = murphy_decomposition([0.5] * 10, [1] * 5 + [0] * 5)
    assert math.isclose(d["resolution"], 0.0, abs_tol=1e-12)


def test_murphy_oracle_has_zero_reliability_and_zero_brier():
    """Perfect predictions: reliability = 0, Brier = 0, resolution = uncertainty."""
    from analysis.stats import murphy_decomposition
    d = murphy_decomposition([1, 0, 1, 0], [1, 0, 1, 0])
    assert math.isclose(d["reliability"], 0.0, abs_tol=1e-12)
    assert math.isclose(d["brier"], 0.0, abs_tol=1e-12)
    assert math.isclose(d["resolution"], d["uncertainty"], abs_tol=1e-12)


def test_murphy_uncertainty_is_base_rate_variance():
    """UNC = ō(1−ō) where ō is mean outcome."""
    from analysis.stats import murphy_decomposition
    d = murphy_decomposition([0.5] * 10, [1] * 7 + [0] * 3)
    assert math.isclose(d["uncertainty"], 0.7 * 0.3, abs_tol=1e-12)


def test_brier_skill_score_zero_for_base_rate_predictor():
    """Brier-skill = 1 − B/B_baseline. The 'always base-rate' Brier equals UNC,
    so Brier-skill of a base-rate predictor is 0."""
    from analysis.stats import murphy_decomposition
    d = murphy_decomposition([0.5] * 10, [1] * 5 + [0] * 5)
    assert math.isclose(d["brier_skill"], 0.0, abs_tol=1e-12)


def test_brier_skill_score_is_one_for_oracle():
    from analysis.stats import murphy_decomposition
    d = murphy_decomposition([1, 0, 1, 0], [1, 0, 1, 0])
    assert math.isclose(d["brier_skill"], 1.0, abs_tol=1e-12)


# ---------- AUC-ROC --------------------------------------------------------

def test_auc_perfect_ranker_is_one():
    from analysis.stats import auc_roc
    assert auc_roc([0.9, 0.7, 0.3, 0.1], [1, 1, 0, 0]) == 1.0


def test_auc_perfect_anti_ranker_is_zero():
    from analysis.stats import auc_roc
    assert auc_roc([0.1, 0.3, 0.7, 0.9], [1, 1, 0, 0]) == 0.0


def test_auc_all_tied_predictions_is_half():
    from analysis.stats import auc_roc
    assert math.isclose(auc_roc([0.5, 0.5, 0.5, 0.5], [1, 1, 0, 0]), 0.5)


def test_auc_handles_degenerate_all_one_class():
    """If outcomes are all 1 (or all 0), AUC is undefined; we return None."""
    from analysis.stats import auc_roc
    assert auc_roc([0.1, 0.5, 0.9], [1, 1, 1]) is None
    assert auc_roc([0.1, 0.5, 0.9], [0, 0, 0]) is None


# ---------- Lag-1 autocorrelation of returns -------------------------------

def test_lag1_autocorr_constant_series_returns_zero():
    """All-equal series → zero variance → autocorr defined as 0."""
    from analysis.stats import lag1_autocorr
    assert lag1_autocorr([0.5, 0.5, 0.5, 0.5]) == 0.0


def test_lag1_autocorr_alternating_returns_negative():
    """An alternating series produces oscillating returns → strong negative autocorr."""
    from analysis.stats import lag1_autocorr
    rho = lag1_autocorr([0.0, 1.0, 0.0, 1.0, 0.0])
    assert rho is not None and rho < 0


def test_lag1_autocorr_returns_none_for_too_few_points():
    from analysis.stats import lag1_autocorr
    assert lag1_autocorr([]) is None
    assert lag1_autocorr([1.0]) is None
    assert lag1_autocorr([1.0, 2.0]) is None
    assert lag1_autocorr([1.0, 2.0, 3.0]) is None     # only 2 returns, < 3 needed


# ---------- Tail-bucket calibration ---------------------------------------

def test_tail_bucket_favorites_at_extreme_threshold():
    """At threshold 0.95, count forecasts ≥0.95 and their realized rate."""
    from analysis.stats import tail_bucket_rates
    forecasts = [0.99, 0.97, 0.95, 0.50, 0.10, 0.02]
    outcomes  = [1,    1,    0,    1,    0,    0]
    out = tail_bucket_rates(forecasts, outcomes,
                            favorite_thresholds=[0.95, 0.99],
                            underdog_thresholds=[0.05, 0.01])
    # favorites ≥0.95: 3 forecasts (0.99, 0.97, 0.95). Realized: 2/3 wins.
    assert out["favorites"][0.95] == {"n": 3, "wins": 2,
                                       "realized_rate": 2/3,
                                       "expected_min": 0.95}
    # favorites ≥0.99: 1 forecast (0.99). Realized: 1/1.
    assert out["favorites"][0.99] == {"n": 1, "wins": 1,
                                       "realized_rate": 1.0,
                                       "expected_min": 0.99}
    # underdogs ≤0.05: 1 forecast (0.02). Realized: 0/1.
    assert out["underdogs"][0.05] == {"n": 1, "wins": 0,
                                       "realized_rate": 0.0,
                                       "expected_max": 0.05}

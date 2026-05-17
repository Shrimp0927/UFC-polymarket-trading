"""Classifier (parse_polymarket._classify) + odds helpers (parse_bfo).

These are tiny pure functions. Testing them is cheap and ringfences the
data-quality contract: every well-known question pattern must classify into
the expected market_type.
"""

from __future__ import annotations

import pytest


# ---------- Polymarket classification --------------------------------------

@pytest.mark.parametrize("question, expected", [
    # Moneyline variants
    ("UFC 300: Alex Pereira vs Jamahal Hill", "moneyline"),
    ("UFC Fight Night: Who will win - Robert Whittaker vs. Ikram Aliskerov?",
     "moneyline"),
    ("McGregor vs. Chandler canceled?", "scheduling"),
    ("Grasso vs. Shevchenko", "moneyline"),

    # Method markets
    ("Will Alex Pereira win by KO?", "method_ko"),
    ("Will Aaron Pico win by KO or TKO?", "method_ko_or_tko"),
    ("UFC Fight Night: Will Usman win by KO/TKO?", "method_ko_or_tko"),
    ("UFC Fight Night: Will Usman win by submission?", "method_sub"),
    ("UFC 317: Will Oliveira Win By Decision?", "method_dec"),
    ("UFC: Will A win by points?", "method_dec"),
    ("UFC: Will A win by unanimous decision?", "method_dec"),

    # Other prop-style
    ("UFC: Will Usman vs. Buckley be decided by any other method?",
     "method_other"),
    ("Fight to Go the Distance?", "distance"),

    # Parlays / meta / scheduling
    ("UFC 313: Matty's Money Line Parlay", "parlay"),
    ("Will Jones fight Aspinall next?", "meta"),
    ("Jones-Aspinall date announced before April?", "meta"),
    ("Will Pereira be the next UFC champion?", "meta"),
    ("Will Pereira be the UFC light heavyweight champion?", "meta"),
])
def test_classify_known_patterns(question, expected):
    from parse_polymarket import _classify
    assert _classify(question) == expected, f"misclassified: {question!r}"


def test_classify_unknown_returns_unknown():
    from parse_polymarket import _classify
    assert _classify("Random unrelated question") == "unknown"
    assert _classify("") == "unknown"


# ---------- BFO american→implied probability -------------------------------

def test_american_to_prob_favorite_negative():
    """A -200 favorite implies 200/(200+100) = 0.667 win probability."""
    from parse_bfo import american_to_prob
    assert abs(american_to_prob(-200) - 0.6667) < 1e-3


def test_american_to_prob_underdog_positive():
    """A +200 underdog implies 100/(200+100) = 0.333 win probability."""
    from parse_bfo import american_to_prob
    assert abs(american_to_prob(+200) - 0.3333) < 1e-3


def test_american_to_prob_pickem():
    """Pick'em (-100) should imply exactly 0.5."""
    from parse_bfo import american_to_prob
    assert abs(american_to_prob(-100) - 0.5) < 1e-6


def test_american_to_prob_heavy_favorite():
    """A -1000 line implies ~0.909 win prob."""
    from parse_bfo import american_to_prob
    assert abs(american_to_prob(-1000) - 0.9091) < 1e-3


def test_american_to_prob_long_shot():
    """A +1000 long-shot implies ~0.091."""
    from parse_bfo import american_to_prob
    assert abs(american_to_prob(+1000) - 0.0909) < 1e-3


# ---------- Polymarket market_resolution helper ----------------------------

def test_market_resolution_yes_when_price_one_and_closed():
    from parse_polymarket import _market_resolution
    assert _market_resolution("1", market_closed=True) == "yes"


def test_market_resolution_no_when_price_zero_and_closed():
    from parse_polymarket import _market_resolution
    assert _market_resolution("0", market_closed=True) == "no"


def test_market_resolution_none_when_market_still_open():
    """Open markets never produce a resolution even at extreme prices."""
    from parse_polymarket import _market_resolution
    assert _market_resolution("1", market_closed=False) is None
    assert _market_resolution("0", market_closed=False) is None


def test_market_resolution_none_when_ambiguous_split():
    from parse_polymarket import _market_resolution
    assert _market_resolution("0.5", market_closed=True) is None

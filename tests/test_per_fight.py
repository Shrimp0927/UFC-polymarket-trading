"""TDD for analysis.per_fight — fight-level iterator.

A fight has two outcome tokens (yes for A, yes for B). The iterator pairs
them, picks the favorite side (higher price at the cutoff), records both
prices, the favorite's outcome, and trade counts.
"""

from __future__ import annotations

import datetime as dt
import pytest


def _seed_fight(conn, *, fight_uid: int | None,
                a_name: str, a_price: float, a_resolution: str,
                b_name: str, b_price: float, b_resolution: str,
                close: str = "2024-04-13T22:00:00Z",
                capture_offset_h: int = 168,
                a_trades: int = 0, b_trades: int = 0) -> None:
    """Seed one fight with both yes/no tokens at given prices."""
    closes = dt.datetime.fromisoformat(close.replace("Z", "+00:00"))
    captured = (closes - dt.timedelta(hours=capture_offset_h)).isoformat()
    # If fight_uid given, seed the event + fighters + fights row
    if fight_uid is not None:
        conn.execute("INSERT OR IGNORE INTO events (event_uid, date) VALUES (?, ?)",
                     (1, close[:10]))
        conn.execute("INSERT OR IGNORE INTO fighters (fighter_uid, name) VALUES (?, ?)",
                     (1, a_name))
        conn.execute("INSERT OR IGNORE INTO fighters (fighter_uid, name) VALUES (?, ?)",
                     (2, b_name))
        conn.execute("INSERT OR IGNORE INTO fights "
                     "(fight_uid, event_uid, fighter_a_uid, fighter_b_uid) "
                     "VALUES (?, ?, ?, ?)", (fight_uid, 1, 1, 2))
    # token A
    cur = conn.execute(
        """INSERT INTO markets (venue, venue_market_id, market_type, selection,
                                 question_text, closes_at, resolution,
                                 raw_payload, fight_uid)
           VALUES ('polymarket', ?, 'moneyline', ?, ?, ?, ?, '{}', ?)""",
        (f"tok_a_{fight_uid}", a_name.lower(),
         f"{a_name} vs {b_name}", close, a_resolution, fight_uid))
    a_muid = cur.lastrowid
    conn.execute("INSERT INTO quotes (market_uid, captured_at, mid) VALUES (?,?,?)",
                 (a_muid, captured, a_price))
    for i in range(a_trades):
        conn.execute("""INSERT INTO trades_public
                        (market_uid, venue_trade_id, trade_at, price, size, side)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                     (a_muid, f"0xa_{fight_uid}_{i}", captured, a_price, 10.0, "BUY"))
    # token B
    cur = conn.execute(
        """INSERT INTO markets (venue, venue_market_id, market_type, selection,
                                 question_text, closes_at, resolution,
                                 raw_payload, fight_uid)
           VALUES ('polymarket', ?, 'moneyline', ?, ?, ?, ?, '{}', ?)""",
        (f"tok_b_{fight_uid}", b_name.lower(),
         f"{a_name} vs {b_name}", close, b_resolution, fight_uid))
    b_muid = cur.lastrowid
    conn.execute("INSERT INTO quotes (market_uid, captured_at, mid) VALUES (?,?,?)",
                 (b_muid, captured, b_price))
    for i in range(b_trades):
        conn.execute("""INSERT INTO trades_public
                        (market_uid, venue_trade_id, trade_at, price, size, side)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                     (b_muid, f"0xb_{fight_uid}_{i}", captured, b_price, 10.0, "BUY"))
    conn.commit()


# ---------- iter_fight_records --------------------------------------------

def test_iter_fight_records_returns_one_per_matched_fight(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="Pereira", a_price=0.65, a_resolution="yes",
                b_name="Hill",    b_price=0.35, b_resolution="no",
                close="2024-04-13T22:00:00Z")
    records = list(iter_fight_records(conn, hours_before_close=120))
    assert len(records) == 1


def test_fight_record_identifies_favorite_correctly(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="Pereira", a_price=0.65, a_resolution="yes",
                b_name="Hill",    b_price=0.35, b_resolution="no")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    assert rec.favorite_name == "Pereira"
    assert rec.underdog_name == "Hill"
    assert rec.favorite_price == 0.65
    assert rec.favorite_won is True


def test_fight_record_favorite_lost(conn):
    """Lower-priced outcome resolves YES → favorite lost."""
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="Pereira", a_price=0.65, a_resolution="no",
                b_name="Hill",    b_price=0.35, b_resolution="yes")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    assert rec.favorite_name == "Pereira"
    assert rec.favorite_won is False


def test_iter_skips_unmatched_markets(conn):
    """Markets with NULL fight_uid (unmatched) are not yielded as per-fight."""
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=None,
                a_name="Random", a_price=0.7, a_resolution="yes",
                b_name="Other",  b_price=0.3, b_resolution="no")
    assert list(iter_fight_records(conn, hours_before_close=120)) == []


def test_iter_skips_when_one_side_missing_quote(conn):
    """If only one side has a pre-cutoff quote, can't pair → skip fight."""
    from analysis.per_fight import iter_fight_records
    conn.execute("INSERT OR IGNORE INTO events (event_uid, date) VALUES (1, '2024-04-13')")
    conn.execute("INSERT OR IGNORE INTO fighters (fighter_uid, name) VALUES (1, 'A')")
    conn.execute("INSERT OR IGNORE INTO fighters (fighter_uid, name) VALUES (2, 'B')")
    conn.execute("INSERT INTO fights (fight_uid, event_uid, fighter_a_uid, fighter_b_uid)"
                 " VALUES (1, 1, 1, 2)")
    # Only one side has a market with a quote
    cur = conn.execute(
        """INSERT INTO markets (venue, venue_market_id, market_type, selection,
                                 question_text, closes_at, resolution,
                                 raw_payload, fight_uid)
           VALUES ('polymarket','only','moneyline','a','A vs B',
                   '2024-04-13T22:00:00Z','yes','{}',1)""")
    muid = cur.lastrowid
    conn.execute("INSERT INTO quotes (market_uid, captured_at, mid) VALUES (?,?,?)",
                 (muid, "2024-04-06T22:00:00Z", 0.7))
    conn.commit()
    assert list(iter_fight_records(conn, hours_before_close=120)) == []


def test_iter_handles_no_arb_violation(conn):
    """Both sides priced > 0.5 (impossible in healthy market) — pick higher as favorite."""
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.60, a_resolution="yes",
                b_name="B", b_price=0.55, b_resolution="no")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    assert rec.favorite_name == "A"
    assert rec.favorite_price == 0.60


def test_fight_record_counts_trades_on_both_sides(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.7, a_resolution="yes",
                b_name="B", b_price=0.3, b_resolution="no",
                a_trades=5, b_trades=3)
    rec = next(iter_fight_records(conn, hours_before_close=120))
    assert rec.n_trades_total == 8


def test_fight_record_includes_event_date(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.7, a_resolution="yes",
                b_name="B", b_price=0.3, b_resolution="no",
                close="2024-04-13T22:00:00Z")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    assert rec.event_date == "2024-04-13"


# ---------- bet_outcome (favorite-buying strategy at the fight level) -----

def test_bet_outcome_qualifies_at_threshold_inclusive(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.80, a_resolution="yes",
                b_name="B", b_price=0.20, b_resolution="no")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    qualifies, pnl = rec.bet_outcome(threshold=0.80, spread_cents=0.0, stake=500)
    assert qualifies is True
    # fill = 0.80, win pays $1 per token → bought 500/0.80 = 625 tokens? NO -
    # convention here is per-bet stake = $500 capital, expected payoff at win = $500/fill
    # P&L on win = $500 * (1 - fill) / fill = 500 * 0.20 / 0.80 = $125
    assert abs(pnl - 125.0) < 1e-6


def test_bet_outcome_doesnt_qualify_below_threshold(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.65, a_resolution="yes",
                b_name="B", b_price=0.35, b_resolution="no")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    qualifies, pnl = rec.bet_outcome(threshold=0.80, spread_cents=0.0, stake=500)
    assert qualifies is False
    assert pnl == 0.0


def test_bet_outcome_loss(conn):
    from analysis.per_fight import iter_fight_records
    _seed_fight(conn, fight_uid=1,
                a_name="A", a_price=0.85, a_resolution="no",   # favorite lost!
                b_name="B", b_price=0.15, b_resolution="yes")
    rec = next(iter_fight_records(conn, hours_before_close=120))
    qualifies, pnl = rec.bet_outcome(threshold=0.80, spread_cents=0.0, stake=500)
    assert qualifies is True
    # Loss: we paid $500 (capital), lost all → pnl = -$500
    assert pnl == -500.0

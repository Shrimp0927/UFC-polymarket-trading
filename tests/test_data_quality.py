"""TDD for analysis.data_quality.

Covers the contamination-share calculation, monthly market/trade activity,
and Nov-13-2025 partnership regime split.
"""

from __future__ import annotations

import math
import datetime as dt


def _seed_market(conn, *, token: str, close: str, capture_offsets_h: list[int],
                 resolution: str = "yes", mid: float = 0.5) -> int:
    closes = dt.datetime.fromisoformat(close.replace("Z", "+00:00"))
    cur = conn.execute(
        """INSERT INTO markets (venue, venue_market_id, market_type, selection,
                                 question_text, closes_at, resolution, raw_payload)
           VALUES ('polymarket', ?, 'moneyline', 'a', 'q', ?, ?, '{}')""",
        (token, close, resolution))
    muid = cur.lastrowid
    for offset_h in capture_offsets_h:
        ts = (closes - dt.timedelta(hours=offset_h)).isoformat()
        conn.execute("INSERT INTO quotes (market_uid, captured_at, mid) VALUES (?,?,?)",
                     (muid, ts, mid))
    return muid


def test_contamination_stats_counts_post_close_quotes(conn):
    """One market with latest-quote AFTER close, one with latest BEFORE close."""
    from analysis.data_quality import contamination_stats
    _seed_market(conn, token="contaminated", close="2024-04-13T22:00:00Z",
                 capture_offsets_h=[-2])    # 2h AFTER close
    _seed_market(conn, token="clean",        close="2024-04-20T22:00:00Z",
                 capture_offsets_h=[24])    # 24h BEFORE close
    r = contamination_stats(conn)
    assert r["total"] == 2
    assert r["at_or_after_close"] == 1
    assert math.isclose(r["pct_at_or_after_close"], 50.0)


def test_contamination_stats_uses_latest_quote_per_market(conn):
    """Market has BOTH a pre-close and post-close quote — latest wins (post-close)."""
    from analysis.data_quality import contamination_stats
    _seed_market(conn, token="mixed", close="2024-04-13T22:00:00Z",
                 capture_offsets_h=[24, -2])  # 24h before AND 2h after; latest is -2h
    r = contamination_stats(conn)
    assert r["at_or_after_close"] == 1


def test_contamination_stats_skips_markets_without_quotes(conn):
    from analysis.data_quality import contamination_stats
    _seed_market(conn, token="noquote", close="2024-04-13T22:00:00Z",
                 capture_offsets_h=[])
    r = contamination_stats(conn)
    assert r["total"] == 0


def test_regime_partition_splits_at_nov_13_2025(conn):
    """Sample with 3 markets — two before Nov 13, one after — splits 2/1."""
    from analysis.data_quality import regime_partition
    _seed_market(conn, token="pre_a", close="2025-08-01T22:00:00Z",
                 capture_offsets_h=[168])
    _seed_market(conn, token="pre_b", close="2025-11-12T22:00:00Z",
                 capture_offsets_h=[168])
    _seed_market(conn, token="post",  close="2025-12-01T22:00:00Z",
                 capture_offsets_h=[168])
    pre, post = regime_partition(conn, hours_before_close=120)
    assert len(pre) == 2
    assert len(post) == 1


def test_monthly_activity_returns_one_row_per_month(conn):
    from analysis.data_quality import monthly_activity
    _seed_market(conn, token="a", close="2024-04-13T22:00:00Z",
                 capture_offsets_h=[24])
    _seed_market(conn, token="b", close="2024-04-20T22:00:00Z",
                 capture_offsets_h=[24])
    _seed_market(conn, token="c", close="2024-05-10T22:00:00Z",
                 capture_offsets_h=[24])
    rows = monthly_activity(conn)
    # rows is list of (yyyy-mm, n_markets, n_events?)
    months = {r["yyyy_mm"]: r["n_markets"] for r in rows}
    assert months.get("2024-04") == 2
    assert months.get("2024-05") == 1

"""TDD: tests for the Polymarket /trades scraper.

Outside-in:
  1. _trade_to_row maps one raw trade dict → tuple for trades_public.
  2. iter_conditions(conn) groups our markets by Polymarket conditionId and
     reports the asset→market_uid map for each.
  3. run(conn, fetch_fn) walks conditions, calls the fetcher, writes
     trades_public rows, dedupes by (market_uid, venue_trade_id).
  4. A second run with the same data inserts zero new rows.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone


# ---------- _trade_to_row --------------------------------------------------

def test_trade_to_row_maps_all_fields():
    from polymarket_trades import _trade_to_row
    trade = {
        "proxyWallet": "0x39a2950e6b55623cd9b31fa89d66acba68c4a50d",
        "side": "BUY",
        "asset": "46781513554324371811777291805102302770686983063627910722127672314397656785488",
        "conditionId": "0x8ae50265c05fc75522e13b95f875ac9907e80c64de8ab1eb250ec0b8a66c29c5",
        "size": 25,
        "price": 0.98,
        "timestamp": 1713072655,
        "transactionHash": "0x651f9919f50b20dd69fa4296c655dcab66052e5e6e6c123f49f0a1cbf5106c04",
    }
    row = _trade_to_row(trade, market_uid=42)
    assert row.market_uid == 42
    assert row.venue_trade_id == trade["transactionHash"]
    assert row.price == 0.98
    assert row.size == 25
    assert row.side == "BUY"
    assert row.taker_address == trade["proxyWallet"]
    # 1713072655 is 2024-04-14T05:30:55Z
    parsed = datetime.fromisoformat(row.trade_at)
    assert parsed.tzinfo is not None
    assert int(parsed.timestamp()) == 1713072655


def test_trade_to_row_skips_when_no_market_uid():
    """If the asset doesn't map to any known market, _trade_to_row returns None."""
    from polymarket_trades import _trade_to_row
    trade = {
        "proxyWallet": "0x0", "side": "BUY", "asset": "X",
        "conditionId": "0xy", "size": 1, "price": 0.5,
        "timestamp": 0, "transactionHash": "0xdead",
    }
    assert _trade_to_row(trade, market_uid=None) is None


# ---------- iter_conditions ------------------------------------------------

def _seed_pm_market(conn, condition_id: str, token_id: str, selection: str,
                   closed: bool = True) -> int:
    """Insert a Polymarket markets row with raw_payload carrying conditionId."""
    payload = json.dumps({
        "polymarket_event": {"endDate": "2024-04-13T12:00:00Z"},
        "polymarket_market": {
            "conditionId": condition_id,
            "outcomes": json.dumps(["A", "B"]),
            "groupItemTitle": "A vs B",
            "closed": closed,
        },
    })
    cur = conn.execute(
        """INSERT INTO markets
           (venue, venue_market_id, market_type, selection,
            question_text, closes_at, raw_payload)
           VALUES ('polymarket', ?, 'moneyline', ?, 'Q', '2024-04-13T12:00:00Z', ?)""",
        (token_id, selection, payload),
    )
    return cur.lastrowid


def test_iter_conditions_groups_two_outcomes_under_same_condition(conn):
    from polymarket_trades import iter_conditions
    a = _seed_pm_market(conn, "0xCOND1", "TOK_A", "a")
    b = _seed_pm_market(conn, "0xCOND1", "TOK_B", "b")
    # different condition
    c = _seed_pm_market(conn, "0xCOND2", "TOK_C", "yes")

    results = list(iter_conditions(conn))
    by_cond = {cid: routes for cid, routes in results}
    assert set(by_cond.keys()) == {"0xCOND1", "0xCOND2"}
    assert by_cond["0xCOND1"] == {"TOK_A": a, "TOK_B": b}
    assert by_cond["0xCOND2"] == {"TOK_C": c}


# ---------- run() end-to-end ----------------------------------------------

def _make_trade(condition_id: str, asset: str, *, tx: str,
                price: float = 0.5, size: float = 10,
                side: str = "BUY", ts: int = 1_700_000_000) -> dict:
    return {
        "conditionId": condition_id,
        "asset": asset,
        "transactionHash": tx,
        "proxyWallet": "0xUSER",
        "side": side,
        "price": price,
        "size": size,
        "timestamp": ts,
    }


def test_run_writes_one_row_per_unique_trade(conn, temp_db_path):
    """End-to-end: stub the fetcher, run, verify rows in trades_public."""
    import polymarket_trades, sqlite3

    m_a = _seed_pm_market(conn, "0xCOND1", "TOK_A", "a")
    m_b = _seed_pm_market(conn, "0xCOND1", "TOK_B", "b")
    conn.commit()

    fake_trades = [
        _make_trade("0xCOND1", "TOK_A", tx="0xtx1", price=0.7, size=10),
        _make_trade("0xCOND1", "TOK_B", tx="0xtx2", price=0.3, size=10),
        _make_trade("0xCOND1", "TOK_A", tx="0xtx3", price=0.72, size=5, ts=1_700_000_500),
    ]

    def fake_fetch(condition_id, **kwargs):
        # one paginated call returns all 3 trades; second call returns []
        return fake_trades

    polymarket_trades.run(fetch_fn=fake_fetch)

    fresh = sqlite3.connect(temp_db_path)
    rows = fresh.execute(
        "SELECT market_uid, venue_trade_id, price, size, side, taker_address "
        "FROM trades_public ORDER BY trade_at"
    ).fetchall()
    fresh.close()
    assert len(rows) == 3
    # m_a gets tx1 and tx3
    assert sorted(r[1] for r in rows if r[0] == m_a) == ["0xtx1", "0xtx3"]
    assert [r[1] for r in rows if r[0] == m_b] == ["0xtx2"]


def test_run_is_idempotent(conn, temp_db_path):
    """A second run with the same fetched data inserts zero new rows."""
    import polymarket_trades, sqlite3

    m_a = _seed_pm_market(conn, "0xCOND1", "TOK_A", "a")
    conn.commit()

    trades = [_make_trade("0xCOND1", "TOK_A", tx="0xtx1")]
    polymarket_trades.run(fetch_fn=lambda c, **kw: trades)

    fresh = sqlite3.connect(temp_db_path)
    first = fresh.execute("SELECT COUNT(*) FROM trades_public").fetchone()[0]
    fresh.close()

    polymarket_trades.run(fetch_fn=lambda c, **kw: trades)

    fresh = sqlite3.connect(temp_db_path)
    second = fresh.execute("SELECT COUNT(*) FROM trades_public").fetchone()[0]
    fresh.close()
    assert first == 1
    assert second == 1


def test_run_ignores_trades_whose_asset_is_unknown(conn, temp_db_path):
    """Trades for assets we don't have in our markets table are silently skipped."""
    import polymarket_trades, sqlite3

    _seed_pm_market(conn, "0xCOND1", "TOK_A", "a")
    conn.commit()

    trades = [
        _make_trade("0xCOND1", "TOK_A", tx="0xtx_known"),
        _make_trade("0xCOND1", "TOK_UNKNOWN", tx="0xtx_unknown"),
    ]
    polymarket_trades.run(fetch_fn=lambda c, **kw: trades)

    fresh = sqlite3.connect(temp_db_path)
    rows = fresh.execute("SELECT venue_trade_id FROM trades_public").fetchall()
    fresh.close()
    assert [r[0] for r in rows] == ["0xtx_known"]

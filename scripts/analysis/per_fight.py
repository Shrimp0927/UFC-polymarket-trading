"""Fight-level data extraction for Polymarket UFC moneyline.

One `FightRecord` per matched UFCStats fight. Each fight has two outcome
tokens on Polymarket; we pair them, identify the favorite (higher closing
midpoint), and capture: prices at the chosen cutoff, who won, total trades.

This is the unit of analysis for the per-fight + aggregate report.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator


@dataclass
class FightRecord:
    fight_uid:        int
    event_date:       str | None      # YYYY-MM-DD
    fighter_a_name:   str             # left side (alphabetic / DB order)
    fighter_b_name:   str
    favorite_name:    str             # side with higher closing midpoint
    underdog_name:    str
    favorite_price:   float           # closing midpoint of favorite at cutoff
    underdog_price:   float
    favorite_won:     bool            # did the favorite-side resolve YES?
    favorite_market_uid:   int
    underdog_market_uid:   int
    n_trades_total:   int             # trades on either side combined

    def bet_outcome(self, *, threshold: float, spread_cents: float,
                    stake: float) -> tuple[bool, float]:
        """Simulate naive-favorite strategy. Returns (qualifies, $ pnl).

        Convention: `stake` is dollars of capital deployed per bet.
        Bought tokens at fill_price = favorite_price + half_spread.
        On WIN: pnl = stake * (1 - fill) / fill   (you bought stake/fill tokens
                                                  each paying $1, minus stake)
        On LOSS: pnl = -stake                     (lose all capital)
        """
        if self.favorite_price < threshold:
            return False, 0.0
        half_spread = (spread_cents / 100.0) / 2.0
        fill = min(0.999, self.favorite_price + half_spread)
        if self.favorite_won:
            pnl = stake * (1.0 - fill) / fill
        else:
            pnl = -stake
        return True, pnl


def iter_fight_records(conn, *, hours_before_close: float
                       ) -> Iterator[FightRecord]:
    """Yield one FightRecord per matched fight with eligible quotes on BOTH sides.

    Skips:
      - Unmatched markets (fight_uid IS NULL)
      - Fights where one side has no quote at the cutoff
      - Fights where the resolution is not yes/no on both sides
    """
    sql = """
    WITH eligible AS (
        SELECT q.market_uid, q.captured_at, q.mid
        FROM quotes q
        JOIN markets m ON m.market_uid = q.market_uid
        WHERE m.venue='polymarket' AND m.market_type='moneyline'
          AND m.resolution IN ('yes','no')
          AND m.closes_at IS NOT NULL
          AND m.fight_uid IS NOT NULL
          AND q.mid IS NOT NULL
          AND (julianday(m.closes_at) - julianday(q.captured_at)) * 24.0 >= ?
    ),
    latest AS (
        SELECT market_uid, MAX(captured_at) AS captured_at
        FROM eligible GROUP BY market_uid
    ),
    priced AS (
        SELECT m.market_uid, m.fight_uid, m.selection,
               e.mid AS forecast, m.resolution
        FROM eligible e
        JOIN latest l USING (market_uid)
        JOIN markets m ON m.market_uid = e.market_uid
        WHERE l.captured_at = e.captured_at
    ),
    trade_counts AS (
        SELECT m.fight_uid, COUNT(*) AS n_trades
        FROM trades_public t
        JOIN markets m ON m.market_uid = t.market_uid
        WHERE m.venue='polymarket' AND m.market_type='moneyline'
          AND m.fight_uid IS NOT NULL
        GROUP BY m.fight_uid
    )
    SELECT  a.fight_uid,
            e.date,
            fa.name, fb.name,
            a.market_uid, a.selection, a.forecast, a.resolution,
            b.market_uid, b.selection, b.forecast, b.resolution,
            COALESCE(tc.n_trades, 0)
    FROM priced a
    JOIN priced b
       ON a.fight_uid = b.fight_uid
      AND a.market_uid < b.market_uid     -- avoid (a,b) and (b,a) duplicates
    JOIN fights      f  ON f.fight_uid = a.fight_uid
    JOIN events      e  ON e.event_uid = f.event_uid
    JOIN fighters    fa ON fa.fighter_uid = f.fighter_a_uid
    JOIN fighters    fb ON fb.fighter_uid = f.fighter_b_uid
    LEFT JOIN trade_counts tc ON tc.fight_uid = a.fight_uid
    ORDER BY e.date, a.fight_uid
    """
    for row in conn.execute(sql, (hours_before_close,)):
        (fight_uid, ev_date,
         a_fname, b_fname,
         a_muid, a_sel, a_price, a_res,
         b_muid, b_sel, b_price, b_res,
         n_trades) = row

        # Pick favorite by higher closing midpoint
        if a_price >= b_price:
            fav_muid, dog_muid = a_muid, b_muid
            fav_price, dog_price = a_price, b_price
            fav_res = a_res
            fav_name = (a_sel or "side_a").title()
            dog_name = (b_sel or "side_b").title()
        else:
            fav_muid, dog_muid = b_muid, a_muid
            fav_price, dog_price = b_price, a_price
            fav_res = b_res
            fav_name = (b_sel or "side_b").title()
            dog_name = (a_sel or "side_a").title()

        yield FightRecord(
            fight_uid=fight_uid,
            event_date=ev_date,
            fighter_a_name=a_fname,
            fighter_b_name=b_fname,
            favorite_name=fav_name,
            underdog_name=dog_name,
            favorite_price=float(fav_price),
            underdog_price=float(dog_price),
            favorite_won=(fav_res == "yes"),
            favorite_market_uid=fav_muid,
            underdog_market_uid=dog_muid,
            n_trades_total=int(n_trades),
        )

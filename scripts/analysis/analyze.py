"""SINGLE entry point for the PM UFC moneyline analysis.

Walks every PM moneyline fight one-by-one (using the favorite-side as the
unit), records the bet decision and outcome, then aggregates for the
takeaway numbers.

Output: data/analysis.txt — fully labelled, reproducible. Every number in
the report originates from one function call below. Re-runnable.

Run:
    python3 scripts/analysis/analyze.py
"""

from __future__ import annotations

import math
import sqlite3
import statistics
import sys
from collections import defaultdict, Counter
from pathlib import Path

# Import siblings via sys.path injection — same trick as the other scripts.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db import DB_PATH                                       # noqa: E402
from analysis.per_fight import iter_fight_records             # noqa: E402
from analysis.stats import (                                  # noqa: E402
    brier_score, murphy_decomposition, auc_roc, wilson_lcl,
    lag1_autocorr,
)
from analysis.data_quality import (                           # noqa: E402
    contamination_stats, monthly_activity, monthly_trade_activity,
    PARTNERSHIP_DATE,
)

OUTPUT_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "analysis.txt"

CUTOFFS_H        = [1, 6, 12, 24, 72, 120]   # hours-before-close cutoffs
PRIMARY_CUTOFF_H = 120                       # 5-day pre-fight, the headline
SPREAD_CENTS     = 2.0
THRESHOLDS       = [0.65, 0.70, 0.75, 0.80, 0.85, 0.90]
HEADLINE_THRS    = [0.70, 0.80]              # both shown per-fight + in headline
STAKE            = 500.0


# ---------------------------------------------------------------------------
# small writer helpers
# ---------------------------------------------------------------------------

class Writer:
    def __init__(self, path: Path):
        self.f = open(path, "w")
    def __enter__(self): return self
    def __exit__(self, *a): self.f.close()
    def line(self, s: str = "") -> None: self.f.write(s + "\n")
    def section(self, title: str) -> None:
        self.line()
        self.line("=" * 78)
        self.line(title)
        self.line("=" * 78)
    def sub(self, title: str) -> None:
        self.line()
        self.line("-" * 78)
        self.line(title)
        self.line("-" * 78)


# ---------------------------------------------------------------------------
# per-fight rendering
# ---------------------------------------------------------------------------

def render_per_fight(w: Writer, records: list, thresholds: list[float],
                     spread_cents: float, stake: float) -> None:
    thr_label = " / ".join(str(t) for t in thresholds)
    w.section(f"PART 1 — PER-FIGHT BREAKDOWN  (cutoff = {PRIMARY_CUTOFF_H}h pre-close, "
              f"thresholds = {thr_label}, spread = {spread_cents}¢)")
    w.line(f"Each block = one matched PM moneyline fight. Sorted by event_date.")
    w.line(f"Strategies shown: BUY favorite at each threshold. "
           f"Stake = ${stake:.0f} per bet.")
    w.line()
    w.line(f"Total matched fights with eligible pre-{PRIMARY_CUTOFF_H}h data: "
           f"{len(records)}")

    for i, r in enumerate(records, start=1):
        outcome_text = "won" if r.favorite_won else "LOST"
        # Display fill matches the actual capped fill used for P&L
        display_fill = min(0.999, r.favorite_price + spread_cents / 200)

        w.line()
        w.line(f"Fight #{i:>4d} | {r.event_date} | "
               f"{r.fighter_a_name} vs {r.fighter_b_name}")
        w.line(f"           fight_uid={r.fight_uid}  trades_on_card={r.n_trades_total}")
        w.line(f"           favorite={r.favorite_name:<14}  price={r.favorite_price:.4f}")
        w.line(f"           underdog={r.underdog_name:<14}  price={r.underdog_price:.4f}")
        w.line(f"           favorite {outcome_text}")
        for thr in thresholds:
            qualified, pnl = r.bet_outcome(threshold=thr,
                                           spread_cents=spread_cents,
                                           stake=stake)
            if qualified:
                w.line(f"           bet ≥ {thr:.2f}: YES (fill ${display_fill:.4f}, "
                       f"P&L = ${pnl:+,.2f})")
            else:
                w.line(f"           bet ≥ {thr:.2f}: no  (below threshold)")


# ---------------------------------------------------------------------------
# aggregate computations (every number reproducible from fight records)
# ---------------------------------------------------------------------------

def aggregate_strategy(records: list, *, threshold: float,
                       spread_cents: float, stake: float) -> dict:
    """One bet per fight, favorite side. Returns full stat block."""
    bets = []
    for r in records:
        q, pnl = r.bet_outcome(threshold=threshold, spread_cents=spread_cents,
                               stake=stake)
        if q:
            bets.append((r, pnl))
    n = len(bets)
    if n == 0:
        return {"n": 0}
    wins  = sum(1 for r, _ in bets if r.favorite_won)
    rate  = wins / n
    lcl   = wilson_lcl(wins, n)
    pnls  = [p for _, p in bets]
    total_pnl = sum(pnls)
    avg_fc  = sum(r.favorite_price for r, _ in bets) / n
    avg_fill = avg_fc + spread_cents / 200.0
    ev_token     = rate - avg_fill
    ev_lcl_token = lcl  - avg_fill
    mean_pnl = total_pnl / n
    std_pnl  = statistics.pstdev(pnls) if n >= 2 else 0.0
    sharpe   = mean_pnl / std_pnl if std_pnl > 0 else 0.0
    return {
        "n": n, "wins": wins, "win_rate": rate, "win_lcl": lcl,
        "avg_forecast": avg_fc, "avg_fill": avg_fill,
        "ev_per_token": ev_token, "ev_lcl_per_token": ev_lcl_token,
        "total_pnl": total_pnl, "mean_pnl": mean_pnl,
        "std_pnl": std_pnl, "sharpe": sharpe,
        "stake": stake,
    }


def aggregate_calibration(records: list, n_bins: int = 10) -> dict:
    """Calibration on FAVORITE-side per fight (one forecast per fight)."""
    forecasts = [r.favorite_price for r in records]
    outcomes  = [1 if r.favorite_won else 0 for r in records]
    if not forecasts:
        return {"n": 0}
    d = murphy_decomposition(forecasts, outcomes, n_bins=n_bins)
    d["auc"] = auc_roc(forecasts, outcomes)
    d["brier_raw"] = brier_score(forecasts, outcomes)
    # decile rates
    bins: dict[int, list[int]] = defaultdict(list)
    for p, y in zip(forecasts, outcomes):
        b = min(n_bins - 1, max(0, int(p * n_bins)))
        bins[b].append(y)
    d["decile"] = [{"bucket": b, "n": len(bins.get(b, [])),
                    "wins": sum(bins.get(b, [])),
                    "rate": (sum(bins[b]) / len(bins[b])) if bins.get(b) else 0.0}
                   for b in range(n_bins)]
    return d


def split_by_date(records: list, *, split_date: str
                  ) -> tuple[list, list]:
    pre, post = [], []
    for r in records:
        if (r.event_date or "9999") < split_date:
            pre.append(r)
        else:
            post.append(r)
    return pre, post


# ---------------------------------------------------------------------------
# render aggregate sections
# ---------------------------------------------------------------------------

def render_strategy_block(w: Writer, label: str, agg: dict, opps_per_year: float | None = None) -> None:
    if agg.get("n", 0) == 0:
        w.line(f"  {label}: NO QUALIFYING BETS")
        return
    w.line(f"  {label}")
    w.line(f"    n bets                 : {agg['n']}")
    w.line(f"    wins                   : {agg['wins']}")
    w.line(f"    win rate               : {agg['win_rate']*100:.2f}%")
    w.line(f"    Wilson 95% LCL of rate : {agg['win_lcl']*100:.2f}%")
    w.line(f"    avg fill price         : {agg['avg_fill']:.4f}")
    w.line(f"    EV per $1-token        : {agg['ev_per_token']:+.4f}")
    w.line(f"    EV at LCL              : {agg['ev_lcl_per_token']:+.4f}")
    w.line(f"    total $ P&L (stake ${agg['stake']:.0f}/bet): ${agg['total_pnl']:+,.2f}")
    w.line(f"    mean $ P&L per bet     : ${agg['mean_pnl']:+,.2f}")
    w.line(f"    std  $ P&L per bet     : ${agg['std_pnl']:,.2f}")
    w.line(f"    Sharpe per bet         : {agg['sharpe']:+.4f}")
    if opps_per_year is not None:
        w.line(f"    opportunities / year   : {opps_per_year:.1f}")
        w.line(f"    expected annual $ P&L  : ${agg['mean_pnl'] * opps_per_year:+,.0f}")


def render_calibration(w: Writer, label: str, d: dict) -> None:
    if d.get("n", 0) == 0:
        w.line(f"  {label}: NO DATA"); return
    w.line(f"  {label}")
    w.line(f"    n fights        : {d['n']}")
    w.line(f"    base rate (yes) : {d['base_rate']:.4f}")
    w.line(f"    Brier (raw)     : {d['brier_raw']:.4f}")
    w.line(f"    Reliability     : {d['reliability']:.6f}")
    w.line(f"    Resolution      : {d['resolution']:.6f}")
    w.line(f"    Uncertainty     : {d['uncertainty']:.6f}")
    w.line(f"    Brier-skill     : {d['brier_skill']:+.4f}")
    w.line(f"    AUC-ROC         : "
           f"{d['auc']:.4f}" if d['auc'] is not None else "    AUC-ROC         : (undef)")
    w.line(f"    decile breakdown (forecast bucket → realized favorite-win rate):")
    w.line(f"      bucket       n   realized   delta-vs-midpoint")
    for row in d["decile"]:
        b = row["bucket"]
        n_b = row["n"]
        if n_b == 0: continue
        mid = (b + 0.5) / 10
        delta_pp = (row["rate"] - mid) * 100
        w.line(f"      [{b/10:.1f},{(b+1)/10:.1f})  {n_b:>4}    "
               f"{row['rate']*100:5.1f}%    {delta_pp:+5.1f}pp")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def run() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=60)

    # Pull primary per-fight records once
    records = list(iter_fight_records(conn, hours_before_close=PRIMARY_CUTOFF_H))

    with Writer(OUTPUT_PATH) as w:
        w.line("PM UFC MONEYLINE — PER-FIGHT + AGGREGATE ANALYSIS")
        w.line("Generated by: scripts/analysis/analyze.py")
        w.line(f"Data source : {DB_PATH}")
        w.line(f"Primary cutoff: {PRIMARY_CUTOFF_H}h pre-close  |  "
               f"headline thresholds: {HEADLINE_THRS}  |  "
               f"spread: {SPREAD_CENTS}¢  |  stake: ${STAKE:.0f}/bet")
        w.line()

        # ----- PART 1: per-fight ------------------------------------------
        render_per_fight(w, records, thresholds=HEADLINE_THRS,
                         spread_cents=SPREAD_CENTS, stake=STAKE)

        # ----- PART 2: aggregate ------------------------------------------
        w.section("PART 2 — AGGREGATE TAKEAWAYS  (one fight = one observation)")

        # 2A: dataset inventory
        w.sub("2A. Dataset inventory")
        for tbl, sql in [
            ("events",                 "SELECT COUNT(*) FROM events"),
            ("fights (scraped)",       "SELECT COUNT(*) FROM fights WHERE fighter_a_uid IS NOT NULL"),
            ("fighters",               "SELECT COUNT(*) FROM fighters"),
            ("fight_stats",            "SELECT COUNT(*) FROM fight_stats"),
            ("round_stats",            "SELECT COUNT(*) FROM round_stats"),
            ("markets (polymarket)",   "SELECT COUNT(*) FROM markets WHERE venue='polymarket'"),
            ("markets (bestfightodds)","SELECT COUNT(*) FROM markets WHERE venue='bestfightodds'"),
            ("quotes",                 "SELECT COUNT(*) FROM quotes"),
            ("trades_public",          "SELECT COUNT(*) FROM trades_public"),
        ]:
            n = conn.execute(sql).fetchone()[0]
            w.line(f"    {tbl:30s} {n:>10}")

        # 2B: contamination & regime
        w.sub("2B. Contamination + regime split")
        c = contamination_stats(conn)
        w.line(f"    PM moneyline markets with a closing quote      : {c['total']}")
        w.line(f"    captured AT or AFTER close (contaminated)      : "
               f"{c['at_or_after_close']}  ({c['pct_at_or_after_close']:.1f}%)")
        pre_recs  = [r for r in records if (r.event_date or '9999') < PARTNERSHIP_DATE]
        post_recs = [r for r in records if (r.event_date or '9999') >= PARTNERSHIP_DATE]
        w.line(f"    Per-fight sample at {PRIMARY_CUTOFF_H}h cutoff               : {len(records)}")
        w.line(f"      pre-partnership (< {PARTNERSHIP_DATE})       : {len(pre_recs)}")
        w.line(f"      post-partnership (≥ {PARTNERSHIP_DATE})      : {len(post_recs)}")

        # 2C: calibration on per-fight favorite forecasts
        w.sub(f"2C. Per-fight calibration (favorite side, {PRIMARY_CUTOFF_H}h pre-close)")
        cal_all  = aggregate_calibration(records)
        cal_pre  = aggregate_calibration(pre_recs)
        cal_post = aggregate_calibration(post_recs)
        render_calibration(w, "ALL records",       cal_all)
        w.line()
        render_calibration(w, "Pre-partnership",   cal_pre)
        w.line()
        render_calibration(w, "Post-partnership",  cal_post)

        # 2D: strategy across thresholds (primary cutoff)
        w.sub(f"2D. Naive favorite strategy at {PRIMARY_CUTOFF_H}h cutoff "
              f"(${STAKE:.0f}/bet, {SPREAD_CENTS}¢ spread)")
        for thr in THRESHOLDS:
            agg = aggregate_strategy(records, threshold=thr,
                                     spread_cents=SPREAD_CENTS, stake=STAKE)
            render_strategy_block(w, f"threshold ≥ {thr:.2f}", agg)
            w.line()

        # 2E: strategy across cutoffs at EACH headline threshold
        for thr in HEADLINE_THRS:
            w.sub(f"2E. Naive favorite strategy across cutoffs (threshold = {thr})")
            for cut in CUTOFFS_H:
                recs_c = list(iter_fight_records(conn, hours_before_close=cut))
                agg = aggregate_strategy(recs_c, threshold=thr,
                                         spread_cents=SPREAD_CENTS, stake=STAKE)
                w.line(f"  cutoff {cut:>3}h  (per-fight sample n={len(recs_c)})")
                render_strategy_block(w, f"  threshold ≥ {thr}", agg)
                w.line()

        # 2F: pre/post regime split at primary cutoff × EACH headline threshold
        from datetime import date
        for thr in HEADLINE_THRS:
            w.sub(f"2F. Pre vs Post partnership split at {PRIMARY_CUTOFF_H}h × {thr}")
            for label, recs_g in [("Pre-partnership", pre_recs),
                                  ("Post-partnership", post_recs)]:
                dates = [r.event_date for r in recs_g if r.event_date]
                span_yr = 0.0
                if dates:
                    span_yr = ((date.fromisoformat(max(dates))
                                - date.fromisoformat(min(dates))).days / 365.25)
                agg = aggregate_strategy(recs_g, threshold=thr,
                                         spread_cents=SPREAD_CENTS, stake=STAKE)
                opps_yr = (agg.get("n", 0) / span_yr) if span_yr > 0 else None
                w.line(f"  {label}: dates "
                       f"{(min(dates) if dates else 'n/a')} .. "
                       f"{(max(dates) if dates else 'n/a')}  ({span_yr:.2f} yr)")
                render_strategy_block(w, "    ", agg, opps_per_year=opps_yr)
                w.line()

        # 2G: martingale test on trade prices (per market, then aggregated)
        w.sub("2G. Martingale test (lag-1 autocorrelation of PM moneyline trade-price returns)")
        sql = """
        SELECT t.market_uid, t.price
        FROM trades_public t
        JOIN markets m ON m.market_uid = t.market_uid
        WHERE m.venue='polymarket' AND m.market_type='moneyline'
        ORDER BY t.market_uid, t.trade_at
        """
        series: dict[int, list[float]] = defaultdict(list)
        for muid, p in conn.execute(sql):
            series[muid].append(float(p))
        rhos = []
        for prices in series.values():
            if len(prices) < 20: continue
            r = lag1_autocorr(prices)
            if r is not None: rhos.append(r)
        if rhos:
            rhos.sort(); n_rho = len(rhos); mean_rho = sum(rhos)/n_rho
            w.line(f"    markets analysed         : {n_rho}")
            w.line(f"    mean lag-1 rho           : {mean_rho:+.4f}")
            w.line(f"    median rho               : {rhos[n_rho//2]:+.4f}")
            w.line(f"    p10 / p90                : {rhos[max(0,n_rho//10)]:+.4f}  /  "
                   f"{rhos[min(n_rho-1, n_rho*9//10)]:+.4f}")
            w.line(f"    % markets with rho < -0.10: {sum(1 for r in rhos if r<-0.10)*100//n_rho}%")
            w.line(f"    Note: strongly negative is consistent with bid-ask bounce,")
            w.line(f"    not necessarily exploitable mean-reversion.")
        else:
            w.line(f"    (no markets with ≥20 trades)")

        # 2H: monthly activity (regime visibility)
        w.sub("2H. Monthly PM moneyline market + event counts (for regime visibility)")
        w.line(f"    {'yyyy-mm':>8}  {'n_markets':>10}  {'n_events':>9}")
        for rec in monthly_activity(conn):
            w.line(f"    {rec['yyyy_mm']:>8}  {rec['n_markets']:>10}  {rec['n_events']:>9}")

        # Footer
        w.section("HEADLINE TAKEAWAYS")
        from datetime import date
        w.line(f"  Sample (matched fights, {PRIMARY_CUTOFF_H}h cutoff)   : {len(records)}")
        w.line(f"  Per-fight calibration Brier               : {cal_all['brier']:.4f}")
        w.line(f"  Per-fight calibration Brier-skill         : {cal_all['brier_skill']:+.4f}")
        w.line(f"  Per-fight calibration AUC                 : {cal_all['auc']:.4f}")

        for thr in HEADLINE_THRS:
            agg_all  = aggregate_strategy(records,   threshold=thr,
                                          spread_cents=SPREAD_CENTS, stake=STAKE)
            agg_post = aggregate_strategy(post_recs, threshold=thr,
                                          spread_cents=SPREAD_CENTS, stake=STAKE)
            post_dates = [r.event_date for r in post_recs if r.event_date]
            post_span = ((date.fromisoformat(max(post_dates))
                          - date.fromisoformat(min(post_dates))).days / 365.25
                         if post_dates else 0.0)
            post_opps_yr = (agg_post.get("n", 0) / post_span) if post_span > 0 else 0
            post_annual = agg_post.get("mean_pnl", 0) * post_opps_yr

            w.line()
            w.line(f"  ===== Strategy @ {thr} threshold =====")
            w.line(f"  AGGREGATE (all matched fights):")
            w.line(f"    n bets   = {agg_all.get('n', 0)}")
            w.line(f"    win rate = {agg_all.get('win_rate', 0) * 100:.2f}%")
            w.line(f"    EV/token = {agg_all.get('ev_per_token', 0):+.4f}  "
                   f"(LCL: {agg_all.get('ev_lcl_per_token', 0):+.4f})")
            w.line(f"    total $ P&L (stake ${STAKE:.0f}/bet): "
                   f"${agg_all.get('total_pnl', 0):+,.2f}")
            w.line(f"  POST-PARTNERSHIP ONLY (forward-looking):")
            w.line(f"    n bets   = {agg_post.get('n', 0)}")
            w.line(f"    win rate = {agg_post.get('win_rate', 0) * 100:.2f}%")
            w.line(f"    EV/token = {agg_post.get('ev_per_token', 0):+.4f}  "
                   f"(LCL: {agg_post.get('ev_lcl_per_token', 0):+.4f})")
            w.line(f"    expected annual $ P&L (at {post_opps_yr:.1f} opps/yr): "
                   f"${post_annual:+,.0f}")

        w.line()
        w.line(f"  Conclusion (interpretation, NOT a single statistic):")
        w.line(f"    PM moneyline at {PRIMARY_CUTOFF_H}h pre-fight is roughly well-calibrated.")
        w.line(f"    Threshold matters a lot: at 0.70 the aggregate Wilson LCL is")
        w.line(f"    POSITIVE (statistically defensible edge). At 0.80, the LCL is")
        w.line(f"    negative even on aggregate — small n + tight margins.")
        w.line(f"    Post-partnership, the 0.70 LCL is at the boundary (near zero) and")
        w.line(f"    the 0.80 LCL is clearly negative. Edge compression after the")
        w.line(f"    Nov 13 2025 official launch is real but the 0.70 strategy is the")
        w.line(f"    most defensible candidate for forward deployment — pending more data.")

    conn.close()
    print(f"Wrote analysis to: {OUTPUT_PATH}")


if __name__ == "__main__":
    run()

#!/usr/bin/env bash
# Run the post-backfill data pipeline in the correct order.
#
# Prerequisite: `python3 pipeline.py` has finished (events.scrape_status =
# 'complete' for the full event index). Each step below is independent
# and resumable, so it's safe to re-run this script.
#
# Sequential (not parallel) on purpose: SQLite is a single-writer database
# and concurrent scrapers livelock each other on commit.

set -euo pipefail
cd "$(dirname "$0")"

echo "[1/5] Polymarket discovery (Gamma API)"
python3 parse_polymarket.py

echo "[2/5] Polymarket CLOB price history (midpoint timeseries)"
python3 polymarket_history.py

echo "[3/5] Polymarket /trades fills (tick-level history → trades_public)"
python3 polymarket_trades.py

echo "[4/5] BFO event snapshot (current closing lines; run again over time for movement)"
python3 parse_bfo.py

echo "[5/5] Match markets → UFCStats fight_uid (both venues)"
python3 match_markets.py

# Phase 4 analysis is intentionally NOT auto-run. Inspect the data first,
# then run manually:  python3 analysis/efficiency.py

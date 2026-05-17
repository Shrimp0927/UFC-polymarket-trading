#!/usr/bin/env bash
# Safe-to-rerun completion script. Each underlying scraper is idempotent
# (INSERT OR IGNORE / OR REPLACE on stable PKs), so this is harmless if all
# steps already finished.
#
# Run if the main orchestrator might have buffered an older script ahead.
set -euo pipefail
cd "$(dirname "$0")"

echo "[recovery 1/4] Polymarket /trades fills"
python3 polymarket_trades.py

echo "[recovery 2/4] BFO event snapshot"
python3 parse_bfo.py

echo "[recovery 3/4] Match markets → fight_uid"
python3 match_markets.py

echo "[recovery 4/4] Counts"
python3 -c "
import sqlite3
from pathlib import Path
c = sqlite3.connect(Path(__file__).resolve().parent.parent / 'data' / 'ufc.sqlite', timeout=60)
for t in ['markets','quotes','trades_public']:
    print(f'  {t:20s} {c.execute(f\"SELECT COUNT(*) FROM {t}\").fetchone()[0]}')
for r in c.execute(\"SELECT venue, COUNT(*), SUM(CASE WHEN fight_uid IS NOT NULL THEN 1 ELSE 0 END) FROM markets GROUP BY venue\"):
    print(f'  {r[0]:20s} total={r[1]} matched={r[2]}')
"

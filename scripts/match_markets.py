"""Venue-agnostic matcher: link every market to its canonical UFCStats fight_uid.

Currently supports Polymarket and BestFightOdds — each just needs its own
`(date, name-tokens)` extraction. Shared scoring + write logic.

Usage:
    python3 match_markets.py                 # both venues
    python3 match_markets.py --venue polymarket
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from db import connect

# ---------- shared tokenization --------------------------------------------

_STOP = {
    "will", "win", "by", "the", "vs", "fight", "go", "distance", "ko", "tko",
    "submission", "decision", "points", "or", "and", "be", "next", "ufc",
    "abc", "fighter", "who", "in", "round", "any", "other", "method",
    "championship", "champion", "title", "bout", "main", "event", "co",
    "card", "night", "live", "watch", "ppv", "happen", "take", "place",
    "this", "year", "month", "week", "weekend", "for", "to", "of", "on",
    "at", "result", "outcome", "scheduled", "an", "as", "if", "is", "are",
    "yes", "no", "over", "under", "draw", "nc", "first", "second", "third",
    "fourth", "fifth", "pre-show", "preshow", "parlay",
}
_TOKEN_RE = re.compile(r"[a-z]+")


def name_tokens(*texts: str | None) -> set[str]:
    out: set[str] = set()
    for t in texts:
        if not t:
            continue
        for w in _TOKEN_RE.findall(t.lower()):
            if len(w) >= 3 and w not in _STOP:
                out.add(w)
    return out


# ---------- venue-specific extraction --------------------------------------

def _polymarket_extract(market: dict) -> tuple[str | None, set[str]]:
    try:
        payload = json.loads(market["raw_payload"] or "{}")
    except json.JSONDecodeError:
        return None, set()
    pm_event = payload.get("polymarket_event") or {}
    pm_market = payload.get("polymarket_market") or {}
    date = (pm_event.get("endDate") or pm_event.get("startDate") or "")[:10] or None
    try:
        outcomes = json.loads(pm_market.get("outcomes") or "[]")
    except json.JSONDecodeError:
        outcomes = []
    tokens = name_tokens(
        market["question_text"],
        market["selection"],
        pm_market.get("groupItemTitle"),
        *outcomes,
    )
    return date, tokens


def _bfo_extract(market: dict) -> tuple[str | None, set[str]]:
    try:
        payload = json.loads(market["raw_payload"] or "{}")
    except json.JSONDecodeError:
        return None, set()
    date = (market["closes_at"] or "")[:10] or None
    tokens = name_tokens(
        payload.get("fighter_a_name"),
        payload.get("fighter_b_name"),
    )
    return date, tokens


_EXTRACTORS = {
    "polymarket": _polymarket_extract,
    "bestfightodds": _bfo_extract,
}

# Market_types we want to attach to a fight (skip meta/parlay/scheduling).
_FIGHT_OUTCOME_TYPES = (
    "moneyline", "method_ko", "method_tko", "method_ko_or_tko",
    "method_sub", "method_dec", "method_other", "distance",
    "round_finish", "rounds_o15", "rounds_o25", "rounds_o35",
    "rounds_o45", "round_starts",
)


# ---------- scoring --------------------------------------------------------

def fetch_candidates(conn, pm_date: str, window_days: int = 2):
    return conn.execute(
        """
        SELECT f.fight_uid, fa.name, fb.name, e.date
        FROM fights f
        JOIN events    e  ON e.event_uid = f.event_uid
        JOIN fighters  fa ON fa.fighter_uid = f.fighter_a_uid
        JOIN fighters  fb ON fb.fighter_uid = f.fighter_b_uid
        WHERE e.date IS NOT NULL
          AND ABS(julianday(e.date) - julianday(?)) <= ?
        """,
        (pm_date, window_days),
    ).fetchall()


def best_match(tokens: set[str], candidates) -> tuple[int | None, int, list[int]]:
    scored: dict[int, int] = {}
    for fight_uid, a_name, b_name, _date in candidates:
        f_tokens = name_tokens(a_name, b_name)
        score = len(tokens & f_tokens)
        if score > 0:
            scored[fight_uid] = score
    if not scored:
        return None, 0, []
    best = max(scored.values())
    winners = [uid for uid, s in scored.items() if s == best]
    return (winners[0] if len(winners) == 1 else None), best, winners


# ---------- runner ---------------------------------------------------------

def run(venue: str | None = None, write_csv: Path | None = None) -> None:
    conn = connect()
    type_list = ",".join(f"'{t}'" for t in _FIGHT_OUTCOME_TYPES)
    where = [f"market_type IN ({type_list})", "fight_uid IS NULL"]
    if venue:
        where.append(f"venue = '{venue}'")
    else:
        where.append(f"venue IN ({','.join(repr(v) for v in _EXTRACTORS)})")
    sql = (f"SELECT market_uid, venue, question_text, selection, closes_at, "
           f"       raw_payload "
           f"FROM markets WHERE {' AND '.join(where)}")
    rows = conn.execute(sql).fetchall()
    print(f"[match] {len(rows)} unmatched markets across venues {set(r[1] for r in rows)}")

    matched = ambiguous = no_date = no_overlap = no_candidate = 0
    unmatched: list[dict] = []
    cand_cache: dict[str, list] = {}

    for market_uid, venue_, q, sel, closes_at, payload in rows:
        market = {"market_uid": market_uid, "venue": venue_,
                  "question_text": q, "selection": sel,
                  "closes_at": closes_at, "raw_payload": payload}
        extract = _EXTRACTORS[venue_]
        pm_date, tokens = extract(market)
        if not pm_date:
            no_date += 1
            unmatched.append({"market_uid": market_uid, "venue": venue_,
                              "reason": "no_date"})
            continue
        if not tokens:
            unmatched.append({"market_uid": market_uid, "venue": venue_,
                              "reason": "no_tokens"})
            continue
        if pm_date not in cand_cache:
            cand_cache[pm_date] = fetch_candidates(conn, pm_date)
        cands = cand_cache[pm_date]
        if not cands:
            no_candidate += 1
            unmatched.append({"market_uid": market_uid, "venue": venue_,
                              "reason": "no_candidate", "date": pm_date})
            continue
        fid, score, ties = best_match(tokens, cands)
        if fid is None and ties:
            ambiguous += 1
            unmatched.append({"market_uid": market_uid, "venue": venue_,
                              "reason": "ambiguous", "date": pm_date,
                              "ties": ",".join(map(str, ties))})
            continue
        if fid is None:
            no_overlap += 1
            unmatched.append({"market_uid": market_uid, "venue": venue_,
                              "reason": "no_overlap", "date": pm_date,
                              "tokens": " ".join(sorted(tokens))})
            continue
        conn.execute("UPDATE markets SET fight_uid=? WHERE market_uid=?",
                     (fid, market_uid))
        matched += 1
    conn.commit()
    print(f"[match] matched     = {matched}")
    print(f"[match] ambiguous   = {ambiguous}")
    print(f"[match] no_date     = {no_date}")
    print(f"[match] no_candidate= {no_candidate}")
    print(f"[match] no_overlap  = {no_overlap}")

    if write_csv:
        write_csv.parent.mkdir(parents=True, exist_ok=True)
        with open(write_csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=[
                "market_uid","venue","reason","date","ties","tokens",
            ])
            w.writeheader()
            for r in unmatched:
                w.writerow({k: r.get(k, "") for k in w.fieldnames})
        print(f"[match] unmatched written to {write_csv}")
    conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--venue", choices=list(_EXTRACTORS), default=None)
    ap.add_argument("--csv", type=Path,
                    default=Path(__file__).resolve().parent.parent
                            / "data" / "unmatched_markets.csv")
    args = ap.parse_args()
    run(venue=args.venue, write_csv=args.csv)


if __name__ == "__main__":
    main()

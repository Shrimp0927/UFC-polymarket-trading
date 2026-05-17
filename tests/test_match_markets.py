"""Matcher: market → fight_uid via date + name-token overlap.

Invariants this protects:
- Stopwords (will/win/by/the/round/etc.) never act as name tokens.
- A clean two-token match wins over a one-token match.
- Equal-score candidates → None (ambiguous, written to CSV instead).
- Date window is ±2 days; outside the window → no candidate.
- Both Polymarket and BFO payloads extract correctly.
"""

from __future__ import annotations

import json


def test_name_tokens_strips_stopwords():
    from match_markets import name_tokens
    out = name_tokens("Will Alex Pereira win by KO/TKO?")
    assert out == {"alex", "pereira"}, out
    # 'will', 'win', 'by', 'ko', 'tko' are stopwords; len<3 also drops 'by'.


def test_name_tokens_returns_empty_for_yes_no_only():
    from match_markets import name_tokens
    assert name_tokens("yes", "no") == set()


def test_name_tokens_handles_apostrophes_and_hyphens():
    """Last name like 'O'Malley' or 'Du-Plessis' — punctuation drops out."""
    from match_markets import name_tokens
    out = name_tokens("Sean O'Malley vs. Aljamain Sterling")
    # 'sean' is 4 chars, 'malley' (after apostrophe strip), 'aljamain', 'sterling'
    assert "sean" in out
    assert "malley" in out
    assert "aljamain" in out
    assert "sterling" in out


# ---------- scoring -------------------------------------------------------

def _make_candidates(rows):
    """rows = [(fight_uid, name_a, name_b, date)]"""
    return rows


def test_best_match_picks_higher_score(conn):
    from match_markets import best_match
    candidates = _make_candidates([
        (1, "Alex Pereira", "Jamahal Hill", "2024-04-13"),
        (2, "Bo Nickal", "Cody Brundage", "2024-04-13"),
    ])
    tokens = {"pereira", "alex"}      # both match candidate 1
    fid, score, ties = best_match(tokens, candidates)
    assert fid == 1
    assert score == 2
    assert ties == [1]


def test_best_match_returns_none_on_tie(conn):
    """Two candidates with equal score → ambiguous, no winner."""
    from match_markets import best_match
    candidates = _make_candidates([
        (1, "Jon Smith", "Mike Jones",  "2024-04-13"),
        (2, "Jon Doe",   "Mike Brown",  "2024-04-13"),
    ])
    tokens = {"jon"}            # appears in both candidates
    fid, score, ties = best_match(tokens, candidates)
    assert fid is None
    assert score == 1
    assert sorted(ties) == [1, 2]


def test_best_match_returns_none_when_no_overlap(conn):
    from match_markets import best_match
    candidates = _make_candidates([
        (1, "Alex Pereira", "Jamahal Hill", "2024-04-13"),
    ])
    tokens = {"nobody", "actual"}
    fid, score, ties = best_match(tokens, candidates)
    assert fid is None
    assert score == 0
    assert ties == []


# ---------- date window ---------------------------------------------------

def _seed_fight(conn, a_name: str, b_name: str, ev_date: str) -> int:
    """Insert a complete (event, fighters, fight) so fetch_candidates can see it."""
    cur = conn.execute(
        "INSERT INTO events (name, date) VALUES (?, ?)",
        ("ev-" + ev_date, ev_date))
    eid = cur.lastrowid
    cur = conn.execute("INSERT INTO fighters (name) VALUES (?)", (a_name,))
    a = cur.lastrowid
    cur = conn.execute("INSERT INTO fighters (name) VALUES (?)", (b_name,))
    b = cur.lastrowid
    cur = conn.execute(
        "INSERT INTO fights (event_uid, fighter_a_uid, fighter_b_uid) "
        "VALUES (?,?,?)", (eid, a, b))
    return cur.lastrowid


def test_fetch_candidates_respects_2day_window(conn):
    from match_markets import fetch_candidates
    fid = _seed_fight(conn, "Alex Pereira", "Jamahal Hill", "2024-04-13")
    # Within ±2 days
    assert any(c[0] == fid for c in fetch_candidates(conn, "2024-04-13"))
    assert any(c[0] == fid for c in fetch_candidates(conn, "2024-04-11"))
    assert any(c[0] == fid for c in fetch_candidates(conn, "2024-04-15"))
    # 3 days out → excluded
    assert not any(c[0] == fid for c in fetch_candidates(conn, "2024-04-10"))
    assert not any(c[0] == fid for c in fetch_candidates(conn, "2024-04-16"))


# ---------- venue-specific extractors -------------------------------------

def test_polymarket_extract_pulls_date_and_names():
    from match_markets import _polymarket_extract
    market = {
        "venue": "polymarket",
        "question_text": "UFC 300: Alex Pereira vs Jamahal Hill",
        "selection": "pereira",
        "closes_at": None,
        "raw_payload": json.dumps({
            "polymarket_event": {"endDate": "2024-04-13T12:00:00Z"},
            "polymarket_market": {
                "outcomes": json.dumps(["Pereira", "Hill"]),
                "groupItemTitle": "Pereira vs Hill",
            },
        }),
    }
    pm_date, tokens = _polymarket_extract(market)
    assert pm_date == "2024-04-13"
    assert "pereira" in tokens
    assert "hill" in tokens
    assert "alex" in tokens


def test_bfo_extract_pulls_date_and_names():
    from match_markets import _bfo_extract
    market = {
        "venue": "bestfightodds",
        "question_text": "Ivan Erslan vs Tuco Tokkos (FanDuel)",
        "selection": "fighter_a",
        "closes_at": "2026-05-16",
        "raw_payload": json.dumps({
            "fighter_a_name": "Ivan Erslan",
            "fighter_b_name": "Tuco Tokkos",
            "book": "FanDuel",
        }),
    }
    pm_date, tokens = _bfo_extract(market)
    assert pm_date == "2026-05-16"
    assert "erslan" in tokens
    assert "tokkos" in tokens


# ---------- end-to-end run --------------------------------------------------

def test_run_attaches_polymarket_market_to_correct_fight(
    conn, temp_db_path, monkeypatch
):
    """End-to-end matcher run: seed fight + insert PM market → fight_uid set."""
    import match_markets

    fid = _seed_fight(conn, "Alex Pereira", "Jamahal Hill", "2024-04-13")
    payload = json.dumps({
        "polymarket_event": {"endDate": "2024-04-13T12:00:00Z"},
        "polymarket_market": {
            "outcomes": json.dumps(["Pereira", "Hill"]),
            "groupItemTitle": "Pereira vs Hill",
        },
    })
    conn.execute(
        """INSERT INTO markets (
              venue, venue_market_id, market_type, selection,
              question_text, closes_at, raw_payload
           ) VALUES ('polymarket','tok1','moneyline','pereira',
                     'UFC 300: Alex Pereira vs Jamahal Hill',
                     NULL, ?)""", (payload,))
    conn.commit()

    # match_markets.run() opens its own connection via db.connect(), which
    # now reads DB_PATH at call time (the temp_db_path fixture redirects it).
    match_markets.run()

    # run() closes its connection; reopen for the assertion via a fresh
    # sqlite3 handle pointing at the same temp DB file.
    import sqlite3
    fresh = sqlite3.connect(temp_db_path)
    res = fresh.execute(
        "SELECT fight_uid FROM markets WHERE venue_market_id='tok1'"
    ).fetchone()[0]
    fresh.close()
    assert res == fid

"""SQLite schema for the UFC dataset (canonical-ID design).

Two-layer design so we can add Sherdog / BestFightOdds / Tapology / etc.
without ID collisions:

* `events`, `fighters`, `fights` carry **canonical surrogate UIDs** that we
  own (autoincrement integers). All foreign keys point at these.
* `event_external_ids`, `fighter_external_ids`, `fight_external_ids` map each
  canonical UID to per-source slugs (e.g. UFCStats hex slugs, Sherdog IDs).
  PK is (source, external_id) so the same external slug can never be
  attached to two canonical rows for the same source.

Resolver helpers (`resolve_or_create_*`) do the slug → UID translation at
the write boundary so parsers stay source-agnostic.

`fight_stats` and `round_stats` stay keyed on UIDs. They're currently
UFCStats-specific (no other site exposes per-round breakdowns). If a future
source contributes the same fields we'll layer it via a `source` column or a
separate table — not a problem worth solving now.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ufc.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_uid       INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT,
    date            TEXT,
    location        TEXT,
    scrape_status   TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'complete'
    expected_fights INTEGER,
    scraped_at      TEXT
);

CREATE TABLE IF NOT EXISTS event_external_ids (
    event_uid     INTEGER NOT NULL REFERENCES events(event_uid),
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    url           TEXT,
    PRIMARY KEY (source, external_id),
    UNIQUE (event_uid, source)
);

CREATE TABLE IF NOT EXISTS fighters (
    fighter_uid   INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT,
    nickname      TEXT,
    height_in     REAL,
    weight_lb     REAL,
    reach_in      REAL,
    stance        TEXT,
    dob           TEXT,
    wins          INTEGER,
    losses        INTEGER,
    draws         INTEGER,
    nc            INTEGER,
    slpm          REAL,
    str_acc       REAL,
    sapm          REAL,
    str_def       REAL,
    td_avg        REAL,
    td_acc        REAL,
    td_def        REAL,
    sub_avg       REAL,
    scraped_at    TEXT
);

CREATE TABLE IF NOT EXISTS fighter_external_ids (
    fighter_uid   INTEGER NOT NULL REFERENCES fighters(fighter_uid),
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    url           TEXT,
    PRIMARY KEY (source, external_id),
    UNIQUE (fighter_uid, source)
);

CREATE TABLE IF NOT EXISTS fights (
    fight_uid     INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid     INTEGER NOT NULL REFERENCES events(event_uid),
    bout_order    INTEGER,
    weight_class  TEXT,
    is_title      INTEGER DEFAULT 0,
    is_main_event INTEGER DEFAULT 0,
    gender        TEXT,
    fighter_a_uid INTEGER REFERENCES fighters(fighter_uid),
    fighter_b_uid INTEGER REFERENCES fighters(fighter_uid),
    winner_uid    INTEGER REFERENCES fighters(fighter_uid),
    result        TEXT,
    method        TEXT,
    method_detail TEXT,
    end_round     INTEGER,
    end_time      TEXT,
    time_format   TEXT,
    referee       TEXT,
    bonus         TEXT,
    scraped_at    TEXT
);

CREATE TABLE IF NOT EXISTS fight_external_ids (
    fight_uid     INTEGER NOT NULL REFERENCES fights(fight_uid),
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    url           TEXT,
    PRIMARY KEY (source, external_id),
    UNIQUE (fight_uid, source)
);

CREATE TABLE IF NOT EXISTS fight_stats (
    fight_uid     INTEGER NOT NULL REFERENCES fights(fight_uid),
    fighter_uid   INTEGER NOT NULL REFERENCES fighters(fighter_uid),
    kd            INTEGER,
    sig_str_l     INTEGER, sig_str_a INTEGER,
    total_str_l   INTEGER, total_str_a INTEGER,
    td_l          INTEGER, td_a INTEGER,
    sub_att       INTEGER,
    rev           INTEGER,
    ctrl_sec      INTEGER,
    head_l        INTEGER, head_a INTEGER,
    body_l        INTEGER, body_a INTEGER,
    leg_l         INTEGER, leg_a INTEGER,
    distance_l    INTEGER, distance_a INTEGER,
    clinch_l      INTEGER, clinch_a INTEGER,
    ground_l      INTEGER, ground_a INTEGER,
    PRIMARY KEY (fight_uid, fighter_uid)
);

CREATE TABLE IF NOT EXISTS round_stats (
    fight_uid     INTEGER NOT NULL REFERENCES fights(fight_uid),
    fighter_uid   INTEGER NOT NULL REFERENCES fighters(fighter_uid),
    round         INTEGER NOT NULL,
    kd            INTEGER,
    sig_str_l     INTEGER, sig_str_a INTEGER,
    total_str_l   INTEGER, total_str_a INTEGER,
    td_l          INTEGER, td_a INTEGER,
    sub_att       INTEGER,
    rev           INTEGER,
    ctrl_sec      INTEGER,
    head_l        INTEGER, head_a INTEGER,
    body_l        INTEGER, body_a INTEGER,
    leg_l         INTEGER, leg_a INTEGER,
    distance_l    INTEGER, distance_a INTEGER,
    clinch_l      INTEGER, clinch_a INTEGER,
    ground_l      INTEGER, ground_a INTEGER,
    PRIMARY KEY (fight_uid, fighter_uid, round)
);

CREATE INDEX IF NOT EXISTS idx_fights_event_uid  ON fights(event_uid);
CREATE INDEX IF NOT EXISTS idx_fights_a          ON fights(fighter_a_uid);
CREATE INDEX IF NOT EXISTS idx_fights_b          ON fights(fighter_b_uid);
CREATE INDEX IF NOT EXISTS idx_round_fight       ON round_stats(fight_uid);
CREATE INDEX IF NOT EXISTS idx_fight_ext_uid     ON fight_external_ids(fight_uid);
CREATE INDEX IF NOT EXISTS idx_fighter_ext_uid   ON fighter_external_ids(fighter_uid);
CREATE INDEX IF NOT EXISTS idx_event_ext_uid     ON event_external_ids(event_uid);

-- ---------------------------------------------------------------------------
-- Phase 2: market data (venue-agnostic so Polymarket, BFO, Pinnacle, etc.
-- all land in the same two tables).
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS markets (
    market_uid       INTEGER PRIMARY KEY AUTOINCREMENT,
    fight_uid        INTEGER REFERENCES fights(fight_uid),   -- NULL until matched
    venue            TEXT NOT NULL,                          -- 'polymarket','bestfightodds','pinnacle',...
    venue_market_id  TEXT NOT NULL,                          -- their slug/token/id
    market_type      TEXT NOT NULL,                          -- 'moneyline','method_ko','method_sub','method_dec','distance','round_1_finish','combo_a_by_ko',...
    selection        TEXT NOT NULL,                          -- 'fighter_a','fighter_b','yes','no','over','under',...
    question_text    TEXT,                                   -- original question / market name for forensics
    opens_at         TEXT,
    closes_at        TEXT,
    resolution       TEXT,                                   -- 'yes'/'no'/NULL once known
    raw_payload      TEXT,                                   -- JSON blob, for re-parsing without re-fetching
    scraped_at       TEXT,
    UNIQUE (venue, venue_market_id, selection)
);

CREATE TABLE IF NOT EXISTS quotes (
    market_uid       INTEGER NOT NULL REFERENCES markets(market_uid),
    captured_at      TEXT NOT NULL,                          -- ISO timestamp with tz
    bid              REAL, bid_size REAL,
    ask              REAL, ask_size REAL,
    mid              REAL,
    last_trade       REAL, last_size REAL,
    decimal_odds     REAL,                                   -- for sportsbook-style sources
    american_odds    INTEGER,
    PRIMARY KEY (market_uid, captured_at)
);

CREATE TABLE IF NOT EXISTS trades_public (
    market_uid       INTEGER NOT NULL REFERENCES markets(market_uid),
    venue_trade_id   TEXT NOT NULL,                          -- venue's unique fill id (polymarket exposes one)
    trade_at         TEXT NOT NULL,
    price            REAL NOT NULL,
    size             REAL NOT NULL,
    side             TEXT,                                   -- 'buy'/'sell' if known
    taker_address    TEXT,                                   -- on-chain taker (polymarket)
    PRIMARY KEY (market_uid, venue_trade_id)
);

CREATE INDEX IF NOT EXISTS idx_markets_fight   ON markets(fight_uid);
CREATE INDEX IF NOT EXISTS idx_markets_venue   ON markets(venue, venue_market_id);
CREATE INDEX IF NOT EXISTS idx_quotes_market   ON quotes(market_uid);
CREATE INDEX IF NOT EXISTS idx_trades_market   ON trades_public(market_uid);
"""


_MIGRATIONS = [
    # idempotent: each ALTER fails with "duplicate column" if already applied.
    "ALTER TABLE events ADD COLUMN scrape_status TEXT NOT NULL DEFAULT 'pending'",
    "ALTER TABLE events ADD COLUMN expected_fights INTEGER",
]


def _apply_migrations(conn: sqlite3.Connection) -> None:
    for stmt in _MIGRATIONS:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise


def connect(path: Path | None = None) -> sqlite3.Connection:
    # Look up DB_PATH at call time so tests can monkeypatch it. Capturing
    # it as a default would freeze the path at import time and tests would
    # silently scribble on the production DB.
    if path is None:
        path = DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL: readers don't block writers and vice versa. Persistent — once set,
    # the file stays WAL until explicitly changed. Lets the Polymarket scraper
    # write to `markets` while the UFCStats backfill is still writing `fights`.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")  # safe with WAL, big speedup
    conn.executescript(SCHEMA)
    _apply_migrations(conn)
    return conn


# --- Resumability helpers: watermark + per-event status + slug pre-load. ---

def compute_watermark(conn: sqlite3.Connection) -> str | None:
    """Latest event.date where every event with date <= D is `complete`.

    Strict: any incomplete event introduces a 'hole' and the watermark stops
    at the date just before it. NULL if no completes exist yet.
    """
    row = conn.execute(
        """
        SELECT MAX(date) FROM events
        WHERE scrape_status = 'complete'
          AND date IS NOT NULL
          AND date < COALESCE(
              (SELECT MIN(date) FROM events
                WHERE scrape_status != 'complete' AND date IS NOT NULL),
              '9999-12-31'
          )
        """
    ).fetchone()
    return row[0] if row and row[0] else None


def load_known_fight_slugs(conn: sqlite3.Connection,
                           source: str = "ufcstats") -> set[str]:
    """Pre-load every (source) fight slug we've already stored. O(1) skip checks."""
    return {r[0] for r in conn.execute(
        "SELECT external_id FROM fight_external_ids WHERE source=?", (source,)
    )}


def is_event_complete(conn: sqlite3.Connection, event_uid: int) -> bool:
    row = conn.execute(
        "SELECT scrape_status FROM events WHERE event_uid=?", (event_uid,)
    ).fetchone()
    return bool(row and row[0] == "complete")


def check_and_mark_event_complete(
    conn: sqlite3.Connection, event_uid: int, expected_fights: int
) -> bool:
    """Mark event complete iff every fight under it has 2 fight_stats rows.
    Also records the expected_fights count regardless of completion.
    """
    total_fights = conn.execute(
        "SELECT COUNT(*) FROM fights WHERE event_uid=?", (event_uid,)
    ).fetchone()[0]
    complete_fights = conn.execute(
        """
        SELECT COUNT(*) FROM fights f
        WHERE f.event_uid = ?
          AND (SELECT COUNT(*) FROM fight_stats WHERE fight_uid = f.fight_uid) = 2
        """,
        (event_uid,),
    ).fetchone()[0]
    is_done = (total_fights == expected_fights and complete_fights == expected_fights
               and expected_fights > 0)
    conn.execute(
        "UPDATE events SET expected_fights=?, scrape_status=? WHERE event_uid=?",
        (expected_fights, "complete" if is_done else "pending", event_uid),
    )
    return is_done


# --- Resolvers: slug -> canonical UID, creating a stub row if needed. -----
# Idempotent. Cheap (PK lookup on (source, external_id)). Each one returns
# the UID and a `created` bool so callers can decide whether to populate
# fields on first sight only.

def resolve_or_create_event(
    conn: sqlite3.Connection,
    source: str,
    external_id: str,
    url: str | None = None,
) -> tuple[int, bool]:
    row = conn.execute(
        "SELECT event_uid FROM event_external_ids WHERE source=? AND external_id=?",
        (source, external_id),
    ).fetchone()
    if row:
        return row[0], False
    cur = conn.execute("INSERT INTO events DEFAULT VALUES")
    uid = cur.lastrowid
    conn.execute(
        "INSERT INTO event_external_ids (event_uid, source, external_id, url) "
        "VALUES (?,?,?,?)",
        (uid, source, external_id, url),
    )
    return uid, True


def resolve_or_create_fighter(
    conn: sqlite3.Connection,
    source: str,
    external_id: str,
    name: str | None = None,
    url: str | None = None,
) -> tuple[int, bool]:
    row = conn.execute(
        "SELECT fighter_uid FROM fighter_external_ids WHERE source=? AND external_id=?",
        (source, external_id),
    ).fetchone()
    if row:
        return row[0], False
    cur = conn.execute("INSERT INTO fighters (name) VALUES (?)", (name,))
    uid = cur.lastrowid
    conn.execute(
        "INSERT INTO fighter_external_ids (fighter_uid, source, external_id, url) "
        "VALUES (?,?,?,?)",
        (uid, source, external_id, url),
    )
    return uid, True


def resolve_or_create_fight(
    conn: sqlite3.Connection,
    source: str,
    external_id: str,
    event_uid: int,
    url: str | None = None,
) -> tuple[int, bool]:
    row = conn.execute(
        "SELECT fight_uid FROM fight_external_ids WHERE source=? AND external_id=?",
        (source, external_id),
    ).fetchone()
    if row:
        return row[0], False
    cur = conn.execute(
        "INSERT INTO fights (event_uid) VALUES (?)", (event_uid,)
    )
    uid = cur.lastrowid
    conn.execute(
        "INSERT INTO fight_external_ids (fight_uid, source, external_id, url) "
        "VALUES (?,?,?,?)",
        (uid, source, external_id, url),
    )
    return uid, True


if __name__ == "__main__":
    with connect() as c:
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )]
        print(f"DB ready at {DB_PATH}")
        print("Tables:", tables)

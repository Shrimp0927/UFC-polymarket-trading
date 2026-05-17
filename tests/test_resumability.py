"""Resumability invariants.

The most important ones:
  - The watermark NEVER advances over a hole (incomplete event with an earlier date).
  - An event is marked 'complete' iff all its fights have 2 fight_stats rows.
  - load_known_fight_slugs returns the exact set of UFCStats fight slugs in the DB.
  - Resolvers are idempotent (same input → same UID, no new rows).
"""

from __future__ import annotations

from datetime import date, timedelta


# ---------- Watermark behavior ---------------------------------------------

def _insert_event(conn, ev_date: str, status: str = "pending") -> int:
    cur = conn.execute(
        "INSERT INTO events (name, date, scrape_status) VALUES (?,?,?)",
        (f"event-{ev_date}", ev_date, status),
    )
    return cur.lastrowid


def test_watermark_is_none_when_nothing_complete(conn):
    import db
    _insert_event(conn, "2024-01-01")
    _insert_event(conn, "2024-02-01")
    assert db.compute_watermark(conn) is None


def test_watermark_is_latest_complete_when_all_prior_complete(conn):
    import db
    _insert_event(conn, "2024-01-01", status="complete")
    _insert_event(conn, "2024-02-01", status="complete")
    _insert_event(conn, "2024-03-01", status="pending")
    assert db.compute_watermark(conn) == "2024-02-01"


def test_watermark_stops_at_hole(conn):
    """An older pending event between completes must stop the watermark."""
    import db
    _insert_event(conn, "2024-01-01", status="complete")
    _insert_event(conn, "2024-02-01", status="pending")   # the hole
    _insert_event(conn, "2024-03-01", status="complete")  # later, but unreachable
    assert db.compute_watermark(conn) == "2024-01-01"


def test_watermark_returns_max_complete_when_no_pending_at_all(conn):
    import db
    _insert_event(conn, "2024-01-01", status="complete")
    _insert_event(conn, "2024-02-01", status="complete")
    assert db.compute_watermark(conn) == "2024-02-01"


def test_watermark_ignores_null_dates(conn):
    """Events without dates shouldn't pin the watermark."""
    import db
    _insert_event(conn, "2024-01-01", status="complete")
    conn.execute(
        "INSERT INTO events (name, date, scrape_status) VALUES (?, NULL, 'pending')",
        ("dateless",),
    )
    assert db.compute_watermark(conn) == "2024-01-01"


# ---------- Event-completion marking ---------------------------------------

def _make_fight_with_stats(conn, event_uid: int, with_stats: bool = True) -> int:
    """Insert one fight and (optionally) two fight_stats rows for it."""
    conn.execute(
        "INSERT INTO fighters (name) VALUES ('A')"); a = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO fighters (name) VALUES ('B')"); b = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO fights (event_uid, fighter_a_uid, fighter_b_uid) "
        "VALUES (?,?,?)", (event_uid, a, b),
    )
    fid = cur.lastrowid
    if with_stats:
        conn.execute("INSERT INTO fight_stats (fight_uid, fighter_uid) VALUES (?,?)",
                     (fid, a))
        conn.execute("INSERT INTO fight_stats (fight_uid, fighter_uid) VALUES (?,?)",
                     (fid, b))
    return fid


def test_check_and_mark_event_complete_marks_when_all_fights_have_stats(conn):
    import db
    eid = _insert_event(conn, "2024-01-01")
    _make_fight_with_stats(conn, eid, with_stats=True)
    _make_fight_with_stats(conn, eid, with_stats=True)
    assert db.check_and_mark_event_complete(conn, eid, expected_fights=2) is True
    status = conn.execute(
        "SELECT scrape_status, expected_fights FROM events WHERE event_uid=?",
        (eid,)).fetchone()
    assert status == ("complete", 2)


def test_check_and_mark_event_complete_refuses_when_one_fight_missing_stats(conn):
    import db
    eid = _insert_event(conn, "2024-01-01")
    _make_fight_with_stats(conn, eid, with_stats=True)
    _make_fight_with_stats(conn, eid, with_stats=False)   # missing stats
    assert db.check_and_mark_event_complete(conn, eid, expected_fights=2) is False
    status = conn.execute(
        "SELECT scrape_status FROM events WHERE event_uid=?", (eid,)
    ).fetchone()[0]
    assert status == "pending"


def test_check_and_mark_event_complete_refuses_if_fight_count_mismatches(conn):
    """If expected_fights differs from actual fights, we don't mark complete."""
    import db
    eid = _insert_event(conn, "2024-01-01")
    _make_fight_with_stats(conn, eid, with_stats=True)  # only 1 fight
    assert db.check_and_mark_event_complete(conn, eid, expected_fights=13) is False


# ---------- Slug loader ----------------------------------------------------

def test_load_known_fight_slugs_returns_only_requested_source(conn):
    """Sherdog / Polymarket / BFO fight slugs must not bleed into ufcstats."""
    import db
    # bootstrap: insert a fight + map an external_id for each source
    eid = _insert_event(conn, "2024-01-01")
    fid = _make_fight_with_stats(conn, eid, with_stats=False)
    conn.execute(
        "INSERT INTO fight_external_ids (fight_uid, source, external_id) "
        "VALUES (?,?,?)", (fid, "ufcstats", "abc123"),
    )
    conn.execute(
        "INSERT INTO fight_external_ids (fight_uid, source, external_id) "
        "VALUES (?,?,?)", (fid, "bestfightodds", "999:fanduel:moneyline:fighter_a"),
    )

    assert db.load_known_fight_slugs(conn, "ufcstats") == {"abc123"}
    assert db.load_known_fight_slugs(conn, "bestfightodds") == {
        "999:fanduel:moneyline:fighter_a"
    }
    assert db.load_known_fight_slugs(conn, "polymarket") == set()


# ---------- Resolver idempotency ------------------------------------------

def test_resolve_or_create_fighter_idempotent(conn):
    import db
    uid1, c1 = db.resolve_or_create_fighter(conn, "ufcstats", "abc", name="Joe")
    uid2, c2 = db.resolve_or_create_fighter(conn, "ufcstats", "abc", name="Joe")
    assert uid1 == uid2
    assert c1 is True
    assert c2 is False
    # one external_id row, not two
    n = conn.execute(
        "SELECT COUNT(*) FROM fighter_external_ids WHERE source='ufcstats' "
        "AND external_id='abc'").fetchone()[0]
    assert n == 1


def test_resolve_or_create_event_returns_same_uid_across_calls(conn):
    import db
    uid1, _ = db.resolve_or_create_event(conn, "ufcstats", "ev1")
    uid2, _ = db.resolve_or_create_event(conn, "ufcstats", "ev1")
    assert uid1 == uid2


def test_resolve_or_create_fight_links_to_event(conn):
    import db
    event_uid, _ = db.resolve_or_create_event(conn, "ufcstats", "ev1")
    fight_uid, _ = db.resolve_or_create_fight(conn, "ufcstats", "ff1", event_uid)
    assert conn.execute(
        "SELECT event_uid FROM fights WHERE fight_uid=?", (fight_uid,)
    ).fetchone()[0] == event_uid

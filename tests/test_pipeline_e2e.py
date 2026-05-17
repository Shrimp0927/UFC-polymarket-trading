"""Outside-in: end-to-end UFCStats pipeline against cached HTML.

Drives the orchestrator on a single known event (UFC 328: Chimaev vs Strickland),
asserts the row counts and a few golden values that any future refactor must
preserve. The numbers come from the live HTML, not from a hand-rolled fixture.

This test is the canary. If it breaks, the data layer broke.
"""

from __future__ import annotations


def test_pipeline_processes_one_event_correctly(
    temp_db_path, offline_fetch, monkeypatch
):
    """Pipeline on UFC 328 yields the expected events/fights/stats/round rows."""
    # Limit the events index to just our target event so the pipeline does
    # exactly one card's worth of work.
    import parse_events
    from parse_events import EventRow

    UFC_328 = EventRow(
        event_id="9eedac48b497de5a",
        name="UFC 328: Chimaev vs. Strickland",
        date="2026-05-09",
        location="Newark, New Jersey, USA",
        url="http://ufcstats.com/event-details/9eedac48b497de5a",
    )
    monkeypatch.setattr(parse_events, "fetch_all_events", lambda: [UFC_328])

    import pipeline
    monkeypatch.setattr(pipeline, "fetch_all_events", lambda: [UFC_328])
    pipeline.run()

    # --- assertions on the resulting DB ----------------------------------
    import sqlite3
    c = sqlite3.connect(temp_db_path)

    # event row written + marked complete
    rows = c.execute(
        "SELECT name, date, location, scrape_status, expected_fights FROM events"
    ).fetchall()
    assert rows == [("UFC 328: Chimaev vs. Strickland",
                     "2026-05-09",
                     "Newark, New Jersey, USA",
                     "complete",
                     13)]

    # 13 fights, each with 2 fight_stats rows
    assert c.execute("SELECT COUNT(*) FROM fights").fetchone()[0] == 13
    assert c.execute("SELECT COUNT(*) FROM fight_stats").fetchone()[0] == 26

    # Round stats: at least one round per fighter per fight, two fighters per fight
    rs_count = c.execute("SELECT COUNT(*) FROM round_stats").fetchone()[0]
    assert rs_count >= 13 * 2, f"too few round_stats rows: {rs_count}"

    # Every fight has a winner_uid set (no draws on this card)
    null_winner = c.execute(
        "SELECT COUNT(*) FROM fights WHERE winner_uid IS NULL"
    ).fetchone()[0]
    assert null_winner == 0

    # Golden value: Chimaev's sig_str_l in the main event should match the
    # live HTML totals (98 of 240). If parsing drifts, this catches it.
    chimaev = c.execute(
        "SELECT sig_str_l, sig_str_a, td_l, td_a, ctrl_sec "
        "FROM fight_stats fs JOIN fighters f USING(fighter_uid) "
        "WHERE f.name = 'Khamzat Chimaev'"
    ).fetchone()
    assert chimaev == (98, 240, 9, 13, 436), chimaev

    # External-id mapping is 1:1 for our scraped scope
    n_fighters = c.execute("SELECT COUNT(*) FROM fighters").fetchone()[0]
    n_fighter_ext = c.execute(
        "SELECT COUNT(*) FROM fighter_external_ids WHERE source='ufcstats'"
    ).fetchone()[0]
    assert n_fighters == n_fighter_ext
    c.close()


def test_pipeline_is_idempotent(temp_db_path, offline_fetch, monkeypatch):
    """Second run with the same event yields no new rows."""
    import parse_events
    from parse_events import EventRow
    EV = EventRow(
        event_id="9eedac48b497de5a",
        name="UFC 328: Chimaev vs. Strickland",
        date="2026-05-09",
        location="Newark, New Jersey, USA",
        url="http://ufcstats.com/event-details/9eedac48b497de5a",
    )
    monkeypatch.setattr(parse_events, "fetch_all_events", lambda: [EV])
    import pipeline
    monkeypatch.setattr(pipeline, "fetch_all_events", lambda: [EV])

    pipeline.run()
    import sqlite3
    c = sqlite3.connect(temp_db_path)

    def snapshot():
        return {
            tbl: c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in ("events", "fights", "fighters", "fight_stats",
                        "round_stats", "fight_external_ids",
                        "fighter_external_ids", "event_external_ids")
        }
    first = snapshot()
    c.close()

    pipeline.run()   # second pass
    c = sqlite3.connect(temp_db_path)
    second = snapshot()
    c.close()

    assert first == second, f"row counts changed on rerun:\n  {first}\n  {second}"

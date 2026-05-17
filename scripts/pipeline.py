"""End-to-end orchestrator: events → fights → fight stats → fighters.

UFCStats slugs (the hex strings in URLs) are kept inside the parsers and
translated to canonical UIDs at this boundary via the `resolve_or_create_*`
helpers in db.py. Adding another source later (BestFightOdds, Sherdog, …)
means adding a new pipeline module that does the same translation with
`source='bestfightodds'` etc. — no schema change needed.

Usage:
    python3 pipeline.py                  # full scrape
    python3 pipeline.py --limit-events 3 # smoke test: 3 most-recent events
"""

from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys

from db import (
    connect,
    resolve_or_create_event,
    resolve_or_create_fighter,
    resolve_or_create_fight,
    compute_watermark,
    load_known_fight_slugs,
    is_event_complete,
    check_and_mark_event_complete,
)
from parse_events import fetch_all_events
from parse_event import fetch_event_detail, FightStub
from parse_fight import fetch_fight_detail, FighterTotals, FightMeta
from parse_fighter import fetch_fighter_detail

SOURCE = "ufcstats"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ---------- writers ---------------------------------------------------------

def update_event(conn: sqlite3.Connection, event_uid: int, ev) -> None:
    conn.execute(
        "UPDATE events SET name=?, date=?, location=?, scraped_at=? "
        "WHERE event_uid=?",
        (ev.name, ev.date, ev.location, _now(), event_uid),
    )


def stub_event_from_index(conn: sqlite3.Connection, event_uid: int, ev) -> None:
    """Fill name/date/location from the events index *without* setting
    scraped_at — the row stays at status='pending' until we actually process
    its fights. Needed so the watermark sees every event's date."""
    conn.execute(
        "UPDATE events SET "
        "  name = COALESCE(name, ?), "
        "  date = COALESCE(date, ?), "
        "  location = COALESCE(location, ?) "
        "WHERE event_uid=?",
        (ev.name, ev.date, ev.location, event_uid),
    )


def patch_event_meta(conn: sqlite3.Connection, event_uid: int,
                     date: str | None, location: str | None) -> None:
    """Fill date/location from the event detail page if the index missed them."""
    conn.execute(
        "UPDATE events SET date=COALESCE(?, date), "
        "location=COALESCE(?, location) WHERE event_uid=?",
        (date, location, event_uid),
    )


def update_fight(
    conn: sqlite3.Connection,
    fight_uid: int,
    event_uid: int,
    stub: FightStub,
    meta: FightMeta,
    fighter_a_uid: int,
    fighter_b_uid: int,
    winner_uid: int | None,
) -> None:
    conn.execute(
        """
        UPDATE fights SET
            event_uid=?, bout_order=?, weight_class=?, is_title=?,
            is_main_event=?, gender=?,
            fighter_a_uid=?, fighter_b_uid=?, winner_uid=?,
            result=?, method=?, method_detail=?,
            end_round=?, end_time=?, time_format=?,
            referee=?, bonus=?, scraped_at=?
        WHERE fight_uid=?
        """,
        (
            event_uid, stub.bout_order,
            meta.weight_class or stub.weight_class,
            1 if (meta.is_title or stub.is_title) else 0,
            1 if stub.bout_order == 1 else 0,
            meta.gender,
            fighter_a_uid, fighter_b_uid, winner_uid,
            meta.result_a or stub.result_a,
            meta.method or stub.method,
            meta.method_detail,
            meta.end_round or stub.end_round,
            meta.end_time or stub.end_time,
            meta.time_format, meta.referee, meta.bonus,
            _now(),
            fight_uid,
        ),
    )


_STAT_COLS = [
    "kd",
    "sig_str_l", "sig_str_a",
    "total_str_l", "total_str_a",
    "td_l", "td_a",
    "sub_att", "rev", "ctrl_sec",
    "head_l", "head_a", "body_l", "body_a", "leg_l", "leg_a",
    "distance_l", "distance_a", "clinch_l", "clinch_a",
    "ground_l", "ground_a",
]


def _stat_values(t: FighterTotals) -> tuple:
    return tuple(getattr(t, c) for c in _STAT_COLS)


def upsert_fight_stats(
    conn: sqlite3.Connection,
    fight_uid: int,
    slug_to_uid: dict[str, int],
    totals: list[FighterTotals],
) -> None:
    placeholders = ",".join(["?"] * (2 + len(_STAT_COLS)))
    cols = ",".join(_STAT_COLS)
    for t in totals:
        uid = slug_to_uid.get(t.fighter_id)
        if uid is None:
            continue
        conn.execute(
            f"INSERT OR REPLACE INTO fight_stats "
            f"(fight_uid, fighter_uid, {cols}) VALUES ({placeholders})",
            (fight_uid, uid, *_stat_values(t)),
        )


def upsert_round_stats(
    conn: sqlite3.Connection,
    fight_uid: int,
    slug_to_uid: dict[str, int],
    rounds: list[tuple[int, FighterTotals]],
) -> None:
    placeholders = ",".join(["?"] * (3 + len(_STAT_COLS)))
    cols = ",".join(_STAT_COLS)
    for rnd, t in rounds:
        uid = slug_to_uid.get(t.fighter_id)
        if uid is None:
            continue
        conn.execute(
            f"INSERT OR REPLACE INTO round_stats "
            f"(fight_uid, fighter_uid, round, {cols}) VALUES ({placeholders})",
            (fight_uid, uid, rnd, *_stat_values(t)),
        )


def fighter_bio_present(conn: sqlite3.Connection, fighter_uid: int) -> bool:
    row = conn.execute(
        "SELECT scraped_at FROM fighters WHERE fighter_uid=?",
        (fighter_uid,),
    ).fetchone()
    return bool(row and row[0])


def update_fighter_bio(conn: sqlite3.Connection, fighter_uid: int, f) -> None:
    conn.execute(
        """
        UPDATE fighters SET
            name=?, nickname=?, height_in=?, weight_lb=?, reach_in=?,
            stance=?, dob=?, wins=?, losses=?, draws=?, nc=?,
            slpm=?, str_acc=?, sapm=?, str_def=?,
            td_avg=?, td_acc=?, td_def=?, sub_avg=?,
            scraped_at=?
        WHERE fighter_uid=?
        """,
        (
            f.name, f.nickname, f.height_in, f.weight_lb, f.reach_in,
            f.stance, f.dob, f.wins, f.losses, f.draws, f.nc,
            f.slpm, f.str_acc, f.sapm, f.str_def,
            f.td_avg, f.td_acc, f.td_def, f.sub_avg,
            _now(),
            fighter_uid,
        ),
    )


# ---------- main loop -------------------------------------------------------

def run(limit_events: int | None = None, refresh_fighters: bool = False) -> None:
    conn = connect()

    print("[1/4] fetching event index...")
    all_events = fetch_all_events()
    print(f"     {len(all_events)} events found")

    # Register every event from the index up front (as `pending` if new).
    # The watermark needs to see dates for events we haven't processed yet,
    # otherwise it advances to whatever the most-recent completed event is
    # and wrongly skips older events that simply weren't inserted yet.
    for ev in all_events:
        event_uid, _ = resolve_or_create_event(conn, SOURCE, ev.event_id, ev.url)
        stub_event_from_index(conn, event_uid, ev)
    conn.commit()

    if limit_events:
        events = all_events[:limit_events]
        print(f"     limited to {len(events)} most-recent events")
    else:
        events = all_events

    # Resumability: cheap watermark + a pre-loaded set of fight slugs we already
    # have. Two layers because the watermark only advances when ALL prior events
    # are complete; the slug set catches fights inside not-yet-complete events.
    watermark = compute_watermark(conn)
    known_slugs = load_known_fight_slugs(conn, SOURCE)
    if watermark or known_slugs:
        print(f"     skip layer: watermark={watermark!r}, "
              f"{len(known_slugs)} known fights")

    # slug -> uid for fighters we've seen in this run (saves a resolver hit
    # per appearance, which matters because every fighter shows up many times)
    fighter_uids: dict[str, int] = {}

    def fighter_uid(slug: str, name: str | None, url: str | None) -> int:
        if slug in fighter_uids:
            return fighter_uids[slug]
        uid, _ = resolve_or_create_fighter(conn, SOURCE, slug, name=name, url=url)
        fighter_uids[slug] = uid
        return uid

    skipped_by_watermark = 0
    skipped_by_status = 0
    skipped_fights = 0
    processed_events = 0

    for ev in events:
        if watermark and ev.date and ev.date <= watermark:
            skipped_by_watermark += 1
            continue

        event_uid, _ = resolve_or_create_event(conn, SOURCE, ev.event_id, ev.url)
        if is_event_complete(conn, event_uid):
            skipped_by_status += 1
            continue

        update_event(conn, event_uid, ev)
        print(f"[event] {ev.date}  {ev.name}")
        processed_events += 1

        ed = fetch_event_detail(ev.event_id)
        patch_event_meta(conn, event_uid, ed.date, ed.location)

        for stub in ed.fights:
            if stub.fight_id in known_slugs:
                # We've stored this fight before; just make sure the fighters
                # are tracked for the bio-enrichment pass at the end.
                fighter_uid(stub.fighter_a_id, stub.fighter_a_name,
                            stub.fighter_a_url)
                fighter_uid(stub.fighter_b_id, stub.fighter_b_name,
                            stub.fighter_b_url)
                skipped_fights += 1
                continue

            a_uid = fighter_uid(stub.fighter_a_id, stub.fighter_a_name,
                                stub.fighter_a_url)
            b_uid = fighter_uid(stub.fighter_b_id, stub.fighter_b_name,
                                stub.fighter_b_url)

            fight_uid_, _ = resolve_or_create_fight(
                conn, SOURCE, stub.fight_id, event_uid, stub.url,
            )

            fd = fetch_fight_detail(stub.fight_id)

            winner_uid = None
            if fd.meta.winner_id:
                winner_uid = fighter_uid(fd.meta.winner_id, None, None)

            update_fight(
                conn, fight_uid_, event_uid, stub, fd.meta,
                a_uid, b_uid, winner_uid,
            )

            slug_to_uid = {
                stub.fighter_a_id: a_uid,
                stub.fighter_b_id: b_uid,
            }
            upsert_fight_stats(conn, fight_uid_, slug_to_uid, fd.totals)
            upsert_round_stats(conn, fight_uid_, slug_to_uid, fd.rounds)
            known_slugs.add(stub.fight_id)

        check_and_mark_event_complete(conn, event_uid, len(ed.fights))
        conn.commit()

    print(f"[summary] processed {processed_events} events, "
          f"skipped {skipped_by_watermark} by watermark, "
          f"{skipped_by_status} by status, "
          f"{skipped_fights} individual fights")

    print(f"[fighters] enriching bio for {len(fighter_uids)} fighters...")
    for i, (slug, uid) in enumerate(sorted(fighter_uids.items()), 1):
        if not refresh_fighters and fighter_bio_present(conn, uid):
            continue
        try:
            f = fetch_fighter_detail(slug)
            update_fighter_bio(conn, uid, f)
        except Exception as e:
            print(f"  ! fighter {slug}: {e}", file=sys.stderr)
        if i % 50 == 0:
            conn.commit()
            print(f"  ... {i}/{len(fighter_uids)}")
    conn.commit()
    conn.close()
    print("done.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-events", type=int, default=None,
                    help="only process the N most-recent events")
    ap.add_argument("--refresh-fighters", action="store_true",
                    help="re-fetch fighter bios even if already in DB")
    args = ap.parse_args()
    run(limit_events=args.limit_events, refresh_fighters=args.refresh_fighters)


if __name__ == "__main__":
    main()

"""Low-level parser helpers + cached-HTML smoke tests."""

from __future__ import annotations

import pytest


# ---------- parse_fight low-level helpers ----------------------------------

@pytest.mark.parametrize("text, expected", [
    ("0 of 3",      (0, 3)),
    ("98 of 240",   (98, 240)),
    ("---",         (None, None)),
    ("",            (None, None)),
    ("garbage",     (None, None)),
    (" 5 of 10 ",   (5, 10)),
])
def test_parse_of_landed_attempted(text, expected):
    from parse_fight import _parse_of
    assert _parse_of(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("4:47",   287),    # 4*60 + 47
    ("0:00",   0),
    ("5:00",   300),
    ("15:00",  900),
    ("---",    None),
    ("",       None),
    ("not a time", None),
])
def test_parse_time_to_seconds(text, expected):
    from parse_fight import _parse_time_to_seconds
    assert _parse_time_to_seconds(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("0",       0),
    ("42",      42),
    ("---",     None),
    ("",        None),
    ("abc",     None),
])
def test_parse_int(text, expected):
    from parse_fight import _parse_int
    assert _parse_int(text) == expected


# ---------- URL-slug regex contracts ---------------------------------------

def test_event_id_regex_extracts_hex_slug():
    from parse_events import EVENT_ID_RE
    m = EVENT_ID_RE.search(
        "http://ufcstats.com/event-details/9eedac48b497de5a")
    assert m and m.group(1) == "9eedac48b497de5a"


def test_event_id_regex_rejects_non_hex():
    from parse_events import EVENT_ID_RE
    assert EVENT_ID_RE.search(
        "http://ufcstats.com/event-details/this-is-not-hex") is None


def test_fight_id_regex():
    from parse_event import FIGHT_ID_RE
    m = FIGHT_ID_RE.search(
        "http://ufcstats.com/fight-details/70f1621080b3435c")
    assert m and m.group(1) == "70f1621080b3435c"


def test_fighter_id_regex():
    from parse_event import FIGHTER_ID_RE
    m = FIGHTER_ID_RE.search(
        "http://ufcstats.com/fighter-details/767755fd74662dbf")
    assert m and m.group(1) == "767755fd74662dbf"


# ---------- parse_events index page (cached HTML) --------------------------

def test_parse_events_index_returns_event_rows(load_html):
    """Real index page → expect hundreds of events, sorted newest first."""
    from parse_events import parse_events_index
    html = load_html("http://ufcstats.com/statistics/events/completed?page=all")
    events = parse_events_index(html)
    assert len(events) > 700
    # Recent UFC 328 should be present
    by_id = {e.event_id: e for e in events}
    assert "9eedac48b497de5a" in by_id
    ufc328 = by_id["9eedac48b497de5a"]
    assert ufc328.date == "2026-05-09"
    assert "UFC 328" in ufc328.name


# ---------- parse_event detail page ----------------------------------------

def test_parse_event_detail_returns_card_with_13_fights(load_html, offline_fetch):
    """UFC 328 detail page → 13 fights, methods/rounds/times parsed."""
    from parse_event import parse_event_detail
    html = load_html("http://ufcstats.com/event-details/9eedac48b497de5a")
    ed = parse_event_detail(html, "9eedac48b497de5a",
                            "http://ufcstats.com/event-details/9eedac48b497de5a")
    assert ed.date == "2026-05-09"
    assert len(ed.fights) == 13
    # Main event (bout_order=1) is the title fight
    main = ed.fights[0]
    assert main.bout_order == 1
    # Khamzat Chimaev fight has both fighters
    chimaev_fights = [f for f in ed.fights
                      if f.fighter_a_name == "Khamzat Chimaev"
                      or f.fighter_b_name == "Khamzat Chimaev"]
    assert len(chimaev_fights) == 1


# ---------- parse_fight detail page ----------------------------------------

def test_parse_fight_detail_extracts_totals_and_rounds(load_html, offline_fetch):
    """The 5-round Chimaev vs Strickland fight: totals + per-round stats."""
    from parse_fight import parse_fight_detail
    html = load_html("http://ufcstats.com/fight-details/70f1621080b3435c")
    fd = parse_fight_detail(
        html, "70f1621080b3435c",
        "http://ufcstats.com/fight-details/70f1621080b3435c")
    assert fd.meta.weight_class == "Middleweight"
    assert fd.meta.is_title is True
    assert fd.meta.end_round == 5
    assert fd.meta.method == "Decision - Split"
    # 5 rounds × 2 fighters = 10 round-row tuples
    assert len(fd.rounds) == 10
    # Locate Chimaev's totals (known: 98/240, 9/13 td, ctrl=436)
    chim = next(t for t in fd.totals
                if t.fighter_id == "767755fd74662dbf")
    assert (chim.sig_str_l, chim.sig_str_a) == (98, 240)
    assert (chim.td_l, chim.td_a) == (9, 13)
    assert chim.ctrl_sec == 436


# ---------- parse_fighter detail page --------------------------------------

def test_parse_fighter_bio(load_html, offline_fetch):
    from parse_fighter import parse_fighter_detail
    html = load_html("http://ufcstats.com/fighter-details/767755fd74662dbf")
    f = parse_fighter_detail(
        html, "767755fd74662dbf",
        "http://ufcstats.com/fighter-details/767755fd74662dbf")
    assert f.name == "Khamzat Chimaev"
    assert f.nickname == "Borz"
    assert f.height_in == 74          # 6'2"
    assert f.reach_in == 75.0
    assert f.stance == "Orthodox"
    assert f.dob == "1994-05-01"
    # Career rates are percentage points (0-100) for accuracy/defense
    assert 0 < f.str_acc < 100
    assert 0 < f.td_acc < 100

"""Tests for the BFO event-page parser.

Real anchor: the cached UFC Vegas 117 HTML at /tmp/bfo_ev.html. We pin
event-level + matchup-level invariants so future refactors don't drift.
"""

from __future__ import annotations

from pathlib import Path

BFO_FIXTURE = Path("/tmp/bfo_ev.html")


def _have_fixture() -> bool:
    return BFO_FIXTURE.exists()


def test_parse_event_extracts_event_name_and_date():
    if not _have_fixture():
        import pytest
        pytest.skip("BFO fixture HTML missing; rerun the original scrape probe")
    from parse_bfo import parse_event
    html = BFO_FIXTURE.read_text()
    meta, matchups = parse_event(html, "https://example/events/ufc-vegas-117-4186")
    assert meta["name"] == "UFC Vegas 117"
    assert meta["date"] is not None
    assert meta["date"].startswith("2026-")


def test_parse_event_returns_at_least_one_matchup():
    if not _have_fixture():
        import pytest; pytest.skip("BFO fixture HTML missing")
    from parse_bfo import parse_event
    meta, matchups = parse_event(BFO_FIXTURE.read_text(), "u")
    assert len(matchups) >= 1
    m0 = matchups[0]
    assert m0.fighter_a_name and m0.fighter_b_name
    assert m0.matchup_id and m0.matchup_id.isdigit()


def test_parse_event_captures_moneyline_across_multiple_books():
    if not _have_fixture():
        import pytest; pytest.skip("BFO fixture HTML missing")
    from parse_bfo import parse_event
    _, matchups = parse_event(BFO_FIXTURE.read_text(), "u")
    m0 = matchups[0]
    ml = m0.lines.get("moneyline", [])
    assert ml, "moneyline should be populated"
    # at least two distinct books seen
    books = {entry[0] for entry in ml}
    assert len(books) >= 2, f"expected ≥2 books, got: {books}"
    # both fighter sides present
    selections = {entry[1] for entry in ml}
    assert {"fighter_a", "fighter_b"} <= selections


def test_parse_event_captures_distance_prop():
    if not _have_fixture():
        import pytest; pytest.skip("BFO fixture HTML missing")
    from parse_bfo import parse_event
    _, matchups = parse_event(BFO_FIXTURE.read_text(), "u")
    # at least one matchup should have a distance line
    assert any("distance" in m.lines for m in matchups)

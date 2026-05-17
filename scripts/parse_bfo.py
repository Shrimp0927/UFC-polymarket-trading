"""BestFightOdds → markets + quotes (venue='bestfightodds').

BFO has no public listing API and no working archive pagination. Two-step
discovery:

1. For each Polymarket event we've already loaded (or any seed event name),
   hit `/search?query=...` to find candidate `/events/...` URLs.
2. For each event URL, parse the odds table.

The event page renders one row per fighter (corner A then corner B) plus
prop sub-rows (totals, decision, round-start). Each non-empty cell carries
`data-li="[book_id, fighter_pos, matchup_id, ...]"` so we can recover the
book ID + matchup ID without depending on column order.

Schema mapping:
- `venue` = 'bestfightodds'
- `venue_market_id` = f"{matchup_id}:{book}:{market_type}"
- `selection` = 'fighter_a' / 'fighter_b' / 'yes' / 'no' / 'over' / 'under'
- `quotes.american_odds` carries the line; `mid` carries implied prob.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup, Tag

from db import connect
from fetch import fetch  # disk-cached fetch

SOURCE = "bestfightodds"
BASE = "https://www.bestfightodds.com"
EVENT_ID_RE = re.compile(r"/events/([a-z0-9\-]+?)-(\d+)$", re.I)
FIGHTER_ID_RE = re.compile(r"/fighters/([A-Za-z0-9\-]+?)-(\d+)$")
DATA_LI_RE = re.compile(r"\[([\d,\s]+)\]")
AM_ODDS_RE = re.compile(r"^([+-]?\d+)")


def american_to_prob(am: int) -> float:
    """Convert American moneyline to implied probability (no de-vig)."""
    if am > 0:
        return 100.0 / (am + 100.0)
    return (-am) / ((-am) + 100.0)


# ---------- discovery -------------------------------------------------------

def search_event(query: str) -> list[tuple[str, str]]:
    """Return list of (slug, bfo_event_id) candidates for the query."""
    url = f"{BASE}/search?query={requests.utils.quote(query)}"
    html = fetch(url)
    soup = BeautifulSoup(html, "html.parser")
    out = []
    seen = set()
    for a in soup.find_all("a", href=re.compile(r"^/events/")):
        m = EVENT_ID_RE.search(a["href"])
        if m:
            slug, eid = m.group(1), m.group(2)
            if eid in seen:
                continue
            seen.add(eid)
            out.append((slug, eid))
    return out


# ---------- event-page parsing ----------------------------------------------

@dataclass
class _MatchupRecord:
    matchup_id: str
    fighter_a_name: str
    fighter_b_name: str
    fighter_a_bfo_id: str | None
    fighter_b_bfo_id: str | None
    # market_type → list of (book_id, selection, american_odds, direction)
    lines: dict[str, list[tuple[str, str, int, str | None]]]


def _book_columns(table: Tag) -> dict[int, str]:
    """Map column index → book name from the table header."""
    headers = table.select("thead th")
    out = {}
    for i, th in enumerate(headers):
        text = th.get_text(" ", strip=True)
        # Strip promo lines like "Polymarket $20 Free"
        text = re.split(r"\s+\$\d+\s+(?:Free|Bet|Bonus)\b", text, maxsplit=1)[0]
        text = text.strip()
        if text and text.lower() != "props":
            out[i] = text
    return out


def _parse_cell_line(td: Tag) -> tuple[int | None, str | None, list[int]]:
    """Return (american_odds, direction_arrow, data_li_list) for a cell."""
    span = td.find("span", id=re.compile(r"^oID"))
    txt = (span.get_text(strip=True) if span else td.get_text(strip=True))
    m = AM_ODDS_RE.match(txt)
    if not m:
        return None, None, []
    odds = int(m.group(1))
    arrow_span = td.find("span", class_=re.compile(r"^(aru|ard)"))
    direction = None
    if arrow_span:
        cls = " ".join(arrow_span.get("class", []))
        direction = "up" if "aru" in cls else ("down" if "ard" in cls else None)
    li_attr = td.get("data-li") or ""
    li_match = DATA_LI_RE.search(li_attr)
    nums = [int(x) for x in li_match.group(1).split(",")] if li_match else []
    return odds, direction, nums


def _parse_prop_row(tr: Tag, prop_label: str, book_columns: dict[int, str]
                    ) -> dict[str, tuple[int, str | None, int]]:
    """Return {book_name: (odds, direction, matchup_id)} for a prop row."""
    out = {}
    for i, td in enumerate(tr.find_all("td"), start=1):  # td index = column-1 after <th>
        if i not in book_columns:
            continue
        odds, direction, nums = _parse_cell_line(td)
        if odds is None or len(nums) < 3:
            continue
        matchup_id = nums[2] if len(nums) >= 3 else None
        if matchup_id is None:
            continue
        out[book_columns[i]] = (odds, direction, matchup_id)
    return out


_PROP_MAP = [
    (re.compile(r"over\s*1.\s*round", re.I),  "rounds_o15", "over"),
    (re.compile(r"under\s*1.\s*round", re.I), "rounds_o15", "under"),
    (re.compile(r"over\s*2.\s*round", re.I),  "rounds_o25", "over"),
    (re.compile(r"under\s*2.\s*round", re.I), "rounds_o25", "under"),
    (re.compile(r"over\s*3.\s*round", re.I),  "rounds_o35", "over"),
    (re.compile(r"under\s*3.\s*round", re.I), "rounds_o35", "under"),
    (re.compile(r"over\s*4.\s*round", re.I),  "rounds_o45", "over"),
    (re.compile(r"under\s*4.\s*round", re.I), "rounds_o45", "under"),
    (re.compile(r"goes to decision", re.I),   "distance", "yes"),
    (re.compile(r"doesn'?t go to decision", re.I), "distance", "no"),
    (re.compile(r"starts? round (\d)", re.I), "round_starts", "yes"),
    (re.compile(r"won'?t start round (\d)", re.I), "round_starts", "no"),
]


def parse_event(html: str, event_url: str
                ) -> tuple[dict, list[_MatchupRecord]]:
    """Return (event_meta, matchups). event_meta = {name, date}."""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    name = h1.get_text(strip=True) if h1 else None
    # Date often in a subtitle: "UFC Vegas 117 for May 16"
    title = soup.find("title")
    date_text = title.get_text() if title else ""
    date_m = re.search(r"for\s+([A-Z][a-z]+\s+\d+(?:,\s+\d{4})?)", date_text)
    date_iso = None
    if date_m:
        for fmt in ("%B %d, %Y", "%B %d"):
            try:
                d = dt.datetime.strptime(date_m.group(1), fmt)
                if d.year == 1900:
                    d = d.replace(year=dt.date.today().year)
                date_iso = d.date().isoformat()
                break
            except ValueError:
                continue

    # Find the main table
    tables = soup.select("table.odds-table")
    table = tables[1] if len(tables) >= 2 else (tables[0] if tables else None)
    if not table:
        return ({"name": name, "date": date_iso}, [])
    book_columns = _book_columns(table)

    matchups: dict[str, _MatchupRecord] = {}
    rows = table.select("tbody tr")
    i = 0
    while i < len(rows):
        tr = rows[i]
        a = tr.find("a", href=re.compile(r"^/fighters/"))
        if not a:
            i += 1
            continue
        # Fighter row — read corner A
        a_name = a.get_text(strip=True)
        a_fid_m = FIGHTER_ID_RE.search(a["href"])
        a_fid = a_fid_m.group(2) if a_fid_m else None

        # The next row should be the other corner
        b_name = b_fid = None
        b_tr = None
        if i + 1 < len(rows):
            cand = rows[i + 1]
            ca = cand.find("a", href=re.compile(r"^/fighters/"))
            if ca:
                b_tr = cand
                b_name = ca.get_text(strip=True)
                b_fid_m = FIGHTER_ID_RE.search(ca["href"])
                b_fid = b_fid_m.group(2) if b_fid_m else None

        # The matchup_id is in the data-li attribute of any odds cell
        matchup_id = None
        for cell in tr.find_all("td"):
            _, _, nums = _parse_cell_line(cell)
            if len(nums) >= 3:
                matchup_id = str(nums[2])
                break
        if not matchup_id:
            i += 1
            continue

        rec = _MatchupRecord(
            matchup_id=matchup_id,
            fighter_a_name=a_name,
            fighter_b_name=b_name or "",
            fighter_a_bfo_id=a_fid,
            fighter_b_bfo_id=b_fid,
            lines={},
        )
        matchups[matchup_id] = rec

        # Moneyline rows: for each book column, capture odds for both corners
        def add_ml(row: Tag | None, side: str) -> None:
            if not row:
                return
            for col_idx, td in enumerate(row.find_all("td"), start=1):
                if col_idx not in book_columns:
                    continue
                odds, direction, _ = _parse_cell_line(td)
                if odds is None:
                    continue
                rec.lines.setdefault("moneyline", []).append(
                    (book_columns[col_idx], side, odds, direction)
                )
        add_ml(tr, "fighter_a")
        add_ml(b_tr, "fighter_b")

        # Walk subsequent prop rows until next fighter row
        i += 2
        while i < len(rows):
            ptr = rows[i]
            if ptr.find("a", href=re.compile(r"^/fighters/")):
                break
            label = ptr.find("th")
            if not label:
                i += 1
                continue
            label_text = label.get_text(" ", strip=True)
            prop_kind: str | None = None
            prop_sel: str | None = None
            for pat, k, sel in _PROP_MAP:
                if pat.search(label_text):
                    prop_kind, prop_sel = k, sel
                    break
            if not prop_kind:
                i += 1
                continue
            for col_idx, td in enumerate(ptr.find_all("td"), start=1):
                if col_idx not in book_columns:
                    continue
                odds, direction, _ = _parse_cell_line(td)
                if odds is None:
                    continue
                rec.lines.setdefault(prop_kind, []).append(
                    (book_columns[col_idx], prop_sel, odds, direction)
                )
            i += 1

    return ({"name": name, "date": date_iso}, list(matchups.values()))


# ---------- DB persistence --------------------------------------------------

def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def write_event(conn, event_url: str, event_meta: dict,
                matchups: list[_MatchupRecord]) -> int:
    rows_written = 0
    captured_at = event_meta.get("date") or _now()
    if captured_at and "T" not in captured_at:
        captured_at = captured_at + "T23:59:59+00:00"

    for m in matchups:
        for market_type, entries in m.lines.items():
            for book, selection, odds, direction in entries:
                key = f"{m.matchup_id}:{book.lower()}:{market_type}:{selection}"
                conn.execute(
                    """
                    INSERT INTO markets (
                        venue, venue_market_id, market_type, selection,
                        question_text, opens_at, closes_at,
                        resolution, raw_payload, scraped_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(venue, venue_market_id, selection) DO UPDATE SET
                        market_type=excluded.market_type,
                        question_text=excluded.question_text,
                        closes_at=excluded.closes_at,
                        raw_payload=excluded.raw_payload,
                        scraped_at=excluded.scraped_at
                    """,
                    (
                        SOURCE, key, market_type, selection,
                        f"{m.fighter_a_name} vs {m.fighter_b_name} ({book})",
                        None, event_meta.get("date"),
                        None,
                        json.dumps({
                            "bfo_event_url": event_url,
                            "matchup_id": m.matchup_id,
                            "fighter_a_name": m.fighter_a_name,
                            "fighter_b_name": m.fighter_b_name,
                            "fighter_a_bfo_id": m.fighter_a_bfo_id,
                            "fighter_b_bfo_id": m.fighter_b_bfo_id,
                            "book": book,
                            "direction": direction,
                        }, separators=(",", ":")),
                        _now(),
                    ),
                )
                # Insert quote with american_odds and implied prob.
                market_uid = conn.execute(
                    "SELECT market_uid FROM markets "
                    "WHERE venue=? AND venue_market_id=? AND selection=?",
                    (SOURCE, key, selection),
                ).fetchone()[0]
                implied = american_to_prob(odds)
                conn.execute(
                    """INSERT OR REPLACE INTO quotes
                       (market_uid, captured_at, mid, american_odds)
                       VALUES (?,?,?,?)""",
                    (market_uid, captured_at, implied, odds),
                )
                rows_written += 1
    return rows_written


# ---------- top-level runner ------------------------------------------------

def scrape_event_url(conn, event_url: str) -> int:
    html = fetch(event_url if event_url.startswith("http") else BASE + event_url)
    meta, matchups = parse_event(html, event_url)
    if not matchups:
        return 0
    return write_event(conn, event_url, meta, matchups)


def run(event_urls: list[str] | None = None) -> None:
    """Scrape the given event URLs (or discover the homepage's events)."""
    conn = connect()
    if not event_urls:
        # Default: recent events visible on the homepage + archive.
        home = BeautifulSoup(fetch(f"{BASE}/"), "html.parser")
        arch = BeautifulSoup(fetch(f"{BASE}/archive"), "html.parser")
        urls = set()
        for s in (home, arch):
            for a in s.find_all("a", href=re.compile(r"^/events/")):
                urls.add(a["href"])
        event_urls = sorted(urls)
    print(f"[bfo] scraping {len(event_urls)} event URLs")
    total = 0
    for i, url in enumerate(event_urls, 1):
        try:
            n = scrape_event_url(conn, url)
            total += n
            print(f"  [{i}/{len(event_urls)}] {url:50s} +{n} rows")
        except Exception as e:
            print(f"  ! {url}: {e}", file=sys.stderr)
        if i % 10 == 0:
            conn.commit()
    conn.commit()
    print(f"[bfo] done: {total} rows written")
    conn.close()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", nargs="*", help="explicit /events/... urls")
    args = ap.parse_args()
    run(event_urls=args.urls)


if __name__ == "__main__":
    main()

"""Parse the completed-events index page into rows for the `events` table."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from fetch import fetch

EVENTS_INDEX_URL = "http://ufcstats.com/statistics/events/completed?page=all"
EVENT_ID_RE = re.compile(r"event-details/([a-f0-9]+)")


@dataclass
class EventRow:
    event_id: str
    name: str
    date: str | None      # ISO YYYY-MM-DD
    location: str | None
    url: str


def _parse_date(text: str) -> str | None:
    text = text.strip()
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_events_index(html: str) -> list[EventRow]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[EventRow] = []
    # rows live in the events table. Each row has one event link + date + location.
    for row in soup.select("tr.b-statistics__table-row"):
        link = row.select_one("a.b-link")
        if not link:
            continue  # skip the header row and the "upcoming" separator
        url = link["href"].strip()
        m = EVENT_ID_RE.search(url)
        if not m:
            continue
        name = link.get_text(strip=True)
        date_node = row.select_one("span.b-statistics__date")
        date = _parse_date(date_node.get_text()) if date_node else None
        loc_node = row.select("td.b-statistics__table-col")
        location = loc_node[-1].get_text(strip=True) if loc_node else None
        out.append(EventRow(event_id=m.group(1), name=name, date=date,
                            location=location, url=url))
    return out


def fetch_all_events() -> list[EventRow]:
    return parse_events_index(fetch(EVENTS_INDEX_URL))


if __name__ == "__main__":
    rows = fetch_all_events()
    print(f"parsed {len(rows)} events")
    for r in rows[:3] + rows[-3:]:
        print(r)

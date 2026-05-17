"""Parse an event-detail page into a list of FightStub rows.

A FightStub is the lightweight summary visible on the event page itself
(weight class, method, round, time, fighter URLs). The deep per-round stats
come from parse_fight.py.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from fetch import fetch

FIGHT_ID_RE = re.compile(r"fight-details/([a-f0-9]+)")
FIGHTER_ID_RE = re.compile(r"fighter-details/([a-f0-9]+)")


@dataclass
class FightStub:
    fight_id: str
    event_id: str
    bout_order: int            # 1 = top of card / main event row
    fighter_a_id: str
    fighter_b_id: str
    fighter_a_name: str
    fighter_b_name: str
    fighter_a_url: str
    fighter_b_url: str
    result_a: str | None       # "win" / "loss" / "draw" / "nc"
    weight_class: str | None
    is_title: bool
    method: str | None
    end_round: int | None
    end_time: str | None
    url: str


@dataclass
class EventDetail:
    event_id: str
    name: str
    date: str | None
    location: str | None
    fights: list[FightStub] = field(default_factory=list)


def _parse_date(text: str) -> str | None:
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _label_value(soup: BeautifulSoup, label: str) -> str | None:
    """Return the text of the <li> whose <i> title starts with `label`."""
    for li in soup.select("li.b-list__box-list-item"):
        title = li.select_one("i.b-list__box-item-title")
        if title and title.get_text(strip=True).lower().startswith(label.lower()):
            # text minus the title text
            full = li.get_text(" ", strip=True)
            return full[len(title.get_text(strip=True)):].strip()
    return None


def parse_event_detail(html: str, event_id: str, url: str) -> EventDetail:
    soup = BeautifulSoup(html, "html.parser")

    name_node = soup.select_one("h2.b-content__title span.b-content__title-highlight") \
        or soup.select_one("h2.b-content__title")
    name = name_node.get_text(strip=True) if name_node else ""

    date_text = _label_value(soup, "Date:")
    location = _label_value(soup, "Location:")
    event = EventDetail(
        event_id=event_id,
        name=name,
        date=_parse_date(date_text) if date_text else None,
        location=location,
    )

    rows = soup.select("tr.b-fight-details__table-row[data-link]")
    # The card is displayed top-to-bottom in main-event-first order.
    for order, row in enumerate(rows, start=1):
        fight_url = row.get("data-link", "")
        m = FIGHT_ID_RE.search(fight_url)
        if not m:
            continue
        fight_id = m.group(1)

        fighter_links = row.select("td:nth-of-type(2) a")
        if len(fighter_links) < 2:
            continue
        a_url = fighter_links[0]["href"]
        b_url = fighter_links[1]["href"]
        a_id = (FIGHTER_ID_RE.search(a_url) or [None, None])[1]
        b_id = (FIGHTER_ID_RE.search(b_url) or [None, None])[1]
        a_name = fighter_links[0].get_text(strip=True)
        b_name = fighter_links[1].get_text(strip=True)

        # Column 1: W/L flag for fighter_a
        result_node = row.select_one("td:nth-of-type(1) i.b-flag__text")
        result_a = result_node.get_text(strip=True).lower() if result_node else None

        cols = row.select("td.b-fight-details__table-col")
        # By column index: 0 W/L, 1 fighter, 2 KD, 3 Str, 4 Td, 5 Sub,
        # 6 weight class, 7 method, 8 round, 9 time.
        def col_text(idx: int) -> str | None:
            if idx >= len(cols):
                return None
            return cols[idx].get_text(" ", strip=True) or None

        weight_class = col_text(6)
        method = col_text(7)
        end_round = col_text(8)
        end_time = col_text(9)

        is_title = False
        if weight_class:
            is_title = "title" in weight_class.lower()

        # round comes back as e.g. "1" — keep numeric
        try:
            end_round_i = int(end_round) if end_round else None
        except ValueError:
            end_round_i = None

        event.fights.append(FightStub(
            fight_id=fight_id,
            event_id=event_id,
            bout_order=order,
            fighter_a_id=a_id, fighter_b_id=b_id,
            fighter_a_name=a_name, fighter_b_name=b_name,
            fighter_a_url=a_url, fighter_b_url=b_url,
            result_a=result_a,
            weight_class=weight_class,
            is_title=is_title,
            method=method,
            end_round=end_round_i,
            end_time=end_time,
            url=fight_url,
        ))
    return event


def fetch_event_detail(event_id: str) -> EventDetail:
    url = f"http://ufcstats.com/event-details/{event_id}"
    return parse_event_detail(fetch(url), event_id, url)


if __name__ == "__main__":
    ed = fetch_event_detail("9eedac48b497de5a")
    print(f"{ed.name} | {ed.date} | {ed.location} | {len(ed.fights)} fights")
    for f in ed.fights[:3]:
        print(f"  #{f.bout_order} {f.fighter_a_name} vs {f.fighter_b_name} "
              f"-> {f.method} R{f.end_round} {f.end_time} ({f.weight_class})")

"""Parse a fighter-details page into a FighterRow.

Bio fields (height, reach, DOB, stance) are static. Career fields (SLpM,
TD Avg, etc.) are point-in-time snapshots from ufcstats's own roll-ups — they
include the entire UFC career, so for ML you should regenerate them as rolling
features over time from the fight-level data we already store.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from fetch import fetch

RECORD_RE = re.compile(r"Record:\s*(\d+)-(\d+)-(\d+)(?:\s*\((\d+)\s*NC\))?")
HEIGHT_RE = re.compile(r"(\d+)'\s*(\d+)\"")
WEIGHT_RE = re.compile(r"([\d.]+)\s*lbs")
REACH_RE = re.compile(r"([\d.]+)\"")
PERCENT_RE = re.compile(r"([\d.]+)%")
FLOAT_RE = re.compile(r"([\d.]+)")


@dataclass
class FighterRow:
    fighter_id: str
    name: str
    nickname: str | None
    height_in: float | None
    weight_lb: float | None
    reach_in: float | None
    stance: str | None
    dob: str | None
    wins: int | None
    losses: int | None
    draws: int | None
    nc: int | None
    slpm: float | None
    str_acc: float | None       # percent as 0-100
    sapm: float | None
    str_def: float | None
    td_avg: float | None
    td_acc: float | None
    td_def: float | None
    sub_avg: float | None
    url: str


def _height_inches(text: str) -> float | None:
    m = HEIGHT_RE.search(text or "")
    if not m:
        return None
    return int(m.group(1)) * 12 + int(m.group(2))


def _float(pattern: re.Pattern, text: str) -> float | None:
    m = pattern.search(text or "")
    return float(m.group(1)) if m else None


def _dob(text: str) -> str | None:
    text = (text or "").strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return dt.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_fighter_detail(html: str, fighter_id: str, url: str) -> FighterRow:
    soup = BeautifulSoup(html, "html.parser")
    name = soup.select_one("span.b-content__title-highlight")
    nick = soup.select_one("p.b-content__Nickname")
    record_el = soup.select_one("span.b-content__title-record")

    wins = losses = draws = nc = None
    if record_el:
        m = RECORD_RE.search(record_el.get_text())
        if m:
            wins = int(m.group(1))
            losses = int(m.group(2))
            draws = int(m.group(3))
            nc = int(m.group(4)) if m.group(4) else 0

    # Walk the box items; each is "Label: value"
    fields: dict[str, str] = {}
    for li in soup.select("li.b-list__box-list-item"):
        title_el = li.select_one("i.b-list__box-item-title")
        if not title_el:
            continue
        label = title_el.get_text(strip=True).rstrip(":").strip()
        full = li.get_text(" ", strip=True)
        # value is full minus label
        idx = full.lower().find(label.lower())
        value = full[idx + len(label):].lstrip(":").strip() if idx >= 0 else full
        fields[label] = value

    return FighterRow(
        fighter_id=fighter_id,
        name=name.get_text(strip=True) if name else "",
        nickname=(nick.get_text(strip=True) or None) if nick else None,
        height_in=_height_inches(fields.get("Height", "")),
        weight_lb=_float(WEIGHT_RE, fields.get("Weight", "")),
        reach_in=_float(REACH_RE, fields.get("Reach", "")),
        stance=(fields.get("STANCE") or None) or None,
        dob=_dob(fields.get("DOB", "")),
        wins=wins, losses=losses, draws=draws, nc=nc,
        slpm=_float(FLOAT_RE, fields.get("SLpM", "")),
        str_acc=_float(PERCENT_RE, fields.get("Str. Acc.", "")),
        sapm=_float(FLOAT_RE, fields.get("SApM", "")),
        str_def=_float(PERCENT_RE, fields.get("Str. Def", "")),
        td_avg=_float(FLOAT_RE, fields.get("TD Avg.", "")),
        td_acc=_float(PERCENT_RE, fields.get("TD Acc.", "")),
        td_def=_float(PERCENT_RE, fields.get("TD Def.", "")),
        sub_avg=_float(FLOAT_RE, fields.get("Sub. Avg.", "")),
        url=url,
    )


def fetch_fighter_detail(fighter_id: str) -> FighterRow:
    url = f"http://ufcstats.com/fighter-details/{fighter_id}"
    return parse_fighter_detail(fetch(url), fighter_id, url)


if __name__ == "__main__":
    f = fetch_fighter_detail("767755fd74662dbf")
    for k, v in f.__dict__.items():
        print(f"  {k:12s} = {v!r}")

"""Parse a fight-details page into:
  - a FightMeta record (winner, method, round, time, referee, bonus, ...)
  - a list of (fighter_id, FighterTotals) for `fight_stats`
  - a list of (fighter_id, round_no, FighterTotals) for `round_stats`

The page layout (4 tables) is:
  table 0: totals (1 data row, both fighters)
  table 1: per-round totals (one row per round, both fighters)
  table 2: significant-strike breakdown totals
  table 3: significant-strike breakdown per round

Every "X of Y" cell is split into landed/attempted ints. Ctrl is "M:SS" → seconds.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

from fetch import fetch

FIGHTER_ID_RE = re.compile(r"fighter-details/([a-f0-9]+)")


@dataclass
class FighterTotals:
    fighter_id: str
    kd: int | None = None
    sig_str_l: int | None = None
    sig_str_a: int | None = None
    total_str_l: int | None = None
    total_str_a: int | None = None
    td_l: int | None = None
    td_a: int | None = None
    sub_att: int | None = None
    rev: int | None = None
    ctrl_sec: int | None = None
    head_l: int | None = None;  head_a: int | None = None
    body_l: int | None = None;  body_a: int | None = None
    leg_l: int | None = None;   leg_a: int | None = None
    distance_l: int | None = None; distance_a: int | None = None
    clinch_l: int | None = None;   clinch_a: int | None = None
    ground_l: int | None = None;   ground_a: int | None = None


@dataclass
class FightMeta:
    fight_id: str
    url: str
    fighter_a_id: str | None
    fighter_b_id: str | None
    fighter_a_name: str | None
    fighter_b_name: str | None
    winner_id: str | None
    result_a: str | None         # W/L/D/NC for fighter_a
    weight_class: str | None
    is_title: bool
    is_main_event: bool
    gender: str | None
    method: str | None
    method_detail: str | None
    end_round: int | None
    end_time: str | None
    time_format: str | None
    referee: str | None
    bonus: str | None


@dataclass
class FightDetail:
    meta: FightMeta
    totals: list[FighterTotals] = field(default_factory=list)        # len 2
    rounds: list[tuple[int, FighterTotals]] = field(default_factory=list)


# ---------- low-level helpers ----------

_OF_RE = re.compile(r"^\s*(\d+)\s*of\s*(\d+)\s*$", re.IGNORECASE)
_TIME_RE = re.compile(r"^\s*(\d+):(\d{2})\s*$")


def _parse_of(text: str) -> tuple[int | None, int | None]:
    m = _OF_RE.match(text or "")
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def _parse_int(text: str) -> int | None:
    text = (text or "").strip()
    if not text or text == "---":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_time_to_seconds(text: str) -> int | None:
    m = _TIME_RE.match(text or "")
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _row_columns(row: Tag) -> list[list[str]]:
    """Return columns as lists of texts (one per <p> inside the column).
    Each <td> typically contains two <p> tags — one per fighter."""
    cols = []
    for td in row.select("td.b-fight-details__table-col"):
        ps = td.select("p.b-fight-details__table-text")
        cols.append([p.get_text(" ", strip=True) for p in ps])
    return cols


def _fighter_ids_from_row(row: Tag) -> list[str]:
    """Grab the two fighter IDs from the leftmost column of a data row."""
    ids = []
    for a in row.select("td:nth-of-type(1) a"):
        m = FIGHTER_ID_RE.search(a.get("href", ""))
        if m:
            ids.append(m.group(1))
    return ids


def _fill_totals_row(row: Tag, side: int, totals: FighterTotals) -> None:
    """Fill `totals` from the totals-style table row. `side` is 0 or 1."""
    cols = _row_columns(row)
    # Layout: 0 fighter | 1 KD | 2 SigStr "L of A" | 3 SigStr% |
    #         4 Total str | 5 Td | 6 Td% | 7 Sub.att | 8 Rev | 9 Ctrl (M:SS)
    if len(cols) < 10:
        return
    totals.kd = _parse_int(cols[1][side])
    totals.sig_str_l, totals.sig_str_a = _parse_of(cols[2][side])
    totals.total_str_l, totals.total_str_a = _parse_of(cols[4][side])
    totals.td_l, totals.td_a = _parse_of(cols[5][side])
    totals.sub_att = _parse_int(cols[7][side])
    totals.rev = _parse_int(cols[8][side])
    totals.ctrl_sec = _parse_time_to_seconds(cols[9][side])


def _fill_sigstr_row(row: Tag, side: int, totals: FighterTotals) -> None:
    """Fill `totals` from the significant-strike-style table row."""
    cols = _row_columns(row)
    # Layout: 0 fighter | 1 SigStr "L of A" | 2 % | 3 Head | 4 Body |
    #         5 Leg | 6 Distance | 7 Clinch | 8 Ground
    if len(cols) < 9:
        return
    # SigStr totals here should match the top totals; we still set them so
    # round_stats has the values when the totals table is keyed differently.
    sl, sa = _parse_of(cols[1][side])
    if totals.sig_str_l is None: totals.sig_str_l = sl
    if totals.sig_str_a is None: totals.sig_str_a = sa
    totals.head_l, totals.head_a = _parse_of(cols[3][side])
    totals.body_l, totals.body_a = _parse_of(cols[4][side])
    totals.leg_l, totals.leg_a = _parse_of(cols[5][side])
    totals.distance_l, totals.distance_a = _parse_of(cols[6][side])
    totals.clinch_l, totals.clinch_a = _parse_of(cols[7][side])
    totals.ground_l, totals.ground_a = _parse_of(cols[8][side])


# ---------- top-level parsing ----------

def _parse_meta(soup: BeautifulSoup, fight_id: str, url: str) -> FightMeta:
    # Bout-title strip, e.g. "UFC Middleweight Title Bout" or
    # "Welterweight Bout" or "Women's Strawweight Title Bout".
    title_node = soup.select_one(".b-fight-details__fight-title") \
        or soup.select_one("i.b-fight-details__fight-title")
    title_text = title_node.get_text(" ", strip=True) if title_node else ""
    is_title = "title" in title_text.lower()
    weight_class = title_text.replace("UFC", "").replace("Title Bout", "") \
        .replace("Bout", "").strip(" .-") or None
    if weight_class:
        weight_class = weight_class.replace("Tournament", "").strip()
    gender = "Female" if "women" in title_text.lower() else "Male"

    # Bonus badges (img src ends with belt.png, fight.png, perf.png, sub.png, ko.png)
    bonus_imgs = soup.select(".b-fight-details__fight-title img")
    bonus_kinds = []
    for img in bonus_imgs:
        src = (img.get("src") or "").lower()
        for key, label in (("belt", "title"), ("fight", "FOTN"),
                           ("perf", "POTN"), ("sub", "SOTN"), ("ko", "KOTN")):
            if key in src and label != "title":
                bonus_kinds.append(label)
    bonus = ",".join(sorted(set(bonus_kinds))) or None

    # Persons + W/L flags
    persons = soup.select(".b-fight-details__person")
    fa_id = fb_id = None
    fa_name = fb_name = None
    result_a = None
    winner_id = None
    if len(persons) >= 2:
        for idx, p in enumerate(persons[:2]):
            a = p.select_one("a.b-link")
            name_node = p.select_one("h3.b-fight-details__person-name")
            name = name_node.get_text(" ", strip=True) if name_node else None
            fid = None
            if a:
                m = FIGHTER_ID_RE.search(a.get("href", ""))
                if m:
                    fid = m.group(1)
            status_node = p.select_one("i.b-fight-details__person-status")
            status = status_node.get_text(strip=True) if status_node else None
            if idx == 0:
                fa_id, fa_name = fid, name
                result_a = status
                if status == "W":
                    winner_id = fid
            else:
                fb_id, fb_name = fid, name
                if status == "W":
                    winner_id = fid

    # Labelled detail fields (Method / Round / Time / Time format / Referee)
    detail: dict[str, str] = {}
    for it in soup.select("i.b-fight-details__label"):
        label = it.get_text(strip=True).rstrip(":")
        # the value is the parent's text minus the label text
        parent_text = it.parent.get_text(" ", strip=True)
        value = parent_text[len(label) + 1:].strip() if parent_text.lower().startswith(label.lower()) else parent_text
        # strip leading "Method:" residue
        if value.startswith(":"):
            value = value[1:].strip()
        detail[label] = value

    method_full = detail.get("Method", "") or ""
    # "Decision - Split" -> ("S-DEC", "Decision - Split"), KO/TKO usually has no detail
    method = method_full
    method_detail = None
    # method_detail also lives in the "Details" row at the bottom (e.g., punch type)
    end_round = None
    if "Round" in detail:
        try:
            end_round = int(detail["Round"].strip())
        except ValueError:
            pass
    end_time = detail.get("Time") or None
    time_format = detail.get("Time format") or None
    referee = detail.get("Referee") or None

    is_main_event = False  # determined at the event level (bout_order == 1)

    return FightMeta(
        fight_id=fight_id, url=url,
        fighter_a_id=fa_id, fighter_b_id=fb_id,
        fighter_a_name=fa_name, fighter_b_name=fb_name,
        winner_id=winner_id, result_a=result_a,
        weight_class=weight_class, is_title=is_title,
        is_main_event=is_main_event, gender=gender,
        method=method, method_detail=method_detail,
        end_round=end_round, end_time=end_time,
        time_format=time_format, referee=referee, bonus=bonus,
    )


def parse_fight_detail(html: str, fight_id: str, url: str) -> FightDetail:
    soup = BeautifulSoup(html, "html.parser")
    meta = _parse_meta(soup, fight_id, url)
    detail = FightDetail(meta=meta)

    # The page has 4 stat tables (in DOM order): whole-fight totals,
    # per-round totals, whole-fight sigstr breakdown, per-round sigstr
    # breakdown. The whole-fight tables are UNCLASSED so we filter by
    # structure (must contain at least one b-fight-details__table-col cell).
    tables = [t for t in soup.find_all("table")
              if t.select_one("td.b-fight-details__table-col")]
    if len(tables) < 2:
        return detail   # no stat tables — likely an old/legacy event

    totals_tbl = tables[0]
    per_round_tbl = tables[1] if len(tables) >= 2 else None
    sigstr_tbl = tables[2] if len(tables) >= 3 else None
    sigstr_per_round_tbl = tables[3] if len(tables) >= 4 else None

    # Build a per-fighter totals object keyed by fighter_id. We have two
    # fighters per row; figure out the ID order from the totals row itself.
    totals_rows = totals_tbl.select("tr.b-fight-details__table-row")
    data_rows = [r for r in totals_rows if r.find_all("td")]
    if data_rows:
        ids = _fighter_ids_from_row(data_rows[0])
        ft_a = FighterTotals(fighter_id=ids[0] if len(ids) > 0 else (meta.fighter_a_id or ""))
        ft_b = FighterTotals(fighter_id=ids[1] if len(ids) > 1 else (meta.fighter_b_id or ""))
        _fill_totals_row(data_rows[0], 0, ft_a)
        _fill_totals_row(data_rows[0], 1, ft_b)
        # apply sigstr breakdown totals on top
        if sigstr_tbl:
            sig_rows = [r for r in sigstr_tbl.select("tr.b-fight-details__table-row")
                        if r.find_all("td")]
            if sig_rows:
                _fill_sigstr_row(sig_rows[0], 0, ft_a)
                _fill_sigstr_row(sig_rows[0], 1, ft_b)
        detail.totals = [ft_a, ft_b]

    # per-round
    if per_round_tbl:
        rounds_rows = [r for r in per_round_tbl.select("tr.b-fight-details__table-row")
                       if r.find_all("td")]
        sig_round_rows = []
        if sigstr_per_round_tbl:
            sig_round_rows = [r for r in sigstr_per_round_tbl.select(
                "tr.b-fight-details__table-row") if r.find_all("td")]
        for i, row in enumerate(rounds_rows):
            ids = _fighter_ids_from_row(row)
            id_a = ids[0] if len(ids) > 0 else (meta.fighter_a_id or "")
            id_b = ids[1] if len(ids) > 1 else (meta.fighter_b_id or "")
            ra = FighterTotals(fighter_id=id_a)
            rb = FighterTotals(fighter_id=id_b)
            _fill_totals_row(row, 0, ra)
            _fill_totals_row(row, 1, rb)
            if i < len(sig_round_rows):
                _fill_sigstr_row(sig_round_rows[i], 0, ra)
                _fill_sigstr_row(sig_round_rows[i], 1, rb)
            detail.rounds.append((i + 1, ra))
            detail.rounds.append((i + 1, rb))

    return detail


def fetch_fight_detail(fight_id: str) -> FightDetail:
    url = f"http://ufcstats.com/fight-details/{fight_id}"
    return parse_fight_detail(fetch(url), fight_id, url)


if __name__ == "__main__":
    fd = fetch_fight_detail("70f1621080b3435c")
    m = fd.meta
    print(f"{m.fighter_a_name} ({m.result_a}) vs {m.fighter_b_name}")
    print(f"  method={m.method!r} round={m.end_round} time={m.end_time}")
    print(f"  weight_class={m.weight_class!r} title={m.is_title} bonus={m.bonus}")
    print(f"  totals: {len(fd.totals)} fighters, {len(fd.rounds)} round-rows")
    for t in fd.totals:
        print(f"    {t.fighter_id}: KD={t.kd} sig={t.sig_str_l}/{t.sig_str_a}"
              f" td={t.td_l}/{t.td_a} ctrl={t.ctrl_sec}s"
              f" head={t.head_l}/{t.head_a}")

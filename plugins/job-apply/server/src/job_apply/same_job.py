"""Openings of one employer that are the same job: a chain's "Customer Service Associate" at every store. Pure: no I/O.

The desk's Openings card uses it so "Select recommended" ticks the nearest of each, not all of them. When unsure, two
openings are not the same job: a title's words all count, but for a part that only says where the opening is (its own
place, a store's number) or when (the hours, which are kept apart); and two openings at one address are two jobs."""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, tzinfo
from typing import Any

from .recommend import _is_overnight, _opening_kind
from .search import _TITLE_DRESS, US_STATES
from .tracker import SENT_STATUSES, _moment, company_key, normalize_url
from .tracker import title_key as _plain_title_key

SENT = set(SENT_STATUSES)  # (the statuses of a job that was sent in)

# what makes two openings with one title different jobs: the hours and the season
_SCHEDULE = re.compile(r"\b(seasonal|holiday|temporary|temp|weekends?|days?|evenings?|mornings?|nights?)\b", re.I)
_SHIFT = re.compile(r"\b(1st|2nd|3rd|first|second|third)\s+shift", re.I)
_SAME = {"temporary": "temp", "weekends": "weekend", "days": "day", "evenings": "evening", "mornings": "morning",
         "nights": "night", "first": "1st", "second": "2nd", "third": "3rd"}
# a title's parts: what a spaced dash, a bar or brackets set apart ("Cashier - Mesa, AZ", "Cashier (Store #1234)");
# never "/", "&", "and", "or" or a comma, which join a job's own words ("Food & Beverage Server", "Cashier/Stocker")
_PARTS = re.compile(r"\s+[-–—]+\s*|[-–—]+\s+|[|()\[\]]")
# a part that is only a number: a store's ("Store #1234", "#1234"), a ZIP code, a requisition's ("R-200972")
_NUMBER = re.compile(r"(?:(?:store|location|loc|site|unit|shop|restaurant|branch|club|req|requisition|job|id|no|"
                     r"number)\.?\s*)?[#:]?\s*[a-z]{0,4}[-_]?\d[\d-]*", re.I)
_STATES = {code.casefold() for code in US_STATES} | {name.casefold() for name in US_STATES.values()}
_WORDS = re.compile(r"[^\W_]+")
_STREET = re.compile(r"\s*(?:\d+\s+\S|p\.?\s*o\.?\s*box\b)", re.I)  # ("615 W Hopi Drive", "P.O. Box 781")


def _words(text: str) -> list[str]:
    return _WORDS.findall(text.casefold())


def _says_where_or_when(part: str, place: set[str]) -> bool:
    """Whether a title's part names no work: empty, a number, only words of the hours ("Part Time"), the opening's own
    place ("Mesa, AZ" where its location says Mesa, AZ) or a town with its state ("Flagstaff, Arizona")."""
    words = _words(part)
    if not words or _NUMBER.fullmatch(part.strip()):
        return True
    if all(w in _TITLE_DRESS or w.isdigit() for w in words):
        return True
    if all(w in place for w in words):
        return True
    town, comma, state = part.strip().strip(",").rpartition(",")
    return bool(comma and _words(town) and " ".join(_words(state)) in _STATES)


@functools.lru_cache(maxsize=8192)
def title_key(title: str, employment_type: str = "", location: str = "") -> tuple[str, str]:
    """(base, schedule). base: the title's words, without the parts that only say where the opening is or when (its
    own place as `location` gives it, a town with its state, a store's or requisition's number, the hours alone), so
    "Customer Service Associate - Mesa, AZ" and "... (Store #1234)" share one; every other word stays ("Team Member -
    Cook" is not "Team Member - Cashier", "Associate I" is not "Associate"). schedule: full or part time, overnight,
    and seasonal, holiday, temporary, weekend, day, evening, morning, night and first, second or third shift, said
    anywhere in the title or the employment type. base is "" where there's nothing to go by."""
    # (the town and state its location names; never its street's words: "Team Member - Market" on Market St is a job)
    named = ",".join(piece for piece in location.split(",") if not _STREET.match(piece))
    place = set(_words(named))
    place |= {code.casefold() for code, name in US_STATES.items() if name.casefold() in named.casefold()}
    kept: list[str] = []
    for part in _PARTS.split(str(title or "")):
        if _says_where_or_when(part, place):
            continue
        pieces = part.split(",")  # ("Customer Service Associate, Mesa AZ": the end that says where)
        while len(pieces) > 1 and _says_where_or_when(pieces[-1], place):
            pieces.pop()
        kept.append(",".join(pieces))
    base = _plain_title_key(" ".join(kept))
    said = re.sub(r"_", " ", f"{title or ''} {employment_type or ''}")
    listing = {"title": title, "employment_type": employment_type}
    words = {_SAME.get(w.lower(), w.lower()) for w in _SCHEDULE.findall(said) + _SHIFT.findall(said)}
    schedule = " ".join(filter(None, [_opening_kind(listing), "overnight" if _is_overnight(listing) else "",
                                      *sorted(words)]))
    return base, schedule


def _score(row: Mapping[str, Any]) -> float:
    fit = row.get("fit")
    score = fit.get("score") if isinstance(fit, Mapping) else None
    return float(score) if isinstance(score, (int, float)) else 0.0


def _miles(row: Mapping[str, Any]) -> float | None:
    said = row.get("miles")
    value = said.get("miles") if isinstance(said, Mapping) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def sent_by_job(jobs: Sequence[Mapping[str, Any]], today: date | None = None,
                tz: tzinfo | None = None) -> dict[str, list[tuple[str, str, bool]]]:
    """key -> its sent jobs, each (url, place words, whether it went today), from the tracker's jobs (url, company,
    title, employment_type, location, status, applied_at), the key as `group_openings` makes it. A job counts when its
    status says it was sent (`SENT_STATUSES`) and its applied_at reads; today is the person's calendar day in `tz`
    (None: this computer's own zone), so a time kept in UTC is taken to local time first. A time too near the
    calendar's edge to convert is left out."""
    today = today or datetime.now(tz).date()
    out: dict[str, list[tuple[str, str, bool]]] = {}
    for job in jobs:
        at = _moment(job.get("applied_at"))
        company = company_key(str(job.get("company") or ""))
        location = str(job.get("location") or "")
        base, schedule = title_key(str(job.get("title") or ""), str(job.get("employment_type") or ""), location)
        if job.get("status") not in SENT or at is None or not company or not base:
            continue
        try:
            day = at.astimezone(tz).date()
        except (OverflowError, OSError, ValueError):
            continue
        out.setdefault(f"{company}|{base}|{schedule}", []).append(
            (normalize_url(str(job.get("url") or "")), " ".join(_words(location)), day == today))
    return out


def group_openings(rows: Sequence[Mapping[str, Any]], employment_types: Mapping[str, str] | None = None,
                   sent: Sequence[Mapping[str, Any]] = (), today: date | None = None,
                   tz: tzinfo | None = None) -> dict[str, dict[str, Any]]:
    """url -> {"key", "place" (0 is the nearest), "of" (how many), "nearest" (its url), "where" (the nearest one's
    town, or ""), "nearer" (whether the nearest is surely nearer than this one),
    "sent", "sent_today"} for rows of one employer with one job and schedule, each at a place of its own
    (`employment_types`: url -> the opening's employment type words, where the row doesn't say them).
    Absent: a row alone, with no employer, no title to go by or no place given,
    added another way or marked Not interested, and rows that share one place's words (two openings at one address
    are two jobs: an employer's two "Process Engineer" openings at one site). Order: miles ascending, rows with none
    last, then the higher score, then the list's own order. `sent` (the tracker's jobs: see `sent_by_job`) adds each
    group's "sent" (applications for this same job sent in all, listed or not) and "sent_today" (one went today, on
    the person's local day, `today`'s)."""
    done = sent_by_job(sent, today, tz)
    eligible: list[tuple[Mapping[str, Any], str, str]] = []  # (row, key, its place's words)
    groups: dict[tuple[str, str, str], list[tuple[int, Mapping[str, Any]]]] = {}
    for i, row in enumerate(rows):
        if row.get("added") or row.get("not_interested"):
            continue
        company = company_key(str(row.get("company") or ""))
        location = str(row.get("location") or "")
        base, schedule = title_key(str(row.get("title") or ""), (employment_types or {}).get(str(row.get("url")), ""),
                                   location)
        if company and base and _words(location):
            eligible.append((row, f"{company}|{base}|{schedule}", " ".join(_words(location))))
            groups.setdefault((company, base, schedule), []).append((i, row))

    out: dict[str, dict[str, Any]] = {}
    for (company, base, schedule), found in groups.items():
        at: dict[str, int] = {}
        for _, row in found:
            where = " ".join(_words(str(row.get("location") or "")))
            at[where] = at.get(where, 0) + 1
        members = [m for m in found if at[" ".join(_words(str(m[1].get("location") or "")))] == 1]
        if len(members) < 2:
            continue
        members.sort(key=lambda m: (_miles(m[1]) is None, _miles(m[1]) or 0.0, -_score(m[1]), m[0]))
        # (the nearest that isn't sent already: the one the desk offers, and what the others say is nearer)
        best = next((m[1] for m in members if m[1].get("status") not in SENT), members[0][1])
        near, said = _miles(best), best.get("miles")
        where = str(said.get("place") or "") if isinstance(said, Mapping) and near is not None else ""
        key = f"{company}|{base}|{schedule}"
        was = done.get(key, [])
        count, today_ = len(was), any(w[2] for w in was)
        for place, (_, row) in enumerate(members):
            mine = _miles(row)
            out[str(row.get("url"))] = {"key": key, "place": place, "of": len(members),
                                        "nearest": str(best.get("url")), "where": where,
                                        "nearer": near is not None and mine is not None and mine > near,
                                        "sent": count, "sent_today": today_}
    # a row alone (or one that shares its place's words with another) is marked only where the job was sent for
    # another place: a sent one at another url whose place differs or isn't known
    for row, key, spot in eligible:
        url = str(row.get("url"))
        if url in out:
            continue
        was = [w for w in done.get(key, []) if w[0] != normalize_url(url) and (not w[1] or w[1] != spot)]
        if was:
            # (a key of its own: alone, it is one job with no other row, whatever shares its words: two openings at
            # one address are two jobs, and neither is the group's)
            out[url] = {"key": f"{key}|{normalize_url(url)}", "place": 0, "of": 1, "nearest": url, "where": "",
                        "nearer": False, "sent": len(was), "sent_today": any(w[2] for w in was)}
    return out

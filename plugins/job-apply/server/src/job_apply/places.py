"""How far a job is from home, for the Job Desk's "Within __ miles" (the design of Oct 18, F8).

Nothing here looks anything up: the plugin's places are data/places.yaml's hand entries first (the towns its employer
lists cover, with the centre of each), then the Census Bureau's places file for the whole country
(data/us_places.csv), read only with a state beside the town. A job's distance is a straight line (haversine) from
the person's home town (personal.address.city, with personal.address.state) to the nearest of the places its location
names.

As with every filter on the desk, only a distance known for sure hides a job: one whose location names no place known
here ("Arizona", "2 Locations", "Banner Heart Hosp", a town with no state beside it), or names one beside places it
can't place ("Phoenix, AZ; Statewide", "Tempe, AZ (+3 more)"), always stays, as does a remote job. A hybrid job is
judged by its place, as an on-site one is.
"""

from __future__ import annotations

import csv
import math
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import config
from .autofill import US_STATES, norm
from .search import _states_named

PLACES_FILE = config.PLUGIN_ROOT / "data" / "places.yaml"
US_PLACES_FILE = config.PLUGIN_ROOT / "data" / "us_places.csv"
WITHIN_MILES = (5, 10, 15, 25, 50, 100)  # the desk's "Within" choices (none: any distance)
WITHIN_MOST = 3000  # a within_miles a tool is given past this is a typo (the whole country is under it)
EARTH_MILES = 3958.8  # the earth's mean radius


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float
    needs_state: bool = False  # (read only with its state beside it: places.yaml's needs_state)

    @property
    def label(self) -> str:
        return f"{self.name}, {self.state}"


def known() -> dict[str, tuple[Place, ...]]:
    """The towns of data/places.yaml (or the list-updates pack's newer one) by their name as norm() writes it (a name
    two states have: both). Nothing when the file can't be read: then no distance is known, and nothing is hidden for
    one."""
    return _known(*_stamp())


@lru_cache(maxsize=8)
def _file_for(token: tuple[Any, ...]) -> str:
    return str(config.data_file("places.yaml"))


STAMP_FOR = 0.5  # the seconds a look at which places file is in use is trusted (_stamp)
_stamp_kept: tuple[float, tuple[str, int]] | None = None


def forget() -> None:
    """The next lookup looks again at which places file is in use (tests, after they change it)."""
    global _stamp_kept
    _stamp_kept = None


def _stamp() -> tuple[str, int]:
    """The places file the desk reads now and when it changed: what is read from it is cached by both. Looked at
    once in STAMP_FOR, not at every lookup: a lookup is made for each opening, each asks this three times, and each
    look is two or three questions of the disk (slow on Windows: 2,000 lookups took 1.5 s there). A list update's new
    towns are so read within half a second of its arrival."""
    global _stamp_kept
    now = time.monotonic()
    if _stamp_kept is not None and 0 <= now - _stamp_kept[0] < STAMP_FOR:
        return _stamp_kept[1]
    path = _file_for(config.data_stamp())
    try:
        got = path, Path(path).stat().st_mtime_ns
    except OSError:
        got = path, 0
    _stamp_kept = (now, got)
    return got


@lru_cache(maxsize=4)
def _known(path: str, stamp: int) -> dict[str, tuple[Place, ...]]:
    try:
        data = config.read_yaml(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    out: dict[str, list[Place]] = {}
    for state, entry in data.items() if isinstance(data, dict) else ():
        if not isinstance(entry, dict):
            continue
        needs = {norm(n) for n in entry.get("needs_state") or []}
        for name, at in (entry.get("towns") or {}).items():
            key = norm(name)
            out.setdefault(key, []).append(Place(str(name), str(state).upper(), float(at[0]), float(at[1]),
                                                 key in needs))
    return {k: tuple(v) for k, v in out.items()}


def _key(name: str) -> str:
    """A place's name as norm() writes it, with its "saint", "fort" and "mount" in one spelling each ("Saint Louis",
    "St. Louis" and "St Louis" are one key; "Ft. Worth" is "Fort Worth")."""
    text = norm(name)
    for short, whole in (("saint ", "st "), ("ft ", "fort "), ("mt ", "mount ")):
        if text.startswith(short):
            return whole + text[len(short):]
    return text


def national() -> dict[tuple[str, str], Place]:
    """The places of data/us_places.csv by (state, _key(name)), read on the first call, with each hand entry of
    known() written over its place (the hand entries win). {} for the file when it can't be read: then only the hand
    entries work."""
    return _national(*_stamp())


@lru_cache(maxsize=4)
def _national(path: str, stamp: int) -> dict[tuple[str, str], Place]:
    out: dict[tuple[str, str], Place] = {}
    try:
        with US_PLACES_FILE.open(encoding="utf-8", newline="") as f:
            lines = (line for line in f if not line.startswith("#"))
            for row in csv.DictReader(lines):
                state, name = row["state"], row["name"]
                out[(state, _key(name))] = Place(name, state, float(row["lat"]), float(row["lon"]), True)
    except (OSError, ValueError, KeyError, csv.Error):
        out = {}
    for towns in _known(path, stamp).values():
        for p in towns:
            out[(p.state, _key(p.name))] = p
    return out


def _names() -> re.Pattern[str]:
    """Every town's name, longest first ("north las vegas" before "las vegas", "sun city west" before "sun city"), as
    whole words of norm()'s text."""
    return _names_of(*_stamp())


@lru_cache(maxsize=4)
def _names_of(path: str, stamp: int) -> re.Pattern[str]:
    names = sorted(_known(path, stamp), key=len, reverse=True)
    if not names:
        return re.compile(r"(?!)")  # (matches nothing)
    return re.compile(r"(?<![a-z0-9])(" + "|".join(map(re.escape, names)) + r")(?![a-z0-9])")


# a town's name that is a road's or a county's ("W Chandler Blvd, Phoenix", "Maricopa County"), or a school's
_ROAD = re.compile(r" (?:county|rd|road|blvd|boulevard|ave|avenue|st|street|dr|drive|pkwy|parkway|hwy|highway|fwy|"
                   r"freeway|ln|lane|way|loop|cir|circle|ct|court|trl|trail)\b")
_SCHOOL = re.compile(r"\b(?:university|college) of $")
# a location that says the job has places it doesn't name, or none: "+3 more", "2 Locations", "Statewide", "Remote"
_MORE = re.compile(r"(?i)\+\s*\d+\s*more\b|\b\d+\s+locations?\b|\b(?:multiple|various|several|many|all|other)\s+"
                   r"(?:locations?|sites?|places?)\b|\b(?:state|nation|county|valley|metro|country)[\s-]*wide\b|"
                   r"\bremote\b|\banywhere\b|\bwork\s*from\s*home\b|\btelecommute\b")
# what of _MORE says the job has places it doesn't name, besides a count ("2 Locations", which a list says of the places
# its posting names in full): one of a job's locations saying it makes the distance unsure (away)
_OPEN = re.compile(r"(?i)\+\s*\d+\s*more\b|\b(?:multiple|various|several|many|all|other)\s+(?:locations?|sites?|"
                   r"places?)\b|\b(?:state|nation|county|valley|metro|country)[\s-]*wide\b|\bremote\b|\banywhere\b|"
                   r"\bwork\s*from\s*home\b|\btelecommute\b")
# the parts of a location that names several places ("Chandler, AZ; Tempe, AZ", "Phoenix | Mesa", "Mesa or Gilbert")
_PARTS = re.compile(r"(?i)\s*(?:[;|/\n•]|\bor\b|\band\b|&)\s*")
# A state as newspapers abbreviate it ("Calif.", "N.M.", "Ill."), or a code in lower case ("Peoria, il"), after a
# comma: its code, so another state's Las Vegas or Peoria isn't read as Nevada's or Arizona's (only here: the search's
# own state readers are as they were)
_AP_STATES = {"ala": "AL", "ariz": "AZ", "ark": "AR", "calif": "CA", "cal": "CA", "colo": "CO", "conn": "CT",
              "del": "DE", "fla": "FL", "ga": "GA", "ill": "IL", "ind": "IN", "kan": "KS", "kans": "KS", "ky": "KY",
              "la": "LA", "md": "MD", "mass": "MA", "mich": "MI", "minn": "MN", "miss": "MS", "mo": "MO", "mont": "MT",
              "neb": "NE", "nebr": "NE", "nev": "NV", "nh": "NH", "nj": "NJ", "nm": "NM", "ny": "NY", "nc": "NC",
              "nd": "ND", "okla": "OK", "ore": "OR", "oreg": "OR", "pa": "PA", "ri": "RI", "sc": "SC", "sd": "SD",
              "tenn": "TN", "tex": "TX", "vt": "VT", "va": "VA", "wash": "WA", "wva": "WV", "wis": "WI", "wisc": "WI",
              "wyo": "WY"}
_AP = re.compile(r",(\s*)((?:[A-Za-z]\.){2,3}|[A-Za-z]{2,5}\.|[a-z]{2})(?=\s*(?:$|[,;|)\d]))")


def _ap_states(text: str) -> str:
    """`text` with a state written as newspapers abbreviate it, or a code in lower case, after a comma, as its code."""
    def code(m: re.Match[str]) -> str:
        word = m.group(2).replace(".", "").lower()
        said = _AP_STATES.get(word) or (word.upper() if len(word) == 2 and word.upper() in US_STATES else "")
        return f",{m.group(1)}{said}" if said else m.group(0)

    return _AP.sub(code, text)


# what a comma-set piece of a place may hold besides its town: its state, its country, a ZIP code, how it's worked
_ASIDE_WORDS = {"us", "usa", "u", "s", "a", "united", "states", "of", "america", "hybrid", "remote", "onsite", "on",
                "site", "office", "in", "person"}
_STATE_WORDS = {code.lower() for code in US_STATES} | {norm(name) for name in US_STATES.values()}


def _aside(piece: str) -> bool:
    """Whether a comma-set piece of a place ("AZ 85226", "United States of America", "US", a street address: "4500 W
    Chandler Blvd") says no place of its own."""
    said = norm(re.sub(r"\([^)]*\)", " ", piece))
    if re.match(r"\d+ [a-z]", said) and _ROAD.search(f"{said} "[said.find(" "):]):  # (a number on a street)
        return True
    words = [w for w in said.split() if not w.isdigit() and w not in _ASIDE_WORDS]
    return not words or " ".join(words) in _STATE_WORDS


def _national_in(part: str, states: set[str]) -> list[Place]:
    """The places of the Census file that a part of a location names, in `states`: for each comma-set piece, its words
    (without a (note), a ZIP code, its country, its state), the last 4, 3, 2 or 1 of them, longest first, as a place
    of one of the states; the first found is the piece's. Never a road's or a school's name."""
    if not states:
        return []
    table = national()
    out: list[Place] = []
    pieces = part.split(",")
    for at, piece in enumerate(pieces):
        words = norm(re.sub(r"\([^)]*\)", " ", piece)).split()
        kept = list(words)
        while kept:
            for n in (3, 2, 1):
                if len(kept) >= n and " ".join(kept[-n:]) in _STATE_WORDS and (at > 0 or len(kept) > n):
                    del kept[-n:]
                    break
            else:
                if kept[-1].isdigit() or kept[-1] in _ASIDE_WORDS:
                    kept.pop()
                    continue
                break
            continue
        found = None
        for n in (4, 3, 2, 1):
            if len(kept) < n:
                continue
            if _SCHOOL.search(" ".join(kept[:-n]) + " "):
                continue
            key = _key(" ".join(kept[-n:]))
            found = next((table[(st, key)] for st in sorted(states) if (st, key) in table), None)
            if found:
                break
        if found and found not in out:
            out.append(found)
    return out


def _in_part(part: str, around: set[str]) -> list[Place]:
    """The towns known here that one part of a location names: in the state it names (or the whole location does);
    with no state named, a town whose name is only one state's and needs none."""
    states = _states_named(part) or around
    text = norm(part)
    out: list[Place] = []
    for m in _names().finditer(text):
        if _ROAD.match(text, m.end()) or _SCHOOL.search(text[:m.start()]):
            continue
        towns = known()[m.group(1)]
        if states:
            out += [t for t in towns if t.state in states]
        elif len(towns) == 1 and not towns[0].needs_state:
            out.append(towns[0])
    if states:
        have = {(t.state, _key(t.name)) for t in out}
        out += [t for t in _national_in(part, states) if (t.state, _key(t.name)) not in have]
    return out


@lru_cache(maxsize=4096)
def read(location: str) -> tuple[tuple[Place, ...], bool]:
    """The towns known here that a job's location names, each once in its order, and whether they're all its places:
    every part of it names one, each comma-set piece of a part names one or only its state, country or ZIP code
    ("Tucson, AZ, Fort Huachuca, AZ" names a place it doesn't know), and nothing in it says it has others (or that
    it's remote)."""
    text = _ap_states(str(location or ""))
    if not text.strip():
        return (), False
    around = _states_named(text)
    found: list[Place] = []
    whole = not _MORE.search(text)
    for part in _PARTS.split(text):
        if not norm(part):
            continue
        named = _in_part(part, around)
        whole = whole and bool(named)
        if whole and "," in part:
            states = _states_named(part) or around
            whole = all(_aside(piece) or _in_part(piece, states) for piece in part.split(","))
        found += [t for t in named if t not in found]
    return tuple(found), whole and bool(found)


def miles(a: Place, b: Place) -> float:
    """The straight-line (great-circle) distance between two towns' centres, in miles."""
    la1, lo1, la2, lo2 = map(math.radians, (a.lat, a.lon, b.lat, b.lon))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_MILES * math.asin(math.sqrt(min(1.0, h)))


NO_HOME = ("Within N miles needs your home town, and your profile doesn't say it: add your city and state in your "
           "profile (Settings, Your profile).")


def nearest(lat: float, lon: float, most: float = 30.0) -> str:
    """The name ("Mesa, AZ") of the town nearest a point, of the plugin's own and the whole country's, "" where none
    is within `most` miles."""
    here = Place("", "", lat, lon)
    all_places = [p for ps in known().values() for p in ps] + list(national().values())
    close = [p for p in all_places if abs(p.lat - lat) < 1 and abs(p.lon - lon) < 1]
    best = min(close, key=lambda p: miles(here, p), default=None)
    return best.label if best is not None and miles(here, best) <= most else ""


def _state_code(said: str) -> str:
    """A state as a profile writes it ("AZ", "az", "Arizona", "Ariz.") as its code; "" for none or one this can't
    read."""
    if said.strip().upper() in US_STATES:
        return said.strip().upper()
    if said.strip().endswith(".") and (code := _AP_STATES.get(said.replace(".", "").strip().lower())):
        return code
    return next((code for code, name in US_STATES.items() if norm(name) == norm(said)), "")


def home(prof: Any) -> tuple[Place | None, str]:
    """The person's home town (personal.address.city, in personal.address.state) as a town known here, or None and
    why, in plain words: the profile doesn't say it, or it isn't a town this knows."""
    return town(prof.get("personal.address.city"), prof.get("personal.address.state"))


def town(said_city: Any, said_state: Any) -> tuple[Place | None, str]:
    """A town as a person says it (a city, and its state beside it) as a town known here, or None and why: home()'s
    reading, for a town not yet in a profile."""
    city = " ".join(str(said_city or "").split())
    state = " ".join(str(said_state or "").split())
    if not city:
        return None, NO_HOME
    code = _state_code(state)
    towns = list(known().get(norm(city), ())) or [t for m in _names().finditer(norm(city)) for t in known()[m.group(1)]]
    if code:
        towns = [t for t in towns if t.state == code]
    elif not state and (len({t.state for t in towns}) > 1 or (towns and towns[0].needs_state)
                        or (not towns and any(k == _key(city) for _s, k in national()))):
        # (a name two states have, or another place's or a word too: Paradise, Florence, Miami, Williams; and a
        # town of the Census file, which is read only with its state)
        return None, (f"Within N miles needs your home state to tell which {city} you mean: add "
                      "your state (such as AZ) in your profile (Settings, Your profile).")
    elif state:  # (a state it can't read)
        towns = []
    if towns:
        return towns[0], ""
    if code and (found := national().get((code, _key(city)))):
        return found, ""
    where = f"{city}, {state}" if state else city
    return None, (f"I can't place {where}: distances are off for it. Check your city and state in your profile "
                  "(Settings, Your profile).")


# The towns the plugin's employer lists are around, for the first-run setup's "the lists cover ..." sentence, and how
# far (in miles) from each a town still counts as in its area
COVERED = (("Phoenix", "AZ"), ("Las Vegas", "NV"))
COVERED_MILES = 60


def covered(city: Any, state: Any) -> str:
    """"Phoenix" or "Las Vegas" when the town (with its US state beside it) is a town known here within COVERED_MILES
    of it, else "". A town this can't place ("Xyzzy, AZ", "Phoenix, NV"), one with no state, or one elsewhere is not
    covered: it is "not known", never counted for its state."""
    code = _state_code(" ".join(str(state or "").split()))
    found, _why = town(city, state)
    if found is None or not code:
        return ""
    for name, st in COVERED:
        centre = next((t for t in known().get(norm(name), ()) if t.state == st), None)
        if centre is not None and miles(found, centre) <= COVERED_MILES:
            return name
    return ""


# What follows a town in what a person types: a country, or a ZIP code
_COUNTRY_TAIL = re.compile(r"(?:,|\s)\s*(usa|u\.s\.a\.?|us|u\.s\.|united states( of america)?)\s*$", re.I)
_ZIP_TAIL = re.compile(r"[\s,]+(\d{5})(?:-\d{4})?\s*$")
# Not US states: a person in one of these is told plainly the desk's lists are US ones
_ELSEWHERE = {"ab", "bc", "mb", "nb", "nl", "ns", "nt", "nu", "on", "pe", "qc", "sk", "yt", "canada", "mexico", "uk",
              "england", "scotland", "wales", "ireland", "india", "australia", "ontario", "quebec", "alberta",
              "british columbia"}
TYPE_TOWN = "Type your town and state, like Chandler, AZ."
READ_MOST = 100


def read_place(text: Any) -> dict[str, Any]:
    """A town as a person types it ("Chandler, AZ", "Chandler, Arizona, USA", "Chandler AZ 85224") read as a city, a US
    state's two letters and a ZIP code, in one place for the setup's town check and its save. {"ok": False, "message"}
    when the state can't be read as a US state (a ZIP code is never taken for one), and for a place outside the US,
    said plainly; else {"ok": True, "city", "state", "zip", "known": whether the town is one known here, "covered"}."""
    said = " ".join(str(text or "").split())[:READ_MOST]
    note = ""
    if ";" in said:  # (two towns: the first is read, and said)
        said = said.split(";")[0].strip()
        note = "You typed more than one town: the desk reads the first. "
    said = _COUNTRY_TAIL.sub("", said).strip(" ,")
    zip_code = ""
    if m := _ZIP_TAIL.search(said):
        zip_code, said = m.group(1), said[:m.start()].strip(" ,")
    city, state = said, ""
    if "," in said:
        city, _, state = said.rpartition(",")
        city, state = city.strip(" ,"), state.strip()
        # ("Chandler, Arizona, USA" is cut above; "Chandler, AZ, 85224" above too)
    else:  # (no comma: a state, one to three words, at the end: "Chandler AZ", "Santa Fe New Mexico")
        words = said.split()
        for n in (3, 2, 1):
            if len(words) > n and _state_code(" ".join(words[-n:])):
                city, state = " ".join(words[:-n]), " ".join(words[-n:])
                break
    code = _state_code(state) if state else ""
    if "," in city:  # ("Mesa, AZ, Tempe, AZ": not one town)
        return {"ok": False, "message": "Type one town and its state, like Chandler, AZ."}
    if not city or not code:
        tail = norm(state) if state else norm(said.rsplit(" ", 1)[-1])
        if tail in _ELSEWHERE:
            return {"ok": False, "message": "The desk's employer lists are for the US, so it can't search there yet. "
                                            + TYPE_TOWN}
        return {"ok": False, "message": TYPE_TOWN}
    found, _why = town(city, code)
    if found is not None and city.casefold() == found.name.casefold():
        city = found.name  # ("chandler az" is Chandler, AZ)
    return {"ok": True, "city": city, "state": code, "zip": zip_code, "known": found is not None,
            "covered": covered(city, code), "note": note}


def away(home_town: Place, *locations: Any) -> dict[str, Any] | None:
    """How far a job is from `home_town`: the nearest town its locations name (its list's, its posting's once read,
    its job's in the tracker), as {"miles", "place", "sure"}; sure when one of them names only towns known here (so
    no place of it can be nearer) and none says more: one that names a town beside a place it can't place ("Tucson,
    AZ; Statewide", "Tucson, AZ (+2 more)") or says it's remote or in several places ("Multiple Locations") makes it
    unsure, whatever the others say. A bare count ("2 Locations", a list's word for the places its posting names in
    full) doesn't. None when none names a town known here."""
    best: tuple[float, Place] | None = None
    sure = unsure = False
    for location in locations:
        named, whole = read(str(location or ""))
        sure = sure or whole
        unsure = unsure or (not whole and (bool(named) or bool(_OPEN.search(str(location or "")))))
        for town in named:
            d = miles(home_town, town)
            if best is None or d < best[0]:
                best = (d, town)
    if best is None:
        return None
    return {"miles": round(best[0], 1), "place": best[1].label, "sure": sure and not unsure,
            "home": best[1] == home_town}


def keeps(said: dict[str, Any] | None, workplace: str, within: float | None) -> bool:
    """Whether a job stays under "Within `within` miles": always, but for one surely farther (`said`, away's) that
    isn't remote (`workplace`, workplace.py's value: a hybrid job is judged by its place)."""
    return not within or not said or not said.get("sure") or workplace == "remote" or said["miles"] <= within

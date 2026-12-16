"""How far a job is from home (the design of Oct 18, F8): the towns of data/places.yaml, the straight-line distance,
the nearest of a job's places, and what "Within __ miles" keeps. Made-up profiles only (the repo is public)."""

import re

import pytest
import yaml

from job_apply import autofill, config, places
from job_apply.recommend import _METROS
from job_apply.search import STATE_CITIES, employer_lists

# each state's rough box (latitude, longitude), a little wider than its borders: a typo puts a town outside it
BOXES = {"AZ": ((31.3, 37.05), (-114.85, -109.0)), "NV": ((34.95, 42.05), (-120.05, -114.0))}


def town(name: str, state: str) -> places.Place:
    return next(t for t in places.known()[name.lower()] if t.state == state)


def test_every_town_is_inside_its_state():
    """So a typo can't put Tempe in the ocean: each entry is inside its state's box, and the file's states are the
    boxes'."""
    data = yaml.safe_load(places.PLACES_FILE.read_text(encoding="utf-8"))
    assert set(data) == set(BOXES)
    for state, entry in data.items():
        (south, north), (west, east) = BOXES[state]
        for name, (lat, lon) in entry["towns"].items():
            assert south <= lat <= north and west <= lon <= east, (name, state, lat, lon)
        assert set(entry["needs_state"]) <= set(entry["towns"]), state


def test_every_town_the_lists_and_the_search_name_is_known():
    """The towns of search.STATE_CITIES (Arizona's and Nevada's), recommend._METROS, and the lists' az_sites and
    nv_sites each have an entry."""
    known = set(places.known())
    named = {*STATE_CITIES["AZ"], *STATE_CITIES["NV"], *(t for metro in _METROS for t in metro)}
    for path in employer_lists().values():
        for company in yaml.safe_load(path.read_text(encoding="utf-8"))["companies"]:
            for key in ("az_sites", "nv_sites"):
                # ("Mesa (Polytechnic)", "Las Vegas (corporate office, The STRAT)": the town before its aside)
                for part in re.sub(r"\([^)]*\)", "", str(company.get(key) or "")).split(","):
                    words = part.strip()
                    if words and words[0].isupper() and not re.search(r"(?i)area|wide|none|across|field", words):
                        named.add(words.lower())
    assert sorted(named - known) == []


def test_the_distance_is_a_straight_line_in_miles():
    """Two known pairs, to within two miles: Phoenix to Tucson about 106 miles in a straight line (the drive is
    about 115), Las Vegas to Henderson about 13."""
    assert 104 <= places.miles(town("Phoenix", "AZ"), town("Tucson", "AZ")) <= 110
    assert 11 <= places.miles(town("Las Vegas", "NV"), town("Henderson", "NV")) <= 15
    assert 250 <= places.miles(town("Phoenix", "AZ"), town("Las Vegas", "NV")) <= 262
    assert places.miles(town("Mesa", "AZ"), town("Mesa", "AZ")) == 0


def test_a_job_in_several_places_is_as_near_as_its_nearest():
    home = town("Chandler", "AZ")
    said = places.away(home, "Tucson, AZ; Tempe, AZ | Flagstaff, AZ")
    assert said is not None and said["place"] == "Tempe, AZ" and said["sure"] and 8 <= said["miles"] <= 12
    # (its list's place and its posting's: the nearest of either, sure when either names all of its places)
    said = places.away(home, "2 Locations", "Phoenix, AZ or Mesa, AZ")
    assert said is not None and said["place"] == "Mesa, AZ" and said["sure"]
    assert places.away(home, "Chandler, AZ")["home"] is True


@pytest.mark.parametrize("location, towns, sure", [
    ("Chandler, AZ", ["Chandler, AZ"], True),
    ("US-AZ-Chandler", ["Chandler, AZ"], True),
    ("CHANDLER, Arizona, United States of America", ["Chandler, AZ"], True),
    ("North Las Vegas, NV", ["North Las Vegas, NV"], True),  # (not Las Vegas: the longest name)
    ("Sun City West, AZ", ["Sun City West, AZ"], True),
    ("Paradise Valley, AZ", ["Paradise Valley, AZ"], True),
    ("Chandler; Tempe, AZ", ["Chandler, AZ", "Tempe, AZ"], True),
    ("Peoria", ["Peoria, AZ"], True),  # (a town only one state here has: the search's area found it)
    # a town's name as a road's, a county's or a school's: not the town
    ("4500 W Chandler Blvd, Phoenix, AZ", ["Phoenix, AZ"], True),
    ("Maricopa County, AZ", [], False),
    ("University of Phoenix", [], False),
    # a name that is also a word or another place's, with no state: unknown; with it, known
    ("Paradise", [], False),
    ("Enterprise", [], False),
    ("Paradise, NV", ["Paradise, NV"], True),
    ("Tonopah", [], False),  # (Arizona's and Nevada's)
    # places it can't place, or more than it names: never sure
    ("Tempe, AZ (+3 more)", ["Tempe, AZ"], False),
    ("Phoenix, AZ; Statewide", ["Phoenix, AZ"], False),
    ("Phoenix, AZ; Arizona", ["Phoenix, AZ"], False),
    ("Phoenix, AZ; Remote", ["Phoenix, AZ"], False),
    ("2 Locations", [], False),
    ("Arizona", [], False),
    ("Banner Heart Hosp (6750 E Baywood Ave)", [], False),
    ("Peoria, IL", ["Peoria, IL"], True),  # (another state's Peoria: the Census file's)
    ("Austin, TX", ["Austin, TX"], True),
    ("Nowhereton, TX", [], False),
    ("Remote - US", [], False),
    ("", [], False),
    # (the review) longer names that are near places of their own, never a far town's: Del Webb's Sun City
    # communities in the Las Vegas valley, and the old Williams air base's names in Gilbert and Mesa
    ("Sun City Anthem", ["Sun City Anthem, NV"], True),
    ("Sun City Anthem, Henderson, NV", ["Sun City Anthem, NV", "Henderson, NV"], True),
    ("Sun City Aliante", ["Sun City Aliante, NV"], True),
    ("Sun City Summerlin, NV", ["Sun City Summerlin, NV"], True),
    ("Williams Field, AZ", ["Williams Field, AZ"], True),
    ("Williams Gateway", ["Williams Gateway, AZ"], True),
    ("Sun City, AZ", ["Sun City, AZ"], True),
    # (the review) a comma-set piece naming a place it doesn't know, beside one it does: not all its places
    ("Tucson, AZ, Fort Huachuca, AZ", ["Tucson, AZ"], False),
    ("Tucson, AZ, Higley, AZ", ["Tucson, AZ"], False),
    ("Tucson, Higley", ["Tucson, AZ"], False),
    ("Chandler, AZ, US, 85226", ["Chandler, AZ"], True),
    ("Chandler, AZ 85226, USA", ["Chandler, AZ"], True),
    ("Tempe, AZ, United States (Hybrid)", ["Tempe, AZ"], True),
    ("Ahwatukee, Phoenix, AZ", ["Ahwatukee, AZ", "Phoenix, AZ"], True),
    ("Las Vegas, NV (Summerlin)", ["Las Vegas, NV", "Summerlin, NV"], True),
    # (the review) a state as newspapers write it, or a code in lower case: another state's town isn't ours
    ("Las Vegas, N.M.", ["Las Vegas, NM"], True),
    ("Peoria, Ill.", ["Peoria, IL"], True),
    ("Peoria, il", ["Peoria, IL"], True),
    ("Glendale, Calif.", ["Glendale, CA"], True),
    ("Chandler, Ariz.", ["Chandler, AZ"], True),
    ("Henderson, Nev. 89052", ["Henderson, NV"], True),
    ("Chandler, az", ["Chandler, AZ"], True),
])
def test_a_location_names_the_towns_it_names(location, towns, sure):
    named, whole = places.read(location)
    assert ([t.label for t in named], whole) == (towns, sure)


def test_only_a_job_surely_farther_than_asked_and_not_remote_is_left_out():
    home = town("Chandler", "AZ")
    tucson = places.away(home, "Tucson, AZ")
    assert places.keeps(tucson, "", 100) and not places.keeps(tucson, "", 50)
    assert not places.keeps(tucson, "onsite", 50)
    assert not places.keeps(tucson, "hybrid", 50)  # (a hybrid job is judged by its place)
    assert places.keeps(tucson, "remote", 10)  # (a remote one always stays)
    assert places.keeps(places.away(home, "Tucson, AZ (+2 more)"), "", 10)  # (its other places may be nearer)
    assert places.away(home, "Nowhereton, TX") is None and places.keeps(None, "", 10)  # (an unknown place stays)
    assert places.keeps(tucson, "", None)  # (any distance)


@pytest.mark.parametrize("locations", [
    ("Tucson, AZ", "Tucson, AZ (+2 more)"),
    ("Tucson, AZ", "Multiple Locations"),
    ("Tucson, AZ", "Tucson, AZ; Statewide"),
    ("Tucson, AZ", "Tucson, AZ; Remote"),
    ("Tucson, AZ", "Tucson, AZ, Fort Huachuca, AZ"),
    ("Tucson, AZ", None, "Phoenix, AZ (+1 more)"),
])
def test_one_location_saying_more_places_makes_the_distance_unsure(locations):
    """(The review, M1) a job's list may say one town while its posting says more ("+2 more", "Multiple Locations",
    "Statewide", "Remote", a place it can't place): its distance isn't sure, so Within never hides it."""
    said = places.away(town("Chandler", "AZ"), *locations)
    assert said is not None and said["sure"] is False
    assert places.keeps(said, "", 25)


def test_home_is_the_profiles_town_or_why_not():
    def home(**address):
        return places.home(config.Profile({"personal": {"address": address}}))

    assert home(city="Chandler", state="AZ")[0] == town("Chandler", "AZ")
    assert home(city="chandler", state="arizona")[0] == town("Chandler", "AZ")
    assert home(city="Henderson")[0] == town("Henderson", "NV")  # (a name one state here has)
    assert home(city="Mesa", state="Arizona ")[1] == ""
    none, why = home()
    assert none is None and why == places.NO_HOME and "Settings, Your profile" in why
    assert places.home(config.Profile({}))[0] is None
    assert home(city="Springfield", state="IL")[0].state == "IL"  # (a town of the Census file)
    none, why = home(city="Nowhereton", state="KS")
    assert none is None and "Nowhereton, KS" in why
    assert home(city="Tonopah")[0] is None  # (Arizona's or Nevada's: it needs the state)
    assert home(city="Tonopah", state="NV")[0] == town("Tonopah", "NV")
    assert home(city="Chandler", state="CO")[0] is None
    assert home(city="Chandler", state="Ariz.")[0] == town("Chandler", "AZ")
    # (the review, L2) a town whose name is also a word or another place's, with no state: it asks for the state
    for city in ("Tonopah", "Paradise", "Florence", "Miami", "Page", "Douglas", "Williams"):
        none, why = home(city=city)
        assert none is None and f"which {city} you mean" in why \
            and "add your state (such as AZ) in your profile (Settings, Your profile)" in why, city
    assert home(city="Paradise", state="NV")[0] == town("Paradise", "NV")


def _miles_from(home: places.Place, location: str) -> float:
    said = places.away(home, location)
    assert said is not None, location
    return said["miles"]


def test_distances_known_by_hand_are_as_they_were():
    """The hand entries' distances don't move with the national file."""
    assert places.miles(town("Phoenix", "AZ"), town("Tucson", "AZ")) == pytest.approx(106, abs=1)
    assert places.miles(town("Chandler", "AZ"), town("Las Vegas", "NV")) == pytest.approx(272, abs=1)


def test_a_town_in_another_state_is_placed():
    phoenix = town("Phoenix", "AZ")
    said = places.away(phoenix, "Denver, CO")
    assert said and said["miles"] == pytest.approx(591, abs=2) and said["sure"]
    assert _miles_from(phoenix, "Albuquerque, NM") == pytest.approx(330, abs=2)
    home, why = places.home(config.Profile({"personal": {"address": {"city": "Albuquerque", "state": "NM"}}}))
    assert home is not None and why == ""
    assert _miles_from(home, "Austin, TX 78701, US") == pytest.approx(614, abs=2)


def test_hand_entries_win():
    phoenix = places.national()[("AZ", "phoenix")]
    assert phoenix.lat == 33.448 and phoenix == town("Phoenix", "AZ")
    paradise = places.national()[("NV", "paradise")]
    assert paradise == town("Paradise", "NV") and paradise.needs_state


def _named(location: str) -> list[str]:
    return [t.label for t in places.read(location)[0]]


def test_a_place_needs_its_state():
    for alone in ("Portland", "Springfield", "Denver", "Paradise"):
        assert _named(alone) == [], alone
    assert _named("Portland, OR") == ["Portland, OR"] and _named("Portland, ME") == ["Portland, ME"]
    oregon, maine = places.read("Portland, OR")[0][0], places.read("Portland, ME")[0][0]
    assert places.miles(oregon, maine) == pytest.approx(2500, abs=150)
    assert _named("Paradise, CA") == ["Paradise, CA"]
    named, sure = places.read("Remote - Denver, CO")
    assert [t.label for t in named] == ["Denver, CO"] and not sure


def test_saint_and_st_are_one_place():
    assert _named("Saint Louis, MO") == _named("St. Louis, MO") == _named("St Louis, MO") != []
    assert _named("Ft. Worth, TX") == ["Fort Worth, TX"]


def test_a_home_it_cant_place_says_so():
    none, why = places.home(config.Profile({"personal": {"address": {"city": "Nowhereton", "state": "KS"}}}))
    assert none is None
    assert why == ("I can't place Nowhereton, KS: distances are off for it. Check your city and state in your "
                   "profile (Settings, Your profile).")
    none, why = places.home(config.Profile({"personal": {"address": {"city": "Denver"}}}))
    assert none is None and "needs your home state to tell which Denver you mean" in why


def test_roads_and_schools_still_arent_towns():
    assert _named("1600 W Denver Ave, Tulsa, OK") == ["Tulsa, OK"]
    assert _named("University of Denver, Denver, CO") == ["Denver, CO"]


def test_lookups_are_quick():
    import time

    # (by this process's own time, not the clock: with 12 workers on CI's 4 cores the clock ran to 1.07 s for the
    # lookups' 1.0, Dec 16, as the answer rules' fuzz did on Windows. What it checks is the work done)
    places._national.cache_clear()
    start = time.process_time()
    assert len(places.national()) > 30000
    assert time.process_time() - start < 1.5
    start = time.process_time()
    for i in range(2000):
        places.read(f"Town{i}, TX" if i % 2 else f"Dallas, TX ({i})")
    assert time.process_time() - start < 1.0


def test_a_lookup_asks_the_disk_which_file_is_in_use_now_and_then_not_each_time(monkeypatch):
    """Each lookup asked the disk two or three things, three times over (which pack, the profile, the file): 2,000
    lookups took 1.5 s on Windows (CI, Dec 3)."""
    from job_apply import config

    asked = []
    real = config.data_stamp
    monkeypatch.setattr(config, "data_stamp", lambda: asked.append(1) or real())
    places.forget()
    for i in range(300):
        places.read(f"Town{i}, TX")
        places.known()
    assert len(asked) <= 3, len(asked)
    places.forget()
    places.read("Dallas, TX")
    assert len(asked) <= 4 and asked  # (forget: the next lookup looks again)


def test_the_us_file_is_whole_and_sane():
    import csv

    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "build_places.py"
    spec = importlib.util.spec_from_file_location("build_places", path)
    assert spec and spec.loader
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    SHA256 = build.SHA256
    lines = places.US_PLACES_FILE.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("#") and "census.gov" in lines[0] and f"sha256 {SHA256}" in lines[0]
    assert lines[1] == "state,name,lat,lon"
    rows = list(csv.DictReader(lines[1:]))
    assert 30000 <= len(rows) <= 34000
    seen = set()
    for row in rows:
        assert row["state"] in autofill.US_STATES and row["state"] != "PR", row
        lon = float(row["lon"])  # (Alaska's western Aleutians are east of the date line: positive)
        assert 18 <= float(row["lat"]) <= 72 and (-180 <= lon <= -65 or 165 <= lon <= 180), row
        key = (row["state"], places._key(row["name"]))
        assert key not in seen, key
        seen.add(key)


def test_the_within_choices_are_the_six_the_page_shows_in_order():
    """The desk's "Within N miles" choices are 5, 10, 15, 25, 50, 100; the page has a button for each, in order."""
    from pathlib import Path

    from job_apply import desk as desk_module
    assert places.WITHIN_MILES == (5, 10, 15, 25, 50, 100)
    html = (Path(desk_module.__file__).parent / "static" / "desk.html").read_text(encoding="utf-8")
    buttons = re.findall(r'<button data-within="(\d*)"[^>]*>([^<]*)</button>', html)
    assert buttons == [("", "Any distance")] + [(str(n), f"{n} miles") for n in places.WITHIN_MILES]

"""Openings of one employer that are the same job (same_job.py): a chain's one job at each of its stores. Made-up
employers only: the repo is public."""

import pytest

from job_apply.same_job import group_openings, title_key


def _row(i, company="Example Stores", title="Customer Service Associate", miles=None, score=70, **more):
    said = None if miles is None else {"miles": miles, "place": f"Town {i}, AZ", "sure": True, "home": False}
    return {"url": f"https://jobs.example.com/{i}", "company": company, "title": title, "miles": said,
            "location": f"{i} Main St, Town {i}, AZ", "fit": {"score": score}, **more}


def test_the_ways_a_store_is_named_in_a_title_share_one_key():
    said = [("Customer Service Associate - Mesa, AZ", "Mesa, AZ"),
            ("Customer Service Associate (Store #1234)", "Mesa, AZ"),
            ("Customer Service Associate | 85201", "Mesa, AZ 85201"),
            ("CUSTOMER SERVICE ASSOCIATE – Mesa, AZ,", "615 W Main St, Mesa, AZ 85201"),
            ("Customer Service Associate, Mesa AZ", "Mesa, Arizona"),
            ("Mesa, AZ - Customer Service Associate", "Mesa, AZ"),
            ("Customer Service Associate - Flagstaff, Arizona", ""),  # (a town with its state, wherever it is)
            ("Customer Service Associate - R-200972", "Mesa, AZ"),
            ("Store #1234 - Customer Service Associate", "Mesa, AZ"),
            ("Customer Service Associate", "Mesa, AZ")]
    assert {title_key(title, "", where) for title, where in said} == {("customer service associate", "")}


@pytest.mark.parametrize("one,other", [
    ("Team Member - Cashier", "Team Member - Cook"),
    ("Team Member - Cashier", "Team Member (Back of House)"),
    ("Store Associate - Cashier", "Store Associate - Stocker"),
    ("Store #1234 - Cashier", "Store #5678 - Stocker"),
    ("Food & Beverage Server", "Food & Beverage Manager"),
    ("Sales & Service Associate", "Sales & Service Manager"),
    ("Deli & Bakery Clerk", "Deli/Bakery Manager"),
    ("Associate: Cashier", "Associate: Night Stocker"),
    ("Manager, Store Operations", "Manager, Loss Prevention"),
    ("Technician, Maintenance", "Technician, Quality"),
    ("Process Engineer - Etch", "Process Engineer - Litho"),
    ("Equipment Technician - CMP", "Equipment Technician - Diffusion"),
    ("Software Engineer (Python)", "Software Engineer (Firmware)"),
    ("Delivery Driver - CDL A", "Delivery Driver - Non CDL"),
    ("Cashier/Stocker", "Cashier"),
    ("Server / Bartender", "Server"),
    ("Dishwasher/Prep Cook", "Dishwasher"),
    ("Stocker - Nights", "Stocker"),
    ("Sales Associate - Holiday", "Sales Associate"),
    ("Associate I", "Associate"),
    ("Assistant Manager I", "Assistant Manager II"),
    ("Cashier Mesa", "Cashier"),  # (no dash, and not this opening's own place: a word of the job, for all it knows)
    ("Server", "Server Assistant"),
])
def test_two_jobs_are_never_one(one, other):
    assert title_key(one, "", "Mesa, AZ") != title_key(other, "", "Mesa, AZ")


def test_a_word_of_the_street_is_not_where_the_opening_is():
    at = "500 Market St, Mesa, AZ 85201"
    assert title_key("Team Member - Market", "", at) != title_key("Team Member", "", at)
    assert title_key("Team Member - Mesa", "", at) == title_key("Team Member", "", at)
    assert title_key("Clerk - Box", "", "P.O. Box 781, St. Michaels, Arizona") != title_key("Clerk")


def test_a_title_with_nothing_to_go_by_has_no_key():
    assert title_key("") == ("", "")
    assert title_key("Part Time")[0] == "" and title_key("(Store #12)")[0] == "" and title_key("Mesa, AZ")[0] == ""


def test_hours_and_season_make_another_job():
    base = title_key("Cashier")
    assert title_key("Cashier - Part Time") != title_key("Cashier - Full Time") != base
    assert title_key("Cashier", "Part time") == title_key("Cashier - Part Time")
    assert title_key("Cashier (Overnight)") != base
    assert title_key("Cashier - Day Shift") != title_key("Cashier - Evening")
    assert title_key("Cashier - Seasonal") != base and title_key("Cashier - Temporary") == title_key("Cashier - Temp")
    assert title_key("Cashier - 2nd Shift") == title_key("Cashier - Second Shift") != title_key("Cashier - 1st Shift")
    assert title_key("Cashier - Weekends") == title_key("Cashier - Weekend") != base
    assert all(title_key(t)[0] == "cashier" for t in ("Cashier - Seasonal", "Cashier (Part Time)"))


def test_one_employer_one_job_is_a_group_nearest_first():
    rows = [_row(1, miles=9.0), _row(2, miles=2.5), _row(3, miles=None), _row(4, title="Stocker", miles=1.0)]
    said = group_openings(rows)
    assert set(said) == {rows[0]["url"], rows[1]["url"], rows[2]["url"]}  # (Stocker is alone: absent)
    assert [said[r["url"]]["place"] for r in rows[:3]] == [1, 0, 2]
    assert {s["of"] for s in said.values()} == {3} and len({s["key"] for s in said.values()}) == 1
    assert {s["nearest"] for s in said.values()} == {rows[1]["url"]}
    assert {s["where"] for s in said.values()} == {"Town 2, AZ"}
    # nearer: only where the nearest is surely nearer (not of itself, nor of one whose place isn't known)
    assert [said[r["url"]]["nearer"] for r in rows[:3]] == [True, False, False]


def test_ties_go_by_score_then_the_lists_order_and_with_no_home_by_those_alone():
    rows = [_row(1, miles=5, score=60), _row(2, miles=5, score=80), _row(3, miles=5, score=80)]
    said = group_openings(rows)
    assert [said[r["url"]]["place"] for r in rows] == [2, 0, 1]
    assert not any(s["nearer"] for s in said.values())  # (as near as each other: none is told of a nearer one)
    none = [_row(1, score=60), _row(2, score=90), _row(3, score=90)]
    said = group_openings(none)
    assert [said[r["url"]]["place"] for r in none] == [2, 0, 1] and {s["where"] for s in said.values()} == {""}
    assert not any(s["nearer"] for s in said.values())


def test_the_nearest_with_no_miles_of_its_own_is_never_before_one_with_miles():
    rows = [_row(1, score=99), _row(2, miles=40, score=10)]
    assert group_openings(rows)[rows[1]["url"]]["place"] == 0


def test_different_employers_never_group_but_one_employers_names_do():
    assert group_openings([_row(1, company="Example Stores"), _row(2, company="Other Stores")]) == {}
    said = group_openings([_row(1, company="Example Stores, Inc."), _row(2, company="The Example Stores")])
    assert len(said) == 2


def test_a_row_alone_without_a_company_or_title_added_or_not_interested_is_never_grouped():
    assert group_openings([_row(1)]) == {}
    assert group_openings([_row(1, company=""), _row(2, company=None)]) == {}
    assert group_openings([_row(1, title=""), _row(2, title="Part Time")]) == {}
    assert group_openings([_row(1), _row(2, added=True)]) == {}
    assert group_openings([_row(1), _row(2, not_interested={"reason": "x", "at": 1})]) == {}


def test_two_openings_at_one_place_are_two_jobs():
    """An employer's two "Process Engineer" openings at one site are different teams' jobs, not one job at two
    stores: neither is in a group, and with a third elsewhere that one is alone."""
    here = dict(company="Example Fab", title="Process Engineer", location="Chandler, AZ")
    rows = [_row(1, **here), _row(2, **here), _row(3, company="Example Fab", title="Process Engineer",
                                                    location="Hillsboro, OR")]
    assert group_openings(rows) == {}
    rows.append(_row(4, company="Example Fab", title="Process Engineer", location="Austin, TX"))
    assert set(group_openings(rows)) == {rows[2]["url"], rows[3]["url"]}
    # no place given: nothing to tell two stores apart by
    assert group_openings([_row(1, location=""), _row(2, location=None)]) == {}


def test_an_employment_type_the_row_does_not_carry_separates_part_time_from_full_time():
    rows = [_row(1), _row(2), _row(3), _row(4)]
    said = group_openings(rows, {rows[0]["url"]: "Part time", rows[1]["url"]: "Part time",
                                 rows[2]["url"]: "Full time", rows[3]["url"]: "Full time"})
    assert set(said) == {r["url"] for r in rows}
    assert said[rows[0]["url"]]["key"] == said[rows[1]["url"]]["key"] != said[rows[2]["url"]]["key"]
    assert said[rows[2]["url"]]["key"] == said[rows[3]["url"]]["key"] and said[rows[2]["url"]]["of"] == 2

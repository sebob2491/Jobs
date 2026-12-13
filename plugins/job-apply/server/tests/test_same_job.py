"""Openings of one employer that are the same job (same_job.py): a chain's one job at each of its stores. Made-up
employers only: the repo is public."""

from datetime import date, timedelta, timezone

import pytest

from job_apply.same_job import group_openings, sent_by_job, title_key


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


def _sent(applied_at, title="Customer Service Associate", company="Example Stores", status="applied", **more):
    return {"url": "https://jobs.example.com/90", "company": company, "title": title, "location": "Town 7, AZ",
            "employment_type": "", "status": status, "applied_at": applied_at, **more}


MST = timezone(timedelta(hours=-7))  # (Arizona: no daylight time)


def test_a_job_sent_today_marks_its_group_and_one_sent_earlier_counts_but_is_not_today():
    rows = [_row(1, miles=2.0), _row(2, miles=5.0)]
    today = date(2026, 12, 13)
    said = group_openings(rows, sent=[_sent("2026-12-13T09:00:00+00:00")], today=today, tz=MST)
    assert {s["sent_today"] for s in said.values()} == {True} and {s["sent"] for s in said.values()} == {1}
    said = group_openings(rows, sent=[_sent("2026-12-12T09:00:00+00:00")], today=today, tz=MST)
    assert {s["sent_today"] for s in said.values()} == {False} and {s["sent"] for s in said.values()} == {1}
    said = group_openings(rows, today=today, tz=MST)
    assert {s["sent_today"] for s in said.values()} == {False} and {s["sent"] for s in said.values()} == {0}


def test_the_day_is_the_local_one_not_utc():
    rows = [_row(1), _row(2)]
    # 22:30 on the 12th in Arizona is 05:30 on the 13th in UTC: sent on the 12th
    late = _sent("2026-12-13T05:30:00+00:00")
    def on(job, day):
        return {s["sent_today"] for s in group_openings(rows, sent=[job], today=day, tz=MST).values()}

    assert on(late, date(2026, 12, 12)) == {True}
    assert on(late, date(2026, 12, 13)) == {False}
    # a time with no offset is the tracker's own UTC
    bare = _sent("2026-12-13T05:30:00")
    assert on(bare, date(2026, 12, 12)) == {True}


def test_a_sent_job_no_longer_listed_counts_and_so_do_all_the_sent_ones():
    rows = [_row(1), _row(2)]
    sent = [_sent("2026-12-10T18:00:00+00:00", location="Town 9, AZ"), _sent("2026-12-11T18:00:00+00:00"),
            _sent("2026-12-13T18:00:00+00:00", status="interviewing")]
    said = group_openings(rows, sent=sent, today=date(2026, 12, 13), tz=MST)
    assert {(s["sent"], s["sent_today"]) for s in said.values()} == {(3, True)}


def test_a_sent_job_of_another_job_or_never_sent_does_not_count():
    rows = [_row(1), _row(2)]
    day = "2026-12-13T18:00:00+00:00"
    others = [_sent(day, title="Customer Service Associate II"), _sent(day, title="Customer Service Associate",
                                                                      employment_type="Part time"),
              _sent(day, company="Example Other"), _sent(day, status="saved"), _sent(day, status="ready_to_submit"),
              _sent(""), _sent("not a time"), _sent(day, title=""), _sent(day, company="")]
    said = group_openings(rows, sent=others, today=date(2026, 12, 13), tz=MST)
    assert {(s["sent"], s["sent_today"]) for s in said.values()} == {(0, False)}


def test_a_sent_job_with_its_place_in_the_title_has_the_groups_key():
    rows = [_row(1), _row(2)]
    sent = [_sent("2026-12-13T18:00:00+00:00", title="Customer Service Associate - Town 7, AZ")]
    said = group_openings(rows, sent=sent, today=date(2026, 12, 13), tz=MST)
    assert {s["sent"] for s in said.values()} == {1}


def test_a_time_at_the_calendars_edge_is_left_out_and_never_raises():
    rows = [_row(1), _row(2)]
    for edge in ("9999-12-31T23:00:00-05:00", "0001-01-01T00:30:00+05:00"):
        said = group_openings(rows, sent=[_sent(edge)], today=date(2026, 12, 13), tz=MST)
        assert {(s["sent"], s["sent_today"]) for s in said.values()} == {(0, False)}, edge
    # (and with this computer's own zone)
    assert sent_by_job([_sent("9999-12-31T23:00:00-05:00"), _sent("0001-01-01T00:30:00+05:00")],
                       date(2026, 12, 13)) == {}


def test_only_a_sent_status_counts_never_skipped_saved_or_ready():
    day = "2026-12-13T18:00:00+00:00"
    for status in ("skipped", "saved", "ready_to_submit", "in_progress"):
        assert sent_by_job([_sent(day, status=status)], date(2026, 12, 13), MST) == {}, status
    for status in ("applied", "interviewing", "offer", "rejected", "withdrawn"):
        assert len(sent_by_job([_sent(day, status=status)], date(2026, 12, 13), MST)) == 1, status


def _alone(**more):
    return _row(1, **more)


def test_a_row_alone_is_marked_when_the_job_was_sent_for_another_place():
    today, day = date(2026, 12, 13), "2026-12-13T18:00:00+00:00"
    row = _alone()
    other = _sent(day, url="https://jobs.example.com/77", location="Town 7, AZ")
    said = group_openings([row], sent=[other], today=today, tz=MST)[row["url"]]
    assert said == {"key": said["key"], "place": 0, "of": 1, "nearest": row["url"], "where": "", "nearer": False,
                    "sent": 1, "sent_today": True}
    earlier = _sent("2026-12-10T18:00:00+00:00", url="https://jobs.example.com/77")
    said = group_openings([row], sent=[earlier], today=today, tz=MST)[row["url"]]
    assert (said["sent"], said["sent_today"]) == (1, False)
    # (a sent job whose place isn't known counts too)
    nowhere = _sent(day, url="https://jobs.example.com/78", location="")
    assert group_openings([row], sent=[nowhere], today=today, tz=MST)[row["url"]]["sent_today"] is True


def test_a_row_alone_is_never_marked_by_its_own_send_a_job_at_its_place_or_with_no_place_of_its_own():
    today, day = date(2026, 12, 13), "2026-12-13T18:00:00+00:00"
    row = _alone()
    own = _sent(day, url=row["url"], location="1 Main St, Town 1, AZ")
    at_place = _sent(day, url="https://jobs.example.com/77", location="1 Main St, Town 1, AZ")
    assert group_openings([row], sent=[own, at_place], today=today, tz=MST) == {}
    # no location words: never marked; added or not interested: never marked
    gone = _sent(day, url="https://jobs.example.com/77")
    for odd in ({"location": ""}, {"added": True}, {"not_interested": {"reason": "x"}}):
        assert group_openings([{**row, **odd}], sent=[gone], today=today, tz=MST) == {}, odd
    assert group_openings([row], sent=[_sent(day, company="Example Other", url="https://jobs.example.com/77")],
                          today=today, tz=MST) == {}


def test_two_openings_at_one_address_are_marked_by_a_send_elsewhere_and_not_by_one_there():
    today, day = date(2026, 12, 13), "2026-12-13T18:00:00+00:00"
    a, b = _row(1, location="5 Main St, Mesa, AZ"), _row(2, location="5 Main St, Mesa, AZ")
    sent = _sent(day, url="https://jobs.example.com/77", location="9 Oak Ave, Tempe, AZ")
    said = group_openings([a, b], sent=[sent], today=today, tz=MST)
    assert {s["sent_today"] for s in said.values()} == {True} and len(said) == 2
    there = _sent(day, url="https://jobs.example.com/78", location="5 Main St, Mesa, AZ")
    assert group_openings([a, b], sent=[there], today=today, tz=MST) == {}


def test_the_nearest_a_group_names_is_the_nearest_that_was_not_sent():
    rows = [_row(1, miles=1.0, status="applied"), _row(2, miles=4.0), _row(3, miles=9.0)]
    said = group_openings(rows)
    assert [said[r["url"]]["place"] for r in rows] == [0, 1, 2]  # (the order stays)
    assert {s["nearest"] for s in said.values()} == {rows[1]["url"]}
    assert {s["where"] for s in said.values()} == {"Town 2, AZ"}
    assert [said[r["url"]]["nearer"] for r in rows] == [False, False, True]
    # all of them sent: the plain nearest
    every = [{**r, "status": "applied"} for r in rows]
    assert {s["nearest"] for s in group_openings(every).values()} == {rows[0]["url"]}


def test_two_openings_at_one_place_are_never_one_job_with_the_group_whatever_was_sent():
    """The second review of step B: two openings at one address (two jobs, by step A's rule) each took the group's
    key once the job had been sent anywhere, so the page counted them, and the group, as one job: one tick among
    them all, and "You already have this job at another place" on two cards at one place. A row marked alone has a
    key of its own."""
    rows = [_row(1, miles=2.0), _row(2, miles=5.0), _row(3, location="9 Elm St, Town 9, AZ"),
            _row(4, location="9 Elm St, Town 9, AZ")]
    sent = [_sent("2026-12-10T18:00:00+00:00")]
    said = group_openings(rows, sent=sent, today=date(2026, 12, 13), tz=MST)
    keys = [said[r["url"]]["key"] for r in rows]
    assert keys[0] == keys[1] and len({keys[1], keys[2], keys[3]}) == 3, keys
    assert [said[r["url"]]["of"] for r in rows] == [2, 2, 1, 1]

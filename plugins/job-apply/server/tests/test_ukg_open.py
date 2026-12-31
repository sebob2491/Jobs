"""UKG Pro's first step, where a job the site read from the resume stands open in numbered boxes: the end date it gave
a job still held is taken off and the profile's title put in, and its bare "Month" beside "From year" is read as the
start. Made-up pages and people only."""

import asyncio
from urllib.parse import urlencode

import pytest
import yaml
from conftest import browser_available, fixture_url, run
from test_review_check import MONTHS, codes, looks, prof, rows

from job_apply.browser_hands import Hands
from job_apply.pipeline import Applier, Run

browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
HELD = [{"title": "Equipment Technician", "company": "Example Fab", "start": "2021-03", "end": "present"},
        {"title": "Equipment Technician", "company": "Beta Works", "start": "2018-06", "end": "2021-02"}]
URL = "https://recruiting2.ultipro.com/EXA1000/JobBoard/0/OpportunityApply"


def end_the_open_job(srv, job_apply_home, query=None, work=HELD, url=URL, **held):
    """The desk's look at the first step, then what the boxes show."""
    profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
    (job_apply_home / "profile.yaml").write_text(yaml.safe_dump({**profile, "work_history": work}), encoding="utf-8")
    run(srv.open_application(url=fixture_url("site/ukg-open.html") + ("?" + urlencode(query) if query else "")))
    data = run(srv.inspect_form(include_dropdown_options=False))
    applier = Applier(srv)
    r = Run(1, "Field Service Technician", "Example Fab")
    for name, value in held.items():
        setattr(r, name, value(data) if callable(value) else value)
    changed = run(applier._end_open_jobs(r, {**data, "url": url}))
    after = {f["label"].strip(" *"): f["value"]
             for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    return changed, after, r


@browser
def test_the_end_date_comes_off_a_job_still_held_and_its_title_is_the_profiles(srv, job_apply_home):
    changed, after, r = end_the_open_job(srv, job_apply_home)
    assert changed and (after["To month"], after["To year"]) == ("", ""), after
    assert after["Job Title"] == "Equipment Technician" and after["Month"] == "Mar", after
    assert any("took the end date off" in line for line in r.log), r.log


@browser
@pytest.mark.parametrize("how", [
    {"query": {"title": "Shift Lead, Example Fab"}},             # another title than the profile's: maybe typed
    {"query": {"company": "Gamma Labs"}},                        # not an employer of the profile's
    {"query": {"company": "Beta Works"}},                        # an employer's job that ended
    {"query": {"tomonth": "2", "toyear": "2025"}},               # an end the site's reading never puts there
    {"work": [{**HELD[0], "start": "2019-01"}]},                 # another start than the box shows
    {"hands_on": True}, {"in_their_hands": True}, {"draft": True}, {"begun_before": True}, {"cards_by_hand": True},
    {"once": lambda data: {"work experience 1 job title": "x"}},
    {"url": "https://jobs.example.com/apply"},                   # not UKG
], ids=lambda how: "-".join(how) + str(list(how.values())[0])[:30] if "once" not in how else "once")
def test_the_open_job_is_left_as_it_is_where_it_may_not_be_that_job_or_may_be_the_persons(srv, job_apply_home, how):
    changed, after, _ = end_the_open_job(srv, job_apply_home, **how)
    assert not changed and after["To year"], after
    assert after["Job Title"].startswith(("Equipment Technician, Example Fab", "Shift Lead")), after


def block(*extra, month="Mar", year="2021", sublabel="From year", work="Work Experience 1"):
    at = {"section": work}
    return rows(("Job Title*", "Technician", at), ("Company / Organization*", "Acme Devices", at),
                ("Month*", month, {**MONTHS, **at}), ("Year (YYYY)*", year, {"sublabel": sublabel, **at}),
                *extra)


def test_a_bare_month_before_a_year_that_says_from_is_the_start():
    assert looks(*block()) == []
    [look] = looks(*block(month="Apr"))
    assert (look.code, look.shows) == ("other_answer", "Apr")
    [look] = looks(*block(year="2019"))
    assert (look.code, look.shows, look.yours) == ("other_answer", "2019", "2021")


def test_what_stays_held_in_a_numbered_block():
    at = {"section": "Work Experience 1"}
    # (a pair with no "From")
    assert codes(*block(sublabel="")) == ["no_source", "no_source"]
    assert codes(*block(sublabel="To year")) == ["no_source", "no_source"]
    # (a bare pair beside a labelled one is never taken for the start)
    labelled = rows(("Job Title*", "Technician", at), ("Company*", "Acme Devices", at),
                    ("From month*", "Mar", {**MONTHS, **at}), ("From year*", "2021", at),
                    ("Month*", "Mar", {**MONTHS, **at}), ("Year*", "2021", at))
    assert codes(*labelled) == ["no_source", "no_source"]
    # (a month the site shows where the profile gives only the year)
    only_year = prof(work_history=[{"title": "Technician", "company": "Acme Devices", "start": "2021",
                                    "end": "present"}])
    assert codes(*block(), prof=only_year) == ["no_source"]
    # (no first-pair guess in a school's block)
    school = {"section": "Education 1"}
    assert codes(*rows(("School Name*", "Mesa Community College", school), ("Year*", "2016", school))) == ["no_source"]


@pytest.mark.parametrize("ends, held", [(("", ""), True), (("May", "2023"), False), (("May", ""), False)])
def test_an_ended_job_with_no_end_shown_is_held(ends, held):
    """The review of 0.4.93: it would have gone in as a job still held."""
    at = {"section": "Work Experience 1"}
    who = prof(work_history=[{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "2023-05"}])
    to = (("To month", ends[0], {**MONTHS, **at}), ("To year", ends[1], at))
    assert ("no_source" in codes(*block(*to), prof=who)) is held
    # (a job still held has none to show)
    assert codes(*block(("To month", "", {**MONTHS, **at}), ("To year", "", at))) == []


async def _heard(srv, r, data, act):
    """The desk hears the tab, `act` is done in it, then the desk's look at the open job."""
    page = await srv.browser.page()
    applier = Applier(srv)
    hands = applier._hears[r.job_id] = Hands(page)
    await hands.listen()
    if act:
        await page.click("#ty")
        await page.keyboard.press("Control+A")
        await page.keyboard.type(act)
        await asyncio.sleep(0.3)
    changed = await applier._end_open_jobs(r, data)
    applier._put_all(r)
    await asyncio.sleep(0.3)
    await applier._desk_done(r, data)
    return changed, await page.input_value("#ty"), list(hands.acts)


@browser
@pytest.mark.parametrize("typed, hears", [("2024", True), ("2024", False), ("", True)])
def test_the_person_typing_in_the_open_job_keeps_it_and_the_desks_own_key_is_not_theirs(srv, job_apply_home, typed,
                                                                                        hears, monkeypatch):
    """The review of 0.4.93: what they typed since the desk's last look was emptied; and the key that empties the year
    was heard as theirs, so the step waited for them."""
    profile = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
    (job_apply_home / "profile.yaml").write_text(yaml.safe_dump({**profile, "work_history": HELD}), encoding="utf-8")
    run(srv.open_application(url=fixture_url("site/ukg-open.html")))
    data = run(srv.inspect_form(include_dropdown_options=False))
    r = Run(1, "Field Service Technician", "Example Fab")
    if not hears:  # (a job the desk doesn't listen in: the boxes themselves say it)
        monkeypatch.setattr(Hands, "_heard", lambda self, event: None)
    changed, year, acts = run(_heard(srv, r, {**data, "url": URL}, typed))
    assert (changed, year) == ((False, "2024") if typed else (True, "")), r.log
    if not typed:
        assert acts == []

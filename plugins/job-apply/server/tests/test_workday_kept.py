"""A Workday application the site kept from before and reopened by itself: its jobs' dates are checked against the
profile like a saved draft's. Made-up values."""

import asyncio

import pytest
from conftest import browser_available, fixture_url, run

from job_apply.browser_hands import Hands
from job_apply.pipeline import Applier, Run

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
URL = "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/x/apply"


def looked(srv, query="", url=URL, **held):
    job = srv.add_job(url=fixture_url("site/workday-kept.html") + query, title="Equipment Technician",
                      company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    applier = Applier(srv)
    r = Run(job["id"], "Equipment Technician", "Example Fab")
    for name, value in held.items():
        setattr(r, name, value)
    data = run(srv.inspect_form(include_dropdown_options=False))
    run(applier._autofill(r, {**data, "url": url}))
    after = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    return r, [f["value"] for f in after if f.get("sublabel") in ("Month", "Year")]


@pytest.mark.parametrize("held", [{}, {"hands_on": True}, {"in_their_hands": True}])
def test_a_kept_jobs_dates_are_put_right_unless_the_person_may_have_typed_there(srv, held):
    r, dates = looked(srv, **held)
    if not held:
        assert r.draft and r.kept_answers and r.draft_changed and dates == ["03", "2021"], (dates, r.log)
    else:
        # (theirs maybe: left, and the look over the page holds them; never held for good by a Resume alone)
        assert not r.draft and not r.kept_unchecked and dates == ["12", "2026"], (dates, r.log)


def test_a_new_applicants_page_is_no_draft_and_neither_is_one_the_desk_filled_since(srv):
    r, _ = looked(srv, "?empty")
    assert not r.draft and r.kept_looked, r.log
    # (the block the desk then adds and fills is its own, never "kept from before")
    r, dates = looked(srv, kept_looked=True)
    assert not r.draft and dates == ["12", "2026"], r.log


def test_elsewhere_than_workday_nothing_changes(srv):
    r, dates = looked(srv, url="https://jobs.example.com/apply")
    assert not r.draft and dates == ["12", "2026"], r.log


async def _kept(srv, job, act, pick="", hears=False):
    """The desk's look at the kept page, `act` done in it after what the desk read; `pick` first, on a page before it
    (and seen again after). The page's year and the pick, as they end."""
    page = await srv.browser.page()
    applier, r = Applier(srv), Run(job, "Equipment Technician", "Example Fab")
    if hears:
        hands = applier._hears[r.job_id] = Hands(page)
        await hands.listen()

    async def look():
        data = await srv.inspect_form(include_dropdown_options=True)
        return {**data, "url": URL}
    kept = await page.content()
    if pick:
        for value in ("", pick):
            await page.set_content(QUESTIONS)
            await page.select_option("#q", value)
            await applier._autofill(r, await look())
        await page.set_content(kept)
    data = await look()
    if act:
        await act(page)
        await asyncio.sleep(0.2)
    if hears:
        data = await look()
    await applier._autofill(r, data)
    year = await page.input_value('[aria-label="Year"]')
    if pick:
        await page.set_content(QUESTIONS)
        await page.select_option("#q", pick)
        await applier._autofill(r, await look())
        return r, year, await page.input_value("#q")
    return r, year, ""


QUESTIONS = """<h2>Application Questions</h2>
<label for="q">Will you now or in the future require sponsorship?*</label>
<select id="q" required><option value="">Select One</option><option>Yes</option><option>No</option></select>
<button type="button">Save and Continue</button>"""


def _opened(srv):
    job = srv.add_job(url=fixture_url("site/workday-kept.html"), title="Equipment Technician",
                      company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    return job["id"]


def test_an_answer_that_is_no_job_or_school_is_never_changed_there(srv):
    """The reviews of 0.4.93: a pick of the person's on a page before My Experience, or on it, was set to the
    profile's once the job was taken for a kept draft."""
    job = _opened(srv)
    r, year, picked = run(_kept(srv, job, None, pick="Yes"))
    assert r.draft and year == "2021" and picked == "Yes", r.log


@pytest.mark.parametrize("hears", [False, True])
def test_what_changed_in_the_page_since_the_look_is_left(srv, hears):
    """(whether the desk hears the tab or not: only a job "Submit for me" may send is listened to)"""
    job = _opened(srv)

    async def types(page):
        await page.click('[aria-label="Year"]')
        await page.keyboard.type("2019")
    r, year, _ = run(_kept(srv, job, types, hears=hears))
    assert year == "2019", r.log


def test_a_press_in_that_page_leaves_its_jobs_as_they_are(srv):
    """A list the person picked in says only that there was a press, never where: none of the page is changed."""
    job = _opened(srv)

    async def presses(page):
        await page.evaluate("""() => document.querySelector("#block").insertAdjacentHTML("beforeend",
          '<label for="kind">Job type</label><select id="kind"><option></option><option>Yes</option></select>')""")
        await page.focus("#kind")
        await page.keyboard.press("y")
    r, year, _ = run(_kept(srv, job, presses, hears=True))
    assert year == "2026" and not r.draft, r.log


@pytest.mark.parametrize("changes", [
    "() => { const h = document.createElement('h3'); h.textContent = 'Websites'; document.body.append(h); }",
    "() => { document.querySelector('h2').textContent = 'Review'; }"])
@pytest.mark.parametrize("hears", [False, True])
def test_what_the_site_kept_is_put_right_once_a_job(srv, changes, hears):
    """The third review of 0.4.93: a heading more on the page, and the year the person had typed since was replaced."""
    job = _opened(srv)
    r, year, _ = run(_kept(srv, job, None, hears=hears))
    assert year == "2021" and r.draft, r.log

    async def go():
        page = await srv.browser.page()
        await page.evaluate(changes)
        await page.click('[aria-label="Year"]')
        await page.keyboard.type("2019")
        data = await srv.inspect_form(include_dropdown_options=False)
        await Applier(srv)._autofill(r, {**data, "url": URL})
        return await page.input_value('[aria-label="Year"]')
    assert run(go()) == "2019", r.log


def test_a_block_drawn_again_since_the_look_is_left(srv):
    job = _opened(srv)

    async def redrawn(page):
        await page.evaluate("() => { const b = document.getElementById('block'); "
                            "b.outerHTML = b.outerHTML.replace(/ data-ja[\\w-]*=\"[^\"]*\"/g, ''); }")
        await page.fill('[aria-label="Year"]', "2019")
    r, year, _ = run(_kept(srv, job, redrawn))
    assert year == "2019", r.log

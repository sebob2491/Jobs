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


def test_what_the_person_types_there_stays_theirs(srv):
    """The review of 0.4.93: the profile's year was put back over the one just typed."""
    job = srv.add_job(url=fixture_url("site/workday-kept.html"), title="Equipment Technician",
                      company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    applier, r = Applier(srv), Run(job["id"], "Equipment Technician", "Example Fab")

    async def go():
        page = await srv.browser.page()
        hands = applier._hears[r.job_id] = Hands(page)
        await hands.listen()
        await page.click('[aria-label="Year"]')
        await page.keyboard.type("2019")
        await asyncio.sleep(0.3)
        data = await srv.inspect_form(include_dropdown_options=False)
        await applier._autofill(r, {**data, "url": URL})
        return [await page.input_value(f'[aria-label="{part}"]') for part in ("Month", "Year")]

    assert run(go()) == ["03", "2019"], r.log


def test_a_page_looked_at_before_is_never_taken_as_kept_from_before(srv):
    """The review of 0.4.93: a pick of the person's on a page before My Experience was set to the profile's on the
    desk's next look at it."""
    job = srv.add_job(url=fixture_url("site/workday-kept.html") + "?empty", title="Equipment Technician",
                      company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    applier, r = Applier(srv), Run(job["id"], "Equipment Technician", "Example Fab")

    async def go():
        page = await srv.browser.page()
        await page.evaluate("""() => { document.body.innerHTML = `<h2>Application Questions</h2>
          <label for="q">Will you now or in the future require sponsorship?*</label>
          <select id="q" required><option value="">Select One</option><option>Yes</option><option>No</option></select>
          <button type="button">Save and Continue</button>`; }""")
        for pick in ("", "Yes"):
            if pick:
                await page.select_option("#q", pick)
            data = await srv.inspect_form(include_dropdown_options=True)
            await applier._autofill(r, {**data, "url": URL})
        return await page.input_value("#q")

    assert run(go()) == "Yes" and not r.draft, r.log

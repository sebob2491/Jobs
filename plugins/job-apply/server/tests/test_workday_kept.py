"""A Workday application the site kept from before and reopened by itself: its jobs' dates are checked against the
profile like a saved draft's. Made-up values."""

import pytest
from conftest import browser_available, fixture_url, run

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

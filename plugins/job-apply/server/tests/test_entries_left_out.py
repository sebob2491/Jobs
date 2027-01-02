"""A step that offers the person's jobs and schools by Add buttons alone ("Add Experience", "Add Education": Oracle's
profile step, with no box on it) was pressed past with none added, and the application called ready with nothing said of
it. What isn't on the form is said on the card, and holds what the desk would send by itself."""

import json

import pytest
import yaml

from conftest import fixture_url, run
from test_look_over import look_over_run, press_submit, quick  # noqa: F401 (a fixture)

from job_apply.pipeline import Run

pytestmark = pytest.mark.usefixtures("quick")
PAGE = "site/oracle-profile-step.html"
LEFT = ("your 2 jobs and your school aren't on this form: add them on its step with Experience and Education, or send "
        "it without them")


def profile(home, **over):
    path = home / "profile.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.update(over)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_a_step_gone_past_without_the_persons_jobs_and_school_is_said_and_holds_the_send(srv):
    first, r, sent = look_over_run(srv, "", page=PAGE)
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert first["look_at"] == [LEFT], first
    assert "your 2 jobs and your school aren't on this form" in first["reason"], first


def test_only_the_kind_the_profile_has_is_said(srv, job_apply_home):
    profile(job_apply_home, education_history=[], work_history=[{"title": "Cook", "company": "Example Diner"}])
    first, r, _ = look_over_run(srv, "", page=PAGE)
    assert first["look_at"] == ["your job isn't on this form: add it on its step with Experience, or send it without "
                                "it"], (first, r.log)
    assert first["code"] == "not_ready", first


def test_a_school_alone_left_off_is_said_and_left_for_the_persons_submit(srv, job_apply_home):
    profile(job_apply_home, work_history=[])
    first, r, sent = look_over_run(srv, "", page=PAGE, then=press_submit)
    assert (first["status"], first["sent"]) == ("ready", 0), (first, r.log)
    assert "to look at before it's sent: entries left out" in r.log, r.log
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)  # (without it, on the person's own press)


@pytest.mark.parametrize("query", ["kept", "late", "other"])
def test_entries_shown_and_other_things_adds_hold_nothing(srv, query):
    """Entries the site read from the resume, at once or a moment after the step; and a volunteer's Add and a job
    alert's."""
    first, r, sent = look_over_run(srv, query, page=PAGE)
    assert (first["status"], first["look_at"], sent) == ("submitted", [], 1), (first, r.log)


def test_nothing_is_said_where_the_profile_has_no_jobs_or_schools(srv, job_apply_home):
    profile(job_apply_home, education_history=[], work_history=[])
    first, r, sent = look_over_run(srv, "", page=PAGE)
    assert (first["status"], first["look_at"], sent) == ("submitted", [], 1), (first, r.log)


def test_what_the_person_added_since_is_said_no_more(srv):
    """They go back to the step, add an entry of each, and press Carry on there."""
    async def added(applier, r):
        await r.page.evaluate("""() => { store('items', {education: [{t: 'Arizona State University', s: ''}],
            experience: [{t: 'Equipment Technician', s: 'Intel'}]}); go(2); }""")
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "", page=PAGE, then=added)
    assert first["look_at"] == [LEFT], first
    assert (r.look_at, r.status) == ([], "submitted") or (r.look_at, r.status) == ([], "ready"), (r.reason, r.log)


@pytest.mark.parametrize("body, kinds", [
    ("<h2>Experience</h2><button>Add</button>", {"work": False}),
    ("<h2>Experience</h2><h3>Helper</h3><p>Jan 2019 - Mar 2020</p><button>Edit</button><button>Add Experience</button>"
     "<h2>Education</h2><button>Add Education</button>", {"work": True, "education": False}),
    ("<h2>Education</h2><label>School<input></label><button>Add another</button>", {"education": True}),
    ("<h2>Skills</h2><button>Add</button><h2>References</h2><button>Add Employer</button>", {}),
    ("<h2>About this job</h2><p>Add experience to your resume here.</p><a href='#'>Add job to favorites</a>", {}),
])
def test_the_sections_a_page_offers(srv, body, kinds):
    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/look-over.html"))
        await page.set_content(body)
        return await srv.browser.entry_sections()

    found = run(go())
    assert {s["kind"]: s["filled"] for s in found} == kinds, found


def test_the_pages_state_can_always_be_written_from_a_job():
    """The jobs and schools tried were kept as sets on a job, and sent with the page's state: no page could load."""
    json.dumps(Run(1, "Courtesy Clerk", "Example Foods").public())

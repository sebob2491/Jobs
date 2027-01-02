"""The profile's jobs and schools put in on Oracle's profile step (pipeline_entries.py), one at a time through the form
each Add opens. That form is a guess (tests/fixtures/site/oracle-profile-step.html): whatever isn't as guessed is left
to the person, and nothing goes unsaid."""

import json

import pytest

from conftest import run
from test_entries_left_out import profile
from test_look_over import quick  # noqa: F401 (a fixture)
from test_pipeline import until, state
from test_site_walks import ORACLE, ORACLE_JOB, fake_ats  # noqa: F401 (a fixture)

from job_apply import pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.usefixtures("quick")
PAGES = [(r"/.*/apply/section/\d", "oracle-profile-step.html")]


def walk(srv, ats, opts="", then=(), origin=ORACLE, place=ORACLE_JOB, sends=True):
    """The application opened at its first step, then what the person does at each stop. Each stop's status, reason and
    look_at, what the site holds, what was pressed in it, and the run."""
    job = srv.add_job(url=f"{origin}{place}/apply/section/1", title="Produce Clerk",
                      company="Example Grocer")["job"]
    applier = Applier(srv)
    applier.auto_submit = sends

    async def go():
        await ats.serve(srv, origin, PAGES)
        await srv.browser._ctx.add_init_script(
            f"if (!sessionStorage.getItem('opts')) sessionStorage.setItem('opts', {json.dumps(opts)})")
        applier.start()
        stops = []
        try:
            r = applier.enqueue(job["id"], submit=sends)
            for act in (*then, None):
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
                stops.append((r.status, r.reason, list(r.look_at)))
                if act is not None:
                    await r.page.evaluate(act)
                    applier.resume(r.job_id)
            kept = await r.page.evaluate("() => [sessionStorage.getItem('items'), sessionStorage.getItem('presses')]")
            return stops, *(json.loads(k or "{}") for k in kept), r
        finally:
            await applier.stop()

    return run(go())


JOBS = [{"t": "Equipment Technician", "s": "Intel", "d": "March 2021 - Present"},
        {"t": "Maintenance Technician", "s": "Example Fab Services", "d": "June 2018 - February 2021"}]


def test_each_job_and_school_goes_in_once_and_the_application_goes(srv, fake_ats, job_apply_home):  # noqa: F811
    profile(job_apply_home, education_history=[
        {"school": "Arizona State University", "degree": "Bachelor's Degree", "major": "Botany", "start": "2016-08",
         "end": "2020-05"}])
    stops, items, presses, r = walk(srv, fake_ats)
    assert items == {"experience": JOBS, "education": [
        {"t": "Arizona State University", "s": "Bachelor's Degree, Botany", "d": "August 2016 - May 2020"}]}, stops
    assert presses == {"experience": 2, "education": 1, "save": 3}, presses  # (a license's and a skill's Add: never)
    assert [(s, look) for s, _, look in stops] == [("submitted", [])], (stops, r.log)
    assert "added 2 jobs from your profile on this step" in r.log, r.log
    assert "entries_tried" not in json.dumps(r.public())  # (the page's own state of the job: written, and without it)


def test_going_through_the_step_again_adds_nothing_twice(srv, fake_ats, job_apply_home):  # noqa: F811
    profile(job_apply_home, education_history=[])
    stops, items, presses, r = walk(srv, fake_ats, "needs", then=[
        "() => { $('boss').value = 'Pat Example'; $('save').click(); }"] * 2 + ["() => go(2)"], sends=False)
    assert items["experience"] == JOBS and presses == {"experience": 2, "save": 2}, (presses, stops, r.log)
    assert stops[-1][2] == [], stops


@pytest.mark.parametrize("opts, why", [
    ("needs", "“Supervisor Name” needs an answer the desk couldn't put in"),
    ("refuses", "the site didn't save it (it says “This entry could not be saved.”)"),
    ("nosave", "it's filled in, and the desk can't tell which button saves it"),
    ("strange", "its Add button opened something the desk doesn't know"),
    ("silent", "the desk saved it, and can't see it in the list there"),
])
def test_a_form_that_isnt_as_expected_is_the_persons_with_its_job_named(srv, fake_ats, job_apply_home,  # noqa: F811
                                                                        opts, why):
    profile(job_apply_home, education_history=[], work_history=[
        {"title": "Cook", "company": "Example Diner", "start": "2019-01", "end": "2020-02"}])
    cancel = "() => { document.querySelector('[role=dialog]')?.remove(); document.getElementById('cancel')?.click(); }"
    stops, items, presses, r = walk(srv, fake_ats, opts, then=[cancel])
    assert stops[0][0] == "needs_you" and "your job Cook at Example Diner" in stops[0][1] and why in stops[0][1], stops
    assert presses["experience"] == 1 and presses.get("save", 0) <= 1 and items["experience"] == [], (presses, items)
    # (cancelled by the person: never added again, said on the card, and not sent by itself)
    assert stops[1][0] == "ready" and stops[1][2] == [
        "your job isn't on this form: add it on its step with Experience, or send it without it"], (stops, r.log)


def test_a_degree_its_list_lacks_is_never_left_out_in_silence(srv, fake_ats, job_apply_home):  # noqa: F811
    profile(job_apply_home, work_history=[], education_history=[
        {"school": "Example Trade School", "degree": "Some college (no degree)"}])
    stops, items, presses, _ = walk(srv, fake_ats)
    assert stops[0][0] == "needs_you" and "your school Example Trade School" in stops[0][1], stops
    assert "“Degree” needs an answer" in stops[0][1] and items["education"] == [] and "save" not in presses, stops


def test_one_of_two_jobs_cancelled_is_the_one_said(srv, fake_ats, job_apply_home):  # noqa: F811
    profile(job_apply_home, education_history=[], work_history=[
        {"title": "Cook", "company": "Example Diner", "start": "2019-01", "end": "2020-02"},
        {"title": "Baker", "company": "Old Mill Bakery", "start": "2018", "end": "2018-12"}])
    stops, items, _, r = walk(srv, fake_ats, then=["() => $('cancel').click()"])
    assert "your job Baker at Old Mill Bakery" in stops[0][1] and "“Start Date Month”" in stops[0][1], stops
    assert [i["t"] for i in items["experience"]] == ["Cook"], items
    assert stops[1][0] == "ready" and stops[1][2] == [
        "1 of your 2 jobs isn't on this form: add it on its step with Experience, or send it without it"], stops


@pytest.mark.parametrize("opts", ["kept", "late"])
def test_entries_already_there_are_left_as_they_are(srv, fake_ats, opts):  # noqa: F811
    stops, _, presses, r = walk(srv, fake_ats, opts)
    assert presses == {} and [(s, look) for s, _, look in stops] == [("submitted", [])], (stops, presses, r.log)


def test_no_add_is_pressed_on_another_sites_page_of_that_shape(srv, fake_ats):  # noqa: F811
    stops, _, presses, r = walk(srv, fake_ats, origin="https://careers.example.com", place="/jobs/7")
    assert presses == {} and stops[0][0] == "ready" and len(stops[0][2]) == 1, (stops, r.log)


@pytest.mark.parametrize("url, is_one", [
    (ORACLE + ORACLE_JOB + "/apply/section/3", True),
    (ORACLE + "/hcmUI/CandidateExperience/en/sites/Example/requisitions/preview/job/7/apply/section/1", True),
    (ORACLE + ORACLE_JOB, False), (ORACLE + ORACLE_JOB + "/apply/email", False)])
def test_an_oracle_step_by_its_address(url, is_one):
    assert pipeline.oracle_step(url) is is_one

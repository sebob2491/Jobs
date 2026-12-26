"""A step's button that sent the application (a last step's Next or Continue): what the desk says and does on the page
after it. Fake employers at https://<name>.example, served through the browser (no network)."""

from __future__ import annotations

import re

import pytest
from conftest import FIXTURES

from test_pipeline import _form, _serve, run, state, until

from job_apply import pipeline
from job_apply.pipeline import Applier



SITE = "https://careers.acme-fab.example"
THANKS = "<h1>Thank you for applying</h1>"
ALERTS = ('<form action="/alerts" method="post"><label for="ae">Email *</label><input id="ae" name="ae" type="email" '
          'required><button type="submit">Get job alerts</button></form>')
STEP_TWO = ('<h1>Your contact details</h1><form method="post" action="/sent"><label for="em">Email *</label><input '
            'id="em" name="em" type="email" required><button type="submit">Next</button></form>')


def page(body: str) -> str:
    return f"<html><head><title>Careers</title></head><body>{body}</body></html>"


def walk(srv, monkeypatch, pages: dict, button: str = "Next", again: bool = False, company: str = "Acme Fab"):
    """One job through a form whose step button posts it, and the page after it. `again`: Carry on pressed after."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=f"{SITE}/apply/1", title="Field Service Engineer", company=company)["job"]["id"]
    a = Applier(srv)
    a.auto_submit = True
    posts: list[str] = []

    async def go():
        await _serve(srv, {f"{SITE}/apply/1": _form(company, button=button), **pages}, posts)
        a.start()
        try:
            r = a.enqueue(job)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            if again:
                a.resume(job)
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await a.stop()

    return run(go()), posts


@pytest.mark.parametrize("after", [
    THANKS, THANKS + '<a href="/careers">Back to jobs</a>', THANKS + '<button type="button">Continue</button>',
    THANKS + ALERTS],
    ids=["thanks", "back to jobs", "a bare Continue", "job alerts"])
@pytest.mark.parametrize("steps", [1, 2])
def test_a_page_that_says_it_went_in_after_a_step_is_for_the_person_to_check(srv, monkeypatch, steps, after):
    """The last step's Next sent it: said for what the page says, never as a step button not found, and nothing on that
    page is filled in or pressed."""
    first = page(after if steps == 1 else STEP_TWO)
    r, posts = walk(srv, monkeypatch, {("POST", f"{SITE}/posted"): first, ("POST", f"{SITE}/sent"): page(after)})
    assert posts == [f"{SITE}/posted", f"{SITE}/sent"][:steps], r.log
    assert (r.status, r.need, r.code) == ("needs_you", "check_submit", "check_submit"), (r.reason, r.log)
    assert "\u201cNext\u201d" in r.reason and "I submitted it myself" in r.reason, r.reason
    assert r.pressed_before


def test_carry_on_there_says_it_didnt_go_in_and_never_marks_it_applied(srv, monkeypatch):
    """The card: "if it did, press I submitted it myself; if it didn't, press Carry on". With nothing on the page that
    goes on with it, the desk says so; it fills and sends nothing a second time."""
    r, posts = walk(srv, monkeypatch, {}, again=True)
    assert (r.status, r.code, posts) == ("needs_you", "no_step_button", [f"{SITE}/posted"]), (r.reason, r.log)
    assert "still says \u201cthank you for" in r.reason and "I submitted it myself" in r.reason, r.reason
    assert srv.tracker().get(r.job_id)["status"] != "applied"


REVIEW = page("<h1>Review your application</h1><p>First name: Alex</p><form method=post action=/sent>"
              "<button type=submit>Submit application</button></form>")
MORE = page('<h1>Your contact details</h1><form method="post" action="/more"><label for="em">Email *</label><input '
            'id="em" name="em" type="email" required><button type="submit">Next</button></form>')


def between(says: str) -> str:
    """A page between two steps that thanks the person: its Continue goes on with the application."""
    return page(f"<h1>Example Fab</h1><p>{says}</p><form method=post action=/next><button type=submit>Continue</button>"
                "</form>")


def test_carry_on_goes_on_with_the_application_that_didnt_go_in(srv, monkeypatch):
    """By the page's own Continue; its review page never says that a Submit was pressed before, and the site's own
    confirmation after that counts as ever."""
    r, posts = walk(srv, monkeypatch, {
        ("POST", f"{SITE}/posted"): between("Thank you for applying. The next part is about your work."),
        ("POST", f"{SITE}/next"): MORE, ("POST", f"{SITE}/more"): REVIEW}, again=True)
    assert posts == [f"{SITE}/posted", f"{SITE}/next", f"{SITE}/more"], (r.reason, r.log)
    assert r.status == "ready" and "pressed for this job before" not in r.reason, r.reason


@pytest.mark.parametrize("says", [
    "Thanks for applying to Example Fab. Click Continue to begin your assessment.",
    "Thank you for applying. Your application is not complete until you answer the questions on the next pages.",
    "Thank you for applying with us. We have a few more questions for you."])
def test_thanks_that_say_more_is_to_come_are_gone_on_from(srv, monkeypatch, says):
    r, _ = walk(srv, monkeypatch, {("POST", f"{SITE}/posted"): between(says), ("POST", f"{SITE}/next"): REVIEW})
    assert r.status == "ready" and "pressed for this job before" not in r.reason, (r.reason, r.log)


@pytest.mark.parametrize("says", [
    "Thank you for applying! We have a few more questions for you in a short survey.",
    "Your application has been submitted. We have a few more questions about how you heard of us.",
    "Thank you for applying. Click Continue to start a new search."])
def test_thanks_with_a_survey_after_them_are_a_sent_applications(says):
    data = {"fields": [], "actions": [{"text": "Continue"}], "headings": ["Example Fab"]}
    assert not pipeline._mid_application(data, says, stepped=True)


# What a sent application's thanks may say of the steps after it
AFTER_IT = [
    "Thank you for applying to Acme Fab. There are a few more steps in our hiring process. A recruiter will call you.",
    "Your application has been submitted. It is not complete until your references reply to our email.",
    "Thank you for applying. Click Continue to start exploring life at Acme Fab."]


@pytest.mark.parametrize("says", AFTER_IT, ids=["steps", "references", "a click"])
@pytest.mark.parametrize("at", ["a question", "no button", "its review page"])
def test_what_the_person_sent_on_the_site_is_never_sent_again(srv, monkeypatch, says, at):
    """The desk stopped, on a question, after its own press of a step or at the review page; the person finished it on
    the site, whose thanks speak of more to come and whose Continue leads back to the job. Their press on the card
    marks it applied, with nothing filled or sent a second time."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=f"{SITE}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts = Applier(srv), []
    a.auto_submit = at != "its review page"
    form = {"a question": _form("Acme Fab", "Do you own a unicorn", button="Next"),
            "no button": _form("Acme Fab", button="Next"), "its review page": _form("Acme Fab")}[at]
    pages = {f"{SITE}/apply/1": form, f"{SITE}/finished": page(f'<h1>Acme Fab</h1><p>{says}</p><a href="/job">'
                                                               "Continue</a>"),
             ("POST", f"{SITE}/posted"): page("<h1>One moment</h1><p>Your answers are kept.</p>"),
             f"{SITE}/job": page('<h1>Field Service Engineer</h1><a href="/apply/2">Apply now</a>'),
             f"{SITE}/apply/2": _form("Acme Fab")}

    async def go():
        await _serve(srv, pages, posts)
        a.start()
        try:
            r = a.enqueue(job, submit=a.auto_submit)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            had = list(posts)
            await r.page.goto(f"{SITE}/finished")
            if at == "its review page":
                a.submit_now(job)
            else:
                a.resume(job)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, had
        finally:
            await a.stop()

    r, had = run(go())
    assert r.status == "submitted" and posts == had, (posts, r.reason, r.log)


@pytest.mark.parametrize("says", [*AFTER_IT, ""], ids=["steps", "references", "a click", "the same thanks"])
def test_a_one_page_application_the_person_finished_is_never_sent_again(srv, monkeypatch, says):
    """The desk's step led to thanks with more to come, where it found no button; the person finished it there, and the
    same address and heading now thank them for good. Its Continue leads back to the job."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=f"{SITE}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts = Applier(srv), []
    a.auto_submit = True
    pages = {f"{SITE}/apply/1": _form("Acme Fab", button="Next"),
             ("POST", f"{SITE}/posted"): page("<h1>Acme Fab</h1><p>Thank you for applying. We have a few more "
                                              "questions for you.</p>"),
             f"{SITE}/job": page('<h1>Field Service Engineer</h1><a href="/apply/2">Apply now</a>'),
             f"{SITE}/apply/2": _form("Acme Fab")}

    async def go():
        await _serve(srv, pages, posts)
        a.start()
        try:
            r = a.enqueue(job, submit=True)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            assert (r.status, r.code) == ("needs_you", "no_step_button"), (r.reason, r.log)
            await r.page.evaluate("""says => { if (says) document.querySelector('p').textContent = says;
                document.body.insertAdjacentHTML('beforeend',
                    '<p>Your answers were sent.</p><a href="/job">Continue</a>');
            }""", says)
            a.resume(job)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await a.stop()

    r = run(go())
    assert r.status == "submitted" and posts == [f"{SITE}/posted"], (posts, r.reason, r.log)


def test_carry_on_at_thanks_with_more_to_come_never_marks_it_applied(srv, monkeypatch):
    """(The page that the desk's own press led to, with no button on it: nothing says that the person sent it since.)"""
    r, posts = walk(srv, monkeypatch, {("POST", f"{SITE}/posted"): page(
        "<h1>Acme Fab</h1><p>Thank you for applying. We have a few more questions for you.</p>")}, again=True)
    assert (r.status, r.code, posts) == ("needs_you", "no_step_button", [f"{SITE}/posted"]), (r.reason, r.log)


@pytest.mark.parametrize("button", ["Next", "Submit Application"])
def test_a_further_step_that_thanks_the_person_is_gone_on_with(srv, monkeypatch, button):
    """(Not a page that says it went in: its box is still to fill, and its own button is found.)"""
    more = page("<h1>Thank you for your application</h1><p>Please complete the questions below.</p>"
                + STEP_TWO.replace("Next", button))
    r, posts = walk(srv, monkeypatch, {("POST", f"{SITE}/posted"): more, ("POST", f"{SITE}/sent"): page(THANKS)})
    assert any(line.startswith("filled 1 field(s)") for line in r.log), r.log
    if button == "Next":
        assert posts == [f"{SITE}/posted", f"{SITE}/sent"] and r.need == "check_submit", (r.reason, r.log)
    else:
        assert posts == [f"{SITE}/posted"] and r.status == "ready", (r.reason, r.log)


def test_phenoms_short_form_that_is_the_whole_application(srv, monkeypatch):
    """Phenom's short "hiring automation" form (/hvhapply): its last Next reads as every other, and only the answer to
    the press says whether an application follows. Where none does, the person is asked to check."""
    short = (FIXTURES / "site" / "phenom-walk-short.html").read_text(encoding="utf-8")
    whole = re.sub(r"(?s)<p>Thank you,</p>.*?</a>", "<p>Thank you for applying. We will be in touch.</p>", short)
    assert whole != short
    r, _ = walk(srv, monkeypatch, {f"{SITE}/apply/1": whole})
    assert (r.status, r.code) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert "\u201cNext\u201d" in r.reason, r.reason


def test_a_page_with_no_word_of_it_is_still_a_button_not_found(srv, monkeypatch):
    r, _ = walk(srv, monkeypatch, {("POST", f"{SITE}/posted"): page("<h1>Our values</h1><p>We build tools.</p>")})
    assert (r.need, r.code) == ("stuck", "no_step_button") and not r.pressed_before, r.reason


def the_page(button: str = "", *labels: str, heading: str = "Almost there", is_submit: bool = True) -> dict:
    fields = [{"id": f"f{i}", "kind": "text", "label": label, "value": ""} for i, label in enumerate(labels)]
    actions = [{"id": "b", "text": button, "is_submit": is_submit}] if button else []
    return {"url": f"{SITE}/x", "title": "Careers", "headings": [heading], "fields": fields, "actions": actions}


@pytest.mark.parametrize("data, text, on", [
    (the_page("Next", "How many years have you repaired pumps?", is_submit=False), "", True),
    (the_page("Submit application"), "", True),
    (the_page("Submit", heading="Review your application"), "", True),
    (the_page("Submit", "Are you authorized to work in the U.S.?"), "", True),
    (the_page("Submit", "How was it to use our site?", "Anything to add?"), "", False),  # a survey after it
    (the_page("Submit another application"), "", False),
    (the_page("Submit application"), "Thank you for applying.", False),
    (the_page("Back to jobs", is_submit=False), "", False)])
def test_what_shows_an_application_is_still_being_filled(data, text, on):
    assert pipeline._goes_on_with_it(data, text) is on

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


# --- the pages after a step that may have sent the application, walked whole: how each ends --------------------------
STEPS = ("<h1>Acme Fab</h1><p>Thank you for applying. There are a few more steps in our hiring process. A recruiter "
         "will call you.</p>")
SIMILAR = '<h2>Similar jobs</h2><div><a href="/jobs/2">Process Tech</a> <a href="/apply/2">Apply now</a></div>'
SEARCH = '<form action="/openings"><label for=q>Search jobs</label><input id=q name=q></form>'


def go_to(words: str, to: str) -> str:
    return f"<button type=button onclick=\"location.href='{to}'\">{words}</button>"


def link(words: str, to: str) -> str:
    return f'<a href="{to}">{words}</a>'


def step(heading: str, to: str, *labels: str, button: str = "Next") -> str:
    boxes = "".join(f"<label for=x{i}>{label} *</label><input id=x{i} name=x{i} required>"
                    for i, label in enumerate(labels))
    return page(f"<h1>{heading}</h1><form method=post action='{to}'>{boxes}<button type=submit>{button}</button>"
                "</form>")


TITLE = "Field Service Engineer"
FULL = step(f"Apply: {TITLE}", "/after", "First Name", "Last Name")  # (a first step of the application's own boxes)
EMAIL = step("Let's start with your email", "/after", "Email")  # (one that only asks for an email)
PERSON = ("First Name", "Last Name", "Phone")
REST = {"/review": step("Review your application", "/sent", button="Submit application"),
        "/sent": page("<h1>Done</h1><p>Your application has been submitted.</p>"),
        "/others": page("<h1>Thank you for applying</h1>"), "/jobs/2": page("<h1>Process Tech</h1>"),
        "/home": page(f"<h1>{TITLE}</h1><p>Join us at Acme Fab, Phoenix.</p>" + link("Apply now", "/apply/9001"))}


def others(heading: str) -> str:
    """Another job's form: its Submit posts to /others."""
    return step(heading, "/others", "First Name", "Last Name", button="Submit application")


def walks() -> dict[str, tuple]:
    """Each walk by its name: its pages by address, how 0.4.89 ended it, how it is to end, and what else `walked` takes.
    An end is each stop's code in turn (Carry on pressed after each), "submitted" where it went in; and "another job's"
    or "twice" where that was sent."""
    found: dict[str, tuple] = {}
    sent = "submitted"

    def add(name: str, pages: dict, old: str, new: str = "", **more: object) -> None:
        assert name not in found, name
        found[name] = (pages, old, new or old, more)

    # a first step that asks for an email, a page that asks nothing, then the application's form
    apply_to, by_link = "/apply/9001/form", link("Apply now", "/form/manual")
    for name, middle in {
        "how, a button": "<h1>How would you like to apply?</h1>" + go_to("Apply Manually", apply_to),
        "how, a link": "<h1>How would you like to apply?</h1>" + link("Apply Manually", "/form/manual"),
        "welcome": "<h1>Welcome to Acme Fab</h1><p>One step from your application.</p>" + go_to("Apply now", apply_to),
        "title and place, a button": f"<h1>{TITLE} - Phoenix, AZ</h1><p>Full time.</p>" + go_to("Apply now", apply_to),
        "title and place, a link": f"<h1>{TITLE} - Phoenix, AZ</h1><p>Full time.</p>" + by_link,
        "title and number": f"<h1>{TITLE} (R9001)</h1><p>Full time.</p>" + go_to("Apply", apply_to),
        "its id in the link": f"<h1>{TITLE} - Phoenix, AZ</h1>" + link("Apply now", "/job/9001/apply"),
        "start, no thanks": "<h1>Welcome to Acme Fab</h1><p>Have your resume ready.</p>" + go_to("Start application",
                                                                                                apply_to),
        "email verified": "<h1>Thank you for verifying your email</h1><p>You can now apply.</p>" + go_to("Apply now",
                                                                                                        apply_to),
        "congratulations": f"<h1>Congratulations, your profile is ready</h1><p>Now apply for {TITLE}.</p>" + link(
            "Apply now", apply_to),
        "interest, apply for this job": f"<h1>{TITLE}</h1><p>Thank you for your interest in Acme Fab. Click below to "
                                        "apply for this job.</p>" + link("Apply for this job", apply_to),
        "interest, start": f"<h1>{TITLE}</h1><p>Thank you for your interest in Acme Fab. Click below to begin.</p>"
                           + link("Start application", apply_to),
        "interest, apply now": "<h1>Welcome!</h1><p>Thank you for your interest in joining our team.</p>" + go_to(
            "Apply now", apply_to),
        "applying, apply now": "<h1>Thanks for applying to Acme Fab!</h1><p>Let's get to know you.</p>" + go_to(
            "Apply now", apply_to),
        "in progress": "<h1>Your application with Acme Fab</h1><p>Your application is in progress.</p>" + go_to(
            "Apply online", apply_to),
        "applying, start": "<h1>Thank you for applying to Acme Fab</h1><p>It takes about 5 minutes.</p>" + go_to(
            "Start application", apply_to),
        "get to know you, start": "<h1>Thanks for applying to Acme Fab!</h1><p>Let's get to know you.</p>" + go_to(
            "Start your application", apply_to),
        "remaining questions, start": "<h1>Thank you for applying!</h1><p>Please complete the remaining questions.</p>"
                                      + go_to("Start application", apply_to)}.items():
        form = step("Your details", "/review", *PERSON)
        add(f"email first: {name}", {"/apply/9001": EMAIL, "/after": page(middle), apply_to: form,
                                     "/form/manual": form, "/job/9001/apply": form}, sent)
    for name, words, way in [("a bare Start", "Let's get to know you.", "Start"),
                             ("a bare Continue", "Let's get to know you.", "Continue")]:
        add(f"email first: {name}", {
            "/apply/9001": EMAIL, "/after": page(f"<h1>Thanks for applying to Acme Fab!</h1><p>{words}</p>"
                                                 + go_to(way, apply_to)),
            apply_to: step("Your details", "/review", *PERSON)}, sent if way == "Start" else f"check_submit > {sent}")

    # the shape the nightly's runs show at Dutch Bros: a short form's Next, then APPLY NOW to the rest of it
    seq = "jobSeqNo=EXEXUSREQ19460EXTERNALENUS"
    posting, short, whole = "/us/en/job/REQ-19460", f"/us/en/shortapply?{seq}", f"/us/en/apply?{seq}&utm_source=x"
    for name, words in {
        "thank you, next step": "<p>Thank you, Sam</p><p>The next step is to complete the application.</p>",
        "thank you, a heading": "<h1>Thank you, Sam!</h1><p>You meet the basic requirements. Complete the full "
                                "application to be considered.</p>",
        "congratulations": "<h1>Congratulations!</h1><p>You qualify for this job. Apply now to finish.</p>",
        "almost there": "<h1>You're almost there!</h1><p>Complete the full application to be considered.</p>",
        "thanks for answering": "<h1>Thanks for answering our questions</h1><p>Now complete your application.</p>",
    }.items():
        for kind in ("a link", "a button"):
            way = link("APPLY NOW", whole.replace("&", "&amp;")) if kind == "a link" else go_to("APPLY NOW", whole)
            add(f"short form first: {name}, {kind}", {
                posting: page("<h1>Barista - Chandler, AZ</h1><p>Join us.</p>" + link("APPLY NOW", short)),
                short: step("Join Acme: become a barista", "/after", "First Name", "Last Name", "Email"),
                "/after": page(words + way), whole: step("Equal employment policy", "/review", "Phone")}, sent,
                title="Barista - Chandler, AZ", start=posting)

    # a page that asks nothing and thanks no one, then a step headed in other words or at another number
    ready = "<h1>Before you begin</h1><p>Have your resume ready.</p>"
    for to, heading in [
        ("/next", "Application for Field Service Technician III"), ("/next", "Applying for: Fab Technician"),
        ("/next", "Application for Acme Fab LLC"), ("/next", "Apply to our team"),
        ("/next", "Application for Phoenix Plant"), ("/next", "Application for General Positions"),
        ("/job/77120/questions", "Your background"), ("/apply?jobId=77120", "Your background"),
        ("/applications/77120/questions", "Your background"),
        ("/next", "Application for Employment - Voluntary Self-Identification"),
        ("/next", "Application for Employment: Questions"), ("/next", "Application for Work Opportunity Tax Credit"),
        ("/next", "Application to Work at Acme"), ("/next", "Application for Veterans Preference")]:
        add(f"nothing asked: {heading} at {to}", {
            "/apply/9001": EMAIL, "/after": page(ready + go_to("Continue", to)),
            to: step(heading, "/review", *PERSON)}, sent)
    add("nothing asked: a full first step, then its work history", {
        "/apply/9001": FULL, "/after": page(ready + go_to("Continue", "/next")),
        "/next": step("Application for Employment: Work History", "/review", "Phone")}, sent)

    # thanks between two steps
    unfound = "check_submit > no_step_button"  # (no button the desk knows: "Begin")
    applying = "<h1>Thank you for applying!</h1><p>{}</p>"
    please, know = applying.format("Please complete the remaining questions."), (
        "<h1>Thanks for applying to Acme Fab!</h1><p>Let's get to know you. It takes about 5 minutes.</p>")
    two = "<h1>Step 2 of 4</h1><p>Thank you for applying. Your contact details are saved.</p>"
    for words, way, ends in [
        ("<h1>Acme Fab</h1><p>Thank you for applying. There are a few more steps to complete.</p>", "Continue", sent),
        (applying.format("Please complete the following questions so we can review your application."), "Continue",
         sent), (please, "Start application", sent), (please, "Continue to application", sent),
        (please, "Continue Application", "no_way_in > no_way_in"), (know, "Start your application", sent),
        (know, "Continue", f"check_submit > {sent}"), (know, "Begin", unfound), (know, "Start", sent),
        (know, "Get started", unfound), (two, "Continue", sent), (two, "Save and continue", sent),
        ("<h1>Thank you for applying</h1><p>The next step is to complete the application.</p>", "Fill Out Application",
         unfound)]:
        said = " ".join(re.sub("<[^>]+>", " ", words).split())
        add(f"thanks between: {said} [{way}]", {
            "/apply/9001": FULL, "/after": page(words + go_to(way, "/apply/9001/questions")),
            "/apply/9001/questions": step("Your background", "/review", "Email", "Phone")}, ends)
    thanked = applying.format("Please complete the following questions so we can review your application.")
    for start, middle, to, heading in [
        ("/application/55512/1", "/application/55512/2", "/application/55512/3", "Your background"),
        ("/apply/1", "/apply/2", "/apply/3", "Your background"),
        ("/application/55512/1", "/application/55512/thanks", "/application/55512/2", "Your background"),
        ("/apply/9001/step1", "/apply/9001/step2", "/apply/9001/step3", "Your background"),
        ("/apply?jobId=9001&page=1", "/apply?jobId=9001&page=2", "/apply?jobId=9001&page=3", "Your background"),
        ("/jobs/9001/apply", "/jobs/9001/thanks", "/applications/77120/questions", "Your background"),
        ("/jobs/9001/apply", "/jobs/9001/thanks", "/job/77120/questions", "Your background"),
        ("/apply/9001", "/apply/9001/thanks", "https://apply.acme-fab.example/q/9001", "Your background"),
        ("/apply/9001", "/apply/9001/thanks", "https://acmefabjobs.example/q/9001", "Your background"),
        ("/apply/9001", "/apply/9001/thanks", "/apply/9001/questions", "Application for Acme Fab Phoenix"),
        ("/apply/9001", "/apply/9001/thanks", "/apply/9001/questions", "Application for Hourly Employment")]:
        add(f"thanks between: on to {to} from {middle}, {heading}", {
            start: step(f"Apply: {TITLE}", middle, "First Name", "Last Name"),
            middle: page(thanked + go_to("Continue", to)), to: step(heading, SITE + "/review", "Email", "Phone")}, sent,
            start=start)
    for words in ("<p>Thank you for applying. Your contact details are saved.</p>", "<p>Your details are saved.</p>"):
        add("Step 2 of 4, its Next posted: " + ("thanks" if "Thank" in words else "none"), {
            "/application/55512/1": step(f"Apply: {TITLE}", "/application/55512/2", "First Name", "Last Name"),
            "/application/55512/2": step("Step 2 of 4", "/application/55512/3").replace("</h1>", "</h1>" + words),
            "/application/55512/3": step("Step 3 of 4", "/review", "Email", "Phone")}, sent,
            start="/application/55512/1")

    # another job's Apply, under each kind of thanks
    theirs = f"{sent} another job's"
    tech = {"/apply/2": others("Apply: Process Tech")}
    cards = {"a link": SIMILAR, "a button": "<h2>Similar jobs</h2><div><b>Process Tech</b> " + go_to(
        "Apply now", "/apply/2") + "</div>"}
    for words, kind in [
        ("<h1>Application sent!</h1>", "a link"), ("<h1>Application complete</h1>", "a link"),
        ("<h1>Thank you for your interest in Acme Fab</h1><p>We'll be in touch.</p>", "a link"),
        ("<h1>You're all set!</h1><p>We've got your application.</p>", "a link"),
        (f"<h1>Congratulations!</h1><p>You have applied to {TITLE}.</p>", "a link"),
        ("<h1>Submitted</h1><p>Your application was submitted on Dec 26.</p>", "a link"),
        ("<h1>Thank you!</h1><p>A recruiter will review your application.</p>", "a link"),
        (f"<h1>Thank you!</h1><p>We received your application for {TITLE} and will be in touch.</p>", "a link"),
        ("<h1>Thanks, Sam!</h1><p>Your application is now with our hiring team.</p>", "a link"),
        ("<h1>Thank you for completing your application</h1>", "a link"),
        ("<h1>Thank you for your submission</h1><p>We will review it.</p>", "a link"),
        ("<h1>Nearly there</h1><p>Our team is on it.</p>", "a link"), (THANKS, "a link"), (THANKS + SEARCH, "a link"),
        (STEPS, "a link"), (f"<h1>{TITLE}</h1><p>Status: Under review</p>", "a link"),
        (f"<h1>{TITLE}</h1><p>Status: Under review</p>", "a button"),
        (f"<h1>{TITLE}</h1><p>A recruiter will be in touch soon.</p>", "a button")]:
        said = " ".join(re.sub("<[^>]+>", " ", words).split())
        add(f"similar jobs, {kind}: {said}", {"/apply/9001": FULL, "/after": page(words + cards[kind]), **tech},
            theirs, unfound)
    for name, body in {
        "you may also like": THANKS + "<p>You may also like Process Tech</p>" + go_to("Apply", "/apply/2"),
        "you may also like, more steps": STEPS + "<p>You may also like Process Tech</p>" + go_to("Quick apply",
                                                                                               "/apply/2"),
        "you might like, start": THANKS + "<p>You might like Process Tech</p>" + go_to("Start application", "/apply/2"),
    }.items():
        add(f"similar jobs: {name}", {"/apply/9001": FULL, "/after": page(body), **tech}, theirs, unfound)
    side = "<form action=/alerts method=post>{}<button>{}</button></form>"
    for name, heading, labels, button in [
        ("job alerts", "Get job alerts", ("First name", "Last name", "Email"), "Sign up"),
        ("a survey", "How did we do?", ("How easy was it?", "What could be better?", "Anything else?"),
         "Send feedback"),
        ("a friend", "Refer a friend", ("Friend's first name", "Friend's email"), "Refer"),
        ("a search", "", ("Keywords", "City", "Radius"), "Search jobs"),
        ("a search with an icon", "", ("Job title or keyword", "City, state or zip", "Radius"), "Go")]:
        boxes = "".join(f"<label for=s{i}>{label}</label><input id=s{i}>" for i, label in enumerate(labels))
        add(f"similar jobs beside {name}", {
            "/apply/9001": FULL, "/after": page(THANKS + "<p>We have received your application.</p>" + (
                f"<h2>{heading}</h2>" if heading else "") + side.format(boxes, button) + SIMILAR), **tech},
            f"your_submit > {sent}", unfound)

    # where the way on from such thanks leads
    more = "<h1>Acme Fab</h1><p>Thank you for applying. There are a few more steps in our hiring process.</p>"
    again, back = "no_way_in > no_way_in twice", "check_submit > check_submit"
    for name, to, there, old, new in [
        # (their Carry on with the tab on that form is their word that it didn't go in)
        ("its first step at another address", "/careers/apply?job=9001", FULL, again, f"{back} twice"),
        ("its first step in a session", "/apply/9001/s-7f3a", FULL, again, f"{back} twice"),
        ("its first step", "/apply/9001", FULL, again, f"{back} twice"),
        # (after thanks alone its posting is gone on from, as a page that asks how to apply: stopped at the first step)
        ("the job's posting", "/home", REST["/home"], again, f"{back} twice"),
        ("a further step at the first one's address", "/apply/9001", [
            FULL, step(f"Apply: {TITLE}", "/review", "Email", "Phone")], sent, sent),
        # (what no page listed as another job's: as ever)
        ("another job's bare title", "/apply/process-technician", others("Process Technician"), theirs, theirs),
        ("another job's unknown title", "/apply/wet-bench-lead", others("Wet Bench Lead"), theirs, theirs),
        ("another job's form", "/apply/2", others("Process Tech"), theirs, theirs),
        ("its own steps, a site's Apply over them", "/apply/9001/eeo", step(
            "Voluntary self-identification", "/review").replace("<h1>", "<div><a href='/openings'>Apply now</a></div>"
            "<h1>").replace("<button", "<label for=g>Gender</label><select id=g><option>Select</option><option>I "
                            "choose not to disclose</option></select><button"), "no_way_in > no_way_in", ""),
        ("an account", "/account", page("<h1>Create a password</h1><p>to finish</p><form method=post action=/review>"
                                        "<label for=p>Password *</label><input type=password id=p required><button>Next"
                                        "</button></form>"), "account_theirs > account_theirs", "")]:
        add(f"thanks, then {name}", {"/apply/9001": FULL, "/after": page(more + go_to("Continue", to)), to: there}, old,
            new)
    # (thanks the desk doesn't read as gone in, other jobs' Applies left alone, and its form again, drawn otherwise)
    asked_again = [FULL, step(f"Apply: {TITLE}", "/sent", "First Name", "Last Name", "Phone",
                              button="Submit application")]
    wet = {"/apply/2": step("Apply: Process Tech", "/others", "First Name", "Do you own a unicorn"),
           "/apply/9001": asked_again}
    for words in ("<h1>Thank you!</h1><p>A recruiter will review your application.</p>",
                  "<h1>Thank you for your interest in Acme Fab</h1><p>We'll be in touch.</p>"):
        said = " ".join(re.sub("<[^>]+>", " ", words).split())
        add(f"similar jobs, then its form drawn otherwise: {said}", {
            "/after": page(words + SIMILAR + go_to("Continue", "/home")), **wet}, "questions > questions",
            "check_submit > ready")
    add("similar jobs, then its form drawn otherwise, by its posting's own Apply", {"/after": page(
        f"<main><h1>{TITLE}</h1><p>A recruiter will review your application.</p></main><section>{SIMILAR}</section>"
        f"<div>{link('Apply now', '/apply/9001')}</div>"), **wet}, "questions > questions", "check_submit > ready")
    add("similar jobs on its posting, then its email step once more", {
        "/apply/9001": [step(f"Apply: {TITLE}", "/after", "Email"), step(f"Apply: {TITLE}", "/next", "Email")],
        "/after": page(f"<main><h1>{TITLE}</h1><p>Keep the line running.</p>{link('Apply now', '/apply/9001')}</main>"
                       f"<section>{SIMILAR}</section>"), "/next": step("Your details", "/review", *PERSON)},
        "no_way_in > submitted")
    add("similar jobs on its posting, between an email step and its form", {
        "/apply/9001": [step(f"Apply: {TITLE}", "/after", "Email"), step(
            f"Apply: {TITLE}", "/review", "Email", "First Name", "Last Name", "Phone")],
        "/after": page(f"<main><h1>{TITLE}</h1><p>Keep the line running.</p>{link('Apply now', '/apply/9001')}</main>"
                       f"<section>{SIMILAR}</section>")}, sent)
    # (other jobs at the foot of every step: the last step asks the first's boxes again, and is no way back)
    def footed(to: str, *labels: str, button: str = "Next") -> str:
        top, foot = link("Apply now", "/apply/9001"), "<section><h2>Similar jobs</h2><h3><a href='/jobs/2'>Process Tech"
        return step(TITLE, to, *labels, button=button).replace("<h1>", f"<header>{top}</header><h1>").replace(
            "</form>", f"</form>{foot}</a></h3></section>")
    add("similar jobs at the foot of each step, the last with the name again", {
        "/apply/9001": footed("/two", "First Name", "Last Name"), "/two": footed("/three", "Phone"),
        "/three": footed("/sent", "First Name", "Last Name", "Phone", button="Submit application")}, sent)
    add("thanks, then another job's under the same long number", {
        "/c/10442/apply/12": FULL, "/after": page(more + go_to("Continue", "/c/10442/apply/15")),
        "/c/10442/apply/15": others("Your details")}, theirs, start="/c/10442/apply/12")
    for name, heading, new in [("Process Tech", "Process Tech", "check_submit > ready"),
                               ("a step called Location", "Location", sent),
                               ("Process Tech - Tempe", "Application for Process Tech - Tempe", "check_submit > ready"),
                               ("a step of its own", "Your background", sent)]:
        form = others(heading) if new != sent else step(heading, "/review", *PERSON)
        add(f"similar jobs listed, then its Continue to {name}", {
            "/apply/9001": FULL, "/after": page(more + go_to("Continue", "/next") + SIMILAR.replace(
                "Apply now</a>", "Apply now</a> <b>Location:</b> Tempe")), "/next": form,
            **tech}, theirs, new)
    nothing = "check_submit > no_step_button > no_step_button"
    quiet = "no_step_button > no_step_button > no_step_button"
    for name, body, old, new in [
        ("nothing more", THANKS, nothing, ""),
        ("a Continue to its posting", THANKS + link("Continue", "/home"), f"check_submit > no_way_in > {sent} twice",
         f"check_submit > {back} twice"),
        ("a Continue to its posting, gone in", "<h1>Application sent!</h1>" + link("Continue", "/home"),
         "no_way_in > no_way_in > no_way_in twice", f"{back} > check_submit"),
        ("a Continue that is a form's, to its posting", THANKS + "<form action=/home><button type=submit>Continue"
         "</button></form>", f"check_submit > no_way_in > {sent} twice", f"check_submit > {back} twice"),
        ("an Apply to its first step", "<h1>Application sent!</h1>" + link("Apply now", "/apply/9001"),
         "no_way_in > no_way_in > no_way_in twice", f"check_submit > {back} twice"),
        ("Back to job", THANKS + link("Back to job", "/home"), nothing, ""),
        ("Done", THANKS + "<form action=/home><button type=submit>Done</button></form>", nothing, ""),
        ("a Continue to more thanks", THANKS + link("Continue", "/sent"),
         "check_submit > check_submit > no_step_button", ""),
        ("steps to come", THANKS + "<p>There are a few more steps in our hiring process. A recruiter will call you."
         "</p>", quiet, ""),
        ("references to reply", "<h1>Acme Fab</h1><p>Your application has been submitted. Your application is not "
                                "complete until your references reply.</p>", quiet, ""),
        ("its review page's own Apply", "<h1>Review your application</h1><p>Name: Sam</p><form method=post "
                                        "action=/sent><button>Apply</button></form>", quiet, "")]:
        add(f"thanks with {name}", {"/apply/9001": FULL, "/after": page(body)}, old, new, carries=2)
    add("the job's posting after a first step, similar jobs under it", {
        "/apply/9001": EMAIL, "/after": page(f"<h1>{TITLE}</h1>" + link("Apply now", apply_to) + SIMILAR),
        apply_to: step("Your details", "/review", *PERSON)}, sent)
    add("the site's own title for the job over an Apply", {
        "/apply/9001": EMAIL, "/after": page("<main><h2>Equipment Technician</h2>" + go_to("Apply now", apply_to)
                                             + "</main>"),
        apply_to: step("Equipment Technician", "/review", *PERSON)}, sent)

    # this job's own Apply, its card's title written otherwise, its number in the link or none (the last look)
    for title, card in [("Barista - Chandler, AZ", "Barista, Chandler AZ"), ("Barista - Chandler, AZ",
                        "Barista (Chandler)"), ("Retail Sales Associate - Part Time",
                        "Part-Time Retail Sales Associate"), ("Sr. Equipment Technician",
                        "Senior Equipment Technician"), ("Broista - Chandler, AZ", "Barista")]:
        add(f"short form first: {title} in a card as {card}", {
            posting: page(f"<h1>{title}</h1><p>Join us.</p>" + link("APPLY NOW", short)),
            short: step("Join Acme", "/after", "First Name", "Last Name", "Email"),
            "/after": page(f"<h1>Thank you, Sam!</h1><div><h2>{card}</h2><p>$18 an hour.</p>"
                           + link("APPLY NOW", whole.replace("&", "&amp;")) + "</div>"),
            whole: step("Equal employment policy", "/review", "Phone")}, sent, title=title, start=posting)
    form, by_button = step("Your details", "/review", *PERSON), go_to("Apply now", apply_to)
    for title, card in [("Field Service Engineer - Phoenix, AZ", "Field Service Engineer, Phoenix"),
                        ("Warehouse Associate (Nights)", "Warehouse Associate - Nights"),
                        ("Cashier / Front End - Store 0412", "Cashier/Front End")]:
        add(f"email first: {title} in a card as {card}", {
            "/apply/9001": EMAIL, "/after": page(f"<h1>Welcome</h1><div><h2>{card}</h2>{by_button}</div>"),
            apply_to: form}, sent, title=title)
    list_of = "<h2>Similar jobs</h2><ul><li><a href='/jobs/2'>Process Tech</a></li></ul>"
    for name, middle in {
        "Open Positions over its title": f"<h1>Open Positions</h1><h2>{TITLE}</h2><p>Phoenix, AZ.</p>{by_button}",
        "Open Positions over its title in a line": f"<h1>Open Positions at Acme Fab</h1><p>{TITLE}</p>{by_button}",
        "its Apply after a list of similar jobs": f"<h1>{TITLE}</h1><p>Full time.</p>{list_of}{by_button}",
        "the full posting at another number": f"<h1>{TITLE}</h1><div><a href='/jobs/77120'>Read the full posting</a> "
                                              f"{by_button}</div>",
        "a recruiter's name": f"<h1>Welcome to Acme Fab</h1><div><b>Recruiter:</b> Dana Fox<br>{by_button}</div>",
        "the site's own title": f"<h1>Welcome to Acme Fab</h1><div><h2>Equipment Technician</h2>{by_button}</div>",
    }.items():
        add(f"email first: {name}", {"/apply/9001": EMAIL, "/after": page(middle), apply_to: form, **tech}, sent)
    for name, words, way, ends in [
        ("applying to Acme Fab", know, "Start application", sent),
        ("applying", THANKS + "<p>It takes about 5 minutes.</p>", "Continue", f"check_submit > {sent}")]:
        add(f"email first: thanks for {name}, then its title and Apply Manually", {
            "/apply/9001": EMAIL, "/after": page(words + go_to(way, "/how")), apply_to: form,
            "/how": page(f"<h1>{TITLE}</h1><p>How would you like to apply?</p>" + go_to("Apply Manually", apply_to))},
            ends)

    # its last page, sent by "Apply", with a past job of theirs or a line about other jobs in the form
    past = "<h2>Work experience</h2><h3>Equipment Technician</h3><p>Example Semi, 2020 to now</p>"
    for name, heading, inside, button in [
        ("a past job", "Review and apply", past, "Apply"),
        ("a past job, Apply now", "Review and apply", past, "Apply now"),
        ("a past job in bold", "Review and apply", "<p><b>Equipment Technician</b>, Example Semi</p>", "Apply"),
        ("a past job under the title", TITLE, past, "Apply"), ("a past job, step 2", "Step 2 of 2", past, "Apply"),
        ("Other opportunities", "Review and apply", "<p>Other opportunities</p>", "Apply"),
        ("Other positions", "Review and apply", "<h3>Other positions</h3>", "Apply")]:
        add(f"last page: {name}", {"/apply/9001": FULL, "/after": step(
            heading, "/sent", "Phone", "Email", "City", button=button).replace("<label", inside + "<label", 1)}, sent)

    # gone in, with other jobs under other headings than those over similar jobs
    lead = {"/job/80012/apply": others("Wet Bench Lead"), "/apply/wet-bench-lead": others("Wet Bench Lead")}
    oa = link("Apply now", "/job/80012/apply")
    for name, body in {
        "current openings": THANKS + f"<h2>Current openings</h2><div><h3>Wet Bench Lead</h3>{oa}</div>",
        "jobs near you, a table": THANKS + "<h2>Jobs near you</h2><table><tr><td>Process Tech</td><td>Tempe</td><td>"
                                  + link("Apply now", "/apply/2") + "</td></tr></table>",
        "people also applied to": THANKS + "<h2>People also applied to</h2><div><h3>Process Tech</h3>"
                                  + link("Apply now", "/apply/2") + "</div>",
        "while you wait": STEPS + "<h2>While you wait</h2><div><h3>Wet Bench Lead</h3>"
                          + link("Apply now", "/apply/wet-bench-lead") + "</div>",
        "two cards": THANKS + f"<ul><li><h3>Wet Bench Lead</h3>{oa}</li><li><h3>Process Tech</h3>"
                     + link("Apply now", "/apply/2") + "</li></ul>",
        "jobs at Acme Fab": f"<h1>Application received</h1><h2>Jobs at Acme Fab</h2><div>"
                            f"<h3>Wet Bench Lead</h3>{oa}</div>",
        "no thanks, popular jobs": f"<h1>All done, Sam</h1><h2>Popular jobs</h2><div><h3>Wet Bench Lead</h3>{oa}</div>",
    }.items():
        add(f"other jobs: {name}", {"/job/9001/apply": FULL, "/after": page(body), **tech, **lead}, theirs, unfound,
            start="/job/9001/apply")

    # their Carry on with the tab on a form: their word
    for name, to, there in [
        ("a next step in general words", "/next", step("Application for General Positions", "/review", *PERSON)),
        ("a step at another number", "/application/77120/3", step("Your background", "/review", *PERSON))]:
        add(f"the person opens {name}", {"/apply/9001": EMAIL, "/after": page("<h1>One moment</h1>"), to: there},
            f"no_step_button > {sent}", opens=to)
    home = {"/apply/9001": FULL, "/after": page(more + go_to("Continue", "/home"))}
    add("the person opens the first step again", home, again, f"{back} twice", opens="/apply/9001")
    add("the person opens its form anew", {**home, "/apply/9001?again": step(
        f"Apply: {TITLE}", "/sent", "First Name", button="Submit application")}, f"no_way_in > {sent}",
        "check_submit > ready", opens="/apply/9001?again")
    add("the person opens a similar job's form", {"/apply/9001": FULL, "/after": page(THANKS + SIMILAR), **tech},
        theirs, "check_submit > ready", opens="/apply/2")
    add("the person closes the tab", home, again, back, opens="closed")
    return found


OWN, CARD = link("Apply now", "/apply/9001/form"), '<div>{}<a class=theirs href="/apply/2">Apply</a></div>'


@pytest.mark.parametrize("body", [
    # under a heading over other jobs, however its cards and its own block are drawn
    "<h1>Done</h1><section><div><h2>Similar jobs</h2><a href='/all'>See all</a></div>" + CARD.format(
        "<h3>Wet Bench Lead</h3>") * 2 + "</section>" + OWN,
    "<h1>Done</h1><h3>More openings at Acme Fab</h3>" + CARD.format("<h3>Process Tech</h3>"),
    "<h1>Done</h1><h2>Recommended jobs</h2>" + CARD.format("<h2><a href='/jobs/8'>Wet Bench Lead</a></h2>"),
    "<h1>Done</h1><p>Recommended for you</p>" + CARD.format("<h3>Wet Bench Lead</h3>"),
    f"<h1>Done</h1><h2>Jobs like this</h2>{CARD.format(f'<b>{TITLE}</b> Tempe')}",
    # in a card of its own, by a title the desk knows or by its posting's link
    "<h1>Done</h1>" + CARD.format("<h3>Line Cook</h3>") + OWN,
    "<h1>Done</h1>" + CARD.format("<a href='/jobs/80012'>Wet Bench Lead</a> ") + OWN,
    # this job's own: past the other jobs' section, before it, under a heading of its own, in a card with its title
    f"<h1>Done</h1><section><h2>Similar jobs</h2>{CARD.format('<b>Process Tech</b>')}</section><div>{OWN}</div>",
    f"<h1>{TITLE}</h1>{OWN}<h2>Other opportunities</h2>{CARD.format('<b>Process Tech</b>')}",
    f"<h1>Done</h1><h2>Similar jobs</h2><a href='/jobs/8'>Process Tech</a><h2>Finish your application</h2>{OWN}",
    f"<h1>Done</h1><div><h2>{TITLE}</h2><a href='/jobs/77120'>Job description</a>{OWN}</div>",
    # words that are no heading over other jobs, and a title of the site's own over the whole page
    f"<h1>Done</h1><p>We may think of you for other roles. You can apply for more jobs later.</p>{OWN}",
    f"<main><h1>Equipment Technician</h1><p>Phoenix</p>{OWN}</main>",
    f"<h1>How would you like to apply?</h1><div><h3>Fill it in here</h3><b>About 5 minutes</b>{OWN}</div>",
    # the page's one Apply in a card, by names that are no other job's for sure, and its own title written otherwise
    "<h1>Welcome</h1><div><h2>Equipment Technician</h2>" + link("Apply now", "/form/manual") + "</div>",
    f"<h1>Done</h1>{CARD.format('<b>Line Cook</b>')}<div><h2>Field Service Engineer, Phoenix</h2>"
    + link("Apply now", "/form/manual") + "</div>",
    # its own number in the link, whatever stands over it; an employer's number there is no job's
    "<h1>Done</h1><h2>Similar jobs</h2><div><h3>Line Cook</h3>" + link("Apply now", "/job/90011/form") + "</div>",
    "<h1>Done</h1><h2>Similar jobs</h2><div><h3>Line Cook</h3><a class=theirs href='/c/90011/apply/15'>Apply</a></div>",
    # a form's own Submit, whatever it shows over it
    "<h1>Done</h1><form><h3>Line Cook</h3><p>Other opportunities</p><input name=p><button>Apply</button></form>",
    # once the page says the application went in: in a card under any heading, or by its link alone
    "<h1>Thank you for applying</h1><h2>While you wait</h2>" + CARD.format("<h3>Wet Bench Lead</h3>"),
    "<h1>Thank you for applying</h1><table><tr><td>Wet Bench Lead</td><td>Tempe</td><td><a class=theirs "
    "href='/apply/2'>Apply</a></td></tr></table>",
    "<h1>All done</h1><h2>Popular jobs</h2><div><h3>Wet Bench Lead</h3><a class=theirs href='/job/80012/apply'>Apply"
    "</a></div>",
    f"<h1>Thanks for applying to Acme Fab</h1><div><h3>Your next step</h3>{OWN}</div>",
    f"<h1>Thanks for applying to Acme Fab</h1><div><h3>One last step</h3>{link('Apply now', '/form/manual')}</div>",
    f"<h1>Thanks for applying to Acme Fab</h1><div><h3>Tell us more</h3>{link('Start application', '/form/manual')}"
    "</div>"])
def test_whose_apply_it_is(srv, body):
    job = srv.add_job(url=f"{SITE}/apply/90011", title=TITLE, company="Acme Fab")["job"]["id"]
    a, r, ps = Applier(srv), pipeline.Run(job, TITLE, "Acme Fab"), pipeline._Pass(began=0)
    r.maybe_sent = "Next"

    async def go():
        tab = await srv.browser.page()
        await tab.set_content(page(body))
        data = await srv.browser.inspect()
        await a._other_jobs(r, ps, data, await srv.page_text())
        return await tab.evaluate("() => [...document.querySelectorAll('.theirs')].map((e) => e.dataset.jaId)")

    theirs = set(run(go()))
    assert ps.others == theirs


WALKS = walks()


@pytest.mark.parametrize("name", list(WALKS))
def test_walks_after_a_step_that_may_have_sent_it(srv, monkeypatch, name):
    """Every walk of the reviews of 0.4.90: what 0.4.89 went on with is gone on with, but never into an application
    that is plainly another job's, nor into this one from its start again."""
    pages, _old, wanted, more = WALKS[name]
    ended, r, posts = walked(srv, monkeypatch, pages, **more)
    assert ended == wanted, (r.reason, posts, r.log)
    if ended.endswith("ready"):
        assert not r.submit and "check your email or the site" in r.reason, r.reason


def walked(srv, monkeypatch, pages: dict, start: str = "/apply/9001", title: str = TITLE, carries: int = 1,
           opens: str = "") -> tuple[str, pipeline.Run, list[str]]:
    """One job through such pages with Submit for me on, then Carry on (`carries` times; `opens`: with the tab on that
    address at the first): how it ended (walks), and what was posted."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.05)
    job = srv.add_job(url=SITE + start, title=title, company="Acme Fab")["job"]["id"]
    a, posts, ends, pages = Applier(srv), [], [], {**REST, **pages}
    first = re.search("action='([^']+)'", str(pages[start]) + FULL)
    a.auto_submit = True

    async def answer(route):
        address = route.request.url.removeprefix(SITE).rstrip("?")
        if route.request.method == "POST":
            posts.append(address)
        body = pages.get(address) or page("not found")
        if isinstance(body, list):  # (its answers in turn)
            pages[address], body = body[1:] if len(body) > 1 else body, body[0]
        await route.fulfill(status=200, content_type="text/html", body=body)

    async def go():
        await srv.browser.page()
        await srv.browser._ctx.route("https://**.example/**", answer)
        a.start()
        try:
            r = a.enqueue(job, submit=True)
            for n in range(carries + 1):
                if n:
                    if opens == "closed" and n == 1:
                        await r.page.close()
                    elif opens and n == 1:
                        await r.page.goto(SITE + opens)
                    a.resume(job)
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
                ends.append(r.code if r.status == "needs_you" else r.status)
                if r.status != "needs_you":
                    break
            return r
        finally:
            await a.stop()

    r = run(go())
    sent = [" another job's"] * ("/others" in posts) + [" twice"] * (posts.count(first[1]) > 1)
    return " > ".join(ends) + "".join(sent), r, posts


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

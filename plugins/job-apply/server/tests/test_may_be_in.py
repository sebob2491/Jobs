"""Where autopilot's rules and those on a page after a step's press that may have sent the application meet: one idea of
"it may have gone in", whoever's job it is and whoever pressed. The cases, each with its test below:

| after a step's button that may have sent it                      | the desk                                         |
|------------------------------------------------------------------|--------------------------------------------------|
| autopilot's job; the page has only another job's Apply           | never presses it; asks; a restart asks too       |
| autopilot's job; the way on leads to a job that page listed      | fills in nothing there; asks; a restart asks too |
| ... then the person's Carry on with the tab on a form            | goes on there; what may send it is theirs        |
| the same, taken up again by the desk itself (no Carry on)        | asks still: no word of the person's              |
| the person pressed that button themselves, in the desk's window  | the same, said as their press                    |
| ... on a way on the desk pressed after it                        | the same: another job's page is not filled in    |
| the person's Submit on the card of a step left to them           | the same: never "still there", nor pressed after |
"""

from __future__ import annotations

import asyncio

import pytest

from test_autopilot import STEP, THANKED, _form, needs_browser, next_start, one_pass, sending
from test_first_step import SAID, begin
from test_hands import Site, as_its_filled, goes, page
from test_step_that_sends import SIMILAR, others, step

from job_apply import pipeline
from job_apply.pipeline import Applier, Run

ON_IT = "<html><body><h1>Nearly there</h1><p>Our team is on it.</p>{}" + SIMILAR + "</body></html>"
ON = '<a href="/next">Continue</a>'
THEIRS, POSTED = f"{STEP}/others", f"{STEP}/posted"
OWN = "/apply/1/again"


def taken(srv, job_apply_home, monkeypatch, own: str = "", way: str = "", who: str = "autopilot"):
    """A job that may be sent by itself, a first one checked: its step's Continue leads to a page that lists another
    job (`way`: its way on, to that job's form); `own`: this job's form as the person opens it again."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts = sending(srv, job_apply_home).applier, []
    pages = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"), ("POST", POSTED): ON_IT.format(way),
             f"{STEP}/next": others("Process Tech"), f"{STEP}/apply/2": others("Apply: Process Tech"),
             f"{STEP}{OWN}": own, ("POST", f"{STEP}/sent"): THANKED}
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by=who))
    return one, a, pages, posts, r


def asked_after_a_restart(srv, one: int) -> None:
    """The next start fills nothing again, and says that a step's button may have sent it: no Submit was pressed."""
    after = next_start(srv)
    assert not after.tasks and after.runs[one].need == "check_submit"
    assert after.runs[one].reason == pipeline.RESTART_MAYBE


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_only_another_jobs_apply_left_on_the_page(srv, job_apply_home, monkeypatch, who):
    one, a, pages, posts, r = taken(srv, job_apply_home, monkeypatch, who=who)
    assert posts == [POSTED] and (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert "I pressed \u201cContinue\u201d" in r.reason and "another job's Apply" in r.reason, r.reason
    asked_after_a_restart(srv, one)


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_the_way_on_led_to_another_job(srv, job_apply_home, monkeypatch, who):
    one, a, pages, posts, r = taken(srv, job_apply_home, monkeypatch, way=ON, who=who)
    assert posts == [POSTED] and (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert "another job's page (\u201cProcess Tech\u201d)" in r.reason and "yours to press" in r.reason, r.reason
    a.send_the_next(0)
    asked_after_a_restart(srv, one)


@needs_browser
@pytest.mark.parametrize("who, button, sent, ends", [
    ("autopilot", "Submit application", [], "ready"), ("person", "Submit application", [], "ready"),
    # (what may be its Submit is as theirs as one that says so; for the person's job a step is pressed as ever)
    ("autopilot", "Continue", [], "ready"), ("person", "Continue", [f"{STEP}/sent"], "needs_you")])
def test_carry_on_from_there_leaves_its_submit_to_the_person(srv, job_apply_home, monkeypatch, who, button, sent, ends):
    """Their Carry on with this job's form in the tab: the desk fills it, and presses nothing that may send it, whatever
    a first one checked allows; "Submit, and send the next ones for me" doesn't turn it to being sent; and a restart
    never fills it again."""
    own = step("Apply: Field Service Engineer", "/sent", "First Name", "Last Name", button=button)
    one, a, pages, posts, r = taken(srv, job_apply_home, monkeypatch, own=own, way=ON, who=who)

    async def opened():
        await r.page.goto(f"{STEP}{OWN}")

    del posts[:]
    r = one_pass(srv, a, pages, posts, lambda: a.resume(one), after=opened)
    assert (posts, r.status) == (sent, ends) and not r.submit, (r.reason, r.log)
    a.send_the_next(0)
    assert not r.submit
    if not sent:
        assert "check your email or the site" in r.reason and (SAID in r.reason) is (button == "Continue"), r.reason
        assert "until you have checked a first application" not in r.reason, r.reason
        asked_after_a_restart(srv, one)
        r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
        assert posts == [f"{STEP}/sent"] and r.status == "submitted", (r.reason, r.log)


@pytest.mark.parametrize("word", [True, False])
def test_only_their_carry_on_is_a_word_to_go_on_there(srv, monkeypatch, word):
    """The tab found on the first step again as a pass begins: gone on with after their Carry on, never where the desk
    took the job up by itself (a bot check passed on the way, say)."""
    a, r = Applier(srv), Run(1, "Field Service Engineer", "Acme Fab", by="autopilot", submit=True)
    form = {"url": f"{STEP}/apply/1", "headings": ["Your details"], "actions": [{"id": "b", "text": "Next"}],
            "fields": [{"id": "f", "kind": "text", "label": "First Name", "value": ""}]}
    a._may_send(r, form, "Next")
    r.said_in, r.maybe_theirs = "application sent", word
    monkeypatch.setattr(a, "_bring_forward", lambda run: asyncio.sleep(0))
    led = asyncio.run(a._led_off(r, pipeline._Pass(began=0.0), form, ""))
    assert led is not word and r.submit is not word and r.pressed_before


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("way", ["", ON])
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_their_own_press_led_there(srv, job_apply_home, who, way):
    """The person presses the step's button themselves as the desk is about to: what it led to is read as after a press
    of the desk's, and said as theirs."""
    site = Site({"/apply/1": page().replace("Submit Application", "Continue"),
                 "POST /sent": ON_IT.format(way), "/next": others("Process Tech"),
                 "/apply/2": others("Apply: Process Tech")}, {"/sent": 1})

    async def person(srv, a):
        tab = await as_its_filled(srv)
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, who, person)
    assert [path for path, _ in site.posts] == ["/sent"], (site.posts, r.log)
    assert (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert ("another job's page" if way else "You pressed \u201cContinue\u201d yourself") in r.reason, r.reason
    assert "I pressed" not in r.reason, r.reason
    asked_after_a_restart(srv, r.job_id)


@needs_browser
@pytest.mark.parametrize("apply", ["a link", "a button"])
def test_the_persons_submit_of_a_step_left_to_them_led_there(srv, job_apply_home, monkeypatch, apply):
    """Before a first one is checked the step waits for them; their Submit on its card presses it. The other job's Apply
    on the page after it is no form "still there", nor a way on after their Carry on."""
    one, a = begin(srv, job_apply_home, monkeypatch)
    there = ON_IT.format("") if apply == "a link" else ON_IT.format("").replace(
        '<a href="/apply/2">Apply now</a>', '<form action="/apply/2"><button type="submit">Apply now</button></form>')
    pages = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"), ("POST", POSTED): there,
             f"{STEP}/apply/2": others("Apply: Process Tech")}
    posts: list[str] = []
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, by="autopilot"))
    assert posts == [] and r.status == "ready" and SAID in r.reason, r.reason
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED] and (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: a.resume(one))
    assert posts == [POSTED] and r.status == "needs_you" and "/apply/2" not in r.page.url, (r.reason, r.log)

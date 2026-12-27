"""Before the person has checked a first application autopilot filled, no step's button of its jobs that may itself be
what sends one is pressed: the job waits, ready, for the person's own press."""

from __future__ import annotations

import pytest

from test_autopilot import STEP, THANKED, _form, a_desk_on, needs_browser, one_pass, step_two

from job_apply import pipeline

SAID = "whose \u201cContinue\u201d may send the application"


def begin(srv, job_apply_home, monkeypatch, checked=False, url=f"{STEP}/apply/1"):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=url, title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    return one, a_desk_on(srv, job_apply_home, checked).applier


def the_pages(first: str = "", second: str = "", url: str = f"{STEP}/apply/1") -> dict:
    site = url.rsplit("/apply", 1)[0]
    return {url: first or _form("Acme Fab", button="Continue"),
            ("POST", f"{site}/posted"): second or step_two(button="Submit Application"),
            ("POST", f"{site}/sent"): THANKED}


@needs_browser
@pytest.mark.parametrize("who, checked, pressed", [("autopilot", False, False), ("autopilot", True, True),
                                                   ("person", False, True)])
def test_a_step_that_may_send_waits_for_the_first_check(srv, job_apply_home, monkeypatch, who, checked, pressed):
    one, a = begin(srv, job_apply_home, monkeypatch, checked)
    desk = a.taken_sends.__self__.desk
    posts: list[str] = []
    r = one_pass(srv, a, the_pages(), posts, lambda: a.enqueue(one, by=who))
    assert posts == ([f"{STEP}/posted"] if pressed else []), (r.reason, r.log)
    assert r.status == "ready" and (SAID in r.reason) is not pressed, r.reason
    if not pressed:
        assert "until you have checked a first application" in r.reason
        assert not r.maybe_sent and not r.pressed_before
        # (no review page seen: it can't be the first one checked, though its own Submit is theirs to press)
        assert r.public()["at_a_step"] is True
        with pytest.raises(ValueError, match="can't be the first one you check"):
            desk._send_next(one)
        assert desk.autopilot.checked is None and r.status == "ready"
    else:
        assert r.public()["at_a_step"] is False


@needs_browser
@pytest.mark.parametrize("ends", [False, True])
def test_the_persons_submit_on_its_card_presses_that_step_once(srv, job_apply_home, monkeypatch, ends):
    """Their Submit presses the step's button. It was only a step: the card says nothing was sent, and Carry on goes on
    to the review page. It was the send: the job is applied to."""
    one, a = begin(srv, job_apply_home, monkeypatch)
    posts: list[str] = []
    pages = the_pages(second=THANKED if ends else step_two(button="Submit Application"))
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, by="autopilot"))
    assert posts == [] and r.status == "ready", r.reason
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [f"{STEP}/posted"], (r.reason, r.log)
    if ends:
        assert r.status == "submitted", r.reason
        return
    assert r.code == "not_submitted" and "nothing was sent" in r.reason, r.reason
    r = one_pass(srv, a, pages, posts, lambda: (a.resume(one), r)[1])
    assert posts == [f"{STEP}/posted"] and r.status == "ready" and SAID not in r.reason, (r.reason, r.log)


@needs_browser
@pytest.mark.parametrize("says", [
    "<h2>Step 1 of 2</h2>", "<p>Section 1/2</p>",
    '<ol><li><a href="#" aria-current="step">Contact</a></li><li>Questions</li><li>Review</li></ol>',
    # (as Phenom's older form draws it)
    '<ul role="presentation"><div><li role="button" aria-current="step">Contact</li></div><div><li role="button">Review'
    '</li></div></ul>'])
def test_a_step_its_page_says_another_follows_is_pressed_as_now(srv, job_apply_home, monkeypatch, says):
    one, a = begin(srv, job_apply_home, monkeypatch)
    posts: list[str] = []
    first = _form("Acme Fab", button="Continue").replace("<form", says + "<form", 1)
    assert says in first
    r = one_pass(srv, a, the_pages(first), posts, lambda: a.enqueue(one, by="autopilot"))
    assert posts == [f"{STEP}/posted"] and r.status == "ready" and SAID not in r.reason, (r.reason, r.log)


@needs_browser
def test_the_last_of_the_steps_a_page_counts_waits(srv, job_apply_home, monkeypatch):
    one, a = begin(srv, job_apply_home, monkeypatch)
    posts: list[str] = []
    first = _form("Acme Fab", button="Continue").replace("<form", "<h2>Step 2 of 2</h2><form", 1)
    r = one_pass(srv, a, the_pages(first, THANKED), posts, lambda: a.enqueue(one, by="autopilot"))
    assert posts == [] and r.status == "ready" and SAID in r.reason, (r.reason, r.log)


@pytest.mark.parametrize("url, button, words, left, follows", [
    ("https://acme.wd1.myworkdayjobs.com/en-US/x/job/1/apply", {"text": "Save and Continue"}, "", None, True),
    ("https://acme.csod.com/ux/ats/careersite/1/requisition/2/application", {"text": "Next"}, "", None, True),
    ("https://careers.acme-fab.example/apply", {"text": "Next"}, "", None, False),
    ("https://careers.acme-fab.example/apply", {"text": "Next", "step_follows": True}, "", None, True),
    ("https://careers.acme-fab.example/apply", {"text": "Review"}, "", None, True),
    ("https://careers.acme-fab.example/apply", {"text": "Next"}, "Page 1 of 9 jobs", None, False),
    ("https://careers.acme-fab.example/apply", {"text": "Next"}, "Section 3 of 3", None, False),
    ("https://acme.wd1.myworkdayjobs.com/apply", {"text": "Next"}, "", [], False),
    ("https://careers.acme-fab.example/apply", {"text": "Next"}, "", ["Questions", "Review"], True),
    ("https://careers.acme-fab.example/apply", {"text": "Next"}, "", ["3. Confirmation"], False),
])
def test_what_says_that_another_step_follows(url, button, words, left, follows):
    data = {"url": url, "headings": [], "frame_urls": {"": url}}
    assert pipeline._another_follows(data, {"id": "a1", **button}, words, left) is follows


def test_a_step_in_a_job_systems_frame_is_that_systems():
    data = {"url": "https://careers.acme-fab.example/apply", "headings": [],
            "frame_urls": {"f2-": "https://recruiting.ultipro.com/ACM1/JobBoard/x/Apply"}}
    assert pipeline._another_follows(data, {"id": "f2-a1", "text": "Next"}, "", None)
    assert not pipeline._another_follows(data, {"id": "a1", "text": "Next"}, "", None)

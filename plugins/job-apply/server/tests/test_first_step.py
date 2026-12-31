"""Before the person has checked a first application autopilot filled, no step's button of its jobs that may itself be
what sends one is pressed: the job waits, ready, for the person's own press."""

from __future__ import annotations

import pytest

from test_autopilot import STEP, THANKED, _form, a_desk_on, needs_browser, next_start, one_pass, sending, step_two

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
    a.auto_submit = checked
    desk._save_settings()
    r = one_pass(srv, a, the_pages(), posts, lambda: a.enqueue(one, submit=checked, by=who))
    assert posts[:1] == ([f"{STEP}/posted"] if pressed else []), (r.reason, r.log)
    assert (r.status == "submitted") is checked is (len(posts) == 2), (r.reason, r.log)
    assert checked or r.status == "ready" and (SAID in r.reason) is not pressed, r.reason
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
    assert r.public()["went_on"] is True  # (nothing is stuck: the card waits, it isn't "Stuck")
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


def _three_unconfirmed(srv, a, r):
    _sent_today(srv, a, "unconfirmed")


def _day_full(srv, a, r):
    a.taken_sends.__self__.change({"daily_cap": 3})
    _sent_today(srv, a, "confirmed")


def _employer_week(srv, a, r):
    _sent_today(srv, a, "confirmed", "Acme Fab")


def _sent_today(srv, a, state: str, company: str = "") -> None:
    t = srv.tracker()
    for n in range(3 if not company else a.per_employer_week):
        job = t.upsert({"url": f"https://careers.example.com/{n}", "title": f"Technician {n}",
                        "company": company or f"Fab {n}"})[0]["id"]
        assert t.may_press(job, "autopilot", 25, 9, a.clock()) == ""
        t.pressed(job, state)


def _turned_off(srv, a, r):
    a.auto_submit = False
    a.taken_sends.__self__.desk._save_settings()


# (what happens as its first page is filled, and what its card then says)
STOPS = {"turned off": (_turned_off, "Submit for me is off, so it waits for your Submit."),
         "paused": (lambda srv, a, r: a.pause_queue(), "You paused the queue, so it waits for your Submit."),
         "3 sends with no confirmation": (_three_unconfirmed, "the desk has stopped sending"),
         "the day's limit": (_day_full, "Today's limit of 3 is reached"),
         "the employer's limit": (_employer_week, "went to this employer in the last 7 days"),
         "tried once more by itself": (lambda srv, a, r: setattr(r, "retry_held", True), "")}


@needs_browser
@pytest.mark.parametrize("stop", [*STOPS, "off from the start", "nothing"])
def test_a_step_that_may_send_waits_wherever_a_send_by_itself_would(srv, job_apply_home, monkeypatch, stop):
    """A first one is checked, and the last step's Continue sends the application. Where autopilot's job would wait at a
    Submit, it waits there too, its card saying why; the person's Submit then sends it."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts, submit = sending(srv, job_apply_home).applier, [], stop != "off from the start"
    if not submit:
        _turned_off(srv, a, None)
    happens, says = STOPS.get(stop, (None, STOPS["turned off"][1]))
    fills = a._autofill

    async def autofill(run, *args, **kwargs):
        done = await fills(run, *args, **kwargs)
        if happens is not None:
            happens(srv, a, run)
        return done

    monkeypatch.setattr(a, "_autofill", autofill)
    pages = the_pages(second=THANKED)
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=submit, by="autopilot"))
    if stop == "nothing":
        assert posts == [f"{STEP}/posted"] and r.code == "check_submit", (r.reason, r.log)
        return
    assert posts == [] and r.status == "ready" and SAID in r.reason, (r.reason, r.log)
    assert says in r.reason, r.reason
    assert "until you have checked a first application" not in r.reason and "review page" not in r.reason, r.reason
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [f"{STEP}/posted"] and r.status == "submitted", (r.reason, r.log)


@needs_browser
def test_a_job_filled_again_after_a_restart_waits_at_a_step_that_may_send(srv, job_apply_home, monkeypatch):
    """Its card says it waits for their Submit: so it does, whatever its last button reads."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    r = a.enqueue(one, submit=True, by="autopilot")
    a.tasks.clear()
    r.status, r.started = "running", True
    a._save_queue()
    after, posts = next_start(srv), []
    r = after.runs[one]
    assert r.status == "queued" and "waits for your Submit" in r.reason
    r = one_pass(srv, after, the_pages(second=THANKED), posts, lambda: r)
    assert posts == [] and r.status == "ready" and SAID in r.reason, (r.reason, r.log)


def test_the_one_more_try_brings_no_submit_of_theirs_with_it(srv, job_apply_home):
    """Their Submit of a step was for the application the closed browser took: filled again, it waits for them anew."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    r = a.enqueue(one, submit=True, by="autopilot")
    a.tasks.clear()
    r.status, r.again_at, r.step_theirs = "failed", 1.0, ("a step",)
    a._again_due()
    assert r.status == "queued" and not r.step_theirs and a._left_to_them(r)[0]


NO_WORD = "<html><body><h1>All done, Sam</h1><p>See you soon.</p></body></html>"


def another(srv, a, n: int, company: str) -> str:
    """Why autopilot may not send another job, of this employer, just now; "" where it may."""
    job = srv.tracker().upsert({"url": f"https://careers.example.com/other/{n}", "title": f"Technician {n}",
                                "company": company})[0]["id"]
    return srv.tracker().held(job, a.daily_cap, a.per_employer_week, a.clock())


def limits(a, cap: int = 9, per_employer: int = 9) -> None:
    a.daily_cap, a.per_employer_week = cap, per_employer


@needs_browser
@pytest.mark.parametrize("ends", [THANKED, NO_WORD])
def test_a_step_that_may_have_sent_it_counts_once_as_a_submit_does(srv, job_apply_home, monkeypatch, ends):
    """In the day's limit, the employer's, and the stop after 3 sends with no confirmation; over a restart too, until
    the person says what came of it."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    a, posts, t = sending(srv, job_apply_home).applier, [], srv.tracker()
    r = one_pass(srv, a, the_pages(second=ends), posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [f"{STEP}/posted"] and r.status == "needs_you", (r.reason, r.log)
    for desk in (a, next_start(srv), next_start(srv)):
        assert desk.runs[one].need == "check_submit" or ends is NO_WORD and desk is a, desk.runs[one].reason
        assert [s["job_id"] for s in t.sends()] == [one] and t.unsure(a.clock()) == 1
        limits(desk, cap=1)
        assert another(srv, desk, 1, "Fab 1") == "day_full"
        limits(desk, cap=2, per_employer=1)
        assert another(srv, desk, 1, "Fab 1") == "" and another(srv, desk, 2, "Acme Fab") == "employer_week"
        limits(desk, cap=2, per_employer=2)
        assert another(srv, desk, 2, "Acme Fab") == ""
    _sent_today(srv, a, "unconfirmed", "Fab 2")  # (two more)
    limits(a)
    assert another(srv, a, 1, "Fab 1") == "unconfirmed"
    srv.update_job(one, status="applied")  # (they checked: it went in)
    assert another(srv, a, 1, "Fab 1") == ""


@needs_browser
@pytest.mark.parametrize("last", ["Submit Application", "Submit"])
def test_a_step_that_sent_nothing_counts_for_nothing_and_a_submit_after_it_once(srv, job_apply_home, monkeypatch,
                                                                                last):
    """With one application a day allowed, a two-step one still goes, and counts once; while it is only waiting on a
    question at its second step, it doesn't count."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    desk, posts, t = sending(srv, job_apply_home), [], srv.tracker()
    a = desk.applier
    limits(a, cap=1, per_employer=1)
    seen, real = [], t.may_press

    def may_press(*args):
        seen.append([s["state"] for s in t.sends()])
        return real(*args)

    monkeypatch.setattr(t, "may_press", may_press)
    pages = the_pages(second=step_two("What is your favorite tool here", button=last))
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [f"{STEP}/posted"] and r.need == "questions", (r.reason, r.log)
    assert t.unsure(a.clock()) == 0
    if last != "Submit":  # (its page says nothing of which one it is: in doubt it holds its place)
        assert another(srv, a, 1, "Fab 1") == ""

    def answered():
        desk.answer(one, [{"label": q["label"], "value": "A torque wrench", "remember": False} for q in r.questions])
        return r

    r = one_pass(srv, a, pages, posts, answered)
    assert posts == [f"{STEP}/posted", f"{STEP}/sent"] and r.status == "submitted", (r.reason, r.log)
    (row,) = t.sends()
    assert (row["state"], row["auto_state"]) == ("confirmed", "confirmed") and seen[0] in (["taken"], ["step"]), seen
    assert t.unsure(a.clock()) == 0 and another(srv, a, 1, "Fab 1") == "day_full"


@needs_browser
def test_the_persons_own_press_of_a_step_counts_as_theirs(srv, job_apply_home):
    """At the employer in its 7 days, and in no limit of autopilot's own sends, as their Submit does."""
    from test_hands import Site, as_its_filled, goes, page

    site = Site({"/apply/1": page().replace("Submit Application", "Continue"), "POST /sent": NO_WORD}, {"/sent": 1})
    kept = []

    async def person(srv, a):
        kept.append(a)
        tab = await as_its_filled(srv)
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, "autopilot", person)
    assert len(site.sent()) == 1 and r.status == "needs_you", (r.reason, r.log)
    a, (row,) = kept[0], srv.tracker().sends()
    assert (row["by"], row["state"], row["auto_state"]) == ("person", "step", "")
    limits(a, cap=1, per_employer=1)
    assert another(srv, a, 1, "Fab 1") == "" and another(srv, a, 2, "Acme Fab") == "employer_week"


def test_a_step_not_kept_in_the_ledger_is_not_pressed(srv, job_apply_home, monkeypatch):
    import sqlite3

    from job_apply.tracker import Tracker

    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    r = a.enqueue(one, submit=True, by="autopilot")

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Tracker, "step_pressed", locked)
    with pytest.raises(pipeline._NotKept):
        a._may_send(r, {"url": f"{STEP}/apply/1", "fields": [], "headings": []}, "Continue")
    assert not r.maybe_sent

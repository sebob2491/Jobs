"""What is asked again right before a step's button that may send the application is pressed, what such a press counts
for, and whose the next one is: one the page says another step follows is no send; a job that may have gone in is
never sent a second time by the desk, whoever's it is."""

from __future__ import annotations

import asyncio

import pytest

from test_autopilot import (NO_WORDS, STEP, THANKED, TURNED_DOWN, _form, _serve, needs_browser, next_start, noticed,
                            one_pass, run, sending, step_two, until)
from test_first_step import SAID, _turned_off, limits
from test_learned import DAY, WORDS

from job_apply import learned, pipeline
from job_apply.pipeline import WENT_ON_SAYS

FIRST, POSTED, SENT = f"{STEP}/apply/1", f"{STEP}/posted", f"{STEP}/sent"
BOT = ('<html><head><title>Just a moment...</title></head><body><h1>Verify you are human</h1><p>Checking your browser '
       'before accessing the site.</p><div class="cf-turnstile"></div></body></html>')
BROKEN = "<html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1></body></html>"
UNSAID = _form("Acme Fab", button="Continue")
ONE_OF_FOUR = UNSAID.replace("<form", "<p>Step 1 of 4</p><form", 1)
WHO = pytest.mark.parametrize("who", ["autopilot", "person"])


@pytest.fixture
def one(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 0)
    return srv.add_job(url=FIRST, title="Field Service Engineer", company="Acme Fab")["job"]["id"]


def first(then: str = THANKED, page: str = "") -> dict:
    return {FIRST: page or _form("Acme Fab", button="Continue"), ("POST", POSTED): then, ("POST", SENT): THANKED}


# ------------------------------------------------------------------ asked at the press itself
@needs_browser
@WHO
@pytest.mark.parametrize("how", ["skipped", "not_interested"])
def test_turned_down_while_a_step_is_saved_the_last_continue_is_never_pressed(srv, job_apply_home, one, how, who):
    a = sending(srv, job_apply_home).applier

    class Posts(list):
        def append(self, url):
            super().append(url)
            if url == POSTED:
                TURNED_DOWN[how](srv, one)

    posts = Posts()
    r = one_pass(srv, a, first(step_two()), posts, lambda: a.enqueue(one, submit=True, by=who))
    assert (list(posts), r.status) == ([POSTED], "skipped"), (r.reason, r.log)


SENDS = 'fetch("/sent",{method:"POST"}).then(r=>r.text()).then(t=>document.body.innerHTML=t)'
LEARNED = ('<html><head><title>Apply</title></head><body><h1>Your experience</h1><label for="fn">First Name *</label>'
           f'<input id="fn" required><button type="button" onclick=\'{SENDS}\'>{WORDS}</button></body></html>')
TRUTH = ("<html><head><title>Statement of Truth</title></head><body><h1>Statement of Truth</h1><p>I certify that the "
         "information in this application is true, correct and complete to the best of my knowledge.</p>"
         f"<button type=\"button\" onclick='{SENDS}'>I Accept</button> <button type=\"button\">I Decline</button>"
         "</body></html>")


@needs_browser
@WHO
@pytest.mark.parametrize("press", ["a step", "learned", "an attestation", "a notice"])
@pytest.mark.parametrize("what", ["turned down", "turned off", ""])
def test_each_press_that_may_send_asks_right_before_it(srv, job_apply_home, monkeypatch, one, press, what, who):
    """Said after the step was judged, a moment before its button is pressed. (`what` "": nothing said, and it goes.)"""
    a = sending(srv, job_apply_home).applier
    monkeypatch.setattr(pipeline, "_on_taleo", lambda url: True)
    pages = {"a step": first(), "learned": first(page=LEARNED), "an attestation": first(TRUTH),
             "a notice": first(page=noticed("privacy", "<h1>Thank you for applying</h1>"))}[press]
    before = [POSTED] if press == "an attestation" else []
    asks = press in ("an attestation", "a notice")  # (the Continue before it may have sent it: that is said first)
    real, posts = a._theirs_first, []

    async def theirs_first(r, data, button, *typing):
        out = await real(r, data, button, *typing)
        if what and button["text"] == {"learned": WORDS, "an attestation": "I Accept", "a notice": "I Agree"}.get(
                press, "Continue"):
            TURNED_DOWN["skipped"](srv, one) if what == "turned down" else _turned_off(srv, a, None)
        return out

    async def learn():
        await srv.browser.goto(FIRST)
        key = pipeline._learn_page_key(await srv.inspect_form(include_dropdown_options=False))
        assert learned.remember(learned.place_key(FIRST, "Acme Fab"), "company_site", key, WORDS, DAY)

    monkeypatch.setattr(a, "_theirs_first", theirs_first)
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by=who),
                 after=learn if press == "learned" else None)
    if not what or what == "turned off" and who == "person":  # (their own job's steps go on without the switch)
        assert len(posts) == len(before) + 1 and r.need == "check_submit", (posts, r.reason, r.log)
        return
    assert posts == before, (r.reason, r.log)
    assert what == "turned off" or (r.need == "check_submit" if asks else r.status == "skipped"), (r.reason, r.log)
    assert what == "turned down" or r.status in ("ready", "needs_you"), (r.reason, r.log)


@needs_browser
def test_two_jobs_that_meet_at_the_press_send_one_where_one_is_the_limit(srv, job_apply_home, monkeypatch, one):
    a, posts, met, gate = sending(srv, job_apply_home).applier, [], [], asyncio.Event()
    other = "https://careers.beta-fab.example"
    two = srv.add_job(url=f"{other}/apply/2", title="Process Tech", company="Beta Fab")["job"]["id"]
    pages = {**first(), f"{other}/apply/2": _form("Beta Fab", button="Continue"), ("POST", f"{other}/posted"): THANKED}
    a.jobs_at_once = 3
    limits(a, cap=1)
    real = a._waits_first

    async def both(r, *args):
        out = await real(r, *args)
        if not out:
            met.append(r.job_id)
            if len(met) == 2:
                gate.set()
            await asyncio.wait_for(gate.wait(), 30)
        return out

    async def go():
        await _serve(srv, pages, posts)
        a.start()
        try:
            runs = [a.enqueue(j, submit=True, by="autopilot") for j in (one, two)]
            await until(lambda: all(r.status not in ("queued", "running") and r.job_id not in a._slots for r in runs))
            return runs
        finally:
            await a.stop()

    monkeypatch.setattr(a, "_waits_first", both)
    runs = run(go())
    assert sorted(met[:2]) == [one, two] and len(posts) == 1, [(r.reason, r.log) for r in runs]
    assert [r for r in runs if r.status == "ready" and "limit of 1 is reached" in r.reason], [r.reason for r in runs]


@needs_browser
@pytest.mark.parametrize("off", ["the switch", "paused"])
def test_a_send_stopped_after_the_step_was_judged_presses_nothing(srv, job_apply_home, monkeypatch, one, off):
    a, posts = sending(srv, job_apply_home).applier, []
    real = a._waits_first

    async def judged(*args):
        out = await real(*args)
        a.pause_queue() if off == "paused" else _turned_off(srv, a, None)
        return out

    monkeypatch.setattr(a, "_waits_first", judged)
    r = one_pass(srv, a, first(), posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [] and r.status == "ready" and SAID in r.reason, (r.reason, r.log)


# ------------------------------------------------------------------ what such a press counts for
@needs_browser
@pytest.mark.parametrize("page, sends", [(ONE_OF_FOUR, 0), (UNSAID, 1)], ids=["1 of 4", "unsaid"])
def test_a_step_its_page_says_isnt_the_last_counts_as_no_send(srv, job_apply_home, one, page, sends):
    """A bot check after it: no send, confirmed or not, in the limits and after a restart; filled again by nobody but
    the person all the same."""
    a, posts, t = sending(srv, job_apply_home).applier, [], srv.tracker()
    r = one_pass(srv, a, first(NO_WORDS, page), posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [POSTED] and r.status == "needs_you", (r.reason, r.log)
    for desk in (a, next_start(srv), next_start(srv)):
        assert t.unsure(a.clock()) == sends and t.send_state(one) == ("step" if sends else "taken")
        assert desk is a or not desk.tasks and desk.runs[one].need == "check_submit"


@needs_browser
def test_three_bot_checks_after_a_step_that_isnt_the_last_never_stop_the_sending(srv, job_apply_home, one):
    desk = sending(srv, job_apply_home)
    a, posts = desk.applier, []
    for n in range(3):
        site = f"https://careers.fab-{n}.example"
        job = srv.add_job(url=f"{site}/apply/1", title=f"Technician {n}", company=f"Fab {n}")["job"]["id"]
        r = one_pass(srv, a, {f"{site}/apply/1": ONE_OF_FOUR, ("POST", f"{site}/posted"): BOT}, posts,
                     lambda j=job: a.enqueue(j, submit=True, by="autopilot"))
        assert r.need == "bot_check", (r.reason, r.log)
    assert len(posts) == 3 and srv.tracker().unsure(a.clock()) == 0
    r = one_pass(srv, a, {FIRST: _form("Acme Fab")}, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert r.status == "submitted", (r.reason, r.log)


def test_an_earlier_press_that_may_have_sent_it_still_counts(srv, job_apply_home, one):
    a, data = sending(srv, job_apply_home).applier, {"url": FIRST, "fields": [], "headings": []}
    r = a.enqueue(one, submit=True, by="autopilot")
    a._may_send(r, data, "Continue", follows=True)
    assert srv.tracker().send_state(one) == "taken" and r.may_have_sent
    a._may_send(r, data, "Continue")
    a._may_send(r, data, "Continue", follows=True)
    assert srv.tracker().send_state(one) == "step"


# ------------------------------------------------------------------ whose the next step is
@needs_browser
@pytest.mark.parametrize("says", ["", "<p>Step 2 of 3</p>"])
def test_the_persons_submit_of_a_step_is_for_that_step_alone(srv, job_apply_home, one, says):
    """The next one that may send waits for them again; one whose page says that another follows still goes on."""
    a, posts = sending(srv, job_apply_home).applier, []
    _turned_off(srv, a, None)
    last = _form("Acme Fab", action="/last", button="Continue").replace("First Name", "Middle Name").replace(
        "Last Name", "Preferred Name").replace("Apply: ", "Names: ")
    pages = {**first(step_two().replace("<form", says + "<form", 1)), ("POST", SENT): last}
    one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=False, by="autopilot"))
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED] and r.reason.startswith(WENT_ON_SAYS), (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: a.resume(one))
    if says:
        assert posts == [POSTED, SENT], (r.reason, r.log)
        return
    assert posts == [POSTED] and r.status == "ready" and SAID in r.reason, (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED, SENT] and r.reason.startswith(WENT_ON_SAYS), (r.reason, r.log)


@needs_browser
@pytest.mark.parametrize("error", ['<div role="alert" class="error">Please enter a valid last name.</div>', ""])
@pytest.mark.parametrize("carry_on", [False, True])
def test_a_step_the_site_turned_down_is_pressed_by_their_next_submit(srv, job_apply_home, one, error, carry_on):
    a, posts = sending(srv, job_apply_home).applier, []
    _turned_off(srv, a, None)
    pages = first(_form("Acme Fab", action="/sent", button="Continue").replace("<form", error + "<form", 1))
    one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=False, by="autopilot"))
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED] and r.code == "submit_failed" and "no confirmation" not in r.reason, (r.reason, r.log)
    assert ("valid last name" in r.reason) is bool(error) is not r.pressed_before
    assert srv.tracker().send_state(one) == ("taken" if error else "unconfirmed")

    async def fixed():
        await r.page.fill("#fn", "Sam")
        await r.page.fill("#ln", "Rivera")
        await r.page.evaluate("document.querySelector('[role=alert]')?.remove()")

    if carry_on and not error:  # (it can't be told whether that one went: theirs to press again)
        r = one_pass(srv, a, pages, posts, lambda: a.resume(one), after=fixed)
        assert posts == [POSTED] and r.status == "ready", (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: (a.resume if carry_on and error else a.submit_now)(one), after=fixed)
    assert posts == [POSTED, SENT], (r.reason, r.log)
    assert r.status == "submitted" or carry_on and r.need == "check_submit", (r.reason, r.log)


@needs_browser
def test_a_step_that_led_to_its_review_page_is_said_so(srv, job_apply_home, one):
    a, posts = sending(srv, job_apply_home).applier, []
    _turned_off(srv, a, None)
    pages = first('<html><body><h1>Review your application</h1><p>First Name: Sam</p><form method="post" '
                  'action="/sent"><button>Submit Application</button></form></body></html>')
    one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=False, by="autopilot"))
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED] and r.reason.startswith(WENT_ON_SAYS), (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: a.resume(one))
    assert r.status == "ready" and "no confirmation" not in r.reason, (r.reason, r.log)
    r = one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [POSTED, SENT] and r.status == "submitted", (r.reason, r.log)


# ------------------------------------------------------------------ one that may have gone in is never sent twice
@needs_browser
@WHO
@pytest.mark.parametrize("cut", ["killed", "browser", "killed before the press"])
def test_a_job_filled_again_after_a_step_that_may_have_sent_it_waits_for_their_submit(srv, job_apply_home, one, cut,
                                                                                    who):
    a, kept, posts = sending(srv, job_apply_home).applier, [], []

    class Posts(list):
        def append(self, url):
            kept.append(pipeline.queue_path().read_text(encoding="utf-8"))
            posts.append(url)
            if cut == "browser":
                asyncio.get_running_loop().create_task(srv.browser._ctx.close())

    if cut == "killed before the press":
        r = a.enqueue(one, submit=True, by=who)
        a.tasks.clear()
        r.status, r.started = "running", True
        a._save_queue()
    else:
        r = one_pass(srv, a, first(), Posts(), lambda: a.enqueue(one, submit=True, by=who))
        assert posts == [POSTED]
        if cut == "browser":
            assert (r.status, r.need) == ("needs_you", "check_submit"), (r.reason, r.log)
        else:
            pipeline.queue_path().write_text(kept[0], encoding="utf-8")
    if cut != "browser":
        a = next_start(srv)
        assert a.runs[one].need == {"killed": "check_submit"}.get(cut, "restarted" if who == "person" else "")
    n = len(posts)
    r = one_pass(srv, a, first(), posts, lambda: a.resume(one))
    assert len(posts) == n and r.status == "ready" and SAID in r.reason, (r.reason, r.log)
    r = one_pass(srv, a, first(), posts, lambda: a.submit_now(one))
    assert len(posts) == n + 1 and r.status == "submitted", (r.reason, r.log)


@needs_browser
@WHO
@pytest.mark.parametrize("page", [ONE_OF_FOUR, UNSAID], ids=["1 of 4", "unsaid"])
def test_a_sites_error_after_a_step_that_may_send_is_never_tried_again_by_itself(srv, job_apply_home, monkeypatch, one,
                                                                                who, page):
    """The person's own job neither, but where its page said that another step follows. Their Carry on presses nothing
    again on the error's page."""
    monkeypatch.setattr(pipeline, "_retry_after", lambda: 600.0)
    a, posts = sending(srv, job_apply_home).applier, []
    r = one_pass(srv, a, first(BROKEN, page), posts, lambda: a.enqueue(one, submit=True, by=who))
    tried = who == "person" and page is ONE_OF_FOUR
    assert r.code == "site_error" and bool(r.retry_at) is tried, (r.reason, r.log)
    assert ("may have sent it" in r.reason) is not tried, r.reason
    if not tried:
        r = one_pass(srv, a, first(BROKEN, page), posts, lambda: a.resume(one))
        assert posts == [POSTED] and r.code == "site_error" and not r.retry_at, (r.reason, r.log)

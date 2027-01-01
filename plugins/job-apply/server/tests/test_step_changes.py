"""A step that isn't as the desk filled it any more when its button is about to be pressed: a bot check over it, its
answers gone (the page loaded again, went back, or emptied its boxes) or another step in its place, looked at and filled
again; or its boxes asking something else, the person's. Never pressed so. And what a form does with its answers by
itself (a card, a chip, a box that goes) is never taken for that: nothing is typed twice, and nothing stops."""

import ast
import asyncio
import re
from pathlib import Path

import pytest
from conftest import browser_available, fixture_url, run
from test_at_the_press import FIRST, POSTED, SENT, sending
from test_autopilot import one_pass
from test_pipeline import manage_accounts, saved_password, state, until

import job_apply.pipeline as pipeline
from job_apply.browser import ChallengeOver
from job_apply.pipeline import READY_SOURCED, Applier

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
FULL = ["one First Name=Sam|Last Name=Rivera", "two Phone=480-555-0123|City=Chandler"]


def _through(srv, query: str, then=None, page="step-changes", presses=True):
    """A mock filled by the desk: the run, and each press the page it ended on saw, with its boxes (or all it saw)."""
    job = srv.add_job(url=fixture_url(f"site/{page}.html") + "?" + query, title="Field Service Engineer",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), timeout=120, about=state(r))
            if then is not None:
                applier.resume(job["id"])
                await until(lambda: r.status not in ("queued", "running"), timeout=120, about=state(r))
            ev = await r.page.evaluate("() => window.ev")
            if not presses:
                return r, ev
            return r, [said.removeprefix("press ") for _, said in ev if said.startswith("press ")]
        finally:
            await applier.stop()

    return run(go())


# ------------------------------------------------------------------ a bot check
@pytest.mark.real_waits
@pytest.mark.parametrize("how", ["captcha", "beside"])
def test_a_challenge_drawn_after_the_step_was_filled_is_never_pressed_under(srv, monkeypatch, job_apply_home, how):
    """Drawn once the step was read and filled, over its button or beside it: the job waits for the person."""
    drew = []
    real = Applier._theirs_first

    async def draws_it(self, r, data, button, *typing):
        out = await real(self, r, data, button, *typing)
        if not drew:
            drew.append(await r.page.evaluate("(how) => over[how]()", how))
        return out

    monkeypatch.setattr(Applier, "_theirs_first", draws_it)
    r, pressed = _through(srv, "from2")
    assert (r.status, r.code) == ("needs_you", "bot_check"), (r.reason, r.log)
    assert pressed == [], (pressed, r.log)


COVERED = """<!doctype html><h1>Contact</h1><button type=button id=b onclick="window.pressed = true">Continue</button>
<div style="position:fixed;inset:0;background:#fff">%s</div>"""
CHALLENGE = '<iframe title="recaptcha challenge expires in two minutes" style="width:400px;height:500px"></iframe>'


@pytest.mark.real_waits
@pytest.mark.parametrize("over, taken", [
    (CHALLENGE, False),
    ('<iframe title="hCaptcha widget" style="width:120px;height:100px"></iframe>', False),
    ("<p>Loading</p>", True)], ids=["a challenge", "a small one", "a screen"])
def test_a_button_under_a_check_is_never_clicked_directly(srv, over, taken):
    """The direct click that goes in where something covers a button (a banner, a screen that stays) never does under a
    check that the person is one."""
    async def go():
        page = await srv.browser.page()
        await page.set_content(COVERED % over)
        button = (await srv.inspect_form())["actions"][0]["id"]
        try:
            await srv.browser.click(button)
        except ChallengeOver as e:
            return str(e), await page.evaluate("!!window.pressed")
        return "", await page.evaluate("!!window.pressed")

    said, pressed = run(go())
    assert pressed is taken and ("CAPTCHA" in said) is not taken, (said, pressed)


@pytest.mark.real_waits
def test_a_challenge_beside_a_button_keeps_it_from_a_click(srv):
    async def go():
        page = await srv.browser.page()
        await page.set_content(COVERED.replace("inset:0", "top:200px") % CHALLENGE)
        button = (await srv.inspect_form())["actions"][0]["id"]
        with pytest.raises(ChallengeOver):
            await srv.browser.click(button)
        return await page.evaluate("!!window.pressed")

    assert not run(go())


def _stopped_for_a_check(srv, url: str, click=None, seconds: float = 0):
    """The desk at a page, and for `seconds` more: the run, and how many buttons it went to press."""
    job, tries = srv.add_job(url=url, title="Field Service Engineer", company="Example Fab")["job"], []
    applier, real = Applier(srv), srv.browser.click

    async def counted(*args, **how):
        tries.append(args)
        if click is not None:
            raise click
        return await real(*args, **how)

    srv.browser.click = counted

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), timeout=120, about=state(r))
            await asyncio.sleep(seconds)
            return r, len(tries)
        finally:
            del srv.browser.click
            await applier.stop()

    return run(go())


def test_a_cookie_banner_beside_a_challenge_ends_as_the_bot_check(srv, job_apply_home, tmp_path):
    """Its Deny is not pressed beside a check, and that is no error: the job waits for the person to pass it."""
    page = (Path(__file__).parent / "fixtures/site/cookie-deny.html").read_text(encoding="utf-8")
    (tmp_path / "cookies.html").write_text(page.replace("</body>", f"<div style='position:fixed;right:0;bottom:0'>"
                                                        f"{CHALLENGE}</div></body>"), encoding="utf-8")
    r, _ = _stopped_for_a_check(srv, (tmp_path / "cookies.html").as_uri())
    assert (r.status, r.need, r.code) == ("needs_you", "bot_check", "bot_check"), (r.status, r.reason, r.log)


def test_a_check_met_at_every_press_ends_as_the_bot_check(srv, job_apply_home):
    """One the page reading doesn't see: looked at again once, then the person's, and never pressed round and round."""
    r, tries = _stopped_for_a_check(srv, fixture_url("site/step-changes.html") + "?from2", ChallengeOver("one"), 3)
    assert (r.status, r.need, r.code) == ("needs_you", "bot_check", "bot_check"), (r.status, r.reason, r.log)
    assert tries == 2, (tries, r.log)


def test_a_check_that_passes_by_itself_on_two_steps_stops_neither(srv, monkeypatch, job_apply_home):
    """One look's check before each step's press, gone at the next look: each step is looked at again, then pressed."""
    seen, on = set(), []
    real, look = Applier._theirs_first, srv.browser.challenge_showing

    async def comes_up(self, r, data, button, *typing):
        out = await real(self, r, data, button, *typing)
        if (step := str(data.get("headings"))) not in seen:
            seen.add(step)
            on.append(step)
        return out

    async def showing():
        return bool(on and on.pop()) or await look()

    monkeypatch.setattr(Applier, "_theirs_first", comes_up)
    monkeypatch.setattr(srv.browser, "challenge_showing", showing)
    r, ev = _through(srv, "case=goes&steps=3&stay", page="step-folds", presses=False)
    assert r.status == "ready" and len(seen) >= 3, (r.status, r.reason, r.log)
    assert len([s for s in ev if s.startswith("press")]) == 3, ev


@pytest.mark.parametrize("first", [ChallengeOver("one"), KeyError("Nothing clickable matches 'x'")])
def test_a_check_met_anywhere_else_never_fails_the_job(srv, monkeypatch, job_apply_home, first):
    """One that comes up out of a lap (an account's step, a note): the pass begins again, and stops for it there."""
    raised = [ChallengeOver("two"), first]

    async def met(self, r, ps, lap):
        raise raised.pop()

    monkeypatch.setattr(Applier, "_form_lap", met)
    r, _ = _stopped_for_a_check(srv, fixture_url("site/step-changes.html") + "?from2")
    assert (r.status, r.need, r.code) == ("needs_you", "bot_check", "bot_check"), (r.status, r.reason, r.log)
    assert not raised


@pytest.mark.parametrize("at", ["forgot", "reset"])
def test_a_check_met_on_a_password_reset_is_theirs_and_the_reset_goes_on(srv, monkeypatch, job_apply_home, at):
    """On the sign-in page, the reset is still to be asked for; on the reset's own page (never driven as an
    application), their press of its button is waited on, as with its picture code."""
    saved_password(monkeypatch)
    manage_accounts(job_apply_home)
    monkeypatch.setenv("JOB_APPLY_SECRET_EMAIL_PASSWORD", "an-app-password")
    monkeypatch.setattr(pipeline.mailbox, "imap_host", lambda address: "imap.example.com")
    monkeypatch.setattr(pipeline.mailbox, "search", lambda *args, **how: None)
    before = srv.add_job(url=fixture_url("site/step1.html") + "?before", title="Technician", company="Example Fab")
    srv.tracker().update(before["job"]["id"], status="applied", note="applied by hand")
    job, met, real = srv.add_job(url=fixture_url("site/signin-forgot.html"), title="FSE", company="Example Fab"), [], \
        srv.browser.click

    async def click(target, *args, **how):
        page = srv.browser.current_tab
        if re.search("forgot" if at == "forgot" else "reset|send|continue|submit",
                     str(await page.evaluate("(id) => { const b = document.querySelector(`[data-ja-id='${id}']`); "
                                             "return b ? b.innerText || b.value : '' }", target)), re.I) \
                and ("forgot" in page.url and "sign" in page.url) is (at == "forgot"):
            met.append(target)
            raise ChallengeOver("a check")
        return await real(target, *args, **how)

    monkeypatch.setattr(srv.browser, "click", click)
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["job"]["id"])
            await until(lambda: r.status not in ("queued", "running"), timeout=90, about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert met and (r.status, r.need) == ("needs_you", "bot_check"), (met, r.reason, r.log)
    assert (r.resetting, r.reset_asked) == ((False, False) if at == "forgot" else (True, True)), r.log


def test_every_press_lets_a_check_through():
    """Each press in the pass whose own errors are caught says what it does with a check drawn over the page: none takes
    it for a button that went. (Not the code typed from an email, which waits for the person's press already.)"""
    kept = []
    for path in sorted(Path(pipeline.__file__).parent.glob("pipeline*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Try) or path.name == "pipeline_mail.py":
                continue
            presses = [c for part in node.body for c in ast.walk(part) if isinstance(c, ast.Call)
                       and isinstance(c.func, ast.Attribute) and c.func.attr in ("click", "_press_agreement")
                       and ast.unparse(c.func) != "r.page.click"]
            caught = " ".join(ast.unparse(h) for h in node.handlers)
            if presses and ("Exception" in caught or "KeyError" in caught) and "ChallengeOver" not in caught:
                kept.append(f"{path.name}:{node.lineno}")
    assert not kept, kept


# ------------------------------------------------------------------ the step's answers gone, or another step there
def _once(monkeypatch, script: str) -> list:
    """`script` run in the page once the desk has filled its first step, right before what it shows is read (_look)."""
    did: list = []
    real = Applier._autofill

    async def then_changed(self, r, data, *rest):
        out = await real(self, r, data, *rest)
        if not did and out["filled"]:
            did.append(await r.page.evaluate(script))
            await asyncio.sleep(0.4)
        return out

    monkeypatch.setattr(Applier, "_autofill", then_changed)
    return did


@pytest.mark.parametrize("script", [
    "() => { setTimeout(() => location.reload(), 0); }", "() => { second(); }",
    "() => { document.querySelectorAll('input').forEach((i) => { i.value = ''; }); }"],
    ids=["reloaded", "drawn again", "emptied"])
def test_a_step_that_lost_its_answers_is_filled_again_before_its_press(srv, monkeypatch, job_apply_home, script):
    """None of its boxes is required, so nothing but what went in there says that they're empty."""
    assert _once(monkeypatch, script) == []
    r, pressed = _through(srv, "from2")
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert pressed[0] == FULL[1], (pressed, r.log)


def test_an_experience_page_loaded_again_gets_its_blocks_again(srv, monkeypatch, job_apply_home):
    """The job and school blocks the desk added go with a page loaded again as it was filled."""
    did, seen = _once(monkeypatch, "() => { setTimeout(() => location.reload(), 0); }"), []
    real = Applier._press

    async def pressed(self, r, ps, lap):
        seen.append([str(f["value"]) for f in lap.data["fields"] if f.get("value")])
        return await real(self, r, ps, lap)

    monkeypatch.setattr(Applier, "_press", pressed)
    job = srv.add_job(url=fixture_url("site/workday-experience-blocks.html"), title="Technician",
                      company="Example Litho")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), timeout=120, about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert did and seen and {"2016", "2018", "2020", "2021"} <= set(seen[0]), (seen, r.reason, r.log)


def test_a_step_that_took_anothers_place_as_it_was_filled_is_filled_too(srv, monkeypatch, job_apply_home):
    """A passing screen gone while the desk filled it: the step after it is never pressed with nothing in it."""
    _once(monkeypatch, "() => { third(); }")
    r, pressed = _through(srv, "from2")
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert pressed == ["three LinkedIn=https://www.linkedin.com/in/samrivera|Address Line 1=100 W Main St"], pressed


@pytest.mark.parametrize("when", ["read", "pressed"])
def test_answers_gone_once_the_step_was_read_are_seen_before_the_press(srv, monkeypatch, job_apply_home, when):
    """Emptied after the fill was checked, one box of the two or both."""
    did, real = [], Applier._says_more

    async def emptied(self, data, button):
        if not did:
            which = "[1]" if when == "read" else ".forEach((i) => { i.value = ''; }), boxes()[0]"
            await self.srv.browser.current_tab.evaluate(f"() => {{ boxes(){which}.value = ''; }}")
            did.append(1)
        return await real(self, data, button)

    monkeypatch.setattr(Applier, "_says_more", emptied)
    r, pressed = _through(srv, "from2")
    assert did and pressed[0] == FULL[1], (pressed, r.log)


def test_a_box_that_asks_something_else_now_is_theirs(srv, job_apply_home):
    """The next step drawn in the same inputs, the last step's answers still in them: never Phone=Sam, City=Rivera. It
    stops, named by what they asked when they were filled, and nothing is typed over them."""
    r, seen = _through(srv, "case=relabel&prog&b=60000", presses=False)
    assert (r.status, r.need, r.code) == ("needs_you", "stuck", "box_not_filled"), (r.reason, r.log)
    assert "another question now where I filled in “First Name” and “Last Name”" in r.reason, r.reason
    after = [said for _, said in seen][[said for _, said in seen].index("relabelled"):]
    assert after == ["relabelled"] and "Sam" not in r.reason + " ".join(r.log), (after, r.log)


def test_a_last_page_that_asks_something_else_is_never_ready_as_it_is(srv, job_apply_home):
    """The same, on a page that holds the Submit: never held back by this, and never said to be all theirs."""
    r, _ = _through(srv, "case=relabel&prog&b=60000&last")
    assert r.status == "ready" and len([look for look in r.look_at if "Phone" in look or "City" in look]) >= 2, (
        r.status, r.reason, r.look_at, r.log)


@pytest.mark.parametrize("required", ["", "&req"], ids=["optional", "required"])
def test_a_step_that_goes_on_losing_its_answers_waits_for_the_person(srv, job_apply_home, required):
    """Emptied after each fill: filled three times in all, and never pressed. Said for what it is, not ready."""
    r, pressed = _through(srv, f"from2&clears=all{required}")
    assert (r.status, r.need, r.code) == ("needs_you", "questions", "box_not_filled"), (r.reason, r.log)
    assert pressed == [] and "“Phone”" in r.reason and READY_SOURCED not in r.reason, (pressed, r.reason)
    assert required or "so I didn't press “Save and Continue”" in r.reason, r.reason


def test_carried_on_after_that_card_its_the_persons_word(srv, job_apply_home):
    """Gone on with, and the ready card says which boxes went empty, by their labels alone."""
    r, pressed = _through(srv, "from2&clears=all", then=True)
    assert r.status == "ready" and pressed[0] == "two Phone=|City=", (r.status, r.reason, pressed, r.log)
    lost = [look for look in r.look_at if "the page emptied it again" in look]
    assert ["Phone" in look or "City" in look for look in lost] == [True, True], r.look_at
    assert not any("480" in look or "Chandler" in look for look in lost), lost


def test_a_box_the_form_empties_for_an_answer_is_no_stop(srv, job_apply_home):
    """One of three, optional, emptied after each fill: gone on with, and said in the log."""
    r, pressed = _through(srv, "from2&clears=one")
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert pressed[0] == f"{FULL[1]}|Preferred Name=", (pressed, r.log)
    assert any("so it's left empty" in line for line in r.log), r.log


def test_an_answer_shown_beside_its_emptied_box_is_there(srv, monkeypatch, job_apply_home):
    """A widget that takes what's typed, shows it as a chip and empties its box: one look, one chip."""
    looks = []
    real = Applier._still_filled

    async def counted(self, *args):
        looks.append(await real(self, *args))
        return looks[-1]

    monkeypatch.setattr(Applier, "_still_filled", counted)
    r, pressed = _through(srv, "from2&clears=chip")
    assert r.status == "ready" and pipeline._Then.AGAIN not in looks, (r.status, r.reason, looks, r.log)
    assert pressed[0] == "two Phone=480-555-0123|City=", (pressed, r.log)


@pytest.mark.parametrize("clears", ["all", "one"])
def test_the_last_page_says_what_it_lost_and_leaves_submit_to_them(srv, job_apply_home, clears):
    """A one-page form that empties what went in: called ready with that to look at (never "every required answer is
    your profile's"), its Submit theirs; one box of three emptied is nothing to look at."""
    r, _ = _through(srv, f"from2&last&clears={clears}")
    assert r.status == "ready", (r.status, r.reason, r.log)
    lost = [look for look in r.look_at if "the page emptied it again" in look]
    assert len(lost) == (2 if clears == "all" else 0), r.look_at
    assert clears != "all" or READY_SOURCED not in r.reason, r.reason


@pytest.mark.real_waits
def test_a_last_step_half_drawn_with_its_submit_is_never_called_ready(srv, job_apply_home):
    """The step before said that another follows; the last one draws its Submit first, and a required question 2 s
    later: the press's whole wait, and the question asked."""
    r, _ = _through(srv, "case=late&prog&a=1000&b=3000")
    assert (r.status, r.need) == ("needs_you", "questions"), (r.reason, r.log)
    assert [q["label"] for q in r.questions] == ["Why do you want this job? *"], r.questions


@pytest.mark.real_waits
def test_a_tab_opened_late_after_a_step_that_another_follows_is_gone_on_with(srv, job_apply_home):
    """The next step is drawn here and the wait ends; then a tab opens: the application is gone on with there, each
    button pressed once."""
    r, pressed = _through(srv, "case=tab&prog&a=1000&b=2500")
    assert r.status == "ready" and "case=second" in r.page.url, (r.status, r.reason, r.log)
    assert pressed == [FULL[1]] and not any("friend" in line.lower() and "clicked" in line for line in r.log), pressed


# ------------------------------------------------------------------ what a box keeps, by its reading
def _page(*fields: dict) -> dict:
    return {"url": "https://careers.example.com/apply", "headings": ["Apply"], "fields": list(fields)}


def _box(fid: str, label: str, value="", **more) -> dict:
    return {"id": fid, "label": label, "kind": "text", "value": value, **more}


@pytest.mark.parametrize("now, value, empty", [
    (_box("a1", "Phone"), "480-555-0123", True),
    (_box("b7", "Phone"), "480-555-0123", True),  # (drawn again)
    (_box("b7", "Phone", "480-555-0123"), "480-555-0123", False),
    (_box("a1", "Phone", "(set)"), None, False),  # (a secret's)
    (_box("a1", "Phone", readonly=True), "480-555-0123", False),  # (greyed since: an answer's doing)
    (_box("a1", "Phone", disabled=True), "480-555-0123", False),
    (_box("a1", "Phone", False, kind="checkbox"), "No", False),
    (_box("a1", "Phone", False, kind="checkbox"), "Yes", True),
    (_box("a1", "Phone", "", kind="file"), "resume.pdf", False)])
def test_what_counts_as_an_answer_gone(now, value, empty):
    was = _box("a1", "Phone", kind=now["kind"])
    gone = pipeline._answers_gone(_page(was), {"a1": (was, value)}, _page(now), ())
    assert bool(gone.empty) is empty and not gone.asks_other and not gone.another, gone


def test_a_box_the_person_has_been_in_is_theirs_to_empty():
    was = _box("a1", "Phone")
    assert not pipeline._answers_gone(_page(was), {"a1": (was, "480")}, _page(was), {"a1"}).empty


PROFILE = {"phone": "480-555-0123", "name": "Sam", "city": "Chandler"}


@pytest.mark.parametrize("was, now, value, asks", [
    ("Phone", "Phone *", "480-555-0123", "the same"), ("Phone", "Phone: Error, required", "480-555-0123", "the same"),
    ("State Select One", "State Arizona", "Arizona", "the same"),  # (named by its own choice)
    ("Name", "City", "Sam", "another"),
    ("Enter your mobile phone", "Phone number", "480-555-0123", ""),  # (the same question in other words)
    ("Type your city", "City of residence", "Chandler", ""),
    ("Are you authorized to work here?", "Do you agree to receive text messages?", "Yes", "another"),
    ("Desired salary", "This field is required", "50000", ""),  # (an error in its place says nothing of what it asks)
    ("City", "Looks good", "Chandler", ""), ("City", "Address found", "Chandler", ""),  # (nor does a note)
    ("State Select One", "Selected: Arizona", "Arizona", "")])
def test_which_question_a_box_asks_now(was, now, value, asks):
    """Another one on proof alone; where it can't be told, nothing is said of it."""
    def says(box):
        return next((answer for word, answer in PROFILE.items() if word in box["label"].lower()), None)
    boxes = _box("a1", was), _box("a1", now, value)
    assert pipeline._asks_now(*boxes, value, says) == asks
    gone = pipeline._answers_gone(_page(boxes[0]), {"a1": (boxes[0], value)}, _page(boxes[1]), (), says)
    assert bool(gone.asks_other) is (asks == "another")


@pytest.mark.parametrize("label, value, said", [
    ("State Select One", "Arizona", "State"), ("State Arizona", "Arizona", "State"), ("State AZ", "AZ", "State"),
    ("Is there no reason you can't?", "no", "Is there no reason you can't?"), ("Languages", ["English"], "Languages")])
def test_a_box_is_named_without_its_answer(label, value, said):
    box = _box("a1", label, "Select One", kind="listbox")
    assert pipeline._as_filled(_box("a1", f"State {value}", ""), box, value)["label"] == said


# ------------------------------------------------------------------ what a form does with its answers by itself
@pytest.mark.parametrize("query", ["case=blocks&d=250", "case=blocks&d=90", "case=reload&d=250",
                                   "case=reload&d=250&dates"])
def test_blocks_folded_to_a_card_are_never_added_again(srv, job_apply_home, query):
    _typed_once(srv, query)


@pytest.mark.real_waits
def test_cards_drawn_a_moment_after_the_page_loaded_again_are_waited_for(srv, job_apply_home):
    _typed_once(srv, "case=reload&d=250&late=1500")


def _typed_once(srv, query: str) -> None:
    """Each job typed once in a block of its own, and shown by its title since (as it stands, or in the page loaded
    again), or by its dates alone: no block is added for it again, to be saved empty."""
    r, seen = _through(srv, query, page="step-folds", presses=False)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert seen.count("added a block") == 2, (seen, r.log)
    pressed = [s.removeprefix("press My Experience ") for s in seen if s.startswith("press")]
    # (pressed with each job as a card, or the last one still in its block: never with an empty one)
    assert pressed and "Job Title=|" not in pressed[-1], seen


@pytest.mark.parametrize("query", ["", "&more", "&as=AZ+(1)"], ids=["alone", "among others", "in other words"])
def test_an_answer_drawn_as_a_chip_elsewhere_is_typed_once(srv, job_apply_home, query):
    r, seen = _through(srv, f"case=chips{query}", page="step-folds", presses=False)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert seen.count("typed City=Chandler") == 1, (seen, r.log)


@pytest.mark.parametrize("how", ["", "&as=Selected:+$", "&as=$+selected,+change"])
def test_a_list_named_by_its_own_choice_is_no_other_question(srv, job_apply_home, how):
    """"State Select One", then "State Arizona" (or "Selected: Arizona"): gone on with, and the choice is in no log,
    reason or history line."""
    from job_apply import history
    r, seen = _through(srv, f"case=named{how}", page="step-folds", presses=False)
    assert r.status == "ready" and seen.count("chose Arizona") == 1, (r.status, r.reason, seen, r.log)
    assert "Arizona" not in " ".join([*r.log, r.reason, *map(str, history.read())]), (r.reason, r.log)


def test_a_note_drawn_where_a_boxs_name_stood_is_no_other_question(srv, job_apply_home):
    r, seen = _through(srv, "case=noted&as=Looks+good!", page="step-folds", presses=False)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert seen[-1] == "press Contact Phone=480-555-0123|City=Chandler", seen


def test_steps_whose_boxes_go_once_answered_are_gone_through(srv, job_apply_home):
    """A step with no box left on it is still the step that was filled, never one pressed for no application."""
    r, seen = _through(srv, "case=goes&steps=3", page="step-folds", presses=False)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert [s.strip() for s in seen if s.startswith("press")] == ["press Part 1", "press Part 2", "press Part 3"], seen


def test_one_question_a_screen_is_filled_to_the_end(srv, job_apply_home):
    """Six screens that each move on by themselves: every one filled, none counted against the next."""
    r, seen = _through(srv, "case=one", page="step-folds", presses=False)
    assert r.status == "ready", (r.status, r.reason, r.log)
    assert len([s for s in seen if s.startswith("typed")]) == 6, (seen, r.log)
    assert not any("kept changing" in line for line in r.log), r.log


# ------------------------------------------------------------------ a screen passing by after a press that may send
PASSING = '''<html><head><title>Apply</title></head><body><main id=m></main><script>
const f = (l) => `<p><label>${l} * <input required name="${l}"></label></p>`, m = document.getElementById('m');
function one() { m.innerHTML = '<h1>Apply: Field Service Engineer</h1>' + f('First Name') + f('Last Name')
  + '<button type=button id=b>Continue</button>';
  document.getElementById('b').onclick = () => { fetch('/posted', {method: 'POST'}); setTimeout(two, 1000);
    setTimeout(() => { one(); FAILED }, 2500); }; }
function two() { m.innerHTML = '<h1>About you</h1>' + f('Phone') + f('City')
  + '<button type=button id=c>Continue</button>';
  document.getElementById('c').onclick = () => fetch('/sent', {method: 'POST'}); }
one();</script></body></html>'''
ALERT = "m.insertAdjacentHTML('afterbegin', '<div role=alert>Error: something went wrong, please try again</div>');"


@pytest.mark.real_waits
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_a_screen_passing_by_never_gets_a_press_that_may_send_made_again(srv, monkeypatch, job_apply_home, who):
    """A Continue whose page doesn't say that another step follows; a second later another form passes by, and the first
    is back: it may have gone in, so it's pressed once and the person is asked."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=FIRST, title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts = sending(srv, job_apply_home).applier, []
    pages = {FIRST: PASSING.replace("FAILED", ""), ("POST", POSTED): "ok", ("POST", SENT): "ok"}
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(job, submit=True, by=who))
    assert posts == [POSTED] and (r.status, r.code) == ("needs_you", "check_submit"), (posts, r.reason, r.log)


@pytest.mark.real_waits
def test_a_passing_screen_then_an_error_is_pressed_no_more_than_before(srv, monkeypatch, job_apply_home):
    """The same, the first form back with an error said: pressed once more, as before the wait could end early."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=FIRST, title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a, posts = sending(srv, job_apply_home).applier, []
    pages = {FIRST: PASSING.replace("FAILED", ALERT), ("POST", POSTED): "ok", ("POST", SENT): "ok"}
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(job, submit=True, by="person"))
    assert posts == [POSTED] * 2 and r.status == "needs_you", (posts, r.reason, r.log)

"""The tabs of older jobs stopped for the person are put away (Applier._put_away_tabs): the newest eight keep theirs."""

import asyncio
import dataclasses
import os
import time

import pytest
from conftest import fixture_url, run
from test_desk_buttons import _desk_page, _stopped_desk
from test_pipeline import state, until

import job_apply.pipeline as pipeline
from job_apply import browser as browser_module
from job_apply import config
from job_apply.desk import Desk
from job_apply.pipeline import Applier

PAGE = "<h1>Application</h1><label>Shift <input id=shift></label><button>Next</button>"


def _soon(monkeypatch, kept=None):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(pipeline, "PUT_AWAY_EVERY", 0, raising=False)
    if kept is not None:
        monkeypatch.setattr(pipeline, "STOPPED_TABS_KEPT", kept, raising=False)


async def _stopped(srv, applier, n, page=PAGE, need="questions", code="questions", **marks):
    """Job number n, stopped for the person an hour and n minutes ago (a greater n: an older stop, however slowly the
    machine makes them) on a tab of its own, its stop's page saved as a pass saves it."""
    job = srv.add_job(url=f"https://example.com/jobs/{n}", title=f"Technician {n}", company="Example Fab")["job"]
    run_ = applier.runs[job["id"]] = pipeline.Run(job["id"], job["title"], job["company"])
    run_.page = await srv.browser.new_tab()
    await run_.page.set_content(page)
    run_.status, run_.need, run_.code, run_.reason = "needs_you", need, code, "It asks something."
    run_.started, run_.paused_at = True, time.time() - 3600 - 60 * n
    await applier._mark_as_left(run_)
    await applier._save_stop(run_)
    await applier._keep_stop_boxes(run_)
    run_.left_acts = srv.browser.acts(run_.page)
    for name, value in marks.items():
        setattr(run_, name, value)
    return run_


async def _gone(applier, r, timeout=8):
    await until(lambda: r.page is None, timeout=timeout, about=state(r))


def test_the_ninth_stopped_jobs_tab_is_put_away_and_the_newest_eight_keep_theirs(srv, monkeypatch):
    _soon(monkeypatch)
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(9)]
        tabs = [r.page for r in runs]
        applier.start()
        try:
            await _gone(applier, runs[8])
        finally:
            await applier.stop()
        return runs, tabs

    runs, tabs = run(go())
    assert tabs[8].is_closed() and not any(t.is_closed() for t in tabs[:8])
    old = runs[8]
    assert (old.status, old.need, old.code) == ("needs_you", "questions", "questions")
    assert "put away to save memory" in old.reason and "Carry on opens it again" in old.reason
    assert old.public()["put_away"] and old.stop_saved


KEPT = {
    "review page": {"need": "your_submit", "code": "your_submit"},
    "may have been sent": {"maybe_shown": [], "pressed_before": True},
    "a press that may have sent it": {"maybe_sent": "Continue"},
    "the person carried on": {"hands_on": True},
    "the person's act there": {"tab_touched": True},
    "activity just now": {"active_at": "now"},
    "a sign-in": {"need": "sign_in", "code": "sign_in_refused"},
    "an emailed code": {"need": "email_code", "code": "email_code"},
    "a bot check": {"need": "bot_check", "code": "bot_check"},
    "an assessment": {"need": "stuck", "code": "assessment"},
    "an account form": {"need": "stuck", "code": "account_form_filled"},
    "holding the queue": {"blocking": True},
    "brought up by the person": {"shown": True},
    "its stop's page unsaved": {"stop_saved": False},
    "a password box": {"page": PAGE + "<input type=password>"},
    "typed in": {"typed": True},
    "a tab opened from it": {"popup": True},
    "a tab another job shares": {"shared": True},
    "stopped just now": {"paused_at": "now"},
    "the card says to reload it there": {"reason": "It loaded blank. " + pipeline._RELOAD_IT},
    "the card says fill it in the browser": {"reason": "Fill in Shift in the desk's browser window, then press "
                                                       "Carry on."},
    "the card says its tab": {"reason": "Finish it in its tab, then press Carry on."},
    "a press nobody heard": {"unheard": True},
    "a verification under way": {"verifying": True},
    "an account asked for": {"accounts_tried": 1},
    "a password being reset": {"resetting": True},
    "terms ticked from memory": {"from_terms": {"1": ("example", "abc")}},
    "its site said too many requests": {"limited": True},
    "something may have gone before the limit": {"limit_sent": "sent"},
    "a page that never came": {"need": "stuck", "code": "page_not_loaded"},
    "a blank page": {"need": "stuck", "code": "blank_page"},
    "a hung page": {"need": "stuck", "code": "page_hung"},
    "too many requests": {"need": "stuck", "code": "server_limit"},
    "found hung": {"hung": True},
}


@pytest.mark.parametrize("why", KEPT)
def test_a_tab_is_kept_where_it_may_matter(srv, monkeypatch, why):
    _soon(monkeypatch, kept=0)
    marks = dict(KEPT[why])
    applier = Applier(srv)
    typed, popup = marks.pop("typed", False), marks.pop("popup", False)
    shared, shown = marks.pop("shared", False), marks.pop("shown", False)
    hung = marks.pop("hung", False)
    for name in ("active_at", "paused_at"):
        if marks.get(name) == "now":
            marks[name] = time.time()

    async def go():
        keep = await _stopped(srv, applier, 1, **marks)
        control = await _stopped(srv, applier, 2)
        tab = keep.page
        if typed:
            await keep.page.fill("#shift", "Days")
        if popup:
            async with keep.page.expect_popup():
                await keep.page.evaluate("() => { window.open('about:blank'); }")
        if shared:
            other = await _stopped(srv, applier, 3, need="sign_in", code="sign_in_refused")
            other.opened_tabs = [tab]
        if shown:
            applier._shown.add(keep.job_id)
        if hung:
            browser_module._HUNG_TABS.add(tab)
        applier.start()
        try:
            await _gone(applier, control)  # (the pass ran, and closes what it may)
        finally:
            await applier.stop()
        return keep, tab

    keep, tab = run(go())
    assert keep.page is tab and not tab.is_closed(), why


def test_carry_on_after_its_tab_was_put_away_fills_the_job_again_with_the_cards_answers(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    monkeypatch.setattr(pipeline, "PUT_AWAY_IDLE", 0, raising=False)
    texts = "Opt in for texts to this number"
    desk = Desk(srv)
    applier = desk.applier
    job = srv.add_job(url=fixture_url("site/paycom-starting-boxes.html"), title="Technician",
                      company="Example Vacuum")["job"]

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you", about=state(r))
            asked = r.questions
            assert any(q["label"] == texts for q in asked), (r.code, r.reason)
            await _gone(applier, r, timeout=30)
            assert r.questions == asked and "put away" in r.reason
            desk.answer(job["id"], [{"label": q["label"], "value": "Yes", "remember": False} for q in asked])
            assert not r.in_their_hands
            await until(lambda: r.status in ("needs_you", "ready") and r.page is not None and not r.questions,
                        about=state(r))
            assert await r.page.evaluate("() => sessionStorage.texts") == "Y", r.log
            assert not r.put_away and any("had been put away" in line for line in r.log), r.log
        finally:
            await applier.stop()

    run(go())


def test_a_put_away_job_comes_back_after_a_restart_as_any_waiting_job(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    before = Applier(srv, keep_queue=True)

    async def go():
        before.restore()
        old = await _stopped(srv, before, 1)
        before.start()
        try:
            await _gone(before, old)
        finally:
            await before.stop()
        after = Applier(srv, keep_queue=True)
        after.restore()
        try:
            return after.runs[old.job_id]
        finally:
            await after.stop()

    back = run(go())
    assert back.status == "needs_you" and back.left_at_restart and back.page is None and not back.put_away
    assert "put away" not in back.reason


def test_a_job_autopilot_took_is_still_let_go_after_its_tab_was_put_away(srv, monkeypatch):
    """A job autopilot took that waited its days is let go only while its tab is as the desk left it (_as_left): one the
    desk itself put away, as it was, counts so."""
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        old = await _stopped(srv, applier, 1, by="autopilot")
        applier.start()
        try:
            await _gone(applier, old)
        finally:
            await applier.stop()
        return await applier._as_left(old)

    assert run(go())


def test_in_a_headed_window_the_tab_in_front_is_kept_and_the_others_are_put_away(srv, monkeypatch):
    """Playwright says every tab is visible and has the keyboard: only with that off does one say it is in front."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("no screen: run under xvfb-run")
    _soon(monkeypatch, kept=0)
    real = config.Profile.settings.fget
    monkeypatch.setattr(config.Profile, "settings", property(lambda p: dataclasses.replace(real(p), headless=False)))
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(4)]
        await runs[1].page.bring_to_front()
        await applier._put_away_tabs()
        first = [r.page is None for r in runs]
        await runs[1].page.evaluate("() => 1")  # (kept, and still taking the desk's own typing)
        await runs[1].page.fill("#shift", "x")
        return first

    assert run(go()) == [True, False, True, True]


SHADOW = ("<div id=e></div><script>e.attachShadow({mode:'closed'}).innerHTML='<input style=width:200px>'</script>")
FRAME = "<iframe id=e></iframe><script>e.contentDocument.body.contentEditable=true</script>"
THERE = {"a frame that can't be heard": FRAME, "a closed shadow box": SHADOW,
         "an editor": "<div id=e contenteditable style='width:200px;height:50px'></div>", "a click": ""}


@pytest.mark.parametrize("why", THERE)
def test_what_was_typed_or_pressed_there_keeps_the_tab(srv, monkeypatch, why):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1, page=PAGE + THERE[why])
        tab = r.page
        if why == "a frame that can't be heard":
            await tab.frames[1].click("body")
            await tab.keyboard.type("my words")
        elif why == "a click":
            await tab.click("h1")
        else:
            await tab.click("#e")
            await tab.keyboard.type("my words")
        await applier._put_away_tabs()
        return tab.is_closed()

    assert not run(go())


@pytest.mark.parametrize("focus", ["posting", "popup"])
def test_a_job_with_a_second_tab_keeps_both(srv, monkeypatch, focus):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        async with r.page.expect_popup() as popup:
            await r.page.evaluate("() => { window.open('about:blank'); }")
        other, first = await popup.value, r.page
        await other.set_content(PAGE)
        if focus == "posting":
            r.page = other
        await applier._mark_as_left(r)  # (the pass ends here, the second tab already open)
        await applier._keep_stop_boxes(r)
        r.left_acts = srv.browser.acts(r.page)
        await (other if r.page is first else first).fill("#shift", "my long answer")
        await applier._put_away_tabs()
        return first.is_closed(), other.is_closed()

    assert run(go()) == (False, False)


@pytest.mark.parametrize("page", [
    "<h1>Technician</h1><button>Submit application</button>",
    "<h1>Review your application</h1><form><button disabled>Submit</button></form>",
    "<h2>Review and submit</h2><p>Check your answers.</p><button>Next</button>",
])
def test_a_page_with_a_submit_or_a_review_keeps_its_tab(srv, monkeypatch, page):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1, page=page)
        control = await _stopped(srv, applier, 2)
        await applier._put_away_tabs()
        return r.page is None, control.page is None

    assert run(go()) == (False, True)


@pytest.mark.parametrize("code", ["button_greyed", "application_ended", "posting_closed", "no_way_in",
                                  "site_unreachable", "step_not_saved", "site_error", "too_long"])
def test_a_stop_that_may_not_fill_in_again_keeps_its_tab(srv, monkeypatch, code):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1, need="stuck", code=code)
        control = await _stopped(srv, applier, 2)
        await applier._put_away_tabs()
        return r.page is None, control.page is None

    assert run(go()) == (False, True)


def test_a_question_to_be_filled_in_the_tab_keeps_it(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1, questions=[{"label": "Shift", "in_browser": True}])
        control = await _stopped(srv, applier, 2)
        await applier._put_away_tabs()
        return r.page is None, control.page is None

    assert run(go()) == (False, True)


def test_the_tab_is_read_and_closed_in_one_hold_of_the_browser(srv, monkeypatch):
    """Nothing (a press, another job's) gets the browser between what is read of the tab and its close."""
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        lock, tab, let_go, at_close = srv.browser._lock, r.page, [], []
        release, close = lock.release, tab.close

        def released():
            let_go.append(1)
            release()

        async def closed():
            at_close.append((len(let_go), lock.locked()))
            await close()

        monkeypatch.setattr(lock, "release", released)
        tab.close = closed
        await applier._put_away_tabs()
        return at_close

    assert run(go()) == [(0, True)]


def test_carry_on_as_its_tab_closes_finds_no_tab_and_no_hands(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        tab, closing = r.page, []
        real = tab.close

        async def close():
            closing.append((r.page, r.put_away))
            applier.resume(r.job_id)  # (Carry on as it closes)
            await real()

        tab.close = close
        await applier._put_away_tabs()
        return r, closing

    r, closing = run(go())
    assert closing == [(None, True)]
    assert r.status == "queued" and "put away" not in r.reason and not r.hands_on


def test_a_put_away_cards_words_keep_what_they_said(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        r.reason = "It asks about shifts. Answer here, then press Carry on."
        await applier._put_away_tabs()
        return r.reason

    assert run(go()) == "It asks about shifts. Answer here, then press Carry on." + pipeline.PUT_AWAY_SAYS


def test_a_tab_that_hangs_after_its_stop_stays_and_holds_nothing_up(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        control = await _stopped(srv, applier, 2)
        tab = r.page
        await tab.evaluate("() => { setTimeout(() => { for (;;) {} }, 50); }")
        await asyncio.sleep(0.3)
        began = time.monotonic()
        await applier._put_away_tabs()
        took = time.monotonic() - began
        kept = r.page is tab and not r.put_away
        await tab.close()
        return kept, control.page is None, took

    kept, control, took = run(go())
    assert kept and control and took < 10, took


def test_skip_and_undo_on_a_put_away_job_open_it_again_with_no_hands(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        await applier._put_away_tabs()
        assert r.page is None and not await applier.focus(r.job_id)
        await applier.skip(r.job_id)
        again = await applier.unskip(r.job_id)
        return again.status, again.in_their_hands, again.hands_on

    assert run(go()) == ("queued", False, False)


def test_an_answer_half_typed_stays_as_the_card_is_drawn_again(srv):
    asked = [{"id": "1", "label": "Which shift?", "kind": "text", "required": True}]
    desk, jobs = _stopped_desk(srv, {"Aa Fab": dict(status="needs_you", need="questions", questions=asked)})

    async def go():
        async with _desk_page(desk) as (page, _):
            await page.wait_for_timeout(1000)
            await page.evaluate("() => document.querySelectorAll('#needs [data-open][aria-expanded=false]')"
                                ".forEach((b) => b.click())")
            box = page.locator("#needs input[data-q]").first
            await box.click(timeout=4000)
            await page.keyboard.type("Nights if")
            r = desk.applier.runs[jobs["Aa Fab"]]
            r.put_away = True
            r.reason += pipeline.PUT_AWAY_SAYS
            said = page.locator("#needs").get_by_text("put away to save memory").first
            await said.wait_for(state="attached", timeout=10000)
            await page.keyboard.type(" needed")
            return await box.input_value()

    assert run(go()) == "Nights if needed"


def _headed(monkeypatch, screen=True):
    if screen and not os.environ.get("DISPLAY"):
        pytest.skip("no screen: run under xvfb-run")
    real = config.Profile.settings.fget
    monkeypatch.setattr(config.Profile, "settings", property(lambda p: dataclasses.replace(real(p), headless=False)))


def _after(monkeypatch, thing, name, then):
    """thing.name answers, and `then` happens before its caller goes on."""
    real = getattr(thing, name)

    async def answered(*a, **k):
        out = await real(*a, **k)
        monkeypatch.setattr(thing, name, real)
        await then()
        return out

    monkeypatch.setattr(thing, name, answered)


@pytest.mark.parametrize("act", ["type", "click", "open"])
@pytest.mark.parametrize("when", ["untouched_everywhere", "peek_held", "_drop_mark"])
def test_what_the_person_does_as_the_tab_is_looked_at_keeps_it(srv, monkeypatch, act, when):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)
    done = []

    async def go():
        r = await _stopped(srv, applier, 1)
        tab = r.page

        async def person():
            done.append(act)
            if act == "type":
                await tab.click("#shift")
                await tab.keyboard.type("Nights")
            elif act == "click":
                await tab.click("button")
            else:
                async with tab.context.expect_page():
                    await tab.evaluate("() => { window.open('about:blank'); }")

        _after(monkeypatch, applier if when == "_drop_mark" else srv.browser, when, person)
        await applier._put_away_tabs()
        return tab.is_closed()

    closed = run(go())
    assert not (closed and done), "closed over what the person did"
    assert done or when == "_drop_mark"  # (the mark is let go by the close: nothing comes between)


def test_a_tab_turned_to_while_it_is_read_is_kept(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    _headed(monkeypatch)
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(2)]
        await runs[1].page.bring_to_front()
        _after(monkeypatch, srv.browser, "peek_held", runs[0].page.bring_to_front)
        await applier._put_away_tabs()
        return runs[0].page is not None

    assert run(go())


@pytest.mark.parametrize("why", ["a second window", "a window that can't be read"])
def test_with_a_second_window_no_tab_is_put_away(srv, monkeypatch, why):
    """Only the window with the keyboard says which of its tabs it shows."""
    _soon(monkeypatch, kept=0)
    _headed(monkeypatch)
    applier = Applier(srv)

    async def go():
        other = await srv.browser.new_tab()
        context = other.context
        if why == "a second window":
            session = await context.new_cdp_session(other)
            async with context.expect_page() as opened:
                await session.send("Target.createTarget", {"url": "about:blank", "newWindow": True})
            window = await opened.value
        else:
            real = srv.browser._devtools

            async def devtools(tab):
                if tab is other:
                    raise RuntimeError("no answer")
                return await real(tab)

            monkeypatch.setattr(srv.browser, "_devtools", devtools)
            await other.bring_to_front()
        # (the stops come after: a tab new since a stop keeps it by itself)
        runs = [await _stopped(srv, applier, n) for n in range(2)]
        await (other if why != "a second window" else window).bring_to_front()
        await applier._put_away_tabs()
        return [r.page is None for r in runs]

    assert run(go()) == [False, False]


HEARD = """<input id=shift><iframe id=f srcdoc="<input id=inner>"></iframe>"""
HEAR = """() => { window.heard = []; for (const n of ['blur', 'focus', 'focusin', 'focusout'])
    for (const t of [document.querySelector('input'), document]) t.addEventListener(n, () => heard.push(n), true); }"""


@pytest.mark.parametrize("where", ["#shift", "#inner"])
@pytest.mark.parametrize("fails", [False, True])
def test_asking_which_tab_is_in_front_is_not_heard_by_the_page(srv, monkeypatch, where, fails):
    _headed(monkeypatch)

    async def go():
        tab = await srv.browser.new_tab()
        await tab.set_content(HEARD)
        other = await srv.browser.new_tab()
        await other.bring_to_front()
        inside = where == "#inner"
        box = tab.frame_locator("#f").locator(where) if inside else tab.locator(where)
        await box.focus()
        frame = tab.frames[1] if inside else tab.main_frame
        await frame.evaluate(HEAR)
        real = tab.evaluate
        if fails:
            async def refused(expression, *a, **k):
                if "hasFocus" in expression:
                    raise RuntimeError("no answer")
                return await real(expression, *a, **k)

            tab.evaluate = refused
        said = await srv.browser.in_front(tab)
        tab.evaluate = real
        heard = await frame.evaluate("() => heard.slice()")
        await box.blur()  # (and let go of afterwards: the page hears its own again)
        return said, heard, await frame.evaluate("() => heard.length")

    said, heard, later = run(go())
    assert said is (None if fails else False)
    assert heard == [] and later


def test_only_the_tab_about_to_be_put_away_is_asked_whether_it_is_in_front(srv, monkeypatch):
    _soon(monkeypatch, kept=1)
    applier = Applier(srv)
    asked = []

    async def in_front(tab):
        asked.append(tab)
        return True

    async def one_window(tab):
        return True  # (a browser with no screen can't say)

    async def go():
        monkeypatch.setattr(srv.browser, "in_front", in_front)
        monkeypatch.setattr(srv.browser, "one_window", one_window, raising=False)
        await _stopped(srv, applier, 1)
        await _stopped(srv, applier, 2, need="login", code="sign_in")
        await _stopped(srv, applier, 3, retry_at=time.time() + 600)
        await _stopped(srv, applier, 4, need="captcha", code="captcha")
        await _stopped(srv, applier, 5, need="ready", code="ready")
        old = await _stopped(srv, applier, 6)
        _headed(monkeypatch, screen=False)  # (its browser already started without a screen)
        monkeypatch.setattr(browser_module, "SLOW_TAB_REST", 0, raising=False)
        began = time.monotonic()
        while not asked and time.monotonic() - began < 30:  # (a slow machine: a look that got no answer comes again)
            await applier._put_away_tabs()
        return [next(n for n, r in applier.runs.items() if r.page is t) for t in asked], old.job_id

    asked_of, old = run(go())
    assert asked_of == [old]


class _Silent:
    """A tab's DevTools session that never answers what it's asked."""
    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def send(self, *a, **k):
        await asyncio.Event().wait()


def test_hung_tabs_are_noted_and_one_look_holds_nothing_up(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(8)]
        control = await _stopped(srv, applier, 9)
        tabs = [r.page for r in runs]
        for tab in tabs:  # (as a hung page is heard: it answers nothing. Eight that really spin slow any machine down)
            session, *rest = srv.browser._touch_marks[tab]
            srv.browser._touch_marks[tab] = (_Silent(session), *rest)
        looks = []
        for _ in range(4):
            began = time.monotonic()
            await applier._put_away_tabs()
            looks.append(time.monotonic() - began)
        noted = [srv.browser.found_hung(t) for t in tabs]
        return looks, noted, control.page is None

    looks, noted, control = run(go())
    assert max(looks) < 5.5 and control and all(noted), (looks, noted, control)


def test_a_tab_that_hangs_as_it_is_asked_whether_it_is_in_front_is_noted(srv):
    async def go():
        tab = await srv.browser.new_tab()
        await tab.set_content(PAGE)
        await tab.evaluate("() => { setTimeout(() => { for (;;) {} }, 50); }")
        await asyncio.sleep(0.3)
        said = await srv.browser.in_front(tab)
        noted = srv.browser.found_hung(tab)
        await tab.close()
        return said, noted

    assert run(go()) == (None, True)


def test_no_further_tab_is_put_away_once_an_update_begins(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(3)]
        real = applier._put_away

        async def put(r):
            out = await real(r)
            applier.updating = True
            return out

        monkeypatch.setattr(applier, "_put_away", put)
        await applier._put_away_tabs()
        return sum(r.page is None for r in runs)

    assert run(go()) == 1


def test_ticks_not_sent_yet_show_as_the_card_is_drawn_again(srv):
    asked = [{"id": "1", "label": "Which shifts?", "kind": "select", "required": True, "multiple": True,
              "options": ["Days", "Nights"]}]
    desk, jobs = _stopped_desk(srv, {"Aa Fab": dict(status="needs_you", need="questions", questions=asked)})

    async def go():
        async with _desk_page(desk) as (page, _):
            await page.wait_for_timeout(1000)
            await page.evaluate("() => document.querySelectorAll('#needs [data-open][aria-expanded=false]')"
                                ".forEach((b) => b.click())")
            tick = page.locator("#needs [data-tick]").first
            await tick.check(timeout=4000)
            r = desk.applier.runs[jobs["Aa Fab"]]
            r.put_away = True
            r.reason += pipeline.PUT_AWAY_SAYS
            said = page.locator("#needs").get_by_text("put away to save memory").first
            await said.wait_for(state="attached", timeout=10000)
            return await tick.is_checked(), await page.locator("#needs [data-several]").first.input_value()

    assert run(go()) == (True, '["Days"]')


BUSY = "(ms) => { setTimeout(() => { const until = Date.now() + ms; while (Date.now() < until) {} }, 30); }"


def test_a_tab_only_slow_once_is_no_hung_tab_and_is_looked_at_again(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        r = await _stopped(srv, applier, 1)
        tab = r.page
        await tab.evaluate(BUSY, 1600)
        await asyncio.sleep(0.1)
        await applier._put_away_tabs()
        noted, hung, kept = srv.browser.found_hung(tab), tab in browser_module._HUNG_TABS, r.page is tab
        await asyncio.sleep(1.6)
        monkeypatch.setattr(browser_module, "SLOW_TAB_REST", 0, raising=False)
        await applier._put_away_tabs()
        return noted, hung, kept, r.page is None

    assert run(go()) == (True, False, True, True)


def test_a_hold_that_comes_late_holds_nothing(srv):
    async def go():
        tab = await srv.browser.new_tab()
        await tab.set_content(HEARD)
        await tab.evaluate(BUSY, 1600)
        await asyncio.sleep(0.1)
        said = await srv.browser.in_front(tab)
        await asyncio.sleep(1.6)
        await tab.evaluate(HEAR)
        box = tab.locator("#shift")
        await box.focus()
        await box.blur()
        return said, await tab.evaluate("() => heard.length > 0")

    assert run(go()) == (None, True)


@pytest.mark.parametrize("value, shown, sent", [
    ('["Days"]', [True, False], '["Days"]'), ('["Days", "Gone"]', [True, False], '["Days"]'),
    ('["Gone"]', [False, False], ""), ("Days", [False, False], "")], ids=["same", "one-gone", "gone", "typed"])
def test_what_was_given_goes_back_only_to_choices_still_there(srv, value, shown, sent):
    asked = [{"id": "1", "label": "Which shifts?", "kind": "select", "required": True, "multiple": True,
              "options": ["Days", "Nights"]}]
    desk, _ = _stopped_desk(srv, {"Aa Fab": dict(status="needs_you", need="questions", questions=asked)})

    async def go():
        async with _desk_page(desk) as (page, _calls):
            await page.wait_for_selector("#needs [data-several]", state="attached")
            return await page.evaluate("""(value) => {
                const box = document.querySelector("#needs [data-several]"), form = box.closest("form[data-answer]");
                typedBack(document.querySelector("#needs"),
                          [{job: form.dataset.answer, name: "data-q", said: box.getAttribute("data-q"), value}]);
                return [tickBoxes(box).map((t) => t.checked), box.value];
            }""", value)

    assert run(go()) == [shown, sent]


def test_a_stop_the_desk_tries_again_is_never_shown_as_the_persons_while_its_tab_is_read(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    job = srv.add_job(url=fixture_url("site/bad-gateway.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)
    real = srv.browser.peek

    async def slow(tab, *a, **k):
        if applier.runs[job["id"]].status == "needs_you":
            await asyncio.sleep(1.5)
        return await real(tab, *a, **k)

    async def go():
        monkeypatch.setattr(srv.browser, "peek", slow)
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r.code, r.retry_at > time.time() + 60
        finally:
            await applier.stop()

    assert run(go()) == ("site_error", True)


def test_an_answer_given_as_the_tab_is_read_keeps_how_the_pass_ended(srv, monkeypatch):
    from job_apply import history

    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.2)
    job = srv.add_job(url=fixture_url("site/paycom-starting-boxes.html"), title="Technician",
                      company="Example Market")["job"]
    desk = Desk(srv)
    applier, real, answered = desk.applier, srv.browser.peek, []

    async def peek(tab, *a, **k):
        r = applier.runs[job["id"]]
        if r.status == "needs_you" and not answered:
            answered.append(1)
            desk.answer(job["id"], [{"label": q["label"], "value": "Yes", "remember": False} for q in r.questions])
        return await real(tab, *a, **k)

    async def go():
        monkeypatch.setattr(srv.browser, "peek", peek)
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: answered and r.status not in ("queued", "running") and job["id"] not in applier._slots,
                        about=state(r))
        finally:
            await applier.stop()

    run(go())
    assert len([e for e in history.read() if e["job_id"] == job["id"]]) == 2

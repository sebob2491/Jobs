"""A Workday page after a Sign In answered no script: every read waited READ_TIMEOUT on its own, a dozen in a row, then
"page loaded blank". A tab found hung is read briefly from then on, and a pass opens its page once more in a new tab."""

import asyncio
import time

import pytest

from conftest import fixture_url, run
from test_autopilot import THANKED, needs_browser, sending
from test_hands import BOXES, MORE, Site, page
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply import browser as browser_module
from job_apply import pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def short(monkeypatch):
    monkeypatch.setattr(browser_module, "READ_TIMEOUT", 4)
    monkeypatch.setattr(browser_module, "HUNG_READ_TIMEOUT", 0.5, raising=False)


def test_a_tab_found_hung_is_not_waited_on_again_until_it_goes_elsewhere(srv, short):
    async def go():
        await srv.browser.goto(fixture_url("site/hangs.html") + "?never")
        # (a script that holds the page for 30 seconds, begun once the page is read)
        await (await srv.browser.page()).evaluate(
            "setTimeout(() => { const end = Date.now() + 30000; while (Date.now() < end) {} }, 0)")
        await asyncio.sleep(0.2)
        await srv.browser.inspect(include_dropdown_options=False)
        began = time.monotonic()
        for _ in range(3):
            await srv.browser.visible_text()
        took = time.monotonic() - began
        await (await srv.browser.page()).wait_for_timeout(30000)
        await srv.browser.goto(fixture_url("site/hangs.html") + "?never")
        return took, await srv.browser.visible_text()

    took, text = run(go())
    assert took < 3, took
    assert "Example Market application form" in text


HANG = "<script>addEventListener('load', () => setTimeout(() => { while (true) {} }, 30))</script>"


class Counted(dict):
    """A server's page that hangs the first `times` it's asked for (counted on the server: a count kept by the page
    itself can be lost with the process that hangs)."""

    def __init__(self, times):
        super().__init__()
        self.times, self.asked = times, 0

    def get(self, path, default=None):
        if path != "/apply/1":
            return default
        self.asked += 1
        return page() + (HANG if self.asked <= self.times else "")


def _apply(srv, times):
    site = Site(Counted(times), {})
    job = srv.add_job(url=f"{site.at}/apply/1", title="Technician", company="Example Market")["job"]
    applier = Applier(srv)
    applier.auto_submit = False

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    return run(go())


@needs_browser
def test_a_hung_page_is_opened_again_in_a_new_tab(srv, short):
    r = _apply(srv, 1)
    said = [e["text"] if isinstance(e, dict) else str(e) for e in r.log]
    assert any("stopped answering" in line for line in said), said[-6:]
    assert r.code not in ("page_hung", "blank_page"), (r.reason, said)


@needs_browser
def test_a_page_that_hangs_there_too_is_said_as_one_that_stopped_answering(srv, short):
    began = time.monotonic()
    r = _apply(srv, 99)
    assert (r.status, r.code) == ("needs_you", "page_hung"), (r.reason, r.log)
    assert "stopped answering" in r.reason and "Carry on" in r.reason
    assert time.monotonic() - began < 60


@needs_browser
@pytest.mark.parametrize("word", ["Submit Application", "Continue"])
def test_their_own_press_before_the_hang_is_never_filled_and_sent_again(srv, job_apply_home, short, monkeypatch,
                                                                        word):
    first = page().replace("/sent", "/apply/1").replace("Submit Application", word)
    site = Site({"/apply/1": first, "POST /apply/1": THANKED.replace("</body>", "") + HANG}, {})
    real, did = Applier._attest, []

    async def attest(self, run_, pending):
        out = await real(self, run_, pending)
        if not did:
            did.append(1)
            await run_.page.click("#s", no_wait_after=True, timeout=3000)
            await asyncio.sleep(1)
        return out

    monkeypatch.setattr(Applier, "_attest", attest)
    job = srv.add_job(url=f"{site.at}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    applier = sending(srv, job_apply_home).applier

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job, submit=True, by="person")
            await until(lambda: r.status not in ("queued", "running"), timeout=80, about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert len(site.posts) == 1, (r.reason, r.log)
    assert (r.status, r.code) == ("needs_you", "check_submit") and r.maybe_yours, (r.reason, r.log)


@needs_browser
def test_a_tab_with_what_the_person_typed_is_kept(srv, job_apply_home, short, monkeypatch):
    q = '<label for="q">Which pump have you serviced most? *</label><input id="q" name="q" required>'
    site = Site({"/apply/1": page(BOXES + q + MORE)}, {})
    job = srv.add_job(url=f"{site.at}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    applier = sending(srv, job_apply_home).applier
    applier.auto_submit = False
    real, busy = Applier._look, []

    async def look(self, text=True):
        if busy and busy[0] is not None:  # (the page is busy for a while as the desk reads it, then answers again)
            await busy[0].evaluate("setTimeout(() => { const e = Date.now() + 25000; while (Date.now() < e) {} }, 0)")
            busy[0] = None
            await asyncio.sleep(0.05)
        return await real(self, text)

    monkeypatch.setattr(Applier, "_look", look)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            tab = r.page
            await tab.click("#q")
            await tab.keyboard.type("my own typed answer")
            busy.append(tab)
            applier.resume(job)
            await asyncio.sleep(0.5)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            assert not tab.is_closed() and r.page is tab, (r.reason, r.log)
            return r, await tab.evaluate("q.value")
        finally:
            await applier.stop()

    r, typed = run(go())
    assert typed == "my own typed answer"
    # (nothing heard what was pressed in a tab the desk isn't to send, so it may have gone in)
    assert (r.status, r.code) == ("needs_you", "check_submit"), (r.reason, r.log)
    assert "reload" in r.reason and "Carry on" in r.reason


def test_a_tab_the_pass_did_not_open_is_kept_and_said(srv, monkeypatch):
    async def never(page):
        return False

    monkeypatch.setattr(srv.browser, "answers", never)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        r = applier.enqueue(job["id"])
        r.page = tab = await srv.browser.new_tab()
        await applier._page_hung(r, pipeline._Pass(began=time.monotonic()), {"url": "https://jobs.example.com/a",
                                                                            "hung": True})
        return r, tab

    r, tab = run(go())
    assert not tab.is_closed() and r.page is tab
    assert (r.status, r.code) == ("needs_you", "page_hung"), (r.reason, r.log)
    assert "kept its tab as it is" in r.reason and "reload" in r.reason and "Carry on" in r.reason


@needs_browser
def test_a_hung_frame_of_another_site_does_not_mark_the_page_hung(srv, short, monkeypatch):
    # (a frame that never answers, by the test's own hand: one whose script hangs holds its page too in the headless
    # shell, which runs both sites in one process as people's Chrome doesn't)
    chat = Site({"/f": "<p>chat</p>"}, {})

    async def never(*args, **kw):
        await asyncio.Event().wait()

    frame = chat.at.replace("127.0.0.1", "localhost") + "/f"
    site = Site({"/apply/1": page(foot=f'<iframe src="{frame}" width=300 height=100></iframe>')}, {})

    async def go():
        await srv.browser.goto(site.at + "/apply/1")
        tab = await srv.browser.page()
        for read in ("evaluate", "evaluate_handle", "content"):
            monkeypatch.setattr(tab.frames[1], read, never)
        await srv.browser.inspect(include_dropdown_options=False)
        await srv.browser.visible_text()
        marked = tab in browser_module._HUNG_TABS
        # (the page itself only slow now: longer than a hung tab's short wait)
        await tab.evaluate("setTimeout(() => { const e = Date.now() + 1500; while (Date.now() < e) {} }, 0)")
        await asyncio.sleep(0.1)
        data = await srv.browser.inspect(include_dropdown_options=False)
        return marked, data.get("hung"), len(data["fields"])

    marked, hung, fields = run(go())
    assert not marked and not hung and fields


@pytest.mark.parametrize("after", ["a_press_that_may_have_sent_it", "a_sign_in"])
def test_the_hung_address_is_never_loaded_again_after_a_form_that_may_send_twice(srv, short, monkeypatch, after):
    loaded, opened = [], []

    async def goto(url, timeout=0):
        loaded.append(url)

    async def open_here(self, r):
        opened.append(r.job_id)
        return True

    async def never(page):
        return False

    monkeypatch.setattr(srv.browser, "answers", never, raising=False)
    monkeypatch.setattr(Applier, "_open_here", open_here)
    monkeypatch.setattr(srv.browser, "goto", goto)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        r = applier.enqueue(job["id"])
        if after == "a_sign_in":
            r.sign_in_tries, r.opened_fresh = 1, True
        else:
            r.maybe_sent = "Submit"
        r.page = await srv.browser.new_tab()
        ps = pipeline._Pass(began=time.monotonic())
        await applier._page_hung(r, ps, {"url": "https://jobs.example.com/reset", "hung": True})
        return r

    r = run(go())
    assert loaded == []
    assert bool(opened) == (after == "a_sign_in"), (r.reason, r.log)
    if not opened:
        assert r.status == "needs_you", r.reason


def test_a_page_where_nothing_is_sent_is_not_logged_as_one_before_the_send(srv, monkeypatch, caplog):
    async def unread(words):
        raise ValueError("no words")

    monkeypatch.setattr(srv.browser, "all_words", unread)
    applier = Applier(srv)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]

    async def go():
        r = applier.enqueue(job["id"])
        await applier._look_over(r, {"fields": [], "headings": [], "url": r.url}, page="account")

    run(go())
    assert "wasn't looked over" in caplog.text and "before it's sent" not in caplog.text


class TwoSteps(dict):
    """A first step whose Continue goes to a second one that hangs; another job's page beside it."""

    def get(self, path, default=None):
        if path == "POST /two":
            return page('<label for="em">Email *</label><input id="em" name="em" required>') + HANG
        return dict.get(self, path, default)


def test_a_press_that_cant_be_told_is_said_so_until_they_say_it_didnt_go(srv, monkeypatch):
    async def never(page):
        return False

    monkeypatch.setattr(srv.browser, "answers", never)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        r = applier.enqueue(job["id"], submit=True)
        r.page, r.seen_form, r.started = await srv.browser.new_tab(), True, True
        await applier._page_hung(r, pipeline._Pass(began=time.monotonic()), {"url": "https://jobs.example.com/a",
                                                                            "hung": True})
        return r

    r = run(go())
    assert r.code == "check_submit" and "can't tell whether you pressed anything" in r.reason, r.reason
    assert r.unheard and not r.pressed_before
    again = applier.enqueue(job["id"], submit=True)
    assert again.unheard and not again.submit  # (an Apply again sends nothing by itself)
    again.status, again.need = "needs_you", "check_submit"
    assert not applier.resume(job["id"]).unheard  # (the card's "otherwise ... press Carry on")


@needs_browser
def test_a_hung_page_holds_up_no_other_job_and_no_submit_is_said_that_wasnt(srv, job_apply_home, short):
    first = (page().replace("/sent", "/two").replace("Submit Application", "Continue")
             .replace("<form", "<p>Step 1 of 2</p><form"))
    site = Site(TwoSteps({"/apply/1": first, "/ok/2": page()}), {})
    hung, other = (srv.add_job(url=site.at + path, title=title, company=company)["job"]["id"]
                   for path, title, company in (("/apply/1", "Technician", "Acme"), ("/ok/2", "Welder", "Other")))
    applier = sending(srv, job_apply_home).applier
    applier.auto_submit = False

    async def rests(job, wait):
        r = applier.runs[job]
        await until(lambda: r.status not in ("queued", "running") and job not in applier._slots, timeout=wait,
                    about=state(r))
        return r.status, r.code, r.reason

    async def go():
        applier.start()
        try:
            applier.enqueue(hung)
            said = [await rests(hung, 60)]
            applier.enqueue(other)
            said.append(await rests(other, 30))
            applier.resume(hung)  # (with the page hanging still)
            said.append(await rests(hung, 60))
            return said
        finally:
            await applier.stop()

    one, two, three = run(go())
    assert two[0] == "ready", two
    for status, code, reason in (one, three):
        assert (status, code) == ("needs_you", "page_hung") and "stopped answering" in reason, (code, reason)

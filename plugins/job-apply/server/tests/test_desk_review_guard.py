"""The review round's line sends only on a press meant for it: the review of C4 (Dec 2026) found that a key held on
"Submit this one" went on to send the next application as its line came up, that a press landing as the line came up
(the second press on "Review them", now Start) marked a job "I submitted it myself", and that a double press counted
twice."""

import time

import pytest
from conftest import browser_available, person_browser, run

from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

SUBMIT, APPLIED, NEXT = ("#waits [data-act=review-submit]", "#waits [data-act=review-applied]",
                         "#waits [data-act=review-next]")
# (a page from before the guard has no such function: the tests then show what it let through)
ARMED = "() => typeof reviewArmed !== 'function' || reviewArmed()"


def _desk(srv, n=2):
    """A desk with `n` applications filled to their review page, oldest first, and what was sent or marked."""
    from job_apply.pipeline import Run

    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    names = ["Example Fab", "Example Litho", "Example Etch"][:n]
    jobs = [srv.add_job(url=f"https://example.com/job/{i}", title="Technician", company=c)["job"]["id"]
            for i, c in enumerate(names)]
    for i, (job, name) in enumerate(zip(jobs, names)):
        r = Run(job, "Technician", name, status="ready", reason="Filled and waiting on the review page.")
        r.paused_at = 1000.0 + i
        desk.applier.runs[job] = r
    sent, said = [], []

    async def focus(job_id):
        return True
    desk.applier.focus = focus
    desk.applier.start_round = lambda job_id: None

    def submit_now(job_id):
        sent.append(job_id)
        desk.applier.runs[job_id].status = "queued"
        return desk.applier.runs[job_id]
    desk.applier.submit_now = submit_now
    desk.applier.mark_applied = lambda job_id: (said.append(job_id),
                                                setattr(desk.applier.runs[job_id], "status", "submitted"))
    return desk, jobs, sent, said


def _go(srv, body, n=2, with_desk=False):
    desk, jobs, sent, said = _desk(srv, n)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 860})
                await page.goto(desk.url)
                await page.wait_for_selector("#waits [data-act=start-all]")
                return await body(page, jobs, sent, said, *([desk] if with_desk else []))
        finally:
            await desk.stop()

    return run(go())


def test_a_press_as_the_line_comes_up_sends_and_marks_nothing_and_a_meant_one_still_does(srv):
    async def body(page, jobs, sent, said):
        await page.click("#waits [data-act=start-all]")
        await page.wait_for_selector(SUBMIT)
        # (a press on each button the moment the line is up, as one on its way to the button there before would land)
        for sel in (APPLIED, SUBMIT):
            await page.evaluate(
                "(sel) => { reviewShownAt = performance.now(); document.querySelector(sel).click(); }", sel)
            await page.wait_for_timeout(300)
        early = (list(sent), list(said))
        assert early == ([], []), early  # nothing went on a press that came with the line
        await page.wait_for_function(ARMED)
        await page.click(SUBMIT)
        await page.wait_for_selector("#waits :text('Reviewing Technician (Example Litho)')")
        await page.wait_for_function(ARMED)
        await page.click(APPLIED)
        for _ in range(40):
            if said:
                break
            await page.wait_for_timeout(100)
        return early, list(sent), list(said), jobs

    early, sent, said, jobs = _go(srv, body)
    assert early == ([], []), early
    assert sent == [jobs[0]] and said == [jobs[1]], (sent, said)  # the person's own, meant presses still do


def test_a_double_press_on_submit_this_one_sends_one_application(srv):
    async def body(page, jobs, sent, said):
        await page.click("#waits [data-act=start-all]")
        await page.wait_for_selector(SUBMIT)
        await page.wait_for_function(ARMED)
        await page.dblclick(SUBMIT)
        await page.wait_for_selector("#waits :text('Reviewing Technician (Example Litho)')")
        await page.wait_for_timeout(1200)  # (past the line's settle: nothing more comes of the second press)
        return list(sent), list(said), jobs

    sent, said, jobs = _go(srv, body)
    assert sent == [jobs[0]] and said == [], (sent, said)


def test_a_double_press_on_start_marks_and_sends_nothing(srv):
    """At the desk's own window size the second press of a double press on "Review them" landed on the line's
    "I submitted it myself" (on "Submit this one" at other widths). C4's Start (only review pages waiting: it opens the
    round at once) is the way in now, and its line draws those buttons away from where Start was; the second press is
    also sent at each of them, as it lands where the layout puts one there (a narrower window, a longer line)."""
    async def body(page, jobs, sent, said):
        await page.dblclick("#waits [data-act=start-all]")
        await page.wait_for_selector(SUBMIT)
        for sel in (APPLIED, SUBMIT):  # (a double press's second, landing on each send button as the line comes up)
            await page.evaluate("""(sel) => document.querySelector(sel)
              .dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, detail: 2}))""", sel)
        await page.wait_for_timeout(1200)
        return list(sent), list(said)

    assert _go(srv, body) == ([], [])


def test_a_key_held_on_submit_this_one_sends_only_the_application_shown(srv):
    async def body(page, jobs, sent, said):
        await page.click("#waits [data-act=start-all]")
        await page.wait_for_selector(SUBMIT)
        await page.wait_for_function(ARMED)
        await page.focus(SUBMIT)
        await page.keyboard.down("Enter")
        await page.wait_for_selector("#waits :text('Reviewing Technician (Example Litho)')")
        focused = await page.evaluate("() => document.activeElement.dataset.act || document.activeElement.tagName")
        await page.wait_for_function(ARMED)
        for _ in range(6):  # (the key still down: each of these is a repeat)
            await page.keyboard.down("Enter")
            await page.wait_for_timeout(60)
        await page.keyboard.up("Enter")
        await page.wait_for_timeout(500)
        shown = await page.inner_text("#waits")
        return list(sent), list(said), focused, shown, jobs

    sent, said, focused, shown, jobs = _go(srv, body, n=3)
    assert sent == [jobs[0]] and said == [], (sent, said)
    # (the keyboard is on the next line's Next, never back on its Submit; and the held key passed nothing over either)
    assert focused == "review-next", focused
    assert "Reviewing Technician (Example Litho)" in shown, shown


def test_the_keyboard_stays_on_submit_this_one_while_the_line_is_still_for_the_same_application(srv):
    """The line drawn again for the same job (another application reached its review page: "1 more" becomes "2
    more") keeps the keyboard where the person put it: their Enter sends the application they checked, never Next."""
    async def body(page, jobs, sent, said, desk):
        desk.applier.runs[jobs[2]].status = "running"  # (not at its review page yet)
        await page.evaluate("() => refresh()")
        await page.click("#waits [data-act=start-all]")
        await page.wait_for_selector(SUBMIT)
        await page.wait_for_function(ARMED)
        before = await page.inner_text("#waits")
        await page.focus(SUBMIT)
        desk.applier.runs[jobs[2]].status = "ready"
        await page.evaluate("() => refresh()")
        await page.wait_for_function("(was) => document.querySelector('#waits').innerText !== was", arg=before)
        focused = await page.evaluate("() => document.activeElement.dataset.act || document.activeElement.tagName")
        await page.keyboard.press("Enter")
        for _ in range(40):
            if sent:
                break
            await page.wait_for_timeout(100)
        return list(sent), focused, before, await page.inner_text("#waits"), jobs

    sent, focused, before, after, jobs = _go(srv, body, n=3, with_desk=True)
    assert "Reviewing Technician (Example Fab)" in before, before
    assert focused == "review-submit", (focused, after)
    assert sent == [jobs[0]], (sent, after)

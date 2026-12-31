"""Small fixes to what the person sees on the Job Desk page: the What and where button's words, the ready card's
"What went in", one count of passwords, the Openings table without the job systems' column, a failed search in a
sentence, and the notice's close mark. Each test opens the real page in a browser. Made-up employers only."""

import json
import time

import pytest
from conftest import browser_available, open_desk, person_browser, press_menu, run
from test_desk import _fit, _stopped_desk
from test_desk_buttons import _idle_desk

from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def _opening(i: int, company: str, title: str, score: int = 88, **more) -> dict:
    return {"company": company, "title": title, "url": f"https://careers.example.com/{i}", "location": "Phoenix, AZ",
            "fit": _fit(score), **more}


def test_what_and_where_shows_its_full_words_at_every_window_width(srv, job_apply_home):
    """The button was cut to a "W" between 1024 and 1280 px and to "What a…" at 1366: the bar's grid gave the right-hand
    group its room first. The right side now drops to a second line first, so the button's words are all shown."""
    desk = _idle_desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                seen = {}
                for width in (1000, 1280, 1366, 1600):
                    page = await browser.new_page(viewport={"width": width, "height": 800})
                    await open_desk(page, desk, "openings")
                    await page.wait_for_selector("#area-btn:not(:text-is('What and where'))")
                    seen[width] = await page.evaluate("""() => { const b = document.getElementById('area-btn');
                        return [b.scrollWidth <= b.clientWidth, b.getBoundingClientRect().width,
                                document.documentElement.scrollWidth <= document.documentElement.clientWidth]; }""")
                    await page.close()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    for width, (whole, wide, no_sideways) in run(go()).items():
        assert whole and wide > 110 and no_sideways, (width, whole, wide, no_sideways)


def test_a_ready_card_shows_what_went_in_open_until_the_person_closes_it(srv, job_apply_home):
    """A job ready to submit showed only Submit and Show in browser. Its What went in summary is now open, so the
    person sees what will be sent before pressing Submit. A stopped job's stays closed; one the person closes stays
    closed through the page's refreshes."""
    from job_apply.pipeline import Run, _went_in

    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    jobs = [srv.add_job(url=f"https://example.com/job/{i}", title="Technician", company="Example Fab")["job"]
            for i in range(2)]
    page_read = {"title": "Apply", "headings": ["My Information"],
                 "fields": [{"id": "1", "kind": "text", "label": "First Name *"}]}
    ready = Run(jobs[0]["id"], "Technician", "Example Fab", status="ready", reason="Filled and waiting.")
    stopped = Run(jobs[1]["id"], "Technician", "Example Fab", status="needs_you", need="questions",
                  reason="1 question.",
                  questions=[{"id": "9", "kind": "text", "label": "Desired pay", "required": True}])
    for r in (ready, stopped):
        _went_in(r, [{"id": "1", "value": "Sam"}], page_read)
    desk.applier.runs.update({jobs[0]["id"]: ready, jobs[1]["id"]: stopped})
    assert json.dumps(desk.state())

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                tab = await browser.new_page(viewport={"width": 1280, "height": 900})
                await tab.goto(desk.url)
                panel = tab.locator(f'#done details[data-went="{jobs[0]["id"]}"]')
                other = tab.locator(f'#needs details[data-went="{jobs[1]["id"]}"]')
                await panel.wait_for(state="attached")
                await tab.wait_for_function("(id) => document.querySelector(`#done details[data-went='${id}']`).open",
                                            arg=str(jobs[0]["id"]))
                seen = {"ready open": await panel.evaluate("(el) => el.open"),
                        "shows the answer": "Sam" in await panel.inner_text(),
                        "stopped open": await other.evaluate("(el) => el.open")}
                await panel.locator("summary").click()  # (the person closes it)
                await tab.wait_for_timeout(1700)  # (a refresh or two)
                seen["closed stays"] = not await panel.evaluate("(el) => el.open")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    assert run(go()) == {"ready open": True, "shows the answer": True, "stopped open": False, "closed stays": True}


def test_home_and_settings_say_the_same_count_of_saved_passwords(srv, job_apply_home):
    """Home said "0 of 8 saved" (the job systems) while Settings said "0 of 10" (those and the inbox's app password
    and the API key). Both now count the job systems' passwords, from one function; since then Home's Getting started
    has no passwords line, and Settings' count alone is left."""
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    names = desk.state()["passwords"]
    systems = [n for n in names if n not in ("email", "anthropic")]
    assert len(systems) < len(names)  # (the two own settings are in the state's list, not in the count)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#start-lines > .item")
                home = await page.evaluate("""() => [...document.querySelectorAll('#start-lines > .item')]
                    .map((i) => i.innerText).find((t) => t.includes('Make your site passwords'))""")
                await press_menu(page, "settings/passwords")
                settings = await page.inner_text("#pw-count")
                await browser.close()
                return home, settings
        finally:
            await desk.stop()

    home, settings = run(go())
    assert settings == f"0 of {len(systems)} saved", settings
    assert home is None, home  # (Home's Getting started has no line for them: the desk makes one at the first apply)


def test_the_openings_table_has_no_applies_on_column_and_the_fit_ring_says_what_it_means(srv, job_apply_home):
    """The Applies on column named job systems (Workday, iCIMS) that mean nothing to most people, and the Fit number
    was unexplained. The column is gone (the system is in the row's opened details); the ring says "88 out of 100".
    At 1000 px the header is one line, its cells level with each other."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer", ats="workday"),
                     _opening(2, "Example Litho", "Process Technician", 61, ats="icims")]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                seen = {}
                for width in (1280, 1000):
                    page = await browser.new_page(viewport={"width": width, "height": 900})
                    await open_desk(page, desk, "openings")
                    await page.wait_for_selector("#rows li.row")
                    seen[width] = await page.evaluate("""() => {
                        const head = [...document.querySelectorAll('.rows-head > *')]
                          .filter((c) => c.getClientRects().length);
                        const mids = new Set(head.map((c) => { const b = c.getBoundingClientRect();
                          return Math.round((b.top + b.bottom) / 2); }));
                        const ring = document.querySelector('#rows li.row .score');
                        return {head: head.map((c) => c.innerText.trim()).filter(Boolean), levelHeader: mids.size === 1,
                                sys: document.querySelectorAll('.c-sys').length,
                                text: document.querySelector('#rows').innerText,
                                aria: ring.getAttribute('aria-label'), title: ring.title}; }""")
                    if width == 1280:
                        await page.click("#rows li.row .score")
                        seen["open"] = await page.inner_text("#rows li.row")
                    await page.close()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    for width in (1280, 1000):
        s = seen[width]
        assert "Applies on" not in s["head"] and "Workday" not in s["text"] and s["sys"] == 0, s
        assert s["levelHeader"], s
        assert s["aria"] == ("88 out of 100: how well this job matches what you asked for: "
                             "Field Service Engineer at Example Fab, Phoenix"), s
        assert s["title"].startswith("88 out of 100: how well this job matches what you asked for"), s
    assert seen[1280]["head"] == ["Fit", "Job", "Pay", "Posted", "Status"], seen[1280]
    assert "Applies on Workday" in seen["open"], seen["open"]  # (kept inside the row's opened details)


def test_a_failed_search_says_a_sentence_and_keeps_the_technical_text_under_details(srv, job_apply_home):
    """A failed search showed the program's error. The main message is a plain sentence; the error is under a small
    Details, which a Python exception's name never leaves."""
    desk = _idle_desk(srv)
    desk.search.update(status="failed", error="KeyError: 'jobs'")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#notices .notice.bad")
                seen = await page.evaluate("""() => { const n = document.querySelector('#notices .notice.bad');
                    const d = n.querySelector('details'), sum = d && d.querySelector('summary');
                    return {open: d && d.open, summary: sum && sum.innerText,
                            main: [...n.childNodes].filter((c) => c !== d).map((c) => c.textContent).join('').trim(),
                            visible: n.innerText}; }""")
                await page.click("#notices .notice.bad summary")
                seen["after"] = await page.inner_text("#notices .notice.bad")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["main"] == ("Problem: the search didn't finish. Check your internet connection and press Find jobs "
                            "again."), seen
    assert seen["summary"] == "Details" and seen["open"] is False, seen
    assert "KeyError" not in seen["visible"], seen
    assert "KeyError: 'jobs'" in seen["after"], seen


def test_the_notices_close_mark_has_enough_contrast(srv, job_apply_home):
    """The close mark on a tip was grey on blue at 3.96 to 1; it now reads at 4.5 to 1 or better."""
    desk, _ = _stopped_desk(srv, {})

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.evaluate("""() => { const n = document.getElementById('notices'); n.innerHTML =
                    '<p class="notice info tip"><span>A tip</span>'
                    + '<button class="link close">\u2715</button></p>'; }""")
                ratio = await page.evaluate("""() => {
                    const lum = (rgb) => { const [r, g, b] = rgb.match(/[\\d.]+/g).slice(0, 3).map(Number)
                        .map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
                        return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
                    const x = document.querySelector('#notices .close');
                    const bg = getComputedStyle(x.parentElement).backgroundColor;
                    const [a, b] = [lum(getComputedStyle(x).color), lum(bg)].sort((p, q) => q - p);
                    return (a + 0.05) / (b + 0.05); }""")
                await browser.close()
                return ratio
        finally:
            await desk.stop()

    assert run(go()) >= 4.5

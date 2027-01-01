"""The Openings page's search box, tabs and filter drop-downs (the design's Version B: B1, B2, B3; its B8 tests 1 to
5). Each test opens the real page in a browser. Made-up employers only: the repo is public."""

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk import _fit
from test_desk_buttons import _idle_desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_TITLES = "() => [...document.querySelectorAll('#rows li.row a.title')].map((a) => a.innerText)"
# Each drop-down's summary (its words, the More filters number apart), and whether it's marked as set
_SAID = """() => Object.fromEntries([...document.querySelectorAll('#filters details.f')].map((d) => {
  const words = d.querySelector('summary .f-said');
  const count = d.querySelector('summary .count');
  return [d.dataset.f, [words.innerText.trim(), count && count.getClientRects().length ? count.innerText : null,
                        d.classList.contains('on')]];
}))"""


def _opening(i: int, company: str, title: str, score: int = 80, **more) -> dict:
    return {"company": company, "title": title, "url": f"https://careers.example.com/{i}", "location": "Phoenix, AZ",
            "fit": _fit(score), **more}


async def _until_titles(page, titles: list[str]) -> None:
    try:
        await page.wait_for_function(f"want => JSON.stringify(({_TITLES})()) === JSON.stringify(want)", arg=titles,
                                     timeout=10000)
    except Exception:
        assert await page.evaluate(_TITLES) == titles  # (says which differ)
        raise


def test_the_search_box_hides_rows_by_title_and_company_and_is_empty_after_a_reload(srv, job_apply_home):
    """B8's test 1. The top bar's search box, on Openings only, hides every row whose title and company together don't
    hold every word typed, whatever the case; a reload empties it."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer"),
                     _opening(2, "Example Litho", "Process Technician"),
                     _opening(3, "Example Etch", "Equipment Technician")]
    every = ["Field Service Engineer", "Process Technician", "Equipment Technician"]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "openings")
                await _until_titles(page, every)
                seen = {"placeholder": await page.get_attribute("#q", "placeholder"),
                        "type": await page.get_attribute("#q", "type"), "shown": await page.is_visible("#q")}
                said = {}
                for typed in ("technician", "LITHO", "etch technician", "technician fab", "example", "  field   fab "):
                    await page.fill("#q", typed)
                    await page.wait_for_timeout(50)
                    said[typed] = await page.evaluate(_TITLES)
                await page.wait_for_timeout(1700)  # (a refresh: what's typed still holds)
                said["after a refresh"] = await page.evaluate(_TITLES)
                await page.reload()
                await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
                await _until_titles(page, every)
                seen["after a reload"] = await page.input_value("#q")
                for at in ("home", "applications", "settings"):
                    await page.click(f".nav a[href='#{at}']")
                    await page.wait_for_function("(at) => document.body.dataset.page === at", arg=at)
                    seen[at] = await page.is_visible("#q")
                await browser.close()
                return seen, said
        finally:
            await desk.stop()

    seen, said = run(go())
    assert seen == {"placeholder": "Search a title or company", "type": "search", "shown": True,
                    "after a reload": "", "home": False, "applications": False, "settings": False}, seen
    assert said == {"technician": ["Process Technician", "Equipment Technician"],
                    "LITHO": ["Process Technician"],
                    "etch technician": ["Equipment Technician"],
                    "technician fab": [],  # (every word: none has both)
                    "example": every,
                    "  field   fab ": ["Field Service Engineer"],
                    "after a refresh": ["Field Service Engineer"]}, said


def test_each_drop_downs_summary_says_its_default_then_what_is_set(srv, job_apply_home):
    """B8's test 2. Each of the six drop-downs' summaries says its default, and once something is chosen in it, what
    is chosen, with the drop-down marked as set (on)."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer", ats="workday"),
                     _opening(2, "Example Litho", "Process Technician", ats="greenhouse")]

    async def choose(page, f: str, selector: str, settings: bool = True) -> None:
        await page.click(f"#filters details[data-f={f}] > summary")
        if settings:
            async with page.expect_response("**/api/settings"):
                await page.click(selector)
        else:
            await page.click(selector)
        await page.keyboard.press("Escape")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#rows a.title")
                seen = {"default": await page.evaluate(_SAID)}
                await choose(page, "sort", "[data-sort=pay]", settings=False)
                seen["best paid"] = (await page.evaluate(_SAID))["sort"]
                await choose(page, "sort", "[data-sort=newest]", settings=False)
                seen["newest"] = (await page.evaluate(_SAID))["sort"]
                await page.click("#filters details[data-f=pay] > summary")
                async with page.expect_response("**/api/settings"):
                    await page.fill("#min-pay", "50000")
                    await page.press("#min-pay", "Enter")
                await page.keyboard.press("Escape")
                await choose(page, "posted", "[data-posted='7']")
                await choose(page, "within", "[data-within='25']")
                await page.click("#filters details[data-f=workplace] > summary")
                for value in ("remote", "hybrid"):
                    async with page.expect_response("**/api/settings"):
                        await page.click(f"[data-chip=workplace][data-value={value}]")
                await page.keyboard.press("Escape")
                await choose(page, "more", "[data-chip=job_types][data-value=full_time]")
                await page.wait_for_timeout(1700)  # (a refresh: each says what the desk keeps)
                seen["set"] = await page.evaluate(_SAID)
                await choose(page, "sort", "[data-sort=fit]", settings=False)
                seen["best fit again"] = (await page.evaluate(_SAID))["sort"]
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["default"] == {"sort": ["Best fit", None, False], "pay": ["Pay: any", None, False],
                               "posted": ["Posted: any time", None, False],
                               "within": ["Within: any distance", None, False], "workplace": ["Workplace", None, False],
                               "more": ["More filters", None, False]}, seen["default"]
    assert seen["best paid"] == ["Best paid", None, True] and seen["newest"] == ["Newest", None, True], seen
    assert seen["set"] == {"sort": ["Newest", None, True], "pay": ["Pay: $50,000+", None, True],
                           "posted": ["Posted: last 7 days", None, True], "within": ["Within 25 miles", None, True],
                           "workplace": ["Workplace: remote, hybrid", None, True],
                           "more": ["More filters", "1", True]}, seen["set"]
    assert seen["best fit again"] == ["Best fit", None, False], seen


def test_the_more_filters_number_counts_what_is_set_inside_it(srv, job_apply_home):
    """B8's test 3. More filters' number counts one for a Status other than Any, and one for each pressed button or
    chosen company in its Type, Requirements, Job system and Company groups; at none it's hidden."""
    from job_apply.pipeline import Run

    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer", ats="workday"),
                     _opening(2, "Example Litho", "Process Technician", ats="greenhouse"),
                     _opening(3, "Example Etch", "Equipment Technician", ats="workday")]
    job = srv.add_job(url="https://careers.example.com/3", title="Equipment Technician", company="Example Etch")["job"]
    desk.applier.runs[job["id"]] = Run(job["id"], "Equipment Technician", "Example Etch", status="needs_you",
                                       need="stuck", reason="Waiting.")

    async def count(page) -> str | None:
        await page.wait_for_timeout(50)
        return (await page.evaluate(_SAID))["more"][1]

    async def press(page, selector: str) -> None:
        async with page.expect_response("**/api/settings"):
            await page.click(selector)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#rows a.title")
                await page.click("#more > summary")
                heads = await page.locator("#more .f-panel h3").all_inner_texts()
                seen = [await count(page)]
                await page.click("[data-stop=stuck]")
                seen.append(await count(page))
                await press(page, "[data-chip=job_types][data-value=full_time]")
                seen.append(await count(page))
                await press(page, "[data-chip=requirements][data-value=day_shift]")
                await press(page, "[data-chip=requirements][data-value=not_senior]")
                seen.append(await count(page))
                await press(page, "[data-chip=systems][data-value=workday]")
                seen.append(await count(page))
                async with page.expect_response("**/api/settings"):
                    await page.fill("#company-add", "Example Fab")
                    await page.press("#company-add", "Enter")
                seen.append(await count(page))
                await page.wait_for_timeout(1700)  # (a refresh: the same)
                seen.append(await count(page))
                await page.click("[data-stop=any]")
                seen.append(await count(page))
                await press(page, "[data-chip=requirements][data-value=day_shift]")
                seen.append(await count(page))
                await browser.close()
                return heads, seen
        finally:
            await desk.stop()

    heads, seen = run(go())
    assert heads == ["Status", "Type", "Requirements", "Job system", "Company"], heads
    assert seen == [None, "1", "2", "4", "5", "6", "6", "5", "4"], seen


def test_a_drop_down_closes_on_a_click_outside_and_on_escape_and_stays_open_through_refreshes(srv, job_apply_home):
    """B8's test 4. A drop-down opens on its summary and stays open through two refreshes (its panel isn't redrawn);
    a click outside closes it; Escape closes it and puts the focus back on its summary; a choice in Sort, Posted or
    Within closes it, while Workplace stays open for another press."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer")]
    opened = "() => [...document.querySelectorAll('details.f[open]')].map((d) => d.dataset.f || d.id)"

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#rows a.title")
                seen = {}
                await page.click("#filters details[data-f=workplace] > summary")
                seen["opened"] = await page.evaluate(opened)
                await page.wait_for_timeout(3200)  # (two refreshes)
                seen["after two refreshes"] = await page.evaluate(opened)
                seen["visible"] = await page.is_visible("[data-chip=workplace][data-value=remote]")
                async with page.expect_response("**/api/settings"):
                    await page.click("[data-chip=workplace][data-value=remote]")
                seen["after a workplace press"] = await page.evaluate(opened)
                await page.mouse.click(700, 860)  # (outside it: the page below the list)
                seen["after a click outside"] = await page.evaluate(opened)
                await page.click("#filters details[data-f=pay] > summary")
                await page.focus("#min-pay")
                await page.keyboard.press("Escape")
                seen["after escape"] = await page.evaluate(opened)
                seen["focus"] = await page.evaluate(
                    "() => document.activeElement.tagName + ' ' + document.activeElement.parentElement.dataset.f")
                await page.click("#filters details[data-f=pay] > summary")
                await page.click("#filters details[data-f=sort] > summary")  # (another opened: the first closes)
                seen["another"] = await page.evaluate(opened)
                await page.click("[data-sort=newest]")
                seen["after a sort"] = await page.evaluate(opened)
                await page.click("#filters details[data-f=posted] > summary")
                async with page.expect_response("**/api/settings"):
                    await page.click("[data-posted='14']")
                seen["after posted"] = await page.evaluate(opened)
                await page.click("#filters details[data-f=within] > summary")
                async with page.expect_response("**/api/settings"):
                    await page.click("[data-within='50']")
                seen["after within"] = await page.evaluate(opened)
                await page.click("#more > summary")
                await page.click("#more > summary")  # (its summary again: closed)
                seen["summary again"] = await page.evaluate(opened)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen == {"opened": ["workplace"], "after two refreshes": ["workplace"], "visible": True,
                    "after a workplace press": ["workplace"], "after a click outside": [], "after escape": [],
                    "focus": "SUMMARY pay", "another": ["sort"], "after a sort": [], "after posted": [],
                    "after within": [], "summary again": []}, seen


def test_the_not_interested_tab_lists_only_those_with_undo_and_is_hidden_at_zero(srv, job_apply_home):
    """B8's test 5. The Not interested tab lists every opening marked Not interested and nothing else, each with its
    Undo; Recommended and All leave them out; each tab's number counts its rows; the tab is hidden while there are
    none."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer"),
                     _opening(2, "Example Litho", "Process Technician"),
                     _opening(3, "Example Etch", "Equipment Technician"),
                     _opening(4, "Example Low", "Accountant", score=30)]
    tabs = """() => [...document.querySelectorAll('[data-filter]')].map((b) => [b.dataset.filter,
      b.getClientRects().length ? b.innerText.replace(/\\s+/g, ' ').trim() : null])"""

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await _until_titles(page, ["Field Service Engineer", "Process Technician", "Equipment Technician"])
                seen = {"none": await page.evaluate(tabs)}
                desk.not_interested("https://careers.example.com/2", "pay")
                desk.not_interested("https://careers.example.com/4", "title")
                await _until_titles(page, ["Field Service Engineer", "Equipment Technician"])
                await page.wait_for_selector("[data-filter=unwanted]:visible")
                seen["two"] = await page.evaluate(tabs)
                await page.click("[data-filter=all]")
                await _until_titles(page, ["Field Service Engineer", "Equipment Technician"])
                await page.click("[data-filter=unwanted]")
                await _until_titles(page, ["Process Technician", "Accountant"])
                seen["hash"] = await page.evaluate("location.hash")
                seen["undo"] = await page.locator("#rows li.row [data-ni-undo]").all_inner_texts()
                seen["ticks"] = await page.locator("#rows li.row [data-pick]:enabled").count()
                async with page.expect_response("**/api/not_interested/undo"):
                    await page.locator("#rows li.row [data-ni-undo]").first.click()
                await _until_titles(page, ["Accountant"])
                seen["one left"] = await page.evaluate(tabs)
                async with page.expect_response("**/api/not_interested/undo"):
                    await page.locator("#rows li.row [data-ni-undo]").first.click()
                await page.wait_for_selector("[data-filter=unwanted]", state="hidden")
                seen["after undo"] = await page.evaluate(tabs)
                await page.wait_for_selector("#rows a.title")
                seen["rows after"] = await page.evaluate(_TITLES)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["none"] == [["recommended", "Recommended 3"], ["all", "All 4"], ["unwanted", None]], seen
    assert seen["two"] == [["recommended", "Recommended 2"], ["all", "All 2"], ["unwanted", "Not interested 2"]], seen
    assert seen["hash"] == "#openings" and seen["undo"] == ["Undo", "Undo"] and seen["ticks"] == 0, seen
    assert seen["one left"] == [["recommended", "Recommended 3"], ["all", "All 3"],
                                ["unwanted", "Not interested 1"]], seen
    assert seen["after undo"] == [["recommended", "Recommended 3"], ["all", "All 4"], ["unwanted", None]], seen
    assert seen["rows after"] == ["Field Service Engineer", "Process Technician", "Equipment Technician"], seen


_PICK_ALL = "() => { const b = document.getElementById('pick-all'); return [b.checked, b.indeterminate]; }"
_TICKED = """() => [...document.querySelectorAll('#rows li.row')].filter((r) => r.querySelector('[data-pick]').checked)
  .map((r) => [r.querySelector('a.title').innerText, r.classList.contains('sel')])"""


def test_the_header_box_is_unticked_half_ticked_and_ticked_and_selects_and_clears(srv, job_apply_home):
    """B8's test 6. The table's header box (#pick-all) is unticked with nothing ticked, ticked when every recommended
    opening shown that can be applied to is, and half-ticked otherwise; pressed unticked it does what Select recommended
    does, pressed otherwise what Clear does. A ticked row is marked (sel), and a box ticked from the keyboard keeps the
    focus, ticked, through the refresh."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer"),
                     _opening(2, "Example Litho", "Process Technician"),
                     _opening(3, "Example Etch", "Equipment Technician"),
                     _opening(4, "Example Low", "Accountant", score=30)]
    three = ["Field Service Engineer", "Process Technician", "Equipment Technician"]

    async def state(page) -> list:
        return [await page.evaluate(_PICK_ALL), await page.evaluate(_TICKED)]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await _until_titles(page, three)
                seen = {"label": await page.get_attribute("#pick-all", "aria-label"), "none": await state(page)}
                await page.focus("[data-pick='https://careers.example.com/2']")
                await page.keyboard.press("Space")
                await page.wait_for_selector("#rows li.row.sel")
                await page.wait_for_timeout(1700)  # (a refresh)
                seen["focus"] = await page.evaluate("document.activeElement.dataset.pick || ''")
                seen["one"] = await state(page)
                await page.click("#pick-all")  # (half-ticked: Clear)
                seen["cleared"] = await state(page)
                await page.click("#pick-all")  # (unticked: Select recommended)
                seen["all"] = await state(page)
                await page.click("[data-filter=all]")
                await _until_titles(page, [*three, "Accountant"])
                await page.check("[data-pick='https://careers.example.com/4']")
                seen["and one more"] = await page.evaluate(_PICK_ALL)
                await page.uncheck("[data-pick='https://careers.example.com/1']")
                seen["one off"] = await page.evaluate(_PICK_ALL)
                await page.click("#pick-all")  # (half-ticked: Clear)
                seen["cleared again"] = await state(page)
                await page.evaluate("selectRecommended()")
                seen["select recommended"] = await page.evaluate(_PICK_ALL)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen == {"label": "Select the recommended openings shown",
                    "none": [[False, False], []],
                    "focus": "https://careers.example.com/2",
                    "one": [[False, True], [["Process Technician", True]]],
                    "cleared": [[False, False], []],
                    "all": [[True, False], [[t, True] for t in three]],
                    "and one more": [True, False],
                    "one off": [False, True],
                    "cleared again": [[False, False], []],
                    "select recommended": [True, False]}, seen


def test_a_row_where_the_desk_goes_all_the_way_says_so_in_its_opened_details(srv, job_apply_home):
    """B8's test 8, as changed: there is no Applies on column (job systems' names mean nothing to most people). The job
    system is said in the row's opened details (press the score), under it, only where the desk goes all the way (the
    live check's employers: data/desk_handled.yaml), "Goes all the way" with its tooltip. A row without it has none."""
    from job_apply import config

    assert "intel" in config.handled_employers() and "example fab" not in config.handled_employers()
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Intel", "Module Equipment Technician"),
                     _opening(2, "Example Fab", "Field Service Engineer")]
    systems = {r["title"]: r["system"]["name"] for r in desk.state()["listings"]}
    cells = """() => Object.fromEntries([...document.querySelectorAll('#rows li.row')].map((r) => {
      const line = r.querySelector('.sys-line'), handled = r.querySelector('.handled');
      return [r.querySelector('a.title').innerText, [r.querySelectorAll('.c-sys').length, line ? line.innerText : null,
              handled ? handled.title : null, r.querySelectorAll('.handled').length]];
    }))"""

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await _until_titles(page, ["Module Equipment Technician", "Field Service Engineer"])
                closed = await page.evaluate(cells)
                for button in await page.query_selector_all("#rows li.row button[data-parts]"):
                    await button.click()
                seen = await page.evaluate(cells)
                await browser.close()
                return closed, seen
        finally:
            await desk.stop()

    closed, seen = run(go())
    tip = ("In the plugin's live check, the desk took a test applicant at this employer all the way to the review "
           "page.")
    assert all(systems.values()), systems
    handled, other = "Module Equipment Technician", "Field Service Engineer"
    assert closed == {handled: [0, None, None, 0], other: [0, None, None, 0]}, closed
    assert seen == {handled: [0, f"Applies on {systems[handled]}\nGoes all the way", tip, 1],
                    other: [0, f"Applies on {systems[other]}", None, 0]}, seen


# Where each line's cells sit: the six rows' and the header's (the box, Fit, Job, Pay, Posted, Status)
_PLACES = """() => {
  const box = (el) => el.getBoundingClientRect();
  const lines = [...document.querySelectorAll('#rows li.row'), document.querySelector('.rows-head')].map((row) => {
    const cells = [...row.children], at = row.getBoundingClientRect();
    const [pick, fit, job, pay, posted, status] = cells.map(box);
    return {cells: cells.length, roles: [...new Set(cells.map((c) => c.getAttribute('role')))],
            twoLines: [pay, posted].every((c) => c.top >= job.bottom - 1),
            firstLine: [pick, fit, status].every((c) => c.top < job.bottom && c.bottom > job.top),
            inOrder: pay.left >= job.left - 1 && pay.right <= posted.left + 1 && posted.right <= status.left + 1,
            inRow: cells.map(box).every((c) => c.left >= at.left - 1 && c.right <= at.right + 1),
            cut: cells.filter((c) => c.scrollWidth > c.clientWidth + 1).map((c) => c.className || c.innerText)};
  });
  const first = document.querySelector('#rows li.row'), content = document.getElementById('content');
  return {lines, sideways: document.documentElement.scrollWidth > document.documentElement.clientWidth,
          content: content.scrollWidth > content.clientWidth,
          title: first.innerText.split('Senior Field Service Engineer').length - 1,
          pay: first.querySelectorAll('.pay').length, when: first.querySelectorAll('.when').length};
}"""


def test_at_1000_pixels_pay_and_posted_sit_under_the_job_cell(srv, job_apply_home):
    """B8's test 9. At 1000px wide each row is two lines: the box, Fit, Job and Status on the first, Pay and Posted
    under the Job cell, in that order; the header is one line (Pay and Posted aren't drawn in it). Nothing is cut off
    (no cell wider than it shows, no sideways scroll) and nothing is doubled (each cell once). At 1440px they're one
    line, beside the Job cell."""
    desk = _idle_desk(srv)
    long = "Example Semiconductor Equipment and Materials Holdings"
    desk.listings = [_opening(1, long, "Senior Field Service Engineer, Lithography and Metrology Systems",
                              ats="workday", posted="2026-10-12"),
                     _opening(2, "Example Litho", "Process Technician")]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                seen = {}
                for width in (1000, 1440):
                    page = await browser.new_page(viewport={"width": width, "height": 900})
                    await open_desk(page, desk, "openings")
                    await page.wait_for_selector("#rows li.row .c-posted")
                    seen[width] = await page.evaluate(_PLACES)
                    await page.close()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    narrow, wide = seen[1000], seen[1440]
    assert [line["roles"] for line in narrow["lines"]] == [["cell"], ["cell"], ["columnheader"]], narrow
    for line in narrow["lines"][:2]:
        assert {**line, "roles": None} == {"cells": 6, "roles": None, "twoLines": True, "firstLine": True,
                                           "inOrder": True, "inRow": True, "cut": []}, narrow
    # (the header is one line: Pay and Posted, which sit under the Job cell in a row, aren't drawn in it)
    head = narrow["lines"][2]
    assert head["cells"] == 6 and head["firstLine"] and head["cut"] == [], narrow
    assert not narrow["sideways"] and not narrow["content"], narrow
    assert (narrow["title"], narrow["pay"], narrow["when"]) == (1, 1, 1), narrow
    for line in wide["lines"]:
        assert not line["twoLines"] and line["inOrder"] and line["inRow"] and line["cut"] == [], wide
    assert not wide["sideways"] and not wide["content"], wide


# The apply bar as the person sees it: shown or not, its words left to right, the count, Apply's words, and the page's
# padding at its foot (the bar never covers the last row)
_BAR = """() => {
  const bar = document.querySelector('.applybar'), apply = document.getElementById('apply');
  const row = [...bar.querySelectorAll('#apply-count, label, button')].map((el) => el.innerText.trim());
  return {shown: bar.getClientRects().length > 0, count: document.getElementById('apply-count').innerText,
          apply: apply.innerText.trim(), arrow: apply.querySelectorAll('svg use[href="#i-arrow"]').length,
          disabled: apply.disabled, row,
          tips: [...bar.querySelectorAll('label')].map((l) => l.title),
          switches: [...bar.querySelectorAll('label input')]
            .map((i) => i.id + (i.classList.contains('switch') ? ' switch' : '')),
          pad: parseFloat(getComputedStyle(document.getElementById('content')).paddingBottom),
          atFoot: bar.getClientRects().length > 0 && innerHeight - bar.getBoundingClientRect().bottom < 60};
}"""


def test_the_apply_bar_shows_only_while_something_is_ticked_and_counts_it(srv, job_apply_home):
    """B8's test 7. The apply bar (B5) is hidden while nothing is ticked; ticked, it floats at the window's foot with
    how many are selected, the three switches, Clear and Apply, whose words count the jobs ("Apply to 1 job", "Apply to
    2 jobs"), and the page has 96px more room at its foot; Clear hides it again."""
    desk = _idle_desk(srv)
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer"),
                     _opening(2, "Example Litho", "Process Technician"),
                     _opening(3, "Example Etch", "Equipment Technician")]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await _until_titles(page, ["Field Service Engineer", "Process Technician", "Equipment Technician"])
                seen = {"none": await page.evaluate(_BAR)}
                await page.check("[data-pick='https://careers.example.com/1']")
                await page.wait_for_selector(".applybar", state="visible")
                seen["one"] = await page.evaluate(_BAR)
                await page.check("[data-pick='https://careers.example.com/3']")
                await page.wait_for_timeout(1700)  # (a refresh: the same)
                seen["two"] = await page.evaluate(_BAR)
                await page.click(".applybar [data-act=select-none]")
                await page.wait_for_selector(".applybar", state="hidden")
                seen["cleared"] = await page.evaluate(_BAR)
                seen["clears"] = await page.locator("[data-act=select-none]").count()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    none, one, two = seen["none"], seen["one"], seen["two"]
    assert not none["shown"] and none["disabled"] and not none["atFoot"], none
    assert seen["cleared"] == none and seen["clears"] == 1, seen
    assert one["shown"] and one["atFoot"] and not one["disabled"] and one["arrow"] == 1, one
    assert (one["count"], one["apply"]) == ("1 selected", "Apply to 1 job"), one
    assert (two["count"], two["apply"]) == ("2 selected", "Apply to 2 jobs"), two
    assert two["row"] == ["2 selected", "Submit for me", "Tailor my resume", "Cover letter", "Clear",
                          "Apply to 2 jobs"], two
    assert two["tips"] == ["Submit for me when nothing on an application needs a look from me",
                           "Tailor my resume for each job", "Write a cover letter for each job"], two
    assert two["switches"] == ["auto switch", "tailor switch", "letters switch"], two
    assert one["pad"] - none["pad"] == 96 and two["pad"] == one["pad"], (none, one, two)


def test_the_applications_page_lists_the_applications_in_its_own_list_and_its_tabs_filter_them(
        srv, job_apply_home, monkeypatch):
    """B8's test 10. The Applications page has its own card: the applications in #app-rows (none in the openings'
    #rows), under tabs with their numbers (All, Waiting with its follow-ups, Heard back, Interviews, Closed) that filter
    them, and the columns Job, Applied, Last heard, Status and one without a header. The Openings tabs aren't there."""
    from test_desk import _after_submit_jobs

    _after_submit_jobs(srv, monkeypatch)
    desk = _idle_desk(srv)
    read = """() => ({
      companies: [...document.querySelectorAll('#app-rows li.row .meta')].map((m) => m.innerText.trim()),
      tabs: [...document.querySelectorAll('#app-groups button')].map((b) => [b.dataset.appGroup,
        b.innerText.replace(/\\s+/g, ' ').trim(), b.getAttribute('aria-pressed')]),
      head: [...document.querySelectorAll('[aria-labelledby=apps-h] [role=columnheader]')]
        .map((h) => h.innerText.trim()),
      openingRows: document.querySelectorAll('#rows li.row.app').length,
      openingTabs: [...document.querySelectorAll('[data-filter]')].filter((b) => b.getClientRects().length).length,
    })"""
    cells = """() => [...document.querySelectorAll('#app-rows li.row')].filter((r) => r.innerText.includes('Quiet Fab'))
      .map((r) => [...r.children].map((c) => [c.getAttribute('role'), c.innerText.replace(/\\s+/g, ' ').trim()]))[0]"""

    async def press(page, group: str) -> dict:
        await page.click(f"#app-groups [data-app-group={group}]")
        await page.wait_for_selector(f"[data-app-group={group}][aria-pressed=true]")
        return await page.evaluate(read)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "applications")
                await page.wait_for_selector("#app-rows li.row >> nth=9")
                seen = {"all": await page.evaluate(read), "quiet": await page.evaluate(cells)}
                seen["interviews"] = await press(page, "interviews")
                seen["closed"] = await press(page, "closed")
                seen["waiting"] = await press(page, "waiting")
                await page.wait_for_timeout(1700)  # (a refresh: the tab and its rows stay)
                seen["later"] = await page.evaluate(read)
                seen["back to all"] = await press(page, "all")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    every = seen["all"]
    assert every["head"] == ["Job", "Applied", "Last heard", "Status", ""], every
    assert every["openingRows"] == 0 and every["openingTabs"] == 0, every
    assert sorted(every["companies"]) == sorted(["Quiet Fab", "Fresh Fab", "Ready Fab", "Ack Fab", "Quiz Fab",
                                                 "Talk Fab", "Test Fab", "Offer Fab", "No Fab", "Gone Fab"]), every
    assert [t[:2] for t in every["tabs"]] == [["all", "All 10"], ["waiting", "Waiting 3, 1 to follow up"],
                                              ["heard", "Heard back 2"], ["interviews", "Interviews 3"],
                                              ["closed", "Closed 2"]], every
    assert seen["quiet"] == [["cell", "Technician Quiet Fab"], ["cell", "2026-10-01"], ["cell", "No reply yet"],
                             ["cell", "Applied Follow-up due 2026-10-11"], ["cell", "Follow up"]], seen["quiet"]
    assert sorted(seen["interviews"]["companies"]) == ["Offer Fab", "Talk Fab", "Test Fab"], seen
    assert sorted(seen["closed"]["companies"]) == ["Gone Fab", "No Fab"], seen
    assert sorted(seen["waiting"]["companies"]) == ["Fresh Fab", "Quiet Fab", "Ready Fab"], seen
    assert seen["later"] == seen["waiting"], seen
    assert [t[2] for t in seen["waiting"]["tabs"]] == ["false", "true", "false", "false", "false"], seen
    assert seen["back to all"]["companies"] == every["companies"], seen


# The Applications page's rows, each by its company: its status pill's words, and its Change status menu (or None): its
# button's label and icon, whether it's open and its panel shown, the statuses it lists and the one ticked
_MENUS = """() => Object.fromEntries([...document.querySelectorAll('#app-rows li.row')].map((r) => {
  const menu = r.querySelector('.c-acts details.menu'), summary = menu && menu.querySelector('summary');
  return [r.querySelector('.meta').innerText.trim(), {pill: r.querySelector('.state .pill').innerText.trim(),
    menu: menu ? {label: summary.getAttribute('aria-label'), icon: summary.querySelector('use').getAttribute('href'),
      open: menu.open, shown: menu.querySelector('.menu-panel').checkVisibility(),
      choices: [...menu.querySelectorAll('.menu-panel button')].map((b) => b.textContent.trim()),
      ticked: [...menu.querySelectorAll('.menu-panel [aria-pressed=true]')].map((b) => b.dataset.status)} : null}];
}))"""
_PILL_IS = """([company, words]) => [...document.querySelectorAll('#app-rows li.row')].some((r) =>
  r.querySelector('.meta').innerText.trim() === company
  && r.querySelector('.state .pill').innerText.trim() === words)"""
_HEARD_IS = """([company, words]) => [...document.querySelectorAll('#app-rows li.row')].some((r) =>
  r.querySelector('.meta').innerText.trim() === company
  && r.querySelector('.c-heard').innerText.replace(/\\s+/g, ' ').trim() === words)"""
# the control in focus: its tag, the job of the menu it's in, and which of the five it is (none for the menu's button)
_FOCUS = """() => { const f = document.activeElement, d = f && f.closest('details.menu');
  return [f.tagName, d ? d.dataset.menu : null, ...(f.dataset.status ? [f.dataset.status] : [])]; }"""


def test_a_refresh_as_a_menu_opens_or_closes_leaves_it_as_it_is(srv, monkeypatch):
    """CI, Dec 31: the browser says that a menu opened a moment after it did, and a refresh in between drew it shut (or
    one just closed open again)."""
    from test_desk import _after_submit_jobs

    quiet = _after_submit_jobs(srv, monkeypatch)["Quiet Fab"]
    desk = _idle_desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "applications")
                await page.wait_for_selector("#app-rows li.row >> nth=9")
                seen = []
                for _ in range(2):
                    seen.append(await page.evaluate("""async (id) => {
                      const menu = () => document.querySelector(`#app-rows details[data-menu='${id}']`);
                      menu().querySelector('summary').click();
                      renderApps();
                      const at = menu().open;
                      await new Promise((r) => setTimeout(r, 200));
                      return [at, menu().open]; }""", quiet))
                return seen
        finally:
            await desk.stop()

    assert run(go()) == [[True, True], [False, False]]


def test_change_status_sets_each_of_the_five_through_the_route_and_closes_as_the_drop_downs_do(
        srv, job_apply_home, monkeypatch):
    """C8 through the page. Each application sent in or further along has, in its row's last cell, the i-more button
    labelled Change status, opening a menu of the five statuses with the one it's at ticked; the one filled and never
    sent (Ready Fab, which the route refuses) has none. Each of the five pressed reaches /api/job/{id}/status, the
    tracker holds it, the menu closes, and the row is drawn again with it (its pill, its tick). The menu stays open
    through two refreshes; one opened closes another; Escape closes it with the focus back on its button, and so does a
    click outside it. An error from the route is said as the page says other errors (an alert)."""
    from test_desk import _after_submit_jobs

    ids = _after_submit_jobs(srv, monkeypatch)
    desk = _idle_desk(srv)
    quiet, offer = ids["Quiet Fab"], ids["Offer Fab"]
    menu = "#app-rows details[data-menu='{}']"
    posted: list = []
    held: list[bool] = []
    alerts: list[str] = []

    async def on_dialog(d):
        alerts.append(d.message)
        await d.dismiss()

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                page.on("request", lambda r: posted.append(r.post_data_json) if r.url.endswith("/status") else None)
                page.on("dialog", on_dialog)
                # (the page's refreshes, held off further down by this switch. Taking a route off while it still aborts
                # a request can leave that request with no answer, and the page waiting on it)
                await page.route("**/api/state*", lambda route: route.abort() if held else route.continue_())
                await open_desk(page, desk, "applications")
                await page.wait_for_selector("#app-rows li.row >> nth=9")
                seen = {"first": await page.evaluate(_MENUS)}
                await page.click(menu.format(quiet) + " > summary")
                seen["opened"] = (await page.evaluate(_MENUS))["Quiet Fab"]["menu"]
                await page.wait_for_timeout(3200)  # (two refreshes)
                seen["after two refreshes"] = (await page.evaluate(_MENUS))["Quiet Fab"]["menu"]
                # (the row's own HTML changes while its menu is open, a reply logged: the row is drawn anew, its menu
                # still open, the focus on the control it was on, the menu's button and then one of its five)
                seen["redrawn"] = []
                for focus, category, day in ((None, "confirmation", "2026-10-14"), ("offer", "other", "2026-10-15")):
                    if focus:
                        await page.focus(menu.format(quiet) + f" [data-status={focus}]")
                    before = await page.evaluate(_FOCUS)
                    srv.log_email(quiet, f"quiet-{category}", category, "A reply", day)
                    words = f"Heard {day}: " + {"confirmation": "confirmation", "other": "other email"}[category]
                    await page.wait_for_function(_HEARD_IS, arg=["Quiet Fab", words])
                    row = (await page.evaluate(_MENUS))["Quiet Fab"]
                    seen["redrawn"].append((before, row["menu"]["open"], row["menu"]["shown"],
                                            await page.evaluate(_FOCUS)))
                await page.keyboard.press("Escape")
                seen["after escape"] = (await page.evaluate(_MENUS))["Quiet Fab"]["menu"]["open"]
                seen["focus"] = await page.evaluate("() => [document.activeElement.tagName, "
                                                    "document.activeElement.parentElement.dataset.menu]")
                await page.click(menu.format(quiet) + " > summary")
                await page.mouse.click(700, 880)  # (outside it: the page below the list)
                seen["after a click outside"] = (await page.evaluate(_MENUS))["Quiet Fab"]["menu"]["open"]
                await page.click(menu.format(quiet) + " > summary")
                # (one at a time. By the keyboard: the open menu's choices may lie over the next row's button, where
                # a press of the mouse would choose one of them)
                await page.focus(menu.format(ids["Talk Fab"]) + " > summary")
                await page.keyboard.press("Enter")
                await page.wait_for_selector(menu.format(ids["Talk Fab"]) + "[open]")
                seen["another"] = sorted(c for c, m in (await page.evaluate(_MENUS)).items()
                                         if m["menu"] and m["menu"]["open"])
                await page.keyboard.press("Escape")
                seen["set"] = []
                for status, words in (("interviewing", "Interviewing"), ("offer", "Offer"), ("rejected", "Rejected"),
                                      ("withdrawn", "Withdrawn"), ("applied", "Applied")):
                    await page.click(menu.format(quiet) + " > summary")
                    async with page.expect_response(f"**/api/job/{quiet}/status"):
                        await page.click(menu.format(quiet) + f" [data-status={status}]")
                    await page.wait_for_function(_PILL_IS, arg=["Quiet Fab", words])
                    shut = not (await page.evaluate(_MENUS))["Quiet Fab"]["menu"]["open"]
                    await page.click(menu.format(quiet) + " > summary")
                    row = (await page.evaluate(_MENUS))["Quiet Fab"]
                    await page.keyboard.press("Escape")
                    seen["set"].append((status, shut, row["pill"], row["menu"]["ticked"],
                                        srv.tracker().get(quiet)["status"]))
                # (the route refuses: Offer Fab was put back to filled and never sent since its row was drawn, the
                # page's refreshes held off meanwhile so its row stays as it was)
                held.append(True)
                await page.wait_for_timeout(1700)  # (a refresh under way when it began has landed)
                srv.update_job(offer, status="ready_to_submit")
                await page.click(menu.format(offer) + " > summary")
                async with page.expect_response(f"**/api/job/{offer}/status"):
                    await page.click(menu.format(offer) + " [data-status=rejected]")
                held.clear()
                await page.wait_for_function(_PILL_IS, arg=["Offer Fab", "Ready to submit"])  # (drawn again)
                seen["refused"] = (await page.evaluate(_MENUS))["Offer Fab"]
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    five = ["Applied", "Interviewing", "Offer", "Rejected", "Withdrawn"]
    first = seen["first"]
    assert first["Ready Fab"] == {"pill": "Ready to submit", "menu": None}, first
    for company, (pill, status) in {"Quiet Fab": ("Applied", "applied"), "Talk Fab": ("Interviewing", "interviewing"),
                                    "Offer Fab": ("Offer", "offer"), "No Fab": ("Rejected", "rejected"),
                                    "Gone Fab": ("Withdrawn", "withdrawn")}.items():
        named = f"Change status: Technician at {company}"
        assert first[company] == {"pill": pill, "menu": {"label": named, "icon": "#i-more", "open": False,
                                                         "shown": False, "choices": five, "ticked": [status]}}, first
    assert sum(1 for row in first.values() if row["menu"]) == 9, first  # (every application but Ready Fab)
    assert seen["opened"] == {**first["Quiet Fab"]["menu"], "open": True, "shown": True}, seen
    assert seen["after two refreshes"] == seen["opened"], seen
    assert seen["redrawn"] == [(["SUMMARY", str(quiet)], True, True, ["SUMMARY", str(quiet)]),
                               (["BUTTON", str(quiet), "offer"], True, True, ["BUTTON", str(quiet), "offer"])], seen
    assert seen["after escape"] is False and seen["focus"] == ["SUMMARY", str(quiet)], seen
    assert seen["after a click outside"] is False and seen["another"] == ["Talk Fab"], seen
    assert seen["set"] == [(status, True, words, [status], status) for status, words in (
        ("interviewing", "Interviewing"), ("offer", "Offer"), ("rejected", "Rejected"), ("withdrawn", "Withdrawn"),
        ("applied", "Applied"))], seen["set"]
    assert posted == [{"status": s} for s in ("interviewing", "offer", "rejected", "withdrawn", "applied", "rejected")]
    assert alerts == ["That job hasn't been sent yet. If you sent it on the site yourself, press I submitted it myself "
                      "on its card on Home (under More, if it isn't in view)."], alerts
    assert seen["refused"] == {"pill": "Ready to submit", "menu": None}, seen["refused"]
    assert srv.tracker().get(offer)["status"] == "ready_to_submit"


@pytest.mark.parametrize("standalone", [True, False])
def test_a_desk_without_claude_offers_no_tailoring_prep_me_or_follow_up(srv, job_apply_home, monkeypatch, standalone):
    """C9's test 10, the page's part. On a desk run on its own (state.standalone) the apply bar has no Tailor my resume
    switch and no word on tailoring, and the Applications page has no Prep me and no Follow up (each copies a request
    to paste to Claude); inside Claude all three are there. The Follow-up due pill stays, its tooltip naming Claude only
    inside Claude; Change status is there either way."""
    from test_desk import _after_submit_jobs

    _after_submit_jobs(srv, monkeypatch)
    desk = _idle_desk(srv)
    desk.standalone = standalone
    desk.listings = [_opening(1, "Example Fab", "Field Service Engineer")]
    bar = """() => ({
      tailor: document.getElementById('tailor').getClientRects().length > 0,
      hint: document.getElementById('tailor-hint').innerText,
      switches: [...document.querySelectorAll('.applybar input.switch')].filter((s) => s.getClientRects().length)
        .map((s) => s.id),
    })"""
    apps = """() => ({
      prep: document.querySelectorAll('#app-rows [data-act=prep]').length,
      follow: document.querySelectorAll('#app-rows [data-act=follow-up]').length,
      due: [...document.querySelectorAll('#app-rows .state .pill.warn')].map((p) => [p.innerText, p.title]),
      menus: document.querySelectorAll('#app-rows details.menu').length,
    })"""

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.check("[data-pick='https://careers.example.com/1']")
                await page.wait_for_selector(".applybar", state="visible")
                seen = {"bar": await page.evaluate(bar)}
                await page.click(".nav a[href='#applications']")
                await page.wait_for_selector("#app-rows li.row >> nth=9")
                seen["apps"] = await page.evaluate(apps)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    tip = "No reply 10 days after you applied."
    if standalone:
        assert seen["bar"] == {"tailor": False, "hint": "", "switches": ["auto", "letters"]}, seen
        assert seen["apps"] == {"prep": 0, "follow": 0, "due": [["Follow-up due 2026-10-11", tip]], "menus": 9}, seen
    else:
        # (with Submit for me off the bar says one line, "You press Submit for each one.": no "Off:" lines)
        assert seen["bar"] == {"tailor": True, "hint": "",
                               "switches": ["auto", "tailor", "letters"]}, seen
        assert seen["apps"] == {"prep": 4, "follow": 1, "menus": 9, "due": [[
            "Follow-up due 2026-10-11",
            tip + " Follow up copies a request for Claude to draft a polite follow-up email (saved as a Gmail draft, "
                  "for you to send): paste it to Claude. Nothing is sent anywhere."]]}, seen


_STORE_NOTES = """() => Object.fromEntries([...document.querySelectorAll('#rows li.row')].map((r) => [
  r.querySelector('[data-pick]').dataset.pick.split('/').pop(),
  (r.querySelector('.same-job') || {}).innerText || null]))"""


def _stores(*more):
    """Three stores of one employer's one job (from Chandler: Gilbert nearest, then Mesa, Tucson) and `more`."""
    return [_opening(i, "Example Grocer", f"Cashier - {town}", location=f"{town}, AZ", score=score)
            for i, (town, score) in enumerate([("Tucson", 90), ("Gilbert", 60), ("Mesa", 70)], 1)] + list(more)


def _run_stores(srv, desk, steps):
    """Opens the card with the desk's listings, then `steps(page)` (which returns what it saw)."""
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await open_desk(page, desk, "openings")
                await page.wait_for_selector("#rows li.row")
                seen = await steps(page)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    return run(go())


def _no_home(job_apply_home):
    import yaml
    path = job_apply_home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    del profile["personal"]["address"]["city"]
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")


async def _ticked(page) -> list:
    return sorted(t for t, _ in await page.evaluate(_TICKED))


def test_select_recommended_ticks_only_the_nearest_store_of_one_job_and_says_so(srv, job_apply_home):
    """A chain's one job at three stores: Select recommended ticks the nearest only (the others stay shown and can be
    ticked by hand), and the rows say so in plain words."""
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))

    async def steps(page):
        seen = {"notes": await page.evaluate(_STORE_NOTES)}
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        seen["ticked"] = await _ticked(page)
        await page.check("[data-pick='https://careers.example.com/1']")  # (by hand: Tucson too)
        seen["by hand"] = await _ticked(page)
        seen["disabled"] = await page.evaluate(
            "() => [...document.querySelectorAll('[data-pick]')].filter((b) => b.disabled).length")
        return seen

    seen = _run_stores(srv, desk, steps)
    assert seen["notes"] == {"1": "Same job nearer you: Gilbert, AZ",
                             "2": "Same job at 2 other places: this one is nearest you",
                             "3": "Same job nearer you: Gilbert, AZ", "9": None}, seen
    assert seen["ticked"] == ["Cashier - Gilbert", "Field Service Engineer"], seen
    assert seen["by hand"] == ["Cashier - Gilbert", "Cashier - Tucson", "Field Service Engineer"]
    assert seen["disabled"] == 0


def test_when_the_nearest_store_is_held_or_blocked_the_next_one_is_ticked(srv, job_apply_home):
    desk = _idle_desk(srv)
    stores = _stores()
    stores[1]["fit"] = _fit(60, blocked=True, recommended=False)  # (Gilbert, the nearest)
    desk.listings = stores

    async def steps(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Cashier - Mesa"]


def test_with_one_store_already_sent_select_recommended_ticks_none_of_that_job(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))
    srv.tracker().upsert({"url": "https://careers.example.com/1", "title": "Cashier - Tucson",
                          "company": "Example Grocer"}, status="applied")

    async def steps(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Field Service Engineer"]


def test_with_one_store_sent_today_through_update_select_recommended_ticks_none_of_that_job(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))
    t = srv.tracker()
    job, _ = t.upsert({"url": "https://careers.example.com/1", "title": "Cashier - Tucson",
                       "company": "Example Grocer"})
    t.update(job["id"], status="applied")  # (sent now: today)

    async def steps(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Field Service Engineer"]


def test_a_store_ticked_by_hand_is_that_jobs_one_and_so_is_one_under_way(srv, job_apply_home):
    """The person ticked the Tucson store: Select recommended adds no other store of that job. One store's
    application under way does the same."""
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))

    async def steps(page):
        await page.check("[data-pick='https://careers.example.com/1']")
        await page.evaluate("selectRecommended()")
        await page.wait_for_function("() => document.querySelectorAll('#rows li.row.sel').length >= 2")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Cashier - Tucson", "Field Service Engineer"]

    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))
    from job_apply.pipeline import Run
    job = srv.add_job(url="https://careers.example.com/3", title="Cashier - Mesa", company="Example Grocer")["job"]
    desk.applier.runs[job["id"]] = Run(job["id"], "Cashier - Mesa", "Example Grocer", status="needs_you",
                                       need="stuck", reason="Waiting.")

    async def later(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, later) == ["Field Service Engineer"]


def test_with_no_home_town_the_nearest_is_the_best_fit_and_the_line_names_no_place(srv, job_apply_home):
    _no_home(job_apply_home)
    desk = _idle_desk(srv)
    desk.listings = _stores()

    async def steps(page):
        seen = {"notes": await page.evaluate(_STORE_NOTES)}
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return {**seen, "ticked": await _ticked(page)}

    seen = _run_stores(srv, desk, steps)
    assert seen["ticked"] == ["Cashier - Tucson"], seen
    assert seen["notes"] == {"1": "Same job at 2 other places", "2": "Same job at another place",
                             "3": "Same job at another place"}, seen


_TWICE = """() => Object.fromEntries([...document.querySelectorAll('#rows li.row')].map((r) => [
  r.querySelector('[data-pick]').dataset.pick.split('/').pop(),
  (r.querySelector('.same-job-twice') || {}).innerText || null]))"""


def _sent_store(srv, applied_at=None):
    """Tucson's store (the first) sent: now, or at `applied_at`."""
    t = srv.tracker()
    job, _ = t.upsert({"url": "https://careers.example.com/1", "title": "Cashier - Tucson",
                       "company": "Example Grocer",
                       "location": "Tucson, AZ"})
    t.update(job["id"], status="applied")
    if applied_at:
        t.conn.execute("UPDATE jobs SET applied_at = ? WHERE id = ?", (applied_at, job["id"]))
        t.conn.commit()
    return job


def test_a_store_of_a_job_sent_today_says_the_desk_offers_it_another_day(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()
    _sent_store(srv)

    async def steps(page):
        return await page.evaluate(_STORE_NOTES)

    seen = _run_stores(srv, desk, steps)
    assert seen["2"] == seen["3"] == "Same job as one you applied to today: the desk offers this one another day", seen
    assert "applied to today" not in (seen["1"] or "")  # (the sent one says what it said)


def test_with_the_job_sent_on_an_earlier_day_the_nearest_store_not_done_is_ticked(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()
    _sent_store(srv, "2020-01-02T10:00:00+00:00")

    async def steps(page):
        notes = await page.evaluate(_STORE_NOTES)
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return notes, await _ticked(page)

    notes, ticked = _run_stores(srv, desk, steps)
    assert ticked == ["Cashier - Gilbert"], ticked  # (Tucson is done; Gilbert is the nearest of the others)
    assert notes["2"] == "Same job at 2 other places: this one is nearest you", notes


def test_a_store_ticked_by_hand_where_the_job_has_its_place_today_stays_ticked_with_a_line(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()
    _sent_store(srv)

    async def steps(page):
        seen = {"before": await page.evaluate(_TWICE)}
        await page.check("[data-pick='https://careers.example.com/3']")
        seen["after"] = await page.evaluate(_TWICE)
        seen["ticked"] = await _ticked(page)
        return seen

    seen = _run_stores(srv, desk, steps)
    assert set(seen["before"].values()) == {None}, seen
    assert seen["after"] == {"1": None, "2": None, "3": "You already have this job at another place today"}, seen
    assert seen["ticked"] == ["Cashier - Mesa"], seen

    # a second store of a job ticked with another ticked already (the one sent is from an earlier day): both say it
    _sent_store(srv, "2020-01-02T10:00:00+00:00")
    desk = _idle_desk(srv)
    desk.listings = _stores()

    async def two(page):
        await page.check("[data-pick='https://careers.example.com/2']")
        one = await page.evaluate(_TWICE)
        await page.check("[data-pick='https://careers.example.com/3']")
        return one, await page.evaluate(_TWICE)

    one, both = _run_stores(srv, desk, two)
    assert set(one.values()) == {None}, one
    assert both["2"] == both["3"] == "You already have this job at another place today" and both["1"] is None, both


def test_a_job_sent_today_that_is_no_longer_listed_keeps_select_recommended_off_its_other_places(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))[1:]
    _sent_store(srv)  # (Tucson, sent now; its opening is not in the list)

    async def steps(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Field Service Engineer"]


def test_one_place_alone_whose_job_was_sent_today_elsewhere_is_not_ticked_and_says_so(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores(_opening(9, "Example Fab", "Field Service Engineer", location="Chandler, AZ"))[2:]
    _sent_store(srv)

    async def steps(page):
        notes = await page.evaluate(_STORE_NOTES)
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return notes, await _ticked(page)

    notes, ticked = _run_stores(srv, desk, steps)
    assert notes == {"3": "Same job as one you applied to today: the desk offers this one another day", "9": None}
    assert ticked == ["Field Service Engineer"]


def test_one_place_alone_whose_job_was_sent_on_an_earlier_day_is_ticked_with_no_line(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()[2:]
    _sent_store(srv, "2020-01-02T10:00:00+00:00")

    async def steps(page):
        notes = await page.evaluate(_STORE_NOTES)
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return notes, await _ticked(page)

    assert _run_stores(srv, desk, steps) == ({"3": None}, ["Cashier - Mesa"])


def _submitted_run(srv, desk):
    """The Tucson store's run, finished (and kept while the desk is open), its job sent on an earlier day."""
    from job_apply.pipeline import Run
    job = _sent_store(srv, "2020-01-02T10:00:00+00:00")
    desk.applier.runs[job["id"]] = Run(job["id"], "Cashier - Tucson", "Example Grocer", status="submitted")


def test_a_run_submitted_on_an_earlier_day_does_not_keep_the_job_from_being_offered(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()
    _submitted_run(srv, desk)

    async def steps(page):
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return await _ticked(page)

    assert _run_stores(srv, desk, steps) == ["Cashier - Gilbert"]


def test_a_store_ticked_by_hand_says_nothing_of_a_run_submitted_on_an_earlier_day(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()
    _submitted_run(srv, desk)

    async def steps(page):
        await page.check("[data-pick='https://careers.example.com/3']")
        return await page.evaluate(_TWICE), await _ticked(page)

    assert _run_stores(srv, desk, steps) == ({"1": None, "2": None, "3": None}, ["Cashier - Mesa"])


def test_a_ticked_store_hidden_by_a_filter_says_nothing_of_another_ticked_one(srv, job_apply_home):
    desk = _idle_desk(srv)
    desk.listings = _stores()

    async def steps(page):
        await page.check("[data-pick='https://careers.example.com/2']")  # (Gilbert)
        await page.fill("#q", "Mesa")  # (hides Gilbert)
        await page.wait_for_function("() => document.querySelectorAll('#rows li.row').length === 1")
        await page.check("[data-pick='https://careers.example.com/3']")
        return await page.evaluate(_TWICE)

    assert _run_stores(srv, desk, steps) == {"3": None}


def test_the_card_that_says_it_is_the_one_offered_is_the_nearest_not_yet_applied_to(srv, job_apply_home):
    """The second review of step B: with the nearest store (Gilbert) sent on an earlier day, its card went on saying
    "this one is nearest you" and the store now offered (Mesa) said only "Same job at another place". The words
    follow the one the desk offers."""
    t = srv.tracker()
    job, _ = t.upsert({"url": "https://careers.example.com/2", "title": "Cashier - Gilbert",
                       "company": "Example Grocer", "location": "Gilbert, AZ"})
    t.update(job["id"], status="applied")
    t.conn.execute("UPDATE jobs SET applied_at = ? WHERE id = ?", ("2020-01-02T10:00:00+00:00", job["id"]))
    t.conn.commit()
    desk = _idle_desk(srv)
    desk.listings = _stores()

    async def steps(page):
        seen = {"notes": await page.evaluate(_STORE_NOTES)}
        await page.evaluate("selectRecommended()")
        await page.wait_for_selector("#rows li.row.sel")
        return {**seen, "ticked": await _ticked(page)}

    seen = _run_stores(srv, desk, steps)
    assert seen["ticked"] == ["Cashier - Mesa"], seen
    assert seen["notes"] == {"1": "Same job nearer you: Mesa, AZ", "2": "Same job at another place",
                             "3": "Same job at 2 other places: the nearest you haven't applied to"}, seen


def test_a_store_ticked_by_hand_while_another_is_under_way_says_so(srv, job_apply_home):
    """The hand-tick line's other case: another place of the job has its application under way (waiting on the
    person), nothing sent today."""
    from job_apply.pipeline import Run

    desk = _idle_desk(srv)
    desk.listings = _stores()
    job = srv.add_job(url="https://careers.example.com/3", title="Cashier - Mesa", company="Example Grocer")["job"]
    desk.applier.runs[job["id"]] = Run(job["id"], "Cashier - Mesa", "Example Grocer", status="needs_you",
                                       need="stuck", reason="Waiting.")

    async def steps(page):
        await page.check("[data-pick='https://careers.example.com/2']")
        return await page.evaluate(_TWICE)

    seen = _run_stores(srv, desk, steps)
    assert seen["2"] == "You already have this job at another place today" and seen["1"] is None, seen

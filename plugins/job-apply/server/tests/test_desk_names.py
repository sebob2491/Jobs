"""Keyboard, screen reader and colour (desk.html): each box and button in a list is named with its job, ticking is said,
"Skip to the page" is the first stop, and the three colour pairs that missed 4.5 to 1 pass it. Made-up employers."""

import time

import pytest
from conftest import browser_available, open_desk, person_browser, press_menu, run
from test_desk_home import _chain_desk, _on_chain_page

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_NAMES = """(sel) => [...document.querySelectorAll(sel)]
  .map((e) => e.getAttribute('aria-label') || e.innerText.trim())"""


def test_each_cards_buttons_are_named_with_its_job(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {"Example Fab": dict(status="needs_you", need="stuck"),
                                      "Example Litho": dict(status="needs_you", need="stuck"),
                                      "Example Ready": dict(status="ready")})

    async def body(page, submits):
        await page.wait_for_selector("#needs > .task [data-open][aria-expanded]")
        return (await page.evaluate(_NAMES, "#needs .task button, #done .task button, #needs .task summary"),
                await page.evaluate(_NAMES, "#needs .task .trow .acts button:not([data-open])"),
                await page.evaluate("""() =>
                  [...document.querySelectorAll('#needs .trow .acts button:not([data-open])')]
                  .map((b) => b.innerText.trim())"""))

    every, rows, words = run(_on_chain_page(desk, body))
    assert rows == ["Show in browser: Technician at Example Fab", "Show in browser: Technician at Example Litho"], rows
    assert words == ["Show in browser", "Show in browser"], words  # (the words on the button stay)
    assert every and all(" at Example " in name for name in every), every
    assert len(set(every)) == len(every), sorted(every)


def test_two_jobs_of_one_title_and_employer_are_told_apart_by_their_town(srv, job_apply_home):
    from job_apply.pipeline import Run

    desk, jobs, _ = _chain_desk(srv, {"Example Market": dict(status="needs_you", need="stuck")})
    job = srv.add_job(url="https://example.com/other", title="Technician", company="Example Market")["job"]
    desk.listings.append({**desk.listings[0], "url": "https://example.com/other", "location": "Mesa, AZ"})
    desk.applier.runs[job["id"]] = Run(job["id"], "Technician", "Example Market", reason="Waiting.",
                                       status="needs_you", need="stuck")

    async def body(page, submits):
        await page.wait_for_selector("#needs > .task [data-open][aria-expanded]")
        return await page.evaluate(_NAMES, "#needs .task .trow .acts button:not([data-open])")

    assert sorted(run(_on_chain_page(desk, body))) == [
        "Show in browser: Technician at Example Market, Mesa",
        "Show in browser: Technician at Example Market, Phoenix"]


def test_openings_boxes_are_named_and_the_number_ticked_is_said(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {})
    fit = {"score": 80, "reasons": [], "concerns": [], "blocked": False, "recommended": True}
    desk.listings = [{"company": f"Example {name}", "title": "Cashier", "url": f"https://careers.example.com/{i}",
                      "location": "Mesa, AZ", "fit": fit} for i, name in enumerate(("Market", "Grocery"))]

    async def body(page, submits):
        await press_menu(page, "openings")
        await page.wait_for_selector("[data-pick]")
        out = {"boxes": await page.evaluate(_NAMES, "[data-pick]"), "not": await page.evaluate(_NAMES, "[data-ni]"),
               "load": await page.inner_text("#picked-said"),
               "live": await page.get_attribute("#picked-said", "aria-live")}
        await page.locator("[data-pick]").first.check()
        out["one"] = await page.text_content("#picked-said")
        await page.locator("[data-pick]").nth(1).check()
        out["two"] = await page.text_content("#picked-said")
        await page.click("[data-act=select-none]")
        out["none"] = await page.text_content("#picked-said")
        return out

    out = run(_on_chain_page(desk, body))
    assert sorted(out["boxes"]) == ["Select Cashier at Example Grocery, Mesa", "Select Cashier at Example Market, Mesa"]
    assert sorted(out["not"]) == ["Not interested: Cashier at Example Grocery, Mesa",
                                  "Not interested: Cashier at Example Market, Mesa"], out
    assert (out["load"], out["live"], out["one"], out["two"], out["none"]) == (
        "", "polite", "1 job selected", "2 jobs selected", "0 jobs selected"), out


def test_skip_to_the_page_is_the_first_stop_and_stays_on_the_page(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {"Example Fab": dict(status="ready")})

    async def body(page, submits):
        out = []
        for at in ("home", "openings", "help"):
            if at != "home":
                await press_menu(page, at)
            await page.evaluate("() => document.activeElement?.blur()")
            await page.focus("body")
            await page.evaluate("() => { document.body.tabIndex = -1; document.body.focus(); }")
            await page.keyboard.press("Tab")
            first = await page.evaluate("() => document.activeElement.innerText")
            await page.keyboard.press("Enter")
            out.append((first, await page.evaluate("() => [document.activeElement.id, location.hash]")))
        return out

    assert run(_on_chain_page(desk, body)) == [("Skip to the page", ["content", "#home"]),
                                               ("Skip to the page", ["content", "#openings"]),
                                               ("Skip to the page", ["content", "#help"])]


# The contrast of one colour of the page's on another, by their variables
_CONTRAST = """([fg, bg]) => { const lum = (name) => {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim().slice(1);
    const [r, g, b] = [0, 2, 4].map((i) => parseInt(v.slice(i, i + 2), 16) / 255)
      .map((c) => c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const [a, b] = [lum(fg), lum(bg)];
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); }"""


def test_the_near_miss_colours_pass_in_light_and_dark(srv, job_apply_home):
    desk, _, _ = _chain_desk(srv, {})
    pairs = [("--muted", "--warn-bg"), ("--muted", "--bg"), ("--muted", "--panel"), ("--on-accent", "--accent")]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                out = {}
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                for look in ("light", "dark"):
                    await page.emulate_media(color_scheme=look)
                    for pair in pairs:
                        out[look, pair] = await page.evaluate(_CONTRAST, list(pair))
                await browser.close()
                return out
        finally:
            await desk.stop()

    out = run(go())
    assert not {k: round(v, 2) for k, v in out.items() if v < 4.5}, out


_ASK = dict(status="needs_you", need="questions",
            questions=[{"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}])


def test_a_twin_job_arriving_loses_nothing_typed_in_the_card(srv, job_apply_home):
    """A second job of the same title and employer gives the card's name its town: said on the card as it is, never by
    drawing it anew under the person's hands."""
    from job_apply.pipeline import Run

    desk, jobs, _ = _chain_desk(srv, {"Example A": dict(_ASK)})

    async def body(page, submits):
        await page.focus("#needs [data-q]")
        await page.keyboard.type("two ye")
        job = srv.add_job(url="https://example.com/twin", title="Technician", company="Example A")["job"]
        desk.applier.runs[job["id"]] = Run(job["id"], "Technician", "Example A", status="running")
        await page.wait_for_function("() => allRuns().length === 2")
        await page.wait_for_timeout(1700)
        await page.keyboard.type("ars")
        return await page.evaluate("""() => [document.querySelector('#needs [data-q]').value,
          document.querySelector('#needs .task').getAttribute('aria-label')]""")

    assert run(_on_chain_page(desk, body)) == ["two years", "Technician at Example A, Phoenix"]


def test_a_search_that_empties_the_openings_loses_nothing_typed_in_the_card(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {"Example A": dict(_ASK), "Example B": dict(_ASK)})
    desk.listings[1]["company"] = "Example A"
    desk.applier.runs[list(jobs.values())[1]].company = "Example A"

    async def body(page, submits):
        await page.focus("#needs [data-q]")
        await page.keyboard.type("two ye")
        desk.listings = []
        desk.search.update(status="running", at=time.time())
        await page.wait_for_timeout(3500)
        await page.keyboard.type("ars")
        return await page.evaluate("() => document.querySelector('#needs [data-q]').value")

    assert run(_on_chain_page(desk, body)) == "two years"


def test_your_details_copy_buttons_are_named_by_their_row_and_never_stale(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {"Example A": dict(status="needs_you", need="bot_check")})

    async def body(page, submits):
        await page.wait_for_selector("#needs details[data-handoff]", state="attached")
        await page.evaluate("""() => { navigator.clipboard.writeText = async () => {};
          document.querySelector('#needs details[data-handoff]').open = true; }""")
        await page.wait_for_selector("#needs .handoff-body button", state="attached")
        await page.wait_for_timeout(1700)
        return await page.evaluate("""async () => {
          const all = [...document.querySelectorAll('#needs .handoff-body button')];
          const rows = all.map((b) => b.closest('dd').previousElementSibling.textContent);
          const read = () => [all[0].textContent, all[0].getAttribute('aria-label')];
          const names = all.map((b) => b.getAttribute('aria-label')), out = [read()];
          all[0].click();
          await new Promise((r) => setTimeout(r, 200)); out.push(read());
          await refresh(); out.push(read());
          await new Promise((r) => setTimeout(r, 2300)); out.push(read());
          return {rows, names, out}; }""")

    seen = run(_on_chain_page(desk, body))
    row = seen["rows"][0]
    assert seen["names"] == [f"Copy {r}" for r in seen["rows"]], seen
    assert seen["out"] == [["Copy", f"Copy {row}"], ["Copied", f"Copied {row}"], ["Copied", f"Copied {row}"],
                           ["Copy", f"Copy {row}"]], seen


def test_a_buttons_name_follows_its_words_at_once(srv, job_apply_home):
    desk, jobs, _ = _chain_desk(srv, {"Example A": dict(status="needs_you", need="stuck")})

    async def body(page, submits):
        await page.wait_for_selector("#needs .task [data-job-act=show]")
        return await page.evaluate("""async () => { const b = document.querySelector('#needs [data-job-act=show]');
          b.textContent = 'Showing'; await new Promise((r) => setTimeout(r, 0));
          return b.getAttribute('aria-label'); }""")

    assert run(_on_chain_page(desk, body)) == "Showing: Technician at Example A"

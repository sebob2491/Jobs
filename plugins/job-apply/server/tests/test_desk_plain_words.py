"""C1: the page's plain words: Try again on a failed card, no Report a problem on a sent one, openings' dates said one
way, one name for each switch, the profile notice counting what's missing. The page is drawn from canned states
(tests/fixtures/desk); made-up names only."""

import copy
import json
import re
import time
from pathlib import Path

import pytest
from conftest import browser_available, open_desk, person_browser, press_menu, run

from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

DESK_FIXTURES = Path(__file__).parent / "fixtures" / "desk"


def _state(name: str) -> dict:
    return json.loads((DESK_FIXTURES / name).read_text(encoding="utf-8"))


def _on_page(srv, monkeypatch, state: dict, body, at: str = "home"):
    """The desk's page drawn from `state`, opened at `at`; `body(page)` run there, and what it returns."""
    state = copy.deepcopy(state)
    monkeypatch.setattr(Desk, "state", lambda self: copy.deepcopy(state))
    desk = Desk(srv)
    desk.applier.start = lambda: None  # (nothing is worked: the page shows only the canned state)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await page.add_init_script("""(() => { try { Object.defineProperty(Notification, "permission",
                    {get: () => "default"}); } catch (e) {} })()""")
                await open_desk(page, desk, at)
                out = await body(page)
                await browser.close()
                return out
        finally:
            await desk.stop()

    return run(go())


async def _open_cards(page):
    """Every job's card opened, as a person would, by its chevron."""
    await page.evaluate("() => document.querySelectorAll('[data-open][aria-expanded=false]').forEach((b) => b.click())")


def test_the_failed_card_offers_try_again(srv, job_apply_home, monkeypatch):
    state = _state("state-ready.json")
    posts: list[str] = []

    async def body(page):
        page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
        await _open_cards(page)
        buttons = await page.evaluate("""() => [...document.querySelectorAll('[data-job="2"][data-job-act]')]
            .map((b) => [b.innerText.trim(), b.dataset.jobAct])""")
        await page.click('[data-job="2"][data-job-act="resume"]')
        await page.wait_for_timeout(300)
        return buttons

    buttons = _on_page(srv, monkeypatch, state, body)
    assert ["Try again", "resume"] in buttons, buttons
    assert not any(text == "Carry on" for text, _ in buttons), buttons
    assert any(url.endswith("/api/job/2/resume") for url in posts), posts


def test_a_submitted_card_keeps_report_a_problem(srv, job_apply_home, monkeypatch):
    state = _state("state-ready.json")

    async def body(page):
        await _open_cards(page)
        return await page.evaluate("""() => Object.fromEntries([3, 4].map((id) => [id,
            [...document.querySelectorAll(`[data-job="${id}"][data-job-act]`)].map((b) => b.innerText.trim())]))""")

    seen = _on_page(srv, monkeypatch, state, body, at="working")
    # (a wrong answer the desk actually sent is worth a report: every card has it)
    assert "Report a problem" in seen["3"] and "Report a problem" in seen["4"], seen  # (Example Sent, Skipped)


def test_the_openings_say_dates_one_way(srv, job_apply_home, monkeypatch):
    state = _state("state-openings.json")
    this_year = time.localtime().tm_year
    for listing, (posted, days) in zip(state["listings"], [(f"{this_year}-10-12", 20), ("2020-03-04", 2000),
                                                           ("Posted 30+ Days Ago", 31)]):
        listing["posted"], listing["posted_days"] = posted, days

    async def body(page):
        cells = await page.evaluate("() => [...document.querySelectorAll('.c-posted')].map((c) => c.innerText.trim())")
        said = await page.evaluate("""() => [[0, "Posted Today"], [1, "Yesterday"], [2, "x"], [6, "Posted 6 Days Ago"],
            [13, "x"], [14, "x"], [null, ""], [null, "Soon"]]
            .map(([d, p]) => postedSaid({posted: p, posted_days: d}))""")
        return cells, said

    cells, said = _on_page(srv, monkeypatch, state, body, at="openings")
    assert cells == ["Oct 12", "Mar 4, 2020", "30+ days ago"], cells
    assert said == ["Today", "Yesterday", "2 days ago", "6 days ago", "13 days ago", "14 days ago", "", "Soon"], said
    assert not any("Posted" in c or re.search(r"\d{4}-\d{2}-\d{2}", c) for c in cells), cells


def test_the_switches_have_one_name_each(srv, job_apply_home, monkeypatch):
    async def body(page):
        await press_menu(page, "settings/applying")
        names = await page.evaluate("""() => ["set-practice-name", "set-notices-name", "dont-wait-name",
            "learn-me-name"].map((id) => document.getElementById(id).innerText.trim())""")
        await page.evaluate("() => window.scrollTo(0, 0)")
        return names

    names = _on_page(srv, monkeypatch, _state("state-ready.json"), body, at="settings/applying")
    assert names == ["Practice mode (nothing is sent)", "Agree to required notices and statements for me",
                     "Keep other jobs going while one waits for me",
                     "Remember the button I press when the desk is stuck"], names


def test_the_profile_notice_counts_what_is_missing(srv, job_apply_home, monkeypatch):
    state = _state("state-ready.json")
    state["profile"]["missing"] = ["personal.phone", "personal.address.city", "documents.resume"]

    async def body(page):
        return await page.evaluate("""() => {
          const n = [...document.querySelectorAll('.notice.bad')]
            .find((e) => e.innerText.startsWith('Problem: your profile'));
          return n ? [n.innerText.replace(/\\s+/g, ' ').trim(), n.querySelector('[title]').title] : null;
        }""")

    seen = _on_page(srv, monkeypatch, state, body)
    assert seen is not None
    assert seen[0] == "Problem: your profile is missing 3 things. Finish your profile", seen
    assert "your phone number" in seen[1] and "your resume file" in seen[1], seen

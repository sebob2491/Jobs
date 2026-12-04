"""One main button per card, the rest under More (the design of Dec 2026, C3). The page is drawn from the canned states
of tests/fixtures/desk (made-up values only), every card opened, and read as a person would: what each card's controls
are, that none is lost, that the More menu works from the keyboard, and what Save and carry on and Submit send."""

import contextlib
import copy
import json

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_cards import DESK_FIXTURES

from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_OPEN_ALL = """() => document.querySelectorAll('[data-open][aria-expanded=false]').forEach((b) => b.click())"""


@contextlib.asynccontextmanager
async def _page(srv, monkeypatch, state_name: str, answers: list | None = None, dialogs: list | None = None):
    """The desk's page drawn from a saved state, every card opened; with the calls made to /api (besides the refresh)
    answered {"ok": true}, and the dialogs shown (dismissed, or accepted when `answers` is [True])."""
    state = copy.deepcopy(json.loads((DESK_FIXTURES / state_name).read_text(encoding="utf-8")))
    monkeypatch.setattr(Desk, "state", lambda self: copy.deepcopy(state))
    desk = Desk(srv)
    desk.applier.start = lambda: None
    calls: list[tuple[str, object]] = []

    async def fake(route):
        url = route.request.url.split("/api/", 1)[1].split("?", 1)[0]
        if url in ("state", "seen") or route.request.method != "POST":
            await route.continue_()
            return
        body = route.request.post_data
        calls.append((url, json.loads(body) if body else None))
        await route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    await desk.start(port=0, open_browser=False)
    try:
        async with person_browser() as browser:
            page = await browser.new_page(viewport={"width": 1280, "height": 1400})
            await page.route("**/api/**", fake)

            async def on_dialog(d):
                if dialogs is not None:
                    dialogs.append(d.message)
                await (d.accept() if answers == [True] else d.dismiss())

            page.on("dialog", on_dialog)
            await open_desk(page, desk)
            await page.wait_for_selector("#plugin-version:not(:empty)")
            await page.evaluate(_OPEN_ALL)
            await page.wait_for_timeout(100)
            yield page, calls
            await browser.close()
    finally:
        await desk.stop()


async def _controls(page) -> dict[str, list]:
    """Each card's controls by `employer#n`: [text, act, where (row, body or more), primary], in the page's order."""
    return await page.evaluate("""() => {
      const out = {}, seen = {};
      for (const t of document.querySelectorAll('.task[data-task]')) {
        const who = t.querySelector('h3 .small').innerText.replace('· ', '').trim();
        const key = `${who}#${seen[who] = (seen[who] ?? -1) + 1}`;
        out[key] = [...t.querySelectorAll('button[data-job-act], a[role=menuitem], a.button')].map((b) => [
          b.innerText.trim(), b.dataset.jobAct || 'link',
          b.closest('.more') ? 'more' : b.closest('.trow') ? 'row' : 'body', b.classList.contains('primary')]);
      }
      return out;
    }""")


def _main(controls: list) -> list[str]:
    return [c[0] for c in controls if c[3] and c[2] != "more"]


# the acts (row, body and More together) each card draws, by employer: what the card's list held before, less the
# Carry on a questions card's Save and carry on now is, with Cover letter and Report a problem as before
_STOPS = {
    "Example Questions#0": {"save", "show", "skip", "applied", "report"},
    "Example Sign In#0": {"show", "resume", "later", "skip", "applied", "report"},
    "Example Code#0": {"show", "resume", "skip", "applied", "report"},
    "Example Bot#0": {"show", "resume", "skip", "applied", "report"},
    "Example Captcha#0": {"show", "submit", "applied", "skip", "report"},
    "Example Stuck#0": {"show", "resume", "skip", "applied", "report"},
    "Example Site Error#0": {"show", "resume", "retry", "skip", "applied", "report"},
    "Example Refusing#0": {"report", "applied", "skip", "retry"},
    "Example Not Sent#0": {"show", "submit", "applied", "skip", "report"},
    "Example Own Submit#0": {"show", "applied", "skip", "report"},
    "Example Check#0": {"show", "applied", "skip", "report"},
    "Example Tailor#0": {"usual_resume", "skip", "report"},
    "Example Twice#0": {"apply_anyway", "skip", "report"},
    "Example Restart#0": {"resume", "skip", "applied", "report"},
    "Example Letter#0": {"letter_ok", "letters_off", "skip", "report"},
}
_READY = {
    "Example Ready#0": {"show", "submit", "skip", "applied", "letter", "report"},
    "Example Failed#0": {"resume", "show", "skip", "applied", "report"},
    "Example Sent#0": {"report"},
    "Example Skipped#0": {"unskip", "report"},
}


def test_each_card_has_one_main_button(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            stops = await _controls(page)
        async with _page(srv, monkeypatch, "state-ready.json") as (page, _):
            ready = await _controls(page)
        return stops, ready

    stops, ready = run(go())
    for name, controls in {**stops, **ready}.items():
        outside = [c for c in controls if c[2] != "more"]
        assert len([c for c in outside if c[3] and c[1] != "link"]) <= 1, (name, controls)
        # (at most one plain button beside the main: the card's next)
        if name != "Example Refusing#0":
            assert len([c for c in outside if not c[3] and c[1] not in ("report", "letter")]) <= 1, (name, controls)
    mains = {name.split("#")[0]: _main(c) for name, c in {**stops, **ready}.items()}
    assert mains["Example Questions"] == ["Save and carry on"], mains
    assert mains["Example Sign In"] == ["Show in browser"], mains
    assert mains["Example Captcha"] == ["Submit"], mains
    assert mains["Example Failed"] == ["Try again"], mains
    assert mains["Example Letter"] == ["Use it"], mains
    assert mains["Example Ready"] == ["Submit"], mains
    assert mains["Example Site Error"] == ["Try now"], mains
    # (the last card of a site that kept refusing: all its five ways out in view, in their order, none under More)
    refusing = stops["Example Refusing#0"]
    assert [c[0] for c in refusing] == ["Report a problem", "Open the posting", "I submitted it myself", "Skip job",
                                        "Try again"], refusing
    assert all(c[2] != "more" for c in refusing), refusing


def test_more_holds_the_rest_and_nothing_is_lost(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            stops = await _controls(page)
        async with _page(srv, monkeypatch, "state-ready.json") as (page, _):
            ready = await _controls(page)
        return stops, ready

    stops, ready = run(go())
    for seen, want in ((stops, _STOPS), (ready, _READY)):
        for name, acts in want.items():
            got = {c[1] for c in seen[name]}
            assert got - {"link"} == acts, (name, sorted(got), sorted(acts), seen[name])
    # (the More menu holds the rest: Skip job and Report a problem are under it on the Questions card, not beside it)
    questions = stops["Example Questions#0"]
    assert [c[0] for c in questions if c[2] == "more"] == ["Skip job", "I submitted it myself",
                                                          "Report a problem"], questions
    assert [c[0] for c in questions if c[2] != "more"] == ["Save and carry on", "Show in browser"], questions
    assert "Fill these in" not in [c[0] for c in questions] and "Carry on" not in [c[0] for c in questions]


def test_more_menu_works_from_the_keyboard(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            task = page.locator('.task:has(h3:has-text("Example Stuck"))')
            more = task.locator("[data-more-button]")
            panel = task.locator('[role="menu"]')
            assert await panel.get_attribute("aria-labelledby") == await more.get_attribute("id")
            assert await more.get_attribute("aria-haspopup") == "menu" and await panel.is_hidden()
            focused = "() => document.activeElement.dataset.moreItem || document.activeElement.dataset.moreButton || ''"
            items = [await i.get_attribute("data-more-item") for i in await task.locator('[role="menuitem"]').all()]
            assert items == ["skip", "already", "report"], items
            await more.focus()
            await page.keyboard.press("Enter")
            assert await more.get_attribute("aria-expanded") == "true" and await panel.is_visible()
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("ArrowDown")
            assert await page.evaluate(focused) == items[1]
            await page.keyboard.press("ArrowUp")
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("End")
            assert await page.evaluate(focused) == items[-1]
            await page.keyboard.press("ArrowDown")  # (wraps)
            assert await page.evaluate(focused) == items[0]
            await page.keyboard.press("Home")
            assert await page.evaluate(focused) == items[0]
            # an open menu survives the page's refreshes, with the keyboard still in it
            await page.wait_for_timeout(3500)
            assert await more.get_attribute("aria-expanded") == "true" and await panel.is_visible()
            assert await page.evaluate("() => !!document.activeElement.closest('.more [role=menu]')")
            await page.keyboard.press("Escape")
            assert await panel.is_hidden() and await more.get_attribute("aria-expanded") == "false"
            assert await page.evaluate("() => document.activeElement.dataset.moreButton !== undefined")
            await page.keyboard.press("ArrowUp")
            assert await panel.is_visible() and await page.evaluate(focused) == items[-1]
            await page.keyboard.press("Tab")
            assert await panel.is_hidden()
            await more.click()
            assert await panel.is_visible()
            await page.mouse.click(5, 5)
            assert await panel.is_hidden()
            await more.focus()
            await page.keyboard.press("Space")
            assert await panel.is_visible()

    run(go())


def test_save_and_carry_on_answers_or_carries_on(srv, job_apply_home, monkeypatch):
    dialogs: list[str] = []

    async def go():
        out = []
        async with _page(srv, monkeypatch, "state-stops.json", dialogs=dialogs) as (page, calls):
            task = page.locator('.task:has(h3:has-text("Example Questions"))')
            job = await task.get_attribute("data-task")
            save = task.locator("[data-job-act=save]")
            await task.locator('select[data-q="Do you have a valid driver\'s license?"]').select_option("Yes")
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
            calls.clear()
            await task.locator('select[data-q="Do you have a valid driver\'s license?"]').select_option("")
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
            calls.clear()
            await task.locator('[data-remember="Employee ID (if previously employed)"]').check()
            await save.click()
            await page.wait_for_timeout(300)
            out.append(list(calls))
        return job, out

    job, (typed, empty, remembered) = run(go())
    assert [c[0] for c in typed] == ["answer"] and {"label": "Do you have a valid driver's license?", "value": "Yes",
                                                    "remember": True} in typed[0][1]["answers"], typed
    assert empty == [(f"job/{job}/resume", {})], empty
    assert [c[0] for c in remembered] == ["answer"], remembered
    assert {"label": "Employee ID (if previously employed)", "value": "",
            "remember": True} in remembered[0][1]["answers"]
    assert dialogs == []


def test_an_empty_id_box_says_leave_empty_to_skip(srv, job_apply_home, monkeypatch):
    async def go():
        async with _page(srv, monkeypatch, "state-stops.json") as (page, _):
            label = page.locator('label.q:has-text("Employee ID (if previously employed)")')
            note = await label.locator("span.small").inner_text()
            title = await label.locator(".remember").get_attribute("title")
            return note, title

    note, title = run(go())
    assert note == "Leave empty to skip."
    assert "Example Questions" in title and "Your answers page" in title, title


def test_submit_is_never_in_more_and_still_asks_first(srv, job_apply_home, monkeypatch):
    asked: list[str] = []

    async def go():
        async with _page(srv, monkeypatch, "state-ready.json", dialogs=asked) as (page, calls):
            assert await page.locator('[role=menuitem][data-job-act=submit]').count() == 0
            await page.locator('.task:has(h3:has-text("Example Ready")) [data-job-act=submit]').first.click()
            await page.wait_for_timeout(300)
            return list(calls)

    calls = run(go())
    assert asked == ["Submit this application now?"] and calls == [], (asked, calls)

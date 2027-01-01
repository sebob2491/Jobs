"""The Job Desk's page for remembering a fix (pipeline.Applier.corrections): a job's card says what the person changed
in the desk's browser and asks, in so many words, whether to remember it; Yes and No post to /api/job/<id>/remember
and nothing is kept by the page itself. Made-up values only: the repo is public."""

import json

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_frame import _canned, _state

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

SAID = ("You changed “Years with vacuum pumps” to “6 <b>years</b>” in the desk's browser window. "
        "Remember this answer for this question? Yes No")
TOAST = "Remembered. It's on the Your answers page, where you can change or forget it."


def _state_with(status: str, need: str = "", offers=None) -> tuple[dict, int]:
    state = _state("state-ready.json") if status == "running" else _state("state-stops.json")
    r = next(x["run"] for x in state["listings"] if x.get("run") and x["run"]["status"] == status
             and (not need or x["run"]["need"] == need))
    r["remember_offers"] = offers if offers is not None else [
        {"id": 7, "label": "Years with vacuum pumps", "value": "6 <b>years</b>"}]
    return state, r["job_id"]


async def _go(srv, monkeypatch, state, job_id, where, press):
    desk = _canned(srv, monkeypatch, state)
    await desk.start(port=0, open_browser=False)
    try:
        async with person_browser() as browser:
            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            posted: list = []

            async def answer(route):
                posted.append(json.loads(route.request.post_data or "{}"))
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True, "carried": []}))

            await page.route(f"**/api/job/{job_id}/remember", answer)
            await open_desk(page, desk, "home")
            await page.wait_for_selector("#plugin-version:not(:empty)")
            await page.evaluate("() => document.getElementById('needs-more').click()")  # (Show N more: every card)
            await page.evaluate("() => document.querySelectorAll('[data-open][aria-expanded=false]')"
                                ".forEach((b) => b.click())")
            await page.wait_for_selector(".offer")
            seen = {"line": (await page.inner_text(".offer")).replace("\n", " "),
                    "lines": await page.locator(".offer").count(),
                    "markup": await page.locator(".offer b").count()}
            if press:
                await page.click(f".offer [data-act='offer-{press}']")
                await page.wait_for_selector(".offer", state="detached")
                seen["toast"] = await page.evaluate("() => document.body.innerText")
            seen["posted"] = posted
            await browser.close()
            return seen
    finally:
        await desk.stop()


def test_a_working_on_card_asks_whether_to_remember_a_fix_and_yes_posts_and_toasts(srv, job_apply_home, monkeypatch):
    state, job_id = _state_with("running")
    seen = run(_go(srv, monkeypatch, state, job_id, "working", "yes"))
    assert seen["line"] == SAID and seen["lines"] == 1 and seen["markup"] == 0, seen
    assert seen["posted"] == [{"offer": 7, "keep": True}], seen
    assert TOAST in seen["toast"], seen


def test_no_posts_keep_false_and_shows_no_toast(srv, job_apply_home, monkeypatch):
    state, job_id = _state_with("running")
    seen = run(_go(srv, monkeypatch, state, job_id, "working", "no"))
    assert seen["posted"] == [{"offer": 7, "keep": False}], seen
    assert TOAST not in seen["toast"], seen


def test_a_stopped_jobs_card_shows_the_line_too_and_a_job_with_no_offer_shows_none(srv, job_apply_home, monkeypatch):
    state, job_id = _state_with("needs_you", "stuck")
    seen = run(_go(srv, monkeypatch, state, job_id, "needs", None))
    assert seen["line"] == SAID and seen["posted"] == [], seen
    state, job_id = _state_with("running", offers=[])

    async def none():
        desk = _canned(srv, monkeypatch, state)
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#work .task")
                count = await page.locator(".offer").count()
                await browser.close()
                return count
        finally:
            await desk.stop()

    assert run(none()) == 0


def test_an_offer_that_replaces_a_remembered_answer_says_which(srv, job_apply_home, monkeypatch):
    """A fix of a question the desk already remembers an answer to says what it would replace (the offer's `old`)."""
    state, job_id = _state_with("running", offers=[
        {"id": 3, "label": "What shift do you prefer?", "value": "Swing", "old": "Night <i>shift</i>"}])
    seen = run(_go(srv, monkeypatch, state, job_id, "working", None))
    assert seen["line"] == ("You changed “What shift do you prefer?” to “Swing” in the desk's browser window. "
                            "Remember this instead of “Night <i>shift</i>”? Yes No"), seen

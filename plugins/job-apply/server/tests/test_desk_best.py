"""A day's batch in one press on Openings: "Apply to the best 10" ticks what /api/pick answers, in the order autopilot
would take them but with no limit of the day's or a week's; Apply stays the person's press. Made-up employers only."""

import json

import pytest
from conftest import browser_available, person_browser, run
from starlette.testclient import TestClient
from test_autopilot import listing, wanted

from job_apply import history
from job_apply.desk import Desk

_FIRMS = ["Acme Fab", "Acme Fab", "Acme Fab", "Beta Fab", "Gamma Fab"]


_SELECTED = "(said) => document.querySelector('#apply-count').textContent === said"


def _desk(srv, job_apply_home) -> Desk:
    wanted(job_apply_home)
    desk = Desk(srv)
    desk.standalone = True
    desk.applier.start = lambda: None
    desk.listings = [listing(n, firm) for n, firm in enumerate(_FIRMS, 1)]
    desk.search.update(status="done", at=1.0)
    desk.autopilot.daily_cap = desk.autopilot.per_employer_week = 1
    return desk


def _pick(desk, body, key: bool = True):
    client = TestClient(desk.app(), base_url="http://127.0.0.1")
    return client.post("/api/pick", json=body, headers={"x-desk-token": desk.token} if key else {})


def _url(n: int) -> str:
    return listing(n, _FIRMS[n - 1])["url"]


def test_the_best_come_in_order_with_no_limit_of_the_day_or_week_and_nothing_is_queued(srv, job_apply_home):
    desk = _desk(srv, job_apply_home)
    said = _pick(desk, {"n": 4})
    assert said.status_code == 200 and said.headers["cache-control"] == "no-store", said.text
    assert said.json() == {"urls": [_url(n) for n in (1, 2, 3, 4)], "minutes_each": None,
                           "at_once": desk.applier.at_once()}
    assert len(_pick(desk, {"n": None}).json()["urls"]) == 5
    assert not desk.applier.runs and not desk.applier.tasks and not srv.tracker().sends()
    assert srv.tracker().list() == []


def test_what_autopilot_leaves_out_is_left_out_and_only_what_the_page_shows(srv, job_apply_home):
    desk = _desk(srv, job_apply_home)
    desk.listings[0]["fit"]["facts"] = {}  # (its posting not read)
    srv.tracker().upsert({k: desk.listings[1][k] for k in ("url", "title", "company")})  # (one they have already)
    assert _pick(desk, {"n": 10}).json()["urls"] == [_url(n) for n in (3, 4, 5)]
    assert _pick(desk, {"n": 1, "only": [_url(5), _url(4), _url(1)]}).json()["urls"] == [_url(4)]


@pytest.mark.parametrize("body, key, status", [({"n": 10}, False, 403), ({"n": 0}, True, 400),
                                               ({"n": "10"}, True, 400), ({"n": True}, True, 400),
                                               ({"n": 1, "only": "all"}, True, 400)])
def test_a_bad_ask_picks_nothing(srv, job_apply_home, body, key, status):
    assert _pick(_desk(srv, job_apply_home), body, key).status_code == status


def test_the_minutes_of_a_pass_need_five_to_go_by():
    at = 1_790_000_000  # (a day of 2026: Windows can't make a local time of one in 1970)
    lines = [{"job_id": n, "ended": history.stamp(at + n), "minutes": m} for n, m in enumerate([1, 9, 2, 3])]
    assert history.pass_minutes(lines, at + 1000) is None
    assert history.pass_minutes([*lines, {"job_id": 9, "ended": history.stamp(at + 500), "minutes": 4}], at + 1000) == 3


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_one_press_ticks_the_batch_says_how_long_and_applies_to_nothing(srv, job_apply_home, monkeypatch):
    monkeypatch.setattr(history, "pass_minutes", lambda entries, now: 2.5)

    async def go():
        desk = _desk(srv, job_apply_home)
        desk.applier.jobs_at_once = 3
        desk.listings = [listing(n, f"Firm{n} Fab") for n in range(1, 31)]
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                posted = []
                page.on("request", lambda r: posted.append(r.url.split("/api/")[1]) if r.method == "POST"
                        and r.url.split("/api/")[-1] in ("apply", "preflight") else None)
                await page.goto(f"{desk.url}#openings")
                await page.wait_for_selector("#rows li.row input[data-pick]")
                assert await page.locator("[data-act=select-recommended]").count() == 0
                first = await page.inner_text("#best")
                await page.check(f"input[data-pick='{listing(30, 'Firm30 Fab')['url']}']")  # (the person's own tick)
                await page.focus("#best")
                await page.keyboard.press("Enter")
                await page.wait_for_function("() => document.activeElement.id === 'apply-count'")
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(300)
                ten = (await page.inner_text("#apply-count"), await page.inner_text("#apply-hint"))
                await page.click("[data-best='25']")
                chose = (await page.inner_text("#best"), await page.inner_text("#apply-count"))
                await page.click("#best")
                await page.wait_for_function(_SELECTED, arg="26 selected")
                await page.click("[data-best='10']")
                await page.click("#best")
                await page.wait_for_function(_SELECTED, arg="11 selected")
                await page.click("[data-best='all']")
                await page.reload()
                await page.wait_for_selector("#rows li.row input[data-pick]")
                kept = await page.inner_text("#best")
                await browser.close()
                return first, ten, chose, kept, posted
        finally:
            await desk.stop()

    first, ten, chose, kept, posted = run(go())
    assert first == "Apply to the best 10" and chose == ("Apply to the best 25", "11 selected")
    assert ten == ("11 selected", "11 jobs, about 9 minutes to fill. You look each one over before it is sent."), ten
    assert kept == "Apply to all that fit" and posted == [], (kept, json.dumps(posted))


def _on_openings(srv, home, body, **settings):
    async def go():
        desk = _desk(srv, home)
        desk.listings = [listing(n, f"Firm{n} Fab") for n in range(1, 31)]
        for name, value in settings.items():
            setattr(desk, name, value)
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.goto(f"{desk.url}#openings")
                await page.wait_for_selector("#rows li.row input[data-pick]")
                out = await body(page)
                await browser.close()
                return out
        finally:
            await desk.stop()
    return run(go())


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_tick_of_the_persons_own_outlasts_the_next_batch(srv, job_apply_home):
    """Even on an opening an earlier batch, cleared since, had ticked; and it is no batch, so nothing is said of one."""
    theirs = f"input[data-pick='{listing(21, 'Firm21 Fab')['url']}']"

    async def body(page):
        await page.click("[data-best='25']")
        await page.click("#best")
        await page.wait_for_function(_SELECTED, arg="25 selected")
        await page.click("[data-act=select-none]")
        await page.check(theirs)
        alone = await page.inner_text("#apply-hint")
        await page.click("[data-best='10']")
        await page.click("#best")
        await page.wait_for_function(_SELECTED, arg="11 selected")
        return alone, await page.is_checked(theirs)

    assert _on_openings(srv, job_apply_home, body) == ("", True)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_slow_answer_never_takes_the_keyboard_from_the_search_box(srv, job_apply_home):
    async def body(page):
        async def late(route):
            await page.wait_for_timeout(700)
            await route.continue_()
        await page.route("**/api/pick", late)
        await page.click("#best")
        await page.focus("#q")
        await page.wait_for_function(_SELECTED, arg="10 selected")
        return await page.evaluate("document.activeElement.id")

    assert _on_openings(srv, job_apply_home, body) == "q"


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_with_troubleshooting_on_the_batch_says_nothing_is_sent(srv, job_apply_home):
    async def body(page):
        await page.click("#best")
        await page.wait_for_function("() => document.querySelector('#apply-hint').textContent.startsWith('10 jobs')")
        return await page.inner_text("#apply-hint")

    assert _on_openings(srv, job_apply_home, body, troubleshoot=True).endswith("Nothing is sent.")

"""The Openings list's Indeed rows in the real page: tagged On Indeed, an Open on Indeed button that holds an Indeed
address, never ticked by Select recommended, a switch to hide them, and the Settings switch with its one line.
Made-up employers only: the repo is public."""

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk import _fit
from test_desk_buttons import _idle_desk

from job_apply import indeed

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_ROWS = """() => [...document.querySelectorAll('#rows li.row')].map((li) => ({
  title: li.querySelector('a.title')?.innerText, tag: li.querySelector('.indeed-tag')?.innerText || null,
  open: li.querySelector('a.indeed-open')?.getAttribute('href') || null,
  openText: li.querySelector('a.indeed-open')?.innerText || null,
  pick: li.querySelector('input[data-pick]')?.checked, disabled: li.querySelector('input[data-pick]')?.disabled,
  ni: !!li.querySelector('button.ni')}))"""


def _desk_with_indeed(srv, monkeypatch):
    desk = _idle_desk(srv)
    desk.listings = [{"company": "Example Fab", "title": "Equipment Technician", "url": "https://careers.example.com/1",
                      "location": "Phoenix, AZ", "fit": _fit(85)}]
    monkeypatch.setattr("job_apply.desk.Desk.ask_indeed", lambda self: None)
    desk.indeed.request = indeed.make_request(["Equipment Technician"], "Phoenix, AZ")
    desk.give_indeed([
        {"title": "Process Technician", "company": "Example Litho", "location": "Phoenix, AZ",
         "url": "https://to.indeed.com/aaa", "pay": "$60,000 - $70,000 a year", "posted": "today"},
        {"title": "<b>Etch Technician</b>", "company": "Example Etch", "location": "Tempe, AZ",
         "url": "https://evil.example/etch"},  # (refused: never a row)
        ])
    return desk


def test_indeed_rows_are_tagged_open_on_indeed_and_never_ticked_by_select_recommended(srv, job_apply_home,
                                                                                      monkeypatch):
    desk = _desk_with_indeed(srv, monkeypatch)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "openings")
                await page.wait_for_function("document.querySelectorAll('#rows li.row').length === 2")
                before = await page.evaluate(_ROWS)
                tab = await page.inner_text("[data-filter=recommended]")
                await page.click("[data-act=select-recommended]")
                await page.wait_for_selector("#rows li.row.sel")
                ticked = await page.evaluate(_ROWS)
                count = await page.inner_text("#apply-count")
                await page.click("#show-indeed")
                await page.wait_for_function("document.querySelectorAll('#rows li.row').length === 1")
                hidden = await page.evaluate(_ROWS)
                await page.click("#show-indeed")
                await page.wait_for_function("document.querySelectorAll('#rows li.row').length === 2")
                said = await page.evaluate("document.getElementById('set-indeed-said').textContent")
                box = await page.evaluate("document.getElementById('set-indeed').dataset.setting")
                await browser.close()
                return before, ticked, count, hidden, said, box, tab
        finally:
            await desk.stop()

    before, ticked, count, hidden, said, box, tab = run(go())
    assert "1" in tab and "2" not in tab, tab  # (the Indeed row isn't counted: it can't be selected)
    [mine, theirs] = sorted(before, key=lambda r: r["tag"] is not None)
    assert theirs["tag"] == "On Indeed" and theirs["open"] == "https://to.indeed.com/aaa"
    assert theirs["openText"] == "Open on Indeed" and theirs["disabled"] is True and theirs["ni"] is False
    assert mine["tag"] is None and mine["open"] is None
    assert indeed.indeed_url(theirs["open"]) is not None
    after = {r["title"]: r for r in ticked}
    assert after["Process Technician"]["pick"] is False and after["Equipment Technician"]["pick"] is True
    assert count == "1 selected"
    assert [r["title"] for r in hidden] == ["Equipment Technician"]
    assert box == "indeed_search" and "you open and apply to those on Indeed yourself" in said
    assert "opened from Claude" in said

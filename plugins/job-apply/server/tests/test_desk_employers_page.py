"""The Add an employer window (Settings, Job search, and the Openings page's top bar): a pasted link, one test search
(mocked here), the employer listed with its Remove, and the words said when the desk can't search the site."""

import time

import httpx
import pytest

from job_apply import employers, search

JOBS = {"jobs": [{"id": 1, "title": "Field Service Engineer II", "location": {"name": "Phoenix, AZ"}},
                 {"id": 2, "title": "Field Service Engineer I", "location": {"name": "Tempe, AZ"}}]}


def test_an_employer_is_added_by_its_link_listed_and_removed(srv, monkeypatch):
    from conftest import browser_available, launch_options, open_desk, run
    if not browser_available():
        pytest.skip("needs Chromium")
    from playwright.async_api import async_playwright

    from job_apply.desk import Desk

    sent: list[str] = []

    def handler(request):
        sent.append(str(request.url))
        if str(request.url).endswith("/jobs"):
            return httpx.Response(200, json=JOBS)
        return httpx.Response(200, json={"name": "Axon Example"})

    monkeypatch.setattr(employers, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True))
    search.set_search_area(titles=["Field Service Engineer"])
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(**launch_options())
                page = await browser.new_page()
                await open_desk(page, desk, "settings/search")
                assert await page.inner_text("#employers-row-said") == (
                    "None yet. Add an employer by pasting a link to its careers page or one of its jobs.")
                assert not await page.is_visible("#employers-added")
                await page.click("[data-act=employer-add][aria-describedby='employers-row-name employers-row-said']")
                await page.wait_for_selector("#employer[open]")
                assert "open one of its jobs and press Apply" in await page.inner_text("#employer-tip")
                await page.fill("#employer-link", "https://job-boards.greenhouse.io/exampleaxon/jobs/4000000")
                await page.click("#employer-go")
                await page.wait_for_function("document.getElementById('employer-said').textContent.startsWith('Found')")
                assert await page.inner_text("#employer-said") == (
                    "Found 2 openings at Axon Example for your job titles. Find jobs searches it from now on.")
                assert await page.input_value("#employer-link") == ""
                await page.click("[data-act=employer-close]")
                await page.wait_for_selector("#employer[open]", state="detached")
                assert await page.inner_text("#employers-added") == "Axon Example Remove"
                assert await page.inner_text("#employers-row-said") == "Find jobs searches these too:"
                assert await page.get_attribute("[data-act=employer-remove]", "aria-label") == "Remove Axon Example"
                assert search.search_area()["added"][0]["name"] == "Axon Example"
                await page.click("[data-act=employer-remove]")
                await page.wait_for_function("document.getElementById('toast').textContent.includes('Removed')")
                assert await page.inner_text("#toast") == "Removed Axon Example. Find jobs doesn't search it any more."
                await page.wait_for_selector("#employers-added", state="hidden")
                assert search.search_area()["added"] == []

                # the Openings page's top bar opens the same window; an employer's own site says why, with the tip
                await open_desk(page, desk, "openings")
                await page.click("#employer-btn")
                await page.wait_for_selector("#employer[open]")
                await page.fill("#employer-link", "https://www.carvana.com/careers")
                await page.press("#employer-link", "Enter")
                await page.wait_for_selector("#employer-error:not([hidden])")
                assert (await page.inner_text("#employer-error")).startswith(
                    "I can't search www.carvana.com from here: it's the employer's own careers site.")
                assert await page.is_visible("#employer-tip") and search.search_area()["added"] == []
                # a link whose name the site doesn't give: its name is asked, then added
                await page.fill("#employer-link", "https://acme.wd1.myworkdayjobs.com/External")
                await page.click("#employer-go")
                await page.wait_for_selector("#employer-name-row:not([hidden])")
                assert await page.inner_text("#employer-name-said") == (
                    "Its site doesn't say its name. Type it as you'd say it, such as Axon.")
                assert not await page.is_visible("#employer-error")
                await page.click("[data-act=employer-close]")
                # the What and where window offers it too
                await page.click("#area-btn")
                await page.click("#area [data-act=employer-add]")
                await page.wait_for_selector("#employer[open]")
                await browser.close()
        finally:
            await desk.stop()

    run(go())
    assert sent  # (only the mocked site was asked)

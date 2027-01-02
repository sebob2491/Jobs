"""A Workday page after a Sign In answered no script: every read waited READ_TIMEOUT on its own, a dozen in a row, then
"page loaded blank". A tab found hung is read briefly from then on, and a pass opens its page once more in a new tab."""

import asyncio
import time

import pytest

from conftest import fixture_url, run
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply import browser as browser_module
from job_apply import pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.usefixtures("quick")


@pytest.fixture
def short(monkeypatch):
    monkeypatch.setattr(browser_module, "READ_TIMEOUT", 4)
    monkeypatch.setattr(browser_module, "HUNG_READ_TIMEOUT", 0.5, raising=False)


def test_a_tab_found_hung_is_not_waited_on_again_until_it_goes_elsewhere(srv, short):
    async def go():
        await srv.browser.goto(fixture_url("site/hangs.html") + "?never")
        # (a script that holds the page for 30 seconds, begun once the page is read)
        await (await srv.browser.page()).evaluate(
            "setTimeout(() => { const end = Date.now() + 30000; while (Date.now() < end) {} }, 0)")
        await asyncio.sleep(0.2)
        await srv.browser.inspect(include_dropdown_options=False)
        began = time.monotonic()
        for _ in range(3):
            await srv.browser.visible_text()
        took = time.monotonic() - began
        await (await srv.browser.page()).wait_for_timeout(30000)
        await srv.browser.goto(fixture_url("site/hangs.html") + "?never")
        return took, await srv.browser.visible_text()

    took, text = run(go())
    assert took < 3, took
    assert "Example Market application form" in text


def _apply(srv, query):
    job = srv.add_job(url=fixture_url("site/hangs.html") + f"?{query}", title="Technician",
                      company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    return run(go())


def test_a_hung_page_is_opened_again_in_a_new_tab(srv, short):
    r = _apply(srv, "once")
    said = [e["text"] if isinstance(e, dict) else str(e) for e in r.log]
    assert any("stopped answering" in line for line in said), said[-6:]
    assert r.code not in ("page_hung", "blank_page"), (r.reason, said)


def test_a_page_that_hangs_there_too_is_said_as_one_that_stopped_answering(srv, short):
    began = time.monotonic()
    r = _apply(srv, "always")
    assert (r.status, r.code) == ("needs_you", "page_hung"), (r.reason, r.log)
    assert "stopped answering" in r.reason and "Carry on" in r.reason
    assert time.monotonic() - began < 45


@pytest.mark.parametrize("after", ["a_press_that_may_have_sent_it", "a_sign_in"])
def test_the_hung_address_is_never_loaded_again_after_a_form_that_may_send_twice(srv, short, monkeypatch, after):
    loaded, opened = [], []

    async def goto(url, timeout=0):
        loaded.append(url)

    async def open_here(self, r):
        opened.append(r.job_id)
        return True

    monkeypatch.setattr(Applier, "_open_here", open_here)
    monkeypatch.setattr(srv.browser, "goto", goto)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        r = applier.enqueue(job["id"])
        if after == "a_sign_in":
            r.sign_in_tries = 1
        else:
            r.maybe_sent = "Submit"
        r.page = await srv.browser.new_tab()
        ps = pipeline._Pass(began=time.monotonic())
        await applier._page_hung(r, ps, {"url": "https://jobs.example.com/reset", "hung": True})
        return r

    r = run(go())
    assert loaded == []
    assert bool(opened) == (after == "a_sign_in"), (r.reason, r.log)
    if not opened:
        assert r.status == "needs_you", r.reason


def test_a_page_where_nothing_is_sent_is_not_logged_as_one_before_the_send(srv, monkeypatch, caplog):
    async def unread(words):
        raise ValueError("no words")

    monkeypatch.setattr(srv.browser, "all_words", unread)
    applier = Applier(srv)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]

    async def go():
        r = applier.enqueue(job["id"])
        await applier._look_over(r, {"fields": [], "headings": [], "url": r.url}, page="account")

    run(go())
    assert "wasn't looked over" in caplog.text and "before it's sent" not in caplog.text

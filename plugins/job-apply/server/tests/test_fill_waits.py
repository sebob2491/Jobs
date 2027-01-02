"""Waits that were counted twice: the saved blocks an experience page draws late, the application a Create Account form
draws below itself, and a list's choice and its closing (the desk's own waits)."""

import asyncio
import time

import pytest
from conftest import browser_available, fixture_url, run

import job_apply.browser as browser_module
import job_apply.pipeline as pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def test_saved_blocks_are_waited_on_from_when_the_page_was_read(srv, monkeypatch):
    """A page read long enough ago has had its time to draw its saved blocks: none is waited for again. One read just
    now, or by Claude's own tool, is given the whole wait, as before."""
    monkeypatch.setattr(browser_module, "SAVED_DRAW_WAIT", 4000)
    job = srv.add_job(url=fixture_url("workday_experience.html"), title="FSE", company="Example Litho")["job"]
    run(srv.open_application(job_id=job["id"]))

    def timed(read: float) -> float:
        token = browser_module.page_read.set(read)
        began = time.monotonic()
        try:
            run(srv.add_entries("work", count=1))
        finally:
            browser_module.page_read.reset(token)
        return time.monotonic() - began

    assert timed(time.monotonic() - 10) < 3.9  # (the one Add, with its own looks: about 1 s)
    run(srv.open_application(job_id=job["id"]))
    assert timed(0.0) >= 4.0


@pytest.mark.real_waits
def test_the_work_and_education_blocks_share_the_one_wait(srv, monkeypatch):
    """The desk counts the wait for saved blocks from when it read the page, once for both kinds: the two adds are
    told the same reading."""
    job = srv.add_job(url=fixture_url("workday_experience.html") + "?saved=1000", title="FSE",
                      company="Example Litho")["job"]
    applier = Applier(srv)
    told: list[tuple[str, float]] = []
    add = srv.add_entries

    async def counted(section, **kwargs):
        told.append((section, browser_module.page_read.get()))
        return await add(section, **kwargs)

    monkeypatch.setattr(srv, "add_entries", counted)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            while r.status in ("queued", "running"):
                await asyncio.sleep(0.2)
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert [s for s, _ in told][:2] == ["work", "education"], (told, r.log)
    assert told[0][1] == told[1][1] > 0, told
    assert "added 0 work block(s)" not in r.log, r.log


def _frames(url: str, prefix: str = "") -> dict:
    return {"url": url, "frame_urls": {"": url, **({prefix: url} if prefix else {})},
            "fields": [{"id": f"{prefix}1", "kind": "password"}]}


def test_only_a_known_system_other_than_successfactors_is_waited_on_less():
    wd = "https://example.wd1.myworkdayjobs.com/en-US/E/job/1/apply"
    assert pipeline._not_successfactors(_frames(wd))
    assert not pipeline._not_successfactors(_frames("https://career4.successfactors.com/career"))
    assert not pipeline._not_successfactors(_frames("https://careers.example.com/apply"))  # (could be any)
    framed = _frames("https://careers.example.com/apply")
    framed["fields"] = [{"id": "f1-2", "kind": "password"}]
    framed["frame_urls"] = {"": framed["url"], "f1-": "https://career4.successfactors.com/career"}
    assert not pipeline._not_successfactors(framed)


@pytest.mark.parametrize("url, most, least", [
    ("https://example.wd1.myworkdayjobs.com/x", 3.8, 0.9),  # (less than the whole wait, 4 s)
    ("https://careers.example.com/apply", 6.0, 3.8),
    ("https://career4.successfactors.com/career", 6.0, 3.8)])
def test_a_create_account_form_waits_for_an_application_only_as_long_as_its_system_draws_one(loop, monkeypatch, url,
                                                                                             most, least):
    """SuccessFactors draws its application below the account boxes a moment later (Qorvo's). Elsewhere, a quiet page
    for a second is enough; where the system can't be told, the whole wait, as before."""
    applier = Applier.__new__(Applier)
    page = _frames(url)

    async def look(text=True):
        return page, ""

    monkeypatch.setattr(applier, "_look", look)
    monkeypatch.setattr(pipeline, "ACCOUNT_DRAW_WAIT", 4)
    monkeypatch.setattr(pipeline, "WAIT_STEP", 1.0)
    monkeypatch.setattr(pipeline, "ACCOUNT_QUIET_WAIT", 1)
    began = time.monotonic()
    run(applier._wait_for_application(page))
    assert least <= time.monotonic() - began < most


def test_a_page_still_loading_is_not_quiet(loop, monkeypatch):
    applier = Applier.__new__(Applier)
    page = {**_frames("https://example.wd1.myworkdayjobs.com/x"), "busy": True}

    async def look(text=True):
        return page, ""

    monkeypatch.setattr(applier, "_look", look)
    monkeypatch.setattr(pipeline, "ACCOUNT_DRAW_WAIT", 2)
    monkeypatch.setattr(pipeline, "ACCOUNT_QUIET_WAIT", 1)
    began = time.monotonic()
    run(applier._wait_for_application(page))
    assert time.monotonic() - began >= 1.9


MENU = """<!doctype html><button id=b aria-haspopup=listbox>Pick</button>
<div role=listbox id=l><div role=option>One</div></div>
<script>window.close_after = (ms) => { document.getElementById('b').focus();
  document.getElementById('b').onblur = () => setTimeout(() => document.getElementById('l').remove(), ms); };
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') window.escaped = true; });</script>"""


def _asked_of(page, monkeypatch) -> list[float]:
    """The waits asked of the page from here on (ms), each still waited: what the desk waits, whatever the machine."""
    asked: list[float] = []
    wait = page.wait_for_timeout

    async def counted(ms):
        asked.append(ms)
        await wait(ms)

    monkeypatch.setattr(page, "wait_for_timeout", counted)
    return asked


@pytest.mark.parametrize("after, most", [(0, 25), (90, 150)])
def test_a_menu_is_left_as_soon_as_it_reads_closed(srv, monkeypatch, after, most):
    """It closes at once or a moment after the focus leaves it: the wait ends then, within the 150 ms it always had,
    and no Escape follows."""
    async def go():
        page = await srv.browser.page()
        await page.set_content(MENU)
        await page.evaluate(f"window.close_after({after})")
        asked = _asked_of(page, monkeypatch)
        await srv.browser._close_menus(page)
        return sum(asked), await page.evaluate("[!!window.escaped, !!document.getElementById('l')]")

    waited, (escaped, open_) = run(go())
    assert not escaped and not open_ and waited <= most, (waited, escaped, open_)


def test_a_menu_that_stays_open_is_given_the_same_waits_before_escape(srv, monkeypatch):
    async def go():
        page = await srv.browser.page()
        await page.set_content(MENU)
        asked = _asked_of(page, monkeypatch)
        await srv.browser._close_menus(page)
        return sum(asked), await page.evaluate("!!window.escaped")

    waited, escaped = run(go())
    assert escaped and waited == 300, (waited, escaped)


PICK = """<!doctype html><div id=plain><input id=p></div>
<script>window.type = () => { document.getElementById('p').value = 'Arizona';
  setTimeout(() => { document.getElementById('p').value = 'Alabama'; }, 90); };</script>"""


def test_words_in_a_box_dont_end_the_wait_for_the_widget(srv):
    """A search box shows the words typed before the widget takes or turns down the pick: one that turns it down 90 ms
    later is still seen to."""
    async def go():
        page = await srv.browser.page()
        await page.set_content(PICK)
        await page.evaluate("window.type()")
        await srv.browser._confirm_choice(page, page.locator("#p"), "Arizona")

    with pytest.raises(ValueError, match="shows 'Alabama'"):
        run(go())


PROMPT = """<!doctype html><h1>My Information</h1><div data-automation-id="formField-state"><label for=i>State *</label>
<div data-automation-id="multiSelectContainer"><div id=pills>HAD</div><input id=i role=combobox aria-autocomplete=list
  data-uxi-widget-type="selectinput" placeholder=Search></div></div>
<ul role=listbox id=l hidden><li role=option>Arizona</li><li role=option>Nevada</li></ul><button>Next</button>
<script>const l = document.getElementById('l'), i = document.getElementById('i');
i.onclick = () => { l.hidden = false; };
i.onkeydown = (e) => { if (e.key === 'Escape') l.hidden = true; if (/Enter|ArrowDown/.test(e.key)) l.hidden = false; };
i.onblur = () => setTimeout(() => { l.hidden = true; }, 150);
const pills = () => [...document.querySelectorAll('[data-automation-id=selectedItem]')];
for (const o of l.querySelectorAll('li')) o.onclick = () => {
  l.hidden = true;
  const held = pills().find((p) => p.textContent === o.textContent);
  if (held) { setTimeout(() => held.remove(), 100); return; }
  document.getElementById('pills').insertAdjacentHTML('beforeend',
    `<div data-automation-id=selectedItem>${o.textContent}</div>`);
  if (TURNS_DOWN) setTimeout(() => pills().at(-1).remove(), 100);
};</script>"""


@pytest.mark.parametrize("had, turns_down, taken", [
    ("", "true", False), ("<div data-automation-id=selectedItem>Arizona</div>", "false", True), ("", "false", True)])
def test_a_choice_a_prompt_takes_off_again_is_no_answer(srv, had, turns_down, taken):
    """A Workday prompt that shows the pill picked and turns it down 100 ms later is read as not taken; one that
    keeps it, and one that held the choice already, which a click would untick and so isn't pressed, as taken."""
    async def go():
        page = await srv.browser.page()
        await page.set_content(PROMPT.replace("HAD", had).replace("TURNS_DOWN", turns_down))
        box = next(f for f in (await srv.inspect_form())["fields"] if "State" in (f.get("label") or ""))
        return (await srv.browser.fill([{"id": box["id"], "value": "Arizona"}]))[0]

    out = run(go())
    assert out["ok"] is taken and (taken or "didn't take it" in out["error"]), out

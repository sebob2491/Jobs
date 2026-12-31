"""An application goes once (the review of 0.4.92, Dec 31): where the person's press lands inside the desk's own, where
a press of the desk's from before it listened was left over, and where the page a press led to asks to be loaded
again."""

import asyncio

import pytest
from conftest import run
from playwright.async_api import Locator
from test_autopilot import THANKED, needs_browser
from test_hands import AS_ITS_SENT, Site, goes, page, the_tab

from job_apply import browser_tabs, pipeline

BLANK = "<!doctype html><html><head></head><body></body></html>"
ONE = "/apply/1"


def button(name: str, script: str = "") -> str:
    return page(script=script).replace("Submit Application", name)


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("name", ["Continue", "Submit Application"])
@pytest.mark.parametrize("how", ["click", "enter", "covered"])
def test_their_press_inside_the_desks_own_goes_once(srv, job_apply_home, monkeypatch, how, name, who):
    """Between the desk's last look for their press and its own click landing (some 10 ms; as long as something covers
    the button, up to the click's time limit), theirs was taken for the desk's and both went."""
    site = Site({ONE: button(name, AS_ITS_SENT), "POST /sent": THANKED}, {"/sent": 3})
    click, held = Locator.click, []

    async def theirs(tab):
        if how == "click":
            box = await tab.locator("#s").bounding_box()
            await tab.mouse.click(box["x"] + 9, box["y"] + 9)
        else:
            await tab.press("#ln", "Enter", no_wait_after=True)

    async def as_it_lands(self, *args, **kw):
        if kw.get("trial") or held or "127.0.0.1" not in self.page.url or not await self.count() \
                or await self.get_attribute("id") != "s":
            return await click(self, *args, **kw)
        held.append(True)
        tab = self.page
        if how != "covered":
            await theirs(tab)
            return await click(self, *args, **kw)
        await tab.evaluate("() => { const c = document.createElement('div'); c.id = 'cover';"
                           "c.style = 'position:fixed;inset:0'; document.body.append(c); }")

        async def meanwhile():
            await asyncio.sleep(0.5)
            await theirs(tab)
            await asyncio.sleep(0.5)
            await tab.evaluate("() => document.getElementById('cover')?.remove()")

        hand = asyncio.create_task(meanwhile())
        try:
            return await click(self, *args, **kw)
        finally:
            await hand

    monkeypatch.setattr(Locator, "click", as_it_lands)
    r = goes(srv, job_apply_home, site, who)
    assert held and len(site.sent()) == 1, (site.posts, r.reason, r.log)
    assert r.status == "submitted" or r.need == "check_submit", (r.status, r.reason, r.log)


@needs_browser
@pytest.mark.real_waits
@pytest.mark.parametrize("first, last", [("Continue", "Continue"), ("Continue", "Save and Continue")])
def test_a_press_from_before_it_listened_is_never_taken_for_theirs(srv, job_apply_home, first, last):
    """The desk's press on the posting was never heard (nothing listened yet), and what it left took the person's press
    of the form's button of like words for the desk's: both sent it."""
    posting = ("<html><head><title>Field Service Engineer</title></head><body><h1>Field Service Engineer</h1><p>Acme "
               f"Fab is hiring.</p><button onclick=\"location.href='/form'\">{first}</button></body></html>")
    site = Site({ONE: posting, "/form": button(last, AS_ITS_SENT), "POST /sent": THANKED}, {"/sent": 5})

    async def person(srv, a):
        tab = await the_tab(srv, "() => !!(window.fn && window.ln && fn.value && ln.value)")
        await tab.click("#s", no_wait_after=True)

    r = goes(srv, job_apply_home, site, "person", person)
    assert len(site.sent()) == 1, (site.posts, r.reason, r.log)


def test_a_press_is_the_desks_only_on_its_own_button():
    """NEOGOV's walk (CI, Dec 31): the desk's "Accept" of the terms, never heard, took the person's "Accept and Submit"
    for the desk's."""
    class Tab:
        pass

    tab = Tab()
    browser_tabs.own_click(tab, "Accept", "gxg13")
    assert not browser_tabs.is_own_click(tab, "click", "Accept and Submit", "out2")
    assert browser_tabs.is_own_click(tab, "click", "Accept", "gxg13")
    browser_tabs.own_click(tab, "Accept", "gxg13")
    assert browser_tabs.is_own_click(tab, "click", "Accept")  # (heard with no id: by its words, as before)


LOADING = ("<html><head><title>Acme Fab application</title></head><body><h1>Apply: Field Service Engineer</h1><div "
           "role='progressbar' aria-busy='true' class='spinner loading' style='width:40px;height:40px;background:#ccc'>"
           "Loading...</div></body></html>")
REFRESH = ("<html><head><title>Acme Fab</title></head><body><h1>Something went wrong</h1><p>Please refresh the page "
           "and then try again.</p></body></html>")


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("answer, action", [(REFRESH, "/sent"), (LOADING, "/sent"), (BLANK, "/sent#next"),
                                            (BLANK, "/sent")],
                         ids=["refresh", "loading", "blank-fragment", "blank"])
def test_what_a_press_that_may_have_sent_it_led_to_is_never_loaded_again(srv, job_apply_home, monkeypatch, answer,
                                                                         action, who):
    """A reload of a page that answered a form's POST sends the form again, with nobody at the page: two or three
    applications. The person is asked whether it went in, and never told to reload it."""
    for wait in ("BLANK_PAGE_WAIT", "STEP_LOAD_WAIT", "LATE_BUTTONS_WAIT"):
        monkeypatch.setattr(pipeline, wait, 1)
    first = button("Continue").replace('action="/sent"', f'action="{action}"')
    site = Site({ONE: first, "POST /sent": answer, "/sent": answer}, {})
    r = goes(srv, job_apply_home, site, who)
    assert len(site.sent()) == 1, (site.posts, r.reason, r.log)
    assert r.need == "check_submit" and "I submitted it myself" in r.reason, (r.status, r.reason, r.log)
    assert "eload" not in r.reason, r.reason


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_the_other_blank_page_stop_asks_whether_it_went_in_too(srv, job_apply_home, monkeypatch, who):
    """CI on Windows, Dec 31: the browser closed as their press went, the tab opened after it was blank with nothing
    pressed on that pass, and its card said to reload it first (the stop for a page not read as one a press led to)."""
    monkeypatch.setattr(pipeline, "BLANK_PAGE_WAIT", 1)
    monkeypatch.setattr(pipeline, "_nothing_drawn", lambda *args: False)
    site = Site({ONE: button("Continue"), "POST /sent": BLANK, "/sent": BLANK}, {})
    r = goes(srv, job_apply_home, site, who)
    assert len(site.sent()) == 1 and r.need == "check_submit" and "eload" not in r.reason, (r.reason, r.log)


@needs_browser
def test_a_page_that_says_another_step_follows_is_still_loaded_again(srv, job_apply_home, monkeypatch):
    """Workday's say which step they are: a press there sent nothing, and "please refresh the page" is done."""
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = Site({ONE: button("Continue").replace("<form", "<p>Step 1 of 4</p><form"), "POST /sent": REFRESH}, {})
    r = goes(srv, job_apply_home, site, "person")
    assert any("asked for the page to be refreshed" in line for line in r.log), (r.reason, r.log)


NESTED = {
    "a button in a link": '<a href="#" onclick="return false"><button id="s" type="button" '
                          'onclick="f.requestSubmit()">Submit Application</button></a>',
    "a button in a button": '<button id="s" type="submit"><span role="button"><span>Submit Application</span></span>'
                            '</button>',
    "a label": '<label role="button" tabindex="0" for="s" style="border:1px solid;padding:4px">Submit Application'
               '<input id="s" type="submit" value="Submit Application" style="position:absolute;opacity:0;width:1px;'
               'height:1px"></label>',
}


@needs_browser
@pytest.mark.parametrize("name", ["Submit Application", "Continue"])
@pytest.mark.parametrize("shape", NESTED)
def test_the_desks_press_of_a_button_in_another_is_its_own_and_goes(srv, job_apply_home, shape, name):
    """The second look at these fixes: a button inside another gave the desk's own press another id, and was said to be
    the person's; and a label's one click on its own input was taken back as a second press, so nothing was sent."""
    whole = '<button id="s" type="submit">Submit Application</button>'
    assert whole in page()
    site = Site({ONE: page().replace(whole, NESTED[shape]).replace("Submit Application", name),
                 "POST /sent": THANKED}, {})
    r = goes(srv, job_apply_home, site, "person")
    assert len(site.sent()) == 1, (site.posts, r.reason, r.log)
    assert r.status == "submitted" if name != "Continue" else r.reason.startswith("I pressed"), (r.reason, r.log)
    assert not any("you pressed" in line.lower() or "you were at work" in line for line in r.log), r.log


@needs_browser
@pytest.mark.parametrize("role", ['role="button" tabindex="0" ', ""], ids=["as a button", "plain"])
def test_their_press_of_a_label_is_heard_once(srv, job_apply_home, role):
    """The other side of it: the person's click on a label of the button that sends is theirs, as its one press."""
    from job_apply.browser_hands import Hands

    async def go():
        tab = await srv.browser.page()
        await tab.set_content(f'<form onsubmit="return false"><label {role}for="s">Continue</label><input id="s" '
                              'type="submit" value="Continue" data-ja-id="b1"></form>')
        hands = Hands(tab)
        await hands.listen()
        await tab.click("label")
        await asyncio.sleep(0.3)
        return [p.words for p in hands.buttons]

    assert run(go()) == ["Continue"]

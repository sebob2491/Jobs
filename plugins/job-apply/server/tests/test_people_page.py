"""Whose desk it is, on the page: nothing new while one person uses the computer, the name in view and a menu once two
do, and another person's desk opened in a window of its own (people.py, desk_open.open_for). Made-up people only."""

import asyncio
import json

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_buttons import _idle_desk
from test_people import made

from job_apply import desk_link, desk_open, people, startup, updates

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


@pytest.fixture
def home(job_apply_home, monkeypatch):
    """conftest's person, Alex, in the usual folder of a made-up home folder."""
    top = job_apply_home.parent / "home"
    top.mkdir()
    job_apply_home.rename(top / ".job-apply")
    monkeypatch.setenv("HOME", str(top))
    monkeypatch.setenv("USERPROFILE", str(top))
    monkeypatch.setenv("JOB_APPLY_HOME", str(top / ".job-apply"))
    profile = top / ".job-apply" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("first_name: ", "first_name: Alex # "),
                       encoding="utf-8")
    return top


@pytest.fixture
def opened(monkeypatch):
    """Nobody's desk is really started: who was asked for."""
    asked = []
    monkeypatch.setattr(desk_open, "open_for", lambda person: asked.append(person.slug))
    return asked


def on_the_page(srv, look, at="home", width=1280):
    """What `look(page, desk)` gives back of the desk's real page."""
    desk = _idle_desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": width, "height": 900})
                await open_desk(page, desk, at)
                return await look(page, desk)
        finally:
            await desk.stop()

    return run(go())


@needs_browser
def test_with_one_person_there_is_only_a_quiet_row_in_settings(srv, home, opened):
    async def look(page, desk):
        said = [await page.title(), await page.is_visible("#people"), await page.is_visible("#set-email-codes-two")]
        await open_desk(page, desk, "settings/about")
        said.append(await page.inner_text("#people-h"))
        await page.fill("#person-name", "Sam")
        await page.click("#person-add")
        await page.wait_for_selector("#people-btn")
        await page.wait_for_function("() => document.getElementById('toast').textContent.includes('is open')")
        return [*said, await page.inner_text("#people-for"), await page.title(), await page.input_value("#person-name"),
                await page.inner_text("#toast")]

    assert on_the_page(srv, look) == ["Job Desk", False, False, "Someone else uses this computer", "For Alex",
                                      "Job Desk for Alex", "", "Sam's Job Desk is open in its own window."]
    assert opened == ["sam"] and people.chosen()[0].slug == "sam"
    assert sorted(f.name for f in (home / ".job-apply-sam").iterdir()) == ["applications", "profile.yaml"]


@needs_browser
@pytest.mark.parametrize("width", [1280, 900])
def test_another_person_is_chosen_from_the_name_by_the_keyboard(srv, home, opened, width):
    made(home, ".job-apply-sam", "Sam")

    async def look(page, desk):
        button = page.locator("#people-btn")
        before = await button.get_attribute("aria-expanded")
        await button.focus()
        await page.keyboard.press("Enter")
        items = await page.locator("#people-menu [role=menuitem]").all_inner_texts()
        # (each item can be pressed at its right end: nothing over it, nor is it cut off)
        in_view = await page.evaluate("""() => [...document.querySelectorAll('#people-menu [role=menuitem]')]
          .every((i) => { const r = i.getBoundingClientRect();
                          return document.elementFromPoint(r.right - 4, r.top + r.height / 2) === i; })""")
        name = await page.evaluate("() => { const s = document.getElementById('people-for');"
                                   " return s.scrollWidth <= s.clientWidth; }")
        await asyncio.sleep(1.6)  # (a refresh of the page leaves the menu open, the keyboard in it)
        on = await page.evaluate("() => document.activeElement.textContent")
        await page.keyboard.press("Escape")
        closed = await page.evaluate("() => [document.activeElement.id, document.getElementById('people-menu').hidden]")
        await page.keyboard.press("ArrowDown")
        await page.keyboard.press("ArrowDown")
        await page.keyboard.press("Enter")
        await page.wait_for_function("() => document.getElementById('toast').textContent.includes('is open')")
        return before, items, in_view and name, on, closed, page.url == desk.url + "#home"

    before, items, in_view, on, closed, same_page = on_the_page(srv, look, width=width)
    assert before == "false" and items == ["Alex (this desk)", "Sam", "Add a person"] and in_view
    assert on == "Alex (this desk)" and closed == ["people-btn", True] and same_page
    assert opened == ["sam"]


@needs_browser
def test_a_desk_that_would_not_open_is_said_and_the_choice_stays(srv, home, monkeypatch):
    made(home, ".job-apply-sam", "Sam")

    def refuse(person):
        raise desk_link.LinkError("Sam's Job Desk stopped as it started. Try again.")

    monkeypatch.setattr(desk_open, "open_for", refuse)

    async def look(page, desk):
        said = []
        page.on("dialog", lambda d: (said.append(d.message), asyncio.ensure_future(d.accept())))
        await page.click("#people-btn")
        await page.click("#people-menu [data-person=sam]")
        while not said:
            await asyncio.sleep(0.05)
        return said

    assert on_the_page(srv, look) == ["Sam's Job Desk stopped as it started. Try again."]
    assert people.chosen()[0].slug == "" and not (home / ".job-apply" / "person.json").exists()


@needs_browser
def test_what_the_page_keeps_in_the_browser_is_one_persons(srv, home, monkeypatch):
    """Two desks have the same address at different times, and the browser keeps by address: a second person's page
    showed the first one's filters, and hid the notices they had closed."""
    sam = made(home, ".job-apply-sam", "Sam")
    desk = _idle_desk(srv)
    look = "() => [sortBy, [...dismissed()], document.documentElement.dataset.theme]"

    async def go():
        async with person_browser() as browser:
            page = await browser.new_page()
            await desk.start(port=0, open_browser=False)
            try:
                await open_desk(page, desk)
                await page.evaluate("() => { localStorage.setItem('desk-sort', 'pay'); dismiss('a-tip');"
                                    " localStorage.setItem('desk-theme', 'dark'); }")
                await page.reload()
                hers = await page.evaluate(look)
                monkeypatch.setenv("JOB_APPLY_HOME", str(sam))  # (as another process's desk on this port gives it)
                await page.reload()
                his = await page.evaluate(look)
                await page.evaluate("() => dismiss('another')")
                monkeypatch.setenv("JOB_APPLY_HOME", str(home / ".job-apply"))
                await page.reload()
                return hers, his, await page.evaluate(look)
            finally:
                await desk.stop()

    assert run(go()) == (["pay", ["a-tip"], "dark"], ["fit", [], "dark"], ["pay", ["a-tip"], "dark"])


@needs_browser
def test_a_second_persons_desk_says_what_is_the_first_ones_or_the_computers(srv, home, monkeypatch):
    monkeypatch.setenv("JOB_APPLY_HOME", str(made(home, ".job-apply-sam", "Sam")))
    monkeypatch.setattr(startup, "_windows", lambda: True)
    monkeypatch.setattr(updates, "installed_copy", lambda: True)
    monkeypatch.setattr(startup, "_winreg", lambda: pytest.fail("the registry was touched"))

    async def look(page, desk):
        said = [await page.is_visible("#ap-start"), await page.inner_text("#ap-start-other")]
        await open_desk(page, desk, "settings/email")
        return [*said, await page.text_content("#set-email-codes-two"), await page.title()]

    shown, start, codes, title = on_the_page(srv, look, "settings/applying")
    assert not shown and "first person's desk alone" in start and title == "Job Desk for Sam"
    assert "If that isn't Sam's own, codes sent to Sam aren't there" in codes


async def _asked(desk, path, body, key=None, **headers):
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(desk.app()), base_url="http://127.0.0.1") as client:
        answer = await client.post(path, json=body, headers={"x-desk-token": key or desk.token, **headers})
        return answer.status_code, answer.json()


def test_only_the_page_opens_another_persons_desk_and_only_somebody_found(srv, home, opened):
    from job_apply.desk import Desk

    made(home, ".job-apply-sam", "Sam")
    desk = Desk(srv)
    assert run(_asked(desk, "/api/people/open", {"person": "sam"}, key=desk.link_key))[0] == 403
    for body in ({"person": "kim"}, {"person": "../elsewhere"}, {"person": str(home / ".job-apply-sam")},
                 {"person": ""}, {"person": 3}, {}):
        status, said = run(_asked(desk, "/api/people/open", body))
        assert status == 400 and said["error"], body
    assert run(_asked(desk, "/api/people/add", {"name": "../x"}))[0] == 400
    assert run(_asked(desk, "/api/people/else", {}))[0] == 404
    assert not opened
    assert run(_asked(desk, "/api/people/open", {"person": "sam"})) == (200, {"opened": "Sam"})


def test_a_choice_that_cannot_be_told_is_said_on_the_page(srv, home):
    made(home, ".job-apply-sam", "Sam")
    (home / ".job-apply" / "person.json").write_text("{", encoding="utf-8")
    said = _idle_desk(srv).state()["people"]
    assert said["name"] == "Alex" and "this is Alex's" in said["problem"]
    assert said["list"] == [{"slug": "", "name": "Alex", "here": True}, {"slug": "sam", "name": "Sam", "here": False}]
    assert "sam@" not in json.dumps(said)


@needs_browser
def test_that_notice_goes_once_it_is_closed_or_somebody_is_chosen(srv, home, opened):
    made(home, ".job-apply-sam", "Sam")
    (home / ".job-apply" / "person.json").write_text("{", encoding="utf-8")

    async def look(page, desk):
        said = await page.inner_text("#notices")
        await page.click("#people-btn")
        await page.click("#people-menu [data-person=sam]")
        await page.wait_for_function("() => !document.getElementById('notices').textContent.includes('last opened')")
        return said

    assert "this is Alex's" in on_the_page(srv, look)


def test_a_desk_over_any_other_folder_says_nothing_of_people(srv):
    assert _idle_desk(srv).state()["people"] is None


def test_another_persons_desk_is_started_over_their_folder_alone(home, monkeypatch):
    sam = people.Person("sam", made(home, ".job-apply-sam", "Sam"), "Sam")
    monkeypatch.setenv("JOB_APPLY_SECRET_WORKDAY_PASSWORD", "alex-only")
    started, looks, clock = [], [], [0.0]

    class Process:
        ends = None

        def poll(self):
            return self.ends

    def start(args, **options):
        started.append((args, options))
        return Process(), True

    def find(folder):
        looks.append(folder)
        return there if len(looks) > 2 else None

    there = desk_link.Link(9, "key")
    monkeypatch.setattr(desk_open.window, "start_detached", start)
    monkeypatch.setattr(desk_open.desk_link, "find", find)
    monkeypatch.setattr(desk_open, "OPEN_LOOK", 0)
    desk_open.open_for(sam)
    (args, options), = started
    assert args[1:] == ["-m", "job_apply.desk_open"] and set(looks) == {sam.folder}
    assert options["env"]["JOB_APPLY_HOME"] == str(sam.folder) and "alex-only" not in options["env"].values()
    # one that runs already opens its own window; one that can't, one too busy, and one that never comes are said
    monkeypatch.setattr(desk_link.Link, "open_window", lambda self: True)
    desk_open.open_for(sam)
    assert len(started) == 1
    for now, said in ((lambda: monkeypatch.setattr(desk_link.Link, "open_window", lambda self: False), "couldn't open"),
                      (lambda: setattr(there, "busy", True), "too busy")):
        now()
        with pytest.raises(desk_link.LinkError, match=said):
            desk_open.open_for(sam)
    monkeypatch.setattr(desk_open.desk_link, "find", lambda folder: None)
    monkeypatch.setattr(desk_open, "_clock", lambda: clock.append(clock[-1] + 40) or clock[-1])
    with pytest.raises(desk_link.LinkError, match="taking long"):
        desk_open.open_for(sam)
    Process.ends = 1
    with pytest.raises(desk_link.LinkError, match="stopped as it started"):
        desk_open.open_for(sam)

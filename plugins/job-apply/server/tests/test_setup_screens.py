"""The setup window saves a screen at a time, says a refusal under its box, starts looking as Where is passed, and
opens by itself only on a first run."""

import asyncio
import datetime
import threading
import time

import httpx
import pytest
from test_setup_first_run import _data, _next, _on_page, _open_by_hand, _own_profile, _to_save, _walk_to_where

from conftest import browser_available, open_desk, person_browser, run
from job_apply import config, recommend
from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser")


@pytest.fixture
def fresh(job_apply_home):
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    (job_apply_home / "resume.pdf").unlink()  # (the template names its own folder's resume: none there yet)
    return job_apply_home


async def _about(page, **typed):
    await _walk_to_where(page, "office", ideas=["HR Generalist"])
    await page.fill("#setup-town", "Chandler, AZ")
    await _next(page)
    for key, value in {"first_name": "Sam", "last_name": "Rivera", "email": "sam@example.com",
                       "phone": "480-555-0123", **typed}.items():
        await page.fill(f"[data-sf={key}]", value)
    await page.check("[data-sf-right][value=citizen]")
    await page.check("[data-sf-age][value='21']")


def test_next_saves_what_its_screen_holds_and_closing_keeps_it_and_says_so_once(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await _next(page)
        await page.click("#setup [data-act=setup-close]")
        await page.wait_for_function("!document.querySelector('#setup').open")
        await page.wait_for_function("document.querySelector('#toast').textContent.length")
        return await page.inner_text("#toast")

    assert _on_page(srv, body) == "What you saved is kept."
    assert _data()["personal"]["first_name"] == "Sam"


def test_a_refusal_stays_on_the_screen_under_its_box_with_the_keyboard_in_it(srv, fresh):
    async def body(page, desk):
        await _about(page, email="sam at example.com")
        await _next(page)
        out = {"step": await page.inner_text("#setup-steps"),
               "under": await page.locator(".cell:has([data-sf=email]) #setup-error").inner_text(),
               "focus": await page.evaluate("document.activeElement.dataset.sf"),
               "attrs": [await page.get_attribute("[data-sf=email]", a) for a in ("aria-invalid", "aria-describedby")]}
        await page.fill("[data-sf=email]", "sam@example.com")
        invalid = await page.get_attribute("[data-sf=email]", "aria-invalid")
        out["cleared"] = await page.is_hidden("#setup-error"), invalid
        return out

    out = _on_page(srv, body)
    assert out["step"] == "Step 3 of 6" and "name@example.com" in out["under"], out
    assert out["focus"] == "email" and out["attrs"] == ["true", "setup-error"], out
    assert out["cleared"] == (True, None), out
    assert not _data()["personal"].get("email")


def test_the_first_search_starts_as_where_is_passed_and_a_quiet_line_says_how_far(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        before = desk.searched
        await page.fill("#setup-town", "Chandler, AZ")
        await _next(page)
        desk.search.update(status="running")
        desk.listings = [{"url": "https://example.com/1", "title": "HR Generalist", "company": "Example Co",
                          "location": "Chandler, AZ", "fit": {"score": 50, "concerns": [], "reasons": []}}]
        await page.wait_for_function("document.querySelector('#setup-looking').textContent.includes('found')")
        return before, desk.searched, await page.inner_text("#setup-looking"), await page.inner_text("#setup-h")

    before, after, line, heading = _on_page(srv, body)
    assert (before, after) == (0, 1)
    assert line == "Looking for jobs while you finish: 1 found so far." and heading == "About you", (line, heading)


def test_going_through_an_existing_profile_unchanged_starts_no_search(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        for _ in range(9):
            if await page.is_visible("#setup-save"):
                break
            if await page.is_visible("[data-sw-path=hourly]"):
                await page.check("[data-sw-path=hourly]")
            await _next(page)
        await page.click("#setup-save")
        await page.wait_for_function("!document.querySelector('#setup').open")
        return desk.searched

    assert _open_by_hand(srv, body) == 0


def _later_desk(srv, job_apply_home, body, hash="home", **missing):
    """A profile set up before, with something taken out of it, opened on its own."""
    _own_profile()
    data = _data()
    for key, value in missing.items():
        data["personal"][key] = value
    config.profile_path().write_text(__import__("yaml").safe_dump(data), encoding="utf-8")
    return _open_by_hand(srv, body)


def test_something_missing_later_is_said_on_home_with_one_button_to_its_screen(srv, job_apply_home):
    async def body(page, desk):
        await page.wait_for_selector("#next-act button")
        out = {"open": await page.locator("#setup").evaluate("d => d.open"),
               "said": await page.inner_text("#next-said"),
               "notices": await page.locator(".notice.bad:visible").all_inner_texts()}
        await page.click("#next-act button")
        await page.wait_for_selector("#setup[open]")
        out["heading"] = await page.inner_text("#setup-h"), await page.inner_text("#setup-next")
        await page.fill("[data-sf=phone]", "480-555-0199")
        await _next(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        return out

    out = _later_desk(srv, job_apply_home, body, phone="")
    assert out["open"] is False and out["notices"] == [], out
    assert out["said"] == "Your profile needs your phone number.", out
    assert out["heading"] == ("About you", "Save"), out
    assert _data()["personal"]["phone"] == "480-555-0199"


def test_settings_opens_a_short_list_of_screens_that_each_save_and_close(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await page.evaluate("location.hash = '#settings/profile'")
        await page.click("#setup-btn")
        await page.wait_for_selector("#setup[open]")
        names = await page.locator("#setup-list strong").all_inner_texts()
        await page.click("[data-go='4']")
        heading = await page.inner_text("#setup-h")
        await page.fill("[data-sf=phone]", "480-555-0188")
        await _next(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        return names, heading, await page.inner_text("#toast")

    names, heading, toast = _open_by_hand(srv, body)
    assert names == ["Kind of work", "Where", "About you", "Quick questions", "Jobs and schools",
                     "What the desk may do for you"], names
    assert heading == "About you" and toast == "Saved.", (heading, toast)
    assert _data()["personal"]["phone"] == "480-555-0188"


@pytest.mark.parametrize("typed", [True, False])
def test_closing_asks_only_where_something_was_typed_and_not_saved(srv, job_apply_home, typed):
    _own_profile()

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        await _next(page)
        if typed:
            await page.fill("#setup-town", "Mesa, AZ")
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(200)
        asked = await page.is_visible("#setup-asks")
        if asked:
            await page.click("[data-act=setup-leave]")
        await page.wait_for_function("!document.querySelector('#setup').open")
        return asked

    assert _open_by_hand(srv, body) is typed
    assert _data()["personal"]["address"]["city"] == "Henderson"


def test_a_resume_is_called_optional_only_for_hourly_work(srv, fresh):
    async def body(page, desk):
        await _about(page)
        office = await page.inner_text("#setup-resume-h"), await page.inner_text("#setup-resume-now")
        await page.evaluate("setupWork.path = 'hourly'; renderSetupAbout()")
        return office, await page.inner_text("#setup-resume-h")

    office, hourly = _on_page(srv, body)
    assert office[0] == "Your resume" and "Applications need one" in office[1], office
    assert hourly == "Your resume (optional)"


# ------------------------------------------------------------------ ranked again, with no request
def _opening(score_from="Equipment Technician"):
    return {"url": "https://example.com/1", "title": score_from, "company": "Example Co", "location": "Chandler, AZ",
            "posted": datetime.date.today().isoformat(),
            "posting": {"description": "You maintain tools. " * 20, "location": "Chandler, AZ"},
            "fit": {"score": 0, "recommended": False, "concerns": [], "reasons": []}}


def test_openings_already_listed_are_ranked_again_from_what_was_read(job_apply_home, srv):
    from test_setup_first_run import _own_profile as own

    own()
    prof = config.Profile.load()
    before = _opening()
    after = recommend.rank_again(prof, [before], "Chandler, AZ")
    assert after[0]["fit"]["score"] != 0 and before["fit"]["score"] == 0  # (a new list; the old one left as it was)
    again = recommend.score_listing(before, prof, before["posting"]["description"]).to_dict()
    assert after[0]["fit"]["score"] == again["score"]


def test_the_window_closing_after_a_save_ranks_the_openings_again(srv, job_apply_home):
    _own_profile()
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.listings = [_opening()]
    desk.search.update(status="done", at=1.0, location="Chandler, AZ")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.evaluate("api('/api/setup/done', {})")
                await browser.close()
        finally:
            await desk.stop()

    run(go())
    assert desk.listings[0]["fit"]["score"] != 0


def test_a_search_still_running_ranks_with_the_profile_as_at_its_end(srv, job_apply_home, monkeypatch):
    _own_profile()
    desk = Desk(srv)
    seen = {}

    async def found(prof, *args, **kwargs):
        text = config.profile_path().read_text(encoding="utf-8")
        config.profile_path().write_text(text + "\n# finished meanwhile\n", encoding="utf-8")
        return {"query": "Cook", "location": "Henderson, NV", "results": [_opening("Cook")], "errors": {},
                "failed": [], "browser_only": [], "none_answered": False}

    def ranked(prof, listings, location, today=None):
        seen["ranked"] = len(listings)
        return listings

    monkeypatch.setattr("job_apply.desk.recommend", found)
    monkeypatch.setattr("job_apply.desk.rank_again", ranked)
    run(desk.find_jobs())
    assert seen == {"ranked": 1}, (seen, desk.search)


def _slowly(meanwhile, seen):
    """rank_again taking a while, and what happens on the desk while it does."""
    def ranked(prof, listings, location, today=None):
        seen["thread"] = threading.current_thread() is not threading.main_thread()
        meanwhile()
        time.sleep(0.5)
        return [{**x, "ranked": True} for x in listings]

    return ranked


def _setup_done(desk):
    """POST /api/setup/done, and the longest the desk stood still meanwhile."""
    async def go():
        await desk.start(port=0, open_browser=False)
        still, last = 0.0, time.perf_counter()

        async def beat():
            nonlocal still, last
            while True:
                await asyncio.sleep(0.01)
                still, last = max(still, time.perf_counter() - last), time.perf_counter()

        beating = asyncio.create_task(beat())
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=30) as c:
                r = await c.post("/api/setup/done", json={}, headers={"X-Desk-Token": desk.token})
                assert r.status_code == 200, r.text
        finally:
            beating.cancel()
            await desk.stop()
        return still

    return run(go())


def test_ranking_again_never_holds_the_desk_up(srv, job_apply_home, monkeypatch):
    _own_profile()
    desk, seen = Desk(srv), {}
    desk.applier.start = lambda: None
    desk.listings = [_opening()]
    monkeypatch.setattr("job_apply.desk.rank_again", _slowly(lambda: None, seen))
    still = _setup_done(desk)
    assert seen["thread"] and still < 0.4 and desk.listings[0].get("ranked"), (seen, still)


@pytest.mark.parametrize("what", ["cleared", "searching"])
def test_a_ranking_is_dropped_where_the_openings_were_cleared_or_searched_anew(srv, job_apply_home, monkeypatch, what):
    _own_profile()
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.listings = [_opening()]
    newer = [] if what == "cleared" else [_opening("Cook")]

    def meanwhile():
        desk._searches += 1
        desk.listings = newer

    monkeypatch.setattr("job_apply.desk.rank_again", _slowly(meanwhile, {}))
    _setup_done(desk)
    assert desk.listings is newer, desk.listings


def test_a_search_stopped_while_its_openings_are_ranked_keeps_them_all(srv, job_apply_home, monkeypatch):
    _own_profile()
    desk = Desk(srv)
    ranking = threading.Event()

    async def found(prof, *args, **kwargs):
        text = config.profile_path().read_text(encoding="utf-8")
        config.profile_path().write_text(text + "\n# finished meanwhile\n", encoding="utf-8")
        return {"query": "Cook", "location": "Henderson, NV", "results": [_opening("Cook")], "errors": {},
                "failed": [], "browser_only": [], "none_answered": False}

    monkeypatch.setattr("job_apply.desk.recommend", found)
    monkeypatch.setattr("job_apply.desk.rank_again", _slowly(ranking.set, {}))

    async def go():
        task = asyncio.create_task(desk.find_jobs())
        for _ in range(500):
            if ranking.is_set():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(go())
    assert ranking.is_set() and len(desk.listings) == 1 and desk.search["status"] == "done", desk.search


# ------------------------------------------------------------------ the boxes the desk already had rules for
@pytest.mark.parametrize("choice, saved", [
    ("citizen", (True, False, True, True, "United States")), ("green", (True, False, False, True, None)),
    ("none", (False, None, None, None, None))])
def test_one_question_saves_exactly_what_the_page_says_it_will(srv, fresh, choice, saved):
    async def body(page, desk):
        await _about(page)
        await page.check(f"[data-sf-right][value={choice}]")
        said = await page.inner_text("#setup-right-after")
        await _next(page)
        return said

    said = _on_page(srv, body)
    auth = _data()["work_authorization"]
    keys = ("authorized_to_work", "requires_sponsorship", "us_citizen", "us_person")
    assert tuple(auth[k] for k in keys) + (auth["citizenship"],) == saved, auth
    assert said.startswith("This also answers: ") and ("allowed to work, no" in said) is (choice == "none"), said


def test_a_visa_is_asked_about_sponsorship_under_it_and_must_answer(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.check("[data-sf-right][value=visa]")
        await _next(page)
        refused = await page.inner_text("#setup-error"), await page.inner_text("#setup-steps")
        await page.check("[data-sf-auth=requires_sponsorship][value=yes]")
        await _next(page)
        return refused

    said, step = _on_page(srv, body)
    assert "sponsorship" in said and step == "Step 3 of 6", (said, step)
    auth = _data()["work_authorization"]
    assert (auth["requires_sponsorship"], auth["us_person"], auth["us_citizen"]) == (True, False, False)


@pytest.mark.parametrize("had, shown", [
    ({"authorized_to_work": True, "requires_sponsorship": False, "us_citizen": True, "us_person": True}, "citizen"),
    ({"authorized_to_work": True, "requires_sponsorship": True, "us_citizen": False, "us_person": False}, "visa"),
    ({"authorized_to_work": True, "requires_sponsorship": False, "us_citizen": True, "us_person": None}, "")])
def test_a_profile_answered_before_shows_its_choice_or_its_own_questions(srv, job_apply_home, had, shown):
    _own_profile()
    data = _data()
    data["work_authorization"] = had
    config.profile_path().write_text(__import__("yaml").safe_dump(data), encoding="utf-8")
    before = config.profile_path().read_bytes()

    async def body(page, desk):
        await page.evaluate("openSetup(false, 'list')")
        await page.click("[data-go='4']")
        out = {"one": await page.locator("[data-sf-right]").count(),
               "picked": await page.evaluate("document.querySelector('[data-sf-right]:checked')?.value || ''"),
               "own": await page.locator("#setup-auth [data-sf-auth=authorized_to_work]").count()}
        await page.click("#setup [data-act=setup-close]")
        return out

    out = _open_by_hand(srv, body)
    assert out["picked"] == shown and bool(out["one"]) is bool(shown) and bool(out["own"]) is not bool(shown), out
    assert config.profile_path().read_bytes() == before


def test_self_identification_is_written_only_when_pressed_and_never_in_the_state(srv, fresh):
    async def body(page, desk):
        await _about(page)
        untouched = await page.locator("#setup-eeo select").count(), await page.inner_text("#setup-eeo")
        await page.click("[data-act=setup-eeo-none]")
        await _next(page)
        state = await page.evaluate("async () => JSON.stringify(await api('/api/state'))")
        return untouched, state

    (selects, words), state = _on_page(srv, body)
    assert selects == 0 and "Answering is optional" in words
    eeo = _data()["eeo"]
    assert set(eeo.values()) == {"Decline to self-identify"} and len(eeo) == 6, eeo
    assert "Decline to self-identify" not in state


def test_nothing_about_self_identification_is_written_without_a_press(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.click("[data-act=setup-eeo-choose]")
        chosen = await page.locator("#setup-eeo select").evaluate_all("els => els.map(e => e.value)")
        await _next(page)
        return chosen

    assert _on_page(srv, body) == [""] * 6
    assert set(_data()["eeo"].values()) == {None}


def test_the_street_the_licence_the_way_to_work_and_the_pay_are_saved(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Chandler, AZ")
        await _next(page)
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123"), ("line1", "12 Example Street")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-right][value=citizen]")
        await page.check("[data-sf-age][value='21']")
        more = await page.locator("#setup-more details").count()
        await _next(page)
        await page.check("[data-sf-more-yn=drivers_license][value=no]")
        await page.check("[data-sf-more-yn=transportation][value=yes]")
        await page.fill("[data-sf-more=desired_hourly]", "a lot")
        await _next(page)
        refused = await page.inner_text(".cell:has([data-sf-more=desired_hourly]) #setup-error")
        await page.fill("[data-sf-more=desired_hourly]", "18.50")
        await _next(page)
        return more, refused

    more, refused = _on_page(srv, body)
    assert more == 0 and "number" in refused, (more, refused)
    data = _data()
    assert data["personal"]["address"]["line1"] == "12 Example Street"
    assert data["personal"]["drivers_license"] is False and data["preferences"]["transportation"] is True
    assert data["preferences"]["desired_hourly"] == "18.50"


def test_office_work_has_more_details_closed_for_linkedin_and_the_yearly_pay(srv, fresh):
    async def body(page, desk):
        await _about(page)
        closed = await page.eval_on_selector("#setup-more details", "(d) => d.open")
        await page.click("#setup-more summary")
        await page.fill("[data-sf-more=linkedin_url]", "linkedin.com/in/sam-example")
        await page.fill("[data-sf-more=desired_salary]", "$45,000")
        await _next(page)
        return closed

    assert _on_page(srv, body) is False
    data = _data()
    assert data["personal"]["linkedin_url"] == "linkedin.com/in/sam-example"
    assert data["preferences"]["desired_salary"] == "$45,000"


def test_a_resume_read_while_a_box_is_typed_in_leaves_the_keyboard_there(srv, fresh, tmp_path):
    from test_resume_local import docx, lines

    resume = tmp_path / "cv.docx"
    resume.write_bytes(docx(*lines("Sam Rivera", "sam@example.com", "480-555-0123", "Chandler, AZ")))

    async def body(page, desk):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.fill("#setup-town", "Mesa, AZ")
        await _next(page)
        held = []
        await page.route("**/api/profile/resume", lambda route: held.append(route))
        await page.set_input_files("#setup-file", str(resume))
        await page.click("[data-sf=last_name]")
        await page.keyboard.type("Ri")
        for _ in range(100):
            if held:
                break
            await page.wait_for_timeout(50)
        await held[0].continue_()
        await page.wait_for_selector("#setup-filled:not([hidden])")
        await page.keyboard.type("vera")
        return await page.input_value("[data-sf=last_name]"), await page.input_value("[data-sf=first_name]")

    assert _on_page(srv, body) == ("Rivera", "Sam")


def test_changing_to_not_allowed_takes_back_what_the_first_choice_saved(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.check("[data-sf-right][value=citizen]")
        await _next(page)
        await page.click("#setup-back")
        await page.check("[data-sf-right][value=none]")
        await _next(page)

    _on_page(srv, body)
    auth = _data()["work_authorization"]
    keys = ("authorized_to_work", "requires_sponsorship", "us_citizen", "us_person", "citizenship")
    assert [auth[k] or None for k in keys] == [None] * 5 and auth["authorized_to_work"] is False, auth


def test_a_page_opened_while_the_last_save_is_on_its_way_is_not_left(srv, fresh):
    async def body(page, desk):
        held = []
        await page.route("**/api/setup/done", lambda route: held.append(route))
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.fill("#setup-town", "Mesa, AZ")
        await _next(page)
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-right][value=citizen]")
        await page.check("[data-sf-age][value='21']")
        await _to_save(page)
        for _ in range(100):
            if held:
                break
            await page.wait_for_timeout(50)
        await page.evaluate("location.hash = '#settings'")
        await held[0].continue_()
        await page.wait_for_function("!setupEnding")
        await page.wait_for_timeout(200)
        return await page.evaluate("location.hash")

    assert _on_page(srv, body).startswith("#settings")

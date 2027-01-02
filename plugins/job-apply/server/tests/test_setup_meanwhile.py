"""The setup window and the profile changed meanwhile: answers that belong together go as one, whichever side is taken;
another open desk or window is heard of; and nothing is queued before the consents. Made-up people only."""

import asyncio

import httpx
import pytest
import yaml
from test_setup_first_run import (
    _data,
    _fill_and_save,
    _next,
    _on_page,
    _open_by_hand,
    _own_profile,
    _to_about,
    _walk_to_where,
)
from test_setup_kept import RESUME, SHOWS_ERROR, _closed, _go, _heading, _picked

from conftest import browser_available, run
from job_apply import config, desk, profile_setup, search
from job_apply.desk import SETUP_FIRST, Desk

needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser")
NOBODY = {"authorized_to_work": None, "requires_sponsorship": None, "us_citizen": None, "us_person": None}
VISA = {"authorized_to_work": True, "requires_sponsorship": True, "us_citizen": False, "us_person": False}
CITIZEN = {"authorized_to_work": True, "requires_sponsorship": False, "us_citizen": True, "us_person": True,
           "citizenship": "United States"}


@pytest.fixture
def fresh(job_apply_home):
    (job_apply_home / "resume.pdf").unlink()  # (the template names its own folder's resume: none there yet)
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    return job_apply_home


@pytest.fixture
def cv(tmp_path):
    path = tmp_path / "cv.docx"
    path.write_bytes(RESUME)
    return str(path)


def _write(change):
    """The profile changed somewhere else."""
    data = _data()
    change(data)
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")


def _right(**answers):
    def change(data):
        had = data.setdefault("work_authorization", {})
        for k in (*NOBODY, "citizenship"):
            had.pop(k, None)
        had.update({k: v for k, v in answers.items() if v is not None})
    return change


def _saved_right():
    had = _data()["work_authorization"]
    return {k: had[k] for k in (*NOBODY, "citizenship") if had.get(k) not in (None, "")}


async def _fill_until_done(page):
    """About you filled in, and Next pressed until the last screen shows."""
    for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                       ("phone", "480-555-0123")):
        await page.fill(f"[data-sf={key}]", value)
    await page.check("[data-sf-age][value='16-17']")
    await page.check("[data-sf-right][value=citizen]")
    for _ in range(9):
        if await page.is_visible("#setup-save"):
            return
        await page.click("#setup-next")
        await page.wait_for_function("!setupBusy")


# ------------------------------------------------------------------ 1: the answers that go as one
@needs_browser
@pytest.mark.parametrize("theirs", [True, False])
@pytest.mark.parametrize("pick, mine, other", [
    ("citizen", CITIZEN, VISA),
    ("none", {"authorized_to_work": False}, CITIZEN),
    ("green", {**CITIZEN, "us_citizen": False, "citizenship": None}, CITIZEN),
])
def test_the_right_to_work_is_saved_as_one_whichever_side_is_taken(srv, job_apply_home, pick, mine, other, theirs):
    _own_profile()
    _write(_right())

    async def body(page, d):
        await _go(page, 4)
        await page.check(f"[data-sf-right][value={pick}]")
        await page.check("[data-sf-age][value='18-20']")
        _write(_right(**other))
        await _next(page)
        said = await page.inner_text("#setup-error")
        untouched = _saved_right()
        if theirs:
            await page.click("[data-act=setup-theirs]")
        await _next(page)
        await _closed(page)
        return said, untouched

    said, untouched = _open_by_hand(srv, body)
    assert "your right to work" in said and untouched == other, said
    assert _saved_right() == {k: v for k, v in (other if theirs else mine).items() if v is not None}


@needs_browser
def test_a_right_to_work_changed_only_elsewhere_is_taken_whole_beside_another_box(srv, job_apply_home):
    _own_profile()
    _write(_right(**CITIZEN))

    async def body(page, d):
        await _go(page, 4)
        await page.fill("[data-sf=phone]", "480-555-0199")
        _write(_right(**VISA))
        await _next(page)
        await _next(page)
        await _closed(page)

    _open_by_hand(srv, body)
    assert _saved_right() == VISA and _data()["personal"]["phone"] == "480-555-0199"


def test_a_right_to_work_kept_whole_leaves_none_of_the_others_answers(job_apply_home):
    _own_profile()
    _write(_right(**VISA, citizenship="Mexico"))
    profile_setup.save_form({"work_authorization": {**NOBODY, "authorized_to_work": True, "us_citizen": True,
                                                    "citizenship": None}, "right_whole": True})
    assert _saved_right() == {"authorized_to_work": True, "us_citizen": True}


@needs_browser
@pytest.mark.parametrize("theirs", [True, False])
def test_the_age_is_one_answer_with_words_of_its_own(srv, job_apply_home, theirs):
    _own_profile()  # (18 to 20)

    async def body(page, d):
        await _go(page, 4)
        await page.check("[data-sf-age][value='21']")
        _write(lambda data: data["work_authorization"].update(over_18=False, over_21=False))
        await _next(page)
        said = await page.inner_text("#setup-error")
        if theirs:
            await page.click("[data-act=setup-theirs]")
        await _next(page)
        await _closed(page)
        return said

    said = _open_by_hand(srv, body)
    assert "your age (now 16 or 17)" in said and "right to work" not in said, said
    had = _data()["work_authorization"]
    assert (had["over_18"], had["over_21"]) == ((False, False) if theirs else (True, True))


@needs_browser
@pytest.mark.parametrize("theirs", [True, False])
@pytest.mark.parametrize("box, typed", [("line1", "9 Sample Road"), ("town", "Reno, NV")])
def test_the_address_is_saved_as_one_whichever_side_is_taken(srv, job_apply_home, box, typed, theirs):
    _own_profile()

    async def body(page, d):
        await _go(page, 4)
        await page.fill("[data-step='4'] [data-sw=town]" if box == "town" else "[data-sf=line1]", typed)
        _write(lambda data: data["personal"]["address"].update(line1="120 Example Street", city="Mesa", state="AZ",
                                                               postal_code="85201"))
        await _next(page)
        said = await page.inner_text("#setup-error")
        if theirs:
            await page.click("[data-act=setup-theirs]")
        await _next(page)
        await _closed(page)
        return said

    said = _open_by_hand(srv, body)
    assert "your address (now 120 Example Street, Mesa, AZ, 85201)" in said, said
    had = _data()["personal"]["address"]
    mine = ("9 Sample Road", "Henderson", "NV", "89002") if box == "line1" else ("", "Reno", "NV", "89002")
    assert (had.get("line1") or "", had["city"], had["state"], str(had["postal_code"])) == (
        ("120 Example Street", "Mesa", "AZ", "85201") if theirs else mine)


@needs_browser
def test_an_address_kept_from_where_is_saved_there_whole(srv, job_apply_home):
    _own_profile()

    async def body(page, d):
        await _go(page, 3)
        await page.fill("#setup-town", "Reno, NV")
        _write(lambda data: data["personal"]["address"].update(line1="120 Example Street", city="Mesa", state="AZ",
                                                               postal_code="85201"))
        await _next(page)
        await _next(page)
        await _closed(page)

    _open_by_hand(srv, body)
    had = _data()["personal"]["address"]
    assert (had.get("line1") or "", had["city"], str(had["postal_code"])) == ("", "Reno", "89002")


# ------------------------------------------------------------------ 2, 4: the places
@needs_browser
def test_no_place_is_added_to_a_finished_profile_that_has_none(srv, job_apply_home):
    _own_profile(locations=[])

    async def body(page, d):
        await _go(page, 4)
        await page.fill("[data-sf=phone]", "480-555-0199")
        await _next(page)
        await _closed(page)
        return d.searched

    assert _open_by_hand(srv, body) == 0
    assert _data()["personal"]["phone"] == "480-555-0199" and not _data()["preferences"]["locations"]


@needs_browser
def test_a_town_kept_over_another_first_run_windows_takes_the_place_with_it(srv, fresh):
    async def body(page, d):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.fill("#setup-town", "Las Vegas, NV")
        _write(lambda data: data["personal"]["address"].update(city="Chandler", state="AZ"))
        search.set_search_area(places=["Chandler, AZ"])
        for _ in range(3):
            if await _heading(page) != "Where do you want to work?":
                break
            await _next(page)

    _on_page(srv, body)
    assert _data()["personal"]["address"]["city"] == "Las Vegas"
    assert _data()["preferences"]["locations"] == ["Las Vegas, NV"]


# ------------------------------------------------------------------ 3: another open desk
@needs_browser
def test_setup_finished_on_another_desk_is_asked_for_no_more(srv, job_apply_home):
    _own_profile()

    async def body(page, d):
        d.setup_left = [7]
        d._save_settings()
        await page.evaluate("refresh()")
        before = await page.inner_text("#next-act button")
        other = Desk(srv)
        other.setup_left = []
        other._save_settings()
        # (Apply on the page as it still is: it asks afresh)
        await page.evaluate("askPreflight = async () => 'later'; applyTicked([], false).catch(() => {})")
        await page.wait_for_function("!state.profile.setup_left.length")
        return before, await page.evaluate("document.querySelector('#setup').open"), d.setup_left

    assert _open_by_hand(srv, body) == ("Finish setting up", False, [])


# ------------------------------------------------------------------ 5, 6, 7, 8
@needs_browser
def test_a_switch_the_person_has_not_touched_follows_the_profile(srv, job_apply_home):
    _own_profile()

    async def body(page, d):
        await _go(page, 7)
        await page.click("#setup-rest-said")
        await page.uncheck("[data-sw-switch=indeed_search]")
        config.set_setting("quiet_browser", False)
        await page.wait_for_function("!document.querySelector('[data-sw-switch=quiet_browser]').checked")
        mine = await page.is_checked("[data-sw-switch=indeed_search]")
        await _next(page)
        await _next(page)
        await _closed(page)
        return mine

    assert _open_by_hand(srv, body) is False
    assert _data()["settings"]["quiet_browser"] is False and _data()["settings"]["indeed_search"] is False


@needs_browser
def test_the_next_screens_are_promised_on_the_first_alone(srv, fresh, cv):
    async def body(page, d):
        await _picked(page, "#setup-file-first", cv)
        first = await page.inner_text("#setup-first-now")
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await _next(page)
        return first, await page.inner_text("#setup-resume-now")

    first, about = _on_page(srv, body)
    assert "next screens" in first and "Your resume:" in about and "next screens" not in about


@needs_browser
def test_lists_the_desk_ticked_itself_give_way_without_a_question(srv, fresh):
    async def body(page, d):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.fill("#setup-town", "Chandler, AZ")
        search.set_search_area(lists=["las-vegas"])
        await _next(page)
        return await _heading(page), await page.inner_text("#setup-error")

    assert _on_page(srv, body) == ("About you", "")
    assert search.search_area()["lists"] == ["las-vegas"]


@needs_browser
def test_one_change_elsewhere_asks_for_one_more_press(srv, job_apply_home):
    """Typed on two screens, and both changed elsewhere at once: said together, and the next press goes through."""
    _own_profile()

    async def body(page, d):
        await page.evaluate("openSetup()")
        await page.evaluate("setupStep = 4; renderSetup()")
        await page.fill("[data-sf=phone]", "480-555-0199")
        await page.evaluate("setupStep = 2; renderSetup()")
        await page.fill("#setup-title-new", "Night Auditor")
        search.set_search_area(titles=["Payroll Clerk"])
        _write(lambda data: data["personal"].update(phone="480-555-0177"))
        asked = []
        for _ in range(4):
            await _next(page)
            if await page.evaluate(SHOWS_ERROR):
                asked.append(await page.inner_text("#setup-error"))
            if await _heading(page) not in ("What kind of work are you looking for?", "Where do you want to work?",
                                            "About you"):
                break
        return asked

    asked = _open_by_hand(srv, body)
    assert len(asked) == 1 and "your job titles" in asked[0] and "your phone number" in asked[0], asked
    assert _data()["personal"]["phone"] == "480-555-0199" and "Night Auditor" in _data()["preferences"]["titles"]


# ------------------------------------------------------------------ 10: queuing
def _apply(d):
    async def go():
        await d.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(base_url=d.url.split("/?")[0]) as c:
                out = await c.post("/api/apply", headers={"X-Desk-Token": d.token},
                                   json={"urls": ["https://example.com/1"]})
                return out.status_code, out.json()
        finally:
            await d.stop()
    return run(go())


def test_nothing_is_queued_while_the_settings_have_not_been_read(srv, job_apply_home, monkeypatch):
    _own_profile()
    (config.home() / "desk.json").write_text('{"setup_left": [7]}', encoding="utf-8")
    real = desk._settings_there

    def locked():
        raise PermissionError("in use")

    monkeypatch.setattr(desk, "_settings_there", locked)
    d = Desk(srv)
    d.applier.start = lambda: None
    with pytest.raises(ValueError, match="can't read its settings"):
        d.apply(["https://example.com/1"], [], submit=False)
    status, said = _apply(d)
    assert status == 503 and "can't read its settings" in said["error"] and not d.applier.runs
    monkeypatch.setattr(desk, "_settings_there", real)
    with pytest.raises(ValueError, match="Finish setting up first"):
        d.apply(["https://example.com/1"], [], submit=False)


def test_a_first_run_that_saved_nothing_is_held_as_one_with_the_mark(srv, fresh):
    d = Desk(srv)
    d.applier.start = lambda: None
    assert _apply(d) == (409, {"error": SETUP_FIRST, "setup": True}) and not d.applier.runs


@needs_browser
def test_the_window_opened_again_right_after_done_goes_by_the_finished_setup(srv, fresh):
    """CI, Dec 31: opened while Done was still being saved, it showed the last screens of the setup just finished."""
    async def body(page, desk):
        async def slow(route):
            await asyncio.sleep(1 if "done" in (route.request.post_data or "") else 0)
            await route.continue_()

        await _to_about(page, "hourly")
        await page.route("**/api/setup/left", slow)
        await _fill_and_save(page, "16-17")
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        return await page.evaluate("[setupStep, setupWork.first, setupWork.left]")

    assert _on_page(srv, body) == [2, False, []]


@needs_browser
def test_a_state_asked_before_done_is_never_the_one_the_window_opens_by(srv, fresh):
    """CI, Dec 31: the page's look asked while the last screens showed answered after Done, and was taken for the look
    after it: the finished setup came up again, on its last screen."""
    async def body(page, desk):
        held, let_go = asyncio.Event(), asyncio.Event()

        async def late(route):
            if held.is_set():
                await route.continue_()
                return
            answer = await route.fetch()  # (as the desk has it before Done)
            held.set()
            await let_go.wait()
            await route.fulfill(response=answer)

        await _to_about(page, "hourly")
        await _fill_until_done(page)
        await page.wait_for_function("!loading")
        await page.route("**/api/state?*", late)
        await page.evaluate("void refresh()")
        await held.wait()
        await page.click("#setup-save")
        await page.wait_for_function("!document.querySelector('#setup').open")
        await page.wait_for_timeout(500)  # (Done's own save, answered)
        let_go.set()
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        return await page.evaluate("[setupStep, setupWork.first, setupWork.left]")

    assert _on_page(srv, body) == [2, False, []]

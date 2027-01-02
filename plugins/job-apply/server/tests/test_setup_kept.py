"""The setup window keeps what a person typed, picked or was asked: nothing goes without a word, the places follow the
town, and nothing is applied to before the consents were passed. Made-up people only."""

import json
import re

import pytest
import yaml
from test_resume_local import docx, lines
from test_setup_first_run import _data, _next, _on_page, _open_by_hand, _own_profile, _walk_to_where

from conftest import browser_available
from job_apply import autofill, config, profile_setup, search
from job_apply.desk import SETUP_FIRST, SETUP_SCREENS, Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser")

WHO = {"first_name": "Sam", "last_name": "Rivera", "email": "sam@example.com", "phone": "480-555-0123"}
RESUME = docx(*lines("Sam Rivera", "12 Example Street, Mesa, AZ 85201", "sam@example.com | 480-555-0123", "",
                     "Experience", "Cashier", "Example Mart, Mesa, AZ", "March 2021 - Present", "Rang up sales.", "",
                     "Education", "Example High School", "High School Diploma", "2020"))
STAYS = "(document.getElementById('ID') || {textContent: ''}).textContent"
SHOWS_ERROR = "!document.querySelector('#setup-error').hidden"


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


async def _who(page, **more):
    for key, value in {**WHO, **more}.items():
        await page.fill(f"[data-sf={key}]", value)
    await page.check("[data-sf-right][value=citizen]")
    await page.check("[data-sf-age][value='21']")


async def _about(page, path="office", town="Chandler, AZ", fill=True):
    await _walk_to_where(page, path, kinds=["store"] if path == "hourly" else (),
                         ideas=() if path == "hourly" else ["HR Generalist"])
    await page.fill("#setup-town", town)
    await _next(page)
    if fill:
        await _who(page)


async def _go(page, screen, how="list"):
    await page.evaluate(f"openSetup(false, '{how}')")
    if how == "list":
        await page.click(f"[data-go='{screen}']")


async def _closed(page):
    await page.wait_for_function("!document.querySelector('#setup').open && !setupEnding")


async def _heading(page):
    return await page.inner_text("#setup-h")


async def _hold(page, path):
    """The next request to `path`, held until its `continue_`."""
    held = []

    async def take(route):
        if held:
            await route.continue_()
        else:
            held.append(route)

    await page.route(f"**{path}", take)

    async def got():
        for _ in range(200):
            if held:
                return held[0]
            await page.wait_for_timeout(25)
        raise AssertionError(f"{path} was never asked")

    return got


async def _picked(page, box, file):
    from playwright.async_api import TimeoutError as PlaywrightTimeout
    await page.set_input_files(box, file)
    try:
        await page.wait_for_function("!setupWork.reading && setupWork.marks.size")
    except PlaywrightTimeout:
        # (what the window shows by then: Windows' checks stopped here with nothing said)
        raise AssertionError(await page.evaluate("""[setupWork.reading, setupWork.begun, setupWork.saved,
            setupWork.resumeSaid, setupWork.resumeNext,
            document.querySelector('#setup-error').textContent, document.hidden]""")) from None


def _change(**personal):
    """The profile changed somewhere else: by Claude, or by hand."""
    data = _data()
    data["personal"].update(personal)
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")


def _saved_left():
    return json.loads((config.home() / "desk.json").read_text(encoding="utf-8")).get("setup_left")


# ------------------------------------------------------------------ 1
@pytest.mark.parametrize("about", [False, True])
def test_a_file_chooser_closed_with_nothing_picked_leaves_the_window_open(srv, fresh, about):
    async def body(page, desk):
        if about:
            await _about(page, fill=False)
        cdp = await page.context.new_cdp_session(page)
        await cdp.send("Page.setInterceptFileChooserDialog", {"enabled": True, "cancel": True})
        await page.click("#setup-file" if about else "#setup-file-first")
        await page.wait_for_timeout(500)
        return await page.evaluate("document.querySelector('#setup').open")

    assert _on_page(srv, body) is True


# ------------------------------------------------------------------ 2
def test_a_place_that_was_the_town_follows_it_and_is_searched(srv, job_apply_home):
    _own_profile(locations=["Henderson, NV", "Reno, NV"])

    async def body(page, desk):
        await _go(page, 3)
        await page.fill("#setup-town", "Tucson, AZ")
        stays = await page.evaluate(STAYS.replace("ID", "setup-stays"))
        await _next(page)
        await _closed(page)
        return stays, desk.searched

    stays, searched = _open_by_hand(srv, body)
    assert _data()["preferences"]["locations"] == ["Tucson, AZ", "Reno, NV"]
    assert stays.startswith("Find jobs still looks in Reno, NV.") and searched == 1


@pytest.mark.parametrize("screen", [3, 4])
def test_places_of_the_persons_own_stay_with_a_word_and_no_search(srv, job_apply_home, screen):
    _own_profile()  # (Henderson, looking in Las Vegas)

    async def body(page, desk):
        await _go(page, screen)
        await page.fill(f"[data-step='{screen}'] [data-sw=town]", "Tucson, AZ")
        said = await page.evaluate(STAYS.replace("ID", "setup-stays" if screen == 3 else "setup-stays-about"))
        await _next(page)
        await _closed(page)
        return said, desk.searched

    said, searched = _open_by_hand(srv, body)
    assert _data()["personal"]["address"]["city"] == "Tucson"
    assert _data()["preferences"]["locations"] == ["Las Vegas, NV"]
    assert "still looks in Las Vegas, NV" in said and searched == 0


@pytest.mark.parametrize("reopened", [False, True])
def test_a_first_runs_town_changed_later_changes_where_it_looks(srv, fresh, reopened):
    async def body(page, desk):
        await _about(page, fill=not reopened)
        if reopened:  # (closed after Where, and opened again: the town changed there)
            await page.click("[data-act=setup-close]")
            await _closed(page)
            await page.evaluate("openSetup()")
            await page.click("#setup-back")
            await page.fill("#setup-town", "Las Vegas, NV")
        else:
            await page.fill("[data-step='4'] [data-sw=town]", "Las Vegas, NV")
        await _next(page)
        return desk.searched

    assert _on_page(srv, body) == 2
    assert _data()["preferences"]["locations"] == ["Las Vegas, NV"]


# ------------------------------------------------------------------ 3, 9, 10, 20
def test_an_error_of_no_box_is_in_sight_above_the_buttons(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await page.check("[data-sw-path=hourly]")
        await _next(page)
        return await page.evaluate("""() => { const r = document.querySelector('#setup-error').getBoundingClientRect(),
            b = document.querySelector('#setup-next').getBoundingClientRect();
            return [r.height > 0, r.top >= 0, r.bottom <= b.top + 1, b.bottom <= innerHeight]; }""")

    assert _on_page(srv, body, height=700) == [True] * 4


def test_the_fix_window_goes_to_what_is_missing_and_an_error_there_is_in_sight(srv, job_apply_home):
    _own_profile()
    data = _data()
    data["documents"] = {"resume": ""}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")

    async def body(page, desk):
        await page.click("#next-act button")
        await page.wait_for_selector("#setup[open]")
        first = await page.evaluate("document.activeElement.id")
        await page.focus("#setup-next")
        await _next(page)
        await page.wait_for_function(SHOWS_ERROR)
        seen = await page.evaluate("""() => { const r = document.querySelector('#setup-error').getBoundingClientRect(),
            bar = document.querySelector('#setup-actions').getBoundingClientRect();
            return r.height > 0 && r.top >= 0 && r.bottom <= bar.top + 1; }""")
        return first, await page.inner_text("#setup-error"), seen, await page.evaluate("document.activeElement.id")

    first, said, seen, then = _open_by_hand(srv, body)
    assert first == "setup-file" == then and said == "Saved. Your profile needs your resume file." and seen


def test_an_error_stands_under_its_question_and_is_no_part_of_a_boxs_name(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.check("[data-sf-right][value=visa]")
        await _next(page)
        choices = await page.inner_text("fieldset:has([data-sf-auth=requires_sponsorship])")
        await page.check("[data-sf-auth=requires_sponsorship][value=no]")
        top = "els => els.map((e) => Math.round(e.getBoundingClientRect().top))"
        rows = await page.locator("[data-sf=email], [data-sf=phone]").evaluate_all(top)
        await page.fill("[data-sf=email]", "sam at example.com")
        await page.focus("#setup-next")
        await _next(page)
        name = await page.locator("[data-sf=email]").evaluate("e => e.labels[0].textContent")
        after = await page.locator("[data-sf=email], [data-sf=phone]").evaluate_all(top)
        return {"choices": choices, "name": name, "level": (rows[0] == rows[1], after[0] == after[1]),
                "tied": await page.get_attribute("[data-sf=email]", "aria-describedby"),
                "role": await page.get_attribute("#setup-error", "role"),
                "focus": await page.evaluate("document.activeElement.dataset.sf")}

    out = _on_page(srv, body)
    assert out["choices"].index("No") < out["choices"].index("Answer whether"), out
    assert out["name"] == "Email" and out["tied"] == "setup-error" and out["focus"] == "email", out
    assert out["role"] is None and out["level"][0] == out["level"][1], out  # (said with the box, not a second time)


def test_an_error_inside_closed_more_details_opens_them(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.click("#setup-more summary")
        await page.fill("[data-sf-more=desired_salary]", "lots")
        await page.click("#setup-more summary")
        await _next(page)
        return await page.is_visible("#setup-error"), await page.evaluate("document.activeElement.dataset.sfMore")

    assert _on_page(srv, body) == (True, "desired_salary")


# ------------------------------------------------------------------ 4
def test_a_resume_picked_before_the_window_closed_is_read_again(srv, fresh, cv):
    async def body(page, desk):
        await _picked(page, "#setup-file-first", cv)
        await page.keyboard.press("Escape")
        await _closed(page)
        await page.evaluate("openSetup()")
        await page.wait_for_function("setupWork.marks.has('first_name')")
        return await page.evaluate("[setupForm.personal.first_name, setupForm.jobs.length, setupWork.town]")

    assert _on_page(srv, body) == ["Sam", 1, "Mesa, AZ"]


def test_rows_the_resume_filled_are_asked_about_before_they_go(srv, job_apply_home, cv):
    _own_profile()

    async def body(page, desk):
        await _go(page, 4, "walk")
        await _next(page)
        await _next(page)
        await _picked(page, "#setup-file", cv)
        await page.click("[data-act=setup-close]")
        asked = await page.inner_text("#setup-asks")
        await page.click("[data-act=setup-leave]")
        await _closed(page)
        return asked, await page.inner_text("#toast")

    asked, toast = _open_by_hand(srv, body)
    assert "What your resume filled in" in asked and "jobs and schools" in asked, asked
    assert toast == "What you saved is kept."  # (the resume itself)


def test_from_the_short_list_what_the_resume_filled_is_shown_and_saved(srv, job_apply_home, cv):
    _own_profile()

    async def body(page, desk):
        await _go(page, 4)
        await _picked(page, "#setup-file", cv)
        await _next(page)
        heading = await _heading(page)
        await page.check("[data-k=finished][value=yes]")
        await _next(page)
        await _closed(page)
        return heading

    assert _open_by_hand(srv, body) == "Your jobs and schools"
    assert _data()["work_history"][0]["company"] == "Example Mart"
    assert _data()["education_history"][0]["school"] == "Example High School"


def test_a_resume_on_file_can_be_read_again_without_picking_it(srv, job_apply_home):
    _own_profile()
    path = config.home() / "resume.docx"
    path.write_bytes(RESUME)
    data = _data()
    data["documents"]["resume"] = str(path)
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")

    async def body(page, desk):
        await _go(page, 4)
        await page.click("[data-act=setup-read-again]")
        await page.wait_for_function("setupWork.marks.size")
        return await page.evaluate("setupForm.jobs[0].company")

    assert _open_by_hand(srv, body) == "Example Mart"


# ------------------------------------------------------------------ 5: the first setup not finished
def test_a_first_setup_left_early_is_asked_for_on_home_and_before_apply(srv, fresh):
    async def body(page, desk):
        out = {"before": desk.setup_left}
        await _about(page, "hourly")
        await _next(page)
        await page.click("[data-act=setup-close]")
        await _closed(page)
        out["left"] = _saved_left()
        desk.search.update(status="done", at=1.0)  # (the search begun as Where was passed)
        await page.reload()
        await page.wait_for_function("state && document.querySelector('#next-said').textContent")
        out["open"] = await page.evaluate("document.querySelector('#setup').open")
        out["said"] = await page.inner_text("#next-said"), await page.inner_text("#next-act button")
        out["refused"] = await page.evaluate(
            "api('/api/apply', {urls: ['https://example.com/1']}).catch((e) => [e.status, e.message])")
        out["pressed"] = await page.evaluate("applyTicked(['https://example.com/1'], false)"
                                             ".then(() => document.querySelector('#setup-h').textContent)")
        out["why"] = await page.is_visible("#setup-why")
        out["queued"] = len(desk.applier.runs)
        await page.click("[data-act=setup-close]")
        await _closed(page)
        await page.click("#next-act button")
        await page.wait_for_selector("#setup[open]")
        out["goes on"] = await _heading(page)
        for _ in range(4):
            if await page.is_visible("#setup-save"):
                break
            await _next(page)
        await page.click("#setup-save")
        await _closed(page)
        out["after"] = _saved_left(), desk.setup_due(), desk.searched
        return out

    out = _on_page(srv, body)
    assert out["before"] == [] and out["left"] == [5, 6, 7] and out["open"] is False, out
    assert out["said"] == ("Finish setting up, so the desk can apply for you.", "Finish setting up"), out
    assert out["refused"] == [409, SETUP_FIRST] and out["queued"] == 0, out
    assert out["pressed"] == "What the desk may do for you" and out["why"], out
    assert out["goes on"] == "A few quick questions" and out["after"] == ([], False, 1), out


def test_the_consents_passed_from_apply_free_it_and_the_screens_before_them_still_come(srv, fresh):
    async def body(page, desk):
        await _about(page, "hourly")
        await _next(page)
        await page.click("[data-act=setup-close]")
        await _closed(page)
        await page.evaluate("applyTicked(['https://example.com/1'], false)")
        held = desk.setup_due()
        await page.click("#setup-save")
        await _closed(page)
        said = await page.inner_text("#toast"), await page.inner_text("#next-act button")
        return held, desk.setup_due(), said, desk.setup_left

    held, after, said, left = _on_page(srv, body)
    assert held and not after and left == [5, 6]
    assert said == ("Saved. Press Apply again to go on.", "Finish setting up")


@pytest.mark.parametrize("saved", ["{}", '{"setup_left": "all"}', '{"setup_left": [0, 99, "7"]}', "{not json"])
def test_no_mark_or_a_damaged_file_asks_nobody(srv, job_apply_home, saved):
    _own_profile()
    (config.home() / "desk.json").write_text(saved, encoding="utf-8")
    desk = Desk(srv)
    assert desk.setup_left == [] and not desk.setup_due()
    assert desk.apply(["https://example.com/1"], [], submit=False)[0]


def test_autopilot_and_whoever_else_queues_wait_for_the_consents(srv, job_apply_home):
    _own_profile()
    (config.home() / "desk.json").write_text('{"setup_left": [6, 7], "autopilot": true}', encoding="utf-8")
    desk = Desk(srv)
    assert desk.setup_left == [6, 7] and desk.autopilot.on
    assert desk.autopilot.why()[0] == "setup"
    for by in ("person", "autopilot"):
        with pytest.raises(ValueError, match="Finish setting up first"):
            desk.apply(["https://example.com/1"], [], submit=False, by=by)
    # (finished on another open desk: this one hears of it)
    other = Desk(srv)
    other.setup_left = []
    other._save_settings()
    assert desk.refresh_settings() and not desk.setup_due()
    assert desk.autopilot.why()[0] != "setup"


def test_only_a_first_run_is_marked(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        said = await page.evaluate("api('/api/setup/left', {})")
        return said, desk.setup_left

    assert _open_by_hand(srv, body) == ({"setup_left": []}, [])
    assert list(SETUP_SCREENS) == [2, 3, 4, 5, 6, 7]


# ------------------------------------------------------------------ 6, 7, 8: nothing typed goes without a word
def test_what_was_typed_on_a_screen_gone_back_from_is_asked_about_by_name(srv, fresh):
    async def body(page, desk):
        await _about(page, fill=False)
        await page.fill("[data-sf=first_name]", "Sam")
        await page.click("#setup-back")
        await page.click("[data-act=setup-close]")
        asked = await page.inner_text("#setup-asks-said")
        await page.click("[data-act=setup-keep]")
        return asked, await _heading(page), await page.input_value("[data-sf=first_name]")

    assert _on_page(srv, body) == ("What you typed on About you isn't saved.", "About you", "Sam")


def test_back_to_the_short_list_asks_and_what_is_dropped_is_never_saved(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await _go(page, 4)
        await page.fill("[data-sf=phone]", "480-555-0199")
        await page.click("#setup-back")
        asked = await page.inner_text("#setup-asks")
        await page.click("[data-act=setup-leave]")
        await page.wait_for_selector("[data-go='4']")
        await page.click("[data-go='4']")
        shown = await page.input_value("[data-sf=phone]")
        await _next(page)
        await _closed(page)
        return asked, shown

    asked, shown = _open_by_hand(srv, body)
    assert "Go back without it" in asked and shown == WHO["phone"] == _data()["personal"]["phone"]


def test_a_screen_being_saved_cannot_be_typed_in_and_a_close_waits(srv, fresh):
    async def body(page, desk):
        await _about(page)
        held = await _hold(page, "/api/profile/save")
        await page.click("#setup-next")
        route = await held()
        typed = await page.evaluate("""() => { const b = document.querySelector('[data-sf=phone]'); b.focus();
            return document.activeElement === b; }""")
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(200)
        meanwhile = await page.evaluate("[$('setup').open, $('setup-asks').hidden]")
        await route.continue_()
        await _closed(page)
        return typed, meanwhile, await page.inner_text("#toast")

    assert _on_page(srv, body) == (False, [True, True], "What you saved is kept.")
    assert _data()["personal"]["first_name"] == "Sam"


def test_a_window_forced_shut_says_what_it_lost(srv, fresh):
    async def body(page, desk):
        await _about(page)
        await page.evaluate("$('setup').close()")  # (as a second Escape does, which a page can't hold)
        await page.wait_for_function("document.querySelector('#toast').textContent")
        return await page.inner_text("#toast")

    assert _on_page(srv, body) == "What you typed on this screen wasn't saved. What you saved is kept."


def test_a_title_half_typed_is_kept_by_a_tile_and_counted_by_next(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await page.check("[data-sw-path=office]")
        await page.fill("#setup-title-new", "Dishwasher")
        await page.click("[data-setup-idea='HR Generalist']")
        kept = await page.input_value("#setup-title-new")
        await page.focus("#setup-title-new")
        await page.evaluate("setupRedraw()")  # (a reading of the resume arriving)
        still = await page.input_value("#setup-title-new"), await page.evaluate("document.activeElement.id")
        await _next(page)
        return kept, still

    assert _on_page(srv, body) == ("Dishwasher", ("Dishwasher", "setup-title-new"))
    assert _data()["preferences"]["titles"] == ["HR Generalist", "Dishwasher"]


# ------------------------------------------------------------------ 11: the keyboard stays
def test_the_keyboard_stays_where_the_person_is(srv, fresh):
    async def body(page, desk):
        at = "(() => { const a = document.activeElement; return a.id || Object.values(a.dataset)[0] || a.tagName; })()"
        out = {}
        await _next(page)
        out["screen"] = await page.evaluate(at)
        await page.focus("[data-sw-path=hourly]")
        await page.keyboard.press("Space")
        out["path"] = await page.evaluate("document.activeElement.value")
        await page.focus("[data-setup-kind=store]")
        await page.keyboard.press("Space")
        out["tile"] = await page.evaluate("document.activeElement.dataset.setupKind")
        await _next(page)
        await page.focus("[data-setup-list=las-vegas]")
        await page.keyboard.press("Space")
        out["list"] = await page.evaluate("document.activeElement.dataset.setupList")
        await page.fill("#setup-town", "Chandler, AZ")
        await page.focus("[data-setup-list=phoenix-metro]")
        await page.wait_for_function("setupWork.read && setupWork.read.ok")
        await page.wait_for_timeout(100)
        out["town's answer"] = await page.evaluate("document.activeElement.dataset.setupList")
        await _next(page)
        await _who(page)
        await page.focus("[data-sf=email]")
        await page.click("[data-act=setup-close]")
        await page.click("[data-act=setup-keep]")
        out["keep typing"] = await page.evaluate("document.activeElement.dataset.sf")
        await _next(page)
        await _next(page)
        await page.click("[data-act=setup-add-school]")
        await page.focus("[data-k=finished][value=no]")
        await page.keyboard.press("Space")
        out["finished"] = await page.evaluate("[document.activeElement.dataset.k, document.activeElement.value]")
        await page.click("[data-setup-drop=schools]")
        out["removed"] = await page.evaluate("document.activeElement.dataset.act")
        return out

    assert _on_page(srv, body) == {
        "screen": "setup-h", "path": "hourly", "tile": "store", "list": "las-vegas", "town's answer": "phoenix-metro",
        "keep typing": "email", "finished": ["finished", "no"], "removed": "setup-add-school"}


# ------------------------------------------------------------------ 12, 13, 14, 16 to 19
def test_what_the_window_says_is_so(srv, fresh):
    async def body(page, desk):
        out = {}
        await _about(page, "hourly")
        out["asked"] = await page.inner_text("#setup-eeo p")
        await page.click("[data-act=setup-eeo-none]")
        out["pressed"] = await page.inner_text("#setup-eeo .saved-as")
        await page.check("[data-sf-age][value=under16]")
        out["lines"] = await page.locator("[data-sf-right]").evaluate_all(
            "els => new Set(els.map((e) => e.getBoundingClientRect().top)).size")
        await _next(page)
        await page.check("[data-sf-more-yn=drivers_license][value=yes]")
        await _next(page)
        await page.click("#setup-back")
        out["skip"] = await page.locator("[data-sf-more-yn=drivers_license]").count()
        await page.click("#setup-back")
        out["age"] = await page.evaluate("document.querySelector('[data-sf-age]:checked').value")
        out["kept"] = await page.inner_text("#setup-eeo .saved-as")
        return out

    out = _on_page(srv, body)
    for what in ("gender", "race", "Hispanic or Latino", "veteran", "disability", "sexual orientation", "optional"):
        assert what in out["asked"], (what, out)
    assert out["pressed"].startswith("Will be saved as") and out["kept"].startswith("Saved as"), out
    assert out["skip"] == 2 and out["age"] == "under16" and out["lines"] == 4, out


def test_the_choices_fold_goes_once_one_is_chosen_and_unanswered_questions_say_so(srv, job_apply_home):
    _own_profile()
    data = _data()
    data["work_authorization"] = {"authorized_to_work": True}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")

    async def body(page, desk):
        await _go(page, 4)
        asked = await page.locator("#setup-auth legend:has(.from)").count()
        await page.check("[data-sf-auth=requires_sponsorship][value=no]")
        fewer = await page.locator("#setup-auth legend:has(.from)").count()
        await page.click("[data-act=setup-eeo-choose]")
        await page.select_option("[data-sf-eeo=gender]", "Female")
        return asked, fewer, await page.is_visible("[data-act=setup-eeo-choose]")

    assert _open_by_hand(srv, body) == (3, 2, False)


def test_a_first_run_opened_again_after_the_kind_of_work_has_its_miles_and_lists(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.click("[data-act=setup-close]")
        await _closed(page)
        await page.evaluate("openSetup()")
        return (await _heading(page), await page.input_value("#setup-miles"),
                await page.locator("[data-setup-list]:checked").count())

    assert _on_page(srv, body) == ("Where do you want to work?", "25", 2)


def test_the_desk_not_answering_about_the_town_is_said_and_asked_again(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.route("**/api/setup/town", lambda route: route.abort())
        await page.fill("#setup-town", "Chandler, AZ")
        await _next(page)
        said = await page.inner_text("#setup-error")
        await page.unroute("**/api/setup/town")
        await _next(page)
        return said, await _heading(page)

    assert _on_page(srv, body) == ("The desk didn't answer. Press Next again.", "About you")


@pytest.mark.parametrize("width", [320, 390])
def test_no_screen_scrolls_sideways_in_a_narrow_window(srv, fresh, width):
    async def body(page, desk):
        wide = "(() => { const d = document.querySelector('#setup'); return d.scrollWidth - d.clientWidth; })()"
        out = [await page.evaluate(wide)]
        await _next(page)
        await page.check("[data-sw-path=hourly]")
        await page.click("[data-setup-kind=store]")
        out.append(await page.evaluate(wide))
        await _next(page)
        out.append(await page.evaluate(wide))
        await page.fill("#setup-town", "Chandler, AZ")
        await _next(page)
        out.append(await page.evaluate(wide))
        return out

    assert _on_page(srv, body, width=width, height=700) == [0] * 4


def test_a_profile_without_a_country_is_asked_for_it(srv, job_apply_home):
    _own_profile()
    data = _data()
    data["personal"]["address"].pop("country")
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")

    async def body(page, desk):
        await page.click("#next-act button")
        await page.wait_for_selector("#setup[open]")
        at = await page.evaluate("document.activeElement.dataset.sf")
        await page.fill("[data-sf=country]", "United States")
        await _next(page)
        await _closed(page)
        return at

    assert _open_by_hand(srv, body) == "country"
    assert _data()["personal"]["address"]["country"] == "United States"


def test_a_screen_reader_hears_the_search_start_and_end_and_not_each_count(srv, fresh):
    async def body(page, desk):
        await _about(page, fill=False)
        out = []
        for n in (1, 2):
            desk.search.update(status="running")
            desk.listings = [{"url": f"https://example.com/{i}", "title": "HR Generalist", "company": "Example Co",
                              "location": "Chandler, AZ", "fit": {"score": 50, "concerns": [], "reasons": []}}
                             for i in range(n)]
            await page.wait_for_function(f"document.querySelector('#setup-looking').textContent.includes('{n} found')")
            out.append(await page.inner_text("#setup-looking-said"))
        return out, await page.get_attribute("#setup-looking", "role")

    assert _on_page(srv, body) == (["Looking for jobs while you finish."] * 2, None)


# ------------------------------------------------------------------ the consents' words
SAID = {  # (in view) and FOLDED (under What this means): every thing agreed to is in view
    "accept_cookies": ("declines cookie banners", "can't be declined waits for you", "unless you tick this"),
    "manage_accounts": ("makes a strong password for each job system on this computer", "in your name",
                        "each site's terms", "considered for other open positions",
                        "where the site requires it, and nothing else", "save its password in Settings first",
                        "or the desk resets it by email"),
    "accept_notices": ("in your name", "AI screening notice", "privacy notice", "terms of use", "true and complete",
                       "background check that comes with applying"),
}
FOLDED = {
    "accept_cookies": ("no way to decline",),
    "manage_accounts": ("Never job alerts or a newsletter", "only for a job system that has none",
                        "Forgot password email", "Security questions", "picture codes", "left to you",
                        "Off: you finish Create Account"),
    "accept_notices": ("from your profile or from you", "job's log",
                       "Never a newsletter, job alerts, a talent community, texts or calls, a legal waiver",
                       "terms of your employment", "Off: it stops at each one for you"),
}


def test_each_consent_says_all_it_agrees_to_in_view_and_the_rest_under_what_this_means(srv, fresh):
    async def body(page, desk):
        await page.evaluate("setupStep = 7; renderSetup()")
        shown = {k: await page.inner_text(f"#setup-says-{k}") for k in SAID}
        folded = {k: await page.locator(f".consent:has([data-sf-consent={k}]) details p").text_content() for k in SAID}
        open_ = await page.locator(".consent:has([data-sf-consent]) details[open]").count()
        settings = {k: await page.evaluate(f"document.getElementById('{i}').textContent")
                    for k, i in (("manage_accounts", "set-accounts-said"), ("accept_notices", "set-notices-said"))}
        return shown, folded, settings, open_

    shown, folded, settings, open_ = _on_page(srv, body)
    for key, words in SAID.items():
        assert all(w in shown[key] for w in words), (key, shown[key])
        assert all(w in folded[key] for w in FOLDED[key]), (key, folded[key])
        assert len(re.findall(r"\.(?: |$)", shown[key])) <= 2, (key, shown[key])  # (one or two sentences)
    assert open_ == 0
    for word in ("site's terms", "other open positions",
                 "where the site requires it, and nothing else", "Never job alerts or a newsletter",
                 "Security questions"):
        assert word in settings["manage_accounts"], word
    for word in ("AI screening", "true and complete", "background check", "legal waiver", "terms of your employment"):
        assert word in settings["accept_notices"], word


# ------------------------------------------------------------------ the address as one; changes made elsewhere
def test_the_resumes_street_never_goes_beside_another_town(srv, fresh, cv):
    async def body(page, desk):
        await _about(page, town="Phoenix, AZ", fill=False)
        await _picked(page, "#setup-file", cv)
        return await page.evaluate("(({line1, postal_code, email}) => [line1, postal_code, email])(setupForm.personal)")

    assert _on_page(srv, body) == ["", "", "sam@example.com"]


@pytest.mark.parametrize("screen", [3, 4])
def test_a_town_changed_after_the_resume_filled_the_address_takes_its_street_out(srv, fresh, cv, screen):
    async def body(page, desk):
        await _picked(page, "#setup-file-first", cv)
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        if screen == 4:
            await _next(page)
            before = await page.input_value("[data-sf=line1]")
        else:
            before = await page.evaluate("setupForm.personal.line1")
        await page.fill(f"[data-step='{screen}'] [data-sw=town]", "Tucson, AZ")
        if screen == 4:
            await page.check("[data-sf-right][value=citizen]")
            await page.check("[data-sf-age][value='21']")
        await _next(page)
        return before, await page.evaluate("[setupForm.personal.line1, setupForm.personal.postal_code]")

    assert _on_page(srv, body) == ("12 Example Street", ["", ""])
    assert not _data()["personal"]["address"].get("line1")


def test_a_box_changed_here_and_elsewhere_is_said_before_it_is_saved_over(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await page.evaluate("openSetup()")
        await page.evaluate("setupStep = 4; renderSetup()")
        await page.fill("[data-sf=phone]", "480-555-0199")
        await page.click("#setup-back")
        _change(phone="480-555-0177", last_name="Rivers")
        await page.check("[data-setup-list=phoenix-metro]")
        await _next(page)  # (Where is saved, and the profile read again)
        await _next(page)
        out = await _heading(page), await page.inner_text("#setup-error"), _data()["personal"]["phone"]
        await _next(page)
        return out

    heading, said, kept = _open_by_hand(srv, body)
    assert heading == "About you" and "your phone number (now 480-555-0177)" in said and kept == "480-555-0177", said
    assert "Next again to keep what is here, or Use the other." in said
    assert _data()["personal"]["phone"] == "480-555-0199" and _data()["personal"]["last_name"] == "Rivers"


def test_jobs_changed_elsewhere_are_said_and_their_other_words_stay_with_their_own_job(srv, job_apply_home):
    _own_profile()
    data = _data()
    data["work_history"] = [{"title": "Cook", "company": "Example Grill", "start": "2021-03", "end": "present",
                             "description": "Kept with Example Grill"}]
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")

    async def body(page, desk):
        await _go(page, 6)
        await page.fill("[data-sf-row=jobs][data-k=title]", "Line Cook")
        now = _data()
        now["work_history"].insert(0, {"title": "Host", "company": "Example Hall", "start": "2023-01",
                                       "end": "2023-06", "description": "Kept with Example Hall"})
        config.profile_path().write_text(yaml.safe_dump(now), encoding="utf-8")
        await _next(page)
        said = await page.inner_text("#setup-error"), len(_data()["work_history"])
        await _next(page)
        await _closed(page)
        return said

    said, still = _open_by_hand(srv, body)
    assert "your jobs" in said and still == 2, said
    kept = [(j["title"], j["description"]) for j in _data()["work_history"]]
    assert kept == [("Line Cook", "Kept with Example Grill")]


def test_a_resume_picked_as_the_profile_changed_is_refused_once_with_all_kept(srv, job_apply_home, cv):
    """The desk hands back the version the page had, where the file changed meanwhile: the next save is refused, the
    form read again, and the second press goes through with what was typed."""
    _own_profile()

    async def body(page, desk):
        await _go(page, 4)
        await page.fill("[data-sf=first_name]", "Samantha")
        _change(last_name="Rivers")
        await _picked(page, "#setup-file", cv)
        await _next(page)
        said = await page.inner_text("#setup-error")
        await _next(page)
        return said, await _heading(page)

    said, heading = _open_by_hand(srv, body)
    assert "changed meanwhile" in said and "Press the button again" in said, said
    assert heading == "Your jobs and schools"  # (the resume's rows, to check)
    assert (_data()["personal"]["first_name"], _data()["personal"]["last_name"]) == ("Samantha", "Rivers")


def test_a_stale_form_made_current_by_another_screens_save_still_says_what_changed(srv, job_apply_home, cv):
    """Where's lists are saved with no version, and the form read again after takes the new one: what was changed here
    and elsewhere is still said before About you saves over it."""
    _own_profile()

    async def body(page, desk):
        await page.evaluate("openSetup()")
        await page.evaluate("setupStep = 4; renderSetup()")
        await page.fill("[data-sf=phone]", "480-555-0199")
        _change(phone="480-555-0177", last_name="Rivers")
        await _picked(page, "#setup-file", cv)
        stale = await page.evaluate("setupForm.version") != profile_setup.profile_version()
        await page.click("#setup-back")
        await page.check("[data-setup-list=phoenix-metro]")
        await _next(page)
        current = await page.evaluate("setupForm.version") == profile_setup.profile_version()
        await _next(page)
        return stale, current, await page.inner_text("#setup-error"), _data()["personal"]["phone"]

    stale, current, said, kept = _open_by_hand(srv, body)
    assert stale and current and "your phone number (now 480-555-0177)" in said and kept == "480-555-0177", said
    assert _data()["personal"]["last_name"] == "Rivers"


def _claudes_job():
    data = _data()
    data["work_history"] = [{"title": "Cook", "company": "Example Grill", "start": "2021-03", "end": "present",
                             "description": "Ran the line"}]
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("between", [True, False])
def test_a_job_written_elsewhere_wins_over_the_resumes(srv, fresh, cv, before, between):
    """The review's steps: a job with a description written to the profile as Claude would, before the resume is picked
    or after, and the jobs screen saved; with an earlier screen saved in between (no refusal then), or without."""
    async def body(page, desk):
        if before:
            _claudes_job()
        await _picked(page, "#setup-file-first", cv)
        if not before:
            _claudes_job()
        if between:
            await _next(page)
            await page.check("[data-sw-path=office]")
            await page.click("[data-setup-idea='HR Generalist']")
            await _next(page)
        await page.evaluate("setupStep = 6; renderSetup()")
        for _ in range(3):
            if await _heading(page) != "Your jobs and schools":
                break
            for box in await page.locator("[data-k=finished][value=yes]").all():
                await box.check()
            await _next(page)
        return await page.evaluate("setupForm.jobs.map((j) => j.title)")

    assert _on_page(srv, body) == ["Cook"]
    assert [(j["title"], j["description"]) for j in _data()["work_history"]] == [("Cook", "Ran the line")]


@pytest.mark.parametrize("theirs", [True, False])
def test_a_job_typed_here_and_one_written_elsewhere_are_the_persons_choice(srv, job_apply_home, theirs):
    _own_profile()

    async def body(page, desk):
        await _go(page, 6)
        await page.click("[data-act=setup-add-job]")
        for key, value in (("title", "Host"), ("company", "Example Hall"), ("start", "2023-01"), ("end", "present")):
            await page.fill(f"#setup-jobs [data-k={key}]", value)
        _claudes_job()
        await _next(page)
        said = await page.inner_text("#setup-error"), [j["title"] for j in _data()["work_history"]]
        if theirs:
            await page.click("[data-act=setup-theirs]")
            said = *said, await page.input_value("#setup-jobs [data-k=title]")
        await _next(page)
        await _closed(page)
        return said

    said, kept, *shown = _open_by_hand(srv, body)
    assert "your jobs (now Cook at Example Grill)" in said and kept == ["Cook"], said
    assert shown == (["Cook"] if theirs else [])
    assert [j["title"] for j in _data()["work_history"]] == (["Cook"] if theirs else ["Host"])


def test_an_address_written_elsewhere_leaves_none_of_the_resumes_beside_it(srv, fresh, cv):
    async def body(page, desk):
        await _picked(page, "#setup-file-first", cv)
        data = _data()
        data["personal"]["address"].update(city="Phoenix", state="AZ")
        data["personal"]["email"] = "samantha@example.com"
        config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")
        await page.evaluate("setupFresh()")
        return await page.evaluate("[setupWork.town, setupForm.personal.line1 || '',"
                                   " setupForm.personal.postal_code || '', setupForm.personal.email,"
                                   " setupForm.personal.first_name, setupWork.clash.length]")

    assert _on_page(srv, body) == ["Phoenix, AZ", "", "", "samantha@example.com", "Sam", 0]


@pytest.mark.parametrize("theirs", [True, False])
def test_job_titles_changed_here_and_elsewhere_are_the_persons_choice(srv, job_apply_home, theirs):
    _own_profile()

    async def body(page, desk):
        await _go(page, 2)
        await page.fill("#setup-title-new", "Night Auditor")
        search.set_search_area(titles=["Payroll Clerk"])
        await _next(page)
        said = await page.inner_text("#setup-error")
        if theirs:
            await page.click("[data-act=setup-theirs]")
        await _next(page)
        await _closed(page)
        return said

    said = _open_by_hand(srv, body)
    assert "your job titles (now Payroll Clerk)" in said, said
    titles = _data()["preferences"]["titles"]
    assert titles == ["Payroll Clerk"] if theirs else "Night Auditor" in titles and "Payroll Clerk" not in titles


def test_the_page_knows_us_citizenship_in_the_servers_words(srv, job_apply_home):
    _own_profile()
    words = ["United States", "USA", "U.S.A.", "U.S.", "US citizen", "U.S. Citizen", "American", "America",
             "the United States of America", "Citizen of the United States", "US citizenship", "Mexico",
             "South American", "Mexican American", "Australia", "", "Russia"]

    async def body(page, desk):
        return await page.evaluate("(words) => words.map(usName)", words)

    assert _open_by_hand(srv, body) == [bool(profile_setup._US.fullmatch(autofill.norm(w))) for w in words]


def test_a_setting_changed_elsewhere_is_not_turned_back_by_another_changed_here(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await _go(page, 7)
        await page.check("[data-sf-consent=accept_cookies]")
        config.set_setting("manage_accounts", False)
        await _next(page)
        await _next(page)
        await _closed(page)

    _open_by_hand(srv, body)
    assert _data()["settings"]["manage_accounts"] is False and _data()["settings"]["accept_cookies"] is True


def test_a_place_not_saved_with_its_town_is_saved_at_the_next_press(srv, job_apply_home):
    _own_profile(locations=["Henderson, NV"])

    async def body(page, desk):
        await _go(page, 3)
        await page.fill("#setup-town", "Tucson, AZ")
        failed = []

        async def once(route):
            if failed:
                await route.continue_()
            else:
                failed.append(await route.abort())

        await page.route("**/api/area", once)
        await _next(page)
        said = await page.inner_text("#setup-error")
        await _next(page)
        await _closed(page)
        return said

    assert _open_by_hand(srv, body) == "The desk didn't answer. Press Save again."
    assert search.search_area()["places"] == ["Tucson, AZ"]


def test_the_resume_named_is_read_again_only_where_it_is(srv, job_apply_home):
    _own_profile()
    (config.home() / "resume.pdf").unlink()

    async def body(page, desk):
        return await page.evaluate("api('/api/setup/resume', {form: {}}).catch((e) => e.message)")

    assert _open_by_hand(srv, body) == "Your resume's file isn't there any more. Pick it again."

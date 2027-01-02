"""The first-run setup's first four screens (desk.html's Set up window; profile_setup.py, search.py's PATH_LISTS and
PATH_GROUPS, desk.py's /api/setup/town and /api/area): a welcome, what kind of work, where, about you. Each screen is
driven as a person would, on a profile fresh from the template. Made-up people only."""

import json
import re

import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, run

from job_apply import config, places, search
from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


@pytest.fixture
def fresh(job_apply_home):
    """A profile as a first run has it: the plugin's template, and nothing of the person's in it."""
    (job_apply_home / "resume.pdf").unlink()  # (the template names its own folder's resume: none there yet)
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    return job_apply_home


def _data() -> dict:
    return yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))


def _no_search(desk) -> None:
    """Find jobs is not run for real here (no employer site is asked): it is counted."""
    desk.searched = 0

    async def fake(auto=False):
        desk.searched += 1

    desk.find_jobs = fake


def _on_page(srv, body, *, width=1280, height=900):
    """The desk's page, opened on Home; `body(page, desk)` run there, and what it returns."""
    desk = Desk(srv)
    desk.applier.start = lambda: None
    _no_search(desk)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": width, "height": height})
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#setup[open]")
                out = await body(page, desk)
                await browser.close()
                return out
        finally:
            await desk.stop()

    return run(go())


async def _next(page):
    await page.click("#setup-next")
    await page.wait_for_function("!window.setupBusy")


async def _to_save(page):
    """Presses Next until the last screen, then Save and find jobs."""
    for _ in range(9):
        if await page.is_visible("#setup-save"):
            break
        await page.click("#setup-next")
        await page.wait_for_function("!window.setupBusy")
    await page.click("#setup-save")


async def _walk_to_where(page, path="hourly", kinds=(), ideas=()):
    await _next(page)
    await page.check(f"[data-sw-path={path}]")
    for kind in kinds:
        await page.click(f"[data-setup-kind={kind}]")
    for idea in ideas:
        await page.click(f"[data-setup-idea='{idea}']")
    await _next(page)


# ------------------------------------------------------------------ screen 1: the welcome
def test_the_first_run_is_a_welcome_with_one_button_and_no_red_notice(srv, fresh):
    async def body(page, desk):
        said = await page.inner_text("#setup")
        text = await page.inner_text("body")
        red = await page.locator(".notice.bad:visible").all_inner_texts()
        return said, text, await page.inner_text("#setup-next"), red

    said, text, button, red = _on_page(srv, body)
    assert button == "I don't have one" and "Start with your resume" in said, (button, said)
    assert "Step" not in said and "API key" not in said and "resume.pdf" not in said and ".job-apply" not in said, said
    assert "Problem:" not in text and "missing" not in text and red == [], red
    assert "API key" not in text and ".job-apply" not in text and "profile.yaml" not in text, text
    assert "Getting started" not in text and "Welcome to the Job Desk" in text


def test_closing_the_welcome_leaves_a_welcome_card_not_a_checklist(srv, fresh):
    async def body(page, desk):
        await page.click("#setup [data-act=setup-close]")
        await page.wait_for_function("!document.querySelector('#setup').open")
        return await page.inner_text("body"), await page.is_visible(".welcome")

    text, welcome = _on_page(srv, body)
    assert welcome and "Problem:" not in text and "Getting started" not in text, text


# ------------------------------------------------------------------ screen 2: what kind of work
def test_the_three_choices_and_what_each_shows(srv, fresh):
    ideas = search.TITLE_IDEAS

    async def body(page, desk):
        await _next(page)
        out = {"radios": await page.locator("[data-sw-path]").evaluate_all("els => els.map(e => e.value)")}
        for path in ("hourly", "office", "technician"):
            await page.check(f"[data-sw-path={path}]")
            out[path] = {
                "kinds": await page.locator("[data-setup-kind]").evaluate_all(
                    "els => els.map(e => e.dataset.setupKind)"),
                "starters": await page.locator("[data-setup-starters]").count(),
                "ideas": await page.locator("[data-setup-idea]").evaluate_all(
                    "els => els.map(e => e.dataset.setupIdea)"),
            }
        return out

    out = _on_page(srv, body)
    assert out["radios"] == ["hourly", "office", "technician"]
    assert out["hourly"]["kinds"] == [k["id"] for k in config.job_kinds()] and out["hourly"]["starters"] == 1
    assert out["hourly"]["ideas"] == []
    assert out["office"]["ideas"] == ideas["IT"] + ideas["HR"] and out["office"]["kinds"] == []
    assert out["technician"]["ideas"] == ideas["Equipment"] and out["technician"]["starters"] == 0


def test_a_screen_without_its_choice_says_so_and_stays(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await _next(page)
        first = await page.inner_text("#setup-error")
        await page.check("[data-sw-path=hourly]")
        await _next(page)
        return first, await page.inner_text("#setup-error"), await page.inner_text("#setup-steps")

    first, second, step = _on_page(srv, body)
    assert "Pick the kind of work" in first and "Tick at least one kind" in second and step == "Step 1 of 6"


def test_kinds_ticked_become_the_profiles_kinds_and_titles(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await page.check("[data-sw-path=hourly]")
        await page.click("[data-setup-kind=store]")
        await page.click("[data-setup-kind=food]")
        await page.click("[data-setup-starters]")
        await page.fill("#setup-title-new", "Dog Walker")
        await page.press("#setup-title-new", "Enter")
        await page.wait_for_selector("#setup-own .chip")
        assert await page.get_attribute("[data-setup-kind=store]", "aria-pressed") == "true"
        assert await page.get_attribute("[data-setup-starters]", "aria-pressed") == "true"
        await _next(page)
        await page.fill("#setup-town", "Chandler, AZ")
        await _next(page)
        await page.fill("[data-sf=first_name]", "Sam")
        await page.fill("[data-sf=last_name]", "Rivera")
        await page.fill("[data-sf=email]", "sam.rivera@example.com")
        await page.fill("[data-sf=phone]", "480-555-0123")
        await page.check("[data-sf-right][value=citizen]")
        await page.check("[data-sf-age][value='18-20']")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        return desk

    _on_page(srv, body)
    prefs = _data()["preferences"]
    assert prefs["job_kinds"] == ["store", "food"]
    assert "Dog Walker" in prefs["titles"] and all(t in prefs["titles"] for t in search.STARTER_TITLES)
    area = search.search_area()
    kinds = {k["id"]: k["titles"] for k in config.job_kinds()}
    assert area["kinds"] == ["store", "food"]
    assert set(kinds["store"][:1] + kinds["food"][:1]) <= set(area["titles"] + area["kind_titles"])
    assert _data()["personal"]["address"]["city"] == "Chandler"


def test_a_title_of_ones_own_can_be_typed_and_taken_out(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await page.check("[data-sw-path=office]")
        await page.fill("#setup-title-new", "Mail Clerk")
        await page.click("[data-act=setup-title-add]")
        assert await page.locator("#setup-own .chip").count() == 1
        await page.click("[data-setup-drop-title='Mail Clerk']")
        return await page.locator("#setup-own .chip").count()

    assert _on_page(srv, body) == 0


# ------------------------------------------------------------------ screen 3: where
@pytest.mark.parametrize("path, ideas, lists, count", [
    ("hourly", [], ["hourly-chains", "phoenix-hourly-local"], None),
    ("office", ["HR Generalist"], ["phoenix-metro"], None),
    ("technician", ["Equipment Technician"], [search.BUILTIN_LIST], None),
])
def test_the_list_that_fits_the_work_is_ticked_and_its_employers_counted(srv, fresh, path, ideas, lists, count):
    sizes = {c["name"]: c["count"] for c in search.search_area()["choices"]}

    async def body(page, desk):
        await _walk_to_where(page, path, kinds=["store"] if path == "hourly" else (), ideas=ideas)
        await page.fill("#setup-town", "Chandler, AZ")
        ticked = await page.locator("[data-setup-list]:checked").evaluate_all(
            "els => els.map(e => e.dataset.setupList)")
        said = await page.inner_text("#setup-count")
        # (the person can change the ticks, and the count follows)
        await page.check("[data-setup-list=phoenix-metro]")
        return ticked, said, await page.inner_text("#setup-count")

    ticked, said, after = _on_page(srv, body)
    assert ticked == lists
    n = sum(sizes[n] for n in lists)
    assert said == f"{n} employers.", said
    both = sum(sizes[n] for n in {*lists, "phoenix-metro"})
    assert f"{both} employers" in after, after


def test_a_town_the_lists_do_not_cover_is_told_so_and_may_go_on(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Chandler, AZ")
        await page.wait_for_function("setupWork.read && setupWork.read.covered === 'Phoenix'")
        near = await page.inner_text("#setup-covered")
        await page.fill("#setup-town", "Reno, NV")
        await page.wait_for_function("document.querySelector('#setup-covered').textContent.includes('not Reno, NV')")
        far = await page.inner_text("#setup-covered")
        await _next(page)
        return near, far, await page.inner_text("#setup-steps")

    near, far, step = _on_page(srv, body)
    assert near == ""  # (covered: nothing to say)
    assert "Phoenix and Las Vegas" in far and "add employers later" in far and "What and where" not in far
    assert step == "Step 3 of 6"  # (the person went on)


def test_where_needs_a_state_and_a_list(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Chandler")
        await _next(page)
        first = await page.inner_text("#setup-error")
        await page.fill("#setup-town", "Chandler, AZ")
        await page.uncheck("[data-setup-list=hourly-chains]")
        await page.uncheck("[data-setup-list=phoenix-hourly-local]")
        await _next(page)
        return first, await page.inner_text("#setup-error")

    first, second = _on_page(srv, body)
    assert "state" in first and "list" in second


def test_places_knows_what_the_lists_cover():
    assert places.covered("Chandler", "AZ") == "Phoenix"
    assert places.covered("Henderson", "NV") == "Las Vegas"
    assert places.covered("Reno", "NV") == ""
    assert places.covered("Boise", "ID") == ""
    assert places.covered("Springfield", "") == ""


# ------------------------------------------------------------------ screen 4: about you
async def _to_about(page, path, ideas=()):
    await _walk_to_where(page, path, kinds=["store"] if path == "hourly" else (), ideas=ideas)
    await page.fill("#setup-town", "Gilbert, AZ")
    await _next(page)


def test_the_hourly_path_asks_one_question_about_the_right_to_work(srv, fresh):
    async def body(page, desk):
        await _to_about(page, "hourly")
        shown = await page.locator("[data-sf-right], [data-sf-auth]").evaluate_all("els => els.map(e => e.value)")
        text = await page.inner_text("#setup")
        await page.fill("[data-sf=first_name]", "Sam")
        await page.fill("[data-sf=last_name]", "Rivera")
        await page.fill("[data-sf=email]", "sam.rivera@example.com")
        await page.fill("[data-sf=phone]", "480-555-0123")
        await page.fill("[data-sf=postal_code]", "85225")
        await page.check("[data-sf-age][value='16-17']")
        await page.check("[data-sf-right][value=citizen]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        await open_desk(page, desk, "home")
        return shown, text, await page.inner_text("body")

    shown, text, home = _on_page(srv, body)
    assert shown == ["citizen", "green", "visa", "none"]
    for word in ("export control", "sponsorship", "H-1B", "Semiconductor"):
        assert word not in text, (word, text)
    auth = _data()["work_authorization"]
    assert (auth["authorized_to_work"], auth["requires_sponsorship"], auth["us_citizen"], auth["us_person"]) == \
        (True, False, True, True)
    assert auth["over_18"] is False and auth["over_21"] is False  # (16 or 17: their own pick)
    # (a person who set up for hourly work has no red notice for the sponsorship question nor the resume)
    assert "Problem: your profile" not in home, home


@pytest.mark.parametrize("path, idea", [("office", "HR Generalist"), ("technician", "Equipment Technician")])
def test_the_other_paths_ask_the_same_one_question(srv, fresh, path, idea):
    async def body(page, desk):
        await _to_about(page, path, ideas=[idea])
        shown = await page.locator("[data-sf-right], [data-sf-auth]").evaluate_all("els => els.map(e => e.value)")
        return shown, await page.inner_text("#setup-auth")

    shown, text = _on_page(srv, body)
    assert shown == ["citizen", "green", "visa", "none"] and "Which is true of you?" in text


@pytest.mark.parametrize("pick, over_18, over_21", [("16-17", False, False), ("18-20", True, False),
                                                    ("21", True, True)])
def test_the_age_bracket_writes_the_two_age_answers(srv, fresh, pick, over_18, over_21):
    async def body(page, desk):
        await _to_about(page, "hourly")
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check(f"[data-sf-age][value='{pick}']")
        await page.check("[data-sf-right][value=citizen]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _on_page(srv, body)
    auth = _data()["work_authorization"]
    assert (auth["over_18"], auth["over_21"]) == (over_18, over_21)


MARKED = """() => ({boxes: [...new Set([...document.querySelectorAll('#setup [aria-invalid=true]')].map(
    (e) => e.dataset.sf || (e.dataset.sw === 'town' ? 'town' : e.dataset.sfAge ? 'age' : 'right')))],
  said: document.querySelector('#setup-error').hidden ? '' : document.querySelector('#setup-error').innerText,
  tied: [...document.querySelectorAll('#setup [aria-invalid=true]')].every(
    (e) => e.getAttribute('aria-describedby') === 'setup-error'),
  at: document.activeElement.dataset.sf || ''})"""


def test_about_you_says_everything_missing_at_once_and_what_is_left_as_it_is_filled(srv, fresh):
    """It was one at a time: a name, then an email, then an age, a press of Next for each."""
    async def body(page, desk):
        await _to_about(page, "hourly")
        await _next(page)
        seen = [await page.evaluate(MARKED)]
        await page.fill("[data-sf=first_name]", "Sam")
        await page.fill("[data-sf=last_name]", "Rivera")
        await page.click("[data-sf-age][value='18-20']")
        seen.append(await page.evaluate(MARKED))
        await _next(page)
        seen.append(await page.evaluate(MARKED))
        await page.fill("[data-sf=email]", "sam@example.com")
        # (the press that leaves a box lands where it was aimed: the words under the boxes don't move then)
        await page.fill("[data-sf=phone]", "480-555-0123")
        await page.click("[data-sf-right][value=citizen]")
        seen.append(await page.evaluate(MARKED))
        await _next(page)
        return seen, await page.inner_text("#setup-h")

    seen, heading = _on_page(srv, body)
    first, some, again, none = seen
    assert first["boxes"] == ["first_name", "last_name", "email", "phone", "age", "right"] and first["tied"], first
    assert first["said"] == ("Still to fill in: your first name, your last name, your email, your phone number, how "
                             "old you are and your right to work in the US."), first
    assert first["at"] == "first_name", first
    assert some["boxes"] == ["email", "phone", "right"] and "first name" not in some["said"], some
    assert "your email, your phone number and your right" in some["said"], some
    assert again["boxes"] == some["boxes"] and again["at"] == "email", again
    assert none["boxes"] == [] and none["said"] == "" and heading == "A few quick questions", (none, heading)


def test_save_on_settings_about_you_says_everything_missing_at_once_too(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await page.evaluate("openSetup(false, 'list')")
        await page.click("[data-go='4']")
        for key in ("last_name", "phone"):
            await page.fill(f"[data-sf={key}]", "")
        await page.click("#setup-next")
        await page.wait_for_function("!window.setupBusy")
        several = await page.evaluate(MARKED)
        await page.press("[data-sf=last_name]", "R")
        return several, await page.evaluate(MARKED)

    several, one = _open_by_hand(srv, body)
    assert several["boxes"] == ["last_name", "phone"] and several["at"] == "last_name", several
    assert several["said"] == "Still to fill in: your last name and your phone number.", several
    assert one["boxes"] == ["phone"] and one["said"] == "Fill in your phone number: applications ask for it.", one
    assert _data()["personal"]["phone"]  # (nothing saved)


def test_the_resume_is_optional_and_never_shows_a_path(srv, fresh, tmp_path):
    resume = tmp_path / "Sam Rivera resume.pdf"
    resume.write_bytes(b"%PDF-1.4\n% a made-up resume\n")

    async def body(page, desk):
        await _to_about(page, "hourly")
        before = await page.inner_text("#setup-resume-now")
        await page.set_input_files("#setup-file", str(resume))
        await page.wait_for_function("document.querySelector('#setup-resume-now').textContent.includes('Your resume:')")
        return before, await page.inner_text("#setup-resume-now")

    before, after = _on_page(srv, body)
    assert "No resume yet" in before and "optional" not in before
    assert "resume.pdf" in after and str(fresh) not in after and "/" not in after


# ------------------------------------------------------------------ the screens at two widths
@pytest.mark.parametrize("width", [1000, 1280])
def test_each_screen_fits_the_width_shows_its_button_and_reads_at_15px(srv, fresh, width):
    async def body(page, desk):
        seen = {}

        async def look(name):
            seen[name] = await page.evaluate("""() => {
              const d = document.querySelector('#setup'), b = d.querySelector('.actions .primary:not([hidden])');
              const r = b.getBoundingClientRect();
              const small = [...d.querySelectorAll('*')].filter((e) => e.offsetParent && [...e.childNodes].some(
                (n) => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 15)
                .map((e) => e.tagName + ':' + e.textContent.trim().slice(0, 30));
              return {scrollX: document.documentElement.scrollWidth > innerWidth || d.scrollWidth > d.clientWidth,
                      visible: r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth && r.width > 0,
                      small};
            }""")

        await look("welcome")
        await _next(page)
        await page.check("[data-sw-path=hourly]")
        await page.click("[data-setup-kind=store]")
        await look("kind")
        await _next(page)
        await page.fill("#setup-town", "Chandler, AZ")
        await page.wait_for_function("setupWork.read && setupWork.read.ok")
        await look("where")
        await _next(page)
        await look("about")
        return seen

    seen = _on_page(srv, body, width=width, height=700)
    for name, got in seen.items():
        assert not got["scrollX"] and got["visible"] and not got["small"], (width, name, got)


# ------------------------------------------------------------------ someone with a profile
def _own_profile(**more) -> None:
    """A finished profile of someone who set up their own search: titles ["Cook"], the Las Vegas list, a school-less
    history, the three consents stated, an 18-to-20 age."""
    data = {"personal": {"first_name": "Sam", "last_name": "Rivera", "email": "sam@example.com",
                         "phone": "480-555-0123",
                         "address": {"city": "Henderson", "state": "NV", "postal_code": "89002",
                                     "country": "United States"}},
            "work_authorization": {"authorized_to_work": True, "requires_sponsorship": False, "over_18": True,
                                   "over_21": False},
            "preferences": {"locations": ["Las Vegas, NV"], "titles": ["Cook"], **more},
            "settings": {"submit_mode": "review", "manage_accounts": True, "accept_notices": True,
                         "accept_cookies": False}}
    resume = config.home() / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\n% a made-up resume\n")
    data["documents"] = {"resume": str(resume)}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")
    search.set_search_area(lists=["las-vegas"])


def _bytes() -> tuple:
    import json
    desk_json = config.home() / "desk.json"
    saved = json.loads(desk_json.read_text(encoding="utf-8")) if desk_json.exists() else {}
    kept = {k: saved.get(k) or None for k in ("setup_path", "within_miles", "resume_given")}
    return (config.profile_path().read_bytes(), search.own_companies_path().read_bytes(), kept)


def _open_by_hand(srv, body, **kw):
    desk = Desk(srv)
    desk.applier.start = lambda: None
    _no_search(desk)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                await page.wait_for_timeout(800)
                out = await body(page, desk)
                await browser.close()
                return out
        finally:
            await desk.stop()

    return run(go())


def test_a_finished_profile_is_not_sent_through_setup_and_shows_its_answers_when_opened(srv, job_apply_home):
    _own_profile()
    before = _bytes()

    async def body(page, desk):
        assert not await page.locator("#setup").evaluate("d => d.open")
        assert not await page.is_visible(".welcome")
        await page.click("button.me")  # (they open it themselves)
        await page.wait_for_selector("#setup[open]")
        assert await page.inner_text("#setup-steps") == "Step 1 of 6"
        # (their saved answers are shown: no kind of work is guessed, their own title is there)
        assert await page.locator("[data-sw-path]:checked").count() == 0
        assert "Cook" in await page.inner_text("#setup-own")
        await _next(page)
        assert await page.input_value("#setup-town") == "Henderson, NV"
        assert await page.is_checked("[data-setup-list=las-vegas]")
        await page.click("[data-act=setup-close]")
        await page.wait_for_function("!document.querySelector('#setup').open")

    _open_by_hand(srv, body)
    assert _bytes() == before  # (Close writes nothing)


def test_pressing_through_an_existing_search_unchanged_writes_nothing(srv, job_apply_home):
    _own_profile()
    before = _bytes()

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        await page.check("[data-sw-path=hourly]")  # (looking at Hourly work changes nothing they have)
        assert await page.get_attribute("[data-setup-starters]", "aria-pressed") == "false"
        await _to_save(page)  # (where, about you, quick questions, jobs and schools, what the desk may do, codes)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _open_by_hand(srv, body)
    assert _bytes()[:2] == before[:2]
    assert _bytes()[2]["setup_path"] == "hourly" and before[2].get("setup_path") is None  # (their pick, said)
    area = search.search_area()
    assert area["titles"] == ["Cook"] and area["lists"] == ["las-vegas"]


def test_a_saved_search_changes_only_by_what_the_person_changes(srv, job_apply_home):
    _own_profile(job_kinds=["store"])
    desk_json = config.home() / "desk.json"
    desk_json.write_text('{"setup_path": "office"}', encoding="utf-8")  # (a recorded work type that isn't hourly)

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        await page.fill("#setup-title-new", "Mail Clerk")
        await page.click("[data-act=setup-title-add]")
        await _next(page)
        await page.check("[data-setup-list=phoenix-metro]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _open_by_hand(srv, body)
    area = search.search_area()
    assert area["titles"] == ["Cook", "Mail Clerk"]
    assert area["kinds"] == ["store"]  # (kinds added later are kept: they were not touched)
    assert sorted(area["lists"]) == ["las-vegas", "phoenix-metro"]


def test_the_setup_remembers_the_kind_of_work_and_the_notice_after_setup_is_as_before(srv, fresh):
    """After setup for office work, a missing answer is said on Home."""
    async def body(page, desk):
        await _to_about(page, "office", ideas=["HR Generalist"])
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-right][value=citizen]")
        await page.check("[data-sf-age][value='18-20']")
        await _to_save(page)
        # (the window closes before Done's saves are through: the page is loaded again only once they are)
        await page.wait_for_function("!document.querySelector('#setup').open && !setupEnding")
        await open_desk(page, desk, "home")
        await page.wait_for_selector("#next-act button")
        return await page.inner_text("#next-said"), desk.setup_path

    said, path = _on_page(srv, body)
    assert said.startswith("Your profile needs your resume file") and path == "office", said
    assert _data()["preferences"]["titles"] == ["HR Generalist"]
    assert _data().get("preferences", {}).get("job_kinds") in (None, [])


# ------------------------------------------------------------------ the age the person gave, and no other
def _asked(label: str):
    from job_apply.autofill import resolve_field
    a = resolve_field({"id": "1", "label": label, "kind": "radio_group", "value": "", "options": ["Yes", "No"]},
                      config.Profile.load(), {"company": "Example Grocery"})
    return a.value if a else None


AGE_QUESTIONS = ("Are you at least 18 years of age?", "Are you under 18?", "Are you 21 or older?")


@pytest.mark.parametrize("pick, answers", [
    ("under16", ("No", "Yes", "No")), ("16-17", ("No", "Yes", "No")), ("18-20", ("Yes", "No", "No")),
    ("21", ("Yes", "No", "Yes"))])
def test_each_age_bracket_answers_the_desks_age_questions_as_it_says(srv, fresh, pick, answers):
    async def body(page, desk):
        await _to_about(page, "hourly")
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check(f"[data-sf-age][value='{pick}']")
        await page.check("[data-sf-right][value=citizen]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _on_page(srv, body)
    assert tuple(_asked(q) for q in AGE_QUESTIONS) == answers


def test_the_age_is_required_and_a_skipped_one_is_never_the_templates(srv, fresh):
    assert _data()["work_authorization"]["over_18"] is True  # (what the template ships)

    async def body(page, desk):
        await _to_about(page, "hourly")
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-right][value=citizen]")
        await _next(page)
        said = await page.inner_text("#setup-error")
        text = await page.inner_text("#setup-age")
        assert await page.inner_text("#setup-steps") == "Step 3 of 6"
        return said, text

    said, text = _on_page(srv, body)
    assert said == "Pick how old you are." and "Under 16" in text
    assert _data()["work_authorization"]["over_18"] is True  # (nothing saved: the page stopped)


def test_a_form_saved_without_an_age_clears_the_templates_age():
    from job_apply import profile_setup
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    profile_setup.save_form({"personal": {"first_name": "Sam"}, "work_authorization": {"authorized_to_work": True},
                             "clear_unasked_age": True})
    auth = _data()["work_authorization"]
    assert auth["over_18"] is None and auth["over_21"] is None
    assert [_asked(q) for q in AGE_QUESTIONS] == [None, None, None]


# ------------------------------------------------------------------ the town as typed, read by the desk
@pytest.mark.parametrize("typed, city, state, zip_code", [
    ("Chandler, AZ 85224", "Chandler", "AZ", "85224"), ("Chandler, Arizona, USA", "Chandler", "AZ", ""),
    ("chandler az", "Chandler", "AZ", ""), ("Chandler, AZ, 85224-1234", "Chandler", "AZ", "85224"),
    ("Santa Fe, New Mexico, United States", "Santa Fe", "NM", "")])
def test_a_town_is_read_as_a_city_a_us_state_and_a_zip(typed, city, state, zip_code):
    read = places.read_place(typed)
    assert (read["ok"], read["city"], read["state"], read["zip"]) == (True, city, state, zip_code), read


@pytest.mark.parametrize("typed", ["Toronto, ON", "Chandler", "", "Paris, France", "85224", "x" * 400, "Chandler, ZZ"])
def test_a_town_without_a_us_state_is_not_read_and_says_how(typed):
    read = places.read_place(typed)
    assert read["ok"] is False and "Type your town and state, like Chandler, AZ" in read["message"], read


def test_the_town_route_takes_a_short_text_and_reads_nothing_else(srv, fresh):

    # (the page's own request path: what the page sends and gets)
    async def body(page, desk):
        async def ask(payload):
            return await page.evaluate("""async (payload) => { try { return await api("/api/setup/town", payload); }
                catch (e) { return {error: e.message}; } }""", payload)
        return [await ask(p) for p in ({"town": "Chandler, AZ"}, {"town": 5}, {"town": ["a"]}, {}, {"town": "x" * 5000},
                                       {"town": "Henderson, NV"}, {"town": "Xyzzy, AZ"}, {"town": "Phoenix, NV"})]

    chandler, number, listed, none, long, henderson, xyzzy, wrong = _on_page(srv, body)
    assert chandler["covered"] == "Phoenix" and chandler["known"] is True
    for bad in (number, listed, none):
        assert "error" in bad and "Chandler, AZ" in bad["error"]
    assert long["ok"] is False  # (cut to its first 100 characters, then not a town)
    assert henderson["covered"] == "Las Vegas"
    assert xyzzy["ok"] and xyzzy["known"] is False and xyzzy["covered"] == ""
    assert wrong["known"] is False and wrong["covered"] == ""


def test_places_does_not_claim_towns_it_cannot_place():
    assert places.covered("Xyzzy", "AZ") == "" and places.covered("Phoenix", "NV") == ""
    assert places.covered("Phoenix", "") == ""


def test_a_town_typed_with_a_zip_saves_the_state_alone_and_the_zip_in_its_box(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Chandler, AZ 85224")
        await _next(page)
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-age][value='18-20']")
        await page.check("[data-sf-right][value=citizen]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _on_page(srv, body)
    address = _data()["personal"]["address"]
    assert (address["city"], address["state"], address["postal_code"]) == ("Chandler", "AZ", "85224")
    assert _data()["preferences"]["locations"] == ["Chandler, AZ"]


def test_a_town_the_desk_cannot_read_stops_before_anything_is_written(srv, fresh):
    before = []

    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        before.append(config.profile_path().read_bytes())  # (the kind of work, saved as its screen was passed)
        await page.fill("#setup-town", "Toronto, ON")
        await _next(page)
        said = await page.inner_text("#setup-error")
        # (and a save that is somehow sent with it is refused whole)
        answer = await page.evaluate("""async () => { try { return await api("/api/profile/save",
            {form: {personal: {first_name: "Sam"}}, town: "Toronto, ON", path: "hourly"}); }
            catch (e) { return {error: e.message, where: (e.data || {}).where}; } }""")
        return said, answer, await page.inner_text("#setup-steps")

    said, answer, step = _on_page(srv, body)
    assert "US" in said and "Chandler, AZ" in said and step == "Step 2 of 6"
    assert answer["where"] is True and "Chandler, AZ" in answer["error"]
    assert config.profile_path().read_bytes() == before[0] and desk_setup_path() is None


def desk_setup_path():
    return config.desk_setup()["path"]


# ------------------------------------------------------------------ Las Vegas on the hourly path
def test_a_las_vegas_town_on_the_hourly_path_gets_the_chains_and_the_las_vegas_list_and_is_told(srv, fresh):
    sizes = {c["name"]: c["count"] for c in search.search_area()["choices"]}

    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Henderson, NV")
        await page.wait_for_function("setupWork.read && setupWork.read.covered === 'Las Vegas'")
        ticked = await page.locator("[data-setup-list]:checked").evaluate_all(
            "els => els.map(e => e.dataset.setupList)")
        return ticked, await page.inner_text("#setup-fit"), await page.inner_text("#setup-count")

    ticked, said, count = _on_page(srv, body)
    assert sorted(ticked) == ["hourly-chains", "las-vegas"]
    assert said == "Ticked to fit your work. Change them if you like."
    assert f"{sizes['las-vegas'] + sizes['hourly-chains']} employers" in count


def test_phoenix_is_not_claimed_when_only_a_las_vegas_list_is_ticked(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "office", ideas=["HR Generalist"])
        await page.fill("#setup-town", "Chandler, AZ")
        await page.wait_for_function("setupWork.read && setupWork.read.covered === 'Phoenix'")
        await page.uncheck("[data-setup-list=phoenix-metro]")
        await page.check("[data-setup-list=las-vegas]")
        return await page.inner_text("#setup-covered")

    said = _on_page(srv, body)
    assert "none of the lists you ticked is for it" in said


# ------------------------------------------------------------------ what the page and the tools say
def test_the_hourly_path_says_a_resume_gone_missing_but_not_one_never_given(srv, job_apply_home):
    (job_apply_home / "resume.pdf").unlink()
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    desk = Desk(srv)
    desk.setup_path = "hourly"
    prof = config.Profile.load()
    assert not any(m.startswith("documents.resume") for m in desk._missing(prof))  # (never given: optional)
    assert not any("sponsorship" in m for m in desk._missing(prof))
    desk.resume_given = True  # (picked on the page, then the file went)
    assert any(m.startswith("documents.resume") for m in desk._missing(prof))
    desk.setup_path = "office"
    desk.resume_given = False
    assert any(m.startswith("documents.resume") for m in desk._missing(prof))


def test_an_unreadable_profile_is_not_a_first_run(srv, job_apply_home):
    config.profile_path().write_text("personal: [unclosed", encoding="utf-8")

    async def body(page, desk):
        await page.wait_for_timeout(800)
        return await page.is_visible(".welcome"), await page.inner_text("body")

    shown, text = _on_page_no_setup(srv, body)
    assert not shown and "can't be read" in text


def _on_page_no_setup(srv, body):
    desk = Desk(srv)
    desk.applier.start = lambda: None
    _no_search(desk)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "home")
                out = await body(page, desk)
                await browser.close()
                return out
        finally:
            await desk.stop()

    return run(go())


def test_the_first_run_shows_no_count_beside_your_answers(srv, fresh):
    async def body(page, desk):
        return await page.is_visible("#nav-answers")

    assert _on_page(srv, body) is False


def test_chat_setup_and_the_doctor_do_not_ask_what_the_hourly_page_skipped(srv, job_apply_home):
    from job_apply import doctor
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    (config.home() / "desk.json").write_text('{"setup_path": "hourly"}', encoding="utf-8")
    (config.home() / "resume.pdf").unlink()  # (no resume: it was optional on the page)
    status = srv.setup_status()
    assert "work_authorization.requires_sponsorship" in status["missing_profile_fields"]  # (still truthful)
    assert "work_authorization.requires_sponsorship" in status["not_asked_for_hourly_work"]
    assert "asked when a form needs it" in status["not_asked_note"].replace("each is ", "")
    checks = doctor.profile_checks(config.Profile.load(), config.profile_path())
    assert not any("sponsorship" in c.say and c.status == doctor.PROBLEM for c in checks)
    assert any("Not asked for hourly work" in c.say for c in checks)
    assert doctor.check_resume(config.Profile.load()).status == doctor.ADVICE


# ------------------------------------------------------------------ by keyboard
def test_tab_walks_the_kind_cards_the_tiles_and_next_in_order(srv, fresh):
    async def body(page, desk):
        await _next(page)
        await page.check("[data-sw-path=hourly]")
        await page.focus("[data-sw-path=hourly]")
        order = []
        for _ in range(60):
            await page.keyboard.press("Tab")
            seen = await page.evaluate("""() => { const e = document.activeElement; return e.dataset.setupKind
                ? 'kind:' + e.dataset.setupKind : e.dataset.setupStarters ? 'starters' : e.id || e.dataset.swPath
                ? (e.id || 'path:' + e.dataset.swPath) : e.dataset.act || e.tagName; }""")
            order.append(seen)
            if seen == "setup-next":
                break
        return order

    order = _on_page(srv, body)
    kinds = [f"kind:{k['id']}" for k in config.job_kinds()]
    assert order[:len(kinds)] == kinds and order[len(kinds)] == "starters", order
    assert order[len(kinds) + 1:] == ["setup-title-new", "setup-title-add", "setup-back", "setup-next"], order


# ------------------------------------------------------------------ the re-review's points
async def _fill_and_save(page, bracket=None):
    for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                       ("phone", "480-555-0123")):
        await page.fill(f"[data-sf={key}]", value)
    if bracket:
        await page.check(f"[data-sf-age][value='{bracket}']")
    await page.check("[data-sf-right][value=citizen]")
    await _to_save(page)
    await page.wait_for_function("!document.querySelector('#setup').open")


@pytest.mark.parametrize("state", ["Arizona", "ON"])
def test_pressing_through_an_old_profiles_town_neither_rewrites_nor_refuses_it(srv, job_apply_home, state):
    _own_profile()
    data = _data()
    data["personal"]["address"] = {"city": "Chandler" if state == "Arizona" else "Toronto", "state": state,
                                   "postal_code": "85225", "country": "United States"}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")
    before = _bytes()

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        for _ in range(2):
            await _next(page)
        if state == "ON":
            await page.fill("[data-sf=phone]", "480-555-0199")  # (a phone change: it must save)
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _open_by_hand(srv, body)
    address = _data()["personal"]["address"]
    assert address["state"] == state, address  # (never "AZ" for "Arizona", never refused for "ON")
    if state == "Arizona":
        assert _bytes()[:2] == before[:2]
    else:
        assert _data()["personal"]["phone"] == "480-555-0199"


def test_a_save_that_first_gives_the_work_authorization_clears_an_age_not_given_but_never_an_old_ones(srv, fresh):
    from job_apply import profile_setup
    # (a direct save, no page, no flag: the template's over_18 isn't an answer)
    profile_setup.save_form({"personal": {"first_name": "Sam"}, "work_authorization": {"authorized_to_work": True}})
    assert _data()["work_authorization"]["over_18"] is None
    # (an old adult's saved answer, a phone changed)
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8").replace(
        "authorized_to_work: ~", "authorized_to_work: true"), encoding="utf-8")
    old = config.profile_path().read_bytes()
    profile_setup.save_form({"personal": {"phone": "480-555-0100"}, "work_authorization": {"authorized_to_work": True}})
    assert yaml.safe_load(config.profile_path().read_bytes())["work_authorization"]["over_18"] is True
    changed = [n for n, o in zip(config.profile_path().read_text(encoding="utf-8").splitlines(),
                                 old.decode("utf-8").splitlines()) if n != o]
    assert len(changed) == 1 and "phone" in changed[0], changed  # (only the phone line: byte for byte the rest)


@pytest.mark.parametrize("bracket, age_16, age_21, adult", [
    ("under16", "No", "No", "No"), ("16-17", "Yes", "No", "No"), ("18-20", "Yes", "No", "Yes"),
    ("21", "Yes", "Yes", "Yes")])
def test_the_age_bracket_answers_the_banks_age_questions_and_reopens_as_it_was(srv, fresh, bracket, age_16, age_21,
                                                                                adult):
    async def body(page, desk):
        await _to_about(page, "hourly")
        await _fill_and_save(page, bracket)
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        for _ in range(2):
            await _next(page)
        return await page.locator("[data-sf-age]:checked").get_attribute("value")

    assert _on_page(srv, body) == bracket  # ("Under 16" and "16 or 17" apart again)
    assert _asked("Are you at least 16 years old?") == age_16
    assert _asked("Are you 21 or older?") == age_21
    assert _asked("Are you at least 18 years of age?") == adult
    given = {a["bank"]: a["answer"] for a in config.saved_answers() if a.get("bank")}
    assert given == {"age_16": age_16, "adult_21": age_21, "adult": adult}
    unasked = {q["id"] for q in config.question_bank() if q["answer"] in (None, "")}
    assert not unasked & {"age_16", "adult_21", "adult"}  # (the Common questions card doesn't ask them)


def test_no_bracket_writes_no_answers_and_a_given_answer_is_never_replaced(job_apply_home):
    # (that the person is 18 or older, which the profile says, answers for 16 by itself; never for 21)
    assert [_asked(q) for q in ("Are you at least 16 years old?", "Are you 21 or older?")] == ["Yes", None]
    assert not [a for a in config.saved_answers() if a.get("bank")]
    config.save_bank_answer("age_16", "No")  # (their own, given on the card)
    config.save_age_answers("21")
    given = {a["bank"]: a["answer"] for a in config.saved_answers() if a.get("bank")}
    assert given == {"age_16": "No", "adult_21": "Yes", "adult": "Yes"}
    config.save_age_answers("18-20")  # (the bracket changed: what the dialog wrote follows, their own stays)
    given = {a["bank"]: a["answer"] for a in config.saved_answers() if a.get("bank")}
    assert given == {"age_16": "No", "adult_21": "No", "adult": "Yes"}


def test_a_page_save_without_a_bracket_writes_no_age_answers(srv, job_apply_home):
    _own_profile()

    async def body(page, desk):
        await page.click("button.me")
        await page.wait_for_selector("#setup[open]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _open_by_hand(srv, body)
    assert [a for a in config.saved_answers() if a.get("bank")] == []


@pytest.mark.parametrize("typed, city, state, note", [
    ("chandler az", "Chandler", "AZ", False), ("Mesa, AZ; Tempe, AZ", "Mesa", "AZ", True),
    ("Columbus, OH", "Columbus", "OH", False), ("Columbus OH", "Columbus", "OH", False)])
def test_more_town_readings(typed, city, state, note):
    read = places.read_place(typed)
    assert (read["ok"], read["city"], read["state"], bool(read["note"])) == (True, city, state, note), read


def test_two_towns_with_commas_are_refused_not_saved_as_one_city():
    read = places.read_place("Mesa, AZ, Tempe, AZ")
    assert read["ok"] is False and "one town" in read["message"]


def test_a_resume_the_profile_names_is_said_when_gone_whoever_put_it_there(srv, job_apply_home):
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    desk = Desk(srv)
    desk.setup_path = "hourly"
    assert not any(m.startswith("documents.resume") for m in desk._missing(config.Profile.load()))  # (none named)
    text = config.profile_path().read_text(encoding="utf-8").replace(
        "resume: ~/.job-apply/resume.pdf      # default resume (PDF or DOCX)", 'resume: "~/.job-apply/mine.pdf"')
    config.profile_path().write_text(text, encoding="utf-8")  # (an installer's line, say), resume_given still False
    assert any(m.startswith("documents.resume") for m in desk._missing(config.Profile.load()))


def test_the_las_vegas_list_is_described_as_what_it_is(srv, fresh):
    async def body(page, desk):
        await _walk_to_where(page, "hourly", kinds=["store"])
        await page.fill("#setup-town", "Henderson, NV")
        await page.wait_for_function("setupWork.read && setupWork.read.covered === 'Las Vegas'")
        await page.wait_for_function("document.querySelector('#setup-covered').textContent")
        return await page.inner_text("#setup-covered")

    said = _on_page(srv, body)
    assert "casinos, hotels and other large Las Vegas employers" in said
    assert "IT people" not in said and "Phoenix" not in said


# ------------------------------------------------------------------ the second half: quick questions, consents, the end
async def _to_screen(page, name_in_heading):
    """Presses Next until the heading says `name_in_heading`."""
    for _ in range(9):
        if name_in_heading in await page.inner_text("#setup-h"):
            return
        await page.click("#setup-next")
        await page.wait_for_function("!window.setupBusy")
    raise AssertionError(f"never reached {name_in_heading}")


async def _hourly_to_quick_questions(page, bracket="18-20"):
    await _to_about(page, "hourly")
    for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                       ("phone", "480-555-0123")):
        await page.fill(f"[data-sf={key}]", value)
    await page.check(f"[data-sf-age][value='{bracket}']")
    await page.check("[data-sf-right][value=citizen]")
    await _next(page)


def _given() -> dict:
    return {a["bank"]: a["answer"] for a in config.saved_answers() if a.get("bank")}


def test_the_hourly_path_asks_ten_quick_questions_the_most_asked_first(srv, fresh):
    async def body(page, desk):
        await _hourly_to_quick_questions(page, bracket="16-17")
        out = {"heading": await page.inner_text("#setup-h"),
               "ids": await page.locator("[data-sf-basic]").evaluate_all(
                   "els => [...new Set(els.map(e => e.dataset.sfBasic))]"),
               "legends": await page.locator("#setup-basic legend").all_inner_texts(),
               "steps": await page.inner_text("#setup-steps"),
               "none_picked": await page.locator("#setup-basic input[value='']:checked").count(),
               "start": await page.input_value("[data-sf-basic=start_date]"),
               "heard": await page.locator("[data-sf-basic=heard_about]").evaluate_all("els => els.map(e => e.value)")}
        return out

    out = _on_page(srv, body)
    assert out["heading"] == "A few quick questions" and out["steps"] == "Step 4 of 6"
    assert out["ids"] == list(config.SETUP_BASIC) and out["ids"][:2] == ["heard_about", "start_date"]
    assert len(out["ids"]) == 10
    assert out["none_picked"] == 9 and out["start"] == ""  # (each left for later until the person answers)
    bank = {q["id"]: q for q in config.question_bank()}
    assert out["legends"] == [bank[i]["ask"] for i in config.SETUP_BASIC if i != "start_date"]
    assert out["heard"] == [*bank["heard_about"]["choices"], ""]  # (the bank's own choices, and Skip)
    # (never an age, a consent or a past-job question: those are asked where they belong)
    assert not set(config.SETUP_BASIC) & {"adult", "adult_21", "age_16", "background_check", "drug_test", "terminated"}


async def _other_to_quick_questions(page, path, idea):
    await _to_about(page, path, ideas=[idea])
    for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                       ("phone", "480-555-0123")):
        await page.fill(f"[data-sf={key}]", value)
    await page.check("[data-sf-age][value='18-20']")
    await page.check("[data-sf-right][value=citizen]")
    await _next(page)


ASKED_IDS = "els => [...new Set(els.map(e => e.dataset.sfBasic))]"


@pytest.mark.parametrize("path, idea", [("office", "HR Generalist"), ("technician", "Equipment Technician")])
def test_the_other_paths_are_asked_the_four_most_asked(srv, fresh, path, idea):
    """How they heard, when they could start, moving and travel: each kept as the card keeps it, and a skipped one
    writes nothing. The hourly screen's own (a license, the lowest hourly pay) aren't there."""
    async def body(page, desk):
        await _other_to_quick_questions(page, path, idea)
        out = {"at": (await page.inner_text("#setup-h"), await page.inner_text("#setup-steps")),
               "ids": await page.locator("[data-sf-basic]").evaluate_all(ASKED_IDS),
               "hourly": await page.locator("#setup-work-more input").count()}
        await page.check("[data-sf-basic=heard_about][value='Company website']")
        await page.click("[data-setup-start='Two weeks after an offer']")
        out["typed"] = await page.input_value("[data-sf-basic=start_date]")
        await page.check("[data-sf-basic=relocate][value=No]")
        await _next(page)
        out["next"] = await page.inner_text("#setup-h"), await page.inner_text("#setup-steps")
        # (back again: each as it was answered)
        await page.click("#setup-back")
        out["again"] = (await page.is_checked("[data-sf-basic=relocate][value=No]"),
                        await page.input_value("[data-sf-basic=start_date]"),
                        await page.is_checked("[data-sf-basic=travel][value='']"))
        return out

    out = _on_page(srv, body)
    assert out["at"] == ("A few quick questions", "Step 4 of 6"), out
    assert out["ids"] == ["heard_about", "start_date", "relocate", "travel"] and out["hourly"] == 0, out
    assert out["next"] == ("Your jobs and schools", "Step 5 of 6"), out
    assert out["typed"] == "Two weeks after an offer" and out["again"] == (True, "Two weeks after an offer", True), out
    given = {k: v for k, v in _given().items() if k not in ("age_16", "adult", "adult_21")}
    assert given == {"heard_about": "Company website", "start_date": "Two weeks after an offer", "relocate": "No"}


def test_a_start_date_already_kept_is_shown_and_an_emptied_box_takes_nothing_back(srv, fresh):
    config.save_bank_answer("start_date", "Three weeks after an offer")
    config.save_bank_answer("heard_about", "Indeed")

    async def body(page, desk):
        await _other_to_quick_questions(page, "office", "HR Generalist")
        shown = (await page.input_value("[data-sf-basic=start_date]"),
                 await page.is_checked("[data-sf-basic=heard_about][value=Indeed]"),
                 await page.locator("[data-sf-basic=heard_about][value='']").count())  # (no Skip then)
        await page.fill("[data-sf-basic=start_date]", "")
        await _next(page)
        await page.click("#setup-back")
        return shown, await page.input_value("[data-sf-basic=start_date]")

    shown, after = _on_page(srv, body)
    assert shown == ("Three weeks after an offer", True, 0) and after == "Three weeks after an offer"
    assert _given()["start_date"] == "Three weeks after an offer" and _given()["heard_about"] == "Indeed"


def test_what_the_profile_has_a_line_for_is_not_asked_again_and_an_empty_screen_is_skipped(srv, fresh):
    """The profile's own line comes before a common answer when a form is filled: an answer given here would do
    nothing."""
    text = config.profile_path().read_text(encoding="utf-8")
    text = re.sub(r"(?m)^  earliest_start: ~", '  earliest_start: "2 weeks after offer"', text)
    text = re.sub(r"(?m)^  willing_to_relocate: ~", "  willing_to_relocate: false", text)
    config.profile_path().write_text(text, encoding="utf-8")

    async def body(page, desk):
        await _other_to_quick_questions(page, "office", "HR Generalist")
        ids = await page.locator("[data-sf-basic]").evaluate_all(ASKED_IDS)
        # (with a line for every one of them, the screen and its step go)
        return ids, await page.evaluate("""() => { setupForm.basic_other = [];
            return [setupHasBasic(), setupTotal(), setupNext(4, 1), setupNext(6, -1)]; }""")

    ids, none = _on_page(srv, body)
    assert ids == ["heard_about", "travel"] and none == [False, 5, 6, 4], (ids, none)


def test_quick_answers_are_kept_as_the_common_questions_card_keeps_them_and_a_skipped_one_writes_nothing(srv, fresh):
    async def body(page, desk):
        await _hourly_to_quick_questions(page)
        await page.check("[data-sf-basic=weekends][value=Yes]")
        await page.check("[data-sf-basic=lift_50][value=No]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")

    _on_page(srv, body)
    given = {k: v for k, v in _given().items() if k not in ("age_16", "adult", "adult_21")}
    assert given == {"weekends": "Yes", "lift_50": "No"}  # (the others wrote nothing)
    entry = next(a for a in config.saved_answers() if a.get("bank") == "weekends")
    card = next(q for q in config.question_bank() if q["id"] == "weekends")
    assert entry == {"match": card["match"], "answer": "Yes", "bank": "weekends"}  # (the card's own entry)
    # (the rest of the bank stays for the Common questions card)
    left = {q["id"] for q in config.question_bank() if q["answer"] in (None, "")}
    assert {"holidays", "uniform", "heard_about", "desired_pay"} <= left


def test_an_answer_already_given_is_shown_and_never_changed_by_leaving_it(srv, fresh):
    config.save_bank_answer("holidays", "No")

    async def body(page, desk):
        await _hourly_to_quick_questions(page)
        shown = await page.is_checked("[data-sf-basic=holidays][value=No]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        return shown

    assert _on_page(srv, body) is True
    assert _given()["holidays"] == "No"


def test_someone_18_or_older_is_not_asked_about_a_work_permit(srv, fresh):
    async def body(page, desk):
        await _hourly_to_quick_questions(page, bracket="21")
        return await page.locator("[data-sf-basic]").evaluate_all(
            "els => [...new Set(els.map(e => e.dataset.sfBasic))]")

    assert _on_page(srv, body) == [i for i in config.SETUP_BASIC if i != "work_permit"]


def test_a_quick_answer_picked_before_choosing_office_work_is_not_saved(srv, fresh):
    async def body(page, desk):
        await _hourly_to_quick_questions(page)
        await page.check("[data-sf-basic=weekends][value=Yes]")
        await page.evaluate("setupWork.path = 'office'")  # (as going Back to the first screen and picking Office does)
        await page.evaluate("setupStep = SETUP_LAST; renderSetup()")
        await page.click("#setup-save")
        await page.wait_for_function("!document.querySelector('#setup').open")

    _on_page(srv, body)
    assert "weekends" not in _given()


def test_a_save_that_failed_at_a_quick_question_can_be_pressed_again(srv, fresh):
    """The profile was saved before the question failed: the window goes on from the profile as it now is, and the
    failure is said on the questions' screen."""
    async def body(page, desk):
        await _hourly_to_quick_questions(page)
        await page.check("[data-sf-basic=weekends][value=Yes]")
        failed = []

        async def once(route):
            if not failed:
                failed.append(1)
                await route.fulfill(status=400, content_type="application/json", body='{"error": "Not now."}')
            else:
                await route.continue_()

        await page.route("**/api/bank", once)
        await _next(page)  # (the questions' own Next saves them)
        said = await page.inner_text("#setup-error"), await page.inner_text("#setup-h")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        return said

    said, heading = _on_page(srv, body)
    assert "Not now." in said and heading == "A few quick questions"
    assert _given().get("weekends") == "Yes"


# ------------------------------------------------------------------ consents
CONSENT_KEYS = ["accept_cookies", "manage_accounts", "accept_notices", "decline_sign_ups", "email_codes",
                "quiet_browser", "indeed_search", "learn_from_me", "suggest_similar", "data_updates"]


async def _to_consents(page):
    await _hourly_to_quick_questions(page)
    await _to_screen(page, "What the desk may do")


def test_each_setting_is_one_plain_sentence_with_its_full_wording_one_press_away(srv, fresh):
    async def body(page, desk):
        await _to_consents(page)
        rows = await page.locator("#setup-consents .consent").evaluate_all(
            """els => els.map(e => ({label: e.querySelector('label strong').innerText,
                key: e.querySelector('input').dataset.sfConsent || e.querySelector('input').dataset.swSwitch,
                open: !!e.querySelector(':scope > p'),
                meaning: e.querySelector('p').textContent.trim()}))""")
        # (the same words the Settings page's rows say, read from them)
        words = await page.evaluate("""() => Object.fromEntries(['set-decline-said', 'set-email-codes-said',
            'set-quiet-said', 'set-indeed-said', 'learn-me-said', 'similar-me-said', 'set-data-said'].map(
            (id) => [id, document.getElementById(id).textContent.trim()]))""")
        return rows, words

    rows, words = _on_page(srv, body)
    by_open = {r["key"]: r["meaning"] for r in rows if r["open"]}
    assert [r["key"] for r in rows] == CONSENT_KEYS
    # (the three kept as the person's own choice on a press-through say all they mean without a press; the seven
    # saved only when changed keep theirs one press away)
    assert [r["open"] for r in rows] == [True] * 3 + [False] * 7 and all(len(r["meaning"]) > 60 for r in rows)
    assert "in your name to each site's terms" in by_open["manage_accounts"]
    for r in rows:  # (one sentence each, plain)
        assert r["label"].count(". ") == 0 and "(default" not in r["label"], r
    by_key = {r["key"]: r["meaning"] for r in rows}
    for key, row in (("decline_sign_ups", "set-decline-said"), ("email_codes", "set-email-codes-said"),
                     ("quiet_browser", "set-quiet-said"), ("indeed_search", "set-indeed-said"),
                     ("learn_from_me", "learn-me-said"), ("suggest_similar", "similar-me-said"),
                     ("data_updates", "set-data-said")):
        assert by_key[key] == words[row], key


def test_the_seven_other_switches_wait_in_one_closed_fold_that_says_what_is_on(srv, fresh):
    """The last screen was ten boxes in a row. The three that are the person's to decide stand as they are; the seven
    set already are in a closed fold, its line naming the ones that are on."""
    config.set_setting("email_codes", True)  # (off on a desk opened on its own)

    async def body(page, desk):
        await _to_consents(page)
        seen = {"shown": await page.locator("#setup-consents input:visible").evaluate_all(
                    "es => es.map(e => e.dataset.sfConsent || e.dataset.swSwitch)"),
                "line": await page.inner_text("#setup-rest-said"),
                "on": await page.locator("#setup-rest input:checked").count()}
        await page.click("#setup-rest-said")
        seen["boxes"] = await page.locator("#setup-rest input:visible").count()
        seen["meanings"] = await page.locator("#setup-rest details.meaning summary:visible").count()
        await page.uncheck("[data-sw-switch=indeed_search]")
        seen["after"] = await page.inner_text("#setup-rest-said")
        # (back and here again: as it was left)
        await page.click("#setup-back")
        await _next(page)
        seen["again"] = await page.inner_text("#setup-rest-said")
        return seen

    seen = _on_page(srv, body)
    assert seen["shown"] == CONSENT_KEYS[:3] and seen["boxes"] == seen["meanings"] == 7, seen
    assert seen["on"] == 7 and seen["line"].startswith("7 more are set for you: no to marketing, sign-in codes "
                                                       "read by Claude in Gmail, "), seen
    assert "words sent to a model" in seen["line"], seen
    assert seen["after"].startswith("6 more are set for you: ") and "(1 off)" in seen["after"], seen
    assert "Indeed" in seen["line"], seen
    assert "Indeed" not in seen["after"] and seen["again"] == seen["after"], seen


def test_the_last_screen_saves_the_same_with_the_fold_never_opened(srv, fresh):
    """What is saved, and what counts as the person's yes to passwords, is what it was with the seven in view: the
    three consents as they stand, the yes, and nothing of the seven."""
    async def body(page, desk):
        await _to_consents(page)
        was = config.profile_path().read_text(encoding="utf-8")
        posts: list = []
        page.on("request", lambda r: posts.append((r.url.split("/api/")[1], json.loads(r.post_data or "{}")))
                if r.method == "POST" and re.search(r"/api/(settings|profile)", r.url) else None)
        closed = not await page.evaluate("(document.querySelector('#setup-rest') || {open: true}).open")
        await page.click("#setup-save")
        await page.wait_for_function("!document.querySelector('#setup').open && !setupEnding")
        return closed, was, posts, desk.makes_passwords

    closed, was, posts, makes = _on_page(srv, body)
    consents = {"accept_cookies": False, "manage_accounts": True, "accept_notices": True}
    assert [(at, (body.get("form") or {}).get("settings") or body) for at, body in posts] == [
        ("profile/save", consents), ("settings", {"makes_passwords": True})], posts
    settings = _data()["settings"]
    assert {k: settings[k] for k in consents} == consents and makes is True
    before = yaml.safe_load(was)["settings"]
    assert {k: v for k, v in settings.items() if k not in consents} == \
        {k: v for k, v in before.items() if k not in consents}
    assert closed


def test_pressing_through_the_consents_changes_no_setting_and_a_changed_one_is_kept(srv, fresh):
    before = {}

    async def body(page, desk):
        await _to_consents(page)
        before.update(await page.evaluate("""() => { const s = state.settings; return Object.fromEntries(
            ['decline_sign_ups', 'email_codes', 'quiet_browser', 'indeed_search', 'learn_from_me', 'suggest_similar',
             'data_updates'].map((k) => [k, !!s[k]])); }"""))
        shown = await page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('[data-sw-switch]')].map(
            (e) => [e.dataset.swSwitch, e.checked]))""")
        assert shown == before  # (each shows as it is now)
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        await page.wait_for_timeout(300)
        return await page.evaluate("""() => Object.fromEntries(['decline_sign_ups', 'email_codes', 'quiet_browser',
            'indeed_search', 'learn_from_me', 'suggest_similar', 'data_updates'].map(
            (k) => [k, !!state.settings[k]]))""")

    after = _on_page(srv, body)
    assert after == before  # (nothing turned on that was off)
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    (config.home() / "desk.json").unlink()  # (a first run again)

    async def changing(page, desk):
        await _to_consents(page)
        await page.click("#setup-rest-said")
        await page.click("[data-sw-switch=quiet_browser]")
        await page.click("[data-sw-switch=learn_from_me]")
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        await page.wait_for_timeout(300)
        return desk.applier.learn_from_me

    learn = _on_page(srv, changing)
    assert (config.Profile.load().settings.quiet_browser, learn) == (not before["quiet_browser"],
                                                                      not before["learn_from_me"])


# ------------------------------------------------------------------ the end
def test_the_last_screen_runs_find_jobs_and_lands_on_the_results_and_applies_to_nothing(srv, fresh):
    async def body(page, desk):
        await _hourly_to_quick_questions(page)
        await _to_save(page)
        await page.wait_for_function("!document.querySelector('#setup').open")
        await page.wait_for_function("location.hash === '#openings'")
        await page.wait_for_timeout(300)
        return desk.searched, len(desk.applier.runs), await page.locator("#rows input[type=checkbox]:checked").count()

    searched, runs, ticked = _on_page(srv, body)
    assert (searched, runs, ticked) == (1, 0, 0)


def test_the_consents_are_the_last_screen_and_done_keeps_them_and_ends_setup(srv, fresh):
    async def body(page, desk):
        await _to_consents(page)
        out = {"steps": await page.inner_text("#setup-steps"), "next_hidden": await page.is_hidden("#setup-next"),
               "done": await page.inner_text("#setup-save"), "keeps": await page.inner_text("#setup-keeps")}
        await page.check("[data-sf-consent=accept_cookies]")
        await page.click("#setup-save")
        await page.wait_for_function("!document.querySelector('#setup').open && !setupEnding")
        out["left"], out["mark"] = desk.setup_left, desk.makes_passwords
        return out

    out = _on_page(srv, body)
    assert out["mark"] is True  # (passed with Make my accounts on, its words read: passwords may be made)
    step, of = out["steps"].replace("Step ", "").split(" of ")
    assert step == of and out["next_hidden"] and out["done"] == "Done" and out["keeps"].startswith("Done keeps"), out
    assert out["left"] == [] and config.Profile.load().settings.accept_cookies, out
    assert not config.get_secret("email_password")


@pytest.mark.parametrize("saved, left", [([8], []), ([7, 8], [7]), ([3, 5, 8], [3, 5])])
def test_an_unfinished_setup_from_before_the_codes_screen_went_keeps_the_rest(srv, job_apply_home, saved, left):
    _own_profile()
    (config.home() / "desk.json").write_text(json.dumps({"setup_left": saved}), encoding="utf-8")
    assert Desk(srv).setup_left == left


# ------------------------------------------------------------------ passwords are not part of setup
def test_getting_started_has_no_passwords_line_and_chat_setup_and_the_doctor_do_not_need_them(srv, job_apply_home):
    import re

    from job_apply import doctor
    page_text = (config.PLUGIN_ROOT / "server" / "src" / "job_apply" / "static" / "desk.html").read_text(
        encoding="utf-8")
    start = page_text[page_text.index("function startLines()"):page_text.index("function renderStart()")]
    code = re.sub(r"//[^\n]*", "", start)
    assert "Make your site passwords" not in code and "pw-make-all" not in code  # (no line for them)
    status = srv.setup_status()  # (a complete profile, no site password saved: setup is finished)
    assert status["profile_complete"] is True
    assert not [f for f in status["missing_profile_fields"] if "password" in f]
    checks = doctor.profile_checks(config.Profile.load(), config.profile_path())
    assert not [c for c in checks if c.status == doctor.PROBLEM and "password" in c.say.lower()]


@pytest.mark.parametrize("how", ["refused", "never answers"])
def test_a_minor_is_asked_about_the_work_permit_whatever_the_state_does(srv, fresh, how):
    """The state after the age is saved may fail or take long: the quick questions don't go by it, and don't wait."""
    async def body(page, desk):
        await _to_about(page, "hourly")
        for key, value in (("first_name", "Sam"), ("last_name", "Rivera"), ("email", "sam@example.com"),
                           ("phone", "480-555-0123")):
            await page.fill(f"[data-sf={key}]", value)
        await page.check("[data-sf-age][value='16-17']")
        await page.check("[data-sf-right][value=citizen]")
        held = []

        async def state(route):
            if how == "refused":
                await route.abort()
            else:
                held.append(route)  # (never answered)

        await page.route(re.compile(r"/api/state\?"), state)  # (the page's refresh)
        await page.click("#setup-next")
        await page.wait_for_selector("[data-sf-basic=work_permit]", timeout=10_000)
        legends = await page.locator("#setup-basic legend").all_inner_texts()
        for route in held:
            await route.abort()
        return legends

    legends = _on_page(srv, body)
    assert legends == [q["ask"] for i in config.SETUP_BASIC for q in config.question_bank()
                       if q["id"] == i and i != "start_date"]


@pytest.mark.parametrize("bracket, asked", [("21", 9), ("18-20", 9), ("16-17", 10)])
def test_the_quick_questions_opened_later_go_by_the_age_given_before(srv, fresh, bracket, asked):
    """An adult who opened them again was asked about a work permit: only the age picked in that window counted."""
    async def body(page, desk):
        await _hourly_to_quick_questions(page, bracket=bracket)
        await _next(page)
        await page.evaluate("setupEnd(false)")
        await page.wait_for_function("!setupEnding")
        await page.evaluate("openSetup(false, 'list')")
        await page.click("[data-act=setup-go][data-go='5']")
        await page.wait_for_selector("[data-sf-basic]")
        return await page.locator("[data-sf-basic]").evaluate_all("els => els.map(e => e.dataset.sfBasic)")

    ids = set(_on_page(srv, body))
    assert (len(ids), "work_permit" in ids) == (asked, asked == 10), ids

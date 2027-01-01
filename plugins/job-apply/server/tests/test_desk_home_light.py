"""A lighter Home (0.4.108): while something waits for the person (autopilot off), Next and Needs you come first, Needs
you shows five jobs and the rest on a press, and what isn't waiting is below in a closed "More". Only Start and Submit
keep the main colour. And the smaller things beside it: Getting started, the notes' notice, the apply bar's lines, the
Openings header while a search runs. Made-up employers only: the repo is public."""

import copy

import pytest
from conftest import browser_available
from test_desk_cards import _state
from test_desk_home import _canned_desk, _on_canned_page

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

# What Home shows, top to bottom: each part's name at its place, the notices' words, and what is inside More
_HOME = """() => {
  const seen = (e) => !!e && e.checkVisibility() && e.getBoundingClientRect().height > 1;
  const parts = {notices: '#notices', next: '#next', waits: '#waits', needs: 'section[aria-labelledby=needs-h]',
    done: 'section[aria-labelledby=done-h]', work: 'section[aria-labelledby=work-h]', more: '#home-more',
    offer: '#ap-line', start: '#start', tiles: '#tiles', week: 'section[aria-labelledby=thisweek-h]'};
  const more = document.getElementById('home-more');
  return {order: Object.entries(parts).map(([n, s]) => [n, document.querySelector(s)]).filter(([, e]) => seen(e))
      .sort((a, b) => a[1].getBoundingClientRect().top - b[1].getBoundingClientRect().top).map(([n]) => n),
    open: !!more && more.open,
    inMore: Object.keys(parts).filter((n) => n !== 'more' && more && more.contains(document.querySelector(parts[n]))),
    notices: document.getElementById('notices').innerText,
    moreSaid: more ? more.textContent : '',
    pills: ['needs-count', 'done-count'].filter((i) => seen(document.getElementById(i))),
    main: [...document.querySelectorAll('main .primary')].filter(seen).map((b) => b.innerText.trim())};
}"""


def _look(srv, monkeypatch, state, body):
    return _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)


@needs_browser
def test_while_anything_waits_needs_you_comes_first_and_the_rest_is_under_more(srv, job_apply_home, monkeypatch):
    async def body(page):
        await page.wait_for_selector("#needs > .task")
        shut = await page.evaluate(_HOME)
        await page.click("#home-more > summary")
        await page.wait_for_timeout(1700)  # (a refresh: More stays as the person left it)
        return shut, await page.evaluate(_HOME)

    shut, opened = _look(srv, monkeypatch, _state("state-stops.json"), body)
    assert shut["order"] == ["next", "waits", "needs", "done", "work", "more"], shut
    assert shut["inMore"] == ["offer", "start", "tiles", "week"] and not shut["open"], shut
    assert "common question" in shut["moreSaid"] and "common question" not in shut["notices"], shut
    assert shut["pills"] == [], shut  # (the number waiting is Next's and the menu's to say)
    assert set(shut["main"]) == {"Start", "Submit"}, shut
    assert opened["open"] and opened["order"][-4:] == ["tiles", "week", "offer", "start"], opened


@needs_browser
def test_needs_you_shows_five_in_turn_order_and_the_rest_on_a_press(srv, job_apply_home, monkeypatch):
    state = _state("state-stops.json")
    shown = """() => [...document.querySelectorAll('#needs > .task')].filter((t) => !t.hidden)
        .map((t) => Number(t.dataset.task))"""

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        turns = await page.evaluate("() => turns().filter((t) => t.group !== 'filled').map((t) => t.job)")
        every = await page.evaluate(
            "() => [...document.querySelectorAll('#needs > .task')].map((t) => +t.dataset.task)")
        first = await page.evaluate(shown)
        said = await page.inner_text("#needs-more")
        await page.focus("#needs-more")
        await page.keyboard.press("Enter")
        focus = await page.evaluate("() => Number(document.activeElement.closest('.task')?.dataset.task)")
        await page.wait_for_timeout(1700)  # (a refresh)
        return turns, every, first, said, focus, await page.evaluate(shown), await page.is_hidden("#needs-more")

    turns, every, first, said, focus, then, gone = _look(srv, monkeypatch, state, body)
    assert every[:len(turns)] == turns and first == turns[:5], (turns, every, first)
    assert said == f"Show {len(every) - 5} more" and focus == every[5], (said, focus)
    assert then == every and gone, (then, gone)


@needs_browser
@pytest.mark.parametrize("walk", ["passOn = {at: ID}", "botRound = true; botShown = ID"], ids=["start", "round"])
def test_the_job_start_or_a_round_is_at_is_always_shown(srv, job_apply_home, monkeypatch, walk):
    async def body(page):
        await page.wait_for_selector("#needs > .task")
        # (one call: no refresh between the walk set and the look)
        return await page.evaluate("""(walk) => {
            const last = toPass().filter((t) => t.group === 'look').pop().job;
            eval(walk.replace('ID', last)); foldNeeds();
            const card = document.querySelector(`#needs > .task[data-task="${last}"]`);
            return [!card.hidden, [...document.querySelectorAll('#needs > .task')].filter((t) => !t.hidden).length];
        }""", walk)

    assert _look(srv, monkeypatch, _state("state-stops.json"), body) == [True, 6]


@needs_browser
def test_with_autopilot_on_only_start_and_submit_keep_the_main_colour(srv, job_apply_home, monkeypatch):
    from test_home_autopilot import _on

    async def body(page):
        await page.click("#next [data-act=ap-see]")
        await page.wait_for_selector("#needs > .task", state="visible")
        seen = await page.evaluate(_HOME)
        return seen, await page.locator("#needs > .task[hidden]").count()

    seen, hidden = _look(srv, monkeypatch, _on(), body)
    assert set(seen["main"]) == {"Start", "Submit"} and hidden == 0 and "more" not in seen["order"], (seen, hidden)


@needs_browser
def test_getting_started_ticks_what_to_look_for_with_kinds_of_work_alone(srv, job_apply_home, monkeypatch):
    state = _state("state-openings.json")
    state["area"] = {**(state.get("area") or {}), "titles": [], "kinds": ["store"], "places": ["Phoenix, AZ"]}

    async def body(page):
        return await page.evaluate("() => startLines()[1].done")

    assert _look(srv, monkeypatch, state, body) is True


@needs_browser
@pytest.mark.parametrize("auto", [False, True], ids=["off", "on"])
def test_the_apply_bar_says_you_press_submit_in_one_line(srv, job_apply_home, monkeypatch, auto):
    state = _state("state-openings.json")
    state["settings"] = {**state["settings"], "auto_submit": auto, "dry_run": False, "tailor_resumes": False,
                         "cover_letters": False}
    state["standalone"] = False

    async def body(page):
        return [await page.evaluate(f"document.getElementById('{i}').textContent")
                for i in ("auto-hint", "tailor-hint", "letters-hint")]

    said = _look(srv, monkeypatch, state, body)
    if auto:
        assert said[0].startswith("On: ") and all(s.startswith("Off: ") for s in said[1:]), said
    else:
        assert said == ["You press Submit for each one.", "", ""], said


@needs_browser
def test_a_running_search_has_no_greyed_button(srv, job_apply_home, monkeypatch):
    state = copy.deepcopy(_state("state-openings.json"))
    state["search"] = {**state["search"], "status": "running", "started": 1000.0}

    async def body(page):
        return await page.is_hidden("#find"), await page.is_visible("#stop-search")

    assert _look(srv, monkeypatch, state, body) == (True, True)

"""Home's "Next" card: the one thing most worth doing now, in a sentence and one button that goes there. It reads only
the page's state (first run, checks, stops, ready jobs, work, search, openings), first rule that applies wins, and its
button only shows a card, or presses a button the page already has (Set up, Find jobs, Carry on). Each test opens the
real page on a made-up state (Desk.state replaced): made-up employers only."""

import copy

import pytest
from conftest import browser_available
from test_desk_cards import _state
from test_desk_home import _canned_desk, _on_canned_page

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

_RUN = {"title": "Technician", "reason": "Waiting.", "code": "", "blocking": False, "captcha": False,
        "left_at_restart": False, "questions": [], "log": [], "log_at": [], "went_in": None}


def _opening(i: int, company: str, run: dict | None = None, **more) -> dict:
    """One opening of the openings fixture's shape (its first), with a run of `run`'s shape if given."""
    row = copy.deepcopy(_state("state-openings.json")["listings"][0])
    row.update(url=f"https://careers.example.com/{i}", title="Technician", company=company, job_id=100 + i, run=None,
               **more)
    if run:
        row["run"] = {**_RUN, "job_id": 100 + i, "company": company, "paused_at": 1000.0 + i, **run}
    return row


def _desk_state(runs: list[dict] | None = None, openings: int = 0, **top) -> dict:
    """A quiet desk's state (a finished profile, a search that found `openings`), with a job per run given."""
    state = copy.deepcopy(_state("state-stops.json"))
    state["profile"].update(missing=[], first_run=False)
    state["profile"].pop("problem", None)
    state["settings"].update(troubleshoot=False)
    state.update({"profile_problem": None, "tailoring": 0, "queued": [], "paused": False, "restored": None,
                  "applications": [], "others": [], **top})
    state["search"].update(status="done", at=1792350000.0, error=None)
    rows = [_opening(i, f"Example Open {i}") for i in range(openings)]
    rows += [_opening(openings + i, f"Example Job {i}", run) for i, run in enumerate(runs or [])]
    state["listings"] = rows
    return state


_READ = """() => { const c = document.getElementById('next');
  return {shown: !c.hidden && !!c.getClientRects().length, said: c.querySelector('#next-said').innerText.trim(),
    buttons: [...c.querySelectorAll('button, a.btn')]
      .map((b) => [b.innerText.trim(), b.dataset.act || b.getAttribute('href')]),
    first: c === document.querySelector('#content .page:not([hidden]) > *:not([hidden])')}; }"""


def _next(srv, monkeypatch, state: dict, body=None):
    desk = _canned_desk(srv, monkeypatch, state)

    async def read(page):
        await page.wait_for_selector("#next:not([hidden]) #next-said:not(:empty)")
        out = await page.evaluate(_READ)
        if body:
            out["after"] = await body(page)
        return out

    return _on_canned_page(desk, "home", read)


def test_first_run_says_set_up_and_beats_everything(srv, job_apply_home, monkeypatch):
    state = _desk_state([{"status": "needs_you", "need": "bot_check"}, {"status": "ready"}], 3)
    state["profile"].update(first_run=True, missing=["name", "email"])
    seen = _next(srv, monkeypatch, state)
    assert seen["shown"] and seen["first"], seen
    assert seen["said"].startswith("Set up your profile"), seen
    assert seen["buttons"] == [["Set up", "setup"]], seen


def test_a_first_visits_welcome_is_the_one_set_up_button_on_home(srv, job_apply_home, monkeypatch):
    """A first run with nothing tried yet: the welcome card's Set up is the only button Home shows for it (Next, which
    would say the same, stays hidden); once the person has a job begun, Next comes back."""
    state = _desk_state(openings=2)
    state["profile"].update(first_run=True, missing=["name", "email"])

    async def read(page):
        await page.wait_for_selector(".welcome:not([hidden])")
        await page.wait_for_selector("#tiles", state="hidden")
        return await page.evaluate("""() => [...document.querySelectorAll('[data-pages=home] [data-act=setup]')]
          .filter((b) => b.getClientRects().length).map((b) => b.innerText.trim())""")

    assert _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", read) == ["Set up, about 5 minutes"]
    begun = _desk_state([{"status": "ready"}])
    begun["profile"].update(first_run=True, missing=["name", "email"])
    seen = _next(srv, monkeypatch, begun)
    assert seen["shown"] and seen["buttons"] == [["Set up", "setup"]], seen


def test_a_profile_missing_things_says_finish_it(srv, job_apply_home, monkeypatch):
    state = _desk_state([{"status": "ready"}])
    state["profile"].update(missing=["phone"])
    seen = _next(srv, monkeypatch, state)
    assert seen["said"] == "Your profile is missing 1 thing. Finish it so the desk can fill applications.", seen
    assert seen["buttons"] == [["Finish your profile", "setup"]], seen


def test_a_profile_that_cannot_be_read_goes_to_settings_not_to_setup(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "ready"}], profile_problem="line 3: bad indent"))
    assert seen["said"].startswith("Your profile can't be read"), seen
    assert seen["buttons"] == [["Open Settings", "#settings/profile"]], seen


def test_one_check_waiting_goes_to_its_card(srv, job_apply_home, monkeypatch):
    async def after(page):
        await page.click("#next button")
        await page.wait_for_function("document.activeElement && document.activeElement.closest('.task')")
        return await page.evaluate("""() => { const t = document.activeElement.closest('.task');
          return [t.querySelector('h3 .small').innerText, !t.querySelector('[data-body]').hidden]; }""")

    seen = _next(srv, monkeypatch, _desk_state([{"status": "needs_you", "need": "bot_check"}], 2), after)
    assert seen["said"] == "A check is waiting for you at Example Job 0.", seen
    assert seen["buttons"] == [["Show it", "next-show"]], seen
    assert seen["after"] == ["· Example Job 0", True], seen


def test_several_checks_are_counted_and_a_captcha_counts_as_one(srv, job_apply_home, monkeypatch):
    runs = [{"status": "needs_you", "need": "bot_check"}, {"status": "needs_you", "need": "captcha"}]
    seen = _next(srv, monkeypatch, _desk_state(runs))
    assert seen["said"] == "2 checks are waiting for you.", seen
    assert seen["buttons"] == [["Show the first", "next-show"]], seen


def test_a_check_beats_a_question_and_a_ready_job(srv, job_apply_home, monkeypatch):
    runs = [{"status": "ready"}, {"status": "needs_you", "need": "questions"},
            {"status": "needs_you", "need": "bot_check"}]
    seen = _next(srv, monkeypatch, _desk_state(runs))
    assert seen["said"].startswith("A check is waiting"), seen


def test_a_question_a_sign_in_or_a_code_names_the_job_or_counts(srv, job_apply_home, monkeypatch):
    one = _next(srv, monkeypatch, _desk_state([{"status": "needs_you", "need": "questions"}]))
    assert one["said"] == "Technician at Example Job 0 needs you.", one
    assert one["buttons"] == [["Show it", "next-show"]], one
    runs = [{"status": "needs_you", "need": n} for n in ("questions", "sign_in", "email_code")]
    many = _next(srv, monkeypatch, _desk_state(runs))
    assert many["said"] == "3 applications need you.", many
    assert many["buttons"] == [["Show the first", "next-show"]], many


def test_a_job_waiting_for_the_desks_own_retry_is_not_the_persons_to_do(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "needs_you", "need": "site_error", "retry_at": 9e9}], 2))
    assert seen["said"] == "2 openings match. Pick the ones to apply to.", seen


def test_a_question_beats_a_ready_job(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "ready"}, {"status": "needs_you", "need": "questions"}]))
    assert seen["said"].endswith("needs you."), seen


def test_ready_jobs_say_look_over_and_submit_and_only_show_the_card(srv, job_apply_home, monkeypatch):
    async def after(page):
        await page.click("#next button")
        await page.wait_for_function("document.activeElement && document.activeElement.closest('#done .task')")
        return await page.evaluate("document.querySelectorAll('#done .task').length")

    one = _next(srv, monkeypatch, _desk_state([{"status": "ready"}], 2), after)
    assert one["said"] == "1 application is ready for you to look over and submit.", one
    assert one["buttons"] == [["Show it", "next-show"]], one
    assert one["after"] == 1
    many = _next(srv, monkeypatch, _desk_state([{"status": "ready"}, {"status": "needs_you", "need": "your_submit"}]))
    assert many["said"] == "2 applications are ready for you to look over and submit.", many
    assert many["buttons"] == [["Show the first", "next-show"]], many


def test_a_job_to_check_whether_it_went_in_is_said_that_way(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "needs_you", "need": "check_submit"}]))
    assert seen["said"] == "1 application needs you to check whether it went in.", seen


def test_troubleshooting_never_says_submit(srv, job_apply_home, monkeypatch):
    state = _desk_state([{"status": "ready"}])
    state["settings"]["troubleshoot"] = True
    seen = _next(srv, monkeypatch, state)
    assert seen["said"] == "1 application is filled. Troubleshooting is on, so nothing is sent.", seen


def test_jobs_being_filled_make_a_quiet_line_with_no_button(srv, job_apply_home, monkeypatch):
    runs = [{"status": "running"}, {"status": "queued"}, {"status": "queued"}]
    seen = _next(srv, monkeypatch, _desk_state(runs, 2))
    assert seen["said"] == "The desk is filling 3 applications. Nothing needs you right now.", seen
    assert seen["buttons"] == [], seen
    one = _next(srv, monkeypatch, _desk_state([{"status": "running"}]))
    assert one["said"] == "The desk is filling 1 application. Nothing needs you right now.", one


def test_a_ready_job_beats_work_going_on(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "running"}, {"status": "ready"}]))
    assert seen["said"].startswith("1 application is ready"), seen


def test_a_paused_queue_offers_the_existing_carry_on(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "queued"}, {"status": "queued"}], paused=True))
    assert seen["said"] == "The queue is paused with 2 waiting.", seen
    assert seen["buttons"] == [["Carry on with the queue", "resume"]], seen


def test_a_search_under_way_is_said_quietly(srv, job_apply_home, monkeypatch):
    state = _desk_state()
    state["search"].update(status="running", started=1792350000.0)
    seen = _next(srv, monkeypatch, state)
    assert seen["said"] == "The desk is looking for jobs. Nothing needs you right now.", seen
    assert seen["buttons"] == [], seen


def test_no_openings_yet_says_find_jobs(srv, job_apply_home, monkeypatch):
    state = _desk_state()
    state["search"].update(at=None)
    seen = _next(srv, monkeypatch, state)
    assert seen["said"] == "You haven't looked for jobs yet.", seen
    assert seen["buttons"] == [["Find jobs", "find"]], seen


def test_a_search_that_found_nothing_or_failed_says_so(srv, job_apply_home, monkeypatch):
    empty = _next(srv, monkeypatch, _desk_state())
    assert empty["said"] == "The last search found no openings.", empty
    assert empty["buttons"] == [["Find jobs", "find"]], empty
    state = _desk_state()
    state["search"].update(status="failed", error="HTTP 500")
    failed = _next(srv, monkeypatch, state)
    assert failed["said"] == "The last search didn't finish.", failed
    assert failed["buttons"] == [["Find jobs", "find"]], failed


def test_a_check_beats_no_openings(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "needs_you", "need": "bot_check"}], 0))
    assert seen["said"].startswith("A check is waiting"), seen


def test_openings_listed_and_none_queued_go_to_openings(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state(openings=4))
    assert seen["said"] == "4 openings match. Pick the ones to apply to.", seen
    assert seen["buttons"] == [["Go to Openings", "#openings"]], seen
    one = _next(srv, monkeypatch, _desk_state(openings=1))
    assert one["said"] == "1 opening matches. Pick the ones to apply to.", one


def test_openings_already_tried_or_turned_down_are_not_counted(srv, job_apply_home, monkeypatch):
    state = _desk_state([{"status": "submitted"}], 2)
    state["listings"][0]["not_interested"] = "2026-10-10"
    seen = _next(srv, monkeypatch, state)
    assert seen["said"] == "1 opening matches. Pick the ones to apply to.", seen


def test_otherwise_it_says_all_caught_up(srv, job_apply_home, monkeypatch):
    seen = _next(srv, monkeypatch, _desk_state([{"status": "submitted"}]))
    assert seen["said"] == "You're all caught up. The desk tells you when something needs you.", seen
    assert seen["buttons"] == [], seen

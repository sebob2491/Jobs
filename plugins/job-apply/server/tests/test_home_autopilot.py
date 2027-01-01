"""Home with autopilot on: a status page. The line says what is wrong and offers its one thing, "Your part" holds the
only main-coloured button, and under it what was sent, what came back and what wasn't applied to. With it off Home is
as it was. Made-up employers only."""

import copy
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_autopilot import wanted
from test_desk_cards import _state
from test_desk_home import _canned_desk, _on_canned_page

from job_apply import picks
from job_apply.autopilot import _hidden
from job_apply.desk import Desk

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


_OFFERED = "#ap-said button, #ap-said a, #ap-acts button, #ap-acts a"


def _ago(days: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _on(state: dict | None = None, **ap) -> dict:
    """The stopped jobs' canned state with autopilot on."""
    state = state or _state("state-stops.json")
    state["settings"] = {**state["settings"], "autopilot": True, "manage_accounts_chosen": True}
    state["autopilot"] = {"on": True, "running": False, "why_not": "", "why_code": "", "waits": "", "next": None,
                          "today": {"sent": 0, "filling": 0, "queued": 0, "waiting": 0}, "cap": 10, "cap_why": "",
                          "sending": "yes", "last": None, "left_out": [], **ap}
    state["let_go"] = []
    for name in ("mail_problem", "profile_problem", "queue_note", "restored", "vault_problem", "answers_problem",
                 "tracker_problem"):
        state[name] = None
    state["profile"] = {**state["profile"], "missing": [], "gaps": []}
    state["search"] = {"status": "done", "at": state["search"].get("at")}
    return state


def _why(code: str, said: str) -> dict:
    return {"why_code": code, "why_not": said}


def _with(key: str, value):
    def change(state):
        state[key] = value
    return change


def _missing(state):
    state["profile"]["missing"] = ["personal.phone"]
    state["autopilot"].update(_why("missing", "Your profile is missing: a phone number. Add it in Settings."))


def _setting_up(state):
    state["profile"]["setup_left"] = [7]
    state["autopilot"].update(_why("setup", "Setting up isn't finished, so autopilot waits. It asks what the desk may "
                                            "do for you."))


def _restored(state):
    state["restored"], state["paused"] = "2 jobs are back in the queue after a restart.", True
    state["autopilot"].update(_why("paused", "Paused. Press Carry on with the queue to let autopilot work."))


def _elsewhere(state):
    state["queue_note"] = "Another Job Desk keeps the queue."
    state["autopilot"].update(_why("elsewhere", "Another Job Desk on this computer keeps the queue."))


def _search_failed(state):
    state["search"] = {"status": "failed", "error": "OSError: no route"}


# (the change to the state, what the line says, the name of the one thing it offers or "")
_STOPPED = {
    "profile missing": (_missing, "Your profile is missing: a phone number", "Finish your profile"),
    "setup not finished": (_setting_up, "Setting up isn't finished, so autopilot waits", "Finish setting up"),
    "profile unreadable": (_with("profile_problem", "line 3."), "your profile can't be read: line 3.", ""),
    "inbox refused its login": (_with("mail_problem", "The inbox refused the login"), "the inbox refused the login",
                                ""),
    "queue came back paused": (_restored, "2 jobs are back in the queue", "Carry on with the queue"),
    "another desk keeps the queue": (_elsewhere, "Another Job Desk keeps the queue.", ""),
    "search failed": (_search_failed, "the search didn't finish", ""),
    "practice mode": (lambda s: s["autopilot"].update(_why("practice",
                                                          "Practice mode is on, so autopilot does nothing.")),
                      "not running. Practice mode is on", "Open Settings"),
    "updating": (lambda s: s["autopilot"].update(_why("updating", "The desk is updating.")), "The desk is updating.",
                 ""),
    "sending stopped": (lambda s: s["autopilot"].update(sending="stopped: 3 sends had no confirmation"),
                        "Autopilot has stopped sending: 3 sends had no confirmation", ""),
}


@needs_browser
@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("way", list(_STOPPED))
def test_the_line_says_what_is_wrong_and_offers_its_one_thing(srv, job_apply_home, monkeypatch, way, width):
    change, said, button = _STOPPED[way]
    state = _on()
    change(state)

    async def body(page):
        await page.set_viewport_size({"width": width, "height": 900})
        await page.wait_for_selector("#ap-line:not([hidden])")
        return (await page.inner_text("#ap-said"), await page.locator(_OFFERED).all_inner_texts(),
                await page.is_hidden("#ap-more-btn"), await page.inner_text("#notices"),
                await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    line, acts, one, notices, fits = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert said in line, line
    if button:
        assert acts == [button], acts
    assert one and said not in notices and fits, (line, notices, fits)


@needs_browser
def test_more_than_one_problem_shows_the_first_and_opens_the_rest(srv, job_apply_home, monkeypatch):
    state = _on()
    state["mail_problem"], state["vault_problem"] = "Inbox trouble", "Vault trouble"
    state["answers_problem"] = "bad line"

    async def body(page):
        first = await page.inner_text("#ap-said")
        more = await page.inner_text("#ap-more-btn")
        shut = await page.is_hidden("#ap-more")
        await page.focus("#ap-more-btn")
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(1700)  # (a refresh)
        return first, more, shut, await page.inner_text("#ap-more"), await page.evaluate("document.activeElement.id")

    first, more, shut, rest, focus = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert "Inbox trouble" in first and more == "2 more problems" and shut
    assert "Vault trouble" in rest and "bad line" in rest and focus == "ap-more-btn", (rest, focus)


@needs_browser
def test_your_part_holds_the_only_main_button_and_see_them_shows_the_cards(srv, job_apply_home, monkeypatch):
    async def body(page):
        await page.wait_for_selector("#next [data-act=ap-see]")
        seen = {"h": await page.inner_text("#next-h"), "said": await page.inner_text("#next-said"),
                "cols": await page.is_hidden("#home-cols"), "tiles": await page.is_hidden("#tiles"),
                "week": await page.is_hidden("#week-btn"),
                "primary": await page.evaluate("""() => [...document.querySelectorAll('main button, main a')]
                    .filter((b) => b.checkVisibility() && /primary/.test(b.className)).map((b) => b.innerText)"""),
                "nums": await page.inner_text("#ap-nums")}
        await page.focus("#next [data-act=ap-see]")
        await page.keyboard.press("Enter")
        await page.wait_for_selector("#needs > .task", state="visible")
        await page.wait_for_timeout(1700)  # (a refresh)
        seen["shown"] = await page.is_visible("#home-cols"), await page.inner_text("#next [data-act=ap-see]")
        seen["focus"] = await page.evaluate("document.activeElement.dataset.act")
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, _on()), "home", body)
    assert seen["h"] == "Your part" and "need" in seen["said"], seen
    assert seen["cols"] and seen["tiles"] and seen["week"] and seen["primary"] == ["Start"], seen
    assert "Sent today" in seen["nums"] and "Waiting for you" in seen["nums"], seen
    assert seen["shown"] == (True, "Hide them") and seen["focus"] == "ap-see", seen


@needs_browser
def test_nothing_waiting_says_so(srv, job_apply_home, monkeypatch):
    state = _on()
    state["current"], state["queued"] = None, []
    state["listings"] = [{**r, "run": None} for r in state["listings"]]

    async def body(page):
        return (await page.inner_text("#next-said"), await page.locator("#next button").count(),
                await page.is_hidden("#home-cols"))

    said, buttons, hidden = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    # (jobs done with are still there to see, an Undo among them)
    assert said == "Nothing needs you." and hidden and buttons <= 1, (said, buttons)


def _done_state() -> dict:
    state = _on()
    apps = [{"id": 900 + n, "title": f"Technician {n}", "company": f"Sent {n}", "url": f"https://example.com/s{n}",
             "status": "applied", "applied_at": _ago(n), "updated_at": _ago(n), "location": "Tempe, AZ",
             "group": "waiting", "last_heard": None, "emails": 0, "follow_up_due": None, "by": "autopilot"}
            for n in range(7)]
    apps[1].update(last_heard={"category": "interview", "received_at": _ago(1), "day": _ago(1)[:10], "summary": "x"},
                   status="interviewing", emails=1)
    apps[2].update(last_heard={"category": "confirmation", "received_at": _ago(1), "day": None, "summary": "x"})
    apps[3].update(last_heard={"category": "rejection", "received_at": _ago(20), "day": None, "summary": "x"})
    state["applications"] = apps
    left = [("within_miles", 3), ("min_pay", 2), ("unread", 1)]
    state["autopilot"]["left_out"] = [{"title": f"Job {code} {i}", "company": "Left Co",
                                       "url": f"https://example.com/{code}{i}", "code": code}
                                      for code, n in left for i in range(n)]
    state["settings"].update(within_miles=25, min_pay=45000)
    state["let_go"] = [{"job_id": 55, "title": "Operator", "company": "Gone Co", "url": "https://example.com/g",
                        "at": _ago()}]
    return state


@needs_browser
def test_what_was_sent_what_came_back_and_what_was_not_applied_to(srv, job_apply_home, monkeypatch):
    async def body(page):
        await page.wait_for_selector("#ap-reasons li")
        seen = {"sent": await page.locator("#ap-sent li .what").all_inner_texts(),
                "all": await page.inner_text("#ap-sent li:last-child"),
                "replies": await page.locator("#ap-replies li .what").all_inner_texts(),
                "total": await page.inner_text("#ap-total"),
                "reasons": await page.locator("#ap-reasons summary").all_inner_texts()}
        await page.click("#ap-reasons summary >> nth=0")
        await page.wait_for_timeout(1700)
        seen["open"] = await page.locator("#ap-reasons details[open] li").count()
        seen["miles"] = await page.get_attribute("#ap-reasons [data-within='25']", "aria-pressed")
        seen["pay"] = await page.input_value("#ap-min-pay")
        seen["back"] = await page.locator("#ap-reasons [data-job-act=unskip]").inner_text()
        await page.click("[data-act=ap-row]")
        await page.wait_for_function("document.body.dataset.page === 'applications'")
        seen["row"] = await page.evaluate("document.activeElement.closest('li').dataset.key")
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, _done_state()), "home", body)
    assert len(seen["sent"]) == 5 and seen["sent"][0].startswith("Technician 0 at Sent 0, Tempe, AZ"), seen
    assert "by autopilot" in seen["sent"][0] and seen["all"] == "All 7 applications", seen
    assert len(seen["replies"]) == 1 and seen["replies"][0].startswith("Sent 1: interview"), seen
    total = "6 openings: too far (3), pays less than you asked for (2), posting not read (1)."
    assert seen["total"].startswith(total), seen
    assert seen["reasons"] == ["Too far (3)", "Pays less than you asked for (2)", "Posting not read (1)"], seen
    assert (seen["open"], seen["miles"], seen["pay"], seen["back"]) == (3, "true", "45,000", "Put it back"), seen
    assert seen["row"] == "app901", seen


@needs_browser
def test_sent_today_is_the_persons_own_day(srv, job_apply_home, monkeypatch):
    """A day kept alone ("2026-12-31") is that day wherever the person is, and a time kept without a zone is UTC: west
    of it, the one read as the evening before and the other as the day after."""
    state = _done_state()
    state["applications"][0]["applied_at"] = "2026-12-31"
    state["applications"][1]["applied_at"] = "2026-12-31T03:00:00"  # (8 PM on the 30th in Phoenix)
    state["applications"][2]["applied_at"] = "2026-12-29T18:00:00+00:00"
    state["applications"] = state["applications"][:3]
    desk = _canned_desk(srv, monkeypatch, state)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(timezone_id="America/Phoenix")
                await page.clock.set_fixed_time(datetime(2026, 12, 31, 20, tzinfo=timezone.utc))
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#ap-sent li .what")
                out = (await page.inner_text("#ap-nums li:first-child"),
                       await page.locator("#ap-sent li .what .small").all_inner_texts())
                await browser.close()
                return out
        finally:
            await desk.stop()

    today, days = run(go())
    assert today == "1Sent today", today
    assert [d.split("\u00b7")[1].strip() for d in days] == ["today", "Dec 30", "Dec 29"], days


@needs_browser
def test_the_common_questions_are_said_where_they_stop_jobs(srv, job_apply_home, monkeypatch):
    state = _on()
    state["bank"] = [{"question": "Can you work weekends?", "answer": "", "choices": ["Yes", "No"]},
                     {"question": "Can you lift 50 pounds?", "answer": None, "choices": ["Yes", "No"]}]
    state["facts"] = []

    async def body(page):
        return await page.inner_text("#next-common")

    said = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert said.startswith("2 common questions are unanswered. Each answer is one stop fewer."), said


@needs_browser
def test_with_autopilot_off_home_is_as_it_was(srv, job_apply_home, monkeypatch):
    state = _state("state-stops.json")

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        await page.evaluate("() => { document.getElementById('home-more').open = true; }")  # (jobs wait)
        return [await page.is_visible("#tiles"), await page.is_visible("#home-cols"), await page.is_hidden("#ap-home"),
                await page.inner_text("#next-h"), await page.locator("[data-act=ap-see]").count()]

    assert _on_canned_page(_canned_desk(srv, monkeypatch, copy.deepcopy(state)), "home", body) == [
        True, True, True, "Next", 0]


@needs_browser
def test_the_pass_leaves_the_cards_on_show(srv, job_apply_home, monkeypatch):
    """Start walks the cards, so they show while it does."""

    async def body(page):
        await page.click("#next [data-act=start-all]")
        await page.wait_for_selector("#home-cols", state="visible")
        return await page.is_visible("#home-cols")

    desk = _canned_desk(srv, monkeypatch, _on())

    async def nothing(job_id):
        return True
    desk.applier.focus = nothing
    assert _on_canned_page(desk, "home", body)


def test_the_pass_records_what_the_filters_hid_without_changing_what_it_picks():
    rows = [{"url": f"https://example.com/{n}", "title": f"Job {n}", "company": f"Co {n}",
             "miles": {"miles": miles, "sure": True},
             "fit": {"recommended": True}} for n, miles in enumerate([3, 80, 90])]
    settings = {"within_miles": 25}
    assert [r["url"] for r in picks.recommended(rows, settings, "")] == ["https://example.com/0"]
    assert [(h["url"], h["code"]) for h in _hidden(rows, settings, "")] == [
        ("https://example.com/1", "within_miles"), ("https://example.com/2", "within_miles")]


def test_left_out_is_todays_pass_alone_and_applications_say_who_sent_them(srv, job_apply_home):
    wanted(job_apply_home)
    desk = Desk(srv)
    desk.autopilot.on = True
    record = {"day": desk.autopilot._day().isoformat(), "began": time.time(),
              "hidden": [{"url": "u1", "code": "min_pay"}], "skipped": [{"url": "u2", "code": "unread"}]}
    desk.autopilot._write(record)
    assert [(r["url"], r["code"]) for r in desk.state()["autopilot"]["left_out"]] == [
        ("u1", "min_pay"), ("u2", "unread")]
    assert "hidden" not in desk.state()["autopilot"]["last"] and "skipped" not in desk.state()["autopilot"]["last"]
    desk.autopilot._write({**record, "day": "2000-01-01"})
    assert desk.state()["autopilot"]["left_out"] == []
    t = srv.tracker()
    ids = [t.upsert({"url": f"https://example.com/{n}", "title": "T", "company": f"C{n}"})[0]["id"] for n in range(2)]
    t.take(ids[0], time.time())
    t.may_press(ids[0], "autopilot", 10, 2, time.time())
    t.pressed(ids[0], "confirmed")
    for job_id in ids:
        t.update(job_id, status="applied")
    by = {a["id"]: a.get("by") for a in desk.state()["applications"]}
    assert by == {ids[0]: "autopilot", ids[1]: None}, by


# ------------------------------------------------- what the review of 0.4.96 found
@needs_browser
@pytest.mark.parametrize("trouble", ["note", "piled", "stopped"])
def test_a_problem_leaves_what_autopilot_does_and_its_pause_on_show(srv, job_apply_home, monkeypatch, trouble):
    """One stale warning took Pause, Run now and why nothing is sent off Home, for as long as it stood."""
    state = _on(sending="first one to check", cap_why="It takes 5 a day just now.")
    state["mail_problem"] = "Inbox trouble"
    if trouble == "piled":
        state["autopilot"].update(_why("piled", "25 wait for you, so it picks no more."))
    elif trouble == "stopped":
        state["autopilot"]["sending"] = "stopped: 3 sends had no confirmation"

    async def body(page):
        await page.wait_for_selector("#ap-line:not([hidden])")
        return (await page.inner_text("#ap-said"), await page.inner_text("#ap-note"),
                await page.locator("#ap-acts button").all_inner_texts())

    said, note, acts = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert "It takes 5 a day just now." in note, note
    if trouble == "piled":
        assert "25 wait for you" in note, note
    else:
        assert "Autopilot is on." in note and acts == ["Pause", "Run now"], (note, acts)
    assert ("until you have checked a first one" in note) == (trouble != "stopped"), note
    assert ("stopped sending" in said) == (trouble == "stopped") and "stopped sending" not in note, (said, note)


@needs_browser
@pytest.mark.parametrize("shape", [{"status": "skipped"}, {"status": "running"},
                                   {"status": "needs_you", "need": "stuck", "retry_at": 4e9}])
def test_a_job_that_needs_nothing_can_still_be_seen(srv, job_apply_home, monkeypatch, shape):
    """One just skipped (its Undo), one being filled, one the desk tries again by itself (its Try now)."""
    state = _on()
    state["current"], state["queued"], state["others"] = None, [], []
    state["listings"] = [r for r in state["listings"] if r.get("run")][:1]
    state["listings"][0]["run"].update({"blocking": False, "retry_at": 0, "questions": [], **shape})

    async def body(page):
        said = await page.inner_text("#next-said")
        await page.click("#next [data-act=ap-see]")
        await page.wait_for_selector("#home-cols", state="visible")
        await page.click("#ap-sent-h")
        await page.wait_for_timeout(1700)  # (a refresh, the keyboard elsewhere)
        return said, await page.is_visible("#home-cols")

    assert _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body) == ("Nothing needs you.", True)


def _less(state, gone=lambda r: False, code=""):
    """Today's list without some of its openings, or with 4 more of one reason."""
    kept = [r for r in state["autopilot"]["left_out"] if not gone(r)]
    more = [{**r, "url": f"{r['url']}-{n}"} for r in kept if r["code"] == code for n in (1, 2)]
    state["autopilot"]["left_out"] = kept + more


@needs_browser
def test_a_reason_opened_keeps_the_keyboard_as_its_openings_change(srv, job_apply_home, monkeypatch):
    state = _done_state()

    async def body(page):
        await page.focus("[data-reason-head=min_pay]")
        await page.keyboard.press("Enter")
        await page.keyboard.press("Tab")
        on = await page.evaluate("document.activeElement.dataset.left")
        await page.wait_for_timeout(1700)
        still = await page.evaluate("document.activeElement.dataset.left")
        _less(state, lambda r: r["url"] == on)
        await page.wait_for_function("document.querySelector('[data-reason-head=min_pay]').innerText.includes('(1)')")
        return (on, still, await page.evaluate("document.activeElement.dataset.reasonHead"),
                await page.locator("details[open]").count())

    on, still, then, shown = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert on and still == on and then == "min_pay" and shown == 1, (on, still, then, shown)


@needs_browser
@pytest.mark.parametrize("change", ["grows", "empties"])
def test_a_figure_half_typed_is_never_saved_by_the_list_changing(srv, job_apply_home, monkeypatch, change):
    """Its box moved or hidden, the browser called the 38 of a 38000 finished, and autopilot picked by $38 a year."""
    state = _done_state()

    async def body(page):
        saved = []
        page.on("request", lambda r: saved.append(r.post_data_json) if r.url.endswith("/api/settings") else None)
        await page.focus("#ap-min-pay")
        await page.keyboard.press("Control+a")
        await page.keyboard.type("38")
        _less(state, code="min_pay") if change == "grows" else _less(state, lambda r: True)
        state["let_go"] = state["let_go"] if change == "grows" else []
        await page.wait_for_timeout(1700)
        early = list(saved)
        await page.keyboard.type("000")
        typed = await page.input_value("#ap-min-pay")
        await page.keyboard.press("Tab")
        await page.wait_for_function("""(grows) => grows
            ? document.querySelector('#ap-reasons summary').dataset.reasonHead === 'min_pay'
            : document.querySelector('#ap-not').hidden""", arg=change == "grows")
        return early, typed, saved

    early, typed, saved = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert early == [] and typed == "38000" and saved == [{"min_pay": 38000}], (early, typed, saved)


@needs_browser
def test_a_figure_half_typed_is_not_saved_as_autopilot_is_turned_off_elsewhere(srv, job_apply_home, monkeypatch):
    state = _done_state()

    async def body(page):
        saved = []
        page.on("request", lambda r: saved.append(r.post_data_json) if r.url.endswith("/api/settings") else None)
        await page.focus("#ap-min-pay")
        await page.keyboard.press("Control+a")
        await page.keyboard.type("38")
        state["autopilot"]["on"] = False
        await page.wait_for_selector("#ap-home", state="hidden")
        await page.wait_for_timeout(300)
        return saved

    assert _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body) == []


@needs_browser
def test_put_it_back_leaves_the_keyboard_somewhere(srv, job_apply_home, monkeypatch):
    state = _done_state()
    state["let_go"].append({**state["let_go"][0], "job_id": 56, "title": "Picker"})
    desk = _canned_desk(srv, monkeypatch, state)

    async def back(job_id):
        state["let_go"] = [j for j in state["let_go"] if j["job_id"] != job_id]
    monkeypatch.setattr(desk.applier, "unskip", back)

    async def body(page):
        seen = []
        for job_id in (55, 56):
            await page.focus(f"#ap-reasons [data-job='{job_id}']")
            await page.keyboard.press("Enter")
            await page.wait_for_selector(f"#ap-reasons [data-job='{job_id}']", state="detached")
            await page.wait_for_timeout(100)
            seen.append(await page.evaluate("document.activeElement.dataset.job || document.activeElement.id"))
        return seen

    assert _on_canned_page(desk, "home", body) == ["56", "ap-not-h"]

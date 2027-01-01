"""Home's three lists and a job's card as a row that opens (the design's Version C: C2 and C3; its C9 tests 1 to 4).
Each test opens the real page in a browser. Made-up employers only: the repo is public."""

import copy
import json
import time

import pytest
from conftest import browser_available, open_desk, person_browser, press_menu, run
from test_desk import _stopped_desk
from test_desk_cards import _state
from test_pipeline import until

from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

# A card's employer (its heading's words after the "·")
_WHO = "(t) => t.querySelector('h3 .small').innerText.replace('·', '').trim()"
# Each list's cards, in its order, by employer
_LISTS = f"""() => Object.fromEntries(['needs', 'done', 'finished'].map((id) => [id,
  [...document.querySelectorAll(`#${{id}} > .task`)].map({_WHO})]))"""
# Each card's body: shown or not, and its open button's aria-expanded, by employer
_OPEN = f"""() => Object.fromEntries([...document.querySelectorAll('#needs > .task, #done > .task, #finished > .task')]
  .map((t) => [({_WHO})(t), [!t.querySelector('[data-body]').hidden,
                              t.querySelector('[data-open]').getAttribute('aria-expanded')]]))"""


def test_each_list_holds_exactly_its_states_and_the_title_counts_the_first_two(srv, job_apply_home):
    """C9's test 1. Needs you: the jobs stopped for the person on anything but a Submit, in the turn list's order (the
    one holding the queue first, then by kind,
    the longest waiting first), the ones that didn't finish with their kind. Ready to submit: the ready ones, then the
    ones
    stopped on a CAPTCHA, the person's own Submit, a check whether it went in, or a Submit that didn't go. Done this
    visit: sent and skipped. The page's title and the Home menu item count the first two lists together."""
    desk, jobs = _stopped_desk(srv, {
        "Example Failed": dict(status="failed"),
        "Example Questions": dict(status="needs_you", need="questions"),
        "Example Sign In": dict(status="needs_you", need="sign_in"),
        "Example Bot": dict(status="needs_you", need="bot_check"),
        "Example Stuck": dict(status="needs_you", need="stuck"),
        "Example Blocking": dict(status="needs_you", need="email_code", blocking=True),
        "Example Captcha": dict(status="needs_you", need="captcha"),
        "Example Own Submit": dict(status="needs_you", need="your_submit"),
        "Example Ready": dict(status="ready"),
        "Example Check": dict(status="needs_you", need="check_submit"),
        "Example Not Sent": dict(status="needs_you", need="submit_failed"),
        "Example Sent": dict(status="submitted"),
        "Example Skipped": dict(status="skipped"),
        "Example Running": dict(status="running"),
    })
    desk.applier.runs[jobs["Example Stuck"]].paused_at = 500.0  # (the longest waiting of those not holding the queue)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#finished > .task")
                lists = await page.evaluate(_LISTS)
                said = {"title": await page.title(), "menu": await page.inner_text("#nav-home"),
                        "needs": await page.inner_text("#needs-count"), "done": await page.inner_text("#done-count"),
                        "finished-h": await page.inner_text("#finished-h")}
                await browser.close()
                return lists, said
        finally:
            await desk.stop()

    lists, said = run(go())
    assert lists == {
        "needs": ["Example Blocking", "Example Bot", "Example Sign In", "Example Questions", "Example Stuck",
                  "Example Failed"],
        "done": ["Example Ready", "Example Captcha", "Example Own Submit", "Example Check", "Example Not Sent"],
        "finished": ["Example Sent", "Example Skipped"]}, lists
    assert said == {"title": "(11) Needs you · Job Desk", "menu": "11", "needs": "6", "done": "5 to submit",
                    "finished-h": "Done this visit"}, said


def test_empty_lists_say_so_or_hide(srv, job_apply_home, monkeypatch):
    """C2's empty cards: Needs you says "Nothing needs you right now." (the old idle card's id), Ready to submit and
    Done this visit are hidden, and Working on says what to do, with a link to Openings. The old counts are gone.
    (With one application sent: a desk with none and nothing begun is a first run, and shows Getting started alone.)"""
    state = Desk.state
    monkeypatch.setattr(Desk, "state", lambda self: {**state(self), "applications": [_app(1, "2026-11-02T16:00:00+00:00")]})  # noqa: E501
    desk, _ = _stopped_desk(srv, {})

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs #idle-card")
                seen = {"idle": await page.inner_text("#idle-card"),
                        "idle tag": await page.eval_on_selector("#idle-card", "(p) => [p.tagName, p.className]"),
                        "done shown": await page.is_visible("#done-h"),
                        "finished shown": await page.is_visible("#finished-h"),
                        "work": " ".join((await page.inner_text("#work")).split()),
                        "link": await page.get_attribute("#work a", "href"),
                        "counts": await page.locator("#counts, #idle-counts").count(),
                        "title": await page.title()}
                await page.click("#work a")
                await page.wait_for_function("() => document.body.dataset.page === 'openings'")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen == {"idle": "Nothing needs you right now.", "idle tag": ["P", "empty"], "done shown": False,
                    "finished shown": False,
                    "work": "Nothing is being filled. Tick openings and press Apply. Go to Openings",
                    "link": "#openings", "counts": 0, "title": "Job Desk"}, seen


def test_three_cards_start_open_and_four_closed_but_the_one_holding_the_queue(srv, job_apply_home):
    """C9's test 2. With three or fewer jobs in a list every card in it starts open; with more they start closed, except
    one holding the queue. A card the person opens or closes stays so, refreshes or not. Each row has its icon in a
    tinted square, its heading, one line of its sentence, and one button; the chevron says whether it's open."""
    three, _ = _stopped_desk(srv, {"Example A": dict(status="needs_you", need="questions"),
                                   "Example B": dict(status="needs_you", need="sign_in"),
                                   "Example C": dict(status="needs_you", need="stuck")})
    four, jobs = _stopped_desk(srv, {"Example A": dict(status="needs_you", need="questions"),
                                     "Example B": dict(status="needs_you", need="sign_in", blocking=True),
                                     "Example C": dict(status="needs_you", need="stuck"),
                                     "Example D": dict(status="needs_you", need="tailor")})

    async def look(desk, press: int | None = None):
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#needs > .task [data-open][aria-expanded]")
                seen = {"open": await page.evaluate(_OPEN)}
                seen["rows"] = await page.evaluate("""() => [...document.querySelectorAll('#needs > .task')]
                  .map((t) => {
                    const row = t.querySelector('.trow');
                    return [row.querySelector('.itico').className, row.querySelector('.itico use').getAttribute('href'),
                            row.querySelector('.acts button:not([data-open])').innerText,
                            !!row.querySelector('h3 .pill'), row.querySelector('.tline').innerText,
                            row.querySelector('[data-open]').getAttribute('aria-label')];
                })""")
                if press is not None:
                    await page.click(f"#needs [data-open='{press}']")  # opened
                    await page.click(f"#needs [data-open='{jobs['Example B']}']")  # and the open one closed
                    await page.wait_for_timeout(3200)  # (two refreshes)
                    seen["after"] = await page.evaluate(_OPEN)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen3 = run(look(three))
    seen4 = run(look(four, jobs["Example C"]))
    assert seen3["open"] == {"Example A": [True, "true"], "Example B": [True, "true"],
                             "Example C": [True, "true"]}, seen3
    assert seen4["open"] == {"Example A": [False, "false"], "Example B": [True, "true"], "Example C": [False, "false"],
                             "Example D": [False, "false"]}, seen4
    assert seen4["after"] == {"Example A": [False, "false"], "Example B": [False, "false"],
                              "Example C": [True, "true"], "Example D": [False, "false"]}, seen4
    named = "Open or close this card: Technician at Example "
    assert seen4["rows"] == [
        # (holding the queue: first)
        ["itico amber", "#i-key", "Show in browser", True, "Waiting.", named + "B"],
        ["itico indigo", "#i-ask", "Answer", True, "Waiting.", named + "A"],
        ["itico red", "#i-alert", "Show in browser", True, "Waiting.", named + "C"],
        ["itico gray", "#i-file", "Use my usual resume", True, "Waiting.", named + "D"]], seen4


def test_typing_in_a_card_survives_closing_opening_and_refreshes(srv, job_apply_home):
    """C9's test 3. What's typed into a card's box is still there after the card is closed and opened again, and after
    two refreshes. Its row's Answer opens a closed card and puts the cursor in its first box."""
    box = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    desk, jobs = _stopped_desk(srv, {f"Example {c}": dict(status="needs_you", need="questions", questions=[box])
                                     for c in "ABCD"})
    a = jobs["Example A"]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                card = page.locator(f"#needs > .task[data-task='{a}']")
                await card.locator("[data-open][aria-expanded=false]").wait_for()
                await card.locator(".trow button", has_text="Answer").click()  # (four: closed; Answer opens it)
                focused = await page.evaluate("() => document.activeElement.dataset.q || ''")
                await page.keyboard.type("3 years")
                await card.locator("[data-open]").click()  # closed
                hidden = await card.locator("[data-body]").is_hidden()
                await card.locator("[data-open]").click()  # and opened again
                await page.wait_for_timeout(3200)  # (two refreshes)
                kept = await card.locator('input[data-q="Years in a cleanroom"]').input_value()
                still_open = await card.locator("[data-body]").is_visible()
                await browser.close()
                return focused, hidden, kept, still_open
        finally:
            await desk.stop()

    focused, hidden, kept, still_open = run(go())
    assert (focused, hidden, kept, still_open) == ("Years in a cleanroom", True, "3 years", True)


def test_the_wait_is_written_by_the_clock_and_the_card_stays_the_same(srv, job_apply_home):
    """C9's test 4. A row's wait says "just now" under a minute, then "12 min", then "1 h 5 min", from when the job
    stopped (paused_at); and a card's HTML string holds no clock, so it is the same a minute apart (the card isn't
    drawn again) while its wait moves on."""
    desk, jobs = _stopped_desk(srv, {"Example Now": dict(status="needs_you", need="sign_in"),
                                     "Example Twelve": dict(status="needs_you", need="stuck"),
                                     "Example Hour": dict(status="needs_you", need="questions")})
    now = time.time()
    for name, ago in (("Example Now", 10), ("Example Twelve", 12 * 60 + 5), ("Example Hour", 65 * 60 + 5)):
        desk.applier.runs[jobs[name]].paused_at = now - ago
    waits = f"""() => Object.fromEntries([...document.querySelectorAll('#needs > .task')].map((t) =>
      [({_WHO})(t), t.querySelector('.wait[data-since]').innerText]))"""
    marks = """() => [...document.querySelectorAll('#needs > .task')].map((t) => {
      t.__seen = t.__seen || Math.random(); return [t.__seen, t.dataset.html]; })"""

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.clock.set_fixed_time(now)
                await open_desk(page, desk, "home")
                await page.wait_for_function("() => document.querySelectorAll('#needs .wait[data-since]').length === 3")
                await page.wait_for_function(
                    "() => [...document.querySelectorAll('#needs .wait')].every((w) => w.innerText)")
                first = await page.evaluate(waits)
                before = await page.evaluate(marks)
                await page.clock.set_fixed_time(now + 60)
                await page.wait_for_timeout(3200)  # (two refreshes)
                later = await page.evaluate(waits)
                after = await page.evaluate(marks)
                await browser.close()
                return first, later, before, after
        finally:
            await desk.stop()

    first, later, before, after = run(go())
    assert first == {"Example Hour": "1 h 5 min", "Example Twelve": "12 min", "Example Now": "just now"}, first
    assert later == {"Example Hour": "1 h 6 min", "Example Twelve": "13 min", "Example Now": "1 min"}, later
    assert before == after  # (the same cards, their HTML strings unchanged)


# The pass's header (its words, or its button's), the card it's on, and each Needs you card's open state, by employer
_PASS = f"""() => ({{header: document.querySelector('#needs-pass').innerText.replace(/\\s+/g, ' ').trim(),
  now: [...document.querySelectorAll('#needs > .task.now')].map({_WHO}),
  open: Object.fromEntries([...document.querySelectorAll('#needs > .task')].map((t) =>
    [({_WHO})(t), !t.querySelector('[data-body]').hidden]))}})"""
# Whether the card the pass is on is the given employer's
_NOW_IS = "(who) => document.querySelector('#needs > .task.now h3 .small')?.innerText.includes(who)"


def test_going_through_them_one_job_at_a_time(srv, job_apply_home):
    """C9's test 5. Start (Next's one button, C4) takes the bot checks' round first, then starts the pass on the first
    job of turns()'s order (a sign-in before questions, whatever waited longer): its card open and marked now, the
    others closed, the keyboard on its own button, or in its first box. Stop ends the pass. Answering moves on by
    itself (the desk carries on with the job: it leaves the list); a sign-in brings its tab up once; Next leaves one for
    later; and with nothing left but what was passed over, Start ends with its summary."""
    box = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    desk, jobs = _stopped_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                     "Example Questions": dict(status="needs_you", need="questions", questions=[box]),
                                     "Example Sign In": dict(status="needs_you", need="sign_in"),
                                     "Example Stuck": dict(status="needs_you", need="stuck")})
    shown: list[int] = []

    async def focus(job_id):
        shown.append(job_id)
        return True
    desk.applier.focus = focus
    rounds: list[int] = []
    desk.applier.start_round = rounds.append

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                start = page.locator("[data-act=start-all]")
                await start.wait_for()
                seen = {"button": [await start.inner_text(), await start.get_attribute("class")],
                        "old button": await page.locator("[data-act=pass-start]").count()}
                await start.click()
                await page.wait_for_selector("#waits [data-act=bot-next]")
                await page.click("#waits [data-act=bot-next]")  # (the bot check left for later: the pass)
                await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
                await until(lambda: len(shown) > 1)  # (the page marks the card, then asks for its tab)
                seen["shown at start"] = list(shown)
                seen["started"] = await page.evaluate(_PASS)
                seen["cursor"] = await page.evaluate("() => document.activeElement.dataset.jobAct || ''")
                seen["next tip"] = await page.get_attribute("#needs-pass [data-act=pass-next]", "title")
                await page.wait_for_timeout(3200)  # (two refreshes: still one show)
                seen["shown"] = list(shown)
                await page.click("#needs-pass [data-act=pass-stop]")
                await page.locator("[data-act=start-all]").wait_for()
                seen["stopped"] = (await page.evaluate(_PASS))["now"]
                await page.click("[data-act=start-all]")
                await page.wait_for_selector("#waits [data-act=bot-next]")
                await page.click("#waits [data-act=bot-next]")
                await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
                seen["again"] = (await page.evaluate(_PASS))["now"]
                run_s = desk.applier.runs[jobs["Example Sign In"]]
                run_s.status, run_s.need = "running", ""  # signed in: the desk carries on with it
                await page.wait_for_function(_NOW_IS, arg="Questions")
                seen["asks"] = await page.evaluate(_PASS)
                seen["box"] = await page.evaluate("() => document.activeElement.dataset.q || ''")
                await page.click("#needs-pass [data-act=pass-next]")
                await page.wait_for_function(_NOW_IS, arg="Stuck")
                seen["stuck"] = await page.evaluate(_PASS)
                await page.click("#needs-pass [data-act=pass-next]")  # (only what was passed over is left)
                await page.wait_for_selector("#waits .notice.info")
                seen["ended"] = await page.evaluate(_PASS)
                seen["rounds"], seen["shown at end"] = list(rounds), list(shown)
                seen["toast"] = await page.inner_text("#toast")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    bot, signin = jobs["Example Bot"], jobs["Example Sign In"]
    assert seen["button"] == ["Start", "btn primary"] and seen["old button"] == 0, seen
    assert seen["started"] == {"header": "Going through them · 3 left Next Stop", "now": ["Example Sign In"],
                               "open": {"Example Bot": False, "Example Questions": False, "Example Sign In": True,
                                        "Example Stuck": False}}, seen
    assert seen["cursor"] == "show", seen
    assert seen["next tip"] == "Leave this one for later", seen
    # (the bot round brings up its check's tab, then the pass the sign-in's, once; the same again at the second Start)
    assert seen["shown at start"] == seen["shown"] == [bot, signin], seen
    assert seen["shown at end"] == [bot, signin, bot, signin], seen
    assert seen["stopped"] == [] and seen["again"] == ["Example Sign In"], seen
    assert seen["asks"] == {"header": "Going through them · 2 left Next Stop", "now": ["Example Questions"],
                            "open": {"Example Bot": False, "Example Questions": True, "Example Stuck": False}}, seen
    assert seen["box"] == "Years in a cleanroom", seen
    assert seen["stuck"] == {"header": "Going through them · 1 left Next Stop", "now": ["Example Stuck"],
                             "open": {"Example Bot": False, "Example Questions": False, "Example Stuck": True}}, seen
    assert seen["ended"]["now"] == [] and seen["ended"]["header"] == "", seen
    assert seen["rounds"] == [bot, bot], seen
    assert seen["toast"] == "", seen  # (the summary ends it, not a toast)


def test_the_pass_ends_with_a_word_on_what_is_left(srv, job_apply_home):
    """C9's test 6, with C4's Start. With nothing left the chain ends in a summary (not a toast): "Done: 2 carrying
    on."; with jobs passed over with Next, "Done: 2 still need you." """
    shapes = {"Example A": dict(status="needs_you", need="stuck"), "Example B": dict(status="needs_you", need="tailor")}
    every, every_jobs = _stopped_desk(srv, shapes)
    later, _ = _stopped_desk(srv, shapes)

    async def go(desk, jobs=None):
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.click("[data-act=start-all]")
                await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
                if jobs:  # the desk carries on with both
                    for job_id in jobs.values():
                        desk.applier.runs[job_id].status, desk.applier.runs[job_id].need = "running", ""
                else:  # both left for later
                    await page.click("#needs-pass [data-act=pass-next]")
                    await page.wait_for_function(_NOW_IS, arg="Example B")
                    await page.click("#needs-pass [data-act=pass-next]")
                await page.wait_for_selector("#waits .notice.info")
                said = [(await page.inner_text("#waits .notice.info")).replace("\u2715", "").strip(),
                        await page.inner_text("#needs-pass"), await page.inner_text("#toast")]
                await browser.close()
                return said
        finally:
            await desk.stop()

    assert run(go(every, every_jobs)) == ["Done: 2 carrying on.", "", ""]
    assert run(go(later)) == ["Done: 2 still need you.", "", ""]


# Each running job in Working on: its employer, its steps (each bar's class), its step labels, the label marked on, how
# long it has run, how many log lines, and its Report a problem
_STEPS = """() => [...document.querySelectorAll('#work > .task[data-run]')].map((t) => [
  t.querySelector('.head span').innerText,
  [...t.querySelectorAll('.steps i')].map((i) => i.className),
  [...t.querySelectorAll('.steplabels span')].map((s) => s.innerText),
  [...t.querySelectorAll('.steplabels .on')].map((s) => s.innerText),
  t.querySelector('.head [data-since]')?.innerText || '',
  t.querySelectorAll('.log li').length, t.querySelector('[data-job-act=report]')?.innerText || ''])"""


def test_each_running_job_draws_the_step_it_has_reached(srv, job_apply_home):
    """C9's test 7. Working on: each running job with its title, its company, how long it has run (from its first
    log_at), four steps (Opened, Account, Form, Review), those before the one reached done and that one now, by C5's
    table: Review when its need is one of the four Submits, Form when it has seen the form, Account when it has the
    inbox or waits on a sign-in or an emailed code, else Opened. Its last four log lines and Report a problem. Under
    them, the jobs waiting their turn in a <details> that lists each by its title and company."""
    desk, jobs = _stopped_desk(srv, {
        "Example Opened": dict(status="running"),
        "Example Inbox": dict(status="running", inbox=True),
        "Example Code": dict(status="running", need="email_code"),
        "Example Form": dict(status="running", seen_form=True, inbox=True),
        "Example Review": dict(status="running", seen_form=True, need="check_submit"),
        "Example Next": dict(status="queued"),
        "Example Last": dict(status="queued"),
    })
    now = time.time()
    for job_id in jobs.values():
        r = desk.applier.runs[job_id]
        if r.status == "running":  # (five lines, the last four shown; the first logged without a time, then 2 min ago)
            r.log = [f"line {n}" for n in range(5)]
            r.log_at = [0.0, now - 125, now - 100, now - 60, now - 30]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.clock.set_fixed_time(now)
                await open_desk(page, desk, "home")
                await page.wait_for_function("""() => [...document.querySelectorAll('#work [data-since]')]
                    .filter((s) => s.innerText).length === 5""")
                seen = {"steps": await page.evaluate(_STEPS)}
                waiting = page.locator("#work details")
                seen["summary"] = await waiting.locator("summary").inner_text()
                seen["closed"] = await page.inner_text("#work")
                await waiting.locator("summary").click()
                seen["waiting"] = await waiting.locator("li").all_inner_texts()
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    labels = ["Opened", "Account", "Form", "Review"]

    def drawn(company, reached):
        return [company, ["done"] * reached + ["now"] + [""] * (3 - reached), labels, [labels[reached]], "2 min", 4,
                "Report a problem"]
    assert seen["steps"] == [drawn("Example Opened", 0), drawn("Example Inbox", 1), drawn("Example Code", 1),
                             drawn("Example Form", 2), drawn("Example Review", 3)], seen
    assert seen["summary"] == "2 more waiting their turn", seen
    assert "Example Next" not in seen["closed"], seen  # (listed only once it's opened)
    assert seen["waiting"] == ["Technician · Example Next", "Technician · Example Last"], seen


# The tiles, each as [its label, its number, the line under it, whether it asks for attention]; This week's bars, each
# as [the day, how many, its bar's class]; its three numbers with their labels; its header's link; Home's cards in order
_TILES = """() => ({
  tiles: [...document.querySelectorAll('#tiles .tile')].map((t) => [t.querySelector('.label').innerText,
    t.querySelector('.num').innerText, t.querySelector('.sub').innerText, t.classList.contains('attn')]),
  bars: [...document.querySelectorAll('#week-bars > div')].map((d) => [d.querySelector('span').innerText,
    Number(d.dataset.n), d.querySelector('i').className]),
  stats: [...document.querySelectorAll('#week-stats > div')].map((d) => d.innerText.replace(/\\s+/g, ' ')),
  link: [document.querySelector('#thisweek-link').innerText,
    document.querySelector('#thisweek-link').getAttribute('href')],
  order: [...document.querySelectorAll('[data-pages=home] .card')]
    .map((c) => c.id || c.getAttribute('aria-labelledby'))})"""


def _app(n: int, applied_at: str, group: str = "waiting", heard: str = "") -> dict:
    return {"id": 900 + n, "title": "Technician", "company": f"Example Sent {n}", "url": f"https://example.com/s{n}",
            "status": "interviewing" if group == "interviews" else "applied", "applied_at": applied_at,
            "updated_at": applied_at, "group": group, "emails": 1 if heard else 0, "follow_up_due": None,
            "last_heard": {"category": "interview", "received_at": heard, "day": "", "summary": ""} if heard else None}


# Seven applications sent: four applied for in the 7 days ending Friday the 13th in Phoenix (Saturday the 7th,
# Tuesday, late Thursday there, which is Friday in UTC, and Friday); one the day before those 7 that heard back in them
# (an email's Date header) and one that heard back in them (ISO); one heard back before them; one long before. Two at
# the interview stage
_APPS = [_app(1, "2026-11-13T17:00:00+00:00"), _app(2, "2026-11-13T02:00:00+00:00"),
         _app(3, "2026-11-10T16:00:00+00:00", heard="2026-11-12T18:00:00+00:00"), _app(4, "2026-11-07T20:00:00+00:00"),
         _app(5, "2026-11-06T20:00:00+00:00", "interviews", heard="Wed, 11 Nov 2026 09:30:00 -0700"),
         _app(6, "2026-10-20T16:00:00+00:00", "interviews", heard="2026-11-01T16:00:00+00:00"),
         _app(7, "2026-10-01T16:00:00+00:00"),
         # (and one filled and waiting, never sent: not one "sent in all")
         {**_app(8, ""), "status": "ready_to_submit", "applied_at": None}]


def test_the_tiles_and_this_week_from_fixed_applications_and_a_fixed_clock(srv, job_apply_home, monkeypatch):
    """C9's test 8. The four tiles: Needs you (up to three kinds from its list, in its order; attn above 0), Working on
    (the running jobs, and how many more wait, or Paused), Ready to submit (and what becomes of them), Sent this week
    (the applications applied for in the last 7 days, and how many in all). This week: seven bars, a day each, ending
    today, today's marked; under them sent, answers and interviews; and the link to What's working in its header. All
    from a fixed set of applications, on a fixed clock (Friday the 13th of November 2026, 3 pm in Phoenix)."""
    from datetime import datetime, timedelta, timezone

    # (Phoenix keeps one time all year, 7 hours behind UTC: said so here, since Windows has no list of time zones for
    # Python to look "America/Phoenix" up in; the browser below has its own)
    friday = datetime(2026, 11, 13, 15, 0, tzinfo=timezone(timedelta(hours=-7))).timestamp()
    state = Desk.state
    monkeypatch.setattr(Desk, "state", lambda self: {**state(self), "applications": copy.deepcopy(_APPS)})
    busy, _ = _stopped_desk(srv, {
        "Example Questions": dict(status="needs_you", need="questions"),
        "Example Sign In": dict(status="needs_you", need="sign_in"),
        "Example Questions Too": dict(status="needs_you", need="questions"),
        "Example Bot": dict(status="needs_you", need="bot_check"),
        "Example Stuck": dict(status="needs_you", need="stuck"),
        "Example Running": dict(status="running"), "Example Running Too": dict(status="running"),
        "Example Queued": dict(status="queued"), "Example Queued Too": dict(status="queued"),
        "Example Queued Three": dict(status="queued"),
        "Example Ready": dict(status="ready"), "Example Captcha": dict(status="needs_you", need="captcha")})
    quiet, _ = _stopped_desk(srv, {})
    paused, _ = _stopped_desk(srv, {
        "Example Tailor": dict(status="needs_you", need="tailor"),
        "Example Code": dict(status="needs_you", need="email_code"),
        "Example Failed": dict(status="failed"),
        "Example Waiting": dict(status="queued"), "Example Ready": dict(status="ready")})
    paused.applier.paused = True
    paused.applier.auto_submit = True

    async def look(desk):
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(timezone_id="America/Phoenix")
                await page.clock.set_fixed_time(friday)
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#plugin-version:not(:empty)")
                await page.wait_for_selector("#week-bars > div", state="attached")
                # (with jobs waiting, the tiles and This week are under More)
                await page.evaluate("() => { document.getElementById('home-more').open = true; }")
                seen = await page.evaluate(_TILES)
                await browser.close()
                return seen
        finally:
            await desk.stop()

    week = {"bars": [["Sat", 1, ""], ["Sun", 0, "none"], ["Mon", 0, "none"], ["Tue", 1, ""], ["Wed", 0, "none"],
                     ["Thu", 1, ""], ["Fri", 1, "today"]],
            "stats": ["4 sent", "2 answers", "2 interviews"], "link": ["What's working", "#working"]}
    quiet_seen = run(look(quiet))  # (first: a desk stopped keeps its queue, and the next one started picks it up)
    busy_seen = run(look(busy))
    assert busy_seen == {"tiles": [["Needs you", "5", "A bot check, a sign-in, questions", True],
                                   ["Working on", "2", "3 more waiting", False],
                                   ["Ready to submit", "2", "Filled in, waiting for your OK", False],
                                   ["Sent this week", "4", "7 sent in all", False]],
                         **week, "order": ["next", "needs-h", "done-h", "finished-h", "work-h", "tile-needs",
                                           "tile-work", "tile-ready", "tile-sent", "thisweek-h", "start"]}, busy_seen
    assert quiet_seen["tiles"] == [["Needs you", "0", "Nothing right now", False],
                                   ["Working on", "0", "Nothing waiting", False],
                                   ["Ready to submit", "0", "Nothing yet", False],
                                   ["Sent this week", "4", "7 sent in all", False]], quiet_seen
    assert {k: quiet_seen[k] for k in week} == week, quiet_seen
    paused_seen = run(look(paused))
    assert paused_seen["tiles"] == [["Needs you", "3", "An emailed code, something to decide, something stuck", True],
                                    ["Working on", "0", "Paused", False],
                                    ["Ready to submit", "1", "Left for you to look at", False],
                                    ["Sent this week", "4", "7 sent in all", False]], paused_seen


# Getting started (C6): its count, and each line's name, sentence, whether it's done (ticked and dimmed) and its button
_START = """() => {
  const card = document.getElementById('start');
  return {shown: !!card && card.getClientRects().length > 0,
    count: card ? document.getElementById('start-count').innerText : null,
    lines: card ? [...card.querySelectorAll('#start-lines > .item')].map((l) => [l.querySelector('.t').innerText,
      l.querySelector('.s').innerText, l.classList.contains('done'),
      l.querySelector('.itico use').getAttribute('href'),
      [...l.querySelectorAll('.acts .btn')].map((b) => [b.innerText, b.dataset.act || b.getAttribute('href')])]) : []};
}"""
# (no line for the job systems' passwords: the desk makes one at the first application on a system)
_NAMES = ["Set up your profile", "Choose what to look for, and where",
          "Let the desk read emailed codes", "Answer the common questions", "Find jobs", "Apply to your first job"]
_SAID = ["Your details, your work history and your resume.", "The job titles and the places Find jobs searches.",
         "Optional. Many sites email a code when you sign in. With this, the desk enters it for you.",
         "{bank}. Each answer is one stop fewer.", "Search the employers on your lists.",
         "Tick an opening and press Apply. Nothing is sent until you press Submit."]
# (Open Settings to the panel the inbox's app password is on, Email codes: the design's D1 and D3)
_BUTTONS = [["Set up", "setup"], ["Choose", "area"],
            ["Open Settings", "#settings/email"],
            ["Answer them", "#answers"], ["Find jobs", "find"], ["Go to Openings", "#openings"]]


def _lines(done: list[bool], pw: str, bank: str) -> list:
    return [[name, said.format(bank=bank), d, "#i-checkc" if d else "#i-ring", [] if d else [button]]
            for name, said, d, button in zip(_NAMES, _SAID, done, _BUTTONS)]


def _question(n: int, answer: str | None) -> dict:
    return {"id": f"q{n}", "ask": f"Made-up question {n}?", "kind": "choice", "choices": ["Yes", "No"],
            "answer": answer, "seen": 0}


def test_getting_started_ticks_each_line_by_its_rule_and_goes_for_good(srv, job_apply_home, monkeypatch):
    """C9's test 9. Getting started, at the top of Home: six lines, each ticked, dimmed and without its button exactly
    when its rule says, and "n of 6 done" beside the title. Its numbers are the Your answers page's; there is no line
    for the job systems' passwords (the desk makes one at the first application on a system).
    The setup window still opens by itself while the profile is incomplete. The card goes for good once lines 1, 2, 5
    and 6 are done (even if one of them comes undone after), and "Hide this" puts it away across a reload."""
    state = Desk.state
    over: dict = {}

    def drawn(self):
        s = state(self)
        out = {**s, **{k: v for k, v in over.items() if k != "profile"}}
        out["profile"] = {**s["profile"], **over.get("profile", {})}
        return out

    monkeypatch.setattr(Desk, "state", drawn)
    # One done: the profile lacks a phone, no job titles, only the inbox's password saved (no job system's), one
    # common question of three answered, never searched, no openings, no job begun, nothing applied for
    nothing = {"profile": {"missing": ["personal.phone"]}, "area": {"titles": [], "places": ["Phoenix, AZ"]},
               "passwords": {"workday": False, "icims": False, "email": True, "anthropic": False},
               "bank": [_question(1, "Yes"), _question(2, None), _question(3, "")], "facts": [],
               "search": {"status": "idle", "at": None}, "listings": [], "others": [], "applications": []}
    # Four done: the profile, what and where, every common question, and an opening found (the desk's own, below;
    # never searched here); one job system's password of two (E4: done with every one), not the inbox's password,
    # and no job begun
    some = {"profile": {"missing": []}, "area": {"titles": ["Technician"], "places": ["Phoenix, AZ"]},
            "passwords": {"workday": True, "icims": False, "email": False, "anthropic": True},
            "bank": [_question(1, "Yes"), _question(2, "No")], "facts": [], "search": {"status": "idle", "at": None},
            "others": [], "applications": []}
    # Lines 1, 2, 6 and 7 done: searched, no openings left, one application
    four = {**some, "search": {"status": "done", "at": 1000.0}, "listings": [],
            "applications": [_app(1, "2026-11-02T16:00:00+00:00")]}

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            seen = {}
            async with person_browser() as browser:
                page = await browser.new_page()
                over.clear()
                over.update(nothing)
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#start-lines > .item")
                seen["nothing"] = await page.evaluate(_START)
                seen["first"] = await page.evaluate("""() => [...document.querySelectorAll('[data-pages=home] .card')]
                    .map((c) => c.id || c.getAttribute('aria-labelledby')).slice(0, 2)""")
                await page.click("#start [data-act=dismiss][data-tip=checklist]")  # Hide this
                await page.wait_for_selector("#start", state="hidden")
                await page.reload()
                await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
                await page.wait_for_timeout(500)
                seen["hidden"] = await page.evaluate(_START)
                await browser.close()
            async with person_browser() as browser:
                page = await browser.new_page()
                over.clear()
                over.update(some)
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#start-lines > .item")
                seen["some"] = await page.evaluate(_START)
                # (every job system's password saved: no line for it, so nothing changes)
                over.update({"passwords": {"workday": True, "icims": True, "email": False, "anthropic": True}})
                await page.wait_for_timeout(2000)
                seen["every"] = await page.evaluate(_START)
                over.update(four)  # (the card goes at the next refresh)
                await page.wait_for_selector("#start", state="hidden")
                seen["four"] = await page.evaluate(_START)
                over.update({"applications": [], "search": {"status": "idle", "at": None}})  # (lines 6 and 7 undone)
                await page.reload()
                await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
                await page.wait_for_timeout(2000)  # (a refresh after the first draw)
                seen["for good"] = await page.evaluate(_START)
                await browser.close()
            return seen
        finally:
            await desk.stop()

    desk, _ = _stopped_desk(srv, {})
    desk.listings = [{"company": "Example Fab", "title": "Technician", "url": "https://example.com/1",
                      "location": "Phoenix, AZ"}]
    seen = run(go())
    assert seen["nothing"] == {"shown": True, "count": "1 of 6 done",
                               "lines": _lines([False, False, True, False, False, False], "",
                                               "1 of 3 answered")}, seen["nothing"]
    assert seen["first"] == ["next", "start"], seen["first"]
    assert seen["hidden"]["shown"] is False, seen["hidden"]
    assert seen["some"] == {"shown": True, "count": "4 of 6 done",
                            "lines": _lines([True, True, False, True, True, False], "",
                                            "2 of 2 answered")}, seen["some"]
    assert seen["every"] == seen["some"], seen["every"]
    assert seen["four"]["shown"] is False, seen["four"]
    assert seen["for good"]["shown"] is False, seen["for good"]


# ------------------------------------------------------------------ C7 and "Changed in Version C": the page's words
_ASK_JOBS = ': ask Claude to "add the start and end months of my jobs from my resume to my profile"'


@pytest.mark.parametrize("standalone", [True, False])
def test_the_profile_notices_and_the_tailoring_banner_name_claude_only_inside_claude(srv, job_apply_home, monkeypatch,
                                                                                    standalone):
    """"Changed in Version C" on the page. The red notice for an unfinished profile says only what's missing, with
    Finish your profile (data-act setup), on either desk. Its place that says what to ask Claude for (the months
    of the jobs) says it inside Claude, and ends before the colon without it; the background questions never send
    the person to Claude (the Fewer stops tip counts them for the Common questions card).
    The yellow tailoring banner says "In your chat with Claude, say “tailor my resumes”."
    inside Claude, and is never shown without it."""
    from job_apply import config

    state = Desk.state
    monkeypatch.setattr(Desk, "state", lambda self: {**state(self), "tailoring": 2})  # (two jobs waiting for a resume)
    monkeypatch.setattr(config.Profile, "missing_required",
                        lambda self: ["work_history dates: Example Fab", "background: patents"])
    monkeypatch.setattr(config.Profile, "profile_gaps", lambda self: ["history: us_government_employee, us_military"])
    desk, _ = _stopped_desk(srv, {})
    desk.standalone = standalone

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.wait_for_selector("#next-act button")
                seen = {"problem": " ".join((await page.inner_text("#next-said")).split()),
                        "button": await page.eval_on_selector_all(
                            "#next-act button", "(bs) => bs.map((b) => [b.innerText, b.dataset.act])"),
                        "gaps": " ".join((await page.inner_text("#notices .notice.info > span")).split()),
                        "banners": [" ".join(t.split())
                                    for t in await page.locator("#waits .waiting").all_inner_texts()]}
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    jobs = "the start and end months of your jobs (Example Fab)"
    background = ("your answers to the yes/no questions most employers ask (government, military or Defense work, "
                  "relatives at the company, a non-compete, patents, another job or a board seat)")
    ask_jobs = "" if standalone else _ASK_JOBS
    assert seen["problem"] == f"Your profile needs {jobs}{ask_jobs} and {background}.", seen
    assert seen["button"] == [["Finish your profile", "setup"]], seen
    # (the background questions are the Common questions card's now: counted, never sent to chat, in Claude or out)
    state = Desk.state(desk)
    left = sum(1 for q in [*state["facts"], *state["bank"]] if q.get("answer") in (None, ""))
    assert seen["gaps"] == f"Fewer stops: {left} common questions are not answered yet. Answer them", seen
    assert "ask Claude" not in seen["gaps"], seen
    tailoring = ("2 jobs waiting for a tailored resume. In your chat with Claude, say “tailor my resumes”. Each job "
                 "carries on as soon as its resume is ready.")
    assert seen["banners"] == ([] if standalone else [tailoring]), seen


# ------------------------------------------------------------------ C2 of the Dec 2026 round: Needs you first
def _canned_desk(srv, monkeypatch, state: dict):
    """A desk that answers with `state` (a saved one from tests/fixtures/desk, as test_desk_cards draws it)."""
    monkeypatch.setattr(Desk, "state", lambda self: copy.deepcopy(state))
    desk = Desk(srv)
    desk.applier.start = lambda: None
    return desk


def _on_canned_page(desk, at, body, storage: dict | None = None):
    """Opens the page at `at` (the browser's storage set first, when given) and runs `await body(page)` there."""
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                if storage:
                    await page.add_init_script(f"""(() => {{ try {{ for (const [k, v] of Object.entries({json.dumps(storage)}))
                        localStorage.setItem(k, v); }} catch (e) {{}} }})()""")  # noqa: E501
                await open_desk(page, desk, at)
                await page.wait_for_selector("#plugin-version:not(:empty)")
                out = await body(page)
                await browser.close()
                return out
        finally:
            await desk.stop()
    return run(go())


def test_home_puts_what_waits_in_one_strip_above_needs_you(srv, job_apply_home, monkeypatch):
    """C2: what isn't a turn (resumes to tailor) and what a round says is one strip, #waits, between Next and
    Needs you; #notices holds none of it. What waits for the person, Next says (turns()): the job holding the queue
    first, with how long the others wait, and its card has the way to its tab."""
    desk = _canned_desk(srv, monkeypatch, _state("state-stops.json"))

    async def body(page):
        await page.wait_for_selector("#waits .waiting")
        blocking = [await page.inner_text("#next-said"), await page.evaluate("""() =>
          [...document.querySelectorAll('#needs > .task.hands .trow [data-job-act=show]')].map((b) => b.innerText)""")]
        return {"blocking": blocking} | await page.evaluate("""() => {
            const waits = document.getElementById('waits'), tiles = document.getElementById('tiles');
            const cols = document.getElementById('home-cols'), needs = document.getElementById('needs-h');
            return {notices: document.querySelectorAll('#notices .waiting').length,
              lines: [...waits.querySelectorAll('.waiting')].map((p) => ({
                text: p.innerText.replace(/\\s+/g, ' ').trim(),
                acts: [...p.querySelectorAll('button')].map((b) => b.dataset.act || b.dataset.jobAct)})),
              order: [!!(waits.compareDocumentPosition(cols) & Node.DOCUMENT_POSITION_FOLLOWING),
                      !!(cols.compareDocumentPosition(tiles) & Node.DOCUMENT_POSITION_FOLLOWING)],
              above: waits.getBoundingClientRect().bottom <= needs.getBoundingClientRect().top};
        }""")

    seen = _on_canned_page(desk, "home", body)
    assert seen["notices"] == 0, seen
    assert [line["text"].split(".")[0] for line in seen["lines"]] == ["1 job waiting for a tailored resume"], seen
    assert [line["acts"] for line in seen["lines"]] == [[]], seen
    said, shows = seen["blocking"]
    assert said.startswith(_PLAN.split(" 18 jobs")[0]) and shows == ["Show in browser"], seen
    assert seen["order"] == [True, True] and seen["above"], seen


def test_away_from_home_one_line_says_what_waits(srv, job_apply_home, monkeypatch):
    """C2: on any other page the strip is one yellow notice: the job holding the queue, with a link to Home; with no
    job holding it, how many jobs wait."""
    state = _state("state-stops.json")

    async def read(page):
        await page.wait_for_selector("#notices .waiting")
        return await page.evaluate("""() => ({
            lines: [...document.querySelectorAll('#notices .waiting')]
              .map((p) => p.innerText.replace(/\\s+/g, ' ').trim()),
            href: (document.querySelector('#notices .waiting a') || document.body).getAttribute('href'),
            strip: document.getElementById('waits').hidden || !document.getElementById('waits').getClientRects().length,
            count: document.getElementById('nav-home').innerText.replace(/\\D+/g, '')})""")

    for at in ("openings", "settings/applying"):
        seen = _on_canned_page(_canned_desk(srv, monkeypatch, state), at, read)
        assert len(seen["lines"]) == 1 and seen["lines"][0].startswith("Waiting for you in the desk's browser window"), seen  # noqa: E501
        assert seen["lines"][0].endswith("Go to Home") and seen["href"] == "#home" and seen["strip"], seen
    free = copy.deepcopy(state)
    for row in [*free["listings"], *free["others"]]:
        if row.get("run"):
            row["run"]["blocking"] = False
    seen = _on_canned_page(_canned_desk(srv, monkeypatch, free), "openings", read)
    assert seen["lines"] == [f"{seen['count']} jobs wait for you. Go to Home"] and int(seen["count"]) > 1, seen


def test_a_round_keeps_its_line_on_every_page(srv, job_apply_home, monkeypatch):
    """C2: with the review round on, its "Reviewing ..." line, with Next and Stop, is the notice on every page."""
    desk = _canned_desk(srv, monkeypatch, _state("state-stops.json"))

    async def body(page):
        await page.route("**/api/job/*/round", lambda route: route.fulfill(
            status=200, content_type="application/json", body="{}"))
        await page.evaluate("startReviewRound()")  # (Start's last stage: the canned state has much before it)
        await press_menu(page, "openings")
        await page.wait_for_selector("#notices [data-act=review-stop]")
        return await page.evaluate("""() => ({
            lines: [...document.querySelectorAll('#notices .waiting')]
              .map((p) => p.innerText.replace(/\\s+/g, ' ').trim()),
            acts: [...document.querySelectorAll('#notices .waiting button')].map((b) => b.dataset.act)})""")

    seen = _on_canned_page(desk, "home", body)
    assert len(seen["lines"]) == 1 and seen["lines"][0].startswith("Reviewing "), seen
    assert "review-next" in seen["acts"] and "review-stop" in seen["acts"], seen


def test_fewer_stops_shows_on_home_only(srv, job_apply_home, monkeypatch):
    """C2: the Fewer stops tip is Home's alone, whichever of its two forms the profile's gaps give."""
    state = _state("state-stops.json")
    assert state["profile"]["gaps"], "the saved state has gaps"

    async def read(page):
        await page.wait_for_timeout(500)  # (a draw or two)
        # (with jobs waiting, Home's tip is under More)
        return await page.inner_text("#notices") + await page.text_content("#more-notices")

    home = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", read)
    away = _on_canned_page(_canned_desk(srv, monkeypatch, state), "openings", read)
    assert "Fewer stops" in home and "Fewer stops" not in away, (home, away)
    other = copy.deepcopy(state)
    other["profile"]["gaps"] = ["personal.phone"]
    home = _on_canned_page(_canned_desk(srv, monkeypatch, other), "home", read)
    away = _on_canned_page(_canned_desk(srv, monkeypatch, other), "openings", read)
    assert "Fewer stops" in home and "Fewer stops" not in away, (home, away)


def test_getting_started_folds_while_jobs_wait_and_remembers_the_persons_choice(srv, job_apply_home, monkeypatch):
    """C2: with anything waiting, Getting started is one line ("3 setup steps left." and Show); Show opens it and
    the choice is kept in this browser ("desk-start-fold"); with nothing waiting it is open, with no fold button."""
    read = """() => ({left: document.getElementById('start-left').innerText,
        leftShown: !document.getElementById('start-left').hidden,
        button: document.getElementById('start-fold').hidden ? null : document.getElementById('start-fold').innerText,
        expanded: document.getElementById('start-fold').getAttribute('aria-expanded'),
        lines: !document.getElementById('start-lines').hidden
          && document.getElementById('start-lines').getClientRects().length > 0,
        count: !document.getElementById('start-count').hidden})"""
    desk = _canned_desk(srv, monkeypatch, _state("state-stops.json"))

    async def body(page):
        # (Getting started is under More)
        await page.evaluate("() => { document.getElementById('home-more').open = true; }")
        seen = {"load": await page.evaluate(read)}
        await page.click("#start-fold")
        seen["shown"] = await page.evaluate(read)
        await page.reload()
        await page.wait_for_selector("#plugin-version:not(:empty)")
        await page.evaluate("() => { document.getElementById('home-more').open = true; }")
        seen["reload open"] = await page.evaluate(read)
        await page.click("#start-fold")
        await page.reload()
        await page.wait_for_selector("#plugin-version:not(:empty)")
        await page.evaluate("() => { document.getElementById('home-more').open = true; }")
        seen["reload folded"] = await page.evaluate(read)
        seen["stored"] = await page.evaluate("() => localStorage.getItem('desk-start-fold')")
        return seen

    seen = _on_canned_page(desk, "home", body)
    assert seen["load"] == {"left": "3 setup steps left.", "leftShown": True, "button": "Show", "expanded": "false",
                            "lines": False, "count": False}, seen
    assert seen["shown"]["button"] == "Show less" and seen["shown"]["expanded"] == "true", seen
    assert seen["shown"]["lines"] and seen["shown"]["count"] and not seen["shown"]["leftShown"], seen
    assert seen["reload open"]["button"] == "Show less" and seen["reload open"]["lines"], seen
    assert seen["reload folded"]["button"] == "Show" and not seen["reload folded"]["lines"], seen
    assert seen["stored"] == "folded", seen
    quiet = _on_canned_page(_canned_desk(srv, monkeypatch, _state("state-openings.json")), "home",
                            lambda page: page.evaluate(read))
    assert quiet["button"] is None and quiet["lines"] and quiet["count"] and not quiet["leftShown"], quiet


def test_a_first_run_shows_only_getting_started(srv, job_apply_home, monkeypatch):
    """C2: with no job tried and no application, Home is Getting started alone (no tiles, no lists), its first line not
    done is the one primary button, and Hide this brings the tiles and lists back."""
    state = _state("state-openings.json")
    for row in state["listings"]:
        row.pop("run", None)
    state["others"], state["applications"] = [], []

    async def body(page):
        await page.wait_for_selector("#start-lines .item")
        seen = {"hidden": await page.evaluate("""() => [document.getElementById('tiles').getClientRects().length,
            document.getElementById('home-cols').getClientRects().length]"""),
                "primary": await page.eval_on_selector_all("#start-lines .btn.primary",
                                                           "(bs) => bs.map((b) => b.closest('.item').querySelector('.t').innerText)"),  # noqa: E501
                "first": await page.eval_on_selector_all("#start-lines .item:not(.done) .t", "(ts) => ts[0].innerText")}
        await page.click("[data-act=dismiss][data-tip=checklist]")
        await page.wait_for_function("() => document.getElementById('tiles').getClientRects().length > 0")
        seen["after"] = await page.evaluate("""() => [document.getElementById('tiles').getClientRects().length > 0,
            document.getElementById('home-cols').getClientRects().length > 0]""")
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert seen["hidden"] == [0, 0], seen
    assert seen["primary"] == [seen["first"]], seen
    assert seen["after"] == [True, True], seen


# ------------------------------------------------------------------ A3 of the Dec 2026 round: the same card
_COMPANIES = {101: "Example A", 102: "Example B", 103: "Example C"}
_GOING = "Carrying on with the next page. If it asks more, the questions show here."
# Needs you's cards, in order: the job, whether it is the placeholder, whether its body shows, its words
_CARDS = """() => [...document.querySelectorAll('#needs > .task')].map((t) => ({job: Number(t.dataset.task),
  going: !!t.dataset.going, open: !t.querySelector('[data-body]').hidden,
  asks: [...t.querySelectorAll('[data-body] [data-q]')].map((q) => q.dataset.q),
  words: t.querySelector('.tline').innerText}))"""
_FOCUS = "() => document.activeElement.dataset.q || ''"
_OK = {"ok": True, "carried": [], "note": ""}


def _carry_state() -> dict:
    """Three jobs waiting on one question each (A first), as the desk saves them."""
    state = _state("state-stops.json")
    template = next(r for r in state["listings"] if r["job_id"] == 1)
    listings = []
    for n, job_id in enumerate(_COMPANIES):
        row = copy.deepcopy(template)
        row.update(job_id=job_id, company=_COMPANIES[job_id], url=f"https://careers.example.com/c/{job_id}")
        row["run"].update(job_id=job_id, company=_COMPANIES[job_id], paused_at=1000.0 + n,
                          questions=[{"id": "a", "kind": "text", "label": f"First page {job_id}", "required": True}])
        listings.append(row)
    state["listings"], state["others"] = listings, []
    return state


def _run_of(state: dict, job_id: int) -> dict:
    return next(r for r in state["listings"] if r["job_id"] == job_id)["run"]


async def _now(page, state: dict, job_id: int, **fields) -> None:
    """The desk's state changed for one job, and the page refreshed."""
    _run_of(state, job_id).update(fields)
    for _ in range(40):  # (a refresh already under way may be the one that skips this change: ask until it shows)
        await page.evaluate("() => refresh()")
        await page.wait_for_timeout(100)
        shown = ("([j, s, n]) => { const r = allRuns().find((x) => x.job_id === j);"
                 " return r.status === s && r.need === n; }")
        if await page.evaluate(shown, [job_id, fields.get("status", ""), fields.get("need", "")]):
            break
    await page.wait_for_timeout(150)


async def _answer(page, job_id: int) -> None:
    """Types in the job's box and presses its Save and carry on (the desk's answer is canned)."""
    await page.route("**/api/answer", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(_OK)))
    box = page.locator(f'#needs [data-task="{job_id}"] [data-q]').first
    await box.fill("3")
    await page.click(f'#needs [data-task="{job_id}"] button[data-job-act="save"]')
    await page.wait_for_function("(j) => carried.has(j)", arg=job_id)


async def _back(page, state: dict, job_id: int, after: float, label: str) -> None:
    """The job stops again `after` seconds after its answer went, with a question `label`."""
    at = await page.evaluate("(j) => carried.get(j).at", job_id)
    await _now(page, state, job_id, status="needs_you", need="questions", paused_at=at + after,
               questions=[{"id": "b", "kind": "text", "label": label, "required": True}])


def test_a_job_answered_keeps_its_card_and_comes_back_in_its_place_open_with_the_cursor(srv, job_apply_home,
                                                                                   monkeypatch):
    """A3's test 1 (and 6: the counts leave the placeholder out). Answer the first of three question jobs: its place
    shows a card that says it is carrying on (B and C below it, the counts still 2); 20 seconds later it stops with
    new questions: its card is first again, open, with the cursor in its first new box."""
    state = _carry_state()

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        seen = {"start": [c["job"] for c in await page.evaluate(_CARDS)]}
        await _answer(page, 101)
        await _now(page, state, 101, status="running", need="")
        seen["going"] = await page.evaluate(_CARDS)
        seen["counts"] = {"needs": await page.inner_text("#needs-count"), "title": await page.title(),
                          "tile": await page.text_content("#tile-needs .num"),
                          "menu": await page.inner_text("#nav-home")}
        seen["buttons"] = await page.locator('#needs [data-task="101"] button').count()
        await _back(page, state, 101, 20, "Second page")
        seen["back"] = await page.evaluate(_CARDS)
        seen["focus"] = await page.evaluate(_FOCUS)
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert seen["start"] == [101, 102, 103], seen
    assert [(c["job"], c["going"]) for c in seen["going"]] == [(101, True), (102, False), (103, False)], seen
    going = seen["going"][0]
    assert going["words"] == _GOING and going["asks"] == [] and going["open"], seen
    assert seen["buttons"] == 1, seen  # (the chevron alone)
    assert seen["counts"] == {"needs": "2", "title": "(2) Needs you · Job Desk", "tile": "2", "menu": "2"}, seen
    assert [(c["job"], c["going"]) for c in seen["back"]] == [(101, False), (102, False), (103, False)], seen
    assert seen["back"][0]["open"] and seen["back"][0]["asks"] == ["Second page"], seen
    assert seen["focus"] == "Second page", seen


def test_a_job_back_after_ninety_seconds_goes_last_and_its_card_goes_after_ninety(srv, job_apply_home, monkeypatch):
    """A3's test 2. The card stays only 90 seconds: past them (the page's clock) a job still running has none; and one
    that stops again later than that is drawn last, as before, with no card kept."""
    state = _carry_state()

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        await _answer(page, 101)
        await _now(page, state, 101, status="running", need="")
        seen = {"within": [c["going"] for c in await page.evaluate(_CARDS)]}
        await page.evaluate("() => { const o = Date.now; Date.now = () => o() + 100000; }")
        await page.evaluate("() => refresh()")
        await page.wait_for_timeout(250)
        seen["after"] = [(c["job"], c["going"]) for c in await page.evaluate(_CARDS)]
        seen["kept"] = await page.evaluate("() => carried.size")
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert seen["within"] == [True, False, False], seen
    assert seen["after"] == [(102, False), (103, False)] and seen["kept"] == 0, seen

    state = _carry_state()

    async def late(page):
        await page.wait_for_selector("#needs > .task")
        await _answer(page, 101)
        await _now(page, state, 101, status="running", need="")
        await _back(page, state, 101, 120, "Second page")
        return [(c["job"], c["going"]) for c in await page.evaluate(_CARDS)], await page.evaluate("() => carried.size")

    order, kept = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", late)
    assert order == [(102, False), (103, False), (101, False)] and kept == 0, order


def test_a_job_that_comes_back_ready_leaves_no_card_in_needs_you(srv, job_apply_home, monkeypatch):
    """A3's test 3."""
    state = _carry_state()

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        await _answer(page, 101)
        await _now(page, state, 101, status="running", need="")
        await _now(page, state, 101, status="ready", need="")
        return [(c["job"], c["going"]) for c in await page.evaluate(_CARDS)], await page.evaluate("() => carried.size")

    order, kept = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    assert order == [(102, False), (103, False)] and kept == 0, order


def test_going_through_them_waits_for_the_answered_job_unless_next_or_it_is_back_another_way(srv, job_apply_home,
                                                                                         monkeypatch):
    """A3's test 4. Answer the job the pass is on: the pass stays on it and says it waits for its next page. Next moves
    on to B; the job back ready, or 90 seconds passing, moves on too; back with questions inside 90 seconds the pass is
    on it, its card open and its first new box under the cursor."""
    said = "Going through them · waiting for its next page"
    now_of = "() => [...document.querySelectorAll('#needs > .task.now')].map((t) => Number(t.dataset.task))"
    seen = {}
    for how in ("wait", "next", "ready", "late", "back"):
        state = _carry_state()

        async def body(page, how=how, state=state):
            await page.wait_for_selector("[data-act=start-all]")
            await page.click("[data-act=start-all]")
            await page.wait_for_function("() => document.querySelector('#needs > .task.now')")
            await _answer(page, 101)
            await _now(page, state, 101, status="running", need="")
            out = {"header": (await page.inner_text("#pass-said")).strip(), "now": await page.evaluate(now_of)}
            if how == "next":
                await page.click("#needs-pass [data-act=pass-next]")
            elif how == "ready":
                await _now(page, state, 101, status="ready", need="")
            elif how == "late":
                await page.evaluate("() => { const o = Date.now; Date.now = () => o() + 100000; }")
                await page.evaluate("() => refresh()")
            elif how == "back":
                await _back(page, state, 101, 20, "Second page")
            await page.wait_for_timeout(300)
            out["then"] = await page.evaluate(now_of)
            out["after"] = (await page.inner_text("#pass-said")).strip()
            out["open"] = [c["open"] for c in await page.evaluate(_CARDS)]
            out["focus"] = await page.evaluate(_FOCUS)
            return out

        seen[how] = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    for how, out in seen.items():
        assert out["header"] == said and out["now"] == [101], seen
    assert seen["wait"]["then"] == [101] and seen["wait"]["after"] == said, seen
    for how in ("next", "ready", "late"):
        assert seen[how]["then"] == [102], seen
    assert seen["back"]["then"] == [101] and seen["back"]["after"] == "Going through them · 3 left", seen
    assert seen["back"]["open"] == [True, False, False] and seen["back"]["focus"] == "Second page", seen


def test_the_sheet_keeps_a_line_for_a_job_carrying_on_and_draws_its_new_rows_in_its_place(srv, job_apply_home,
                                                                                       monkeypatch):
    """A3's test 5."""
    state = _carry_state()

    async def body(page):
        await page.wait_for_selector("#needs > .task")
        await page.route("**/api/sheet", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "sent": [101], "carried": [], "notes": [], "problems": []})))
        await page.click('[data-act="sheet-open"]')
        await page.wait_for_selector("#qsheet[open] .sheet-row")
        rows = ("() => [...document.querySelectorAll('#qsheet-rows > *')]"
                ".map((e) => e.innerText.replace(/\\s+/g, ' ').trim())")
        seen = {"before": await page.evaluate(rows)}
        await page.locator('#qsheet input[data-q="First page 101"]').fill("3")
        await page.click('[data-act="sheet-save"]')
        await page.wait_for_function("(j) => carried.has(j)", arg=101)
        await _now(page, state, 101, status="running", need="")
        seen["going"] = await page.evaluate(rows)
        seen["none"] = await page.is_hidden("#qsheet-none")
        await _back(page, state, 101, 20, "Second page")
        seen["back"] = await page.evaluate(rows)
        return seen

    seen = _on_canned_page(_canned_desk(srv, monkeypatch, state), "home", body)
    first = lambda texts: [t.split(" Asked by")[0].split(" Example")[0] for t in texts]  # noqa: E731
    assert [t.startswith("First page") for t in seen["before"]] == [True] * 3, seen
    assert first(seen["going"])[0] == "Example A: carrying on with the next page." and len(seen["going"]) == 3, seen
    assert seen["going"][1].startswith("First page 102") and seen["going"][2].startswith("First page 103"), seen
    assert seen["none"], seen
    assert seen["back"][0].startswith("Second page") and seen["back"][1].startswith("First page 102"), seen
    assert len(seen["back"]) == 3, seen


_PLAN = ("Start with the sign-in at Example Sign In: the other jobs wait until it's done, or until nothing happens "
         "in it for 5 minutes. 18 jobs need you, about 15 minutes: 1 sign-in, 1 bot check, 3 emailed codes, 1 job "
         "with questions, 8 to look at, 3 to submit and 1 to check whether it went in.")
# C4: one Start for everything that needs the person. The strip's plan, then the pass, the bot round and the review
# round in order, ending with a summary; it never presses Submit.
_STRIP = "() => [...document.querySelectorAll('#waits > p')].map((p) => p.innerText.replace(/\\s+/g, ' ').trim())"


def _chain_desk(srv, shapes):
    """A desk (see `_stopped_desk`) whose worker never takes a round, with what each stub saw: the tabs the round
    brought up, the desk's round_end, and the jobs sent."""
    desk, jobs = _stopped_desk(srv, shapes)
    seen = {"shown": [], "rounds": [], "ended": [], "sent": []}

    async def focus(job_id):
        seen["shown"].append(job_id)
        return True
    desk.applier.focus = focus
    desk.applier.start_round = seen["rounds"].append
    desk.applier.end_round = lambda: seen["ended"].append(True)

    def submit_now(job_id):
        seen["sent"].append(job_id)
        desk.applier.runs[job_id].status, desk.applier.runs[job_id].need = "submitted", ""
        return desk.applier.runs[job_id]
    desk.applier.submit_now = submit_now
    return desk, jobs, seen


async def _on_chain_page(desk, body):
    await desk.start(port=0, open_browser=False)
    try:
        async with person_browser() as browser:
            page = await browser.new_page()
            submits: list[str] = []
            page.on("request", lambda r: submits.append(r.url) if r.url.endswith("/submit") else None)
            await open_desk(page, desk, "home")
            out = await body(page, submits)
            await browser.close()
            return out
    finally:
        await desk.stop()


def test_one_start_shows_the_plan(srv, job_apply_home, monkeypatch):
    """C4: Next says what waits, in the order Start takes it, with one Start button; the three old buttons and the
    strip's own plan line are gone from Home."""
    desk = _canned_desk(srv, monkeypatch, _state("state-stops.json"))

    async def body(page):
        await page.wait_for_selector("#next [data-act=start-all]")
        return await page.evaluate("""() => ({
          first: document.querySelector('#next-said').innerText.replace(/\\s+/g, ' ').trim(),
          starts: document.querySelectorAll('[data-act=start-all]').length,
          old: document.querySelectorAll(
            '[data-act=next-show], [data-act=pass-start], [data-act=review-round], #waits [data-act=bot-round]').length,
          order: [...document.querySelectorAll('#waits > p')].map((p) => p.dataset.key)})""")

    seen = _on_canned_page(desk, "home", body)
    assert seen["first"] == _PLAN, seen
    assert seen["starts"] == 1 and seen["old"] == 0, seen
    assert seen["order"] == ["tailor"], seen


def test_start_runs_questions_then_bot_checks_then_review(srv, job_apply_home):
    """C4: Start goes through the bot checks, then Needs you, then (at the person's Go on on the hand-over line) the
    review pages; the person's own press sends the application (once); the summary, not a toast, ends it."""
    box = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    asked = dict(status="needs_you", need="questions", questions=[box])
    desk, jobs, seen = _chain_desk(srv, {"Example Questions": asked,
                                         "Example Bot": dict(status="needs_you", need="bot_check"),
                                         "Example Ready": dict(status="ready")})
    runs = desk.applier.runs

    async def body(page, submits):
        out = {"plan": await page.inner_text("#next-said")}
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        out["bot"] = list(seen["rounds"])
        runs[jobs["Example Bot"]].status = "running"
        runs[jobs["Example Bot"]].need = ""
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        out["pass"] = await page.evaluate(_PASS)
        runs[jobs["Example Questions"]].status = "running"
        runs[jobs["Example Questions"]].need = ""
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        out["hand"] = (await page.evaluate(_STRIP))[0]
        await page.wait_for_timeout(1300)  # (Go on isn't taken as its line comes up: REVIEW_SETTLE)
        await page.click("#waits [data-act=start-go-on]")
        await page.wait_for_selector("#waits [data-act=review-submit]")
        out["review"] = (await page.inner_text("#waits")).replace("\n", " ")
        out["sent before"] = list(seen["sent"])
        await page.wait_for_function("() => reviewArmed()")  # (nor a review line's send buttons)
        await page.click("#waits [data-act=review-submit]")
        await page.wait_for_selector("#waits .notice.info")
        out["summary"] = (await page.inner_text("#waits .notice.info")).replace("✕", "").strip()
        out["toast"] = await page.inner_text("#toast")
        out["submits"] = len(submits)
        return out

    out = run(_on_chain_page(desk, body))
    assert out["plan"] == "3 jobs need you, about 2 minutes: 1 bot check, 1 question and 1 to submit.", out
    assert out["pass"]["now"] == ["Example Questions"], out
    assert out["bot"] == [jobs["Example Bot"]], out
    assert out["hand"] == ("That's the questions and bot checks. 1 to submit next: the desk shows you its review page. "
                           "Go on Stop"), out
    assert "Reviewing Technician (Example Ready)" in out["review"] and out["sent before"] == [], out
    assert seen["sent"] == [jobs["Example Ready"]] and out["submits"] == 1, (seen, out)
    assert out["summary"] == "Done: 1 sent, 2 carrying on." and out["toast"] == "", out


def test_start_with_only_review_pages_runs_only_the_review(srv, job_apply_home, monkeypatch):
    """C4: only ready jobs wait: Start goes straight to the review. Troubleshooting skips the review stage: with
    nothing else waiting Start isn't shown."""
    desk, jobs, seen = _chain_desk(srv, {"Example One": dict(status="ready"), "Example Two": dict(status="ready")})

    async def body(page, submits):
        out = {"plan": await page.inner_text("#next-said")}
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=review-submit]")
        out["line"] = (await page.inner_text("#waits")).replace("\n", " ")
        out["pass"] = await page.evaluate("() => document.querySelector('#needs-pass').innerText")
        return out

    out = run(_on_chain_page(desk, body))
    assert out["plan"] == "2 jobs need you, about 2 minutes: 2 to submit.", out
    assert "Reviewing Technician (Example One)" in out["line"] and out["pass"] == "", out

    quiet, _, _ = _chain_desk(srv, {"Example One": dict(status="ready")})
    real = Desk.state
    monkeypatch.setattr(Desk, "state", lambda self: {
        **real(self), "settings": {**real(self)["settings"], "troubleshoot": True}})

    async def none(page, submits):
        await page.wait_for_selector("#plugin-version:not(:empty)")
        return await page.evaluate("() => document.querySelectorAll('[data-act=start-all]').length")
    assert run(_on_chain_page(quiet, none)) == 0


def test_stop_anywhere_ends_start_with_its_summary(srv, job_apply_home):
    """C4: Stop in the bot round: the desk is told the round is over, no review round begins, and the summary
    ("Done: 2 still need you.") stays until its X closes it, after which Start is offered again."""
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                         "Example Ready": dict(status="ready")})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-stop]")
        await page.click("#waits [data-act=bot-stop]")
        await page.wait_for_selector("#waits .notice.info")
        await page.wait_for_timeout(1900)  # (a refresh: no review round starts by itself)
        out = {"strip": await page.evaluate(_STRIP),
               "review": await page.locator("#waits [data-act=review-stop]").count()}
        await page.click("#waits [data-act=start-done-close]")
        await page.wait_for_selector("#waits .notice.info", state="detached")
        out["after"] = await page.evaluate(_STRIP)
        out["next"] = await page.inner_text("#next")
        return out

    out = run(_on_chain_page(desk, body))
    out["next"] = out["next"].split("\n\n")[1]
    assert out["strip"][0].startswith("Done: 2 still need you.") and out["review"] == 0, out
    assert seen["ended"] and seen["sent"] == [], seen
    assert out["after"] == [] and out["next"] == "2 jobs need you, about 2 minutes: 1 bot check and 1 to submit.", out


def test_next_leaves_a_job_for_later_and_start_goes_on(srv, job_apply_home):
    """C4: the bot round comes first; Next in it, then Next in the pass on the only question job ends Start, and
    each job counts as still needing the person in the summary."""
    box = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    asked = dict(status="needs_you", need="questions", questions=[box])
    desk, jobs, seen = _chain_desk(srv, {"Example Questions": asked,
                                         "Example Bot": dict(status="needs_you", need="bot_check")})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        await page.click("#waits [data-act=bot-next]")
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        await page.click("#needs-pass [data-act=pass-next]")  # (nothing else: the chain ends)
        await page.wait_for_selector("#waits .notice.info")
        return (await page.inner_text("#waits .notice.info")).replace("✕", "").strip()

    assert run(_on_chain_page(desk, body)) == "Done: 2 still need you."
    assert seen["rounds"] == [jobs["Example Bot"]], seen


def test_start_never_submits_by_itself(srv, job_apply_home):
    """C4: three ready jobs and no press but Next: no submit request is made and the summary says all three still
    need the person."""
    desk, jobs, seen = _chain_desk(srv, {f"Example {n}": dict(status="ready") for n in ("A", "B", "C")})

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        for _ in range(3):
            await page.wait_for_selector("#waits [data-act=review-next]")
            await page.click("#waits [data-act=review-next]")
        await page.wait_for_selector("#waits .notice.info")
        await page.wait_for_timeout(1900)
        return (await page.inner_text("#waits .notice.info")).replace("✕", "").strip(), list(submits)

    said, submits = run(_on_chain_page(desk, body))
    assert said == "Done: 3 still need you." and submits == [] and seen["sent"] == [], (said, submits, seen)


# (a button's box, and what a press at a point lands on)
_BOX = """(sel) => { const e = document.querySelector(sel); if (!e) return null; const r = e.getBoundingClientRect();
  return {l: r.left, t: r.top, r: r.right, b: r.bottom, x: r.left + r.width / 2, y: r.top + r.height / 2}; }"""
_AT = """([x, y]) => { const e = document.elementFromPoint(x, y); const b = e && e.closest('button');
  return b ? b.dataset.act || b.innerText : e ? e.tagName : null; }"""
_ACTIVE = ("() => document.activeElement === document.body ? 'BODY' "
           ": document.activeElement.dataset.act || document.activeElement.id")
_ASKED = dict(status="needs_you", need="questions",
              questions=[{"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}])


def _job_posts(page) -> list[str]:
    """The page's POSTs to a job's routes, from here on (submit, applied, round, round_end)."""
    got: list[str] = []
    page.on("request", lambda r: got.append(r.url.split("/api/job/")[1])
            if r.method == "POST" and "/api/job/" in r.url else None)
    return got


def _inside(box: dict, point: dict | None) -> bool:
    return bool(point) and box["l"] <= point["x"] <= box["r"] and box["t"] <= point["y"] <= box["b"]


def test_a_press_meant_for_the_bot_rounds_next_as_the_check_is_solved_sends_nothing(srv, job_apply_home):
    """The review of C4: the bot round ran out and the review round's "Submit this one" was drawn where its Next was,
    so a double press on Next (or one press as the check was solved) sent an application. Start now waits on a
    hand-over line, whose Go on takes no press as it comes up: a click at Next's spot within 300 ms, then a double
    click there, send nothing and mark nothing, and no review page is brought up."""
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                         "Example Ready": dict(status="ready")})
    runs = desk.applier.runs

    async def body(page, submits):
        await page.set_viewport_size({"width": 1280, "height": 860})
        posts = _job_posts(page)
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        out = {"focus in round": await page.evaluate(_ACTIVE)}
        spot = await page.evaluate(_BOX, "#waits [data-act=bot-next]")
        runs[jobs["Example Bot"]].status, runs[jobs["Example Bot"]].need = "running", ""  # (solved in the browser)
        await page.wait_for_selector("#waits [data-act=bot-next]", state="detached")
        out["under"] = await page.evaluate(_AT, [spot["x"], spot["y"]])
        await page.mouse.click(spot["x"], spot["y"])
        out["strip after one"] = await page.evaluate(_STRIP)
        await page.mouse.dblclick(spot["x"], spot["y"])
        await page.wait_for_timeout(1500)
        out["posts"], out["strip"] = list(posts), await page.evaluate(_STRIP)
        out["focus"] = await page.evaluate(_ACTIVE)
        return out

    out = run(_on_chain_page(desk, body))
    assert not [p for p in out["posts"] if p.endswith(("/submit", "/applied"))], out
    assert seen["sent"] == [] and runs[jobs["Example Ready"]].status == "ready", (seen, out)
    assert seen["rounds"] == [jobs["Example Bot"]], seen  # (the review page wasn't brought up)
    assert out["strip after one"][0].startswith("That's the bot checks. 1 to submit next: the desk shows you its "
                                                "review page."), out
    assert out["focus in round"] == "bot-next", out


def test_the_hand_over_line_waits_for_go_on_and_its_stop_ends_start(srv, job_apply_home):
    """C4's hand-over: after the pass, no review page comes up by itself; the line says what's done and what's next,
    with Go on (the keyboard on it) and Stop. Stop ends Start with its summary (the keyboard on its close, then on
    Start); on another desk Go on brings up the first review page."""
    desk, jobs, seen = _chain_desk(srv, {"Example Questions": _ASKED, "Example Ready": dict(status="ready"),
                                         "Example Two": dict(status="ready")})
    runs = desk.applier.runs

    async def body(page, submits):
        posts = _job_posts(page)
        await page.click("[data-act=start-all]")
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        runs[jobs["Example Questions"]].status, runs[jobs["Example Questions"]].need = "running", ""
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        out = {"focus": await page.evaluate(_ACTIVE)}
        await page.wait_for_timeout(2500)  # (refreshes: nothing comes up by itself)
        out["strip"], out["posts"] = await page.evaluate(_STRIP), list(posts)
        await page.click("#waits [data-act=start-stop]")
        await page.wait_for_selector("#waits .notice.info")
        out["summary"] = (await page.inner_text("#waits .notice.info")).replace("✕", "").strip()
        out["focus after stop"] = await page.evaluate(_ACTIVE)
        out["said"] = await page.evaluate("() => document.querySelector('#waits [role=status]').textContent")
        await page.click("#waits [data-act=start-done-close]")
        await page.wait_for_selector("#waits .notice.info", state="detached")
        out["focus after close"] = await page.evaluate(_ACTIVE)
        return out

    out = run(_on_chain_page(desk, body))
    assert out["strip"][0] == ("That's the questions. 2 to submit next: the desk shows you each review page. Go on "
                               "Stop"), out
    assert "Reviewing" not in " ".join(out["strip"]) and seen["rounds"] == [] and out["posts"] == [], (out, seen)
    assert out["focus"] == "start-go-on", out
    assert out["summary"] == "Done: 1 carrying on, 2 still need you." == out["said"], out
    assert out["focus after stop"] == "start-done-close" and out["focus after close"] == "start-all", out

    desk, jobs, seen = _chain_desk(srv, {"Example Questions": _ASKED, "Example Ready": dict(status="ready")})
    runs = desk.applier.runs

    async def go_on(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        runs[jobs["Example Questions"]].status, runs[jobs["Example Questions"]].need = "running", ""
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        await page.wait_for_timeout(1300)
        await page.click("#waits [data-act=start-go-on]")
        await page.wait_for_selector("#waits [data-act=review-next]")
        order = await page.evaluate("() => [...document.querySelectorAll('#waits [data-key=review] button')]"
                                    ".map((b) => b.dataset.act)")
        return order, await page.evaluate(_ACTIVE)

    order, focus = run(_on_chain_page(desk, go_on))
    assert seen["rounds"] == [jobs["Example Ready"]] and seen["sent"] == [], seen
    assert order == ["review-next", "review-stop", "review-submit", "review-applied"] and focus == "review-next", order

    # (a CAPTCHA to tick before its Submit: said before the review, on the hand-over line, and again on its review line)
    desk, jobs, seen = _chain_desk(srv, {"Example Questions": _ASKED,
                                         "Example Captcha": dict(status="needs_you", need="captcha")})
    runs = desk.applier.runs

    async def captcha(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        runs[jobs["Example Questions"]].status, runs[jobs["Example Questions"]].need = "running", ""
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        hand = (await page.evaluate(_STRIP))[0]
        await page.wait_for_timeout(1300)
        await page.click("#waits [data-act=start-go-on]")
        await page.wait_for_selector("#waits [data-key=review]")
        return hand, (await page.evaluate(_STRIP))[0]

    hand, line = run(_on_chain_page(desk, captcha))
    assert hand == ("That's the questions. 1 to submit next: the desk shows you its review page. It has a CAPTCHA to "
                    "tick first. Go on Stop"), hand
    assert "Tick its CAPTCHA" in line and seen["sent"] == [], line


def test_a_double_press_on_start_with_only_review_pages_sends_and_marks_nothing(srv, job_apply_home):
    """The review of C4: with only review pages waiting, Start opens the review round at once, and a double press's
    second landed on "I submitted it myself". Now nothing the second press can reach sends or marks a job."""
    for width in (1280, 1100):
        desk, jobs, seen = _chain_desk(srv, {"Example One": dict(status="ready"), "Example Two": dict(status="ready")})

        async def body(page, submits, width=width):
            await page.set_viewport_size({"width": width, "height": 860})
            posts = _job_posts(page)
            await page.wait_for_selector("[data-act=start-all]")
            await page.dblclick("[data-act=start-all]")
            await page.wait_for_timeout(1500)
            return list(posts)

        posts = run(_on_chain_page(desk, body))
        assert not [p for p in posts if p.endswith(("/submit", "/applied"))], (width, posts)
        assert seen["sent"] == [] and all(desk.applier.runs[j].status == "ready" for j in jobs.values()), (width, seen)


@pytest.mark.slow
def test_submit_this_one_is_never_where_a_step_button_was(srv, job_apply_home):
    """The review of C4 (1c): at the widths a desk window has (860 high), "Submit this one" and "I submitted it myself"
    aren't drawn where Start, the bot round's Next or Stop, or the hand-over's Go on or Stop were a press ago; Go on
    isn't where Submit this one comes."""
    widths = (1180, 1220, 1264, 1280, 1366)
    seen_at = {}
    for width in widths:
        desk, jobs, _ = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                          "Example Ready": dict(status="ready")})
        runs = desk.applier.runs

        async def body(page, submits, width=width, runs=runs, bot=jobs["Example Bot"]):
            await page.set_viewport_size({"width": width, "height": 860})
            await page.wait_for_selector("[data-act=start-all]")
            spots = {"start": await page.evaluate(_BOX, "[data-act=start-all]")}
            await page.click("[data-act=start-all]")
            await page.wait_for_selector("#waits [data-act=bot-next]")
            spots["bot next"] = await page.evaluate(_BOX, "#waits [data-act=bot-next]")
            spots["bot stop"] = await page.evaluate(_BOX, "#waits [data-act=bot-stop]")
            runs[bot].status, runs[bot].need = "running", ""
            await page.wait_for_selector("#waits [data-act=start-go-on]")
            spots["go on"] = await page.evaluate(_BOX, "#waits [data-act=start-go-on]")
            spots["hand stop"] = await page.evaluate(_BOX, "#waits [data-act=start-stop]")
            await page.wait_for_timeout(1300)
            await page.click("#waits [data-act=start-go-on]")
            await page.wait_for_selector("#waits [data-act=review-submit]")
            spots["submit"] = await page.evaluate(_BOX, "#waits [data-act=review-submit]")
            spots["applied"] = await page.evaluate(_BOX, "#waits [data-act=review-applied]")
            spots["review next"] = await page.evaluate(_BOX, "#waits [data-act=review-next]")
            return spots
        seen_at[width] = run(_on_chain_page(desk, body))
    print("\nC4 positions", json.dumps({w: {k: [round(b[c]) for c in ("l", "t", "r", "b")] for k, b in s.items()}
                                        for w, s in seen_at.items()}))
    for width, spots in seen_at.items():
        for sender in ("submit", "applied"):
            for step in ("start", "bot next", "bot stop", "go on", "hand stop"):
                assert not _inside(spots[sender], spots[step]), (width, sender, step, spots)
        assert spots["review next"]["l"] < spots["submit"]["l"], (width, spots)


def test_the_plan_counts_what_needs_you_count_says_in_plain_words(srv, job_apply_home):
    """The review of C4 (5, 7): a job only waiting for the desk's own try again isn't in Next's sentence (alone, no
    Start); one job "needs you"."""
    import time as _time
    def one(name, part):
        return f"Technician at {name} needs you, about 1 minute: {part}."
    cases = [({"Example Retry": dict(status="needs_you", need="stuck", retry_at=_time.time() + 600)}, None),
             ({"Example Questions": _ASKED}, one("Example Questions", "1 question")),
             ({"Example Stuck": dict(status="needs_you", need="stuck")}, one("Example Stuck", "1 to look at")),
             ({"Example Stuck": dict(status="needs_you", need="stuck"),
               "Example Retry": dict(status="needs_you", need="stuck", retry_at=_time.time() + 600),
               "Example Ready": dict(status="ready")},
               "2 jobs need you, about 2 minutes: 1 to look at and 1 to submit."),
             ({"Example Bot": dict(status="needs_you", need="bot_check")}, one("Example Bot", "1 bot check"))]
    for shapes, plan in cases:
        desk, _, _ = _chain_desk(srv, shapes)

        async def body(page, submits):
            await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
            await page.wait_for_timeout(300)
            return {"starts": await page.locator("[data-act=start-all]").count(),
                    "said": await page.inner_text("#next-said")}

        out = run(_on_chain_page(desk, body))
        if plan is None:
            assert out["starts"] == 0, out
        else:
            assert out["starts"] == 1 and out["said"] == plan, (plan, out)


def test_the_summary_counts_the_jobs_start_came_to_and_tells_sent_from_marked(srv, job_apply_home):
    """The review of C4 (6, 8, 10): a job that became ready during Start is counted; "sent" is only one the person sent
    with the desk's Submit, and one they said they submitted themselves is "marked as submitted"; the summary is put
    in the strip's live region once, not again at each refresh."""
    desk, jobs, seen = _chain_desk(srv, {"Example Questions": _ASKED,
                                         "Example Check": dict(status="needs_you", need="check_submit"),
                                         "Example Later": dict(status="running")})
    runs = desk.applier.runs

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_function(_NOW_IS, arg="Example Questions")
        runs[jobs["Example Later"]].status = "ready"  # (came to its review page during Start)
        await page.click("#needs-pass [data-act=pass-next]")
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        await page.wait_for_timeout(1300)
        await page.click("#waits [data-act=start-go-on]")
        for _ in range(2):
            await page.wait_for_selector("#waits [data-act=review-applied]")
            await page.wait_for_function("() => reviewArmed()")
            name = await page.inner_text("#waits [data-key=review] strong")
            await page.click("#waits [data-act=review-applied]" if "Example Check" in name
                             else "#waits [data-act=review-submit]")
            await page.wait_for_function("(n) => !document.querySelector('#waits [data-key=review] strong')"
                                         "?.innerText.includes(n)", arg=name.split("(")[1])
        await page.wait_for_selector("#waits .notice.info")
        changes = await page.evaluate("""() => { const r = document.querySelector('#waits [role=status]');
          window.__said = []; new MutationObserver(() => window.__said.push(r.textContent))
            .observe(r, {childList: true, characterData: true, subtree: true}); return r.textContent; }""")
        await page.wait_for_timeout(3500)  # (refreshes)
        return {"summary": (await page.inner_text("#waits .notice.info")).replace("✕", "").strip(), "said": changes,
                "said again": await page.evaluate("() => window.__said"),
                "roles": await page.locator("#waits [role=status]").count()}

    out = run(_on_chain_page(desk, body))
    assert out["summary"] == "Done: 1 sent, 1 marked as submitted, 1 still needs you." == out["said"], out
    assert out["said again"] == [] and out["roles"] == 1, out
    assert seen["sent"] == [jobs["Example Later"]], seen


def test_the_guards_on_start_hold(srv, job_apply_home):
    """The review of C4: guards no other test notices losing. A second Start press (one sent before the first's
    redraw) doesn't start Start again (the job left for later stays left); hand-overs queued before a Stop do
    nothing after it; Openings' Solve them in the pass doesn't open the hand-over with the pass still on; and the
    bot round's line still offers Alert me when one comes up."""
    desk, jobs, seen = _chain_desk(srv, {"Example A": _ASKED, "Example B": _ASKED,
                                         "Example Bot": dict(status="needs_you", need="bot_check"),
                                         "Example Ready": dict(status="ready")})
    runs = desk.applier.runs

    async def body(page, submits):
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        await page.click("#waits [data-act=bot-next]")  # (the bot check left for later: the pass)
        await page.wait_for_function(_NOW_IS, arg="Example A")
        await page.click("#needs-pass [data-act=pass-next]")
        await page.wait_for_function(_NOW_IS, arg="Example B")
        await page.evaluate("""() => { const b = document.createElement('button'); b.dataset.act = 'start-all';
          document.body.append(b); b.click(); b.remove(); }""")
        await page.wait_for_timeout(1700)
        out = {"pass": await page.evaluate(_PASS)}
        await page.evaluate("""() => { const b = document.createElement('button'); b.dataset.act = 'bot-round';
          document.body.append(b); b.click(); b.remove(); }""")  # (Openings' Solve them, pressed in the pass)
        await page.wait_for_selector("#waits [data-act=bot-next]")
        out["alerts"] = await page.locator("#waits [data-key=bot] [data-act=alerts]").count()
        runs[jobs["Example Bot"]].status, runs[jobs["Example Bot"]].need = "running", ""
        await page.wait_for_selector("#waits [data-act=bot-next]", state="detached")
        await page.wait_for_timeout(1700)
        out["in pass"] = {"strip": await page.evaluate(_STRIP), "pass": await page.evaluate(_PASS)}
        await page.click("#needs-pass [data-act=pass-next]")
        await page.wait_for_selector("#waits [data-act=start-go-on]")
        out["after stop"] = await page.evaluate("""() => { document.querySelector('[data-act=start-stop]').click();
          const said = startDone; startAfterBots(); finishStart(); return [said, startDone, !!startRun]; }""")
        await page.wait_for_timeout(1700)
        out["strip"] = await page.evaluate(_STRIP)
        return out

    out = run(_on_chain_page(desk, body))
    assert out["pass"]["now"] == ["Example B"], out
    assert out["alerts"] == 1, out
    assert out["in pass"]["pass"]["now"] == ["Example B"], out
    assert not [s for s in out["in pass"]["strip"] if s.startswith("That's")], out
    said, after, on = out["after stop"]
    assert said == after and not on and said.startswith("Done:"), out
    assert not [s for s in out["strip"] if s.startswith(("That's", "Reviewing"))], out
    assert seen["rounds"] == [jobs["Example Bot"]] * 2, seen


def test_a_reload_in_a_round_tells_the_desk_it_ended(srv, job_apply_home):
    """The review of C4 (11): a reload or close during a round left it on at the server; the page now tells it, with a
    request that outlives the page."""
    desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check")})

    async def body(page, submits):
        # (the round's own request answered first: a reload that cuts it off has the page end the round for that
        # too, and the desk was then told twice: main's CI, Dec 4)
        async with page.expect_response("**/api/job/*/round"):
            await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=bot-next]")
        before = len(seen["ended"])
        await page.reload()
        await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
        for _ in range(30):
            if len(seen["ended"]) > before:
                break
            await page.wait_for_timeout(100)
        return before, len(seen["ended"])

    before, after = run(_on_chain_page(desk, body))
    assert before == 0 and after == 1, (before, after)


def test_a_hand_over_by_itself_leaves_the_keyboard_where_the_person_put_it(srv, job_apply_home):
    """C4's second review: a bot check solved in the browser hands over by itself, and the keyboard went to Go on even
    from a Ready card's own Submit, or its More button. It moves only from where Start's own steps leave it:
    nowhere, the strip, or the pass's header."""
    out = {}
    for where in ("card", "more", "strip"):
        desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                             "Example Ready": dict(status="ready")})

        async def body(page, submits, where=where, runs=desk.applier.runs, bot=jobs["Example Bot"]):
            await page.click("[data-act=start-all]")
            await page.wait_for_selector("#waits [data-act=bot-next]")
            target = {"card": "#done .task [data-job-act=submit]", "more": "#done .task [data-more-button]",
                      "strip": "#waits [data-act=bot-next]"}[where]
            await page.focus(target)
            before = await page.evaluate("() => document.activeElement.outerHTML.slice(0, 120)")
            runs[bot].status, runs[bot].need = "running", ""  # (solved in the browser)
            await page.wait_for_selector("#waits [data-act=start-go-on]")
            await page.wait_for_timeout(300)
            return before, await page.evaluate("() => document.activeElement.outerHTML.slice(0, 120)"), \
                await page.evaluate(_ACTIVE)

        out[where] = run(_on_chain_page(desk, body))
    assert out["card"][1] == out["card"][0] and "submit" in out["card"][0], out
    assert out["more"][1] == out["more"][0] and "data-more-button" in out["more"][0], out
    assert out["strip"][2] == "start-go-on", out


def test_go_on_takes_no_press_meant_for_the_last_bot_checks_next(srv, job_apply_home):
    """C4's second review: at 1,440 wide Go on is drawn where the bot round's Next was, so a double press on the last
    check's Next pressed Go on with its second; and Enter held on that Next handed over, put the keyboard on Go on and
    a repeat pressed it. Neither brings a review page up."""
    out = {}
    for how in ("double", "held"):
        desk, jobs, seen = _chain_desk(srv, {"Example Bot": dict(status="needs_you", need="bot_check"),
                                             "Example Ready": dict(status="ready")})

        async def body(page, submits, how=how):
            await page.set_viewport_size({"width": 1440, "height": 860})
            await page.click("[data-act=start-all]")
            await page.wait_for_selector("#waits [data-act=bot-next]")
            spot = await page.evaluate(_BOX, "#waits [data-act=bot-next]")
            if how == "double":
                # (a double press at a person's pace: the second as the hand-over line has come up)
                await page.mouse.click(spot["x"], spot["y"])
                await page.wait_for_selector("#waits [data-act=start-go-on]")
                # (the second lands on Go on, wherever this machine's fonts draw it: at the desk's own it is drawn
                # where Next was)
                spot = await page.evaluate(_BOX, "#waits [data-act=start-go-on]")
                under = await page.evaluate(_AT, [spot["x"], spot["y"]])
                await page.mouse.click(spot["x"], spot["y"], click_count=2)
                await page.wait_for_timeout(1500)
            else:
                await page.focus("#waits [data-act=bot-next]")
                await page.keyboard.down("Enter")
                for _ in range(50):  # (about 3 s of the key's repeats)
                    await page.keyboard.down("Enter")
                    await page.wait_for_timeout(60)
                await page.keyboard.up("Enter")
                under = await page.evaluate(_ACTIVE)
                await page.wait_for_timeout(500)
            return under, await page.evaluate(_STRIP)

        out[how] = run(_on_chain_page(desk, body)), list(seen["rounds"]), list(seen["sent"]), jobs
    for how, ((under, strip), rounds, sent, jobs) in out.items():
        assert jobs["Example Ready"] not in rounds and sent == [], (how, out)
        assert strip[0].startswith("That's the bot checks."), (how, out)
    assert out["double"][0][0] == "start-go-on", out  # (the second press did land on Go on)
    assert out["held"][0][0] == "start-go-on", out


def test_a_job_whose_submit_here_was_refused_and_then_marked_is_counted_as_marked(srv, job_apply_home):
    """C4's second review: "sent" in Start's summary was checked before "marked", so an application whose Submit here
    was refused and that the person then said they submitted themselves counted as sent."""
    desk, jobs, seen = _chain_desk(srv, {"Example Ready": dict(status="ready")})

    def refused(job_id):
        raise ValueError("The site refused it.")
    desk.applier.submit_now = refused

    async def body(page, submits):
        page.on("dialog", lambda d: d.dismiss())
        await page.click("[data-act=start-all]")
        await page.wait_for_selector("#waits [data-act=review-submit]")
        await page.wait_for_function("() => reviewArmed()")
        await page.click("#waits [data-act=review-submit]")
        await page.wait_for_timeout(800)
        await page.wait_for_function("() => reviewArmed()")
        await page.click("#waits [data-act=review-applied]")
        await page.wait_for_selector("#waits .notice.info")
        return (await page.inner_text("#waits .notice.info")).replace("✕", "").strip()

    assert run(_on_chain_page(desk, body)) == "Done: 1 marked as submitted."

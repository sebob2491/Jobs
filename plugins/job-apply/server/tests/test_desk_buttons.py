"""The desk's buttons that no test pressed through the page (the design of Oct 18, A9): Carry on with the queue on the
notice of jobs back after a restart (and Clear the queue beside it), Undo on a skipped job's row, Show in browser,
Clear, the review round's Stop, and the header's This week, Safety, Notes and What and where. Each is pressed in the
real page; the test checks the call it made to the desk (or that it made none) and what the page shows after."""

import asyncio
import contextlib
import json
import time
from urllib.parse import urlsplit

import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, press_menu, run
from test_desk import _history_line, _note, _stopped_desk

from job_apply import report
from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

# the page's own refresh and its "looked at the openings": every page makes them, whatever is pressed
_POLLS = ("/api/state", "/api/seen")


@contextlib.asynccontextmanager
async def _desk_page(desk: Desk, dialogs: list[str] | None = None, at: str = "home"):
    """The desk started, its page open on its page `at` (the one the card a test presses is on) in a browser of the
    person's own; with the list of the calls the page makes to
    the desk's API besides its refresh (method, path with its query, the JSON sent), and the alerts and confirms it
    shows (accepted) in `dialogs`."""
    calls: list[tuple[str, str, object]] = []

    def record(request) -> None:
        url = urlsplit(request.url)
        if not url.path.startswith("/api/") or url.path in _POLLS:
            return
        body = request.post_data
        calls.append((request.method, url.path + (f"?{url.query}" if url.query else ""),
                      json.loads(body) if body else None))

    await desk.start(port=0, open_browser=False)
    try:
        async with person_browser() as browser:
            page = await browser.new_page()
            page.on("request", record)
            page.on("dialog", lambda d: (dialogs.append(d.message) if dialogs is not None else None,
                                         asyncio.ensure_future(d.accept())))
            await open_desk(page, desk, at)
            await page.wait_for_selector("#plugin-version:not(:empty)")  # the page has its state
            yield page, calls
            await browser.close()
    finally:
        await desk.stop()


async def _until(check, about: object = None, timeout: float = 10) -> None:
    start = time.monotonic()
    while not check():
        if time.monotonic() - start > timeout:
            raise AssertionError(f"timed out: {about() if callable(about) else about}")
        await asyncio.sleep(0.05)


def _idle_desk(srv) -> Desk:
    desk = Desk(srv)
    desk.applier.start = lambda: None  # (the queue isn't worked: what the press did is what's looked at)
    desk.search.update(status="done", at=time.time())  # (recent: opening the page searches nothing)
    return desk


def test_resume_queue_on_the_restored_notice_lets_the_jobs_back_go_on(srv):
    """Jobs queued again after a restart wait, paused, under a notice with Carry on with the queue: pressed, the queue
    goes on, the notice goes and the header's button is Pause queue again."""
    from job_apply.pipeline import Run

    desk = _idle_desk(srv)
    job = srv.add_job(url="https://careers.example.com/fab/1", title="Technician", company="Example Fab")["job"]
    a = desk.applier
    a.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab", status="queued")
    a.tasks.append(("apply", job["id"]))
    a._restored_ids.add(job["id"])
    a.paused = True
    assert "Press Carry on with the queue." in a.restored_notice()

    async def go():
        async with _desk_page(desk) as (page, calls):
            notice = page.locator("#notices .waiting", has_text="back in the queue")
            await notice.wait_for()
            assert await page.inner_text("#pause-btn") == "Carry on with the queue (1 waiting)"
            await notice.locator("[data-act=resume]").click()
            await notice.wait_for(state="detached")
            await page.wait_for_selector("#pause-btn:text-is('Pause queue')")
            assert "Paused" not in await page.inner_text("#work")
            return calls

    calls = run(go())
    assert calls == [("POST", "/api/queue/resume", {})], calls
    assert not a.paused and a.restored_notice() is None and [j for _, j in a.tasks] == [job["id"]]


def test_clear_the_queue_takes_out_the_jobs_not_begun_and_leaves_the_rest(srv):
    """The owner, Oct 24: 58 jobs back after a restart, paused, and no way to empty the queue to search again but Carry
    on (starting all 58) or a Skip on each card. Clear the queue, on the notice and beside Carry on in the header, asks
    first, then takes out each job not begun (waiting its turn, or held before its tab opens for a tailored resume),
    never skipped: back in the openings, to apply to again. A job begun keeps its card, one the person carried on with
    stays queued, and their Submit goes on. The pause that came with the restart ends with it."""
    from job_apply.pipeline import Run

    desk = _idle_desk(srv)
    a = desk.applier
    ids = [srv.add_job(url=f"https://careers.example.com/fab/{i}", title=f"Technician {i}",
                       company="Example Fab")["job"]["id"] for i in range(6)]
    waiting, waiting_too, tailor, begun, carried, ready = ids
    for job_id in (waiting, waiting_too):
        a.runs[job_id] = Run(job_id, "Technician", "Example Fab", status="queued")
        a.tasks.append(("apply", job_id))
        a._restored_ids.add(job_id)
    a.runs[tailor] = Run(tailor, "Technician", "Example Fab", status="needs_you", need="tailor", code="tailor")
    a.runs[begun] = Run(begun, "Technician", "Example Fab", status="needs_you", need="restarted", code="restarted",
                        left_at_restart=True, started=True)
    a.runs[carried] = Run(carried, "Technician", "Example Fab", status="queued", started=True)
    a.tasks.append(("apply", carried))
    a.pressed.add(carried)
    a.runs[ready] = Run(ready, "Technician", "Example Fab", status="ready", started=True, submit_pressed=True)
    a.tasks.append(("submit", ready))
    a.paused = a._restore_held = True  # (paused by the restart, not by the person's Pause queue)
    said: list[str] = []

    async def go():
        async with _desk_page(desk, said) as (page, calls):
            notice = page.locator("#notices .waiting", has_text="back in the queue")
            await notice.wait_for()
            header = page.locator("#clear-queue-btn")
            await header.wait_for()
            await notice.locator("[data-act=clear-queue]").click()
            await notice.wait_for(state="detached")
            await header.wait_for(state="hidden")
            await page.wait_for_selector("#pause-btn:text-is('Pause queue')")
            return calls

    calls = run(go())
    assert calls == [("POST", "/api/queue/clear", {})], calls
    assert said == ["Take the 3 jobs not started yet out of the queue? They go back to the openings, not skipped, and "
                    "you can apply to them again. Jobs already begun keep their cards."], said
    assert set(a.runs) == {begun, carried, ready} and list(a.tasks) == [("apply", carried), ("submit", ready)]
    assert not a.paused and a.restored_notice() is None and carried in a.pressed
    assert {srv.tracker().get(j)["status"] for j in (waiting, waiting_too, tailor)} == {"saved"}


def test_the_restart_notice_offers_clear_the_queue_only_with_jobs_to_clear(srv):
    """A restart's jobs back that were all begun before it: Clear the queue would take none out, so neither the notice
    nor the header offers it; Carry on with the queue does."""
    from job_apply.pipeline import Run

    desk = _idle_desk(srv)
    a = desk.applier
    job_id = srv.add_job(url="https://careers.example.com/fab/1", title="Technician",
                         company="Example Fab")["job"]["id"]
    a.runs[job_id] = Run(job_id, "Technician", "Example Fab", status="queued", started=True)
    a.tasks.append(("apply", job_id))
    a._restored_ids.add(job_id)
    a.paused = a._restore_held = True

    async def go():
        async with _desk_page(desk) as (page, calls):
            notice = page.locator("#notices .waiting", has_text="back in the queue")
            await notice.locator("[data-act=resume]").wait_for()
            return await notice.locator("[data-act=clear-queue]").count(), await page.is_hidden("#clear-queue-btn")

    assert run(go()) == (0, True)


def test_undo_on_a_skipped_jobs_row_puts_it_back_in_the_queue(srv):
    """Undo on the row of a job skipped in this desk: the call names that job, the job is queued again, and its row
    says so (no Undo, its box not ticked: it's under way)."""
    from job_apply.pipeline import Run

    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="skipped")})
    job_id = jobs["Example Fab"]
    srv.update_job(job_id, status="skipped")

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            row = page.locator("#rows li.row", has_text="Example Fab")
            await row.locator("button[data-job-act=unskip]").click()
            await row.locator(".pill:text-is('Queued')").wait_for()
            undo_left = await row.locator("button[data-job-act=unskip]").count()
            box = row.locator("input[type=checkbox]")
            return calls, undo_left, await box.is_checked(), await box.is_disabled()

    calls, undo_left, checked, disabled = run(go())
    assert calls == [("POST", f"/api/job/{job_id}/unskip", {})], calls
    assert undo_left == 0 and not checked and disabled
    assert isinstance(desk.applier.runs[job_id], Run) and desk.applier.runs[job_id].status == "queued"
    assert [j for _, j in desk.applier.tasks] == [job_id]


def test_show_me_brings_the_jobs_tab_up_or_says_its_closed(srv):
    """Show in browser on the banner of the job holding the queue (on another page) brings its tab to the front; on a
    job whose tab is closed the desk answers 409 and the page says so, pointing to Carry on."""
    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="needs_you", need="sign_in", blocking=True),
                                     "Example Litho": dict(status="needs_you", need="stuck")})
    fab, litho = jobs["Example Fab"], jobs["Example Litho"]
    shown: list[int] = []

    async def focus(job_id):  # (the desk's own: run.page.bring_to_front, or False with no tab)
        shown.append(job_id)
        return job_id == fab
    desk.applier.focus = focus
    said: list[str] = []

    async def go():
        async with _desk_page(desk, said) as (page, calls):
            await press_menu(page, "openings")
            await page.click(f"#notices .waiting [data-job='{fab}'][data-job-act=show]")
            await _until(lambda: shown, "Show in browser reached the desk")
            await press_menu(page, "home")
            await page.click(f"#needs [data-job='{litho}'][data-job-act=show]")
            await _until(lambda: said, "the page said the tab is closed")
            return calls

    calls = run(go())
    assert calls == [("POST", f"/api/job/{fab}/show", {}), ("POST", f"/api/job/{litho}/show", {})], calls
    assert shown == [fab, litho]
    assert said == ["Its tab is closed. Press Carry on to open it again."], said
    assert desk.applier.runs[litho].status == "needs_you"  # (nothing else done to it)


def test_show_in_browser_on_a_closed_tab_names_the_cards_own_button_and_brings_it_into_view(srv):
    """The review of C3: "Press Carry on to open it again" was said on a questions card, whose button is Save and carry
    on, and on a card waiting to be tried again after the site's error, whose Carry on is under More. The desk's answer
    says the tab is closed (tab_closed); the page names that card's own button, and draws it in view if it was under
    More."""
    desk, jobs = _stopped_desk(srv, {
        "Example Fab": dict(status="needs_you", need="stuck", code="site_went_wrong", retry_at=time.time() + 3600),
        "Example Litho": dict(status="needs_you", need="questions", code="questions",
                              questions=[{"id": "1", "label": "Desired salary", "kind": "text", "required": True}])})
    fab, litho = jobs["Example Fab"], jobs["Example Litho"]

    async def focus(job_id):  # (every tab closed)
        return False
    desk.applier.focus = focus
    said: list[str] = []

    async def go():
        async with _desk_page(desk, said) as (page, calls):
            await page.evaluate(
                "() => document.querySelectorAll('[data-open][aria-expanded=false]').forEach((b) => b.click())")
            where = f"#needs .task[data-task='{fab}'] [data-job-act=resume]"
            before = await page.evaluate(f"() => !!document.querySelector(\"{where}\").closest('.more')")
            await page.click(f"#needs [data-job='{fab}'][data-job-act=show]")
            await _until(lambda: said, "the page said the tab is closed")
            await page.wait_for_timeout(300)
            after = await page.evaluate(f"""() => {{ const b = document.querySelector("{where}");
              return !b.closest('.more') && !!b.getClientRects().length; }}""")
            await page.click(f"#needs [data-job='{litho}'][data-job-act=show]")
            await _until(lambda: len(said) == 2, "the page said the tab is closed again")
            return before, after

    before, after = run(go())
    assert said == ["Its tab is closed. Press Carry on to open it again.",
                    "Its tab is closed. Press Save and carry on to open it again."], said
    assert before is True and after is True, (before, after)


def test_clear_unticks_every_opening_and_calls_nothing(srv):
    """Clear, in the apply bar: every ticked opening unticked, Apply disabled again (the bar hidden), and nothing sent
    to the desk (ticking is the page's own)."""
    desk = _idle_desk(srv)
    fit = {"score": 80, "reasons": ["title matches"], "concerns": [], "blocked": False, "recommended": True}
    desk.listings = [{"company": f"Example {name}", "title": "Technician", "url": f"https://careers.example.com/{i}",
                      "location": "Phoenix, AZ", "fit": fit} for i, name in enumerate(("Fab", "Litho", "Etch"))]

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            await page.evaluate("selectRecommended()")
            await page.wait_for_selector("#apply:text-is('Apply to 3 jobs')")
            ticked = await page.locator("[data-pick]:checked").count()
            await page.click("[data-act=select-none]")
            await page.wait_for_selector("#apply", state="hidden")  # (the apply bar, hidden with nothing ticked)
            await page.wait_for_timeout(1700)  # (a refresh: nothing comes back ticked)
            return (calls, ticked, await page.locator("[data-pick]:checked").count(), await page.is_disabled("#apply"),
                    await page.inner_text("#apply-hint"))

    calls, ticked, left, disabled, hint = run(go())
    assert ticked == 3 and left == 0 and disabled, (ticked, left, disabled)
    assert hint == "Tick the jobs to apply to.", hint
    assert calls == [], calls
    assert not desk.applier.tasks


def test_stop_ends_the_review_round_and_the_banner_offers_it_again(srv):
    """Stop in the review round: the desk is told the round is over (round_end), Next offers Start again (the strip
    has Start's summary), and nothing is sent or marked."""
    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="ready"),
                                     "Example Litho": dict(status="needs_you", need="your_submit")})
    a = desk.applier
    shown, ended = [], []

    async def focus(job_id):
        shown.append(job_id)
        return True
    a.focus = focus
    end_round = a.end_round
    a.end_round = lambda: (ended.append(True), end_round())
    a.submit_now = a.mark_applied = lambda job_id: pytest.fail("nothing is sent in this test")

    async def go():
        async with _desk_page(desk) as (page, calls):
            await page.click("[data-act=start-all]")
            await page.wait_for_selector("#waits [data-act=review-stop]")
            await _until(lambda: shown, "the round brought the first one up")
            await page.click("#waits [data-act=review-stop]")
            await page.wait_for_selector("[data-act=start-all]")
            await _until(lambda: ended, "the desk was told the round ended")
            await page.wait_for_timeout(1700)  # (a refresh: the round doesn't start again by itself)
            banner = await page.inner_text("#next-said") + " " + await page.inner_text("#waits")
            return calls, banner, await page.locator("#waits [data-act=review-stop]").count()

    calls, banner, stops = run(go())
    first = jobs["Example Fab"]  # (the one stopped first)
    assert calls == [("POST", f"/api/job/{first}/round", {}), ("POST", "/api/job/0/round_end", {})], calls
    assert shown == [first] and ended == [True]
    assert "Reviewing" not in banner and ": 2 to submit." in banner and stops == 0, banner
    assert a.round_job is None  # (the desk's own start_round and end_round: no round held)


def test_this_week_opens_with_the_desks_last_7_days(srv, job_apply_home):
    """This week asks the desk for the last 7 days (/api/history?days=7) and shows what it says in its window; Close
    shuts it."""
    now = time.time()
    (job_apply_home / "runs.jsonl").write_text(json.dumps(_history_line(
        now, 0.5, 4.0, job_id=1, company="Example Fab", title="Technician", host="careers.example.com",
        outcome="ready", reason="Filled and waiting on the review page.")) + "\n", encoding="utf-8")
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk) as (page, calls):
            await page.click("#week-btn")
            await page.wait_for_selector("#week[open] #week-recent li")
            body = await page.inner_text("#week-body")
            await page.click("#week [data-act=week-close]")
            await page.wait_for_selector("#week[open]", state="detached")
            return calls, body

    calls, body = run(go())
    assert calls == [("GET", "/api/history?days=7", None)], calls
    assert "Filled up to their review page: 1 job. Sent by the desk: 0 jobs." in body, body
    assert "Example Fab · Technician" in body and "at its review page (4 min)" in body, body


def test_safety_opens_with_each_setting_as_the_desk_acts_on_it(srv, job_apply_home):
    """Safety asks the desk for its settings as they are now (/api/safety) and lists each one, by its key, in its
    window."""
    desk = _idle_desk(srv)
    lines = desk.safety()["lines"]

    async def go():
        async with _desk_page(desk, at="settings/applying") as (page, calls):  # (Safety: Settings, Applying)
            await page.click("#safety-btn")
            await page.wait_for_selector("#safety[open] #safety-body li")
            keys = await page.eval_on_selector_all("#safety-body li", "ls => ls.map((l) => l.dataset.safety)")
            first = await page.inner_text("#safety-body li >> nth=0")
            await page.click("[data-act=safety-close]")
            await page.wait_for_selector("#safety[open]", state="detached")
            return calls, keys, first

    calls, keys, first = run(go())
    # (the Applying panel asks for What the desk has learned as it opens; Safety's press asks /api/safety once)
    assert calls == [("GET", "/api/learned", None), ("GET", "/api/safety", None)], calls
    assert keys == [line["key"] for line in lines] and len(keys) > 3, keys
    assert (first.startswith(f"{lines[0]['name']}: {lines[0]['value']}.")
            and f"Where: {lines[0]['where']}." in first), first


def test_notes_opens_the_notes_as_the_one_issue_they_make(srv, job_apply_home):
    """Notes (N) asks the desk for its notes (/api/notes/show) and shows them as the issue they make, its GitHub link
    beside them; nothing is cleared by opening it."""
    for i in range(2):
        _note(i + 1, reason=f"stop {i}")
    desk = _idle_desk(srv)
    shown = report.notes()

    async def go():
        async with _desk_page(desk, at="help") as (page, calls):
            await page.click("#notes-btn:text-is('Notes (2)')")
            await page.wait_for_selector("#notes[open]")
            text = await page.inner_text("#notes-text")
            href = await page.get_attribute("#notes-open", "href")
            await page.click("[data-act=notes-close]")
            await page.wait_for_selector("#notes[open]", state="detached")
            return calls, text, href

    calls, text, href = run(go())
    assert calls == [("POST", "/api/notes/show", {})], calls
    assert text.strip() == shown["text"].strip() and href == shown["issue_url"], (text, href)
    assert report.notes_count() == 2


_NUDGE = "#notices .notice.info:has-text('notes about stops that looked like')"


def test_three_notes_or_more_nudge_on_help_alone_until_closed_for_a_week(srv, job_apply_home):
    """Nothing reminded the person that notes were waiting under Help. With 3 or more, Help says how many
    (their count alone; Home says nothing of them) with File them, which
    opens them as the Notes button does; closed, it stays closed (a reload too) for 7
    days from the time it was closed (kept as that time: the review of 0.4.14). With 2, nothing is said."""
    for i in range(2):
        _note(i + 1, reason=f"stop {i}")
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk) as (page, calls):
            await page.wait_for_selector("#notices", state="attached")
            assert await page.locator(_NUDGE).count() == 0  # (2: not yet)
            _note(3, reason="stop 2")
            await page.wait_for_function("() => state.notes === 3")
            await page.wait_for_timeout(200)
            assert await page.locator(_NUDGE).count() == 0  # (not on Home)
            await page.evaluate("() => { location.hash = '#help'; }")
            nudge = page.locator(_NUDGE)
            await nudge.wait_for()
            said = " ".join((await nudge.inner_text()).replace("\u2715", "").split())
            await nudge.locator("[data-act=notes]").click()
            await page.wait_for_selector("#notes[open]")
            await page.click("[data-act=notes-close]")
            await nudge.locator("[data-act=dismiss]").click()
            await nudge.wait_for(state="detached")
            await page.reload()
            await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
            await page.wait_for_selector("#notices", state="attached")
            await page.wait_for_timeout(300)
            shown = await page.locator(_NUDGE).count()
            closed = await page.evaluate("() => [Number(localStorage.getItem('desk-notes-nudge')), Date.now(),"
                                         " localStorage.getItem('desk-dismissed')]")
            return calls, said, shown, closed

    calls, said, shown, (at, now, tips) = run(go())
    assert said == "3 notes about stops that looked like the desk's fault are waiting to be filed. File them", said
    assert calls == [("POST", "/api/notes/show", {})], calls
    assert shown == 0 and 0 < now - at < 60_000 and "notes-nudge" not in (tips or ""), (at, now, tips)


@pytest.mark.parametrize("days, shows", [(6, False), (8, True)])
def test_the_notes_nudge_comes_back_7_days_after_it_was_closed(srv, job_apply_home, days, shows):
    """The review of 0.4.14: the nudge's "week" was the calendar's, from Thursday, so closed on a Wednesday it came
    back within hours. It comes back 7 days after the time it was closed."""
    for i in range(3):
        _note(i + 1, reason=f"stop {i}")
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk, at="help") as (page, _):
            await page.evaluate(f"() => localStorage.setItem('desk-notes-nudge', String(Date.now() - {days} * 864e5))")
            await page.reload()
            await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
            await page.wait_for_timeout(500)
            return await page.locator(_NUDGE).count()

    assert run(go()) == (1 if shows else 0)


def test_an_earlier_longer_note_keeps_the_old_advice_and_clear_takes_all_shown(srv, job_apply_home):
    """The review of 0.4.14: a note from an earlier version too long to fit whole is in no issue whole. The panel then
    says, as before, to paste Copy all's text on GitHub, and Clear removes the notes shown."""
    folder = job_apply_home / "notes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "20261001-120000-000000-0001-abc.md").write_text(
        "## stuck: Technician, at a Workday employer\n" + "".join(f"{i}. clicked “Next” on a page " + "x" * 300 + "\n"
                                                              for i in range(40)), encoding="utf-8")
    _note(2, reason="stop 2")
    shown = report.notes()
    assert shown["in_issue"] == [] and shown["cut"]
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk, at="help") as (page, calls):
            await page.click("#notes-btn")
            await page.wait_for_selector("#notes[open]")
            line = await page.inner_text("#notes-cut")
            await page.click("[data-act=notes-clear]")
            await page.wait_for_selector("#notes[open]", state="detached")
            return calls, line

    calls, line = run(go())
    assert line == ("It's too long for the issue page to open with all of it. Press Copy all first, then on GitHub "
                    "replace the issue's text with what you copied."), line
    assert calls == [("POST", "/api/notes/show", {}),
                     ("POST", "/api/notes/clear", {"ids": [n["id"] for n in shown["notes"]]})], calls
    assert report.notes_count() == 0


def test_notes_that_dont_all_fit_say_how_many_the_issue_holds_and_clear_only_those(srv, job_apply_home):
    """More notes than the issue page holds: the panel says it holds the first N of them, and Clear (once it's posted)
    takes only those N; the rest stay for the next issue."""
    for i in range(12):
        _note(i + 1, reason=f"stop {i}", log=[f"clicked “Next” on page {n}: " + "x" * 200 for n in range(20)])
    shown = report.notes()
    n = len(shown["in_issue"])
    assert shown["cut"] and 1 <= n < 12
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk, at="help") as (page, calls):
            await page.click("#notes-btn")
            await page.wait_for_selector("#notes[open]")
            line = await page.inner_text("#notes-cut")
            await page.click("[data-act=notes-clear]")
            await page.wait_for_selector("#notes[open]", state="detached")
            return calls, line

    calls, line = run(go())
    assert line == (f"The issue page holds the first {n} of your 12 notes. After you post it, press Clear: those {n} "
                    "go, and the rest stay for the next one."), line
    assert calls == [("POST", "/api/notes/show", {}), ("POST", "/api/notes/clear", {"ids": shown["in_issue"]})], calls
    assert report.notes_count() == 12 - n


def _store_titles() -> list[str]:
    """The titles Find jobs looks for where store work is chosen (data/job_kinds.yaml)."""
    from job_apply import config

    return next(k["titles"] for k in config.job_kinds() if k["id"] == "store")


def test_what_and_where_says_the_kinds_of_work_a_profile_names(srv, job_apply_home):
    """A person with kinds of hourly work in their profile and no titles of their own: the button and the window say
    the titles Find jobs looks for (the kinds'), never the plugin's equipment roles."""
    from job_apply import config

    data = yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))
    data["preferences"] = {**(data.get("preferences") or {}), "titles": [], "job_kinds": ["store"],
                           "locations": ["Mesa, AZ"]}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")
    desk = _idle_desk(srv)
    area = desk.state()["area"]
    assert area["titles"] == [] and area["kind_titles"][0] == "Cashier", area

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            await page.wait_for_function("document.getElementById('area-btn').textContent.includes('Mesa, AZ')")
            said = await page.inner_text("#area-btn")
            await page.click("#area-btn")
            await page.wait_for_selector("#area[open]")
            note = await page.inner_text("#area-titles-note")
            ideas = await page.locator("#area-title-ideas .ideas > span").all_inner_texts()
            # a person who looks for hourly work: the hourly ideas are open, and stay open as one is added
            opened = await page.eval_on_selector("#area-hourly", "d => d.open")
            await page.click("#area-hourly [data-value='Bagger']")
            still = await page.eval_on_selector("#area-hourly", "d => d.open")
            await page.click("[data-act=area-close]")
            return said, note, ideas, (opened, still)

    said, note, ideas, hourly = run(go())
    assert hourly == (True, True), hourly
    store = _store_titles()
    assert said == f"What and where: Cashier +{len(store) - 1} · Mesa, AZ", said
    assert note == ("None of your own: Find jobs looks for the kinds of work in your profile "
                    f"({', '.join(store)})."), note
    assert ideas[:4] == ["IT:", "Equipment:", "HR:", "Store and cashier:"] and len(ideas) == 13, ideas


@pytest.mark.parametrize("prefs, opened, ends", [
    # one of the kinds' titles among the person's own: someone who looks for hourly work
    ({"titles": ["cashier"]}, True, "scores each opening against them."),
    ({"titles": ["Lot Attendant"], "job_kinds": ["store"]}, True,
     f"scores each opening against them. The kinds of work in your profile add {len(_store_titles())} more after "
     "them."),
])
def test_what_and_where_opens_the_hourly_ideas_for_hourly_work_and_counts_the_kinds_titles(srv, job_apply_home, prefs,
                                                                                         opened, ends):
    from job_apply import config

    data = yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))
    data["preferences"] = {**(data.get("preferences") or {}), "job_kinds": [], **prefs}
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")
    desk = _idle_desk(srv)

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            await page.wait_for_function("document.getElementById('area-btn').textContent.includes('What and where: ')")
            await page.click("#area-btn")
            await page.wait_for_selector("#area[open]")
            got = (await page.eval_on_selector("#area-hourly", "d => d.open"),
                   await page.inner_text("#area-titles-note"))
            await page.click("[data-act=area-close]")
            return got

    was_open, note = run(go())
    assert was_open is opened and note.endswith(ends), (was_open, note)


def test_what_and_where_opens_on_the_profiles_titles_and_places_and_cancel_saves_nothing(srv, job_apply_home):
    """What and where opens its window on what Find jobs searches now (the page's state: no call), and Cancel closes
    it with nothing saved or searched."""
    from job_apply import search

    search.set_search_area(places=["Mesa, AZ"], titles=["Equipment Technician", "Field Service Engineer"])
    desk = _idle_desk(srv)
    area = desk.state()["area"]
    assert area["titles"] == ["Equipment Technician", "Field Service Engineer"] and area["places"] == ["Mesa, AZ"], area
    searched = desk.search["at"]

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            await page.wait_for_function("document.getElementById('area-btn').textContent.includes('Mesa, AZ')")
            await page.click("#area-btn")
            await page.wait_for_selector("#area[open]")
            titles = await page.locator("#area-titles .chip").all_inner_texts()
            places = await page.locator("#area-places .chip").all_inner_texts()
            lists = await page.eval_on_selector_all("[data-area-list]",
                                                    "bs => bs.map((b) => [b.dataset.areaList, b.checked])")
            # (the ten groups of hourly work wait under one closed line: Places stays in sight for a technician)
            hourly = await page.eval_on_selector(
                "#area-hourly", "d => [d.open, d.querySelectorAll('.ideas').length, d.parentElement.id,"
                                " document.querySelectorAll('#area-title-ideas > .ideas').length]")
            # opened or closed by the person, it stays so as the window redraws (an idea added)
            kept = []
            await page.click("#area-hourly > summary")
            await page.click("#area-title-ideas > .ideas [data-value='Recruiter']")
            kept.append(await page.eval_on_selector("#area-hourly", "d => d.open"))
            await page.click("#area-hourly > summary")
            await page.click("#area-title-ideas > .ideas [data-value='HR Assistant']")
            kept.append(await page.eval_on_selector("#area-hourly", "d => d.open"))
            await page.fill("#area-title-new", "Help Desk Technician")  # (typed, then Cancel: not kept)
            await page.click("[data-act=area-close]")
            await page.wait_for_selector("#area[open]", state="detached")
            await page.wait_for_timeout(500)
            return calls, titles, places, lists, hourly, kept

    calls, titles, places, lists, hourly, kept = run(go())
    assert calls == [], calls
    assert hourly == [False, 10, "area-title-ideas", 3] and kept == [True, False], (hourly, kept)
    assert [t.replace("×", "").strip() for t in titles] == area["titles"], titles
    assert [p.replace("×", "").strip() for p in places] == area["places"], places
    assert [name for name, on in lists if on] == area["lists"] and len(lists) == len(area["choices"]), lists
    assert desk.state()["area"]["titles"] == area["titles"] and desk.search["at"] == searched


def test_an_optional_id_left_empty_on_its_card_goes_with_its_remember(srv, job_apply_home):
    """The review of the ID's change (LOW 1): an optional box for the person's ID at this employer, left empty on its
    questions card, is sent with its Remember with the card's other answers on Save and carry on (ticked: left empty at
    this employer from then on). Its Remember starts unticked (the third review's LOW 2: leaving it empty for good is
    the person's own choice), and typing an ID ticks it. Save and carry on with nothing typed or ticked is a Carry on
    and sends nothing of it (the second review's MEDIUM 1): left empty for that job alone."""
    from job_apply import config

    wwid = "WWID (if previously employed)"
    optional = {"id": "w", "kind": "text", "label": wwid, "required": False, "own_id": True, "employer_id": True}
    needed = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="needs_you", need="questions",
                                                         questions=[optional, needed]),
                                     "Example Litho": dict(status="needs_you", need="questions",
                                                           questions=[optional]),
                                     "Example Ops": dict(status="needs_you", need="questions",
                                                         questions=[optional])})
    fab, litho, ops = jobs["Example Fab"], jobs["Example Litho"], jobs["Example Ops"]
    said: list[str] = []

    async def go():
        async with _desk_page(desk, said) as (page, calls):
            card = page.locator(f'form[data-answer="{fab}"]')
            keep = card.locator(f'[data-remember="{wwid}"]')
            unticked = not await keep.is_checked()
            await keep.check()  # (the person's own choice: left empty at Example Fab)
            await card.locator('input[data-q="Years in a cleanroom"]').fill("3")
            await page.click(f"#needs [data-job='{fab}'][data-job-act=save]")
            await _until(lambda: len(calls) == 1, lambda: calls)
            await page.locator(f'form[data-answer="{litho}"] input[data-q="{wwid}"]').fill("12345678")
            await page.click(f"#needs [data-job='{litho}'][data-job-act=save]")
            await _until(lambda: len(calls) == 2, lambda: calls)
            await page.click(f"#needs [data-job='{ops}'][data-job-act=save]")
            await _until(lambda: len(calls) == 3, lambda: calls)
            # (the desk has it a moment after the page sent it)
            await _until(lambda: desk.applier.runs[ops].asked_once, "the card's Carry on isn't taken up")
            return calls, unticked

    calls, unticked = run(go())
    assert unticked
    assert calls == [("POST", "/api/answer", {"job_id": fab, "answers": [
                         {"label": wwid, "value": "", "remember": True},
                         {"label": "Years in a cleanroom", "value": "3", "remember": True}]}),
                     ("POST", "/api/answer", {"job_id": litho, "answers": [
                         {"label": wwid, "value": "12345678", "remember": True}]}),
                     ("POST", f"/api/job/{ops}/resume", {})], calls
    assert said == []
    assert [(a["question"], a["answer"], a["at"]) for a in config.saved_answers() if a["question"] == wwid] == [
        (wwid, "12345678", "Example Litho"), (wwid, None, "Example Fab")]
    assert desk.applier.runs[ops].asked_once  # (Carry on: for that job alone)


def test_a_box_being_typed_in_keeps_the_keyboard_when_a_card_above_it_leaves(srv, job_apply_home):
    """A Windows run of the test above (Dec 3): the ID typed into the second card went nowhere, as the first card left
    the list just then. The page took a card that was gone out of the list last, so each card kept below it was put
    in again above it first, and a box moved so loses the keyboard: what the person typed next went nowhere. What's
    gone goes first now, and the cards kept stay where they are."""
    shift = {"id": "s", "kind": "text", "label": "Shift you want", "required": True}
    years = {"id": "y", "kind": "text", "label": "Years in a cleanroom", "required": True}
    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="needs_you", need="questions", questions=[years]),
                                     "Example Litho": dict(status="needs_you", need="questions", questions=[shift])})
    fab, litho = jobs["Example Fab"], jobs["Example Litho"]

    async def go():
        async with _desk_page(desk) as (page, _calls):
            box = page.locator(f'form[data-answer="{litho}"] input[data-q="Shift you want"]')
            await box.focus()
            await page.keyboard.type("Sw")
            # (the job above goes on by itself meanwhile: its card leaves Needs you)
            run_ = desk.applier.runs[fab]
            run_.status, run_.need, run_.questions = "queued", "", []
            await page.evaluate("refresh()")
            await page.wait_for_selector(f'form[data-answer="{fab}"]', state="detached")
            held = await box.evaluate("(el) => document.activeElement === el")
            await page.keyboard.type("ing")
            return held, await box.input_value()

    assert run(go()) == (True, "Swing")


def test_try_now_on_a_job_the_sites_error_stopped_tries_it_again_at_once(srv):
    """A job stopped by the site's own passing error waits to be tried again by itself (the owner's call of Oct 24): its
    card has Try now as its main button (Carry on is under More), which puts it back in the queue now, first, to be
    opened afresh, as its one try (the wait gone), even while the queue is paused (the person's own press). A stuck job
    with no such wait has no Try now; and a press the page sends once the wait is gone is refused with why (a stale
    page)."""
    desk, jobs = _stopped_desk(srv, {
        "Example Fab": dict(status="needs_you", need="stuck", code="site_went_wrong", retry_at=time.time() + 600),
        "Example Litho": dict(status="needs_you", need="stuck", code="no_step_button"),
        # (a try called off as its tab said it went in: I submitted it myself first, the review's round 2)
        "Example Sent": dict(status="needs_you", need="stuck", code="site_went_wrong", seen_sent=True)})
    fab, litho = jobs["Example Fab"], jobs["Example Litho"]
    a = desk.applier
    a.paused = True

    async def go():
        async with _desk_page(desk) as (page, calls):
            card = page.locator("#needs .task", has_text="Example Fab")
            await card.locator("[data-job-act=retry]").wait_for()
            others = await page.locator(f"#needs [data-job='{litho}'][data-job-act=retry]").count()
            buttons = await card.locator("button[data-job-act]").all_inner_texts()
            sent = await (page.locator("#needs .task", has_text="Example Sent").locator("button[data-job-act]")
                          .all_inner_texts())
            await card.locator("[data-job-act=retry]").click()
            await card.wait_for(state="detached")
            stale = await page.evaluate(f"""async () => {{
                try {{ await api('/api/job/{fab}/retry', {{}}); return 'sent'; }}
                catch (e) {{ return `${{e.status}} ${{e.message}}`; }} }}""")
            return calls, others, buttons, stale, sent

    calls, others, buttons, stale, sent = run(go())
    assert sent[:2] == ["I submitted it myself", "Show in browser"] and "Try now" not in sent, sent
    assert calls[0] == ("POST", f"/api/job/{fab}/retry", {}), calls
    assert others == 0 and buttons[:3] == ["Show in browser", "Try now", "Carry on"], (others, buttons)
    r = a.runs[fab]
    # (counted as the try once its tab opens afresh: the worker isn't running here)
    assert (r.status, r.retry_at, r.site_retries, r.fresh_retry) == ("queued", 0.0, 0, "person")
    assert list(a.tasks) == [("apply", fab)] and fab in a.pressed
    assert stale == "400 That job isn't waiting to be tried again any more.", stale
    assert a.runs[litho].status == "needs_you"


def test_the_last_card_of_a_site_that_kept_refusing_has_report_first_then_the_posting_skip_and_try_again(srv):
    """B3: after the desk's own tries the card says plainly the site refused them, and its buttons are Report a problem,
    Open the posting (a link to the listing's address, which opens in the person's own browser), Skip job and Try again
    (the same call as Try now). A card still waiting on a try has Try now and Open the posting; the posting's link is on
    a card of another stop only where the site's trouble may be the desk's browser's."""
    desk, jobs = _stopped_desk(srv, {
        "Example Fab": dict(status="needs_you", need="stuck", code="try_later", site_gave_up=True,
                            site_retries=3, retry_stop=("x", "try_later")),
        "Example Wait": dict(status="needs_you", need="stuck", code="site_error", retry_on_start=True),
        "Example Litho": dict(status="needs_you", need="stuck", code="no_step_button")})
    fab = jobs["Example Fab"]

    async def go():
        async with _desk_page(desk) as (page, calls):
            card = page.locator("#needs .task", has_text="Example Fab")
            await card.locator("[data-job-act=retry]").wait_for()
            texts = await card.locator(".tbody button[data-job-act], .tbody a").all_inner_texts()
            link = card.locator(".tbody a", has_text="Open the posting")
            posting = (await link.get_attribute("href"), await link.get_attribute("target"))
            wait = await (page.locator("#needs .task", has_text="Example Wait").locator(".tbody button, .tbody a")
                          .all_inner_texts())
            other = await (page.locator("#needs .task", has_text="Example Litho").locator(".tbody button, .tbody a")
                           .all_inner_texts())
            count = await page.locator("#needs-count").inner_text()
            await card.locator(".tbody [data-job-act=retry]").click()
            await card.wait_for(state="detached")
            return calls, texts, posting, wait, other, count

    calls, texts, posting, wait, other, count = run(go())
    buttons = [t for t in texts if t in ("Report a problem", "Open the posting", "I submitted it myself", "Skip job",
                                         "Try again")]
    # (applied in their own browser, as the card says: said so, never a Skip: the second review of B3)
    assert buttons == ["Report a problem", "Open the posting", "I submitted it myself", "Skip job", "Try again"], texts
    assert posting == ("https://example.com/0", "_blank"), posting
    assert "Try now" in wait and "Open the posting" in wait, wait
    assert "Open the posting" not in other, other
    assert count == "2", count  # (the one waiting for the desk's own try isn't counted)
    assert calls[0] == ("POST", f"/api/job/{fab}/retry", {}), calls
    assert desk.applier.runs[fab].fresh_retry == "person"


def test_open_the_posting_opens_a_web_address_and_nothing_else(srv):
    """B3, the review: "Open the posting" is made only for a listing whose address is a web one (the page's webUrl), and
    /api/open takes nothing else (desk._web_address). A file: address and a javascript: one get no link on the card (the
    card keeps its other buttons); an http: one gets its link, as an https: one does."""
    from job_apply import desk as desk_module

    shape = dict(status="needs_you", need="stuck", code="try_later", site_gave_up=True, site_retries=3)
    desk, jobs = _stopped_desk(srv, {"Example File": shape, "Example Script": shape, "Example Plain": shape})
    addresses = {"Example File": "file:///C:/Windows/System32/calc.exe", "Example Script": "javascript:alert(1)",
                 "Example Plain": "http://careers.example.com/jobs/7"}
    t = srv.tracker()
    for row in desk.listings:  # (the listing's address, and its job's: as a job saved with such an address would be)
        row["url"] = addresses[row["company"]]
        with t.conn:
            t.conn.execute("UPDATE jobs SET url = ? WHERE id = ?", (row["url"], jobs[row["company"]]))

    async def go():
        async with _desk_page(desk) as (page, _calls):
            got = {}
            for name in addresses:
                card = page.locator("#needs .task", has_text=name)
                await card.locator("[data-job-act=retry]").wait_for()
                got[name] = (await card.locator(".tbody a", has_text="Open the posting").count(),
                             await card.locator(".tbody a").evaluate_all("(as) => as.map((a) => a.href)"),
                             await card.locator(".tbody button[data-job-act]").all_inner_texts())
            return got

    got = run(go())
    for name in ("Example File", "Example Script"):
        links, hrefs, buttons = got[name]
        assert links == 0 and not any(h.startswith(("file:", "javascript:")) for h in hrefs), (name, hrefs)
        assert "Skip job" in buttons and "Try again" in buttons, (name, buttons)
    links, hrefs, _ = got["Example Plain"]
    assert links == 1 and "http://careers.example.com/jobs/7" in hrefs, hrefs
    assert not desk_module._web_address(addresses["Example File"])
    assert not desk_module._web_address(addresses["Example Script"])
    assert desk_module._web_address(addresses["Example Plain"])


def test_what_and_where_adds_all_the_starter_work_at_one_press_and_none_that_asks_for_more(srv, job_apply_home):
    """One press for a person who'll take any starter work (the owner, Dec 13): every hourly title that asks for no
    licence, card, experience or driving, and none of the file's `needs_more`; they save together."""
    from job_apply import config, search

    search.set_search_area(titles=["Cashier"])
    starters = config.starter_titles()
    assert "Stocker" in starters and "Dishwasher" in starters and len(starters) > 30
    for more in ("Delivery Driver", "Security Guard", "Line Cook", "Cage Cashier", "Caregiver"):
        assert more not in starters
    desk = _idle_desk(srv)
    assert desk.state()["area"]["starter_titles"] == starters

    async def go():
        async with _desk_page(desk, at="openings") as (page, calls):
            await page.wait_for_function("document.getElementById('area-btn').textContent.includes('Cashier')")
            await page.click("#area-btn")
            await page.wait_for_selector("#area[open]")
            await page.eval_on_selector("#area-hourly", "d => { d.open = true; }")
            await page.click("[data-area-starters]")
            chips = await page.locator("#area-titles .chip").all_inner_texts()
            return [c.split("\n")[0].strip() for c in chips], await page.locator("[data-area-starters]").count()

    chips, button = run(go())
    assert sorted(chips) == sorted(starters) and chips[0] == "Cashier" and button == 0, chips
    search.set_search_area(titles=chips)
    assert search.search_area()["titles"] == chips


def test_a_card_whose_tab_was_put_away_offers_carry_on_and_no_show_in_browser(srv):
    """A stopped job's tab put away to save memory (Applier._put_away_tabs): there is none to show, and Carry on, which
    opens it again, is on the card."""
    desk, jobs = _stopped_desk(srv, {"Example Fab": dict(status="needs_you", need="stuck", put_away=True)})
    fab = jobs["Example Fab"]

    async def go():
        async with _desk_page(desk) as (page, _):
            card = page.locator(f"#needs [data-job='{fab}']")
            await card.first.wait_for()
            assert await page.locator(f"#needs [data-job='{fab}'][data-job-act=resume]").count() == 1
            assert await page.locator(f"#needs [data-job='{fab}'][data-job-act=show]").count() == 0

    run(go())

"""With autopilot on, the day in one line: what the phone's daily summary sends, and Home's first line's tooltip. Counts
and minutes only. Made-up employers only."""

import time

import pytest
from conftest import browser_available, person_browser, run
from test_autopilot import wanted

from job_apply.desk import Desk
from job_apply.pipeline import Run


def _desk(srv, job_apply_home, on: bool = True) -> Desk:
    wanted(job_apply_home)
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.autopilot.on = on
    return desk


def _day(desk) -> None:
    """Two sent today (one a confirmation was logged for, which is no reply), one reply, and three waiting."""
    t = desk.srv.tracker()
    ids = [t.upsert({"url": f"https://example.com/{n}", "title": "Technician", "company": f"Example {n}"})[0]["id"]
           for n in range(1, 8)]
    for job_id in ids[:2]:
        t.update(job_id, status="applied")
    t.log_email(ids[0], "a", "confirmation")
    t.log_email(ids[1], "b", "interview")
    shapes = [dict(status="ready"), dict(status="needs_you", need="bot_check"),
              dict(status="needs_you", need="stuck"), dict(status="needs_you", need="stuck", retry_at=time.time() + 60)]
    for job_id, shape in zip(ids[2:6], shapes):
        desk.applier.runs[job_id] = Run(job_id, "Technician", "Example", by="autopilot", **shape)


_WORDS = "Today: 2 sent, 3 waiting for you (about 2 minutes), 1 reply."


def test_the_summary_with_autopilot_on(srv, job_apply_home):
    desk = _desk(srv, job_apply_home)
    _day(desk)
    said = desk.phone.summary(time.time())
    assert said == _WORDS
    assert "Example" not in said
    assert desk.state()["autopilot"]["day"] == _WORDS


def test_it_says_what_was_let_go_and_that_sending_stopped_only_then(srv, job_apply_home):
    desk = _desk(srv, job_apply_home)
    _day(desk)
    t = desk.srv.tracker()
    r = desk.applier.runs[3]
    r.idle_since = 1.0
    run(desk.applier.let_go_one())
    for job_id in (5, 6, 7):  # (none of them applied to)
        t.may_press(job_id, "autopilot", 25, 5, time.time())
        t.pressed(job_id, "unconfirmed")
    assert desk.phone.summary(time.time()) == (
        "Today: 2 sent, 2 waiting for you (about 1 minute), 1 reply. 1 let go after 7 days. "
        "Autopilot stopped sending: 3 sends had no confirmation.")


def test_what_the_desk_or_claude_does_next_is_not_waiting_for_you(srv, job_apply_home):
    desk = _desk(srv, job_apply_home)
    _day(desk)
    desk.applier.runs[90] = Run(90, "T", "Example", by="autopilot", status="failed", again_at=time.time() + 60)
    desk.applier.runs[91] = Run(91, "T", "Example", by="autopilot", status="needs_you", need="tailor", code="tailor")
    assert desk.phone.summary(time.time()) == _WORDS


def test_the_page_asking_again_and_again_makes_the_words_once(srv, job_apply_home, monkeypatch):
    """The page asks for its state every second or two: the words are made again only as a job's state changes."""
    desk = _desk(srv, job_apply_home)
    _day(desk)
    made = []
    monkeypatch.setattr(desk.phone, "summary", lambda now: made.append(now) or f"words {len(made)}")
    assert [desk.state()["autopilot"]["day"] for _ in range(3)] == ["words 1"] * 3
    desk.applier.runs[3].status = "skipped"
    assert desk.state()["autopilot"]["day"] == "words 2"


def test_with_autopilot_off_the_words_are_as_before(srv, job_apply_home):
    desk = _desk(srv, job_apply_home, on=False)
    _day(desk)
    assert desk.phone.summary(time.time()) == "Today: 2 submitted, 1 ready for you, 2 need you, 1 reply"
    assert "day" not in desk.state()["autopilot"]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_first_lines_tooltip_says_them_with_nexts_minutes(srv, job_apply_home):
    async def go():
        desk = _desk(srv, job_apply_home)
        _day(desk)
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.goto(f"{desk.url}#home")
                await page.wait_for_selector("#next:not([hidden]) [data-act=start-all]")
                out = await page.get_attribute("#ap-said", "title"), await page.inner_text("#next-said")
                await browser.close()
                return out
        finally:
            await desk.stop()

    title, said = run(go())
    assert title == _WORDS and "about 2 minutes" in said, (title, said)

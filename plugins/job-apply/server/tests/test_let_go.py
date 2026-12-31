"""A job autopilot took and nobody attended to is let go after 7 days, by the desk's clock, and Put it back brings its
card back without filling it by itself. Never the person's own, never one that may have gone in, never while the person
is at work. Made-up employers only."""

import asyncio
import json
import time

import pytest
from conftest import browser_available, run
from test_autopilot import DAY, NOON, Clock, sending, state, until, wanted
from test_hands import BOXES, MORE, THANKED, Site, page

from job_apply import history
from job_apply.desk import Desk
from job_apply.pipeline import LET_GO, Applier, Run


@pytest.fixture
def desk(srv, job_apply_home, monkeypatch):
    """(Its jobs have no tabs: each is taken to stand as the desk left it, but where a test says otherwise.)"""
    wanted(job_apply_home)

    async def as_left(applier, run_):
        return True
    monkeypatch.setattr(Applier, "_as_left", as_left)
    desk = Desk(srv)
    desk.clock = Clock(NOON)
    desk.autopilot.now = desk.clock
    desk.autopilot.on = True
    desk.autopilot.sync()
    return desk


def _waiting(desk, n: int = 1, by: str = "autopilot", **shape) -> Run:
    t = desk.srv.tracker()
    job, _ = t.upsert({"url": f"https://example.com/{n}", "title": f"Technician {n}", "company": f"Example {n}"})
    if by == "autopilot":
        t.take(job["id"], desk.clock.at)
    shape = {"status": "needs_you", "need": "questions", **shape}
    r = Run(job["id"], job["title"], job["company"], by=by, started=True, paused_at=time.time() - 30 * DAY, **shape)
    desk.applier.runs[r.job_id] = r
    return r


def _days_on(desk, days: float) -> None:
    run(desk.applier.let_go_one())  # (the first look counts from now)
    desk.clock.at += days * DAY


def test_a_taken_job_left_seven_days_is_let_go_and_listed(desk):
    r = _waiting(desk)
    _days_on(desk, 6.9)
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"
    desk.clock.at += 0.2 * DAY
    assert run(desk.applier.let_go_one()) == r.job_id
    t = desk.srv.tracker()
    assert r.status == "skipped" and r.let_go and t.get(r.job_id)["status"] == "skipped"
    assert t.events(r.job_id)[-1]["note"] == LET_GO == "let go after 7 days waiting for you"
    assert [j["job_id"] for j in desk.state()["let_go"]] == [r.job_id]
    assert not t.marked_not_interested(job_id=r.job_id) and [s["job_id"] for s in t.sends()] == [r.job_id]


def test_the_tick_lets_go_one_job_at_a_time_by_its_own_clock(desk, monkeypatch):
    async def never(auto: bool = False):
        raise AssertionError("no search here")

    monkeypatch.setattr(desk.autopilot, "due", lambda: False)
    first, second = _waiting(desk, 1), _waiting(desk, 2)
    run(desk.autopilot.tick())
    desk.clock.at += 8 * DAY
    run(desk.autopilot.tick())
    assert [first.status, second.status] == ["skipped", "needs_you"]
    run(desk.autopilot.tick())
    assert second.status == "skipped"


@pytest.mark.parametrize("off", ["off", "practice", "paused"])
def test_nothing_is_let_go_while_autopilot_is_not_at_work(desk, monkeypatch, off):
    r = _waiting(desk)
    _days_on(desk, 8)
    if off == "off":
        desk.autopilot.on = False
    elif off == "practice":
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    else:
        desk.applier.pause_queue()
    run(desk.autopilot.let_go())
    assert r.status == "needs_you"


_KEPT = {
    "the person's own": dict(by="person"),
    "check whether it went in": dict(need="check_submit"),
    "form still there": dict(need="submit_failed"),
    "a press that may have sent it": dict(maybe_sent="Next"),
    "pressed before": dict(pressed_before=True),
    "the person's Submit not sent": dict(submit_unsent=True),
    "may have gone, filled again": dict(filled_again="step"),
    "a page said it went": dict(seen_sent=True),
    "waits for Claude's resume": dict(need="tailor"),
    "the desk tries again itself": dict(retry_at=1.0),
    "being filled": dict(status="running"),
    "queued": dict(status="queued"),
    "someone at work in its tab": dict(active_at=time.time() + 5),
}


@pytest.mark.parametrize("shape", list(_KEPT.values()), ids=list(_KEPT))
def test_it_is_kept(desk, shape):
    r = _waiting(desk, **shape)
    r.idle_since = NOON - 30 * DAY
    assert run(desk.applier.let_go_one()) is None and r.status != "skipped"


@pytest.mark.parametrize("how", ["pressing", "unconfirmed", "confirmed", "step", "record", "note", "not_interested",
                                 "applied"])
def test_it_is_kept_where_the_ledger_or_the_tracker_says_so(desk, how):
    r = _waiting(desk)
    r.idle_since = NOON - 30 * DAY
    t = desk.srv.tracker()
    if how in ("pressing", "unconfirmed", "confirmed"):
        t.may_press(r.job_id, "autopilot", 10, 2, desk.clock.at)
        if how != "pressing":
            t.pressed(r.job_id, how)
    elif how == "step":
        t.step_pressed(r.job_id, "autopilot", desk.clock.at)
    elif how == "record":
        folder = t.job_dir(r.job_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "submission.json").write_text(json.dumps({"confirmed": False, "state": "pressing"}),
                                                encoding="utf-8")
    elif how == "note":
        t.update(r.job_id, note="pressed Submit; it didn't finish, so it may or may not have gone")
    elif how == "applied":
        t.update(r.job_id, status="applied")
    else:
        t.set_not_interested("https://example.com/1", job_id=r.job_id)
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"


def test_never_while_a_round_is_on_or_just_after_a_press(desk):
    r = _waiting(desk)
    r.idle_since = NOON - 30 * DAY
    asked = _waiting(desk, 2, need="bot_check")
    desk.applier.start_round(asked.job_id)
    assert run(desk.applier.let_go_one()) is None
    desk.applier.end_round()
    desk.applier.touched(asked.job_id)
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"


def test_a_press_on_its_card_starts_the_days_again(desk):
    r = _waiting(desk)
    _days_on(desk, 6)
    desk.applier.attended(r.job_id)
    desk.clock.at += 6 * DAY
    assert run(desk.applier.let_go_one()) is None
    desk.clock.at += 2 * DAY
    assert run(desk.applier.let_go_one()) == r.job_id


def test_the_days_outlast_a_restart(desk, srv, monkeypatch):
    r = _waiting(desk)
    desk.applier._queue_owner = desk.applier.keep_queue = True
    _days_on(desk, 0)
    entry = desk.applier._saved_queue()["jobs"]
    assert [e.get("idle_since") for e in entry] == [NOON], entry
    again = Desk(srv)
    again.applier.clock = desk.clock
    again.applier.keep_queue = again.applier._queue_owner = True
    monkeypatch.setattr("job_apply.pipeline._read_queue", lambda: {
        "jobs": entry, "paused": False, "paused_by_you": False, "since": time.time()})
    again.applier._restore_queue()
    assert again.applier.runs[r.job_id].idle_since == NOON


@pytest.mark.parametrize("restarted", [False, True])
def test_put_it_back_gives_its_card_back_and_fills_nothing_by_itself(desk, srv, restarted):
    r = _waiting(desk)
    _days_on(desk, 8)
    assert run(desk.applier.let_go_one()) == r.job_id
    if restarted:  # (the desk opened again: a let-go job isn't in its queue)
        desk = Desk(srv)
    card = run(desk.applier.unskip(r.job_id))
    assert (card.status, card.need, card.by) == ("needs_you", "restarted", "autopilot"), card
    assert card.filled_again == "restart" and card.submit is False and not desk.applier.tasks
    assert desk.srv.tracker().get(r.job_id)["status"] != "skipped"
    assert desk.state()["let_go"] == []
    assert desk.applier.resume(r.job_id).submit is False


def test_this_weeks_history_counts_it_as_skipped(desk):
    r = _waiting(desk)
    _days_on(desk, 8)
    run(desk.applier.let_go_one())
    assert [e["outcome"] for e in history.read() if e["job_id"] == r.job_id] == ["skipped"]


# ------------------------------------------------- what the person did in the tab, which no stop hears
async def _sends(tab) -> None:
    if await tab.locator("#q").count():
        await tab.fill("#q", "Brand")
    await tab.click("#s", no_wait_after=True)


_ACTS = {
    "nothing": None,
    "types in a box": lambda tab: tab.fill("#more", "I am writing here"),
    "sends it there": _sends,
    "goes on to another page": lambda tab: tab.goto(tab.url.replace("/apply/1", "/other")),
    "opens another tab from it": lambda tab: tab.evaluate("() => { window.open(location.href) }"),
    "closes it": lambda tab: tab.close(),
}


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("what", list(_ACTS))
@pytest.mark.parametrize("stop", ["ready", "questions"])
def test_a_job_whose_tab_the_person_has_been_at_is_never_let_go(srv, job_apply_home, what, stop):
    """Sent, or gone on with, in the desk's window with nothing pressed on the desk's page: let go it would be told as
    skipped, and its tab closed over what they typed."""
    asks = '<label for="q">What is your favourite forklift brand? *</label><input id="q" name="q" required>'
    site = Site({"/apply/1": page(BOXES + (asks if stop == "questions" else "") + MORE), "/other": page("<p>Hello</p>"),
                 "POST /sent": THANKED}, {})
    job_id = srv.add_job(url=f"{site.at}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    a.auto_submit = False
    act = _ACTS[what]

    async def go():
        await srv.browser.page()
        a.start()
        try:
            r = a.enqueue(job_id, submit=False, by="autopilot")
            await until(lambda: r.status not in ("queued", "running") and job_id not in a._slots, timeout=60,
                        about=state(r))
            assert (r.status if stop == "ready" else r.need) == stop, state(r)
            await a.let_go_one()
            r.idle_since = r.paused_at = r.active_at = time.time() - 8 * DAY
            if act is not None:
                await act(r.page)
                await asyncio.sleep(0.5)
            return await a.let_go_one(), r.status
        finally:
            await a.stop()

    try:
        gone, status = run(go())
    finally:
        site.server.shutdown()
    waits = "ready" if stop == "ready" else "needs_you"
    assert (gone, status) == ((job_id, "skipped") if act is None else (None, waits))


@pytest.mark.parametrize("shape", [{}, {"left_at_restart": True, "need": "restarted"}])
def test_one_whose_tab_went_with_a_restart_is_kept(desk, monkeypatch, shape):
    """What the person did there before it isn't known."""
    monkeypatch.undo()
    r = _waiting(desk, **shape)
    r.idle_since = NOON - 30 * DAY
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"


def test_a_press_as_its_tab_is_read_keeps_it(desk, monkeypatch):
    r = _waiting(desk)
    _days_on(desk, 8)

    async def pressed(run_):
        desk.applier.attended(r.job_id)
        return True
    monkeypatch.setattr(desk.applier, "_as_left", pressed)
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"


def test_their_carry_on_with_the_queue_starts_the_days_again(desk):
    r = _waiting(desk)
    _days_on(desk, 0)
    desk.applier.pause_queue()
    desk.clock.at += 10 * DAY
    desk.applier.resume_queue()
    assert run(desk.applier.let_go_one()) is None and r.status == "needs_you"


def test_put_it_back_lifts_a_not_interested_mark_made_since(desk):
    r = _waiting(desk)
    _days_on(desk, 8)
    assert run(desk.applier.let_go_one()) == r.job_id
    t = desk.srv.tracker()
    t.set_not_interested("https://example.com/1", job_id=r.job_id)
    run(desk.applier.unskip(r.job_id))
    assert t.marked_not_interested(job_id=r.job_id) is None

"""A job autopilot took and nobody attended to is let go after 7 days, by the desk's clock, and Put it back brings its
card back without filling it by itself. Never the person's own, never one that may have gone in, never while the person
is at work. Made-up employers only."""

import json
import time

import pytest
from conftest import run
from test_autopilot import DAY, NOON, Clock, wanted

from job_apply import history
from job_apply.desk import Desk
from job_apply.pipeline import LET_GO, Run


@pytest.fixture
def desk(srv, job_apply_home):
    wanted(job_apply_home)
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

"""The tabs of older jobs stopped for the person are put away (Applier._put_away_tabs): the newest eight keep theirs."""

import dataclasses
import time

import pytest
from conftest import fixture_url, run
from test_pipeline import state, until

import job_apply.pipeline as pipeline
from job_apply import config
from job_apply.desk import Desk
from job_apply.pipeline import Applier

PAGE = "<h1>Application</h1><label>Shift <input id=shift></label><button>Next</button>"


def _soon(monkeypatch, kept=None):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.2)
    monkeypatch.setattr(pipeline, "PUT_AWAY_EVERY", 0, raising=False)
    if kept is not None:
        monkeypatch.setattr(pipeline, "STOPPED_TABS_KEPT", kept, raising=False)


async def _stopped(srv, applier, n, page=PAGE, need="questions", code="questions", **marks):
    """Job number n, stopped for the person an hour and n seconds ago (a greater n: an older stop) on a tab of its own,
    its stop's page saved as a pass saves it."""
    job = srv.add_job(url=f"https://example.com/jobs/{n}", title=f"Technician {n}", company="Example Fab")["job"]
    run_ = applier.runs[job["id"]] = pipeline.Run(job["id"], job["title"], job["company"])
    run_.page = await srv.browser.new_tab()
    await run_.page.set_content(page)
    run_.status, run_.need, run_.code, run_.reason = "needs_you", need, code, "It asks something."
    run_.started, run_.paused_at = True, time.time() - 3600 - n
    await applier._mark_as_left(run_)
    await applier._save_stop(run_)
    run_.left_acts = srv.browser.acts(run_.page)
    for name, value in marks.items():
        setattr(run_, name, value)
    return run_


async def _gone(applier, r, timeout=8):
    await until(lambda: r.page is None, timeout=timeout, about=state(r))


def test_the_ninth_stopped_jobs_tab_is_put_away_and_the_newest_eight_keep_theirs(srv, monkeypatch):
    _soon(monkeypatch)
    applier = Applier(srv)

    async def go():
        runs = [await _stopped(srv, applier, n) for n in range(9)]
        tabs = [r.page for r in runs]
        applier.start()
        try:
            await _gone(applier, runs[8])
        finally:
            await applier.stop()
        return runs, tabs

    runs, tabs = run(go())
    assert tabs[8].is_closed() and not any(t.is_closed() for t in tabs[:8])
    old = runs[8]
    assert (old.status, old.need, old.code) == ("needs_you", "questions", "questions")
    assert "put away to save memory" in old.reason and "Carry on opens it again" in old.reason
    assert old.public()["put_away"] and old.stop_saved


KEPT = {
    "review page": {"need": "your_submit", "code": "your_submit"},
    "may have been sent": {"maybe_shown": [], "pressed_before": True},
    "a press that may have sent it": {"maybe_sent": "Continue"},
    "the person carried on": {"hands_on": True},
    "the person's act there": {"tab_touched": True},
    "activity just now": {"active_at": "now"},
    "a sign-in": {"need": "sign_in", "code": "sign_in_refused"},
    "an emailed code": {"need": "email_code", "code": "email_code"},
    "a bot check": {"need": "bot_check", "code": "bot_check"},
    "an assessment": {"need": "stuck", "code": "assessment"},
    "an account form": {"need": "stuck", "code": "account_form_filled"},
    "holding the queue": {"blocking": True},
    "brought up by the person": {"shown": True},
    "its stop's page unsaved": {"stop_saved": False},
    "a password box": {"page": PAGE + "<input type=password>"},
    "typed in": {"typed": True},
    "a tab opened from it": {"popup": True},
    "a tab another job shares": {"shared": True},
    "shown in front": {"front": True},
    "stopped just now": {"paused_at": "now"},
}


@pytest.mark.parametrize("why", KEPT)
def test_a_tab_is_kept_where_it_may_matter(srv, monkeypatch, why):
    _soon(monkeypatch, kept=0)
    marks = dict(KEPT[why])
    applier = Applier(srv)
    front = marks.pop("front", False)
    typed, popup = marks.pop("typed", False), marks.pop("popup", False)
    shared, shown = marks.pop("shared", False), marks.pop("shown", False)
    for name in ("active_at", "paused_at"):
        if marks.get(name) == "now":
            marks[name] = time.time()

    async def go():
        keep = await _stopped(srv, applier, 1, **marks)
        control = await _stopped(srv, applier, 2)
        tab = keep.page
        if typed:
            await keep.page.fill("#shift", "Days")
        if popup:
            async with keep.page.expect_popup():
                await keep.page.evaluate("() => { window.open('about:blank'); }")
        if shared:
            other = await _stopped(srv, applier, 3, need="sign_in", code="sign_in_refused")
            other.opened_tabs = [tab]
        if shown:
            applier._shown.add(keep.job_id)
        if front:
            real = config.Profile.settings.fget  # (a window on the screen, as the desk's own is)
            monkeypatch.setattr(config.Profile, "settings",
                                property(lambda p: dataclasses.replace(real(p), headless=False)))
            await control.page.evaluate(
                "() => Object.defineProperty(document, 'visibilityState', {get: () => 'hidden'})")
        applier.start()
        try:
            await _gone(applier, control)  # (the pass ran, and closes what it may)
        finally:
            await applier.stop()
        return keep, tab

    keep, tab = run(go())
    assert keep.page is tab and not tab.is_closed(), why


def test_carry_on_after_its_tab_was_put_away_fills_the_job_again_with_the_cards_answers(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    monkeypatch.setattr(pipeline, "PUT_AWAY_IDLE", 0, raising=False)
    texts = "Opt in for texts to this number"
    desk = Desk(srv)
    applier = desk.applier
    job = srv.add_job(url=fixture_url("site/paycom-starting-boxes.html"), title="Technician",
                      company="Example Vacuum")["job"]

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you", about=state(r))
            asked = r.questions
            assert any(q["label"] == texts for q in asked), (r.code, r.reason)
            await _gone(applier, r, timeout=30)
            assert r.questions == asked and "put away" in r.reason
            desk.answer(job["id"], [{"label": q["label"], "value": "Yes", "remember": False} for q in asked])
            assert not r.in_their_hands
            await until(lambda: r.status in ("needs_you", "ready") and r.page is not None and not r.questions,
                        about=state(r))
            assert await r.page.evaluate("() => sessionStorage.texts") == "Y", r.log
            assert not r.put_away and any("had been put away" in line for line in r.log), r.log
        finally:
            await applier.stop()

    run(go())


def test_a_put_away_job_comes_back_after_a_restart_as_any_waiting_job(srv, monkeypatch):
    _soon(monkeypatch, kept=0)
    before = Applier(srv, keep_queue=True)

    async def go():
        before.restore()
        old = await _stopped(srv, before, 1)
        before.start()
        try:
            await _gone(before, old)
        finally:
            await before.stop()
        after = Applier(srv, keep_queue=True)
        after.restore()
        try:
            return after.runs[old.job_id]
        finally:
            await after.stop()

    back = run(go())
    assert back.status == "needs_you" and back.left_at_restart and back.page is None and not back.put_away
    assert "put away" not in back.reason


def test_a_job_autopilot_took_is_still_let_go_after_its_tab_was_put_away(srv, monkeypatch):
    """A job autopilot took that waited its days is let go only while its tab is as the desk left it (_as_left): one the
    desk itself put away, as it was, counts so."""
    _soon(monkeypatch, kept=0)
    applier = Applier(srv)

    async def go():
        old = await _stopped(srv, applier, 1, by="autopilot")
        applier.start()
        try:
            await _gone(applier, old)
        finally:
            await applier.stop()
        return await applier._as_left(old)

    assert run(go())

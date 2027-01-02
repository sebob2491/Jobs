"""B3: a site that keeps refusing is said plainly. The desk's own tries after a site's passing error are three (after
RETRY_AFTER, RETRY_LATER after that, and as the desk next starts); then the card says the site has refused them, with
the posting to open in the person's own browser."""
import asyncio
import functools
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import browser_available, fixture_url, run

import job_apply.pipeline as pipeline
from job_apply.pipeline import Applier, Run
from test_pipeline import _TRYING, state, until

STOP = "Workday said “Something went wrong” again after I reloaded the page."


def _stopped(**more) -> Run:
    return Run(7, "Field Service Engineer", more.pop("company", "Example Fab"), status="needs_you", need="stuck",
               code=more.pop("code", "site_error"), reason=STOP, **more)


def test_the_desks_own_tries_come_after_20_minutes_2_hours_and_the_next_start():
    applier = Applier(None)
    r = _stopped(refused_at=time.time() - 5)
    since = pipeline._clock(r.refused_at)
    said, when = [], []
    for tries in range(4):
        r.site_retries, r.reason, r.retry_at, r.retry_on_start = tries, STOP, 0.0, False
        before = time.time()
        applier._retry_later(r, "apply")
        said.append(r.reason)
        when.append(pipeline._when(r.retry_at) if r.retry_at else "")
        assert r.retry_stop == (STOP, "site_error")
        if tries == 0:
            assert before + pipeline.RETRY_AFTER - 1 < r.retry_at < time.time() + pipeline.RETRY_AFTER + 1
        elif tries == 1:
            assert before + pipeline.RETRY_LATER - 1 < r.retry_at < time.time() + pipeline.RETRY_LATER + 1
        elif tries == 2:  # (the next start, or RETRY_NEXT_DAY on a desk left running, whichever comes first)
            assert r.retry_on_start and not r.site_gave_up
            assert before + pipeline.RETRY_NEXT_DAY - 1 < r.retry_at < time.time() + pipeline.RETRY_NEXT_DAY + 1
            third = r.retry_at
        else:
            assert r.site_gave_up and not r.retry_at and not r.retry_on_start
    # (the time as the desk says it: "at 11:55 PM", or "tomorrow at 1:35 AM" when it falls after midnight: the run of
    # Dec 19 at 23:35 UTC)
    assert said[0] == f"Example Fab's site had an error. Nothing to do: the desk tries again by itself {when[0]}.", said
    assert when[0].startswith(("at ", "tomorrow at ")) and "error again" not in said[0]
    assert said[1] == (f"Example Fab's site had an error again. Nothing to do: the desk tries again by itself "
                       f"{when[1]}."), said
    assert said[2] == ("Example Fab's site had an error again. Nothing to do: the desk tries once more by itself "
                       f"{pipeline._when(third)}, or the next "
                       "time it starts."), said[2]
    assert said[3] == (f"Example Fab's site has refused 3 tries since {since}. It may be turning away the desk's "
                       "browser. Apply on their site in your own browser, or skip this job.")


def test_the_last_words_name_the_day_when_its_not_today():
    r = _stopped(refused_at=time.time() - 2 * 86400, site_retries=3)
    t = time.localtime(r.refused_at)
    assert pipeline._refused_says(r) == (
        f"Example Fab's site has refused 3 tries since {time.strftime('%b', t)} {t.tm_mday} at "
        f"{pipeline._clock(r.refused_at)}. It may be turning away the desk's browser. Apply on their site in your own "
        "browser, or skip this job.")
    r.site_retries = 1
    assert " has refused 1 try since " in pipeline._refused_says(r)
    assert pipeline._refused_says(_stopped(company="", refused_at=time.time(), site_retries=3)).startswith(
        "The site has refused 3 tries since ")


@pytest.mark.parametrize("env, tries, nxt", [
    ({"JOB_APPLY_RETRY_AFTER": "0"}, 0, None),
    ({"JOB_APPLY_RETRY_LATER": "0"}, 1, "start"),
    ({"JOB_APPLY_RETRY_LATER": "0", "JOB_APPLY_RETRY_ON_START": "0"}, 1, None),
    ({"JOB_APPLY_RETRY_ON_START": "0"}, 1, 7200.0),
    ({"JOB_APPLY_RETRY_ON_START": "0"}, 2, None),
    ({}, 2, "start"),
    ({}, 3, None),
])
def test_the_schedule_of_the_desks_own_tries_is_set_in_the_environment(monkeypatch, env, tries, nxt):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert pipeline._next_try(tries) == nxt


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("fail", [4, 3])
def test_a_site_that_keeps_refusing_is_tried_three_times_then_said_plainly(srv, monkeypatch, job_apply_home, fail):
    """fail=4: the site refuses the first pass and three tries (one after 2 seconds, one 3 after that, one as the desk
    starts again): the card is the last one. fail=3: the third try, the one after the restart, gets in, and is held for
    the person's Submit (a try by itself never sends)."""
    monkeypatch.setenv("JOB_APPLY_RETRY_AFTER", "2")
    monkeypatch.setenv("JOB_APPLY_RETRY_LATER", "3")
    monkeypatch.setattr(pipeline, "RETRY_AT_START", 1)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    job = srv.add_job(url=fixture_url("site/workday-went-wrong-once.html") + f"?fail={fail}", title="FSE",
                      company="Example Fab")["job"]
    first = Applier(srv, keep_queue=True)
    first._queue_owner = True

    async def before_restart():
        first.start()
        try:
            r = first.enqueue(job["id"])
            # (the waits of 2 and 3 seconds between are read from the log below: a slow machine's look can miss them)
            await until(lambda: r.site_retries == 2 and r.retry_on_start and r.job_id not in first._slots,
                        about=lambda: (r.status, r.reason, r.log))
            return r.reason, r.public()
        finally:
            await first.stop()

    said, shown = run(before_restart())
    log = first.runs[job["id"]].log
    assert log.count(_TRYING) == 2 and sum(x.startswith("the site had an error; I'll try this job again at ")
                                           for x in log) == 2, log
    assert said.startswith("Example Fab's site had an error again. Nothing to do: the desk tries once more by itself "
                           "tomorrow at ") or said.startswith("Example Fab's site had an error again. Nothing to do: "
                                                              "the desk tries once more by itself at "), said
    assert said.endswith(", or the next time it starts."), said
    assert shown["retry_on_start"] and shown["retry_at"] and not shown["site_gave_up"]
    kept = json.loads(pipeline.queue_path().read_text(encoding="utf-8"))["jobs"]
    assert kept[0]["site_retry"]["tries"] == 2 and kept[0]["site_retry"]["code"] == "site_went_wrong", kept

    second = Applier(srv, keep_queue=True)
    second._queue_owner = True
    second._restore_queue()
    r = second.runs[job["id"]]
    assert r.retry_at and r.retry_held and r.site_retries == 2 and not second.paused, (r.reason, second.paused)
    assert re.match(r"Example Fab's site had an error before the desk restarted\. Nothing to do: the desk tries again "
                    r"by itself (?:tomorrow )?at ", r.reason), r.reason

    async def after_restart():
        second.start()
        try:
            await until(lambda: _TRYING in r.log and r.status not in ("queued", "running")
                        and r.job_id not in second._slots, about=lambda: (r.status, r.reason, r.log))
            return r.public()
        finally:
            await second.stop()

    shown = run(after_restart())
    assert _TRYING in r.log and r.retry_held
    if fail == 4:
        assert r.site_retries == 3, r.log
        assert shown["site_gave_up"] and not shown["retry_at"] and not shown["retry_on_start"], r.log
        assert r.reason.startswith("Example Fab's site has refused 3 tries since "), r.reason
        assert r.reason.endswith("It may be turning away the desk's browser. Apply on their site in your own browser, "
                                 "or skip this job."), r.reason
    else:
        assert r.seen_form and "went-wrong" not in r.url and not r.site_gave_up, (r.status, r.reason, r.log)
        assert r.site_retries == 0 and not r.refused_at  # (it got through: no refusal counted any more)


def test_the_kept_queue_keeps_the_try_and_nothing_a_page_said(srv, job_apply_home, monkeypatch):
    job = srv.add_job(url="https://careers.example.com/fab/9", title="Technician", company="Example Fab")["job"]
    a = Applier(srv, keep_queue=True)
    a._queue_owner = True
    r = a.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab", status="needs_you", need="stuck",
                                code="site_error", reason="Example Fab's site had an error again.", started=True,
                                retry_at=time.time() + 600, site_retries=1, refused_at=1700000000.0,
                                retry_stop=("Workday said “A page's words”.", "site_error"))
    entry = a._saved_queue()["jobs"][0]
    assert entry == {"id": job["id"], "state": "waiting",
                     "site_retry": {"tries": 1, "since": 1700000000.0, "code": "site_error", "all": 0,
                                    "at": r.retry_at}}
    assert "page's words" not in json.dumps(a._saved_queue())
    r.retry_at, r.retry_on_start = 0.0, True
    assert a._saved_queue()["jobs"][0]["site_retry"]["tries"] == 1
    r.retry_on_start, r.site_gave_up = False, True
    assert "site_retry" in a._saved_queue()["jobs"][0]
    r.site_gave_up = False  # (nothing waiting on a try: nothing kept)
    assert "site_retry" not in a._saved_queue()["jobs"][0]

    now = time.time()
    good = {"tries": 1, "since": now - 60, "code": "site_error"}
    cases = [(good, True)]
    for bad in ("soon", {**good, "tries": -1}, {**good, "tries": True}, {**good, "tries": "2"},
                {**good, "code": "site_blocks"}, {**good, "since": now + 3600}, {**good, "since": "yesterday"}, None):
        cases.append((bad, False))
    for kept, picked in cases:
        b = Applier(srv, keep_queue=True)
        entry = {"id": job["id"], "state": "waiting", "site_retry": kept}
        pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": [entry], "since": now}), encoding="utf-8")
        b._restore_queue()
        got = b.runs[job["id"]]
        assert (got.code == "site_error" and got.retry_held) is picked, (kept, got.reason)
        if not picked:
            assert got.reason == pipeline.RESTART_BEGUN and not got.retry_at, kept
    # a Submit pressed, or one that may have gone in, comes back as it always did, never tried
    for flag in ("pressed", "may_have_gone"):
        b = Applier(srv, keep_queue=True)
        entry = {"id": job["id"], "state": "waiting", "site_retry": good, flag: True}
        pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": [entry], "since": now}), encoding="utf-8")
        b._restore_queue()
        got = b.runs[job["id"]]
        assert not got.retry_at and not got.retry_held and not got.site_gave_up, flag
    # tried as often as the desk does (or the one at the start turned off): the last card, no wait
    for env_off in (False, True):
        b = Applier(srv, keep_queue=True)
        entry = {"id": job["id"], "state": "waiting",
                 "site_retry": {**good, "tries": 2 if env_off else 3}}
        pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": [entry], "since": now}), encoding="utf-8")
        with monkeypatch.context() as m:
            if env_off:
                m.setenv("JOB_APPLY_RETRY_ON_START", "0")
            b._restore_queue()
        got = b.runs[job["id"]]
        assert got.site_gave_up and not got.retry_at and got.reason.startswith(
            f"Example Fab's site has refused {2 if env_off else 3} tries since "), got.reason


@pytest.mark.parametrize("persons_pause", [False, True])
def test_the_restarts_own_pause_never_holds_the_try_but_the_persons_does(srv, job_apply_home, persons_pause):
    jobs = [srv.add_job(url=f"https://careers.example.com/fab/{i}", title="Technician", company="Example Fab")["job"]
            for i in range(2)]
    now = time.time()
    entries = [{"id": jobs[0]["id"], "state": "waiting",
                "site_retry": {"tries": 2, "since": now - 600, "code": "site_error"}},
               {"id": jobs[1]["id"], "state": "queued"}]  # (a job never begun: the restart's pause comes with it)
    pipeline.queue_path().write_text(json.dumps({"paused": persons_pause, "jobs": entries, "since": now}),
                                     encoding="utf-8")
    a = Applier(srv, keep_queue=True)
    a._restore_queue()
    r = a.runs[jobs[0]["id"]]
    assert a.paused and a._restore_held is not persons_pause and r.retry_at and r.restart_retry
    r.retry_at = time.time() - 1
    run(a._retry_due())
    assert r.status == "queued" and r.fresh_retry == "desk" and r.retry_held
    assert (jobs[0]["id"] in a.pressed) is not persons_pause


def test_try_again_on_the_last_card_goes_now_and_gives_up_again(srv, job_apply_home):
    job = srv.add_job(url="https://careers.example.com/fab/9", title="Technician", company="Example Fab")["job"]
    a = Applier(srv)
    r = a.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab", status="needs_you", need="stuck",
                                code="site_error", reason="x", started=True, site_gave_up=True, site_retries=3,
                                refused_at=time.time() - 600, retry_stop=(STOP, "site_error"))
    a.retry_now(job["id"])
    assert r.status == "queued" and r.fresh_retry == "person" and not r.site_gave_up
    assert list(a.tasks)[0] == ("apply", job["id"])
    # (it opens, and the site refuses it again: counted, and the words say 4 tries)
    r.fresh_retry, r.status, r.need, r.reason = "", "needs_you", "stuck", STOP
    r.site_retries += 1
    a._retry_later(r, "apply")
    assert r.site_gave_up and r.reason.startswith("Example Fab's site has refused 4 tries since "), r.reason
    with pytest.raises(ValueError, match="isn't waiting to be tried again"):
        r.site_gave_up = False
        a.retry_now(job["id"])


_GUARDS = ({"email_step": True}, {"pressed_before": True}, {"submit_pressed": True}, {"hands_on": True},
           {"in_their_hands": True}, {"no_retry": True}, {"code": "site_blocks"}, {"code": "bot_check"},
           {"questions": [{"label": "Phone"}]})


def test_a_try_never_goes_where_the_desk_may_email_or_send_again():
    """The existing rules stand: a step that may email the person, a Submit pressed, the person's hands on the job, a
    rate limit or bot check (no_retry) and a block are never tried again by itself, however many tries are left; and a
    job waiting on its try that came to be one of those meanwhile isn't tried when it's due (_retry). Each guard alone,
    on a run that's tried without it: removing any one of them from _site_error fails this."""
    a = Applier(None)
    a._log = lambda *_: None  # (no desk: its log alone)
    for tries in range(pipeline.SITE_RETRIES):
        plain = _stopped(site_retries=tries)
        a._retry_later(plain, "apply")
        assert plain.retry_at and not plain.site_gave_up, tries  # (the control: tried without a guard)
        for more in _GUARDS:
            r = _stopped(site_retries=tries, **more)
            a._retry_later(r, "apply")
            assert not r.retry_at and not r.retry_on_start and not r.site_gave_up and r.reason == STOP, (tries, more)
    for more in _GUARDS:  # (waiting on its try, and one of them since: called off, never queued)
        r = _stopped(site_retries=1, retry_at=time.time() - 1, retry_stop=(STOP, "site_error"), **more)
        assert a._retry(r) is False and not r.retry_at and r.status == "needs_you", more


def test_the_last_card_never_outlives_a_skip_and_undo_nor_turns_a_block_into_a_try(srv, job_apply_home):
    """The review of B3 (1): a job on the last card, skipped and put back by Undo, then stopped by a block
    (site_blocks). Its card is the block's, never the last card's; the queue file keeps no try for it (nothing from the
    last card's words of before); and after a restart it comes back as any job begun before one, never tried by
    itself."""
    job = srv.add_job(url="https://careers.example.com/fab/9", title="Technician", company="Example Fab")["job"]
    a = Applier(srv, keep_queue=True)
    a._queue_owner = True
    r = a.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab", status="needs_you", need="stuck",
                                code="site_error", reason="x", started=True, site_gave_up=True, site_retries=3,
                                refused_at=time.time() - 600, retry_stop=(STOP, "site_error"))
    run(a.skip(job["id"]))
    run(a.unskip(job["id"]))
    assert r.status == "queued" and not r.site_gave_up and not r.retry_on_start and not r.retry_at
    # (it runs, and stops on a block)
    r.status, r.need, r.code = "needs_you", "stuck", "site_blocks"
    r.reason = "Example Fab's site turned the desk's browser away (Forbidden)."
    a._retry_later(r, "apply")
    shown = r.public()
    assert not shown["site_gave_up"] and not shown["retry_at"] and not shown["retry_on_start"], shown
    assert r.reason.startswith("Example Fab's site turned the desk's browser away"), r.reason
    entry = a._saved_queue()["jobs"][0]
    assert "site_retry" not in entry, entry
    a._save_queue()
    b = Applier(srv, keep_queue=True)
    b._restore_queue()
    back = b.runs[job["id"]]
    assert back.reason == pipeline.RESTART_BEGUN and not back.retry_at and not back.site_gave_up, back.reason
    # (and the last card's own ways out: Carry on and Submit end it too)
    for leave in ("resume", "enqueue"):
        r = a.runs[job["id"]] = Run(job["id"], "Technician", "Example Fab", status="needs_you", need="stuck",
                                    code="site_error", reason="x", started=True, site_gave_up=True, site_retries=3)
        getattr(a, leave)(job["id"])
        assert not r.site_gave_up, leave


@pytest.mark.parametrize("stop", [dict(need="bot_check", code="bot_check"), dict(code="site_blocks"),
                                  dict(code="try_later", no_retry=True)])
def test_a_bot_check_or_block_during_an_automatic_try_never_shows_the_last_card_and_is_never_tried_again(
        srv, job_apply_home, stop):
    """A try by itself (the last one, and one before it) that meets a bot check, a block or a rate limit: its card is
    that stop's, with no try to come, nothing kept for a restart, and nothing that a restart could try."""
    job = srv.add_job(url="https://careers.example.com/fab/9", title="Technician", company="Example Fab")["job"]
    for tries in (1, 2):
        a = Applier(srv, keep_queue=True)
        a._queue_owner = True
        r = a.runs[job["id"]] = _stopped(site_retries=tries, retry_at=time.time() - 1, started=True,
                                         refused_at=time.time() - 600, retry_stop=(STOP, "site_error"))
        r.job_id = job["id"]
        assert a._retry(r) and r.fresh_retry == "desk"
        r.site_retries += 1  # (the try begins: _drive)
        r.status, r.need, r.reason, r.no_retry = "needs_you", "stuck", "The page's own stop.", False
        for k, v in stop.items():
            setattr(r, k, v)
        a._retry_later(r, "apply")
        shown = r.public()
        assert not (shown["site_gave_up"] or shown["retry_at"] or shown["retry_on_start"]), (tries, stop, shown)
        assert r.reason == "The page's own stop." and "site_retry" not in a._saved_queue()["jobs"][0], (tries, stop)


def test_the_third_try_comes_the_next_day_on_a_desk_left_running(monkeypatch):
    """The review of B3 (2): a job waiting for "the next time it starts" was hidden on a desk left running (no count, no
    alert). The third try goes RETRY_NEXT_DAY after the second or at the next start, whichever comes first; the card
    says both. Failing, the last card (counted, alerted: no wait on it)."""
    a = Applier(None)
    a._log = lambda *_: None
    r = _stopped(site_retries=2, refused_at=time.time() - 600)
    before = time.time()
    a._retry_later(r, "apply")
    day = pipeline.RETRY_NEXT_DAY
    assert r.retry_on_start and before + day - 1 < r.retry_at < time.time() + day
    assert r.reason == (f"Example Fab's site had an error again. Nothing to do: the desk tries once more by itself "
                        f"{pipeline._when(r.retry_at)}, or the next time it starts."), r.reason
    shown = r.public()
    assert shown["retry_at"] and shown["retry_on_start"]  # (waiting: not counted, not alerted: retry_at)
    # due: queued as any try by itself, and failing, the last card
    a.enqueue = lambda *_a, **_k: r  # (no tracker: the queue's part is test_the_restarts_own_pause_...'s)
    assert a._retry(r) and not r.retry_at and not r.retry_on_start
    r.site_retries, r.status, r.reason = 3, "needs_you", STOP
    a._retry_later(r, "apply")
    shown = r.public()
    assert shown["site_gave_up"] and not shown["retry_at"] and not shown["retry_on_start"], shown
    assert r.reason.startswith("Example Fab's site has refused 3 tries since "), r.reason
    # the next day's try turned off: at the next start only, as before
    monkeypatch.setenv("JOB_APPLY_RETRY_NEXT_DAY", "0")
    r = _stopped(site_retries=2)
    a._refusing.clear()  # (its employer's last card just now: the one test_one_employers_last_card_... is about)
    a._retry_later(r, "apply")
    assert r.retry_on_start and not r.retry_at and r.reason.endswith("tries again by itself the next time it starts.")


def test_a_time_to_come_says_today_tomorrow_or_the_day():
    now = time.time()
    t = time.localtime(now)
    noon = time.mktime((*t[:3], 12, 0, 0, 0, 0, -1))
    assert pipeline._when(noon) == f"at {pipeline._clock(noon)}"
    tomorrow = noon + 86400
    assert pipeline._when(tomorrow) == f"tomorrow at {pipeline._clock(tomorrow)}"
    later = noon + 3 * 86400
    lt = time.localtime(later)
    assert pipeline._when(later) == f"on {time.strftime('%b', lt)} {lt.tm_mday} at {pipeline._clock(later)}"


def test_one_employers_last_card_ends_the_tries_at_its_other_jobs():
    """The review of B3 (5): once one job at an employer has had every try refused, another there gets no try by itself:
    its next refusal is its last card, which says so truthfully (not "refused 3 tries"). Another employer's goes on."""
    a = Applier(None)
    a._log = lambda *_: None
    first = _stopped(site_retries=3, refused_at=time.time() - 600)
    a._retry_later(first, "apply")
    assert first.site_gave_up
    other = _stopped(site_retries=0)
    a._retry_later(other, "apply")
    assert other.site_gave_up and not other.retry_at and other.reason == (
        "Example Fab's site has refused the desk on another job too. It may be turning away the desk's browser. Apply "
        "on their site in your own browser, or skip this job."), other.reason
    assert other.public()["site_gave_up"]
    elsewhere = _stopped(company="Example Litho")
    a._retry_later(elsewhere, "apply")
    assert elsewhere.retry_at and not elsewhere.site_gave_up


def test_the_count_starts_again_when_a_try_gets_further_and_the_queue_file_says_no_more_than_is_so(srv, job_apply_home):
    """The review of B3 (6): a try that got past the step the site refused, then stopped on a later one, isn't a
    refusal: the count and its time start again there (each such try must get further, so it never goes round). A stop
    of another kind ends the count. A queue file with more tries than the desk makes, or a first refusal 1970's or more
    than 30 days old, isn't picked up."""
    a = Applier(None)
    a._log = lambda *_: None
    r = _stopped(refused_at=time.time() - 7200)
    r.pass_presses = 1
    a._retry_later(r, "apply")  # (the first refusal, one press in: after Apply)
    assert r.refused_depth == 1 and r.retry_at
    r.site_retries, r.retry_at, r.reason, r.pass_presses = 1, 0.0, STOP, 1  # (a try, refused at the same step)
    a._retry_later(r, "apply")
    assert r.site_retries == 1 and r.refused_at < time.time() - 7000 and "had an error again" in r.reason
    r.site_retries, r.retry_at, r.reason, r.pass_presses, r.paused_at = 2, 0.0, STOP, 4, time.time()  # (further in)
    a._retry_later(r, "apply")
    assert r.site_retries == 0 and r.refused_at > time.time() - 5 and r.refused_depth == 4, r.refused_at
    assert r.retry_at and "had an error again" not in r.reason, r.reason  # (its first try's wait again)
    r.status, r.code, r.need = "ready", "", ""  # (a try gets to the review page)
    a._retry_later(r, "apply")
    assert (r.site_retries, r.refused_at, r.refused_depth) == (0, 0.0, -1)

    job = srv.add_job(url="https://careers.example.com/fab/9", title="Technician", company="Example Fab")["job"]
    now = time.time()
    for kept, picked in [({"tries": 999999, "since": now - 60, "code": "site_error"}, False),
                         ({"tries": pipeline.SITE_RETRIES_KEPT, "since": now - 60, "code": "site_error"}, True),
                         ({"tries": 3, "since": 0, "code": "site_error"}, False),
                         ({"tries": 3, "since": now - 31 * 86400, "code": "site_error"}, False),
                         ({"tries": 3, "since": now - 29 * 86400, "code": "site_error"}, True)]:
        b = Applier(srv, keep_queue=True)
        pipeline.queue_path().write_text(json.dumps({"paused": False, "since": now, "jobs": [
            {"id": job["id"], "state": "waiting", "site_retry": kept}]}), encoding="utf-8")
        b._restore_queue()
        got = b.runs[job["id"]]
        assert got.site_gave_up is picked and (got.reason == pipeline.RESTART_BEGUN) is not picked, (kept, got.reason)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_an_email_steps_error_after_a_reload_is_never_tried_again(srv, monkeypatch, job_apply_home):
    """The review of B3 (3): the email step's NEXT, then "Something went wrong. Please refresh" (reloaded), then a 502.
    The lap between carried the email step's mark only one lap, so the 502 was tried again by itself, and each try
    pressed NEXT on the email step again (another email). The mark lasts through laps that press nothing."""
    monkeypatch.setattr(pipeline, "RETRY_AFTER", 2)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    job = srv.add_job(url=fixture_url("site/email-step-refresh-then-502.html"), title="FSE",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you" and r.job_id not in applier._slots, about=state(r))
            await asyncio.sleep(3)  # (past when a try would have come)
            return r, await r.page.evaluate("localStorage.getItem('nexts')")
        finally:
            await applier.stop()

    r, nexts = run(go())
    assert any("asked for the page to be refreshed" in line for line in r.log), r.log  # (the lap between)
    assert (r.code, r.email_step, nexts) == ("site_error", True, "1"), (r.code, r.reason, nexts, r.log)
    assert not r.retry_at and _TRYING not in r.log and not r.site_gave_up, r.log


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_a_block_that_says_try_again_later_is_a_block(srv, monkeypatch, job_apply_home):
    """The review of B3 (4a): "Your request has been blocked. Please try again later." was read as the site's passing
    trouble (try_later) and tried again by itself. It's the block it is (site_blocks): no try by itself."""
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    job = srv.add_job(url=fixture_url("site/blocked-try-later.html"), title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you" and r.job_id not in applier._slots, about=state(r))
            return r
        finally:
            await applier.stop()

    r = run(go())
    assert r.code == "site_blocks" and not r.retry_at and not r.site_gave_up, (r.code, r.reason)
    assert r.reason == ("Example Fab's site turned the desk's browser away (Your request has been blocked. Please try "
                        "again later.). Open the posting in your own browser to apply there, or press Carry on to try "
                        "again later."), r.reason


class _Refusing(BaseHTTPRequestHandler):
    """A posting page that says to try again later, with the HTTP status the test gives it; with `api`, the page asks
    its own site's /api/jobs from inside it first (as Workday's pages do), which answers with that status."""

    def __init__(self, *args, status: int = 200, api: int = 0, **kwargs):
        self.status, self.api = status, api
        super().__init__(*args, **kwargs)

    def do_GET(self):  # (http.server's name)
        if self.path.startswith("/api/"):
            self.send_response(self.api or 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        said = "<h2>Something went wrong. Please try again later.</h2>"
        page = (f"<script>fetch('/api/jobs').finally(() => document.body.insertAdjacentHTML('beforeend', "
                f"\"{said}\"));</script>" if self.api else said)
        body = ("<!doctype html><html><head><meta charset='utf-8'><title>Careers</title></head><body>"
                f"{page}</body></html>").encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("status", [200, 403, 429])
def test_a_page_that_came_with_403_or_429_is_never_tried_again_whatever_it_says(srv, monkeypatch, job_apply_home,
                                                                                 status):
    """The review of B3 (4b): the desk never looked at a page's HTTP status. The same "try again later" page tried
    again by itself when it came with 200, never when it came with 403 (turned away) or 429 (a limit)."""
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Refusing, status=status))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    job = srv.add_job(url=f"http://127.0.0.1:{site.server_address[1]}/job/7", title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you" and r.job_id not in applier._slots, about=state(r))
            return r
        finally:
            await applier.stop()

    try:
        r = run(go())
    finally:
        site.shutdown()
        site.server_close()
    assert r.code == "try_later", (r.code, r.reason)
    if status == 200:
        assert r.retry_at and not r.no_retry, r.log
    else:
        assert not r.retry_at and r.no_retry and not r.site_gave_up, (r.reason, r.log)
        assert any(f"HTTP {status}" in line for line in r.log), r.log
    # (a limit is said on the card, in place of "leave it for a while": Workday's 429s, the live check of Dec 4)
    assert (pipeline._LIMITED_WHY in r.reason) == (status == 429), r.reason
    if status == 429:
        assert r.reason == ("Example Fab's site says \u201cSomething went wrong. Please try again later.\u201d "
                            + pipeline._LIMITED_WHY + " The desk starts none of your other jobs on this server until "
                            + r.reason.split(" this server until ")[-1]), r.reason
        assert r.reason.endswith(". Press Carry on after that."), r.reason


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("api", [200, 403, 429])
def test_a_429_on_a_call_the_page_makes_to_its_own_site_is_a_limit(srv, monkeypatch, job_apply_home, api):
    """The second review of B3 (3): Workday's, Oracle's and SuccessFactors' pages ask their servers from inside the
    page, so a limit there (429) came on no page's own status. A 429 on such a call during the pass makes the stop one
    never tried by itself; a 403 there (often only "not signed in") or a 200 changes nothing."""
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)
    site = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Refusing, api=api))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    job = srv.add_job(url=f"http://127.0.0.1:{site.server_address[1]}/job/7", title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you" and r.job_id not in applier._slots, about=state(r))
            return r
        finally:
            await applier.stop()

    try:
        r = run(go())
    finally:
        site.shutdown()
        site.server_close()
    assert r.code == "try_later", (r.code, r.reason)
    if api == 429:
        assert not r.retry_at and r.no_retry and any("HTTP 429" in line for line in r.log), (r.reason, r.log)
        assert pipeline._LIMITED_WHY in r.reason and r.reason.endswith("Press Carry on after that."), r.reason
    else:
        assert r.retry_at and not r.no_retry, r.log
        assert pipeline._LIMITED_WHY not in r.reason, r.reason


def test_a_limit_is_said_in_place_of_reload_it_and_never_twice():
    """Arizona State University's and Taylor Morrison's Workday (the live check of Dec 4): the site answered "too many
    requests" and the card still said to reload the page, which gets the same. The limit is said in place of that; a
    card whose own words already say it stays as it is."""
    says = pipeline._limited_says
    loading = ("Example Fab's page didn't finish loading: the application never came up between the site's header and "
               "footer, after a wait and a reload, so there's no way on yet. ")
    assert says(loading + pipeline._RELOAD_IT) == loading + pipeline._LIMITED_SAYS
    assert says("Example Fab's site says \u201cTry again later.\u201d" + pipeline._LEAVE_IT) == (
        "Example Fab's site says \u201cTry again later.\u201d " + pipeline._LIMITED_SAYS)
    assert says("Example Fab's site had an error.") == "Example Fab's site had an error. " + pipeline._LIMITED_SAYS
    own = "Example Fab's site says \u201c429 Too Many Requests\u201d" + pipeline._LEAVE_IT
    assert says(own) == own and says(says(loading + pipeline._RELOAD_IT)) == loading + pipeline._LIMITED_SAYS
    assert "reload right away" in pipeline._LIMITED_SAYS and "HTTP" not in pipeline._LIMITED_SAYS


def _waiting(srv, a, i, company="Example Fab", **more):
    job = srv.add_job(url=f"https://careers.example.com/fab/{i}", title="Technician", company=company)["job"]
    r = a.runs[job["id"]] = Run(job["id"], "Technician", company, status="needs_you", need="stuck", code="site_error",
                                reason=STOP, started=True, refused_at=time.time() - 600,
                                retry_stop=(STOP, "site_error"), restart_retry=True, **more)
    return r


def test_a_job_already_waiting_when_another_at_its_employer_gets_the_last_card_is_not_tried(srv, job_apply_home):
    """The second review of B3 (1): B waits on its try while A, at the same employer, has its last try refused. B gets
    the last card at once, saying the site refused the desk on another job too, and is never queued; another
    employer's job is tried as ever."""
    a = Applier(srv)
    a._log = lambda *_: None
    first = _waiting(srv, a, 0, site_retries=3)
    waits = _waiting(srv, a, 1, site_retries=1, retry_at=time.time() + 600)
    other = _waiting(srv, a, 2, company="Example Litho", site_retries=1, retry_at=time.time() - 1)
    a._retry_later(first, "apply")
    assert first.site_gave_up and waits.site_gave_up and not waits.retry_at, waits.reason
    assert waits.reason == ("Example Fab's site has refused the desk on another job too. It may be turning away the "
                            "desk's browser. Apply on their site in your own browser, or skip this job."), waits.reason
    waits.retry_at, waits.site_gave_up = time.time() - 1, False  # (and should one come due all the same)
    run(a._retry_due())
    assert waits.status == "needs_you" and waits.site_gave_up and not waits.fresh_retry, waits.reason
    assert other.status == "queued" and other.fresh_retry == "desk"
    assert [t for t in a.tasks] == [("apply", other.job_id)]


@pytest.mark.parametrize("given_up_at", [0, 1, 2])
def test_a_restart_lists_an_employers_given_up_job_anywhere_and_its_others_get_no_try(srv, job_apply_home,
                                                                                      given_up_at):
    """The second review of B3 (1): a queue file whose job at an employer had every try refused, listed first, in the
    middle or last: the employer's other jobs come back on the last card ("another job too"), none tried."""
    jobs = [srv.add_job(url=f"https://careers.example.com/fab/{i}", title="Technician", company="Example Fab")["job"]
            for i in range(3)]
    now = time.time()
    entries = [{"id": j["id"], "state": "waiting",
                "site_retry": {"tries": 3 if i == given_up_at else i % 2, "since": now - 60, "code": "site_error"}}
               for i, j in enumerate(jobs)]
    pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": entries, "since": now}), encoding="utf-8")
    b = Applier(srv, keep_queue=True)
    b._restore_queue()
    rs = [b.runs[j["id"]] for j in jobs]
    assert all(r.site_gave_up and not r.retry_at for r in rs), [(r.site_gave_up, r.retry_at, r.reason) for r in rs]
    assert rs[given_up_at].reason.startswith("Example Fab's site has refused 3 tries since "), rs[given_up_at].reason
    assert all("refused the desk on another job too" in r.reason for i, r in enumerate(rs) if i != given_up_at)


def test_three_jobs_at_one_employer_after_a_restart_are_tried_one_at_a_time(srv, job_apply_home):
    """The second review of B3 (1): three jobs at one employer come back from a restart, each due a minute on. One try
    by itself at a time at an employer, and none within RETRY_AFTER of the last: the first goes, the others wait their
    turn (said with no time, which would keep moving); once it has ended (refused, not for the last time) and the
    spacing has passed, the next goes, alone."""
    jobs = [srv.add_job(url=f"https://careers.example.com/fab/{i}", title="Technician", company="Example Fab")["job"]
            for i in range(3)]
    now = time.time()
    entries = [{"id": j["id"], "state": "waiting", "site_retry": {"tries": i, "since": now - 60, "code": "site_error"}}
               for i, j in enumerate(jobs)]
    pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": entries, "since": now}), encoding="utf-8")
    a = Applier(srv, keep_queue=True)
    a._restore_queue()
    rs = [a.runs[j["id"]] for j in jobs]
    for r in rs:
        r.retry_at = time.time() - 1  # (a minute on: all due)
    run(a._retry_due())
    going = [r for r in rs if r.fresh_retry == "desk"]
    assert len(going) == 1 and going[0].auto_trying, [(r.status, r.fresh_retry, r.retry_at) for r in rs]
    gap = pipeline._retry_after()
    for r in rs:
        if r is not going[0]:
            assert r.retry_at >= time.time() + gap - 5, r.retry_at
            assert r.reason == ("Example Fab's site had an error again. Nothing to do: it waits its turn, as the desk "
                                "tries one job at a time at Example Fab."), r.reason
    run(a._retry_due())  # (again a moment later: still the one)
    assert sum(r.fresh_retry == "desk" for r in rs) == 1
    # its try is refused (not for the last time), and RETRY_AFTER passes: the next goes, alone
    first = going[0]
    first.fresh_retry, first.status, first.need, first.reason = "", "needs_you", "stuck", STOP
    first.site_retries += 1
    first.auto_tries += 1
    a._retry_later(first, "apply")
    assert not first.auto_trying
    a._employer_tried["example fab"] -= gap
    for r in rs:
        if r is not first:
            r.retry_at = time.time() - 1
    run(a._retry_due())
    assert sum(r.fresh_retry == "desk" for r in rs if r is not first) == 1, [(r.fresh_retry, r.retry_at) for r in rs]


def test_a_job_makes_six_tries_by_itself_at_most_whatever_happens(srv, job_apply_home):
    """The second review of B3 (2): a try that pressed more than the last refusal started the count again, every time
    (62 tries in the review's probe). The count starts again once a job, and SITE_TRIES_MOST tries in all is the end,
    kept in the queue file: a restart in the middle adds none, and a file can't grant more."""
    assert pipeline.SITE_TRIES_MOST == 6
    a = Applier(srv, keep_queue=True)
    a._queue_owner = True
    a._log = lambda *_: None
    r = _waiting(srv, a, 0)
    r.restart_retry = False
    tries, restarted = 0, False
    for presses in range(0, 40):
        r.status, r.need, r.code, r.reason, r.retry_at, r.retry_on_start = "needs_you", "stuck", "site_error", STOP, \
            0.0, False
        r.pass_presses = presses  # (each try a press further than the last)
        a._retry_later(r, "apply")
        if r.site_gave_up:
            break
        if tries == 3 and not restarted:  # (a restart in the middle: the queue file and back)
            restarted = True
            kept = a._saved_queue()["jobs"][0]["site_retry"]
            assert kept["all"] == 3, kept
            a._save_queue()
            b = Applier(srv, keep_queue=True)
            b._restore_queue()
            back = b.runs[r.job_id]
            assert back.auto_tries == 3 and back.retry_at, (back.auto_tries, back.reason)
        tries += 1  # (the try: _drive)
        r.site_retries += 1
        r.auto_tries += 1
    assert r.site_gave_up and tries <= pipeline.SITE_TRIES_MOST, (tries, r.reason)
    # a file that says fewer tries in all than its count never grants more: the count is the floor
    now = time.time()
    entry = {"id": r.job_id, "state": "waiting", "site_retry": {"tries": 2, "all": 0, "since": now - 60,
                                                                "code": "site_error"}}
    pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": [entry], "since": now}), encoding="utf-8")
    c = Applier(srv, keep_queue=True)
    c._restore_queue()
    assert c.runs[r.job_id].auto_tries == 2
    entry["site_retry"].update(tries=1, all=pipeline.SITE_TRIES_MOST)  # (every try made: the last card)
    pipeline.queue_path().write_text(json.dumps({"paused": False, "jobs": [entry], "since": now}), encoding="utf-8")
    c = Applier(srv, keep_queue=True)
    c._restore_queue()
    assert c.runs[r.job_id].site_gave_up and not c.runs[r.job_id].retry_at


def test_the_small_things_of_the_second_review(srv, job_apply_home, monkeypatch):
    """The second review of B3 (4): never "refused 0 tries"; a "code" that isn't a word comes back as any job begun
    before a restart (never lost); a timed try still to come is kept with the one at the start turned off."""
    assert pipeline._refused_says(_stopped(site_retries=0, refused_at=time.time() - 60)).startswith(
        "Example Fab's site has refused the desk since ")
    job = srv.add_job(url="https://careers.example.com/fab/1", title="Technician", company="Example Fab")["job"]
    now = time.time()

    def back(kept):
        pipeline.queue_path().write_text(json.dumps({"paused": False, "since": now, "jobs": [
            {"id": job["id"], "state": "waiting", "site_retry": kept}]}), encoding="utf-8")
        b = Applier(srv, keep_queue=True)
        b._restore_queue()
        return b.runs[job["id"]]

    for code in (["site_error"], {"site_error": 1}):
        got = back({"tries": 1, "since": now - 60, "code": code})
        assert got.reason == pipeline.RESTART_BEGUN and not got.retry_at, (code, got.reason)
    monkeypatch.setenv("JOB_APPLY_RETRY_ON_START", "0")
    got = back({"tries": 1, "since": now - 60, "code": "site_error", "at": now + 3600})
    assert abs(got.retry_at - (now + 3600)) < 2 and not got.site_gave_up, got.reason
    got = back({"tries": 0, "since": now - 60, "code": "site_error"})  # (none timed, none at the start: the last card)
    assert got.site_gave_up and "refused 0" not in got.reason and " has refused the desk since " in got.reason


def test_a_try_whose_pass_raised_leaves_its_employer_to_the_next_job(srv, job_apply_home, monkeypatch):
    """The third review of B3 (1): the "trying" mark outlived a try whose pass raised, and its employer's other jobs
    were put off a minute at a time for ever. Once the pass is over, however it ended, the next job takes its turn
    after the spacing."""
    a = Applier(srv)
    a._log = lambda *_: None
    first = _waiting(srv, a, 0, site_retries=1, retry_at=time.time() - 1)
    run(a._retry_due())
    assert first.auto_trying and first.status == "queued"
    nxt = _waiting(srv, a, 1, site_retries=1, retry_at=time.time() - 1)

    async def drive(self, r):
        raise RuntimeError("a page the desk didn't expect")

    monkeypatch.setattr(Applier, "_drive", drive)
    monkeypatch.setattr(Applier, "_hold_for_site", lambda self, r: asyncio.sleep(0))
    monkeypatch.setattr(Applier, "_save_stop", lambda self, r: asyncio.sleep(0))
    first.status = "running"
    run(a._run_task("apply", first))
    assert first.status == "failed" and not first.auto_trying, (first.status, first.reason)
    a._employer_tried["example fab"] -= pipeline._retry_after()  # (the spacing has passed)
    nxt.retry_at = time.time() - 1
    run(a._retry_due())
    assert nxt.status == "queued" and nxt.fresh_retry == "desk" and nxt.auto_trying, nxt.reason


def test_a_job_waiting_its_turn_is_said_once_not_every_minute(srv, job_apply_home):
    """The third review of B3 (2): a job held while another at its employer is tried had its card and log line written
    again every minute, with a time that kept moving. Said once, with no time, however many rounds it waits."""
    a = Applier(srv)
    said: list = []
    a._log = lambda r, line: said.append((r.job_id, line))
    first = _waiting(srv, a, 0, site_retries=1, retry_at=time.time() - 1)
    run(a._retry_due())
    assert first.auto_trying
    held = _waiting(srv, a, 1, site_retries=1)
    cards = set()
    for _ in range(5):  # (a minute at a time, the other's try still queued)
        held.retry_at = time.time() - 1
        run(a._retry_due())
        cards.add(held.reason)
    assert held.status == "needs_you" and not held.fresh_retry
    assert [line for job, line in said if job == held.job_id] == [
        "another job at this employer is tried first; this one waits its turn"], said
    assert cards == {"Example Fab's site had an error again. Nothing to do: it waits its turn, as the desk tries one "
                     "job at a time at Example Fab."}, cards


def test_jobs_with_no_employer_name_on_one_site_are_tried_one_at_a_time(srv, job_apply_home):
    """The third review of B3 (3): "the same employer" was the company name alone, so three jobs with none, on one
    site, were all tried at once. With no name, the posting's site stands in for it; another site's job goes as
    ever."""
    a = Applier(srv)
    a._log = lambda *_: None
    rs = [_waiting(srv, a, i, company="", site_retries=1, retry_at=time.time() - 1) for i in range(3)]
    job = srv.add_job(url="https://jobs.example.org/litho/1", title="Technician", company="")["job"]
    other = a.runs[job["id"]] = Run(job["id"], "Technician", "", status="needs_you", need="stuck", code="site_error",
                                    reason=STOP, started=True, refused_at=time.time() - 600, site_retries=1,
                                    retry_stop=(STOP, "site_error"), restart_retry=True, retry_at=time.time() - 1)
    run(a._retry_due())
    assert sum(r.fresh_retry == "desk" for r in rs) == 1, [(r.fresh_retry, r.retry_at) for r in rs]
    assert other.fresh_retry == "desk"
    assert all(r.reason.endswith("one job at a time at this site.") for r in rs if not r.fresh_retry)


def test_the_last_card_after_a_restart_never_says_fewer_tries_than_were_made(srv, job_apply_home):
    """The third review of B3 (4): a job whose count had started over came back from a restart with every try made
    ("tries" 1, "all" 6) and its last card said "refused 1 try". Where the counts differ, no number."""
    r = _stopped(site_retries=1, auto_tries=6, refused_at=time.time() - 60)
    assert pipeline._refused_says(r).startswith("Example Fab's site has refused the desk since "), \
        pipeline._refused_says(r)
    job = srv.add_job(url="https://careers.example.com/fab/1", title="Technician", company="Example Fab")["job"]
    now = time.time()
    pipeline.queue_path().write_text(json.dumps({"paused": False, "since": now, "jobs": [
        {"id": job["id"], "state": "waiting",
         "site_retry": {"tries": 1, "all": pipeline.SITE_TRIES_MOST, "since": now - 60, "code": "site_error"}}]}),
        encoding="utf-8")
    b = Applier(srv, keep_queue=True)
    b._restore_queue()
    got = b.runs[job["id"]]
    assert got.site_gave_up and got.reason.startswith("Example Fab's site has refused the desk since "), got.reason
    assert "refused 1 try" not in got.reason

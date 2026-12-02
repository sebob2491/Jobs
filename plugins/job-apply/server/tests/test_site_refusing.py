"""B3: a site that keeps refusing is said plainly. The desk's own tries after a site's passing error are three (after
RETRY_AFTER, RETRY_LATER after that, and as the desk next starts); then the card says the site has refused them, with
the posting to open in the person's own browser."""
import json
import time

import pytest
from conftest import browser_available, fixture_url, run

import job_apply.pipeline as pipeline
from job_apply.pipeline import Applier, Run
from test_pipeline import _TRYING, until

STOP = "Workday said “Something went wrong” again after I reloaded the page."


def _stopped(**more) -> Run:
    return Run(7, "Field Service Engineer", more.pop("company", "Example Fab"), status="needs_you", need="stuck",
               code=more.pop("code", "site_error"), reason=STOP, **more)


def test_the_desks_own_tries_come_after_20_minutes_2_hours_and_the_next_start():
    applier = Applier(None)
    r = _stopped(refused_at=time.time() - 5)
    since = pipeline._clock(r.refused_at)
    said = []
    for tries in range(4):
        r.site_retries, r.reason, r.retry_at, r.retry_on_start = tries, STOP, 0.0, False
        before = time.time()
        applier._retry_later(r, "apply")
        said.append(r.reason)
        assert r.retry_stop == (STOP, "site_error")
        if tries == 0:
            assert before + pipeline.RETRY_AFTER - 1 < r.retry_at < time.time() + pipeline.RETRY_AFTER + 1
        elif tries == 1:
            assert before + pipeline.RETRY_LATER - 1 < r.retry_at < time.time() + pipeline.RETRY_LATER + 1
        elif tries == 2:
            assert r.retry_on_start and not r.retry_at and not r.site_gave_up
        else:
            assert r.site_gave_up and not r.retry_at and not r.retry_on_start
    assert said[0].startswith("Example Fab's site had an error. Nothing to do: the desk tries again by itself at ")
    assert said[0].endswith(".") and "error again" not in said[0]
    assert said[1].startswith("Example Fab's site had an error again. Nothing to do: the desk tries again by itself "
                              "at ")
    assert said[2] == ("Example Fab's site had an error again. Nothing to do: the desk tries again by itself the next "
                       "time it starts.")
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
            await until(lambda: r.retry_at and r.job_id not in first._slots, about=lambda: (r.status, r.reason, r.log))
            await until(lambda: r.site_retries == 1 and r.retry_at and r.job_id not in first._slots,
                        about=lambda: (r.status, r.reason, r.log))
            await until(lambda: r.site_retries == 2 and r.retry_on_start and r.job_id not in first._slots,
                        about=lambda: (r.status, r.reason, r.log))
            return r.reason, r.public()
        finally:
            await first.stop()

    said, shown = run(before_restart())
    assert said == ("Example Fab's site had an error again. Nothing to do: the desk tries again by itself the next "
                    "time it starts."), said
    assert shown["retry_on_start"] and not shown["retry_at"] and not shown["site_gave_up"]
    kept = json.loads(pipeline.queue_path().read_text(encoding="utf-8"))["jobs"]
    assert kept[0]["site_retry"]["tries"] == 2 and kept[0]["site_retry"]["code"] == "site_went_wrong", kept

    second = Applier(srv, keep_queue=True)
    second._queue_owner = True
    second._restore_queue()
    r = second.runs[job["id"]]
    assert r.retry_at and r.retry_held and r.site_retries == 2 and not second.paused, (r.reason, second.paused)
    assert r.reason.startswith("Example Fab's site had an error before the desk restarted. Nothing to do: the desk "
                               "tries again by itself at "), r.reason

    async def after_restart():
        second.start()
        try:
            await until(lambda: r.site_retries == 3 and r.status not in ("queued", "running")
                        and r.job_id not in second._slots, about=lambda: (r.status, r.reason, r.log))
            return r.public()
        finally:
            await second.stop()

    shown = run(after_restart())
    assert _TRYING in r.log and r.retry_held
    if fail == 4:
        assert shown["site_gave_up"] and not shown["retry_at"] and not shown["retry_on_start"], r.log
        assert r.reason.startswith("Example Fab's site has refused 3 tries since "), r.reason
        assert r.reason.endswith("It may be turning away the desk's browser. Apply on their site in your own browser, "
                                 "or skip this job."), r.reason
    else:
        assert r.seen_form and "went-wrong" not in r.url and not r.site_gave_up, (r.status, r.reason, r.log)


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
                     "site_retry": {"tries": 1, "since": 1700000000.0, "code": "site_error"}}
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


def test_a_try_never_goes_where_the_desk_may_email_or_send_again():
    """The existing rules stand: a step that may email the person, a Submit pressed, the person's hands on the job and a
    rate limit are never tried again by itself, however many tries are left."""
    a = Applier(None)
    for more in ({"email_step": True}, {"pressed_before": True}, {"submit_pressed": True}, {"hands_on": True},
                 {"no_retry": True}, {"code": "site_blocks"}):
        r = _stopped(**more)
        a._retry_later(r, "apply")
        assert not r.retry_at and not r.retry_on_start and not r.site_gave_up and r.reason == STOP, more

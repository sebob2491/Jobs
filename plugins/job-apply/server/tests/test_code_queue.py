"""A job waiting for an emailed code holds only what it must: never another employer's jobs (the owner's first
priority: 51 waited behind one), but where their codes come from one address, and then for a late code's sake alone."""
from __future__ import annotations

import time

import pytest
from test_pipeline import _SIGN_IN, _serve_slowly, fixture_url, run, until

from job_apply import pipeline
from job_apply.pipeline import Applier


def _desk(monkeypatch, senders, on_pause):
    """A desk that reads an inbox of our own: `inbox` holds (Found, subject); each job's sender is `senders(run)`."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "MAIL_POLL_SECONDS", 0)
    monkeypatch.setattr(pipeline, "HANDS_ON_IDLE", 600)
    monkeypatch.setenv("JOB_APPLY_SECRET_EMAIL_PASSWORD", "an-app-password")
    monkeypatch.setattr(pipeline.mailbox, "imap_host", lambda address: "imap.example.com")
    monkeypatch.setattr(pipeline, "_another_employers_mail", lambda *a, **k: None)
    inbox, paused, typed = [], {}, []
    real_pause, real_enter = Applier._pause, Applier._enter_code

    def pause(self, r, need, reason, questions=None, seen=None, *, code):
        if need == "email_code" and r.job_id not in paused:
            paused[r.job_id] = time.time()
            on_pause(r, inbox)
        return real_pause(self, r, need, reason, questions, seen, code=code)

    def search(address, password, since, allowed, want, allowed_link, before=None, look_back=120, others=None, **more):
        now = time.time()
        got = [m for m, subject in inbox
               if since - look_back <= m.received <= now and (before is None or m.received < before)
               and m.sender in allowed and not (others is not None and others(m.sender, subject))]
        return max(got, key=lambda m: m.received) if got else None

    async def enter(self, r, found):
        typed.append((r.job_id, found.value))
        return await real_enter(self, r, found)

    monkeypatch.setattr(Applier, "_pause", pause)
    monkeypatch.setattr(pipeline.mailbox, "search", search)
    monkeypatch.setattr(Applier, "_enter_code", enter)
    monkeypatch.setattr(Applier, "_mail_senders", lambda self, r: {senders(r)})
    return inbox, paused, typed


def _jobs(srv, *companies):
    return [srv.add_job(url=fixture_url("site/verify-email.html") + f"?code&job={n}", title="FSE",
                        company=company)["job"]["id"] for n, company in enumerate(companies)]


def _go(applier, jobs, done, about):
    async def go():
        applier.start()
        try:
            for job_id in jobs:
                applier.enqueue(job_id)
            await until(done, timeout=40, about=about)
        finally:
            await applier.stop()
    run(go())


def _found(value, sender, after=0.0):
    return pipeline.mailbox.Found("code", value, sender, time.time() + after)


def test_a_code_that_never_comes_holds_no_other_employers_job_even_where_the_desk_waits_for_you(srv, monkeypatch):
    def on_pause(r, inbox):
        if r.company == "Example Litho":
            inbox.append((_found("222222", "litho.example", 0.5), "Your code"))

    inbox, paused, typed = _desk(monkeypatch, lambda r: "fab.example" if r.company == "Example Fab"
                                 else "litho.example", on_pause)
    fab, litho = _jobs(srv, "Example Fab", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, False
    _go(applier, [fab, litho], lambda: typed, lambda: (typed, paused))
    assert typed == [(litho, "222222")]
    first = applier.runs[fab]
    assert first.status == "needs_you" and first.need == "email_code" and not first.blocking


@pytest.mark.parametrize("dont_wait", [False, True])
def test_a_late_code_from_a_shared_address_never_goes_into_the_next_employers_job(srv, monkeypatch, dont_wait):
    """The next one takes only mail that names its employer: the first's, come after the next began and naming nobody,
    is never put in."""

    def on_pause(r, inbox):
        if r.company == "Example Litho":
            inbox.append((_found("222222", "shared.example", 1.5), "Example Litho: Confirm Your Identity"))
            inbox.append((_found("111111", "shared.example"), "Confirm Your Identity"))  # (the first's, late)

    inbox, paused, typed = _desk(monkeypatch, lambda r: "shared.example", on_pause)
    fab, litho = _jobs(srv, "Example Fab", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, dont_wait
    _go(applier, [fab, litho], lambda: typed, lambda: (typed, paused))
    assert typed == [(litho, "222222")]


def test_a_code_sending_step_waits_for_another_employers_code_from_the_same_address_until_it_is_late(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "CODE_LATE", 5.0)
    inbox, paused, typed = _desk(monkeypatch, lambda r: "shared.example", lambda r, inbox: None)
    url = "https://careers.other-litho.example/apply/2"
    (fab,) = _jobs(srv, "Example Fab")
    litho = srv.add_job(url=url, title="Litho Technician", company="Other Litho")["job"]["id"]
    signed = {}
    real_pause = Applier._pause

    def pause(self, r, need, reason, questions=None, seen=None, *, code):
        signed.setdefault((r.job_id, need), time.time())
        return real_pause(self, r, need, reason, questions, seen, code=code)

    monkeypatch.setattr(Applier, "_pause", pause)
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, False

    async def go():
        await _serve_slowly(srv, {url: _SIGN_IN.format("Other Litho")}, [], 0.2, {})
        applier.start()
        try:
            applier.enqueue(fab)
            applier.enqueue(litho)
            await until(lambda: (litho, "sign_in") in signed, timeout=40, about=lambda: signed)
        finally:
            await applier.stop()

    run(go())
    assert signed[litho, "sign_in"] - signed[fab, "email_code"] >= 5.0, signed


def test_a_code_sent_by_text_holds_the_queue_where_the_desk_is_to_wait_for_you(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "_texted", lambda data: True)
    inbox, paused, typed = _desk(monkeypatch, lambda r: r.company, lambda r, inbox: None)
    fab, litho = _jobs(srv, "Example Fab", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, False
    _go(applier, [fab, litho], lambda: fab in applier.runs and applier.runs[fab].mail_texted, lambda: paused)
    assert applier.runs[fab].blocking and not applier.runs[fab].left and applier.runs[litho].status == "queued"

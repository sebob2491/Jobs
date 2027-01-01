"""One job at a time is in a step that may email the person, and of two left waiting for a code each reads its own."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
import yaml

from test_pipeline import run

from job_apply import mailbox, pipeline
from job_apply.pipeline import Applier, Run

WORKDAY = "https://{0}.wd1.myworkdayjobs.com/External/job/Chandler/Technician_1"
ORACLE = "https://e{0}.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/A/job/1"
UKG = "https://recruiting.ultipro.com/{0}/JobBoard/1/OpportunityDetail"


def tab(url):
    """A job's tab, on a page with an emailed code's box unless its address says it waits on a link."""
    async def nothing(*a, **k):
        pass

    return SimpleNamespace(url=url, is_closed=lambda: False, reload=nothing, goto=nothing, bring_to_front=nothing)


@pytest.fixture
def desk(srv, monkeypatch):
    """An applier whose inbox is the list `mail`, read by the inbox's own checks, and `used`: what went in where."""
    monkeypatch.setattr(pipeline, "MAIL_POLL_SECONDS", 0)
    monkeypatch.setenv("JOB_APPLY_SECRET_EMAIL_PASSWORD", "an-app-password")
    monkeypatch.setattr(pipeline.mailbox, "imap_host", lambda address: "imap.example.com")
    applier = Applier(srv)
    d = SimpleNamespace(applier=applier, srv=srv, mail=[], used=[], reading=lambda: None)

    def search(address, password, since, allowed, want, allowed_link, before=None, look_back=120, others=None):
        d.reading()
        return mailbox.pick(d.mail, since, allowed, want, allowed_link, before, look_back, others=others)

    async def enter(self, r, found):
        d.used.append((r.company, found.value))
        return True

    async def visit(url):
        d.used.append(("a link", url))

    async def peek(page, max_chars=4000):
        code = [{"kind": "text", "label": "Verification code", "id": "c", "value": ""}]
        return {"url": page.url, "fields": [] if "#link" in page.url else code}, ""

    monkeypatch.setattr(pipeline.mailbox, "search", search)
    monkeypatch.setattr(Applier, "_enter_code", enter)
    monkeypatch.setattr(srv.browser, "visit", visit)
    monkeypatch.setattr(srv.browser, "peek", peek)

    def job(url, company, status="running", **more):
        address = url.format(company.split()[0].lower() if company else "x")
        job_id = srv.add_job(url=address, title="Technician", company=company)["job"]["id"]
        r = applier.runs[job_id] = Run(job_id, "Technician", company, status=status, url=address, page=tab(address),
                                       **more)
        if status == "running":
            applier._slots[job_id] = SimpleNamespace()  # (under way)
        return r

    d.job = job
    return d


async def _gone(task, turns=25):
    """Has it gone on, with nothing to wait for? A job that waits sleeps a real while first, so it hasn't by then."""
    for _ in range(turns):
        await asyncio.sleep(0)
    return task.done()


async def _take(applier, r, **how):
    return asyncio.ensure_future(applier._take_inbox(r, **how))


def _waits(applier, r, need="email_code", **more):
    """The job's pass stopped for its emailed code: it holds the queue for the person, and the inbox no longer."""
    applier._slots.pop(r.job_id, None)
    r.status, r.need, r.inbox, r.blocking, r.paused_at = "needs_you", need, False, True, time.time()
    for k, v in more.items():
        setattr(r, k, v)


def _message(sender, text="", links=(), at=None, subject="Verify your email"):
    return mailbox.Mail(f"Careers <no-reply@{sender}>", at or time.time(), subject, [text], list(links))


def _own_senders(home, **employers):
    (home / "companies.yaml").write_text(yaml.safe_dump({"lists": [], "companies": [
        {"name": name.replace("_", " "), "mail_domains": [domain]} for name, domain in employers.items()]}),
        encoding="utf-8")


def test_a_job_that_took_the_inbox_as_its_pass_began_holds_it_before_it_is_said_to_run(desk):
    """A pass takes the inbox while its job is still "queued", and looks at a few things before it's "running": another
    job that began in between took the inbox too, and both were in their sign-ins at once."""
    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(WORKDAY, "Beta Litho")
        a.status = b.status = "queued"
        assert await _gone(await _take(desk.applier, a, step=False))
        held = await _take(desk.applier, b, step=False)
        assert not await _gone(held) and not b.inbox
        a.inbox = False  # (into its application)
        for _ in range(200):
            if held.done():
                break
            await asyncio.sleep(0.02)
        assert held.done() and b.inbox

    run(go())


def test_two_waiting_jobs_split_the_mail_of_a_sender_under_the_others(desk, job_apply_home):
    """Two jobs left waiting on their codes, one's employer mailing from maker-group.example and the other's from
    hr.maker-group.example (a message from there is allowed for both): what came after the later one's pause is its
    own, as with one sender. The earlier one read it: their senders were compared only for being the same."""
    _own_senders(job_apply_home, Epsilon_Fab="maker-group.example", Zeta_Etch="hr.maker-group.example")
    now = time.time()

    async def go():
        early, late = desk.job(ORACLE, "Epsilon Fab"), desk.job(UKG, "Zeta Etch")
        for r, at in ((early, now - 60), (late, now - 20)):
            _waits(desk.applier, r, blocking=False, left=True)
            r.paused_at = at
        desk.mail.append(_message("hr.maker-group.example", "Your verification code is 333333.", at=now - 10))
        await desk.applier._check_mail(early)
        await desk.applier._check_mail(late)

    run(go())
    assert desk.used == [("Zeta Etch", "333333")], (desk.used, [r.mail_last for r in desk.applier.runs.values()])

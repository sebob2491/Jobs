"""The inbox's turn is by whose mail it is: of the jobs filled at once, one at a time is in a step that may email the
person only among those one message could be meant for. Two jobs whose senders are all known and have nothing in common
sign in side by side, each reading its own mail alone; anything in doubt takes turns, as every job did before.

No test here rests on how fast the machine is: a job that may go on does so without waiting once (_gone), and one that
may not is still waiting however long it is given."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
import yaml

from test_pipeline import _email_codes, _form, _serve_slowly, run, state, until

from job_apply import mailbox, pipeline
from job_apply.pipeline import Applier, Run

WORKDAY = "https://{0}.wd1.myworkdayjobs.com/External/job/Chandler/Technician_1"
ICIMS = "https://careers-{0}.icims.com/jobs/2003/technician/job"
ORACLE = "https://e{0}.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/A/job/1"
UKG = "https://recruiting.ultipro.com/{0}/JobBoard/1/OpportunityDetail"
GREENHOUSE = "https://job-boards.greenhouse.io/{0}/jobs/1"
LEVER = "https://jobs.lever.co/{0}/1"
OWN_SITE = "https://careers.{0}.example/job/1"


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


def _end(*tasks):
    for t in tasks:
        t.cancel()


def _waits(applier, r, need="email_code", **more):
    """The job's pass stopped for its emailed code: it holds the queue for the person, and the inbox no longer."""
    applier._slots.pop(r.job_id, None)
    r.status, r.need, r.inbox, r.blocking, r.paused_at = "needs_you", need, False, True, time.time()
    for k, v in more.items():
        setattr(r, k, v)


def _message(sender, text="", links=(), at=None, subject="Verify your email"):
    return mailbox.Mail(f"Careers <no-reply@{sender}>", at or time.time(), subject, [text], list(links))


# ------------------------------------------------------------------------------ two jobs no one message could be for
@pytest.mark.parametrize("kind", ["code", "link", "reset"])
def test_two_jobs_on_two_systems_sign_in_side_by_side_each_with_its_own_mail(desk, kind):
    """A Workday job and an iCIMS job in their sign-ins together: neither waits for the other, and with both their
    mails in the inbox each uses its own (the other's came last, for both orders of asking)."""
    async def go():
        a = desk.job(WORKDAY + ("" if kind == "code" else "#link"), "Alpha Fab")
        b = desk.job(ICIMS + ("" if kind == "code" else "#link"), "Beta Litho")
        first, second = await _take(desk.applier, a), await _take(desk.applier, b)
        went = await _gone(first), await _gone(second)
        _end(first, second)
        assert went == (True, True) and a.inbox and b.inbox, (went, b.log)
        for r, host in ((a, "https://alpha.wd1.myworkdayjobs.com"), (b, "https://careers-beta.icims.com")):
            word = "reset-password" if kind == "reset" else "verify"
            code = "" if kind != "code" else f"Your verification code is {111111 if r is a else 222222}."
            desk.mail.append(_message("otp.workday.com" if r is a else "icims.com", code,
                                      [] if kind == "code" else [f"{host}/{word}/1"]))

            async def goto(url, company=r.company, **how):
                desk.used.append((company, url))

            r.page.goto = goto
            _waits(desk.applier, r, resetting=kind == "reset", reset_at=time.time() - 1 if kind == "reset" else 0)
        for r in (b, a):
            await desk.applier._check_mail(r)
        for r in (a, b):  # (and looked for again, it's no one else's)
            await desk.applier._check_mail(r)
        return a, b

    a, b = run(go())
    if kind == "code":
        assert desk.used == [("Beta Litho", "222222"), ("Alpha Fab", "111111")], (desk.used, a.mail_last, b.mail_last)
    else:
        assert [url.split("/")[2] for _, url in desk.used] == \
            ["careers-beta.icims.com", "alpha.wd1.myworkdayjobs.com"], (desk.used, a.mail_last, b.mail_last)
        if kind == "reset":
            assert [who for who, _ in desk.used] == ["Beta Litho", "Alpha Fab"], desk.used


def test_each_of_two_jobs_waiting_together_never_takes_the_others_code(desk):
    """Only the iCIMS job's code has come: the Workday job waiting beside it finds nothing, before and after."""
    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(ICIMS, "Beta Litho")
        for r in (a, b):
            r.inbox, r.inbox_since = True, time.time()
            _waits(desk.applier, r)
        desk.mail.append(_message("icims.com", "Your verification code is 222222."))
        await desk.applier._check_mail(a)
        before = list(desk.used)
        await desk.applier._check_mail(b)
        await desk.applier._check_mail(a)
        return before

    assert run(go()) == [] and desk.used == [("Beta Litho", "222222")], desk.used


# ------------------------------------------------------------------------------------- anything in doubt takes turns
def _own_senders(home, **employers):
    (home / "companies.yaml").write_text(yaml.safe_dump({"lists": [], "companies": [
        {"name": name.replace("_", " "), "mail_domains": [domain]} for name, domain in employers.items()]}),
        encoding="utf-8")


@pytest.mark.parametrize("one, two", [
    ((WORKDAY, "Alpha Fab"), (WORKDAY, "Beta Litho")),  # one system mails for both
    ((ORACLE, "Alpha Fab"), ("https://beta.taleo.net/careersection/1", "Beta Litho")),  # two, and oracle.com for both
    ((WORKDAY, "Alpha Fab"), (ICIMS, "Alpha Fab Services")),  # maybe one employer, with a domain of its own
    ((WORKDAY, "Epsilon Fab"), (ICIMS, "Zeta Etch")),  # an employer's own sender in both, one under the other
    ((WORKDAY, "Alpha Fab"), (OWN_SITE, "Beta Litho")),  # an employer's own site: which system runs it isn't known
    ((WORKDAY, "Alpha Fab"), ("https://jobs.jobvite.com/beta/job/1", "Beta Litho")),  # a system whose mail isn't
    ((WORKDAY, "Alpha Fab"), (ICIMS, "Theta Labs")),  # one mailed through a service anyone may use
    ((WORKDAY, "Alpha Fab"), (ICIMS, "")),  # whose job it is isn't known
    ((GREENHOUSE, "Infor"), (WORKDAY, "Beta Litho")),  # a job system's own maker: its own mail is that system's too
], ids=["one system", "two that share a sender", "maybe one employer", "an employer's sender in both",
        "an unknown system", "a system with no known mail", "a mail service", "no employer", "a system's maker"])
def test_jobs_one_message_could_be_for_take_turns(desk, job_apply_home, one, two):
    """Whichever came first holds the other, until it's into its application."""
    _own_senders(job_apply_home, Epsilon_Fab="hr.maker-group.example", Zeta_Etch="maker-group.example",
                 Theta_Labs="sendgrid.net")

    async def go():
        for first, then in ((one, two), (two, one)):
            a, b = desk.job(*first), desk.job(*then)
            took, held = await _take(desk.applier, a), None
            assert await _gone(took), a.log
            held = await _take(desk.applier, b)
            assert not await _gone(held) and not b.inbox and any(s.startswith("waiting: ") for s in b.log), b.log
            a.inbox = False  # into its application
            await held
            assert b.inbox
            for r in (a, b):
                r.inbox = False
                desk.applier._slots.pop(r.job_id)

    run(go())


def test_a_job_that_took_the_inbox_as_its_pass_began_holds_it_before_it_is_said_to_run(desk):
    """A pass takes the inbox while its job is still "queued", and looks at a few things before it's "running": another
    job on its system that began in between took the inbox too, and both were in their sign-ins at once. And one still
    "queued" that waits for the inbox has its place among those that wait."""
    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(OWN_SITE, "Beta Litho")
        a.status = b.status = "queued"
        assert await _gone(await _take(desk.applier, a, step=False))
        held = await _take(desk.applier, b, step=False)
        assert not await _gone(held) and not b.inbox
        behind = await _take(desk.applier, desk.job(ICIMS, "Gamma Labs"))
        assert not await _gone(behind)
        _end(held, behind)

    run(go())


def test_a_job_waiting_for_the_persons_code_holds_only_those_it_could_share_a_message_with(desk):
    """A Workday job holds the queue for its emailed code, which the person may be a long while in giving: an iCIMS job
    under way signs in meanwhile; another Workday job, and one whose system isn't known, wait for it."""
    async def go():
        waiting = desk.job(WORKDAY, "Alpha Fab")
        _waits(desk.applier, waiting)
        jobs = [desk.job(WORKDAY, "Beta Litho"), desk.job(OWN_SITE, "Gamma Labs"), desk.job(ICIMS, "Delta Etch")]
        takes = [await _take(desk.applier, r) for r in jobs]
        went = [await _gone(t) for t in takes]
        names = [r.reason for r in jobs]
        jobs[2].inbox = False
        waiting.blocking = False  # (the code is in)
        await asyncio.wait(takes[:2], return_when=asyncio.FIRST_COMPLETED)
        _end(*takes)
        return went, names, [r.inbox for r in jobs]

    went, names, after = run(go())
    assert went == [False, False, True], went
    assert "Alpha Fab is signing in or waiting on an email" in names[0] and "Alpha Fab" in names[1], names
    assert sum(after) == 1, after  # (the two that waited still take turns)


# ------------------------------------------------------------------------------------- the inbox read meanwhile
@pytest.mark.parametrize("url, used", [(ICIMS, True), (WORKDAY, False), (OWN_SITE, False)],
                         ids=["others' mail", "the same senders", "not known whose"])
@pytest.mark.parametrize("when", ["before the look", "during the look", "begun and over during the look"])
def test_a_waiting_jobs_mail_is_read_beside_a_sign_in_only_where_that_could_bring_none_of_it(desk, when, url, used):
    """A look in the inbox for a Workday job's code while another job is in its sign-in, or takes its turn as the inbox
    is read: used beside an iCIMS job's, as its mail is never this one's; not beside one whose code it could be."""
    async def go():
        waiting, other = desk.job(WORKDAY, "Alpha Fab"), desk.job(url, "Beta Litho")
        _waits(desk.applier, waiting, blocking=False, left=True)
        desk.mail.append(_message("otp.workday.com", "Your verification code is 111111."))

        def takes():
            other.inbox = True
            desk.applier._inbox_gen += 1
            other.inbox_turn = desk.applier._inbox_gen
            desk.applier._inbox_takes.append((time.time(), other.job_id))
            if when.startswith("begun and over"):
                other.inbox = False

        if when == "before the look":
            takes()
        else:
            desk.reading = takes
        await desk.applier._check_mail(waiting)
        return waiting

    waiting = run(go())
    assert desk.used == ([("Alpha Fab", "111111")] if used else []), (desk.used, waiting.mail_last)


def test_a_look_in_which_the_same_job_took_the_inbox_twice_isnt_used(desk):
    """Not every taking since the look began can be told whose it was: what it found isn't used, whoever's it is."""
    async def go():
        waiting, other = desk.job(WORKDAY, "Alpha Fab"), desk.job(ICIMS, "Beta Litho")
        _waits(desk.applier, waiting, blocking=False, left=True)
        desk.mail.append(_message("otp.workday.com", "Your verification code is 111111."))

        def takes():
            desk.applier._inbox_gen += 2
            other.inbox_turn = desk.applier._inbox_gen

        desk.reading = takes
        await desk.applier._check_mail(waiting)
        return waiting.mail_last

    assert run(go()).startswith("not used") and desk.used == []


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


def test_two_jobs_requests_of_claude_name_their_own_senders_alone(desk, job_apply_home, monkeypatch):
    """Through Claude's Gmail: each of two jobs waiting together asks for its own senders' mail, by its own query, and
    the other's message, handed back for it by mistake, isn't used."""
    monkeypatch.delenv("JOB_APPLY_SECRET_EMAIL_PASSWORD")
    _email_codes(job_apply_home)

    async def hand(r, message):
        given = asyncio.ensure_future(desk.applier.hand_mail(r.job_id, [message]))
        while (ask := desk.applier.mail_asks[r.job_id]).mails is None and not given.done():
            await asyncio.sleep(0.01)
        assert ask.mails, given
        await desk.applier._check_mail(r)
        return await given

    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(ICIMS, "Beta Litho")
        desk.applier.claude_seen()
        for r in (a, b):
            _waits(desk.applier, r)
            await desk.applier._check_mail(r)
        queries = {k.company: desk.applier.mail_asks[k.job_id].query() for k in (a, b)}
        theirs = {"sender": "Careers <no-reply@icims.com>", "date": time.time(), "subject": "Verify your email",
                  "plaintext_body": "Your verification code is 222222."}
        return queries, await hand(a, theirs), list(desk.used), await hand(b, theirs)

    queries, mistaken, before, given = run(go())
    assert "icims" not in queries["Alpha Fab"] and "workday" not in queries["Beta Litho"], queries
    assert not mistaken[0] and before == [], (mistaken, before)
    assert given[0] and desk.used == [("Beta Litho", "222222")], (given, desk.used)


# ------------------------------------------------------------------------------- a job whose way leads somewhere else
def test_a_job_whose_tab_moves_to_anothers_system_waits_for_it_holding_nothing(desk):
    """An iCIMS job beside a Workday job in its sign-in: its way on led to a Workday page, so it gives its turn up and
    waits; a third iCIMS job may go meanwhile, and it goes on once the Workday job is into its application."""
    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(ICIMS, "Beta Litho")
        for r in (a, b):
            took = await _take(desk.applier, r, step=False)
            assert await _gone(took), r.log
        b.url = b.page.url = WORKDAY.format("beta")
        on = await _take(desk.applier, a)  # (it holds its turn already: it never waits for one that came to it since)
        assert await _gone(on), a.log
        held = await _take(desk.applier, b)
        assert not await _gone(held) and not b.inbox, b.log
        third = desk.job(LEVER, "Gamma Labs")
        beside = await _take(desk.applier, third)
        assert await _gone(beside), third.log
        again = await _take(desk.applier, a)  # (the one it waits for never waits for it)
        assert await _gone(again)
        a.inbox = False
        await held
        assert b.inbox and {"icims.com", "workday.com"} <= b.inbox_from, b.inbox_from

    run(go())


def test_a_step_on_another_system_that_says_nothing_of_email_waits_its_turn_there_too(srv, monkeypatch):
    """Through the browser: an iCIMS posting whose Apply leads to a Workday page beside a Workday job in its sign-in.
    That page isn't one the desk knows to email (as Workday's sign-in drawn without its buttons isn't): nothing is
    pressed on it until the other job is into its application."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    posting, start = ICIMS.format("beta"), "https://beta.wd1.myworkdayjobs.com/External/job/Technician_1/apply"
    pages = {posting: f'<html><body><h1>Technician</h1><p>Keep the tools up.</p><a href="{start}">Apply</a></body>',
             start: f'<html><body><h1>Start Your Application</h1><a href="{start}/form">Apply Manually</a></body>',
             f"{start}/form": _form("Beta Litho", "Do you hold an active TS/SCI clearance?")}
    asked: list = []

    class Pages(dict):
        def get(self, key, default=None):
            asked.append(key)
            return super().get(key, default)

    holder_id = srv.add_job(url=WORKDAY.format("alpha"), title="Technician", company="Alpha Fab")["job"]["id"]
    job_id = srv.add_job(url=posting, title="Technician", company="Beta Litho")["job"]["id"]
    applier = Applier(srv)
    applier.jobs_at_once = 2

    async def go():
        await _serve_slowly(srv, Pages(pages), [], 0)
        holder = applier.runs[holder_id] = Run(holder_id, "Technician", "Alpha Fab", status="running", inbox=True,
                                               url=WORKDAY.format("alpha"))
        busy = applier._slots[holder_id] = asyncio.ensure_future(asyncio.sleep(3600))
        applier.start()
        try:
            r = applier.enqueue(job_id)
            await until(lambda: any(line.startswith("waiting: ") for line in r.log), about=state(r))
            held = r.page.url if r.page else "", r.inbox, f"{start}/form" in asked
            holder.inbox = False  # into its application
            await until(lambda: r.status == "needs_you", about=state(r))
            return r, held
        finally:
            busy.cancel()
            await applier.stop()

    r, held = run(go())
    assert held == (start, False, False), (held, r.log)
    assert r.need == "questions" and f"{start}/form" in asked, (r.need, r.reason, r.log)


def test_a_job_that_held_the_inbox_for_anyone_keeps_its_turn_as_it_comes_to_a_known_system(desk):
    """A job begun on an employer's own site holds every other. Its way on leads to Workday: its turn stands, and it
    never goes behind a job that came for the inbox after it, in the middle of its sign-in."""
    async def go():
        a, b = desk.job(OWN_SITE, "Alpha Fab"), desk.job(WORKDAY, "Beta Litho")
        assert await _gone(await _take(desk.applier, a))
        behind = await _take(desk.applier, b)
        assert not await _gone(behind)
        a.url = a.page.url = WORKDAY.format("alpha")
        on = await _take(desk.applier, a)
        assert await _gone(on) and a.inbox and not b.inbox, a.log
        a.inbox = False
        await behind

    run(go())


def test_two_jobs_that_both_move_to_addresses_not_known_never_wait_for_each_other(desk):
    """Both hold the inbox side by side, and both tabs go on to a site of the employer's own: one goes, then the
    other. Each holding its turn while it waited for the other's, neither would ever go."""
    async def go():
        a, b = desk.job(WORKDAY, "Alpha Fab"), desk.job(ICIMS, "Beta Litho")
        for r in (a, b):
            assert await _gone(await _take(desk.applier, r)), r.log
        for r in (a, b):
            r.url = r.page.url = OWN_SITE.format(r.company.split()[0].lower())
        takes = {r.job_id: await _take(desk.applier, r) for r in (a, b)}
        done, _ = await asyncio.wait(takes.values(), timeout=20, return_when=asyncio.FIRST_COMPLETED)
        assert len(done) == 1 and a.inbox != b.inbox, (a.log, b.log)
        first, other = (a, b) if a.inbox else (b, a)
        first.inbox = False
        await takes[other.job_id]
        assert other.inbox

    run(go())


def test_a_job_that_shares_with_many_isnt_passed_by_for_ever(desk):
    """One whose system isn't known waits for every sign-in under way. One that comes to its own after it, and would
    share its turn, waits behind it: with a queue of mixed systems there'd always be another sign-in going. But never
    behind one that waits on the person."""
    async def go():
        a, unknown, late = (desk.job(WORKDAY, "Alpha Fab"), desk.job(OWN_SITE, "Beta Litho"),
                            desk.job(ICIMS, "Gamma Labs"))
        assert await _gone(await _take(desk.applier, a))
        waits = await _take(desk.applier, unknown)
        assert not await _gone(waits)
        behind = await _take(desk.applier, late)
        assert not await _gone(behind), late.log
        a.inbox = False
        await waits
        assert unknown.inbox and not await _gone(behind) and not late.inbox
        unknown.inbox = False
        await behind
        late.inbox = False
        # (the same, with the first waiting for the person)
        _waits(desk.applier, a)
        waits = await _take(desk.applier, unknown)
        assert not await _gone(waits)
        beside = await _take(desk.applier, late)
        assert await _gone(beside), late.log
        _end(waits)

    run(go())


def test_a_new_pass_holds_the_inbox_for_its_own_addresses_alone(desk, monkeypatch):
    """What a job held the inbox for in an earlier pass (the person carried it on, or it went again after a restart)
    isn't held in the next; and none of it is ever in the page's state."""
    seen = []

    async def drive(self, r):
        seen.append((r.inbox, r.inbox_from))
        r.status = "ready"

    async def nothing(self, r):
        pass

    monkeypatch.setattr(Applier, "_drive", drive)
    monkeypatch.setattr(Applier, "_save_stop", nothing)

    async def go():
        r = desk.job(WORKDAY, "Alpha Fab")
        r.inbox_from = frozenset({"icims.com", "*"})
        await desk.applier._run_task("apply", r)
        return r

    r = run(go())
    assert seen and seen[0][0] and "workday.com" in seen[0][1] and not {"icims.com", "*"} & seen[0][1], seen
    assert not {"inbox_from", "inbox_turn", "scope_mail"} & set(r.public()), r.public().keys()

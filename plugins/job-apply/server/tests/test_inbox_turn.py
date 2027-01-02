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
    getattr(pipeline, "_CODES_REFUSED", {}).clear()
    d = SimpleNamespace(applier=applier, srv=srv, mail=[], used=[], typed=[], reading=lambda: None)

    def search(address, password, since, allowed, want, allowed_link, before=None, look_back=120, others=None,
               **more):
        d.reading()
        return mailbox.pick(d.mail, since, allowed, want, allowed_link, before, look_back, others=others, **more)

    async def enter(self, r, found):
        d.used.append((r.company, found.value))
        d.typed.append((r.job_id, found.value))
        return True

    async def visit(url):
        d.used.append(("a link", url))

    async def peek(page, max_chars=4000):
        if getattr(page, "shown", None):
            return page.shown, page.words
        code = [{"kind": "text", "label": "Verification code", "id": "c", "value": ""}]
        return {"url": page.url, "fields": [] if "#link" in page.url else code,
                "errors": getattr(page, "errors", [])}, ""

    monkeypatch.setattr(pipeline.mailbox, "search", search)
    monkeypatch.setattr(Applier, "_enter_code", enter)
    monkeypatch.setattr(srv.browser, "visit", visit)
    monkeypatch.setattr(srv.browser, "peek", peek)
    monkeypatch.setattr(srv.browser, "lost", lambda tab: "")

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


# ------------------------------------- one employer's applications, one code at a time
SAFE = "https://eshop.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/A/job/{0}"
ORACLE_MAIL = "workflow.mail.us6.cloud.oracle.com"


def _mates(desk, *ago, company="Example Market"):
    """Jobs of one employer, all left waiting on their emailed codes, each since so many seconds ago."""
    made = []
    for n, seconds in enumerate(ago):
        r = desk.job(SAFE.format(n + 1), company)
        _waits(desk.applier, r, blocking=False, left=True, code="email_code")
        r.paused_at = time.time() - seconds
        made.append(r)
    return made


def _queued(desk, n, company="Example Market", url=SAFE):
    return desk.job(url.format(n), company, status="queued")


def _code(digits, ago):
    return _message(ORACLE_MAIL, f"Your verification code is {digits}.", at=time.time() - ago)


def _look(desk, *runs):
    async def go():
        for r in runs:
            await desk.applier._check_mail(r)

    run(go())


def _past(r):
    """Its code accepted: the desk carries on with it."""
    r.status, r.need, r.left = "queued", "", False


def test_a_code_that_comes_late_goes_to_the_first_application_waiting(desk):
    """Five applications at one employer, all waiting on codes from one sender (the owner's, 0.4.108): the first one's
    came after the next had paused, and was typed into that one."""
    first, second = _mates(desk, 60, 30)
    desk.mail.append(_code("111111", 5))
    _look(desk, second, first, second)
    assert desk.typed == [(first.job_id, "111111")]
    _past(first)
    desk.mail.append(_code("222222", 1))
    _look(desk, second)
    assert desk.typed == [(first.job_id, "111111"), (second.job_id, "222222")]


def test_two_late_codes_go_in_the_order_they_came(desk):
    first, second = _mates(desk, 60, 30)
    desk.mail += [_code("222222", 2), _code("111111", 8)]
    _look(desk, second, first)
    _past(first)
    _look(desk, second)
    assert desk.typed == [(first.job_id, "111111"), (second.job_id, "222222")]


def test_the_first_ones_newest_code_from_before_the_next_began_is_its_own(desk):
    first, second = _mates(desk, 90, 30)
    desk.mail += [_code("111111", 80), _code("121212", 50), _code("222222", 10)]
    _look(desk, second, first)
    assert desk.typed == [(first.job_id, "121212")]


def test_another_employers_wait_goes_on_beside_and_a_lone_one_is_looked_for_at_once(desk, job_apply_home):
    _own_senders(job_apply_home, Gamma_Ion="gamma.example")
    first, second = _mates(desk, 60, 30)
    other = desk.job(UKG, "Gamma Ion")
    _waits(desk.applier, other, blocking=False, left=True)
    desk.mail.append(_message("gamma.example", "Your verification code is 777777."))
    _look(desk, second, other)
    assert desk.typed == [(other.job_id, "777777")]


@pytest.mark.parametrize("end", ["accepted", "skipped", "other stop", "tab closed", "window over"])
def test_while_a_code_is_on_its_way_no_other_job_of_that_employer_starts_until_it_ends(desk, end):
    a = desk.applier
    [first] = _mates(desk, 10)
    mate, elsewhere = _queued(desk, 9, url="https://careers.example.com/jobs/{0}"), _queued(desk, 1, "Delta Cut", UKG)
    assert not a._site_free(mate.job_id) and a._site_free(elsewhere.job_id)
    assert mate.reason == ("Waiting: Example Market's emailed code for another of your applications comes first. This "
                           "one goes once that's done.")
    a.pressed.add(mate.job_id)  # (the person's own Carry on)
    assert a._site_free(mate.job_id)
    a.pressed.clear()
    assert not a._site_free(mate.job_id)
    if end == "accepted":
        _past(first)
    elif end == "skipped":
        first.status = "skipped"
    elif end == "other stop":
        first.need = "questions"
    elif end == "tab closed":
        first.page.is_closed = lambda: True
    else:  # (never found: the employer isn't asked for another by itself, until the person presses)
        first.paused_at = time.time() - pipeline.MAIL_WINDOW - 5
        first.mail_looked = time.time()  # (looked for once more as its window ended)
        assert not a._site_free(mate.job_id) and a._site_free(elsewhere.job_id) and mate.reason
        a.by_hand(mate.job_id)
    assert a._site_free(mate.job_id) and (mate.reason == "" or end == "window over")


def test_an_earlier_one_whose_window_is_over_gives_up_its_claim(desk):
    first, second = _mates(desk, 60, 30)
    first.paused_at -= pipeline.MAIL_WINDOW
    desk.mail.append(_code("222222", 5))
    _look(desk, first, second)
    assert desk.typed == [(second.job_id, "222222")]
    # (and one held for its turn has its whole window from then on)
    first, second = _mates(desk, 60, 30, company="Other Market")
    _look(desk, second)
    assert second.mail_held_at
    second.mail_held_at -= 600
    second.paused_at -= 600
    first.paused_at = time.time() - pipeline.MAIL_WINDOW - 5
    second.paused_at = max(second.paused_at, first.paused_at + 1)
    _look(desk, second)
    assert not second.mail_held_at and pipeline._mail_waited(second) < 120


EMAIL_STEP = {"url": SAFE.format(7) + "/apply/email", "headings": ["Your email"], "errors": [], "actions": [],
              "fields": [{"kind": "email", "label": "Email Address", "id": "e", "value": ""}]}


@pytest.mark.parametrize("held_card", [False, True])
def test_a_job_begun_waits_before_the_step_that_emails_a_code_and_leaves_its_place(desk, held_card):
    """The person's press on a card of its own starts a job; it stops short of the step that would bring on another code
    there, and others' jobs go on meanwhile. Their press on one the card said was held for that code goes on."""
    a = desk.applier

    async def go():
        [first] = _mates(desk, 10)
        r = desk.job(SAFE, "Example Market")
        r.past_mates = held_card
        r.inbox = True  # (as its pass began: a system that emails)
        lap = pipeline._Lap(data=EMAIL_STEP, text="", kind="form", view=None, finish=None, entry_here=False)
        began = time.monotonic()
        task = asyncio.ensure_future(a._site_lap(r, pipeline._Pass(began=began), lap))
        if held_card:
            assert await _gone(task)
            return
        assert not await _gone(task), "it went on to the step that emails a code"
        assert not r.inbox and a._inbox_holder(first) is None  # (the first one's mail is still looked for)
        assert "Example Market's emailed code for another of your applications comes first" in r.reason
        assert len(a._slots) == 1 and not a._full()
        _past(first)
        for _ in range(200):
            if task.done():
                break
            await asyncio.sleep(0.02)
        assert task.done() and r.inbox and a._full()

    run(go())


def test_the_persons_carry_on_on_a_held_card_goes_past_the_wait(desk):
    a = desk.applier
    first, second = _mates(desk, 60, 30)
    mate = _queued(desk, 9)
    a.tasks.append(("apply", mate.job_id))
    assert not a._site_free(mate.job_id)
    assert a.resume(mate.job_id).past_mates and a.resume(second.job_id).past_mates
    assert not a.resume(first.job_id).past_mates
    other = _queued(desk, 10)
    other.status, other.need = "needs_you", "restarted"
    assert not a.resume(other.job_id).past_mates  # (its card said nothing of the wait: it waits at that step)


def test_the_others_cards_say_they_wait_for_the_first_and_never_hold_the_queue(desk, monkeypatch):
    a = desk.applier
    first, second = _mates(desk, 100, 60)
    said = ("reading", "Waiting: another Example Market application gets its emailed code first. This one's comes "
                       "after it.")
    assert a.mail_wait(second) == said
    _look(desk, second)
    _past(first)
    _look(desk, second)
    assert a.mail_wait(second)[0] == "reading"  # (the quiet minutes run from its turn)
    first, second = _mates(desk, 60, 30, company="Other Market")
    second.blocking, second.left = True, False
    run(a._tick())
    assert not second.blocking and second.left


def _refused(desk, r, digits="111111", ago=1):
    desk.mail.append(_code(digits, ago))
    _look(desk, r)
    assert desk.typed[-1] == (r.job_id, digits) and r.mail_done
    r.page.errors = ["The code you entered isn't valid."]
    r.desk_at = time.time() - 20
    _look(desk, r)


def test_a_code_the_site_turned_down_is_never_typed_again_and_a_newer_one_is(desk):
    a = desk.applier
    first, second = _mates(desk, 60, 30)
    _refused(desk, first)
    assert not first.mail_done and any("turned down the code" in line for line in first.log)
    state, words = a.mail_wait(first)
    assert state == "late" and "Press Send New Code" in words and "enter the new one yourself" in words
    _look(desk, first, second)
    first.page.errors = []
    a._pause(first, "email_code", "Type the code.", code="email_code")  # (carried on with: the same page again)
    first.blocking, first.left = False, True
    _look(desk, second, first)
    assert desk.typed == [(first.job_id, "111111")]
    desk.mail.append(_code("333333", -2))  # (Send New Code pressed there)
    _past(second)  # (no other waits for one now: the desk enters it)
    assert "enters the new one by itself" in a.mail_wait(first)[1]
    _look(desk, first)
    assert desk.typed == [(first.job_id, "111111"), (first.job_id, "333333")]


def test_a_turned_down_code_isnt_typed_again_for_a_job_waiting_alone(desk):
    """Refused, its card carried on with, the same page again: the same code went in once more."""
    [alone] = _mates(desk, 30)
    _refused(desk, alone)
    desk.applier._pause(alone, "email_code", "Type the code.", code="email_code")
    _look(desk, alone)
    assert desk.typed == [(alone.job_id, "111111")]


def test_a_refused_code_gives_up_no_mail_from_after_it_to_the_next_job(desk):
    first, second = _mates(desk, 60, 30)
    desk.mail.append(_code("222222", 28))  # (come before the first one's was typed: never a newer one of its own)
    _refused(desk, first, ago=40)
    _look(desk, second)
    assert desk.typed == [(first.job_id, "111111"), (second.job_id, "222222")]
    second.mail_done = False
    desk.mail.append(_code("333333", -2))
    _look(desk, second)
    assert (second.job_id, "333333") not in desk.typed
    _look(desk, first)
    assert desk.typed[-1] == (first.job_id, "333333")


def test_what_reads_as_a_code_turned_down():
    for said in ("The code you entered isn't valid.", "Invalid verification code", "That code is incorrect. Try again.",
                 "This code has expired.", "The passcode you entered does not match.", "Your code is not valid"):
        assert pipeline._code_refused({"errors": [said]}, ""), said
    for said in ("Enter the code we emailed you.", "If the code isn't valid, press Send New Code.",
                 "The code expires in 10 minutes.", "Invalid zip code", "Codes can take a few minutes to arrive."):
        assert not pipeline._code_refused({"errors": []}, said), said


@pytest.mark.parametrize("own_try", [True, False])
def test_after_try_again_later_the_employers_others_wait_for_that_jobs_next_try(desk, own_try):
    """Its own next try where the desk makes one; else (the step that emails a code, never tried by itself) as long as a
    first try would wait. Then they go."""
    a, now = desk.applier, time.time()
    stopped = desk.job(SAFE.format(1), "Example Market")
    a._slots.clear()
    stopped.status, stopped.need, stopped.code, stopped.paused_at = "needs_you", "stuck", "try_later", now
    stopped.retry_at = now + 7200 if own_try else 0.0
    mate, elsewhere = _queued(desk, 2), _queued(desk, 1, "Delta Cut", UKG)
    assert not a._site_free(mate.job_id) and a._site_free(elsewhere.job_id)
    assert mate.reason.startswith("Waiting: this one goes ") and mate.reason.endswith(
        " at the earliest: its site said to try again later on another of your applications.")
    again = _queued(desk, 3)
    again.auto_trying, again.fresh_retry = True, "desk"  # (one tried again by itself has its own time)
    assert a._site_free(again.job_id)
    again.status = "skipped"
    a.pressed.add(mate.job_id)
    assert a._site_free(mate.job_id)
    a.pressed.clear()
    if own_try:
        stopped.retry_at = now - 1
    else:
        stopped.paused_at = now - pipeline._retry_after() - 1
    assert a._site_free(mate.job_id) and mate.reason == ""
    a._slots[mate.job_id] = SimpleNamespace()  # (then one at a time)
    assert not a._site_free(_queued(desk, 4).job_id)


# ------------------------------------------- a code's wait that holds the queue for no one
def _shown(r, code="", errors=(), more=(), words="", headings=("Confirm Your Identity",)):
    r.page.words = words
    r.page.shown = {"url": r.page.url, "headings": list(headings), "errors": list(errors), "actions": [], "fields": [
        {"kind": "text", "label": "Verification code", "id": "c", "value": code}, *more]}


def _holding(desk, ago=120):
    """A job holding the queue for an emailed code only the person can read (one the desk reads holds nobody), and
    another employer's queued behind it, never begun here."""
    a = desk.applier
    a.mail_login = lambda: None
    r = desk.job(SAFE.format(1), "Example Market")
    _waits(a, r, code="email_code", reason="Type the code.")
    r.paused_at = r.active_at = time.time() - ago
    desk.srv.browser.lost = lambda tab: ""
    a.pause_queue()
    return a, r


def _ticks(a, n=1):
    async def go():
        for _ in range(n):
            await a._tick()

    run(go())


@pytest.mark.parametrize("why", ["session", "session, its boxes hidden", "refused", "window"])
def test_a_code_that_isnt_coming_stops_holding_the_other_jobs(desk, monkeypatch, why):
    """The owner's, Jan 1: a code refused, then "Are You Still With Us?", and 7 jobs waited behind it for 45 minutes."""
    monkeypatch.setattr(pipeline, "HANDS_ON_IDLE", 3600)  # (not what lets it go here)
    a, r = _holding(desk, ago=pipeline.MAIL_WINDOW + 60 if why == "window" else 120)
    _shown(r)
    if why.startswith("session"):
        _shown(r, headings=["Are You Still With Us?"], words="End Session Continue Working 03:00")
        if "hidden" in why:
            r.page.shown["fields"] = []
    elif why == "refused":
        r.desk_code = pipeline._code_mark("111111")  # (the desk typed it)
        _shown(r, errors=["The code isn't valid. Enter a valid code."])
        _ticks(a)
        assert r.blocking  # (a newer one is given a while)
        r.code_wrong_since -= pipeline.RELEASE_IDLE + 1
    _ticks(a)
    assert not r.blocking and r.left and r.status == "needs_you" and r.need == "email_code"
    assert "the other jobs went ahead" in r.reason and "Carry on" in r.reason
    assert ("Send New Code" in r.reason) == (why == "refused")


def test_a_countdown_or_a_dialog_of_the_pages_own_is_nobody_at_work_and_typing_is(desk, monkeypatch):
    monkeypatch.setattr(pipeline, "SLOW_POLL_SECONDS", 0.01)
    a, r = _holding(desk, ago=pipeline.HANDS_ON_IDLE + 60)
    clock = {"kind": "text", "label": "Time left", "id": "t"}
    _shown(r, code="111111")
    run(a._moved_on(r))
    r.active_at = began = r.paused_at
    for more in ([{**clock, "value": "03:00"}], [{**clock, "value": "02:59"}], []):
        _shown(r, code="111111", more=more)
        run(a._moved_on(r))
    _shown(r)  # (and the site emptied its box)
    run(a._moved_on(r))
    assert r.active_at == began
    _shown(r, code="22")
    run(a._moved_on(r))
    assert r.active_at > began
    _shown(r, code="22", headings=["Are You Still With Us?"])
    _ticks(a)
    assert r.blocking  # (the person is typing there: held for them, whatever the page says)
    r.active_at = began
    _ticks(a)
    assert not r.blocking


def test_what_reads_as_a_session_ending():
    for said in ("Are You Still With Us?", "Your session is about to expire.", "Your session has expired.",
                 "The session timed out"):
        assert pipeline._session_ends({}, said), said
    for said in ("Your session will expire after 30 minutes without use.", "Enter the code. It expires in 10 minutes.",
                 "Interview session"):
        assert not pipeline._session_ends({}, said), said


# ------------------------------------------- which mail a job may claim, when that can't be told by its time
def test_a_link_or_a_reset_wait_takes_no_turn_with_codes(desk):
    """An earlier job waiting for a password reset's email kept a later one's link from being looked for."""
    first, second = _mates(desk, 60, 30)
    first.resetting, first.code = True, "reset_pending"
    first.page = tab(SAFE.format(1) + "#link")
    desk.mail.append(_code("222222", 5))
    _look(desk, second)
    assert desk.typed == [(second.job_id, "222222")] and not second.mail_mate


def _pressed_past(desk, a_ago):
    """A job waits on its code; the person presses Carry on for the one held, which asks for its own."""
    ap = desk.applier
    [first] = _mates(desk, a_ago)
    held = _queued(desk, 9)
    ap.tasks.append(("apply", held.job_id))
    assert not ap._site_free(held.job_id)
    ap.resume(held.job_id)
    ap.tasks.clear()
    held.status, held.inbox_since = "running", time.time() - 10
    _waits(ap, held, blocking=False, left=True, code="email_code")
    return first, held


def test_the_code_of_a_job_pressed_past_the_wait_is_never_the_stuck_ones(desk):
    first, held = _pressed_past(desk, 300)
    desk.mail.append(_code("999999", 2))
    _look(desk, first, held)
    assert desk.typed == [(held.job_id, "999999")]


def test_where_either_could_have_sent_it_a_pressed_jobs_code_is_left_to_the_person(desk):
    first, held = _pressed_past(desk, 30)
    desk.mail.append(_code("999999", 2))
    _look(desk, first, held, first)
    assert desk.typed == []


def test_a_code_long_after_the_next_one_began_is_not_the_stuck_ones(desk):
    first, second = _mates(desk, 300, 10)
    desk.mail.append(_code("999999", 2))
    _look(desk, first, second)
    assert desk.typed == [(second.job_id, "999999")]


def _typed_then_refused_unseen(desk, r):
    desk.mail.append(_code("111111", 40))
    _look(desk, r)
    assert desk.typed[-1] == (r.job_id, "111111")
    r.desk_at, r.page.errors = time.time() - 20, ["The code you entered isn't valid."]
    desk.mail.append(_code("333333", 5))  # (Send New Code pressed, and its mail in, before the desk looked)


def test_a_new_code_that_came_before_the_desk_saw_the_refusal_is_used(desk):
    [alone] = _mates(desk, 60)
    _typed_then_refused_unseen(desk, alone)
    _look(desk, alone, alone)
    assert desk.typed[-1] == (alone.job_id, "333333")


def test_a_new_code_that_came_before_the_desk_saw_the_refusal_isnt_the_next_jobs(desk):
    first, second = _mates(desk, 60, 30)
    desk.mail.append(_code("222222", 28))
    _typed_then_refused_unseen(desk, first)
    _look(desk, first, second, first)
    assert (second.job_id, "333333") not in desk.typed and desk.typed[-1] == (first.job_id, "333333")


@pytest.mark.parametrize("standing", ["Code expired? Send a new one.",
                                      "Didn't get it, or the code has expired? Send New Code",
                                      "Requesting a new code makes the earlier code invalid.",
                                      "A code that has expired can't be used."])
def test_standing_help_is_no_code_turned_down(standing):
    assert not pipeline._code_refused({}, "Enter the code we sent to your email. " + standing)


def test_words_there_before_the_code_went_in_or_with_no_code_typed_turn_nothing_down(desk):
    said = "Your code is invalid after ten minutes."
    a, r = _holding(desk)
    _shown(r, words=said)
    _ticks(a)
    r.code_wrong_since = r.code_wrong_since and r.code_wrong_since - pipeline.RELEASE_IDLE - 1
    _ticks(a)
    assert r.blocking
    assert not pipeline._code_refused({}, said, frozenset({said}))


def test_a_standing_note_of_a_session_under_a_form_doesnt_keep_it_from_being_past_the_code(desk):
    ap = desk.applier
    [r] = _mates(desk, 60)
    r.pause_sig, r.paused_host = (("x",), ()), "e1.fa.us2.oraclecloud.com"
    data = {"url": SAFE.format(1) + "/apply", "headings": ["My information"], "errors": [], "actions": [],
            "fields": [{"kind": "text", "label": label, "id": label, "value": ""}
                       for label in ("First Name", "Last Name", "Phone", "City")]}
    assert ap._looks_past(r, data, "My information. If your session has expired, sign in again.")
    for said in ("If your session has expired, sign in again.",
                 "Your answers are saved even after your session has ended."):
        assert not pipeline._session_ends({}, said), said


@pytest.mark.parametrize("why", ["crashed", "a day old"])
def test_a_wait_never_holds_its_employers_others_for_ever(desk, why):
    """Its window stands still while its looks are held off: a lost tab, or the clock, ends the hold all the same."""
    ap = desk.applier
    [r] = _mates(desk, 60)
    queued = _queued(desk, 9)
    assert not ap._site_free(queued.job_id)
    if why == "crashed":
        desk.srv.browser.lost = lambda page: "crashed" if page is r.page else ""
    else:
        r.paused_at -= 86400
        r.mail_held_at = time.time() - 86400
    assert ap._site_free(queued.job_id)


def test_a_sign_ins_next_page_is_the_person_at_work(desk):
    ap = desk.applier
    r = desk.job(SAFE.format(1), "Example Market")
    _waits(ap, r, need="sign_in")
    r.paused_at = r.active_at = time.time() - 290
    for url, box in (("https://a.example/1", "Email"), ("https://sso.example/2", "Password"),
                     ("https://sso.example/3", "Phone number")):
        r.page.words = ""
        r.page.shown = {"url": url, "headings": [], "errors": [], "actions": [],
                        "fields": [{"kind": "text", "label": box, "id": box, "value": ""}]}
        run(ap._moved_on(r))
    assert r.active_at > r.paused_at


def test_an_employers_name_with_its_legal_ending_is_the_same_employer(desk):
    _mates(desk, 10)
    queued = _queued(desk, 9, "Example Market, Inc.", url="https://careers.example.com/jobs/{0}")
    assert not desk.applier._site_free(queued.job_id)


def _sends_new_codes(desk, asks, *others):
    """The person presses Send New Code three times in one job's tab, and each of the jobs is looked for after it."""
    typed = []
    for digits in ("444444", "555555", "666666"):
        for r in (asks, *others):
            r.desk_at = min(r.desk_at, time.time() - 20)
        desk.mail.append(_code(digits, 0))
        _look(desk, *others, asks)
        typed = [(job_id, code) for job_id, code in desk.typed if code != "111111"]
    return typed


def test_new_codes_a_waiting_job_asks_for_dont_all_go_into_the_next_one(desk):
    first, held = _pressed_past(desk, 300)
    held.paused_at, held.inbox_since = time.time() - 100, time.time() - 105
    held.page.errors = ["The code you entered isn't valid."]
    typed = _sends_new_codes(desk, first, held)
    assert len([code for job_id, code in typed if job_id == held.job_id]) <= 1, typed


def test_a_new_code_the_next_job_asked_for_never_goes_into_the_one_turned_down(desk):
    first, second = _mates(desk, 300, 200)
    _refused(desk, first, ago=295)
    first.code_refused_at, first.desk_at = time.time() - 250, time.time() - 245
    assert "enter the new one yourself" in desk.applier.mail_wait(first)[1]
    desk.mail.append(_code("444444", 0))  # (asked for in the second one's tab)
    _look(desk, first, second)
    assert desk.typed[1:] == [(second.job_id, "444444")]
    assert "The desk enters the new one by itself" in desk.applier.mail_wait(first)[1]


def test_a_refusal_from_before_the_next_job_began_takes_nothing_of_it(desk):
    [first] = _mates(desk, 400)
    _refused(desk, first, ago=395)
    first.code_refused_at, first.desk_at = time.time() - 300, time.time() - 295
    held = _queued(desk, 9)
    held.status, held.inbox_since, held.cut_in = "running", time.time() - 10, True
    _waits(desk.applier, held, blocking=False, left=True, code="email_code")
    desk.mail.append(_code("999999", 2))
    _look(desk, first, held, first, held)
    assert desk.typed[-1] == (held.job_id, "999999"), (desk.typed, held.mail_last, first.mail_last)


def test_a_code_page_with_no_box_drawn_just_now_keeps_its_claim(desk):
    first, second = _mates(desk, 60, 30)
    first.code = second.code = "email_code"
    first.page.words = ""
    first.page.shown = {"url": first.page.url, "fields": [], "errors": []}
    _look(desk, first)
    first.page.shown = None
    desk.mail.append(_code("111111", 3))
    _look(desk, second, first)
    assert desk.typed == [(first.job_id, "111111")]

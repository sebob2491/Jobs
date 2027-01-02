# ruff: noqa: F811  (the `desk` fixture, imported)
"""A job waiting for an emailed code holds only what it must: never another employer's jobs (the owner's first
priority: 51 waited behind one), but where their codes come from one address."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from conftest import open_desk, person_browser
from test_inbox_turn import ORACLE, _message, desk  # noqa: F401
from test_pipeline import _SIGN_IN, _serve_slowly, fixture_url, run, until

from job_apply import config, pipeline
from job_apply.desk import Desk
from job_apply.pipeline import Applier, Run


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
def test_a_job_whose_code_comes_from_the_same_address_opens_no_tab_and_other_employers_go_on(srv, monkeypatch,
                                                                                         dont_wait):
    inbox, paused, typed = _desk(monkeypatch, lambda r: "fab.example" if r.company == "Example Litho"
                                 else "shared.example", lambda r, inbox: None)
    fab, maker, other, litho = _jobs(srv, "Example Fab", "Example Maker", "Example Works", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, dont_wait
    _go(applier, [fab, maker, other, litho], lambda: litho in paused, lambda: paused)
    assert set(paused) == {fab, litho}, paused
    for job_id in (maker, other):
        r = applier.runs[job_id]
        assert r.status == "queued" and r.page is None and r.began == 0
        assert r.reason == ("Waiting: Example Fab's emailed code comes from the address this one's would. This one "
                            "goes once that one is in, or press Carry on.")


@pytest.mark.parametrize("named", [False, True])
def test_a_job_pressed_past_the_wait_takes_only_mail_that_names_it_and_says_so(srv, monkeypatch, named):
    """The first's code, late and naming nobody, is never typed into the one the person pressed on."""
    inbox, paused, typed = _desk(monkeypatch, lambda r: "shared.example", lambda r, inbox: None)
    fab, litho = _jobs(srv, "Example Fab", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, False

    async def go():
        applier.start()
        try:
            applier.enqueue(fab)
            applier.enqueue(litho)
            await until(lambda: fab in paused, timeout=40, about=lambda: paused)
            applier.resume(litho)
            await until(lambda: litho in paused, timeout=40, about=lambda: paused)
            r = applier.runs[litho]
            subject = "Example Litho: Confirm Your Identity" if named else "Confirm Your Identity"
            inbox.append((_found("111111", "shared.example"), subject))
            if named:
                await until(lambda: typed, timeout=40, about=lambda: r.log)
            else:
                await until(lambda: r.mail_doubt, timeout=40, about=lambda: r.mail_last)
                assert applier.mail_wait(r) == ("late", "A code came that may be for your Example Fab application "
                                                "instead, so the desk typed nothing. Enter this one's code in the "
                                                "desk's browser window.")
        finally:
            await applier.stop()

    run(go())
    assert typed == ([(litho, "111111")] if named else [])


def _two_waiting(desk, first="Alpha Fab", second="Beta Litho", ago=(200, 15)):
    """Two jobs on Oracle's shared address, each paused on its code that long ago."""
    jobs = []
    for n, (company, since) in enumerate(zip((first, second), ago), 1):
        r = desk.job(ORACLE.replace("job/1", f"job/{n}"), company)
        r.need = ""
        desk.applier._slots.pop(r.job_id, None)
        r.paused_at = time.time() - since
        real, pipeline.time.time = pipeline.time.time, lambda at=r.paused_at: at
        try:
            desk.applier._pause(r, "email_code", "Type the code.", code="email_code")
        finally:
            pipeline.time.time = real
        r.active_at = r.paused_at
        jobs.append(r)
    return jobs


def _mail(desk, r, code, subject="Confirm Your Identity", ago=5):
    sender = sorted(desk.applier._mail_senders(r))[0]
    desk.mail.append(_message(sender, f"Your code is {code}.", at=time.time() - ago, subject=subject))


@pytest.mark.parametrize("then", ["skipped", "went on"])
def test_an_earlier_jobs_look_never_takes_a_later_ones_code_after_it_has_left(desk, job_apply_home, then):
    first, second = _two_waiting(desk)
    _mail(desk, first, "222222", "Beta Litho: Confirm Your Identity")
    _mail(desk, first, "333333")
    second.status, second.need = ("skipped", "") if then == "skipped" else ("running", "")
    run(desk.applier._check_mail(first))
    assert desk.used == []


@pytest.mark.parametrize("then", ["went on", "the desk restarted"])
def test_an_earlier_jobs_late_code_never_goes_into_a_later_one_once_it_has_left(desk, srv, job_apply_home, then):
    first, second = _two_waiting(desk)
    _mail(desk, second, "111111")
    first.status, first.need = ("queued", "") if then == "went on" else ("needs_you", "restarted")
    if then == "the desk restarted":
        desk.applier._holds_read = None  # (read again from the file)
    run(desk.applier._check_mail(second))
    assert desk.used == [] and second.mail_doubt == "Alpha Fab", second.mail_last


def test_a_code_sent_as_a_later_jobs_page_loaded_never_goes_into_the_earlier_one(desk, job_apply_home):
    """(0.4.115's own tests, 1 run in a few: its wait is known only from a moment after its Apply had it sent)"""
    async def go():
        first, second = _two_waiting(desk, ago=(200, 15))
        _mail(desk, second, "222222", ago=20)  # (5 s before the second's step was seen)
        await desk.applier._check_mail(first)
        assert desk.used == []
    run(go())


def test_the_longest_employer_name_in_a_subject_says_whose_the_code_is(desk, job_apply_home):
    first, second = _two_waiting(desk, "Samsung Austin Semiconductor", "Samsung")
    desk.applier._code_holds()["owed"].clear()
    _mail(desk, second, "111111", "Samsung Austin Semiconductor: Confirm Your Identity")
    run(desk.applier._check_mail(second))
    assert desk.used == []


@pytest.mark.parametrize("at_once", [1, 2])
def test_a_waiting_jobs_code_is_typed_while_another_job_fills(srv, monkeypatch, at_once):
    def on_pause(r, inbox):
        if r.company == "Example Fab":
            inbox.append((_found("111111", "fab.example", 0.6), "Your code"))

    inbox, paused, typed = _desk(monkeypatch, lambda r: r.company.split()[-1].lower() + ".example", on_pause)
    url = "https://careers.maker.example/apply/1"
    (fab,) = _jobs(srv, "Example Fab")
    maker = srv.add_job(url=url, title="Tech", company="Example Maker")["job"]["id"]
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = at_once, False

    async def go():
        await _serve_slowly(srv, {url: _SIGN_IN.format("Maker")}, [], 25, {})
        applier.start()
        try:
            applier.enqueue(fab)
            applier.enqueue(maker)
            await until(lambda: typed, timeout=15, about=lambda: applier.runs[fab].log)
        finally:
            await applier.stop()

    run(go())
    assert typed == [(fab, "111111")]


def test_a_code_is_looked_for_once_more_when_its_window_has_ended(desk, job_apply_home):
    first, _ = _two_waiting(desk, ago=(pipeline.MAIL_WINDOW + 60, 5))
    desk.applier._code_holds()["owed"].clear()
    _.status = "submitted"
    _mail(desk, first, "111111", "Alpha Fab: Confirm Your Identity", ago=pipeline.MAIL_WINDOW + 20)
    desk.applier._note_lost_codes()
    assert not desk.applier._code_holds()["unfound"]  # (not looked for yet: not lost)
    run(desk.applier._check_mail(first))
    assert desk.used == [("Alpha Fab", "111111")] and not desk.applier._code_holds()["unfound"]


def test_a_single_apply_goes_past_no_hold_that_comes_after_it(srv, monkeypatch, job_apply_home):
    monkeypatch.setattr(Applier, "mail_login", lambda self: ("someone@example.com", "an-app-password"))
    ids = [srv.add_job(url=f"https://careers.fab.example/jobs/{n}", title=f"Technician {n}",
                       company="Example Fab")["job"]["id"] for n in range(3)]
    desk = Desk(srv)
    for job_id in ids:
        desk.apply([], [job_id], False)
    a = desk.applier
    first = a.runs[ids[0]]
    a._cancel(ids[0])
    first.status = "running"
    a._pause(first, "stuck", "Example Fab's site says \u201cToo Many Attempts. Try Again Later.\u201d",
             code="try_later")
    first.paused_at -= 3600
    assert not a._site_free(ids[1]) and not a._site_free(ids[2])
    desk.apply([], [ids[1]], False)  # (their press on one that is held: it goes)
    assert a._site_free(ids[1]) and not a._site_free(ids[2])


def test_an_employer_that_isnt_named_holds_nobody(srv, monkeypatch, job_apply_home):
    monkeypatch.setattr(Applier, "mail_login", lambda self: ("someone@example.com", "an-app-password"))
    a = Applier(srv)
    first = _waiting(a, srv, 1, "Confidential", "running")
    second = _waiting(a, srv, 2, "Confidential")
    a._pause(first, "email_code", "The site emailed you a code.", code="email_code")
    first.paused_at -= pipeline.MAIL_WINDOW + 1
    a._note_lost_codes()
    assert not a._code_holds()["unfound"] and a._code_hold(second) == ""


@pytest.mark.parametrize("how", ["let go", "applied", "skipped in the list", "gone"])
def test_a_lost_codes_hold_ends_with_its_job(srv, monkeypatch, job_apply_home, how):
    a = Applier(srv)
    first, two, three, _ = _late(a, srv, monkeypatch)
    assert not a._site_free(two.job_id)
    if how == "let go":
        run(a.skip(first.job_id, let_go=True))
    elif how == "applied":
        srv.update_job(first.job_id, status="applied")
    elif how == "skipped in the list":
        srv.update_job(first.job_id, status="skipped")
    else:
        a._code_holds()["unfound"]["example fab"] = 999999
    first.status = "skipped"
    assert a._site_free(two.job_id), two.reason


def test_too_many_attempts_never_holds_longer_than_four_hours_whatever_the_file_says(srv, job_apply_home):
    (config.home() / "code_holds.json").write_text('{"limited": {"example fab": 99999999999}}', encoding="utf-8")
    until_ = Applier(srv)._code_holds()["limited"]["example fab"]
    assert until_ <= time.time() + pipeline.LIMITED_HOLD


def test_a_code_sent_by_text_holds_the_queue_where_the_desk_is_to_wait_for_you(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "_texted", lambda data: True)
    inbox, paused, typed = _desk(monkeypatch, lambda r: r.company, lambda r, inbox: None)
    fab, litho = _jobs(srv, "Example Fab", "Example Litho")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = 1, False
    _go(applier, [fab, litho], lambda: fab in applier.runs and applier.runs[fab].mail_texted, lambda: paused)
    assert applier.runs[fab].blocking and not applier.runs[fab].left and applier.runs[litho].status == "queued"


def _waiting(applier, srv, n, company, status="queued"):
    job = srv.add_job(url=f"https://careers.{company.split()[-1].lower()}.example/jobs/{n}", title=f"Technician {n}",
                      company=company)["job"]["id"]
    r = applier.runs[job] = Run(job, f"Technician {n}", company, status=status)
    return r


def _late(applier, srv, monkeypatch):
    """One of Example Fab's jobs whose emailed code never came, two more of its waiting their turn, and another's."""
    monkeypatch.setattr(Applier, "mail_login", lambda self: ("someone@example.com", "an-app-password"))
    first = _waiting(applier, srv, 1, "Example Fab", "running")
    applier._pause(first, "email_code", "The site emailed you a code.", code="email_code")
    first.paused_at -= pipeline.MAIL_WINDOW + 1
    first.active_at = first.paused_at
    return (first, _waiting(applier, srv, 2, "Example Fab"), _waiting(applier, srv, 3, "Example Fab"),
            _waiting(applier, srv, 4, "Example Litho"))


def test_a_code_that_wasnt_found_keeps_the_employers_other_jobs_back_until_the_person_settles_it(srv, monkeypatch,
                                                                                                job_apply_home):
    a = Applier(srv)
    first, two, three, litho = _late(a, srv, monkeypatch)
    assert not a._site_free(two.job_id) and not a._site_free(three.job_id) and a._site_free(litho.job_id)
    assert two.reason == three.reason == ("Waiting: Example Fab's code for another job wasn't found. This one goes "
                                          "once you've dealt with that one, or press Carry on.")
    # (kept over a restart: a desk begun again has none of these waits, and holds them all the same)
    b = Applier(srv)
    again = b.runs[two.job_id] = Run(two.job_id, "Technician 2", "Example Fab")
    assert not b._site_free(again.job_id)
    b.mark_applied(first.job_id)
    assert b._site_free(again.job_id)


def test_a_carry_on_for_any_job_there_or_a_code_found_frees_the_rest(srv, monkeypatch, job_apply_home):
    a = Applier(srv)
    first, two, three, _ = _late(a, srv, monkeypatch)
    assert not a._site_free(three.job_id)
    a.resume(two.job_id)
    assert a._site_free(three.job_id)  # (and the first, still late, doesn't hold them again)
    first.code_lost = False
    assert not a._site_free(three.job_id)
    a._code_came(first)  # (the code found: after the sender was named, say)
    first.status = "queued"
    assert a._site_free(three.job_id)


def test_a_site_that_says_too_many_attempts_is_left_alone_for_four_hours_but_for_the_persons_press(srv, monkeypatch,
                                                                                                 job_apply_home):
    a = Applier(srv)
    first = _waiting(a, srv, 1, "Example Fab", "running")
    two, litho = _waiting(a, srv, 2, "Example Fab"), _waiting(a, srv, 3, "Example Litho")
    a._pause(first, "stuck", "Example Fab's site says \u201cToo Many Attempts. Try Again Later.\u201d",
             code="try_later")
    first.paused_at -= 3600  # (long past what "try again later" alone holds)
    first.active_at = first.paused_at
    assert not a._site_free(two.job_id) and a._site_free(litho.job_id)
    assert "site said too many attempts" in two.reason
    assert not Applier(srv)._code_holds()["limited"] == {}  # (kept over a restart)
    a.resume(two.job_id)
    assert a._site_free(two.job_id)
    a._by_hand.clear()
    a.pressed.clear()
    two.past_mates = False
    assert not a._site_free(two.job_id)
    now = time.time()
    monkeypatch.setattr(pipeline.time, "time", lambda: now + pipeline.LIMITED_HOLD)
    assert a._site_free(two.job_id)


def test_a_held_job_in_the_queue_says_why_on_the_page_and_carry_on_frees_it(srv, job_apply_home):
    job = srv.add_job(url="https://careers.fab.example/jobs/1", title="Technician", company="Example Fab")["job"]["id"]
    desk = Desk(srv)
    desk.applier._code_holds()["limited"]["example fab"] = time.time() + 600  # (a hold that stands)
    why = desk.applier._code_hold(Run(job, "Technician", "Example Fab"))
    desk.applier.runs[job] = Run(job, "Technician", "Example Fab", reason=why)
    pressed = []
    desk.applier.resume = lambda job_id: pressed.append(job_id) or desk.applier.runs[job_id]

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                await page.click("#queue-list summary")
                assert why in await page.locator("#queue-list li").inner_text()
                await page.click("#queue-list li button:text('Carry on')")
                for _ in range(50):
                    if pressed:
                        break
                    await asyncio.sleep(0.1)
        finally:
            await desk.stop()

    run(go())
    assert pressed == [job]


def _shared_once_there(monkeypatch):
    """Each job's own site until its Apply leads to the system they share, which alone emails its codes."""
    def senders(self, r):
        there = r.page.url if r.page is not None and not r.page.is_closed() else r.url
        return ({"shared.example"} if r.company == "Example Fab" or "myworkdayjobs" in there or "shared" in there
                else {f"maker{r.job_id}.example"})
    monkeypatch.setattr(Applier, "_mail_senders", senders)


def _own_site(srv, name, there):
    url = f"https://careers.{name}.example/job/1"
    page = (f"<html><body><h1>Tech {name}</h1><p>Posting of a technician job.</p>"
            f"<a href='{there}'>Apply Now</a></body></html>")
    return srv.add_job(url=url, title=f"Tech {name}", company=f"Example {name.title()}")["job"]["id"], {url: page}


@pytest.mark.parametrize("at_once", [1, 2])
def test_a_job_that_lands_on_a_code_page_by_surprise_never_loses_its_code_to_an_earlier_one(srv, monkeypatch, at_once):
    """(the review of 0.4.115: held there, it wasn't seen waiting, and the earlier job took its code)"""
    there = "https://litho.shared.example/apply/2"
    inbox, paused, typed = _desk(monkeypatch, lambda r: "x", lambda r, i: None)
    _shared_once_there(monkeypatch)
    (fab,) = _jobs(srv, "Example Fab")
    litho, pages = _own_site(srv, "litho", there + "?code")
    pages[there] = (Path(__file__).parent / "fixtures" / "site" / "verify-email.html").read_text(encoding="utf-8")
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = at_once, False

    async def go():
        await _serve_slowly(srv, pages, [], 1.0, {})
        applier.start()
        try:
            applier.enqueue(fab)
            applier.enqueue(litho)

            def landed():
                page = applier.runs[litho].page
                return page is not None and "shared" in page.url
            await until(landed, timeout=40, about=lambda: applier.runs[litho].log)
            inbox.append((_found("222222", "shared.example", 1.0), "Confirm Your Identity"))
            await until(lambda: typed or litho in paused, timeout=40, about=lambda: applier.runs[litho].log)
            await asyncio.sleep(2)
        finally:
            await applier.stop()
    run(go())
    assert (fab, "222222") not in typed, typed


@pytest.mark.parametrize("at_once", [1, 2])
def test_jobs_whose_apply_leads_to_the_shared_sign_in_go_back_to_the_queue_with_no_tab(srv, monkeypatch, at_once):
    """(the review of 0.4.115: each waited in a tab of its own, and every one let the next begin)"""
    inbox, paused, typed = _desk(monkeypatch, lambda r: "x", lambda r, i: None)
    _shared_once_there(monkeypatch)
    (fab,) = _jobs(srv, "Example Fab")
    pages, ids = {}, []
    for name in ("litho", "etch", "maker", "works"):
        there = f"https://{name}.wd1.myworkdayjobs.com/External/job/x/Tech/apply"
        job_id, page = _own_site(srv, name, there)
        ids.append(job_id)
        pages |= {**page, there: _SIGN_IN.format(name)}
    applier = Applier(srv)
    applier.jobs_at_once, applier.dont_wait = at_once, False

    async def go():
        await _serve_slowly(srv, pages, [], 0.05, {})
        applier.start()
        try:
            applier.enqueue(fab)
            await until(lambda: paused, timeout=40, about=lambda: paused)
            for job_id in ids:
                applier.enqueue(job_id)
            await until(lambda: all(applier.runs[j].mail_seen and applier.runs[j].status == "queued" for j in ids)
                        and not applier._slots, timeout=60,
                        about=lambda: [(applier.runs[j].status, applier.runs[j].log[-2:]) for j in ids])
            await asyncio.sleep(1.5)
            for r in (applier.runs[j] for j in ids):
                assert r.status == "queued" and r.page is None and not r.started, r.log
                assert r.reason.startswith("Waiting: Example Fab's emailed code"), r.reason
            tabs = [t for t in srv.browser._ctx.pages if not t.is_closed()]
            assert len(tabs) <= 2, [t.url for t in tabs]
            # (each in its turn still; of two that ran at once, the one that got to its sign-in first is first)
            waiting = [j for _, j in applier.tasks]
            assert waiting == ids if at_once == 1 else sorted(waiting) == sorted(ids), waiting
            applier.resume(ids[0])  # (the person's Carry on goes past it)
            await until(lambda: applier.runs[ids[0]].status not in ("queued", "running")
                        or ids[0] in applier._slots, timeout=30)
        finally:
            await applier.stop()
    run(go())


@pytest.mark.parametrize("begun", ["", "stopped before", "form", "queue paused"])
def test_a_job_with_anything_begun_waits_in_its_tab_rather_than_go_back(srv, monkeypatch, begun):
    """(the last look at 0.4.115: a code the desk had typed in the pass before was lost with its tab)"""
    applier = Applier(srv)
    monkeypatch.setattr(Applier, "_code_hold", lambda self, r: "Waiting")
    job = srv.add_job(url="https://careers.litho.example/j/1", title="T", company="Example Litho")["job"]["id"]
    r = applier.runs[job] = Run(job, "T", "Example Litho", status="running")
    r.paused_at = time.time() - 30 if begun == "stopped before" else 0.0
    r.seen_form, applier.paused = begun == "form", begun == "queue paused"
    assert applier._goes_back(r, pipeline._Pass(began=time.monotonic())) is (begun == "")


@pytest.mark.parametrize("pressed", ["skipped", "submitted"])
def test_a_press_as_a_held_jobs_tab_closes_stands(srv, monkeypatch, pressed):
    applier = Applier(srv)
    job = srv.add_job(url="https://careers.litho.example/j/1", title="T", company="Example Litho")["job"]["id"]
    r = applier.runs[job] = Run(job, "T", "Example Litho", status="running")

    async def close(self, run_):
        run_.status, run_.reason = pressed, "said"
    monkeypatch.setattr(Applier, "_close_job_tabs", close)
    run(applier._back_in_queue(r))
    assert (r.status, r.reason) == (pressed, "said") and not applier.tasks


@pytest.mark.parametrize("kept", [
    '{"unfound": {"example fab": Infinity}}', '{"unfound": {"example fab": NaN}}', '{"limited": {"example fab": NaN}}',
    '{"owed": [{"job": 9, "company": "X", "senders": [1, null], "since": 1e999}]}'])
def test_a_damaged_holds_file_never_stops_the_queue(srv, job_apply_home, kept):
    (config.home() / pipeline.CODE_HOLDS_FILE).write_text(kept, encoding="utf-8")
    applier = Applier(srv)
    job = srv.add_job(url="https://careers.fab.example/j/1", title="T", company="Example Fab")["job"]["id"]
    applier.runs[job] = Run(job, "T", "Example Fab")
    assert applier._site_free(job)
    assert applier._owed() == []

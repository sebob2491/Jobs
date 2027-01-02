"""A job waiting for an emailed code says whose mail the desk looks for, and the person can say where theirs came from.
Made-up names only."""

# ruff: noqa: F811 (the desk fixture, imported from test_inbox_turn)
from __future__ import annotations


import httpx
import pytest

from test_inbox_turn import ORACLE, WORKDAY, _message, _own_senders, _waits, desk  # noqa: F401 (desk: a fixture)
from conftest import browser_available, open_desk, person_browser
from test_pipeline import run

from job_apply import mailbox, pipeline, pipeline_mail
from job_apply.desk import Desk

EMPLOYER = "Example Fab"


def _job(desk, job_apply_home, code_from="mail.examplefab.com", words="Your verification code is 482913", **more):
    _own_senders(job_apply_home)  # (an employer with no domain of its own)
    r = desk.job(ORACLE, EMPLOYER)
    _waits(desk.applier, r, **more)
    desk.mail.append(_message(code_from, words))
    return r


def test_the_card_names_the_senders_and_the_persons_domain_finds_the_code(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    run(a._check_mail(r))
    assert desk.used == []
    senders, why = a.mail_from_shown(r)
    assert "oracle.com" in senders and "examplefab.com" not in senders and why == ""
    a.name_mail_domain(r.job_id, " ExampleFab.com ")
    assert r.mail_checked == 0.0 and a._wake.is_set()
    run(a._check_mail(r))
    assert desk.used == [(EMPLOYER, "482913")]


def test_the_domain_is_kept_for_that_employer_alone_and_over_a_restart(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    a.name_mail_domain(r.job_id, "examplefab.com")
    later, other = desk.job(ORACLE, EMPLOYER + ", Inc."), desk.job(ORACLE, "Sample Labs")
    assert "examplefab.com" in a._mail_senders(later)
    assert "examplefab.com" not in a._mail_senders(other)
    again = pipeline.Applier(desk.srv)
    later.employer_mail = None
    assert "examplefab.com" in again._mail_senders(later)


def test_naming_it_after_the_looks_have_ended_looks_again(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    r.paused_at -= pipeline.MAIL_WINDOW + 60
    desk.mail[0].received = r.paused_at + 5
    a.name_mail_domain(r.job_id, "examplefab.com")
    run(a._check_mail(r))
    assert desk.used == [(EMPLOYER, "482913")]


@pytest.mark.parametrize("said", ["gmail.com", "eu.outlook.com", "sendgrid.net", "example.com", "me.example.com",
                                  "https://examplefab.com", "careers@examplefab.com", "examplefab", "co.uk",
                                  "examplefab.com/jobs", "10.0.0.1", "*.examplefab.com", ""])
def test_what_is_never_taken(desk, job_apply_home, said):
    (job_apply_home / "profile.yaml").write_text("personal:\n  email: someone@example.com\n", encoding="utf-8")
    a, r = desk.applier, _job(desk, job_apply_home)
    with pytest.raises(ValueError):
        a.name_mail_domain(r.job_id, said)
    assert not (job_apply_home / "mail_from.json").exists()


@pytest.mark.parametrize("words, extra, says", [
    ("Thank you for your interest.", {}, "no code could be read in it"),
    ("Your verification code is 482913", {"other": True}, "its subject names another employer"),
])
def test_a_mail_passed_over_is_said_in_words_without_it(desk, job_apply_home, words, extra, says):
    a, r = desk.applier, _job(desk, job_apply_home, code_from="oracle.com", words=words)
    if extra:
        desk.mail[0].subject = "onsemi Confirm Your Identity"
    run(a._check_mail(r))
    why = a.mail_from_shown(r)[1]
    assert says in why and "482913" not in why and "onsemi" not in why and "Thank you" not in why
    assert desk.used == []


def test_only_the_pages_own_key_names_a_domain(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    page = Desk(desk.srv)
    page.applier = a

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=page.app()), base_url="http://127.0.0.1") as c:
            url = f"/api/job/{r.job_id}/mail_from"
            link = await c.post(url, headers={"x-desk-token": page.link_key}, json={"domain": "examplefab.com"})
            bad = await c.post(url, headers={"x-desk-token": page.token}, json={"domain": "gmail.com"})
            good = await c.post(url, headers={"x-desk-token": page.token}, json={"domain": "examplefab.com"})
            shown = await c.get("/api/state", headers={"x-desk-token": page.token})
            return link, bad, good, shown.json()

    link, bad, good, state = run(go())
    assert (link.status_code, bad.status_code, good.status_code) == (403, 400, 200), good.text
    card = next(x["run"] for x in state["listings"] + state["others"] if x.get("job_id") == r.job_id)
    assert "examplefab.com" in card["mail_from"]


@pytest.mark.skipif(not browser_available(), reason="no browser")
def test_the_card_keeps_what_is_typed_and_takes_it(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    page_desk = Desk(desk.srv)
    page_desk.applier = a

    async def go():
        await page_desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, page_desk)
                box = page.locator("[data-mail-domain]")
                await box.wait_for()
                await box.fill("examplefab")
                a._log(r, "Still waiting")  # (the card drawn again)
                await page.wait_for_selector("text=Still waiting", state="attached")
                assert await box.input_value() == "examplefab"
                await box.fill("examplefab.com")
                await box.press("Enter")
                await page.wait_for_selector("text=examplefab.com too now", state="attached")
        finally:
            await page_desk.stop()

    run(go())
    assert "examplefab.com" in a._mail_senders(r)


# ------------------------------------------- the employer's own domain, which may mail its customers codes too
BANK = "Your code is 771204. Use it to sign in to your account."
SYSTEM = "Your verification code is 482913"


def _two(desk, job_apply_home, theirs, system=SYSTEM):
    """A job at an Oracle employer with its own domain listed: Oracle's own mail, then a newer one from that domain."""
    _own_senders(job_apply_home, Example_Fab="examplefab.com")
    r = desk.job(ORACLE, EMPLOYER)
    _waits(desk.applier, r)
    if system:
        desk.mail.append(_message("oracle.com", system, at=r.paused_at + 1,
                                  subject="Example Fab Confirm Your Identity"))
    desk.mail.append(_message("examplefab.com", theirs, at=r.paused_at + 9, subject="Your code"))
    return r


@pytest.mark.parametrize("theirs", [BANK, "Your verification code for your application is 771204"])
def test_the_job_systems_mail_wins_over_a_newer_one_from_the_employers_own_domain(desk, job_apply_home, theirs):
    r = _two(desk, job_apply_home, theirs)
    run(desk.applier._check_mail(r))
    assert desk.used == [(EMPLOYER, "482913")]


def test_a_turned_down_system_code_gives_way_to_the_employers_own(desk, job_apply_home, monkeypatch):
    r = _two(desk, job_apply_home, "Your verification code for your application is 771204")
    monkeypatch.setattr(pipeline, "_CODES_REFUSED", {pipeline._code_mark("482913")})
    monkeypatch.setattr(pipeline, "_code_spent", lambda job_id, sender, value, at: value == "482913")
    run(desk.applier._check_mail(r))
    assert desk.used == [(EMPLOYER, "771204")]


@pytest.mark.parametrize("words", [BANK, "Guest rewards: your one-time code is 771204",
                                   "Your billing verification code is 771204",
                                   "Use code 771204 to log in to your Example Fab Online account"])
def test_another_kind_of_accounts_code_is_passed_over_and_said(desk, job_apply_home, words):
    a, r = desk.applier, _two(desk, job_apply_home, words, system="")
    run(a._check_mail(r))
    assert desk.used == []
    why = a.mail_from_shown(r)[1]
    assert "another kind of account" in why and "771204" not in why and "Your code" not in why


@pytest.mark.parametrize("subject, words", [
    ("Example Fab Confirm Your Identity", "Your code is 771204"),
    ("Confirm Your Identity", "Your code is 771204. Sign in to your account to finish your job application."),
    ("Your code", "Sign in to your candidate account. Your verification code is 771204"),
])
def test_a_jobs_own_code_from_that_domain_still_goes_in(desk, job_apply_home, subject, words):
    r = _two(desk, job_apply_home, words, system="")
    desk.mail[0].subject = subject
    run(desk.applier._check_mail(r))
    assert desk.used == [(EMPLOYER, "771204")]


@pytest.mark.parametrize("found_in_spam", [True, False])
def test_the_inbox_looks_in_spam_for_the_systems_before_taking_the_employers(monkeypatch, found_in_spam):
    theirs = mailbox.Found("code", "771204", "examplefab.com", 1000.0)
    ours = mailbox.Found("code", "482913", "oracle.com", 900.0)
    monkeypatch.setattr(mailbox, "connect", lambda *a: (None, "imap.example.com"))
    monkeypatch.setattr(mailbox, "logout", lambda box: None)
    monkeypatch.setattr(mailbox, "junk_folder", lambda box: "Spam")
    monkeypatch.setattr(mailbox, "_scan", lambda box, folder, *a, **k:
                        theirs if folder == "INBOX" else (ours if found_in_spam else None))
    got = mailbox.search("someone@example.com", "pw", 0, {"oracle.com", "examplefab.com"}, "code",
                         own={"examplefab.com"})
    assert got.value == ("482913" if found_in_spam else "771204")


def test_after_a_domain_is_named_another_employers_code_is_still_passed_over(desk, job_apply_home):
    _own_senders(job_apply_home, onsemi="onsemi.com")
    a, r = desk.applier, desk.job(ORACLE, EMPLOYER)
    _waits(a, r)
    a.name_mail_domain(r.job_id, "examplefab.com")
    desk.mail.append(_message("oracle.com", "Your code is 482913", subject="onsemi Confirm Your Identity"))
    run(a._check_mail(r))
    assert desk.used == []


@pytest.mark.parametrize("theirs", [False, True])
def test_a_system_code_already_put_in_gives_way_to_the_jobs_own(desk, job_apply_home, monkeypatch, theirs):
    a, r = desk.applier, _two(desk, job_apply_home, "Your verification code for your application is 771204")
    old = next(m for m in desk.mail if "482913" in m.texts[0])
    monkeypatch.setattr(pipeline, "_MAIL_TAKEN", {("oracle.com", "482913", old.received): 999 if theirs else r.job_id})
    run(a._check_mail(r))
    assert desk.used == [(EMPLOYER, "771204")]


def test_a_workday_tenants_own_mail_domain_is_the_job_systems_not_the_employers(desk, job_apply_home):
    _own_senders(job_apply_home, Example_Fab="examplefab.com")
    a, r = desk.applier, desk.job(WORKDAY.format("examplefab"), EMPLOYER)
    _waits(a, r)
    desk.mail.append(_message("workday.examplefab.com", "Your verification code is 482913. Use it to sign in to your "
                              "Example Fab account.", subject="Verify your account"))
    run(a._check_mail(r))
    assert desk.used == [(EMPLOYER, "482913")]


@pytest.mark.parametrize("subject,words", [
    ("Your code", "Your one-time code is 771204 to sign in to your online banking. Privacy | Careers | Contact"),
    ("Your code", "Guest rewards: your one-time code is 771204. Terms and conditions apply."),
    ("Confirm your identity", "Use code 771204 to sign in to online banking."),
    ("Your code", "Your code is 771204 for your credit card application."),
    ("Your code", "Your code is 771204 for your application for a personal loan. It is your loan application."),
    ("Su c\u00f3digo", "Cuenta de cliente: your code 771204 para iniciar sesi\u00f3n en su cuenta."),
    ("Your code", "Rewards members: your code is 771204. Enjoy your stay. See you soon. Now hiring: careers here."),
])
def test_a_job_word_elsewhere_doesnt_make_another_accounts_code_a_jobs(subject, words):
    assert mailbox.other_account(subject, [words], "771204", "Example Fab")


@pytest.mark.parametrize("subject,words", [
    ("Your verification code", "Your verification code is 771204. Example Bank Talent Acquisition"),
    ("Verify your email", "Your verification code is 771204. Thank you, Example Bank"),
    ("Verify your email", "Your verification code is 771204 for your profile. Customer service 555."),
    ("Talent Community", "Your verification code is 771204 to sign in to your talent profile account"),
    ("Verify", "Your verification code is 771204 to continue with employment at Example Bank"),
])
def test_an_employer_named_like_an_account_still_gets_its_code_in(desk, job_apply_home, subject, words):
    _own_senders(job_apply_home, Example_Bank="examplebank.com")
    a, r = desk.applier, desk.job(ORACLE, "Example Bank")
    _waits(a, r)
    desk.mail.append(_message("examplebank.com", words, subject=subject))
    run(a._check_mail(r))
    assert desk.used == [("Example Bank", "771204")]


@pytest.mark.parametrize("sender, other", [("no-reply@careers.examplefab.com", False), ("jobs.examplefab.com", False),
                                           ("no-reply@examplefab.com", True), ("no-reply@myjobshop.example", True)])
def test_an_employers_careers_address_sends_a_jobs_code(sender, other):
    words = "Use the passcode below to sign in to your account.\n\n771204"
    assert mailbox.other_account("Your code", [words], "771204", "Example Fab", sender) is other


def test_a_code_found_as_its_sender_was_removed_isnt_typed(desk, job_apply_home, monkeypatch):
    a, r = desk.applier, _job(desk, job_apply_home)
    a.name_mail_domain(r.job_id, "examplefab.com")
    desk.mail.append(_message("examplefab.com", "Your verification code is 771204 for your application."))
    search = mailbox.search

    def removed_meanwhile(*args, **kwargs):
        found = search(*args, **kwargs)
        a.forget_mail_domain(r.job_id, "examplefab.com")
        return found
    monkeypatch.setattr(mailbox, "search", removed_meanwhile)
    run(a._check_mail(r))
    assert desk.used == [] and "removed" in r.mail_last, (desk.used, r.mail_last)


@pytest.mark.parametrize("said", [
    "yahoo.co.uk", "hotmail.co.uk", "live.co.uk", "outlook.fr", "gmx.de", "ymail.com", "comcast.net", "att.net",
    "cox.net", "verizon.net", "web.de", "mail.ru", "qq.com", "hey.com", "duck.com", "tutanota.com", "or.jp", "ne.jp",
    "go.jp", "edu.au", "gob.mx", "uk.com", "co.com", "k12.az.us", "github.io", "x.myshopify.com", "herokuapp.com",
    "sendgrid.com", "mailgun.net", "postmarkapp.com", "exacttarget.com", "constantcontact.com", "xn--gmal-nza.com",
    "mail.xn--e1afmkfd.com",
])
def test_more_of_what_anyone_can_send_from_is_never_taken(said):
    with pytest.raises(ValueError):
        pipeline_mail.named_domain(said, "corp.example")


def test_a_named_domain_can_be_removed_by_the_pages_own_key(desk, job_apply_home):
    a, r = desk.applier, _job(desk, job_apply_home)
    page = Desk(desk.srv)
    page.applier = a
    a.name_mail_domain(r.job_id, "examplefab.com")

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=page.app()), base_url="http://127.0.0.1") as c:
            async def card():
                state = (await c.get("/api/state", headers={"x-desk-token": page.token})).json()
                return next(x["run"] for x in state["listings"] + state["others"] if x.get("job_id") == r.job_id)
            before = await card()
            url, body = f"/api/job/{r.job_id}/mail_forget", {"domain": "examplefab.com"}
            link = await c.post(url, headers={"x-desk-token": page.link_key}, json=body)
            good = await c.post(url, headers={"x-desk-token": page.token}, json=body)
            return before, link, good, await card()

    before, link, good, after = run(go())
    assert (link.status_code, good.status_code) == (403, 200), good.text
    assert before["mail_named"] == ["examplefab.com"] and after["mail_named"] == []
    assert "examplefab.com" not in after["mail_from"] and pipeline_mail.given_domains() == {}


@pytest.mark.parametrize("name", ["Confidential", "Undisclosed", "Confidential Company"])
def test_nothing_is_kept_under_a_placeholder_employer_name(desk, job_apply_home, name):
    _own_senders(job_apply_home)
    a, r = desk.applier, desk.job(ORACLE, name)
    _waits(a, r)
    a.name_mail_domain(r.job_id, "examplefab.com")
    assert "examplefab.com" in a._mail_senders(r) and not (job_apply_home / "mail_from.json").exists()
    assert "examplefab.com" not in a._mail_senders(desk.job(ORACLE, name))


@pytest.mark.skipif(not browser_available(), reason="no browser")
def test_the_cards_remove_button_takes_a_named_domain_away(desk, job_apply_home):
    _own_senders(job_apply_home)
    a, r = desk.applier, desk.job(ORACLE, EMPLOYER)
    _waits(a, r)
    a.name_mail_domain(r.job_id, "examplefab.com")
    d = Desk(desk.srv)
    d.applier = a

    async def go():
        await d.start(port=0, open_browser=False)
        try:
            async with person_browser() as b:
                p = await b.new_page()
                await open_desk(p, d)
                await p.click("[data-mail-forget]")
                await p.wait_for_selector("[data-mail-forget]", state="detached")
        finally:
            await d.stop()

    run(go())
    assert pipeline_mail.given_domains() == {}

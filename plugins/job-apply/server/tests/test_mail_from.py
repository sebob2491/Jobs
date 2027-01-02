"""A job waiting for an emailed code says whose mail the desk looks for, and the person can say where theirs came from.
Made-up names only."""

# ruff: noqa: F811 (the desk fixture, imported from test_inbox_turn)
from __future__ import annotations


import httpx
import pytest

from test_inbox_turn import ORACLE, _message, _own_senders, _waits, desk  # noqa: F401 (desk: a fixture)
from conftest import browser_available, open_desk, person_browser
from test_pipeline import run

from job_apply import pipeline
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

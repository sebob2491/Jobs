"""Stops reported from real runs (0.4.108), each on a made-up page."""

import pytest
from conftest import browser_available, fixture_url, run
from test_pipeline import manage_accounts, saved_password, state, until

from job_apply import pipeline
from job_apply.pipeline import Applier

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser")


def _stopped(srv, monkeypatch, job_apply_home, url):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    saved_password(monkeypatch)
    manage_accounts(job_apply_home)
    job = srv.add_job(url=url, title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r
        finally:
            await applier.stop()

    return run(go())


def test_a_consent_to_the_account_itself_is_ticked(srv, monkeypatch, job_apply_home):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url("site/create-account-consent.html"))
    assert any(line.startswith("created your account on") for line in r.log), (r.reason, r.log)


def test_a_bare_consent_under_a_folded_hiring_statement_is_left_and_the_stop_says_what_it_covers(
        srv, monkeypatch, job_apply_home):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url("site/create-account-consent.html") + "?hiring")
    assert r.need == "sign_in" and not any(line.startswith("created your account") for line in r.log), r.log
    assert "drug and alcohol testing" in r.reason, r.reason


@pytest.mark.parametrize("label", [
    "I consent to give information and creation of the account with my email and password and to receive job alerts.",
    "I consent to creation of the account with my email and password, and to a drug test.",
    "I consent to give information to third parties and creation of the account with my email and password.",
])
def test_a_consent_that_says_more_than_the_account_is_the_persons(label):
    box = {"id": "a", "kind": "checkbox", "label": label, "value": False}
    assert pipeline._terms_boxes({"fields": [box]}) == []


def test_the_sites_error_page_under_a_headers_sign_in_is_its_error(srv, monkeypatch, job_apply_home):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url("site/went-wrong-sign-in-header.html"))
    assert r.code == "site_went_wrong", (r.code, r.reason, r.log)
    assert sum("asked for the page to be refreshed, so I reloaded it" in line for line in r.log) == 1, r.log


def test_the_sites_error_after_a_check_is_not_loaded_again(srv, monkeypatch, job_apply_home):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    saved_password(monkeypatch)
    manage_accounts(job_apply_home)
    job = srv.add_job(url=fixture_url("site/went-wrong-sign-in-header.html") + "?check", title="FSE",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status == "needs_you", about=state(r))
            assert r.need == "bot_check", (r.code, r.reason)
            await r.page.click("#human")  # the person passes it
            await until(lambda: r.status == "needs_you" and r.need != "bot_check", about=state(r))
            return r, await r.page.evaluate("() => Number(localStorage.getItem('loads'))")
        finally:
            await applier.stop()

    r, loads = run(go())
    assert loads == 1, (loads, r.log)
    assert r.code == "site_blocks" and r.no_retry, (r.code, r.reason)
    assert "error after its check" in r.reason and "later" in r.reason, r.reason

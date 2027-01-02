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

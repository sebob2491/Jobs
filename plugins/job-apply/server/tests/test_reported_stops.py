"""Stops reported from real runs (0.4.108), each on a made-up page."""

import pytest
from conftest import browser_available, fixture_url, run
from test_pipeline import manage_accounts, saved_password, state, until

from job_apply import browser, pipeline
from job_apply.autofill import resolve_field
from job_apply.config import Profile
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


CONSENT = "site/create-account-consent.html"


@pytest.mark.parametrize("query", ["", "?label=bare", "?label=home"])
def test_a_consent_to_the_account_alone_is_ticked_and_said(srv, monkeypatch, job_apply_home, query):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url(CONSENT) + query)
    assert any("after ticking \u201cI " in line for line in r.log), (r.reason, r.log)
    assert any(line.startswith("created your account") for line in r.log), (r.reason, r.log)
    assert any(a["what"] == "account box" for a in r.agreed), r.agreed


def _ticks(srv, url, before=None):
    """The account boxes of a page the desk would tick."""
    applier = Applier(srv)

    async def go():
        await srv.browser.goto(url)
        data = await srv.inspect_form(include_dropdown_options=False)
        if before:
            before()
        return await applier._said_terms(pipeline._terms_boxes(data), names=("FSE", "Example Fab"))

    return run(go())


@pytest.mark.parametrize("label", ["", "bare", "home"])
def test_a_consent_to_the_account_is_ticked_on_a_page_that_says_no_more(srv, job_apply_home, label):
    manage_accounts(job_apply_home)
    assert len(_ticks(srv, fixture_url(CONSENT) + f"?label={label}")) == 1


@pytest.mark.parametrize("also", ["below", "texts", "arbitration", "share", "drug", "link"])
@pytest.mark.parametrize("label", ["", "bare", "home"])
def test_a_consent_on_a_page_that_says_more_is_the_persons(srv, job_apply_home, label, also):
    manage_accounts(job_apply_home)
    assert _ticks(srv, fixture_url(CONSENT) + f"?label={label}&also={also}") == []


@pytest.mark.parametrize("label", ["", "bare", "home"])
def test_a_consent_on_a_page_whose_words_cant_be_read_is_the_persons(srv, monkeypatch, job_apply_home, label):
    manage_accounts(job_apply_home)

    async def unread(max_chars):
        raise RuntimeError("a frame whose words don't come")

    assert _ticks(srv, fixture_url(CONSENT) + f"?label={label}",
                  lambda: monkeypatch.setattr(srv.browser, "all_words", unread)) == []


@pytest.mark.parametrize("setting", ["_may_accept_notices", "_may_manage_accounts"])
@pytest.mark.parametrize("label", ["", "bare", "home"])
def test_a_consent_to_the_account_needs_both_settings(srv, monkeypatch, job_apply_home, label, setting):
    manage_accounts(job_apply_home)
    monkeypatch.setattr(pipeline, setting, lambda: False)
    assert _ticks(srv, fixture_url(CONSENT) + f"?label={label}") == []


def test_the_card_says_only_what_is_near_a_bare_consent_and_not_unrelated_folded_parts(
        srv, monkeypatch, job_apply_home):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url("site/create-account-consent.html") + "?cookies")
    assert r.need == "sign_in" and "words near its box" in r.reason, r.reason
    assert "covers" not in r.reason and "cookies" not in r.reason, r.reason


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


def _filled(srv, monkeypatch, job_apply_home, page, read):
    """The desk's run of a fixture to its stop, and what `read` finds in the page then."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    name, mark, query = page.partition("?")
    job = srv.add_job(url=fixture_url(name) + mark + query, title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, await r.page.evaluate(read)
        finally:
            await applier.stop()

    return run(go())


def test_sponsorship_defined_in_the_question_is_answered(srv, monkeypatch, job_apply_home):
    r, value = _filled(srv, monkeypatch, job_apply_home, "site/oracle-sponsorship-defined.html", "() => q.value")
    assert value == "No", (value, r.reason, r.log)


MEANS = "Will you now or in the future require sponsorship? By sponsorship we mean an employer filing for a work visa "


@pytest.mark.parametrize("label", [
    MEANS + "on your behalf, so that you are authorized to work in the U.S.",
    MEANS + "on your behalf, or a petition to obtain or maintain your work authorization, such as H-1B.",
])
def test_a_definition_saying_what_the_visa_is_for_is_the_same_question(label):
    assert _sponsors(label) is not None


@pytest.mark.parametrize("label", [
    MEANS + "on your behalf. Are you authorized to work in the U.S.?",
    MEANS + "for you or your family members.",
    MEANS + "on your behalf or your spouse's, so that you are authorized to work.",
    MEANS + "on your behalf, to extend your work authorization. Include any dependents who need a visa.",
    MEANS + "on your behalf, so that you are authorized to work. Select No if you will need sponsorship.",
    MEANS + "on your behalf, to maintain your work authorization. Answer Yes if you are on OPT or CPT.",
    MEANS + "on your behalf, to maintain your work authorization. Indicate Yes if you are on OPT.",
])
def test_a_sponsorship_question_that_may_ask_something_else_is_left(label):
    assert _sponsors(label) is None


def _sponsors(label):
    profile = Profile({"work_authorization": {"requires_sponsorship": False, "authorized_to_work_us": True}})
    return resolve_field({"kind": "combobox", "label": label, "id": "x", "required": True}, profile, {}, 1)


def test_a_cascading_state_list_that_comes_late_is_waited_for(srv, monkeypatch, job_apply_home):
    for name, wait in (("COMBO_OPEN_WAIT", 900), ("PICK_OPEN_WAIT", 2500), ("PICK_LIST_WAIT", 10000),
                       ("LIST_FILTER_WAIT", 2500), ("LIST_SEARCH_WAIT", 3000)):
        monkeypatch.setattr(browser, name, wait)  # (production's: the list comes late)
    r, value = _filled(srv, monkeypatch, job_apply_home, "site/sf-cascading-state.html",
                       "() => document.getElementById('state').value")
    assert value == "Arizona", (value, r.reason, r.questions, r.log)


@pytest.mark.parametrize("query", ["", "?never"])
def test_a_phone_the_page_refused_without_naming_its_box_is_typed_once_more(srv, monkeypatch, job_apply_home, query):
    r = _stopped(srv, monkeypatch, job_apply_home, fixture_url("site/oracle-phone-refused.html") + query)
    assert sum("typed your phone number again" in line for line in r.log) == 1, r.log
    assert (r.code == "step_not_saved") is bool(query), (r.code, r.reason, r.log)  # (refused again: theirs)


def _late_list(monkeypatch):
    for name, wait in (("COMBO_OPEN_WAIT", 900), ("PICK_OPEN_WAIT", 2500), ("PICK_LIST_WAIT", 10000),
                       ("LIST_FILTER_WAIT", 2500), ("LIST_SEARCH_WAIT", 3000)):
        monkeypatch.setattr(browser, name, wait)  # (production's: the list comes late)


@pytest.mark.parametrize("ms", [1, 5000])
def test_a_state_listed_only_once_its_name_is_typed_is_picked(srv, monkeypatch, job_apply_home, ms):
    _late_list(monkeypatch)
    r, value = _filled(srv, monkeypatch, job_apply_home, f"site/sf-cascading-state.html?paged&ms={ms}",
                       "() => document.getElementById('state').value")
    assert value == "Arizona" and r.status == "ready", (value, r.status, r.reason, r.questions, r.log)


def test_a_value_put_in_the_box_while_its_list_loads_is_left(srv, monkeypatch, job_apply_home):
    _late_list(monkeypatch)
    r, value = _filled(srv, monkeypatch, job_apply_home, "site/sf-cascading-state.html?set=Alaska",
                       "() => document.getElementById('state').value")
    assert value == "Alaska", (value, r.status, r.reason, r.questions, r.log)


@pytest.mark.parametrize("page", [
    '<a href="step1.html">Apply now</a>',
    '<button type="button">Sign in with email</button>',
])
def test_a_failed_widget_on_a_page_with_a_way_on_is_not_the_sites_error(srv, monkeypatch, job_apply_home, page):
    url = fixture_url("site/went-wrong-widget.html") + ("?signin" if "Sign in" in page else "")
    r = _stopped(srv, monkeypatch, job_apply_home, url)
    assert r.code != "site_went_wrong", (r.code, r.reason, r.log)
    assert not any("asked for the page to be refreshed" in line for line in r.log), r.log


def test_after_a_restart_the_error_after_a_check_is_still_not_loaded_again(srv, monkeypatch, job_apply_home):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    saved_password(monkeypatch)
    manage_accounts(job_apply_home)
    job = srv.add_job(url=fixture_url("site/went-wrong-sign-in-header.html") + "?check&once", title="FSE",
                      company="Example Fab")["job"]
    first, second = Applier(srv), Applier(srv)
    loads = "() => Number(localStorage.getItem('loads'))"

    async def go():
        first.start()
        try:
            r = first.enqueue(job["id"])
            await until(lambda: r.status == "needs_you", about=state(r))
            await r.page.click("#human")  # the person passes it: the site doesn't ask again
            await until(lambda: r.status == "needs_you" and r.need != "bot_check", about=state(r))
            before = await r.page.evaluate(loads)
        finally:
            await first.stop()
        second.start()  # the desk restarted
        try:
            r = second.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, before, await r.page.evaluate(loads)
        finally:
            await second.stop()

    r, before, after = run(go())
    assert after == before + 1, (before, after, r.log)  # (its own opening, and no reload)
    assert r.code == "site_blocks" and r.no_retry, (r.code, r.reason)
    assert "reload" in r.reason and "desk's browser window" in r.reason, r.reason


def test_a_captchas_stop_is_a_check_met_and_kept(srv):
    job = srv.add_job(url="https://jobs.example.com/1", title="FSE", company="Example Fab")["job"]
    r = pipeline.Run(job["id"])
    Applier(srv)._pause(r, "captcha", "a CAPTCHA", code="captcha")
    again = pipeline.Run(job["id"])
    pipeline._restore_asked_once(srv, again)
    assert again.met_check

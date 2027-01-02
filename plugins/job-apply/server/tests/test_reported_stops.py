"""Stops reported from real runs (0.4.108), each on a made-up page."""

import json
import re
from pathlib import Path

import pytest
import yaml
from conftest import browser_available, fixture_url, run
from test_pipeline import inbox_with_code, manage_accounts, saved_password, state, until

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
        return await applier._said_terms(pipeline._terms_boxes(data))

    return run(go())


@pytest.mark.parametrize("label", ["", "bare", "home"])
def test_a_consent_to_the_account_is_ticked_on_a_page_that_says_no_more(srv, job_apply_home, label):
    manage_accounts(job_apply_home)
    assert len(_ticks(srv, fixture_url(CONSENT) + f"?label={label}")) == 1


@pytest.mark.parametrize("also", ["below", "texts", "arbitration", "share", "drug", "link"])
@pytest.mark.parametrize("label", ["", "bare"])
def test_a_consent_on_a_page_that_says_more_is_the_persons(srv, job_apply_home, label, also):
    manage_accounts(job_apply_home)
    assert _ticks(srv, fixture_url(CONSENT) + f"?label={label}&also={also}") == []


@pytest.mark.parametrize("also", ["texts", "arbitration"])
def test_a_candidate_home_box_over_a_folded_sign_up_or_waiver_is_the_persons(srv, job_apply_home, also):
    manage_accounts(job_apply_home)
    assert _ticks(srv, fixture_url(CONSENT) + f"?label=home&also={also}") == []


def test_a_candidate_home_box_needs_only_manage_accounts_and_passes_a_privacy_line(srv, monkeypatch, job_apply_home):
    manage_accounts(job_apply_home)
    monkeypatch.setattr(pipeline, "_may_accept_notices", lambda: False)
    assert len(_ticks(srv, fixture_url(CONSENT) + "?label=home&also=privacy")) == 1


HIDDEN = "By ticking this box you agree to receive marketing emails."
MORE = {
    "spanish": "<p>Al crear una cuenta, acepta recibir ofertas y compartir sus datos con terceros.</p>",
    "japanese": "<p>\u30a2\u30ab\u30a6\u30f3\u30c8</p>",
    "cookie_mix": "<p>We use cookies and share your details with partner companies.</p>",
    "passed_on": "<p>Your details are passed on to staffing agencies and our partner companies.</p>",
    "hear": "<p>With an account you will hear from us about new roles.</p>",
    "arbitrator": "<p>You understand that claims go to an arbitrator.</p>",
    "privacy_line": "<p>By creating an account you agree to our Privacy Policy.</p>",
    "link": '<a href="x.html">Learn more</a>',
    "link_of_account_words": '<a href="x.html">Account information</a>',
    "picture_link": '<a href="x.html" aria-label="Terms"><svg width="16" height="16"></svg></a>',
    "tooltip": f'<span title="{HIDDEN}">?</span>',
    "picture_words": f'<img alt="{HIDDEN}" width="300" height="40" src="data:,">',
    "fold": f'<button type="button" aria-expanded="false">Account information</button><div hidden>{HIDDEN}</div>',
    "read_only": "<textarea readonly>We share details</textarea>",
    "footer": "<footer><p>By creating an account you agree that we share your details.</p></footer>",
    "nav": '<div role="navigation"><p>By creating an account you agree to share your details.</p></div>',
    "workday_header": '<div data-automation-id="header">By ticking the box you agree to text messages.</div>',
    "foot_passed": "<footer><p>Your details are passed on to staffing agencies when you have an account.</p></footer>",
    "foot_contact": "<footer><p>We will contact you about future jobs when you create an account.</p></footer>",
    "foot_german": "<footer><p>Mit einem Konto geben wir Ihre Daten an Personalvermittler weiter.</p></footer>",
    "foot_spanish": "<footer><p>Con una cuenta le escribiremos sobre otros puestos.</p></footer>",
    "cookie_passes_on": "<p>We use cookies and pass your details on to staffing agencies.</p>",
    "cookie_line": "<p>We use cookies to remember your language.</p>",
    # (undrawn, inside the form: a hover "?" tip)
    "hover_tip": f'<span tabindex="0">?</span><span style="display:none">{HIDDEN}</span>',
    "contact_tip": '<span style="display:none">We will contact you about other jobs and pass your details on.</span>',
    "spanish_tip": '<span style="display:none">Al marcar acepta recibir ofertas.</span>',
    "foot_link": '<footer><a href="#">We will contact you about future jobs</a></footer>',
    "foot_link_passed": '<footer><a href="#">Your details are passed on to staffing agencies</a></footer>',
    "foot_link_spanish": '<footer><a href="#">Con una cuenta le escribiremos sobre otros puestos</a></footer>',
    "foot_links": '<footer><a href="#">We may contact you </a><a href="#">about future jobs</a></footer>',
    "foot_copyright": "<footer><p>\u00a9 2026 Example. Details are passed on to staffing agencies.</p></footer>",
    "foot_copyright_news": "<footer><p>\u00a9 2026 Example Fab. News goes to all.</p></footer>",
    "unseen_tip": '<span style="visibility:hidden">Your details are shared with our partners.</span>',
}


def _page(tmp_path, label, below):
    foot = below if below.startswith("<footer>") else ""  # (a site's foot, after its form)
    page = tmp_path / "account.html"
    page.write_text(
        '<!doctype html><meta charset="utf-8"><h2>Create Account</h2><form><label for="e">Email Address</label><br>'
        '<input id="e" type="email"><br><label for="p">Password</label><br><input id="p" type="password"><br>'
        f'<input type="checkbox" id="b"><label for="b">{label}</label>{"" if foot else below}<br>'
        f'<button type="submit">Create Account</button></form>{foot}', encoding="utf-8")
    return page.as_uri()


OWN = "I consent to give information and creation of the account with my email and password."


@pytest.mark.parametrize("more", sorted(MORE))
@pytest.mark.parametrize("label", [OWN, "I consent"])
def test_any_line_but_the_accounts_and_any_other_link_or_fold_leaves_it(srv, job_apply_home, tmp_path, label, more):
    manage_accounts(job_apply_home)
    assert _ticks(srv, _page(tmp_path, label, MORE[more])) == []


@pytest.mark.parametrize("below", [
    "", '<p>Already have an account? <a href="in.html">Sign In</a></p><a href="f.html">Forgot your password?</a>',
    "<footer>Careers. All rights reserved.</footer>",
    '<footer>Careers. All rights reserved.<br><a href="p.html">Privacy Notice</a>'
    '<br>Follow Us<br>\u00a9 2026 Example</footer>',
    '<script>var t = "you agree to share";</script><span style="display:none">Loading</span>'])
@pytest.mark.parametrize("label", [OWN, "I consent"])
def test_the_known_links_and_a_plain_foot_are_passed(srv, job_apply_home, tmp_path, label, below):
    manage_accounts(job_apply_home)
    assert len(_ticks(srv, _page(tmp_path, label, below))) == 1


@pytest.mark.parametrize("label", [OWN, "I consent"])
def test_a_captured_workday_create_account_is_ticked_past_its_header(srv, job_apply_home, tmp_path, label):
    manage_accounts(job_apply_home)
    captured = (Path(__file__).parent / "fixtures/live/live-intel.html").read_text(encoding="utf-8")
    at = re.search(r'<[^>]*data-automation-id="click_filter"', captured).start()
    page = tmp_path / "intel.html"
    page.write_text(f'{captured[:at]}<input type="checkbox" id="zzb"><label for="zzb">{label}</label>{captured[at:]}',
                    encoding="utf-8")
    # (its header: the site's name, and a menu's links run together on one line)
    assert len(_ticks(srv, page.as_uri())) == 1


def test_only_whole_links_and_a_sites_name_are_left_out_of_a_header():
    from job_apply.review_check import without_chrome

    links = ["Life at Example", "Search for Jobs"]
    for line, left in (("Life at ExampleSearch for Jobs", ""), ("Example Fab Careers", ""),
                       ("Life at Example and your details go to agencies", None),
                       ("We keep you posted on new Jobs", None),
                       ("Life at ExampleSearch", None)):
        said = without_chrome(f"{line}\nCreate Account", [line], [], links).split("\n")
        assert (line in said) is (left is None), (line, said)


@pytest.mark.parametrize("label", ["", "bare"])
def test_words_added_before_the_press_leave_the_box_unticked(srv, monkeypatch, job_apply_home, label):
    r, ticked = _filled(srv, monkeypatch, job_apply_home, f"{CONSENT}?label={label}&also=late",
                        "() => document.getElementById('input-7').checked")
    assert not ticked and r.need == "sign_in", (r.reason, r.log)
    assert not any(line.startswith("created your account") for line in r.log), r.log


@pytest.mark.parametrize("stuck", [False, True])
def test_the_card_says_the_box_was_unticked_only_where_it_was(srv, monkeypatch, job_apply_home, stuck):
    fill = srv.fill_form

    async def refused(fields):
        if stuck and any(f["value"] is False for f in fields):
            return {"ok": False}
        return await fill(fields)

    monkeypatch.setattr(srv, "fill_form", refused)
    r, ticked = _filled(srv, monkeypatch, job_apply_home, f"{CONSENT}?label=bare&also=late",
                        "() => document.getElementById('input-7').checked")
    assert ticked is stuck and r.need == "sign_in", (r.reason, r.log)
    assert ("I unticked it" in r.reason) is not stuck, r.reason
    assert ("untick it yourself" in r.reason) is stuck, r.reason
    assert not any(a["what"] == "account box" for a in r.agreed), r.agreed


def test_a_consent_step_that_says_more_after_the_tick_is_unticked_and_not_kept(
        srv, monkeypatch, job_apply_home, tmp_path):
    manage_accounts(job_apply_home)
    inbox_with_code(monkeypatch)
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    html = (Path(__file__).parent / "fixtures/site/eightfold-create-account.html").read_text(encoding="utf-8")
    html = re.sub(r'<a href="privacy.html"[^>]*>(.*?)</a>', r"\1", html)
    html = re.sub(r"I have read and agree to the (<a[^>]*>)?Privacy Policy(</a>)?", "I consent", html)
    html = html.replace("<span>(Opens in new window)</span>", "").replace(">Submit<", ">Create Account<")
    html = html.replace('aria-label="Close candidate authentication modal"', "").replace(' title="Authentication"', "")
    html = html.replace("Please review before continuing", "Create Account").replace("</body>", (
        '<script>document.addEventListener("change", (e) => { if (e.target.type !== "checkbox" || window.zz) return;'
        'window.zz = 1; const p = document.createElement("p"); p.textContent = "By ticking this box you agree to '
        'share your details."; e.target.parentElement.after(p); });</script></body>'))
    page = tmp_path / "eightfold.html"
    page.write_text(html, encoding="utf-8")
    job = srv.add_job(url=page.as_uri(), title="FSE", company="Example Corp")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, await r.page.evaluate("() => document.getElementById('consent-checkbox').checked")
        finally:
            await applier.stop()

    r, ticked = run(go())
    assert ticked is False and "I unticked it" in r.reason, (ticked, r.reason, r.log)
    assert not r.agreed, r.agreed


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
    if "account" in page:
        saved_password(monkeypatch)
        manage_accounts(job_apply_home)
    name, mark, query = page.partition("?")
    job = srv.add_job(url=fixture_url(name) + mark + query, title="FSE", company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            json.dumps(r.public())  # (what the desk's page is sent: a thing JSON can't write stops the whole page)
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


@pytest.mark.parametrize("query, shown", [("", "4805550123"), ("?intl", "+14805550123"), ("?never", None),
                                          ("?theirs=602-555-0188", "602-555-0188")])
def test_a_refused_phone_is_typed_the_other_way_though_the_card_has_questions(srv, monkeypatch, job_apply_home,
                                                                             query, shown):
    """A desk's stop on "Apply With LinkedIn" (0.4.112): the card asked the page's questions first, and "Phone Number*
    Invalid Phone Number" was never looked at. The card says too what else the page marks wrong."""
    r, value = _filled(srv, monkeypatch, job_apply_home, "site/phone-and-questions.html" + query,
                       "() => document.getElementById('ph').value")
    assert r.status == "needs_you" and r.code == "questions", (r.status, r.code, r.reason, r.log)
    assert sum("typed your phone number again" in line for line in r.log) == (query != "?theirs=602-555-0188"), r.log
    if shown:
        assert value == shown, (value, r.log)
    assert "The page also marks as wrong" in r.reason and "Badge number" in r.reason, r.reason
    assert "is not a valid badge" not in r.reason and "Q7-2231" not in r.reason, r.reason  # (it shows the value)
    assert ("Invalid Phone Number" in r.reason) is (query in ("?never", "?theirs=602-555-0188")), r.reason


@pytest.mark.parametrize("query", ["?mask&quiet", "?mask", "?mask&theirs=(480) 555-0123"])
def test_a_number_with_its_code_is_never_left_cut_short_by_the_boxs_mask(srv, monkeypatch, job_apply_home, query):
    """A profile's "+1 480-555-0123" in a box that writes ten digits as (###) ###-#### became (148) 055-50..,
    another number, whether or not the page said a word."""
    path = Path(job_apply_home) / "profile.yaml"
    prof = yaml.safe_load(path.read_text(encoding="utf-8"))
    prof["personal"]["phone"] = "+1 480-555-0123"
    path.write_text(yaml.safe_dump(prof), encoding="utf-8")
    r, value = _filled(srv, monkeypatch, job_apply_home, "site/phone-and-questions.html" + query,
                       "() => document.getElementById('ph').value")
    assert value == "(480) 555-0123", (value, r.log)


def test_a_number_the_mask_cuts_again_after_a_reload_is_put_right_again(srv, monkeypatch, job_apply_home):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    path = Path(job_apply_home) / "profile.yaml"
    prof = yaml.safe_load(path.read_text(encoding="utf-8"))
    prof["personal"]["phone"] = "+1 480-555-0123"
    path.write_text(yaml.safe_dump(prof), encoding="utf-8")
    job = srv.add_job(url=fixture_url("site/phone-and-questions.html") + "?mask&quiet", title="FSE",
                      company="Example Fab")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            await r.page.reload()
            applier.resume(job["id"])
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, await r.page.evaluate("() => document.getElementById('ph').value")
        finally:
            await applier.stop()

    r, value = run(go())
    assert value == "(480) 555-0123", (value, r.log)


def _phone_of(phone, code=None):
    from job_apply.config import Profile
    return Profile({"personal": {"phone": phone, **({"phone_country_code": code} if code else {})}})


@pytest.mark.parametrize("phone, code, shown, international, other", [
    # (a number written with its "+" is only ever that "+" and its own digits)
    ("+44 20 7946 0958", None, "+44 20 7946 0958", True, "+442079460958"),
    ("+44 20 7946 0958", None, "+44 20 7946 0958", False, "+442079460958"),
    ("+44 20 7946 0958", "+44", "20 7946 0958", True, "+442079460958"),
    ("480-555-0123", None, "+1 480-555-0123", False, "+14805550123"),
    ("+44 20 7946 0958", "+44", "20 7946 0958", False, "+442079460958"),
    # (shown without its code, in a box that doesn't take one; cut short by the box: its code goes)
    ("+1 480-555-0123", None, "(480) 555-0123", False, "4805550123"),
    ("+1 480-555-0123", None, "(480) 555-0123", True, "+14805550123"),
    ("+1 480-555-0123", None, "(148) 055-50" "12", False, "4805550123"),
    # (no code is added before a trunk 0, nor to a US number that hasn't ten digits)
    ("020 7946 0958", "+44", "020 7946 0958", True, None),
    ("020 7946 0958", "+44", "020 7946 0958", False, "02079460958"),
    ("555-0123", None, "555-0123", True, None),
    ("480-555-0123", None, "480-555-0123", True, "+14805550123"),
])
def test_a_phone_typed_the_other_way_is_never_another_number(phone, code, shown, international, other):
    from job_apply.autofill import phone_other_way
    assert phone_other_way(shown, _phone_of(phone, code), international) == other


_PH = {"id": "p", "kind": "text", "label": "Phone Number*", "value": "480-555-0123", "invalid": True}


@pytest.mark.parametrize("box", [
    {"label": "Phone", "section": "Emergency Contact"},
    {"label": "Phone", "section": "Reference 1", "whose": "Reference 1"},
    {"label": "Phone", "whose": "Reference 1"}, {"label": "Supervisor phone", "section": "Work Experience 1"},
    {"label": "Phone", "section": "Work Experience 1"}, {"label": "Phone", "section": "Employment History"},
    {"label": "Supervisor phone"}, {"label": "Employer Phone"}])
def test_a_refused_phone_is_never_typed_into_another_persons_box(box):
    from job_apply.pipeline import _phone_retries
    for written in (False, True):
        assert _phone_retries({"fields": [{**_PH, **box}]}, _phone_of("480-555-0123"), as_written=written) == {}
    assert _phone_retries({"fields": [_PH]}, _phone_of("480-555-0123")) == {"p": "4805550123"}


@pytest.mark.parametrize("label, value", [("Contact Number*", "480-555-0123"),
                                          ("Phone (including country code)", "+1 480-555-0123")])
def test_after_next_any_box_holding_the_number_as_written_is_typed_again(label, value):
    from job_apply.pipeline import _phone_retries
    got = _phone_retries({"fields": [{**_PH, "label": label, "value": value}]}, _phone_of("480-555-0123"),
                         as_written=True)
    assert got == {"p": re.sub(r"[^\d+]", "", value)}


def test_a_number_said_to_be_taken_is_not_typed_again_and_the_log_says_what_the_page_said():
    from job_apply.pipeline import _phone_retries
    prof = _phone_of("480-555-0123")
    assert _phone_retries({"fields": [_PH], "errors": ["This phone number is already in use"]}, prof) == {}
    named: set = set()
    _phone_retries({"fields": [_PH], "errors": ["Phone Number is required"]}, prof, said_invalid=named)
    assert not named
    _phone_retries({"fields": [_PH], "errors": ["Invalid Phone Number"]}, prof, said_invalid=named)
    assert named == {"p"}


def _wrong(label, value, said, **more):
    from job_apply.pipeline import _marked_wrong_said
    box = {"id": "b", "kind": "text", "label": label, "value": value, "invalid": True, **more}
    return _marked_wrong_said({"fields": [box], "errors": [said] if said else []}, set())


@pytest.mark.parametrize("label, value, said, kept_out", [
    ("Social Security Number", "123456789", "Social Security Number 123-45-6789 is not valid", "6789"),
    ("Passport number", "", "Passport number XKQ is not valid", "XKQ"),
    ("Pay wanted now", "52000", "Pay wanted now: $52,000 is not valid", "52,000"),
    ("Birthplace", "Ng", "Birthplace Ng is not a place", "Ng"),
    ("Email address", "bob.x@example.com", "Email address bob.x is not valid at example.com", "bob"),
    ("Gender Female", "Female", "", "Female"),
    ("PIN", "", "PIN abc is not valid", "abc"),
])
def test_what_else_is_marked_wrong_shows_no_boxs_answer(label, value, said, kept_out):
    text = _wrong(label, value, said)
    assert "The page also marks as wrong" in text and kept_out not in text, text


def test_a_message_that_shows_nothing_of_a_boxs_answer_is_still_quoted():
    assert "Enter a real place" in _wrong("Birthplace", "Ng", "Enter a real place for Birthplace")
    assert "Enter" not in _wrong("Token", "", "Enter a real Token", secret=True)

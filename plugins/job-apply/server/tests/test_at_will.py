"""A statement that employment is at will no longer stops an application (the owner's call, Jan 1 2027): with
settings.accept_notices the desk takes a plain one as it does the terms it stands with. Every other agreement beside it,
and the statement with the setting off, stays the person's."""

import html
import json
import re
import time
import urllib.parse
from pathlib import Path

import pytest

from job_apply import config, never, pipeline, review_check
from job_apply.desk import Desk
from job_apply.formjs import Unopened
from job_apply.pipeline import Applier

from conftest import fixture_url, person_browser
from test_pages_looked_over import _TICK, box_page, goes_through, quick, state, stored, until  # noqa: F401 (quick: a fixture)
from test_pipeline import TRUTH, TRUTH_WORDS, notice_settings, run as run_loop

pytestmark = pytest.mark.usefixtures("quick")

# Albertsons' card, as the owner was shown it
ALBERTSONS = (
    "I understand that if I am employed by the Company, my employment is at will and for no specific term unless "
    "otherwise provided by an applicable collective bargaining agreement or written employment agreement "
    "executed by the CEO or his/her designee.")
TERMS = "I agree with the Terms and Conditions and Applicant Privacy Notice"
PLAIN = [
    ALBERTSONS,
    "Employment with Example Fab is at will and may be terminated at any time, with or without cause.",
    "I understand that my employment is for no definite period and may be ended at any time, with or without notice.",
    "All employees are employed at-will and employment may be terminated either by the employee or by the Company, "
    "at any time and for any reason.",
    "I understand that my employment and compensation can be terminated, with or without cause, and with or without "
    "notice, at any time, at the option of either the Company or myself.",
    "Nothing in this application creates a contract of employment for any definite period.",
    "I have read and understand that my employment with Acme Foods, LLC will remain at will.",
    "Example Fab is an at-will employer and employment may be ended at any time.",
]
# What stays the person's, each a sentence that stands beside an at-will line
THEIRS = {
    "arbitration": "Any dispute is decided by binding arbitration.",
    "jury": "I waive my right to a jury trial.",
    "class": "I agree to bring claims only in my individual capacity and not in a class action.",
    "release": "I release the Company from all liability for giving this information.",
    "non-compete": "I agree not to compete with the Company for one year after I leave.",
    "confidentiality": "I agree to keep all Company information confidential during and after my employment.",
    "secrets": "Employees will not disclose trade secrets.",
    "inventions": "All inventions made by employees belong to the Company.",
    "pay cut": "The Company may reduce my wages at any time.",
    "deductions": "The cost of uniforms is deducted from the final paycheck.",
    "repayment": "Employees who leave within one year repay the cost of training.",
    "job terms": "I accept the terms and conditions of my employment.",
    "contract": "I have read and agree to the Employment Agreement.",
    "schedule": "I agree to work every Sunday and holiday.",
    "sign-up": "You will be added to our mailing list and receive our newsletter.",
    "marketing": "You agree to receive marketing from the Company.",
    "texts": "You agree to receive text messages from the Company.",
    "calls": "You will receive automated calls at this number.",
    "job alerts": "You will receive job alerts by email.",
    "talent": "You will join our Talent Community.",
    "credit": "I authorize the Company to obtain a consumer credit report about me.",
    "sharing": "You agree that the Company may share my details with its affiliates.",
}


def plan(**query):
    return "atwill&" + urllib.parse.urlencode(query)


def test_albertsons_terms_are_taken_and_the_application_sent(srv):
    """The box itself, and a review page that says sending takes the same: filled, looked over and sent."""
    r, sent = goes_through(srv, plan(closing=f"By submitting this application, {ALBERTSONS}"))
    assert r.status == "submitted", (r.status, r.reason, r.look_at, r.log)
    assert sent["tc"] == "Yes", sent
    assert any(line.startswith("picked \u201cYes\u201d for \u201cI agree with the Terms") and "accept_notices" in line
               for line in r.log), r.log
    [agreed] = [a for a in r.agreed if a["what"] == "attestation"]
    assert "my employment is at will" in agreed["words"], agreed


def test_with_the_setting_off_it_is_asked_as_before(srv, job_apply_home):
    notice_settings(job_apply_home, accept_notices=False)
    r, sent = goes_through(srv, plan())
    assert sent is None and (r.status, r.need) == ("needs_you", "questions"), (r.reason, r.log)
    assert [q["label"].rstrip(" *") for q in r.questions] == [TERMS] and r.agreed == [], r.questions


def test_with_the_setting_off_a_send_that_takes_it_waits_for_the_person(srv, job_apply_home):
    notice_settings(job_apply_home, accept_notices=False)
    page = f"By submitting this application, {ALBERTSONS}"
    from job_apply import pipeline_sending

    assert "at will" in pipeline_sending._applying_agrees(page, [])
    notice_settings(job_apply_home, accept_notices=True)
    assert pipeline_sending._applying_agrees(page, []) == ""


@pytest.mark.parametrize("words", PLAIN)
def test_a_plain_at_will_statement_over_the_terms_is_taken(srv, words):
    for page in (f"<p>{words}</p>" + _TICK.format(TERMS),
                 f"<p>{words}</p>" + _TICK.format("I agree to the Terms and Conditions"),
                 _TICK.format(f"{words} I understand and agree.")):
        r, left, ticked = box_page(srv, page)
        assert ticked and left == [], (page, left)


@pytest.mark.parametrize("kind", THEIRS)
def test_what_stands_beside_it_is_still_the_persons(srv, kind):
    """In a sentence of its own after the statement and before it, in the box's own words, and in a statement of its."""
    words = THEIRS[kind]
    for page in (f"<p>{ALBERTSONS} {words}</p>" + _TICK.format(TERMS),
                 f"<p>{words}</p><p>{ALBERTSONS}</p>" + _TICK.format(TERMS),
                 f"<p>{ALBERTSONS}</p><p>{words}</p>" + _TICK.format("I understand and agree"),
                 _TICK.format(f"{ALBERTSONS} {words}")):
        r, left, ticked = box_page(srv, page)
        assert not ticked and len(left) == 1 and r.agreed == [], (page, r.log)
    joined = f"{PLAIN[1][:-1]}, and {words[0].lower() if words[:2] != 'I ' else 'I'}{words[1:]}"
    assert never.without_at_will(joined) == joined
    for label in (f"{ALBERTSONS} {words}", joined):
        for box in ({"kind": "checkbox"}, {"kind": "select", "options": ["Yes", "No"]},
                    {"kind": "radio_group", "options": ["Yes", "No"]}):
            assert pipeline._attestation({**box, "label": label, "required": True}) is None, (label, box)


@pytest.mark.parametrize("kind", THEIRS)
def test_a_send_that_takes_more_beside_it_still_waits(kind):
    page = f"By submitting this application, {ALBERTSONS} {THEIRS[kind]}"
    assert review_check.applying_agrees(page, [], at_will=True), page


@pytest.mark.parametrize("claim", ["I am legally authorized to work here.", "I have never been dismissed.",
                                   "I am not under contract to any other employer."])
def test_a_claim_in_a_sentence_of_its_own_beside_it_leaves_it_theirs(claim):
    assert not review_check.at_will_alone(f"{ALBERTSONS} {claim}")


def test_the_card_quotes_the_sentence_that_holds_it_not_the_at_will_one(srv):
    held = THEIRS["pay cut"]
    r, left, ticked = box_page(srv, f"<p>{ALBERTSONS} {held}</p>" + _TICK.format(TERMS))
    assert not ticked and held in left[0]["about"] and "at will" not in left[0]["about"].split("\u2026")[0], left
    page = f"By submitting this application, {ALBERTSONS} {held}"
    assert held in review_check.applying_agrees(page, [], at_will=True)


def test_the_application_with_arbitration_beside_it_is_asked_and_not_sent(srv):
    r, sent = goes_through(srv, plan(beside=THEIRS["arbitration"]))
    assert sent is None and (r.status, r.need) == ("needs_you", "questions"), (r.reason, r.log)
    assert "arbitration" in r.questions[0]["about"], r.questions


@pytest.mark.parametrize("said", [
    "I understand that my employment is not at will and may be ended only for cause.",
    "I accept employment for a definite period.",
    "I understand that I shall not terminate my employment at any time without written notice.",
    "Either party may terminate the employment at any time, with prior written notice.",
    "I understand that the Company may use my information for any reason or no reason during my employment.",
    "I understand employment is at will and I agree to Arbitration.",
    "MY EMPLOYMENT IS AT WILL AND I GIVE UP MY OVERTIME.",
    *(f"I understand that {whose} at will and {more}" for whose, more in (
        ("my employment is", "that I am legally authorized to be employed by the Company."),
        ("my employment is", "I have not been employed by the Company prior to this application."),
        ("my employment is", "I am not under contract to any other employer."),
        ("my employment is", "I agree to the Employee Solutions Program."),
        ("employment is", "I agree to the EDR Program."),
        ("employment is", "I agree to JAMS procedures."),
        ("employment is", "I agree to the Open Door Program."),
        ("employment is", "I agree to the terms of the Fair Process Agreement."),
        ("my employment is", "agree to a Credit Check."),
        ("my employment is", "agree to Drug Screens."),
        ("my employment is", "agree to Overtime as Company policy provided."),
        ("my employment is", "except that I shall remain employed until the end of the school term."),
        ("my employment is", "I agree to continue for the duration of the school term."),
        ("my employment is", "I agree that the handbook is a contract."),
        ("my employment is", "I shall submit to the Company's legal procedures."))),
    "I certify that I have not been terminated by any employer, and understand that employment is at will.",
    *(f"I understand that my employment is at will and {more}" for more in (
        "I agree to the Employee Agreement.", "I agree to enter into the Company's Mutual Agreement.",
        "I agree to sign a contract with the Company.", "I agree to all agreements in the employee handbook.",
        "I will not sign with any other employer during my employment.")),
])
def test_the_same_words_turned_round_are_no_plain_statement(said):
    assert not never.says_at_will(said) and never.without_at_will(said) == said


STATEMENT = "I understand that my employment is at will and may be ended at any time."


@pytest.mark.parametrize("box, given", [
    ({"kind": "checkbox"}, True),
    ({"kind": "select", "options": ["Select...", "Yes", "No"]}, "Yes"),
    ({"kind": "radio_group", "options": ["Yes", "No"]}, "Yes"),
    ({"kind": "radio_group", "options": ["I agree", "I disagree"]}, "I agree"),
    ({"kind": "checkbox", "required": False}, None),
    ({"kind": "radio_group", "options": ["Yes", "No", "Not sure"]}, None),
    ({"kind": "select", "options": ["No"]}, None),
    ({"kind": "select", "options": ["Yes, and text me about jobs", "No"]}, None),
])
def test_each_kind_of_required_box_that_says_it(box, given):
    assert pipeline._attestation({"label": STATEMENT, "required": True, **box}) == given


@pytest.mark.parametrize("label", [
    "Is your current job at will?", f"{STATEMENT} I am a US citizen.", "Employment is at will. Can you work nights?",
    "I understand employment is at will and agree to work overtime", "I agree to the Employment Agreement"])
def test_a_question_or_a_claim_beside_it_is_no_agreement(label):
    for kind in ("checkbox", "select", "radio_group"):
        assert pipeline._attestation({"kind": kind, "label": label, "required": True,
                                      "options": [] if kind == "checkbox" else ["Yes", "No"]}) is None, kind


def test_a_label_cut_short_or_with_a_sentence_nobody_knows_is_asked():
    """What the form reader cut off a label isn't known to be harmless, nor is a sentence that only states a rule."""
    for more, given in (("", True), (" I understand and agree.", True), (" Uniforms are worn on the floor.", None),
                        (" I agree to the Terms and Conditions.", True),
                        (" I agree to the Terms and Conditions. Uniforms are worn on the floor.", None),
                        (" I agree to the Terms and Conditions\u2026", None)):
        assert pipeline._attestation({"kind": "checkbox", "label": STATEMENT + more, "required": True}) is given, more


def test_a_bare_i_agree_is_ticked_under_the_statement_alone(srv):
    for page, expected in ((f"<p>{ALBERTSONS}</p>" + _TICK.format("I understand and agree"), True),
                           (f"<p>{ALBERTSONS} Uniforms are worn at all times on the floor.</p>"
                            + _TICK.format("I understand and agree"), False)):
        r, left, ticked = box_page(srv, page)
        assert ticked is expected and bool(left) is not expected, (page, left)


def test_an_agree_button_over_the_statement():
    """A dialog, a terms page and a Statement of Truth that hold it: agreed to; with a waiver beside it, not."""
    accept = {"id": "b1", "text": "I Accept"}
    waiver = " I waive my right to a jury trial."
    secret = " I agree to keep what I learn confidential."
    for more, agreed in (("", True), (waiver, False), (secret, False)):
        said = ALBERTSONS + more
        assert pipeline._agreeable_notice("Employment At-Will Statement", said, False)[0] is agreed, more
        assert pipeline._terms_gate(accept, {"headings": ["Employment At Will"]}, said) is agreed, more
        assert pipeline._attestation_gate(
            accept, TRUTH, TRUTH_WORDS.replace("\nNotice -", f" {said}\nNotice -")) is agreed, more
    # (one cut short can't be read whole)
    assert not pipeline._agreeable_notice("Employment At-Will Statement", (ALBERTSONS + " ") * 15, False)[0]
    assert not pipeline._terms_gate(accept, {"headings": ["Employment At Will"]}, "")


def test_a_signature_under_a_right_given_up_beside_it_is_still_held():
    text = f"{ALBERTSONS}\nI waive my right to a jury trial.\nSignature"
    fields = [{"id": "s", "kind": "text", "label": "Signature"}]
    assert review_check.signs_away(text, fields, (), [], ["Submit"])


def test_a_yes_to_it_is_never_kept_and_its_card_has_no_remember(srv, job_apply_home):
    desk = Desk(srv)
    job = srv.add_job(url="https://example.com/c", title="Clerk", company="Example Fab")["job"]
    run = pipeline.Run(job["id"], "Clerk", "Example Fab")
    desk.applier.runs[job["id"]] = run
    desk.applier._pause(run, "questions", "Answer this.", [
        {"id": "t", "kind": "select", "label": TERMS, "options": ["Yes", "No"], "about": ALBERTSONS}], code="questions")
    assert run.questions[0]["each_time"]
    desk.answer(job["id"], [{"label": TERMS, "value": "Yes", "remember": True}])
    assert not (job_apply_home / "answers.yaml").exists() or TERMS not in str(config.remembered_answers())


def test_a_box_the_site_ticked_itself_that_says_it_holds_no_send(job_apply_home):
    from job_apply.pipeline_sending import _would_attest

    def found(label):
        data = {"fields": [{"id": "t", "kind": "checkbox", "label": label, "value": True, "required": True}]}
        return [look.why for _, look in review_check.boxes(data, config.Profile.load(), None, mine={},
                                                           attests=_would_attest) if look.code == "consent"]

    assert found(STATEMENT) == []
    assert found(f"{STATEMENT} I waive my right to a jury trial.") == ["waiver"]
    notice_settings(job_apply_home, accept_notices=False)
    assert found(STATEMENT) == ["at-will"]


def test_remember_isnt_offered_for_an_answer_the_desk_wont_keep(srv, job_apply_home):
    """The owner's screenshot: its "Remember for later applications" was ticked, and then the desk said the answer was
    used for this application only. Another question's stays."""
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    job = srv.add_job(url="https://example.com/c", title="Clerk", company="Example Fab")["job"]
    run = pipeline.Run(job["id"], "Clerk", "Example Fab")
    desk.applier.runs[job["id"]] = run
    desk.applier._pause(run, "questions", "Answer these.", [
        {"id": "t", "kind": "select", "label": TERMS, "options": ["Yes", "No"], "about": ALBERTSONS},
        {"id": "n", "kind": "text", "label": "Requisition number"},
        {"id": "s", "kind": "text", "label": "Desired shift"}], code="questions")

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await page.goto(desk.url)
                await page.wait_for_selector("[data-remember]", state="attached")
                seen = await page.evaluate("() => [...document.querySelectorAll('[data-remember]')].map(b => "
                                           "[b.dataset.remember, b.getClientRects().length > 0, b.checked])")
                return seen, await page.evaluate("() => document.querySelector('form[data-answer]').innerText")
        finally:
            await desk.stop()

    seen, words = run_loop(go())
    assert seen == [[TERMS, False, False], ["Requisition number", False, False], ["Desired shift", True, True]], seen
    assert words.count("Remember for later applications") == 1 and "For this application only." in words, words


# A grocer's Oracle first step (made up): the terms box alone is on it, and what it agrees to stands hidden in the page
def applies(srv, **query):
    url = fixture_url("site/oracle-terms-box.html") + ("?" + urllib.parse.urlencode(query) if query else "")
    job = srv.add_job(url=url, title="Technician", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        tab = await srv.browser.page()
        await tab.goto(fixture_url("site/steps.html") + "?plan=words")
        await tab.evaluate("localStorage.clear()")
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await until(lambda: r.status not in ("queued", "running") and r.job_id not in applier._slots,
                        about=state(r))
            return r, json.loads((await stored(r)).get("sent") or "null")
        finally:
            await applier.stop()
    return run_loop(go())


def test_an_applications_terms_window_is_ticked_and_the_run_goes_on(srv):
    r, sent = applies(srv)
    assert r.status == "submitted" and sent["agreed"] is True, (r.status, r.reason, r.look_at, r.questions, r.log)


def test_with_the_setting_off_the_terms_window_is_left_to_the_person(srv, job_apply_home):
    notice_settings(job_apply_home, accept_notices=False)
    r, sent = applies(srv)
    assert sent is None and r.status == "needs_you", (r.status, r.reason, r.log)


@pytest.mark.parametrize("line, quoted", [
    (THEIRS["arbitration"], "arbitration"),
    (THEIRS["release"], "release the Company from all liability"),
    (THEIRS["pay cut"], "reduce my wages"),
])
def test_one_such_line_in_the_terms_window_leaves_it_and_the_card_quotes_it(srv, line, quoted):
    r, sent = applies(srv, extra=line)
    assert sent is None and (r.status, r.need) == ("needs_you", "questions"), (r.status, r.reason, r.log)
    assert quoted in r.questions[0]["about"] and r.agreed == [], r.questions
    assert "yours to agree to" in r.reason and "profile" not in r.reason, r.reason


# The window's words as the page gives them (words_apart), with a line put in the middle or at the end of its notice:
# far past what is read round the statement on a page (NEAR_AT_WILL)
def window(line="", where="middle"):
    src = (Path(__file__).parent / "fixtures/site/oracle-terms-box.html").read_text(encoding="utf-8")
    inside = src[src.index("<h2>Terms and Cond"):src.index('<button type="button">Agree')]
    lines = [x for x in (html.unescape(re.sub("<[^>]+>", "", one)).strip() for one in inside.splitlines()) if x]
    at = lines.index("Sensitive personal data") if where == "middle" else len(lines)
    lines[at:at] = [line]
    before = "\n".join(lines[:at])
    assert len(before) - before.index("at will") > review_check.NEAR_AT_WILL  # (past what a page's words are read)
    box = {"id": "t", "kind": "checkbox", "label": TERMS, "required": True}
    page = f"Job application form\nEmail Address *\n{TERMS}\nNEXT\n"
    words = "\n".join(lines)  # (the page's words have the window's after its own, as all_words does)
    return review_check.box_agrees(page + words, [box], {**box, "value": True}, [Unopened(words)], at_will=True)


def test_the_window_as_it_is_holds_nothing():
    assert window() == ""


@pytest.mark.parametrize("where", ["middle", "end"])
@pytest.mark.parametrize("line", [
    THEIRS["sign-up"], THEIRS["job alerts"], THEIRS["calls"], THEIRS["talent"], THEIRS["texts"],
    "My former employers shall not be liable for any information they give.",
    "I agree to the Employee Solutions Program.",
    "I agree that typing my name below is my signature to the Mutual Agreement.",
    "I authorize the Company to recover overpayments from my final check.",
    "I authorize the Company to obtain a consumer credit report about me.",
    "Mandatory Arbitration of Disputes", "You agree to receive text messages",
    "The Company is not liable for any injury during the application process.",
    "We keep your information confidential and may reduce your pay.",
    "We collect hours worked and may change your position.",
    "We process all disputes through final and binding arbitration.",
    "We process every employment claim by arbitration and not by a jury.",
    "We collect your waiver of a jury trial.", "We collect your release of all claims against the Company.",
    "We collect your phone number to send automated calls and texts about jobs.",
    "We collect phone numbers to send job alerts and marketing text messages.",
    "We may process your contact details to add your name to our talent community.",
    "We collect from every applicant a promise not to work for a competitor.",
    "We may collect your consumer credit report.", "We may collect overpayments from your final paycheck.",
    "We may collect the cost of uniforms from your wages.",
    "If our arbitration program changes and needs your consent, we will ask for it before you are bound by binding "
    "arbitration.",
    "If you waive a jury trial, a change needs consent, we will ask for it.",
    "If pay changes need consent, we will ask for it before reducing your pay.",
])
def test_the_whole_window_of_an_at_will_line_is_read(where, line):
    assert line.rstrip(".") in window(line, where), window(line, where)


@pytest.mark.parametrize("where", ["middle", "end"])
@pytest.mark.parametrize("line", [
    "We keep your information confidential.", "You may withdraw your consent to text messages at any time.",
    "We collect job-related data, pay history, hours worked and changes to your position.",
    "We do not sell your personal information, and we do not share it for marketing.",
    "If a later change calls for your consent, we will ask for it before the change applies to you.",
    "We collect information about you from the background check.",
    "We may collect information from any background check we run.",
    "We collect personal data from your reference checks and interviews."])
def test_a_harmless_line_of_its_privacy_notice_holds_nothing(where, line):
    assert window(line, where) == ""


def test_harmless_lines_in_the_window_still_let_the_run_go_on(srv):
    r, sent = applies(srv, extra="You may withdraw your consent to text messages at any time.")
    assert r.status == "submitted" and sent["agreed"] is True, (r.status, r.reason, r.look_at, r.questions)


@pytest.mark.parametrize("line", ["We process all disputes through final and binding arbitration.",
                                  "We collect your phone number to send automated calls and texts about jobs."])
def test_what_is_collected_carries_no_agreement_past_the_window(srv, line):
    r, sent = applies(srv, extra=line)
    assert sent is None and (r.status, r.need) == ("needs_you", "questions"), (r.status, r.reason, r.log)


@pytest.mark.parametrize("rest, plain", [
    ("and that no supervisor has authority to enter into any agreement contrary to the foregoing.", True),
    ("and that no representative of the Company has any authority to enter into any agreement for employment for any "
     "specified period of time, or to make any agreement contrary to the foregoing.", True),
    ("and that no supervisor other than the President has authority to enter into any agreement contrary to the "
     "foregoing.", True),
    ("unless I and the Company sign a written agreement.", True),
    ("and only the President may enter into an agreement to the contrary in writing.", True),
    ("and I agree with the Mutual Agreement.", False), ("and I acknowledge the Agreement and its terms.", False),
    ("and I agree to enter into the Company's Mutual Agreement.", False),
    ("and no supervisor may change this, and I enter into a contract with the Company.", False),
    ("and that no supervisor can change this and I may enter into an agreement with the Company.", False),
    ("and I will not sign with any other employer during my employment.", False),
    ("and no employee may enter into a contract with any other employer.", False),
    ("and no employee can enter into an agreement with a union.", False),
])
def test_who_may_make_an_agreement_is_no_agreement_made(rest, plain):
    assert never.says_at_will(f"I understand that my employment is at will {rest}") is plain

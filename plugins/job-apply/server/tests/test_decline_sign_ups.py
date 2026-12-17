"""settings.decline_sign_ups (the owner's call, Dec 16): a site that won't go on until a sign-up question (emails,
texts, calls, alerts) is answered gets the desk's No where the choices have one plain No; never a Yes, never a
ticked box. The form-level cases are in test_pipeline.py (the Phenom fixture); here the setting, the matcher and the
plan. Made-up employers only: the repo is public."""

from pathlib import Path

import pytest
import yaml
from conftest import browser_available, open_desk, person_browser, run
from test_desk_buttons import _idle_desk

from job_apply import config
from job_apply.autofill import SIGN_UP_DECLINED, declinable_sign_up, plain_refusal, plan_autofill
from job_apply.config import Profile

TEMPLATE = Path(__file__).parents[2] / "templates" / "profile.example.yaml"
EMAILS = "Would you like to receive emails about future opportunities at Example Coffee?"


def _box(label=EMAILS, options=("Yes", "No"), kind="radio_group", **more):
    return {"id": "1", "kind": kind, "label": label, "options": list(options), **more}


def _plan(box, **settings):
    prof = Profile.load()
    prof.data["settings"] = {**(prof.data.get("settings") or {}), **settings}
    prof.__dict__.pop("settings", None)  # (read again from the data)
    return plan_autofill([box], prof, {"company": "Example Coffee"})


# ------------------------------------------------------------------ the setting


def test_decline_sign_ups_is_on_unless_the_profile_turns_it_off():
    assert config.Settings.from_dict({}).decline_sign_ups is True
    assert config.Settings.from_dict({"decline_sign_ups": True}).decline_sign_ups is True
    for off in (False, "no", "off", "false"):
        assert config.Settings.from_dict({"decline_sign_ups": off}).decline_sign_ups is False, off
    assert config.Settings.from_dict("settings: review").decline_sign_ups is False  # (unclear is no)
    assert not any("decline_sign_ups" in w for w in config.Settings.from_dict({"decline_sign_ups": False}).warnings)
    assert "decline_sign_ups" in config.KNOWN_SETTINGS


def test_the_profile_template_says_in_plain_words_what_the_desk_says_no_to():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert yaml.safe_load(text)["settings"]["decline_sign_ups"] is True
    lines = text.splitlines()
    comment = lines[lines.index("  decline_sign_ups: true") - 1]
    assert comment.startswith("  # ") and "never says Yes" in comment and "never ticks a box" in comment


def test_the_settings_route_takes_the_switch_and_still_refuses_what_it_always_did(srv, job_apply_home):
    from job_apply.desk import PROFILE_SETTINGS, profile_setting_problem

    assert "decline_sign_ups" in PROFILE_SETTINGS
    assert profile_setting_problem("decline_sign_ups", False) is None
    assert profile_setting_problem("decline_sign_ups", "off") == "That switch is either on or off."
    assert profile_setting_problem("decline_sign_ups", 0) == "That switch is either on or off."
    for key, value in (("headless", False), ("auto_submit_ats", ["workday"]), ("submit_mode", "auto")):
        assert profile_setting_problem(key, value) not in (None, ""), key
    assert _idle_desk(srv).state()["settings"]["decline_sign_ups"] is True


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_settings_page_has_the_switch_on_applying_and_a_press_writes_the_profile(srv, job_apply_home):
    desk = _idle_desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "settings/applying")
                row = await page.evaluate("""() => ({name: document.getElementById('set-decline-name').textContent,
                  said: document.getElementById('set-decline-said').textContent,
                  on: document.getElementById('set-decline').checked,
                  panel: document.getElementById('set-decline').closest('.spanel').dataset.panel})""")
                await page.click("#set-decline")
                await page.wait_for_function("() => !document.querySelector('[data-saving]')")
                after = await page.evaluate("() => document.getElementById('set-decline').checked")
                await browser.close()
                return row, after
        finally:
            await desk.stop()

    row, after = run(go())
    assert row["name"] == "Say No to marketing emails and texts when a site insists on an answer" and row["on"] is True
    assert row["panel"] == "applying" and "never says Yes" in row["said"] and "never ticks a box" in row["said"]
    assert after is False
    written = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))["settings"]
    assert written["decline_sign_ups"] is False


# ------------------------------------------------------------------ the matcher

YES_LABELS = [
    "Would you like to receive emails about future opportunities at Dutch Bros?",
    "Would you like to receive our newsletter?",
    "Do you want to receive job alerts by email?",
    "Would you like to join our talent community to hear about new openings?",
    "Do you consent to receive marketing text messages from Example Co?",
    "I agree to receive promotional emails",
]
NO_LABELS = [  # (about the application, its interviews, offer or papers, or not marketing at all: the person's)
    # the second review of Dec 16: turned round (a No keeps the mail), or marketing mixed with the application's own
    "Would you like to opt out of receiving marketing emails?", "Do you want to stop receiving job alerts by email?",
    "Would you like to not receive marketing emails?", "Would you like to decline to receive job alerts by email?",
    "Do you want to receive fewer marketing emails?",
    "Would you like to receive job alerts and updates on your submission by SMS?",
    "Would you like to receive text alerts about new jobs and your candidacy?",
    "Would you like to receive emails about future opportunities and your assessment results?",
    "Would you like to receive updates about next steps and future openings by text?",
    "Would you like to join our talent pool and receive your candidate portal login by email?",
    "Would you like to receive future job opportunities matching your profile (required to be considered)?",
    "Would you like to be considered for other positions and receive emails about them?",
    "Would you like to receive job alerts for the requisition you applied to?",
    "Would you like to receive additional shifts and other opportunities at your store?",
    "Do you consent to receive communications about your application by email?",
    "Do you consent to receive text messages about your application?",
    "Do you agree to receive text messages regarding your application and interview scheduling?",
    "Would you like to be contacted about this position by text?",
    "May we text you about your application?",
    "May we call you to schedule an interview?",
    "Can we email you about this job?",
    "Would you like to receive updates on the status of your application?",
    "Do you want to receive the offer letter by email?",
    "Do you agree to receive electronic communications?",
    "Do you consent to receive electronic delivery of documents and communications?",
    "Do you want to receive your W-2 electronically by email?",
    "Do you wish to receive a copy of your credit report by e-mail",
    "Do you agree to be contacted by our third party partner for a reference check via email",
    "Do you consent to be contacted by our recruiters via calls",
    "Would you like to opt-in for SMS?",
    "SMS consent",
    "Do you want to receive marketing emails and updates about your application?",
    "Would you like to receive job alerts and agree to our privacy policy?",
]


@pytest.mark.parametrize("label", YES_LABELS)
def test_a_marketing_sign_up_is_declined_with_no(label):
    assert declinable_sign_up(_box(label, required=True), Profile.load()) == "No"


@pytest.mark.parametrize("label", NO_LABELS)
def test_any_other_question_is_never_declined_but_asked(label):
    box = _box(label, required=True)
    assert declinable_sign_up(box, Profile.load()) is None
    plan = _plan(box)
    assert not plan["to_fill"] and [q["label"] for q in plan["needs_input"]] == [label], plan


@pytest.mark.parametrize("section", ["Emergency Contact", "Reference 1"])
def test_a_sign_up_under_another_persons_section_is_not_declined(section):
    assert declinable_sign_up(_box(YES_LABELS[0], required=True, section=section), Profile.load()) is None


def test_a_multi_select_is_not_declined():
    assert declinable_sign_up(_box(YES_LABELS[0], required=True, multiple=True), Profile.load()) is None


@pytest.mark.parametrize("options, plain", [
    (["Yes", "No"], "No"), (["No", "Yes"], "No"), (["Select One", "Yes", "No"], "No"),
    (["Yes", "No thanks"], "No thanks"),
    (["Yes", "No, thank you"], "No, thank you"), (["Accept", "Decline"], None), (["Yes", "I decline"], "I decline"),
    (["Yes", "Do not send"], "Do not send"), (["Sign me up", "Opt out"], "Opt out"),
    (["Yes", "I do not wish to receive marketing emails"], "I do not wish to receive marketing emails"),
    (["I would like to receive job alerts", "No thanks"], "No thanks"),
    # (the second review: a choice that says more than the mail is no plain Yes or No)
    (["I wish to withdraw", "No"], None), (["I want to opt out", "No"], None), (["I consent to nothing", "No"], None),
    (["Yes", "I do not want to receive anything and withdraw"], None),
    (["Yes", "I do not wish to receive emails or be considered"], None),
    (["Yes please", "I do not wish to receive emails"], "I do not wish to receive emails"), (["Yes", "NO"], "NO"),
    # (anything but one plain Yes and one plain No: asked)
    (["Yes", "No", "Refuse"], None), (["Yes", "No", "Prefer not to say"], None), (["Email", "SMS", "No"], None),
    (["Yes", "No, and unsubscribe me"], None), (["Sure", "No"], None),
    (["Yes", "No", "No thanks"], None),
    (["Yes"], None), (["No"], None), ([], None), (None, None), (["Yes", "Not now"], None),
    (["Yes", "Maybe later"], None),
    (["Yes, send me emails", "Yes, but only texts"], None),
])
def test_the_options_give_what_the_probe_printed(options, plain):
    assert plain_refusal(options) == plain


# ------------------------------------------------------------------ the plan


def test_a_required_marketing_sign_up_is_answered_no_by_the_plan_and_never_yes():
    for more in ({"required": True}, {"invalid": True}):
        plan = _plan(_box(**more))
        assert [(f["value"], f["rule"]) for f in plan["to_fill"]] == [("No", SIGN_UP_DECLINED)], more
        assert not plan["needs_input"]
    for kind in ("select", "listbox"):
        plan = _plan(_box(kind=kind, options=["Select...", "Yes", "No"], required=True))
        assert [f["value"] for f in plan["to_fill"]] == ["No"], kind


def test_with_the_setting_off_a_required_sign_up_is_asked():
    plan = _plan(_box(required=True), decline_sign_ups=False)
    assert not plan["to_fill"] and [q["label"] for q in plan["needs_input"]] == [EMAILS]


def test_an_optional_sign_up_is_left_as_it_always_was():
    assert not _plan(_box())["to_fill"]


def test_a_sign_up_with_an_answer_already_in_is_left_alone():
    assert not _plan(_box(required=True, value="Yes"))["to_fill"]


@pytest.mark.parametrize("box", [
    _box(label="I agree to the Terms of Use and to receive marketing emails", required=True),
    _box(label="I agree to the privacy notice and to receive job alerts by email", required=True),
    _box(label="I certify my answers are true, and I would like to receive emails about other jobs", required=True),
    _box(label="Do you agree to arbitration and to receive marketing text messages about jobs?", required=True),
    _box(label="I consent to a background check and would like to receive emails about future jobs", required=True),
    _box(label="Would you like to receive emails about future jobs, and are you at least 18?", required=True),
    _box(label="Would you like to receive emails about future jobs? Do you have a license?", required=True),
    _box(kind="checkbox", options=[], label="I would like to receive emails about future opportunities", required=True),
    _box(kind="checkbox_group", options=["Yes", "No"], required=True),
    _box(kind="combobox", required=True),
    _box(label="How did you hear about us?", options=["Yes", "No"], required=True),
    _box(label="Are you authorized to work in the US?", options=["Yes", "No"], required=True),
], ids=["terms", "privacy", "certify", "arbitration", "background check", "second question", "second question mark",
        "check box", "check box group", "combo box", "not a sign-up", "another question"])
def test_anything_more_than_a_marketing_sign_up_is_left_to_the_person(box):
    plan = _plan(box)
    assert SIGN_UP_DECLINED not in [f.get("rule") for f in plan["to_fill"]], plan
    assert declinable_sign_up(box, Profile.load()) is None


def test_a_required_sign_up_check_box_is_never_ticked():
    box = {"id": "2", "kind": "checkbox", "label": "I would like to receive emails about future opportunities",
           "required": True, "value": False}
    assert not [f for f in _plan(box)["to_fill"] if f["value"] is True]


# ------------------------------------------------------------------ the person's own answer, and the paths


def test_a_question_the_person_answered_or_was_asked_is_never_declined():
    """Keys as pipeline.question_key and placed_key write them (the answers of run.once, the questions of its cards)."""
    box = _box(required=True, section="Preferences")
    label = "would you like to receive emails about future opportunities at example coffee"
    for key in (label, f"preferences {label}"):  # (the label's key, and the box's own: section | label | sub-label)
        plan = plan_autofill([box], Profile.load(), {}, answered={key})
        assert not plan["to_fill"] and [q["id"] for q in plan["needs_input"]] == ["1"], key
    assert plan_autofill([box], Profile.load(), {}, answered={"another question"})["to_fill"]


def test_a_path_that_cannot_log_it_never_declines():
    plan = plan_autofill([_box(required=True)], Profile.load(), {}, may_decline=False)
    assert not plan["to_fill"] and plan["needs_input"]


def test_the_account_forms_fill_never_declines():
    import inspect

    from job_apply import pipeline_accounts

    assert "may_decline=False" in inspect.getsource(pipeline_accounts)


def test_the_autofill_tool_names_what_it_declined(srv, monkeypatch):
    """The MCP tool's result says, plainly, the sign-up questions the desk said No to, so Claude tells the person."""
    from job_apply.config import Profile as P

    async def go():
        async def inspect(include_dropdown_options=True):
            return {"url": "https://example.com/a", "headings": [], "errors": [], "actions": [],
                    "fields": [_box(required=True)]}

        async def fill(items):
            return [{"id": i["id"], "ok": True, "result": "ok"} for i in items]
        monkeypatch.setattr(srv.browser, "inspect", inspect)
        monkeypatch.setattr(srv.browser, "fill", fill)
        return await srv.autofill()

    out = run(go())
    assert out["declined"] == [{"question": EMAILS, "answer": "No"}], out
    assert "Tell them" in out["declined_note"]
    assert P.load().settings.decline_sign_ups


def test_a_declined_answer_is_never_a_yes_whatever_the_options_order_or_wording():
    import itertools

    nos = ["No", "No thanks", "No, thank you", "Decline", "I decline", "Do not send", "Opt out",
           "I do not wish to receive emails"]
    yeses = ["Yes", "Yes please", "Opt in", "Subscribe", "Sign me up", "I would like to receive them", "Sure", "OK"]
    prof = Profile.load()
    checked = 0
    for no, yes in itertools.product(nos, yeses):
        for options in ([yes, no], [no, yes], ["Select one", yes, no]):
            got = declinable_sign_up(_box(options=options, required=True), prof)
            if got is not None:
                checked += 1
                assert got == no and got != yes, (options, got)
    assert checked >= 40


def test_a_declined_answer_is_never_among_what_the_desk_agreed_to():
    """It is no agreement: nothing of it is in Run.agreed (it holds notices, terms and attestations)."""
    from job_apply.pipeline import Run

    run_ = Run(1, "Barista", "Example Coffee")
    plan = _plan(_box(required=True))
    assert plan["to_fill"][0]["rule"] == SIGN_UP_DECLINED
    assert not run_.agreed and not run_.went_in.agreed


def test_the_safety_window_says_it_with_the_switch_on_and_off(srv, job_apply_home):
    def said():
        return next(line for line in _idle_desk(srv).safety()["lines"] if line["key"] == "decline_sign_ups")

    on = said()
    assert on["value"] == "on" and "Never Yes" in on["said"] and "never a ticked box" in on["said"]
    config.set_setting("decline_sign_ups", False)
    off = said()
    assert off["value"] == "off" and "asks you" in off["said"]

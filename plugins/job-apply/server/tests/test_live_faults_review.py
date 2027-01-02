"""What a review of 0.4.116 found: an employer's two initials naming another site, a how-heard choice that only holds
the saved words, a phone code guessed, a list of phone kinds taken for codes, and boxes never to ask as marked wrong."""

import asyncio

import pytest

from conftest import fixture_url, run
from test_look_over import quick, state, until  # noqa: F401 (a fixture)

from job_apply.autofill import _a_code_list, _own_website, heard_as_saved, plan_autofill
from job_apply.config import Profile
from job_apply.pipeline import Applier, _wrong_filled


@pytest.mark.parametrize("company,choice", [("Lincoln Industries", "LI Website"), ("Career Bridge", "CB Website"),
                                            ("Zenith Robotics", "ZR Website"), ("Glen Dale", "GD Website")])
def test_two_initials_name_no_website(company, choice):
    assert _own_website("Company website", [choice, "Indeed"], {"company": company}) is None


def test_three_initials_still_name_it():
    assert _own_website("Company website", ["EFM Website", "Indeed"], {"company": "Example Fab Market"}) \
        == "EFM Website"


@pytest.mark.parametrize("saved,shown", [("Employee referral", "Former employee referral"),
                                         ("LinkedIn", "LinkedIn Recruiter"), ("Indeed", "Indeed Prime")])
def test_a_choice_that_only_holds_the_saved_words_is_looked_at(saved, shown):
    prof = Profile({"preferences": {"how_did_you_hear": saved}})
    assert not heard_as_saved(prof, "How did you hear about us?", shown, {"company": "Example Market"})
    assert heard_as_saved(prof, "How did you hear about us?", saved.upper(), {"company": "Example Market"})


CODES = ["Canada (+1)", "Mexico (+52)", "United Kingdom (+44)", "United States (+1)"]


@pytest.mark.parametrize("personal,options", [
    ({"phone": "480-555-0100"}, CODES),
    ({"phone": "480-555-0100", "phone_country_code": "+1"}, CODES),
    ({"phone": "+44 20 7946 0000"}, CODES),
    ({"phone": "+44 20 7946 0000", "address": {"country": "United States"}}, CODES),
])
def test_a_code_that_isnt_known_is_asked(personal, options):
    code = {"id": "1", "kind": "combobox", "label": "Phone Number", "value": "", "options": options, "required": True}
    plan = plan_autofill([code], Profile({"personal": personal}))
    assert not plan["to_fill"] and plan["needs_input"], plan


def test_a_known_code_is_still_picked():
    code = {"id": "1", "kind": "combobox", "label": "Phone Number", "value": "", "options": CODES, "required": True}
    for personal in ({"phone": "20", "phone_country_code": "+52"},
                     {"phone": "+44 20 7946 0000", "phone_country_code": "+44",
                      "address": {"country": "United Kingdom"}}):
        put = plan_autofill([code], Profile({"personal": personal}))["to_fill"]
        assert [x["rule"] for x in put] == ["phone_code"], put


@pytest.mark.parametrize("options", [["Home +1", "Cell +2"], ["3+ 5 days", "1+ 2"], ["Guest +1", "Guest +2"]])
def test_other_lists_with_a_plus_are_no_code_lists(options):
    assert not _a_code_list({"options": options})


def test_lists_of_codes_are():
    for options in (CODES, ["+1", "+44"], ["(+1) United States", "(+44) United Kingdom"], ["+1 CA", "+1 US"]):
        assert _a_code_list({"options": options}), options


@pytest.mark.parametrize("box", [
    {"label": "Full name", "signs": "arbitration"},
    {"label": "Signature"},
    {"label": "Search jobs"},
    {"label": "Agree to arbitration", "kind": "radio_group", "options": ["Yes", "No"], "value": "No"},
])
def test_never_asked_for_being_marked_wrong(box):
    f = {"id": "1", "kind": "text", "value": "x", "invalid": True, **box}
    assert _wrong_filled({"fields": [f]}, set()) == []


def test_a_wrong_mark_that_never_clears_does_not_make_the_card_loop(srv, quick):  # noqa: F811
    job = srv.add_job(url=fixture_url("site/marked-wrong.html"), title="Technician", company="Example Market")["job"]
    applier = Applier(srv)

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            for _ in range(3):
                await until(lambda: r.status not in ("queued", "running"), about=state(r))
                assert r.status == "needs_you", (r.status, r.reason)
                lines = len(r.log)
                await asyncio.sleep(2)  # (it waits for the person: nothing goes round by itself)
                assert r.status == "needs_you" and len(r.log) == lines, r.log[lines:]
                applier.resume(job["id"])
        finally:
            await applier.stop()

    run(go())

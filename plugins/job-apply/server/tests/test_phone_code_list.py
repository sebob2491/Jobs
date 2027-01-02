"""Oracle's one-page form: "Phone Number" is a required list showing "Country code" beside the number's box, both under
that one label. The list was never picked ("Enter a valid number"), and the card read the placeholder as a value."""

import json

from conftest import fixture_url, run

from job_apply.autofill import is_empty_value, plan_autofill
from job_apply.config import Profile
from job_apply.pipeline import Run, _went_changed

PROF = Profile({"personal": {"phone": "480-555-0100", "phone_country_code": "+1",
                             "address": {"country": "United States"}}})
CODES = ["Canada (+1)", "Mexico (+52)", "United States (+1)"]


def test_the_placeholder_is_no_value():
    assert is_empty_value("Country code")


def test_the_list_beside_the_number_is_the_country_code():
    code = {"id": "1", "kind": "combobox", "label": "Phone Number", "value": "Country code", "required": True}
    number = {"id": "2", "kind": "text", "autocomplete": "tel-national", "label": "Phone Number", "value": ""}
    for field in (code, {**code, "value": "", "options": CODES}):
        filled = {x["id"]: x["rule"] for x in plan_autofill([field, number], PROF)["to_fill"]}
        assert filled == {"1": "phone_code", "2": "phone"}, filled


def test_it_is_picked_in_the_browser(srv, job_apply_home):
    (job_apply_home / "profile.yaml").write_text(json.dumps(PROF.data), encoding="utf-8")
    async def go():
        await srv.browser.goto(fixture_url("site/oracle-phone-code.html"))
        assert not (await srv.autofill()).get("error")
        page = await srv.browser.page()
        return await page.evaluate("[document.getElementById('cc').value, document.getElementById('tel').value]")

    code, number = run(go())
    assert code == "United States (+1)" and number.endswith("0100"), (code, number)


def test_a_placeholder_is_no_change_to_a_saved_draft():
    run_ = Run(1, "Technician", "Example Market")
    box = {"id": "1", "kind": "combobox", "label": "Phone Number"}
    _went_changed(run_, [(box, "", "Country code")], {"fields": [box]})
    assert run_.went_in.changed == []


def test_another_countrys_phone_is_never_given_the_addresss_code():
    prof = Profile({"personal": {"phone_country_code": "+52", "address": {"country": "United States"}}})
    field = {"id": "1", "kind": "combobox", "label": "Country Phone Code", "value": "", "options": CODES}
    got = plan_autofill([field], prof)["to_fill"]
    assert [x["value"] for x in got] in ([], ["Mexico (+52)"], ["+52"]), got


def test_with_no_code_saved_another_countrys_phone_never_gets_plus_one():
    prof = Profile({"personal": {"phone": "20 7946 0100", "address": {"country": "United Kingdom"}}})
    def given(options):
        field = {"id": "1", "kind": "combobox", "label": "Country Phone Code", "value": "", "options": options}
        return [x["value"] for x in plan_autofill([field], prof)["to_fill"]]
    assert given(["+1", "+44", "+91"]) == []
    assert given(["United States (+1)", "United Kingdom (+44)"]) == ["United Kingdom (+44)"]

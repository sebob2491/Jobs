"""Drive the MCP tools against local mock application forms in headless Chromium."""


import asyncio
import re
from pathlib import Path

import pytest
from conftest import FIXTURES, browser_available, by_label, fixture_url, run

from job_apply import browser as browser_module
from job_apply import config

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def test_generic_form_autofill_and_submit_guard(srv):
    job = srv.add_job(url=fixture_url("generic_form.html"), title="Field Service Engineer",
                      company="Example Litho")["job"]
    summary = run(srv.open_application(job_id=job["id"]))
    assert summary["fields"] >= 15
    assert summary["submit_policy"] == "after_user_confirms"

    form = run(srv.inspect_form())
    fields = form["fields"]
    auth = by_label(fields, "legally authorized")
    assert auth["kind"] == "radio_group" and auth["options"] == ["Yes", "No"] and auth["required"]
    shifts = by_label(fields, "which shifts")
    assert shifts["kind"] == "checkbox_group" and shifts["options"] == ["Days", "Nights", "Weekends"]
    assert by_label(fields, "phone")["label"] == "Phone number"  # from placeholder
    assert by_label(fields, "city")["label"] == "City"  # from preceding text
    assert by_label(fields, "resume")["kind"] == "file"  # hidden input still found
    assert by_label(fields, "create a password")["kind"] == "password"
    assert any(a.get("is_submit") for a in form["actions"])

    result = run(srv.autofill())
    filled = {f["label"]: f["value"] for f in result["filled"]}
    assert filled["First Name *"] == "Sam"
    assert filled["State"] == "Arizona"
    assert filled["Country"] == "United States of America"
    assert filled["Gender"] == "I decline to self-identify"
    assert filled["Veteran Status"] == "I don't wish to answer"
    assert filled["How did you hear about this position?"] == "LinkedIn"
    assert filled["Are you willing to travel up to 75% of the time?"] == "Yes"
    assert any(v.endswith("resume.pdf") for v in filled.values())
    assert not result["failed"], result["failed"]
    pending = [f["label"] for f in result["needs_input"]]
    assert pending[0].startswith("Why do you want")  # required first
    assert any("certify" in p for p in pending)  # consent left for the person
    assert not any("password" in p.lower() for p in pending)

    after = {f["label"]: f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert after["Last Name *"]["value"] == "Rivera"
    assert (after["Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?"]["value"]
            == "No, I will not require sponsorship")  # visually hidden radio
    assert after["Resume/CV *"]["value"] == "resume.pdf"

    why = by_label(fields, "why do you want")
    certify = by_label(fields, "certify")
    out = run(srv.fill_form([{"id": why["id"], "value": "I have maintained litho tools for 4 years."},
                             {"id": certify["id"], "value": True},
                             {"id": shifts["id"], "value": ["Days", "Weekends"]}]))
    assert out["ok"], out

    blocked = run(srv.click("Submit Application"))
    assert blocked["clicked"] is False and "submit_application" in blocked["blocked"]

    refused = run(srv.submit_application(job_id=job["id"]))
    assert refused["submitted"] is False

    done = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert done["submitted"] and done["confirmed"], done
    assert srv.get_job(job["id"])["job"]["status"] == "applied"


def test_workday_style_widgets(srv):
    job = srv.add_job(url=fixture_url("workday_like.html"), title="Field Service Engineer",
                      company="Example Litho")["job"]
    run(srv.open_application(job_id=job["id"]))
    form = run(srv.inspect_form())
    code = by_label(form["fields"], "country phone code")
    assert code["kind"] == "listbox" and code["required"]
    assert "United States of America (+1)" in code["options"]  # read by opening the dropdown
    assert by_label(form["fields"], "how did you hear")["kind"] == "combobox"

    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    after = {f["label"]: f["value"] for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert after["Country Phone Code*"] == "United States of America (+1)"
    assert after["Phone Device Type*"] == "Mobile"
    assert after["Phone Number*"] == "480-555-0123"
    assert after["How Did You Hear About Us?*"] == "LinkedIn"
    assert after["Address Line 1"] == "100 W Main St"

    nxt = run(srv.click("Save and Continue"))
    assert nxt["clicked"] and "Review" in nxt["headings"]
    assert run(srv.click("Submit"))["clicked"] is False


def test_a_country_the_site_preset_takes_the_profiles_once(srv):
    """Onto Innovation's Workday (the live check's run 118, Oct 16) opened its application on Mexico, its phone code
    on Mexico (+52), and the desk left them as answered: the profile's Arizona number was then refused as "not valid
    for this region". A country list the site preset to another country than the profile's takes the profile's, once:
    a pick of another since (the person's, while the desk waits) stays, the list drawn again or not."""
    from job_apply import server

    server._PRESETS_SEEN.clear()
    run(srv.browser.goto(fixture_url("workday_like.html") + "?preset"))
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "country phone code")["value"] \
        == "Mexico (+52)"
    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    code = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "country phone code")
    assert code["value"] == "United States of America (+1)" and code.get("judged"), code
    # the person picks another: it stays
    page = run(srv.browser.page())
    # (drawn again, as a page may: a new element, without the desk's mark; the review of 0.3.196)
    run(page.evaluate("() => { const b = document.getElementById('cpc'), n = b.cloneNode(false);"
                      " n.textContent = n.dataset.value = 'Mexico (+52)'; n.removeAttribute('data-ja-default-judged');"
                      " b.replaceWith(n); }"))
    run(srv.autofill())
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "country phone code")["value"] \
        == "Mexico (+52)"


def test_a_dropdown_just_above_a_sticky_footer_is_picked_with_a_real_click(srv):
    """A Workday "Application Questions" page (live, Oct 2026): ten Yes/No dropdowns took their
    answers, but the last, a long sponsorship question with a note, sat just above the sticky
    "Save and Continue" bar. Its menu opened under the bar, the click on "No" landed on the bar,
    the script's click that followed was ignored, and it failed with "Picked 'No' but the field
    shows 'Select One'" (the person's own answer from the desk too). A dropdown is brought to
    the middle of the window before its menu is opened."""
    run(srv.browser.goto(fixture_url("site/workday-footer-listbox.html")))
    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    page = run(srv.browser.page())
    assert run(page.evaluate("() => ['q1', 'q2'].map((id) => document.getElementById(id).dataset.picked)")) == \
        ["Yes", "No"]
    assert {f["label"]: f["value"] for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]
            if f["kind"] == "listbox"} == {
        "Are you legally authorized to work in the United States?*": "Yes",
        "Will you now or in the future require sponsorship for employment visa status (e.g., H-1B visa status)?*": "No"}
    # the bar takes clicks again
    assert run(page.evaluate("() => [getComputedStyle(document.querySelector('footer')).pointerEvents, "
                             "document.querySelectorAll('[data-ja-through]').length]")) == ["auto", 0]
    # the person's own answer, from the desk, goes in the same way
    run(srv.browser.goto(fixture_url("site/workday-footer-listbox.html")))
    sponsorship = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "sponsorship")
    assert run(srv.fill_form([{"id": sponsorship["id"], "value": "Yes"}]))["ok"]
    assert run(page.evaluate("() => document.getElementById('q2').dataset.picked")) == "Yes"


def test_workday_2026_search_prompt_is_picked_not_typed(srv):
    """Onto's Workday (Oct 2026): the prompt is a plain search input; typed text that isn't
    picked from its list vanishes, and the pick shows as a pill beside the input."""
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html")))
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    heard = by_label(fields, "how did you hear")
    assert heard["kind"] == "combobox" and heard["value"] == ""
    assert by_label(fields, "country phone code")["value"] == "United States of America (+1)"
    assert heard.get("search")  # its list on opening is only the top level
    # a group in the top level opens its own list: its entries are what to choose between
    out = run(srv.fill_form([{"id": heard["id"], "value": "Job Board"}]))
    assert not out["results"][0]["ok"] and out["results"][0]["options"] == ["Indeed", "LinkedIn"], out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")["value"] == ""
    # a group that holds an entry of its own name: that entry is the answer
    out = run(srv.fill_form([{"id": heard["id"], "value": "Company Website"}]))
    assert out["results"][0]["ok"], out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")["value"] == \
        "Company Website"
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html")))
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    # an entry inside a group is found by searching
    out = run(srv.fill_form([{"id": heard["id"], "value": "LinkedIn"}]))
    assert out["results"][0]["ok"], out
    after = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert by_label(after, "how did you hear")["value"] == "LinkedIn"
    assert by_label(after, "country phone code")["value"] == "United States of America (+1)"



def test_a_workday_groups_own_list_drawn_over_the_lists_below_is_read_as_its_own(srv):
    """Air Products' and Wells Fargo's Workday (run 44; live probe 47, Oct 13): "How Did You Hear About Us?" sits
    above the Country and Prefix lists. A group's own list, drawn under a header (its back button and name), covers
    them, nearer the Country list's edge than its own box, so it was taken for the Country list's menu and nothing
    was read ("Picked 'Website' but the field didn't take it", every time). A menu drawn over another list isn't
    that list's: the group's entries are read, its entry for the answer picked, or the entries asked about."""
    run(srv.browser.goto(fixture_url("site/workday-prompt-over-lists.html")))
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    out = run(srv.fill_form([{"id": heard["id"], "value": "Company Website"}]))
    assert out["results"][0]["ok"], out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")["value"] == \
        "Company Website"
    run(srv.browser.goto(fixture_url("site/workday-prompt-over-lists.html")))
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    out = run(srv.fill_form([{"id": heard["id"], "value": "Advert on Job Board"}]))
    assert not out["results"][0]["ok"] and out["results"][0]["options"] == ["Other"], out
    # an entry inside a group, searched for: Workday chooses the one it finds at once, and closes the list (live
    # probe 45): that's the answer taken, not "nothing in its list matched"
    out = run(srv.fill_form([{"id": heard["id"], "value": "Newspaper"}]))
    assert out["results"][0]["ok"], out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")["value"] == \
        "Newspaper"


def test_self_identification_dropdowns_are_picked_from_their_lists_never_typed_into(srv, job_apply_home, monkeypatch):
    """Reported in use (Oct 2026): the desk typed self-identification answers into dropdowns,
    which didn't work. In the live check, onsemi's Oracle Gender lists only Female and Male, and
    because Oracle's lists are searched, "Decline to self-identify" was typed in, found nothing,
    and the box stayed empty. Qorvo's disability list's "I do not want to answer" read as a
    "No", so a plain "No" picked nothing. Micron's veteran question carries the VEVRAA notice in
    its label, whose "for more information, call" read as an on-call question. Each answer is
    now the list's own entry for it, clicked; an answer a list doesn't have is said, with the
    profile's answer, and nothing is typed."""
    import yaml

    # (the VEVRAA list's entries come 1.2 s after each opening: a pick-only list's production wait for them)
    monkeypatch.setattr(browser_module, "PICK_OPEN_WAIT", 2500)
    data = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
    data["eeo"]["disability"] = "No"  # (gender "Decline to self-identify", veteran "I don't wish to answer")
    (job_apply_home / "profile.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    run(srv.browser.goto(fixture_url("site/eeo-dropdowns.html")))
    result = run(srv.autofill())
    filled = {f["label"]: f["value"] for f in result["filled"]}
    assert filled["Pre-Offer : Disability"] == "No, I do not have a disability and have not had one in the past"
    # (its list shows only once fetched: the profile's answer went to the fill, which picked the list's own)
    assert by_label(result["filled"], "VEVRAA")["from"] == "veteran"
    assert not result["failed"], result["failed"]
    unoffered = {f["label"]: f.get("unmatched") for f in result["needs_input"]}
    assert unoffered == {"Gender": "Decline to self-identify",
                         "Pre-Offer : Are you a Protected Veteran?": "I don't wish to answer"}

    page = run(srv.browser.page())
    boxes = run(page.evaluate("() => [...document.querySelectorAll('input[role=combobox]')].map((b) => "
                              "[b.value, b.dataset.picked || null, b.dataset.typed || null])"))
    assert boxes == [["", None, None],
                     ["No, I do not have a disability and have not had one in the past",
                      "No, I do not have a disability and have not had one in the past", None],
                     ["", None, None],
                     ["I DO NOT WISH TO SELF-IDENTIFY", "I DO NOT WISH TO SELF-IDENTIFY", None]]


def test_a_successfactors_list_is_searched_and_a_search_that_picks_nothing_is_emptied(srv, job_apply_home):
    """Qorvo's SuccessFactors (Oct 2026): its dropdowns list their first 100 entries (the
    countries stop at Iran) and find the rest as you type. Words typed that pick nothing stay
    in the box, where they read as an answer: the desk went on to the submit step while the
    site still said "Preferred Locale/Language is required"."""
    run(srv.browser.goto(fixture_url("site/sf-select-form.html")))
    fields = run(srv.inspect_form())["fields"]
    country, locale = by_label(fields, "country"), by_label(fields, "locale")
    assert country["kind"] == "combobox" and country["paged"] and len(country["options"]) == 100
    assert "United States" not in country["options"]
    assert by_label(fields, "veteran")["options"] == ["No Selection", "I am a protected veteran",
                                                       "I am not a protected veteran"]
    result = run(srv.autofill())
    assert {f["label"]: f["value"] for f in result["filled"]}["Country"] == "United States", result
    assert not result["failed"], result["failed"]  # the veteran list is all there is: nothing typed into it
    assert [f["label"] for f in result["needs_input"] if f.get("required")] == ["Preferred Locale/Language"]

    out = run(srv.fill_form([{"id": locale["id"], "value": "Klingon"}]))
    assert not out["ok"] and "Klingon" in out["results"][0]["error"], out
    after = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert by_label(after, "locale")["value"] == ""  # not "Klingon"
    assert by_label(after, "country")["value"] == "United States"

    # a country the list doesn't have: the field comes back with what to ask instead
    profile = job_apply_home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("country: United States", "country: Atlantis"),
                       encoding="utf-8")
    run(srv.browser.goto(fixture_url("site/sf-select-form.html")))
    failed = run(srv.autofill())["failed"]
    assert ([(f["label"], f["kind"], f["required"], len(f["options"])) for f in failed]
            == [("Country", "combobox", True, 100)])
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "country")["value"] == ""


def test_an_answer_that_picks_a_group_is_chosen_again_among_its_entries(srv, job_apply_home):
    """Robert Half's Workday (live, Oct 2026): "Company Website" matched only the top level's
    "Website / Job Board Posting", a group whose entries hold "Company Career Site". The desk
    asked the person; the answer is chosen again among the group's entries and filled."""
    profile = job_apply_home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: LinkedIn",
                                                                   "how_did_you_hear: Company Website"),
                       encoding="utf-8")
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?groups=staffing"))
    result = run(srv.autofill())
    assert not [f for f in result["failed"] if "hear" in (f["label"] or "").lower()], result["failed"]
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    assert heard["value"] == "Company Career Site"


@pytest.mark.parametrize("answer, entry", [("Job board", "Other"), ("Friend or family", "Friend/Family")])
def test_setups_general_how_heard_answer_is_picked_inside_the_sites_group(srv, job_apply_home, answer, entry):
    """The owner's Workday stop (Dec 13): setup's general answer picked a group ("Job Boards", "Referral") whose
    entries say it otherwise, and the desk stopped for the person. The entry that says the same goes in."""
    profile = job_apply_home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: LinkedIn",
                                                                   f"how_did_you_hear: {answer}"),
                       encoding="utf-8")
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?groups=hourly"))
    result = run(srv.autofill())
    assert not [f for f in result["failed"] if "hear" in (f["label"] or "").lower()], result["failed"]
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    assert heard["value"] == entry


def test_the_persons_pick_from_a_groups_entries_is_picked_inside_the_group(srv):
    """Hitachi's Workday (run 112): the profile's answer picked the group "Career Website", which opened its own
    entries, and the person (the card) picked one of them, "Hitachi Digital Career Site (…)". The desk typed it into
    the search, which on that site finds the top level's names only, and the answer never went in, round after round.
    An entry the desk saw a group open is picked inside that group."""
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?groups=staffing&topsearch"))
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    out = run(srv.fill_form([{"id": heard["id"], "value": "Website / Job Board Posting"}]))
    assert not out["results"][0]["ok"] and "Glassdoor" in out["results"][0]["options"], out
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    out = run(srv.fill_form([{"id": heard["id"], "value": "Glassdoor"}]))
    assert out["results"][0]["ok"] and "Website / Job Board Posting > Glassdoor" in out["results"][0]["result"], out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")["value"] == \
        "Glassdoor"


def test_how_did_you_hear_is_chosen_again_from_a_list_that_drew_late(srv, job_apply_home):
    """Workday's "How Did You Hear About Us?" (live, issue #112, note 27): the prompt listed nothing when the
    page was read, so "Company Website" went to the fill as it was and found no match in the list that came
    after ("doesn't match any suggestion: [..., 'Acme website']"). The failed field comes back with that
    list, the answer is chosen again among its entries ("Acme website") and filled, inside the group it opens."""
    profile = job_apply_home / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: LinkedIn",
                                                                   "how_did_you_hear: Company Website"),
                       encoding="utf-8")
    job = srv.add_job(url=fixture_url("workday_prompt_2026.html") + "?groups=employer&slow=1500",
                      title="Technician", company="Acme")["job"]
    run(srv.open_application(job_id=job["id"]))
    result = run(srv.autofill(job_id=job["id"]))
    assert not [f for f in result["failed"] if "hear" in (f["label"] or "").lower()], result["failed"]
    heard = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "how did you hear")
    assert heard["value"] == "Acme website"
    # an answer the list has no match for (and isn't the employer's site) is left to the person, with the list
    profile.write_text(profile.read_text(encoding="utf-8").replace("how_did_you_hear: Company Website",
                                                                   "how_did_you_hear: Radio"),
                       encoding="utf-8")
    run(srv.browser.goto(fixture_url("workday_prompt_2026.html") + "?groups=employer&slow=1500"))
    failed = [f for f in run(srv.autofill(job_id=job["id"]))["failed"] if "hear" in (f["label"] or "").lower()]
    assert [f["options"] for f in failed] == [["Advertisement", "Acme website", "Job Board"]], failed


def _citizenship_profile(home: Path, **said) -> None:
    """The test profile with its work_authorization's us_citizen and citizenship as given (absent where not)."""
    import yaml

    path = home / "profile.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["work_authorization"] = {**data["work_authorization"], **said}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


TWO_LEVEL = "site/workday-two-level-prompt.html"


def test_a_citizenship_status_is_never_a_status_the_profile_doesnt_say(srv, job_apply_home):
    """U.S. Bank's Workday "Citizenship Status" (the live check of Nov 13): countries, each opening its own statuses.
    The profile's citizenship ("United States") picks its country, whose list opens; the status inside it was taken by
    the country's words ("Permanent Resident of the United States" for a U.S. citizen). A country's statuses are
    asked, the box left empty."""
    _citizenship_profile(job_apply_home, us_citizen=True, citizenship="United States")
    run(srv.browser.goto(fixture_url(TWO_LEVEL) + "?us=Permanent Resident of the United States,Work Visa"))
    result = run(srv.autofill())
    asked = [f for f in result["failed"] if "itizenship" in (f["label"] or "")]
    assert len(asked) == 1 and "Afghanistan" in asked[0]["options"], result  # (the whole question: see below)
    assert not [f for f in result["filled"] if "itizenship" in (f["label"] or "")], result
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")["value"] == ""


def test_a_two_level_citizenship_status_is_the_persons_the_country_applied_in_then_the_status(srv, job_apply_home):
    """U.S. Bank's page says "Please select firstly the country you are applying for and then provide your legal status
    there." (the live check of Nov 13): the first level is the country applied in, never the profile's citizenship.
    The profile's country, once it opens a list of its own, is dropped and the whole question asked (its countries,
    the card's list to type in or pick), and not tried on that list again; the person's country then opens its
    statuses, and their status goes in inside the country they picked, not the profile's."""
    _citizenship_profile(job_apply_home, us_citizen=True, citizenship="United States")
    run(srv.browser.goto(fixture_url(TWO_LEVEL)))
    result = run(srv.autofill())
    assert not [f for f in result["filled"] if "itizenship" in (f["label"] or "")], result
    asked = [f for f in result["failed"] if "itizenship" in (f["label"] or "")]
    assert len(asked) == 1 and asked[0]["options"][:2] == ["Afghanistan", "\u00c5land Islands"], result
    assert "the country you're applying in, then your status there" in asked[0]["error"], asked
    box = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")
    assert box["value"] == ""
    out = run(srv.fill_form([{"id": box["id"], "value": "Canada"}]))  # (the person's, on the card)
    assert out["results"][0]["options"] == ["Citizen", "Permanent Resident", "Work Permit"], out
    again = run(srv.autofill())  # (the next round: the profile's country isn't tried on it again)
    assert [f["label"] for f in again["needs_input"] if "itizenship" in (f["label"] or "")] == ["Citizenship Status*"]
    assert not [f for f in again["failed"] + again["filled"] if "itizenship" in (f["label"] or "")], again
    out = run(srv.fill_form([{"id": box["id"], "value": "Citizen"}]))
    assert out["results"][0]["ok"] and out["results"][0]["result"] == "selected Canada > Citizen", out


@pytest.mark.parametrize("how", ["fill_form", "remembered", "once"])
def test_a_country_given_for_a_citizenship_status_never_takes_a_status_by_its_words(srv, job_apply_home, how,
                                                                                   monkeypatch):
    """The review of the two-level lists: a country given for "Citizenship Status*" by the person (on the card: the
    fill_form tool, or the desk's answers for this application, Run.once) or remembered from before opened its
    statuses, and the one its words matched was taken ("Canada" > "Permanent Resident of Canada", with no question).
    Its statuses are asked; a remembered one isn't used at all (another list's answer)."""
    from job_apply import pipeline
    from job_apply.pipeline import Applier, Run, question_key

    run(srv.browser.goto(fixture_url(TWO_LEVEL) + "?ca=Permanent Resident of Canada"))
    box = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")
    if how == "fill_form":
        out = run(srv.fill_form([{"id": box["id"], "value": "Canada"}]))["results"][0]
        assert not out["ok"] and out["options"] == ["Permanent Resident of Canada"] and out["group"] == "Canada", out
    elif how == "remembered":
        config.save_answer("Citizenship Status*", "Canada")
        result = run(srv.autofill())
        assert not [f for f in result["filled"] if "itizenship" in (f["label"] or "")], result
        assert [f["label"] for f in result["needs_input"] if "itizenship" in (f["label"] or "")] == [box["label"]]
    else:
        monkeypatch.setattr(pipeline, "ONCE_SETTLE", 0)
        applier = Applier(srv)

        async def look(**kw):
            return await srv.inspect_form(include_dropdown_options=False), ""

        applier._look = look
        r = Run(1, "Graduate", "Example Bank")
        r.once[question_key("Citizenship Status*")] = "Canada"
        failed = run(applier._fill_once(r, run(srv.inspect_form(include_dropdown_options=False))))
        said = failed[question_key("Citizenship Status*")]
        assert said["options"] == ["Permanent Resident of Canada"] and said["group"] == "Canada", failed
        # the card's question says whose statuses they are
        pending, _ = pipeline._pending({"needs_input": [], "failed": [], "filled": []}, failed)
        assert [(q["label"], q["group"], q["options"]) for q in pending] == [
            ("Citizenship Status*", "Canada", ["Permanent Resident of Canada"])], pending
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")["value"] == ""


def test_a_citizenship_status_the_profile_cant_answer_is_asked_and_the_persons_answer_goes_in(srv, job_apply_home):
    """us_citizen false and no citizenship named: nothing is picked; the question is asked with its countries (the
    card's list to type in or pick), the person's country opens its statuses to choose between, and their status goes
    in inside it. A country with no statuses ("No Items.") says so."""
    _citizenship_profile(job_apply_home, us_citizen=False)
    run(srv.browser.goto(fixture_url(TWO_LEVEL)))
    result = run(srv.autofill())
    assert not [f for f in result["filled"] if "itizenship" in (f["label"] or "")], result
    asked = [f for f in result["needs_input"] if "itizenship" in (f["label"] or "")]
    assert len(asked) == 1 and "Afghanistan" in asked[0]["options"], result
    box = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")
    # a country with nothing in it: the pick that didn't take, and why
    out = run(srv.fill_form([{"id": box["id"], "value": "Afghanistan"}]))
    error = out["results"][0]["error"]
    assert not out["results"][0]["ok"] and "didn't take it" in error and "that list is empty" in error, out
    # the person's country (past the dozen the list opens on): its statuses, to choose between
    out = run(srv.fill_form([{"id": box["id"], "value": "Canada"}]))
    assert not out["results"][0]["ok"] and out["results"][0]["options"] == ["Citizen", "Permanent Resident",
                                                                              "Work Permit"], out
    assert out["results"][0]["group"] == "Canada", out
    out = run(srv.fill_form([{"id": box["id"], "value": "Permanent Resident"}]))
    assert out["results"][0]["ok"] and out["results"][0]["result"] == "selected Canada > Permanent Resident", out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "citizenship")["value"] == \
        "Permanent Resident"


def test_another_two_level_list_is_asked_with_its_groups_and_the_persons_answer_goes_in(srv, job_apply_home):
    """A made-up two-level list of the same shape ("Preferred Location": regions, each opening its sites), which the
    profile doesn't answer: asked with the regions it opens on (the card's list to type in or pick), the region
    answered (past those, found by searching) opens its sites to choose between, and the site goes in inside it,
    though a search finds the regions' names alone and the list opens without that region (as U.S. Bank's countries
    past the first dozen: its group searched for by name)."""
    run(srv.browser.goto(fixture_url(TWO_LEVEL) + "?list=location"))
    result = run(srv.autofill())
    asked = [f for f in result["needs_input"] if "location" in (f["label"] or "").lower()]
    assert [f["options"] for f in asked] == [["Americas", "Asia Pacific"]], result
    box = by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "preferred location")
    out = run(srv.fill_form([{"id": box["id"], "value": "Europe"}]))
    assert not out["results"][0]["ok"] and out["results"][0]["options"] == ["Dublin", "Eindhoven"], out
    out = run(srv.fill_form([{"id": box["id"], "value": "Dublin"}]))
    assert out["results"][0]["ok"] and out["results"][0]["result"] == "selected Europe > Dublin", out
    assert by_label(run(srv.inspect_form(include_dropdown_options=False))["fields"], "preferred location")["value"] \
        == "Dublin"


def test_a_list_the_page_draws_is_read_page_by_page(srv):
    """Amkor's career site (SuccessFactors' older pages) draws its job list with a script,
    10 to a page: a bigger page is chosen, then the next-page arrow pressed until it's gone."""
    from job_apply.search import SFCLASSIC_NEXT, SFCLASSIC_ROWS, parse_sfclassic

    pages = run(srv.browser.listing_pages(fixture_url("site/sf-classic-list.html"), SFCLASSIC_ROWS,
                                          per_page=("li.per_page select", "20"), next_button=SFCLASSIC_NEXT))
    cfg = {"site": "https://career8.successfactors.com", "company": "example"}
    listings = [x for page in pages for x in parse_sfclassic(page, cfg)]
    assert [len(parse_sfclassic(page, cfg)) for page in pages] == [20, 3]
    assert len({x.external_id for x in listings}) == 23
    tech = next(x for x in listings if x.title == "Equipment Technician (ATA)")
    assert (tech.external_id, tech.posted, tech.url) == ("29004", "2026-09-24", (
        "https://career8.successfactors.com/career?career_ns=job_listing&company=example&navBarLevel=JOB_SEARCH"
        "&rcm_site_locale=en_US&career_job_req_id=29004&selected_lang=en_US"))  # no session in it


SF_POSTING_QUERY = "?career_ns=job_listing&company=example&career_job_req_id=29107"


def test_an_older_successfactors_posting_is_entered_through_its_apply(srv, monkeypatch):
    """Amkor's postings (SuccessFactors' older sites) sit in a form whose submit is "Apply". With
    nothing in the form to fill, it opens the application, so it's pressed like any way in,
    even in a dry run. An "Apply" whose form has something to fill still sends it."""
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    posting = fixture_url("site/sf-classic-posting.html") + SF_POSTING_QUERY
    run(srv.browser.goto(posting))
    applies = [a for a in run(srv.inspect_form(include_dropdown_options=False))["actions"] if a["text"] == "Apply"]
    assert len(applies) == 2 and not any(a.get("is_submit") for a in applies)
    out = run(srv.click(applies[0]["id"]))
    assert out["clicked"] and out["headings"] == ["Sign In"], out

    # the same page with a box to fill in its form: Apply would send that
    run(srv.browser.goto(posting))
    page = run(srv.browser.page())
    run(page.evaluate("() => { const box = document.createElement('input'); box.name = 'name';"
                      " document.getElementById('careerform').prepend(box); }"))
    applies = [a for a in run(srv.inspect_form(include_dropdown_options=False))["actions"] if a["text"] == "Apply"]
    assert applies and all(a.get("is_submit") for a in applies)
    assert run(srv.click(applies[0]["id"]))["clicked"] is False
    # and a page that isn't a posting: an "Apply" submit is the final one, as before
    run(srv.browser.goto(fixture_url("site/sf-classic-posting.html")))
    assert run(srv.click("Apply"))["clicked"] is False

def test_iframe_form_and_linkedin_policy(srv, monkeypatch):
    job = srv.add_job(url=fixture_url("iframe_host.html"), title="Process Technician", company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    result = run(srv.autofill())
    labels = {f["label"]: f["value"] for f in result["filled"]}
    assert labels["Email *"] == "sam.rivera@example.com"
    assert labels["Resume/CV *"].endswith("resume.pdf")
    assert all(f["id"].startswith("f") for f in result["filled"])  # ids carry the frame prefix
    assert [f["label"] for f in result["needs_input"]] == ["Cover Letter"]

    # text lookup reaches into the iframe, and the submit guard still applies there
    blocked = run(srv.click("Submit Application"))
    assert blocked["clicked"] is False and "blocked" in blocked

    # Pretend this page is LinkedIn: the tool must hand the final click to the person.
    monkeypatch.setattr(srv, "detect_ats", lambda url: "linkedin")
    out = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert out["submitted"] is False and "click Submit themselves" in out["reason"]
    assert srv.get_job(job["id"])["job"]["status"] == "ready_to_submit"


def test_a_tab_looked_in_on_is_read_in_one_call_a_frame(srv, monkeypatch):
    """The desk looks in on a tab waiting for the person every few seconds (peek): each frame's form, words and any
    CAPTCHA in one call, not three (the review of Oct 15), read as before (the frame's boxes with its prefix)."""
    from playwright.async_api import Frame
    job = srv.add_job(url=fixture_url("iframe_host.html"), title="Process Technician", company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    tab = srv.browser.current_tab
    calls = []
    real = Frame.evaluate

    async def counted(self, expression, *a, **kw):
        calls.append(self.url)
        return await real(self, expression, *a, **kw)
    monkeypatch.setattr(Frame, "evaluate", counted)
    data, text = run(srv.browser.peek(tab))
    assert len(calls) == len(tab.frames) == 2
    assert any(f["label"] == "Email *" and f["id"].startswith("f") for f in data["fields"])
    assert "Apply below." in text and data["challenge"] is False and data["loading"] is False


def test_icims_privacy_gate_is_read_with_its_frames_headings_and_its_phone(srv):
    """Charles Schwab's iCIMS (live, Oct 10): its sign-in gate sits in a frame inside the careers page,
    which has a talent network sign-up of its own. Each frame's headings are said apart (by the
    prefix of its ids), the Phone Country Code's "— Make a Selection —" is no answer, so its
    countries are read, and its Number says it's the phone's (autocomplete). Autofill answers all
    three from the profile."""
    job = srv.add_job(url=fixture_url("site/icims-privacy-gate.html"), title="Analyst",
                      company="Example Financial")["job"]
    run(srv.open_application(job_id=job["id"]))
    form = run(srv.inspect_form())
    gate = next(a for a in form["actions"] if a["text"] == "I Acknowledge the Privacy Notice")
    frame = gate["id"].split("-")[0] + "-"
    assert form["frame_headings"][frame] == ["Privacy Notice and Sign-In"], form["frame_headings"]
    assert "Join our talent network" in form["frame_headings"][""], form["frame_headings"]
    code = by_label(form["fields"], "country code")
    assert code["kind"] == "listbox" and "(+1) United States" in code["options"], code
    assert by_label(form["fields"], "number")["autocomplete"] == "tel-national"
    result = run(srv.autofill())
    filled = {f["label"]: f["value"] for f in result["filled"]}
    assert filled == {"Email": "sam.rivera@example.com", "Country Code — Make a Selection —": "(+1) United States",
                      "Number": "480-555-0123"}, (filled, result["failed"])


def test_auto_mode_refuses_incomplete_form(srv, job_apply_home):
    import yaml

    prof_path = job_apply_home / "profile.yaml"
    prof = yaml.safe_load(prof_path.read_text(encoding="utf-8"))
    prof["settings"].update({"submit_mode": "auto", "auto_submit_ats": ["company_site"]})
    prof_path.write_text(yaml.safe_dump(prof), encoding="utf-8")

    job = srv.add_job(url=fixture_url("generic_form.html"), title="Field Service Engineer",
                      company="Example Litho")["job"]
    assert run(srv.open_application(job_id=job["id"]))["submit_policy"] == "auto"
    run(srv.autofill())
    out = run(srv.submit_application(job_id=job["id"]))
    assert out["submitted"] is False
    assert any(label.startswith("Why do you want") for label in out["empty_required"])
    assert srv.get_job(job["id"])["job"]["status"] == "in_progress"


def test_saved_blocks_drawn_late_are_counted_before_any_is_added(srv, monkeypatch):
    """Workday's My Experience opened again (Baker Tilly's and U.S. Bank's, run 52, Oct 13) draws the account's saved
    job a moment after the page: the desk counted none, added a block, and the saved one came beside it ("The page has
    more blocks than your profile has entries"). Blocks are looked for again a moment before any is added."""
    monkeypatch.setattr(browser_module, "SAVED_DRAW_WAIT", 2500)  # (the production wait: 1 s late is within it)
    job = srv.add_job(url=fixture_url("workday_experience.html") + "?saved=1000", title="FSE",
                      company="Example Litho")["job"]
    run(srv.open_application(job_id=job["id"]))
    work = run(srv.add_entries("work"))
    assert (work["clicks"], work["after"], work["wanted"]) == (0, 2, 2), work


def test_a_list_that_opens_on_its_placeholder_alone_is_read_once_its_choices_come(srv, monkeypatch):
    """BCBS of Arizona's and KLA's Workday (run 53, Oct 13): the Degree list opened on "Select One" alone, its choices
    a moment later; the desk read that as the whole list and stopped: "The Degree list has no choice for your Bachelor
    of Science". A list showing only its placeholder is read again until its choices come (or the wait ends)."""
    # (and Boeing's veteran list, run 56: still "Select One" alone after two seconds, its choices
    # there on the next pass)
    monkeypatch.setattr(browser_module, "LIST_PLACEHOLDER_WAIT", 5000)  # (the production wait: 3.2 s is within it)
    for late in (700, 3200):
        job = srv.add_job(url=fixture_url("workday_experience.html") + f"?degrees={late}", title="FSE",
                          company="Example Litho")["job"]
        run(srv.open_application(job_id=job["id"]))
        run(srv.add_entries("education"))
        degree = next(f for f in run(srv.inspect_form())["fields"] if f.get("section") == "Education 1"
                      and f["label"].startswith("Degree"))
        assert "Bachelor's Degree" in (degree.get("options") or []), (late, degree)


def test_ukg_blocks_named_only_by_their_region_are_counted_and_named(srv):
    """Desert Financial's UKG Pro (run 55, Oct 13): its blocks are form regions their aria-label numbers ("Work
    Experience 2"), with no heading, so none was counted and a block was added on every pass (eleven by the end), and
    their boxes had no block to go with a profile entry. They're counted, and they're the boxes' sections."""
    job = srv.add_job(url=fixture_url("site/ukg-blocks.html"), title="HR Analyst",
                      company="Example Credit Union")["job"]
    run(srv.open_application(job_id=job["id"]))
    work = run(srv.add_entries("work"))
    assert (work["before"], work["clicks"], work["after"]) == (2, 0, 2), work
    edu = run(srv.add_entries("education"))
    assert (edu["before"], edu["clicks"], edu["after"]) == (0, 1, 1), edu
    sections = {(f.get("section"), f["label"]) for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert {("Work Experience 1", "Job Title"), ("Work Experience 2", "Company / Organization"),
            ("Education 1", "School"), (None, "First Name")} <= sections, sections  # (the step's region isn't a block)


def test_ukg_saved_items_count_as_blocks(srv):
    """Desert Financial's, Nikon's and UCT's UKG Pro (run 56, Oct 13): the job the resume's parse saved is a read-only
    row with its own "Edit Experience Item 1" and no box, so none was counted; "Add Experience" opened an empty editor
    above it, whose Job Title, Company / Organization and From month and year the person was asked, and the job went
    in twice. A saved row counts as its section's block: nothing is added for a job or school already there."""
    job = srv.add_job(url=fixture_url("site/ukg-saved-items.html"), title="HR Analyst",
                      company="Example Credit Union")["job"]
    run(srv.open_application(job_id=job["id"]))
    work = run(srv.add_entries("work"))
    assert (work["before"], work["clicks"], work["after"]) == (2, 0, 2), work
    edu = run(srv.add_entries("education"))
    assert (edu["before"], edu["clicks"], edu["after"]) == (1, 0, 1), edu
    # (a third job wanted: one row added, its editor open and its own Edit hidden, counted as a block all the same)
    more = run(srv.add_entries("work", count=3))
    assert (more["before"], more["clicks"], more["after"]) == (2, 1, 3), more


def test_workday_experience_entries(srv):
    job = srv.add_job(url=fixture_url("workday_experience.html"), title="FSE", company="Example Litho")["job"]
    run(srv.open_application(job_id=job["id"]))

    work = run(srv.add_entries("work"))
    assert (work["before"], work["after"], work["wanted"]) == (0, 2, 2)
    edu = run(srv.add_entries("education"))
    assert (edu["after"], edu["wanted"]) == (1, 1)
    assert run(srv.add_entries("work"))["clicks"] == 0  # already enough blocks

    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    assert not [f for f in result["needs_input"] if f.get("section")], result["needs_input"]

    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    got = {(f.get("section"), f["label"].rstrip("*"), f.get("sublabel")): f["value"] for f in fields}
    assert got[("Work Experience 1", "Job Title", None)] == "Equipment Technician"
    assert got[("Work Experience 1", "I currently work here", None)] is True
    assert got[("Work Experience 1", "From", "Month")] == "03"
    assert got[("Work Experience 1", "From", "Year")] == "2021"
    assert ("Work Experience 1", "To", "Year") not in got  # hidden once "currently work here" is checked
    assert got[("Work Experience 2", "Company", None)] == "Example Fab Services"
    assert got[("Work Experience 2", "To", "Month")] == "02"
    assert got[("Work Experience 2", "Role Description", None)].startswith("PMs and troubleshooting")
    assert got[("Education 1", "School or University", None)] == "Arizona State University"
    assert got[("Education 1", "Degree", None)] == "Bachelor's Degree"
    assert got[("Education 1", "Field of Study", None)] == "Electrical Engineering"
    assert got[("Education 1", "Overall Result (GPA)", None)] == "3.4"
    assert got[("Education 1", "To (Actual or Expected)", "Year")] == "2020"


def test_dry_run_never_submits(srv, monkeypatch):
    from job_apply.browser import SubmitBlocked

    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    job = srv.add_job(url=fixture_url("generic_form.html"), title="FSE", company="Example Litho")["job"]
    assert run(srv.open_application(job_id=job["id"]))["submit_policy"] == "dry_run"
    run(srv.autofill())
    out = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert out["submitted"] is False
    assert out["reason"] == "Practice mode: the form is filled and left unsubmitted. Nothing was sent."
    assert srv.get_job(job["id"])["job"]["status"] == "ready_to_submit"
    # even the low-level click refuses, and the page is untouched
    submit_id = run(srv.browser.find_submit())[0]["id"]
    with pytest.raises(SubmitBlocked):
        run(srv.browser.press_submit(submit_id))
    assert "Thank you" not in run(srv.page_text())


def test_a_sign_in_forms_submit_may_be_clicked_and_no_other(srv, monkeypatch):
    """SuccessFactors' sign-in button reads "Submit": in a form holding only the email and
    password it sends the sign-in, so it may be clicked, practice mode included. A "Submit"
    with any other box beside the password stays refused."""
    from job_apply.browser import SubmitBlocked

    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    run(srv.browser.goto(fixture_url("site/signin-submit.html") + "?extra"))
    form = run(srv.inspect_form())
    submit = next(a for a in form["actions"] if a["text"] == "Submit")
    assert not submit.get("sign_in_form")
    with pytest.raises(SubmitBlocked):
        run(srv.browser.click(submit["id"]))
    assert run(run(srv.browser.page()).evaluate("() => window.signInTries")) == 0
    run(srv.browser.goto(fixture_url("site/signin-submit.html")))
    form = run(srv.inspect_form())
    submit = next(a for a in form["actions"] if a["text"] == "Submit")
    assert submit.get("sign_in_form") and submit.get("is_submit")
    run(srv.browser.click(submit["id"]))
    assert run(run(srv.browser.page()).evaluate("() => window.signInTries")) == 1


def test_a_date_whose_hint_covers_its_boxes_is_typed_in(srv):
    """Workday's Self Identify draws its date's "MM/DD/YYYY" hint over the Month, Day and Year
    boxes: a click on them timed out (live, Oct 2026), and the date was asked of the person."""
    run(srv.browser.goto(fixture_url("site/workday-date-hint.html")))
    boxes = {f["sublabel"]: f for f in run(srv.inspect_form())["fields"]}
    out = run(srv.fill_form([{"id": boxes["Month"]["id"], "value": "10"}, {"id": boxes["Day"]["id"], "value": "09"},
                             {"id": boxes["Year"]["id"], "value": "2026"}]))
    assert out["ok"] and not out.get("failed"), out
    got = {f["sublabel"]: f["value"] for f in run(srv.inspect_form())["fields"]}
    assert got == {"Month": "10", "Day": "09", "Year": "2026"}, got


def test_each_jobs_currently_work_here_box_is_its_own(srv):
    """Workday names every job's "I currently work here" box alike: the form reader took them for
    one group across the blocks (a report listed "Work Experience 1 (checkbox_group)"), and the
    current job's box was never ticked, which Workday won't save without (live, Oct 2026)."""
    run(srv.browser.goto(fixture_url("site/workday-my-experience.html")))
    run(srv.add_entries("work"))
    boxes = [f for f in run(srv.inspect_form())["fields"] if "currently work" in (f.get("label") or "").lower()]
    assert [(f["kind"], f.get("section")) for f in boxes] == [("checkbox", "Work Experience 1"),
                                                              ("checkbox", "Work Experience 2")], boxes
    run(srv.autofill())
    page = run(srv.browser.page())
    assert run(page.evaluate("() => [document.getElementById('cw-1').checked, "
                             "document.getElementById('cw-2').checked]")) == [True, False]


def test_date_parts_keep_their_blocks_name_past_a_current_value_group(srv):
    """Workday's My Experience (live, Dec 2026): a group around a date's parts is named "current value is MM/YYYY",
    and the form reader took that for the box's section, so nothing tied the From and To boxes to the job and the desk
    asked for dates the profile has. Written both ways Workday could (the wrapper labelled by it; an inner group
    named by it), the page reads the same sections as the plain one, and the work dates are filled."""
    def read_page(query):
        run(srv.browser.goto(fixture_url("site/workday-my-experience.html") + query))
        run(srv.add_entries("work"))
        run(srv.add_entries("education"))
        fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
        sections = [(f["label"], f.get("sublabel"), f.get("section")) for f in fields
                    if f.get("sublabel") in ("Month", "Year")]
        run(srv.autofill())
        page = run(srv.browser.page())
        values = run(page.evaluate("() => [...document.querySelectorAll('[role=spinbutton]')].map((e) => e.value)"))
        return sections, values

    plain, plain_values = read_page("")
    assert plain and all(section for _, _, section in plain), plain
    assert sum(1 for v in plain_values if v) >= 4, plain_values  # (the work dates, from the profile)
    assert read_page("?valuegroup") == (plain, plain_values)


@pytest.mark.slow
def test_a_covered_add_button_is_left_and_said(srv):
    """Nikon's UKG Pro (live, Oct 2026): after "Add Experience", the press of "Add Education" timed out
    (something drawn over it) and the error ended the whole application ("Something went wrong:
    TimeoutError"). A covered Add button is left as it is, and said; the other section's still works."""
    run(srv.browser.goto(fixture_url("site/workday-my-experience.html") + "?covered"))
    education = run(srv.add_entries("education"))
    assert (education["clicks"], education.get("add_button_covered")) == (0, True), education
    assert "covered" in education["note"], education
    work = run(srv.add_entries("work"))
    assert work["clicks"] == 1 and not work.get("add_button_covered"), work


# (the page's own waits: the toast goes 8 s after the page loads, timed against the presses that follow the page's
# production settle; the tests' shorter settle would start them sooner)
@pytest.mark.real_waits
def test_an_add_button_a_toast_covers_for_a_moment_is_pressed_once_it_clears(srv):
    """Workday's My Experience (issue #112, note 32): "added 1 work block(s)", then the work section's Add button
    was "covered" and its other blocks were left off (the page reached the form with 2 of 5 jobs). A cover that
    goes away on its own, a toast or a re-render, is waited on: the button is pressed again a little later. (The
    note here goes after 8 s, between the first press's timeout and the second's: the one press that found it there
    gave up after 3.)"""
    run(srv.browser.goto(fixture_url("site/workday-my-experience.html") + "?toast"))
    education = run(srv.add_entries("education"))
    assert (education["clicks"], education["after"]) == (1, 1), education
    assert not education.get("add_button_covered") and "note" not in education, education


def test_workday_date_parts_read_back_as_typed_whatever_the_order(srv):
    """Workday's date boxes (issue #112, note 13, live test 2, Oct 2026): every job's month came out 02
    (its year right) and the self-identify "Date" 02/02/2006, on two employers' sites, and the desk said
    nothing. A date's digits go to the part the date counts as current, which goes back to its first part
    whenever focus leaves the date: the year typed into a date left between its parts went into the month
    ("2019": month 02, year 019). Each date's parts are typed in one run from its first part, and read back."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html")))
    by = {(f.get("section") or f["label"], f.get("sublabel")): f["id"]
          for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    values = [(("From", "Month"), "10"), (("To", "Month"), "3"), (("Job Title", None), "Technician"),
              (("From", "Year"), "2019"), (("To", "Year"), "2021"),
              (("Date", "Month"), "10"), (("Date", "Day"), "9"), (("Name", None), "Sam Rivera"),
              (("Date", "Year"), "2026")]
    out = run(srv.fill_form([{"id": by[key], "value": value} for key, value in values]))
    assert all(r.get("ok") for r in out["results"]), out["results"]
    page = run(srv.browser.page())
    shown = run(page.evaluate("() => [...document.querySelectorAll('[role=group]')].map((g) => "
                              "[...g.querySelectorAll('[aria-hidden=true]')].map((d) => d.textContent).join('/'))"))
    assert shown == ["10/2019", "03/2021", "10/09/2026"], shown


def test_a_workday_year_that_reads_back_wrong_is_typed_once_more(srv):
    """HonorHealth's Workday (run 49, Oct 13; once in run 44 elsewhere): a school's year now and then lost the keys
    typed as it took focus, and read back 1900 ("typed 2016: 1900"); the desk said so and the job stopped. A date
    that doesn't read back as typed is typed once more, a little slower, before it's said."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html") + "?drops"))
    year = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]
                if f.get("section") == "First Year Attended" or f["label"] == "First Year Attended")
    out = run(srv.fill_form([{"id": year["id"], "value": "2016"}]))
    assert out["results"][0]["ok"], out["results"]
    page = run(srv.browser.page())
    assert run(page.evaluate("() => document.getElementById('education-1--firstYearAttended-dateSectionYear-input')"
                             ".getAttribute('aria-valuenow')")) == "2016"


def test_a_dates_second_try_never_takes_a_part_the_first_left_wrong(srv):
    """The review of 0.3.136: a month typed with its year empty, on a date that reads a lone number as its year as
    focus leaves it (Intel's and U.S. Bank's), came back as the year 2010. A second try that took the date as it
    then read typed the month alone and kept that year, which the profile never gave. The second try types the same
    parts with the same digits, and a part it didn't type must read as it did before: here it's still said."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html") + "?sticky&arrows"))
    by = {(f.get("section") or f["label"], f.get("sublabel")): f["id"]
          for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    out = run(srv.fill_form([{"id": by[("From", "Month")], "value": "10"}]))
    assert not out["results"][0].get("ok"), out["results"]
    assert "reads" in out["results"][0]["error"], out["results"]


def test_a_workday_date_whose_current_part_stays_put_gets_its_month(srv):
    """Intel's Workday (nightly live check, Oct 11): the date's current part stays where it was when focus
    leaves the date, and is marked so; with the year typed first, the month's digits went into the year and the
    month read MM ("Workday didn't take your profile's answer for ... (From)"). The part typed first is made
    current with a press of its display whenever the date marks another part current."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html") + "?sticky"))
    by = {(f.get("section") or f["label"], f.get("sublabel")): f["id"]
          for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    values = [(("From", "Year"), "2021"), (("From", "Month"), "3"), (("To", "Year"), "2023"), (("To", "Month"), "11")]
    out = run(srv.fill_form([{"id": by[key], "value": value} for key, value in values]))
    assert all(r.get("ok") for r in out["results"]), out["results"]
    page = run(srv.browser.page())
    shown = run(page.evaluate("() => [...document.querySelectorAll('[role=group]')].map((g) => "
                              "[...g.querySelectorAll('[aria-hidden=true]')].map((d) => d.textContent).join('/'))"))
    assert shown[:2] == ["03/2021", "11/2023"], shown


@pytest.mark.parametrize("order", ["month first", "year first", "backwards"])
def test_a_workday_date_takes_each_part_in_the_one_with_focus(srv, order):
    """Intel's and Entegris' Workday, traced live (Oct 12): digits go to the part with focus, whatever part the date
    marks current, and its arrows only move focus, wrapping round. The desk's arrow presses (0.3.116) took focus
    from the month to the year, so the month went into the year ("2003"), and the year began in the month ("02");
    seventeen employers stopped on their work history's From. Each part is focused, and typed, with no arrows.
    And as focus leaves such a date it's read again, a lone number as the year: the month typed with the year still
    empty came back as the year 2003 (Intel's and U.S. Bank's, traced live Oct 12). A date's parts given together
    are typed in one run."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html") + "?sticky&arrows"))
    by = {(f.get("section") or f["label"], f.get("sublabel")): f["id"]
          for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    values = [(("From", "Month"), "3"), (("From", "Year"), "2021"), (("To", "Month"), "11"), (("To", "Year"), "2023"),
              (("Date", "Month"), "10"), (("Date", "Day"), "9"), (("Date", "Year"), "2026")]
    if order == "year first":
        values = [values[1], values[0], values[3], values[2], values[6], values[4], values[5]]
    if order == "backwards":
        values = values[::-1]
    out = run(srv.fill_form([{"id": by[key], "value": value} for key, value in values]))
    assert all(r.get("ok") for r in out["results"]), out["results"]
    page = run(srv.browser.page())
    shown = run(page.evaluate("() => [...document.querySelectorAll('[role=group]')].map((g) => "
                              "[...g.querySelectorAll('[aria-hidden=true]')].map((d) => d.textContent).join('/'))"))
    assert shown == ["03/2021", "11/2023", "10/09/2026"], shown


def test_a_workday_dates_part_left_empty_isnt_checked_against_one_never_typed(srv):
    """The review of 0.3.121: a date's Month and Year given with its Day not, the Year wasn't typed with the Month
    (the empty Day between), yet the Month's fill said the date was wrong for the Year it hadn't typed."""
    run(srv.browser.goto(fixture_url("site/workday-date-sections.html") + "?sticky"))
    by = {(f.get("section") or f["label"], f.get("sublabel")): f["id"]
          for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    out = run(srv.fill_form([{"id": by[("Date", "Month")], "value": "10"},
                             {"id": by[("Date", "Year")], "value": "2026"}]))
    assert out["results"][0].get("ok"), out["results"]


def test_a_file_put_in_the_sites_open_upload_dialog_is_sent_with_its_upload(srv, tmp_path):
    """Amkor's SuccessFactors (the nightly of Oct 12): its "Upload Resume" dialog is open over the profile, its file
    box inside. The desk put the resume in the box, pressed Next, and the site said "Resume: field is required": the
    file counts only once the dialog's own Upload is pressed. It's pressed, and the dialog waited on to close."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    run(srv.browser.goto(fixture_url("site/successfactors-open-upload-dialog.html")))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    out = run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))
    assert out["results"][0].get("ok"), out["results"]
    page = run(srv.browser.page())
    assert run(page.inner_text("#resume")) == "resume.pdf is on file.", run(page.inner_text("body"))


@pytest.mark.parametrize("page,said",
                         [("phenom-resume-not-kept.html", "resume.pdf"), ("phenom-resume-not-kept.html?kept", None),
                          ("upload-cover-letter.html", None),
                          # EMD's page as it is (run 49): the resume's box above the form, unnamed
                          ("phenom-resume-not-kept.html?outside", "resume.pdf"),
                          ("phenom-resume-not-kept.html?outside&kept", None)])
def test_a_resume_the_site_didnt_keep_is_told_from_any_other_upload(srv, tmp_path, page, said):
    """Issue #112, note 28 and its review: the resume's own file box, its hidden fields beside it all empty, is a
    resume the site didn't keep; a cover letter's box, beside "resume" fields of a save-for-later elsewhere, isn't."""
    doc = tmp_path / "resume.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    name, _, query = page.partition("?")
    run(srv.browser.goto(fixture_url(f"site/{name}") + (f"?{query}" if query else "")))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    run(srv.fill_form([{"id": box["id"], "value": str(doc)}]))
    assert run(srv.browser.upload_not_kept()) == said


@pytest.mark.parametrize("query,said", [("again", "deleted"), ("again&twin", "deleted"), ("outside&again", "deleted"),
                                        ("twice", ""),
                                        ("submit", ""), ("reset", ""), ("sends", ""), ("neighbour", ""),
                                        ("confirm", "pressed"), ("toast", "gone"), ("chosen", "")])
def test_only_the_resumes_own_delete_is_pressed_for_it_to_go_up_again(srv, tmp_path, query, said):
    """The review of 0.3.153: the Delete beside a resume the page never kept is pressed only where it's sure. Its own
    row's (in the form, or beside the resume's box above it: EMD's page, ?outside, its Delete an icon), shown (a hidden
    copy of the row before it, ?twin, isn't), the name shown once (?twice: a cover letter's of the same name, each with
    a Delete: neither), never a button that sends or empties the form (?submit, ?reset) nor one whose own name says it
    sends (?sends: the check every press goes through), never a Delete in a list of files (?neighbour: the resume's own
    an icon with no words, a cover letter's beside it), and only a file the desk sent (?chosen: one the person chose,
    its box never given it by the desk). A Delete that asks first is turned down by the browser (?confirm): pressed, and
    the file still there, so it isn't said to be gone; a Delete that goes, leaving a note naming the file
    (?toast), is told apart."""
    doc = tmp_path / "resume.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    run(srv.browser.goto(fixture_url("site/phenom-resume-not-kept.html") + f"?{query}"))
    page = run(srv.browser.page())
    if query == "chosen":
        run(page.set_input_files("#resumeFile", str(doc)))
    else:
        box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
        run(srv.fill_form([{"id": box["id"], "value": str(doc)}]))
    assert run(srv.browser.upload_not_kept()) == "resume.pdf"
    assert run(srv.browser.delete_unkept_upload("resume.pdf")) == said
    assert run(page.evaluate("() => [window.sent, window.coverDeleted]")) == [False, False]
    shown = run(page.evaluate("() => document.body.innerText.includes('resume.pdf')"))
    assert shown is (said != "deleted"), run(page.inner_text("body"))
    if said == "deleted":  # (the box forgot it was given the file: the next fill sends it again, and it's kept)
        assert run(srv.browser.upload_state("resume.pdf")) == ""
        box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
        run(srv.fill_form([{"id": box["id"], "value": str(doc)}]))
        assert run(srv.browser.upload_state("resume.pdf")) == "kept"


@pytest.mark.parametrize("query,said", [("", "deleted"), ("unnamed", "deleted"), ("cover", "deleted"),
                                        ("stuck", "pressed"), ("submit", "")])
def test_only_the_kept_files_own_delete_is_pressed_for_the_tailored_one(srv, tmp_path, query, said):
    """NXP's Workday (the weekly probe): an account's last resume kept in My Experience's "Resume/CV" upload, read as
    the file's name, makes way for the one tailored for the job. Only that file's own Delete, in its own item of
    Workday's list, is pressed: never the cover letter's beside it (?cover); with no name shown (?unnamed), the box's
    one item's; never one that sends the form (?submit). A Delete that asks first is turned down by the browser
    (?stuck), and said as pressed with the file still there. The box the desk then sends a file into is its own."""
    run(srv.browser.goto(fixture_url("site/workday-kept-resume.html") + f"?{query}"))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    name = "" if "unnamed" in query else "2024-resume.pdf"
    shown = "uploaded" if not name else "2024-resume.pdf, 2024-cover-letter.pdf" if query == "cover" else name
    assert (box["value"], box.get("section")) == (shown, "Resume/CV"), box
    assert run(srv.browser.kept_upload_state(box["id"])) == ""
    assert run(srv.browser.delete_kept_upload(box["id"], name)) == said
    page = run(srv.browser.page())
    counted = run(page.evaluate("() => [sessionStorage.getItem('deletes'), sessionStorage.getItem('coverDeletes'), "
                                "window.sent]"))
    assert counted == ["1" if said == "deleted" else None, None, False], counted
    body = run(page.inner_text("body"))
    assert ("2024-cover-letter.pdf" in body) is (query == "cover"), body
    assert (name in body and "Successfully Uploaded!" in body) is (said != "deleted"), body
    if query:
        return
    tailored = tmp_path / "Sam_Rivera_Resume.pdf"
    tailored.write_bytes(b"%PDF-1.4 test")
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    assert not box.get("value"), box
    run(srv.fill_form([{"id": box["id"], "value": str(tailored)}]))
    assert run(srv.browser.kept_upload_state(box["id"])) == "mine"


@pytest.mark.parametrize("query,said", [("toast", "deleted"), ("rerender", "pressed"), ("unnamed&card", ""),
                                        ("unnamed&section", ""), ("hidden", "")])
def test_never_a_delete_but_the_kept_files_own_and_only_its_item_gone_is_deleted(srv, query, said):
    """The review of 0.3.209. The file is deleted once its own item is gone from Workday's list: a Delete that leaves a
    note naming the file (?toast) has deleted it; one that draws the list again with the file still in it (?rerender)
    hasn't, though the Delete pressed is gone. And never a Delete outside the file's own item: a saved block's Delete
    beside the upload, its item's own control no Delete (?card); a Remove of the whole section, its item with no control
    (?section); another item's Remove, the file's own Delete hidden (?hidden)."""
    run(srv.browser.goto(fixture_url("site/workday-kept-resume.html") + f"?{query}"))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    name = "" if "unnamed" in query else "2024-resume.pdf"
    assert box["value"] == (name or "uploaded"), box
    assert run(srv.browser.delete_kept_upload(box["id"], name)) == said
    page = run(srv.browser.page())
    counted = run(page.evaluate("() => ['deletes', 'cardDeletes', 'sectionRemoves', 'otherRemoves']"
                                ".map((k) => sessionStorage.getItem(k))"))
    assert counted == ["1" if said == "deleted" else None, None, None, None], counted
    items = run(page.evaluate("() => document.querySelectorAll('#rs-files [data-automation-id=\"file-upload-item\"]')"
                              ".length"))
    assert items == (0 if said == "deleted" else 2 if query == "hidden" else 1), items


def test_a_file_kept_outside_workdays_list_is_never_deleted(srv):
    """The review of 0.3.209: another site's list of stored files may be the person's own file library, where a Delete
    takes the file off their account. A kept file the box shows outside Workday's list of files (a plain row, its name
    and a Delete) is never pressed for: "other"."""
    run(srv.browser.goto(fixture_url("site/workday-kept-resume.html") + "?plain"))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    assert box["value"] == "2024-resume.pdf", box
    assert run(srv.browser.kept_upload_state(box["id"])) == "other"
    assert run(srv.browser.delete_kept_upload(box["id"], "2024-resume.pdf")) == ""
    assert run(run(srv.browser.page()).evaluate("() => sessionStorage.getItem('plainDeletes')")) is None


def test_a_dialog_that_isnt_an_uploads_alone_is_never_pressed(srv, tmp_path):
    """The review of the open upload dialog's press: an application drawn as a dialog, its resume box beside a name
    box and a "Save" that sends it, would have been sent (around the guard every press goes through). Only a dialog
    holding nothing but its file box is pressed."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    run(srv.browser.goto(fixture_url("site/successfactors-open-upload-dialog.html") + "?form"))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    out = run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))
    assert out["results"][0].get("ok"), out["results"]
    assert run(run(srv.browser.page()).evaluate("() => window.sent")) is False


def test_a_press_allowed_to_send_is_never_found_again_by_its_words(srv, tmp_path):
    """The safety audit (Oct 12): a press the desk makes with allow_submit (a Create Account form's own button) whose
    button was redrawn was found again by its words, anywhere on the page, and pressed with no check: another form's
    "Submit". It's refused instead; the desk stops there."""
    page_file = tmp_path / "redrawn.html"
    page_file.write_text('<!doctype html><form id="acct" onsubmit="window.sent.push(\'acct\'); return false;">'
                         '<label for="e">Email</label><input id="e" type="email"><button type="submit">Submit</button>'
                         '</form><form id="app" onsubmit="window.sent.push(\'app\'); return false;">'
                         '<label for="n">Name</label><input id="n"></form><script>window.sent = [];</script>',
                         encoding="utf-8")
    run(srv.browser.goto(page_file.as_uri()))
    button = next(a for a in run(srv.inspect_form(include_dropdown_options=False))["actions"] if a["text"] == "Submit")
    page = run(srv.browser.page())
    # the account's form redrawn without its button, and the application's own Submit drawn
    run(page.evaluate("""() => { document.querySelector('#acct button').remove();
      const b = document.createElement('button'); b.type = 'submit'; b.textContent = 'Submit';
      document.getElementById('app').append(b); }"""))
    with pytest.raises(KeyError):
        run(srv.browser.click(button["id"], allow_submit=True))
    assert run(page.evaluate("() => window.sent")) == []


@pytest.mark.parametrize("how", ["dialog", "box", "chooser"])
def test_a_resume_uploaded_through_the_sites_own_dialog(srv, tmp_path, how):
    """APS's SuccessFactors (the live check's plus probe, Oct 11): its resume is a "+" button that opens a dialog
    ("Upload a Resume Opens a dialog"), with no file box on the page, so the desk never saw it and the site said
    "Resume is required". It's read as the resume's box, and the file goes in through what the button opens: the
    browser's file chooser, or the dialog's own file box (after its Browse), then the dialog's Upload."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    query = "" if how == "dialog" else f"?{how}"
    run(srv.browser.goto(fixture_url("site/successfactors-upload-dialog.html") + query))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["label"] == "Resume")
    assert (box["label"], box["required"], box["value"], box.get("opens_dialog")) == ("Resume", True, "", True), box
    if how == "dialog":  # as the desk fills it: the profile's resume (the tests' profile has one)
        result = run(srv.autofill())
        assert not result["failed"], result["failed"]
        name = Path(config.Profile.load().get("documents.resume")).name
    else:
        out = run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))
        assert out["results"][0].get("ok"), out["results"]
        name = "resume.pdf"
    again = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["label"] == "Resume")
    assert again["value"] == name, again


@pytest.mark.parametrize("how", ["dialog", "box"])
def test_an_upload_through_a_dialog_touches_only_what_it_opened(srv, tmp_path, how):
    """With a cookie banner on show, another upload's file box on the page and the site's "Browse jobs" link: the
    resume goes through the dialog its button opened, and nothing else is pressed or given the file (a cookie
    banner is never accepted for the person)."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    run(srv.browser.goto(fixture_url("site/successfactors-upload-dialog.html")
                         + f"?others{'&box' if how == 'box' else ''}"))
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["label"] == "Resume")
    out = run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))
    assert out["results"][0].get("ok"), out["results"]
    page = run(srv.browser.page())
    assert run(page.evaluate("() => [!!window.cookieAccepted, document.getElementById('cover').files.length, "
                             "location.hash]")) == [False, 0, ""]


def test_each_jobs_dates_go_in_its_own_block(srv):
    """A Workday site's dates are each a fieldset of their own, with each part's "MM" or "YYYY"
    drawn over its box: the desk filled every job's title, company and description and left all
    its From and To boxes empty, asked bare with no job named (live, Oct 2026)."""
    run(srv.browser.goto(fixture_url("site/workday-experience-blocks.html")))
    run(srv.add_entries("work"))
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    dates = [f for f in fields if f.get("role") == "spinbutton"]
    assert [f.get("section") for f in dates] == ["Work Experience 1"] * 4 + ["Work Experience 2"] * 4, dates

    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    assert not [f for f in result["needs_input"] if f.get("section", "").startswith("Work")], result["needs_input"]
    got = {(f.get("section"), f["label"].rstrip("*"), f.get("sublabel")): f["value"]
           for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert (got[("Work Experience 1", "From", "Month")], got[("Work Experience 1", "From", "Year")]) == ("03", "2021")
    assert ("Work Experience 1", "To", "Month") not in got  # it's the job held now
    assert [got[("Work Experience 2", d, p)] for d in ("From", "To") for p in ("Month", "Year")] == \
        ["06", "2018", "02", "2021"]


def test_blocks_drawn_after_their_heading_are_read_and_filled(srv, job_apply_home):
    """A Workday site draws a new Education block's heading at once and its boxes a moment later:
    the desk added two blocks and read the page before their boxes were there, so the second was
    never filled (live, Oct 2026). Its Degree list has nothing for classes without a degree, so
    that box stays the person's: never High School, GED or Associates for coursework."""
    import yaml

    path = job_apply_home / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    school = profile["education_history"][0]["school"]
    profile["education_history"].append({"school": school, "degree": "", "major": "Physics", "start": 2021,
                                         "end": 2022})
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    run(srv.browser.goto(fixture_url("site/workday-experience-blocks.html")))
    assert run(srv.add_entries("education"))["after"] == 2

    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    got = {(f.get("section"), f["label"].rstrip("*"), f.get("sublabel")): f["value"]
           for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert got[("Education 1", "Degree", None)] == "Bachelors"
    boxes = (("School or University", None), ("Field of Study", None), ("From", "Year"),
             ("To (Actual or Expected)", "Year"))
    assert [got[("Education 2", label, sub)] for label, sub in boxes] == [school, "Physics", "2021", "2022"]
    assert got[("Education 2", "Degree", None)] == "Select One"
    degree = next(f for f in result["needs_input"] if f["label"] == "Degree*")
    assert degree["section"] == "Education 2" and "Associates" in degree["options"], degree


def test_blocks_are_added_inside_the_frame_that_holds_the_form(srv):
    """An application drawn inside a frame on the careers page (iCIMS's #icims_content_iframe; eleven employers on
    the lists): the desk looked for the section's Add button on the page around the frame, found none, and went on
    with one job and one school (the review of Oct 15). The frame holding the Add button is the one pressed in, the
    block it drew is marked there, and the button's id says its frame, as every other id the form reader gives does
    (the review of 0.3.186: an unprefixed id sent Claude's click to the page around it)."""
    run(srv.browser.goto(fixture_url("site/framed-experience-blocks.html")))
    added = run(srv.add_entries("work"))
    assert (added["before"], added["after"], added["clicks"], added["add_button_found"]) == (1, 2, 1, True), added
    assert run(srv.browser.added_blocks()) == ["Work Experience 2"]
    form = run(srv.inspect_form(include_dropdown_options=False))
    assert all(re.match(r"f\d+-", f["id"]) for f in form["fields"]), form["fields"]  # (the frame's: the page has none)
    assert {f.get("section") for f in form["fields"]} >= {"Work Experience 1", "Work Experience 2"}, form["fields"]
    adds = [a for a in form["actions"] if a["text"].startswith("Add")]
    assert adds and all(re.match(r"f\d+-add\d+$", a["id"]) for a in adds if "add" in a["id"]), adds


def test_a_careers_pages_own_add_is_never_pressed_for_the_forms(srv):
    """The review of 0.3.186: with no block of the kind yet in the form's frame, a careers page's own "Add" under a
    heading of the kind ("Continuing Education": "Add to calendar") tied with the frame's and was pressed. The frame
    holding the form's boxes wins the tie."""
    run(srv.browser.goto(fixture_url("site/framed-experience-blocks.html") + "?outeradd"))
    added = run(srv.add_entries("education"))
    assert (added["before"], added["after"], added["clicks"]) == (0, 1, 1), added
    page = run(srv.browser.page())
    assert run(page.evaluate("() => window.outerPressed || 0")) == 0


def test_a_frame_that_goes_away_while_blocks_are_added_ends_the_adding(srv):
    """The review of 0.3.186: the chosen frame taken away by the careers page (drawn again) raised from add_entries and
    failed the job ("Something went wrong"); before frames were read, the desk went on with one block. What was done
    stands, and the job goes on."""
    run(srv.browser.goto(fixture_url("site/framed-experience-blocks.html") + "?detach"))
    added = run(srv.add_entries("education"))
    assert added["clicks"] == 1 and not added.get("add_button_covered"), added


def test_a_page_whose_script_hangs_never_holds_the_browser(srv, monkeypatch):
    """The review of 0.3.188: with the form read bounded, inspect still re-read a hung page FORM_DRAW_TRIES times, then
    waited for ever on its title; the page's words and its bot-check look waited for ever too. Each read gives up after
    READ_TIMEOUT, and a page that hung isn't read again at once."""
    import time

    monkeypatch.setattr(browser_module, "READ_TIMEOUT", 1)
    run(srv.browser.goto(fixture_url("site/hangs-after-load.html")))

    async def reads():
        await asyncio.sleep(1)  # (its script hangs now)
        start = time.monotonic()
        data = await srv.browser.inspect(include_dropdown_options=False)
        text = await srv.browser.visible_text()
        challenge = await srv.browser.challenge_showing()
        return time.monotonic() - start, data, text, challenge

    took, data, text, challenge = run(reads())
    assert took < 10, took
    assert data.get("hung") and not data["fields"] and text == "" and challenge is False, (data, text)


def test_final_apply_button_honeypot_and_enter(srv, monkeypatch):
    job = srv.add_job(url=fixture_url("apply_button_form.html"), title="Tech", company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    form = run(srv.inspect_form())
    assert not any("blank" in f["label"].lower() for f in form["fields"])  # bot trap never reported
    actions = {a["text"]: a for a in form["actions"]}
    assert actions["Apply"].get("is_submit") and actions["Apply"].get("form_submit")
    assert actions["Search"].get("form_submit") and not actions["Search"].get("is_submit")

    deg = next(f for f in form["fields"] if f["label"] == "Degree")
    assert deg["kind"] == "combobox" and "Bachelor's Degree" in deg["options"]  # read through the click-blocking layer

    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    assert {f["label"] for f in result["filled"]} >= {"First Name", "Last Name", "Email", "City", "Degree"}
    assert "Thank you" not in run(srv.page_text())  # typing into the in-form combobox pressed no Enter
    # the export-control question offers no plain yes/no, so it's left for the person
    assert any(n["label"].startswith("Are you a U.S. person") for n in result["needs_input"])
    after = {f["label"]: f["value"] for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert after["Degree"] == "Bachelor's Degree"
    assert after["Gender"] == "Decline to self-identify"
    # menus stay open on this page, so when inspect opened them one after another each field
    # still had to list only its own choices
    menus = {f["label"]: f.get("options") for f in form["fields"] if f["kind"] == "combobox"}
    assert menus["Gender"] == ["Male", "Female", "Decline to self-identify"]
    assert ("Male" not in menus["Degree"]
            and "Other" in menus["Are you a U.S. person as defined by export control regulations (EAR)?"])

    blocked = run(srv.click("Apply"))  # a form's own "Apply" button is the final submit
    assert blocked["clicked"] is False

    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert run(srv.click("Search"))["clicked"]  # step-like form buttons still work in a dry run
    assert "searched" in run(srv.page_text())
    assert run(srv.click("Send it"))["clicked"] is False  # any other form submit is refused in a dry run
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    assert run(srv.click("Send it"))["clicked"]  # outside a dry run it's an ordinary button

    done = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert done["submitted"] and done["confirmed"]


def test_a_choice_that_opens_a_list_of_its_own_is_picked_inside_it(srv):
    """Workday's "How Did You Hear About Us?" (live test 2, issue #112, note 15): every choice opens a
    second list, here with one choice of the same name ("<employer> website" > "<employer> website"). The
    desk picked the first level and stopped ("Picked ... but the field didn't take it"). Inside the list
    it opens, the choice of the same name (or the only one) is picked."""
    run(srv.browser.goto(fixture_url("site/workday-two-level-list.html")))
    field = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]
                 if f["label"].startswith("How Did You Hear"))
    out = run(srv.fill_form([{"id": field["id"], "value": "Example Fab website"}]))
    assert out["results"][0].get("ok"), out["results"]
    page = run(srv.browser.page())
    assert run(page.evaluate("() => document.getElementById('source').textContent")) == "Example Fab website"


def test_inside_a_list_a_choice_opens_only_the_answer_or_its_namesake_is_picked():
    """The list a choice opens: the answer, or the entry named like the choice ("<employer> website ›" opens
    "<employer> website"); never a lone entry that's something else ("Job Board ›" opening only "Indeed" isn't
    the profile's "Job Board")."""
    from job_apply.browser import _inner_choice

    assert (_inner_choice("Company Website", "Example Fab website \u203a", ["Example Fab website"])
            == "Example Fab website")
    assert _inner_choice("Job Board", "Job Board / Social Network \u203a", ["Indeed"]) is None
    assert _inner_choice("LinkedIn", "Job Board / Social Network \u203a", ["Indeed", "LinkedIn"]) == "LinkedIn"


def test_a_confirmation_drawn_a_few_seconds_after_submit_is_seen(srv):
    """Workday (live test 2, issue #112, note 19): both applications the person had the desk submit went
    in, and Workday showed "Application Submitted / Congratulations! Thank you for submitting your
    application!" in a dialog over its candidate home a few seconds later. The desk had already looked,
    and said "no confirmation showed". It watches for one a while longer."""
    job = srv.add_job(url=fixture_url("site/workday-review.html"), title="FSE", company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    done = run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert done["submitted"] and done["confirmed"], done
    assert srv.get_job(job["id"])["job"]["status"] == "applied"


def test_click_finds_a_replaced_button_and_checks_it_again(srv, monkeypatch):
    """Oracle's pages swap a button out between reading it and clicking it."""
    import job_apply.browser as browser_module

    run(srv.open_application(url=fixture_url("apply_button_form.html")))
    page = run(srv.browser.page())
    run(page.evaluate("() => { const a = document.createElement('a'); a.href = '#top'; a.textContent = 'Apply'; "
                      "document.body.prepend(a); }"))
    form = run(srv.inspect_form(include_dropdown_options=False))
    search = next(a for a in form["actions"] if a["text"] == "Search")
    link = next(a for a in form["actions"] if a["text"] == "Apply" and not a.get("form_submit"))
    # The first look at an element replaces it: with a copy (Search), or with nothing (the
    # link), so finding it again by its text lands on the form's own final Apply button.
    monkeypatch.setattr(browser_module, "ELEMENT_INFO_JS", (
        "(el) => { const info = (" + browser_module.ELEMENT_INFO_JS.strip() + ")(el);"
        " if (!window.swapped) { window.swapped = true;"
        "   if (el.tagName === 'A') el.remove();"
        "   else { const copy = el.cloneNode(true); copy.removeAttribute('data-ja-id'); el.replaceWith(copy); } }"
        " return info; }"))
    assert run(srv.click(search["id"]))["clicked"]
    assert "searched" in run(srv.page_text())
    run(page.evaluate("() => { window.swapped = false; }"))
    assert run(srv.click(link["id"]))["clicked"] is False
    assert "Thank you" not in run(srv.page_text())


def test_click_is_not_repeated_on_a_page_that_moved_on(srv, monkeypatch):
    """When a click times out because the page already went to the next step, the
    same-named button there must not be clicked as well."""
    import job_apply.browser as browser_module

    monkeypatch.setattr(browser_module, "CLICK_TIMEOUT", 1500)
    run(srv.open_application(url=fixture_url("apply_button_form.html")))
    page = run(srv.browser.page())
    run(page.evaluate("""() => {
      window.clicks = 0;
      const next = document.createElement('button');
      next.type = 'button';
      next.textContent = 'Continue';
      next.addEventListener('mouseover', () => {
        history.pushState({}, '', '#step-2');  // the next step, with its own Continue
        const again = next.cloneNode(true);
        again.removeAttribute('data-ja-id');
        again.addEventListener('click', () => { window.clicks += 1; });
        next.replaceWith(again);
      }, {once: true});
      document.body.prepend(next);
    }"""))
    form = run(srv.inspect_form(include_dropdown_options=False))
    cont = next(a for a in form["actions"] if a["text"] == "Continue")
    out = run(srv.click(cont["id"]))
    assert out["clicked"] and out["url"].endswith("#step-2") and "moved on" in out["note"]
    assert run(page.evaluate("() => window.clicks")) == 0


def test_inspect_waits_for_a_form_drawn_late(srv, monkeypatch):
    """Oracle's email step draws its form a moment after the page itself (with the desk's own wait: the tests'
    is shorter)."""
    monkeypatch.setattr(browser_module, "FORM_DRAW_WAIT", 500)
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.evaluate("""() => setTimeout(() => {
      const f = document.createElement('form');
      f.innerHTML = '<label for=em>Email Address</label><input id=em type=email required>';
      document.body.append(f);
    }, 1200)"""))
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert [f["label"] for f in fields] == ["Email Address"]


def test_errors_are_read_without_icon_glyphs(srv):
    """Amkor's sign-in shows its error after an icon-font glyph, and an alert that's only a glyph."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
      '<div role="alert">\ue0b1 Invalid email address or password.</div><div role="alert">\ue1f7</div>')"""))
    assert run(srv.browser.inspect(False))["errors"] == ["Invalid email address or password."]


@pytest.mark.parametrize("mode", ["", "?slow"])
def test_oracle_address_lookups_are_picked_from_their_grid_in_the_right_state(srv, mode):
    """Texas Instruments' and onsemi's Oracle address boxes are lookups whose entries are a
    grid's cells, and live, every one failed ("nothing in its list matched"). The first
    entries for a city or a street can be in another state ("Chandler, Henderson, TX"), and a
    ZIP can cover two places: the pick is the one that matches the rest of the address.

    ?slow: onsemi's City, State and County, drawn afresh from the ZIP picked, are gone for a
    moment first; live, State was then asked as a question though the site had filled it."""
    run(srv.open_application(url=fixture_url("site/oracle-address.html") + mode))
    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    page = run(srv.browser.page())
    assert run(page.input_value("#postalCode4")) == ""  # the ZIP's extension, not the ZIP (onsemi, live)
    assert run(page.evaluate("() => window.picked")) == {
        "addressLine1": "100 W MAIN ST, CHANDLER, ARIZONA, 85225",
        "postalCode": "85225, Chandler, Maricopa, AZ",  # not Chandler Heights
        "city": "Chandler, Maricopa, AZ",  # not Chandler, Henderson, TX
        "region2": "Arizona",
        "region1": "Maricopa",  # filled in by the site from the ZIP: the profile has no county
    }


def test_sign_in_and_create_account_buttons_say_where_they_are(srv):
    """Workday's sign-in pop-up open over its Create Account form: the header's "Sign In" comes
    before the pop-up's password box, the pop-up's own buttons after it, and the form behind it
    (whose boxes aren't read) has its own "Create Account", which creates the account."""
    run(srv.open_application(url=fixture_url("site/signin-header-popup.html") + "?start=popup"))
    form = run(srv.browser.inspect(False))
    assert [f["label"] for f in form["fields"]] == ["Email Address", "Password"]  # the pop-up's
    flags = [(a["text"], bool(a.get("after_password")), bool(a.get("account_form"))) for a in form["actions"]]
    assert flags[0] == ("Sign In", False, False)  # the header's
    assert ("Create Account", False, True) in flags  # the form's own button (a div), behind the pop-up
    assert flags[-4:] == [("Sign In", True, False), ("Create Account", True, False),
                          ("Forgot your password?", True, False), ("Close", True, False)]  # the pop-up's


def test_a_job_board_that_is_down_says_so(srv):
    """Daifuku's iCIMS board, live (Oct 2026), answered HTTP 521 (Cloudflare: the site's own
    server down). Read as a page, that was a board with no openings."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from job_apply.browser import SiteDown

    class Down(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (b"<html><head><title>Error : careers-example.icims.com</title></head>"
                    b"<body>Web server is down</body></html>")
            if self.path.startswith("/challenge"):  # Cloudflare's check: a 503 that clears by itself
                body = b"<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
                self.send_response(503)
            else:
                self.send_response(521)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Down)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{site.server_address[1]}/jobs/search?ss=1"
        with pytest.raises(SiteDown, match=r"127\.0\.0\.1 is down right now \(HTTP 521\)"):
            run(srv.browser.frames_html(url))
        with pytest.raises(SiteDown):
            run(srv.browser.listing_pages(url, "tr.jobResultItem"))
        # a bot check isn't the site being down: the page is read (and the check waited out)
        pages = run(srv.browser.frames_html(f"http://127.0.0.1:{site.server_address[1]}/challenge"))
        assert "Checking your browser" in pages[0]
    finally:
        site.shutdown()


def test_search_text_left_in_a_picker_is_no_evidence(srv):
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.evaluate("() => { const form = document.createElement('form'); "
                      "form.innerHTML = '<div><input id=eth value=C></div>"
                      "<input id=other>'; document.body.prepend(form); }"))
    loc = page.locator("#eth")
    run(srv.browser._confirm_choice(page, loc, "Choose not to disclose"))  # "C" is what was typed, not a choice
    run(page.evaluate("() => { document.getElementById('eth').value = 'Asian'; }"))
    with pytest.raises(ValueError):
        run(srv.browser._confirm_choice(page, loc, "Choose not to disclose"))


def test_dry_run_keeps_later_statuses(srv, monkeypatch):
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    job = srv.add_job(url=fixture_url("generic_form.html"), title="FSE", company="Example Litho")["job"]
    srv.update_job(job["id"], status="interviewing")
    run(srv.open_application(job_id=job["id"]))
    run(srv.submit_application(job_id=job["id"], user_confirmed=True))
    assert srv.get_job(job["id"])["job"]["status"] == "interviewing"


def test_ingest_reports_navigation_failure(srv):
    run(srv.open_application(url=fixture_url("generic_form.html")))
    out = run(srv.ingest_job("http://127.0.0.1:9/no-such-posting", use_browser=True))
    assert out["saved"] is False and "couldn't open" in out["error"]
    assert srv.list_jobs()["count"] == 0  # nothing saved from the page that was already open


def test_capture_json_takes_the_keyword_search_and_enlarges_it(srv):
    """ASML's page calls its search API twice (facets, then the keyword search); take the
    keyword one, with its page size raised before it leaves the browser."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from job_apply.search import sitecore_rewrite, sitecore_wants

    page = b"""<!doctype html><title>Find your job</title><script>
      const send = search => fetch('/discover/v2/1', {method: 'POST', headers: {'content-type': 'application/json'},
                                                      body: JSON.stringify({widget: {items: [{rfk_id: 'jobs', search}]}})});
      const keyphrase = new URLSearchParams(location.search).get('query');
      send({limit: 25, facet: {all: true}}).then(() => send({limit: 25, offset: 50, query: {keyphrase}}));
    </script>"""  # noqa: E501

    class Site(BaseHTTPRequestHandler):
        def reply(self, kind, body):
            self.send_response(200)
            self.send_header("content-type", kind)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply("text/html", page)

        def do_POST(self):
            received = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.reply("application/json", json.dumps({"received": received}).encode())

        def log_message(self, *args):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{site.server_port}/careers?query=field%20service"
        got = run(srv.browser.capture_json(url, "/discover/v2/", want=sitecore_wants, rewrite=sitecore_rewrite))
    finally:
        site.shutdown()
    search = got["received"]["widget"]["items"][0]["search"]
    assert search == {"limit": 100, "offset": 0, "query": {"keyphrase": "field service"}}
    assert run(srv.browser.page()).url == "about:blank"  # the search tab didn't take over


def test_a_workday_cover_is_the_submit_found_not_its_hidden_button(srv):
    """Workday draws a form's own button hidden (aria-hidden) under a div of its own that takes the
    click (data-automation-id="click_filter"). Over a final Submit, the cover is the button found to
    submit with, and reads as that button; the hidden one, which does nothing, isn't."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form><label for="n">Name</label><input id="n">
        <div style="position: relative; width: 200px; height: 40px">
          <div role="button" tabindex="0" data-automation-id="click_filter" style="position: absolute; inset: 0"></div>
          <button type="submit" aria-hidden="true" tabindex="-2" style="width: 100%; height: 100%">Submit</button>
        </div></form>"""))
    found = run(srv.browser.find_submit())
    assert [(a["text"], bool(a.get("covered"))) for a in found] == [("Submit", False)], found
    info = run(srv.browser.element_info(found[0]["id"]))
    assert info is not None and info["label"] == "Submit", info


def test_a_button_found_by_its_words_is_the_one_named_so_exactly_first(srv):
    """The review of Oct 15: a button found again by its words (Claude's click by text, or one the page drew again) was
    the first whose name held them: click("Next") pressed "Next of kin details". The one named exactly so comes first;
    a name that only holds the words is the fallback."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <a href="#kin" onclick="window.pressed = 'kin'">Next of kin details</a>
      <button type="button" onclick="window.pressed = 'next'">Next</button>
      <button type="button" onclick="window.pressed = 'save'">Save draft for later</button>"""))
    found = run(srv.browser._find_by_text(page, "Next"))
    assert run(found.inner_text()).strip() == "Next"
    # (no button named so exactly: the one holding the words)
    found = run(srv.browser._find_by_text(page, "Save draft"))
    assert run(found.inner_text()).strip() == "Save draft for later"


def test_a_resume_goes_into_a_page_once_though_its_box_empties(srv, job_apply_home):
    """Nikon's UKG Pro (live run 13, Oct 2026) empties its upload box once it has the file, so each pass read it
    as never uploaded and uploaded the resume again; each upload set its resume reading going, which emptied
    Address 1 and Zip after they were filled. A file goes into a page once; a reloaded page gets it again."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    resume = job_apply_home / "resume-once.pdf"
    resume.write_bytes(b"%PDF-1.4 test")

    async def upload_page():
        await page.set_content("""<label for="cv">Upload Resume</label><input id="cv" type="file">
          <script>window.uploads = 0; document.getElementById('cv').addEventListener('change', (e) => {
            window.uploads += 1; e.target.value = ''; });</script>""")

    run(upload_page())
    for _ in range(2):
        box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
        assert run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))["results"][0]["ok"]
    assert run(page.evaluate("() => window.uploads")) == 1
    # its box drawn afresh after the upload (UKG's, live run 15), with the file named on the page: not uploaded again
    run(page.goto(fixture_url("jsonld_posting.html")))
    run(page.set_content("""<label for="cv">Upload Resume</label><div id="w"><input id="cv" type="file"></div><p id="n"></p>
      <script>window.uploads = 0; function arm() { document.getElementById('cv').addEventListener('change', (e) => {
        window.uploads += 1; document.getElementById('n').textContent = e.target.files[0].name
          + ' has been used to pre-fill part of your application.';
        document.getElementById('w').innerHTML = '<input id="cv" type="file">'; arm(); }); } arm();</script>"""))  # noqa: E501
    for _ in range(2):
        box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
        out = run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))["results"][0]
        assert out["ok"], out
    assert run(page.evaluate("() => window.uploads")) == 1
    run(page.goto(fixture_url("jsonld_posting.html")))  # a page loaded afresh: uploaded again
    run(upload_page())
    box = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"] if f["kind"] == "file")
    run(srv.fill_form([{"id": box["id"], "value": str(resume)}]))
    assert run(page.evaluate("() => window.uploads")) == 1  # (its own count: one upload on this page)


def test_a_maps_own_controls_are_not_the_pages_buttons(srv):
    """Benchmark's Infor posting (live run 10, Oct 11) holds a Google map whose controls ("Keyboard shortcuts",
    "Map camera controls", "Show satellite imagery") are drawn afresh all the while, so the page never looked
    the same twice, and the desk didn't see its Apply go nowhere. A map's own controls aren't read as the
    page's buttons."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""<h1>Field Service Technician</h1><button type="button">Apply</button>
      <div class="gm-style"><button type="button">Keyboard shortcuts</button>
        <button type="button">Map camera controls</button><button type="button">Show satellite imagery</button></div>"""))  # noqa: E501
    texts = [a["text"] for a in run(srv.inspect_form(include_dropdown_options=False))["actions"]]
    assert texts == ["Apply"], texts


@pytest.mark.parametrize("overlap", [0, 1, 3, 8])
def test_a_menu_left_over_the_next_field_isnt_its_options(srv, overlap, monkeypatch):
    """Micron: the availability question's menu stayed open over the next question and was
    drawn afresh when focus moved, so its options were read as the next question's. Also where
    the menu is drawn a little over its own box (a joined border, a rounding, or more: the review
    of 0.3.134's), which never makes it the next question's."""
    monkeypatch.setattr(browser_module, "COMBO_OPEN_WAIT", 900)  # (the production wait: its menu comes 0.4 s after)
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <style>.f { margin-bottom: 8px } label { display: block } input { width: 300px }
             [role=listbox] { position: absolute; background: #fff; border: 1px solid #ccc; margin: 0; padding: 0;
                              width: 300px; list-style: none; z-index: 10 } [role=option] { padding: 6px }</style>
      <form>
        <div class="f"><label for="avail">When would you be available if an offer was accepted?</label>
          <input id="avail" role="combobox" autocomplete="off"></div>
        <div class="f"><label for="friends">Do you have any friends/relatives presently employed by Micron?</label>
          <input id="friends" role="combobox" autocomplete="off"></div>
      </form>
      <script>
        function menu(input, options) {
          const ul = document.createElement('ul');
          ul.setAttribute('role', 'listbox');
          const r = input.getBoundingClientRect();
          ul.style.left = (r.left + scrollX) + 'px';
          ul.style.top = (r.bottom + scrollY - OVERLAP) + 'px';
          for (const t of options) {
            const li = document.createElement('li');
            li.setAttribute('role', 'option');
            li.textContent = t;
            li.onclick = () => { input.value = t; ul.remove(); };
            ul.append(li);
          }
          document.body.append(ul);
          return ul;
        }
        const AVAIL = ['Immediately after offer acceptance', 'Within 1 month after offer acceptance',
                       'Within 2 months after offer acceptance'];
        const OVERLAP = %d;
        let availMenu = null;
        avail.addEventListener('click', () => { if (!availMenu) availMenu = menu(avail, AVAIL); });
        // ignores Escape and blur, and draws itself again when focus moves on
        friends.addEventListener('focus', () => { if (availMenu) { availMenu.remove(); availMenu = menu(avail, AVAIL); } });
        const later = () => setTimeout(() => menu(friends, ['Yes', 'No']), 400);
        friends.addEventListener('click', later);
        friends.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown') later(); });
      </script>""" % overlap))  # noqa: E501
    fields = run(srv.inspect_form(include_dropdown_options=True))["fields"]
    assert by_label(fields, "available")["options"][0] == "Immediately after offer acceptance"
    assert by_label(fields, "friends")["options"] == ["Yes", "No"]


def test_a_lists_word_that_its_empty_is_never_a_choice(srv):
    """HonorHealth's Workday (probe 50, Oct 13): its required Skills prompt, nothing typed yet, listed only "No
    Items.", and the desk asked the person with that as the one choice. A list's word that it's empty is no choice:
    the question is asked with none, for an answer of the person's own."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form><label for="skills">Type to Add Skills *</label>
        <input id="skills" role="combobox" aria-controls="skills-list" aria-expanded="false" required>
        <ul id="skills-list" role="listbox" hidden><li role="option">No Items.</li></ul></form>
      <script>
        const box = document.getElementById('skills'), list = document.getElementById('skills-list');
        box.addEventListener('click', () => { list.hidden = false; box.setAttribute('aria-expanded', 'true'); });
      </script>"""))
    skills = by_label(run(srv.inspect_form(include_dropdown_options=True))["fields"], "skills")
    assert not skills.get("options"), skills


def test_a_pick_only_dropdown_is_asked_about_and_filled(srv):
    """Infineon: a required read-only dropdown ("Preferred location") was neither filled
    nor asked about, so the application stalled with nothing to answer."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form>
        <label for="loc">Preferred location for Engineer / Senior Engineer Product Engineering *</label>
        <input id="loc" role="combobox" readonly required aria-controls="loc-list" aria-expanded="false">
        <ul id="loc-list" role="listbox" hidden>
          <li role="option">Singapore</li><li role="option">Kulim</li><li role="option">Melaka</li>
        </ul>
      </form>
      <script>
        const box = document.getElementById('loc'), list = document.getElementById('loc-list');
        const open = () => { list.hidden = false; box.setAttribute('aria-expanded', 'true'); };
        box.addEventListener('click', open);
        box.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown') open(); });
        list.addEventListener('click', (e) => { box.value = e.target.textContent; list.hidden = true; });
      </script>"""))
    asked = run(srv.autofill())["needs_input"]
    assert [(f["label"], f["options"]) for f in asked] == [
        ("Preferred location for Engineer / Senior Engineer Product Engineering *", ["Singapore", "Kulim", "Melaka"])]
    out = run(srv.fill_form([{"id": asked[0]["id"], "value": "Kulim"}]))
    assert out["ok"], out
    assert run(page.input_value("#loc")) == "Kulim"


def test_reading_a_form_leaves_answered_dropdowns_alone(srv):
    """Micron: reading every dropdown's options opened answered ones too, and the Escape
    that closes the menu cleared the answer, so the same question came back each round."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form>
        <label for="rel">Do you have any friends/relatives presently employed by Micron? *</label>
        <input id="rel" role="combobox" required aria-controls="rel-list" autocomplete="off">
        <ul id="rel-list" role="listbox" hidden><li role="option">Yes</li><li role="option">No</li></ul>
      </form>
      <script>
        const box = document.getElementById('rel'), list = document.getElementById('rel-list');
        box.addEventListener('click', () => { list.hidden = false; });
        box.addEventListener('keydown', (e) => {
          if (e.key === 'ArrowDown') list.hidden = false;
          if (e.key === 'Escape') { box.value = ''; list.hidden = true; }  // like Micron's: Escape clears it
        });
        list.addEventListener('click', (e) => { box.value = e.target.textContent; list.hidden = true; });
      </script>"""))
    asked = run(srv.autofill())["needs_input"]
    assert [f["options"] for f in asked] == [["Yes", "No"]]
    assert run(srv.fill_form([{"id": asked[0]["id"], "value": "No"}]))["ok"]
    assert run(srv.autofill())["needs_input"] == []
    assert run(page.input_value("#rel")) == "No"  # read again without being opened, so still answered


def test_a_short_dropdown_is_picked_without_typing(srv):
    """Eightfold's Yes/No dropdowns need no typing, and on Micron typed keys ended up in
    another question ("ona", the end of "Arizona"). A visible answer is clicked instead."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form>
        <label for="q">Have you applied on any previous occasions for employment with Micron? *</label>
        <input id="q" role="combobox" required aria-controls="q-list" autocomplete="off">
        <ul id="q-list" role="listbox" hidden><li role="option">Yes</li><li role="option">No</li></ul>
      </form>
      <script>
        const box = document.getElementById('q'), list = document.getElementById('q-list');
        box.addEventListener('click', () => { list.hidden = false; });
        box.addEventListener('input', () => { box.dataset.typed = box.value; });
        list.addEventListener('click', (e) => { box.value = e.target.textContent; box.dataset.picked = e.target.textContent; list.hidden = true; });
      </script>"""))  # noqa: E501
    field = run(srv.inspect_form(include_dropdown_options=False))["fields"][0]
    assert run(srv.fill_form([{"id": field["id"], "value": "No"}]))["ok"]
    assert run(page.evaluate("() => [document.getElementById('q').dataset.picked, "
                             "document.getElementById('q').dataset.typed]")) == ["No", None]


def test_an_open_menus_highlighted_option_isnt_the_answer(srv):
    """Pills count as a field's answer, but the selected-looking option in an open menu doesn't."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form>
        <div class="field"><label for="lang">Language of Application *</label>
          <div class="wrap"><input id="lang" role="combobox" required readonly>
            <ul role="listbox"><li role="option" class="selected-option"><span class="item-label">German</span></li>
              <li role="option"><span class="item-label">English</span></li></ul></div></div>
        <div class="field"><label for="loc">Preferred location *</label>
          <div class="pills"><div class="tag-pill"><span class="pill-label">Singapore</span><button type="button">Remove Singapore</button></div></div>
          <div class="wrap"><input id="loc" role="combobox" required readonly></div></div>
      </form>"""))  # noqa: E501
    fields = {f["label"]: f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    assert fields["Language of Application *"]["value"] == ""
    assert fields["Preferred location *"]["value"] == "Singapore"


EIGHTFOLD_COUNTRY_CODE = """
  <form>
    <label for="cc">Country code *</label>
    <div class="wrap"><input id="cc" role="combobox" required aria-controls="cc-list" autocomplete="off"></div>
    <ul id="cc-list" role="listbox" hidden></ul>
    <button type="submit">Submit application</button>
  </form>
  <script>
    const NAMES = ['Afghanistan', 'Albania', 'Algeria', 'Andorra', 'Angola', 'Argentina', 'Armenia', 'Australia',
                   'Austria', 'Bahamas', 'Belgium', 'Brazil', 'Canada', 'France', 'Germany', 'Mexico'];
    const ALL = NAMES.map((n, i) => ({flag: '🏳', code: i + 20, name: n})).concat([
      {flag: '🇺🇸', code: 1, name: 'United States of America'}, {flag: '🇺🇲', code: 1, name: 'United States Minor Outlying Islands'}]);
    const shown = (o) => `${o.flag} (+${o.code}) ${o.name}`;
    const box = document.getElementById('cc'), list = document.getElementById('cc-list');
    let chosen = '';
    function show(q) {  // the search matches the country's name, not the flag and code it shows
      list.innerHTML = '';
      for (const o of ALL.filter((o) => o.name.toLowerCase().includes(q.toLowerCase()))) {
        const li = document.createElement('li');
        li.setAttribute('role', 'option');
        li.textContent = shown(o);
        list.append(li);
      }
      list.hidden = false;
    }
    const close = () => { list.hidden = true; box.value = chosen; };
    box.addEventListener('click', () => { box.value = ''; show(''); });  // the box clears for searching while open
    box.addEventListener('input', () => show(box.value));
    list.addEventListener('click', (e) => { chosen = e.target.textContent; close(); });
    box.addEventListener('blur', () => { if (list.hidden) box.value = chosen; });  // typed text that picked nothing is dropped
    // ignores Escape and focus leaving; closes on a click beside it
    document.addEventListener('mousedown', (e) => { if (!list.contains(e.target) && e.target !== box) close(); });
  </script>"""  # noqa: E501


def test_a_country_code_picker_like_eightfolds(srv):
    """Eightfold's Country code stayed empty on every live run, its menu left open over the
    Submit button: "United States of America (+1)" typed whole matched nothing in a list
    showing "🇺🇸 (+1) United States of America", the miss counted as filled, and the menu
    ignored Escape and focus leaving."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content(EIGHTFOLD_COUNTRY_CODE))
    filled = run(srv.autofill())["filled"]
    assert [f["value"] for f in filled if f["label"].startswith("Country code")] == ["🇺🇸 (+1) United States of America"]
    assert run(page.input_value("#cc")) == "🇺🇸 (+1) United States of America"
    assert run(page.evaluate("() => document.getElementById('cc-list').hidden"))  # not left open over the button


def test_a_pick_list_with_no_match_is_reported(srv):
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content(EIGHTFOLD_COUNTRY_CODE))
    field = run(srv.inspect_form(include_dropdown_options=False))["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": "Atlantis (+999)"}]))
    assert not out["ok"] and "nothing in its list matched 'Atlantis'" in out["results"][0]["error"]


def test_a_gender_list_opening_on_male_takes_the_profiles_decline_once(srv):
    """A list with no empty choice opens on its first ("Male"): it read as answered, and went out whatever the profile
    said. The profile's decline goes in, once: a pick of "Male" afterwards (the person's, in the browser) stays."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <form><label for="gender">Gender</label>
        <select id="gender"><option>Male</option><option>Female</option><option>I don't wish to answer</option></select>
      </form>"""))
    run(srv.autofill())
    assert run(page.input_value("#gender")) == "I don't wish to answer"
    run(page.select_option("#gender", "Male"))
    run(srv.autofill())
    assert run(page.input_value("#gender")) == "Male"
    # a list that didn't take the answer (it went back to its first choice) isn't judged yet: tried again, or asked
    run(page.set_content("""
      <form><label for="gender">Gender</label>
        <select id="gender" onchange="setTimeout(() => { this.selectedIndex = 0; }, 0)">
          <option>Male</option><option>Female</option><option>I don't wish to answer</option></select>
      </form>"""))
    run(srv.autofill())
    assert run(page.input_value("#gender")) == "Male"
    assert not run(page.evaluate("() => document.getElementById('gender').hasAttribute('data-ja-default-judged')"))


def test_a_search_whose_list_says_its_empty_is_asked_about_not_left_typed(srv):
    """A list's word that it's empty ("No results found") is no choice (0.3.136), but it still says the box is one to
    pick from: the words typed are cleared and the question asked, not left in the box as an answer (the review)."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""
      <label for="city">City *</label>
      <input id="city" role="combobox" aria-autocomplete="list" required>
      <ul id="city-list" hidden><li role="option">No results found</li></ul>
      <script>
        const box = document.getElementById('city'), list = document.getElementById('city-list');
        box.addEventListener('input', () => { list.hidden = !box.value; });
      </script>"""))
    field = run(srv.inspect_form(include_dropdown_options=False))["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": "Atlantis"}]))
    assert not out["ok"] and "nothing in its list matched 'Atlantis'" in out["results"][0]["error"], out
    assert run(page.input_value("#city")) == ""


def test_a_picker_is_searched_by_name_not_by_flag_and_code(srv):
    """When the entry only shows up once searched for, the search has to be words the list
    matches: the country's name, not "🇺🇸 (+1) ..." or "... (+1)"."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content(EIGHTFOLD_COUNTRY_CODE.replace(
        "box.addEventListener('click', () => { box.value = ''; show(''); });",
        "box.addEventListener('click', () => { box.value = ''; show(''); [...list.children].slice(8).forEach((li) => "
        "li.remove()); });")))
    field = run(srv.inspect_form(include_dropdown_options=False))["fields"][0]
    for value in ("United States of America (+1)", "🇺🇸 (+1) United States of America"):
        out = run(srv.fill_form([{"id": field["id"], "value": value}]))
        assert out["ok"], out
        assert run(page.input_value("#cc")) == "🇺🇸 (+1) United States of America"


def test_a_long_open_menu_doesnt_hide_the_submit_button(srv):
    """Infineon: an open list of referral sources, drawn as buttons, filled the 60 actions
    read from the page before "Submit application" was reached, so the desk couldn't find
    it. Menu entries aren't page actions, and a submit button always makes the list."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    sources = "".join(f'<button type="button" role="option">Source {i}</button>' for i in range(80))
    clears = "".join(f'<button type="button">Clear field {i}</button>' for i in range(70))
    run(page.set_content(f"""<form>
      <label for="h">How did you hear about us?</label><input id="h" role="combobox" aria-controls="h-list">
      <div id="h-list" role="listbox">{sources}</div>
      {clears}
      <button type="submit">Submit application</button></form>"""))
    actions = run(srv.inspect_form(include_dropdown_options=False))["actions"]
    assert not any(a["text"].startswith("Source") for a in actions)
    assert [a["text"] for a in run(srv.browser.find_submit())] == ["Submit application"]


def test_the_browser_comes_back_after_its_window_is_closed(srv):
    """The person closes the automation browser's window: the next job opens a fresh one,
    instead of every job failing until the desk is restarted."""
    async def go():
        await srv.browser.page()
        await srv.browser._ctx.close()  # the window is closed
        tab = await srv.browser.new_tab()
        await tab.goto(fixture_url("site/step1.html"))
        return (await srv.inspect_form())["fields"]

    fields = run(go())
    assert any(f["label"].startswith("First Name") for f in fields)


def test_workdays_disability_form_is_signed_and_answered(srv, job_apply_home):
    """Workday's "Self Identify" step: Name, today's Date in its Month / Day / Year boxes, and
    the profile's answer among checkboxes whose label doesn't say what they ask."""
    import datetime

    import yaml

    data = yaml.safe_load((job_apply_home / "profile.yaml").read_text(encoding="utf-8"))
    data["eeo"]["disability"] = "Decline to self-identify"
    (job_apply_home / "profile.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    run(srv.open_application(url=fixture_url("workday_self_identify.html")))
    result = run(srv.autofill())
    assert not result["failed"], result["failed"]
    assert [f["label"] for f in result["needs_input"]] == ["Employee ID"]  # optional, and not the applicant's
    after = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    today = datetime.date.today()
    assert {f.get("sublabel"): f["value"] for f in after if f["label"].startswith("Date")} == \
        {"Month": f"{today.month:02d}", "Day": f"{today.day:02d}", "Year": str(today.year)}
    assert by_label(after, "Name")["value"] == "Sam Rivera"
    assert by_label(after, "check one of the boxes")["value"] == ["I do not want to answer"]


def test_groups_with_the_same_label_are_each_filled(srv):
    """Two education blocks each ask "Did you graduate?": a group's id is on its choices,
    so it's found by that, not by its label (which two groups share)."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("""<form>
      <h3>Education 1</h3><fieldset><legend>Did you graduate?</legend>
        <label><input type="radio" name="g1">Yes</label><label><input type="radio" name="g1">No</label></fieldset>
      <h3>Education 2</h3><fieldset><legend>Did you graduate?</legend>
        <label><input type="radio" name="g2">Yes</label><label><input type="radio" name="g2">No</label></fieldset>
      <fieldset><legend>Which shifts?</legend>
        <label><input type="checkbox" name="s">Days</label><label><input type="checkbox" name="s">Nights</label></fieldset>
      </form>"""))  # noqa: E501
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    first, second = [f for f in fields if f["label"] == "Did you graduate?"]
    shifts = by_label(fields, "Which shifts")
    out = run(srv.fill_form([{"id": first["id"], "value": "Yes"}, {"id": second["id"], "value": "No"},
                             {"id": shifts["id"], "value": ["Nights"]}]))
    assert out["ok"], out
    after = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert [f["value"] for f in after if f["label"] == "Did you graduate?"] == ["Yes", "No"]
    assert by_label(after, "Which shifts")["value"] == ["Nights"]
    # a group that lost a choice since it was read is still found by the others
    first = [f for f in after if f["label"] == "Did you graduate?"][0]
    run(page.evaluate("() => document.querySelector('input[name=g1]').parentElement.remove()"))
    out = run(srv.fill_form([{"id": first["id"], "value": "No"}]))
    assert out["ok"], out


_ICIMS_PROFILE = """<html><head><title>Candidate Profile</title></head><body>
<form method="post" action="/jobs/1/candidate?in_iframe=1" enctype="multipart/form-data">
<h2>Resume</h2>
<input type="hidden" id="PortalProfileFields.Resume_FileName" name="PortalProfileFields.Resume_FileName"
  value="%(kept)s">
<div id="PortalProfileFields.Resume_CurrentFile" class="iCIMS_NoDisplay" style="display:none"><span>%(kept)s</span>
  </div>
<label tabindex="-1" id="label_PortalProfileFields.Resume_File" for="PortalProfileFields.Resume_File">Please upload
  your resume (Max size: 5 MB)</label>
<div class="iCIMS_FileFieldButton"><label for="PortalProfileFields.Resume_File"
  id="label_for_PortalProfileFields.Resume_File" aria-hidden="true" class="iCIMS_508_Label">My Computer (Opens new
  window)</label><input type="file" id="PortalProfileFields.Resume_File" name="PortalProfileFields.Resume_File"
  aria-labelledby="label_for_PortalProfileFields.Resume_File label_PortalProfileFields.Resume_File"
  onchange="this.form.action=this.form.action+'&amp;uploadResume=1';this.form.submit();"></div>
<h2>Enter your information</h2>
<label for="fn">First Name</label><input id="fn" name="fn">
<label for="ln">Last Name</label><input id="ln" name="ln">
<label for="em">Email</label><input id="em" name="em">
<h3>Addresses (1)</h3>
<label for="a1">Address</label><input id="a1" name="a1">
<label for="ci">City</label><input id="ci" name="ci">
<label for="zp">Zip/Postal Code</label><input id="zp" name="zp">
<button type="button">Submit Profile</button>
</form></body></html>"""


@pytest.mark.parametrize("delay", [0.05, 0.8])
def test_an_upload_that_loads_its_frame_again_goes_first_and_the_rest_go_into_the_new_page(srv, delay):
    """Valley Health's iCIMS (the nightly's run 144): the resume box sends its frame's form as the file is given, and
    the frame comes back with the resume read (its name kept in a hidden box, shown nowhere). The boxes filled
    meanwhile were lost with the page, one being typed into as it went was waited on for 15 s, and the resume read as
    never given went up again, the page with it, until the run gave up after 300 s. The upload goes first, the page is
    waited for, the rest goes into it as it is, and a resume it keeps isn't sent again. `delay`: how long the site
    takes to read it (the page back as the next box is typed into; or after all the boxes were)."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    posts = []

    class Icims(BaseHTTPRequestHandler):
        def send(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if "in_iframe=1" in self.path:
                self.send((_ICIMS_PROFILE % {"kept": ""}).encode())
            else:
                self.send(b"<html><body><span id='icims_iframe_span'><iframe id='icims_content_iframe' "
                          b"src='/jobs/1/candidate?in_iframe=1' style='width:100%;height:900px'></iframe></span>"
                          b"</body></html>")

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            posts.append(self.path)
            time.sleep(delay)  # (the resume read)
            self.send((_ICIMS_PROFILE % {"kept": "resume.pdf"}).encode())

        def log_message(self, *args):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Icims)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{site.server_address[1]}/jobs/1/candidate"
        job = srv.add_job(url=url, title="Medical Assistant", company="Example Health")["job"]
        run(srv.open_application(job_id=job["id"]))
        start = time.monotonic()
        result = run(srv.autofill())
        assert time.monotonic() - start < 10, result  # (never a box waited on for 15 s)
        assert not result["failed"], result["failed"]
        assert len(posts) == 1 and "uploadResume=1" in posts[0], posts
        run(framed(run(srv.browser.page()), "uploadResume=1"))  # (the page back from reading the resume)
        after = {f["label"]: f.get("value") for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
        assert after == {"Please upload your resume (Max size: 5 MB)": "resume.pdf", "First Name": "Sam",
                         "Last Name": "Rivera", "Email": "sam.rivera@example.com", "Address": "100 W Main St",
                         "City": "Chandler", "Zip/Postal Code": "85225"}, after
        again = run(srv.autofill())  # (the resume it keeps isn't sent again)
        assert len(posts) == 1, (posts, again)
    finally:
        site.shutdown()


_TWO_UPLOADS = """<html><body>
<form method="post" action="/c?in_iframe=1" enctype="multipart/form-data">
<h2>Documents</h2>
<input type="hidden" id="R_FileName" value="%(r)s">
<label for="R_File">Resume</label>
<input type="file" id="R_File" name="R_File" onchange="this.form.submit();">
<input type="hidden" id="C_FileName" value="%(c)s">
<label for="C_File">Cover Letter</label>
<input type="file" id="C_File" name="C_File" onchange="this.form.submit();">
<h2>Home Address</h2>
<label for="c1">City</label><input id="c1" name="c1">
<h2>Mailing Address</h2>
<label for="c2">City</label><input id="c2" name="c2">
<label for="fn">First Name</label><input id="fn" name="fn">
</form></body></html>"""


def _framed_site(answer):
    """A careers page whose form is in a frame (iCIMS's), served at the address given back; `answer(state, body)` makes
    the form's answer to a post as (status, html), each upload's file name kept in `state`."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    state = {"r": "", "c": "", "posts": 0}

    class Site(BaseHTTPRequestHandler):
        def send(self, status: int, body: bytes) -> None:
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if "in_iframe=1" in self.path:
                self.send(200, (_TWO_UPLOADS % state).encode())
            else:
                self.send(200, b"<html><body><iframe src='/c?in_iframe=1' style='width:100%;height:900px'></iframe>"
                               b"</body></html>")

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state["posts"] += 1
            for key in ("r", "c"):
                if f'filename="{key}.pdf"'.encode() in body:
                    state[key] = f"{key}.pdf"
            status, html = answer(state, body)
            self.send(status, html.encode())

        def log_message(self, *args):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    return site, f"http://127.0.0.1:{site.server_address[1]}/c", state


def test_two_uploads_that_each_load_the_frame_again_find_every_box_again(srv, tmp_path):
    """The review of the iCIMS fix: a second upload in the same fill that loads the frame again found the boxes still to
    fill by the ids the first one had found them under, so none was found again, and two boxes with one label (a home
    and a mailing City) were then "drawn again and can't be told apart". Each is found again as the same question in
    the same place however many times the page comes back; the uploads go first, the rest after, as given."""
    import time

    def answer(state, body):
        time.sleep(0.2)
        return 200, _TWO_UPLOADS % state
    site, url, state = _framed_site(answer)
    resume, cover = tmp_path / "r.pdf", tmp_path / "c.pdf"
    resume.write_bytes(b"%PDF-1.4 r")
    cover.write_bytes(b"%PDF-1.4 c")
    try:
        run(srv.browser.goto(url))
        fields = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
        city1, city2 = [f["id"] for f in fields if f["label"] == "City"]
        ids = {f["label"]: f["id"] for f in fields}
        given = [{"id": city1, "value": "Mesa"}, {"id": ids["Resume"], "value": str(resume)},
                 {"id": city2, "value": "Tempe"}, {"id": ids["Cover Letter"], "value": str(cover)},
                 {"id": ids["First Name"], "value": "Sam"}]
        done = run(srv.browser.fill(given))
        assert [r["id"] for r in done] == [g["id"] for g in given]  # (the results in the order given)
        assert all(r["ok"] for r in done), done
        assert state["posts"] == 2
        form = run(srv.browser.inspect(include_dropdown_options=False))
        after = [(f["label"], f.get("value")) for f in form["fields"]]
        assert after == [("Resume", "r.pdf"), ("Cover Letter", "c.pdf"), ("City", "Mesa"), ("City", "Tempe"),
                         ("First Name", "Sam")], after
    finally:
        site.shutdown()


def test_an_upload_answered_without_a_new_page_isnt_waited_on(srv, tmp_path):
    """The review: an upload whose form's answer brings no new page (204 No Content) leaves the old page there, and the
    desk mustn't wait out UPLOAD_RELOAD_WAIT (30 s) for one: Chromium ends that load as failed, and the desk goes on."""
    import time

    site, url, state = _framed_site(lambda state, body: (204, ""))
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"%PDF-1.4 r")
    try:
        run(srv.browser.goto(url))
        ids = {f["label"]: f["id"] for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]}
        start = time.monotonic()
        done = run(srv.browser.fill([{"id": ids["Resume"], "value": str(resume)},
                                     {"id": ids["First Name"], "value": "Sam"}]))
        assert time.monotonic() - start < 10, done
        assert all(r["ok"] for r in done) and state["posts"] == 1, done
    finally:
        site.shutdown()


def test_a_file_box_that_sends_nothing_is_filled_in_the_order_given(srv, tmp_path):
    """The review: every file box first broke one that waits on an earlier answer (a choice that shows the upload, an
    attachment's type picked first). Only a box that sends its form as the file is given goes first; any other file
    box takes its turn as given."""
    page = tmp_path / "attach.html"
    page.write_text("""<!doctype html><html><body><script>window.order = [];</script><form>
<label for="t">Attachment type</label><select id="t" onchange="window.order.push('type')">
<option value="">Select</option><option>Resume</option><option>Cover letter</option></select>
<label for="f">Attachment</label><input type="file" id="f" onchange="window.order.push('file')">
<label for="n">First Name</label><input id="n" onchange="window.order.push('name')">
</form></body></html>""", encoding="utf-8")
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"%PDF-1.4 r")
    run(srv.browser.goto(page.resolve().as_uri()))
    ids = {f["label"]: f["id"] for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]}
    done = run(srv.browser.fill([{"id": ids["Attachment type"], "value": "Resume"},
                                 {"id": ids["Attachment"], "value": str(resume)},
                                 {"id": ids["First Name"], "value": "Sam"}]))
    assert all(r["ok"] for r in done), done
    assert run(run(srv.browser.page()).evaluate("() => window.order")) == ["type", "file", "name"]


def test_a_boards_frame_is_read_once_its_page_is_in(srv):
    """iCIMS portals draw their openings in a frame, then go on loading trackers for seconds
    (Allegis Group's: a survey and an ad pixel). Each page of results waited for the network to
    go quiet, up to 8 seconds, holding the browser meanwhile; it's read once the frame is in."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Board(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/poll"):  # a tracker that never lets the network go quiet
                time.sleep(0.5)
                body = b"{}"
            elif self.path.startswith("/inner"):
                body = b"<html><body><a href='/jobs/1/recruiter/job'><h3>Recruiter</h3></a></body></html>"
            else:
                body = (b"<html><body><script>setInterval(() => fetch('/poll?' + Math.random()), 200);"
                        b"setTimeout(() => { const f = document.createElement('iframe'); f.id = 'icims_content_iframe';"
                        b"f.src = '/inner'; document.body.append(f); }, 300);</script></body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    site = ThreadingHTTPServer(("127.0.0.1", 0), Board)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{site.server_address[1]}/jobs/search?ss=1"
        run(srv.browser.page())  # the browser is up: only reading the board is timed
        start = time.monotonic()
        pages = run(srv.browser.frames_html(url, inner="#icims_content_iframe"))
        # not the whole SETTLE_WAIT the polling page would hold it for (5 s was too close on Windows CI, Oct 13)
        assert time.monotonic() - start < browser_module.SETTLE_WAIT - 1
        assert any("Recruiter" in p for p in pages)
    finally:
        site.shutdown()


async def framed(page, part, timeout=15):
    """Wait for the page's frame whose address has `part` in it to have loaded."""
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        frame = next((f for f in page.frames if part in f.url), None)
        if frame is not None:
            await frame.wait_for_load_state("load")
            return frame
        await page.wait_for_timeout(100)
    raise AssertionError(f"no frame at {part} in {timeout} s: {[f.url for f in page.frames]}")


def test_a_captcha_on_show_is_said_but_its_frame_isnt_read(srv):
    """A CAPTCHA's own frame isn't read as part of the form (iCIMS's hidden hCaptcha has
    "Verify" and "Refresh Challenge."), but one on show is said, for the user to solve."""
    async def go():
        await srv.browser.page()
        await srv.browser._ctx.route("https://www.google.com/recaptcha/**", lambda route: route.fulfill(
            status=200, content_type="text/html",
            body="<html><body><label><input type=checkbox id=anchor> I'm not a robot</label>"
                 "<button>Verify</button></body></html>"))
        await srv.browser.goto(fixture_url("generic_form.html"))
        page = await srv.browser.page()
        await page.evaluate("""() => {
            const f = document.createElement('iframe');
            f.src = 'https://www.google.com/recaptcha/api2/anchor?k=x';
            f.style.cssText = 'width:304px;height:78px';
            document.body.append(f);
        }""")
        await framed(page, "anchor?k=x")
        shown = await srv.inspect_form(include_dropdown_options=False)
        await page.evaluate("() => { document.querySelector('iframe').style.visibility = 'hidden'; }")
        hidden = await srv.inspect_form(include_dropdown_options=False)
        await page.evaluate("""() => {  // an invisible reCAPTCHA's badge, on show but asking nothing
            const f = document.querySelector('iframe');
            f.src = 'https://www.google.com/recaptcha/api2/anchor?k=x&size=invisible';
            f.style.cssText = 'width:256px;height:60px';
        }""")
        # (half a second wasn't always enough on Windows CI: the old frame was read)
        await framed(page, "size=invisible")
        badge = await srv.inspect_form(include_dropdown_options=False)
        return shown, hidden, badge

    shown, hidden, badge = run(go())
    assert "captcha" not in badge
    assert "CAPTCHA" in shown.get("captcha", "")
    assert "Verify" not in [a["text"] for a in shown["actions"]]
    assert not any("robot" in (f.get("label") or "") for f in shown["fields"])
    assert "captcha" not in hidden


def test_a_video_players_frame_isnt_read_as_part_of_the_page(srv):
    """Oracle's job pages (live, issue #112, note 33) embed a YouTube player whose private video says
    "This video is private ... Sign in." in an error box: its words and its "Sign in" link are the
    player's, not the page's. Players are known by their hosts; an employer's own frame is read."""
    for url in ("https://www.youtube.com/embed/abc123", "https://youtube-nocookie.com/embed/abc123?rel=0",
                "https://player.vimeo.com/video/1", "https://fast.wistia.net/embed/iframe/x", "https://youtu.be/x",
                "https://www.dailymotion.com/embed/video/x", "https://www.loom.com/embed/x", "HTTPS://YOUTUBE.COM"):
        assert browser_module._MEDIA_FRAME.match(url), url
    for url in ("https://careers-x.icims.com/jobs/1/login?in_iframe=1", "https://boards.greenhouse.io/embed/job_app",
                "https://notyoutube.com/embed/x", "https://youtube.com.example.com/x", "about:blank", ""):
        assert not browser_module._MEDIA_FRAME.match(url), url

    video = (Path(__file__).parent / "fixtures" / "site" / "video-frame.html").read_text(encoding="utf-8")

    async def go():
        await srv.browser.page()
        await srv.browser._ctx.route("https://www.youtube.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html", body=video))
        await srv.browser.goto(fixture_url("generic_form.html"))
        page = await srv.browser.page()
        await page.evaluate("""() => {
            const f = document.createElement('iframe');
            f.src = 'https://www.youtube.com/embed/abc123';
            f.style.cssText = 'width:400px;height:200px';
            document.body.append(f);
        }""")
        await framed(page, "embed/abc123")
        return await srv.inspect_form(include_dropdown_options=False), await srv.browser.visible_text()

    form, text = run(go())
    assert form["fields"] and "Sign in" not in [a["text"] for a in form["actions"]], form["actions"]
    assert not form["errors"] and "private" not in text, (form["errors"], text)


def test_answers_a_page_loses_in_a_quick_run_of_fills_are_put_in_again(srv):
    """Insight Enterprises' Eightfold form (live, Oct 2026) lost some of a quick run of fills from
    its own record and said "Email cannot be left blank" beside the address shown. The boxes it
    marks invalid while they still show the answer are filled again, one at a time."""
    job = srv.add_job(url=fixture_url("lossy_form.html"), title="HRBP", company="Example Fab")["job"]
    run(srv.open_application(job_id=job["id"]))
    run(srv.inspect_form())
    result = run(srv.autofill())
    assert {f["label"] for f in result["filled"]} >= {"First Name", "Last Name", "Email", "City", "Postal Code"}

    async def record():
        page = await srv.browser.page()
        await page.wait_for_timeout(300)
        return await page.evaluate("() => window.record")

    profile_answers = {"First Name": "Sam", "Last Name": "Rivera", "Email": "sam.rivera@example.com",
                       "City": "Chandler", "Postal Code": "85225"}
    assert run(record()) == profile_answers
    assert not [e for e in run(srv.inspect_form())["errors"] if "blank" in e]

    # a later fill (the person's answer) that loses the earlier ones: those are put in again too
    middle = by_label(run(srv.inspect_form())["fields"], "middle name")
    run(srv.fill_form([{"id": middle["id"], "value": "J"}]))
    assert run(record()) == {**profile_answers, "Middle Name": "J"}
    assert not [e for e in run(srv.inspect_form())["errors"] if "blank" in e]

    async def cleared():
        return await (await srv.browser.page()).evaluate("() => window.cleared")

    # a phone number the site never takes is typed again a few times, not on every fill; a note
    # the desk didn't write is never touched
    times = run(cleared())
    assert 1 <= times.get("Phone", 0) <= browser_module.LOST_FILL_TRIES and "Notes" not in times, times
    run(srv.fill_form([{"id": middle["id"], "value": "K"}]))
    assert run(cleared())["Phone"] == times["Phone"]


def test_nothing_is_filled_behind_a_dialog_open_over_the_page(srv):
    """Eightfold's notice about its AI screening sat open over the form while the boxes behind it
    were filled: its Country of Residence timed out and came back as a question (live, Oct 2026).
    Nothing is filled behind an open dialog; once it's answered, everything is, and the resume the
    page already holds isn't sent again."""
    run(srv.open_application(url=fixture_url("site/ai-notice-form.html") + "?notice=1"))
    page = run(srv.browser.page())
    out = run(srv.autofill())
    assert not out["filled"] and {f["label"] for f in out["failed"]} >= {"First name", "Country of Residence"}, out
    assert all(f["error"].startswith("DialogOpen: “Notice Related to Example Corp's Use of the Eightfold AI")
               for f in out["failed"]), out["failed"]
    assert run(page.input_value("#first")) == "" and run(page.input_value("#input-13")) == ""
    run(page.click("#cancelUploadResume"))  # the person answers it
    out = run(srv.autofill())
    assert not out["failed"], out["failed"]
    filled = {f["label"]: f["value"] for f in out["filled"]}
    assert filled["First name"] == "Sam" and filled["Country of Residence"] == "United States", filled
    assert run(page.evaluate("() => window.uploads")) == 0


def test_a_long_requirement_row_is_its_questions_label_not_its_number(srv):
    """Phoenix Children's qualifications (live, Oct 2026) are a table of rows "5. | <the
    requirement> | Yes / No". A requirement too long to read as a label left its question
    called "5.", which tells the person nothing."""
    run(srv.open_application(url=fixture_url("site/qualification-table.html")))
    labels = [f["label"] for f in run(srv.browser.inspect(False))["fields"] if f["kind"] != "file"]
    assert labels[0] == "Three (3+) or more years of experience in accounting. Required"
    assert labels[1].startswith("Experience in system integrated Enterprise Resource Planning (ERP)")
    assert labels[1].endswith("…") and len(labels[1]) <= 300
    assert labels[2] == "I Agree"


def test_a_sign_in_window_that_closes_itself_hands_back_to_the_tab_that_opened_it(srv):
    """A job's tab opens a sign-in window, which the desk follows, and the window closes itself
    once the person is in. With the desk's one tab per job, the tools go back to the tab that
    opened it: the tab's close forgot its opener before that was looked up, so the job failed
    with "The tab this application was in has been closed"."""
    async def go():
        tab = await srv.browser.new_tab()
        await tab.goto(fixture_url("site/step1.html"))
        srv.browser.strict_tabs = True
        try:
            async with tab.expect_popup() as opened:
                await tab.evaluate("u => { window.open(u) }", fixture_url("site/signin.html"))
            popup = await opened.value
            assert srv.browser.use_tab(popup)  # (followed, as a click of the desk's would be)
            async with popup.expect_event("close"):  # (listened for first: the close can beat a wait begun after it)
                await popup.evaluate("() => { setTimeout(() => window.close(), 50) }")
            return tab, await srv.browser.page()
        finally:
            srv.browser.strict_tabs = False

    tab, now = run(go())
    assert now is tab


def test_a_jobs_own_tab_closed_is_still_said_closed(srv):
    """The tab a job was opened in, closed (not a window it opened): nothing to go back to."""
    async def go():
        tab = await srv.browser.new_tab()
        await tab.goto(fixture_url("site/step1.html"))
        srv.browser.strict_tabs = True
        try:
            await tab.close()
            with pytest.raises(browser_module.TabClosed):
                await srv.browser.page()
        finally:
            srv.browser.strict_tabs = False

    run(go())


def test_a_box_being_drawn_again_isnt_waited_on_before_typing(srv):
    """A date part Workday is drawing again (after a menu pick) matches nothing for a moment: the
    check for an overlay waited Playwright's default 30 s per part before falling back to focus.
    It asks for 2 s at most, as the click it stands in for would."""
    import time

    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/step1.html"))
        began = time.monotonic()
        covered = await browser_module._covered(page.locator("#not-drawn-yet"))
        return covered, time.monotonic() - began

    covered, took = run(go())
    assert covered and took < 5, took


def test_a_box_that_isnt_there_to_type_in_is_given_up_on_in_seconds(srv):
    """After the 2 s overlay check, the box was focused with Playwright's default 30 s wait: a box
    being drawn again still cost 30 s, only later. Its focus waits FOCUS_TIMEOUT at most."""
    import time

    from playwright.async_api import TimeoutError as PlaywrightTimeout

    async def go():
        page = await srv.browser.page()
        await page.goto(fixture_url("site/step1.html"))
        began = time.monotonic()
        with pytest.raises(PlaywrightTimeout):
            await srv.browser._activate(page.locator("#not-drawn-yet"))
        return time.monotonic() - began

    took = run(go())
    assert took < 2 + browser_module.FOCUS_TIMEOUT / 1000 + 3, took


def test_a_resume_box_whose_group_says_it_is_required_is_required(srv):
    """EMD Electronics' own application (live run 19, Oct 11): its resume box isn't marked required, but the group
    around it says "Your resume/CV is required"; the desk pressed Next twice and said only "The page didn't move
    on". The box counts as required (so a missing resume is said as such); the attachments box beside it doesn't."""
    run(srv.open_application(url=fixture_url("site/resume-required-header.html")))
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert by_label(fields, "Upload Resume/CV")["required"]
    assert not by_label(fields, "Upload Additional Attachments")["required"]
    assert not by_label(fields, "Second resume (optional)")["required"]  # (nor one that says it's optional)


def test_a_lists_groups_are_remembered_per_tenant_on_a_shared_workday_host():
    """The review of 0.3.189: on Workday's shared myworkdaysite.com, every tenant's lists were remembered under one key
    (its language part and "recruiting"), so another tenant's group could be opened for an answer."""
    from job_apply.browser import _groups_key

    field = {"label": "How Did You Hear About Us?*"}
    one = _groups_key("https://wd1.myworkdaysite.com/en-US/recruiting/acme/External/job/X_R1/apply", field)
    two = _groups_key("https://wd1.myworkdaysite.com/en-US/recruiting/other/External/job/Y_R2/apply", field)
    assert one != two and one is not None and one[0] == "wd1.myworkdaysite.com/acme/External"
    assert _groups_key("https://acme.wd1.myworkdayjobs.com/en-US/External/job/X_R1/apply", {"label": ""}) is None


def _earliest_start(when: str) -> None:
    import yaml

    path = config.profile_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.safe_dump({**data, "preferences": {**data["preferences"], "earliest_start": when}}),
                    encoding="utf-8")


def _shown(day) -> str:  # (as the fixture's calendar writes a day it was given: "Oct 31, 2026")
    return f"{day:%b} {day.day}, {day.year}"


def test_a_date_pickers_calendar_is_never_left_open_and_the_start_date_is_the_profiles(srv):
    """Eightfold's one-page application (issue #112, note 41): its Preferred Start Date opens a calendar as a modal
    dialog that keeps the focus and swallows every click elsewhere. Opened to read its choices, it was left open, and
    Country of Residence took nothing typed and timed out; the start date itself was skipped, the profile's "2 weeks
    after offer" being no date. The calendar is never left open over the next box, and the start date is the day the
    profile's notice makes, picked in it."""
    from datetime import date, timedelta

    _earliest_start("2 weeks after offer")
    run(srv.open_application(url=fixture_url("site/eightfold-start-date.html")))
    page = run(srv.browser.page())
    out = run(srv.autofill())
    assert not out["failed"], out["failed"]
    day = date.today() + timedelta(days=14)
    filled = {f["label"]: f["value"] for f in out["filled"]}
    assert filled["Country of Residence"] == "United States", filled
    assert (filled["Preferred Start Date"] == day.strftime("%m/%d/%Y")
            and filled["How did you hear about us?"] == "LinkedIn")
    assert run(page.input_value("#start")) == _shown(day)
    assert run(page.input_value("#country")) == "United States" and run(page.input_value("#heard")) == "LinkedIn"
    assert run(page.evaluate("() => document.getElementById('picker').hidden"))


def test_a_picker_open_over_the_form_is_closed_before_the_next_box_is_filled(srv):
    """The same calendar (issue #112, note 41), opened by a box that didn't take its answer (the profile's words, as
    before), open already, or left open by a day picked in it: closed with Escape before the next box, which then
    takes its answer, the exact country picked from its list. Reading the form's lists never opens it, nor leaves it
    open; and a day months away is reached by moving the calendar on."""
    from datetime import date, timedelta

    run(srv.open_application(url=fixture_url("site/eightfold-start-date.html") + "?stays=1"))
    page = run(srv.browser.page())
    fields = {f["label"]: f for f in run(srv.inspect_form())["fields"]}
    assert run(page.evaluate("() => document.getElementById('picker').hidden && window.pickerOpened === 0"))
    start, country, heard = (fields[k] for k in ("Preferred Start Date", "Country of Residence",
                                                 "How did you hear about us?"))
    assert start["kind"] == "combobox" and start.get("date") and not country.get("date")
    out = run(srv.fill_form([{"id": start["id"], "value": "2 weeks after offer"},
                             {"id": country["id"], "value": "United States"}]))
    results = {r["id"]: r for r in out["results"]}
    assert not results[start["id"]]["ok"] and results[country["id"]]["ok"], out["results"]
    assert run(page.evaluate("() => window.pickerOpened")) == 1 and run(page.input_value("#start")) == ""
    assert run(page.input_value("#country")) == "United States"
    assert run(page.evaluate("() => document.getElementById('picker').hidden"))
    run(page.click("#start"))  # open already (the focus in it)
    out = run(srv.fill_form([{"id": heard["id"], "value": "LinkedIn"}]))
    assert out["ok"] and run(page.input_value("#heard")) == "LinkedIn", out
    later = date.today() + timedelta(days=75)
    out = run(srv.fill_form([{"id": start["id"], "value": later.strftime("%m/%d/%Y")},
                             {"id": fields["Language of Application"]["id"], "value": "English"}]))
    assert out["ok"] and run(page.input_value("#start")) == _shown(later), out
    assert run(page.input_value("#language")) == "English"
    assert run(page.evaluate("() => document.getElementById('picker').hidden"))


def test_a_picker_that_takes_escape_on_its_box_alone_is_closed_there(srv):
    """rc-picker's calendar (Eightfold's is one) answers Escape on its own box, not inside it: a calendar left open
    over the form is closed there before the next box is filled."""
    run(srv.open_application(url=fixture_url("site/eightfold-start-date.html") + "?escape=box"))
    page = run(srv.browser.page())
    fields = {f["label"]: f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
    run(page.click("#start"))
    out = run(srv.fill_form([{"id": fields["Country of Residence"]["id"], "value": "United States"}]))
    assert out["ok"] and run(page.input_value("#country")) == "United States", out
    assert run(page.evaluate("() => document.getElementById('picker').hidden"))


_ESCAPES = "<script>window.escapes = 0; document.addEventListener('keydown', (e) => { if (e.key === 'Escape') " \
           "window.escapes += 1; }, true);</script>"


def test_a_notice_or_a_calendar_no_box_opened_is_never_closed_as_a_picker(srv):
    """The review of the fix for note 41: any dialog holding a list or a grid, shown or not, counted as a picker and
    was closed with an Escape: a notice about AI screening with a hidden list of languages went with nothing agreed
    and nothing said. Only a calendar's days or a list's choices on show, in a dialog a box outside it opened, is a
    picker; and none is closed while a notice is open over the page (that's answered, or the person's)."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    form = "<form><label for=first>First name</label><input id=first></form>"
    notice = ("<div role='dialog' aria-modal='true' id='notice' aria-labelledby='nh' style='position:fixed;top:5%;"
              "left:20%;width:60%;height:30%;background:#fff'><h2 id='nh'>Notice about AI screening</h2>"
              "<p>We use AI to review applications.</p>{list}<button id='ok'>I Accept</button></div>")
    calendar = ("<div role='dialog' id='cal' style='position:fixed;top:60%;left:20%;width:60%;height:30%;"
                "background:#fff'><table role='grid'><tr><td role='gridcell' title='2026-11-02'>2</td>"
                "<td role='gridcell' title='2026-11-03'>3</td></tr></table></div>")
    opener = "<input id='when' aria-haspopup='dialog' aria-expanded='true' aria-label='Select date'>"
    for page_html in (
            form + notice.format(list="<ul role='listbox' hidden><li role='option'>English</li></ul>"),  # (a notice)
            form + calendar,  # (a calendar no box opened: a page's own)
            form + opener + calendar + notice.format(list="")):  # (a picker, under a notice)
        run(page.set_content(page_html + _ESCAPES))
        field = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]
                     if f["label"] == "First name")
        run(srv.fill_form([{"id": field["id"], "value": "Sam"}]))
        assert run(page.evaluate("() => window.escapes")) == 0, page_html


def test_a_list_in_a_notice_or_a_cookie_center_is_no_menu_to_close(srv):
    """The re-review's: a shown list counted as an open menu wherever it was, so a notice's list of languages, or a
    cookie center's list of vendors beside its switches, got an Escape between boxes (the Escape that closes a menu);
    and a combobox being filled (aria-haspopup="listbox") tied any dialog with a list to itself, as a picker. A list in
    a dialog is a menu only where a box names it; a picker opens as a dialog or a grid."""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    notice = ("<form><label for=a>First Name</label><input id=a><label id=cl for=c>Country</label>"
              "<input id=c role=combobox aria-haspopup=listbox aria-expanded=false aria-controls=clist "
              "autocomplete=off><ul id=clist role=listbox hidden><li role=option>Canada</li>"
              "<li role=option>United States</li></ul></form><div role=dialog aria-modal=true aria-labelledby=h "
              "style='position:fixed;top:10px;right:10px;width:300px;height:250px;background:#fff'>"
              "<h2 id=h>Notice about AI screening</h2><p>Read it in:</p><ul role=listbox><li role=option>English</li>"
              "<li role=option>Español</li></ul><button>I Accept</button></div>"
              "<script>const c = document.getElementById('c'), l = document.getElementById('clist');"
              "c.addEventListener('click', () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); });"
              "l.addEventListener('click', (e) => { c.value = e.target.textContent; l.hidden = true; "
              "c.setAttribute('aria-expanded', 'false'); });</script>")
    cookies = ("<form><label for=a>First Name</label><input id=a></form><button aria-haspopup=dialog "
               "aria-expanded=true aria-controls=onetrust-pc-sdk>Cookie Settings</button>"
               "<div id=onetrust-pc-sdk role=dialog aria-modal=true aria-label='Privacy Preference Center' "
               "style='position:fixed;top:10px;right:10px;width:320px;height:320px;background:#fff'>"
               "<div role=switch aria-checked=false tabindex=0>Performance cookies</div><ul role=listbox "
               "aria-label=Vendors><li role=option>Vendor A</li></ul><button>Confirm my choices</button></div>")
    for html, fills in ((notice, {"First Name": "Sam", "Country": "United States"}), (cookies, {"First Name": "Sam"})):
        run(page.set_content(html + _ESCAPES))
        fields = {f["label"]: f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]}
        for label, value in fills.items():
            out = run(srv.fill_form([{"id": fields[label]["id"], "value": value}]))
            assert out["ok"] and run(page.evaluate("() => window.escapes")) == 0, (label, out)
    assert run(page.input_value("#a")) == "Sam"


def test_a_calendar_that_wont_move_on_says_so_and_a_forms_next_is_never_pressed(srv):
    """The review's: a calendar whose Next month is disabled at its last month was pressed anyway, and waited out a
    click's timeout; and one whose arrows don't say they move a month had its form's own "Next" pressed instead. Each
    says the day isn't offered, and nothing else is pressed."""
    from datetime import date, timedelta

    later = (date.today() + timedelta(days=75)).strftime("%m/%d/%Y")
    for query in ("?last=1", "?plain=1"):
        run(srv.open_application(url=fixture_url("site/eightfold-start-date.html") + query))
        page = run(srv.browser.page())
        start = next(f for f in run(srv.inspect_form(include_dropdown_options=False))["fields"]
                     if f["label"] == "Preferred Start Date")
        out = run(srv.fill_form([{"id": start["id"], "value": later}]))
        assert "its calendar didn't offer" in out["results"][0]["error"], (query, out["results"])
        assert run(page.evaluate("() => window.wizardNext")) == 0, query
        assert run(page.evaluate("() => document.getElementById('picker').hidden")), query


def test_a_date_pickers_box_is_read_as_one_that_takes_a_date(srv):
    """Infineon's Eightfold page (captured live): its Preferred Start Date is a combobox hinted "Select date", whose
    calendar opens as a dialog; the reader says it takes a date, and no list beside it does."""
    run(srv.browser.goto((Path(__file__).parent / "fixtures" / "live" / "pipeline-infineon.html").resolve().as_uri()))
    fields = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
    dated = [f["label"] for f in fields if f.get("date")]
    assert dated == ["Preferred Start Date"], dated


def test_a_date_box_hinted_day_first_takes_its_date_day_first(srv):
    """The review's: a box hinted "DD/MM/YYYY" was read as one that takes a date and given 10/31/2026, month first.
    The reader keeps the hint's order, and the box gets the day in it: typed, or picked in a calendar it opens."""
    from datetime import date

    from job_apply.browser import _as_date

    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content("<form><label for=a>Preferred Start Date</label><input id=a placeholder='DD/MM/YYYY'>"
                         "<label for=b>Available start date</label><input id=b placeholder='yyyy-mm-dd'></form>"))
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    assert [f.get("date") for f in fields] == ["dd/mm/yyyy", "yyyy-mm-dd"], fields
    assert (_as_date("02/11/2026", fields[0]) == date(2026, 11, 2)
            and _as_date("2026-11-02", fields[1]) == date(2026, 11, 2))


def test_phenom_blocks_with_no_heading_are_counted_by_their_remove_buttons(srv):
    """Panera Bread's Phenom (live, Dec 14): its jobs and schools have no heading of their own, only a "Remove
    experience" button each, so none was counted and a block was added on every pass (five jobs and three schools by
    the end, the empty ones' titles and dates asked of the person). Each such Remove counts its block."""
    job = srv.add_job(url=fixture_url("site/phenom-blocks.html"), title="Team Member",
                      company="Example Bakery")["job"]
    run(srv.open_application(job_id=job["id"]))
    work = run(srv.add_entries("work"))
    assert (work["before"], work["clicks"], work["after"]) == (2, 0, 2), work
    edu = run(srv.add_entries("education"))
    assert (edu["before"], edu["clicks"], edu["after"]) == (0, 1, 1), edu
    again = run(srv.add_entries("work"))
    assert again["clicks"] == 0, again


def _open(srv, page: str, query: str = "") -> None:
    job = srv.add_job(url=fixture_url(f"site/{page}") + query, title="Team Member", company="Example Stores")["job"]
    run(srv.open_application(job_id=job["id"]))


def _on_page(srv, script: str):
    async def read():
        return await (await srv.browser.page()).evaluate(script)
    return run(read())


@pytest.mark.parametrize("page", ["phenom-rows-michaels.html", "phenom-rows-five-below.html",
                                  "phenom-rows-venetian.html"])
def test_phenom_rows_filled_from_the_resume_are_counted_by_their_own_boxes(srv, page):
    """Michaels, Five Below and the Venetian (live, Dec 23): their rows have no numbered heading and their remove
    buttons read "-" or "Delete" (or one row in two has a Remove), so none or half were counted and a row was added on
    every pass, the person asked for the empty ones. A row is counted by its own job title or employer box."""
    _open(srv, page)
    rows = _on_page(srv, "document.querySelectorAll('input[id*=title i]').length")
    work = run(srv.add_entries("work"))
    assert (work["before"], work["clicks"], work["after"], rows) == (2, 0, 2, 2), work
    if page == "phenom-rows-michaels.html":
        edu = run(srv.add_entries("education"))
        assert (edu["before"], edu["clicks"], edu["after"]) == (1, 0, 1), edu


def test_an_add_of_another_section_is_never_pressed(srv):
    """The Venetian's "Gaps in Employment" has an "Add item" of its own, which the desk took for the jobs' and pressed
    on 14 passes. The jobs' own Add is pressed; a relative's "Job Title" is no row."""
    _open(srv, "phenom-rows-venetian.html")
    work = run(srv.add_entries("work", count=3))
    assert (work["before"], work["clicks"], work["after"]) == (2, 1, 3), work
    assert _on_page(srv, "window.gapsDrawn") == 0


def test_a_rows_boxes_and_dates_are_filled_from_the_entry_with_its_employer(srv):
    """The Venetian's and Michaels' rows (live, Dec 23): their dates had no section of a row (none, or "Date Range"), so
    the profile's were never given and the person was asked. A row is that of the profile's job with its employer,
    never of its place; one the profile doesn't have is left as it is; the company put in other boxes is replaced by
    the profile's answer, asked for, or emptied; and "I currently work here" is each row's own."""
    _open(srv, "phenom-rows-dates.html")
    fields = run(srv.inspect_form())["fields"]
    assert [f["kind"] for f in fields if "currently" in f["label"].lower()] == ["checkbox"] * 3, fields
    out = run(srv.autofill())
    got = _on_page(srv, """() => [0, 1, 2].map((i) => ['title', 'startDate', 'endDate', 'address', 'city', 'phone',
      'duties'].map((k) => document.getElementById(`experienceData[${i}].${k}`).value).concat(
        document.querySelectorAll('[name=currentlyWorkHere]')[i].checked))""")
    assert got[0] == ["Maintenance Technician", "06/2018", "02/2021", "", "Tempe, AZ", "",
                      "PMs and troubleshooting on vacuum pumps.", False], got
    assert got[1] == ["Equipment Technician", "03/2021", "", "", "Chandler, AZ", "",
                      "Maintained 300mm etch and deposition tools.", True], got
    assert got[2] == ["Barista", "", "", "Example Cafe", "Example Cafe", "Example Cafe", "Example Cafe", False], got
    assert _on_page(srv, "[document.getElementById('sd').value, document.getElementById('ed').value, "
                         "document.getElementById('w').value]")[:2] == ["2016", "2020"], out
    asked = {(q.get("section"), q["label"].rstrip("*")) for q in out["needs_input"]}
    assert ("Work Experience 2", "Street Address") in asked, asked
    assert ("Work Experience 1", "Street Address") in asked, asked
    assert not any(label == "Start Date" and section in ("Work Experience 1", "Work Experience 2")
                   for section, label in asked), asked


def test_a_persons_own_title_is_no_job_row(srv):
    """A "Title" list (Mr, Ms) or a bare "Title" box with no employer beside it is the person's, not a job's row."""
    _open(srv, "phenom-rows-venetian.html")
    _on_page(srv, """document.body.innerHTML = '<h3>Work Experience</h3><label for="t">Title</label>'
      + '<input id="t" role="combobox"><label for="u">Title</label><input id="u">'""")
    assert run(srv.add_entries("work"))["before"] == 0


def test_a_press_that_draws_no_row_of_the_kind_is_undone_and_said(srv):
    """A row an Add drew that holds no job title or employer box is a wrong press: nothing more is pressed there, and
    the empty row it drew is taken out by its own Delete."""
    _open(srv, "phenom-rows-wrong-add.html")
    work = run(srv.add_entries("work"))
    assert (work["clicks"], work["wrong"], work["removed"]) == (1, True, True), work
    assert _on_page(srv, "[window.presses, document.querySelectorAll('#docs > div').length]") == [1, 0]


def test_a_wrong_row_holding_something_is_left_in_place(srv):
    """Never taken out where it isn't sure it's empty: said instead."""
    _open(srv, "phenom-rows-wrong-add.html", "?filled")
    work = run(srv.add_entries("work"))
    assert (work["clicks"], work["wrong"], work["removed"]) == (1, True, False), work
    assert _on_page(srv, "document.querySelectorAll('#docs > div').length") == 1


def test_a_check_box_drawn_as_a_square_with_its_input_hidden_keeps_the_answer(srv):
    """Hilton's Oracle consent (Knockout): the real input is hidden, the visible square turns the page's model over,
    and a press on the input or the label's words is drawn back a moment later ("the site didn't keep your answer,
    and emptied the box again", the Dec 16 live check). The person's Yes goes in on the square and stays; a link in
    the words is never pressed."""
    run(srv.browser.goto(fixture_url("site/oracle-knockout-consent.html")))
    box = next(f for f in run(srv.inspect_form())["fields"] if f["kind"] == "checkbox")
    assert box["value"] is False and box["required"]
    out = run(srv.fill_form([{"id": box["id"], "value": "Yes"}]))
    assert out["ok"], out

    async def state():
        await (await srv.browser.page()).wait_for_timeout(900)  # (long enough for the page to draw it back)
        page = await srv.browser.page()
        return await page.evaluate("[window.model.accepted, document.getElementById('legal-disclaimer-checkbox')"
                                   ".checked, window.linkClicks || 0, !!window.tipOpened]")
    assert run(state()) == [True, True, 0, False]
    now = next(f for f in run(srv.inspect_form())["fields"] if f["kind"] == "checkbox")
    assert now["value"] is True
    # and a No unticks it the same way
    assert run(srv.fill_form([{"id": now["id"], "value": False}]))["ok"]
    assert run(state()) == [False, False, 0, False]


def _marked_square(srv, html):
    """What MARK_SQUARE_JS gives for the first check box of this page: the square's class, or None."""
    from job_apply.formjs import MARK_SQUARE_JS

    async def go():
        page = await srv.browser.page()
        await page.set_content(html)
        box = await page.query_selector("input[type=checkbox]")
        return await page.evaluate(
            f"(el) => {{ const s = ({MARK_SQUARE_JS})(el); return s ? s.className : null; }}", box)
    return run(go())


_HILTON_LABEL = """<style>.input-row__hidden-control{position:absolute;opacity:0;width:1px;height:1px}
.apply-flow-input-checkbox{display:flex;gap:12px}.apply-flow-input-checkbox__button{display:inline-block;width:22px;height:22px;
border:2px solid #555}.apply-flow-input-checkbox__label--required-star{display:inline-block;width:10px;height:16px}
.tip{display:inline-block;width:16px;height:16px;padding:0}</style>
<label class="input-row legal-disclaimer-container" for="c">
<input type="checkbox" class="input-row__hidden-control" id="c" required>
<span class="apply-flow-input-checkbox" id="c-label">
<span class="apply-flow-input-checkbox__button"></span>
<span class="apply-flow-input-checkbox__label">I understand and agree that Example Hotels
will process my personal data as described in <a href="#p"> Applicant Privacy Notice</a>.
<span class="apply-flow-input-checkbox__label--required-star" aria-hidden="true"></span></span></span>
@@EXTRA@@</label>"""


def test_the_square_is_found_on_hiltons_real_label_beside_its_required_star(srv):
    """The review of 1d9dbf8: Hilton's label holds the square (22x22) and the required star (10x16), both wordless and
    both named for a check box. The square is the one that is roughly square and not inside the words."""
    assert _marked_square(srv, _HILTON_LABEL.replace("@@EXTRA@@", "")) == "apply-flow-input-checkbox__button"


def test_the_square_is_found_where_the_whole_page_sits_in_a_focusable_main(srv):
    """The second review of Dec 16: Oracle's page is one <main id="main" tabindex="-1">, and "inside something
    focusable" was read up the whole page, so no square was ever found on the live page. Read within the label alone.
    A wordless icon in the label that says what it is for, or presses something of its own, is still never taken."""
    inside = f'<main id="main" tabindex="-1"><div>{_HILTON_LABEL.replace("@@EXTRA@@", "")}</div></main>'
    assert _marked_square(srv, inside) == "apply-flow-input-checkbox__button"
    icon = '<span class="ico tip" onclick="window.tipped = 1"></span>'
    only = _HILTON_LABEL.replace('<span class="apply-flow-input-checkbox__button"></span>', "")
    assert _marked_square(srv, only.replace("@@EXTRA@@", icon)) is None
    assert _marked_square(srv, only.replace("@@EXTRA@@", '<span class="tip" title="More information"></span>')) is None


@pytest.mark.parametrize("extra", ['<button type="button" class="tip" aria-label="More information"></button>',
                                   '<span role="button" class="tip" tabindex="0"></span>',
                                   '<span class="tip" aria-haspopup="dialog"></span>'])
def test_something_else_pressable_in_the_label_is_never_taken_for_the_square(srv, extra):
    """A wordless tooltip button in the label (16x16) was marked and pressed, opening a dialog. With the real square
    beside it the square is still the one; with nothing else but it, nothing is."""
    assert _marked_square(srv, _HILTON_LABEL.replace("@@EXTRA@@", extra)) == "apply-flow-input-checkbox__button"
    only = _HILTON_LABEL.replace('<span class="apply-flow-input-checkbox__button"></span>', "")
    only = only.replace("@@EXTRA@@", extra)
    assert _marked_square(srv, only) is None


def test_the_square_of_a_box_in_a_frame_is_pressed_in_its_own_frame(srv, tmp_path):
    """A hidden-input box inside an iframe: the square is looked for in the box's own frame, not the main page's (the
    press waited its 3 seconds and fell back)."""
    import time

    inner = tmp_path / "inner.html"
    inner.write_text((FIXTURES / "site" / "oracle-knockout-consent.html").read_text(encoding="utf-8"), encoding="utf-8")
    host = tmp_path / "host.html"
    host.write_text(f'<html><body><h1>Job application form</h1><iframe src="{inner.as_uri()}" width="700" height="400">'
                    "</iframe></body></html>", encoding="utf-8")
    run(srv.browser.goto(host.as_uri()))
    box = next(f for f in run(srv.inspect_form())["fields"] if f["kind"] == "checkbox")
    began = time.monotonic()
    assert run(srv.fill_form([{"id": box["id"], "value": "Yes"}]))["ok"]
    assert time.monotonic() - began < 2.5
    frame = next(fr for fr in run(srv.browser.page()).frames if fr.url.endswith("inner.html"))
    assert run(frame.evaluate("() => window.model.accepted")) is True


def _invalid_boxes(srv, body):
    async def go():
        page = await srv.browser.page()
        await page.set_content("<html><body><h1>Job application form</h1><form>" + body + "</form></body></html>")
    run(go())
    return {f["label"]: bool(f.get("invalid")) for f in run(srv.inspect_form())["fields"]}


_ERR = '<span class="phw-error-color">Field is required </span>'


def _group(name, label, extra="", chosen=""):
    return (f'<div class="form-field"><label>{label}</label><fieldset>'
            f'<label><input type="radio" name="{name}" value="1" {chosen}> Yes</label>'
            f'<label><input type="radio" name="{name}" value="0"> No</label></fieldset>{extra}</div>')


def test_an_error_beside_a_choice_marks_it_only_while_nothing_is_chosen_and_never_a_required_mark(srv):
    """The review of 1d9dbf8: an answered group with a "* Required" mark in a danger-coloured span was read as marked
    invalid and a finished job wasn't called ready. Only an error message, only while nothing is chosen."""
    mark = '<span class="text-danger">* Required</span>'
    got = _invalid_boxes(srv, _group("a", "Shift?", _ERR) + _group("b", "Texts?", _ERR, "checked")
                         + _group("c", "Weekends?", mark) + _group("d", "Travel?", mark, "checked"))
    assert got == {"Shift?": True, "Texts?": False, "Weekends?": False, "Travel?": False}, got


def test_a_box_sharing_a_wrapper_with_another_fields_error_is_not_marked(srv):
    """A newsletter box under a resume dropzone whose "Resume is required" sits in the same wrapper isn't the box's
    error: the wrapper holds another control, and the words name another field."""
    body = ('<div class="wrap"><div class="dropzone">Drop your file here</div>'
            '<input type="text" aria-hidden="true" tabindex="-1" class="dz">'
            '<span class="error">Resume is required</span>'
            '<label><input type="checkbox"> Send me the newsletter</label></div>')
    assert not _invalid_boxes(srv, body)["Send me the newsletter"]


def test_a_choices_words_beside_it_are_joined_with_spaces(srv):
    """<span>Day</span><small>6am - 2pm</small> reads "Day 6am - 2pm", not "Day6am - 2pm"."""
    body = ('<fieldset><legend>Shift</legend>'
            '<div><input type="radio" name="s" value="1"><span>Day</span><small>6am - 2pm</small></div>'
            '<div><input type="radio" name="s" value="2"><span>Night</span><small>10pm - 6am</small></div></fieldset>')

    async def go():
        page = await srv.browser.page()
        await page.set_content("<html><body><h1>Form</h1><form>" + body + "</form></body></html>")
    run(go())
    group = next(f for f in run(srv.inspect_form())["fields"] if f["kind"] == "radio_group")
    assert group["options"] == ["Day 6am - 2pm", "Night 10pm - 6am"], group


def _by_label(srv, *labels: str) -> list[dict]:
    fields = run(srv.inspect_form())["fields"]
    return [next(f for f in fields if f["label"].startswith(label)) for label in labels]


def _values(srv, *ids: str) -> list[str]:
    return _on_page(srv, f"{list(ids)}.map((i) => document.getElementById(i).value)")


@pytest.mark.parametrize("given", ["05/2022", "2022-05", "May 2022", "5/1/2022"])
def test_a_calendars_text_box_is_typed_in_the_form_it_takes(srv, given):
    """Five Below and the Venetian (live, Dec 23): a date typed into react-datepicker's box in a form it doesn't take
    emptied it as focus left. Whatever way the date is written, the form each box takes is found and it shows that
    month; a box that takes only a whole date gets the month's first day."""
    _open(srv, "phenom-date-calendar.html")
    boxes = _by_label(srv, "From", "Start Date", "Hire Date")
    out = run(srv.fill_form([{"id": f["id"], "value": given} for f in boxes]))
    assert [r["ok"] for r in out["results"]] == [True, True, True], out
    assert _values(srv, "from", "start", "hinted") == ["05/2022", "05/01/2022", "2022-05-01"]
    # (the box's own words say its form, so no other was tried there)
    assert _on_page(srv, "window.typed.hinted") == ["2022-05-01"]


def test_a_calendars_form_is_learned_once_a_page(srv):
    """A month given to a day box is tried as a month first, which empties it; the next box like it is typed in the
    form that worked, at once."""
    _open(srv, "phenom-date-calendar.html")
    _on_page(srv, "document.getElementById('odd').value = ''")  # (no neighbour shows the form)
    start, promoted = _by_label(srv, "Start Date", "Promotion Date")
    out = run(srv.fill_form([{"id": start["id"], "value": "May 2022"}, {"id": promoted["id"], "value": "06/2019"}]))
    assert [r["ok"] for r in out["results"]] == [True, True], out
    assert _values(srv, "start", "second") == ["05/01/2022", "06/01/2019"]
    assert _on_page(srv, "window.typed.start") == ["05/2022", "05/01/2022"]
    assert _on_page(srv, "window.typed.second") == ["06/01/2019"]


def test_a_date_a_calendars_box_reads_as_another_is_never_left_in_it(srv):
    _open(srv, "phenom-date-calendar.html")
    review, = _by_label(srv, "Review Date")
    out = run(srv.fill_form([{"id": review["id"], "value": "6/15/2019"}]))
    assert not out["results"][0]["ok"], out
    assert _values(srv, "odd") == ["03/15/2020"]


def test_words_that_are_no_date_are_never_typed_into_a_date_box(srv):
    """The card says what the box takes, so the person can give one; a year alone is no month."""
    _open(srv, "phenom-date-calendar.html")
    start, grad = _by_label(srv, "Start Date", "Graduation")
    out = run(srv.fill_form([{"id": start["id"], "value": "As soon as possible"},
                             {"id": grad["id"], "value": "2019"}]))
    assert [r["ok"] for r in out["results"]] == [False, False], out
    assert out["results"][0]["error"] == "this box takes a date, like 01/04/2027, not 'As soon as possible'"
    assert out["results"][1]["error"] == "this box takes a month and a year, like 05/2022"
    assert _on_page(srv, "Object.keys(window.typed)") == []


def test_a_calendar_that_takes_no_typing_is_pressed_as_a_person_would(srv):
    _open(srv, "phenom-date-calendar.html")
    grad, signed = _by_label(srv, "Graduation", "Signature")
    out = run(srv.fill_form([{"id": grad["id"], "value": "06/2019"}, {"id": signed["id"], "value": "2019-06-15"}]))
    assert [r["ok"] for r in out["results"]] == [True, True], out
    assert _values(srv, "nomonth", "noday") == ["06/2019", "06/15/2019"]


def test_a_read_only_month_box_is_picked_in_its_calendar(srv):
    """Michaels' rows (live, Dec 23): a box with no typing, whose calendar is moved a year at a time and the month
    pressed; never "Today" or "Clear", and a month the calendar keeps out is said."""
    _open(srv, "phenom-date-month-box.html")
    start, end, _ = _by_label(srv, "From", "To", "To")
    out = run(srv.fill_form([{"id": start["id"], "value": "05/2022"}, {"id": end["id"], "value": "June 2019"}]))
    assert [r["ok"] for r in out["results"]] == [True, True], out
    assert _values(srv, "s", "e") == ["05/2022", "06/2019"]
    pressed = _on_page(srv, "window.presses")
    assert "today" not in pressed and "clear" not in pressed and "choose year" not in pressed, pressed
    assert pressed.count("previous") == 4 + 7 and pressed[-1] == "Jun"
    out = run(srv.fill_form([{"id": start["id"], "value": "03/1970"}, {"id": end["id"], "value": "Soon"}]))
    assert [r["ok"] for r in out["results"]] == [False, False], out
    assert "didn't offer 03/1970" in out["results"][0]["error"]
    assert out["results"][1]["error"] == "this box takes a date, like 01/04/2027, not 'Soon'"


def test_a_month_box_holding_the_month_given_is_left_as_it_is(srv):
    _open(srv, "phenom-date-month-box.html")
    start, _, _ = _by_label(srv, "From", "To", "To")
    _on_page(srv, "document.getElementById('s').value = '05/2022'")
    start, _, _ = _by_label(srv, "From", "To", "To")
    out = run(srv.fill_form([{"id": start["id"], "value": "May 2022"}]))
    assert out["results"][0]["result"] == "already set", out
    assert _on_page(srv, "window.presses") == []


@pytest.mark.parametrize("given", ["1/4/2027", "01/04/2027", "January 4, 2027", "Jan 4 2027", "2027-01-04",
                                   "4th January 2027"])
def test_a_date_box_of_the_browsers_own_takes_a_date_written_any_way(srv, given):
    """Texas Roadhouse (live, Dec 23): "What date are you available to start?" is a date input, which takes the ISO
    form alone."""
    _open(srv, "phenom-date-native.html")
    start, = _by_label(srv, "What date")
    out = run(srv.fill_form([{"id": start["id"], "value": given}]))
    assert out["results"][0]["ok"], out
    assert _values(srv, "s") == ["2027-01-04"]


def test_a_date_box_of_the_browsers_own_is_never_given_words_or_half_a_date(srv):
    _open(srv, "phenom-date-native.html")
    start, ended = _by_label(srv, "What date", "When did")
    out = run(srv.fill_form([{"id": start["id"], "value": "As soon as possible"},
                             {"id": ended["id"], "value": "May 2022"}]))
    assert [r.get("error") for r in out["results"]] == [
        "this box takes a date, like 01/04/2027, not 'As soon as possible'",
        "this box takes a date, like 01/04/2027, not 'May 2022'"], out
    assert _values(srv, "s", "e") == ["", ""]


def test_a_link_to_fill_out_the_application_is_read_as_a_way_in(srv):
    """Five Guys' Phenom (live, Dec 23): after a short first form the page says "Thank you, The next step is to
    complete the application." with a link "Fill Out Application", which the reader didn't list: the desk said it found
    no button. A link alone is marked so: not the "Complete Application" button, nor a link to a place on the page."""
    _open(srv, "phenom-thank-you.html")
    actions = run(srv.inspect_form(include_dropdown_options=False))["actions"]
    assert [a["text"] for a in actions if a.get("way_link")] == ["Fill Out Application"], actions


def test_ticks_under_a_step_heading_are_named_by_their_own_words(srv):
    """The Venetian's text-message ticks were asked as "Apply Now", and Texas Roadhouse's, Panera's and EMD's as
    "You are applying for -" (live, Dec 23): each was the form's own heading, not the ticks' question. They're named by
    their own words (the long consent above them is no name), and the old name is kept for the desk's rules
    (`heading`). Nothing is ticked by it."""
    _open(srv, "phenom-ticks.html")
    out = run(srv.autofill())
    fields = run(srv.inspect_form(include_dropdown_options=False))["fields"]
    ticks = [f for f in fields if f["kind"].startswith("checkbox")]
    assert [(f["label"].split(" / ")[0], f.get("heading"), len(f["options"])) for f in ticks] == [
        ("Yes, I would like to receive updates from recruiters via text message.", "You are applying for -", 3)], fields
    assert " / I have read and agree to the Privacy Notice" in ticks[0]["label"], ticks
    assert len(ticks[0]["label"]) <= 300 and ticks[0]["value"] == [], ticks
    assert ticks[0]["id"] not in {f.get("id") for f in out["filled"]}, out

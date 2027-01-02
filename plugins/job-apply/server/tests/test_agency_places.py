"""The companies an agency, contract, temp job or internship placed the person at, listed once and said to be whole:
"Have you worked here before?" is answered from that list. Made-up names only: the repo is public."""

import time

import pytest
from conftest import browser_available, open_desk, person_browser, run

from job_apply import autofill as a
from job_apply import config
from job_apply.config import Profile
from job_apply.desk import Desk

PLACED = "Example Market"


def profile(placed=(PLACED,), whole=True, agency=True, **history):
    said = {"all_employers_listed": True, "agency_or_contract_work": agency}
    if placed is not None:
        said["agency_placements"] = list(placed)
    if whole is not None:
        said["all_agency_placements_listed"] = whole
    return Profile({"personal": {"first_name": "Sam", "last_name": "Rivera"},
                    "work_history": [{"title": "Clerk", "company": "Acme Staffing", "start": "2021-03",
                                      "end": "present"}],
                    "history": {**said, **history}})


def answer(label, prof, company=PLACED, options=("Yes", "No")):
    field = {"id": "1", "label": label, "kind": "radio_group", "required": True, "options": list(options)}
    found = a.resolve_field(field, prof, {"company": company}, 0)
    return found and found.value


@pytest.mark.parametrize("label", [
    "Have you ever worked at Example Market?",
    "Have you previously worked at this company?",
    "Have you ever worked for us in any capacity, including through an agency?",
    "Have you ever worked at Example Market in any capacity?",
    "Have you ever worked for Example Market, including through a staffing agency or as a contractor?",
])
def test_a_placement_is_a_place_worked_where_the_words_cover_it(label):
    assert answer(label, profile()) == "Yes"


@pytest.mark.parametrize("label", [
    "Have you ever worked for Example Market?",
    "Have you ever been employed by Example Market?",
    "Are you a former employee of Example Market?",
    "Have you ever worked at Example Market as a contractor?",
    "Have you ever worked at Example Market as an intern?",
    "Have you ever been a contractor of Example Market?",
    "Have you ever worked at Example Market other than through an agency?",
    "Have you worked at Example Market in the last 2 years?",
    "Are you currently employed by Example Market?",
])
def test_a_placement_is_asked_where_the_words_may_not_cover_it(label):
    assert answer(label, profile()) is None


def test_a_placements_yes_never_takes_a_choice_that_says_more():
    options = ("Yes, as a former employee", "No")
    assert answer("Have you ever worked at Example Market?", profile(), options=options) is None


@pytest.mark.parametrize("placed", [("Sample Foods",), ()])
@pytest.mark.parametrize("label", [
    "Have you ever worked for Example Market?",
    "Have you ever been a contractor of Example Market?",
    "Have you ever worked for Example Market as a contractor or through a staffing agency?",
])
def test_a_company_not_on_a_whole_list_is_no(placed, label):
    assert answer(label, profile(placed=placed)) == "No"


@pytest.mark.parametrize("label", [
    "Have you ever worked for Example Market or any of its affiliates?",
    "Have you ever worked for Example Market as an employee or consultant?",
    "Have you ever worked for Example Market as a vendor?",
    "Have you ever worked for Example Market or Sample Foods?",
])
def test_a_wider_question_is_still_asked(label):
    assert answer(label, profile(placed=("Sample Foods",))) is None


@pytest.mark.parametrize("open_", [{"whole": None}, {"whole": False}, {"placed": None}])
@pytest.mark.parametrize("company", [PLACED, "Sample Foods"])
def test_either_left_open_is_asked(open_, company):
    assert answer(f"Have you ever worked at {company}?", profile(**open_), company=company) is None


def test_agency_work_taken_back_to_no():
    prof = profile(agency=False)
    assert answer("Have you ever worked at Example Market?", prof) is None  # (the two say opposite things)
    assert answer("Have you ever worked at Sample Foods?", prof, company="Sample Foods") == "No"


def test_a_short_name_and_a_parent_company(monkeypatch):
    monkeypatch.setattr(a, "employer_aliases", lambda c: ["emk"] if "Example Market" in c else [])
    assert answer("Have you ever worked at Example Market?", profile(placed=("EMK",))) == "Yes"
    monkeypatch.setattr(a, "employer_related", lambda c: ["Parent Foods"] if "Example Market" in c else [])
    assert answer("Have you ever worked at Example Market?", profile(placed=("Parent Foods",))) is None
    assert answer("Have you ever worked at Example Market?", profile(placed=("Other Goods",))) == "No"


def test_a_name_that_may_be_the_placement_is_asked():
    assert answer("Have you ever worked at Example Market?", profile(placed=("Example Market Bakery",))) is None


@pytest.mark.parametrize("placed", ["EMK Technology Center", "EMK"])
def test_a_placement_under_its_short_name_is_never_a_no(placed, monkeypatch):
    monkeypatch.setattr(a, "employer_aliases", lambda c: ["emk"] if "Example Market" in c else [])
    assert answer("Have you ever worked for Example Market?", profile(placed=(placed,)),
                  company="Example Market (EMK)") is None
    field = {"label": "Internal candidates only: are you staff?", "options": ["I am an external candidate", "Staff"]}
    assert a._not_staff_choice(field, profile(placed=(placed,)), {"company": "Example Market (EMK)"}) is None


def test_a_yes_waits_for_choices_that_couldnt_be_read_and_for_one_of_several():
    asks = "Have you ever worked at Example Market?"
    field = {"id": "1", "label": asks, "kind": "combobox", "required": True, "options": []}
    assert a.resolve_field(field, profile(), {"company": PLACED}, 0) is None
    assert answer(asks, profile(), options=("Yes", "Yes, as a contractor", "No")) is None


@pytest.mark.parametrize("kind", ["a volunteer", "a per diem worker", "an extern", "an independent contractor"])
@pytest.mark.parametrize("agency", [True, False])
def test_kinds_of_work_the_lists_never_asked_about_are_asked(kind, agency):
    asks = f"Have you ever worked for Example Market as {kind}?"
    assert answer(asks, profile(placed=("Sample Foods",), agency=agency)) is None


def test_a_damaged_list_is_no_no():
    assert answer("Have you ever worked at Example Market?", profile(placed=(PLACED, 7), agency=False)) is None


def test_the_placements_are_taken_out_of_reports_as_employers_are(job_apply_home):
    from job_apply import pipeline, report

    assert "Zyxtech Foods" in report.report_strings(profile(placed=("Zyxtech Foods",)))
    assert "history.agency_placements" in pipeline._OWN_KEYS


def test_the_not_staff_box_and_a_list_of_companies_see_the_placements():
    field = {"label": "Internal candidates only: are you staff?", "options": ["I am an external candidate", "Staff"]}
    assert a._not_staff_choice(field, profile(placed=("Sample Foods",)), {"company": PLACED}) is not None
    assert a._not_staff_choice(field, profile(), {"company": PLACED}) is None
    field = {"label": "Have you ever worked for any of the following companies?",
             "options": ["Acme Staffing", PLACED, "None of the above"]}
    assert a._worked_for_listed(field, profile(), {"company": "Sample Foods"}) == (True, None)


def _write(home, agency="true"):
    (home / "profile.yaml").write_text(
        "personal:\n  first_name: Sam\n  last_name: Rivera\nwork_history:\n  - {title: Clerk, company: Acme Staffing}\n"
        f"history:\n  all_employers_listed: true\n  agency_or_contract_work: {agency}  # temp jobs\n", encoding="utf-8")


def _facts():
    return {f["key"]: f for f in config.profile_facts(Profile.load())}


def test_the_two_are_asked_only_after_agency_work_and_saved(job_apply_home):
    _write(job_apply_home, "false")
    assert config.PLACEMENTS not in _facts() and config.PLACEMENTS_WHOLE not in _facts()
    assert not any("placements" in g for g in Profile.load().profile_gaps())
    _write(job_apply_home)
    assert _facts()[config.PLACEMENTS]["answer"] is None and _facts()[config.PLACEMENTS_WHOLE]["blocked"]
    assert any("agency_placements, all_agency_placements_listed" in g for g in Profile.load().profile_gaps())
    with pytest.raises(ValueError):
        config.save_profile_fact(config.PLACEMENTS_WHOLE, "Yes")  # (no list to be whole yet)
    config.save_profile_fact(config.PLACEMENTS, [" Example  Market ", "", "Example Market"])
    assert Profile.load().get(config.PLACEMENTS) == [PLACED]
    assert PLACED in _facts()[config.PLACEMENTS_WHOLE]["ask"]
    config.save_profile_fact(config.PLACEMENTS_WHOLE, "Yes")
    assert answer("Have you ever worked at Example Market?", Profile.load()) == "Yes"
    config.save_profile_fact(config.PLACEMENTS, [PLACED])  # (the same list saved again: still whole)
    assert Profile.load().get(config.PLACEMENTS_WHOLE) is True
    config.save_profile_fact(config.PLACEMENTS, [])  # (none beyond the employers: a changed list, asked again)
    assert Profile.load().get(config.PLACEMENTS) == [] and Profile.load().get(config.PLACEMENTS_WHOLE) is None
    assert _facts()[config.PLACEMENTS]["answer"] == ""
    assert "# temp jobs" in (job_apply_home / "profile.yaml").read_text(encoding="utf-8")


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_page_saves_and_shows_the_list(srv, job_apply_home):
    _write(job_apply_home)
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    box, whole = f"[data-factlist='{config.PLACEMENTS}']", f"[data-fact='{config.PLACEMENTS_WHOLE}']"

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                await open_desk(page, desk, "answers")
                await page.wait_for_selector(box, state="attached")
                await page.evaluate("document.getElementById('bank-more').open = true")
                await page.fill(f"{box} textarea", "Example Market\nSample Foods")
                await page.click(f"{box} [data-factsave]")
                await page.wait_for_selector(whole, state="attached")
                await page.select_option(whole, "Yes")
                await page.wait_for_selector(f"#bank-given {whole}", state="attached")
                await page.click("#bank-done > summary")
                shown = await page.input_value(f"#bank-given {box} textarea")
                await page.fill(f"#bank-given {box} textarea", "")
                await page.check(f"#bank-given {box} [data-none]")
                await page.click(f"#bank-given {box} [data-factsave]")
                await page.wait_for_selector(f"#bank-rest {whole}", state="attached")  # (asked again)
                none = await page.is_checked(f"{box} [data-none]")
                await browser.close()
                return shown, none
        finally:
            await desk.stop()

    assert run(go()) == ("Example Market\nSample Foods", True)
    assert Profile.load().get(config.PLACEMENTS) == []

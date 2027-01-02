"""The companies an agency, contract, temp job or internship placed the person at, listed once and said to be whole:
"Have you worked here before?" is answered from that list. Made-up names only: the repo is public."""

import pytest

from job_apply import autofill as a
from job_apply.config import Profile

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


def test_the_not_staff_box_and_a_list_of_companies_see_the_placements():
    field = {"label": "Internal candidates only: are you staff?", "options": ["I am an external candidate", "Staff"]}
    assert a._not_staff_choice(field, profile(placed=("Sample Foods",)), {"company": PLACED}) is not None
    assert a._not_staff_choice(field, profile(), {"company": PLACED}) is None
    field = {"label": "Have you ever worked for any of the following companies?",
             "options": ["Acme Staffing", PLACED, "None of the above"]}
    assert a._worked_for_listed(field, profile(), {"company": "Sample Foods"}) == (True, None)

"""Questions the profile answers that the desk used to ask: each is answered only by the words that ask it. No
browser."""

import pytest

from job_apply import autofill as a
from job_apply import review_check as rc
from job_apply.config import Profile

PROFILE = {"personal": {"first_name": "Sam", "last_name": "Rivera", "address": {"city": "Chandler", "state": "AZ"}},
           "work_authorization": {"authorized_to_work": True, "requires_sponsorship": False, "us_citizen": True,
                                  "over_18": True},
           "preferences": {"locations": ["Phoenix, AZ", "Tempe, AZ"]},
           "education": {"highest_degree": "Bachelor's Degree",
                         "degrees_earned": [{"level": "bachelor", "field": "Electronics"}]},
           "work_history": [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"}],
           "history": {"previous_employers": [], "all_employers_listed": True, "agency_or_contract_work": False}}


def profile(**work):
    return Profile({**PROFILE, "work_authorization": {**PROFILE["work_authorization"], **work}})


def answer(label, kind="radio_group", options=("Yes", "No"), company="Microchip Technology", prof=None, **kw):
    field = {"id": "1", "label": label, "kind": kind, "required": True, **kw}
    if options:
        field["options"] = list(options)
    found = a.resolve_field(field, prof or Profile(PROFILE), {"company": company}, 0)
    return found and found.value


@pytest.mark.parametrize("country", ["U.S.", "US", "United States"])
def test_sponsorship_for_us_work_authorization_is_the_sponsorship_question(country):
    assert answer(f"Will you now or in the future require sponsorship for {country} work authorization?") == "No"


def test_sponsorship_for_another_countrys_authorization_is_asked():
    assert answer("Will you require sponsorship for Canada work authorization?") is None


def test_the_preferred_location_asked_as_city_and_state_is_never_the_home_city():
    label = "Preferred work location (city and state)"
    assert answer(label, "text", ()) == "Phoenix, AZ"
    assert answer("City", "text", ()) == "Chandler"
    bare = Profile({**PROFILE, "preferences": {}})
    assert answer(label, "text", (), prof=bare) is None


@pytest.mark.parametrize("shown, held", [
    ("Phoenix, AZ", []), ("Tempe, Arizona", []), ("Chandler, AZ", ["other_answer"]), ("Phoenix", ["other_answer"]),
    ("Phoenix, OR", ["other_answer"])])
def test_the_look_passes_a_preferred_city_and_state_only_where_it_is_one_of_theirs(shown, held):
    box = {"id": "p", "label": "Preferred work location (city and state)", "kind": "text", "value": shown,
           "required": True}
    got = [look.code for _, look in rc.boxes({"fields": [box]}, Profile(PROFILE), {"company": "X"}, mine={})]
    assert got == held


def test_an_employers_short_name_answers_whether_they_work_there_now():
    assert answer("Are you currently employed by Microchip?") == "No"
    assert answer("Are you a current Acme Devices employee?", company="Acme Devices") == "Yes"


@pytest.mark.parametrize("label, company", [
    ("Are you a current Arizona employee?", "Arizona Public Service"),
    ("Are you currently employed by Grand?", "Grand Canyon Education"),
    ("Are you currently employed by a Microchip supplier?", "Microchip Technology"),
    ("Is your spouse currently employed by Microchip?", "Microchip Technology")])
def test_a_first_word_that_names_no_employer_alone_answers_nothing(label, company):
    assert answer(label, company=company) is None


@pytest.mark.parametrize("label", ["Country of citizenship", "What is your country of citizenship?",
                                   "Country where you hold citizenship / permanent residence",
                                   "Please list the country where you hold citizenship"])
def test_a_us_citizens_country_of_citizenship(label):
    assert answer(label, "select", ["Afghanistan", "United States of America"]) == "United States of America"


@pytest.mark.parametrize("label", ["Do you hold citizenship in another country?",
                                   "Other country of citizenship", "Second country of citizenship",
                                   "Spouse's country of citizenship",
                                   "Do you have citizenship in any sanctioned country?"])
def test_any_other_question_of_citizenship_is_not_answered_from_it(label):
    assert answer(label, "select", ["Afghanistan", "United States of America"]) is None


@pytest.mark.parametrize("citizen", [False, None])
def test_the_country_is_never_told_by_someone_not_said_to_be_a_citizen(citizen):
    assert answer("Country of citizenship", "select", ["Afghanistan", "United States of America"],
                  prof=profile(us_citizen=citizen)) is None


DEGREES = ["HS-HIGH SCHOOL", "AA-AA DEGREE", "BS-BACHELOR OF SCIENCE", "MS-MASTER OF SCIENCE"]


def test_a_bare_education_list_of_degrees_takes_the_finished_degree():
    assert answer("Education*", "select", DEGREES) == "BS-BACHELOR OF SCIENCE"


def test_an_education_list_with_no_match_or_no_degrees_is_asked():
    assert answer("Education*", "select", ["HS-HIGH SCHOOL", "AA-AA DEGREE"]) is None
    assert answer("Education*", "select", ["Yes", "No"]) is None
    assert answer("Education*", "select", ["BA-BACHELOR OF ARTS", "BS-BACHELOR OF SCIENCE"]) is None
    courses = Profile({**PROFILE, "education": {}, "education_history": [{"school": "Mesa College", "degree": ""}]})
    assert answer("Education*", "select", DEGREES, prof=courses) is None


MICROCHIP = ("The company works in technology areas that are subject to export controls by the United States "
             "government. Please designate your U.S. worker status as 'A' or 'B'. All candidates fall into one.")
A = ("A - US Citizen, US National; US Lawful Permanent Resident, person granted Refugee status or Asylum by the US "
     "Government")
B = "B - Other (includes non-immigrant visa status such as B, E, F1, H, J, L, TN)"


def status(prof):
    return answer(MICROCHIP, "listbox", ["Select One", A, B], prof=prof)


def test_the_export_statuses_a_is_a_citizens_or_a_us_persons():
    assert status(Profile(PROFILE)) == A
    assert status(profile(us_citizen=False, us_person=True)) == A
    assert status(profile(us_citizen=False, us_person=False)) is None
    assert status(profile(us_citizen=None)) is None


LAM = ("For the sole purpose of determining export licensing requirements, please provide your most recent "
       "country/region of citizenship or legal permanent residence. If your country/region is not listed please "
       "choose \"Other\".")
COUNTRIES = ["Armenia", "China", "Cuba", "Other", "Vietnam"]


def country(prof, label=LAM, options=COUNTRIES):
    return answer(label, "combobox", options, prof=prof)


def test_a_citizen_takes_other_only_where_the_united_states_is_left_out_and_the_label_says_so():
    assert country(Profile(PROFILE)) == "Other"
    assert country(profile(us_citizen=None)) is None
    assert country(profile(citizenship="China")) is None
    assert country(Profile(PROFILE), options=[*COUNTRIES, "United States"]) != "Other"
    assert country(Profile(PROFILE), label=LAM.split(" If ")[0]) is None


@pytest.mark.parametrize("asked", [
    "Export control: list any other citizenship you hold besides the United States. If not listed, select Other",
    "Export control: if you hold dual citizenship, select the second country. If not listed, select Other",
    "Export licensing: do you hold citizenship or permanent residency in any of the following countries? If your "
    "country is not listed, select Other",
    "Export control: what was your prior country of citizenship? If not listed, select Other",
    "Export control: please provide your country of birth and citizenship. If not listed, select Other",
    "Export control: if you are not a U.S. citizen, select your country of citizenship. If not listed choose Other",
    "Export control: what is your spouse's country of citizenship? If not listed, select Other",
    "Export control: your country of citizenship and that of each household member. If not listed, select Other",
    *(f"Export control: {said} If your country is not listed, select Other" for said in (
        "excluding the United States, select your country of citizenship.",
        "apart from the U.S., your country of citizenship.",
        "if your country of citizenship isn't the U.S., select your country of citizenship.",
        "for foreign nationals only: your country of citizenship.",
        "for visa holders, select your country of citizenship.",
        "if a foreign person, please provide your most recent country/region of citizenship or legal permanent "
        "residence.",
        "select your country of citizenship before you became a U.S. citizen.",
        "select your country of citizenship when you entered the United States.",
        "select your country of citizenship or national origin.",
        "select your country of citizenship and any countries where you have held permanent residence.",
        "select your country of citizenship and your manager's.")),
])
def test_other_is_never_said_of_another_citizenship_a_birth_or_another_person(asked):
    """The review of 0.4.93: each of these was answered "Other" for a U.S. citizen."""
    assert country(Profile(PROFILE), label=asked) is None


@pytest.mark.parametrize("extra", ["America", "None", "Not applicable", "N/A"])
def test_other_is_not_taken_where_another_choice_may_be_the_persons(extra):
    assert country(Profile(PROFILE), options=[*COUNTRIES, extra]) is None


@pytest.mark.parametrize("whose", ["Reference 1", "Spouse", "Emergency Contact", "Dependents", "Father"])
def test_a_bare_education_list_of_another_person_is_asked(whose):
    assert answer("Education*", "select", DEGREES) is not None
    assert answer("Education*", "select", DEGREES, section=whose) is None


@pytest.mark.parametrize("company, asked", [
    ("Union Pacific", "Are you a current union employee?"),
    ("Healthcare Realty", "Are you a current healthcare employee?"),
    ("School Specialty", "Are you a current school employee?")])
def test_a_first_word_that_says_a_kind_of_worker_is_not_the_employer(company, asked):
    assert answer(asked, company=company) is None


@pytest.mark.parametrize("asked", [
    LAM, LAM + " *", "For export control purposes, please select your country of citizenship. If your country is not "
    "listed, please select Other."])
def test_other_is_said_to_the_whole_question_alone(asked):
    assert country(Profile(PROFILE), label=asked) == "Other"
    assert country(Profile(PROFILE), label=asked.replace("Other", "Other and explain")) is None


@pytest.mark.parametrize("at", [{"section": said} for said in (
    "Non-U.S. Citizens Only", "For foreign nationals", "Second citizenship", "Additional citizenship",
    "Country of birth", "Father", "Visa holders")] + [{"sublabel": "Second citizenship"}])
def test_other_is_never_said_where_a_heading_or_a_note_changes_the_question(at):
    for plain in ("Export Control", "Application Questions 1 of 2"):
        assert answer(LAM, "select", COUNTRIES, company="Lam Research", section=plain) == "Other"
    assert answer(LAM, "select", COUNTRIES, company="Lam Research", **at) is None


@pytest.mark.parametrize("extra", ["Prefer not to say", "Domestic", "Estados Unidos", "Puerto Rico"])
def test_other_is_not_taken_beside_a_choice_that_may_be_a_citizens(extra):
    assert country(Profile(PROFILE), options=[*COUNTRIES, extra]) is None

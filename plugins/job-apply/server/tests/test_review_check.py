"""review_check: what the desk looks over before it sends an application by itself. Each rule alone, on a page as the
form reader hands it over (no browser)."""

import json
import time
from dataclasses import replace

import pytest

from job_apply import review_check as rc
from job_apply.config import Profile
from job_apply.formjs import Unopened

JOB = {"company": "Example Fab", "title": "Equipment Technician", "url": "https://jobs.example.com/apply"}


def prof(**changes) -> Profile:
    data = {
        "personal": {"first_name": "Sam", "last_name": "Rivera", "email": "sam.rivera@example.com",
                     "phone": "480-555-0123",
                     "address": {"line1": "100 W Main St", "city": "Chandler", "state": "AZ", "postal_code": "85225",
                                 "country": "United States"}},
        "documents": {"resume": "/made/up/Sam_Rivera_Resume.pdf"},
        "work_authorization": {"authorized_to_work": True, "requires_sponsorship": False, "us_citizen": True},
        "education": {"highest_degree": "Associate's Degree",
                      "degrees_earned": [{"level": "high_school"}, {"level": "associate", "field": "Electronics"}]},
        "work_history": [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"},
                         {"title": "Assembler", "company": "Beta Works", "start": "2018-06", "end": "2021-02"}],
        "education_history": [{"school": "Mesa Community College", "degree": "Associate of Applied Science",
                               "start": 2016, "end": 2018}],
        "eeo": {"gender": "Decline to self-identify"},
        "answers": [{"match": "^how many years of soldering", "answer": "4",
                     "question": "How many years of soldering experience do you have?"}],
    }
    data.update(changes)
    return Profile(data)


def box(label, value, kind="text", **kw):
    return {"id": kw.pop("id", label), "label": label, "kind": kind, "value": value, "required": True, **kw}


def looks(*fields, mine=None, **kw):
    """`mine`: what the desk put in a box, by its id (a plain value: given so, and shown so right after)."""
    put = {k: v if v is None or isinstance(v, rc.Put) else rc.Put(v, v) for k, v in (mine or {}).items()}
    return [look for _, look in rc.boxes({"fields": list(fields)}, kw.pop("prof", None) or prof(), JOB, mine=put, **kw)]


def codes(*fields, **kw):
    return [look.code for look in looks(*fields, **kw)]


# ---------------------------------------------------------------------------------------------------- the boxes
@pytest.mark.parametrize("label, value, kind", [
    ("First name", "Sam", "text"), ("Last name", "RIVERA", "text"), ("Email", "sam.rivera@example.com", "text"),
    ("Phone", "(480) 555-0123", "text"), ("Phone number", "+1 480 555 0123", "text"),
    ("Zip code", "85225-1234", "text"), ("Address line 1", "100 West Main Street", "text"),
    ("City", "Chandler", "text"), ("State", "Arizona", "select"), ("Country", "United States of America", "select"),
    ("Are you legally authorized to work in the United States?", "Yes", "radio_group"),
    ("Will you now or in the future require sponsorship?", "No", "radio_group"),
    ("How many years of soldering experience do you have?", "4", "text"),
    ("Gender", "I don't wish to answer", "select"),
])
def test_a_required_box_showing_the_profiles_answer_is_nothing_to_look_at(label, value, kind):
    assert looks(box(label, value, kind)) == []


@pytest.mark.parametrize("label, value, kind", [
    ("Last name", "1729", "text"),  # (Northrop's, live, Dec 23 2026: a number typed into the last name)
    ("Phone", "480-555-0199", "text"), ("City", "Tucson", "text"), ("State", "Nevada", "select"),
    ("Will you now or in the future require sponsorship?", "Yes", "radio_group"),
    ("How many years of soldering experience do you have?", "14", "text"),
])
@pytest.mark.parametrize("required", [True, False])
def test_a_box_showing_another_answer_than_the_profiles_is_said_required_or_not(label, value, kind, required):
    [look] = looks({**box(label, value, kind), "required": required})
    assert look.code == "other_answer" and look.label and look.shows == value and look.yours
    whose = "the answer you gave before" if "soldering" in label else "your profile's answer"  # (answers.yaml's)
    assert look.said() == f"\u201c{look.label}\u201d showed \u201c{value}\u201d; {whose} is \u201c{look.yours}\u201d"


# Five Below's own label, live, Dec 25 2026: the words of two boxes run together by the site
CITY = ('City: Enter the name of your city or town only. ", "apply.label.countryFields.state": "State: Select your '
        'state from the list.')


@pytest.mark.parametrize("label, value, kind", [
    (CITY, "Chandler", "text"), (CITY, "CHANDLER", "text"),
    ("Address Line 1 (Street Address): Enter your house number and street name only. Don't include your city, state, "
     "or ZIP code.", "100 W Main St", "text"),
    ("State: Select your state from the list, or the province you live in if you are outside the country.", "Arizona",
     "select"),
    ("Postal Code: Enter your 5-digit ZIP code. Your state decides which jobs you see.", "85225", "text")])
def test_a_box_whose_first_words_ask_for_what_it_shows_has_a_source(label, value, kind):
    assert looks(box(label, value, kind, section="You are applying for -")) == []


@pytest.mark.parametrize("label, value", [
    (CITY, "Tempe"), (CITY, "Chandler Heights"),
    ("City: where your last employer was, and its state.", "Chandler"),
    ("City: the city or town and state you were born in.", "Chandler"),
    ("City: your emergency contact's city, state and ZIP code.", "Chandler"),
    ("City: the city and state your parent or guardian lives in.", "Chandler"),
    ("City: the city and state a witness or a friend of yours lives in.", "Chandler"),
    ("City: the city, state and county of the store you want to work at.", "Chandler"),
    ("City: the city and state of the plant you are applying to.", "Chandler"),
    ("City: the city and state on your driver's license.", "Chandler"),
    ("City: Enter the city, state where the incident happened.", "Chandler"),
    ("State: Select the state that issued your license, and its city.", "Arizona"),
    ("Hometown trivia: which city and state made the first microchip?", "Chandler")])
def test_a_box_that_shows_another_or_goes_on_to_ask_of_another_has_none(label, value):
    """(Never the profile's by its first words where the rest asks for another person's, or another thing's.)"""
    assert codes(box(label, value)) != []


@pytest.mark.parametrize("shown", ["+1", "US +1", "United States (+1)", "United States of America (+1)",
                                   "\U0001f1fa\U0001f1f8 (+1) United States of America"])
def test_a_phones_dial_code_list_on_the_code_of_the_persons_own_number_is_right(shown):
    """Oracle's required list for the number's country code is labelled "Phone Number" too, on the site's "+1": 21 of 21
    saved pages (Macy's, Mayo Clinic, AutoZone, Fry's, Station Casinos), each held for it."""
    code = box("Phone Number", shown, "combobox", id="c", search=True)
    assert looks(code, box("Phone Number", "480-555-0123", id="n", sublabel="Phone Number")) == []
    assert looks({**code, "search": False}) == [] == looks({**code, "kind": "select"})


@pytest.mark.parametrize("shown", ["+52", "MX +52", "Mexico (+52)", "United Kingdom (+44)", "Canada (+1)"])
@pytest.mark.parametrize("required", [True, False])
def test_a_phones_dial_code_list_on_another_code_is_said(shown, required):
    """(Canada's is +1 too, and a number of the United States under it is refused for its region.)"""
    code = box("Phone Number", shown, "combobox", search=True, required=required)
    [look] = looks(code)
    assert look.code == "other_answer" and look.shows == shown and look.yours


def test_the_dial_code_that_is_right_is_the_persons_own_numbers():
    code = box("Phone Number", "+1", "combobox", search=True)
    at = prof().data["personal"]
    for changes, right in (({"phone_country_code": "+52"}, "+52"), ({"phone_country_code": 52}, "+52"),
                           ({"phone": "+52 480-555-0123"}, "+52"), ({"phone": "+1 480-555-0123"}, "+1"),
                           ({"phone": "+14805550123"}, "+1"), ({"phone": "1-480-555-0123"}, "+1")):
        who = prof(personal={**at, **changes})
        assert looks({**code, "value": right}, prof=who) == [], changes
        [look] = looks({**code, "value": "+52" if right == "+1" else "+1"}, prof=who)
        assert look.code == "other_answer", changes
    # (a number run together under a code the profile doesn't give: which digits are its code isn't said)
    assert codes(code, prof=prof(personal={**at, "phone": "+524805550123"})) == ["no_source"]
    assert codes(box("Phone Number", "+1")) == ["other_answer"]  # (a box typed in: no number of theirs)


@pytest.mark.parametrize("label, value, kind", [
    ("Phone number", "+14805550123", "text"), ("Phone number", "14805550123", "text"),
    ("Phone number", "+1(480)555-0123 ext 45", "text"),
    ("Full name", "Rivera, Sam", "text"), ("Full name", "RIVERA, SAM J.", "text"),
    ("Full name", "Sam J. Rivera", "text"), ("Signature", "Sam J Rivera", "text"),
    ("Current location", "Chandler, AZ, USA", "text"),
    ("Current location", "Chandler, Arizona, United States", "combobox"),
    ("Where are you currently located?", "United States", "select"),
    ("Highest degree", "Associate of Applied Science", "select"),
    ("Highest level of education", "Associate", "listbox"), ("Degree", "A.A.S.", "text"),
    ("Current employer", "Acme Devices, Inc.", "text"),
    ("Graduation date", "05/2018", "text"), ("Graduation year", "2018", "select"),
])
def test_the_profiles_answer_in_another_form_is_nothing_to_look_at(label, value, kind):
    """As a site writes them by itself, from the person's resume or their account there."""
    more = {"experience": {"current_company": "Acme Devices"}}
    assert looks(box(label, value, kind), prof=prof(**more)) == []


@pytest.mark.parametrize("label, value, kind", [
    ("Phone number", "+14805550199", "text"), ("Phone number", "+524805550123", "text"),
    ("Phone number", "+148055501234", "text"),
    ("Full name", "Rivera, Taylor", "text"), ("Full name", "Sam J. Riverton", "text"),
    ("Full name", "Sam Jones Rivera", "text"), ("Full name", "Sam Rivera-Lopez", "text"),
    ("Full name", "Rivera, Sam Jones", "text"),
    ("Current location", "Chandler, OK, USA", "text"), ("Current location", "Tucson, AZ, USA", "text"),
    ("Where are you currently located?", "Mexico", "select"), ("Current location", "United States", "text"),
    ("Highest degree", "Bachelor of Science", "select"), ("Highest level of education", "GED", "listbox"),
    ("Highest degree", "Some associate degree coursework", "select"),
    ("Current employer", "Acme Devices Europe", "text"),
    ("Graduation date", "05/2019", "text"),
])
def test_another_answer_than_the_profiles_is_said_whatever_its_form(label, value, kind):
    more = {"experience": {"current_company": "Acme Devices"}}
    [look] = looks(box(label, value, kind), prof=prof(**more))
    assert look.code == "other_answer" and look.shows == value


def test_a_name_in_another_form_is_held_to_the_profiles_middle_name():
    at = prof().data["personal"]
    who = prof(personal={**at, "middle_name": "James"})
    for right in ("Sam J. Rivera", "Sam James Rivera", "Rivera, Sam James"):
        assert looks(box("Full name", right), prof=who) == [], right
    for wrong in ("Sam T. Rivera", "Sam Jones Rivera"):
        assert codes(box("Full name", wrong), prof=who) == ["other_answer"], wrong


def test_a_number_under_the_us_code_is_not_that_of_a_person_whose_code_is_another():
    who = prof(personal={**prof().data["personal"], "phone_country_code": "+52"})
    assert codes(box("Phone number", "+14805550123"), prof=who) == ["other_answer"]


def test_what_went_in_is_the_same_with_the_countrys_code_run_on_or_a_day_added():
    """What the desk typed, as the box shows it back: said the same without the profile to compare it with."""
    for given, shown in (("480-555-0177", "+14805550177"), ("(480) 555-0177", "14805550177"),
                         ("2021-03", "03/01/2021"), ("2016", "08/2016"), ("2027-01-04", "1/4/2027"),
                         ("2027-01-04", "January 4, 2027"), ("01/04/2027", "Jan 2027")):
        assert looks(box("What else should we know?", shown, id="b"), mine={"b": rc.Put(given, shown)}) == [], shown
    for given, shown in (("2027-01-04", "01/20/2027"), ("2027-01-04", "2027-01-05"), ("01/04/2027", "January 5, 2027"),
                         ("2021-03", "04/01/2021"), ("480-555-0177", "+14805550178")):
        assert codes(box("What else should we know?", shown, id="b"), mine={"b": rc.Put(given, shown)}) \
            == ["changed"], shown


def test_a_required_answer_with_no_source_is_said_and_an_optional_one_is_not():
    shift = box("Which shift do you want?", "Nights", "select")
    [look] = looks(shift)
    assert look.code == "no_source" and look.shows == "Nights"
    assert "isn't from your profile or an answer you gave the desk" in look.said()
    assert looks({**shift, "required": False}) == []


def test_what_the_desk_put_in_is_its_source_while_the_box_still_shows_it():
    """An answer given on the card, or picked from the profile's under the form's own words, is accounted for: until
    the box shows another."""
    shift = box("Which shift do you want?", "Nights (10pm - 6am)", "select", id="b1")
    assert looks(shift, mine={"b1": "Nights (10pm - 6am)"}) == []
    assert looks(shift, mine={"b1": "Nights"}) == []  # (the choice the answer picks, in the list's own words)
    assert codes(shift, mine={"b1": "Days"}) == ["no_source"]
    assert codes(box("Last name", "1729", id="b2"), mine={"b2": "Rivera"}) == ["other_answer"]
    pay = box("Desired pay", "$25.00", id="b3")
    assert looks(pay, mine={"b3": "25"}) == [] and codes(pay, mine={"b3": "20"}) == ["no_source"]


@pytest.mark.parametrize("label, kind, given, shown", [
    # (the site's own writing of what went in: more of it, less, another way to say it)
    ("Preferred location", "combobox", "Chandler", "Chandler, AZ, USA"),
    ("Which shift do you want?", "radio_group", "Yes", "Yes, I can work nights"),
    ("Which shift do you want?", "select", "Nights, 10pm to 6am", "Nights"),
    ("Why do you want this job?", "textarea", "I like it,\nand I live close by.", "I like it, and I live close by"),
    ("Desired pay", "text", "25", "$25.00"), ("Desired pay", "text", "$25 an hour", "25"),
    ("Can you work nights?", "text", "Yes", "Yes, I can"), ("I can lift 50 pounds", "checkbox", "Yes", True),
    ("Which days can you work?", "checkbox_group", ["Monday", "Friday"], ["Friday", "Monday"]),
])
def test_the_sites_own_writing_of_what_went_in_is_nothing_to_look_at(label, kind, given, shown):
    assert looks(box(label, shown, kind, id="b1"), mine={"b1": rc.Put(given, shown)}) == []


@pytest.mark.parametrize("label, kind, given, shown", [
    ("Preferred location", "combobox", "Chandler", "Chattanooga, TN, USA"),
    ("Can you work nights?", "radio_group", "No", "Yes"), ("Desired pay", "text", "25", "2500"),
    ("Why do you want this job?", "textarea", "I like the work and I live close by.", "I like the work"),
    ("When can you work?", "text", "Nights, but never on Sundays", "Nights"),
    ("Can you work nights?", "text", "Yes, but not before June", "Yes"),
    ("I can lift 50 pounds", "checkbox", "No", True),
    ("Which days can you work?", "checkbox_group", ["Monday"], ["Monday", "Sunday"]),
])
def test_another_answer_put_in_the_place_of_the_desks_is_said(label, kind, given, shown):
    """A type-ahead that takes its first suggestion, a list that jumps back: what the box showed right after the fill
    was kept as the desk's own answer, so the check never saw the difference (the review of Dec 23)."""
    [look] = looks(box(label, shown, kind, id="b1"), mine={"b1": rc.Put(given, shown)})
    assert look.code == "changed" and "that went in" in look.said()


# An answer longer than the card shows, given on the card (the site's box takes 130 characters of it, or keeps the first
# of it and puts other words after them)
ESSAY = ("The north one, as it is the nearest to the line I would be working on, and I have used it for years without "
         "any trouble at all. I would rather not have the south one: I was hurt there.")


@pytest.mark.parametrize("shown, end", [
    (ESSAY[:130], "without any trouble at all. I"),
    (ESSAY[:ESSAY.rindex(" I would")], "without any trouble at all."),
    (ESSAY[:100] + " I agree to work for free.", "I agree to work for free."),
    (ESSAY.replace("rather not", "rather"), "I would rather have the south one")])
@pytest.mark.parametrize("required", [True, False])
def test_a_long_answer_is_read_to_its_end(shown, end, required):
    """The first 80 characters, what the card shows of one, are the same: so it went, cut in the middle of a sentence.
    What's said begins where the two part."""
    essay = box("Which gate would you rather use, and why?", ESSAY, "textarea", id="e", required=required)
    assert looks(essay, mine={"e": ESSAY}) == []
    [look] = looks({**essay, "value": shown}, mine={"e": rc.Put(ESSAY, shown)})
    assert look.code == "changed" and end in look.shows and look.shows != look.yours
    assert max(len(look.shows), len(look.yours)) <= rc.SHOWN


def test_a_long_answer_of_the_profiles_that_ends_another_way_is_said_from_there():
    told = "Kept the line's twelve tools up, wrote their maintenance plans and trained the new technicians on them. "
    who = prof(work_history=[{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present",
                              "description": told + "Never led a team."}])
    at = {"section": "Work Experience 1", "required": False}
    row = [box("Company", "Acme Devices", **at), box("Description", told + "Led a team of ten.", "textarea", **at)]
    [look] = looks(*row, prof=who)
    assert look.code == "other_answer"
    assert look.shows.endswith("Led a team of ten.") and look.yours.endswith("Never led a team.")


def test_another_answer_in_a_box_of_the_profiles_is_said_however_close_it_is():
    """A name with a word added is another name, a street with another number another street."""
    [look] = looks(box("Last name", "Rivera Lopez", id="b1"), mine={"b1": rc.Put("Rivera", "Rivera Lopez")})
    assert look.code == "changed" and look.shows == "Rivera Lopez" and look.yours == "Rivera"
    assert codes(box("City", "Chandler Heights", id="b1"), mine={"b1": rc.Put("Chandler", "Chandler Heights")}) \
        == ["changed"]


def test_an_answer_thats_never_kept_is_accounted_for_without_being_said():
    number = box("Driver's license number", "D1234567", id="b1")
    assert looks(number, mine={"b1": None}) == []
    [look] = looks(number)
    assert look.code == "no_source" and look.shows == "" and "D1234567" not in look.said()


def test_what_the_person_changed_by_hand_is_theirs():
    assert looks(box("Last name", "Rivera-Diaz", id="b1"), theirs=["b1"]) == []


def test_an_empty_choice_the_desk_couldnt_read_the_question_of_is_said():
    """Nothing says whether it's required, so it may be (SCREEN SPE USA's ten, live, Dec 24 2026)."""
    for kind, empty in (("radio_group", ""), ("checkbox_group", []), ("select", "Select..."), ("combobox", None)):
        assert codes(box("", empty, kind, id="q", required=False)) == ["unnamed"], kind
    assert codes(box("", "", "radio_group", id="q"), theirs={"q"}) == []
    assert codes(box("", "", "radio_group", id="q", aside=True)) == []
    assert codes(box("", "", "radio_group", id="q", disabled=True)) == []
    assert codes(box("Shift", "", "radio_group", required=False)) == []
    assert codes(box("", "", "text", id="q", required=False)) == []


def test_a_site_first_choice_no_one_chose_is_said():
    """"Language of Application: German", the site's own (Infineon's, live, Dec 23 2026)."""
    assert codes(box("Language of application", "German", "select")) == ["no_source"]
    assert codes(box("Language of application", "Select one", "select")) == []  # (nothing chosen: _left_empty's)


@pytest.mark.parametrize("extra", [{"aside": True}, {"disabled": True}, {"kind": "password"}])
def test_a_box_thats_not_the_applications_to_answer_is_left_out(extra):
    assert looks({**box("Which shift do you want?", "Nights", "select"), **extra}) == []


def test_a_county_the_site_drew_and_a_box_it_only_shows_are_not_said():
    assert looks(box("County", "Maricopa", "select")) == []
    assert looks(box("Requisition", "JR-1042", readonly=True)) == []


def test_an_attestation_the_desk_would_tick_itself_is_its_own():
    truth = box("I certify that my answers are true and complete", True, "checkbox")
    assert codes(truth) == ["no_source"]
    assert codes(truth, attests=lambda f: f["label"].startswith("I certify")) == []


# ------------------------------------------------------------------------------------- what's never agreed to
@pytest.mark.parametrize("field, why", [
    (box("I agree to receive text messages about future opportunities", True, "checkbox"), "texts or calls"),
    (box("Sign me up for job alerts", True, "checkbox", required=False), "job alerts"),
    (box("Do you agree to binding arbitration of any dispute?", "Yes", "radio_group"), "arbitration"),
    (box("Join our talent community?", "Yes, sign me up", "select"), "a sign-up"),
    # (in the words of SuccessFactors' account form, ticked by the site at five employers, and of Oracle's last step,
    # live, Dec 23 2026)
    (box("Hear more about career opportunities", True, "checkbox", required=False), "job opportunities sent"),
    (box("Notification:", True, "checkbox", required=False), "messages or a sign-up"),
    (box("I agree to receive updates about new job opportunities.", True, "checkbox", required=False),
     "emails or updates"),
    (box("I agree with the terms and agree to receive messages from Example Resorts.", True, "checkbox"),
     "an email or a message"),
    (box("Would you like to receive emails about future opportunities?", "true", "radio_group", required=False),
     "an email or a message"),
    # (a choice that isn't called a yes)
    (box("Text message alerts", "On", "select", required=False), "texts or calls"),
    (box("Text me about new jobs", "Sign me up", "radio_group", required=False), "texts or calls"),
    (box("Join our Talent Community", "Sure, add me", "select", required=False), "a sign-up"),
    (box("How may we contact you about other jobs?", "Text message and email", "select", required=False),
     "texts or calls"),
])
def test_a_consent_the_site_ticked_that_the_desk_never_gives_is_said(field, why):
    [look] = looks(field)
    assert look.code == "consent" and look.why == why
    chose = field["value"] if str(field["value"]).lower() not in ("true", "on") else ""
    assert look.shows == chose
    how = f"set to \u201c{chose}\u201d" if chose else "ticked"
    assert f"was already {how} on the page, not by the desk: it " in look.said()
    assert why not in look.said() or why in ("arbitration", "job alerts", "texts or calls")  # (not the rule's name)
    assert looks(field, mine={field["id"]: field["value"]}, theirs={field["id"]}) == []  # (their own yes)
    # (one the desk gave from the profile or from memory isn't accounted for: it was never the desk's to give)
    assert [look.code for look in looks(field, mine={field["id"]: field["value"]})] in ([], ["consent"])


@pytest.mark.parametrize("field", [
    box("Sign me up for job alerts", False, "checkbox", required=False),
    box("Do you agree to receive text messages?", "No", "radio_group", required=False),
    *(box("Text message alerts", said, "select", required=False) for said in (
        "Off", "None", "Never", "No, thank you", "Not now", "Do not contact me", "I'd rather not", "Opt out", "false",
        "I decline", "Please don't text me", "N/A")),
    # (agrees to nothing: ticked by the site at three employers, live, Dec 23 2026)
    box("Save my answers for future applications", True, "checkbox", required=False),
    # (another question's answer: how they heard of the job, the kind of a phone given under words about texts)
    box("How did you hear about us? (a job alert, a friend ...)", "A friend", "select", required=False),
    box("Phone type", "Mobile", "select", required=False, section="By giving your number you agree to text messages."),
])
def test_a_consent_left_off_or_refused_is_nothing(field):
    assert looks(field) == []


TEXTS = "Example Fab may send you recurring automated text messages about jobs. Message and data rates may apply."
COURT = ("Any dispute arising out of my application will be decided by binding arbitration, and I waive my right to a "
         "jury trial and to bring a class action.")


@pytest.mark.parametrize("label, value, kind", [
    ("I agree", True, "checkbox"), ("Yes", True, "checkbox"), ("I understand and accept", True, "checkbox"),
    ("I have read and agree to the terms above", True, "checkbox"), ("Do you agree?", "I agree", "radio_group"),
    ("Do you agree to the statement above?", "Yes", "select")])
@pytest.mark.parametrize("above, why", [(TEXTS, "texts or calls"), (COURT, "arbitration"),
                                        ("Get notified when a job like this opens.", "messages or a sign-up")])
@pytest.mark.parametrize("given", ["around", "words_before"])
def test_an_agreement_that_says_no_more_is_read_with_the_words_above_it(label, value, kind, above, why, given):
    if label == "Do you agree?":
        label = "I agree"  # (a lone choice, named as its box)
    [look] = looks(box(label, value, kind, required=False, **{given: above}))
    assert (look.code, look.why) == ("consent", why)
    assert looks(box(label, value, kind, required=False, **{given: "Our privacy notice says how we use your data."})
                 ) == []
    # (and a box that says itself what it agrees to is read by that)
    assert looks(box("Save my answers", value, kind, required=False, words_before=above)) == []


def test_a_bare_agreement_the_site_ticked_is_said_where_what_it_agrees_to_isnt_known():
    [look] = looks(box("I agree", True, "checkbox", required=False))
    assert look.said() == ("\u201cI agree\u201d was already ticked on the page, not by the desk: it agrees to "
                           "something the desk can't make out")
    assert looks(box("I agree", False, "checkbox", required=False)) == []
    statement = box("I have read and understand the statement above", True, "checkbox")
    assert codes(statement) == ["consent"]
    assert codes(statement, attests=lambda f: True) == []  # (one the desk ticks itself, by its own words)
    assert codes(statement, mine={statement["id"]: True}) == []


# ---------------------------------------------------------------------------------- jobs and schools, in blocks
@pytest.mark.parametrize("label, section", [
    ("On Call", "Shift Preference"), ("On-call", "Types of work"), ("Call Center", "Areas of interest"),
    ("Customer calls", "Skills"), ("Hospitality/Partners", "Department"),
    ("I am willing to take call", "Availability")])
def test_a_shift_or_a_skill_the_site_kept_is_no_sign_up(label, section):
    assert looks(box(label, True, "checkbox", section=section, required=False)) == []


@pytest.mark.parametrize("label", ["Notification:", "Call me", "Text me", "I consent to calls at the number I gave",
                                   "Receive texts", "Alerts"])
def test_a_ticks_few_words_that_send_or_agree_are_still_a_sign_up(label):
    assert codes(box(label, True, "checkbox", required=False)) == ["consent"]


def job_block(n, company, title, start="03/2021", **kw):
    where = f"Work Experience {n}"
    return [box("Job Title", title, section=where, id=f"t{n}"), box("Company", company, section=where, id=f"c{n}"),
            box("From", start, section=where, id=f"f{n}")]


def test_a_block_of_the_profiles_jobs_is_read_by_its_employer_not_its_place():
    first, second = job_block(1, "Beta Works", "Assembler", "06/2018"), job_block(2, "Acme Devices", "Technician")
    assert looks(*first, *second) == []
    wrong = job_block(1, "Beta Works", "Shift Lead", "06/2018")
    assert codes(*wrong, *second) == ["other_answer"]


def test_a_job_or_a_school_the_profile_doesnt_have_is_said_once():
    """A block the site's own reading of a resume made up, or an earlier application's: one thing to look at, by its
    employer, not one for each of its boxes."""
    [look] = looks(*job_block(1, "Acme Devices", "Technician"), *job_block(3, "Someone Else Inc", "Manager"))
    assert look.code == "entry" and look.shows == "Someone Else Inc"
    [look] = looks(box("School or University", "Harvard University", section="Education 1"))
    assert look.code == "entry" and look.shows == "Harvard University"


@pytest.mark.parametrize("company, start, school, first, last", [
    ("Acme Devices Corporation", "03/01/2021", "The Mesa Community College", "08/2016", "05/2018"),
    ("The Acme Devices Group, Inc.", "2021-03-01", "Mesa Community College", "01/2016", "2018"),
    ("ACME DEVICES LLC", "March 1, 2021", "MESA COMMUNITY COLLEGE", "August 2016", "May 2018")])
def test_a_block_that_words_the_profiles_entry_its_own_way_is_right(company, start, school, first, last):
    """From the person's own resume, as the site read it: "Acme Devices Corporation" from "03/01/2021", and a school
    with the months the profile doesn't give."""
    at = {"section": "Education 1"}
    assert looks(*job_block(1, company, "Technician", start), box("School or University", school, **at),
                 box("From", first, id="s", **at), box("To (Actual or Expected)", last, id="e", **at)) == []


@pytest.mark.parametrize("company, start", [("Acme Devices Europe", "03/01/2021"), ("Acme Devices Inc", "04/01/2021"),
                                            ("Acme Devices Inc", "03/2020")])
def test_a_block_with_another_employer_or_another_date_is_said(company, start):
    assert codes(*job_block(1, company, "Technician", start)) == ["other_answer"]


@pytest.mark.parametrize("degree, right, wrong", [
    ("Associate of Applied Science", ["Associate's Degree", "Associates", "AAS", "Associate (AA/AAS)"],
     ["Bachelor's Degree", "Associate of Arts", "Associate degree in progress"]),
    # (a BSEE names a field: not this profile's, which says none)
    ("Bachelor of Science", ["Bachelor's Degree", "BS", "B.S.", "Bachelor's (BA/BS)"],
     ["Bachelor of Arts", "Master of Science", "Some bachelor's coursework", "BSEE"]),
    ("GED", ["GED", "High School Diploma or GED", "High School"], ["High School Diploma", "Associate's Degree"]),
])
def test_a_degree_the_profile_doesnt_have_is_said(degree, right, wrong):
    """The rule the check is for: never overstate (nor a diploma for a GED, a degree for one under way, or a Bachelor
    of Arts for one of Science)."""
    at = {"section": "Education 1"}
    school = box("School or University", "Mesa Community College", **at)
    who = prof(education_history=[{"school": "Mesa Community College", "degree": degree, "start": 2016, "end": 2018}])
    for shown in right:
        assert looks(school, box("Degree", shown, "select", **at), prof=who) == [], shown
    for shown in wrong:
        [look] = looks(school, box("Degree", shown, "select", **at), prof=who)
        assert look.code == "other_answer" and look.shows == shown


# ------------------------------------- jobs and schools the site read from the resume, in rows it doesn't number
def test_some_college_in_a_list_whose_choices_arent_read_is_the_profiles():
    """The words setup writes, "Some college (no degree)", for a list's "Some College" (Michaels' Phenom)."""
    some = prof(education_history=[{"school": "Mesa Community College", "degree": "Some college (no degree)"}])

    def row(degree):
        return [box("School or University", "Mesa Community College", section="Education :"),
                box("Degree", degree, "listbox", section="Education :")]
    assert looks(*row("Some College (\u00b1 13 years)"), prof=some) == looks(*row("Some College"), prof=some) == []
    assert codes(*row("Some High School"), prof=some) == codes(*row("Associate's Degree"), prof=some) == [
        "other_answer"]


def test_a_degree_of_another_level_in_a_list_typed_in_to_search_it_is_said():
    level = {"kind": "combobox", "search": True, "required": False}
    assert codes(box("Highest level of education", "Bachelor's Degree", **level)) == ["other_answer"]
    assert codes(box("Highest level of education", "Associate's Degree", **level)) == []
    assert codes(box("Highest level of education", "Certificate", **level)) == []  # (no level to compare)


def test_the_persons_number_under_another_countrys_code_is_said():
    assert codes(box("Phone", "+44 480 555 0123")) == ["other_answer"]
    for right in ("+1 480 555 0123", "+1480-555-0123", "480 555 0123"):
        assert looks(box("Phone", right)) == [], right
    mexican = prof(personal={**prof().data["personal"], "phone": "+52 480-555-0123"})
    assert codes(box("Phone", "+44 480 555 0123"), prof=mexican) == ["other_answer"]


OFF = {"required": False}  # (optional: only an answer that isn't the profile's is said)


def rows(*boxes):
    """A form's boxes as they come, each (label, value) with its kind, its section and the like in a dict after them."""
    return [box(label, value, id=f"r{n}", **{"required": label.endswith("*"), **(more[0] if more else {})})
            for n, (label, value, *more) in enumerate(boxes)]


def phenom(*jobs, schools=()):
    """Phenom's two sections (Panera's, live, Dec 23 2026): a job still held has no To, and each tick for that comes
    after every row."""
    work, school = {"section": "Work experience :"}, {"section": "Education :"}
    out = []
    for title, company, place, start, end in jobs:
        out += [("Job title*", title, work), ("Company*", company, work), ("Location", place, work),
                ("From*", start, work), *([("To*", end, work)] if end else []),
                ("Role description", "", {**work, "kind": "textarea"})]
    for name, degree, start, end in schools:
        out += [("School or University*", name, school), ("Degree*", degree, {**school, "kind": "select"}),
                ("Field of study", "", {**school, "kind": "select"}), ("Overall result (GPA)", "", school),
                ("From", start, school), ("To (Actual or Expected)", end, school)]
    out += [("I currently work here", not end, {**work, "kind": "checkbox"}) for *_, end in jobs]
    return rows(*out)


ACME, BETA = ("Technician", "Acme Devices", "", "03/2021", ""), ("Assembler", "Beta Works", "", "06/2018", "02/2021")
MESA = ("Mesa Community College", "Associate's Degree (\u00b1 14 years)", "2016", "2018")
MONTHS = {"kind": "select", "options": "Choose... Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()}


def cornerstone(company="Acme Devices", title="Technician", start="03/2021"):
    """Cornerstone's rows, under no heading the form reader sees (Matheson's and Linde's, live, Dec 23 2026)."""
    return [("Company*", company), ("Job Title*", title), ("Start Date", start), ("End Date", ""),
            ("Responsibilities / Key Accomplishments", "", {"kind": "textarea"}),
            ("Institution*", "Mesa Community College"), ("Degree *", "", {"kind": "select"}), ("Area of Study*", "")]


def ukg(company="Acme Devices", month="Mar", year="2021", to=("", "")):
    """UKG's one row of each, open (Nikon's, UCT's and Desert Financial's, live, Dec 23 2026)."""
    return [("Job Title*", "Technician"), ("Company / Organization*", company), ("Location", ""),
            ("Month*", month, MONTHS), ("Year (YYYY)*", year, {"sublabel": "From year"}),
            ("To month", to[0], MONTHS), ("To year", to[1]),
            ("School Name*", "Mesa Community College", {"kind": "combobox"}),
            ("Level of Education / Degree*", "Associate of Applied Science", {"kind": "combobox"}),
            ("Major", "", {"kind": "select"}), ("Minor", "", {"kind": "select"}),
            ("From month", "", {**MONTHS, "section": "From"}), ("From year", "", {"section": "From"}),
            ("To month", "Jan", {**MONTHS, "section": "To"}), ("To year", "2018", {"section": "To"})]


@pytest.mark.parametrize("page", [
    phenom(ACME, BETA, schools=[MESA]), phenom(BETA, ACME, schools=[MESA]), rows(*cornerstone()), rows(*ukg()),
    # (Michaels': each row's dates under a heading of their own; the Venetian's: under none, its jobs under "Experience
    # Data")
    rows(("Job title*", "Technician", {"section": "Work Experience:"}),
         ("Company*", "Acme Devices", {"section": "Work Experience:"}),
         ("From*", "03/2021", {"section": "Date Range", "kind": "combobox"}),
         ("Job title*", "Assembler", {"section": "Work Experience:"}),
         ("Company*", "Beta Works", {"section": "Work Experience:"}),
         ("From*", "06/2018", {"section": "Date Range", "kind": "combobox"}),
         ("To*", "02/2021", {"section": "Date Range", "kind": "combobox"}),
         ("School or University*", "Mesa Community College", {"section": "Education:"}),
         ("From*", "01/2016", {"section": "Date Range", "kind": "combobox"}),
         ("To*", "01/2018", {"section": "Date Range", "kind": "combobox"})),
    rows(("Job Title*", "Assembler", {"section": "Experience Data"}),
         ("Company Name*", "Beta Works", {"section": "Experience Data"}), ("Start Date*", "06/2018"),
         ("End Date*", "02/2021"), ("Job Title*", "Technician", {"section": "Experience Data"}),
         ("Company Name*", "Acme Devices", {"section": "Experience Data"}), ("Start Date*", "03/2021")),
], ids=["phenom", "phenom-other-order", "cornerstone", "ukg", "michaels", "venetian"])
def test_the_rows_a_site_read_from_the_resume_are_right_where_they_are_the_profiles(page):
    """Phenom, Cornerstone and UKG fill the person's jobs and schools in from their resume, in blocks without a number:
    six of the 27 employers whose review page was reached on Dec 23 2026 waited for them alone."""
    assert looks(*page) == []


@pytest.mark.parametrize("section", ["Employment History", ""])
@pytest.mark.parametrize("theirs", ["Supervisor", "Immediate Supervisor Information", "Current Manager"])
def test_a_supervisors_part_within_a_row_doesnt_end_the_row(section, theirs):
    """The form reader gives a supervisor's name and phone among a job's own boxes a part of their own: the row's dates
    after them are still that job's."""
    at, them = {"section": section}, {"section": theirs, **OFF}
    page = [("Job Title*", "Technician", at), ("Company*", "Acme Devices", at), ("Name", "", them), ("Phone", "", them),
            ("Start Date*", "03/2021", at)]
    assert looks(*rows(*page)) == []
    [look] = looks(*rows(*page[:-1], ("Start Date*", "03/2019", at)))
    assert (look.code, look.shows, look.yours) == ("other_answer", "03/2019", "03/2021")
    # (a reference's part is no job's: what comes after it is in no row)
    assert codes(*rows(*page[:2], ("Name", "", {**them, "section": "References"}), page[-1])) == ["no_source"]


def test_a_row_the_site_got_wrong_is_said_by_the_box_that_is_wrong():
    [look] = looks(*phenom(ACME, ("Assembler", "Beta Works", "", "03/2021", "02/2021")))
    # (its own job's start, not the start of the job in the row before, which it shows)
    assert (look.code, look.label, look.shows, look.yours) == ("other_answer", "From", "03/2021", "06/2018")
    [look] = looks(*phenom(("Shift Lead", *ACME[1:]), BETA))
    assert (look.code, look.shows, look.yours) == ("other_answer", "Shift Lead", "Technician")
    [look] = looks(*rows(*ukg(month="Apr")))
    assert (look.code, look.label, look.shows) == ("other_answer", "Month", "Apr")
    [look] = looks(*rows(*ukg(year="2019")))
    assert (look.code, look.shows, look.yours) == ("other_answer", "2019", "2021")
    wrong = phenom(ACME, schools=[(MESA[0], "Bachelor's Degree (\u00b1 16 years)", *MESA[2:])])
    [look] = looks(*wrong)
    assert look.code == "other_answer" and look.shows.startswith("Bachelor's")


@pytest.mark.parametrize("ends, said", [
    ([("To", "12/2026", OFF)], ["12/2026"]), ([("End Date", "12/01/2026", OFF)], ["12/01/2026"]),
    ([("To", "December 2026", OFF)], ["December 2026"]), ([("End Date*", "2026-12-24")], ["2026-12-24"]),
    ([("To", "12", {"sublabel": "Month", **OFF}), ("To", "2026", {"sublabel": "Year", **OFF})], ["12", "2026"]),
    ([("End date month", "Dec", {**MONTHS, **OFF}), ("End date year", "2026", OFF)], ["Dec", "2026"]),
    ([("To", "Present", OFF)], []), ([("To*", "Current")], []), ([("To", "", OFF)], []),
])
def test_an_end_on_a_job_the_profile_says_is_still_held_is_said(ends, said):
    """UKG read the resume's "Present" as this month: each application there would have gone in with the person's own
    job over (Nikon's, UCT's and Desert Financial's, live, Dec 23 2026)."""
    where = {"section": "Work Experience 1"}
    numbered = [(label, value, {**(more[0] if more else {}), **where}) for label, value, *more in ends]
    found = looks(*job_block(1, "Acme Devices", "Technician"), *rows(*numbered))
    assert [(look.code, look.shows, look.yours) for look in found] == [("other_answer", x, "present") for x in said]


def test_an_end_the_site_read_into_a_row_it_doesnt_number_is_said_too():
    found = looks(*rows(*ukg(to=("Dec", "2026"))))
    assert [(look.label, look.shows, look.yours) for look in found] == [("To month", "Dec", "present"),
                                                                        ("To year", "2026", "present")]
    now = ("Technician", "Acme Devices", "Phoenix, AZ", "03/2021", "12/2026")  # (Panera's Phenom, live, the same day)
    [look] = looks(*phenom(now, BETA))
    assert (look.label, look.shows, look.yours) == ("To", "12/2026", "present")


def test_a_job_that_has_ended_shown_as_still_held_is_said():
    [look] = looks(*phenom(ACME, (*BETA[:4], "Present")))
    assert (look.code, look.label, look.shows, look.yours) == ("other_answer", "To", "Present", "02/2021")


def test_a_school_still_attended_may_show_when_it_is_to_end_but_not_that_it_has():
    """Workday's "To (Actual or Expected)"."""
    who = prof(education_history=[{"school": "Mesa Community College", "degree": "Associate of Applied Science",
                                   "start": 2024, "end": "present"}])
    school = box("School or University", "Mesa Community College", section="Education 1")
    for shown, said in (("2098", []), ("05/2098", []), ("Present", []), ("2019", ["other_answer"]),
                        ("05/2019", ["other_answer"])):
        end = {**box("To (Actual or Expected)", shown, section="Education 1"), **OFF}
        assert codes(school, end, prof=who) == said, shown


@pytest.mark.parametrize("page, shows, label", [
    (phenom(ACME, ("Manager", "Someone Else Inc", "Tempe, AZ", "01/2015", "05/2018")), "Someone Else Inc",
     "Work experience"),
    (phenom(ACME, schools=[MESA, ("Harvard University", MESA[1], "2010", "2014")]), "Harvard University", "Education"),
    (rows(*cornerstone(company="Someone Else Inc")), "Someone Else Inc", "Company"),
    (rows(*ukg(company="Someone Else Inc")), "Someone Else Inc", "Company / Organization"),
])
def test_a_row_that_is_none_of_the_profiles_is_said_once(page, shows, label):
    [look] = looks(*page)
    assert (look.code, look.shows, look.label) == ("entry", shows, label)


@pytest.mark.parametrize("other", ["Acme Devices Europe", "Acme"])
def test_two_employers_never_lean_on_the_same_job(other):
    """The profile's Acme Devices is the row's that has its very name, whichever comes first: the other row's dates
    aren't checked against it, however alike the names."""
    mine, theirs = [[("Job title*", "Technician"), ("Company*", name), ("From*", "03/2021"), ("To*", "")]
                    for name in ("Acme Devices", other)]
    assert looks(*rows(*mine)) == []
    for page in (mine + theirs, theirs + mine):
        [look] = looks(*rows(*page))
        assert (look.code, look.label, look.shows) == ("entry", "Company", other)
    assert looks(*rows(*mine, *mine)) == []  # (the same job twice is the same job)


@pytest.mark.parametrize("page, wrong", [
    # (the dates before the employer; a date in two boxes that say only which part of it they take, twice a row)
    (lambda year: [("From*", "03/2021"), ("To*", ""), ("Employer*", "Acme Devices"), ("Position*", "Technician"),
                   ("From*", f"06/{year}"), ("To*", "02/2021"), ("Employer*", "Beta Works"),
                   ("Position*", "Assembler")], "06/2017"),
    (lambda year: [("Employer*", "Beta Works"), ("Position*", "Assembler"), ("Month*", "Jun", MONTHS),
                   ("Year*", year), ("Month*", "Feb", MONTHS), ("Year*", "2021")], "2017"),
])
def test_a_rows_dates_are_its_own_however_they_are_laid_out(page, wrong):
    under = {"section": "Employment History"}
    right, off = [[(label, value, {**(more[0] if more else {}), **under}) for label, value, *more in page(year)]
                  for year in ("2018", "2017")]
    assert looks(*rows(*right)) == []
    [look] = looks(*rows(*off))
    assert (look.code, look.shows, look.yours) == ("other_answer", wrong, "2018" if wrong == "2017" else "06/2018")


def test_dates_the_form_doesnt_say_whose_they_are_are_said():
    """An availability's start date after a job's boxes and another question, and dates before the first row of a form
    that gives its rows no heading: never taken for that job's, however alike."""
    assert codes(*rows(("Company*", "Acme Devices"), ("Job Title*", "Technician"),
                       ("Are you authorized to work in the United States?*", "Yes", {"kind": "select"}),
                       ("Start Date*", "03/2021"))) == ["no_source"]
    assert codes(*rows(("From*", "03/2021"), ("Employer*", "Beta Works"), ("Job Title*", "Assembler"),
                       ("From*", "06/2018"))) == ["no_source", "no_source"]


def test_a_job_twice_at_one_employer_is_read_as_the_one_the_row_shows():
    """The person's two jobs at one employer, listed in the other order."""
    again = {"work_history": [{"title": "Lead Technician", "company": "Acme Devices", "start": "2021-03",
                               "end": "present"},
                              {"title": "Technician", "company": "Acme Devices", "start": "2018-06", "end": "2021-02"}]}
    first = ("Technician", "Acme Devices", "", "06/2018", "02/2021")
    now = ("Lead Technician", "Acme Devices", "", "03/2021", "")
    assert looks(*phenom(first, now), prof=prof(**again)) == []
    assert codes(*phenom(first, (*now[:3], "03/2020", "")), prof=prof(**again)) == ["other_answer"]
    assert looks(*job_block(1, "Acme Devices", "Technician", "06/2018"),
                 *job_block(2, "Acme Devices", "Lead Technician"), prof=prof(**again)) == []


def test_the_ticks_for_the_jobs_still_held_are_right_where_they_are_as_many():
    """Michaels' Phenom: every row's "I currently work here" in one required group, named "Date Range"."""
    ticks = ("Date Range*", ["I currently work here"], {"kind": "checkbox_group", "section": "Work Experience:",
                                                        "options": ["I currently work here"] * 2})
    now = [("Job title*", "Technician"), ("Company*", "Acme Devices"), ("From*", "03/2021"), ("To*", "")]
    then = [("Job title*", "Assembler"), ("Company*", "Beta Works"), ("From*", "06/2018"), ("To*", "02/2021")]
    assert looks(*rows(*now, *then, ticks)) == []
    assert codes(*rows(*now, *then, (ticks[0], ticks[1] * 2, ticks[2]))) == ["no_source"]
    assert codes(*rows(*then, ticks)) == ["no_source"] == codes(*rows(*now, *then[:3], ("To*", ""), ticks))
    assert codes(*rows(*now, ("Which shifts?*", ["Nights"], {"kind": "checkbox_group", "options": ["Days", "Nights"]}))
                 ) == ["no_source"]


def test_a_row_the_person_named_on_the_card_leaves_the_sites_own_boxes_to_look_at():
    """A row whose employer the person gave the desk is theirs; what the site put in its other boxes isn't."""
    page = phenom(ACME, ("Test answer", "Test answer", "", "05/2010", "06/2011"))
    given = {f["id"]: f["value"] for f in page if f["value"] == "Test answer"}
    assert [(look.code, look.label) for look in looks(*page, mine=given)] == [("no_source", "From"),
                                                                              ("no_source", "To")]


@pytest.mark.parametrize("page", [
    # (no row of a job or a school: a title before a name, the job applied for, someone else's employer, a bare degree)
    rows(("Title", "Mr.", {"kind": "select"}), ("First name*", "Sam")),
    rows(("Position", "Field Service Technician"), ("City*", "Chandler")),
    rows(("Company", "Someone Else Inc", {"section": "Emergency contact"}),
         ("Title", "Manager", {"section": "Emergency contact"})),
    rows(("Company", "Someone Else Inc")),
    rows(("Company", "Example Fab"), ("Location", "Chandler, AZ"), ("Position", "Equipment Technician")),
])
def test_an_optional_box_that_is_no_row_of_theirs_is_left_alone(page):
    assert looks(*page) == []


# ------------------------------------------------------------------------------------------------ the resume
def test_a_resume_kept_from_before_is_said_and_the_profiles_own_is_not():
    where = {"kind": "file", "id": "r"}
    assert looks({**box("Resume/CV", "Sam_Rivera_Resume.pdf"), **where}) == []
    [look] = looks({**box("Resume/CV", "old-resume-2019.pdf"), **where})
    assert look.code == "resume" and "old-resume-2019.pdf" in look.said()
    [look] = looks({**box("Resume/CV", "uploaded"), **where})  # (the site doesn't say which)
    assert look.code == "resume" and "uploaded" not in look.said()
    ours = {"r": rc.Put("/made/up/Sam_Rivera_Resume.pdf", "uploaded")}
    assert looks({**box("Resume/CV", "uploaded"), **where}, mine=ours) == []  # (the desk's upload, said so)


def test_the_file_a_site_shows_is_read_by_its_name_after_the_desks_upload_too():
    """A site that keeps the resume of an earlier application over the one just sent up."""
    kept = {**box("Resume/CV", "old-resume-2019.pdf"), "kind": "file", "id": "r"}
    [look] = looks(kept, mine={"r": rc.Put("/made/up/Sam_Rivera_Resume.pdf", "old-resume-2019.pdf")})
    assert look.code == "resume" and look.shows == "old-resume-2019.pdf"


def test_a_thing_to_look_at_says_the_question_and_whose_answer_it_is():
    """The review of its words: a question asked at the end of a paragraph, a date that isn't in the profile, a file
    with no name, and the review page's own lines."""
    asks = ("All Micron sites must observe U.S. export control rules that control information by where you were born. "
            "Are you a citizen of any of these countries? (Cuba, Iran)")
    [look] = looks({**box(asks, "No", "radio_group")})
    assert look.label == "Are you a citizen of any of these countries"
    [look] = looks(box("Describe the last piece of semiconductor equipment you repaired in a clean room and how",
                       "It ran"))
    assert look.label == "Describe the last piece of semiconductor equipment you repaired in a clean\u2026"
    [look] = looks(box("Today's Date", "01/02/2020"))
    assert "; today is \u201c" in look.said()
    assert rc.Look("resume", "Upload Resume").said() == (
        "\u201cUpload Resume\u201d held a file the site kept from before")
    assert rc.Look("review_page", why="the review page shows a job to 11/2023; the profile's end 02/2021").said() == (
        "the review page showed a job to 11/2023; your profile's end 02/2021")


def test_the_desks_upload_in_the_sites_words_for_it_is_the_desks():
    """A number, "copy" or the person's name put to the name of the file the desk put up, or its size after it. One in a
    box the desk put nothing in goes by its own name; and an optional box's file is said too, where it's another's."""
    up = {**box("Resume/CV", ""), "kind": "file", "id": "r"}
    for name in ("Sam Rivera Resume (1).pdf", "Sam_Rivera_Resume.pdf (18 KB)", "Rivera_Sam_Rivera_Resume.pdf",
                 "Delete document Sam_Rivera_Resume.pdf"):
        assert codes({**up, "value": name}, mine={"r": name}) == [], name
    for name in ("taylor-other.pdf", "old resume #2.pdf", "taylor.txt", "IMG_2041.jpg"):
        assert codes({**up, "value": name}, mine={"r": name}) == ["resume"], name
    letter = {**up, "label": "Cover letter", "required": False}
    assert codes({**letter, "value": "taylor-cover-letter.pdf Remove"}) == ["no_source"]
    assert codes({**letter, "value": "uploaded"}) == [] and codes({**letter, "value": ""}) == []


def test_a_high_schools_diploma_is_a_high_school_diploma():
    """A profile that names its school's degree "Diploma" alone: the desk picks "High School Diploma" for it. A trade
    school's is another."""
    page = "Review Education Education 1 School or University {0} Degree High School Diploma From 2016 To 2020 Submit"
    for school, wrong in (("Example High School", 0), ("Example Trade Institute", 1)):
        prof = {"education_history": [{"school": school, "degree": "Diploma", "start": "2016", "end": "2020"}]}
        assert len(list(rc.page_findings(page.format(school), rc.profile_values(prof)))) == wrong, school


def test_a_thing_to_look_at_says_where_it_is():
    """A form with three From boxes, each of a Month and a Year part, on a page the application has gone on from."""
    where = {"section": "Work Experience 1", "sublabel": "Year"}
    [look] = looks(box("Company", "Acme Devices", section="Work Experience 1", id="c"),
                   box("From", "2015", id="f", **where))
    assert look.said() == ("\u201cFrom (Year)\u201d (under \u201cWork Experience 1\u201d) showed \u201c2015\u201d; "
                           "your profile's answer is \u201c2021\u201d")
    there = replace(look, page="My {odd} Experience")
    assert there.said("My {odd} Experience") == look.said() == there.said()
    assert there.said("Review").startswith("on \u201cMy (odd) Experience\u201d, \u201cFrom (Year)\u201d (under "
                                           "\u201cWork Experience 1\u201d) showed \u201c2015\u201d; your")


def test_a_document_in_the_jobs_own_folder_is_the_desks(tmp_path):
    (tmp_path / "Sam_Rivera_Cover_Letter.pdf").write_bytes(b"%PDF-1.4")
    found = rc.own_files(prof(), {**JOB, "folder": str(tmp_path)})
    assert found == {"sam_rivera_resume.pdf", "sam_rivera_cover_letter.pdf"}


RESUME = {"id": "r", "kind": "file", "label": "Resume/CV", "value": ""}


@pytest.mark.parametrize("data, text, asked", [
    ({"fields": [RESUME]}, "", False),
    ({"fields": [{**RESUME, "value": "Sam_Rivera_Resume.pdf"}]}, "", True),
    ({"fields": [{**RESUME, "label": "Transcript"}]}, "", None),
    ({"fields": [{**RESUME, "label": "Attach a file"}]}, "Upload your resume (PDF, DOC)", False),
    # (no box drawn, its button alone: Knight-Swift's, live, Dec 23 2026)
    ({"fields": [], "actions": [{"text": "Add Resume*"}]}, "", False),
    ({"fields": [], "actions": [{"text": "Submit application"}]}, "Thank you for your resume", None),
])
def test_whether_a_page_asks_for_a_resume_and_has_one(data, text, asked):
    assert rc.resume_asked(data, text) is asked


# ------------------------------------------------------------------------------------- what the page's words say
@pytest.mark.parametrize("text", [
    # as they stood on three employers' pages, live, Dec 23 2026
    "By applying to this job and providing your mobile number, you are agreeing to receive an initial text, which you "
    "will have the ability to opt out of upon receipt.",
    "By providing your telephone number you agree to receive these text messages.",
    "By submitting, you agree to be contacted by a virtual recruiter via phone, text, or email about this role.",
    "By clicking Submit, you agree that any dispute will be resolved by binding arbitration.",
    "By continuing, you consent to receive marketing emails from us.",
    "By submitting this application you agree to join our talent community.",
])
def test_an_agreement_given_by_applying_is_read_in_the_pages_words(text):
    assert rc.applying_agrees(f"Review your application.\n{text}\nSubmit") == text


@pytest.mark.parametrize("text", [
    "",
    "By submitting this application, you certify that your answers are true and complete.",
    "By clicking Submit, you agree to our Terms of Use and Privacy Policy.",
    # (that box's own to answer, not applying's)
    "By selecting yes, I consent to Example Transport contacting me via text message regarding job opportunities.",
    # (a banner's button, never pressed)
    "By clicking Continue to Site, you are agreeing to our Terms of Use, including important waivers.",
    "By continuing to use this site you agree to receive marketing cookies.",
    "We send text messages to applicants who ask for them.",
    # (the site's terms and privacy notice, whatever they name)
    "By submitting this application, you agree to our Privacy Policy, which covers marketing and cookies.",
    "If you apply, you accept our Terms of Use and consent to receive communications electronically.",
    # (an agreement taken back, or only offered; a code's text; the mail that says the application came)
    "You may withdraw your consent to text messages at any time by sending us an email.",
    "When you apply, you can also join our Talent Community.",
    "By entering your phone number, you will receive a verification code by text message.",
    "When you submit your application, we will send you an email to confirm it.",
    # (a self-identification form's note, Screen's, and a privacy notice's list, IGT's: live, Dec 23 2026)
    "Completion of this form is voluntary and will not affect the terms or conditions of your employment.",
    "We may collect the following types of personal data when you apply for a job opening:\n"
    "Contact information including postal address.\nProfessional references, and non-compete agreements.",
    # (an answer given false, and what it brings)
    "I understand that if I provide false information, my employment may be terminated at any time.",
])
def test_words_that_agree_to_nothing_more_are_left_alone(text):
    assert rc.applying_agrees(text) == ""


@pytest.mark.parametrize("text", [
    "I agree to receive recurring automated text messages by submitting this application.",
    "You consent to receive SMS messages from Example Fab by providing your mobile number.",
    "Submitting this application constitutes your consent to receive text messages from Example Fab.",
    "Submission of this application means you agree to receive marketing emails and text messages.",
    "Your submission of this application is your agreement to binding arbitration.",
    "If you submit this application, you agree to resolve any dispute by binding arbitration.",
    "Upon submission you agree to receive automated calls.",
    "By hitting Submit, you agree to receive text messages from us.",
    "By creating an account, I agree to receive job alerts.",
    # Station Casinos' (Oracle's), and Wells Fargo's account form (Workday's), live, Dec 23 2026: what applying does of
    # itself, in words that ask for no agreement, too
    "By providing us your personal email and/or cell number, you affirmatively and expressly consent to receiving "
    "periodic communications from the Company.",
    "You also acknowledge that when you apply for a job with Example Bank, that you will be automatically placed into "
    "the Example Bank Talent Community for the region where that job is based.",
    "By submitting your application, you will be added to our talent community.",
    "By applying, you'll receive job alerts and news from Example Fab.",
    "Example Fab will send you text messages about jobs if you submit this application.",
    "Clicking \u201cSubmit Application\u201d signs you up for our talent community.",
])
def test_an_agreement_given_by_applying_is_read_however_its_put(text):
    said = rc.applying_agrees(f"Review your application.\n{text}\nSubmit")
    assert said and said.rstrip("\u2026") in text


def test_what_applying_agrees_to_is_read_on_the_lines_after_its_comma_or_colon():
    said = "you agree to receive text messages about jobs."
    assert rc.applying_agrees(f"By submitting this application,\n\n{said}") == f"By submitting this application, {said}"
    under = "By submitting this application, you agree to the following:"
    items = ["Example Fab may keep your answers", "Example Fab may send you automated text messages about jobs"]
    assert rc.applying_agrees("\n".join([under, *items])) == f"{under} {items[1]}"
    # (the list ends where a blank line does)
    assert rc.applying_agrees(f"{under}\n{items[0]}\n\nWe never ask for automated text messages.") == ""
    # (the sentence before it says to what)
    texts = "Example Fab may send you text messages about jobs. By providing your phone number you opt in."
    assert rc.applying_agrees(texts) == texts
    assert rc.applying_agrees(texts.replace("text messages about jobs", "an answer")) == ""


RELEASE = ("I authorize the references listed herein to release any information concerning my previous employment, and "
           "release all parties from all liability for any damage that may result from furnishing same.")
FORUM = "I agree that arbitration is the final, exclusive and required forum for all employment-related disputes."


@pytest.mark.parametrize("signed", [
    box("Full Name", "Sam Rivera"), box("Typed signature", "Sam Rivera"), box("Applicant's initials", "SR"),
    box("Type your full name", "Sam Rivera"), box("Name", "Sam Rivera", section="Electronic Signature"),
    # (a tick the desk gives by its own words, which never read those above it)
    box("I certify that my answers are true, and I agree to the statements above", True, "checkbox"),
])
@pytest.mark.parametrize("statement", [RELEASE, FORUM, "I waive my right to a jury trial.",
                                       "I understand that my employment will be at-will."])
def test_a_statement_in_the_persons_name_is_agreed_to_by_the_signature_under_it(signed, statement):
    """American Express' last step (Oracle's, live, Dec 23 2026): its statements, no box to tick, and "Full Name" typed
    under them, which signs them."""
    page = f"E-Signature\n\nI certify that my answers are true. {statement}\n\n{signed['label']}\nSubmit"
    said = rc.applying_agrees(page, [signed])
    assert said and said.rstrip("\u2026") in statement
    unsigned = {**signed, "value": False if signed["value"] is True else ""}
    assert rc.applying_agrees(page, [unsigned]) == rc.applying_agrees(page) == ""


def test_a_name_that_signs_nothing_and_a_statement_under_the_signature_agree_to_nothing():
    name = box("Full Name", "Sam Rivera")
    assert rc.applying_agrees(f"Your details\nFull Name\n\n{FORUM}", [name]) == ""
    assert rc.applying_agrees(f"{FORUM}\nFull Name", [name]) == ""  # (no signature: the person's name alone)
    assert rc.applying_agrees(f"E-Signature\nFull Name\nSubmit\n\n{FORUM}", [name]) == ""
    assert rc.applying_agrees(f"E-Signature\n{FORUM}\nFull Name", [{**name, "aside": True}]) == ""
    # (Edward Jones' and TJX's review pages, live: the person answered each on its card)
    assert rc.applying_agrees(f"Arbitration agreement\n{FORUM}\nI agree\nSubmit") == ""


@pytest.mark.parametrize("line", ["{0}", "{0} Marketing Communications"])
def test_a_tick_left_off_above_a_signature_isnt_signed(line):
    """Oracle's, live: its ticks stand above the signature on the same page, one on a line with its link."""
    tick = box("I agree to receive marketing communications", False, "checkbox", required=False)
    page = f"{line.format(tick['label'])}\nE-Signature\nI certify that my answers are true.\nFull Name\nSubmit"
    assert rc.applying_agrees(page, [tick, box("Full Name", "Sam Rivera")]) == ""


def test_applying_agrees_to_the_statements_before_it_where_it_says_so():
    """Qorvo's account form (SuccessFactors', live, Dec 23 2026): "By submitting my application, I certify that I have
    read ... all terms of the foregoing Applicant Certification", which waives the person's claims."""
    waived = "I hereby waive any and all rights and claims I may have regarding the employer."
    page = (f"Background Verification:\n\nThe employer checks references. {waived}\n\nI-9 Documentation:\n\nI also "
            "understand that I will be required to provide proof of identity.\n\nBy submitting my application, I "
            "certify that I have read, fully understand, and accept {0}.\n\nQuestions")
    assert rc.applying_agrees(page.format("all terms of the foregoing Applicant Certification")) == waived
    assert rc.applying_agrees(page.format("the privacy notice")) == ""
    # (and what a paragraph that begins so goes on to say)
    assert rc.applying_agrees(f"By submitting this, I authorize a check of my references. {waived}") == waived


def test_a_right_waived_is_the_one_said():
    texts, court = "agree to receive text messages.", "agree to binding arbitration of any dispute."
    page = f"By providing your phone number, you {texts}\nBy submitting this application, you {court}"
    assert rc.applying_agrees(page) == f"By submitting this application, you {court}"


SIGNED = box("Signature", "Sam Rivera")
TERMS_TICK = box("Yes, I have read and consent to the terms and conditions", True, "checkbox")


@pytest.mark.parametrize("signed", [SIGNED, TERMS_TICK])
@pytest.mark.parametrize("statement", [
    "You and Example Fab agree that any dispute arising out of your application or employment will be decided by final "
    "and binding arbitration and not by a court or jury.",
    "Any claim arising out of the application process shall be resolved exclusively by final and binding arbitration.",
    "The applicant agrees that any dispute will be decided by binding arbitration.",
    "Applicant waives the right to take part in any class action.", "You release Example Fab from all liability.",
    "Both you and Example Fab waive the right to a trial by jury.", "You understand that employment here is at will.",
    "You agree to receive automated text messages about this and other jobs at the number you gave.",
    "An arbitrator will decide all disputes.", "I am bound by the Arbitration Agreement."])
def test_a_signed_statement_is_read_whoever_it_speaks_of(signed, statement):
    """The desk ticks a box that consents to "the terms" by the box's own words, and most agreements to arbitrate say
    "you and the company", or "any dispute shall be" (the review of the look's page rules)."""
    page = f"Terms and Conditions\n{statement}\n{signed['label']}\nSubmit"
    assert rc.applying_agrees(page, [signed]) == statement
    assert rc.applying_agrees(page) == ""


@pytest.mark.parametrize("line", [
    "Our Terms of Use hold an arbitration clause, and our privacy notice says who hears a complaint.",
    "If you agree to receive text messages, tell the recruiter.", "Do you waive your right to a jury trial?",
    "You may be asked to agree to binding arbitration if you are hired.", "Jury duty leave must be submitted to HR.",
    "Benefits claims must be filed within 30 days.",
    # (Randstad's terms of use, live: which court hears a dispute, over "I have read and agree to the terms")
    "Users waive any and all objections or defenses against such jurisdiction and venue."])
def test_a_right_only_named_over_a_signature_is_not_given_up(line):
    assert rc.applying_agrees(f"{line}\nSignature\nSubmit", [SIGNED]) == ""


@pytest.mark.parametrize("text, told", [
    # (Marriott's, Oracle's, live, run 8537: its second sentence is about texts)
    ("By submitting your application and/or providing Personal Data, you understand that it may be transferred to the "
     "United States. You also acknowledge that Example Hotels will use Personal Data to communicate with you regarding "
     "your application via email, SMS, and other channels.", "You also acknowledge"),
    ("By submitting this application, you agree to our Terms of Use. You also agree to receive text messages about "
     "jobs.", "You also agree"),
    ("By submitting this application, you agree to our Terms of Use. You will receive text messages about jobs.",
     "You will receive"),
    ("By submitting this application, you agree to the following terms. Any dispute will be resolved by binding "
     "arbitration.", "Any dispute"),
    ("By submitting this application, I certify that my answers are true.\nI agree to binding arbitration of any "
     "dispute.", "I agree to binding"),
    ("By submitting this application, you agree to our terms.\n\nYou further agree to receive text messages.",
     "You further agree"),
    ("By submitting this application, you agree to the following:\n\nMy answers are true.\n\nExample Fab may call my "
     "schools.\n\nMy file is kept a year.\n\nI will receive text messages about jobs.", "I will receive"),
    ("By clicking Submit, I agree to the terms and conditions below.\n\nTerms and Conditions\n\nOne.\n\nTwo.\n\nThree."
     "\n\nI waive my right to a jury trial.", "I waive"),
    # (Edwards Vacuum's STATEMENT OF AGREEMENT, SuccessFactors', live: nothing on its page is a signature's box)
    ("I am submitting this application for employment with Example Fab and understand what that means.\nI certify that "
     "I have read the instructions.\nI understand that Example Fab may share it.\nI authorize it to look into my "
     "history.\nI hereby release and discharge each of the above from any liability associated with such inquiries.",
     "I hereby release"),
])
def test_what_applying_agrees_to_goes_on_in_the_words_after_it(text, told):
    said = rc.applying_agrees(f"{text}\nSubmit")
    assert said.startswith(told) and said.rstrip("\u2026") in text


def test_words_further_on_than_a_statement_goes_are_not_its_own():
    head = "By submitting this application, you agree to our Terms of Use."
    between = "Equal opportunity\nExample Fab hires everyone.\nReasonable accommodation\nCall us about it."
    assert rc.applying_agrees(f"{head}\n{between}\nI agree to receive text messages about jobs.") == ""
    # (nor what another's words say will come, in a paragraph of their own)
    assert rc.applying_agrees(f"{head}\nYou will receive text messages about jobs if you join.") == ""


@pytest.mark.parametrize("name", [
    box("Name", "Sam Rivera", section="Applicant's Certification and Agreement"),
    box("Your name", "Sam Rivera", section="Acknowledgment"), box("Applicant Name", "Sam Rivera",
                                                                section="Certification"),
    box("Print Name", "Sam Rivera"), box("Sign", "Sam Rivera"),
    box("Electronic signature (type full legal name)", "Sam Rivera", "textarea")])
def test_a_name_typed_under_a_certification_signs_it(name):
    page = f"{name.get('section') or 'Statement'}\n{FORUM}\n{name['label']}\nSubmit"
    assert rc.applying_agrees(page, [name]) == FORUM
    assert rc.applying_agrees(page, [{**name, "value": ""}]) == ""


def test_a_name_that_is_not_under_a_certification_signs_nothing():
    for section in ("Work Authorization", "Your details", None):
        name = box("Name", "Sam Rivera", section=section)
        assert rc.applying_agrees(f"{section}\n{FORUM}\nName\nSubmit", [name]) == "", section


@pytest.mark.parametrize("text", [
    "Submitting your application adds you to our talent community.",
    "Please note that submitting your application enters you into our Talent Community.",
    "Submitting this form enrolls you in our Talent Community.",
    "We will add you to our Talent Community when you apply.",
    "When you apply, we add your profile to our talent network.",
    "All applicants are added to our Talent Community and receive job alerts.",
    "Submission constitutes acceptance of our Mutual Arbitration Agreement.",
    "Your application constitutes your agreement to binding arbitration.",
    "As a condition of applying, you agree to arbitrate all disputes.",
    "By applying, you agree to receive calls from us, our affiliates and partners."])
def test_what_applying_does_is_read_in_the_third_person_too(text):
    said = rc.applying_agrees(f"Review your application.\n{text}\nSubmit")
    assert said and said in text


@pytest.mark.parametrize("text", [
    "When applying for a job with Example Fab, we will never contact you via text message or WhatsApp.",
    "If you apply for a job with us, you will never be contacted by text message or asked for payment.",
    "You will not be added to our talent community by submitting this application.",
    "Submitting this application does not sign you up for job alerts.",
    "Please note that by applying you are not opting in to text messages.",
    "By applying, you do not agree to receive marketing messages.",
    "I certify that I am not bound by any non-compete, non-solicitation or other agreement.",
    "I understand that signing this form does not waive any of my rights under the law.",
    "I understand that Example Fab does not require arbitration."])
def test_words_that_say_nothing_is_agreed_to_are_not_read_as_agreeing(text):
    """A posting's fraud warning, a certificate that nothing binds them: said as what applying agrees to, the card told
    the person the reverse of the page (the review of the look's page rules)."""
    assert rc.applying_agrees(f"{text}\nSignature\nSubmit", [SIGNED]) == rc.applying_agrees(text) == ""


@pytest.mark.parametrize("text", [
    "By applying, you agree that we will not call you at night, and you agree to binding arbitration.",
    "I agree that I will not take part in any class action.", "I agree not to hold Example Fab liable for any damages.",
    "By submitting you accept that we never sell your data but may send you text messages about jobs."])
def test_a_no_in_one_clause_takes_nothing_from_another_nor_from_a_waiver(text):
    assert rc.applying_agrees(f"{text}\nSignature\nSubmit", [SIGNED])


BY_YES = "By selecting Yes, I agree to receive text messages from Example Fab about my application."
ALERTS = "I agree to receive automated text messages about future jobs. Message and data rates may apply."


@pytest.mark.parametrize("page, question", [
    (f"{BY_YES}\nSMS Consent\nYes\nNo", box("SMS Consent", "No", "select", options=["Yes", "No"])),
    (f"SMS Consent\n{BY_YES}\nYes\nNo", box("SMS Consent", "No", "radio_group", options=["Yes", "No"])),
    (f"Text messages\n{ALERTS}\n Yes", box("Yes", False, "checkbox")),
    (f"SMS updates\n\n{ALERTS}\n\n Yes No\n", box("SMS updates", "No", "radio_group", options=["Yes", "No"])),
    (f"{ALERTS}\nText me about jobs", box("Text me about jobs", None, "radio_group", options=["Yes", "No"])),
])
@pytest.mark.parametrize("signed", [SIGNED, box("I certify that the above statements are true", True, "checkbox")])
def test_a_sign_up_answered_no_isnt_agreed_to_by_the_signature_under_it(page, question, signed):
    """A one-page form's "SMS Consent": No, with what a Yes would agree to in a paragraph of its own: every such
    application waited, "applying agrees to more" (the review of the look's page rules)."""
    text = f"{page}\n{signed['label']}\nSubmit"
    assert rc.applying_agrees(text, [question, signed]) == ""
    # (another question's No, a line that is no question's, and a right given up are still what's signed)
    assert rc.applying_agrees(f"{ALERTS}\n{signed['label']}\n{text}", [question, signed])
    waived = "I agree to binding arbitration of any dispute."
    assert rc.applying_agrees(text.replace(ALERTS, waived).replace(BY_YES, waived), [question, signed]) == waived


TEXTING = ("By clicking the \u2018I agree\u2019 button below, you are consenting to Texting or automated calling with "
           "Example Fab.")
GIVING = "By giving my mobile number and applying, I agree to receive text messages from Example Fab about its jobs."


@pytest.mark.parametrize("field", [
    {"label": GIVING, "kind": "checkbox", "value": False},
    {"label": GIVING + " *", "kind": "radio_group", "options": ["Yes", "No"], "value": "No"},
    {"label": "Text messages", "kind": "radio_group", "options": [GIVING, "No, thank you"], "value": "No, thank you"},
    {"label": "Please choose", "kind": "radio_group", "options": ["I agree", "I do not agree"], "around": GIVING},
    {"label": "I agree", "kind": "checkbox", "value": False, "section": GIVING},
    # (cut by the form reader, as it cuts a long one)
    {"label": GIVING[:60].rsplit(" ", 1)[0] + "\u2026", "kind": "checkbox", "value": False},
])
def test_a_questions_own_words_are_its_answers_not_applyings(field):
    """A box to choose in says what choosing agrees to, and is judged by what's chosen there (boxes): never by its words
    alone, whichever way the person answered."""
    page = f"Communication\n{GIVING}\nI agree\nSubmit"
    assert rc.applying_agrees(page, [{"id": "q", "required": True, **field}]) == ""
    assert rc.applying_agrees(page) == GIVING
    # (another's words, on the same page, are still what applying agrees to)
    other = "By submitting this application, you agree to binding arbitration."
    assert rc.applying_agrees(f"{page}\n{other}", [{"id": "q", **field}]) == other


# One long sentence of a page, as a notice's clauses run on, or words that come with no stop between them
CLAUSES = "that the information on it is complete, that any copy of it is as good as the first, " * 25


@pytest.mark.parametrize("text, told", [
    (f"By submitting this application, I certify {CLAUSES}and I agree to receive text messages about jobs.",
     "By submitting \u2026 I agree to receive text messages about jobs."),
    (f"By submitting this application, you agree to receive text messages about jobs, {CLAUSES}and the rest.",
     "By submitting \u2026 you agree to receive text messages about jobs, that the information"),
    (f"You agree to receive text messages about jobs, {CLAUSES}by submitting this application.",
     "by submitting \u2026 You agree to receive text messages about jobs, that the information"),
    (f"When you apply for a job here, you understand {CLAUSES}and you will be automatically placed into our Talent "
     "Community.", "When you apply \u2026 you will be automatically placed into our Talent Community."),
    # (the right given up is the one said)
    (f"By applying, you agree to receive text messages about jobs, {CLAUSES}and you agree to waive any right to a "
     "trial by jury.", "By applying \u2026 you agree to waive any right to a trial by jury."),
], ids=["at its end", "at its start", "applying last", "done by applying", "a right"])
def test_a_sentence_however_long_is_read_around_its_agreeing_words(text, told):
    """One of 1,614 characters that agreed to texts was skipped, one of 1,479 was read (the review of the look)."""
    assert len(text) > 1500
    said = rc.applying_agrees(f"Review your application\n{text}\nSubmit")
    assert told in said and len(said) <= rc.WHY_SAID


def test_a_long_statement_in_the_persons_name_is_agreed_to_by_the_signature_under_it():
    text = f"I understand {CLAUSES}and I hereby release all parties from all liability.\nTyped signature\nSubmit"
    signed = box("Typed signature", "Sam Rivera")
    assert "release all parties from all liability" in rc.applying_agrees(text, [signed])
    assert rc.applying_agrees(text, [{**signed, "value": ""}]) == ""


@pytest.mark.parametrize("text", [
    f"By submitting this application, I certify {CLAUSES}and I agree to the terms of use and the privacy notice.",
    f"By submitting this application, I certify {CLAUSES}and you may withdraw your consent to text messages.",
    f"By submitting this application, you agree to our terms, {CLAUSES}we text nobody. Sign up for job alerts",
    # (a page's words with no stop between them: its own first and last have nothing to do with each other)
    f"By submitting this application, you agree to our terms {CLAUSES * 2} Sign in Search jobs Job alerts Newsletter",
    # (Grant Thornton's notice, live)
    f"We share it as permitted by law with those who assist in providing our services, and in our marketing, {CLAUSES}",
    f"We share it as permitted by law, {CLAUSES}with those who read it on applying our rules, {CLAUSES}and as you "
    "permit us to in our marketing.",
], ids=["the terms", "a consent taken back", "far apart", "no stops", "others doing", "others doing in the middle"])
def test_a_long_sentence_that_agrees_to_nothing_more_says_nothing(text):
    assert rc.applying_agrees(text) == ""


def test_a_questions_words_in_a_long_line_are_still_its_answers():
    label = "Yes, I agree to receive text messages about other jobs from Example Fab"
    text = f"By submitting this application, I certify {CLAUSES}{label} and that is all of it."
    question = box(label, False, "checkbox")
    assert "text messages" in rc.applying_agrees(text) and rc.applying_agrees(text, [question]) == ""


@pytest.mark.parametrize("read", [
    lambda: rc.named({"fields": []}, "a" * 60_000, prof()),
    lambda: rc.named({"fields": [box("Cover letter", "\u2019" * 60_000, "textarea")]}, "", prof()),
    lambda: rc.applying_agrees("Statement", [box("I accept " + "accept " * 9_000, True, "checkbox")]),
    lambda: rc.applying_agrees("By submitting you agree. " * 2_400),
    lambda: rc.applying_agrees("By applying you agree to receive texts. " * 1_500, [box("Signature", "Sam Rivera")]),
    lambda: rc.applying_agrees("by applying i " + "i " * 30_000),
], ids=["one long word", "one in a box", "a long label", "one sentence again and again", "one that agrees, too",
        "one long sentence"])
def test_no_page_however_odd_holds_the_desk_up(read):
    """Read from every letter of a run of characters without a space, a web address took 2.5 s at 40,000 of them and
    12.5 s at 80,000, the whole desk waiting (the review of the look). Processor time, and far more than any takes."""
    began = time.process_time()
    read()
    assert time.process_time() - began < 2


def test_the_words_of_a_box_to_type_in_are_still_what_giving_it_agrees_to():
    """Linde's, live, Dec 23 2026: the telephone number, typed, is the agreement."""
    said = "By providing your telephone number you agree to receive these text messages."
    phone = box("Phone", "480-555-0123", sublabel=said, around=said, section=said)
    assert rc.applying_agrees(f"Phone\n{said}", [phone]) == said
    # (nor are a section's words a question's in it that asks something else)
    vet = box("Are you a veteran?", "No", kind="radio_group", options=["Yes", "No"], section=said)
    assert rc.applying_agrees(f"Phone\n{said}\nAre you a veteran?", [vet]) == said


def test_a_sign_ups_box_beside_the_application_agrees_to_nothing_by_applying():
    said = "By submitting your email, you agree to receive job alerts from Example Fab."
    alerts = box(said, "", aside=True)
    assert rc.applying_agrees(f"Get job alerts\n{said}", [alerts]) == ""
    assert rc.applying_agrees(f"Get job alerts\n{said}", [{**alerts, "aside": False}]) == said


@pytest.mark.parametrize("text, said", [
    # Edward Jones' consents, each with its own "I agree" button, and its review page, which shows the questions with
    # no box (BrassRing's, live, run 4928): the person has answered each on its card
    (TEXTING, False),
    ("By clicking \u201cI Accept\u201d below, you agree to receive text messages about our jobs.", False),
    ("By selecting 'Yes' below, you consent to receive automated calls.", False),
    # (the application's own send, whatever it's called)
    ("By clicking the button below, you are consenting to texting or automated calling with Example Fab.", True),
    ("By clicking \u201cI agree and submit\u201d below, you agree to receive text messages about our jobs.", True),
    ("By pressing the Submit button below, you consent to receive automated calls.", True),
])
def test_a_button_named_as_a_questions_own_answer_is_not_the_applications(text, said):
    assert rc.applying_agrees(f"Communication Consent\n{text}\nI agree") == (text if said else "")


@pytest.mark.parametrize("text, said", [
    ("By applying, you acknowledge that your application may be reviewed by automated tools.", False),
    ("By submitting your application, you consent to the use of automated employment decision tools.", False),
    ("By applying, you agree that we may read your application through automated means to contact you.", False),
    ("By applying through our text line, you accept our privacy notice.", False),
    ("By applying, you agree that Example Fab may contact you by text.", True),
    ("By applying, you authorize us to call you via an autodialer.", True),
    ("By submitting this form, you consent to be contacted by automated technology.", True),
])
def test_a_channel_is_read_after_the_agreeing_word_and_only_where_it_reaches_the_person(text, said):
    assert rc.applying_agrees(text) == (text if said else "")


@pytest.mark.parametrize("data, text, there", [
    ({"fields": [box("First name", "Sam"), box("Last name", "Rivera")]}, "", True),
    ({"fields": []}, "Name: Sam Rivera", True),
    ({"fields": []}, "RIVERA, SAM", True),
    ({"fields": []}, "Get notified for similar jobs", False),
    ({"fields": [box("Your name", "Sam Rivera", aside=True)]}, "Share this job", False),
    ({"fields": []}, "Samantha Riveras", False),
    # (their email, or their LinkedIn page, holds the name: a job alerts box does too)
    ({"fields": [box("Email", "sam.rivera@example.com")]}, "Signed in as sam.rivera@example.com", False),
    ({"fields": [box("LinkedIn", "https://www.linkedin.com/in/sam-rivera")]}, "", False),
])
def test_whether_the_persons_name_is_on_the_page(data, text, there):
    assert rc.named(data, text, prof()) is there


ACCENTED = {"first_name": "Jos\u00e9", "last_name": "N\u00fa\u00f1ez-Ortiz"}


@pytest.mark.parametrize("shown", ["Jos\u00e9 N\u00fa\u00f1ez-Ortiz", "JOSE NUNEZ-ORTIZ", "Nunez Ortiz, Jose"])
def test_a_name_a_site_shows_without_its_accents_is_the_persons(shown):
    who = prof(personal=ACCENTED)
    assert rc.named({"fields": []}, f"Applicant: {shown}", who) is True
    assert rc.named({"fields": []}, "Applicant: Joss Nez Ortiz", who) is False
    first, last = shown.split(" ", 1) if "," not in shown else ("Jose", "Nunez Ortiz")
    assert looks(box("First Name", first), box("Last Name", last), prof=who) == []
    assert looks(box("First Name", first), mine={"First Name": "Jos\u00e9"}, prof=who) == []


def test_a_profile_without_a_name_has_none_to_look_for():
    assert rc.named({"fields": []}, "", prof(personal={"first_name": "Sam"})) is True


# ------------------------------------------------------------------------------ the review page's words, and Looks
def test_a_review_page_showing_a_degree_the_profile_lacks_is_said():
    """The done line of the design's package 4."""
    page = ("Work Experience 1 Job Title Technician Company Acme Devices From 03/2021 "
            "Education 1 School or University Mesa Community College Degree {} From 2016 To 2018")
    values = rc.profile_values(prof().data)
    assert list(rc.page_findings(page.format("Associate of Applied Science"), values)) == []
    [said] = rc.page_findings(page.format("Bachelor of Science"), values)
    assert "bachelor degree" in said and "associate, high_school" in said


def test_a_degree_beside_a_school_the_profile_gives_none_for_is_said():
    """A school kept with no degree said nothing of its level, so the university's Bachelor's beside it was sent."""
    values = rc.profile_values(prof(education_history=[
        {"school": "Arizona State University", "degree": "Bachelor of Science"},
        {"school": "Mesa Community College", "degree": ""}]).data)
    page = ("Education 1 School or University Arizona State University Degree Bachelor's (BS) "
            "Education 2 School or University Mesa Community College Degree {}")
    for right in ("High School (HS)", "Some college", ""):
        assert list(rc.page_findings(page.format(right), values)) == [], right
    [said] = rc.page_findings(page.format("Bachelor's (BS)"), values)
    assert "bachelor degree" in said and said.endswith("the profile's there: no degree")


TWO_SCHOOLS = [{"school": "Arizona State University", "degree": "Bachelor of Science"},
               {"school": "Mesa Community College", "degree": ""}]


@pytest.mark.parametrize("page", [
    # (a page that puts each degree before its school; one whose last school shows none, before a question)
    "Education Degree Bachelor of Science School Arizona State University School Mesa Community College",
    "Education Degree: Bachelor of Science School: Arizona State University Degree: School: Mesa Community College",
    "Education Degree: No degree School: Mesa Community College Degree: Bachelor of Science School: Arizona State "
    "University",
    "Education School Arizona State University Degree Bachelor of Science School Mesa Community College "
    "Highest Degree: Bachelor's",
    "Education School Arizona State University Degree Bachelor of Science School Mesa Community College "
    "Highest Level of Degree Completed Bachelor's",
    "Education School Arizona State University Degree Bachelor of Science School Mesa Community College "
    "Questions Are you 18 or older? Yes Degree Bachelor's",
])
def test_a_degree_that_is_another_boxs_is_not_the_schools(page):
    assert list(rc.page_findings(page, rc.profile_values(prof(education_history=TWO_SCHOOLS).data))) == []


def test_a_degree_put_before_the_school_that_has_none_is_said():
    page = ("Education Degree: Bachelor of Science School: Mesa Community College "
            "Degree: Bachelor of Science School: Arizona State University")
    [said] = rc.page_findings(page, rc.profile_values(prof(education_history=TWO_SCHOOLS).data))
    assert said.endswith("the profile's there: no degree")


@pytest.mark.parametrize("numbered", [True, False])
def test_a_degree_the_site_put_beside_a_school_with_none_is_said(numbered):
    """Its Degree box needn't be required: the site's reading of the resume put the university's there."""
    who = prof(education_history=TWO_SCHOOLS)

    def rows(degree, **more):
        at = [{"section": f"Education {n}" if numbered else "Education", "phenom": not numbered, "required": False}
              for n in (1, 2)]
        return [box("School or University", "Arizona State University", **at[0]),
                box("Degree", "Bachelor of Science", **at[0]),
                {**box("School or University", "Mesa Community College", **at[1]), "id": "s2"},
                {**box("Degree", degree, **at[1], **more), "id": "d2"}]
    [look] = looks(*rows("BS Electrical Engineering"), prof=who)
    assert look.code == "degree" and "no degree at that school" in look.said()
    for right in ("", "Some college", "High School Diploma"):
        assert looks(*rows(right), prof=who) == [], right
    assert looks(*rows("Bachelor of Science"), prof=who, theirs=["d2"]) == []
    assert looks(*rows("Bachelor of Science"), prof=prof(education_history=[
        *TWO_SCHOOLS, {"school": "Mesa Community College", "degree": "Bachelor of Science"}])) == []


def test_a_row_that_says_neither_whose_job_nor_which_school_is_said():
    """A Phenom form whose headings the desk doesn't know, filled partly: every box of it optional, it was sent so."""
    at = {"section": "Education", "phenom": True, "required": False}
    row = [box("School Attended", "", **at), box("End Date", "05/2018", **at)]
    [look] = looks(*row)
    assert look.code == "row_unnamed" and "End Date" in look.said()
    assert looks(*row, theirs=["End Date"]) == []
    assert not any(k.code == "row_unnamed" for k in looks(
        box("School Attended", "Mesa Community College", **at), box("End Date", "05/2018", **at)))
    # (a box with a heading of its own may be the name; a page that isn't Phenom's is read as it was)
    assert not any(k.code == "row_unnamed" for k in looks(box("Place of learning", "Mesa", **at), row[1]))
    assert not any(k.code == "row_unnamed" for k in looks(*({**f, "phenom": False} for f in row)))


def _business_graduate():
    return prof(education_history=[{"school": "Mesa Community College", "degree": "Bachelor of Science",
                                    "major": "Business Administration", "start": 2016, "end": 2018}])


@pytest.mark.parametrize("kind, more", [("select", {}), ("listbox", {}), ("combobox", {"search": True}),
                                        ("text", {})])
def test_a_degree_in_another_field_on_a_page_is_said(kind, more):
    at = {"section": "Education 1", **more}
    school = box("School or University", "Mesa Community College", section="Education 1")
    who = _business_graduate()
    for right in ("Bachelor of Science in Business Administration", "Bachelor's Degree"):
        assert looks(school, box("Degree", right, kind, **at), prof=who) == [], right
    [look] = looks(school, box("Degree", "Bachelor of Science and Nursing", kind, **at), prof=who)
    assert look.code == "other_answer"


def test_a_review_page_showing_a_degree_in_another_field_is_said():
    page = ("Education 1 School or University Mesa Community College Degree {} From 2016 To 2018")
    values = rc.profile_values(_business_graduate().data)
    for right in ("Bachelor of Science", "Bachelor of Science in Business Administration", "Bachelor's Degree GPA 3.5",
                  "Bachelor of Arts and Sciences"):
        assert list(rc.page_findings(page.format(right), values)) == [], right
    for wrong in ("Bachelor of Science and Nursing", "Bachelor of Arts in Education", "BSN"):
        [said] = rc.page_findings(page.format(wrong), values)
        assert "another field" in said, wrong


def test_one_box_from_and_to_is_read_as_both_ends():
    """"From - To 2015 - 2019" (Panera's and Dutch Bros' Phenom, live, Dec 23 2026) read as a school to 2015."""
    values = rc.profile_values(prof().data)
    assert list(rc.page_findings("Education School Mesa Community College From - To 2016 - 2018", values)) == []
    [said] = rc.page_findings("Education School Mesa Community College From - To 2016 - 2019", values)
    assert "to 2019" in said


def closed(*jobs, school="Mesa Community College Associate of Applied Science, Electronics Graduated May 2018"):
    """UKG's rows as its last page shows them, closed (Nikon's, UCT's and Desert Financial's, live, Dec 23 2026)."""
    said = " ".join(f"{title}, {company}, {company} Chandler, AZ {span} {told}" for title, company, span, told in jobs)
    return (f"Are you willing to relocate? No Work Experience {said} Required field Job Title Company / Organization "
            "Location From Month Choose... Jan Feb Mar Year (YYYY) To Month Choose... Jan Feb Mar Year (YYYY) "
            f"Description Education {school} Required field School Name Level of Education / Degree Major Skills")


def oracle(*jobs):
    """Oracle's one-page form, its rows closed (American Express' and Safeway's, live, Dec 23 2026)."""
    said = " ".join(f"{title} {company} {span}" for title, company, span, _ in jobs)
    return f"Work Experience {said} Add Experience Skills Add your skills."


BUILT = ("Assembler", "Beta Works", "June 2018 - February 2021", "Built boards for a new line, March 2019 - June 2019.")


@pytest.mark.parametrize("page", [closed, oracle])
def test_a_jobs_dates_are_read_where_the_page_shows_them_as_one_span(page):
    """"March 2021 - December 2026" on a job the profile says is still held: the page said nothing of it, as only dates
    after the words From and To were read."""
    told = "Kept the line up. Led the move to Fab 2, May 2023 - July 2023. Trained the Technician team."
    for span in ("March 2021 - Present", "03/2021 \u2013 Present", "Mar 2021 to present", "2021-03 - Current"):
        assert shown(page(("Technician", "Acme Devices", span, told), BUILT)) == [], span
    for span, said in (("March 2021 - December 2026", "to December 2026; the profile's are still held"),
                       ("03/2021 \u2013 12/2026", "to 12/2026; the profile's are still held"),
                       ("April 2021 - Present", "from April 2021; the profile's start 2021-03")):
        assert [f"the review page shows a job {said}"] == shown(page(("Technician", "Acme Devices", span, told), BUILT))
    alone = [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"}]
    [said] = shown(page(("Technician", "Acme Devices", "March 2021 - December 2026", told)), work_history=alone)
    assert "a job to December 2026; the profile's are still held" in said


def test_a_job_that_has_ended_said_to_go_on_is_said_on_the_review_page():
    over = [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "2024-05"}]
    [said] = shown(oracle(("Technician", "Acme Devices", "03/2021 - Present", "")), work_history=over)
    assert "a job to Present; the profile's end 2024-05" in said
    page = "Work experience : Job title Technician Company Acme Devices Location Mesa, AZ, From - To 2021 - {} Skills"
    assert shown(page.format("2024"), work_history=over) == []
    [said] = shown(page.format("Present"), work_history=over)
    assert "a job to Present; the profile's end 2024-05" in said


@pytest.mark.parametrize("told", [
    # (what a person says of their work, under no label that says it is that)
    "Worked with the Acme Devices team on Line 4, March 2022 - June 2022.",
    "Technician of the Year, chosen by the plant. Led a trial, March 2022 - June 2022.",
    "May 2022 - June 2022: ran the night shift. Built the Beta Works line from March 2022 to June 2022."])
def test_a_span_in_the_words_of_a_job_is_not_the_jobs_own(told):
    assert shown(closed(("Technician", "Acme Devices", "March 2021 - Present", told), BUILT)) == []


def test_a_span_outside_the_jobs_and_the_schools_says_nothing():
    for text in ("Open March 2022 - June 2022", "Skills Assembler Beta Works March 2022 - June 2022"):
        assert shown(f"{text} {closed(('Technician', 'Acme Devices', 'March 2021 - Present', ''))}") == []
        assert shown(f"{closed(('Technician', 'Acme Devices', 'March 2021 - Present', ''))} {text}") == []


def workday(*jobs, schools=(("Mesa Community College", "Associate of Applied Science", "2016", "2018"),)):
    """Workday's review page in the words of the real ones (Onto's, TJX's and Banner Health's, Dec 23 2026)."""
    said = ["Review My Information Legal Name Sam Rivera Address 1 Main St My Experience Work Experience"]
    for n, (title, company, since, until, told) in enumerate(jobs, 1):
        said += [f"Work Experience {n} Job Title {title} Company {company} Location Chandler, AZ I currently work here",
                 f"{'No' if until else 'Yes'} From {since}", f"To {until}" if until else "", f"Role Description {told}"]
    said += ["Education"]
    for n, (school, degree, since, until) in enumerate(schools, 1):
        said += [f"Education {n} School or University {school} Degree {degree} Field of Study Electronics",
                 f"Overall Result (GPA) No Response From {since} To (Actual or Expected) {until}"]
    return " ".join([*said, "Languages No Response Skills Resume/CV resume.pdf Application Questions Are you 18? Yes",
                     "Review Submit"])


def shown(text, **over):
    return list(rc.page_findings(text, rc.profile_values(prof(**over).data)))


JOBS = [("Technician", "Acme Devices", "03/2021", "", "Kept the line up."),
        ("Assembler", "Beta Works", "06/2018", "02/2021", "Built boards.")]


@pytest.mark.parametrize("title, company, told", [
    ("Special Education Assistant", "Acme Devices", "Kept the line up."),
    ("Technician", "Grand Canyon Education", "Kept the line up."),
    ("Director of Education", "Grand Canyon Education", "Education coordinator for new hires. Education and skills."),
    ("Technician", "Acme Devices", "Education coordinator for new hires. From 2019 To 2020 I led it."),
])
def test_the_word_education_in_a_job_doesnt_end_the_work_section(title, company, told):
    """Someone who worked at Grand Canyon Education, or as a Special Education Assistant: the job's dates were read as
    a school's, and every Workday application waited (the review of Dec 23)."""
    work = [{"title": title, "company": company, "start": "2021-03", "end": "present"},
            {"title": "Assembler", "company": "Beta Works", "start": "2018-06", "end": "2021-02"}]
    page = workday((title, company, "03/2021", "", told), JOBS[1])
    assert shown(page, work_history=work) == []
    [said] = shown(page.replace("From 03/2021", "From 03/2009"), work_history=work)
    assert "a job from 03/2009; the profile's start 2021-03" in said
    [said] = shown(page.replace("From 2016", "From 2009"), work_history=work)
    assert "a school from 2009" in said


@pytest.mark.parametrize("dates", [
    {"start_date": "2018-06", "end_date": "2021-02"}, {"from": "2018-06", "to": "2021-02"},
    {"dates": "2018-06 to 2021-02"}, {"dates": "Jun 2018 \u2013 Feb 2021"}, {"start": "2018/06", "end": "2021/02"},
    {"start": "2018.06", "end": "2021.02"}, {"start": "06-2018", "end": "02-2021"},
    {"start": "June 1, 2018", "end": "February 28, 2021"}, {"start": "2018-06-01", "end": "2021-02-28"},
])
def test_the_profiles_dates_are_read_in_every_form_the_desk_fills_from(dates):
    """A past job written with start_date and end_date, or as one span, was called still held on every application."""
    work = [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"},
            {"title": "Assembler", "company": "Beta Works", **dates}]
    assert shown(workday(*JOBS), work_history=work) == []
    [said] = shown(workday(JOBS[0], ("Assembler", "Beta Works", "06/2018", "02/2020", "Built boards.")),
                   work_history=work)
    assert "a job to 02/2020; the profile's end" in said and "still held" not in said


@pytest.mark.parametrize("job, school", [
    ({"end": ""}, {}), ({"end": "a while ago"}, {}), ({"start": ""}, {}), ({}, {"end": "in progress"}),
    ({}, {"end": ""}), ({}, {"end": "Expected May 2019", "start": "last fall"}),
])
def test_a_date_the_profile_doesnt_give_or_that_cant_be_read_says_nothing(job, school):
    work = [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"},
            {"title": "Assembler", "company": "Beta Works", "start": "2018-06", "end": "2021-02", **job}]
    schools = [{"school": "Mesa Community College", "degree": "Associate of Applied Science", "start": "2016",
                "end": "2018", **school}]
    assert shown(workday(*JOBS), work_history=work, education_history=schools) == []


def test_a_school_with_no_dates_keeps_no_other_schools_wrong_date_unsaid():
    """A high school the profile gives no dates for says nothing of its own row, and nothing for the college's."""
    schools = [{"school": "Mesa Community College", "degree": "Associate of Applied Science", "start": 2016,
                "end": 2018}, {"school": "Example High School", "degree": "High School Diploma"}]
    college = ("Mesa Community College", "Associate of Applied Science", "2016", "2018")
    high = ("Example High School", "High School Diploma", "2012", "2016")
    assert shown(workday(*JOBS, schools=(college, high)), education_history=schools) == []
    [said] = shown(workday(*JOBS, schools=((*college[:2], "2010", "2018"), high)), education_history=schools)
    assert "a school from 2010; the profile's start 2016" in said


def test_a_school_still_attended_that_the_review_page_shows_as_over_is_said():
    now = [{"school": "Mesa Community College", "degree": "Associate of Applied Science", "start": "2016",
            "end": "present"}]
    page = workday(*JOBS, schools=[("Mesa Community College", "Associate of Applied Science", "2016", "2098")])
    assert shown(page, education_history=now) == []
    [said] = shown(page.replace("2098", "2018"), education_history=now)
    assert "a school to 2018; the profile's are still attended" in said


PLANT = ("Plant Manager", "Globex", "03/2021", "", "Ran the plant.")
OTHERS = "which isn't in the profile"


@pytest.mark.parametrize("heading", [
    "My Experience",  # (Sysco's Workday: "My Experience My Experience My Experience 1 Job Title Stocker", Dec 23 2026)
    "Employment", "Employment History", "Work History", "WORK HISTORY", "Professional Experience"])
def test_the_jobs_are_read_under_their_sections_other_headings(heading):
    """Sysco's review page heads its jobs "My Experience": a start of 2009 for the profile's 2021 went by (the review
    of Dec 23)."""
    page = workday(*JOBS).replace("Work Experience", heading)
    assert shown(page) == []
    [said] = shown(page.replace("From 03/2021", "From 03/2009"))
    assert "a job from 03/2009; the profile's start 2021-03" in said
    [said] = shown(page.replace("Company Beta Works", "Company Globex"))
    assert f"a job at \u201cGlobex\u201d, {OTHERS}" in said


@pytest.mark.parametrize("words", [
    "My Information My Experience Application Questions Review", "Employment Are you employed at Example Fab now? No",
    "Employment At Will I understand that my employment is at will", "Employment Company policy asks for a check",
    "Do you have experience with pumps? Yes Work History Have you worked here? No"])
def test_the_same_words_that_head_no_jobs_are_no_section(words):
    """A step's name in the progress bar, a question's heading (Edward Jones' "Employment"): the dates and names after
    it aren't a job's."""
    assert shown(f"{words} Shift From 03/2009 To 05/2009 Job Title Plant Manager Company Globex Location Tempe") == []


def dutch(*jobs, schools=(("Mesa Community College", "Associate of Applied Science"),), head="Job title"):
    """Phenom's review page in the words of Dutch Bros' and Panera's (live, Dec 23 2026): the labels first, for no job
    at all, then each job and each school."""
    said = [f"My ExperienceEdit Work Experience {head} Company Location From to When: Role description"]
    said += [f"{head} {title} Company {company} Location Chandler, AZ, From to When: {dates}"
             for title, company, dates in jobs]
    said += ["Education School or University Degree Field of study From to When: Overall result (GPA)"]
    said += [f"School or University {school} Degree {degree}" for school, degree in schools]
    return " ".join([*said, "Skills : Skills : Attachments resume.pdf PreviousSubmit"])


HELD = ("Technician", "Acme Devices", "03/2021 - Present")
ENDED = ("Assembler", "Beta Works", "06/2018 - 02/2021")


def tiles(jobs="Technician Acme Devices 03/2021 - Present", schools="Electronics Mesa Community College 01/2016 - "
          "05/2018"):
    """Oracle's page of tiles, each a job or a school in three lines with no label (American Express' and Safeway's,
    live, run 4928)."""
    return (f"EDUCATION\n\nPlease provide details about your education.\n\n{schools}\n\nAdd Education\nWORK HISTORY\n\n"
            f"Please provide details about your work experience.\n\n{jobs}\n\nAdd Experience\nLICENSES AND "
            "CERTIFICATES\n\nPlease provide details about your licenses.\n\nWelder Globex 01/2010 - 12/2012")


def test_a_row_is_held_to_the_dates_of_the_job_it_names():
    """Safeway's Oracle (live, run 4928) made one tile of two jobs, "Stocker Example Distribution 06/2019 - 04/2022":
    the employer of the job still held with the dates of the one before it, both the profile's, and nothing said."""
    stores = [{"title": "Stocker", "company": "Example Distribution", "start": "2022-05", "end": "present"},
              {"title": "Cashier", "company": "Example Market", "start": "2019-06", "end": "2022-04"}]
    high = [{"school": "Example High School", "degree": "GED"}]
    page = ("Education Please provide details about your education. 0 --> 0 --> GED / High School Diploma Example High "
            "School Add Education Experience Please provide details about your work experience. 0 --> 0 --> Stocker "
            "Example Distribution {} Add Experience Licenses and Certificates")
    said = shown(page.format("06/2019 - 04/2022"), work_history=stores, education_history=high)
    assert said == ["the review page shows a job from 06/2019; the profile's start 2022-05",
                    "the review page shows a job to 04/2022; the profile's are still held"]
    assert shown(page.format("05/2022 - Present"), work_history=stores, education_history=high) == []


@pytest.mark.parametrize("page, said", [
    # (two jobs with their dates swapped; the ended one shown to go on; the one still held with an end before its start)
    (workday(("Technician", "Acme Devices", "06/2018", "02/2021", ""), ("Assembler", "Beta Works", "03/2021", "", "")),
     ["job from 06/2018", "job from 03/2021", "job to 02/2021"]),
    (dutch(HELD, ("Assembler", "Beta Works", "06/2018 - Present")), ["job to Present; the profile's end 2021-02"]),
    (workday(("Technician", "Acme Devices", "03/2021", "02/2021", ""), JOBS[1]), ["job to 02/2021"]),
])
def test_another_jobs_dates_on_a_job_are_said(page, said):
    found = shown(page)
    assert len(found) == len(said) and all(words in line for words, line in zip(said, found))


def test_a_row_that_names_no_job_or_two_of_one_name_is_held_to_any_of_them():
    twice = [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"},
             {"title": "Assembler", "company": "Acme Devices", "start": "2018-06", "end": "2021-02"},
             {"title": "Welder", "company": "Acme", "start": "2015-01", "end": "2016-01"}]
    rows = workday(JOBS[0], ("Assembler", "Acme Devices", "06/2018", "02/2021", ""))
    assert shown(rows, work_history=twice) == []
    # (one's name that is a part of another's is not that one's)
    [said] = shown(rows.replace("06/2018", "01/2015"), work_history=twice)
    assert "from 01/2015; the profile's start 2021-03, 2018-06" in said
    assert shown(workday(("No Response", "No Response", "06/2018", "", ""))) == []


OTHER_JOB, OTHER_SCHOOL = "Vice President Globex 01/2010 - 12/2012", "Law Example State University 01/2006 - 12/2010"


@pytest.mark.parametrize("page, said", [
    (tiles(jobs=f"Technician Acme Devices 03/2021 - Present\n{OTHER_JOB}"), "a job, \u201cVice President Globex\u201d"),
    (tiles(jobs=f"{OTHER_JOB}\nTechnician Acme Devices 03/2021 - Present"), "a job, \u201cVice President Globex\u201d"),
    (tiles(jobs="Technician Globex 03/2021 - Present"), "a job, \u201cTechnician Globex\u201d"),
    (tiles(jobs="Vice President Acme Devices 03/2021 - Present"), "a job as \u201cVice President Acme Devices\u201d"),
    (tiles(schools=f"Electronics Mesa Community College 01/2016 - 05/2018\n{OTHER_SCHOOL}"),
     "a school, \u201cLaw Example State University\u201d"),
    (tiles(schools="Electronics Example State University 01/2016 - 05/2018"),
     "a school, \u201cElectronics Example State University\u201d"),
])
def test_a_tile_that_is_none_of_the_profiles_is_said_wherever_it_stands(page, said):
    """Oracle keeps a profile between applications: a job or a school of an earlier one came after the person's own,
    and only the first tile was read (the review of the look's page rules)."""
    assert shown(page) == [f"the review page shows {said}, {OTHERS}"]


def test_the_profiles_own_tiles_are_nothing_to_look_at():
    assert shown(tiles()) == shown(tiles(jobs="", schools="")) == []
    assert shown(tiles(jobs="Technician II Acme Devices, Inc. 03/2021 - Present\nAssembler Beta Works 06/2018 - "
                            "02/2021")) == []
    # (a school by its short name; what a person says of the work, with dates in it; none of the profile's to compare)
    asu = [{"school": "Arizona State University", "start": 2016, "end": 2018}]
    assert shown(tiles(schools="Electronics ASU 01/2016 - 05/2018"), education_history=asu) == []
    assert shown(tiles(jobs="Technician Acme Devices 03/2021 - Present Moved the line to a new hall 05/2023 - 07/2023")
                 ) == []
    assert shown(tiles(), work_history=[], education_history=[]) == []


@pytest.mark.parametrize("change, said", [
    (("Mesa Community College", "Example State University"),
     f"a school, \u201cExample State University Associate of Applied Science, Electronics\u201d, {OTHERS}"),
    (("Graduated May 2018", "Graduated Jan 2011"), "a school to 2011; the profile's end 2018"),
])
def test_ukgs_closed_school_row_is_read(change, said):
    """UKG fills it from the resume by its own reading, shows it closed, and gives the form reader no box of it (Desert
    Financial's, Nikon's and UCT's, live, Dec 23 2026)."""
    page = closed(("Technician", "Acme Devices", "March 2021 - Present", ""), BUILT)
    assert shown(page) == []
    assert shown(page.replace(*change)) == [f"the review page shows {said}"]
    # (January, for a resume that gives the year alone; and the word in a job's own description)
    assert shown(page.replace("May 2018", "Jan 2018")) == []
    assert shown(page.replace("2021 - Present", "2021 - Present Graduated 2011 from the crew lead course.")) == []


@pytest.mark.parametrize("page, said", [
    (workday(PLANT, JOBS[1]), f"a job as \u201cPlant Manager\u201d at \u201cGlobex\u201d, {OTHERS}"),
    (workday(("Technician", "Globex", "03/2021", "", ""), JOBS[1]), f"a job at \u201cGlobex\u201d, {OTHERS}"),
    (workday(("Plant Manager", "Acme Devices", "03/2021", "", ""), JOBS[1]),
     f"a job as \u201cPlant Manager\u201d, {OTHERS}"),
    # (one more, with no dates to be wrong)
    (workday(*JOBS).replace(" Education Education 1", " Work Experience 3 Job Title Director Company Globex Location "
                                                      "Tempe, AZ Education Education 1"),
     f"a job as \u201cDirector\u201d at \u201cGlobex\u201d, {OTHERS}"),
    (dutch(HELD, ("Crew Lead", "Globex", "06/2018 - 02/2021")),
     f"a job as \u201cCrew Lead\u201d at \u201cGlobex\u201d, {OTHERS}"),
    (workday(*JOBS, schools=[("Example State University", "Doctorate", "2016", "2018")]),
     f"a school, \u201cExample State University\u201d, {OTHERS}"),
    (dutch(HELD, ENDED, schools=[("Example State University", "Bachelor's Degree")]),
     f"a school, \u201cExample State University\u201d, {OTHERS}"),
    ("Resume/CV resume.pdf Education School* Example State University Degree* Associate's Degree Discipline* Law",
     f"a school, \u201cExample State University\u201d, {OTHERS}"),  # (Greenhouse's form, all on one page)
])
def test_a_job_or_a_school_the_review_page_names_that_is_none_of_the_profiles_is_said_once(page, said):
    """The mutated pages of the review of Dec 23 (PayPal's, Dutch Bros' and Panera's): another employer, title or
    school, in its labelled place, said once for its row, whatever dates and degree come with it."""
    assert shown(page) == [f"the review page shows {said}"]


@pytest.mark.parametrize("page", [
    dutch(HELD, ENDED), dutch(),
    workday(("Technician", "Acme Devices, Inc.", "03/2021", "", ""),
            ("ASSEMBLER", "BETA WORKS", "06/2018", "02/2021", "")),
    # (UKG's title has the employer's name too: "Job Title Equipment Technician, Example Fab Company / Organization")
    workday(("Technician, Acme Devices", "/ Organization Acme Devices", "03/2021", "", ""), JOBS[1]),
    workday(*JOBS, schools=[("Mesa Community College - Red Mountain", "Associate of Applied Science", "2016", "2018")]),
    workday(*JOBS, schools=[("No Response", "Associate of Applied Science", "2016", "2018")]),
    workday(*JOBS, schools=[("Unlisted", "Associate of Applied Science", "2016", "2018")]),
    workday(*JOBS, schools=[("Mesa, Community College of", "Associate of Applied Science", "2016", "2018")]),
    workday(("No Response", "No Response", "03/2021", "", ""), JOBS[1]),
    # (a form's own words where nothing is in the box: an empty list, a hint)
    "Education School* Select... Degree* Select... Discipline* Select...",
    "Education School Please type its whole name Degree Choose one of the list Field of Study",
    # (the posting's, before the application's own section or after it, and a reference's)
    "Job Title Plant Manager Company Example Fab Location Chandler, AZ From 03/2009 " + workday(*JOBS),
    workday(*JOBS) + " Job Title Plant Manager Company Example Fab Location Chandler, AZ Full time Posted 12/20/2026",
    dutch(HELD, ENDED).replace("Skills :", "References Job Title Plant Manager Company Globex Location Tempe Skills :"),
    # (a question of its own, about one the profile leaves out)
    "Education School* Mesa Community College Degree* Associate's Degree High School Name Example High School Major",
])
def test_the_profiles_jobs_and_schools_however_a_site_writes_them_are_nothing_to_look_at(page):
    assert shown(page) == []


@pytest.mark.parametrize("title, company, school", [
    ("From-Scratch Baker", "First Location Realty", "School of Degree Studies"),
    ("Company Driver", "The Job Title Company", "Education First College"),
    ("Technician", "City of Mesa", "Mesa Community College, From Home")])
def test_a_name_with_a_labels_word_in_it_is_read_whole(title, company, school):
    work = [{"title": title, "company": company, "start": "2021-03", "end": "present"}]
    schools = [{"school": school, "degree": "Associate of Applied Science", "start": "2016", "end": "2018"}]
    page = workday((title, company, "03/2021", "", ""), schools=[(school, "Associate", "2016", "2018")])
    assert shown(page, work_history=work, education_history=schools) == []


def test_a_profile_that_names_no_job_or_school_has_none_to_compare():
    """One whose jobs the person gave on the card, or with a school of no name: nothing to say it by."""
    assert shown(workday(PLANT), work_history=[]) == []
    nameless = [{"degree": "Associate of Applied Science", "start": "2016", "end": "2018"}]
    page = workday(*JOBS, schools=[("Example State University", "Associate", "2016", "2018")])
    assert shown(page, education_history=nameless) == []


@pytest.mark.parametrize("schools", [
    [("Mesa Community College", "Associate of Applied Science", "2016", "2018"), ("No Response", "Master of Science",
                                                                                  "No Response", "No Response")],
    [("No Response", "Master of Science", "2016", "2018")],
])
def test_a_degree_level_the_profile_lacks_is_said_anywhere_in_the_schools_section(schools):
    [said] = shown(workday(*JOBS, schools=schools))
    assert said == ("the review page shows a master degree (\u201cMaster of Science\u201d); "
                    "the profile's levels: associate, high_school")


@pytest.mark.parametrize("text", [
    # (the posting's own, and the form's list of every level, open or drawn whole)
    "Posting Details: Degree Level : Master's Degree Job Schedule : Full time " + workday(*JOBS),
    workday(*JOBS) + " About the job Degree Master of Science preferred",
    "Education School* Mesa Community College Degree High School Associate's Bachelor's Master's Doctorate Major",
    "Education School* Mesa Community College Degree* Select... Discipline* Select...",
])
def test_a_degree_that_is_the_postings_or_one_of_a_lists_says_nothing(text):
    assert shown(text) == []


HIGHEST = "Education Highest level of education completed:"


def test_the_highest_degree_is_read_by_its_own_label():
    [said] = shown(f"{HIGHEST} Doctorate (PhD) Skills Soldering")
    assert said == ("the review page shows a doctorate degree (\u201cDoctorate (PhD)\u201d), the highest; "
                    "the profile's levels: associate, high_school")
    assert shown(f"{HIGHEST} Associate's Degree") == [] and shown(f"{HIGHEST} No Response") == []
    # (a form's list, every level of it drawn; and a profile that gives its highest degree alone)
    assert shown("What is the highest level of education you have completed? Associates Bachelors Doctorate GED") == []
    assert shown(f"{HIGHEST} Bachelor's Degree", education={"highest_degree": "Bachelor's Degree"},
                 education_history=[]) == []
    assert shown(f"{HIGHEST} Bachelor's Degree", education={}, education_history=[]) == []


@pytest.mark.parametrize("answer", [
    "Some College Do you have an Associate's degree or higher in Electronics?* No",
    "Some College Are you willing to work nights?* Yes Do you have a Bachelor's degree?* No",
    "Trade School How many years of experience do you have? 3 Do you have a Bachelor's degree? No",
    "Some college, no Bachelor's degree", "1-3 years of college (no Bachelor's degree)", "Some College/Associate's",
    "Bachelor's Degree (in progress)", "Working towards Associate's Degree"])
def test_the_highest_degree_is_the_answers_own_not_the_next_questions(answer):
    """"Some college" is what setup writes for many of the people this is for, and the next question is often whether
    they have a degree: every such application waited (the review of the look's page rules)."""
    some = {"education": {"highest_degree": "Some college", "degrees_earned": [{"level": "high_school"}]},
            "education_history": []}
    assert shown(f"What is your highest level of education?* {answer}", **some) == []
    [said] = shown("What is your highest level of education?* Bachelor's Degree Do you have a car?* Yes", **some)
    assert "a bachelor degree" in said


def test_a_degree_beside_a_school_is_held_to_that_schools_own():
    schools = [{"school": "Arizona State University", "degree": "Some college (no degree)", "start": 2019, "end": 2021},
               {"school": "Mesa Community College", "degree": "Associate of Applied Science", "start": 2016,
                "end": 2018}]
    mesa = ("Mesa Community College", "Associate of Applied Science", "2016", "2018")
    page = workday(*JOBS, schools=[("Arizona State University", "{}", "2019", "2021"), mesa])
    [said] = shown(page.format("Associate of Applied Science"), education_history=schools)
    assert said.startswith("beside Arizona State University") and "Some college (no degree)" in said
    for right in ("Some College", "No Response", "High School Diploma"):
        assert shown(page.format(right), education_history=schools) == [], right
    # (a page that gives the first no degree: the next one's is the next school's)
    bare = page.replace("Degree {} ", "")
    assert shown(bare, education_history=schools) == []


@pytest.mark.parametrize("dates, said", [
    ("Start Date 01/2009 End Date Present", "a job from 01/2009"),
    ("Start Date 03/2021 End Date 05/2022", "a job to 05/2022"), ("01/2009 - Present", "a job from 01/2009")])
def test_a_jobs_dates_are_read_under_their_other_labels_too(dates, said):
    page = f"Review Employment History Technician at Acme Devices {dates} Skills Soldering"
    [line] = shown(page)
    assert said in line
    assert shown(page.replace("01/2009", "03/2021").replace("05/2022", "Present")) == []


def details(page, email="sam.rivera@example.com", phone="+1 (480) 5550123", file="Sam_Rivera_Resume.pdf"):
    """A Workday review page with the person's details, as HonorHealth's shows them (live, Dec 23 2026)."""
    return page.replace("Address 1 Main St", "Address 1 Main St Chandler, AZ 85225 United States of America Email "
                        f"Address {email} Phone {phone} (Mobile) SMS Opt-in No").replace("Resume/CV resume.pdf",
                                                                                         f"Resume/CV {file}")


@pytest.mark.parametrize("wrong, said", [
    ({"email": "taylor.other@example.com"}, "an email address that isn't the profile's"),
    ({"phone": "+1 (702) 5550177"}, "a phone number that isn't the profile's"),
    ({"phone": "702-555-0177"}, "a phone number that isn't the profile's"),
    ({"file": "taylor-other-resume.pdf"}, "a resume file that isn't one of the profile's"),
])
def test_another_persons_details_on_the_review_page_are_said(wrong, said):
    """An account another person's draft was left in: their email, their phone, their resume. What it shows is theirs:
    the words for it (a log's too) say which it is, never what."""
    assert shown(details(workday(*JOBS), **wrong)) == [f"the review page shows {said}"]
    # (Phenom's, with no jobs on it: "First Name Jobdesk Last Name Test ... Phone number 4805550199", live, Dec 23 2026)
    short = details("Review First Name Sam Last Name Rivera Address 1 Main St Resume/CV resume.pdf Submit", **wrong)
    assert shown(short) == [f"the review page shows {said}"]


@pytest.mark.parametrize("own", [
    {}, {"phone": "480-555-0123"}, {"phone": "(480) 555-0123"}, {"phone": "4805550123"}, {"phone": "+14805550123"},
    {"email": "Sam.Rivera@Example.com"}, {"email": "sam.rivera+jobs@example.com"}, {"file": "resume.pdf"},
    {"file": "resume.pdf: Successfully Uploaded! resume.pdf 1.41 KB"}, {"file": "Rivera-CV-2026.docx"},
    {"file": "My_Resume_final.pdf"}, {"email": "", "phone": ""}, {"email": "(hidden)", "phone": "No Response"},
])
def test_the_persons_own_details_are_nothing_to_look_at(own):
    page = details(workday(*JOBS), **own)
    theirs = ("Contact us Phone 800-555-0100 Email Address careers@example.com Email help@example.com Accommodation "
              "Request: call Phone Number 602-555-0100")  # (the employer's own, in a page's footer)
    assert shown(page) == [] and shown(f"{page} {theirs}") == [] and shown(f"Welcome, Sam Rivera {theirs}") == []


@pytest.mark.parametrize("file", ["Maria Gomez Resume.pdf", "Resume Final - Welder.docx", "Taylor Other CV 2026.pdf"])
def test_anothers_resume_is_said_with_spaces_in_its_name_too(file):
    page = details(workday(*JOBS), file=f"{file}: Successfully Uploaded! {file} 1.41 KB")
    assert shown(page) == ["the review page shows a resume file that isn't one of the profile's"]


@pytest.mark.parametrize("file", [
    "Sam Rivera Resume Tech.pdf", "Resume Technician.pdf", "Sam Rivera Resume v4.pdf", "Sam Rivera CV Intel.pdf",
    "Technician.pdf"])
def test_the_profiles_own_file_is_theirs_whatever_words_are_in_its_name(file):
    """"Tech.pdf", read after the Resume in the file's own name, was another's (the review of the look's page rules)."""
    page = details(workday(*JOBS), file=f"{file}: Successfully Uploaded! {file} 1.41 KB")
    assert shown(page, documents={"resume": f"C:\\Users\\Sam\\Documents\\{file}"}) == []
    # (and with their name before it, whatever the profile's document is called now; and words that are no file's name)
    assert shown(page.replace(file, "Sam Rivera Resume Tech.pdf")) == []
    assert shown(page.replace(f"Resume/CV {file}: Successfully Uploaded! {file}", "Resume Upload yours, such as a.pdf"
                              )) == []


def test_a_number_the_profile_gives_with_more_beside_it_is_still_the_persons():
    personal = {**prof().data["personal"], "phone": "480-555-0123 ext. 4"}
    references = [{"name": "Jordan Lee", "phone": "480-555-0100"}]
    assert shown(details(workday(*JOBS)), personal=personal, references=references) == []


def test_a_form_all_on_one_page_has_its_file_read_by_its_box_not_by_the_pages_words():
    """A resume made by hand for one job is in that job's folder, which boxes() knows and the page's words don't."""
    page = "Resume/CV* made-for-this-one.pdf Education School* Mesa Community College Degree* Associate's Degree"
    assert shown(page) == []


def test_the_persons_details_are_never_among_what_is_written_out():
    """profile_values goes into the live check's records (live_smoke.py), which its artifacts keep: never an email, a
    phone or a file's name. Without them, the page's say nothing."""
    values = rc.profile_values(prof().data)
    written = json.dumps(values)
    assert "example.com" not in written and "555" not in written and ".pdf" not in written
    theirs = details(workday(*JOBS), "taylor.other@example.com", "702-555-0177", "taylor-other-resume.pdf")
    assert len(list(rc.page_findings(theirs, values))) == 3
    assert list(rc.page_findings(theirs, {**values, "others": []})) == []


def test_every_kind_of_look_has_words_for_the_person():
    for code in rc.SAID:
        said = rc.Look(code, "Box", "this", "that", "why").said()
        assert said and "{" not in said
        assert "{" not in rc.Look(code).said()  # (and with nothing more known)


def test_a_long_label_and_a_long_answer_are_cut_short():
    [look] = looks(box("Which " + "very " * 40 + "long shift?", "Nights " * 40, "select"))
    assert len(look.label) <= rc.SHOWN and len(look.shows) <= rc.SHOWN and look.label.endswith("\u2026")


# ----------------------------------------------------------------------------- what a box the desk would tick agrees to
def _box(label, kind="checkbox", **more):
    return {"id": "t", "kind": kind, "label": label, "value": True, **more}


def test_a_box_agrees_to_what_stands_above_it_where_its_ticked():
    release = "I release Example Fab from all liability for what it learns about me."
    box = _box("I agree to the Terms and Conditions")
    text = f"Terms and Conditions\n{release}\nI agree to the Terms and Conditions\nSubmit"
    assert rc.box_agrees(text, [box], box) == release
    # (and where the words above are a privacy notice and the answers' truth alone, nothing)
    plain = ("We collect your information and share it with our affiliates.\nI certify my answers are true.\n"
             "I agree to the Terms and Conditions")
    assert rc.box_agrees(plain, [box], box) == ""


def test_a_box_covers_a_sentence_the_page_says_agrees_either_way():
    box = _box("I consent to the above terms")
    said = "By submitting your application you agree to receive text messages from Example Fab."
    assert "text messages" in rc.box_agrees(f"{said}\nI consent to the above terms", [box], box)
    other = _box("My answers are true")
    assert rc.box_agrees(f"{said}\nMy answers are true", [other], other) == ""  # (not the box's to answer)


def test_a_list_that_agrees_is_read_as_a_ticked_box_is():
    pick = _box("Acknowledgement", "select", value="I agree to the statements above",
                options=["I agree to the statements above"])
    text = "I release Example Fab from all liability.\nAcknowledgement\nI agree to the statements above"
    assert "from all liability" in rc.box_agrees(text, [pick], pick)


def test_the_release_above_a_box_is_found_however_it_is_put():
    box = _box("I agree")
    text = "The Company is released from any and all claims.\nMore words.\nI agree"
    assert "released from any and all claims" in rc.waiver_above(text, box)
    assert rc.waiver_above("Do you waive your rights?\nI agree", box) == ""


# ------------------------------------------------------------------------------- an agreement is the person's each time
ASM = ("I hereby authorize ASM to contact all previous employers. I also release from liability ASM and its "
       "representatives for seeking, gathering and using such information to make employment decision.*")
MICRON = "Terms and Conditions I release and hold the company harmless from any related liability.*"
LAM = "By proceeding, I would like to be considered for roles at Example Fab and to be contacted as follows:"
ANY_ROLE = "Recruiters can contact me for ANY open position at Example Fab. I can opt-out any time."
ONLY_MINE = "Recruiters can contact me for ONLY the roles I apply to."


@pytest.mark.parametrize("field, answer", [
    ({"label": ASM, "kind": "combobox"}, "Yes"),
    ({"label": MICRON, "kind": "combobox"}, "I consent to the Terms and Conditions *"),
    ({"label": LAM, "kind": "combobox"}, ANY_ROLE),
    ({"label": "I agree", "kind": "checkbox", "words_before": "You release Example Fab from all liability."}, "Yes"),
    ({"label": "Release of liability: I release Example Fab from any and all claims", "kind": "text"}, "Yes"),
    ({"label": "Have you signed the arbitration agreement?", "kind": "radio_group"}, "Yes"),
    ({"label": "Is there any interest in joining our Talent Community?", "kind": "radio_group"}, "Yes"),
    ({"label": "Does a mutual arbitration agreement work for you?", "kind": "radio_group"}, "Yes"),
    ({"label": "Is there a non-compete you would be willing to sign?", "kind": "radio_group"}, "Yes"),
    ({"label": "Is there a non-compete you would sign that would restrict you after leaving?", "kind": "radio_group"},
     "Yes"),
    ({"label": "Do you accept the J-1 program waiver of liability?", "kind": "radio_group"}, "Yes"),
    ({"label": "Do you confirm the waiver of claims for visa applicants?", "kind": "radio_group"}, "Yes"),
    ({"label": "Would you be willing to sign a non-compete agreement?", "kind": "radio_group"}, "Yes"),
])
def test_an_answer_that_agrees_to_what_the_desk_never_does_is_named(field, answer):
    assert rc.agrees_to(field, answer)


@pytest.mark.parametrize("field, answer", [
    ({"label": ASM, "kind": "combobox"}, "No"),
    ({"label": LAM, "kind": "combobox"}, ONLY_MINE),
    ({"label": "Do you have a non-compete agreement with your employer?", "kind": "radio_group"}, "Yes"),
    ({"label": "Have you ever worked for Example Fab or any of its affiliates?", "kind": "radio_group"}, "Yes"),
    ({"label": "Are you legally authorized to work in the United States?", "kind": "radio_group"}, "Yes"),
    ({"label": "Campaign Veteran: served in a campaign for which a badge was authorized", "kind": "checkbox"}, True),
    ({"label": "Years with a marketing campaign", "kind": "text"}, "3"),
    ({"label": "Are you a party to any non-compete agreement?", "kind": "radio_group"}, "Yes"),
    ({"label": "Have you signed a non-compete with your current employer?", "kind": "radio_group"}, "Yes"),
    ({"label": "Are you currently under a non-compete agreement?", "kind": "radio_group"}, "Yes"),
    ({"label": "Do you presently have a non-compete?", "kind": "text"}, "Yes"),
    ({"label": "Is there a non-compete agreement that would restrict you from working here?", "kind": "radio_group"},
     "Yes"),
    ({"label": "Does a non-compete agreement apply to you?", "kind": "radio_group"}, "Yes"),
    ({"label": "Are you authorized to work without a J-1 waiver?", "kind": "radio_group"}, "Yes"),
])
def test_a_no_a_fact_or_a_plain_answer_agrees_to_nothing(field, answer):
    assert rc.agrees_to(field, answer) is None


@pytest.mark.parametrize("label, value", [(ASM, "Yes"), (LAM, ANY_ROLE)])
def test_an_agreement_given_from_memory_or_the_profile_is_not_accounted_for(label, value):
    field = box(label, value, "combobox", id="w")
    [look] = looks(field, mine={"w": value})
    assert look.code == "consent" and look.why in ("waiver", "other roles")
    # the person's own on this job's card or by hand, and what the desk's own rules picked, are accounted for
    assert looks(field, mine={"w": value}, theirs={"w"}) == []
    assert looks(field, mine={"w": rc.Put(value, value, ruled=True)}) == []


@pytest.mark.parametrize("head", ["MY EXPERIENCEEdit", "MY EXPERIENCE Edit", "MY EXPERIENCE Edit My Experience"])
def test_a_held_job_with_an_end_is_said_behind_a_sections_edit_button(head):
    """Panera's review page: the job still held shown with an end date the site read from the resume, unsaid."""
    text = (f"{head} Job title Technician Company Acme Devices Location Chandler, AZ, From - To 03/2021 - 12/2026 "
            "Job title Assembler Company Beta Works Location Tempe, AZ, From - To 06/2018 - 02/2021")
    assert list(rc.page_findings(text, rc.profile_values(prof().data))) == [
        "the review page shows a job to 12/2026; the profile's are still held"]


def test_a_heading_with_more_than_an_edit_after_it_heads_nothing():
    text = "MY EXPERIENCE Edit this later Job title Technician Company Acme Devices From - To 03/2021 - 12/2026"
    assert list(rc.page_findings(text, rc.profile_values(prof().data))) == []


LINDE = "Linde - Recruitment Privacy Notice / Accuracy of Information"


def test_a_question_that_attests_opened_on_no_by_the_site_is_said():
    field = box(LINDE, "No", "radio_group", options=["Yes", "No"], required=False, id="l")
    [look] = looks(field)
    assert look.code == "unagreed" and "was already set to \u201cNo\u201d on the page" in look.said()
    # the person's own No, or the desk's, is theirs; and a No to a sign-up, or to a plain question, is nothing
    assert looks(field, theirs={"l"}) == [] and looks(field, mine={"l": "No"}) == []
    assert looks({**field, "value": "Yes"}) == []
    assert looks(box("Send me marketing about our privacy policy", "No", "radio_group", required=False)) == []
    assert looks(box("Have you worked here before?", "No", "radio_group", required=False)) == []


INFINEON = ("Profile Information Profile Information {n} {n} total item(s) Tailor your profile with ease - import from "
            "your resume or input manually. About 0 0 item(s) Experience 1 1 item(s) Skills 3 3 item(s) Review my "
            "information Additional Personal Information")


def test_what_a_site_took_from_the_resume_and_folded_away_unread_is_counted():
    assert rc.folded_from_resume(INFINEON.format(n=5)) == 5
    assert rc.folded_from_resume(INFINEON.format(n=0)) == 0
    assert rc.folded_from_resume("Upload your resume. Review my information before you send.") == 0
    [look] = [rc.Look("folded", why="5")]
    assert "read what the site took from your resume" in look.said()


def test_only_a_box_to_pick_in_is_said_to_be_asked_each_time():
    assert rc.yes_agrees({"label": ASM, "kind": "combobox", "options": ["Yes"]})
    assert not rc.yes_agrees({"label": "Email. We send marketing messages to it.", "kind": "text"})


@pytest.mark.parametrize("box, value", [
    ({"label": "I agree to the Terms of Use", "kind": "checkbox"}, "Yes"),
    ({"label": "Do you hold a forklift certification?", "kind": "radio_group", "section": "Applicant Certification"},
     "No"),
])
def test_accepting_terms_is_never_from_memory_and_a_no_agrees_to_nothing(box, value):
    assert (rc.agrees_to(box, value) is not None) is (value == "Yes")


@pytest.mark.parametrize("label, section", [
    ("Do you have a forklift certification?", ""), ("Do you hold an EPA 608 certification?", ""),
    ("Have you ever been convicted of a felony?", "Applicant Certification"),
    ("Do you require visa sponsorship?", "Acknowledgement"), ("Are you related to anyone who works here?",
                                                               "Declaration"),
])
def test_a_no_to_a_question_of_fact_is_no_agreement(label, section):
    field = {"id": "x", "kind": "radio_group", "label": label, "options": ["Yes", "No"], "value": "No",
             "section": section}
    assert "unagreed" not in [look.code for look in looks(field)]


@pytest.mark.parametrize("degree", ["B.S.N.", "BS Nursing", "Bachelor of Science, Nursing",
                                    "Bachelor of Science (Nursing)", "Bachelor of Nursing"])
def test_a_review_page_says_another_field_however_it_is_written(degree):
    page = f"Education 1 School or University Mesa Community College Degree {degree} From 2016 To 2018"
    values = rc.profile_values(_business_graduate().data)
    [said] = rc.page_findings(page, values)
    assert "another field" in said


# What employers' terms say in their own ways, each of which leaves the box that accepts them to the person
GIVEN_UP = [
    "I release Example Fab, its officers and agents from any and all liability arising from the investigation "
    "of my background.",
    "I hereby release from liability all persons who furnish information about me.",
    "I release from all liability any person or organization providing such information.",
    "Applicant releases all former employers and references from any damages that may result from furnishing "
    "information.",
    "I hereby release and forever discharge the Company from any damages resulting from the background inquiry.",
    "I forever discharge Example Fab and its affiliates from any and all claims relating to my application.",
    "The undersigned discharges all references from any liability for furnishing such information.",
    "All former employers and references are discharged from any liability in connection with this inquiry.",
    "I agree not to hold Example Fab or my former employers liable for any information given.",
    "I will not hold any person, school or former employer liable for providing information about me.",
    "All persons providing information are released from any liability or damages on account of having furnished it.",
    "I release my references, former employers, schools and all others who are contacted in connection with "
    "my application, including without limitation their agents, from any and all liability.",
    "I release and hold my previous employers and any person giving references free from liability.",
    "This authorization constitutes a full release of all persons and entities from liability.",
    "Release of all claims against former employers is a condition of consideration.",
    "I agree to a general release of liability for reference checks.",
    "I agree to hold harmless Example Fab and its agents from any claims.",
    "I shall hold the Company, its parent, its subsidiaries, its affiliated corporations, and their "
    "respective officers harmless.",
    "Example Fab shall be held harmless for any injury sustained during a working interview.",
    "I will indemnify Example Fab against any loss arising from a false statement in this application.",
    "You are responsible for the indemnification of the Company for losses arising from your use of this site.",
    "I understand that I am giving up my right to a jury trial.",
    "The parties give up the right to have any dispute decided in court or by a jury.",
    "Both the applicant and Example Fab forgo a trial by judge or jury.",
    "You and the Company relinquish the right to a trial before a jury.",
    "No party will have the right to a jury in any proceeding relating to employment.",
    "You will not have the right to have your case heard by a judge or jury.",
    "I waive my right to a trial by jury in any action related to my employment.",
    "To the extent permitted by law, the right to a jury is waived.",
    "I waive any right to receive written notice of the release of employment records under state law.",
    "I waive my right to notice under the Personnel Records Act.",
    "By applying I waive any right to inspect the information obtained.",
    "Waiver of my right to sue is a condition of employment.",
    "This is a waiver of your legal rights.",
    "The applicant's waiver of the right to bring a civil action applies to all matters in this application.",
    "This application contains a waiver of important rights.",
    "Any claim arising out of your application or employment is subject to binding arbitration.",
    "I agree to arbitrate all disputes with Example Fab.",
    "I agree to submit to arbitration any matter arising from my application for employment.",
    "All employment-related matters will be resolved exclusively through arbitration.",
    "I agree that arbitration is the exclusive remedy for any matter relating to my application.",
    "Arbitration is the sole and exclusive forum for resolving any legal action between the applicant and the "
    "Company.",
    "Employees of Example Fab are required to sign an arbitration agreement as a condition of employment.",
    "As a condition of employment, all new hires must sign an arbitration agreement.",
    "I agree to be bound by the Example Fab Arbitration Program.",
    "I have read and agree to the Mutual Arbitration Agreement.",
    "I agree to the terms of the Company's Arbitration Agreement.",
    "I understand that Example Fab has an arbitration policy that applies to applicants.",
    "By applying you accept the Arbitration Agreement located on our careers page.",
    "Such matters shall be finally determined by an arbitrator selected under the rules of the American "
    "Arbitration Association.",
    "An arbitrator, and not a judge, will decide any legal action you bring against us.",
    "An arbitrator will decide all disputes.",
    "Any controversy shall be settled by arbitration administered by the American Arbitration Association.",
    "Arbitration will apply to all claims, including claims of discrimination, harassment and wages.",
    "Arbitration shall be used to resolve any dispute between the Company and its employees.",
    "Employment disputes are resolved through the Example Fab Dispute Resolution Program, which ends in arbitration.",
    "You agree to the Example Fab Dispute Resolution Agreement.",
    "Applicants agree to be bound by the Example Fab Dispute Resolution Program.",
    "By submitting this application you enter into a Mutual Agreement to Resolve Disputes with the Company.",
    "I agree to resolve through arbitration any and all legal issues relating to my candidacy.",
    "The Federal Arbitration Act governs this agreement.",
    "This agreement is governed by the Federal Arbitration Act and survives the end of my employment.",
    "I agree to final and binding arbitration of employment matters.",
    "I agree that all issues will be decided by neutral arbitration rather than in court.",
    "Claims may be brought only in an individual capacity and not as a plaintiff or class member in any class "
    "or collective proceeding.",
    "You may not bring claims on a class or collective basis, and no class actions are permitted.",
    "I will not participate in a class action against the Company.",
    "No collective actions may be brought against Example Fab.",
    "Class or collective actions are not allowed under this agreement.",
    "Proceedings on a class-wide basis are not permitted.",
    "There will be no right for any matter to be heard as a collective action.",
    "I agree that any lawsuit relating to my application must be filed no more than six (6) months after the "
    "date of the action.",
    "Any claim or lawsuit must be filed within six months of the event, and I waive any statute of "
    "limitations to the contrary.",
    "Any action against Example Fab must be commenced within 180 days of the event giving rise to it.",
    "I agree to a shorter statute of limitations of six months for any legal action against the Company.",
    "Any suit arising from this application must be brought within one year or be barred.",
    "Any statute of limitations that is longer than six months does not apply to me.",
    "Employment with Example Fab is at will and may be terminated at any time, with or without cause.",
    "If hired, my employment is at-will.",
    "I understand that I will be an at-will employee.",
    "My employment may be terminated by me or the Company at any time, with or without cause or notice.",
    "I understand that either party may terminate the employment relationship at any time for any reason.",
    "The Company may end my employment at any time for any reason.",
    "If hired, I may resign or be discharged at any time, with or without cause.",
    "I understand the at-will nature of the relationship.",
    "I agree to conform to the terms and conditions of employment as changed by the Company.",
    "I agree not to compete with Example Fab for one year after I leave.",
    "I agree to sign a non-compete agreement if hired.",
    "As a condition of hire you will be bound by a non-competition and non-solicitation covenant.",
    "I agree to be bound by restrictive covenants during and after employment.",
    "I will not solicit the Company's customers for two years after my employment ends.",
]
# The same words where they are the work's or the pay's, in a posting above the form
OF_THE_WORK = [
    "Physicians on a J-1 visa waiver are welcome to apply for this job.",
    "You will represent the company in arbitration and mediation of labor matters",
    "Medical plan with a tuition waiver for employees and their dependents",
    "This position is at-will.",
    "Experience with grievances, mediation and arbitration is preferred.",
    "Prepares cases for arbitration hearings and works with outside counsel.",
    "Knowledge of the rules of the American Arbitration Association is a plus.",
    "Assists attorneys with arbitrations, trials and depositions.",
    "Supports outside counsel in arbitration, litigation and regulatory matters.",
    "Paid time off, jury duty leave and bereavement leave.",
    "Benefits include paid holidays, jury duty pay and tuition waivers.",
    "Application fee waivers are available on request.",
    "Processes fee waivers and refunds for students.",
    "Collects lien waivers from subcontractors before each payment.",
    "Ensures participants sign waivers before using the equipment.",
    "This is an at-will position.",
    "The role is an at-will, full-time opportunity.",
    "Serves as the arbitrator of scheduling conflicts between teams.",
    "Medicaid waiver program experience is required.",
    "Requests for a waiver of the vaccination requirement go to HR.",
    "Supports HCBS waiver services for adults with disabilities.",
    "Releases product from quarantine after inspection.",
    "Terms and conditions of employment are set by the collective bargaining agreement.",
    "Applicants must hold a valid license; no waivers will be granted.",
]


def _terms_box(above: str, *windows: str) -> str:
    name = {"id": "n", "kind": "text", "label": "Full name", "value": ""}
    box = {"id": "t", "kind": "checkbox", "label": "I agree to the Terms and Conditions", "value": False}
    return rc.box_agrees(f"{above}\nFull name\nI agree to the Terms and Conditions", [name, box], box,
                         [Unopened(w) for w in windows])


@pytest.mark.parametrize("clause", GIVEN_UP)
def test_a_right_given_up_is_held_however_its_put(clause):
    assert _terms_box(clause), "past a box to type in"
    assert _terms_box("Apply here", clause), "in a window not opened yet"


@pytest.mark.parametrize("line", OF_THE_WORK)
def test_the_works_own_words_are_no_right_given_up(line):
    assert _terms_box(line) == ""


@pytest.mark.parametrize("state, words", [
    ("refused", ["This file could not be uploaded", "Your file couldn\u2019t be uploaded", "Upload failed",
                 "rejected: virus found", "We couldn't read that file", "Unsupported file type", "Invalid file",
                 "File type not supported", "File is too large. Maximum size is 2 MB", "Error: please try again",
                 "0 uploaded, 1 failed", "An error occurred while processing your file"]),
    ("busy", ["Uploading 45%", "45%", "Virus scan in progress", "Checking for errors", "Not yet scanned",
              "Scan pending"]),
    ("", ["Virus scan passed", "No virus found", "0 errors", "Uploaded, no errors", "Upload complete", "100%",
          "Uploaded today at 7:44 PM", "Uploaded by you", "Last updated: Dec 25, 2026", "Ready", "Parsed", "Clear", "x",
          "Your resume has been received", "Processing complete", "Uploaded 2 minutes ago"]),
    ("unsure", ["Maximum file size: 5 MB", "Only one file can be attached", "Not the right file? Remove it",
                "Your file must be under 2 MB", "If the upload fails, try again", "You can't add another file",
                "Your resume cannot be changed once uploaded", "Files over 5 MB are not accepted", "Ready to upload",
                "Upload", "Cancel", "Pending review", "We could not scan this file", "Not complete"])])
def test_what_the_words_beside_a_file_say_of_it(state, words):
    """Loose words ("virus", "errors", "not", "only") read as a refusal, whatever they said: the desk stopped at a good
    upload, or put its own resume in over the person's. A refusal is one in so many words; a rule, and a button a file
    has while it's still going up or waiting to ("Cancel", "Upload"), leave it to the person."""
    assert {w: rc.beside_file([w])[0] for w in words} == dict.fromkeys(words, state)


def test_an_alert_that_the_resume_didnt_go_in_is_known_from_one_about_another_thing():
    said = ["resume.pdf could not be uploaded", "Your resume could not be uploaded", "File upload failed"]
    assert [rc.file_refused([s], ["resume.pdf"]) for s in said] == said
    assert rc.file_refused(["Resume is required", "Cover letter upload failed", "transcript.pdf could not be uploaded",
                         "Invalid email address", "Something went wrong"], ["resume.pdf"]) == ""


def test_ticks_named_by_their_choices_are_found_on_the_page_by_the_heading_they_had():
    """Phenom's ticks are named by their choices joined with " / " (the form reader's `heading` is what they had
    before), which no page says: the box wasn't found, so a waiver standing well below it was read as above it, and
    the terms right above it weren't told from the rest."""
    privacy = "I have read and agree to the Privacy Notice and Terms of Use."
    box = {"id": "a", "kind": "checkbox_group", "label": f"Yes, send me news / {privacy}",
           "heading": "You are applying for -", "options": ["Yes, send me news", privacy],
           "value": [privacy], "required": True}
    text = f"You are applying for -\nLine Cook\nYes, send me news\n{privacy}\nBack\nNext"
    assert rc._box_at(text, box) == text.index(privacy)
    assert rc._box_at(text, {**box, "heading": None}) == len(text)


def test_a_choice_left_empty_beside_the_ticked_one_agrees_to_nothing():
    """Phenom's ticks go by all their choices' words in one label: with only the privacy notice ticked, the marketing
    texts beside it were read as agreed to, and held the application back. Ticked, they are."""
    privacy = "I have read and agree to the Privacy Notice and Terms of Use."
    texts = "By checking this box, I consent to receive marketing text messages from the Example Grill."
    box = {"id": "a", "kind": "checkbox_group", "label": f"{texts} / {privacy}", "heading": "You are applying for -",
           "options": [texts, privacy], "required": True}
    for ticked, kind in (([privacy], None), (privacy, None), ([texts], "a sign-up"), ([privacy, texts], "a sign-up"),
                         ("Yes", "a sign-up")):
        assert rc._agreed_to({**box, "value": ticked}) == kind, ticked
        # (an answer that accepts terms is asked each time, given as a word or as a list of ticks)
        assert rc.agrees_to(box, ticked) == (kind or "terms"), ticked
    assert rc.yes_agrees(box)  # (its card still says that an answer agreeing to it is asked each time)

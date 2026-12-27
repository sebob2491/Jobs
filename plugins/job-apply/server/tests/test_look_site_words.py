"""Values that are the profile's in the site's words (review_check.boxes): the employer's own site, the form's own
follow-ups and the job applied for are nothing to look at; anything more than that still is. No browser."""

import pytest

from job_apply import review_check as rc
from job_apply.config import Profile

PROFILE = {"personal": {"first_name": "Sam", "last_name": "Rivera", "address": {"city": "Chandler", "state": "AZ"}},
           "preferences": {"how_did_you_hear": "Company Website"},
           "work_history": [{"title": "Technician", "company": "Acme Devices", "start": "2021-03", "end": "present"}]}


def job(company="HonorHealth", title="HR Business Partner Sr-System"):
    return {"company": company, "title": title, "url": "https://jobs.example.com/apply"}


def box(label, value, kind="text", **kw):
    return {"id": kw.pop("id", label), "label": label, "kind": kind, "value": value, "required": True, **kw}


def codes(*fields, mine=None, employer="HonorHealth", profile=PROFILE):
    put = {k: rc.Put(v, v) for k, v in (mine or {}).items()}
    return [look.code for fid, look in rc.boxes({"fields": list(fields)}, Profile(profile), job(employer), mine=put)]


HEARD = "How Did You Hear About Us?*"


@pytest.mark.parametrize("shown", ["HonorHealth Website", "HonorHealth Site", "HonorHealth Career Site",
                                   "HonorHealth Careers Page", "HonorHealth Web Site"])
def test_the_employers_own_site_is_the_profiles_company_website(shown):
    assert codes(box(HEARD, shown, "combobox")) == []


@pytest.mark.parametrize("shown, employer", [
    ("Association Career Site", "HonorHealth"), ("Capital One Event", "Capital One"),
    ("Health Website", "Banner Health"),
    ("Banner Health Website", "HonorHealth"), ("Indeed Website", "HonorHealth"), ("Indeed", "HonorHealth"),
    ("HonorHealth Job Board", "HonorHealth"), ("HonorHealth Website referral", "HonorHealth")])
def test_any_other_source_is_still_looked_at(shown, employer):
    assert codes(box(HEARD, shown, "combobox"), employer=employer) == ["no_source"]


def test_a_person_who_heard_elsewhere_has_the_employers_site_looked_at():
    other = {**PROFILE, "preferences": {"how_did_you_hear": "LinkedIn"}}
    assert codes(box(HEARD, "HonorHealth Website", "combobox"), profile=other) == ["no_source"]


def specify(shown, label="Please specify*", before=HEARD, mine=True, section_two="s"):
    fields = [box(before, "Company Website", "listbox", id="h", section="s"),
              box(label, shown, "listbox", id="p", section=section_two)]
    return codes(*fields, mine={"h": "Company Website"} if mine else None)


@pytest.mark.parametrize("shown", ["Company Website Career Page", "Company Website Careers Site", "Company Website"])
def test_a_please_specify_after_how_heard_saying_the_same_is_nothing_to_look_at(shown):
    assert specify(shown) == []


@pytest.mark.parametrize("kw", [
    {"shown": "Company Website Job Fair"}, {"shown": "Indeed Career Page"}, {"shown": "Career Page"},
    {"shown": "Company Website Career Page", "label": "Please specify the referrer"},
    {"shown": "Company Website Career Page", "before": "Which shift?"},
    {"shown": "Company Website Career Page", "section_two": "other"},
    {"shown": "Company Website Career Page", "mine": False}])
def test_any_other_please_specify_is_still_looked_at(kw):
    assert "no_source" in specify(**kw)


POSITION = "Which position are you interested in"


@pytest.mark.parametrize("label", [POSITION, "Position applied for*", "Position of interest",
                                   "What position are you applying for?"])
def test_the_jobs_own_title_in_the_position_asked_for_is_nothing_to_look_at(label):
    assert codes(box(label, "HR Business Partner Sr-System")) == []


@pytest.mark.parametrize("label, value, section", [
    (POSITION, "HR Business Partner", ""), (POSITION, "HR Business Partner Sr", ""),
    ("Which position are you interested in next year", "HR Business Partner Sr-System", ""),
    ("Position held", "HR Business Partner Sr-System", ""),
    ("Position of interest", "HR Business Partner Sr-System", "Work Experience 2"),
    ("Position of interest", "HR Business Partner Sr-System", "Previous Employment")])
def test_a_near_title_or_one_in_a_work_row_is_still_looked_at(label, value, section):
    assert codes(box(label, value, section=section)) != []


DISABILITY = {"id": "d", "label": "Please check one of the boxes below:*", "kind": "checkbox_group",
              "value": ["I do not want to answer"], "options": [
                  "Yes, I have a disability, or have had one in the past",
                  "No, I do not have a disability and have not had one in the past", "I do not want to answer"]}
LANGUAGE = box("Language*", "English", "listbox", id="l")


def test_the_disability_forms_language_is_the_forms_own():
    assert "no_source" not in codes(LANGUAGE, DISABILITY, mine={"d": ["I do not want to answer"]})


def test_a_language_list_anywhere_else_is_still_looked_at():
    assert codes(LANGUAGE) == ["no_source"]
    assert codes(box("Preferred Language*", "English", "listbox"), DISABILITY,
                 mine={"d": ["I do not want to answer"]}) == ["no_source"]

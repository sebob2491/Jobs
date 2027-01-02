""""How did you hear about us" showing the employer's own career website, kept from the desk's earlier visit, was
called not from the profile, though the saved answer is "Company website", which the desk gives in those words."""

import pytest

from job_apply.autofill import _own_website
from job_apply.config import Profile
from job_apply.review_check import boxes

JOB = {"company": "Example Market Stores"}


def looks(shown, job=JOB):
    prof = Profile({"preferences": {"how_did_you_hear": "Company website"}})
    field = {"id": "f1", "kind": "combobox", "label": "How did you hear about us?", "required": True, "value": shown}
    return [look.code for _, look in boxes({"fields": [field]}, prof, job, mine={})]


@pytest.mark.parametrize("shown", ["Example Market Stores Career Website", "EMS Website", "Company Website"])
def test_the_saved_answer_in_the_desks_words_is_not_a_thing_to_look_at(shown):
    assert looks(shown) == []


@pytest.mark.parametrize("shown", ["Indeed", "Other Market Career Website", "ZZ Website"])
def test_another_source_still_is(shown):
    assert looks(shown) != []


@pytest.mark.parametrize("options,want", [
    (["EMS Website", "Indeed", "LinkedIn"], "EMS Website"),
    (["EMS Website", "Company Website"], "EMS Website"),  # (the one that names the employer)
    (["ZZ Website", "Indeed"], None),
])
def test_the_employers_initials_and_website_is_its_own_site(options, want):
    assert _own_website("Company website", options, JOB) == want


def test_two_letters_that_are_a_word_are_no_employers_initials():
    assert _own_website("Company website", ["HR Website", "Indeed"], {"company": "Harbor Retail"}) is None

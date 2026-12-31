"""An account box the page says signs the person up, in the words above it, is the person's. No browser."""

import pytest

from job_apply import review_check as rc

LABEL = "I agree to creating this account to allow me to apply for positions with Example Health."
BOX = {"id": "b", "kind": "checkbox", "label": LABEL, "value": False}


def agreed_to(above, label=LABEL):
    text = f"{above}\nEmail Address*\nPassword*\n{label}\nCreate Account"
    return rc.box_agrees(text, [], {**BOX, "label": label})


@pytest.mark.parametrize("above", [
    "By creating this account you agree to join our talent community.",
    "By creating an account, you will be signed up for our newsletter and job alerts.",
    "By creating this account you agree to\njoin our talent community",
    "By creating this account you will:\n\u2022 Join our talent community\n\u2022 Get news of openings",
    "Join our talent community\nCreate your account to get started",
    "By clicking Create Account you agree to receive job alerts."])
def test_a_box_under_words_that_making_the_account_signs_up_is_the_persons(above):
    assert agreed_to(above)


@pytest.mark.parametrize("above", [
    # HonorHealth's page: a bar's link at the top, and its own words about the account
    "Search for Jobs\nJoin our talent community!\nBack to Job Posting\nCreate Account\nNew Candidates: Please create "
    "an account to apply, track your application status, and quickly apply to future jobs.",
    "By creating this account you agree to our Terms of Use.",
    "By creating an account you will receive an email to verify your account.",
    "Join our talent community!\nCreate Account"])
def test_a_box_whose_page_signs_up_for_nothing_by_the_account_is_still_the_desks(above):
    assert not agreed_to(above)


def test_only_an_account_box_is_read_so():
    assert not agreed_to("By creating this account you agree to join our talent community.",
                         "I am 18 or older")


OUTAGE = ("Thank you for your interest in a career with us. Our application software is currently experiencing an "
          "outage. In the meantime, please fill out this form with your details and the role you are interested in "
          "and our virtual recruiting assistant will follow up.")


def test_a_form_that_stands_in_for_a_system_that_is_down_is_said():
    assert rc.stand_in(OUTAGE).startswith("application software is currently experiencing an outage")
    assert "stand_in" in rc.SAID


@pytest.mark.parametrize("words", [
    "Our application software is currently experiencing an outage. Please try again later.",
    "In the meantime, please fill out this form.",
    "Tell us about a time a system was down. What did you do in the meantime?"])
def test_any_other_page_is_no_stand_in(words):
    assert rc.stand_in(words) == ""

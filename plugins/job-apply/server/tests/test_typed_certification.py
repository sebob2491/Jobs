"""A name typed to sign or certify is given each time: never from an answer kept for another employer."""
import pytest

from job_apply import config
from job_apply.autofill import resolve_field
from job_apply.review_check import agrees_to

SIGNS = [
    "By typing my name, I certify that all statements herein are true and accurate to the best of my knowledge.",
    "READ CAREFULLY BEFORE SIGNING: my answers are complete. Full name",
    "Type your full name to certify that the information above is correct",
    "I hereby attest that the above is accurate (initials)",
    "Please enter your name below as acknowledgement of the employment practices",
]
ASKS = [
    "Name of your current supervisor",
    "What is your preferred name?",
    "Enter the name of the school that certified you",
    "Please type the name of any relative who works here",
    "List any certifications you hold",
    "Why do you want to work here?",
]


def _given(label, kind="text", company="Other Shop"):
    return resolve_field({"kind": kind, "label": label, "id": "x", "required": True}, config.Profile.load(),
                         {"company": company}, 0)


@pytest.mark.parametrize("kind", ["text", "textarea"])
@pytest.mark.parametrize("label", SIGNS)
def test_a_typed_certification_is_never_given_from_memory(job_apply_home, label, kind):
    config.save_answer(label, "Sam Example", "Example Market")
    assert agrees_to({"kind": kind, "label": label}, "Sam Example") == "signature"
    assert _given(label, kind) is None and _given(label, kind, "Example Market") is None


@pytest.mark.parametrize("label", ASKS)
def test_a_name_asked_for_as_a_fact_signs_nothing(label):
    assert agrees_to({"kind": "text", "label": label}, "Alex Example") is None

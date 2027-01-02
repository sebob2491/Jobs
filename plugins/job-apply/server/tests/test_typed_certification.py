"""The person's name typed to certify their answers is remembered (the owner's decision, Jan 1 2027); one that signs a
right away is theirs to type."""
import pytest

from job_apply import config
from job_apply.autofill import resolve_field
from job_apply.review_check import agrees_to


def _kept(label):
    config.save_answer(label, "Sam Example", "Third Fab")
    return resolve_field({"kind": "text", "label": label, "id": "x", "required": True}, config.Profile.load(),
                         {"company": "Other Shop"}, 0)


def test_a_typed_name_that_certifies_the_answers_is_remembered(job_apply_home):
    given = _kept("By typing my name, I certify that all statements herein are true and accurate.")
    assert given is not None and given.value == "Sam Example"


@pytest.mark.parametrize("label", [
    "By typing my name, I agree to resolve all disputes by binding arbitration.",
    "By typing my name, I waive my right to a jury trial.",
])
def test_a_typed_name_that_signs_a_right_away_is_never_given_from_memory(job_apply_home, label):
    assert agrees_to({"kind": "text", "label": label}, "Sam Example")
    assert _kept(label) is None

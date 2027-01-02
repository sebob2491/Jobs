"""'If yes, please list the name and position of the relative. If no, please enter "N/A".' right under a yes/no
question answered No was asked of the person."""

import pytest

from job_apply.autofill import plan_autofill
from job_apply.config import Profile

ASKS = 'If yes, please list the name and position of the relative. If no, please enter "N/A".'
PROF = Profile({"answers": [{"match": "relative who works here", "answer": "No"}]})


def box(label=ASKS, **more):
    return {"id": "2", "kind": "text", "label": label, "value": "", "required": True, **more}


def above(value="", label="Do you have a relative who works here?", **more):
    return {"id": "1", "kind": "radio_group", "label": label, "options": ["Yes", "No"], "value": value,
            "required": True, **more}


def put(fields, prof=PROF):
    return {x["id"]: x["value"] for x in plan_autofill(fields, prof)["to_fill"]}.get("2")


@pytest.mark.parametrize("shown", ["", "No"])
def test_the_box_says_what_to_enter_for_the_no_above(shown):
    assert put([above(shown), box()]) == "N/A"


@pytest.mark.parametrize("fields", [
    [above("Yes"), box()],
    [above("No", "Is a relative of yours employed by a competitor of ours?"), box()],  # (nobody's No)
    [above(), box("If yes, please list the relative's name.")],
    [above(), {"id": "3", "kind": "text", "label": "Nickname", "value": ""}, box()],  # (not directly above)
])
def test_nowhere_else(fields):
    assert put(fields) != "N/A"


SPONSORED = "Will you now or in the future require sponsorship?"


@pytest.mark.parametrize("fields", [
    [above("No", SPONSORED), box('Do you have any relatives employed by us? If yes, list their names. If no, please '
                                 'enter "N/A".')],
    [above("No", SPONSORED), box('Have you ever been convicted of a felony? If yes, explain. If no, enter N/A')],
    [above("No", SPONSORED), box('Are you bound by a non-compete agreement? If so, describe it. If no, enter N/A.',
                                 kind="textarea")],
    [above("No", SPONSORED), box('List any relatives employed by us. If no, enter N/A.')],
    [above("No", SPONSORED, section="Work authorization"), box('If yes, list names. If no, enter N/A',
                                                               section="Relatives")],
    [above("No", SPONSORED), box('If yes, sign. If no, enter N/A to waive your right to arbitration')],
    [above("No", SPONSORED), box('Social Security Number. If no, enter N/A')],
    [above("No", SPONSORED), box('Signature: if no, enter N/A')],
    [above(), box('If yes, initials. If no, enter N/A')],
    [above(), box('If yes, enter your SSN. If no, enter N/A')],
])
def test_never_under_a_no_that_is_not_its_question(fields):
    assert put(fields, Profile({"answers": [{"match": "sponsorship", "answer": "No"},
                                            {"match": "relative who works here", "answer": "No"}]})) != "N/A"


def test_never_over_the_profiles_own_answer():
    prof = Profile({"answers": [{"match": "relative who works here", "answer": "No"},
                                {"match": "name of the relative", "answer": "Jane Doe"}]})
    assert put([above(), box('If yes, give the name of the relative. If no, enter N/A')], prof) != "N/A"


def test_a_signature_box_that_says_na_for_a_no_is_asked():
    prof = Profile({"personal": {"first_name": "Sam", "last_name": "Rivera"},
                    "answers": [{"match": "sponsorship", "answer": "No"}]})
    plan = plan_autofill([above("", SPONSORED), box("Signature: if no, enter N/A")], prof)
    assert "2" not in [x["id"] for x in plan["to_fill"]] and "2" in [x["id"] for x in plan["needs_input"]], plan


@pytest.mark.parametrize("asks", [
    "If you answered yes to either question above, please explain. If no, enter N/A.",
    "If yes to any of the above, please explain. If no, enter N/A.",
    "If yes to question 1, please explain. If no, enter N/A.",
])
def test_never_for_more_questions_than_the_one_above(asks):
    fired = above("Yes", "Have you ever been terminated?") | {"id": "0"}
    assert put([fired, above("No"), box(asks)]) != "N/A"

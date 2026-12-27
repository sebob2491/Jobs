"""A box in a window of the page's own (an Eightfold site's "Please review before continuing") answers to that window's
words, not to what stands behind it."""

from urllib.parse import urlencode

import pytest

from job_apply import pipeline
from job_apply.pipeline import Applier

from conftest import fixture_url, run
from test_pipeline import EIGHTFOLD

TALENT = "Join our talent community to hear about future openings."


def ticked(srv, not_modal=False, **query):
    run(srv.browser.goto(fixture_url(EIGHTFOLD) + "?" + urlencode(query)))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    button = next(a for a in data["actions"] if a["text"].strip() == "Create an account")
    run(srv.browser.click(button["id"]))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    if not_modal:
        page = run(srv.browser.page())
        run(page.evaluate("() => document.getElementById('modal').removeAttribute('aria-modal')"))
    boxes = pipeline._consent_boxes(data)
    assert len(boxes) == 1, data["fields"]
    return run(Applier(srv)._said_terms(boxes, in_window=True))


@pytest.mark.parametrize("query", [{}, {"behind": TALENT}])
def test_words_behind_the_window_say_nothing_of_its_box(srv, query):
    assert len(ticked(srv, **query)) == 1


def test_the_windows_own_sign_up_still_leaves_the_box_to_the_person(srv):
    assert ticked(srv, words="By continuing you agree to join our talent community.") == []


def test_a_dialog_that_is_not_modal_is_read_with_the_whole_page(srv):
    assert ticked(srv, not_modal=True, behind=TALENT) == []


def test_the_card_of_a_box_whose_terms_are_in_a_window_says_what_they_agree_to(srv):
    """Edward Jones' run 51866097635: the Yes was asked with nothing said of the window's words."""
    run(srv.browser.goto(fixture_url("site/oracle-terms-window.html")))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    [box] = [f for f in data["fields"] if f["kind"] == "checkbox"]
    question = {"id": box["id"], "kind": "checkbox", "label": box["label"], "required": True}
    [asked] = run(Applier(srv)._said_above([question]))
    assert asked["about"].startswith("Its terms say: ") and "receive text messages" in asked["about"], asked

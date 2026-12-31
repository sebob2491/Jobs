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


def _about(srv, tmp_path, body):
    (tmp_path / "card.html").write_text(f"<!doctype html><html><body><h1>Apply</h1><form>{body}</form></body></html>",
                                        encoding="utf-8")
    run(srv.browser.goto((tmp_path / "card.html").as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    asked = [{"id": f["id"], "kind": f["kind"], "label": f["label"], "required": True} for f in data["fields"]]
    return [q.get("about") or "" for q in run(Applier(srv)._said_above(asked))]


def test_another_boxs_window_is_never_quoted_as_this_ones(srv, tmp_path):
    """The review of 0.4.93: the terms box's card quoted the job alerts' window."""
    said = _about(srv, tmp_path, """
      <input type="checkbox" id="b" required><label for="b">I agree to the
        <a href="#w2">Terms and Conditions</a></label>
      <input type="checkbox" id="c"><label for="c">Send me <a href="#w3">job alerts</a></label>
      <div id="w2" role="dialog" style="display:none"><h2>Terms and Conditions</h2><p>Ordinary terms.</p></div>
      <div id="w3" role="dialog" style="display:none"><h2>job alerts</h2>
        <p>By joining you agree to receive marketing text messages.</p></div>""")
    assert not any("marketing" in about for about in said), said


def test_many_plain_boxes_never_keep_a_releases_words_off_the_card(srv, tmp_path):
    plain = "".join(f'<div><input type="checkbox" id="c{n}" required><label for="c{n}">'
                    f"I am able to work the number {n} rotating shift as posted</label></div>" for n in range(8))
    said = _about(srv, tmp_path, plain + """<p>I hereby release Example Fab from all claims and
      waive any right to a jury trial.</p>
      <div><input type="checkbox" id="z" required><label for="z">Acknowledgment *</label></div>""")
    assert "release Example Fab" in said[-1], said


def test_a_terms_box_whose_link_leads_elsewhere_never_quotes_the_one_window_here(srv, tmp_path):
    said = _about(srv, tmp_path, """
      <input type="checkbox" id="b" required><label for="b">I agree to the
        <a href="https://example.com/terms">Terms and Conditions</a></label>
      <input type="checkbox" id="c"><label for="c">Send me <a href="#w3">job alerts</a></label>
      <div id="w3" role="dialog" style="display:none"><h2>job alerts</h2>
        <p>By joining you agree to receive marketing text messages.</p></div>""")
    assert not any("marketing" in about for about in said), said

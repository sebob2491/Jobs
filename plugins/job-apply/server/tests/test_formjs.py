"""How the page script reads forms: labels, required marks, groups, blocks and ids."""

import itertools
import re
from html import unescape

import pytest
from conftest import browser_available, fixture_url, run

from job_apply import config, pipeline
from job_apply.autofill import anothers_section, is_empty_value, plan_autofill, resolve_field

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


def fields_of(srv, tmp_path, body: str) -> list[dict]:
    page = tmp_path / "form.html"
    # (its encoding said: else Chromium guesses one, now and then the wrong one)
    page.write_text(f"<!doctype html><meta charset=utf-8><html><body>{body}</body></html>", encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    return run(srv.browser.inspect(include_dropdown_options=False))["fields"]


def test_a_form_posting_to_a_research_institute_isnt_a_search_box(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<form action="/embed/job_app?for=toyotaresearchinstitute&token=1">'
                                   '<label for="fn">First Name</label><input id="fn"></form>'
                                   '<form class="jobSearchForm"><label for="q">Keywords</label><input id="q"></form>')
    assert [f["label"] for f in got] == ["First Name"]


def test_an_asterisk_anywhere_in_the_label_means_required(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<p>* indicates a required field</p>'
                                   '<label for="a">* First Name</label><input id="a">'
                                   '<label for="b">Email * (work)</label><input id="b">'
                                   '<label for="c">Middle Name</label><input id="c">')
    assert {f["label"]: f["required"] for f in got} == {"* First Name": True, "Email * (work)": True,
                                                         "Middle Name": False}


def test_a_taleo_question_marked_required_in_its_words_is_required(srv, tmp_path):
    """Kforce's Taleo questionnaire (live, Oct 2026) says a question is required only in its label's
    words ("4. Is any member of your immediate family ...? . Required"): one left empty wasn't asked
    about, and Save and Continue was pressed three times over Taleo's "mandatory question" error. A
    question that merely ends in the word is no such mark."""
    got = fields_of(srv, tmp_path, '<label for="a">1. Are you over the age of 18? . Required</label>'
                                   '<select id="a"><option></option><option>Yes</option><option>No</option></select>'
                                   '<label for="b">Is a driver\'s license required</label>'
                                   '<select id="b"><option></option><option>Yes</option><option>No</option></select>')
    assert [f["required"] for f in got] == [True, False], got


def test_a_gigya_choice_is_required_by_its_data_required_and_marked_while_its_mark_stands(srv, tmp_path):
    """Edwards Vacuum's Create Account (SAP's Gigya screen set, run 61): "Make my profile visible to:" is required
    only by its radios' data-required (its star a label of its own), and after a refused Submit its first radio is
    marked aria-invalid. The group is required, and marked while nothing's chosen; a mark left on one radio after
    another was picked isn't the group's (the review of 0.3.149)."""
    radios = ('<div role="group" aria-labelledby="v"><span id="v">Make my profile visible to:</span>'
              '<input type="radio" name="vis" id="a" data-required="true" aria-invalid="true"{a}>'
              '<label for="a">Anyone</label><input type="radio" name="vis" id="b" data-required="true"{b}>'
              '<label for="b">Only recruiters</label></div>')
    got = fields_of(srv, tmp_path, radios.format(a="", b=""))
    assert [(f["kind"], f["required"], f.get("invalid")) for f in got] == [("radio_group", True, True)], got
    got = fields_of(srv, tmp_path, radios.format(a="", b=" checked"))
    assert [(f["value"], f.get("invalid")) for f in got] == [("Only recruiters", None)], got
    got = fields_of(srv, tmp_path, radios.format(a=" checked", b=""))
    assert [(f["value"], f.get("invalid")) for f in got] == [("Anyone", True)], got


def test_workdays_whole_step_loading_page_is_busy_while_on_show(srv, tmp_path):
    """Baker Tilly's Workday (run 62): a step still loading is Workday's applyFlowLoadingPage, grey bars where the step
    goes: busy while it's on show, and not once it's gone."""
    page = tmp_path / "form.html"
    for style, busy in (("", True), (' style="display: none"', False)):
        page.write_text('<!doctype html><html><body><h2>Create Account/Sign In</h2><div data-automation-id='
                        f'"applyFlowLoadingPage"{style}><div style="height: 40px; width: 300px; background: #eee">'
                        '</div></div></body></html>', encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert bool(run(srv.browser.inspect(include_dropdown_options=False)).get("busy")) is busy, style


def test_a_ukg_number_box_is_read_as_one(srv, tmp_path):
    """UCT's UKG Pro (run 147): a question's text box that keeps only a number (data-automation="numeric-response",
    autoNumeric's) is read as such, for the desk to say so when the site empties an answer from it. A plain text box
    isn't."""
    got = fields_of(srv, tmp_path, '<label for="a">On a scale of 1-5, how do you rate it?</label>'
                                   '<input type="text" id="a" data-automation="numeric-response" '
                                   'data-bind="autoNumeric: answer, settings: { vMax: 999 }">'
                                   '<label for="b">Years of experience</label><input type="text" id="b" '
                                   'data-bind="autoNumeric: years">'
                                   '<label for="c">Your answer</label><input type="text" id="c" data-bind="value: x">')
    assert [f.get("numeric") for f in got] == [True, True, None], got


def test_a_please_wait_on_show_is_busy(srv, tmp_path):
    """EY's posting (run 147) said "Please wait..." while the site sent the applicant on to SuccessFactors: busy while
    on show. Those words alone, with their dots; never words that only begin so, a bare "Loading", one hidden, or a
    screen reader's alone."""
    page = tmp_path / "form.html"
    for html, busy in (('<div role="alert"><span class="spin"></span>Please wait...</div>', True),
                       ('<p>Loading, please wait…</p>', True),
                       ('<span>Redirecting you...</span>', True),
                       ('<p>Loading docks and warehouse experience...</p>', False),
                       ('<p>Please wait for a recruiter to contact you...</p>', False),
                       ('<span>Loading</span>', False),
                       ('<div role="alert" hidden>Please wait...</div>', False),
                       ('<div style="position: absolute; width: 1px; height: 1px; overflow: hidden">Loading...</div>',
                        False)):
        page.write_text(f"<!doctype html><html><body><h1>Job description</h1><button>Apply now</button>{html}"
                        "</body></html>", encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert bool(run(srv.browser.inspect(include_dropdown_options=False)).get("busy")) is busy, html
    # never an error either, whatever its box says it is (the review of run 147's fixes: "Redirecting you...")
    for said in ("Please wait...", "Redirecting you...", "Redirecting…"):
        page.write_text(f'<!doctype html><meta charset=utf-8><div role="alert">{said}</div>', encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert run(srv.browser.inspect(include_dropdown_options=False))["errors"] == [], said


def test_workdays_step_body_with_only_its_loading_dots_is_busy(srv, tmp_path):
    """Grand Canyon University's Workday (run 69): its Create Account/Sign In step's body under the progress bar was
    only Workday's three loading dots, boxes with no words and no automation id: busy. Not a body with words, a box to
    fill or a picture, nor one with fewer than three drawn boxes (empty wrappers aren't dots), nor one hidden, nor the
    same outside Workday's apply flow; and never a real step drawn (Onto's and Intel's, captured live)."""
    dot = '<div style="width: 8px; height: 8px; background: #ccd"></div>'
    dots = f'<div style="display: flex; gap: 6px">{dot * 3}</div>'
    flow = ('<div data-automation-id="applyFlowPage"><main><div><ol data-automation-id="progressBar">'
            '<li>current step 1 of 6 Create Account/Sign In</li></ol></div><div{style}>{body}</div></main></div>')
    page = tmp_path / "form.html"
    for html, busy in ((flow.format(style="", body=dots), True),
                       (flow.format(style="", body=dots + '<p>Sign in to apply</p>'), False),
                       (flow.format(style="", body=dots + '<input aria-label="">'), False),
                       (flow.format(style="", body=dots + '<img alt="" src="data:,">'), False),
                       (flow.format(style="", body=f'<div>{dot * 2}</div><div><div><div></div></div></div>'), False),
                       (flow.format(style=' style="display: none"', body=dots), False),
                       ('<main><div><ol><li>step 1</li></ol></div><div>' + dots + '</div></main>', False)):
        page.write_text(f"<!doctype html><html><body>{html}</body></html>", encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert bool(run(srv.browser.inspect(include_dropdown_options=False)).get("busy")) is busy, html
    for live in ("live-onto-innovation.html", "live-intel.html"):  # (Workday steps drawn, captured live)
        run(srv.browser.goto(fixture_url(f"live/{live}")))
        assert not run(srv.browser.inspect(include_dropdown_options=False)).get("busy"), live


def test_a_hidden_file_box_is_named_by_its_own_upload_button(srv, tmp_path):
    """EMD Electronics' Phenom application (Oct 2026): the resume's file box is hidden beside its
    "Upload Resume/CV" button, after an "or" between it and Apply With LinkedIn, under a header
    that's a plain paragraph. It was read as "or", so the resume never went in."""
    got = fields_of(srv, tmp_path, '<div class="resume-group"><span class="sr-only">Upload options</span>'
                                   '<p>Your resume/CV is required - upload your document here to get started!*</p>'
                                   '<ul><li><button type="button">Apply With LinkedIn</button></li></ul>'
                                   '<div class="apply-or-line"><span class="apply-or-box">or</span></div>'
                                   '<div class="resume-upload-wrapper"><input type="file" style="display: none;">'
                                   '<button type="button">Upload Resume/CV</button></div></div>'
                                   '<div><h4>Cover Letter</h4><div><input type="file" style="display: none;">'
                                   '<button type="button">Upload</button></div></div>')
    assert [(f["kind"], f["label"]) for f in got] == [("file", "Upload Resume/CV"), ("file", "Cover Letter")]
    # only the upload button right after its own hidden box, and only one that says what it takes
    got = fields_of(srv, tmp_path, '<div><h4>Documents</h4><input type="file" aria-label="Upload" hidden>'
                                   '<button type="button">Upload Resume</button><input type="file" aria-label="Upload" '
                                   'hidden><button type="button">Upload Cover Letter</button></div>'
                                   '<h4>Transcript</h4><div><input type="file" aria-label="Attach" hidden>'
                                   '<button type="button">Clear selection</button><button type="button">Attach</button>'
                                   '</div><form><h3>Portfolio</h3><label for="r">Attach</label>'
                                   '<input type="file" id="r"><button type="submit">Submit application</button></form>')
    assert [f["label"] for f in got] == ["Upload Resume", "Upload Cover Letter", "Transcript", "Portfolio"]


def test_a_file_box_reads_only_its_own_files_never_another_boxs(srv, tmp_path):
    """Workday's My Experience (found with the desk's cover letters, Oct 2026): a Resume/CV box with its file listed
    below it, and a Cover Letter box with none (its file kept from before just deleted, for the letter written for the
    job). The empty box read the resume's file as its own, so the letter was never uploaded. Each box reads its own
    list alone, shown file box or hidden one."""
    box = ('<div><h3>{title}</h3><div data-automation-id="formField-{n}"><label id="{n}-label">Upload a file</label>'
           '<div data-automation-id="file-upload-drop-zone">Drop files here or <button type="button">Select files'
           '</button><input type="file" data-automation-id="file-upload-input-ref" aria-labelledby="{n}-label"{hide}>'
           '</div><div>{files}</div></div></div>')
    item = ('<div data-automation-id="file-upload-item"><div data-automation-id="file-upload-item-name">{name}</div>'
            '<div>Successfully Uploaded!</div><button type="button" aria-label="Delete">Delete</button></div>')
    for hide in ("", " hidden"):
        got = fields_of(srv, tmp_path, box.format(title="Resume/CV", n="rs", hide=hide,
                                                  files=item.format(name="2024-resume.pdf"))
                        + box.format(title="Cover Letter", n="cl", hide=hide, files=""))
        assert [f["value"] for f in got if f["kind"] == "file"] == ["2024-resume.pdf", ""], (hide, got)
        got = fields_of(srv, tmp_path, box.format(title="Resume/CV", n="rs", hide=hide, files="")
                        + box.format(title="Cover Letter", n="cl", hide=hide,
                                     files=item.format(name="Sam_Rivera_Cover_Letter.pdf")))
        assert [f["value"] for f in got if f["kind"] == "file"] == ["", "Sam_Rivera_Cover_Letter.pdf"], (hide, got)


def test_a_drop_zones_hidden_twin_is_the_same_uploads_never_another_box(srv, tmp_path):
    """The review of the cover letters: an upload widget with two file inputs of its own (its box, and a drop zone's
    hidden twin with no label of its own) still reads the file listed under it; the walk stops only at another box's
    input (one with a label of its own), as the Cover Letter's below it does."""
    widget = ('<div class="field"><label for="rs">Resume</label><div class="widget"><input type="file" id="rs">'
              '<div class="dz"><input type="file" class="dz-hidden-input" style="display: none"></div></div>'
              '<div><span class="file-name">2024-resume.pdf</span></div></div>')
    other = '<div class="field"><label for="cl">Cover Letter</label><input type="file" id="cl"></div>'
    got = {f["label"]: f["value"] for f in fields_of(srv, tmp_path, widget + other) if f["kind"] == "file"}
    assert got.get("Resume") == "2024-resume.pdf" and got.get("Cover Letter") == "", got


def test_two_boxes_labelled_by_their_groups_legend_and_their_own_words_are_two_uploads(srv, tmp_path):
    """The review's second round: two boxes in a Documents group, each labelled by the group's legend and its own words
    (aria-labelledby "docs-legend rl" and "docs-legend cl"), were taken for one upload (only the first name, the
    legend, was compared), so the Cover letter box read the resume's file as its own."""
    group = ('<fieldset id="docs"><legend id="docs-legend">Documents</legend>'
             '<div class="f"><span id="rl">Resume</span>'
             '<input type="file" id="resume" aria-labelledby="docs-legend rl">'
             '<div class="file-name">2024-resume.pdf</div></div>'
             '<div class="f"><span id="cl">Cover letter</span><input type="file" id="cover" '
             'aria-labelledby="docs-legend cl"></div></fieldset>')
    got = [f["value"] for f in fields_of(srv, tmp_path, group) if f["kind"] == "file"]
    assert got == ["2024-resume.pdf", ""], got
    # (a drop zone's hidden twin named the same way, by the legend and the box's own words, is still the same upload)
    twin = group.replace('aria-labelledby="docs-legend rl">', 'aria-labelledby="docs-legend rl"><input type="file" '
                         'aria-labelledby="docs-legend rl" style="display: none">')
    got = [f["value"] for f in fields_of(srv, tmp_path, twin) if f["kind"] == "file"]
    assert got[0] == "2024-resume.pdf" and got[-1] == "", got


def test_a_shown_box_of_its_own_row_is_another_upload_labelled_or_not(srv, tmp_path):
    """The review's third round: a box with no label of its own inside the Cover letter's field (its own row, shown),
    and two boxes named only by their section's heading, were each taken for the other's twin, so the Cover letter
    box read the resume's file (and no letter went in). A twin is hidden, or beside the box in its own wrapper."""
    wraps = ('<div class="docs"><label for="cover">Cover letter</label>'
             '<div class="row"><input type="file" id="cover"></div>'
             '<div class="row"><span>Resume</span><input type="file" id="resume"></div>'
             '<ul><li class="file-name">2024-resume.pdf</li></ul></div>')
    got = {f["label"]: f["value"] for f in fields_of(srv, tmp_path, wraps) if f["kind"] == "file"}
    assert got.get("Cover letter") == "", got
    shared = ('<section aria-labelledby="docs-h"><h3 id="docs-h">Resume and cover letter</h3>'
              '<div><input type="file" id="resume" aria-labelledby="docs-h"></div>'
              '<div><input type="file" id="cover" aria-labelledby="docs-h"></div>'
              '<ul><li class="file-name">2024-resume.pdf</li></ul></section>')
    got = [f["value"] for f in fields_of(srv, tmp_path, shared) if f["kind"] == "file"]
    assert got == ["", ""], got
    # (a hidden twin with the box's own label, beside it in its field, is still the same upload)
    twin = ('<div class="field"><label id="rl">Resume</label><input type="file" id="resume" aria-labelledby="rl">'
            '<input type="file" class="dz" aria-labelledby="rl" style="display:none">'
            '<div class="file-name">2024-resume.pdf</div></div>'
            '<div class="field"><label id="cl">Cover letter</label><input type="file" id="cover" '
            'aria-labelledby="cl"></div>')
    got = {f["label"]: f["value"] for f in fields_of(srv, tmp_path, twin) if f["kind"] == "file" and f["value"]}
    assert got == {"Resume": "2024-resume.pdf"}, got


WORKDAY_UPLOAD = ('<div data-automation-id="formField-" data-fkit-id="primaryQuestionnaire--a{n}">'
                  '<div id="rich-label{n}"><div data-automation-id="richText"><p><b>{question}</b>{star}</p></div>'
                  '</div><div><div style="width: 100%"><div aria-labelledby="rich-label{n}" '
                  'data-automation-id="a{n}-FileUpload"><div><div data-automation-id="file-upload-drop-zone">'
                  '<div>Drop files here</div><div><div>or</div>'
                  '<button type="button" data-automation-id="select-files"><span>Select files</span></button>'
                  '</div></div><input data-automation-id="file-upload-input-ref" multiple type="file"></div>'
                  '</div></div></div></div>')


def test_a_workday_questionnaire_file_box_is_named_by_its_question(srv, tmp_path):
    """CSN's, NSU's and UNLV's Workday (live run 144): a questionnaire's file boxes were read as "Drop files here or
    Select files", the words of the drop zone before the input, so the cover letter's box wasn't known for one and the
    pause named nothing the person could find. The box's "...-FileUpload" wrapper is labelled (aria-labelledby) by the
    question's own rich text."""
    star = '<abbr class="requiredAsterisk" title="required">*</abbr>'
    got = fields_of(srv, tmp_path, '<div aria-labelledby="sec" role="group"><h3 id="sec">Application Questions</h3>'
                    + WORKDAY_UPLOAD.format(n=155, question="Please upload your Letter of Application/Cover Letter.",
                                            star=star)
                    + WORKDAY_UPLOAD.format(n=156, question="Please upload your Reference Contact Information.",
                                            star="") + '</div>')
    assert [(f["kind"], f["label"], f["required"]) for f in got] == [
        ("file", "Please upload your Letter of Application/Cover Letter.*", True),
        ("file", "Please upload your Reference Contact Information.", False)]


@pytest.mark.parametrize("around", ['section aria-labelledby="h"', 'div aria-labelledby="h"',
                                    'div role="tabpanel" aria-labelledby="h"'])
def test_a_section_labelled_for_its_heading_doesnt_name_each_file_box_in_it(srv, tmp_path, around):
    """The review of the Workday fix (run 144): a section, a plain block or a tab labelled by its heading
    ("Resume and Cover Letter") named every file box in it, so the resume's box could get the cover letter. A wrapper's
    label names a file box only where it holds that box alone and the words before the box say nothing of their
    own."""
    tag = around.split()[0]
    got = fields_of(srv, tmp_path, f'<{around}><h2 id="h">Resume and Cover Letter</h2>'
                                   '<div><span>Resume *</span><input type="file" required></div>'
                                   '<div><span>Cover letter</span><input type="file"></div></' + tag + '>')
    assert [(f["label"], f["required"]) for f in got] == [("Resume *", True), ("Cover letter", False)]
    # nor one box alone in it whose own words name it
    got = fields_of(srv, tmp_path, f'<{around}><h2 id="h">Attachments</h2><div><span>Transcript</span>'
                                   '<input type="file"></div></' + tag + '>')
    assert [f["label"] for f in got] == ["Transcript"]


def test_a_postings_own_header_isnt_the_sites(srv, tmp_path):
    """The review of the Station Casinos fix (run 144): a posting's own <header> in its <article> (its title and its
    Apply) read as the site's header, so its Apply went after a "similar jobs" Apply below it. Only a header or
    navigation outside the page's main part, or its article, is the site's own; its link to the list of jobs is never
    the way in."""
    from job_apply.pipeline import pick_next

    page = tmp_path / "posting.html"
    page.write_text('<!doctype html><html><body><header><a href="https://jobs.example.com/requisitions">Apply Now</a>'
                    '</header><main><article><header><h1>Banquet Server</h1>'
                    '<a href="https://jobs.example.com/job/1001/apply">Apply Now</a></header><p>Serve guests.</p>'
                    '</article><aside><h2>Similar jobs</h2><p>Valet Attendant</p>'
                    '<a href="https://jobs.example.com/job/1002/apply">Apply Now</a></aside></main></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    applies = [a for a in actions if a["text"] == "Apply Now"]
    assert [bool(a.get("site_nav")) for a in applies] == [True, False, False], applies
    assert pick_next(actions, in_form=False)["id"] == applies[1]["id"]


def test_a_drop_zones_words_dont_name_its_file_box(srv, tmp_path):
    """A drop zone's own words, "Drop files here or Select files" (Workday's, live run 144), say nothing about what the
    box takes: they're as generic as "Attach", and the heading before the box names it."""
    got = fields_of(srv, tmp_path, '<div><h4>Cover Letter</h4><div><div><div>Drop files here</div><div>or</div>'
                                   '<button type="button">Select files</button></div><input type="file"></div></div>'
                                   '<div><h4>Transcript</h4><div><div>Drag and drop files here or browse files</div>'
                                   '<input type="file"></div></div>')
    assert [f["label"] for f in got] == ["Cover Letter", "Transcript"]


def test_a_loading_indicator_on_show_is_said(srv, tmp_path):
    """Workday's loading dots where a step's questions go (KLA's, live, Oct 2026), or a spinner marked
    busy, are said; a hidden one, or a step's progress bar with its value, isn't a page loading."""
    def busy(body: str) -> bool:
        page = tmp_path / "busy.html"
        page.write_text(f"<!doctype html><html><body><h2>Application Questions</h2>{body}</body></html>",
                        encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        return bool(run(srv.browser.inspect(include_dropdown_options=False)).get("busy"))

    dots = '<div data-automation-id="loading" style="width: 80px; height: 20px"><span>.</span></div>'
    assert busy(dots)
    assert busy('<div aria-busy="true" style="height: 20px">Loading</div>')
    assert busy('<div role="progressbar" aria-label="Loading" style="height: 20px"></div>')
    assert not busy(dots.replace('style="', 'style="display: none; '))
    assert not busy('<div role="progressbar" aria-valuenow="3" aria-valuemax="6" '
                    'style="height: 20px">step 3 of 6</div>')
    assert not busy('<label for="a">First Name</label><input id="a"><button>Next</button>')


def test_a_sign_ups_boxes_are_marked_aside_but_not_an_applications_own(srv, tmp_path):
    """A box to join a talent community or get job alerts beside the application (its email,
    its consent, a choice of interests) is marked aside, as its Submit is; a short form whose
    own button goes on with the application isn't, whatever its words say of job alerts."""
    got = fields_of(srv, tmp_path, '<form id="tc"><h3>Join our Talent Community</h3><label for="e">Email</label>'
                                   '<input id="e" type="email"><label><input type="checkbox" id="ok"> I agree to join '
                                   'the Talent Community</label><button type="submit">Submit</button></form>'
                                   '<footer><p>Get job alerts</p><label><input type="radio" name="i" value="a"> '
                                   'Engineering</label><label><input type="radio" name="i" value="b"> '
                                   'Operations</label></footer><form><p>Enter your email to start your application. We '
                                   'will also send you job alerts.</p><label for="s">Email to start application</label>'
                                   '<input id="s" type="email"><button type="submit">Apply</button></form>')
    assert [(f["label"], bool(f.get("aside"))) for f in got] == [  # (ticks and choices after the boxes)
        ("Email", True), ("Email to start application", False), ("I agree to join the Talent Community", True),
        ("Get job alerts", True)]


@pytest.mark.parametrize("layout", ["", "?old", "?share"])
def test_a_sign_up_whose_words_stand_outside_its_form_is_beside_the_application(srv, layout):
    """Phenom's postings (the nightly of Dec 23): "Get notified for similar jobs" heads a block whose form holds the
    email box alone, its Submit in it or beside it, so nothing in the form said what it was. Texas Roadhouse's has an
    "Email this job to" form too, for a friend. Each box there and its Submit is marked aside; the job's own ticks
    aren't."""
    run(srv.browser.goto(fixture_url("site/phenom-posting-alerts.html") + layout))
    page = run(srv.browser.inspect(include_dropdown_options=False))
    typed = {f["label"].rstrip("*").strip(): bool(f.get("aside")) for f in page["fields"]
             if f["kind"] == "text" and "Chatbot" not in f["label"]}
    assert len(typed) == (3 if layout == "?share" else 1) and all(typed.values()), typed
    submits = [bool(a.get("aside")) for a in page["actions"] if a["text"] == "Submit"]
    assert submits == [True] * (2 if layout == "?share" else 1), page["actions"]
    assert not any(f.get("aside") for f in page["fields"] if f["kind"] == "checkbox"), page["fields"]


@pytest.mark.parametrize("body", [
    # an application's own step about job alerts: its way on, or its Submit, goes on with the application
    '<div><h2>Get notified about similar jobs</h2><label for="e">Email</label><input id="e" type="email"><button '
    'type="button">Save and Continue</button></div>',
    '<div><h2>Get job alerts</h2><label for="e">Email</label><input id="e" type="email"><button type="button">Submit '
    'Application</button></div>',
    # the application under a heading about alerts far above it, or with a file to give
    '<div><h2>Get job alerts</h2><p>' + 'We are hiring in every store. ' * 14 + '</p><label for="e">Email</label>'
    '<input id="e" type="email"><button type="button">Submit</button></div>',
    '<div><h2>Get notified for similar jobs</h2><label for="e">Email</label><input id="e" type="email"><label for="r">'
    'Resume</label><input id="r" type="file"><button type="button">Submit</button></div>',
    # one whose nearest heading is its own, below a block about alerts
    '<div><div><h2>Get job alerts</h2><p>By email.</p></div><div><h2>Your details</h2><label for="n">Full name</label>'
    '<input id="n"><label for="e">Email</label><input id="e" type="email"><button type="button">Submit</button></div>'
    '</div>',
    # a last question about alerts in a section with no button of its own, the application's Submit below it
    '<div><div><h2>Your details</h2><label for="n">Full name</label><input id="n"></div><div><h3>Job alerts</h3><label '
    'for="e">Email for alerts</label><input id="e" type="email"></div><button type="button">Submit</button></div>',
    # more boxes than a sign-up has
    '<div><h2>Sign up for job alerts and apply</h2><label for="n">Full name</label><input id="n"><label for="e">Email'
    '</label><input id="e" type="email"><label for="p">Phone</label><input id="p"><label for="z">ZIP</label><input '
    'id="z"><button type="button">Submit</button></div>',
    # a page headed by the job itself, whose title speaks of a talent pool
    '<div><h1>Join our Talent Pool: Technician</h1><label for="n">Full name</label><input id="n"><label for="e">Email'
    '</label><input id="e" type="email"><button type="button">Submit</button></div>',
    # the application's last step: its Back beside its Submit (the review of this rule, Dec 23, and those below)
    '<div><h2>Get job alerts</h2><label for="e">Email</label><input id="e" type="email"><button type="button">Back'
    '</button> <button type="button">Submit</button></div>',
    # how to hear about this application, or this one job
    '<div><h2>Get notified about your job application</h2><label for="e">Email</label><input id="e" type="email">'
    '<label for="p">Phone</label><input id="p"><button type="button">Submit</button></div>',
    '<div><h2>Send me updates on this role</h2><label for="e">Email</label><input id="e" type="email"><label for="p">'
    'Phone</label><input id="p"><button type="button">Submit</button></div>',
    # the posting's share links, under a heading of their own, right above a short form
    '<div><h4>Share this job</h4><p><a href="#f">Facebook</a> <a href="#x">X</a></p><form><label for="n">Full name'
    '</label><input id="n"><label for="e">Email</label><input id="e" type="email"><label for="p">Phone</label><input '
    'id="p"><button type="submit">Submit</button></form></div>',
    # a sign-in, or an account to make, under words about alerts
    '<div><div><h2>Job alerts</h2><p>New jobs by email.</p></div><div><p><b>Sign in to apply</b></p><label for="e">'
    'Email</label><input id="e" type="email"><label for="w">Password</label><input id="w" type="password"><button '
    'type="button">Sign In</button></div></div>',
], ids=["way on", "sends it", "far above", "a file", "own heading", "section", "many boxes", "page title", "last step",
        "this application", "this job", "share links", "a sign-in"])
def test_an_applications_boxes_near_words_about_alerts_are_its_own(srv, tmp_path, body):
    """What the block's rule must never take: an application's own boxes and Submit, though alerts are spoken of."""
    file = tmp_path / "near-alerts.html"
    file.write_text(f"<!doctype html><meta charset=utf-8><body>{body}</body>", encoding="utf-8")
    run(srv.browser.goto(file.resolve().as_uri()))
    page = run(srv.browser.inspect(include_dropdown_options=False))
    assert page["fields"] and not any(f.get("aside") for f in page["fields"]), page["fields"]
    assert not any(a.get("aside") for a in page["actions"]), page["actions"]


def test_a_long_page_of_boxes_reads_the_block_round_them_once(srv, tmp_path):
    """Each box asked whether it's a sign-up's by going over every box of the block round it: twice the boxes, four
    times the work (400 boxes in no form: 0.5 s, then 2.8). The block is read once: twice the boxes, twice the work."""
    def looked_at(n):
        file = tmp_path / f"long-{n}.html"
        boxes = "".join(f'<p><label for="b{i}">Question {i}</label><input id="b{i}"></p>' for i in range(n))
        file.write_text("<!doctype html><meta charset=utf-8><body><div><h2>Your details</h2>" + boxes + "</div>"
                        "<script>window.looked = 0; const was = Element.prototype.closest; "
                        "Element.prototype.closest = function (q) { if (q === '[aria-hidden=\"true\"]') "
                        "window.looked++; return was.call(this, q); };</script></body>", encoding="utf-8")
        run(srv.browser.goto(file.resolve().as_uri()))
        page = run(srv.browser.inspect(include_dropdown_options=False))
        assert len(page["fields"]) == n and not any(f.get("aside") for f in page["fields"])
        return run(srv.browser.current_tab.evaluate("() => window.looked"))

    few, many = looked_at(30), looked_at(60)
    assert few and many < few * 3, (few, many)


def test_blocks_with_their_headings_beside_them(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<div><h3>Work Experience 1</h3><div><label for="t1">Job Title</label>'
                                   '<input id="t1"></div><h3>Work Experience 2</h3><div><label for="t2">Job '
                                   'Title</label><input id="t2"></div></div>')
    assert [f.get("section") for f in got] == ["Work Experience 1", "Work Experience 2"]


# A job's Location and From date as a Workday site draws them (live, Oct 2026): the date is a
# fieldset of its own, its legend the date's label. `deeper` puts the date further down its block.
def workday_job(deeper: int = 0) -> str:
    return ('<div role="group" aria-labelledby="p1"><div><h3 id="p1">Work Experience 1</h3></div>'
            '<div data-automation-id="formField-location" data-fkit-id="workExperience-16--location">'
            '<label for="workExperience-16--location">Location</label>'
            '<div><div><input type="text" id="workExperience-16--location" name="location"></div></div></div>'
            '<div data-automation-id="formField-startDate" data-fkit-id="workExperience-16--startDate">'
            + '<div>' * deeper + '<fieldset><legend><label id="label121"><span>From<abbr aria-hidden="true">*</abbr>'
            '</span></label></legend><div id="workExperience-16--startDate" role="group" '
            'data-automation-id="dateInputWrapper" aria-labelledby="hiddenDateValueId-workExperience-16--startDate">'
            '<div id="workExperience-16--startDate-dateSectionMonth"><input role="spinbutton" aria-label="Month" '
            'id="workExperience-16--startDate-dateSectionMonth-input" data-automation-id="dateSectionMonth-input">'
            '</div><div id="workExperience-16--startDate-dateSectionYear"><input role="spinbutton" aria-label="Year" '
            'id="workExperience-16--startDate-dateSectionYear-input" data-automation-id="dateSectionYear-input"></div>'
            '</div></fieldset>' + '</div>' * deeper + '</div></div>')


def test_a_date_in_a_fieldset_of_its_own_is_in_its_jobs_block(srv, tmp_path):
    """The legend of a date's own fieldset ("From") was taken for its block, and dropped as the
    date's own label: a Workday site's 16 From and To boxes were asked bare, with no job named,
    and left empty (live, Oct 2026)."""
    got = fields_of(srv, tmp_path, workday_job())
    assert [(f["label"], f.get("sublabel"), f.get("section")) for f in got] == [
        ("Location", None, "Work Experience 1"), ("From*", "Month", "Work Experience 1"),
        ("From*", "Year", "Work Experience 1")]


def test_a_box_whose_block_isnt_found_takes_its_neighbours_by_their_ids(srv, tmp_path):
    """Where a box's block can't be found above it, Workday's ids still say it: "workExperience-16--"
    begins the ids of every box in that job's block."""
    got = fields_of(srv, tmp_path, workday_job(deeper=12))
    assert [f.get("section") for f in got] == ["Work Experience 1"] * 3, got


def test_radios_with_no_name_or_group_are_one_question(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<p>Are you 18 or older?</p><div>'
                                   '<div role="radio" aria-checked="false" tabindex="0">Yes</div>'
                                   '<div role="radio" aria-checked="false" tabindex="0">No</div></div>')
    groups = [f for f in got if f["kind"] == "radio_group"]
    assert len(groups) == 1 and groups[0]["options"] == ["Yes", "No"]


def test_a_copied_block_gets_ids_of_its_own(srv, tmp_path):
    """A site that adds a block by copying one copies our ids with it."""
    block = '<div class="b"><label>School <input name="s"></label><input type="checkbox"> Current</div>'
    fields_of(srv, tmp_path, block)  # tags the block
    page = run(srv.browser.page())
    run(page.evaluate("() => { const b = document.querySelector('.b'); b.after(b.cloneNode(true)); }"))
    got = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
    ids = [f["id"] for f in got]
    assert len(ids) == 4 and len(set(ids)) == 4


def test_an_unlabelled_box_doesnt_take_the_label_before_it(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<div><span>Phone Number *</span><input name="phone"></div>'
                                   '<div><input name="ext"></div>')
    assert {f["label"]: f["required"] for f in got} == {"Phone Number *": True, "ext": False}


def test_a_check_box_with_no_label_is_named_by_the_words_beside_it(srv, tmp_path):
    """UKG Pro's Create Account (Nikon Precision, live, Oct 2026): its consent box's words sit in a
    span beside it, not in a label, and the box was read with an empty label (and not required, its
    star unseen), so the desk never knew it for the site's terms. The words beside a box are its label,
    within its own wrapper: not words shared with another box."""
    got = fields_of(srv, tmp_path,
                    '<div class="consent"><input id="a" type="checkbox" value=""><span>By checking this box, I have '
                    'read and agree to the <a href="#p">Consent and Privacy Policy</a>*</span></div>'
                    '<div><input id="b" type="checkbox"> <span>Remember this device</span></div>'
                    '<div><div role="checkbox" aria-checked="false" tabindex="0" style="width:12px;height:12px">'
                    '</div><span>Keep me signed in</span></div>'
                    '<div><input id="c" type="checkbox" value=""><input id="d" type="checkbox" value="">'
                    '<span>Words for two boxes</span></div>')
    assert [(f["kind"], f["label"], f["required"]) for f in got] == [
        ("checkbox", "By checking this box, I have read and agree to the Consent and Privacy Policy*", True),
        ("checkbox", "Remember this device", False), ("checkbox", "Keep me signed in", False),
        ("checkbox", "", False), ("checkbox", "", False)]


def test_placeholder_choices_count_as_empty():
    for shown in ("-- Please Select --", "- Select -", "Choose an option", "Please choose", "--"):
        assert is_empty_value(shown), shown
    assert not is_empty_value("Select Engineering")


def page_of(srv, name: str, query: str = "") -> dict:
    run(srv.browser.goto(fixture_url(name) + query))
    return run(srv.browser.inspect(include_dropdown_options=False))


def test_a_resume_the_page_shows_as_uploaded_is_the_boxs_value(srv, tmp_path):
    """Eightfold's resume box is empty again after an upload, beside the file's own buttons
    ("Replace", "Delete file resume.pdf", "Preview file: resume.pdf") under "File upload completed
    successfully" (live, Oct 2026): read as empty, the resume went up again on every pass, and each
    upload brought its notice back."""
    def resume(data):
        return next(f for f in data["fields"] if f["kind"] == "file")
    assert resume(page_of(srv, "site/ai-notice-form.html"))["value"] == ""  # nothing up yet
    assert resume(page_of(srv, "site/ai-notice-form.html", "?uploaded=1"))["value"] == "resume.pdf"
    # without the file's name: its Replace, or the page saying the upload is done
    got = fields_of(srv, tmp_path, '<fieldset><legend>Resume</legend><div role="status">File upload completed '
                                   'successfully</div><div><input type="file"><button type="button">Replace</button>'
                                   '</div></fieldset><label for="fn">First name</label><input id="fn">')
    assert next(f for f in got if f["kind"] == "file")["value"] == "uploaded"


def test_a_dialog_open_over_the_page_is_read_with_its_buttons(srv):
    """Eightfold's notice about its AI screening opens over the whole form as the resume goes up;
    the desk sees it, its heading and all its buttons. A cookie banner is said to be one, and a
    dialog that is the form itself (a sign-in pop-up) or one that's closed isn't a dialog over it."""
    dialogs = page_of(srv, "site/ai-notice-form.html", "?notice=1")["dialogs"]
    assert ([d["heading"] for d in dialogs]
            == ["Notice Related to Example Corp's Use of the Eightfold AI Recruiting Software"])
    assert [b["text"] for b in dialogs[0]["buttons"]] == ["Close", "Cancel", "I Agree"] and not dialogs[0].get("cookie")
    assert "artificial intelligence" in dialogs[0]["text"]
    assert page_of(srv, "site/ai-notice-form.html")["dialogs"] == []
    assert [d.get("cookie") for d in page_of(srv, "site/cookie-form.html")["dialogs"]] == [True]
    assert page_of(srv, "site/signin-header-popup.html", "?start=popup")["dialogs"] == []


def test_what_isnt_a_dialog_over_the_form(srv, tmp_path):
    """Nothing is filled behind a dialog over the form, so only one that waits on an answer counts:
    not a loading overlay (nothing to press), a box's own pop-up (a date picker's calendar, a
    country list), a side panel slid off the window, or a chat widget in a frame of its own."""
    over = 'role="dialog" aria-modal="true" style="position: fixed; inset: 0; background: #fff"'
    form = '<label for="fn">First name</label><input id="fn">'
    chat = ('<iframe style="width: 300px; height: 150px" srcdoc="<div role=&quot;dialog&quot; '
            'aria-modal=&quot;true&quot; style=&quot;position: fixed; inset: 0&quot;><p>Hi! Any questions?</p>'
            '<button>Chat</button></div>"></iframe>')
    for body in (f"<div {over}><p>Loading your application</p></div>",
                 f'<div {over}><button>Previous month</button><table role="grid"><tr>'
                 '<td role="gridcell">1</td></tr></table></div>',
                 f'<div {over}><ul role="listbox"><li role="option">Canada</li></ul><button>Close</button></div>',
                 '<div role="dialog" aria-modal="true" style="position: fixed; top: 0; left: 100%; width: 400px; '
                 'height: 100%"><p>Job cart</p><button>Close</button></div>',
                 chat):
        page = tmp_path / "dialog.html"
        page.write_text(f"<!doctype html><html><body>{form}{body}</body></html>", encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert run(srv.browser.inspect(include_dropdown_options=False))["dialogs"] == [], body
    page.write_text(f'<!doctype html><html><body>{form}<div {over} aria-label="Before you apply">'
                    '<p>Read this first.</p><button>OK</button></div></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    assert ([d["heading"] for d in run(srv.browser.inspect(include_dropdown_options=False))["dialogs"]]
            == ["Before you apply"])


def test_a_jquery_ui_selectmenu_is_read_as_its_hidden_select(srv, tmp_path):
    """BrassRing's security question (runs 67 to 77): a jQuery UI selectmenu, a span button ("<id>-button") standing in
    for a hidden select, whose choices and whether it's required are the select's. Its placeholder chosen is no
    choice, whatever its value ("", or "-1"). Another element acting as a list's button with no select behind it (a
    header's language picker) isn't the form's; an input with that role still is."""
    def menu(sid: str, label: str, placeholder: str, picked: str = "") -> str:
        return (f'<label for="{sid}-button">{label}</label><select id="{sid}" required style="display:none">'
                f'<option value="{placeholder}">Select question</option><option value="0"'
                f'{" selected" if picked else ""}>In what city were you born?</option></select>'
                f'<span id="{sid}-button" role="button" tabindex="0" aria-haspopup="listbox" aria-owns="{sid}-menu">'
                f'<span class="ui-selectmenu-text">{picked or "Select question"}</span></span>'
                f'<ul id="{sid}-menu" role="listbox"></ul>')

    fields = fields_of(srv, tmp_path, menu("q1", "Question 1", "") + menu("q2", "Question 2", "-1")
                       + menu("q3", "Question 3", "", "In what city were you born?")
                       + '<span role="button" aria-haspopup="listbox" id="lang">English</span>'
                       + '<input role="button" aria-haspopup="listbox" id="pick" aria-label="Pick a site">')
    got = {f["label"]: (f["kind"], f.get("value"), f.get("required")) for f in fields}
    assert got == {"Question 1": ("listbox", "", True), "Question 2": ("listbox", "", True),
                   "Question 3": ("listbox", "In what city were you born?", True),
                   "Pick a site": ("text", "", False)}, got


@pytest.mark.parametrize("query", ["", "?modelonly"])
def test_a_jquery_ui_multiselect_takes_its_choice_once_and_reads_it_back(srv, query):
    """BrassRing's EEO step (Edward Jones, run 87): "Please check each applicable box" is a multiselect over a hidden
    <select multiple>, its button always "Choose...", what's ticked listed under it. The desk ticked a choice, read the
    button as not showing it, and clicked the choice again, which unticked it: "Required". A multiselect's choice is
    confirmed by what it has ticked, never clicked twice, and read back as the box's value; the step then goes on.
    ?modelonly (the review's): a widget that keeps its ticks in its own list alone, the hidden select untouched: read
    from that list, so the same answer given again (a second pass, the person's card) never unticks it."""
    page = page_of(srv, "site/brassring-multiselect.html", query)
    eth = next(f for f in page["fields"] if f["label"].startswith("How would you like to identify your ethnicity"))
    assert (eth["kind"], eth.get("value"), eth.get("required")) == ("listbox", "", True), eth
    done = run(srv.browser.fill([{"id": eth["id"], "value": "Prefer Not to Disclose"}]))
    assert all(r["ok"] for r in done), done
    tab = run(srv.browser.page())
    ticked = run(tab.evaluate("() => Array.from(document.querySelectorAll('#eth-button_selection-list li'))"
                              ".map((li) => li.textContent.trim())"))
    assert ticked == ["Prefer Not to Disclose"], ticked
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"] if f["id"] == eth["id"])
    assert after.get("value") == "Prefer Not to Disclose", after
    # given again, it stays ticked; another answer ticks that one too, the menu opened afresh
    again = run(srv.browser.fill([{"id": eth["id"], "value": "Prefer Not to Disclose"},
                                  {"id": eth["id"], "value": "Asian"}]))
    assert all(r["ok"] for r in again), again
    ticked = run(tab.evaluate("() => Array.from(document.querySelectorAll('#eth-button_selection-list li'))"
                              ".map((li) => li.textContent.trim())"))
    assert ticked == ["Asian", "Prefer Not to Disclose"], ticked
    run(tab.click("#save"))
    run(tab.wait_for_url("**/step1.html", timeout=5000))
    assert run(tab.evaluate("() => sessionStorage.getItem('multi.saved')")) == '["Asian","Prefer Not to Disclose"]'


def test_a_brassring_search_box_for_several_choices_is_read_ticked_once_and_read_back(srv):
    """BrassRing's second race question (Edward Jones, run 88): "Please check each applicable box" drawn as a search box
    (type=search, role=combobox) standing for a hidden <select multiple> that holds only "Choose...". The form reader
    passed it over as a site's search box, so it was never answered and its "Required" stopped the step. It's read as
    the question, with what's ticked (its pills) as its value; its list opens on the Down key, a choice past its first
    page of 15 is found by typing, and each is clicked once: given again, it stays ticked."""
    page = page_of(srv, "site/brassring-autocomplete-multi.html")
    race = next((f for f in page["fields"] if f["label"].startswith("How would you like to identify your race")), None)
    assert race is not None, page["fields"]
    assert (race["kind"], race.get("value"), race.get("required"), race.get("multiple")) == ("combobox", "", True, True)
    done = run(srv.browser.fill([{"id": race["id"], "value": "Decline to self-identify", "pick_only": True}]))
    assert all(r["ok"] for r in done), done
    tab = run(srv.browser.page())
    pills = "() => Array.from(document.querySelectorAll('.selectionList li')).map((li) => li.firstChild.textContent)"
    assert run(tab.evaluate(pills)) == ["Prefer Not to Disclose"]
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"] if f["id"] == race["id"])
    assert after.get("value") == "Prefer Not to Disclose", after
    again = run(srv.browser.fill([{"id": race["id"], "value": "Prefer Not to Disclose", "pick_only": True},
                                  {"id": race["id"], "value": "White", "pick_only": True}]))
    assert all(r["ok"] for r in again), again
    assert run(tab.evaluate(pills)) == ["Prefer Not to Disclose", "White"]
    assert not run(tab.evaluate("() => !!document.getElementById('race-input_listbox')"))  # (its list closed after)
    run(tab.click("#save"))
    run(tab.wait_for_url("**/step1.html", timeout=5000))
    assert run(tab.evaluate("() => sessionStorage.getItem('race.saved')")) == '["Prefer Not to Disclose","White"]'


@pytest.mark.parametrize("query, given, ticked", [
    ("?reversed", ["Asian"], ["Asian"]),  # never its first page's near neighbour ("South Asian")
    ("?options", ["White"], ["White"]),  # past its first page though the select lists it: searched for
    # a row's words besides its pill's: given again, never unticked
    ("?hidden", ["Asian", "Asian", "Asian"], ["Asian"]),
    ("?reversed&hidden", ["Asian", "Asian"], ["Asian"]),  # both: the narrowed list's nearest, not the first page's
])
def test_a_brassring_search_box_ticks_the_answer_itself_once(srv, query, given, ticked):
    """The review of 0.3.169: on BrassRing's search box for several choices, the answer is the one ticked (searched for
    where its first page shows only a near one, or none), and a choice already ticked is never clicked again, whatever
    else its row says besides its words."""
    page = page_of(srv, "site/brassring-autocomplete-multi.html", query)
    race = next(f for f in page["fields"] if f["label"].startswith("How would you like to identify your race"))
    for value in given:
        done = run(srv.browser.fill([{"id": race["id"], "value": value, "pick_only": True}]))
        assert all(r["ok"] for r in done), done
    tab = run(srv.browser.page())
    pills = "() => Array.from(document.querySelectorAll('.selectionList li')).map((li) => li.firstChild.textContent)"
    assert run(tab.evaluate(pills)) == ticked


def test_an_oracle_multi_select_is_read_from_its_pills_and_ticked_once(srv):
    """Oracle's cx-multi-select (Mission Support and Test Services' question 7, the nightly's run 144): a box whose
    choices, once ticked, show as pills under it. Its pills weren't read, so a pick that went in read as empty: the
    desk's second try at the answer clicked the choice again, which unticked it, and the same question was asked seven
    rounds. Its value is its pills; a choice is clicked once, only where it isn't ticked, and taken where its pill then
    shows; the list is closed after (the widget sets the answer only then)."""
    page = run(srv.browser.goto(fixture_url("site/oracle-multiselect.html")))
    assert page["fields"] == 2, page
    form = run(srv.browser.inspect(include_dropdown_options=True))
    q7 = next(f for f in form["fields"] if f["label"].startswith("7. Have you ever worked for Example Labs"))
    assert (q7["kind"], q7.get("value"), q7.get("required")) == ("combobox", "", True), q7
    assert "N/A" in q7.get("options", []), q7
    tab = run(srv.browser.page())
    pills = ("() => Array.from(document.querySelectorAll('.cx-multi-select-pill__value-text'))"
             ".map((p) => p.textContent.trim())")
    for _ in range(2):  # (given again, a second try or a second pass: it stays ticked)
        done = run(srv.browser.fill([{"id": q7["id"], "value": "N/A"}]))
        assert all(r["ok"] for r in done), done
        assert run(tab.evaluate(pills)) == ["N/A"]
        assert run(tab.evaluate("() => window.committed")) == ["N/A"]  # (its list closed: the answer set)
        after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]
                     if f["id"] == q7["id"])
        assert after.get("value") == "N/A", after


def _shift_pills(srv):
    run(srv.browser.goto(fixture_url("site/oracle-pills.html")))
    form = run(srv.browser.inspect(include_dropdown_options=False))
    return next(f for f in form["fields"] if f["label"] == "Preferred shift?"), form["fields"]


def test_oracle_pills_for_several_choices_are_read_as_a_group_to_tick_every_one_that_applies(srv):
    """Station Casinos' "Preferred shift?" (the nightly of Dec 4): its choices are buttons with a plus icon in a
    list, the question's label above them with a star. They weren't read, so the question was neither answered nor
    asked, and Submit stayed greyed. Read as a group of check boxes: its label, required, its five choices, nothing
    chosen; a single-choice list beside it (role=radio) is a radio group, its chosen pill read as its value."""
    shift, fields = _shift_pills(srv)
    assert (shift["kind"], shift["required"], shift["value"]) == ("checkbox_group", True, []), shift
    assert shift["options"] == ["All", "Day", "Grave", "Relief", "Swing"], shift
    weekends = next(f for f in fields if f["label"] == "Willing to work weekends?")
    assert (weekends["kind"], weekends["value"]) == ("radio_group", "No"), weekends
    tab = run(srv.browser.page())
    for name in ("Day", "Swing"):
        run(tab.get_by_role("button", name=name).click())
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]
                 if f["label"] == "Preferred shift?")
    assert after["value"] == ["Day", "Swing"], after


def test_filling_oracle_pills_presses_each_chosen_one_once_and_never_one_already_chosen(srv):
    """Pressing a pill chosen already unchooses it: the pills asked for are pressed only where they aren't chosen, and
    read back."""
    shift, _ = _shift_pills(srv)
    tab = run(srv.browser.page())
    run(tab.get_by_role("button", name="Grave").click())
    run(tab.evaluate("() => { window.presses = []; }"))
    for _ in range(2):  # (given again, a second try or pass: still chosen, not pressed again)
        done = run(srv.browser.fill([{"id": shift["id"], "value": ["Grave", "Day"]}]))
        assert all(r["ok"] for r in done), done
    assert run(tab.evaluate("() => window.presses")) == ["Day"]
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]
                 if f["label"] == "Preferred shift?")
    assert sorted(after["value"]) == ["Day", "Grave"], after


def test_filling_a_single_choice_oracle_pill_takes_it_where_the_page_marks_it_by_class_only(srv):
    _, fields = _shift_pills(srv)
    weekends = next(f for f in fields if f["label"] == "Willing to work weekends?")
    done = run(srv.browser.fill([{"id": weekends["id"], "value": "Yes"}]))
    assert all(r["ok"] for r in done), done
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]
                 if f["label"] == "Willing to work weekends?")
    assert after["value"] == "Yes", after


def _pill(name: str, cls: str = "", attrs: str = "", icon: str = "") -> str:
    return (f'<li role="listitem"><button type="button" class="cx-select-pill-section {cls}" {attrs}>'
            f'<span class="cx-select-pill-name">{name}</span>{icon}</button></li>')


_UNCHOSEN_PILLS = {
    "Svg plus": _pill("Svg plus", icon='<svg class="icon-plus"><path d="M0 0"/></svg>'),
    "Info": _pill("Info", icon='<span class="cx-select-pill__info-icon"></span>'),
    "Chevron": _pill("Chevron", icon='<i class="chevron-icon"></i>'),
    "Pressed false": _pill("Pressed false", attrs='aria-pressed="false"',
                           icon='<span class="cx-select-pill__check-icon"></span>'),
    "Active": _pill("Active", cls="cx-select-pill-section--active",
                    icon='<span class="cx-select-pill__plus-icon"></span>'),
    "Checkbox icon": _pill("Checkbox icon", icon='<span class="checkbox-icon closest-icon"></span>'),
    "Plain": _pill("Plain"),
}
_CHOSEN_PILLS = {
    "Selected": _pill("Selected", cls="cx-select-pill-section--selected",
                      icon='<span class="cx-select-pill__plus-icon"></span>'),
    "Pressed true": _pill("Pressed true", attrs='aria-pressed="true"'),
    "Check icon": _pill("Check icon", icon='<span class="cx-select-pill__check-icon"></span>'),
    "Svg close": _pill("Svg close", icon='<svg class="iconClose"><path d="M0 0"/></svg>'),
}


def test_an_oracle_pill_is_read_chosen_only_by_a_sure_mark(srv, tmp_path):
    """A pill read as chosen when it isn't is neither answered nor asked, and the browser never presses it (the
    review of the pills' commit): an SVG plus icon (its className no string), an info or chevron icon, aria-pressed
    "false" with any icon, a --active class (focus or hover), a class that only holds "checkbox" or "closest": none is
    chosen. A --selected class, aria-pressed "true", or an icon that says check (or close, SVG too) is."""
    from job_apply.formjs import CHOICE_ON_JS

    pills = "".join(list(_UNCHOSEN_PILLS.values()) + list(_CHOSEN_PILLS.values()))
    got = fields_of(srv, tmp_path, '<label>Which apply?</label><ul role="list" aria-label="Which apply?" '
                                   f'class="cx-select-pills-container">{pills}</ul>')
    group = next(f for f in got if f["label"] == "Which apply?")
    assert group["kind"] == "checkbox_group", group
    assert sorted(group["value"]) == sorted(_CHOSEN_PILLS), group
    tab = run(srv.browser.page())
    on = {name: run(tab.get_by_role("button", name=name, exact=True).evaluate(CHOICE_ON_JS))
          for name in list(_UNCHOSEN_PILLS) + list(_CHOSEN_PILLS)}
    assert on == {**{n: False for n in _UNCHOSEN_PILLS}, **{n: True for n in _CHOSEN_PILLS}}, on


def test_a_single_choice_oracle_pill_marked_false_is_not_chosen_whatever_its_class(srv, tmp_path):
    """role=radio with aria-checked "false" beside a --selected class: the page's own word wins, not chosen."""
    radios = ('<label>Willing?</label><ul aria-label="Willing?" class="cx-select-pills-container" role="radiogroup">'
              '<li><button type="button" role="radio" aria-checked="false" '
              'class="cx-select-pill-section cx-select-pill-section--selected">Yes</button></li>'
              '<li><button type="button" role="radio" aria-checked="false" class="cx-select-pill-section">No</button>'
              '</li></ul>')
    got = next(f for f in fields_of(srv, tmp_path, radios) if f["label"] == "Willing?")
    assert (got["kind"], got["value"]) == ("radio_group", ""), got


def test_a_list_of_one_oracle_pill_is_still_its_question_with_one_choice(srv, tmp_path):
    """A pill list with a single pill ("Preferred shift?" offering only "Day") stays the question's group (its label
    the list's, its choice the pill), never read as a lone check box named after the pill."""
    got = fields_of(srv, tmp_path, '<label>Preferred shift?</label><ul role="list" aria-label="Preferred shift?" '
                                   f'class="cx-select-pills-container">{_pill("Day")}</ul>')
    assert [(f["kind"], f["label"], f.get("options"), f["value"]) for f in got] \
        == [("checkbox_group", "Preferred shift?", ["Day"], [])], got


def test_a_single_choice_oracle_pill_chosen_by_its_class_alone_is_never_pressed_again(srv):
    """Playwright reads a role=radio pill with no aria-checked as unchecked, and would press it: _set_checked leaves a
    pill already as wanted alone (a press could unchoose it)."""
    _, fields = _shift_pills(srv)
    weekends = next(f for f in fields if f["label"] == "Willing to work weekends?")
    tab = run(srv.browser.page())
    run(tab.evaluate("() => { window.presses = []; }"))
    done = run(srv.browser.fill([{"id": weekends["id"], "value": "No"}]))
    assert all(r["ok"] for r in done), done
    assert run(tab.evaluate("() => window.presses")) == []


@pytest.mark.parametrize("query", ["?refuse", "?rowonly"])
def test_an_oracle_multi_select_that_wont_take_a_pick_says_so(srv, query):
    """A pick the box doesn't take (no pill after the click) is said, for the person to tick it, never taken for an
    answer: read as filled, the same question would come back each round with the desk sure it had answered it.
    ?rowonly (the review's): its row marked selected, as one the pointer is over, is no pick without its pill."""
    page_of(srv, "site/oracle-multiselect.html", query)
    form = run(srv.browser.inspect(include_dropdown_options=True))
    q7 = next(f for f in form["fields"] if f["label"].startswith("7. Have you ever worked for Example Labs"))
    done = run(srv.browser.fill([{"id": q7["id"], "value": "N/A"}]))
    assert not done[0]["ok"] and "desk's browser window" in done[0]["error"], done
    after = next(f for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"] if f["id"] == q7["id"])
    assert after.get("value") == "", after


def test_a_security_answer_put_in_is_never_read_back_nor_saved(srv, tmp_path):
    """An account's security answer from the desk's card (the review of the card): its box is marked before it's filled,
    so it reads back "(set)", as a password, even where the box held it already ("already set"), shows as dots, and
    a saved page (a stop's, a problem report's) holds neither it nor a picture of it."""
    fields = fields_of(srv, tmp_path, '<label for="a">Question 1 Answer</label><input id="a" value="Flagstaff Ridge '
                                      '1987"><label for="b">Nickname</label><input id="b">')
    ids = {f["label"]: f["id"] for f in fields}
    done = run(srv.browser.fill([{"id": ids["Question 1 Answer"], "value": "Flagstaff Ridge 1987", "secret": True},
                                 {"id": ids["Nickname"], "value": "Sam"}]))
    assert all(r["ok"] for r in done), done
    after = {f["label"]: f["value"] for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]}
    assert after == {"Question 1 Answer": "(set)", "Nickname": "Sam"}, after
    page = run(srv.browser.page())
    assert run(page.evaluate("() => getComputedStyle(document.getElementById('a')).webkitTextSecurity")) == "disc"
    dest = run(srv.browser.snapshot(tmp_path / "saved"))
    saved = "".join(f.read_text(encoding="utf-8") for f in dest.iterdir() if f.suffix in (".html", ".json"))
    assert "Flagstaff" not in saved and "Sam" in saved and not (dest / "screenshot.jpg").exists()


def test_a_security_box_reads_as_answered_only_with_its_answer_seen_going_in(srv, tmp_path):
    """The second review of the card: a list for a security question picked but not taken (the choice isn't one it
    has) stays on its placeholder, whose value can be "-1", or a menu button showing "Select question": marked as the
    person's, it read "(set)" and the account was pressed. A list or menu on its placeholder reads empty, and anything
    in a box the desk marked but didn't see its answer go in reads "(unconfirmed)", never its value; so does a list
    put back on another choice since (the third review: a placeholder "-- Please choose --" the pattern misses)."""
    fields = fields_of(srv, tmp_path, '<label for="q">Question 1</label><select id="q"><option value="-1">Select '
                                      'question</option><option value="0">In what city were you born?</option></select>'
                                      '<label for="m">Question 2</label><button type="button" id="m" '
                                      'aria-haspopup="listbox">Select question</button>'
                                      '<label for="a">Question 1 Answer</label><input id="a" value="Flagstaff">'
                                      '<label for="c">Question 3</label><select id="c"><option value="0">-- Please '
                                      'choose --</option><option value="1">In what city were you born?</option>'
                                      '</select>')
    ids = {f["label"]: f["id"] for f in fields}
    done = run(srv.browser.fill([{"id": ids["Question 1"], "value": "What was your first car?", "secret": True},
                                 {"id": ids["Question 3"], "value": "In what city were you born?", "secret": True}]))
    assert [r["ok"] for r in done] == [False, True], done
    assert {f["label"]: f["value"] for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]}[
        "Question 3"] == "(set)"
    page = run(srv.browser.page())
    run(page.evaluate("ids => ids.forEach((id) => document.querySelector(`[data-ja-id='${id}']`)"
                      ".setAttribute('data-ja-secret', 'pending'))", [ids["Question 2"], ids["Question 1 Answer"]]))
    run(page.evaluate("() => { document.getElementById('c').selectedIndex = 0; }"))  # (put back by the person)
    after = {f["label"]: f["value"] for f in run(srv.browser.inspect(include_dropdown_options=False))["fields"]}
    # (Question 3 back on its "-- Please choose --", which the form reader now reads as the prompt it is: empty, as
    # its other placeholders; never its value, nor "(set)")
    assert after == {"Question 1": "", "Question 2": "", "Question 1 Answer": "(unconfirmed)",
                     "Question 3": ""}, after


def test_a_button_marked_aria_live_is_never_read_as_the_pages_error(srv, tmp_path):
    """BrassRing's application page (probe 81) marks its "Let's get started" button and its "Save and finish later"
    link aria-live, so the form reader read them as the page's errors. A button or a link is never one; the page's
    own alert still is."""
    page = tmp_path / "apply.html"
    page.write_text('<!doctype html><html><body><h1>Senior Analyst</h1><div role="navigation">'
                    '<button type="button" aria-live="assertive">Let\'s get started</button> '
                    '<a href="#" aria-live="assertive">Save and finish later</a></div>'
                    '<div role="alert">Your session will expire in 5 minutes</div></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    assert (run(srv.browser.inspect(include_dropdown_options=False))["errors"]
            == ["Your session will expire in 5 minutes"])


def test_a_boxs_own_label_marked_aria_live_is_never_read_as_the_pages_error(srv, tmp_path):
    """Oracle's apply flow (Mayo Clinic, run 158) draws each checkbox's own label as a live region (role="status",
    aria-live="assertive"), so the form reader read "Disabled Veteran" and the other veteran classifications as the
    page's errors, and the desk's check before calling the job ready asked them as required questions. A box's own
    label is never one; a message drawn as a label (jQuery Validate's <label class="error" for=…>) and the page's own
    alert still are."""
    page = tmp_path / "apply.html"
    boxes = "".join(f'<div class="input-row input-row--checkbox"><input type="checkbox" id="v{i}" '
                    f'aria-labelledby="v{i}-label"><label role="status" aria-live="assertive" for="v{i}">'
                    f'<span id="v{i}-label">{name}</span></label></div>'
                    for i, name in enumerate(["Disabled Veteran", "Recently Separated Veteran"]))
    page.write_text('<!doctype html><html><body><h1>Job application form</h1><form>' + boxes
                    + '<label for="em">Email</label><input id="em" type="email" aria-invalid="true">'
                    '<label id="em-error" class="error" for="em">This field is required.</label>'
                    '<label for="ph">Phone</label><input id="ph" aria-invalid="true">'
                    '<label aria-live="assertive" for="ph">Please enter a phone number</label>'
                    '<label for="zp">ZIP code</label><input id="zp" aria-invalid="true">'
                    '<label aria-live="assertive" for="zp">Passwords don\'t match</label>'
                    '<div role="alert">Enter a valid number.</div></form></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    # (the review of this change: a message drawn as a text box's label, whatever its words, is still the page's)
    assert data["errors"] == ["This field is required.", "Please enter a phone number", "Passwords don't match",
                              "Enter a valid number."], data["errors"]
    assert not any("Veteran" in w for w in data.get("wanted") or []), data.get("wanted")


def test_a_job_alert_sign_up_with_three_boxes_is_beside_the_application(srv, tmp_path):
    """CommonSpirit's careers search (Dignity Health, run 82): its job alert sign-up, "Sign up for Job Alerts", has five
    boxes (an email, a job category, a location, Remote and Job Type) and a spam trap hidden from the eye, more than a
    footer's one or two, so it was read as the page's form: the desk filled the person's email into it and asked for its
    category and location. A form whose own heading says it's a sign-up for job alerts is beside the application, and
    so is its Submit."""
    run(srv.browser.goto(fixture_url("site/careers-search-job-alert.html")))
    page = run(srv.browser.inspect(include_dropdown_options=False))
    aside = {f["label"].rstrip("*"): bool(f.get("aside")) for f in page["fields"]}
    assert (set(aside) >= {"Email Address", "Job Category", "Location", "Remote", "Job Type"}
            and all(aside.values())), aside
    assert [bool(a.get("aside")) for a in page["actions"] if a["text"].strip() == "Submit"] == [True], page["actions"]


_APPLICATION = ('<label for="fn">First name*</label><input id="fn" required><label for="ln">Last name*</label><input '
                'id="ln" required><label for="em">Email*</label><input id="em" type="email" required>')


@pytest.mark.parametrize("body", [
    # a last step headed about job alerts, whose own button sends the application
    '<form><h2>Job Alerts and Communication Preferences</h2><p>Would you like to receive text messages about your '
    'application?</p><label><input type="radio" name="sms" value="y" required> Yes</label><label><input type="radio" '
    'name="sms" value="n"> No</label><label><input type="checkbox" name="certify" required> I certify that the '
    'information I provided is true</label><label for="sig">Electronic signature</label><input id="sig" name="sig" '
    'required><button type="button">Back</button><button type="submit">Submit Application</button></form>',
    # a form around the whole page: a newsletter's heading hidden in it, a sign-in in its main
    '<form id="aspnetForm"><div style="display:none"><h2>Subscribe to our newsletter</h2></div><header><a href="#">Home'
    '</a></header><main><h1>Candidate Login</h1><label for="u">Email</label><input id="u" type="email"><label for="p">'
    'Password</label><input id="p" type="password"><button type="submit">Sign In</button></main></form>',
    # and one with a list of similar jobs beside the application
    '<form id="form1"><aside><h3>Similar Jobs</h3><a href="#">Technician II</a></aside><main><h1>Apply: Technician</h1>'
    '<label for="n">Full name</label><input id="n" required><label for="e">Email</label><input id="e" type="email" '
    'required><label for="ph">Phone</label><input id="ph" type="tel" required><button type="submit">Submit</button>'
    '</main></form>',
    # (the second review's) an evergreen posting for a talent pool, its title the form's heading
    '<form><h2>Manufacturing Technician - Talent Pool</h2>' + _APPLICATION
    + '<button type="submit">Submit</button></form>',
    # a way on read by its words, not its value alone ("Submit Application", value "Submit"), and Taleo's input buttons
    '<form><h2>Job Alerts and Communication Preferences</h2><p>Would you like texts?</p><label><input type="radio" '
    'name="sms" value="y" required> Yes</label><label><input type="radio" name="sms" value="n"> No</label><label>'
    '<input type="checkbox" name="certify" required> I certify</label><label for="sig">Electronic signature</label>'
    '<input id="sig" required><button type="submit" name="act" value="Submit">Submit Application</button></form>',
    '<form><h2>Newsletter</h2>' + _APPLICATION + '<input type="button" value="Save and Continue"></form>',
    '<form><h2>Get Job Alerts</h2><label for="ph">Mobile phone</label><input id="ph" type="tel"><a class="btn" '
    'href="javascript:void(0)">Next</a></form>',
    # and a sign-up's heading far above the application's boxes in a form around the page
    '<form id="aspnetForm"><div class="top"><h3>Get Job Alerts</h3><a href="/alerts">Sign up</a></div><div><div>'
    'Technician</div><p>' + 'We are hiring. ' * 30 + '</p>' + _APPLICATION
    + '<button type="submit">Submit</button></div></form>',
], ids=["last step", "whole page", "similar jobs", "talent pool", "button value", "input button", "link", "far above"])
def test_a_form_whose_heading_isnt_its_own_or_that_applies_isnt_a_job_alert_sign_up(srv, tmp_path, body):
    """The reviews of 0.3.164: the job alert rule reads a form's own heading, the nearest one shown before its boxes and
    close above them, that names a sign-up, in a form that isn't the page's frame, and never one whose own way on goes
    on with an application, by any of its words."""
    assert not any(f.get("aside") for f in fields_of(srv, tmp_path, body))


def test_a_form_whose_kind_is_a_job_alert_is_beside_the_application(srv, tmp_path):
    """A form the site itself names a job alert's (data-form-type "JobAlert", however it's spelled), heading or not."""
    fields = fields_of(srv, tmp_path, '<form data-form-type="JobAlert"><label for="e">Email</label><input id="e" '
                       'type="email"><label for="c">Category</label><select id="c"><option>A</option></select><label '
                       'for="l">Location</label><input id="l"><button type="submit">Submit</button></form>')
    assert fields and all(f.get("aside") for f in fields), fields


def test_a_groups_question_written_inside_it_as_a_paragraph_is_its_label(srv, tmp_path):
    """The review of Oct 15: a radio group whose question is written inside its fieldset as a plain paragraph (no
    legend) read as label "", so nothing could answer it. Its first words before the first choice are its question; a
    choice's own label never is, and a legend still comes first."""
    got = fields_of(srv, tmp_path, '<fieldset><input type="radio" name="x0" value="a" id="x0a">'
                                   '<label for="x0a">A</label><input type="radio" name="x0" value="b" id="x0b"><label '
                                   'for="x0b">B</label></fieldset><fieldset><p>Are you at least 18 years of age?</p>'
                                   '<div><input type="radio" name="q1" value="yes" id="q1y">'
                                   '<label for="q1y">Yes</label><input type="radio" name="q1" value="no" id="q1n">'
                                   '<label for="q1n">No</label></div></fieldset>'
                                   '<fieldset><label for="q2y">Yes</label><input type="radio" name="q2" id="q2y">'
                                   '<label for="q2n">No</label><input type="radio" name="q2" id="q2n"></fieldset>'
                                   '<fieldset><legend>Do you need sponsorship?</legend><p>Choose one.</p>'
                                   '<input type="radio" name="q3" id="q3y"><label for="q3y">Yes</label>'
                                   '<input type="radio" name="q3" id="q3n"><label for="q3n">No</label></fieldset>')
    labels = [f["label"] for f in got if f["kind"] == "radio_group"]
    assert labels[1:] == ["Are you at least 18 years of age?", "", "Do you need sponsorship?"], labels


def test_a_box_in_a_wrapper_folded_shut_isnt_read_as_shown(srv, tmp_path):
    """The review of Oct 15: a box inside a wrapper folded shut (an accordion closed: height 0, its overflow hidden)
    keeps its own size, and was read as shown: the desk filled, or asked about, a box the person can't see. An open
    wrapper's box is read as before."""
    got = fields_of(srv, tmp_path, '<div style="height: 0; overflow: hidden"><label for="a">Folded Box</label>'
                                   '<input id="a"></div>'
                                   '<div style="overflow: hidden"><label for="b">Open Box</label><input id="b"></div>'
                                   '<label for="c">Plain Box</label><input id="c">')
    assert [f["label"] for f in got] == ["Open Box", "Plain Box"]
    # (the review of 0.3.188: a fixed dialog, a modal dialog and a box placed against a wrapper outside the folded one
    # are drawn wherever the folded wrapper is: read)
    got = fields_of(srv, tmp_path, '<div style="overflow: hidden"><div role="dialog" aria-modal="true" '
                                   'style="position: fixed; inset: 10%; background: #fff">'
                                   '<label for="fn">Fixed Box</label><input id="fn"></div></div>'
                                   '<div style="overflow: hidden"><dialog id="d"><label for="u">Modal Box</label>'
                                   '<input id="u"></dialog></div><script>document.getElementById("d").showModal()</scri'
                                   'pt>')
    assert [f["label"] for f in got] == ["Fixed Box", "Modal Box"], got
    got = fields_of(srv, tmp_path, '<div style="position: relative"><div style="overflow: hidden">'
                                   '<div style="position: absolute; top: 40px"><label for="a">Placed Box</label>'
                                   '<input id="a"></div></div></div>')
    assert [f["label"] for f in got] == ["Placed Box"], got


def test_a_progress_bar_drawn_fully_transparent_is_no_sign_of_loading(srv, tmp_path):
    """The review of Oct 15: a progress bar left on the page at opacity 0 (itself or a wrapper) kept the page "busy",
    and the desk waited for nothing. One that can be seen still is."""
    page = tmp_path / "form.html"
    bar = '<div role="progressbar" style="width: 200px; height: 8px; background: #08c"></div>'
    for wrap, busy in (("{}", True), ('<div style="opacity: 0">{}</div>', False),
                       (bar.replace('background', 'opacity: 0; background'), False)):
        page.write_text('<!doctype html><html><body><label for="n">Name</label><input id="n">'
                        + (wrap.format(bar) if "{}" in wrap else wrap) + '</body></html>', encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        assert bool(run(srv.browser.inspect(include_dropdown_options=False)).get("busy")) is busy, wrap


def test_an_id_a_page_set_itself_is_never_made_into_a_selector(srv, tmp_path):
    """The review of Oct 15: the form reader kept a data-ja-id a page had set itself, and the desk's selectors were
    made from it: one with quotes in it could steer a fill to another box. Only an id of the reader's own shape is kept;
    a selector is never made from any other."""
    from job_apply.browser import _by_ja_id

    got = fields_of(srv, tmp_path, '<label for="a">Name</label><input id="a" data-ja-id=\'x"], [id="b\'>'
                                   '<label for="b">Other</label><input id="b">')
    assert all('"' not in f["id"] and "]" not in f["id"] for f in got), got
    # (a group's id too: the review of 0.3.188)
    got = fields_of(srv, tmp_path, '<fieldset data-ja-gid=\'x"], [id="b\'><legend>Pick one</legend>'
                                   '<input type="radio" name="r" id="r1" data-ja-gid-member=\'x"], [id="b\'>'
                                   '<label for="r1">A</label><input type="radio" name="r" id="r2">'
                                   '<label for="r2">B</label></fieldset><input id="b">')
    assert all('"' not in f["id"] and "]" not in f["id"] for f in got), got
    assert _by_ja_id("f2-abc17.0") == '[data-ja-id="f2-abc17.0"]'
    for bad in ('x"], [id="b', "a b", ""):
        with pytest.raises(KeyError):
            _by_ja_id(bad)


def test_each_question_in_one_fieldset_is_its_own_and_a_hint_inside_a_group_isnt_one(srv, tmp_path):
    """The review of 0.3.188: a fieldset holding several questions gave each group the first question's words (the
    desk then ticked "Yes" to needing sponsorship from the age answer); a hint inside a group ("Select one") beat the
    question written before it; a hidden "This field is required" became a label."""
    got = fields_of(srv, tmp_path, '<h1>Application Questions</h1><fieldset><p>Are you at least 18 years of age?</p>'
                                   '<div><input type="radio" name="age" id="a1"><label for="a1">Yes</label>'
                                   '<input type="radio" name="age" id="a2"><label for="a2">No</label></div>'
                                   '<p>Will you now or in the future require visa sponsorship?</p>'
                                   '<div><input type="radio" name="spon" id="s1"><label for="s1">Yes</label>'
                                   '<input type="radio" name="spon" id="s2"><label for="s2">No</label></div></fieldset>'
                                   '<div><span>Do you have a valid driver\'s license?</span><fieldset>'
                                   '<span class="hint">Select one</span><input type="radio" name="dl" id="d1">'
                                   '<label for="d1">Yes</label><input type="radio" name="dl" id="d2"><label for="d2">No'
                                   '</label></fieldset></div>'
                                   '<p>Are you legally authorized to work in the United States?</p>'
                                   '<div role="radiogroup"><div style="display:none">This field is required</div>'
                                   '<input type="radio" name="w" id="w1"><label for="w1">Yes</label>'
                                   '<input type="radio" name="w" id="w2"><label for="w2">No</label></div>')
    assert [f["label"] for f in got if f["kind"] == "radio_group"] == [
        "Are you at least 18 years of age?", "Will you now or in the future require visa sponsorship?",
        "Do you have a valid driver's license?", "Are you legally authorized to work in the United States?"]


def test_a_framed_gates_own_words_are_its_frames_alone(srv, tmp_path):
    """A gate in a frame on a careers page (Charles Schwab's iCIMS, live, Oct 10) is read for job opportunities sent
    in its own words alone (pipeline._terms_gate's `own`): its frame's, never the careers page's around it."""
    (tmp_path / "gate.html").write_text("<!doctype html><html><body><h2>Privacy Agreement</h2><p>Read our privacy "
                                        "agreement.</p><button>I Accept</button></body></html>", encoding="utf-8")
    page = tmp_path / "careers.html"
    page.write_text('<!doctype html><html><body><p>Join our talent network: we will email you new job '
                    'opportunities.</p><button>Search jobs</button><iframe src="gate.html"></iframe></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    accept = next(a for a in actions if a["text"] == "I Accept")
    search = next(a for a in actions if a["text"] == "Search jobs")
    own = run(srv.browser.own_frame_text(accept["id"]))
    assert "Read our privacy agreement." in own and "talent network" not in own, own
    assert run(srv.browser.own_frame_text("f99-gone")) is None
    # a frame with a frame in it, its words maybe there (an "I Accept" on the page, the agreement in a frame on it:
    # the second review of run 147's fixes), and one with no words: not read alone (None: the page's whole words are)
    assert run(srv.browser.own_frame_text(search["id"])) is None
    page.write_text('<!doctype html><html><body><h2>Privacy Agreement</h2><iframe src="gate.html"></iframe>'
                    '<button>I Agree</button></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert run(srv.browser.own_frame_text(next(a for a in actions if a["text"] == "I Agree")["id"])) is None
    page.write_text('<!doctype html><html><body><p>Join our talent network.</p><button>Search jobs</button>'
                    '</body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert "talent network" in run(srv.browser.own_frame_text(actions[0]["id"]))  # (no frame in it: read alone)
    page.write_text('<!doctype html><html><body><button aria-label="I Accept"></button></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert actions and run(srv.browser.own_frame_text(actions[0]["id"])) is None  # (no words at all)
    # a tracking pixel's frame (1x1, or hidden) holds no words: the gate's own still read alone; a drawn one isn't
    # (the third review of run 147's fixes)
    for frame, alone in (('<iframe src="gate.html" width="1" height="1" style="border: 0"></iframe>', True),
                         # (Google Tag Manager's noscript frame)
                         ('<iframe src="gate.html" height="0" width="0" style="display:none;visibility:hidden">'
                          '</iframe>', True),
                         ('<iframe src="gate.html" width="300" height="80"></iframe>', False)):
        page.write_text('<!doctype html><html><body><h2>Privacy Agreement</h2><p>Read our privacy agreement.</p>'
                        f'<button>I Agree</button>{frame}</body></html>', encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
        own = run(srv.browser.own_frame_text(next(a for a in actions if a["text"] == "I Agree")["id"]))
        assert (own is not None and "Read our privacy agreement." in own) is alone, (frame, own)


def test_a_box_required_by_its_wrapper_its_labels_class_or_another_star_is_required(srv, tmp_path):
    """The owner's notes 47, 48 and 50 (Oct 20): jobs called ready while required boxes were empty. A box is required
    by aria-required on the wrapper of its own around it (or around its group's fieldset), a class on that wrapper or
    on its label that says so ("required", "mandatory": its star drawn by CSS), a marker beside it in that wrapper
    ("<span class="required">*</span>" outside the label), or Lever's "✱". Never by a wrapper that holds another
    question's box, a class that only holds the word ("requiredFieldsNote") or says it isn't, nor a plain one."""
    got = fields_of(srv, tmp_path, (
        '<div aria-required="true"><label for="a">Badge</label><input id="a"></div>'
        '<div aria-required="true"><fieldset><legend>Shift</legend><label><input type="radio" name="s"> Days</label>'
        '<label><input type="radio" name="s"> Nights</label></fieldset></div>'
        '<label for="c">Full name ✱</label><input id="c">'
        '<label for="d" class="required">Title</label><input id="d">'
        '<div class="form-group required"><label for="e">Zip</label><input id="e"></div>'
        '<div><label for="f">Phone</label><span class="required">*</span><input id="f"></div>'
        '<div class="field field--mandatory"><label for="g">City</label><input id="g"></div>'
        # (not required)
        '<div class="form-group"><label for="h">Middle name</label><input id="h"></div>'
        '<div aria-required="true"><label for="i">One</label><input id="i">'
        '<label for="j">Two</label><input id="j"></div>'
        '<div class="requiredFieldsNote"><label for="k">Suffix</label><input id="k"></div>'
        '<label for="l" class="not-required">Nickname</label><input id="l">'
        '<div class="form-group required optional"><label for="m">Website</label><input id="m"></div>'))
    assert {f["label"]: f["required"] for f in got} == {
        "Badge": True, "Shift": True, "Full name ✱": True, "Title": True, "Zip": True, "Phone": True,
        "City": True, "Middle name": False, "One": False, "Two": False, "Suffix": False, "Nickname": False,
        "Website": False}, got


def test_a_list_on_a_first_choice_that_only_asks_for_one_is_empty(srv, tmp_path):
    """A list still on its own first choice that asks for one ("Select your state" with a value of its own, "0"), or on
    a greyed choice it opens on ("<option disabled selected>Gender"), has nothing chosen: read as answered, the job was
    called ready with it. A real first choice, or a choice made, is its value."""
    got = fields_of(srv, tmp_path, (
        '<label for="a">State</label><select id="a"><option value="0">Select your state</option>'
        '<option>Arizona</option></select>'
        '<label for="b">Gender</label><select id="b"><option disabled selected>Gender</option><option>Female</option>'
        '</select>'
        '<label for="c">Shift</label><select id="c"><option>Days</option><option>Nights</option></select>'
        '<label for="d">Size</label><select id="d"><option value="">Select</option><option selected>Large</option>'
        '</select>'))
    assert {f["label"]: f["value"] for f in got} == {"State": "", "Gender": "", "Shift": "Days", "Size": "Large"}, got


def test_the_browsers_own_reading_of_a_required_box_is_kept_silently(srv, tmp_path):
    """A required box's own validity, read without telling the page (never checkValidity or reportValidity): still
    empty ("missing": a box, a group of radios, a box to tick), or holding what its own rules refuse ("bad": not in a
    form that turns the browser's checks off). Nothing for an optional box, or one that's fine."""
    got = fields_of(srv, tmp_path, (
        '<form><label for="a">Name</label><input id="a" required>'
        '<label for="b">Email</label><input id="b" type="email" required value="not-an-email">'
        '<label for="c">Phone</label><input id="c" required value="480-555-0100">'
        '<fieldset><legend>Shift</legend><label><input type="radio" name="s" required> Days</label>'
        '<label><input type="radio" name="s"> Nights</label></fieldset>'
        '<label><input type="checkbox" id="t" required> I agree to the terms</label>'
        '<label for="o">Nickname</label><input id="o"></form>'
        '<form novalidate><label for="n">Work email</label><input id="n" type="email" required value="nope"></form>'))
    read = {f["label"]: (f.get("missing"), f.get("bad")) for f in got}
    assert read == {"Name": (True, None), "Email": (None, True), "Phone": (None, None), "Shift": (True, None),
                    "I agree to the terms": (True, None), "Nickname": (None, None), "Work email": (None, None)}, read
    # (and nothing was said to the page: no box styled as refused for the person, as a check that tells the page does)
    assert run(run(srv.browser.page()).evaluate("() => document.querySelectorAll(':user-invalid').length")) == 0


def test_a_file_box_in_a_part_of_the_page_not_drawn_is_unseen(srv, tmp_path):
    """A file box in a section hidden or folded shut, with its words, is no box the page asks for now ("unseen"): the
    desk never stops for it as required. Not one an upload widget hides alone, beside its own button."""
    got = fields_of(srv, tmp_path, (
        '<section style="display:none"><label for="a">Transcript</label><input type="file" id="a" required></section>'
        '<div><label for="b">Resume</label><input type="file" id="b" style="display:none" required>'
        '<button type="button">Upload resume</button></div>'
        '<div><span style="display:none"><input type="file" id="c"></span><button type="button">Cover letter'
        '</button></div>'))
    assert [bool(f.get("unseen")) for f in got if f["kind"] == "file"] == [True, False, False], got


def test_a_pages_own_word_that_a_box_is_wanted_is_its_error_never_a_note(srv, tmp_path):
    """A live region's or an "invalid" message's words that a box is wanted ("This field is required", Bootstrap's
    invalid-feedback) are the page's errors (the owner's note 50, Oct 20). Never a form's note on what's required
    ("Required fields are indicated with *"), a live region's other words, nor one around a box (its label isn't an
    error) or inside an error read whole."""
    page = tmp_path / "form.html"
    page.write_text(
        '<!doctype html><html><body><form><label for="a">Email</label><input id="a">'
        '<div aria-live="polite">This field is required</div>'
        '<div class="invalid-feedback">Please enter a valid email address.</div>'
        '<p aria-live="polite">Required fields are indicated with *</p>'
        '<p aria-live="polite">Fields marked with * are required</p>'
        '<div aria-live="polite">3 results found</div>'
        '<div class="is-invalid"><label for="b">Phone</label><input id="b"></div>'
        '<div role="alert">Your work has not been saved! <span aria-live="polite">Please correct the errors below.'
        '</span></div></form></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    # (kept apart from the page's errors, which the rest of the desk reads as before: the review)
    assert data["errors"] == ["Your work has not been saved! Please correct the errors below."], data["errors"]
    assert data.get("wanted") == ["This field is required", "Please enter a valid email address."], data


def test_a_passwords_rules_on_show_are_no_error_nor_wanted(srv, tmp_path):
    """The review of the ready check: a password's rules shown before anything is typed ("Password must contain at
    least 8 characters" in a live region, "Must contain a number" drawn by an "invalid" class) aren't the page's errors:
    read as such, they'd change how a sign-in's refusal and a reset's slowness are told."""
    page = tmp_path / "form.html"
    page.write_text('<!doctype html><html><body><form><label for="e">Email</label><input id="e" type="email">'
                    '<label for="p">Password</label><input id="p" type="password">'
                    '<ul aria-live="polite"><li>Password must contain at least 8 characters</li></ul>'
                    '<ul><li class="rule invalid">Must contain a number</li></ul></form></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    assert not data["errors"] and not data.get("wanted"), data


def test_a_required_box_whose_value_shows_beside_it_isnt_left_empty(srv, tmp_path):
    """The review: an upload widget that empties its required box once the file is sent (its name shown beside it),
    in a form that turns the browser's checks off, read as still missing its file forever."""
    from job_apply.pipeline import _left_empty

    got = fields_of(srv, tmp_path, '<form novalidate><div class="upload"><label for="r">Resume</label>'
                                   '<input type="file" id="r" required><span class="file-name">resume.pdf</span></div>'
                                   '<button>Submit</button></form>')
    assert not _left_empty({"fields": got}), got


def test_a_frameworks_validator_classes_and_hidden_markers_dont_make_a_box_required(srv, tmp_path):
    """The review: AngularJS puts "ng-valid-required" on every box with an ng-required (false too) and on its ng-form;
    and a required marker the page doesn't show says nothing."""
    got = fields_of(srv, tmp_path, (
        '<form><div class="q ng-valid ng-valid-required" ng-form="q1"><label for="m">Middle name</label>'
        '<input id="m" class="ng-valid ng-valid-required" ng-required="false"></div>'
        '<div class="q"><label for="n">Nickname</label><input id="n"></div>'
        '<div><label for="s">Suffix</label><span class="required" style="display:none">*</span><input id="s"></div>'
        '</form>'))
    assert [f["required"] for f in got] == [False, False, False], got


def test_a_lists_first_choice_that_is_an_answer_is_its_value(srv, tmp_path):
    """The review: "Choose not to disclose" first in a list is an answer, not a prompt."""
    got = fields_of(srv, tmp_path, '<form><label for="g">Gender *</label><select id="g">'
                                   '<option value="D" selected>Choose not to disclose</option><option value="M">Male'
                                   '</option><option value="F">Female</option></select></form>')
    assert got[0]["value"] == "Choose not to disclose", got


def test_a_lists_first_choice_that_asks_is_empty_whatever_its_value(srv, tmp_path):
    """The review, round 2: a first choice that asks for one ("Select Gender", "Select Degree Type", "Select one
    option", "Select Your Highest Level of Education") with a value of its own (a word, an id) was read as an answer.
    One that answers ("Choose not to disclose", "Select if you prefer not to say", "I don't wish to answer") stays."""
    got = fields_of(srv, tmp_path, (
        '<form><label for="a">Gender</label><select id="a"><option value="select">Select Gender</option>'
        '<option>Female</option></select>'
        '<label for="b">Degree</label><select id="b"><option value="7f3c2a90-1b44-4c1e-9a0d-2f6e8b1c5d37">'
        'Select Degree Type</option><option>Associate</option></select>'
        '<label for="c">Shift</label><select id="c"><option value="x">Select one option</option><option>Days</option>'
        '</select>'
        '<label for="d">Education</label><select id="d"><option value="ed">Select Your Highest Level of Education'
        '</option><option>High school</option></select>'
        '<label for="e">Veteran</label><select id="e"><option value="n">Choose not to disclose</option>'
        '<option>Yes</option></select>'
        '<label for="f">Race</label><select id="f"><option value="p">Select if you prefer not to say</option>'
        '<option>Asian</option></select>'
        '<label for="g">Disability</label><select id="g"><option value="w">I don\'t wish to answer</option>'
        '<option>Yes</option></select>'
        # (the review, round 3: a "pick-up" is no prompt)
        '<label for="h">Shifts</label><select id="h"><option value="p">Pick-up shifts as needed</option>'
        '<option>Days</option></select></form>'))
    assert {f["label"]: f["value"] for f in got} == {
        "Gender": "", "Degree": "", "Shift": "", "Education": "", "Veteran": "Choose not to disclose",
        "Race": "Select if you prefer not to say", "Disability": "I don't wish to answer",
        "Shifts": "Pick-up shifts as needed"}, got


def test_an_upload_widgets_emptied_box_in_a_checked_form_isnt_left_empty(srv, tmp_path):
    """The review, round 2: the same upload widget (its required box emptied, the file's name shown beside it) in a
    form whose checks are on, sent by its script (a button of type "button"): read as "bad", never ready."""
    from job_apply.pipeline import _left_empty

    got = fields_of(srv, tmp_path, '<form><div class="upload"><label for="r">Resume</label>'
                                   '<input type="file" id="r" required><span class="file-name">resume.pdf</span></div>'
                                   '<button type="button">Submit</button></form>')
    assert not _left_empty({"fields": got}), got
    assert not got[0].get("bad") and not got[0].get("missing"), got


PROGRESS_BAR = ('<div role="toolbar"><ul class="progressbarlist" role="presentation"><div><div>'
                '<li role="button" aria-current="step" tabindex="-1"><a tabindex="-1"><span class="number"></span>'
                '<span class="title">My Information</span></a></li></div><div>'
                '<li role="button" tabindex="-1"><a tabindex="-1"><span class="title">Application questions</span></a>'
                '</li></div><div><li role="button" tabindex="-1"><a tabindex="-1"><span class="title">Review</span></a>'
                '</li></div></div></ul></div>')


def test_a_progress_bars_review_tab_is_never_the_steps_next(srv, tmp_path):
    """Dutch Bros' Phenom application (the live check of Dec 13): its progress bar's tabs are buttons to the reader
    (My Information, Application questions, Review), and "Review" is a step's word, so the desk pressed the bar's
    Review for the step's own Next, four times, and the page never moved. A progress bar's entry (one of a list of
    steps whose current one is marked aria-current="step") names a step; it is not the way on from this one."""
    from job_apply.pipeline import pick_next

    page = tmp_path / "apply.html"
    page.write_text('<!doctype html><html><body><main>' + PROGRESS_BAR + '<form action="/apply" method="post">'
                    '<label>First Name* <input name="first"></label><button type="button">Back</button>'
                    '<button type="submit" id="next" aria-label="Next">NEXT</button></form></main></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    tabs = {a["text"]: bool(a.get("step_tab")) for a in actions}
    assert tabs == {"My Information": True, "Application questions": True, "Review": True, "Back": False,
                    "NEXT": False}, actions
    assert pick_next(actions, in_form=True)["text"] == "NEXT"


def test_a_step_drawn_inside_its_list_of_steps_keeps_its_own_next(srv, tmp_path):
    """The other way a list of steps is drawn: each step's whole body inside its item, the open one marked current.
    Its Continue is the step's own button, not an entry of the bar, with boxes in the step or (a notice to read)
    without; and a list with no current step marked is no progress bar."""
    from job_apply.pipeline import pick_next

    page = tmp_path / "steps.html"
    page.write_text('<!doctype html><html><body><main><ol><li aria-current="step"><h3>1. About you</h3>'
                    '<p>Please read the notes below before you go on.</p><button type="button">Continue</button></li>'
                    '<li><h3>2. Your experience</h3></li></ol>'
                    '<ul><li><button type="button">Review</button></li><li><button type="button">Next</button></li>'
                    '</ul></main></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert [(a["text"], bool(a.get("step_tab"))) for a in actions] == [
        ("Continue", False), ("Review", False), ("Next", False)], actions
    assert pick_next(actions, in_form=True)["text"] == "Continue"


def test_the_current_steps_own_button_is_a_tab_whatever_holds_it(srv, tmp_path):
    """A bar drawn as plain buttons, the current one marked (aria-current="step"): pressing the step the page is
    already on moves nothing, whatever its name."""
    page = tmp_path / "bar.html"
    page.write_text('<!doctype html><html><body><main><div><button type="button" aria-current="step">Review</button>'
                    '</div><form><label>Name <input name="n"></label><button type="button">Next</button></form>'
                    '</main></body></html>', encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert [(a["text"], bool(a.get("step_tab"))) for a in actions] == [("Review", True), ("Next", False)], actions


def _actions(srv, tmp_path, body: str) -> list[dict]:
    page = tmp_path / "page.html"
    page.write_text(f"<!doctype html><html><body><main>{body}</main></body></html>", encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    return run(srv.browser.inspect(include_dropdown_options=False))["actions"]


def test_a_progress_bars_submit_tab_is_no_submit(srv, tmp_path):
    """The review of the Dutch Bros fix: a bar whose last step is named "Review & Submit" shows those words on every
    step. The tab is no Submit: not to the reader (is_submit), not to find_submit, so a middle step whose own Next is
    greyed or late is never taken for the review page for it."""
    actions = _actions(srv, tmp_path, '<ol><li aria-current="step"><button type="button">My Information</button></li>'
                       '<li><button type="button">Review &amp; Submit</button></li></ol>'
                       '<form><label>First Name* <input name="first"></label>'
                       '<button type="button" disabled>Next</button></form>')
    assert [(a["text"], bool(a.get("step_tab")), bool(a.get("is_submit"))) for a in actions] == [
        ("My Information", True, False), ("Review & Submit", True, False), ("Next", False, False)], actions
    assert run(srv.browser.find_submit()) == []


@pytest.mark.parametrize("bar", [
    '<div role="tablist"><button role="tab" aria-current="step">About you</button><button role="tab">Review</button>'
    '</div>',
    '<div role="list"><div role="listitem" aria-current="step"><a href="#one">About you</a></div>'
    '<div role="listitem"><a href="#three" role="button">Review</a></div></div>'])
def test_a_bar_drawn_with_roles_is_a_bar(srv, tmp_path, bar):
    """A progress bar drawn as a tab list or a list by its roles, not as ul or ol."""
    actions = _actions(srv, tmp_path, bar + '<form><label>Name <input name="n"></label>'
                       '<button type="button">Next</button></form>')
    marks = {a["text"]: bool(a.get("step_tab")) for a in actions}
    assert marks.get("Review") is True and marks.get("Next") is False, actions


def test_a_steps_own_button_in_a_list_is_never_a_bars_tab(srv, tmp_path):
    """The review of the Dutch Bros fix: a page laid out as a list (one item the bar, one the form, one the step's
    Continue alone) made Continue a tab, and so did a Next drawn as the last item of the bar's own list. A bar's tab
    is an item of the list its current step is marked in, the very list, and Next, Continue, Proceed and Save and
    Continue are never a step's name."""
    laid_out = _actions(srv, tmp_path, '<div role="list"><div role="listitem"><ol><li aria-current="step">About you'
                        '</li><li>Review</li></ol></div><div role="listitem"><p>Please read the notes.</p></div>'
                        '<div role="listitem"><button type="button">Review</button></div></div>')
    assert [(a["text"], bool(a.get("step_tab"))) for a in laid_out] == [("Review", False)], laid_out
    footer = _actions(srv, tmp_path, '<ol><li aria-current="step"><button type="button">About you</button></li>'
                      '<li><button type="button">Review</button></li><li><button type="button">Next</button></li>'
                      '<li><button type="button">Save and Continue</button></li></ol>')
    assert [(a["text"], bool(a.get("step_tab"))) for a in footer] == [
        ("About you", True), ("Review", True), ("Next", False), ("Save and Continue", False)], footer


_DUTCH_GATE = ('<!doctype html><html><head><title>Join us</title></head><body><nav><a href="#">About</a></nav>'
               '<h3>follow us</h3><main><div class="widget"><div><p><span><strong>{title}</strong></span></p>'
               '<p><span>By clicking "I Accept" below and proceeding with your application, you acknowledge that you '
               'have read and understand our </span></p><p><a href="#">Applicant Privacy Policy</a> and consent to the '
               'collection and use of your personal information as described therein.</p></div>'
               '<button>I ACCEPT</button></div></main><footer><a href="#">Terms of Service</a> '
               '<a href="#">Privacy Policy</a></footer></body></html>')


@pytest.mark.parametrize("title,agreed", [
    ("Applicant Privacy Notice", True),
    ("Join our Talent Community", False),  # (never agreed to, a heading or a bold title)
    ("Welcome", False),
])
def test_a_bare_accepts_bold_title_above_it_is_its_gates_heading(srv, tmp_path, title, agreed):
    """Dutch Bros' Phenom application, live Dec 14: "Applicant Privacy Notice" in bold above "I ACCEPT", in no heading
    element, kept the desk from a privacy notice it agrees to (with settings.accept_notices)."""
    page = tmp_path / "gate.html"
    page.write_text(_DUTCH_GATE.format(title=title), encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    accept = next(a for a in data["actions"] if a["text"] == "I ACCEPT")
    assert accept.get("lead") == title
    words = run(srv.browser.visible_text(40000))
    assert pipeline._terms_gate(accept, data, words) is agreed


def test_a_bold_title_is_read_only_above_a_bare_accept_and_only_as_a_whole_line(srv, tmp_path):
    page = tmp_path / "gate.html"
    page.write_text('<!doctype html><html><body><div><p>Read our <strong>Privacy Notice</strong> first.</p>'
                    '<button>I Accept</button></div><div><p><strong>Privacy Notice</strong></p>'
                    '<button>Continue</button></div><div><button>I Agree</button><p><strong>Privacy Notice</strong></p>'
                    '</div></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    actions = run(srv.browser.inspect(include_dropdown_options=False))["actions"]
    assert all("lead" not in a for a in actions), actions


@pytest.mark.parametrize("body", [
    # the review: every bold line above it is read, not the first alone
    '<div><p><strong>Privacy</strong></p><p><strong>Talent Community</strong></p><p>Join to get emailed.</p>'
    '<button>I Agree</button></div>',
    '<div><div><p><strong>Applicant Privacy Notice</strong></p><p>Read our policy.</p></div><div><p><strong>Text '
    'Message Consent</strong></p><p>By clicking I Agree you consent to receive recruiting text messages.</p></div>'
    '<button>I Agree</button></div>',
    # a bold link is no title
    '<div><div><p><a href="#"><b>Privacy Policy</b></a></p></div><div><p>Get texts and messages about new things we '
    'do.</p><button>I Agree</button></div></div>',
    # the lines that hold a bold title are read for what's never agreed to
    '<div><p><strong>Privacy Notice</strong></p><p>By clicking I Accept you agree to receive SMS messages and '
    'marketing calls.</p><button>I Accept</button></div>',
])
def test_a_bold_titled_gate_that_holds_what_is_never_agreed_to_is_the_persons(srv, tmp_path, body):
    page = tmp_path / "gate.html"
    page.write_text(f"<!doctype html><html><body>{body}</body></html>", encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    data = run(srv.browser.inspect(include_dropdown_options=False))
    accept = next(a for a in data["actions"] if a["text"] in ("I Agree", "I Accept"))
    assert not pipeline._terms_gate(accept, data, run(srv.browser.visible_text(40000))), accept


def _phenom_questions(srv) -> list[dict]:
    run(srv.browser.goto(fixture_url("phenom_questionnaire.html")))
    return run(srv.browser.inspect(include_dropdown_options=False))["fields"]


def test_unnamed_check_boxes_in_containers_a_label_points_at_are_a_group_each(srv):
    """Dutch Bros' Phenom application (live, Dec 19): "Application questions" has three questions of check boxes with
    no name, each in a div a <label for> names, all under one fieldset whose legend is a machine-made id. They were
    one group of 17 labelled "QUESTIONNAIRE-3-746", two required questions stayed empty and the site refused the step.
    Each is a group of its own, labelled by its question and required by its star; no id is a label or a section."""
    fields = _phenom_questions(srv)
    shown = [(f["kind"], f["label"].rstrip("*").strip(), len(f.get("options") or []), f["required"]) for f in fields]
    # (groups are listed after the single boxes)
    assert sorted(shown) == sorted([
        ("text", "What is your desired start date?", 0, False),
        ("checkbox_group", "What days are you available? (Select all that apply)", 7, True),
        ("checkbox_group", "What shifts are you available to work during the week? (Select all that apply)", 5, True),
        ("checkbox_group", "What shifts are you available to work on the weekends? (Select all that apply)", 5, True),
        ("select", "Will your availability change in the next 90 days?", 4, True),
        ("textarea", "Is there anything else we should know about your availability, like upcoming changes or "
                     "scheduling conflicts?", 0, False),
    ]), shown
    assert all("QUESTIONNAIRE" not in (f["label"] + f.get("section", "")) and "jsqData" not in f.get("section", "")
               for f in fields), fields


def test_a_group_found_by_its_label_ticks_only_its_own_boxes(srv):
    """Two of the questions share option words ("None", "Night (5pm-11pm)"): an answer for the weekday shifts ticks that
    group's box and none of the weekend group's."""
    fields = _phenom_questions(srv)
    week = next(f for f in fields if f["label"].startswith("What shifts are you available to work during"))
    weekend = next(f for f in fields if f["label"].startswith("What shifts are you available to work on the weekends"))
    assert week["id"] != weekend["id"]
    night = next(o for o in week["options"] if o.startswith("Night"))
    run(srv.browser.fill([{"id": week["id"], "value": [night]}]))
    ticked = run(run(srv.browser.page()).evaluate(
        "() => [...document.querySelectorAll('input[type=checkbox]:checked')].map((e) => e.id)"))
    assert len(ticked) == 1 and ticked[0].startswith("jsqData.QUESTIONNAIRE-3-746.c_"), ticked
    again = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
    assert [f["value"] for f in again if f["kind"] == "checkbox_group"] == [[], [night], []], again


def _fields_of(srv, tmp_path, body: str) -> list[dict]:
    page = tmp_path / "boxes.html"
    page.write_text(f"<!doctype html><html><body><form>{body}<button>Next</button></form></body></html>",
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    return run(srv.browser.inspect(include_dropdown_options=False))["fields"]


def test_one_box_alone_under_a_labelled_container_is_still_that_box(srv, tmp_path):
    """The review of the Phenom groups: a lone tick (an agreement's among them) in a div a label points at is a check
    box as ever, with its own words, never a group of one under the label's."""
    fields = _fields_of(srv, tmp_path, '<label for="terms">Terms</label><div id="terms"><label><input type="checkbox">'
                        ' I agree to the terms of use</label></div>')
    assert [(f["kind"], f["label"]) for f in fields] == [("checkbox", "I agree to the terms of use")], fields


def test_a_group_the_page_marks_itself_is_kept_inside_a_labelled_container(srv, tmp_path):
    """Two fieldsets of nameless boxes inside one div a label points at stay two groups, each under its own legend."""
    boxes = "".join(f'<label><input type="checkbox"> {d}</label>' for d in ("Monday", "Tuesday"))
    fields = _fields_of(srv, tmp_path, '<label for="all">Availability</label><div id="all">'
                        f'<fieldset><legend>Days you can open</legend>{boxes}</fieldset>'
                        f'<fieldset><legend>Days you can close</legend>{boxes}</fieldset></div>')
    assert [(f["kind"], f["label"], f["options"]) for f in fields] == [
        ("checkbox_group", "Days you can open", ["Monday", "Tuesday"]),
        ("checkbox_group", "Days you can close", ["Monday", "Tuesday"])], fields


def test_a_block_named_like_an_identifier_keeps_its_name(srv, tmp_path):
    """The review of the Phenom groups: only a legend that is its own container's id is dropped. "Reference-1" over a
    referee's boxes is still the section they're under, so the applicant's own name never goes in there."""
    fields = _fields_of(srv, tmp_path, '<fieldset><legend>Reference-1</legend><label>Name <input type="text"></label>'
                        '</fieldset><fieldset id="jsq.Q-3-7"><legend>Q-3-7</legend><label>Phone <input type="text">'
                        '</label></fieldset>')
    assert [(f["label"], f.get("section") or "") for f in fields] == [("Name", "Reference-1"), ("Phone", "")], fields


def test_two_questions_in_wrappers_of_their_own_under_one_labelled_container_stay_two(srv, tmp_path):
    """The review of the Phenom groups: a div a label points at that holds two questions' nameless radios, each lot in
    its own wrapper, is no one question."""
    def lot(q: str) -> str:
        return f'<div class="q"><p>{q}</p><label><input type="radio"> Yes</label><label><input type="radio"> No' \
               '</label></div>'
    fields = _fields_of(srv, tmp_path, '<label for="both">About you</label><div id="both">'
                        + lot("Are you 18 or older?") + lot("Can you work weekends?") + '</div>')
    assert not any(len(f.get("options") or []) > 2 for f in fields), fields
    assert not any(f["label"] == "About you" for f in fields), fields


def test_a_group_that_was_one_before_keeps_its_legend_over_an_outer_label(srv, tmp_path):
    """The review of the Phenom groups: a fieldset's legend names its named boxes, as it always did, though the
    fieldset has an id some label points at."""
    boxes = "".join(f'<label><input type="checkbox" name="days"> {d}</label>' for d in ("Monday", "Tuesday"))
    fields = _fields_of(srv, tmp_path, '<label for="fs">Section 2</label>'
                        f'<fieldset id="fs"><legend>Days you can work</legend>{boxes}</fieldset>')
    assert [(f["kind"], f["label"]) for f in fields] == [("checkbox_group", "Days you can work")], fields


ACK = '<label for="x">Please acknowledge *</label><div id="x"><label><input type="checkbox" required> I have read ' \
      'and accept the terms of use</label><label><input type="checkbox" required> I have read and accept the ' \
      'privacy policy</label></div>'
LONG_WAIVER = ("By ticking the boxes below I agree to binding arbitration of all claims and waive my right to a "
               "jury trial")


@pytest.mark.parametrize("before, after", [
    (f"<fieldset><legend>{LONG_WAIVER}</legend>", "</fieldset>"),
    ("<fieldset><p>I agree to binding arbitration and waive a jury trial.</p>", "</fieldset>"),
    ('<div role="group" aria-label="Arbitration agreement and jury trial waiver: the full text of this agreement is '
     'set out above this box">', "</div>"),
], ids=["a long legend", "a paragraph", "a long aria-label"])
def test_a_group_found_by_its_label_still_carries_the_words_round_it(srv, tmp_path, before, after):
    """The second review of the Phenom groups: a waiver said in the fieldset round a bland labelled group (too long
    for a section's name, or a paragraph) was the group's question before; it still reaches the desk, as "around",
    and the desk still agrees to nothing under it."""
    from job_apply import autofill, pipeline
    (group,) = _fields_of(srv, tmp_path, before + ACK + after)
    assert group["kind"] == "checkbox_group" and group["label"].startswith("Please acknowledge"), group
    assert "arbitration" in (group.get("around") or "").lower(), group
    assert pipeline._attestation(autofill._asked(group)) is None


def test_a_block_whose_legend_is_its_own_key_is_still_another_persons(srv, tmp_path):
    """The second review: a generated form with no titles writes a block's key as its legend ("references" over
    #jsqData.references); that is still the section, so a referee's Name is never the applicant's."""
    fields = _fields_of(srv, tmp_path, '<fieldset id="jsqData.references"><legend>references</legend><label>Name '
                        '<input type="text"></label></fieldset><fieldset id="References"><legend>References</legend>'
                        '<label>Phone <input type="text"></label></fieldset><fieldset id="jsqData.emergencyContact">'
                        '<legend>emergencyContact</legend><label>Email <input type="text"></label></fieldset>')
    assert [f.get("section") for f in fields] == ["references", "References", "emergencyContact"], fields


def resumes(got):
    return [(f["kind"], f["label"], f["value"], f["required"]) for f in got if f["kind"] == "file"]


@pytest.mark.parametrize("label", ["May we share your resume with other hiring teams? *",
                                   "Did you attach your resume to this application? *",
                                   "Which resume should we use? *", "Resume language *",
                                   "Do you have a current resume?*"])
def test_a_question_that_mentions_a_resume_is_never_read_as_the_resumes_file_box(srv, tmp_path, label):
    """A required dropdown or menu button whose question mentions a resume was read as an empty required file box
    too (the review of the stops package): asked twice, and the person's answer never went in."""
    for popup in ("listbox", "true", "menu"):
        got = fields_of(srv, tmp_path, f'<div><label id="q">{label}</label><button type="button" '
                                       f'aria-haspopup="{popup}" aria-labelledby="q">Select one</button></div>')
        assert resumes(got) == [], (popup, got)


@pytest.mark.parametrize("label", ["Add Resume*", "Resume *", "Resume/CV (required)", "Upload your CV *",
                                   "Attach a Resume or CV*"])
def test_a_heading_that_asks_for_the_resume_itself_is_the_resumes_file_box(srv, tmp_path, label):
    got = fields_of(srv, tmp_path, f'<h3 id="h">{label}</h3><button type="button" aria-haspopup="true" '
                                   'aria-labelledby="h">Select</button><h3>About you</h3><label for="a">Name</label>'
                                   '<input id="a">')
    assert resumes(got) == [("file", label, "", True)], got


def test_a_see_through_box_under_a_resume_heading_is_another_part(srv, tmp_path):
    """A page's own file box laid see-through under its button (Transcript's) ends the resume's part: its file and its
    words are never the resume's. What's see-through beside the resume itself says nothing (an error kept there)."""
    body = ('<h3 id="h">Resume*</h3><ul><li>1 file attached</li></ul><p style="opacity:0">Upload failed</p>'
            '<button type="button" aria-haspopup="true" aria-labelledby="h">Select</button>'
            '<div><label for="t">Transcript</label><input id="t" type="file" style="opacity:0">'
            '<span>transcript.pdf</span> <span>Upload failed</span></div><button type="submit">Send</button>')
    box = next(f for f in fields_of(srv, tmp_path, body) if "listed" in f)
    assert (box["listed"], [w for w in box["listed_words"] if "Upload" in w]) == ([], []), box


@pytest.mark.parametrize("listed", ['<ul><li>Sam_Rivera_Resume.pdf <button type="button">x</button></li></ul>',
                                    "<span>Sam Rivera Resume.docx</span>", "<b>Sam Rivera Resume.odt</b>",
                                    "<i>Sam Rivera Resume.pages</i>", "<p>Sam_Rivera_Resume.pdf uploaded</p>",
                                    '<button type="button" aria-label="Remove Sam_Rivera_Resume.pdf">x</button>'])
def test_a_file_the_desk_didnt_put_in_is_listed_and_fills_nothing(srv, tmp_path, listed):
    """A site may keep its button after an upload, with the file named beside it. The name alone doesn't say whose the
    file is: the box is empty until the desk put that file in, or the person did (Browser._file_in): that very one, of
    its own kind, since a "Resume.docx" may be an old one beside the desk's "Resume.pdf"."""
    kind = re.search(r"Resume(\.\w+)", listed)[1]
    for button in ("Select", "Upload another file"):
        body = (f'<h3 id="h">Resume*</h3>{listed}<button type="button" aria-haspopup="true" aria-labelledby="h">'
                f'{button}</button>')
        got = fields_of(srv, tmp_path, body)
        assert [(f["value"], len(f["listed"])) for f in got if f["kind"] == "file"] == [("", 1)], got
        tab = srv.browser.current_tab
        for put_in, its in (("LastName-FirstName.pdf", False), ("Sam Rivera Resume.rtf", False),
                            (f"Sam Rivera Resume{kind}", True)):
            srv.browser._files_in[tab] = [put_in]
            again = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
            assert [f[2] != "" for f in resumes(again)] == [its], again
        del srv.browser._files_in[tab]


def test_a_resume_button_offering_another_file_is_no_empty_box(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<h3 id="h">Resume*</h3><button type="button" aria-haspopup="true" '
                                   'aria-labelledby="h">Upload another file</button>')
    assert resumes(got) == [], got


def test_a_file_hint_or_another_sections_file_doesnt_fill_the_resume_box(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<h3 id="h">Resume*</h3><p>PDF, DOC or DOCX files up to 5 MB, such as .pdf</p>'
                                   '<button type="button" aria-haspopup="true" aria-labelledby="h">Select</button>'
                                   '<h3>Cover letter</h3><ul><li>Letter.pdf</li></ul>')
    assert resumes(got) == [("file", "Resume*", "", True)], got


def picks(name, kind="radio", said=("Yes", "No")):
    """Choices in a table of their own."""
    return "<div><table>" + "".join(
        f'<tr><td><input type="{kind}" name="{name}" id="{name}{i}"></td><td>{words}</td></tr>'
        for i, words in enumerate(said)) + "</table></div>"


def test_choices_nothing_names_are_asked_by_all_the_words_before_them(srv, tmp_path):
    """ApplicantStack's questions (SCREEN SPE USA's, live, Dec 24 2026): each in a cell, its Yes and No in a table of
    their own in the next one. Ten of them, each starred, were read with no name and not as required. And a Lever
    card's, whose own block is a level further off."""
    long = "Are you able to pass a drug screening? " + "Everyone offered a job is asked to take one before it. " * 6
    lever = ('<li><div><div class="application-label"><div class="text">Are you at least 18?<span>\u2731</span>'
             '</div></div>'
             '<div class="application-field"><ul><li><label><input type="radio" name="z"><span>Yes</span></label></li>'
             '<li><label><input type="radio" name="z"><span>No</span></label></li></ul></div></div></li>')
    got = fields_of(srv, tmp_path, (
        f'<table><tr><td><font color="red">*</font> Can you climb a ladder?:</td><td>{picks("a")}</td></tr></table>'
        f'<table><tr><td>2.</td><td>* {long}</td><td>{picks("b")}</td></tr></table>'
        f'<table><tr><td>Which shifts?</td><td>{picks("c", "checkbox")}</td></tr></table>'
        f'<div>Race: *{picks("d")}</div><ul>{lever}</ul>'
        # (all of it, never a piece: the word that turns it round, and whose question it is)
        f'<table><tr><td>Are you <u>not</u> allowed to work here?</td><td>{picks("e")}</td></tr></table>'
        f'<div><p>About your spouse</p>Is this person allowed to work here?<div><div>{picks("f")}</div></div></div>'))
    assert [(f["label"][:44], f["required"]) for f in got] == [
        ("* Can you climb a ladder?:", True), ("* Are you able to pass a drug screening? Eve", True),
        ("Which shifts?", False), ("Race: *", True), ("Are you at least 18? \u2731", True),
        ("Are you not allowed to work here?", False), ("About your spouse Is this person allowed to ", False)], got
    assert len(got[1]["label"]) < 300 and got[1]["around"].count("Everyone offered") == 6, got[1]


@pytest.mark.parametrize("page", [
    # (another question's words: a box of its own in the same block)
    f'<table><tr><td>Your name <input id="n"></td><td>{picks("a")}</td></tr></table>',
    f'<table><tr><td>About you</td><td><input id="n" aria-label="Middle name">{picks("a")}</td></tr></table>',
    f'<table><tr><td>{"Our policy is long and says a great deal. " * 60}</td><td>{picks("a")}</td></tr></table>',
    f'<form><p>Welcome to our careers page.</p><div><div><div><div>{picks("a")}</div></div></div></div></form>',
    f'<table><tr><td><div>Yes No</div></td><td>{picks("a", said=("", ""))}</td></tr></table>',
    # (a lone choice agrees to something: what stands before it is the person's to read)
    f'<table><tr><td>* I waive a jury trial.</td><td>{picks("a", said=("I agree",))}</td></tr></table>',
])
def test_choices_the_words_before_dont_ask_about_stay_unnamed(srv, tmp_path, page):
    got = [f for f in fields_of(srv, tmp_path, page) if f["kind"] == "radio_group"]
    assert [f["label"] for f in got] == [""], got


def test_lone_radios_of_one_question_are_one_question(srv, tmp_path):
    """TEKsystems' own form (live, Dec 25 2026): radios with no name, each three elements deep, under a heading that
    asks. Each choice was read as a question of its own, with no name."""
    def asks(n, words, said):
        return f'<div><h1>{words}<span>*</span></h1><div>' + "".join(
            f'<div><x-radio><span><input type="radio" role="radio" id="{n}{i}"><label for="{n}{i}">{one}</label></span>'
            f'</x-radio></div>' for i, one in enumerate(said)) + "</div></div>"
    got = fields_of(srv, tmp_path, asks("a", "How many years?", ("None", "1-3 years", "4 or more"))
                    + asks("b", "Can you give two references?", ("Yes", "No")))
    assert [(f["label"], f["options"], f["required"]) for f in got] == [
        ("How many years?*", ["None", "1-3 years", "4 or more"], True),
        ("Can you give two references?*", ["Yes", "No"], True)], got


def test_a_choice_with_a_box_of_its_own_at_the_end_of_the_list_is_still_named(srv, tmp_path):
    """Lever's Pronouns (Allegiant's, live): its list ends in "Custom" and the box that opens. With no name read, no
    application there would ever go by itself."""
    ticks = "".join(f'<div><li><label><input type="checkbox" name="pro" value="{w}"><span>{w}</span></label></li></div>'
                    for w in ("He/him", "She/her", "They/them"))
    got = fields_of(srv, tmp_path, (
        f'<ul><li><div>Pronouns</div><div><ul>{ticks}<li><label><input type="checkbox" id="own"><span>Custom</span>'
        '</label><input type="text" id="typed" placeholder="Type your own"></li></ul></div></li></ul>'))
    group = next(f for f in got if f["kind"] == "checkbox_group")
    assert (group["label"], group["required"]) == ("Pronouns", False), got


def test_a_window_that_only_says_the_page_is_loading_is_said_and_a_dialog_never_is(srv, tmp_path):
    """ApplicantStack's "Loading, please wait" over the form (SCREEN's, live) while it reads the resume. A dialog with
    something to press, or that says anything more, is the person's, never a loading window."""
    page = tmp_path / "form.html"

    def said(window: str) -> bool:
        page.write_text(f"<!doctype html><html><body><label for=\"a\">First Name</label><input id=\"a\">{window}"
                        "</body></html>", encoding="utf-8")
        run(srv.browser.goto(page.resolve().as_uri()))
        return bool(run(srv.browser.inspect(include_dropdown_options=False)).get("loading_window"))

    def window(words: str, more: str = "") -> str:
        return (f'<div class="modal show" role="dialog" aria-modal="true" style="display: block; position: fixed; '
                f'top: 0; left: 0; width: 300px; height: 200px"><h3>{words}</h3>{more}</div>')

    for words in ("Loading, please wait", "Loading...", "Processing your resume", "Uploading your file\u2026"):
        assert said(window(words)), words
    assert not said(window("Loading, please wait", "<button>Cancel</button>"))
    assert not said(window("Your application is loading a talent network you may join"))
    assert not said(window("Do you agree to the terms?"))
    assert not said(window("Loading, please wait").replace("display: block", "display: none"))
    assert not said("<p>Loading, please wait</p>")


def test_a_star_written_as_html_in_an_aria_label_is_a_star_not_markup(srv, tmp_path):
    """Linde's salary box, its star an HTML tag inside aria-label: read as optional, left empty and never asked, with
    the tags shown to the person."""
    name = 'Please indicate your salary expectation (annual gross salary).<a style="color: #B74743;">*</a>'
    escaped = name.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    [f] = fields_of(srv, tmp_path, f'<input type="text" aria-label="{escaped}" aria-required="false">')
    assert (f["required"], f["label"]) == (True, "Please indicate your salary expectation (annual gross salary). *")
    [g] = fields_of(srv, tmp_path, '<input type="text" aria-label="Hours &lt; 20 a week &gt; why?">')
    assert g["label"] == "Hours < 20 a week > why?"


def test_a_question_that_says_indicate_keeps_its_star_and_a_legends_line_has_none(srv, tmp_path):
    got = fields_of(srv, tmp_path, '<label for="a">Please indicate your salary expectation.*</label><input id="a">'
                                   '<label for="b">* indicates a required field</label><input id="b">'
                                   '<label for="c">An asterisk (*) denotes a mandatory field</label><input id="c">')
    assert [f["required"] for f in got] == [True, False, False]


@pytest.mark.parametrize("style", [
    "position: fixed; right: 0; bottom: 0; width: 120px; height: 40px",
    "position: absolute; left: -5000px; top: 0; width: 300px; height: 200px",
])
def test_a_window_that_covers_nothing_is_no_loading_window(srv, tmp_path, style):
    """A chat widget saying "Loading..." in a corner, or one drawn off the screen, was waited out at every look."""
    page = tmp_path / "form.html"
    page.write_text(f'<!doctype html><html><body><form><label for="a">First Name</label><input id="a"></form>'
                    f'<div class="modal" role="dialog" style="{style}">Loading...</div></body></html>',
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    assert not run(srv.browser.inspect(include_dropdown_options=False)).get("loading_window")


def line(label: str) -> str:
    key = label.split()[0].lower().strip("*")
    return f'<label for="{key}">{label}</label><input id="{key}" required>'


THEM = line("Name*") + line("Email*") + line("Relationship*")
OF_THEM = {
    "a heading": "<h3>References</h3>" + THEM,
    "the page's own": "<h1>References</h1>" + THEM,
    "a numbered one": "<h3>Professional References</h3><h4>1.</h4>" + THEM,
    "in a header": f"<section><header><h3>References</h3></header><div>{THEM}</div></section>",
    "a bold line": "<p><b>References:</b></p>" + THEM,
    "a sentence": "<p>Please list three professional references we may contact.</p>" + THEM,
    "a part of it": "<h3>References</h3><h4>Contact</h4>" + THEM,
    "a legend of its own": f"<h3>References</h3><fieldset><legend>Contact details</legend>{THEM}</fieldset>",
    "an emergency contact": "<h3>Emergency Contact</h3>" + THEM,
}


@pytest.mark.parametrize("page", OF_THEM)
def test_a_references_boxes_take_none_of_the_persons_details(srv, tmp_path, page):
    """"Name*" and "Email*" under a "References" heading that no fieldset holds took the person's own."""
    got = fields_of(srv, tmp_path, "<h2>Step 3 of 6</h2>" * (page != "the page's own") + OF_THEM[page])
    prof = config.Profile.load()
    assert [f["label"] for f in got] == ["Name*", "Email*", "Relationship*"]
    assert not [a for f in got if (a := resolve_field(f, prof))], got
    assert all(anothers_section(f.get("section")) for f in got), got


def test_two_references_under_one_heading_are_two(srv, tmp_path):
    """Both "Name*" boxes under "References" had one key: the person's answer for the first went into the second too."""
    second = "".join(f'<label for="{n}2">{n}*</label><input id="{n}2">' for n in ("name", "email"))
    got = fields_of(srv, tmp_path, "<h3>References:</h3>" + THEM + second.replace(">name", ">Name").replace(
        ">email", ">Email"))
    assert [f["section"] for f in got] == ["References:"] * 3 + ["References 2"] * 2
    assert len({pipeline.placed_key(f) for f in got}) == 5
    assert not [a for f in got if (a := resolve_field(f, config.Profile.load()))], got


@pytest.mark.parametrize("before, after", [
    ("<h3>References</h3>" + THEM + "<h3>Your details</h3>", ""),
    ("<h3>References</h3>" + THEM + "<p>I certify that my answers are true.</p>", ""),
    ("<h3>References</h3>" + THEM + "<h4>Signature</h4>", ""),
    ("<ol><li><h3>My Information</h3></li><li><h3>References</h3></li></ol>", ""),
    ("<div><div>My Information</div><div>References</div></div>", ""),
    ("<nav><b>References</b></nav>", THEM),
    ("<h3>Reference Librarian</h3>", ""),
    ("", "<h3>References</h3>" + THEM),
])
def test_a_box_that_isnt_a_references_is_still_the_persons(srv, tmp_path, before, after):
    box = '<label for="own">Full Name*</label><input id="own" required>'
    got = fields_of(srv, tmp_path, before + box + after)
    [own] = [f for f in got if f["label"] == "Full Name*"]
    assert (resolve_field(own, config.Profile.load()) or None) is not None, own


# ---- whose boxes: a grid of a part's name x how it's drawn x where it stands x what stands under it

NUMBERS = itertools.count()
OWN = ("First Name*", "Last Name*", "Email*", "Phone*")
FULL = ("Full Name*", "Email*", "Phone*")
THEIRS = ("Name*", "Phone*")
ADDRESS = ("Street Address*", "City*", "Zip Code*")
RESUME = '<p><label for="cv">Resume*</label> <input type="file" id="cv" required></p>'


def boxes(*labels: str) -> str:
    """The boxes of these labels, each under a label of its own (a "Phone*" twice on a page is two boxes)."""
    return "".join(f'<p><label for="b{(n := next(NUMBERS))}">{label}</label> <input id="b{n}"'
                   f'{" required" * label.endswith("*")}></p>' for label in labels)


def ticks(question: str) -> str:
    n = next(NUMBERS)
    return f"<fieldset><legend>{question}</legend>" + "".join(
        f'<label><input type="radio" name="t{n}" value="{o}"> {o}</label>' for o in ("Yes", "No")) + "</fieldset>"


def outlined(label: str) -> str:
    """Material UI's outlined text box: its frame is a fieldset with a legend of its own."""
    n = next(NUMBERS)
    return (f'<div><label for="b{n}">{label}</label><div><input id="b{n}">'
            f'<fieldset aria-hidden="true"><legend><span>{label}</span></legend></fieldset></div></div>')


def filled(srv, tmp_path, body: str, title: str = "Careers") -> tuple[list[str], list[dict]]:
    """The labels of the boxes the profile fills, in the page's order, and the page's boxes."""
    page = tmp_path / "form.html"
    page.write_text(f"<!doctype html><html><head><title>{title}</title></head><body><form>{body}</form></body></html>",
                    encoding="utf-8")
    run(srv.browser.goto(page.resolve().as_uri()))
    got = run(srv.browser.inspect(include_dropdown_options=False))["fields"]
    given = {t["id"] for t in plan_autofill(got, config.Profile.load())["to_fill"]}
    return [f["label"] for f in got if f["id"] in given], got


SURE = ["References", "Professional Reference 1", "Emergency Contact", "In Case of Emergency", "Next of Kin",
        "Spouse/Partner", "Parent or Guardian", "Guardian's Information",
        "Emergency Contact &amp; Medical Information", "Witness", "Beneficiary", "Dependents",
        "Relatives Employed Here"]
OTHERS = ["Recruiter", "Hiring Manager", "Current Supervisor", "Contact Person", "Household Members", "Relatives",
          "Staffing Agency", "Friends", "Physician", "Employee Referral", "Referred By"]
STYLES = {
    "h1": "<h1>{}</h1>{}", "h2": "<h2>{}</h2>{}", "h6": "<h6>{}</h6>{}", "bold": "<p><b>{}</b></p>{}",
    "legend": "<fieldset><legend>{}</legend>{}</fieldset>", "plain": '<div class="head">{}</div>{}',
    "label": "<label>{}</label>{}",
    "card": '<div class="card"><div class="title">{}</div><div>{}</div></div>',
    "header": '<div class="card"><div class="title"><h3>{}</h3></div><div>{}</div></div>',
    "cell": '<table><tr><td colspan="2">{}</td></tr><tr><td>{}</td></tr></table>',
    "group": '<div role="group" aria-label="{}">{}</div>',
    "accordion": '<h2><button type="button" aria-expanded="true">{}</button></h2><div>{}</div>',
    "link": '<div><a href="#" role="button" aria-expanded="true">{}</a><div>{}</div></div>',
    "table": "<table><caption>{}</caption><tr><td>{}</td></tr></table>",
    "section": '<section aria-label="{}">{}</section>',
    "summary": "<details open><summary>{}</summary>{}</details>",
}
# (none of these ends a part, right under its name or among its boxes)
UNDER = {
    "nothing": lambda: "", "a note": lambda: "<p>We call them only after an offer.</p>",
    "a bold note": lambda: "<p><strong>This will not affect your application.</strong></p>",
    "a bold line": lambda: "<p><b>Required for all applicants</b></p>",
    "a consent": lambda: "<p>I authorize Example Fab to contact the persons listed.</p>",
    "a question of its own": lambda: ticks("May we contact them?"),
    "a box no list knows": lambda: boxes("Relationship", "Language Spoken"),
    "a framed box": lambda: outlined("Company"),
}


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("under", UNDER)
def test_a_part_that_is_someone_elses_for_sure_takes_nothing_of_the_applicants(srv, tmp_path, style, under):
    """On a step of its own, after the applicant's boxes and before them; and theirs are still filled."""
    def part(name: str, *labels: str) -> str:
        return STYLES[style].format(name, UNDER[under]() + boxes(*labels))

    own = STYLES[style].format("Applicant Information", boxes(*OWN))
    for name in SURE[:3] if under != "nothing" else SURE:
        for page, given in ((part(name, *THEIRS), []), (own + part(name, *THEIRS, "Email"), [*OWN]),
                            (part(name, *THEIRS) + own, [*OWN])):
            said, got = filled(srv, tmp_path, page)
            assert said == given, (name, page, got)
        theirs = [f for f in got if f["label"] in THEIRS][:2]
        assert {f["section"] for f in theirs} == {unescape(name)}, got  # (whole, and never a note's)
        assert all(anothers_section(f["section"]) for f in theirs), got


@pytest.mark.parametrize("style", ["h2", "bold", "legend", "plain"])
@pytest.mark.parametrize("name", OTHERS)
def test_any_other_word_for_people_counts_only_once_the_applicant_was_asked(srv, tmp_path, style, name):
    part = STYLES[style].format(name, boxes(*THEIRS, "Email*"))
    said, got = filled(srv, tmp_path, boxes(*OWN) + part)
    assert said == [*OWN], got
    assert {f["section"] for f in got[4:]} == {f"Another person: {name}"}, got
    # ... or beside a box that says so
    said, got = filled(srv, tmp_path, STYLES[style].format(name, boxes("Name*", "Relationship*", "Phone*")))
    assert said == [], got
    # (before it, over the application, it's the posting's; a legend is its fieldset's own, as ever)
    if style != "legend":
        said, got = filled(srv, tmp_path, STYLES[style].format(name, boxes(*OWN) + RESUME))
        assert said == [*OWN, "Resume*"], got


JOBS = ["Employee Relations Manager", "Employee Relations Business Partner", "Employee Relations - Senior Specialist",
        "Emergency Manager", "Household Manager", "Parent Partner", "Parent - Child Therapist", "Physician",
        "Emergency (ER) Registered Nurse", "Guest Relations Associate", "Emergency Contact Center Agent",
        "Reference Librarian", "Smith &amp; Sons", "Garcia Brothers Construction", "Friends &amp; Family Manager"]


@pytest.mark.parametrize("job", JOBS)
def test_a_jobs_title_or_an_employers_name_names_no_one(srv, tmp_path, job):
    alerts = '</form><form><label for="al">Email</label><input id="al"></form><form>'
    for over in ("<h1>{}</h1><p>Phoenix, AZ</p>", "<h2>{}</h2><p>Keep the line running.</p><h3>Apply now</h3>",
                 "<p><b>{}</b></p>", alerts + "<h1>{}</h1>", alerts + "<h2>{}</h2>"):
        for title in (f"{job} | Example Fab Careers", "Apply"):
            said, got = filled(srv, tmp_path, over.format(job) + boxes(*OWN) + RESUME, title)
            assert said[-5:] == [*OWN, "Resume*"], (over, title, got)
    # (nor after the applicant's own boxes, by the page's title)
    said, got = filled(srv, tmp_path, boxes("Email*") + f"<h2>{job}</h2>" + boxes("First Name*", "City*"),
                       f"{job} | Example Fab Careers")
    assert said == ["Email*", "First Name*", "City*"], got


@pytest.mark.parametrize("card", [
    "<h3>Share this job with a friend</h3><p>Facebook LinkedIn Email</p>",
    "<h3>Employee Referrals</h3><p>Earn $500 for each hire.</p>",
    "<h3>Contact person</h3><p>Dr. Jane van der Berg</p>", "<h3>Your recruiter: Jane Doe</h3>",
    "<h3>Your manager</h3><p>You report to the shift lead.</p>", "<p><b>Parent Company: Example Holdings</b></p>",
    "<p><b>References</b></p><p>We will ask for references after an interview.</p>",
    "<aside><h3>Contact person</h3><p>Jane Doe</p><p>+1 602 555 0100</p></aside>",
    "<dl><dt>Recruiter</dt><dd>Jane Doe</dd></dl>",
    "<div><div>Contact</div><div>Employment</div><div>References</div><div>Finish</div></div>",
    "<div><span>Personal</span> <span>Work</span> <span>References</span></div>", "<p>Next: References</p>",
    "<p>If you are under 18, a parent or guardian must complete a consent form.</p>",
])
@pytest.mark.parametrize("over", ["", "<p><b>Apply now</b></p>", "<p>Fill out the form below to apply.</p>"])
def test_a_postings_card_over_the_application_stops_none_of_it(srv, tmp_path, card, over):
    said, got = filled(srv, tmp_path, f"<h1>Technician</h1><div>{card}</div>{over}" + boxes(*OWN) + RESUME)
    assert said == [*OWN, "Resume*"], got


@pytest.mark.parametrize("name", [
    "References \u2013 by submitting this form you agree we may call them",
    "References \u2013 I understand these will be called",
    "References - have you ever worked with them? Supervisors only",
    "References - I authorize Example Fab to contact the persons below",
    "References. We will contact them after an interview", "References, will be contacted only for finalists",
    "Emergency Contact Information - required for all employees", "Step 4: References",
    "Employment Application: References", "Three References Required",
    "References (we will contact these after an interview)", "Reference 1 \u2013 Former Employer"])
@pytest.mark.parametrize("style", ["h1", "h2", "h6", "bold", "legend"])
def test_the_name_before_a_note_is_enough_whatever_the_note_says(srv, tmp_path, style, name):
    """On a step of its own each took the applicant's own name, phone and email, and "Submit for me" sent them."""
    said, got = filled(srv, tmp_path, STYLES[style].format(name, boxes("Name*", "Phone*", "Email*")))
    assert said == [], got
    assert {f["section"] for f in got} == {name}, got
    assert all(anothers_section(f["section"]) for f in got), got


@pytest.mark.parametrize("page, own", [
    # (a part ends with its container, and at a line of the applicant's own)
    ("<fieldset><legend>Next of kin</legend>" + boxes(*THEIRS) + "</fieldset>" + boxes(*OWN), [*OWN]),
    ("<div><b>Emergency Contact</b>" + boxes(*THEIRS) + "</div><div>" + boxes(*OWN) + "</div>", [*OWN]),
    ("<h3>References</h3>" + boxes(*THEIRS) + "<p><b>Applicant Information</b></p>" + boxes(*OWN), [*OWN]),
    ("<h3>References</h3>" + boxes(*THEIRS) + "<fieldset><legend>Your Information</legend>" + boxes(*OWN)
     + "</fieldset>", [*OWN]),
    ("<p><b>References</b></p>" + boxes(*THEIRS) + "<p><b>Tell us about yourself.</b></p>" + boxes(*OWN), [*OWN]),
    ("<div>References</div>" + boxes(*THEIRS) + "<div>Certification</div><p>The above is true.</p>"
     + boxes("Full Name*"), ["Full Name*"]),
    # (a resume's own words, or a statement of theirs, over the applicant's boxes)
    ("<p><b>References</b></p><p>Available on request.</p><p><b>Tell us about yourself.</b></p>" + boxes(*OWN), [*OWN]),
    (boxes(*OWN) + "<p><b>References</b></p>" + boxes(*THEIRS) + "<p>All of the above is true.</p>"
     + boxes("Full Name*"), [*OWN, "Full Name*"]),
    (boxes(*OWN) + "<div>Parent or Guardian</div>" + boxes(*THEIRS) + "<div>Address</div>" + boxes("Address*", "City*"),
     [*OWN, "Address*", "City*"]),
    (boxes(*OWN) + "<p><b>Referral</b></p>" + ticks("Were you referred?") + "<p><b>Address</b></p>" + boxes(*ADDRESS),
     [*OWN, *ADDRESS]),
    (boxes("Full Name*") + "<h3>Referral</h3>" + boxes("Referred by") + boxes("Email*", "Phone*"),
     ["Full Name*", "Email*", "Phone*"]),
    # (rows of one part, each in a box like the next's)
    (boxes(*OWN) + "".join(f'<div class="row">{r}</div>' for r in (
        "<b>Emergency Contact</b>" + boxes("Name*", "Relationship"), boxes("Phone*", "Email*"))), [*OWN]),
    # (a job's supervisor, among its boxes)
    (boxes("Company", "Job Title") + "<h4>Supervisor</h4>" + boxes(*THEIRS), []),
    # (a plain line ends nowhere the page shows: a question after it is the applicant's)
    (boxes(*OWN) + "<div>Emergency Contact</div>" + boxes(*THEIRS) + boxes("LinkedIn*"), [*OWN, "LinkedIn*"]),
    ("<h3>References</h3>" + boxes("Name*", "LinkedIn*"), []),
])
def test_where_another_persons_part_ends(srv, tmp_path, page, own):
    said, got = filled(srv, tmp_path, page)
    assert said == own, got


@pytest.mark.parametrize("labels", [
    ("Emergency Contact Name*", "Phone Number*", "Relationship*"), ("Emergency Contact*", "Phone*"),
    ("Reference 1 Name*", "Company", "Phone*", "Email*"), ("Supervisor's Name", "Phone"),
    ("Who should we contact in an emergency?*", "Phone number*"), ("Emergency Contact First Name*", "Last Name*")])
def test_what_the_applicant_was_asked_is_theirs_when_asked_again_after_a_box_named_for_them(srv, tmp_path, labels):
    said, got = filled(srv, tmp_path, boxes(*OWN, *labels, *ADDRESS))
    assert said == [*OWN, *ADDRESS], got
    # (what they weren't asked yet is still theirs to give)
    said, got = filled(srv, tmp_path, boxes("First Name*", "Last Name*", "Parent/Guardian Name", "Email*", "Phone*"))
    assert said == [*OWN], got


# (how forms draw a choice's words beside its tick; "mui" is Material UI, "cf7" Contact Form 7)
CHOSEN = {
    "in a label": '<li><label><input type="radio" name="t{n}" value="{o}"><span>{o}</span></label></li>',
    "beside it": '<div><input type="radio" name="t{n}" value="{o}"><span>{o}</span></div>',
    "ticks": '<li><label><input type="checkbox" name="t{n}" value="{o}"><span>{o}</span></label></li>',
    "mui": '<label class="MuiFormControlLabel-root"><span class="MuiRadio-root"><input type="radio" name="t{n}" '
           'value="{o}"></span><span class="MuiTypography-root">{o}</span></label>',
    "cf7": '<span class="wpcf7-list-item"><label><input type="radio" name="t{n}" value="{o}"><span '
           'class="wpcf7-list-item-label">{o}</span></label></span>',
}


@pytest.mark.parametrize("drawn", CHOSEN)
@pytest.mark.parametrize("question, choices", [
    ("How did you hear about us?*", ("Indeed", "Recruiter", "Employee Referral", "Friend")),
    ("Marital Status", ("Single", "Married", "Domestic Partner")),
    ("Military affiliation", ("Veteran", "Active duty", "Spouse"))])
def test_the_words_of_a_choice_begin_no_part(srv, tmp_path, drawn, question, choices):
    """ "Friend" beside its tick was read as a heading over the applicant's own boxes after it."""
    n = next(NUMBERS)
    ask = f"<div><p>{question}</p>" + "".join(CHOSEN[drawn].format(n=n, o=o) for o in choices) + "</div>"
    after = ("Legal First Name*", "Preferred Name*", *ADDRESS)
    said, got = filled(srv, tmp_path, boxes(*OWN) + ask + boxes(*after))
    assert said == [*OWN, *after], got


def test_a_chosen_value_in_a_dropdown_begins_no_part(srv, tmp_path):
    chosen = ('<label id="hl">How did you hear about us?</label><div role="combobox" aria-labelledby="hl" tabindex="0" '
              'aria-expanded="false"><div><span>Friend</span></div></div>')
    said, got = filled(srv, tmp_path, boxes(*OWN) + chosen + boxes(*ADDRESS))
    assert [x for x in said if "hear" not in x] == [*OWN, *ADDRESS], got


@pytest.mark.parametrize("line", [
    "Job reference: JR-20431", "Reference: 12345", "Job Reference (JR-20431)", "Reference: ENG/45",
    "Reference - 12345", "Reference 12345", "Vacancy reference"])
@pytest.mark.parametrize("style", [
    "<p>{}</p>", "<div>Phoenix, AZ</div><div>{}</div>", "<h3>{}</h3>", "<p><b>{}</b></p>"])
def test_a_jobs_number_names_no_one(srv, tmp_path, line, style):
    head = "<h1>Process Technician</h1>" + style.format(line)
    for more in ("", "<p>Phoenix, AZ</p><p>Fill in the form below to apply.</p>"):
        said, got = filled(srv, tmp_path, head + more + boxes(*OWN))
        assert said == [*OWN], got


@pytest.mark.parametrize("head", [
    "<h1>Guardian</h1><h2>Process Technician</h2>", "<h1>Process Technician</h1><h2>Guardian</h2>",
    "<h1>Process Technician</h1><div>at Guardian</div>", "<h1>Guardian - Full Time</h1><p>Phoenix, AZ</p>",
    "<h1>Professional Guardian</h1>"])
def test_an_employer_or_a_job_called_guardian_names_no_one(srv, tmp_path, head):
    said, got = filled(srv, tmp_path, head + boxes(*OWN))
    assert said == [*OWN], got
    # (a minor's guardian, once the applicant was asked, and a parent or guardian anywhere)
    for part in ("<h3>Guardian</h3>", "<h3>Parent/Guardian</h3>"):
        said, got = filled(srv, tmp_path, head + boxes(*OWN) + part + boxes(*THEIRS))
        assert said == [*OWN], got


@pytest.mark.parametrize("over", ["In Case of Emergency", "Spouse", "Spouse / Next of Kin"])
@pytest.mark.parametrize("line", ["<p>Home address</p>", "<h5>Home address</h5>"])
def test_a_headings_part_ends_past_its_own_section(srv, tmp_path, over, line):
    page = (boxes(*OWN) + f"<section><h3>{over}</h3>" + boxes(*THEIRS) + f"</section><section>{line}"
            + boxes(*ADDRESS) + "</section>")
    said, got = filled(srv, tmp_path, page)
    assert said == [*OWN, *ADDRESS], got
    said, got = filled(srv, tmp_path, boxes("City*") + page.replace("City*", "County"))  # (a part of it asked before)
    assert said[:6] == ["City*", *OWN, "Street Address*"] and said[-1] == "Zip Code*", got
    # (another card of theirs isn't the applicant's, on a step of its own too)
    for own in ("", boxes(*OWN)):
        said, got = filled(srv, tmp_path, own + f"<section><h3>{over}</h3>" + boxes(*THEIRS)
                           + "</section><section><p>Colleague</p>" + boxes(*THEIRS) + "</section>")
        assert said == [*OWN] * bool(own), got


@pytest.mark.parametrize("signature", ["Signature*", "Electronic Signature*"])
@pytest.mark.parametrize("name", ["Reference", "Emergency Contact"])
def test_a_signature_after_someone_elses_part_is_the_applicants(srv, tmp_path, name, signature):
    parts = "".join(f"<h4>{name} {n}</h4>" + boxes("Name", "Phone", "Relationship") for n in (1, 2))
    said, got = filled(srv, tmp_path, boxes(*OWN) + parts + "<p>I certify that the information in this application is "
                       "true and complete.</p>" + boxes(signature))
    assert said == [*OWN, signature], got
    said, got = filled(srv, tmp_path, boxes(*OWN) + "<fieldset><legend>Witness</legend>" + boxes("Name", signature)
                       + "</fieldset>")
    assert said == [*OWN], got  # (a witness's own)


def test_two_parts_named_nearly_alike_are_two(srv, tmp_path):
    """The section an answer is kept under is the part's own name, whole: cut or shared, one part's answer went into
    the other's box."""
    names = ["Reference - former supervisor", "Reference - personal", "Emergency Contact", "Emergency Contact"]
    page = "".join(f"<h3>{name}</h3>" + boxes(*THEIRS) for name in names)
    _, got = filled(srv, tmp_path, page)
    assert [f["section"] for f in got[::2]] == [*names[:3], "Emergency Contact 2"], got


# ---- 0.4.89's reading of references, emergency contacts and next of kin is a floor: what it asked is asked

ONE = ("Name*", "Phone*", "Relationship")


def one(name: str, *more: str) -> str:
    return f"<h3>{name}</h3>" + "".join(more) + boxes(*ONE)


@pytest.mark.parametrize("name", [
    "Other Reference", "Other Emergency Contact", "Other Emergency Contacts", "Other next of kin", "Reference 001",
    "Reference No. 101", "References (at least one job reference)", "Reference 1 (job reference)",
    "References: one job reference and two personal references", "Emergency Contact 101", "Reference: 555-1234",
    "Your references", "Business references: 2024", "Emergency Contact - reference no. 12345 on your badge"])
def test_a_heading_of_other_people_begins_their_part_with_any_number_or_note(srv, tmp_path, name):
    for before in ("", "<h3>Reference 1</h3>" + boxes(*ONE), "<h3>Emergency Contact</h3>" + boxes(*ONE)):
        said, got = filled(srv, tmp_path, before + one(name))
        assert said == [], got
    said, got = filled(srv, tmp_path, boxes(*OWN) + one(name) + "<h3>Address</h3>" + boxes(*ADDRESS))
    assert said == [*OWN, *ADDRESS], got


@pytest.mark.parametrize("name", ["Job Reference", "Job Reference 1", "Position Reference", "Reference 001",
                                  "Reference No. 101", "Professional Reference (Job Reference)"])
def test_a_references_own_group_is_no_jobs_number(srv, tmp_path, name):
    said, got = filled(srv, tmp_path, boxes(*OWN) + f"<fieldset><legend>{name}</legend>" + boxes(*ONE) + "</fieldset>")
    assert said == [*OWN], got


@pytest.mark.parametrize("note", [
    "Please do not write \"Available upon request\".", "Please make sure the details you give are true and up to date.",
    "\"References available on request\" is not enough."])
@pytest.mark.parametrize("style", ["h3", "bold", "legend"])
def test_a_note_under_their_heading_never_ends_their_part(srv, tmp_path, style, note):
    said, got = filled(srv, tmp_path, {**STYLES, "h3": "<h3>{}</h3>{}"}[style].format(
        "References", f"<p>{note}</p>" + boxes(*ONE)))
    assert said == [], got


@pytest.mark.parametrize("line", ["<p>How can we reach them?</p>", "<p>Address</p>", "<p>Contact details</p>",
                                  "<p><b>Personal Details</b></p>", "<p><b>Personal Address</b></p>",
                                  "<p><b>Authorization</b></p>", "<h5>Alternate</h5>"])
@pytest.mark.parametrize("apart", ["{}", "</section><section>{}"])
@pytest.mark.parametrize("name", ["References", "Emergency Contact", "Next of Kin"])
def test_a_heading_of_other_people_runs_to_the_next_as_high(srv, tmp_path, name, apart, line):
    """Whose a line within it is can't be told: "Personal Details" there may be the emergency contact's. So does a line
    that is no heading, over a box that asks how they know the applicant."""
    for style in ("<h3>{}</h3>", "<p><b>{}</b></p>", "<div>{}</div>"):
        for first, rest in ((("Name*", "Relationship"), ("Phone*", "Email Address*")), (("Relationship",), THEIRS),
                            ((*THEIRS, "Relationship"), ("Street Address*", "Zip Code*"))):
            said, got = filled(srv, tmp_path, "<section>" + style.format(name) + boxes(*first) + apart.format(line)
                               + boxes(*rest) + "</section>")
            assert said == [], (style, got)


@pytest.mark.parametrize("more", ["", RESUME])
def test_a_plain_line_whose_note_asks_how_they_know_them_is_other_peoples(srv, tmp_path, more):
    for line in ("<p><b>References</b></p>", "<p>Emergency Contact</p>"):
        said, got = filled(srv, tmp_path, line + "<p>Please give the name, relationship and phone of one person.</p>"
                           + boxes(*THEIRS) + more)
        assert said == ["Resume*"] * bool(more), got


@pytest.mark.parametrize("asks", ["Are you able to share a second one?", "Have you ever reported to this person?",
                                  "I agree that you may contact them"])
@pytest.mark.parametrize("name", ["Reference 1", "Emergency Contact"])
def test_a_question_inside_their_part_never_ends_it_where_tags_stand_close(srv, tmp_path, name, asks):
    """A form drawn with no space between its tags (React's): 0.4.89 saw no new start in "PhoneAre you able"."""
    page = f"<h3>{name}</h3>" + "".join(
        f"<div><label for='b{i}'>{label}</label><input id='b{i}'></div>"
        for i, label in enumerate(("Name", "Phone", asks, "Email Address", "City", "Zip Code")))
    said, got = filled(srv, tmp_path, page)
    assert said == [], got


def test_a_name_cut_at_the_sites_own_quote_is_read_whole_from_its_rows_label(srv, tmp_path):
    """Qorvo's SuccessFactors (the run of Dec 27): the list's aria-label ends at the site's own unescaped quote, "...
    lawful permanent resident (", and the whole question stands in the row's <label>, which names a hidden input."""
    said = 'Are you a U.S. person? (A U.S. person is a citizen or lawful permanent resident ("green card" holder).)'
    cut = said.partition('"')[0]

    def row(n, label, name=cut):
        return (f'<tr><th><label for="h{n}">{label}<span>*</span></label></th><td><input aria-label="{name}" green="" '
                f'role="combobox"><input type="hidden" id="h{n}"></td></tr>')
    got = fields_of(srv, tmp_path, "<table>" + row(1, said) + "</table>")
    assert [f["label"] for f in got] == [said + "*"], got
    # (never another row's, a label that starts otherwise, two that both do, or one hidden; nor for a name that isn't
    # cut)
    other = "Are you 18 or older?"
    for body, want in (
            (f'<table><tr><td><label for="x">{said}</label></td></tr>' + row(2, other) + "</table>", cut.strip()),
            ("<table>" + row(3, said).replace("</th>", f"<label>{said} Or not.</label></th>") + "</table>",
             cut.strip()),
            ("<table>" + row(4, said).replace("<th>", '<th style="display:none">') + "</table>", cut.strip()),
            ("<table>" + row(5, "Are you a U.S. person? (whole)", "Are you a U.S. person?") + "</table>",
             "Are you a U.S. person?")):
        got = fields_of(srv, tmp_path, body)
        assert [f["label"] for f in got] == [want], (body, got)


# a County list as a careers site may mark it required (the report: SuccessFactors' "County" and "State" boxes, marked
# required, left empty on a page the card called filled)
_COUNTY = '<input type="text" role="combobox" placeholder="No Selection" aria-label="County">'
_PICKLIST = ('<div class="sfCascadingPicklist"><div class="paginatedPicklistContainer">' + _COUNTY
             + '<button type="button">&#9662;</button></div></div>')
_REQUIRED_MARKS = {
    "a class": '<div><span class="required">*</span><label>County</label>' + _COUNTY + '</div>',
    "a class that only holds the word": '<div><span class="requiredStar">*</span><label>County</label>' + _COUNTY
                                        + '</div>',
    "a bare star": '<div><span>*</span><label>County</label>' + _COUNTY + '</div>',
    "a star in the label's cell": '<table><tr><td><span>*</span> <label>County</label></td><td>' + _COUNTY
                                  + '</td></tr></table>',
    "a class above the list's own wrappers": '<div><div><span class="required">*</span><label>County</label></div>'
                                             '<div>' + _PICKLIST + '</div></div>',
    "aria-required above the list's own wrappers": '<div aria-required="true"><label>County</label><div>' + _PICKLIST
                                                   + '</div></div>',
}


@pytest.mark.parametrize("shape", list(_REQUIRED_MARKS))
def test_a_required_mark_is_read_and_its_star_is_no_answer(srv, tmp_path, shape):
    (county,) = _fields_of(srv, tmp_path, _REQUIRED_MARKS[shape])
    assert (county["required"], county["value"]) == (True, ""), county


@pytest.mark.parametrize("mark", ['<p><span>*</span> Required fields</p>',
                                  '<span class="requiredNote">Optional</span>'])
def test_a_star_that_explains_stars_marks_no_box(srv, tmp_path, mark):
    (county,) = _fields_of(srv, tmp_path, '<div>' + mark + '<label>County</label>' + _COUNTY + '</div>')
    assert not county["required"], county


# stars that aren't the box's own (a footnote's, a legend's, a neighbour's, a heading's, a choice's): an optional box
# read as required was answered by the desk (a No to texts, a privacy box ticked) or held the send
_MIDDLE = '<label for="a">Middle name</label><input id="a">'
_NOT_ITS_STAR = {
    "a footnote": f'<div>{_MIDDLE}<small><sup>*</sup> We never share this</small></div>',
    "a legend with =": f'<p><span>*</span> = must be completed</p>{_MIDDLE}',
    "a split legend": f'<div><div><span>*</span></div><div>Required fields</div></div>{_MIDDLE}',
    "a split legend in other words": f'<div><b>*</b></div><div>Fields marked with a star are mandatory</div>{_MIDDLE}',
    "a list beside it": f'<div><div>{_MIDDLE}</div><div><label id="l">Country <span>*</span></label>'
                        '<button type="button" aria-haspopup="listbox" aria-labelledby="l">Select</button></div></div>',
    "an upload beside it": f'<div><div>{_MIDDLE}</div><div><h3>Resume <span>*</span></h3>'
                           '<button type="button">Upload resume</button></div></div>',
    "the next heading": f'<section>{_MIDDLE}<h3>Equal Opportunity <sup>*</sup></h3></section>',
    "a label that says optional": '<div><label for="a">Middle name (optional)</label><input id="a"><span>*</span></div>',
    "a row of stars": f'<div>{_MIDDLE}<div><span>*</span><span>*</span><span>*</span></div></div>',
    "a mask": f'<div>{_MIDDLE}<span>****</span></div>',
    "a footnote under one box to tick": '<div><label><input type="checkbox" id="a">Text me job news</label>'
                                        '<p><sup>*</sup> Message rates may apply</p></div>',
    "one choice's own": '<div><fieldset><legend>Shifts</legend><label><input type="checkbox" name="s" value="1">Days'
                        '<sup>*</sup></label><label><input type="checkbox" name="s" value="2">Nights</label>'
                        '</fieldset></div>',
}


@pytest.mark.parametrize("shape", list(_NOT_ITS_STAR))
def test_a_star_that_is_not_the_boxs_own_leaves_it_optional(srv, tmp_path, shape):
    fields = fields_of(srv, tmp_path, f'<form>{_NOT_ITS_STAR[shape]}</form>')  # (no button, which alone would do)
    box = [f for f in fields if f["label"].startswith(("Middle name", "Text me", "Shifts"))]
    assert box and not any(f["required"] for f in box), fields


def test_a_bare_star_beside_the_lists_own_arrow_is_read(srv, tmp_path):
    (county,) = _fields_of(srv, tmp_path, '<div><span>*</span><label>County</label><div>' + _PICKLIST + '</div></div>')
    assert county["required"], county


@pytest.mark.parametrize("shown, value", [("Required", "Required"), ("A*", "A*"), ("<span>*</span> Texas", "Texas"),
                                          ("<span>(required)</span>", ""), ("Grade A* only", "Grade A* only")])
def test_a_lists_value_keeps_all_but_a_mark_of_its_own(srv, tmp_path, shown, value):
    (field,) = _fields_of(srv, tmp_path, '<div><label id="l">Grade</label><div><input role="combobox" '
                          f'aria-labelledby="l" aria-haspopup="listbox"><div>{shown}</div></div></div>')
    assert field["value"] == value, field


@pytest.mark.parametrize("label", ["Chatbot projects: what was your input? *", "Chatbot experience: input your message flows",
                                   "Chatbot design: what makes a good message?", "Chatbot input *"])
def test_a_question_about_chats_is_no_chats_box(srv, tmp_path, label):
    (field,) = _fields_of(srv, tmp_path, f'<label for="a">{label}</label><textarea id="a"></textarea>')
    assert not field.get("chat") and not field.get("aside"), field


@pytest.mark.parametrize("label, attr, chat", [("Chatbot User Input Box With Send Button", "", True),
                                               ("Chat input", "", True), ("Chatbot User Input", "required", False)])
def test_a_chats_own_box_by_its_whole_label(srv, tmp_path, label, attr, chat):
    (field,) = _fields_of(srv, tmp_path, f'<label for="a">{label}</label><input id="a" {attr}>')
    assert bool(field.get("chat")) is chat, field

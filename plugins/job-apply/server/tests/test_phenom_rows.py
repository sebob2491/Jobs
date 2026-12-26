"""Phenom-shaped forms whose rows, dates and links are easy to get wrong (the review of the Phenom package): a row or a
date never filled from another entry, a box outside the rows never taken for one, a row never deleted unless it is
surely the empty one a wrong press drew. Made-up pages, employers and values only."""

import asyncio
import functools
import http.server
import json
import re
import threading
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
import yaml
from conftest import FIXTURES, browser_available, open_desk, person_browser, run
from test_site_walks import until_stopped

from job_apply import autofill, browser_dates, config, history, pipeline, report, review_check, similar
from job_apply.autofill import Profile
from job_apply.desk import Desk

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


# what each page of Phenom's says of itself (the marks formjs.PHENOM_JS reads)
MARKED = '<html data-ph-id="ph-page-element-page9-example"><head data-ph-id="ph-page-element-page9-sample">'


def page(tmp_path, body: str, name: str = "p.html", phenoms: bool = True) -> str:
    """A page of Phenom's, or (not `phenoms`) the same one with none of its marks: any other site's."""
    path = tmp_path / name
    path.write_text(f"<!doctype html>{MARKED if phenoms else '<html><head>'}<meta charset=utf-8>"
                    f"<title>Application</title></head><body>{body}</body></html>", encoding="utf-8")
    return path.as_uri()


@pytest.fixture
def site(tmp_path):
    """The test's pages over http: the form reader reads a "Complete Your Application" link only there."""
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def shown(srv, tmp_path, body: str) -> None:
    job = srv.add_job(url=page(tmp_path, body), title="Equipment Technician", company="Example Stores")["job"]
    run(srv.open_application(job_id=job["id"]))


def js(srv, script: str):
    async def read():
        return await (await srv.browser.page()).evaluate(script)
    return run(read())


def box(i: str, label: str, value: str = "", more: str = "") -> str:
    return f'<div><label for="{i}">{label}</label><input id="{i}" value="{value}" {more}></div>'


def drive(srv, tmp_path, body: str, answers: int = 0, site: str = ""):
    """One job through the desk until it stops; `answers` rounds of its card answered (by number)."""
    url = page(tmp_path, body, "job.html")
    job = srv.add_job(url=site + "job.html" if site else url, title="Equipment Technician",
                      company="Example Stores")["job"]
    desk = Desk(srv)
    ap = desk.applier

    async def go():
        ap.start()
        try:
            r = ap.enqueue(job["id"])
            await until_stopped(r)
            for _ in range(answers):
                if r.need != "questions":
                    break
                many = [q["label"] for q in r.questions]
                given = {}
                for n, q in enumerate(r.questions):
                    key = f"{q.get('section') or ''} | {q['label']} | " if many.count(q["label"]) > 1 else q["label"]
                    given[key] = f"{100 + n} Elm St"
                desk.answer(job["id"], [{"label": k, "value": v, "remember": False} for k, v in given.items()])
                await until_stopped(r)
            return r, r.page.url
        finally:
            await ap.stop()
    return run(go())


NEXT = ('<button type="button" onclick="location.href=\'review.html\'">Next</button>')


def review(tmp_path) -> None:
    page(tmp_path, "<h1>Review</h1><p>Review your application</p><button type=submit>Submit Application</button>",
         "review.html")


# ---- the way in

OTHER_DRAFT = "<h1>Equipment Technician</h1><p>Job ID 5551234.</p><a href='home.html'>Apply Now</a>"


@pytest.mark.parametrize("links", [1, 2])
def test_another_jobs_kept_draft_is_never_opened_by_its_complete_link(srv, tmp_path, site, links):
    """A candidate home's "Complete Your Application" is a kept draft's, as "Continue Application" is: with nothing
    saying it is this job's, it is the person's."""
    page(tmp_path, "<h1>Welcome back</h1><h3>Line Cook, Store 12</h3><a href='apply.html?jobSeqNo=9990001'>Complete "
         "Your Application</a>" + ("<h3>Other</h3><a href='apply.html?jobSeqNo=9990002'>Complete Your Application</a>"
                                   if links == 2 else ""), "home.html")
    page(tmp_path, "<h1>Line Cook</h1><form><label>First Name*<input required></label></form>", "apply.html")
    r, url = drive(srv, tmp_path, OTHER_DRAFT, site=site)
    assert r.status == "needs_you" and url.endswith("home.html"), (r.status, url, r.log)


def test_a_fill_out_link_is_pressed_only_after_the_jobs_own_form_where_its_the_only_one(srv):
    link = {"text": "Fill Out Application", "way_link": True, "href": "https://x.example/apply"}
    data = {"actions": [link], "url": "https://x.example/home", "headings": ["Line Cook, Store 12"]}
    run_ = pipeline.Run(job_id=1, title="Line Cook")
    assert not pipeline._after_own_form(run_, link, data)
    run_.seen_form = True
    assert pipeline._after_own_form(run_, link, data)
    assert not pipeline._after_own_form(run_, link, {**data, "actions": [link, dict(link)]})


@pytest.mark.parametrize("link,opens", [("apply.html?jobSeqNo=9990001", False), ("apply.html?jobSeqNo=55512345", False),
                                        ("apply.html?jobSeqNo=EXUS5551234EXTERNALENUS", True), ("apply.html", False),
                                        ("apply.html#jobSeqNo=EXUS9990001EXTERNALENUS", False),
                                        ("apply.html#/jobs/5551234", True),
                                        ("apply.html?applicationId=9990001", False)])
def test_a_link_to_another_jobs_application_is_never_pressed(srv, tmp_path, site, link, opens):
    """After this job's own short form, a candidate home with one job's "Fill Out Application": another's, by the id
    in its link, was filled and called this job's. This job's own (Five Guys' link holds its id) is the way on; one
    that names no job, on a page that doesn't say whose it is, is the person's."""
    review(tmp_path)
    page(tmp_path, f"<h1>Your applications</h1><h3>Store 12</h3><a href='{link}'>Fill Out Application</a>", "home.html")
    page(tmp_path, "<h1>Step two</h1><form>" + box("ln", "Last Name*", "", "required") + NEXT + "</form>", "apply.html")
    page(tmp_path, "<h1>Equipment Technician</h1><form>" + box("fn", "First Name*", "", "required")
         + "<button type=button onclick=\"location.href='home.html'\">Next</button></form>", "job.html")
    [(r, _)] = through(srv, [site + "job.html?jobSeqNo=5551234"], lambda q: None)
    assert (r.status == "ready") == opens, (r.status, r.log)
    if not opens:
        assert "nothing on the page says it's this job's" in r.reason and "home.html" in r.page_info["url"], r.log


@pytest.mark.parametrize("href,job,form_at,another", [
    ("https://x.example/apply?jobSeqNo=EXEXUS1", {"url": "https://x.example/us/en/job/EX1/Cook"},
     "https://x.example/hvhapply?jobSeqNo=EXEXUS1", False),
    ("https://x.example/apply?jobSeqNo=EXUSR123456EXT", {"url": "https://x.example/job/R12345/Cook"}, "", True),
    ("https://x.example/apply?jobSeqNo=EXUSR12345EXT", {"url": "https://x.example/job/R12345/Cook"}, "", False),
    ("https://x.example/apply?jobSeqNo=EXUSR12345EXT", {"url": "https://x.example/cook"}, "", None),
    ("https://x.example/job/Tempe-AZ-85281/Cook_R12345/apply", {"url": "https://x.example/job/Tempe-AZ-85281/Cook_R12345"},
     "", False),
    ("https://x.example/apply?step=2", {"url": "https://x.example/job/R12345/Cook"}, "", False)])
def test_whose_job_a_link_names(href, job, form_at, another):
    assert pipeline._names_another_job(href, job, form_at) is another


# ---- which entry a row is

ROWS_PROFILE = Profile({"work_history": [
    {"title": "Equipment Technician", "company": "Intel", "location": "Chandler, AZ", "start": "2021-03",
     "end": "present", "description": "Maintained etch tools."}],
    "education_history": [{"school": "Arizona State University", "degree": "BS", "start": 2016, "end": 2020}]})


def rows(kind: str, *said) -> list[dict]:
    return [{"id": f"{n}.{i}", "kind": "text", "label": label + "*", "required": True, "value": value,
             "row": {"kind": kind, "n": n}, "phenom": True}
            for n, boxes in enumerate(said, 1) for i, (label, value) in enumerate(boxes)]


def filled(fields, prof=ROWS_PROFILE) -> set[str]:
    return {f["id"] for f in autofill.plan_autofill(fields, prof)["to_fill"]}


@pytest.mark.parametrize("other", [("Warehouse Associate", "Intel"), ("Guard", "Intel Security Services")])
def test_a_row_with_another_title_or_employer_takes_nothing_of_the_job(other):
    fields = rows("work", *[[("Job Title", t), ("Company", c), ("Start Date", "")]
                            for t, c in (other, ("Equipment Technician", "Intel"))])
    assert filled(fields) == {"2.2"}


@pytest.mark.parametrize("profile,row", [("Banner", "Banner Bank"), ("Target", "Target Optical"),
                                         ("Arizona State University", "Arizona State University Prep Academy")])
def test_a_longer_name_is_another_employer(profile, row):
    prof = Profile({"work_history": [{"title": "Cook", "company": profile, "start": "2021-03"}]})
    assert not filled(rows("work", [("Job Title", "Cook"), ("Company", row), ("Start Date", "")]), prof)


def test_two_stints_alike_and_names_written_another_way_are_matched():
    prof = Profile({"work_history": [{"title": "Senior Technician", "company": "McDonald's", "start": "2022-10"},
                                     {"title": "Senior Technician", "company": "McDonald's", "start": "2021-10"}]})
    fields = rows("work", [("Job Title", "Sr. Technician"), ("Company", "McDonalds"), ("Start Date", "10/2021"),
                           ("End Date", "")],
                  [("Job Title", "Senior Technician"), ("Company", "McDonald's"), ("Start Date", "")])
    sections = [f["section"] for f in autofill.in_rows(fields, prof)]
    assert sections == ["Work Experience 2"] * 4 + ["Work Experience 1"] * 3


def test_a_row_the_profile_lacks_is_asked_under_its_own_employer():
    fields = rows("work", [("Job Title", "Server"), ("Company", "Ann's Diner"), ("Start Date", "")])
    plan = autofill.plan_autofill(fields, ROWS_PROFILE)
    assert [q["whose"] for q in plan["needs_input"]] == ["Ann's Diner (work experience)"]
    assert [q["section"] for q in plan["needs_input"]] == ["Another job on the form (work experience)"]
    assert autofill.entry_of(plan["needs_input"][0], ROWS_PROFILE) is None


@pytest.mark.parametrize("shown_as", ["Select One", "Select..."])
def test_a_list_still_on_select_one_names_no_school(shown_as):
    fields = rows("education", [("School", shown_as), ("Degree", ""), ("Start Date", "")])
    fields[0]["kind"] = "listbox"
    assert {"1.1", "1.2"} <= filled(fields)


def test_a_self_employed_supervisors_name_is_left():
    prof = Profile({"work_history": [{"title": "Handyman", "company": "Self-employed", "start": "2021-03"}]})
    fields = rows("work", [("Job Title", "Handyman"), ("Employer", "Self-Employed"),
                           ("Supervisor Name", "Self employed")])
    assert "1.2" not in filled(fields, prof)


def test_answers_to_two_rows_questions_go_in(srv, tmp_path):
    """The card's "Work Experience 1 | Street Address* | " is found again on the page it was asked on."""
    one = [("Intel", "Equipment Technician"), ("Example Fab Services", "Maintenance Technician")]
    html = "<h3>Work Experience</h3><form>" + "".join(
        '<div class="row">' + box(f"c{i}", "Company Name*", c, "required") + box(f"t{i}", "Job Title*", t, "required")
        + box(f"a{i}", "Street Address*", "", "required") + '<button type="button">Delete</button></div>'
        for i, (c, t) in enumerate(one)) + '<button type="button">Add</button>' + NEXT + "</form>"
    review(tmp_path)
    r, url = drive(srv, tmp_path, html, answers=1)
    assert r.status == "ready" and url.endswith("review.html"), (r.status, r.questions, r.log)


# ---- what is a row

PERSON = box("fn", "First Name*") + box("em", "Email*") + box("ci", "City*")


@pytest.mark.parametrize("before,extra", [
    (PERSON, '<button type="button">Add another job</button>'),
    (box("ci", "City*"), '<button type="button">Add another job</button>'),
    (box("co", "Company") + box("jt", "Job Title"), '<button type="button">Add another file</button>')])
def test_a_whole_form_is_no_row(srv, tmp_path, before, extra):
    later = "" if "Job Title" in before else (
        "<h3>Work Experience</h3>" + box("jt", "Job Title*") + box("co", "Company*") + box("sd", "Start Date*")
        + "<h3>More</h3>" + box("av", "What date are you available to start?*"))
    shown(srv, tmp_path, "<form>" + before + later + extra + "</form>")
    assert [f["label"] for f in run(srv.inspect_form())["fields"] if f.get("row")] == []


ADD = """<h3>{head}</h3><div id="w"></div><button type="button" onclick="add()">{button}</button>
<script>let n=0; function add() {{ setTimeout(() => {{ n++; const d = document.createElement('div');
d.innerHTML = `{row}<button type="button" onclick="window.dels=1; this.parentElement.remove()">Delete</button>`;
document.getElementById('w').appendChild(d); }}, {delay}); }}</script>"""
LABELLED = "<label>Job Title<input></label><label>Company<input></label>"


def added(srv, tmp_path, row=LABELLED, head="Work Experience", button="Add Work Experience", before="", delay=0):
    shown(srv, tmp_path, before + ADD.format(head=head, row=row, button=button, delay=delay))
    out = run(srv.add_entries("work", count=2))
    return out, js(srv, "[document.querySelectorAll('#w > div').length, window.dels || 0]")


@pytest.mark.parametrize("row", ["<input placeholder='Job Title'><input placeholder='Company'>",
                                 "<div><div>Job Title</div><input></div><div><div>Company</div><input></div>"])
def test_a_row_named_without_labels_is_counted_and_kept(srv, tmp_path, row):
    out, on_page = added(srv, tmp_path, row)
    assert (out["after"], on_page) == (2, [2, 0]), out


def test_a_row_whose_boxes_have_no_name_is_never_deleted(srv, tmp_path):
    out, on_page = added(srv, tmp_path, "<input><input>", button="Add")
    assert not out.get("wrong") and on_page == [1, 0], out


@pytest.mark.parametrize("before", [box("p", "Position", "Technician", "readonly"),
                                    "<h3>Your details</h3>" + box("co", "Company")])
def test_a_box_outside_the_rows_counts_as_none(srv, tmp_path, before):
    out, on_page = added(srv, tmp_path, "<h4>Work Experience ${n}</h4>" + LABELLED, before=before)
    assert (out["before"], out["clicks"], on_page[0]) == (0, 2, 2), out


@pytest.mark.parametrize("head,button", [
    ("Employment History (including military service)", "Add Employment"),
    ("Employment History (please explain any gaps)", "Add Employment"),
    ("Work Experience (including volunteer work)", "Add"),
    ("Education and Work Experience", "Add")])
def test_a_heading_that_names_the_kind_keeps_its_add(srv, tmp_path, head, button):
    out, on_page = added(srv, tmp_path, head=head, button=button)
    assert (out["clicks"], on_page[0]) == (2, 2), out


def test_a_list_drawn_again_loses_no_row(srv, tmp_path):
    """The person's saved row, drawn again by a press that adds nothing, is never taken for the press's."""
    shown(srv, tmp_path, """<h3>Employment Eligibility Documents</h3><div id=w></div>
    <button type=button onclick="draw()">Add Document</button><script>function draw() {
    document.getElementById('w').innerHTML = `<div class=row><div id=l1>Document type</div>
    <div role=combobox aria-labelledby=l1 tabindex=0>Passport</div>
    <button type=button onclick="window.dels=1; this.parentElement.remove()">Delete</button></div>`} draw()</script>""")
    run(srv.add_entries("work"))
    assert js(srv, "[document.querySelectorAll('.row').length, window.dels || 0]") == [1, 0]


def test_only_a_rows_own_delete_is_pressed(srv, tmp_path):
    shown(srv, tmp_path, """<h3>Employment</h3><button type=button onclick="document.getElementById('w').innerHTML =
    '<div><label>Notes<input></label><button type=button onclick=&quot;window.dels=1&quot;>Remove my saved resume'
    + '</button></div>'">Add Item</button><div id=w></div>""")
    out = run(srv.add_entries("work"))
    assert js(srv, "window.dels || 0") == 0 and not out.get("removed"), out


def test_a_wrong_press_closes_that_button_on_that_page_alone(srv, tmp_path):
    """A later page's own Work Experience still gets its rows."""
    wrong = ADD.format(head="Employment Documents", button="Add Item", delay=0,
                       row="<label>Document type<input></label>")
    page(tmp_path, "<h1>Work Experience</h1>" + box("ci", "City*") + ADD.format(
        head="Work Experience", button="Add Work Experience", delay=0,
        row="<h4>Work Experience ${n}</h4>" + LABELLED) + NEXT, "p2.html")
    review(tmp_path)
    r, _ = drive(srv, tmp_path, "<h1>Employment history and documents</h1><form>" + box("fn", "First Name*") + wrong
                 + "<button type=button onclick=\"location.href='p2.html'\">Next</button></form>")
    assert "added 2 work block(s)" in r.log, r.log


def test_a_row_slow_to_draw_is_followed_by_the_others_later(srv, tmp_path):
    """Not pressed again while nothing shows; once the late row is there, the rest are added."""
    shown(srv, tmp_path, ADD.format(head="Work Experience", button="Add", delay=4000, row=LABELLED))
    first = run(srv.add_entries("work", count=2))
    assert first["drew_none"], first
    srv.browser.adds_to_leave = {first["where"]: first["before"]}
    try:
        assert run(srv.add_entries("work", count=2))["clicks"] == 0
        js(srv, "new Promise((done) => setTimeout(done, 3000))")
        later = run(srv.add_entries("work", count=2))
    finally:
        srv.browser.adds_to_leave = {}
    assert (later["before"], later["clicks"]) == (1, 1), later


# ---- ticks and names


@pytest.mark.parametrize("ticks", [
    ("Currently employed full time", "Currently employed part time", "Not currently employed"),
    ("I currently work here", "I previously worked here", "I have never worked here")])
def test_a_questions_choices_stay_one_required_question(srv, tmp_path, ticks):
    shown(srv, tmp_path, "<form><fieldset aria-required=true><legend>What is your status? *</legend>" + "".join(
        f'<label><input type="checkbox" name="st" value="{n}"> {t}</label>' for n, t in enumerate(ticks))
        + "</fieldset></form>")
    fields = run(srv.inspect_form())["fields"]
    assert [(f["kind"], f["required"], len(f["options"])) for f in fields] == [("checkbox_group", True, 3)], fields


@pytest.mark.parametrize("heading", ["Which shifts can you work?", "Veteran Status"])
def test_a_tick_group_keeps_a_name_that_is_the_pages_heading(srv, tmp_path, heading):
    shown(srv, tmp_path, f"<h1 id=h>{heading}</h1><form>" + box("n", "Name*") + "<fieldset aria-labelledby=h>"
          + "".join(f'<label><input type="checkbox" name="r">{t}</label>' for t in ("Days", "Nights")) +
          "</fieldset></form>")
    assert run(srv.inspect_form())["fields"][-1]["label"] == heading


def test_a_past_jobs_street_box_is_never_given_the_persons_home():
    """Five Below's long street label ("Address Line 1 (Street Address): Enter your house or building number ...") is
    the person's street on the form itself, and never in a row of a job, the profile's or another."""
    street = ("Address Line 1 (Street Address): Enter your house or building number and street name only. These fields "
              "are mandatory. Don\u2019t include your city, state, or ZIP code. ")
    prof = Profile({**ROWS_PROFILE.data, "personal": {"address": {"line1": "100 W Main St"}}})
    fields = rows("work", *[[("Job Title", t), ("Company", c), (street, "")]
                            for t, c in (("Equipment Technician", "Intel"), ("Server", "Ann's Diner"))])
    own = {"id": "own", "phenom": True, "kind": "text", "label": street, "required": True, "value": ""}
    assert filled([own, *fields], prof) == {"own"}


def test_a_row_that_shows_a_degree_with_its_major_is_that_schools():
    """A site's reading of the resume that shows no school, and the degree with its major in one ("Bachelor of Science
    in Nursing"): the profile's entry with that major, and never one with another."""
    def school(major):
        return Profile({"education_history": [{"school": "Arizona State University", "degree": "BS", "major": major,
                                               "start": 2016, "end": 2020}]})
    fields = rows("education", [("School", ""), ("Degree", "Bachelor of Science in Nursing"), ("Start Date", "2016")])
    assert filled(fields, school("Nursing")) == {"1.0"}
    assert not filled(fields, school("Accounting"))


def test_a_row_whose_names_hold_a_star_written_as_html_is_counted_and_kept(srv, tmp_path):
    """An aria-label holding a site's own HTML (<span class="req">*</span>) names a row's box by its words alone, as it
    does for the form reader."""
    star = "&lt;span class=&quot;req&quot;&gt;*&lt;/span&gt;"
    out, on_page = added(srv, tmp_path, f"<input aria-label='Job Title {star}'><input aria-label='Company {star}'>")
    assert (out["after"], on_page) == (2, [2, 0]), out


# ---- dates


@pytest.mark.parametrize("given", ["5/12/65", "6/1/68"])
def test_a_two_digit_year_is_never_guessed(given):
    assert autofill.parse_date(given) is None


DATEBOX = """<form><label for="g">{label}</label><div class="react-datepicker-wrapper">
<div class="react-datepicker__input-container"><input id="g" placeholder="{hint}"></div></div></form>
<script>const g = document.getElementById('g'); let ok = '';
g.addEventListener('blur', () => {{ const m = {takes}.exec(g.value);
  if (m) ok = {writes}; g.value = ok; }});</script>"""


@pytest.mark.parametrize("label,hint,takes,writes,given,want", [
    ("Graduation Year", "", r"/^\d{4}$/", "g.value", "2020", "2020"),
    ("Year of graduation", "YYYY", r"/^\d{4}$/", "g.value", "2020", "2020"),
    ("Shift start", "", r"/^\d{1,2}:\d\d [AP]M$/", "g.value", "9:00 AM", "9:00 AM"),
    ("Start", "", r"/^\d\d\/\d\d\/\d{4}$/", "g.value + ' 12:00 AM'", "1/4/2027", "01/04/2027 12:00 AM")])
def test_year_time_and_date_with_time_boxes_take_their_answer(srv, tmp_path, label, hint, takes, writes, given, want):
    shown(srv, tmp_path, DATEBOX.format(label=label, hint=hint, takes=takes, writes=writes))
    field = run(srv.inspect_form())["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": given}]))
    assert out["ok"] and js(srv, "document.getElementById('g').value") == want, out


MONTHS = """<form><label for="s">From*</label><input id="s" role="combobox" aria-haspopup="dialog" aria-controls="pp"
placeholder="Select date" readonly></form><div id="pp" role="dialog" aria-label="Choose Date" style="display:none">
<button type="button" aria-label="Previous Year" onclick="mv(-1)">&lt;</button>
<button type="button" id="yy">2026</button><button type="button" aria-label="Next Year" onclick="mv(1)">&gt;</button>
<div id="ms"></div></div>
<script>let year = 2026; const s = document.getElementById('s'), pp = document.getElementById('pp');
function mv(d) {{ window.presses = (window.presses || 0) + 1; year += d;
  setTimeout(() => {{ document.getElementById('yy').textContent = year; }}, {lag}); }}
'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ').forEach((n, i) => {{
  const c = document.createElement('span'); c.textContent = n + ' '; document.getElementById('ms').appendChild(c);
  c.onclick = () => {{ s.value = String(i + 1).padStart(2, '0') + '/' + (year + {off}); pp.style.display = 'none'; }};
}});
s.onclick = () => {{ pp.style.display = 'block'; }};
document.addEventListener('keydown', (e) => {{ if (e.key === 'Escape') pp.style.display = 'none'; }});</script>"""


def test_a_calendar_that_redraws_late_is_waited_for(srv, tmp_path):
    shown(srv, tmp_path, MONTHS.format(lag=130, off=0))
    field = run(srv.inspect_form())["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": "05/2022"}]))
    assert out["ok"] and js(srv, "document.getElementById('s').value") == "05/2022", out
    assert js(srv, "window.presses") == 4  # (one a year from 2026, none again before the last one showed)


@pytest.mark.parametrize("held", ["", "11/2019"])
def test_a_wrong_month_is_put_back_or_taken_out_and_the_reader_says_what_shows(srv, tmp_path, held):
    """Its calendar writes the year before the one pressed. What the box held goes back in where it can be typed."""
    shown(srv, tmp_path, MONTHS.format(lag=0, off=-1).replace("readonly>", f'value="{held}">'))
    field = run(srv.inspect_form())["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": "05/2022"}]))
    on_page = js(srv, "document.getElementById('s').value")
    assert not out["ok"] and on_page == held and run(srv.inspect_form())["fields"][0]["value"] == held, (out, on_page)


def test_a_wrong_month_that_cant_be_taken_out_is_read_as_it_shows(srv, tmp_path):
    """A read-only box is filled by its calendar alone: the wrong month stays, and is never said to be an empty box."""
    shown(srv, tmp_path, MONTHS.format(lag=0, off=-1))
    field = run(srv.inspect_form())["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": "05/2022"}]))["results"][0]
    assert not out["ok"] and out["left"] == "05/2021" and "05/2021, not 05/2022" in out["error"], out
    assert js(srv, "document.getElementById('s').value") == "05/2021"
    assert run(srv.inspect_form())["fields"][0]["value"] == "05/2021"


WRONG_FROM = MONTHS.format(lag=0, off=-1).replace("From*", "From").replace(
    "<form>", "<h3>Work Experience 1</h3><form>" + box("t", "Job Title*") + box("c", "Company*"))


def test_a_wrong_month_left_in_a_box_is_found_by_the_look_before_sending(srv, tmp_path):
    shown(srv, tmp_path, WRONG_FROM)
    run(srv.autofill())
    fields = run(srv.inspect_form())["fields"]
    found = [box for box, _ in review_check.boxes({"fields": fields}, config.Profile.load(), {"company": "Example"},
                                                  mine={}, theirs=set(), attests=lambda f: False)]
    assert found == [f["id"] for f in fields if f["label"] == "From"], (found, fields)


def test_a_wrong_month_in_an_optional_box_stops_the_job(srv, tmp_path):
    """It was skipped as an optional box, and the job called ready with a wrong month in it."""
    review(tmp_path)
    form = WRONG_FROM.replace("</form>", NEXT + "</form>")
    r, url = drive(srv, tmp_path, form)
    assert r.status == "needs_you" and url.endswith("job.html") and "From" in r.reason, (r.status, r.reason, r.log)
    assert not any("optional field" in line for line in r.log), r.log


def test_an_answer_goes_over_the_wrong_month_the_desk_left(srv, tmp_path):
    """Asked on the card: the answer is tried again in the box that shows the desk's wrong month, never left at that."""
    form = MONTHS.format(lag=0, off=-1).replace("From*", "Available from").replace("</form>", NEXT + "</form>")
    review(tmp_path)
    desk = Desk(srv)
    job = srv.add_job(url=page(tmp_path, form, "job.html"), title="Equipment Technician", company="Example")["job"]

    async def go():
        desk.applier.start()
        try:
            r = desk.applier.enqueue(job["id"])
            r.once[pipeline.question_key("Available from")] = "05/2022"
            await until_stopped(r)
            asked = r.need, [q["label"] for q in r.questions], r.questions and r.questions[0].get("error")
            await r.page.evaluate("""() => {  // (its calendar put right meanwhile)
                document.querySelectorAll('#ms span').forEach((c, i) => { c.onclick = () => {
                    s.value = String(i + 1).padStart(2, '0') + '/' + year; pp.style.display = 'none'; }; }); }""")
            desk.answer(job["id"], [{"label": "Available from", "value": "05/2022", "remember": False}])
            await until_stopped(r)
            return r, asked
        finally:
            await desk.applier.stop()
    r, asked = run(go())
    assert asked[:2] == ("questions", ["Available from"]) and "05/2021, not 05/2022" in asked[2], (asked, r.log)
    assert r.status == "ready", (r.reason, r.log)


def test_an_answer_the_person_gave_is_not_emptied_as_an_echo():
    """A supervisor box holding the employer's name is a parsed resume's echo, unless the person answered it."""
    def plan(answered):
        fields = rows("work", [("Job Title", "Equipment Technician"), ("Company", "Intel"),
                               ("Name of Supervisor", "Intel")])
        return autofill.plan_autofill(fields, ROWS_PROFILE, answered=answered)
    assert "1.2" in [q["id"] for q in plan(None)["needs_input"]]
    its = pipeline.placed_key({"section": "Work Experience 1", "label": "Name of Supervisor*"})
    assert "1.2" in [a["id"] if isinstance(a, dict) else a for a in plan({its})["already_filled"]]


# ---- a row's answers are its own


def rows_html(*rows, head="Work Experience") -> str:
    """A list of jobs a site filled from the resume: (company, title, the boxes it still wants, by label)."""
    return f"<h3>{head}</h3><form>" + "".join(
        '<div class="row">' + box(f"c{i}", "Company Name*", c, "required") + box(f"t{i}", "Job Title*", t, "required")
        + "".join(box(f"q{i}{n}", q, "", "required") for n, q in enumerate(asked))
        + '<button type="button">Delete</button></div>'
        for i, (c, t, asked) in enumerate(rows)) + '<button type="button">Add another</button>' + NEXT + "</form>"


def through(srv, urls, answer, watch=lambda desk: None):
    """The jobs at these pages one after another, each with its card's questions answered by `answer` until it has none:
    each one's run, and what every card asked."""
    desk = Desk(srv)
    ap, out = desk.applier, []

    async def go():
        ap.start()
        try:
            for n, url in enumerate(urls):
                job = srv.add_job(url=url, title="Equipment Technician", company=f"Example Stores {n}")["job"]
                r, cards = ap.enqueue(job["id"]), []
                await until_stopped(r)
                while r.need == "questions" and len(cards) < 3:
                    cards.append([(q.get("whose") or q.get("section"), q["label"]) for q in r.questions])
                    given = [a for q in r.questions for a in [answer(q)] if a]
                    if not given:
                        break
                    watch(desk.answer(job["id"], given))
                    await until_stopped(r)
                out.append((r, cards))
        finally:
            await ap.stop()
    run(go())
    return out


def remembered() -> str:
    """The person's remembered answers' file, as it is."""
    file = config.home() / "answers.yaml"
    return file.read_text(encoding="utf-8") if file.exists() else ""


def by_words(value, remember=True):
    """A card's answer as an older page, or Claude, sends it: by the question's words, Remember ticked."""
    return lambda q: {"label": q["label"], "value": value, "remember": remember}


@pytest.mark.parametrize("head,who", [("Work Experience", ("Ann's Diner", "Server")),
                                      ("Work Experience", ("Intel", "Equipment Technician")),
                                      ("Work Experience 1", ("Intel", "Equipment Technician"))])
@pytest.mark.parametrize("label,value", [("Reason for leaving*", "Moved away"), ("Street Address*", "9 Elm Rd"),
                                         ("Hourly wage*", "18")])
def test_a_rows_answer_goes_in_whatever_remember_says_and_is_asked_once(srv, tmp_path, head, who, label, value):
    review(tmp_path)
    notes = []
    [(r, cards)] = through(srv, [page(tmp_path, rows_html((*who, [label]), head=head))], by_words(value), notes.append)
    assert (r.status, len(cards)) == ("ready", 1), (r.need, cards, r.log)
    assert any(line.endswith("the desk fills it in, for this application only.") for line in r.log), r.log
    assert list(r.once.values()) == [value] and not remembered()
    assert "used for this application only" in notes[0] and "one job or school" in notes[0]


def test_a_rows_answer_is_never_given_to_another_employer_nor_under_availability(srv, tmp_path):
    """Ann's Diner's Start Date is no one's Available Start Date, here or at the next employer."""
    review(tmp_path)
    first = page(tmp_path, rows_html(("Ann's Diner", "Server", ["Start Date*"])).replace(
        "</form>", "<h3>Availability</h3>" + box("av", "Start Date*", "", "required") + "</form>"), "a.html")
    later = page(tmp_path, "<h1>Availability</h1><form>" + box("fn", "First Name*", "", "required")
                 + box("sd", "Start Date*", "", "required") + NEXT + "</form>", "b.html")

    def answer(q):
        if not q.get("whose"):
            return None
        return {"label": f"{q['whose']} | {q['label']} | ", "value": "01/2015", "remember": True}
    out = through(srv, [first, later], answer)
    assert "Start Date*" in [label for _, label in out[0][1][-1]], out[0][1]
    assert all(where != "Ann's Diner (work experience)" for where, _ in out[0][1][-1]), out[0][1]
    assert out[1][1] == [[(None, "Start Date*")]] or out[1][1] == [[("Availability", "Start Date*")]], out[1][1]
    assert not remembered()


def test_a_general_answer_is_never_a_past_jobs(srv):
    """An "Available Start Date" given by its words for this application stays out of a row's Start Date."""
    row = {"label": "Start Date*", "section": "Another job on the form (work experience)", "whose": "Ann's Diner (w)"}
    numbered = {"label": "Start Date*", "section": "Work Experience 2", "phenom": True}
    run_ = pipeline.Run(job_id=1, once={pipeline.question_key("Start Date*"): "06/01/2027"})
    assert pipeline._once_answer(run_, {"label": "Start Date*", "section": "Availability"}, ()) == "06/01/2027"
    assert pipeline._once_answer(run_, row, ()) is None and pipeline._once_answer(run_, numbered, ()) is None


def test_two_rows_asking_the_same_are_never_answered_by_their_words(srv, tmp_path):
    """Whose "Street Address" an answer by its words alone is can't be told: neither gets it, and that's said."""
    review(tmp_path)
    notes = []
    html = rows_html(("Ann's Diner", "Server", ["Street Address*"]), ("Bo's Cafe", "Cook", ["Street Address*"]))
    [(r, cards)] = through(srv, [page(tmp_path, html)], by_words("9 Elm Rd"), notes.append)
    assert not r.once and "more than one job or school" in str(notes[0]), (r.once, notes)
    assert [where for where, _ in cards[0]] == ["Ann's Diner (work experience)", "Bo's Cafe (work experience)"]


@pytest.mark.parametrize("section", ["Work Experience 2", "Education 1"])
def test_a_blocks_question_is_offered_to_no_other_job(section):
    q = {"label": "Do you have reliable transportation?", "kind": "select", "options": ["Yes", "No"]}
    assert similar.sheet_key(q, "Example Stores") and similar.may_ask(q, "Example Stores", similar.Personal.of(
        Profile({})))
    q.update(section=section, phenom=True)
    assert similar.sheet_key(q, "Example Stores") is None
    assert not similar.may_ask(q, "Example Stores", similar.Personal.of(Profile({})))


def test_the_card_on_the_page_says_whose_row_and_offers_no_remember(srv, tmp_path):
    """The real card: the past job named to the person, no Remember, and its answer in at the first press."""
    review(tmp_path)
    job = srv.add_job(url=page(tmp_path, rows_html(("Ann's Diner", "Server", ["Reason for leaving*"]))),
                      title="Equipment Technician", company="Example Stores")["job"]
    desk = Desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            r = desk.applier.enqueue(job["id"])
            await until_stopped(r)
            async with person_browser() as browser:
                tab = await browser.new_page()
                await open_desk(tab, desk, "home")
                form = tab.locator(f'form[data-answer="{job["id"]}"]')
                await form.wait_for(state="attached")
                said = await form.text_content(), await form.locator("[data-remember]").count()
                await form.locator("[data-q]").evaluate("(b) => { b.value = 'Moved away'; }")
                await tab.evaluate(f"""document.querySelector('[data-job="{job["id"]}"][data-job-act="fill"], '
                    + '[data-job="{job["id"]}"][data-job-act="save"]').click()""")
                await tab.wait_for_timeout(500)
            await until_stopped(r)
            return r, said
        finally:
            await desk.stop()
    r, (words, remembers) = run(go())
    assert "Ann's Diner (work experience): Reason for leaving*" in words and "For this application only." in words
    assert "remembers" not in r.log[-1] and remembers == 0 and r.status == "ready", (r.status, r.log)


# ---- a past employer the profile doesn't have is named on the card alone


def test_a_past_employers_name_reaches_no_report_note_log_or_history(srv, tmp_path):
    html = rows_html(("Ann's Diner", "Server", ["Reason for leaving*"]))
    html = html.replace("<form>", "<div role=alert>Error: Reason for leaving Ann's Diner is required</div><form>")
    job = srv.add_job(url=page(tmp_path, html), title="Equipment Technician", company="Example Stores")["job"]
    ap, folder = Desk(srv).applier, Path(srv.tracker().get(job["id"])["folder"])

    async def go():
        ap.start()
        try:
            r = ap.enqueue(job["id"])
            # (the page is saved, its stop.json with it, a moment after the job says it stopped)
            await until_stopped(r, lambda: any(folder.rglob("stop.json")))
            return r
        finally:
            await ap.stop()
    r, prof = run(go()), config.Profile.load()
    assert r.need == "questions", r.log
    # (by the section alone, with nothing said to be hidden: it goes no further than the card)
    errors, r.page_info["errors"] = r.page_info["errors"], []
    for anonymous in (False, True):
        assert "Diner" not in json.dumps(report.build({**job, "folder": ""}, r, prof, anonymous=anonymous))
    r.page_info["errors"] = errors
    hide = ap._report_hidden(r)
    said = [report.build(job, r, prof, hide=hide), report.build(job, r, prof, anonymous=True, hide=hide),
            report.note(job, r, prof, hide=hide), r.log, r.reason, ap._history_hidden(r) and history.short_reason(
                "The page shows errors: Reason for leaving Ann's Diner is required", ap._history_hidden(r))]
    for text in said:
        assert "Diner" not in str(text), text
    assert all("Diner" not in path.read_text(encoding="utf-8") for path in folder.rglob("stop.json"))
    assert r.questions[0]["whose"] == "Ann's Diner (work experience)"  # (the card's own)


# ---- the Add buttons


def test_an_add_left_alone_for_one_job_is_pressed_for_another_filled_at_once(srv, tmp_path):
    """Two jobs whose Work Experience is added to at the same moment: the button one of them leaves alone (its press
    showed nothing there) is pressed in the other's form, and never again in its own."""
    body = ADD.format(head="Work Experience", row=LABELLED, button="Add", delay=0)
    ids = [srv.add_job(url=page(tmp_path, body, f"{n}.html"), title="Technician", company=f"Example {n}")["job"]["id"]
           for n in "ab"]
    ap, there = Desk(srv).applier, []

    async def one(job_id, closed):
        with srv.browser.desk_view(job_id) as view:
            await srv.open_application(job_id=job_id)
            r = pipeline.Run(job_id=job_id, page=view.page)
            if closed:
                r.entries_closed = {f"work\n{view.page.url}\nWork Experience | Add": ("nothing", 0)}
            there.append(job_id)
            while len(there) < 2:
                await asyncio.sleep(0.005)
            await ap._add_blocks(r, pipeline._Pass(0.0), "work", {})
            return await view.page.evaluate("document.querySelectorAll('#w > div').length")

    async def both():
        return await asyncio.gather(one(ids[0], False), one(ids[1], True))
    wanted = len(autofill.profile_entries(config.Profile.load(), "work_history"))
    assert run(both()) == [wanted, 0]


def test_the_add_that_names_the_kind_is_pressed_before_a_documents_one_below_it(srv, tmp_path):
    documents = ADD.format(head="Employment Documents", button="Add Item", delay=0, row="<label>Document type<input>"
                           "</label>").replace('id="w"', 'id="d"').replace("'w'", "'d'").replace("add()", "more()")
    shown(srv, tmp_path, ADD.format(head="Work Experience", button="Add Work Experience", delay=0, row=LABELLED)
          + documents.replace("let n=0;", ""))
    out = run(srv.add_entries("work", count=2))
    assert js(srv, "[document.querySelectorAll('#w > div').length, document.querySelectorAll('#d > div').length]") \
        == [2, 0] and not out.get("wrong"), out


def test_after_a_wrong_press_the_other_add_is_tried_at_once(srv, tmp_path):
    """Two plain Adds, the last under Employment Documents: its row is taken out, and the jobs' own Add pressed."""
    documents = ADD.format(head="Employment Documents", button="Add", delay=0, row="<label>Document type<input>"
                           "</label>").replace('id="w"', 'id="d"').replace("'w'", "'d'").replace("add()", "more()")
    review(tmp_path)
    r, _ = drive(srv, tmp_path, "<h1>Your history</h1><form>" + box("fn", "First Name*") + ADD.format(
        head="Work Experience", button="Add", delay=0, row=LABELLED) + documents.replace("let n=0;", "") + NEXT
                 + "</form>")
    wanted = len(autofill.profile_entries(config.Profile.load(), "work_history"))
    assert f"added {wanted} work block(s)" in r.log and any("I took the empty row out" in x for x in r.log), r.log
    assert [how for how, _ in r.entries_closed.values()].count("wrong") == 1, r.entries_closed


SCHOOL_ROW = "<label>School<input></label><label>Degree<input></label>"


@pytest.mark.parametrize("head,button", [("Education", "Add Education"), ("Education", "Add"),
                                         ("Schools", "Add Another School")])
def test_a_schools_add_is_never_pressed_for_a_job(srv, tmp_path, head, button):
    """A form with all the jobs it takes has no Add of theirs left: the school's below was pressed for the third."""
    out, on_page = added(srv, tmp_path, SCHOOL_ROW, head, button, before="<h3>Work Experience</h3>" + LABELLED)
    assert (out["clicks"], on_page) == (0, [0, 0]), out


@pytest.mark.parametrize("head,button", [("Work Experience", "Add Experience"), ("Employment", "Add")])
def test_a_jobs_add_is_never_pressed_for_a_school(srv, tmp_path, head, button):
    shown(srv, tmp_path, "<h3>Education</h3>" + SCHOOL_ROW + ADD.format(head=head, row=LABELLED, button=button,
                                                                        delay=0))
    out = run(srv.add_entries("education", count=2))
    assert out["clicks"] == 0 and js(srv, "document.querySelectorAll('#w > div').length") == 0, out


@pytest.mark.parametrize("says", ["Remove Education: 1", "Delete school 1"])
def test_a_wrong_rows_own_numbered_remove_is_known(srv, tmp_path, says):
    shown(srv, tmp_path, ADD.format(head="Experience and more", button="Add", delay=0,
                                    row="<label>School<input></label>").replace(">Delete<", f">{says}<"))
    out = run(srv.add_entries("work", count=2))
    assert out.get("wrong") and out["removed"], out


def test_a_press_that_drew_no_row_is_not_said_to_have_added_one(srv, tmp_path):
    review(tmp_path)
    r, _ = drive(srv, tmp_path, "<h3>Work Experience</h3><form>" + box("fn", "First Name*")
                 + '<button type="button">Add</button>' + NEXT + "</form>")
    assert any("added no row I could read" in x for x in r.log), r.log
    assert not any(x.startswith("added ") for x in r.log), r.log


# ---- a row is itself, whatever it is called and wherever it stands (the last check of the Phenom form)

# Next goes on once every required box holds something, and says to the review page's address what each one holds
SAID = ("<button type=button onclick=\"if ([...document.querySelectorAll('input[required]')].every((e) => e.value))"
        " location.href='review.html?' + new URLSearchParams([...document.querySelectorAll('input')].map((e, i) =>"
        " [e.id || 'n' + i, e.type === 'checkbox' ? e.checked : e.value]))\">Next</button>")
WHY = "Reason for leaving*"


def walked(srv, url, answer=None, between=None, rounds=3, company="Example Stores", remember=True, submit=False):
    """One job from this page until it's ready or asks nothing answered: its cards' questions answered one by one, as
    the desk's page does, after `between` (the person's own doing, or the site's); the run, what its review page was
    given, and what each card asked."""
    desk, cards = Desk(srv), []
    ap = desk.applier
    ap.auto_submit = submit

    async def go():
        ap.start()
        try:
            job = srv.add_job(url=url, title="Equipment Technician", company=company)["job"]
            r = ap.enqueue(job["id"], submit=submit)
            await until_stopped(r)
            for _ in range(rounds):
                if r.need != "questions":
                    break
                cards.append([(q.get("whose") or q.get("section"), q["label"]) for q in r.questions])
                given = [{"label": f"{q.get('whose') or q.get('section') or ''} | {q['label']} | "
                          f"{q.get('sublabel') or ''}" if q.get("one_entrys") or q.get("whose") else q["label"],
                          "value": value, "remember": remember}
                         for n, q in enumerate(r.questions) if (value := answer(n, q)) is not None] if answer else []
                if between:
                    await between(r)
                if not given and not between:
                    break
                if given:
                    desk.answer(r.job_id, given)
                else:
                    ap.resume(r.job_id)
                await until_stopped(r)
            return r, dict(parse_qsl(urlsplit(r.page.url).query)), cards
        finally:
            await ap.stop()
    return run(go())


def jobs_html(*jobs, more="", head="Work Experience") -> str:
    """rows_html's list, each row's boxes with what they show: (company, title, {label: value})."""
    return f"<h3>{head}</h3><form><div id=rows>" + "".join(
        '<div class="row">' + box(f"c{i}", "Company Name*", c, "required") + box(f"t{i}", "Job Title*", t, "required")
        + "".join(box(f"q{i}{n}", label, value, "required") for n, (label, value) in enumerate(asked.items())) + more
        + '<button type="button">Delete</button></div>'
        for i, (c, t, asked) in enumerate(jobs)) + '</div><button type="button">Add another</button>' + SAID + "</form>"


def test_a_row_that_names_no_job_takes_nothing_of_the_profiles(srv, tmp_path):
    """The site read another job's dates and duties, and neither its employer nor its title."""
    theirs = {"Start Date*": "01/2015", "End Date*": "02/2016", "Job Duties*": "Waited tables"}
    mine = {"Start Date*": "03/2021", "End Date*": "Present", "Job Duties*": "Etch tools"}
    r, _, cards = walked(srv, page(tmp_path, jobs_html(("Intel", "Equipment Technician", mine), ("", "", theirs))))
    assert r.need == "questions" and [label for _, label in cards[0]] == ["Company Name*", "Job Title*"], (cards, r.log)


@pytest.mark.parametrize("one,two", [("Ann's Diner", "ANN'S DINER"), ("Wal-Mart", "Wal Mart"),
                                     ("\u6771\u65b9\u98ef\u5e97", "\u91d1\u9f8d\u98ef\u5e97")])
def test_two_employers_alike_but_for_case_marks_or_letters_keep_their_own_answers(srv, tmp_path, one, two):
    review(tmp_path)
    html = jobs_html((one, "Server", {WHY: ""}), (two, "Cook", {WHY: ""}))
    r, sent, cards = walked(srv, page(tmp_path, html), lambda n, q: ["Moved away", "Laid off"][n])
    assert (sent.get("q00"), sent.get("q10")) == ("Moved away", "Laid off"), (sent, cards, r.log)
    assert len(cards) == 1 and len({where for where, _ in cards[0]}) == 2, cards


def test_an_answer_for_a_blank_row_stays_out_of_the_next_blank_one(srv, tmp_path):
    review(tmp_path)
    given = {"Company Name*": "Ann's Diner", "Job Title*": "Server", WHY: "Moved away"}

    def answer(n, q):
        if "Work Experience" in q["section"]:
            return "Better pay"
        return given[q["label"]] if q["whose"] == "Another job (work experience)" else None
    r, _, cards = walked(srv, page(tmp_path, jobs_html(*[("", "", {WHY: ""})] * 4)), answer, rounds=1)
    assert [label for _, label in cards[0]].count("Company Name*") == 2, cards
    assert r.need == "questions", (r.page.url, r.log)
    held = "['c2', 't2', 'q20', 'c3', 't3', 'q30'].map((i) => document.getElementById(i).value)"
    assert run(r.page.evaluate(held)) == [
        "Ann's Diner", "Server", "Moved away", "", "", ""], r.log


@pytest.mark.parametrize("more", [
    "<fieldset><legend>From*</legend><select aria-label=Month><option>01</select><select aria-label=Year><option>2015"
    "</select></fieldset>",
    "<label>Employment type*<select><option>Full-time<option>Part-time</select></label>",
    "<label>Hours per week<input value=38></label>", "<label>Industry<input></label>",
    "<h5>More about this job</h5><h5>Dates</h5>"])
@pytest.mark.parametrize("two", [False, True])
def test_a_row_is_read_whatever_else_stands_in_it_and_its_answer_goes_nowhere_else(srv, tmp_path, more, two):
    review(tmp_path)
    jobs = [("Ann's Diner", "Server", {WHY: ""}), ("Bo Cafe", "Cook", {WHY: ""})][:1 + two]
    r, sent, cards = walked(srv, page(tmp_path, jobs_html(*jobs, more=more)),
                            lambda n, q: ["Moved away", "Laid off"][n])
    assert [where for where, _ in cards[0]] == [f"{c} (work experience)" for c, _, _ in jobs], cards
    assert [sent.get(f"q{i}0") for i in range(len(jobs))] == ["Moved away", "Laid off"][:len(jobs)], (sent, r.log)
    assert not remembered()


def halves(i, group: str) -> str:
    return f"<fieldset><legend>{group}*</legend>" + "".join(
        f'<input id="{group[0]}{part[0]}{i}" role=spinbutton aria-label="{part}" required>' for part in (
            "Month", "Year")) + "</fieldset>"


def test_a_rows_start_and_end_in_two_boxes_each_are_four_questions(srv, tmp_path):
    """"Month" and "Year" under "Start Date" and again under "End Date": the profile's job takes its own, and the
    person's answers for another each go in the box they were given for."""
    review(tmp_path)
    past = config.Profile.load().get("work_history")[1]
    html = jobs_html((past["company"], past["title"], {}), ("Ann's Diner", "Server", {}))
    rows = html.split('<button type="button">Delete')
    html = '<button type="button">Delete'.join(
        [part + (halves(i, "Start Date") + halves(i, "End Date") if i < 2 else "") for i, part in enumerate(rows)])
    r, sent, cards = walked(srv, page(tmp_path, html), lambda n, q: ["01", "2015", "02", "2016"][n])
    assert len(cards) == 1 and len(cards[0]) == 4, (cards, r.log)
    assert [sent.get(k) for k in ("SM1", "SY1", "EM1", "EY1")] == ["01", "2015", "02", "2016"], (sent, r.log)
    assert [(sent.get(k + "M0"), sent.get(k + "Y0")) for k in "SE"] == [
        autofill.parse_month_year(past[k]) for k in ("start", "end")], (past, sent)


def test_a_rows_month_and_year_under_no_heading_each_keep_their_own_answer(srv, tmp_path):
    """Two pairs with nothing to say which is the start: the card says which box is which, and no answer goes in two."""
    review(tmp_path)
    bare = "".join(f'<input id="{part[0]}{i}" role=spinbutton aria-label="{part}" required>'
                   for i in (0, 1) for part in ("Month", "Year"))
    given = ["01", "2015", "02", "2016"]
    r, sent, cards = walked(srv, page(tmp_path, jobs_html(("Ann's Diner", "Server", {}), more=bare)),
                            lambda n, q: given[n])
    assert [sent.get(k) for k in ("M0", "Y0", "M1", "Y1")] == given, (sent, cards, r.log)
    assert [label for _, label in cards[0]] == ["Month", "Year", "Month (second in this row)",
                                                "Year (second in this row)"]


def test_a_past_jobs_question_is_kept_for_no_other_application_where_no_row_can_be_read(srv, tmp_path):
    """No employer beside it that the reader can tell: it's still about one past job."""
    review(tmp_path)
    r, _, _ = walked(srv, page(tmp_path, "<h1>About your last job</h1><form>" + box("w", WHY, "", "required") + SAID
                               + "</form>"), lambda n, q: "Moved away")
    assert r.status == "ready" and not remembered(), (r.log, remembered())
    assert not autofill.kept_for_one_application("Why did you leave school?")


def test_a_rows_answer_stays_with_it_when_the_profile_changes_while_the_card_waits(srv, tmp_path):
    """The person adds a job at the top of their profile: the answers go by the rows, never by the entries' places."""
    review(tmp_path)

    async def edited(r):
        path = config.home() / "profile.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["work_history"].insert(0, {"title": "Technician", "company": "Example Corp", "start": "2025-01"})
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
    past = [e for e in config.Profile.load().get("work_history")][:2]
    html = jobs_html(*[(e["company"], e["title"], {WHY: ""}) for e in past])
    r, sent, _ = walked(srv, page(tmp_path, html), lambda n, q: ["Moved away", "Laid off"][n], edited, rounds=1)
    assert (sent.get("q00"), sent.get("q10")) == ("Moved away", "Laid off"), (sent, r.log)


@pytest.mark.parametrize("meanwhile,left", [
    ("document.querySelector('.row').remove()", {"q10": "Laid off"}),
    ("const l = document.querySelectorAll('.row'); l[1].after(l[0])", {"q00": "Moved away", "q10": "Laid off"}),
    # (the site draws its rows afresh, the second one first)
    ("const at = document.getElementById('rows'), all = [...at.children]; for (const e of at.querySelectorAll('input'))"
     " e.setAttribute('value', e.value); at.innerHTML = all.reverse().map((e) => e.outerHTML).join('')",
     {"q00": "Moved away", "q10": "Laid off"})])
def test_two_jobs_at_one_employer_never_swap_their_answers(srv, tmp_path, meanwhile, left):
    review(tmp_path)

    async def moved(r):
        await r.page.evaluate(meanwhile)
    html = jobs_html(("Ann's Diner", "Server", {WHY: ""}), ("Ann's Diner", "Cook", {WHY: ""}))
    r, sent, cards = walked(srv, page(tmp_path, html), lambda n, q: ["Moved away", "Laid off"][n], moved, rounds=1)
    assert {k: v for k, v in sent.items() if k.startswith("q")} == left, (sent, cards, r.log)


def test_a_past_employer_stays_out_of_a_report_with_either_apostrophe_and_after_a_restart(srv, tmp_path):
    """The page writes the employer another way than its box does, and its row's address and dates in an error."""
    at = {"Street Address*": "9 Diner Rd", "Start Date*": "01/2015", "End Date*": "02/2016", WHY: ""}
    html = ("<div role=alert>Error: Ann\u2019s Diner needs a reason. 9 Diner Rd is not an address. 01/2015 is before "
            "02/2016</div>" + jobs_html(("Ann's Diner", "Server", at)).replace("Reason for leaving",
                                                                              "Reason for leaving Ann's Diner"))
    job = srv.add_job(url=page(tmp_path, html), title="Equipment Technician", company="Example Stores")["job"]
    ap, folder = Desk(srv).applier, Path(srv.tracker().get(job["id"])["folder"])

    async def go():
        ap.start()
        try:
            r = ap.enqueue(job["id"])
            await until_stopped(r, lambda: any(folder.rglob("stop.json")))
            return r
        finally:
            await ap.stop()
    r = run(go())
    assert r.need == "questions", r.log
    hide = ap._report_hidden(r)
    said = {"report": report.build(job, r, hide=hide), "note": report.note(job, r, hide=hide),
            "restarted": report.build(job, None), "anonymous": report.build(job, None, anonymous=True),
            "stop": [p.read_text(encoding="utf-8") for p in folder.rglob("stop.json")]}
    for name, text in said.items():
        text = str({k: v for k, v in text.items() if k in ("preview", "issue_url")} if isinstance(text, dict) else text)
        assert not [w for w in ("Diner", "9%20Diner", "01/2015", "02/2016") if w in text], (name, text)


def test_a_past_jobs_box_the_person_changed_is_no_answer_to_remember(srv, tmp_path):
    import test_corrections

    async def change(tab):
        await test_corrections.type_in(tab, "#q00", "4")
    _, r = test_corrections.fix(srv, '<i data-ph-id="ph-page-element-1002"></i>' + jobs_html(
        ("Ann's Diner", "Server", {"How many years of experience operating forklifts?*": "", WHY: ""})).replace(
            "<form>", "").replace("</form>", ""), change, tmp=tmp_path)
    assert not r.remember_offers, r.remember_offers


@pytest.mark.parametrize("theirs", [False, True])
def test_a_job_still_held_loses_the_end_date_the_site_read(srv, tmp_path, theirs):
    """The site read an end date for a job the profile says is held, "I currently work here" beside it. One the person
    then puts there themselves stays."""
    review(tmp_path)
    here = "<label><input type=checkbox id=cur> I currently work here</label>"
    html = jobs_html(("Intel", "Equipment Technician", {"Start Date*": "03/2021"}),
                     more=box("e", "End Date", "11/2025") + here)
    if theirs:
        html = html.replace(SAID, box("m", "Favourite tool*", "", "required") + SAID)

    async def typed(r):
        await r.page.fill("#e", "11/2025")
    r, sent, _ = walked(srv, page(tmp_path, html), lambda n, q: "Wrench", typed if theirs else None)
    assert (r.status, sent.get("e", "")) == ("ready", "11/2025" if theirs else ""), (sent, r.log)


@pytest.mark.parametrize("back", [False, True])
def test_an_end_date_the_site_puts_back_on_a_job_still_held_is_never_sent_by_the_desk(srv, tmp_path, back):
    """The reader takes a held job's end date as empty, for the desk to take out. One the site puts back is still seen
    by the look before sending, which leaves the application to the person, as it does a UKG card's."""
    review(tmp_path)
    here = "<label><input type=checkbox id=cur> I currently work here</label>"
    html = jobs_html(("Intel", "Equipment Technician", {"Start Date*": "03/2021"}),
                     more=box("e", "End Date", "11/2025") + here)
    if back:
        html += ("<script>const end = document.getElementById('e');"
                 " setInterval(() => { end.value = end.value || '11/2025'; }, 100)</script>")
    ap = Desk(srv).applier
    ap.auto_submit = True

    async def go():
        ap.start()
        try:
            job = srv.add_job(url=page(tmp_path, html), title="Equipment Technician", company="Example Stores")["job"]
            r = ap.enqueue(job["id"], submit=True)
            await until_stopped(r)
            return r
        finally:
            await ap.stop()
    r = run(go())
    assert r.status == "ready" and any("End Date" in line for line in r.look_at) == back, (r.look_at, r.log)


@pytest.mark.parametrize("head", ["Job 123456", "Application for position 45678", "Job Specific Questions 1"])
def test_a_heading_with_the_jobs_number_is_no_past_job(head):
    q = {"label": "What shift do you prefer?*", "kind": "text", "section": head, "phenom": True}
    assert not autofill.one_entrys(q), head
    assert autofill.one_entrys({**q, "section": "Work Experience 2"}) and autofill.one_entrys({**q, "section": "Job 2"})


def test_a_row_known_by_its_title_keeps_its_answer_once_its_employer_is_in(srv, tmp_path):
    """The site empties the reason once as the employer goes in: the answer goes back in, and isn't asked again."""
    review(tmp_path)
    html = jobs_html(("", "Server", {WHY: ""})) + (
        "<script>let once = 0; document.getElementById('c0').addEventListener('change', () => setTimeout(() => {"
        " if (!once++) document.getElementById('q00').value = ''; }, 50))</script>")
    r, sent, cards = walked(srv, page(tmp_path, html),
                            lambda n, q: {"Company Name*": "Ann's Diner", WHY: "Moved away"}[q["label"]])
    assert (len(cards), sent.get("q00")) == (1, "Moved away"), (cards, sent, r.log)


# ---- a form that starts over gets its rows again

FORM = "<h1>My Experience</h1><form>" + box("fn", "First Name*", "", "required") + ADD.format(
    head="Work Experience", row="<h4>Work Experience ${n}</h4>" + LABELLED, button="Add", delay=0) + box(
        "why", "Favourite tool*", "", "required") + SAID + "</form>"


def names_sent(sent) -> list[str]:
    return [v for k, v in sent.items() if k.startswith("n")]


@pytest.mark.parametrize("how", ["reload", "signed out", "nothing"])
def test_a_form_loaded_again_gets_its_jobs_again(srv, tmp_path, site, how):
    """The person's reload, or a sign-out back to the posting, empties the page of the rows the desk added: they went
    missing, and the job was called ready. With nothing changed, none is added twice."""
    review(tmp_path)
    page(tmp_path, "<h1>Equipment Technician</h1><p>Job 5551234</p><a href='a.html'>Apply Now</a>", "job.html")
    page(tmp_path, FORM, "a.html")

    async def meanwhile(r):
        if how == "reload":
            await r.page.reload()
        elif how == "signed out":
            await r.page.goto(site + "job.html")
    r, sent, _ = walked(srv, site + ("job.html" if how == "signed out" else "a.html"), lambda n, q: "Wrench", meanwhile)
    past = [e[k] for e in config.Profile.load().get("work_history") for k in ("title", "company")]
    assert r.status == "ready" and names_sent(sent) == past, (sent, r.log)


def test_rows_the_person_took_out_are_not_added_again(srv, tmp_path):
    review(tmp_path)

    async def out(r):
        await r.page.evaluate("document.querySelector('#w > div').remove()")
    r, sent, _ = walked(srv, page(tmp_path, FORM), lambda n, q: "Wrench", out)
    assert r.status == "ready" and len(names_sent(sent)) == 2, (sent, r.log)


def test_a_later_step_with_rows_of_its_own_gets_them(srv, tmp_path):
    """The first step asks the highest school once, which filled the count of schools for the whole application."""
    review(tmp_path)
    page(tmp_path, "<h1>My Experience</h1><form>" + box("ci", "City*", "", "required") + ADD.format(
        head="Education", button="Add Education", delay=0, row="<h4>Education ${n}</h4><label>School<input></label>"
        "<label>Degree<input></label>") + SAID + "</form>", "p2.html")
    r, sent, _ = walked(srv, page(tmp_path, "<h1>Work Experience</h1><form>" + box("fn", "First Name*", "", "required")
                                  + "<h3>Highest education</h3>" + box("s", "School*", "", "required") + box(
                                      "d", "Degree*", "", "required") + SAID.replace("review.html", "p2.html")
                                  + "</form>"))
    assert r.status == "ready" and config.Profile.load().get("education_history")[0]["school"] in names_sent(sent), (
        sent, r.log)


def test_rows_saved_and_shown_as_text_on_a_later_page_are_not_added_again(srv, tmp_path):
    review(tmp_path)
    shown_ = "".join(f"<p>{e['title']} at {e['company']}</p>" for e in config.Profile.load().get("work_history"))
    page(tmp_path, "<h1>My Experience, saved</h1>" + shown_ + FORM, "p2.html")
    r, sent, _ = walked(srv, page(tmp_path, FORM.replace("review.html", "p2.html")), lambda n, q: "Wrench")
    assert r.status == "ready" and not names_sent(sent), (sent, r.log)


@pytest.mark.parametrize("head,button", [
    ("<h3>Employment and Military History</h3>", "Add"), ("<h3>Experience & Skills</h3>", "Add"),
    ("<h3>Employment / Volunteer Experience</h3>", "Add"), ("<h3>Employment and references</h3>", "Add"),
    ("<h3>Employment and references</h3>", "Add Employment"),
    ("<h3>Experience, Licenses and Certifications</h3>", "Add another"),
    ("<h3>Employment (last 10 years) including unemployment</h3>", "Add"),
    ("<h3>Work Experience</h3><h5>Include any volunteer or military work</h5>", "Add"),
    ("<h3>Experience</h3><h5>Tell us about your skills on the job</h5>", "Add Another")])
def test_a_section_that_names_the_jobs_and_more_keeps_its_add(srv, tmp_path, head, button):
    shown(srv, tmp_path, ADD.format(head="X", row=LABELLED, button=button, delay=0).replace("<h3>X</h3>", head))
    out = run(srv.add_entries("work", count=2))
    assert (out["clicks"], js(srv, "document.querySelectorAll('#w > div').length")) == (2, 2), out


@pytest.mark.parametrize("head", [
    "Gaps in Employment", "Employment gaps and experience", "Volunteer Experience", "Volunteer and Military Experience",
    "Employment References", "Experience</h3><h3>Volunteer Experience", "Work Experience</h3><h4>List your references",
    "Work Experience</h3><h4>Please explain any gaps in employment"])
def test_a_section_about_something_else_is_left_alone(srv, tmp_path, head):
    shown(srv, tmp_path, ADD.format(head=head, row=LABELLED, button="Add", delay=0))
    assert run(srv.add_entries("work", count=2))["clicks"] == 0


def test_an_add_left_alone_is_said_on_the_card(srv, tmp_path):
    review(tmp_path)
    r, _ = drive(srv, tmp_path, "<h1>Work Experience</h1><form>" + box("fn", "First Name*") + ADD.format(
        head="Volunteer Experience", row=LABELLED, button="Add", delay=0) + NEXT + "</form>")
    assert [x for x in r.log if "left the Add button under \u201cVolunteer Experience\u201d alone" in x], r.log


# ---- a right date is left in, however its calendar writes it

DAYS = """<form><label for="s">Interview Date*</label><input id="s" role="combobox" aria-haspopup="dialog" {ro}
placeholder="Select date" required></form>
<div id="pp" role="dialog" aria-modal="true" aria-label="calendar" style="display:none">
<button type=button aria-label="Previous month" onclick="mv(-1)">&lt;</button>
<button type=button aria-label="Next month" onclick="mv(1)">&gt;</button><table role=grid><tbody id=b></tbody></table>
</div><script>let y = 2026, m = 11; const s = document.getElementById('s'), pp = document.getElementById('pp');
window.picks = 0;
function draw() {{ const n = new Date(y, m + 1, 0).getDate(); let h = '<tr>'; for (let d = 1; d <= n; d++) h +=
  '<td role=gridcell aria-label="' + new Date(y, m, d).toLocaleDateString('en-US', {{ weekday: 'long', month: 'long',
  day: 'numeric', year: 'numeric' }}) + '" onclick="pick(' + d + ')">' + d + '</td>' + (d % 7 ? '' : '</tr><tr>');
  document.getElementById('b').innerHTML = h + '</tr>'; }}
function mv(d) {{ m += d; if (m > 11) {{ m = 0; y++; }} if (m < 0) {{ m = 11; y--; }} setTimeout(draw, {lag}); }}
function pick(d) {{ picks++; const v = new Date(y, m, d + {off}); s.value = {show}; pp.style.display = 'none'; }}
s.onclick = () => {{ pp.style.display = 'block'; }}; draw();
document.addEventListener('keydown', (e) => {{ if (e.key === 'Escape') pp.style.display = 'none'; }});</script>"""
NO_YEAR = "v.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })"


def picked(srv, tmp_path, html, value):
    shown(srv, tmp_path, html)
    field = run(srv.inspect_form())["fields"][0]
    out = run(srv.fill_form([{"id": field["id"], "value": value}]))["results"][0]
    return field, out, js(srv, "document.getElementById('s').value")


@pytest.mark.parametrize("ro", ["", "readonly"])
@pytest.mark.parametrize("show,want", [
    ("('0' + v.getDate()).slice(-2) + '-Jan-' + v.getFullYear()", "04-Jan-2027"),
    ("v.toDateString()", "Mon Jan 04 2027"),
    (NO_YEAR, "Jan 4")])
def test_a_right_day_stays_in_however_the_box_writes_it(srv, tmp_path, ro, show, want):
    field, out, on_page = picked(srv, tmp_path, DAYS.format(ro=ro, lag=0, off=0, show=show), "01/04/2027")
    assert out["ok"] and on_page == want, (out, on_page)
    again = run(srv.fill_form([{"id": field["id"], "value": "01/04/2027"}]))["results"][0]
    assert again["result"] == "already set" and js(srv, "picks") == 1, again  # (never the same answer picked again)


def test_a_wrong_day_with_no_year_is_taken_out(srv, tmp_path):
    _, out, on_page = picked(srv, tmp_path, DAYS.format(ro="", lag=0, off=1, show=NO_YEAR), "01/04/2027")
    assert not out["ok"] and on_page == "", (out, on_page)


@pytest.mark.parametrize("writes,want", [
    ("String(i + 1).padStart(2, '0') + '/' + String(year).slice(2)", "05/22"), ("'May-' + year", "May-2022"),
    ("String(i + 1).padStart(2, '0') + ' ' + year", "05 2022")])
def test_a_right_month_stays_in_however_the_box_writes_it(srv, tmp_path, writes, want):
    html = MONTHS.format(lag=0, off=0).replace("String(i + 1).padStart(2, '0') + '/' + (year + 0)", writes)
    assert writes in html
    _, out, on_page = picked(srv, tmp_path, html, "05/2022")
    assert out["ok"] and on_page == want, (out, on_page)


def test_a_date_the_box_doesnt_say_in_full_is_told_to_the_person(srv, tmp_path):
    review(tmp_path)
    form = DAYS.format(ro="", lag=0, off=0, show=NO_YEAR).replace("</form>", SAID + "</form>")
    r, sent, cards = walked(srv, page(tmp_path, "<h1>Availability</h1>" + form), lambda n, q: "01/04/2027")
    assert (r.status, sent.get("s"), len(cards)) == ("ready", "Jan 4", 1), (sent, r.log)
    assert [x for x in r.log if "\u201cInterview Date\u201d" in x and "Check it before you submit" in x], r.log


@pytest.mark.parametrize("shown_as,parts,says", [
    ("Jan 3", (2027, 1, 4), False), ("4 Feb", (2027, 1, 4), False), ("04/01/2027", (2027, 1, 4), False),
    ("", (2027, 1, 4), False), ("Today", (2027, 1, 4), None), ("06/22", (2022, 5, None), False),
    ("05/21", (2022, 5, None), False), ("May-2021", (2022, 5, None), False), ("May '22", (2022, 5, None), True)])
def test_a_box_shows_another_date_only_where_it_reads_as_one(shown_as, parts, says):
    assert browser_dates.date_shown(shown_as, parts) is says


def test_a_calendar_slow_to_draw_is_waited_for(srv, tmp_path):
    _, out, on_page = picked(srv, tmp_path, DAYS.format(ro="", lag=1500, off=0, show="v.toLocaleDateString('en-US')"),
                             "01/04/2027")
    assert out["ok"] and on_page == "1/4/2027", (out, on_page)


# ---- whose application a link opens

@pytest.mark.parametrize("link", [
    "job/line-cook/9990001/apply.html", "apply/9990001.html", "job/line-cook-9990001/apply",
    "jobs/9990001-line-cook/apply",
    "job/Tempe-AZ-85281/Line-Cook_R9990001/apply", "requisitions/9990001/apply", "position/9990001/apply",
    "apply?requisition=9990001", "apply?jobNumber=9990001", "apply?postingId=9990001", "apply?jobPostingId=9990001",
    "apply?vacancyId=9990001"])
def test_another_jobs_id_is_seen_wherever_a_link_holds_it(link):
    own = {"url": "https://x.example/job/Tempe-AZ-85281/Equipment-Technician_R5551234"}
    assert pipeline._names_another_job("https://x.example/" + link, own) is True
    assert pipeline._names_another_job("https://x.example/" + link.replace("9990001", "5551234"), own) is False


@pytest.mark.parametrize("words,opens", [
    ("<h1>Thank you for applying!</h1><p>Your application has been submitted.</p>", False),
    ("<h1>Your applications</h1><h3>Line Cook, Store 12</h3>", False),
    ("<h1>Your applications</h1><h3>Registered Nurse, ICU</h3>", False),
    ("<h1>Your applications</h1><p>Line Cook, Store 12</p>", False),
    ("<h1>Your applications</h1><h3>Equipment Technician, Tempe</h3>", True),
    ("<h1>Thank you</h1><p>The next step is to complete the application.</p>", True)])
def test_a_link_that_names_no_job_is_pressed_only_where_the_page_says_nothing_else(srv, tmp_path, site, words, opens):
    """After this job's own short form: not on a page that says the application went in, nor under another job's."""
    review(tmp_path)
    page(tmp_path, words + "<a href='apply.html'>Fill Out Application</a>", "home.html")
    page(tmp_path, "<h1>Step two</h1><form>" + box("ln", "Last Name*", "", "required") + SAID + "</form>", "apply.html")
    page(tmp_path, "<h1>Equipment Technician</h1><form>" + box("fn", "First Name*", "", "required")
         + SAID.replace("review.html", "home.html") + "</form>", "job.html")
    r, sent, _ = walked(srv, site + "job.html")
    assert (r.status == "ready", "ln" in sent) == (opens, opens), (sent, r.log)


@pytest.mark.parametrize("head,opens", [("<h1>Line Cook</h1>", False), ("<h1>Step two</h1>", True),
                                        ("<h1>Step two</h1><p>You are applying for: Registered Nurse</p>", False),
                                        ("<h1>Step two</h1><p>You are applying for: Equipment Technician</p>", True)])
def test_an_application_the_link_opens_is_left_where_it_names_another_job(srv, tmp_path, site, head, opens):
    review(tmp_path)
    page(tmp_path, "<h1>Thank you</h1><p>The next step is to complete the application.</p>"
         "<a href='apply.html'>Fill Out Application</a>", "home.html")
    page(tmp_path, head + "<form>" + box("ln", "Last Name*", "", "required") + SAID + "</form>", "apply.html")
    page(tmp_path, "<h1>Equipment Technician</h1><form>" + box("fn", "First Name*", "", "required")
         + SAID.replace("review.html", "home.html") + "</form>", "job.html")
    r, sent, _ = walked(srv, site + "job.html")
    assert (r.status == "ready", "ln" in sent) == (opens, opens), (sent, r.log)
    if not opens:
        assert "says it's for" in r.reason, r.reason
        assert run(r.page.evaluate("document.getElementById('ln').value")) == "", r.log


@pytest.mark.parametrize("link", ["paper.html", "paper.html?jobId=9990001"])
def test_the_postings_own_apply_is_taken_before_a_fill_out_link_above_it(srv, tmp_path, site, link):
    review(tmp_path)
    page(tmp_path, "<h1>Paper application</h1><form>" + box("x", "Middle Name*", "", "required") + SAID + "</form>",
         "paper.html")
    page(tmp_path, "<h1>Apply</h1><form>" + box("fn", "First Name*", "", "required") + SAID + "</form>", "apply.html")
    page(tmp_path, f"<aside><a href='{link}'>Fill Out Application</a></aside><h1>Equipment Technician</h1><p>Job "
         "5551234</p><a href='apply.html'>Apply Now</a>", "job.html")
    r, sent, _ = walked(srv, site + "job.html?jobId=5551234")
    assert r.status == "ready" and "fn" in sent, (sent, r.log)


# ---- the same forms without Phenom's marks: any other site's, read and filled as they always were

PHENOMS_OWN = {"phenom", "row", "other_row", "calendar", "heading", "named_by", "way_link"}


@pytest.mark.parametrize("name", ["rows-dates", "rows-fewer-jobs", "rows-five-below", "rows-michaels",
                                  "rows-venetian", "ticks", "thank-you", "date-calendar"])
def test_an_unmarked_form_is_read_without_phenoms_rules(srv, tmp_path, name):
    """The package's reading runs on Phenom's pages alone: each of its own fixtures, its marks taken out, gives no row,
    no renamed tick, no calendar's box and no "Fill Out Application"."""
    html = (FIXTURES / "site" / f"phenom-{name}.html").read_text(encoding="utf-8")
    bare = re.sub(r' data-ph-id="[^"]*"', "", html)
    read = []
    for n, text in enumerate((html, bare)):
        (tmp_path / f"{n}.html").write_text(text, encoding="utf-8")
        run(srv.browser.goto((tmp_path / f"{n}.html").as_uri()))
        read.append(run(srv.inspect_form(include_dropdown_options=False)))
    marked, other = read
    said, bare_said = ({k for part in ("fields", "actions") for x in r[part] for k in x} for r in (marked, other))
    assert not bare_said & PHENOMS_OWN and "phenom" not in other, bare_said & PHENOMS_OWN
    assert marked["phenom"] and said & PHENOMS_OWN - {"phenom"}, said


def test_a_form_of_another_system_framed_in_a_phenom_page_is_not_phenoms(srv, tmp_path):
    form = jobs_html(("Intel", "Equipment Technician", {"Start Date*": ""}), ("Ann's Diner", "Server", {}))
    page(tmp_path, form, "form.html", phenoms=False)
    run(srv.browser.goto(page(tmp_path, "<h1>Apply</h1><iframe src='form.html' width=800 height=600></iframe>")))
    read = run(srv.inspect_form(include_dropdown_options=False))
    assert read["fields"] and not any(PHENOMS_OWN & set(f) for f in read["fields"]), read["fields"]
    assert read["phenom"]


def test_an_unmarked_forms_blocks_and_answers_follow_the_old_rules():
    """A row's boxes, a numbered block's question and what the card carries of a box, on a page without the marks."""
    fields = [{k: v for k, v in f.items() if k != "phenom"} for f in rows(
        "work", [("Job Title", "Server"), ("Company", "Ann's Diner"), ("Start Date", "")])]
    assert autofill.in_rows(fields, ROWS_PROFILE) == fields
    numbered = {"id": "a", "kind": "text", "label": "Reason for leaving", "section": "Work Experience 2"}
    assert autofill.one_entrys({**numbered, "phenom": True}) and not autofill.one_entrys(numbered)
    assert autofill.kept_for_one_application("Reason for leaving", "text", {"phenom": True})
    assert not autofill.kept_for_one_application("Reason for leaving", "text", numbered)
    carried = autofill.asked_with({**numbered, "date": True, "input_type": "text"}, ("id", "label"))
    assert set(carried) == {"id", "label"}


def test_an_unmarked_forms_add_is_pressed_until_its_blocks_are_there(srv, tmp_path):
    """Elsewhere a press is counted as it always was, and what it drew is never judged nor taken out."""
    run(srv.browser.goto(page(tmp_path, ADD.format(head="Work Experience", button="Add Work Experience",
                                                       row=LABELLED, delay=0), phenoms=False)))
    out = run(srv.add_entries("work"))
    assert out["clicks"] == 1 and not {"added", "wrong", "drew_none", "left_alone"} & set(out), out


def test_a_phenom_box_keeps_its_mark_where_a_rule_asks_again():
    """A decline box is answered by the question it declines, asked again under the same heading: read there without
    Phenom's mark, "Job Specific Questions 1" was the person's first job. And a job's title beside its employer keeps
    the names Phenom's forms give them."""
    prof = Profile({"eeo": {"gender": "Decline to self-identify"},
                    "work_history": [{"title": "Line Cook", "company": "Example Grill", "start": "2022-05"}]})
    decline = {"id": "g", "kind": "checkbox", "label": "I decline to say Gender", "required": True, "value": False,
               "section": "Job Specific Questions 1", "phenom": True}
    assert [t["value"] for t in autofill.plan_autofill([decline], prof, {})["to_fill"]] == [True]
    job = [{"id": "c", "kind": "text", "label": "Name of Employer", "value": "Example Grill"},
           {"id": "t", "kind": "text", "label": "Position Held", "value": "", "required": True}]
    for phenom, title in ((True, ["Line Cook"]), (False, [])):
        fields = [{**f, "section": "Work Experience 9" if f["id"] == "t" else "Previous jobs",
                   **({"phenom": True} if phenom else {})} for f in job]
        got = autofill.plan_autofill(fields, prof, {})["to_fill"]
        assert [t["value"] for t in got if t["id"] == "t"] == title, (phenom, got)


@pytest.mark.parametrize("shown", ["05 2022", "Sun May 01 2022"])
def test_a_phenom_boxs_date_is_read_in_the_forms_its_calendar_writes(shown):
    """Its date boxes write a month as "05 2022", or a day with its weekday: each read as the profile's own date. No
    other site's is read otherwise than before."""
    prof = Profile({"work_history": [{"title": "Line Cook", "company": "Example Grill", "start": "2022-05"}]})
    box = {"id": "s", "kind": "text", "label": "Start Date", "section": "Work Experience 1", "value": shown}
    assert autofill.entry_date({**box, "phenom": True}, prof) == (True, "05/2022")
    assert autofill.entry_date(box, prof) == (None, "05/2022")

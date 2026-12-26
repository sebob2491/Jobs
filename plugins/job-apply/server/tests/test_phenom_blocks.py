"""Phenom-shaped blocks and ticks whose own words are easy to miss (the last review of the Phenom package): which entry
a numbered or a lone block is, whose rows are no job of the person's, a row whose boxes come to hold another job, and
what a group of ticks agrees to. Made-up pages, employers and values only."""

import pytest
import yaml
from conftest import FIXTURES, PROFILE, browser_available, run
from test_phenom_rows import NEXT, SAID, WHY, box, by_words, jobs_html, page, remembered, review, shown, through, walked

from job_apply import autofill, config, pipeline, review_check
from job_apply.autofill import Profile

drawn = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
JOBS = Profile(PROFILE)
SCHOOLS = Profile({**PROFILE, "education_history": [
    {"school": "Arizona State University", "degree": "BS Electrical Engineering", "start": 2016, "end": 2020},
    {"school": "Mesa High School", "degree": "High School Diploma", "start": 2012, "end": 2016}]})


def block(section, *asked) -> list[dict]:
    """A block's boxes under this heading: (label, what it shows)."""
    return [{"id": f"{section}|{label}", "kind": "text", "label": label, "required": True, "value": value,
             "phenom": True, **({"section": section} if section else {})} for label, value in asked]


def given(fields, prof=JOBS) -> dict[str, str]:
    return {f["id"].split("|")[1]: str(f["value"]) for f in autofill.plan_autofill(fields, prof)["to_fill"]}


def asks(fields, prof=JOBS) -> list[tuple]:
    asked = autofill.plan_autofill(fields, prof)["needs_input"]
    return [(q.get("whose") or q.get("section"), q["label"]) for q in asked]


# ---- a numbered block


@pytest.mark.parametrize("head", ["Education 2 of 2", "School 2 of 2", "Education Section 2", "Education - Part 2",
                                  "Level of Education 2", "Institution of Higher Education 2"])
def test_a_second_schools_block_is_never_given_the_first_schools_degree(head):
    fields = block(head, ("School*", ""), ("Degree*", ""))
    assert given(fields, SCHOOLS) == {"School*": "Mesa High School", "Degree*": "High School Diploma"}


@pytest.mark.parametrize("head", ["Education, page 2", "Education - Step 2"])
def test_a_block_numbered_by_its_page_says_no_school_and_is_asked(head):
    fields = block(head, ("Degree*", ""), ("Graduation Date*", ""))
    assert not given(fields, SCHOOLS) and len(asks(fields, SCHOOLS)) == 2
    assert all(autofill.one_entrys(q) for q in autofill.plan_autofill(fields, SCHOOLS)["needs_input"])


@pytest.mark.parametrize("head", ["Place of Employment 1", "History of Employment 1", "Work Experience 1 of 3",
                                  "Employment History - Page 1"])
def test_a_jobs_block_is_never_given_the_persons_home_or_phone(head):
    fields = block(head, ("Employer*", ""), ("Address*", ""), ("Phone*", ""), ("State*", ""))
    assert not {"Address*", "Phone*", "State*"} & set(given(fields)), given(fields)


@pytest.mark.parametrize("head", ["Application Question 1", "Job Requisition 12", "Screening Questions 2"])
def test_a_heading_with_the_jobs_own_number_is_no_block(head):
    assert not any(autofill.one_entrys(q) for q in block(head, ("Address*", ""), ("Start Date*", "")))


@drawn
def test_a_start_date_given_for_a_numbered_job_is_no_ones_availability(srv, tmp_path):
    review(tmp_path)
    first = page(tmp_path, "<h1>My Information</h1><form><h4>Place of Employment 1</h4>"
                 + box("s", "Start Date*", "", "required") + NEXT + "</form>", "a.html")
    later = page(tmp_path, "<h1>Availability</h1><form>" + box("fn", "First Name*", "", "required")
                 + box("s", "Start Date*", "", "required") + NEXT + "</form>", "b.html")
    out = through(srv, [first, later], lambda q: by_words("03/2021")(q) if q.get("section") else None)
    assert out[0][0].status == "ready" and out[1][0].need == "questions", (out[0][0].log, out[1][0].log)
    assert not remembered()


# ---- a lone block


@pytest.mark.parametrize("section,label", [("Current Employment", "Employer*"), (None, "Company*"),
                                           ("Employment History - Page 1", "Employer*")])
def test_a_lone_employers_address_and_phone_are_asked(section, label):
    fields = block(section, (label, ""), ("Position*", ""), ("Address*", ""), ("City*", ""), ("Phone*", ""))
    assert not {"Address*", "City*", "Phone*"} & set(given(fields)), given(fields)
    assert {"Address*", "City*", "Phone*"} <= {label for _, label in asks(fields)}


def test_what_a_lone_block_shows_says_whose_dates_it_takes():
    def dates(company):
        return given(block("Current Employment", ("Employer*", company), ("Position*", ""), ("Start Date*", "")))
    assert dates("Intel")["Start Date*"].startswith("03") or "2021" in dates("Intel")["Start Date*"]
    assert "Start Date*" not in dates("Ann's Diner")


@pytest.mark.parametrize("employer,title", [("Name of Employer", "Job Title"), ("Employer/Company", "Job Title"),
                                            ("Company/Organization", "Title"), ("Most Recent Employer", "Job Title"),
                                            ("Company Name", "Position Held"), ("Company Name", "Job Title/Position"),
                                            ("Company Name", "Your Role")])
@drawn
def test_rows_are_known_by_the_usual_ways_to_ask_an_employer_and_a_title(srv, tmp_path, employer, title):
    review(tmp_path)
    asked = {"Start Date*": ""}
    html = jobs_html(("Intel", "Equipment Technician", asked), ("Ann's Diner", "Server", asked)).replace(
        "Company Name*", employer + "*").replace("Job Title*", title + "*")
    r, _, cards = walked(srv, page(tmp_path, html))
    assert cards == [[("Ann's Diner (work experience)", "Start Date*")]], (cards, r.log)
    assert run(r.page.evaluate("['q00', 'q10'].map((i) => document.getElementById(i).value)")) == ["03/2021", ""]


# ---- schools that are rows only by themselves


def fewer_jobs(tmp_path, jobs: int) -> str:
    (tmp_path / "f.html").write_text((FIXTURES / "site" / "phenom-rows-fewer-jobs.html").read_text(encoding="utf-8")
                                     .replace("const JOBS = 1;", f"const JOBS = {jobs};"), encoding="utf-8")
    return (tmp_path / "f.html").as_uri()


@pytest.mark.parametrize("jobs", [0, 1])
@drawn
def test_a_school_past_the_jobs_rows_never_takes_the_main_schools_degree(srv, tmp_path, jobs):
    """Michaels' schools share their boxes' ids with its jobs, so one past them has its own end's label, "To(Actual or
    Expected)": its row wasn't read, and the college with no degree was sent with the university's Bachelor's."""
    path = config.profile_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["work_history"] = data["work_history"][:jobs]
    data["education_history"] = [data["education_history"][0], {"school": "Mesa Community College", "degree": ""}]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    review(tmp_path)
    r, _, _ = walked(srv, fewer_jobs(tmp_path, jobs), submit=True)
    assert r.status == "needs_you" and "Mesa Community College" in r.reason, (r.status, r.log)
    degrees = run(r.page.evaluate("[...document.querySelectorAll('[name=degree]')].map((e) => e.value)"))
    assert degrees == ["Bachelor's (BS)", ""], degrees


def schools(more="", each=("School*", "Degree*"), n=2) -> str:
    """Schools a page draws alike, each with its own Delete, and what else is asked in each."""
    return "<h3>Education</h3>" + "".join('<div class="row">' + "".join(
        box(f"s{i}{k}", label) for k, label in enumerate((*each, more) if more else each))
        + "<button type=button>Delete</button></div>" for i in range(n)) + "<button type=button>Add Education</button>"


def read_rows(srv, tmp_path, body) -> dict[str, set]:
    """The labels of the page's rows' boxes (`row`), and of those asked as one school's of several (`other_row`)."""
    shown(srv, tmp_path, f"<form>{body}</form>")
    fields = run(srv.inspect_form())["fields"]
    return {mark: {(f["label"], f[mark]["n"]) for f in fields if f.get(mark)} for mark in ("row", "other_row")}


@pytest.mark.parametrize("more", ["Expected Graduation Date", "Expected Completion Date", "Full Name on Diploma",
                                  "School Email"])
@drawn
def test_a_school_with_one_odd_box_is_still_a_row(srv, tmp_path, more):
    assert {n for _, n in read_rows(srv, tmp_path, schools(more))["row"]} == {1, 2}


@pytest.mark.parametrize("more", ["Expected End Date", "Email", "Last Name While Employed", "Availability"])
@drawn
def test_a_job_with_one_odd_box_is_still_a_row(srv, tmp_path, more):
    html = jobs_html(("Intel", "Equipment Technician", {more: ""}), ("Ann's Diner", "Server", {more: ""}))
    assert {n for _, n in read_rows(srv, tmp_path, html)["row"]} == {1, 2}


@pytest.mark.parametrize("more", ["Full Name*", "Last Name*", "Gender*", "Expected Salary"])
@drawn
def test_a_block_that_asks_who_the_person_is_or_what_they_hope_for_is_no_row(srv, tmp_path, more):
    """(The last of these where only its Delete says it's a row: the page draws it once.)"""
    one = "Job Title*", "Company*", more
    html = "<h3>Work Experience</h3>" + "".join('<div class="row">' + "".join(
        box(f"{i}{k}", label) for k, label in enumerate(one)) + "<button type=button>Delete</button></div>"
        for i in range(1 if "Salary" in more else 2)) + "<button type=button>Add Job</button>"
    assert not read_rows(srv, tmp_path, html)["row"]


@pytest.mark.parametrize("body", [
    schools("Gender*"),  # (a box that keeps each from being read as a row)
    "<h3>Education</h3>" + "".join(box(f"{n}{k}", label) for n in "ab" for k, label in enumerate(
        ("School*", "Degree*", "Major")))])  # (nothing round each)
@drawn
def test_schools_that_cant_be_told_apart_are_asked_never_given_the_main_one(srv, tmp_path, body):
    found = read_rows(srv, tmp_path, box("ci", "City*") + body)
    assert not found["row"] and {("School*", 1), ("School*", 2), ("Degree*", 1), ("Degree*", 2)} <= found["other_row"]
    assert ("City*", 1) not in found["other_row"]
    plan = autofill.plan_autofill(run(srv.inspect_form())["fields"], SCHOOLS)
    assert {t["label"] for t in plan["to_fill"]} <= {"City*", "Gender*"}, plan["to_fill"]
    assert {q["whose"] for q in plan["needs_input"]} >= {"Education", "Education, B"}, plan["needs_input"]


def flat(*each, last="") -> str:
    """Two schools one after another with nothing round each, the first the profile's that has no degree."""
    return "<h3>Education</h3>" + "".join(
        box(f"{n}{k}", label, school if label.startswith("School") else "") for n, school in
        (("a", "Mesa High School"), ("b", "Arizona State University")) for k, label in enumerate(each)) + last


@pytest.mark.parametrize("each", [
    ("School*", "City", "State", "Degree*"), ("School*", "Location", "Degree*", "Did you graduate?", "Graduation Year"),
    ("School*", "City", "Months attended?", "Degree*", "GPA"), ("Degree*", "School*", "City")])
@drawn
def test_flat_schools_never_take_another_ones_degree(srv, tmp_path, each):
    found = read_rows(srv, tmp_path, flat(*each) + "<h3>Availability</h3>" + box("av", "Start Date*"))
    assert {("Degree*", 1), ("School*", 1)} <= found["other_row"], found
    assert not any(label == "Start Date*" for label, _ in found["other_row"])
    plan = autofill.plan_autofill(run(srv.inspect_form())["fields"], SCHOOLS)
    assert not {t["label"] for t in plan["to_fill"]} & {"Degree*", "GPA", "Graduation Year"}, plan["to_fill"]
    whose = {q["whose"] for q in plan["needs_input"] if q["label"] == "Degree*"}
    assert whose == {"Mesa High School (education)", "Arizona State University (education)"}, whose


@pytest.mark.parametrize("school,degree", [("Name of Institution*", "Degree Earned*"), ("School Attended*", "Degree*"),
                                           ("College/University*", "Degree Received*")])
@drawn
def test_schools_are_rows_by_the_other_ways_to_ask_for_one(srv, tmp_path, school, degree):
    assert {n for _, n in read_rows(srv, tmp_path, schools(each=(school, degree)))["row"]} == {1, 2}
    plan = autofill.plan_autofill(run(srv.inspect_form())["fields"], SCHOOLS)
    assert [t["value"] for t in plan["to_fill"]] == ["Arizona State University", "BS Electrical Engineering",
                                                     "Mesa High School", "High School Diploma"], plan


@drawn
def test_schools_the_page_numbers_are_told_by_their_number(srv, tmp_path):
    body = "".join(f"<h3>Education {n}</h3>" + box(f"s{n}", "School*") + box(f"d{n}", "Degree*") for n in (1, 2))
    shown(srv, tmp_path, f"<form>{body}</form>")
    plan = autofill.plan_autofill(run(srv.inspect_form())["fields"], SCHOOLS)
    assert [t["value"] for t in plan["to_fill"]] == ["Arizona State University", "BS Electrical Engineering",
                                                     "Mesa High School", "High School Diploma"], plan


# ---- which job a row is, by its dates


def rows(*said) -> list[dict]:
    return [{"id": f"{n}|{label}", "kind": "text", "label": label, "required": True, "value": value,
             "phenom": True, "row": {"kind": "work", "n": n, "id": f"r{n}"}}
            for n, one in enumerate(said, 1) for label, value in one]


def test_a_row_whose_dates_say_another_job_takes_nothing_of_the_profiles():
    one = [("Company Name*", ""), ("Job Title*", "Equipment Technician"), ("Start Date*", "01/2010"),
           ("End Date*", "02/2012")]
    assert not given(rows(one))
    sections = [f["section"] for f in autofill.in_rows(rows(one), JOBS)]
    assert set(sections) == {"Another job on the form (work experience)"}


def test_the_row_with_the_entrys_own_dates_is_matched_first():
    two = [("Company Name*", "Intel"), ("Job Title*", ""), ("Start Date*", "")]
    old, now = [*two[:2], ("Start Date*", "01/2010")], [*two[:2], ("Start Date*", "03/2021")]
    sections = [f["section"] for f in autofill.in_rows(rows(old, now), JOBS)][::3]
    assert sections == ["Another job on the form (work experience)", "Work Experience 1"]


@pytest.mark.parametrize("fields", [
    rows([("Company*", "Intel"), ("Job title*", ""), ("From*", "01/2010"), ("To*", "02/2012")]),
    [{k: v for k, v in f.items() if k != "row"} for f in rows(
        [("Company*", "Intel"), ("Job title*", ""), ("Start Date*", "01/2010"), ("End Date*", "02/2012")])]])
def test_an_earlier_stint_at_an_employer_never_takes_the_jobs_title_there(fields):
    assert not given(fields), given(fields)
    assert "Job title*" in [label for _, label in asks(fields)]


@pytest.mark.parametrize("months", [("January February March April May June July August September October November "
                                     "December").split(), [f"{n:02}" for n in range(1, 13)]])
def test_a_month_list_by_name_takes_the_entrys_month(months):
    fields = [{"id": "m|Month", "kind": "select", "label": "Start Month*", "required": True, "value": "",
               "options": months, "section": "Work Experience 1", "phenom": True}]
    assert given(fields) == {"Month": months[2]}


# ---- rows that are no job of the person's

REF = ("Company*", "Title*", "Phone*")


def others(head, labels=REF, n=2, tag="h3") -> str:
    drawn_rows = ["".join(box(f"x{i}{k}", label, "", "required") for k, label in enumerate(labels)) for i in range(n)]
    return f"<{tag}>{head}</{tag}><div>" + "".join(f'<div class="row">{row}</div>' for row in drawn_rows) + "</div>"


@pytest.mark.parametrize("head,labels,tag", [
    ("References", REF, "h3"), ("Professional References", ("Contact*", *REF), "b"),
    ("Volunteer Experience", REF, "h3"),
    ("Gaps in employment", ("Company*", "Title*", "Start Date*"), "h4"), ("Military Service", REF, "h3"),
    ("Emergency Contacts", ("Name*", "Employer*", "Position*", "Phone*"), "h3"),
    ("People who know your work", ("Reference Name*", *REF), "h3"),
    ("Licenses and Certifications", ("School*", "Degree*", "End Date*"), "h3")])
@drawn
def test_rows_under_words_about_others_take_no_job_school_or_phone_of_the_persons(srv, tmp_path, head, labels, tag):
    html = "<h1>My Information</h1><form>" + box("fn", "First Name*", "", "required") + others(head, labels, tag=tag) \
        + SAID + "</form>"
    r, _, cards = walked(srv, page(tmp_path, html))
    assert r.need == "questions" and len(cards[0]) == 2 * len(labels), (cards, r.log)
    assert run(r.page.evaluate("[...document.querySelectorAll('.row input')].every((e) => e.value === '')")), r.log
    assert "for this application only" in r.reason, r.reason


@drawn
def test_a_jobs_rows_are_still_filled_with_references_under_them(srv, tmp_path):
    html = jobs_html(("", "", {"Start Date*": ""}), ("", "", {"Start Date*": ""})).replace(
        SAID, "").replace("</form>", others("References") + SAID + "</form>")
    r, _, cards = walked(srv, page(tmp_path, html))
    assert run(r.page.evaluate("['c0', 't0', 'c1', 't1'].map((i) => document.getElementById(i).value)")) == [
        "Intel", "Equipment Technician", "Example Fab Services", "Maintenance Technician"], r.log
    assert {where for where, _ in cards[0]} == {"References", "References, B"}, cards


PERSON = ("Supervisor Name", "Job Title", "Company", "Email", "Phone")


@pytest.mark.parametrize("head,labels", [
    ("Supervisors", PERSON), ("Previous supervisors", PERSON[:3]), ("Colleagues", ("Manager Name", *PERSON[1:])),
    ("Business contacts", ("Recommender", *PERSON[1:])), ("Who can speak for you", ("Full Name", *PERSON[1:]))])
@drawn
def test_a_list_of_people_takes_no_job_name_or_email_of_the_persons(srv, tmp_path, head, labels):
    """Beside one job's row and its Add, the first supervisor was given the person's second job."""
    html = jobs_html(("", "", {"Start Date*": ""})).replace("</form>", others(head, labels).replace(
        "required", "") + "</form>").replace("Add another", "Add Experience")
    review(tmp_path)
    r, sent, _ = walked(srv, page(tmp_path, html))
    assert (sent.get("c0"), sent.get("t0")) == ("Intel", "Equipment Technician"), (sent, r.log)
    assert not {k: v for k, v in sent.items() if k.startswith("x")}, sent


@pytest.mark.parametrize("more", ["Supervisor Name", "Supervisor Phone", "Phone"])
@drawn
def test_a_job_that_asks_for_its_supervisor_is_still_the_persons(srv, tmp_path, more):
    asked = {"Start Date*": "", "Supervisor Name": "", more: ""}
    r, _, _ = walked(srv, page(tmp_path, jobs_html(("", "", asked), ("", "", asked)).replace(
        "<h3>Work Experience</h3>", "<h3>Store Manager and Work Experience</h3>")))
    assert run(r.page.evaluate("[c0.value, c1.value]")) == ["Intel", "Example Fab Services"], r.log


@drawn
def test_schools_under_no_heading_are_still_the_persons(srv, tmp_path):
    """Greenhouse's: School and Degree in one row say what it is. A Company and a Title say less, and are asked."""
    html = "<h1>My Information</h1><form>" + others("", ("School*", "Degree*"), n=1, tag="i") \
        + others("", REF, tag="i").replace("x", "y") + "<button type=button>Add another</button>" + SAID + "</form>"
    r, _, cards = walked(srv, page(tmp_path, html))
    assert run(r.page.evaluate("x00.value")) == "Arizona State University", r.log
    assert len(cards[0]) == 6 and not run(r.page.evaluate("y02.value")), cards


# ---- a row's boxes that come to hold another job

TAKEN_OUT = "c0.value = c1.value; t0.value = t1.value; q00.value = q10.value; c1.closest('.row').remove()"
SORTED = """for (const [a, b] of [[c0, c1], [t0, t1], [q00, q10]]) [a.value, b.value] = [b.value, a.value]"""


@pytest.mark.parametrize("does,want", [(TAKEN_OUT, {"q00": "Bo's"}), (SORTED, {"q00": "Bo's", "q10": "Ann's"})])
@drawn
def test_an_answer_goes_to_the_job_it_was_given_for_whatever_boxes_hold_it(srv, tmp_path, does, want):
    """A page that keeps its rows by their place moves the values up when one is taken out, and swaps them when
    sorted."""
    review(tmp_path)
    done = []

    async def between(r):
        if not done:
            done.append(await r.page.evaluate(does))
    html = jobs_html(("Ann's Diner", "Server", {WHY: ""}), ("Bo's Cafe", "Cook", {WHY: ""}))
    r, sent, cards = walked(srv, page(tmp_path, html), lambda n, q: q["whose"][:q["whose"].index("'s") + 2], between)
    assert {k: v for k, v in sent.items() if k in ("q00", "q10")} == want, (sent, cards, r.log)
    assert len(cards) == 1, cards


@pytest.mark.parametrize("now,same", [("Ann's Diner|Server|03/2021", True), ("Ann's Diner|Server|2021-03-01", True),
                                      ("Ann's Diner||", True), ("Ann's Diner|Server|05/2019", False), ("", False),
                                      ("Ann's Diner|Cook|03/2021", False), ("Bo's Cafe|Server|03/2021", False)])
def test_a_row_shows_the_same_job_however_it_writes_its_start(now, same):
    said = "|".join(["work", "Ann's Diner", "Server", "March 2021"]).replace("|", "\x00")
    assert autofill.still_says(said, f"work|{now}".replace("|", "\x00") if now else "") is same
    assert autofill.still_says("", said)


@drawn
def test_a_row_that_comes_to_show_a_new_job_is_asked_again(srv, tmp_path):
    review(tmp_path)
    done = []

    async def between(r):
        if not done:
            done.append(await r.page.evaluate("c0.value = 'Cy Bar'; t0.value = 'Host'"))
    r, sent, cards = walked(srv, page(tmp_path, jobs_html(("Ann's Diner", "Server", {WHY: ""}))),
                            lambda n, q: q["whose"].split(" (")[0], between)
    assert sent.get("q00") == "Cy Bar" and len(cards) == 2, (sent, cards, r.log)


@drawn
def test_rows_the_desk_added_keep_their_answers_when_the_page_is_loaded_again(srv, tmp_path):
    review(tmp_path)
    done = []

    async def between(r):
        if not done:
            done.append(await r.page.reload())
    html = jobs_html(*[("", "", {WHY: ""})] * 2)
    r, sent, cards = walked(srv, page(tmp_path, html), lambda n, q: q["section"], between)
    assert len(cards) == 1 and (sent.get("q00"), sent.get("q10")) == ("Work Experience 1", "Work Experience 2"), (
        cards, r.log)


# ---- ticks

HEAD = "You are applying for - *"
PRIVACY = "I have read and agree to the Privacy Notice and Terms of Use."
TRUE = "I certify that the information I give is true and complete."
ARBITRATION = "By ticking a box you agree that any dispute is settled by binding arbitration."
MARKETING = "By ticking a box below you agree to join our talent community and get job alerts."
LONG = "Our stores are open early and late, and on weekends and holidays. " * 6


def ticks(above, *options, legend=HEAD, on="") -> str:
    boxes = [f'<label><input type=checkbox name=q {on if not n else ""}> {t}</label>' for n, t in enumerate(options)]
    return f"<fieldset><legend>{legend}</legend><p>{above}</p>{''.join(boxes)}</fieldset>"


def applied(srv, tmp_path, *body, answer=None, name="p.html", company="Example Stores"):
    review(tmp_path)
    return walked(srv, page(tmp_path, "<h1>Application</h1><form>" + box("fn", "First Name*", "", "required")
                            + box("ln", "Last Name*", "", "required") + "".join(body) + SAID + "</form>", name),
                  answer, submit=True, company=company)


@pytest.mark.parametrize("above", [ARBITRATION, MARKETING, LONG + ARBITRATION])
@drawn
def test_ticks_under_words_the_desk_never_agrees_to_are_the_persons(srv, tmp_path, above):
    r, _, cards = applied(srv, tmp_path, ticks(above, PRIVACY, TRUE))
    assert r.need == "questions" and len(cards[0]) == 1, (cards, r.log)
    assert run(r.page.evaluate("[...document.querySelectorAll('[name=q]')].every((e) => !e.checked)"))


@pytest.mark.parametrize("above,options,legend", [
    (ARBITRATION, (PRIVACY, TRUE), HEAD), (MARKETING, ("Yes", "No"), HEAD), (LONG + MARKETING, ("Yes", "No"), HEAD),
    (MARKETING, ("Yes", "No"), "Agreements")])
@drawn
def test_ticks_the_site_made_under_such_words_are_never_sent_by_the_desk(srv, tmp_path, above, options, legend):
    r, _, cards = applied(srv, tmp_path, ticks(above, *options, legend=legend, on="checked"))
    assert r.need == "questions" or r.look_at, (r.status, r.log)


@drawn
def test_ticks_the_site_made_that_agree_to_nothing_are_no_reason_to_wait(srv, tmp_path):
    r, _, _ = applied(srv, tmp_path, ticks("Which shifts suit you?", "Days", "Nights", legend="Shifts", on="checked"))
    assert not any("agree" in said for said in r.look_at), r.look_at


@pytest.mark.parametrize("above", ["Do you agree to binding arbitration of any dispute?",
                                   "I have read and accept the terms of use."])
@drawn
def test_a_yes_to_the_words_above_ticks_is_given_nowhere_else(srv, tmp_path, above):
    form = ticks(above, "Yes", "No")
    r, _, _ = applied(srv, tmp_path, form, answer=lambda n, q: "Yes")
    assert not remembered(), remembered()
    r, _, cards = applied(srv, tmp_path, form, name="b.html", company="Desert Clinic")
    assert r.need == "questions" and len(cards) == 1, (r.status, r.log)


TEXTS = "We will email or text you about your application. Message and data rates may apply."
ASKS_TEXTS = "Would you like to receive text messages from us about future job openings?*"


@pytest.mark.parametrize("over", [
    f"<p>{TEXTS}</p>", "<p>Follow us, join our talent community, or read our newsletter.</p>",
    f'<label id=ql>{ASKS_TEXTS}</label><button type=button aria-haspopup=listbox aria-labelledby="ql">No</button>',
    f"<span id=ql>{ASKS_TEXTS}</span><div role=combobox tabindex=0 aria-labelledby=ql>No</div>",
    f"<div role=radiogroup aria-labelledby=ql><span id=ql>{ASKS_TEXTS}</span><div role=radio tabindex=0 "
    "aria-checked=false>Yes</div><div role=radio tabindex=0 aria-checked=true>No</div></div>"])
@pytest.mark.parametrize("phenoms", [True, False])
@drawn
def test_a_whole_question_is_no_answer_to_what_stands_over_it(srv, tmp_path, over, phenoms):
    config.save_answer("Can you work weekends?*", "Yes", "Desert Clinic")
    asked = "".join(f"<fieldset><legend>{q}</legend>" + "".join(
        f"<label><input type=checkbox name=q{n}> {t}</label>" for t in ("Yes", "No")) + "</fieldset>"
        for n, q in enumerate(("Can you work weekends?*", "Are you legally authorized to work in the United States?*")))
    run(srv.browser.goto(page(tmp_path, f"<form>{over}{asked}</form>", phenoms=phenoms)))
    fields = [f for f in run(srv.inspect_form())["fields"] if f["kind"] == "checkbox_group"]
    assert [t["value"] for t in autofill.plan_autofill(fields, config.Profile.load())["to_fill"]] == ["Yes", "Yes"]
    assert not any(review_check.agrees_to(f, "Yes") or review_check.yes_agrees(f) for f in fields), fields
    assert not any(ASKS_TEXTS[:-1] in str(f.get("above")) for f in fields), fields


@pytest.mark.parametrize("label", ["Would you like to receive them?", "Do you agree?", "Agreements", "Yes / No",
                                   "Are you willing to proceed?", "Do you accept the above?", "Weekend work"])
def test_a_question_about_something_said_is_read_with_the_words_over_it(label):
    for above in (MARKETING, ARBITRATION):
        f = {"id": "a", "kind": "checkbox_group", "label": label, "options": ["Yes", "No"], "above": above}
        assert review_check.agrees_to(f, "Yes") and review_check._agreed_to({**f, "value": ["Yes"]}), above


DISPUTES = "Any dispute between you and the company goes to final and binding arbitration, not to a court."
RELEASE = "I release the company from all liability for anything said in such a check."


@pytest.mark.parametrize("label", [
    "Are you willing to do so?", "Do you authorize the company to do so?", "Would you be willing to do so?",
    "Are you okay with being reached by phone?", "Would you be open to being added to the list?",
    "Do you give your approval?", "Do you grant Example Stores the right to do so?", "Do you elect to be included?",
    "Will you take part in the (Dispute Resolution) Program?", "Are you willing to resolve disputes as described?",
    "Would you be happy to be kept in the loop?", "Do you authorize Example Stores to reach out?",
    "Are you ready to go ahead?", "Would you be open to hearing from recruiters?",
    "Would you be open to hearing from recruiters about weekend jobs?"])
def test_only_a_question_of_the_work_is_read_without_the_words_over_it(label):
    for above in (MARKETING, ARBITRATION, DISPUTES, TEXTS):
        f = {"id": "a", "kind": "checkbox_group", "label": label, "options": ["Yes", "No"], "above": above}
        assert review_check.agrees_to(f, "Yes") and review_check._agreed_to({**f, "value": ["Yes"]}), above


@pytest.mark.parametrize("label", [
    "Are you willing to submit to a drug test?", "Are you willing to submit to a background check?",
    "Are you willing to work on call?", "Are you able to read and write English?",
    "Are you available to work the following shifts?", "If hired, can you provide proof of eligibility to work?",
    "Can you, upon hire, provide proof of your identity?", "Are you interested in full time or part time work?",
    "Can you lift 50 lbs. repeatedly?", "Have you ever worked for us before?", "Do you have call center experience?",
    "Do you have experience with signage?", "Are you able to work in hot conditions?", "Are you 16 or older?",
    "Are you willing to relocate for this position?", "Do you have a high school diploma or GED?"])
def test_an_ordinary_question_of_the_work_is_no_answer_to_a_note_about_texts(label):
    f = {"id": "a", "kind": "checkbox_group", "label": label, "options": ["Yes", "No"]}
    for above in (TEXTS, "Follow us, join our talent community, or get job alerts."):
        assert not review_check.agrees_to({**f, "above": above}, "Yes"), above
        assert not review_check._agreed_to({**f, "above": above, "value": ["Yes"]}), above
    # (but what says that a tick agrees is what it says, whatever the question)
    assert review_check._agreed_to({**f, "above": ARBITRATION, "value": ["Yes"]})
    if "test" in label or "check" in label:  # (nor is a check's own release read past)
        assert review_check.agrees_to({**f, "above": RELEASE}, "Yes")


@pytest.mark.parametrize("phenoms", [True, False])
@drawn
def test_a_yes_that_agrees_to_the_clause_over_it_is_never_given_from_memory(srv, tmp_path, phenoms):
    """From a kept Yes to the same words elsewhere, "Are you willing to do so?" under an arbitration clause was
    answered and sent."""
    config.save_answer("Are you willing to do so?*", "Yes", "Desert Clinic")
    asked = (f"<p>{DISPUTES}</p><fieldset><legend>Are you willing to do so?*</legend>"
             + "".join(f"<label><input type=checkbox name=q> {t}</label>" for t in ("Yes", "No")) + "</fieldset>")
    review(tmp_path)
    body = "<h1>Application</h1><form>" + box("fn", "First Name*", "", "required") + asked + SAID + "</form>"
    r, _, cards = walked(srv, page(tmp_path, body, phenoms=phenoms), submit=True)
    assert r.need == "questions" and [label for _, label in cards[0]] == ["Are you willing to do so?*"], (cards, r.log)


@drawn
def test_ticks_with_no_name_but_their_choices_are_answered_for_one_application(srv, tmp_path):
    """Two long questions over "Yes / No": the answer to one is never the other's, and the card shows what's asked."""
    first = ticks(LONG + "Can you work on weekends?", "Yes", "No")
    r, sent, cards = applied(srv, tmp_path, first, answer=lambda n, q: "Yes")
    assert len(cards) == 1 and not remembered(), (cards, remembered())
    r, _, cards = applied(srv, tmp_path, ticks(LONG + "Were you ever let go from a job?", "Yes", "No"), name="b.html",
                          company="Desert Clinic")
    assert r.need == "questions" and "let go from a job?" in r.questions[0]["about"], (r.status, r.questions)
    assert "for this application only" in r.reason


@pytest.mark.parametrize("button", ["Disability", "Race"])
@drawn
def test_a_legend_that_is_also_a_buttons_words_keeps_its_name(srv, tmp_path, button):
    shown(srv, tmp_path, f"<form><button type=button>{button}</button><fieldset><legend>{button} *</legend>"
          + "".join(f"<label><input type=checkbox name=d> {t}</label>" for t in ("Yes", "No", "I don't wish to answer"))
          + "</fieldset></form>")
    assert run(srv.inspect_form())["fields"][0]["label"].rstrip(" *") == button


def group(label, value, **more) -> dict:
    return {"id": "a", "kind": "checkbox_group", "label": label, "heading": HEAD, "options": ["Yes", "No"],
            "value": value, "phenom": True, **more}


def test_only_a_name_made_of_the_choices_is_judged_by_the_ticked_one():
    waiver = "You waive your right to a jury trial."
    assert review_check.agrees_to(group(waiver, None), "Yes") and review_check.agrees_to(group(waiver, None), ["Yes"])
    assert not review_check.agrees_to(group("Yes / No", None, named_by="choices"), "Yes")
    assert review_check.agrees_to(group("Yes / No", None, named_by="choices", above=waiver), "Yes")
    assert pipeline._attestation({**group("Privacy", None, above=waiver), "options": [PRIVACY]}) is None


def test_an_answer_kept_under_a_name_made_of_choices_is_never_given(job_apply_home):
    (config.home() / "answers.yaml").write_text(yaml.safe_dump(
        {"answers": [{"match": "yes no", "answer": "Yes"}]}), encoding="utf-8")
    field = group("Yes / No", None, named_by="choices", required=True)
    assert not autofill.plan_autofill([field], config.Profile.load())["to_fill"]

"""resume_local.py: a resume read on this computer (no key, no network): what it states, and nothing it doesn't. The
Word and PDF resumes are built here; the people are made up."""

import ast
import io
import logging
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from job_apply import profile_setup, resume_local

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _p(text: str, style: str = "") -> str:
    runs = "<w:r><w:tab/></w:r>".join(f'<w:r><w:t xml:space="preserve">{escape(t)}</w:t></w:r>'
                                      for t in text.split("\t"))
    listed = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{listed}{runs}</w:p>"


def _bullet(text: str) -> str:
    return _p(text, "ListBullet")


def _table(*rows: list[list[str]]) -> str:
    """A table: rows of cells, each cell's paragraphs."""
    return "<w:tbl>" + "".join(
        "<w:tr>" + "".join("<w:tc>" + "".join(_p(x) for x in cell) + "</w:tc>" for cell in row) + "</w:tr>"
        for row in rows) + "</w:tbl>"


def docx(*body: str, header: tuple[str, ...] = ()) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{''.join(body)}</w:body></w:document>")
        if header:
            z.writestr("word/header1.xml", f"<w:hdr {W}>{''.join(_p(x) for x in header)}</w:hdr>")
    return out.getvalue()


def lines(*said: str) -> list[str]:
    return [_p(x) for x in said]


def pdf(*pages: list[str]) -> bytes:
    """A small PDF: each page's lines, in Helvetica, one under the other."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for page in pages:
        said = [x.replace("(", "\\(").replace(")", "\\)") for x in page]
        drawn = "".join(f"BT /F1 11 Tf 1 0 0 1 72 {740 - 15 * i} Tm ({x}) Tj ET\n" for i, x in enumerate(said))
        objects.append(f"<< /Length {len(drawn.encode('latin-1'))} >>\nstream\n{drawn}endstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects)} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = b"%PDF-1.4\n"
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{at:010d} 00000 n \n" for at in offsets).encode()
    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


@pytest.fixture
def read(tmp_path):
    def go(data: bytes, name: str = "resume.docx") -> dict:
        (tmp_path / name).write_bytes(data)
        return resume_local.read(tmp_path / name)

    return go


def jobs(out: dict) -> list[tuple[str, str, str, str]]:
    return [(j["title"], j["company"], j["start"], j["end"]) for j in out["jobs"]]


def test_contact_lines_in_words_page_header_and_a_school_known_by_its_short_name(read):
    out = read(docx(*lines("Experience", "Vectra Micro - Chandler, AZ", "Process Technician III, March 2019 - Present"),
                    _bullet("Ran CVD tools"), *lines("Process Technician I, June 2016 - March 2019"),
                    _bullet("Wet etch"), *lines("Education", "BSEE, ASU, December 2020",
                                                "AAS Electronics Technology, Mesa CC, 2016"),
                    header=("Robin Notreal", "85 N Sample Dr, Chandler, AZ 85224 | 480-555-0190 | robin@example.com")))
    assert out["personal"] == {"first_name": "Robin", "last_name": "Notreal", "email": "robin@example.com",
                               "phone": "480-555-0190", "line1": "85 N Sample Dr", "city": "Chandler", "state": "AZ",
                               "postal_code": "85224"}
    assert jobs(out) == [("Process Technician III", "Vectra Micro", "2019-03", "present"),
                         ("Process Technician I", "Vectra Micro", "2016-06", "2019-03")]
    assert [(s["school"], s["degree"], s["field"], s["end"], s["finished"]) for s in out["schools"]] == [
        ("ASU", "BSEE", "", "2020-12", None), ("Mesa CC", "AAS", "Electronics Technology", "2016", None)]


def test_a_side_columns_words_never_run_into_the_other_columns(read):
    side = ["Lee Imaginary", "CONTACT", "602-555-0171", "lee@example.com", "Phoenix, AZ", "EDUCATION",
            "Associate of Arts", "Glendale Community College", "2016 - 2018"]
    main = ["EXPERIENCE", "Order Selector", "Redrock Supply, Phoenix, AZ", "Jan 2020 - Present",
            "Picked 180 cases an hour."]
    out = read(docx(_table([side, main])))
    assert out["personal"]["phone"] == "602-555-0171" and out["personal"]["city"] == "Phoenix"
    assert jobs(out) == [("Order Selector", "Redrock Supply", "2020-01", "present")]
    assert [(s["school"], s["degree"], s["level"]) for s in out["schools"]] == [
        ("Glendale Community College", "Associate of Arts", "associate")]


def test_dates_beside_their_job_in_a_table_stay_beside_it(read):
    out = read(docx(*lines("Casey Fictional"), _table(
        [["EXPERIENCE"], [""]], [["Feb 2022 - Present"], ["HR Assistant, Example Services Inc."]],
        [[""], ["Kept files for 200 staff"]], [["Oct 2019 - Jan 2022"], ["Receptionist, Example Dental Group"]])))
    assert jobs(out) == [("HR Assistant", "Example Services Inc.", "2022-02", "present"),
                         ("Receptionist", "Example Dental Group", "2019-10", "2022-01")]


def test_an_unfinished_degree_keeps_its_whole_line_and_no_level_is_picked(read):
    out = read(docx(*lines("Jamie Fictive", "EDUCATION", "Estrella Mountain Community College",
                           "Associate in Business (in progress, 32 credits)", "2021 - Present",
                           "Example State University", "Bachelor of Science, did not graduate, 2015 - 2017",
                           "Example Tech University", "Bachelor of Arts in History, 2 years completed, 2014",
                           "Sample University", "Master of Science, Expected May 2031")))
    assert [(s["level"], s["finished"]) for s in out["schools"]] == [("", None)] * 4
    assert "in progress, 32 credits" in out["schools"][0]["degree"]
    assert "did not graduate" in out["schools"][1]["degree"] and "2 years" in out["schools"][2]["degree"]


def test_a_level_cut_off_by_the_boxs_length_is_still_read_from_every_word():
    degree = "Bachelor of Science in " + "Very Long Name " * 8 + "(in progress)"
    school = profile_setup.clean_draft({"schools": [{"school": "Example University", "degree": degree}]})["schools"][0]
    assert school["level"] == "" and len(school["degree"]) == 120


def test_a_degree_whose_end_is_to_come_gets_no_level():
    for end in ("present", "2099-05"):
        draft = {"schools": [{"school": "Example University", "degree": "Bachelor of Science", "end": end}]}
        assert profile_setup.clean_draft(draft)["schools"][0]["level"] == ""


def test_plain_duty_lines_are_not_jobs(read):
    out = read(docx(*lines("WORK EXPERIENCE", "Lunaria, Avondale, AZ", "Sales Floor Team Member, 10/2022 - Present",
                           "Helped guests find items and kept shelves full from 6 am to 2 pm.",
                           "Opened the store on weekends", "Taco Norte, Tolleson, AZ", "Shift Lead, 1/2020 - 9/2022",
                           "Repaired the fryer in 2020 - 2021.", "Led a team of six")))
    assert jobs(out) == [("Sales Floor Team Member", "Lunaria", "2022-10", "present"),
                         ("Shift Lead", "Taco Norte", "2020-01", "2022-09")]


def test_one_line_jobs_with_the_dates_first_and_nothing_guessed_where_it_cant_be_told(read):
    out = read(docx(*lines("Pat Madeup-Garcia", "Laveen, Arizona 85339", "Jobs", "2023-now  Barista, Sunny Side",
                           "2021-2023  Warehouse, Peak Season Fulfillment",
                           "Summer 2020  Lifeguard, City of Tolleson")))
    assert jobs(out) == [("Barista", "Sunny Side", "2023", "present"), ("", "", "2021", "2023"),
                         ("Lifeguard", "City of Tolleson", "", "")]


def test_labelled_lines(read):
    out = read(docx(*lines("Elliot Fictive", "EMPLOYMENT", "Employer: Westfold Logistics",
                           "Position: Forklift Operator", "Dates: 01/2021 to 11/2024", "Duties: kept the floor clean",
                           "Employer: Brightway Janitorial", "Position: Janitor", "Dates: 05/2019 to 12/2020")))
    assert jobs(out) == [("Forklift Operator", "Westfold Logistics", "2021-01", "2024-11"),
                         ("Janitor", "Brightway Janitorial", "2019-05", "2020-12")]


def test_two_of_anything_is_never_guessed_between_and_a_references_details_are_never_taken(read):
    out = read(docx(*lines("Alex Mockup", "Home 623-555-0130 | Cell 623-555-0131", "alex@example.com",
                           "alex.work@example.com", "Mesa, AZ | Tempe, AZ", "References",
                           "Jordan Example, 602-555-0110, jordan@example.com")))
    assert [out["personal"][k] for k in ("phone", "email", "city", "state", "postal_code")] == [""] * 5
    out = read(docx(*lines("Alex Mockup", "Goodyear, AZ", "References",
                           "Jordan Example, 602-555-0110, jordan@example.com")))
    assert out["personal"]["phone"] == "" and out["personal"]["email"] == ""


def test_a_pdf_and_an_employers_name_beside_its_town(read):
    out = read(pdf(["Harper Invented", "(602) 555-0162  harper@example.com  Phoenix, AZ 85016", "WORK HISTORY",
                    "Desert Fresh Market Scottsdale, AZ", "Deli Clerk", "March 2020 - May 2022", "EDUCATION",
                    "Camelback High School Phoenix, AZ", "Graduated May 2019"]), "resume.pdf")
    assert out["personal"]["city"] == "Phoenix" and out["personal"]["phone"] == "602-555-0162"
    assert jobs(out) == [("Deli Clerk", "Desert Fresh Market", "2020-03", "2022-05")]
    assert out["jobs"][0]["location"] == "Scottsdale, AZ"
    assert [(s["school"], s["degree"], s["end"]) for s in out["schools"]] == [("Camelback High School", "", "2019-05")]


@pytest.mark.parametrize(("data", "name", "said"), [
    (pdf([]), "resume.pdf", resume_local.NO_TEXT),
    (pdf(*([["Secretname Person, a line of words here"]] * 13)), "resume.pdf", resume_local.TOO_LONG),
    (b"%PDF-1.4\nSecretname is not a PDF", "resume.pdf", None),
    (b"Secretname", "resume.docx", resume_local.UNREADABLE),
    (docx(_p("Secretname " + "word " * 50_000)), "resume.docx", resume_local.TOO_LONG),
], ids=["no text", "too many pages", "not a PDF", "not a Word file", "too long"])  # (ids without the bytes' dates)
def test_what_cant_be_read_is_said_plainly_and_never_with_its_words(read, caplog, data, name, said):
    with caplog.at_level(logging.DEBUG), pytest.raises(resume_local.ReadError) as refused:
        read(data, name)
    assert said is None or str(refused.value) == said
    assert "Secretname" not in str(refused.value) and "Secretname" not in caplog.text
    assert "Type your details" in str(refused.value)


def test_a_reading_that_takes_too_long_is_given_up(read, monkeypatch):
    monkeypatch.setattr(resume_local, "SECONDS_MOST", 0.05)
    monkeypatch.setattr(resume_local, "draft_of", lambda *a: __import__("time").sleep(1))
    with pytest.raises(resume_local.ReadError) as refused:
        read(docx(*lines("Alex Mockup", "Goodyear, AZ and more words")))
    assert str(refused.value) == resume_local.TOO_SLOW


def test_a_word_file_with_a_document_type_is_refused(read):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f'<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document {W}><w:body>'
                                        "<w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>")
    with pytest.raises(resume_local.ReadError):
        read(out.getvalue())


@pytest.mark.parametrize(("line", "degree", "field"), [
    ("High school diploma in General Studies", "High school diploma", "General Studies"),
    ("Studies in Nursing, Associate of Science", "Studies in Nursing, Associate of Science", "")])
def test_a_field_named_studies_is_not_an_unfinished_degree(read, line, degree, field):
    out = read(docx(*lines("Alex Mockup", "Goodyear, AZ", "EDUCATION", "Skyline High School", line, "2019")))
    assert [(s["degree"], s["field"]) for s in out["schools"]] == [(degree, field)]


# ------------------------------------------------------------------ no line can freeze the desk
# Each of these runs in a Python of its own, stopped from outside: a stuck pattern holds every thread of its own.
_EVERY_PATTERN = """
import re, sys, time
from job_apply import resume_local as r
patterns = {k: v for k, v in vars(r).items() if isinstance(v, re.Pattern)}
patterns |= {f"_HEAD {k}": v for k, v in getattr(r, "_HEAD", {}).items() if isinstance(v, re.Pattern)}
units = ["a", "A", " ", "\\t", "1", ".", "-", ",", "@", "(", "Aa ", "a.", "Aa-", "1 ", "Ab, ", "a@a.", "Mesa, A",
         "2019 - ", "Jan 1, ", "of ", "12 Main ", "602-555 ", "a/", "I.", "\u00e9'"]
for unit in units:
    line = (unit * 30_000)[:30_000] + "!"
    for name, pattern in patterns.items():
        at = time.perf_counter()
        for _ in pattern.finditer(line):
            pass
        pattern.fullmatch(line)
        if time.perf_counter() - at > 1.5:
            sys.exit(f"{name} on {unit!r}: {time.perf_counter() - at:.1f} s")
"""
_READ_ONE = """
import sys, time
from pathlib import Path
from job_apply import resume_local
at = time.perf_counter()
print(resume_local.read(Path(sys.argv[1]))["personal"]["email"])
assert time.perf_counter() - at < 5
"""


def _alone(code: str, *args: str, seconds: float) -> str:
    try:
        ran = subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, encoding="utf-8",
                             timeout=seconds)
    except subprocess.TimeoutExpired:
        pytest.fail(f"still going after {seconds} s: a line froze it")
    assert ran.returncode == 0, ran.stderr[-600:]
    return ran.stdout.strip()


def test_no_pattern_takes_more_than_linear_time_on_any_line():
    _alone(_EVERY_PATTERN, seconds=60)


def test_every_pattern_has_a_name_so_that_the_test_above_sees_it():
    tree = ast.parse(Path(resume_local.__file__).read_text(encoding="utf-8"))
    inline = [f"line {n.lineno}: re.{n.func.attr}" for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Name) and n.func.value.id == "re" and n.func.attr != "compile"]
    assert not inline, inline


@pytest.mark.parametrize("line", [
    "Microelectronics Manufacturing (Level 2)", "Christopher Montgomery-Washington (Chris)",
    "Semiconductor Manufacturing Professional (2026)", "a" * 150_000, "Aa " * 50_000, "1 " * 70_000,
    "Aa." * 50_000, "Aa-" * 50_000, "Mesa, A" * 20_000, "2019 - " * 20_000, "a@a." * 40_000, "12 N Main, " * 14_000],
    ids=lambda line: line[:12])
def test_a_top_line_never_freezes_the_reading(tmp_path, line):
    path = tmp_path / "resume.docx"
    path.write_bytes(docx(*lines(line, "Lee Sample", "Contact", "lee@example.com", "602-555-0101")))
    assert _alone(_READ_ONE, str(path), seconds=20) == "lee@example.com"


def test_a_long_line_is_cut_at_a_word_before_any_pattern_sees_it(tmp_path):
    path = tmp_path / "resume.docx"
    path.write_bytes(docx(*lines("word " * 5_000)))
    _, (said,) = resume_local._lines(path, time.monotonic() + 5)
    assert len(said) <= 301 and said.endswith("word …"), len(said)


# ------------------------------------------------------------------ the person's own details, and nobody else's
_THEM = "Jordan Example 602-555-0110 jordan@example.com"


@pytest.mark.parametrize("said", [
    ["Emergency Contact", "Jordan Example", "602-555-0110", "jordan@example.com"],
    [f"Emergency contact: {_THEM}"], [f"Reference: {_THEM}"],
    ["Education", "Mesa High School", "Diploma, 2019", "References available:", _THEM],
    ["Skills", "Cash handling", f"Reference: {_THEM}"],
    ["Education", "Mesa High School, 602-555-0110, jordan@example.com", "Diploma, 2019"],
    ["Certifications", "Food handler card, Example County, 602-555-0110, jordan@example.com"],
    ["Experience", "Cashier, Example Market, 2019 - 2020", "Supervisor: " + _THEM],
    ["Mother: " + _THEM], ["Next of kin", _THEM]])
def test_another_persons_phone_and_email_are_never_taken(read, said):
    got = read(docx(*lines("Lee Sample", "Mesa, AZ 85201", *said)))["personal"]
    assert (got["first_name"], got["phone"], got["email"]) == ("Lee", "", ""), got


def test_the_persons_own_are_read_under_a_heading_for_contact_details(read):
    got = read(docx(*lines("Lee Sample", "Skills", "Cash handling", "Contact", "602-555-0101", "lee@example.com",
                           "References", _THEM)))["personal"]
    assert (got["phone"], got["email"]) == ("602-555-0101", "lee@example.com"), got


@pytest.mark.parametrize("said, town", [
    ("Line cook with 5 years at Example Grill, Las Vegas, NV", ""), ("Relocating to Denver, CO", ""),
    ("Mesa, AZ | 602-555-0101", "Mesa"), ("Mesa AZ 85201", "Mesa")])
def test_a_town_comes_only_from_a_line_that_is_an_address(read, said, town):
    assert read(docx(*lines("Lee Sample", said)))["personal"]["city"] == town


@pytest.mark.parametrize("top, name", [
    (["Dr. Mary Sample"], ("Mary", "Sample")), (["Pat Sample Esq."], ("Pat", "Sample")),
    (["Pat Q. Sample M.D."], ("Pat", "Sample")), (["Career Overview", "Pat Sample"], None),
    (["Forklift Certified", "Pat Sample"], None), (["Bilingual Spanish", "Pat Sample"], None),
    (["Customer Service"], ("", "")), (["Juan Sample Garcia"], ("", "")), (["Mary Ann Sample"], ("", "")),
    (["Lee Sample", "Pat Example"], ("", "")), (["LEE MCDONALD"], ("Lee", "McDonald"))])
def test_a_name_is_right_or_empty(read, top, name):
    got = read(docx(*lines(*top, "602-555-0101")))["personal"]
    allowed = [name] if name else [("Pat", "Sample"), ("", "")]
    assert (got["first_name"], got["last_name"]) in allowed, got


# ------------------------------------------------------------------ jobs
@pytest.mark.parametrize("line, title, company", [
    ("Cook, Texas Roadhouse, Jan 2018 - Mar 2019", "Cook", "Texas Roadhouse"),
    ("Trainer, LA Fitness, Jan 2018 - Mar 2019", "Trainer", "LA Fitness"),
    ("Cashier, California Pizza Kitchen, Jan 2018 - Mar 2019", "Cashier", "California Pizza Kitchen"),
    ("Driver, Nevada Cabs, Jan 2018 - Mar 2019", "Driver", "Nevada Cabs")])
def test_an_employers_name_that_begins_with_a_state_stays_whole(read, line, title, company):
    assert jobs(read(docx(*lines("Lee Sample", "Experience", line)))) == [(title, company, "2018-01", "2019-03")]


@pytest.mark.parametrize("said, start, end", [
    ("2019-03 - 2020-04", "2019-03", "2020-04"), ("2018.05 - 2019.02", "2018-05", "2019-02"),
    ("Aug '15 - Dec '16", "2015-08", "2016-12"), ("Since 2021", "2021", "present"),
    ("2021-03 - Present", "2021-03", "present"), ("From: June 2018 To: Present", "2018-06", "present"),
    ("April 12, 2016 to March 20, 2020", "2016-04", "2020-03")])
def test_the_ways_a_jobs_dates_are_written(read, said, start, end):
    out = read(docx(*lines("Lee Sample", "Experience", "Barista", "Bean There, Mesa, AZ", said)))
    assert jobs(out) == [("Barista", "Bean There", start, end)]


def test_lines_with_years_that_name_no_job_are_none(read):
    out = read(docx(*lines("Lee Sample", "Experience", "Cashier, Example Market, 2016 - 2020",
                           "Employee of the Year 2018 - 2019", "Night Shift Operations 2018 - 2019",
                           "Volunteer of the Month, 2019")))
    assert jobs(out) == [("Cashier", "Example Market", "2016", "2020")]


def test_a_town_a_street_and_an_agency_in_a_jobs_header(read):
    out = read(docx(*lines("Lee Sample", "Experience", "Basket & Vine, Peoria — Personal Shopper",
                           "March 2023 - Present", "Banquet Server (through Bright Staffing)", "10/19 to 02/21")))
    assert jobs(out) == [("Personal Shopper", "Basket & Vine", "2023-03", "present"),
                         ("Banquet Server", "Bright Staffing", "2019-10", "2021-02")]
    out = read(docx(*lines("Lee Sample", "Experience", "Calibration Assistant", "Meterworks Laboratory",
                           "12 Gauge Street, Las Vegas, NV 89101", "From: March 2014 To: May 2018")))
    assert jobs(out) == [("Calibration Assistant", "Meterworks Laboratory", "2014-03", "2018-05")]


def test_a_forms_labels_beside_their_answers(read):
    rows = [("Work experience", ""), ("Dates", "09/2020 - Present"), ("Job title", "Maintenance Mechanic"),
            ("Employer", "Sundial Packaging, Mesa, AZ"), ("Education", ""), ("Dates", "2016"),
            ("School", "East Valley Institute of Technology"), ("Qualification", "Certificate in Welding")]
    out = read(docx(_p("Lee Sample"), _table(*[[[a], [b]] for a, b in rows])))
    assert jobs(out) == [("Maintenance Mechanic", "Sundial Packaging", "2020-09", "present")]
    assert [(s["school"], s["degree"], s["field"], s["end"]) for s in out["schools"]] == [
        ("East Valley Institute of Technology", "Certificate", "Welding", "2016")]


# ------------------------------------------------------------------ schools
def schools(out: dict) -> list[tuple[str, str, str, str]]:
    return [(s["school"], s["degree"], s["field"], s["end"]) for s in out["schools"]]


@pytest.mark.parametrize("said, kept", [
    (["Bachelor of Science in Biology (left before finishing)"], "left before finishing"),
    (["Bachelor of Science, 60 units completed"], "60 units completed"), (["B.S. Nursing (on hold)"], "on hold"),
    (["BA English, not awarded"], "not awarded"),
    (["Bachelor of Science", "Note: 12 hours short of degree"], "short of"),
    (["Bachelor's level classes in accounting"], "level classes"), (["Some BS classes"], "Some BS classes"),
    (["Associate of Arts, transferred to ASU"], "transferred to ASU"),
    (["Associate of Applied Science, 45 of 64 units"], "45 of 64 units"),
    (["Associate of Applied Science, junior year"], "junior year"),
    (["Associate of Science", "Transferred before finishing"], "Transferred before finishing"),
    (["Working on my MBA"], "Working on my MBA"), (["Master's student"], "Master's student"),
    (["Bachelor of Science in Biology (in", "progress)"], "(in progress)"),
    (["Bachelor of Science, a thing no list knows"], "a thing no list knows")])
def test_a_degree_with_anything_unexplained_keeps_its_line_and_gets_no_level(read, said, kept):
    out = read(docx(*lines("Lee Sample", "Education", "Example University", *said, "2015 - 2019")))
    (school,) = out["schools"]
    assert school["level"] == "" and school["finished"] is None and kept in school["degree"], school


@pytest.mark.parametrize("said", [
    ["Bachelor of Science in Biology, 2019"], ["Bachelor of Science, Biology", "Graduated May 2019, GPA 3.6"],
    ["Bachelor of Science in Biology", "Dean's List, magna cum laude, 2015 - 2019"]])
def test_a_plain_degree_still_gets_its_level(read, said):
    (school,) = read(docx(*lines("Lee Sample", "Education", "Example University", *said)))["schools"]
    assert (school["level"], school["field"]) == ("bachelor", "Biology"), school


@pytest.mark.parametrize("line, school", [
    ("Bachelor of Science, Arizona State University, 2015-2019", "Arizona State University"),
    ("Diploma, Washington High School, 2015", "Washington High School"),
    ("B.S. in Biology, Texas Tech, 2015", "Texas Tech")])
def test_a_schools_name_that_begins_with_a_state_stays_whole(read, line, school):
    assert [s[0] for s in schools(read(docx(*lines("Lee Sample", "Education", line))))] == [school]


@pytest.mark.parametrize("said, ends", [
    (["Bachelor of Arts, May 2019", "Dean's List 2017"], ("2019-05", "")),
    (["Bachelor of Arts, May 2016", "attended reunion 2020"], ("2016-05", ""))])
def test_a_schools_year_is_the_one_on_its_degrees_line_or_none(read, said, ends):
    (school,) = read(docx(*lines("Lee Sample", "Education", "Example University", *said)))["schools"]
    assert school["end"] in ends, school


def test_a_degree_never_slides_onto_the_next_school(read):
    out = schools(read(docx(*lines(
        "Lee Sample", "Education", "Somewhere Trade Place", "Welding Certificate, 2018",
        "Universal Technical Institute",
        "Automotive Technology Diploma, 2019", "Example High School", "2012 - 2016"))))
    known = {s[0]: s for s in out}
    assert "Weld" not in known["Universal Technical Institute"][1], out
    assert known["Universal Technical Institute"][3] == "2019" and known["Example High School"][3] == "2016", out


def test_a_ged_after_a_university_is_not_the_universitys(read):
    out = schools(read(docx(*lines("Lee Sample", "Education", "Example University", "BS Biology, 2018", "GED, 2012"))))
    assert out[0][0] == "Example University" and out[0][3] == "2018" and "GED" not in out[0][1], out


def test_an_unfinished_line_is_tidy_and_cut_at_a_word(read):
    out = read(docx(*lines("Lee Sample", "Education", "Mesa Community College", "Associate Degree - 2014 -",
                           "Did not complete")))
    assert [s["degree"] for s in out["schools"]] == ["Associate Degree, Did not complete"]
    long = "Coursework toward a bachelor's degree with " + "classes in machining and " * 9 + "drafting"
    (school,) = read(docx(*lines("Lee Sample", "Education", "Mesa Community College", long)))["schools"]
    degree = school["degree"].rstrip("…")
    assert len(school["degree"]) <= 120 and long.startswith(degree) and long[len(degree)] == " ", school


def test_a_word_file_that_isnt_utf_8_is_refused(tmp_path):
    xml = f'<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE d [<!ENTITY n "Lee Sample">]>' \
          f"<w:document {W}><w:body><w:p><w:r><w:t>&n;</w:t></w:r></w:p></w:body></w:document>"
    path = tmp_path / "resume.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml.encode("utf-16"))
    with pytest.raises(resume_local.ReadError) as said:
        resume_local.read(path)
    assert str(said.value) == resume_local.UNREADABLE


# ------------------------------------------------------------------ whose a phone or an email is
def _draft(*body: str, header: tuple[str, ...] = ()) -> dict:
    return resume_local.draft_of(list(header), list(body))


_THEIRS = ("602-555-0110", "jordan@example.com")


@pytest.mark.parametrize("who", [
    "Submitted by Example Staffing", "Presented by", "Represented by Jordan Example", "Provided by Jordan Example",
    "Case Manager", "Mgr. Jordan Example", "Contacto de emergencia", "Roommate", "Example Staffing Agency",
    "Account Rep: Jordan Example", "My recruiter", "Jordan Example"])
def test_a_line_above_a_phone_that_isnt_the_applicants_own_stops_it(who):
    for said in (_draft("Lee Sample", who, *_THEIRS), _draft("Lee Sample", "Mesa, AZ", header=(who, *_THEIRS)),
                 _draft("Lee Sample", "Contact", who, *_THEIRS)):
        assert (said["personal"]["phone"], said["personal"]["email"]) == ("", ""), said["personal"]


@pytest.mark.parametrize("line", [
    "Assistant: 602-555-0110", "Assistant 602-555-0110", "Office 602-555-0110", "Work: 602-555-0110",
    "Shift Lead: Jordan Example, 602-555-0110"])
def test_a_phone_beside_a_word_that_may_be_another_persons_isnt_taken(line):
    assert _draft("Lee Sample", "Mesa, AZ", line)["personal"]["phone"] == ""


def test_an_agencys_phone_above_the_applicants_name_or_alone_in_the_header_isnt_theirs():
    assert _draft("602-555-0110", "Example Staffing", "Lee Sample")["personal"]["phone"] == ""
    assert _draft("Lee Sample", "Mesa, AZ", header=("602-555-0110",))["personal"]["phone"] == ""
    assert _draft("Example Staffing", "Lee Sample", "Contact", "602-555-0110")["personal"]["phone"] == ""


@pytest.mark.parametrize("head", ["Contact:", "Contact Information"])
@pytest.mark.parametrize("before", [
    ("Experience", "Cashier, Example Market, 2019 - 2020"), ("Education", "Mesa High School, Diploma, 2019"),
    ("Volunteering", "Example Pantry")])
def test_a_contact_under_a_job_or_a_school_is_theirs(head, before):
    said = _draft("Lee Sample", "lee@example.com", *before, head, "602-555-0110")["personal"]
    assert (said["phone"], said["email"]) == ("", "lee@example.com"), said


@pytest.mark.parametrize("line", [
    "Store Manager", "Certified Nursing Assistant", "Warehouse Associate / Forklift Operator", "1200 Broadway",
    "P.O. Box 12", "Open to relocation", "Authorized to work in the US for any employer", "Fax: 602-555-0199",
    "linkedin.com/in/leesample", "US Citizen | Veteran", "Phlebotomist | Mesa, AZ"])
def test_the_applicants_own_lines_never_stop_their_phone(line):
    said = _draft("Lee Sample", line, "Mesa, AZ 85201", "602-555-0101", "lee.sample@example.com")["personal"]
    assert (said["phone"], said["email"], said["city"]) == ("602-555-0101", "lee.sample@example.com", "Mesa"), said


def test_the_applicants_own_header_and_a_contact_after_the_jobs_with_their_own_email_are_read():
    said = _draft("Lee Sample", "Mesa, AZ", header=("Lee Sample", "602-555-0101"))["personal"]
    assert said["phone"] == "602-555-0101"
    said = _draft("Lee Sample", "Experience", "Cashier, Example Market, 2019 - 2020", "Contact", "602-555-0101",
                  "lee.sample@example.com")["personal"]
    assert (said["phone"], said["email"]) == ("602-555-0101", "lee.sample@example.com")
    said = _draft("Lee Sample 602-555-0101 lee.sample@example.com Mesa, AZ 85201")["personal"]
    assert (said["phone"], said["email"], said["city"]) == ("602-555-0101", "lee.sample@example.com", "Mesa")


def test_a_web_pages_dates_set_right_never_hide_the_details_under_them():
    """Its PDF gives them all first, tied to nothing: the details are read, and no job is dated by a guess."""
    out = _draft("06/2021 - Present", "May 2019 - June 2021", "Lee Sample", "Mesa, AZ 85201 | 602-555-0101",
                 "Experience", "Team Member, Target, Mesa, AZ", "Education", "Mesa High School, Diploma")
    assert (out["personal"]["first_name"], out["personal"]["phone"], out["personal"]["city"], out["jobs"]) == (
        "Lee", "602-555-0101", "Mesa", [])


# ------------------------------------------------------------------ the second look's jobs and schools
@pytest.mark.parametrize("line, company, town", [
    ("XPO Logistics-Tolleson, AZ", "XPO Logistics", "Tolleson, AZ"),
    ("Chick-fil-A-Mesa, AZ", "Chick-fil-A", "Mesa, AZ"),
    ("7-Eleven-Lake Havasu City, AZ", "7-Eleven", "Lake Havasu City, AZ"),
    ("Food Lion-Winston-Salem, NC", "Food Lion", "Winston-Salem, NC"), ("City of Mesa, AZ", "City of Mesa", "Mesa, AZ"),
    ("Chandler AZ Grill", "Chandler AZ Grill", "")])
def test_an_employer_written_against_its_town(line, company, town):
    (job,) = _draft("Lee Sample", "Experience", "Forklift Operator", line, "January 2018 to May 2020")["jobs"]
    assert (job["title"], job["company"], job["location"]) == ("Forklift Operator", company, town), job


def test_a_headline_that_is_a_jobs_title_too_stays_the_jobs():
    out = _draft("Lee Sample", "Warehouse Associate", "Work Experience", "Warehouse Associate", "Amazon-Phoenix, AZ",
                 "June 2020 to Present")
    assert jobs(out) == [("Warehouse Associate", "Amazon", "2020-06", "present")]


@pytest.mark.parametrize("line, degree", [
    ("GED in process", "GED in process"), ("High School Diploma in process", "High School Diploma in process"),
    ("AS in process", "AS in process"), ("BS Biology in process", "BS Biology in process"),
    ("Associate, general education completed", "Associate, general education completed"),
    ("BS Biology *", "BS Biology *")])
def test_a_degree_in_process_part_done_or_with_a_note_gets_no_level(line, degree):
    (school,) = _draft("Lee Sample", "Education", f"{line}, Example College, 2025")["schools"]
    assert (school["degree"], school["field"], school["level"], school["finished"]) == (degree, "", "", None), school


def test_process_beside_another_word_is_still_a_field():
    (school,) = _draft("Lee Sample", "Education", "BS in Process Engineering, Example University, 2015")["schools"]
    assert (school["field"], school["level"]) == ("Process Engineering", "bachelor")


@pytest.mark.parametrize("line, name", [
    ("Arizona State University - Polytechnic Campus", "Arizona State University"), ("Arizona State", "Arizona State"),
    ("Penn State", "Penn State"), ("University of Nevada, Las Vegas", "University of Nevada, Las Vegas"),
    ("University of Nevada, Reno, NV", "University of Nevada, Reno"),
    ("California State University, Long Beach", "California State University, Long Beach"),
    ("Arizona State University, AZ", "Arizona State University"),
    ("W. P. Carey School of Business, Arizona State University", "Arizona State University")])
def test_a_school_with_a_campus_a_state_or_a_school_inside_it(line, name):
    (school,) = _draft("Lee Sample", "Education", f"{line}, BA English, 2015")["schools"]
    assert (school["school"], school["degree"], school["field"], school["level"]) == (
        name, "BA", "English", "bachelor"), school


def test_leaving_a_campus_is_never_taken_for_its_name():
    (school,) = _draft("Lee Sample", "Education", "Arizona State University, Left West Campus, BS Biology")["schools"]
    assert school["level"] == "" and "Left" in school["degree"], school


# ------------------------------------------------------------------ a table's heading row, and a label before a name
@pytest.mark.parametrize("row", [
    "When Position Employer", "Employer | Title | From | To", "Dates Company Role Location Duties", "Title / Company"])
def test_a_heading_row_is_never_an_employer(row):
    out = _draft("Lee Sample", "Work History", row, "2022 - now Desk Agent Mirador Inn",
                 "2020 - 2022 Banquet Server Canyon Hall Events", "2018 - 2020 Cashier Fresh Fields Market")
    said = " ".join(j["title"] + j["company"] for j in out["jobs"])
    assert len(out["jobs"]) == 3 and not any(w in said for w in ("Employer", "Company", "Position", "Title")), said
    assert not any(j["company"] for j in out["jobs"]), out["jobs"]


def test_rows_whose_columns_ran_together_give_their_dates_alone(read):
    out = read(pdf(["Lee Sample", "602-555-0101", "Work History", "When Position Employer",
                    "2020 - 2022 Banquet Server Canyon Hall Events", "2018 - 2020 Cashier Fresh Fields Market"]),
               "r.pdf")
    assert jobs(out) == [("", "", "2020", "2022"), ("", "", "2018", "2020")]


def test_a_word_tables_heading_row_leaves_its_rows_as_they_are(read):
    out = read(docx(_p("Lee Sample"), _p("Work History"), _table(
        [["When"], ["Position"], ["Employer"]], [["2020 - 2022"], ["Banquet Server"], ["Canyon Hall Events"]],
        [["2018 - 2020"], ["Cashier"], ["Fresh Fields Market"]])))
    assert jobs(out) == [("Banquet Server", "Canyon Hall Events", "2020", "2022"),
                         ("Cashier", "Fresh Fields Market", "2018", "2020")]


def test_a_heading_row_over_schools_or_references_is_no_value():
    out = _draft("Lee Sample", "Education", "School Name Degree Year",
                 "Mesa Community College, Associate of Arts, 2016",
                 "References", "Name Company Phone", "Jordan Example, Example Market, 602-555-0110")
    assert schools(out) == [("Mesa Community College", "Associate of Arts", "", "2016")]
    assert out["schools"][0]["level"] == "associate" and out["personal"]["phone"] == ""


@pytest.mark.parametrize("over", ["Most Recent First", "Hospitality and Retail", "Dates Role Employer Notes"])
def test_one_text_over_every_job_is_an_employer_only_where_it_is_plainly_one(over):
    rows = ("Cashier, 2020 - 2022", "Stocker, 2018 - 2020")
    assert [j["company"] for j in _draft("Lee Sample", "Experience", over, *rows)["jobs"]] == ["", ""]
    assert [j["company"] for j in _draft("Lee Sample", "Experience", "Quartzline, Mesa, AZ", *rows)["jobs"]] == [
        "Quartzline", "Quartzline"]


@pytest.mark.parametrize("label", ["Candidate:", "Name:", "Applicant:", "Candidate Name:", "Applicant's Name:"])
def test_a_label_before_the_persons_name(label):
    said = _draft(f"{label} Rowan Notperson", "Location: Chandler, AZ", "602-555-0101")["personal"]
    assert (said["first_name"], said["last_name"], said["city"], said["phone"]) == (
        "Rowan", "Notperson", "Chandler", "602-555-0101"), said


def test_a_candidates_details_begin_at_their_label_and_an_agencys_stay_its_own():
    said = _draft("Candidate Profile", "Candidate: Rowan Notperson", "Location: Chandler, AZ",
                  "Presented by: Jordan Example, 602-555-0110, jordan@example.com",
                  header=("Example Talent Partners", "602-555-0170"))["personal"]
    assert (said["first_name"], said["last_name"], said["city"], said["phone"], said["email"]) == (
        "Rowan", "Notperson", "Chandler", "", ""), said


def test_a_word_that_says_something_by_itself_is_no_label():
    out = _draft("Lee Sample", "Experience", "Manager", "Example Market", "2019 - 2020", "Education",
                 "Mesa High School", "Diploma", "2015", "Example University", "Bachelor of Arts, 2018", "Attended")
    assert jobs(out) == [("Manager", "Example Market", "2019", "2020")]
    assert schools(out)[0][1] == "Diploma" and out["schools"][1]["level"] == "", out["schools"]


# ------------------------------------------------------------------ headlines between a name and the details
HEADLINES = [
    "Line Cook", "Licensed Practical Nurse", "Journeyman Electrician", "HVAC Technician, EPA 608 Certified",
    "Bilingual Customer Service Rep", "Medical Assistant (CMA)", "Entry-Level Accountant",
    "Accounting Student at Mesa Community College", "Barista & Shift Lead", "Certified Forklift Operator",
    "Class B Driver with Passenger Endorsement", "Administrative Assistant | Office Coordinator",
    "Dental Hygienist, RDH", "Early Childhood Educator", "Paralegal", "Security Officer - Guard Card",
    "Welding Certificate, AWS D1.1", "High School Senior", "College Junior, Business Major",
    "Mechanical Engineering Graduate", "Software Developer", "Data Analyst / SQL / Excel", "Project Manager, PMP",
    "Semiconductor Equipment Technician", "Clean Room Experience", "Looking for full-time work",
    "Seeking a position in retail", "Available immediately", "Available nights and weekends", "Willing to relocate",
    "U.S. Citizen", "Authorized to work in the United States", "Security Clearance: Secret", "Army Veteran",
    "Honorably Discharged, U.S. Navy", "Caregiver / Home Health Aide", "Truck Driver",
    "Landscaping and Grounds Maintenance", "Painter", "Auto Mechanic, ASE Certified",
    "Hair Stylist, Licensed Cosmetologist", "Teacher", "Substitute Teacher K-8", "Sales Associate",
    "Assistant Store Manager", "Warehouse Supervisor", "Human Resources Generalist", "Graphic Designer",
    "Food Service Worker", "Dishwasher, Prep Cook", "Pharmacy Technician, CPhT", "Hospitality Professional",
    "Results-driven operations leader", "10 Years of Experience in Construction", "Curriculum Vitae",
    "Updated January 2026", "Portfolio: taylorsample.example.com", "He/Him", "CPR and First Aid Certified",
    "Bachelor of Science in Nursing", "Registered Nurse, BSN", "Recent Graduate", "CDL Class A",
    "Class A CDL Driver", "Retail Professional / Team Leader", "Warehouse / Retail / Customer Service",
    "Forklift Certified", "Marketing Manager", "Housekeeping", "Food Handler Card", "Computer Science Student",
    "Electrical Engineer, EIT", "Open to remote work", "Work Authorization: US Citizen", "December 2026",
]


@pytest.mark.parametrize("own", ["taylor.sample@example.com", "desertfox22@example.com", ""])
def test_a_headline_between_a_name_and_the_details_leaves_them_theirs(own):
    def kept(*top):
        said = _draft(*top, "Experience", "Cashier, Example Market, 2019 - 2020")["personal"]
        return (said["first_name"], said["last_name"], said["phone"], said["email"], said["city"]) == (
            "Taylor", "Sample", "602-555-0101", own, "Mesa")

    details = [x for x in ("602-555-0101", own, "Mesa, AZ 85201") if x]
    assert [h for h in HEADLINES if not kept("Taylor Sample", h, *details)] == []
    assert [h for h in HEADLINES if not kept("Taylor Sample", h, " | ".join(details))] == []
    assert [h for h in HEADLINES if not kept(f"Taylor Sample | {h}", *details)] == []


@pytest.mark.parametrize("label", [
    "Phone Number:", "Phone No.:", "Ph:", "Contact Number", "Telephone Number", "Mobile No.", "Tel. No.", "C:",
    "WhatsApp:", "Voice:", "Message:", "Best Number:"])
def test_every_ordinary_label_of_a_phone_is_known(label):
    said = _draft("Taylor Sample", f"{label} 602-555-0101", "Mesa, AZ 85201")["personal"]
    assert (said["first_name"], said["phone"], said["city"]) == ("Taylor", "602-555-0101", "Mesa"), said


@pytest.mark.parametrize("line", [
    "Zesty about fine pastry", "Fully vaccinated",
    "Example Alcohol Awareness Card", "Client-focused and calm under pressure"])
def test_an_email_of_the_persons_name_says_the_contact_lines_beside_it_are_theirs(line):
    under = [line, "602-555-0101", "Mesa, AZ 85201"]
    if not line.startswith("Zesty"):  # (a first word the desk doesn't know may be a name)
        assert _draft("Taylor Sample", *under, "taylor.sample@example.com")["personal"]["phone"] == "602-555-0101"
    for said in (_draft("Taylor Sample", *under), _draft("Taylor Sample", "taylor.sample@example.com", *under)):
        assert said["personal"]["phone"] == said["personal"]["city"] == "", said["personal"]


@pytest.mark.parametrize("line", [
    "Jordan", "Jordan Example, Registered Nurse", "Kim Assistant", "Case Manager", "Jordan Cook",
    "Roommate",
    "My sister has this phone",
    "Kim's cell", "Ask for Jordan", "Certified by Jordan Example", "Veteran Kim Jordan", "Card: Jordan Example",
    "Vectra Micro", "Sonoran Health", "Medical Staffing Services", "Advanced Auto", "Human Resources", "Front Desk",
    "Office", "Warehouse", "Dental Care", "Senior Care", "Probation Officer", "Job Coach", "Employment Specialist",
    "Legal Assistant", "Student Services", "Mesa Community College", "Employer", "Fax", "55 Jordan Example"])
def test_a_line_that_may_be_somebody_elses_still_ends_the_persons_details(line):
    phone, mail, own = "602-555-0110", "jordan@example.com", "lee.sample@example.com"
    for top in ([line, phone, mail], [line, phone, own], [own, line, phone], ["Cashier", line, phone],
                ["Mesa, AZ", f"{line} {phone}"], ["Mesa, AZ", f"{line} | {phone}"], ["Contact", line, phone, mail]):
        said = _draft("Lee Sample", *top)["personal"]
        assert said["phone"] == "" and said["email"] != mail, (top, said)


def test_friendly_is_no_friend_and_a_friend_is_one():
    details = ("602-555-0101", "taylor.sample@example.com", "Mesa, AZ 85201")
    assert _draft("Taylor Sample", "Friendly front-of-house worker", *details)["personal"]["phone"] == "602-555-0101"
    assert _draft("Taylor Sample", "Drywall Installer", *details[::2])["personal"]["phone"] == "602-555-0101"
    assert _draft("Taylor Sample", "A friend of mine", *details)["personal"]["phone"] == ""


def test_a_contact_under_a_candidates_label_needs_their_name():
    top = ("Candidate: Lee Sample", "Mesa, AZ", "Contact", "602-555-0110")
    assert _draft(*top)["personal"]["phone"] == ""
    assert _draft(*top, "lee.sample@example.com")["personal"]["phone"] == "602-555-0110"


# ------------------------------------------------------------------ an application form's own tables
def test_a_reason_for_leaving_is_no_part_of_a_job(read):
    rows = [["Employer", "Job Title", "From", "To", "Reason for Leaving"],
            ["Canyon Hall Events", "Banquet Server", "2020", "2022", "Better pay"],
            ["Fresh Fields Market", "Cashier", "2018", "2020", "Laid off"]]
    said = [("Banquet Server", "Canyon Hall Events", "2020", "2022"),
            ("Cashier", "Fresh Fields Market", "2018", "2020")]
    assert jobs(read(docx(_p("Lee Sample"), _p("Work History"), _table(*[[[c] for c in r] for r in rows])))) == said
    assert jobs(read(pdf(["Lee Sample", "Work History", *(" | ".join(r) for r in rows)]), "r.pdf")) == said


def test_a_forms_heading_row_over_schools_is_no_school(read):
    rows = [["School Name", "Years Attended", "Did you graduate?", "Diploma"],
            ["Mesa High School", "2010 - 2014", "Yes", "High School Diploma"],
            ["Rio Salado College", "2014 - 2015", "No", "AA"]]
    out = read(docx(_p("Lee Sample"), _p("Education"), _table(*[[[c] for c in r] for r in rows])))
    assert [(s["school"], s["level"]) for s in out["schools"]] == [
        ("Mesa High School", "high_school"), ("Rio Salado College", "")]


@pytest.mark.parametrize("line", ["BS Biology, applied", "BS Biology applied, 2015"])
def test_a_degree_applied_for_has_no_level(line):
    assert _draft("Lee Sample", "Education", "Example University", line)["schools"][0]["level"] == ""
    plain = _draft("Lee Sample", "Education", "Example University", "BS Applied Physics")["schools"][0]
    assert plain["level"] == "bachelor"


@pytest.mark.parametrize("label, said", [
    ("Reason for Leaving", "Did not finish"), ("Description", "Incomplete"), ("Hours", "30"),
    ("Tasks", "Coursework only"),
    ("Duties", "left early"), ("Graduated", "No")])
def test_a_schools_row_that_says_it_wasnt_finished_has_no_level(read, label, said):
    """What stands under such a column is about a job elsewhere; at a school it may be all that says so."""
    rows = [["School", "Degree", label], ["Mesa Community College", "AAS Electronics", said]]
    word = docx(_p("Lee Sample"), _p("Education"), _table(*[[[c] for c in r] for r in rows]))
    page = pdf(["Lee Sample", "Education", *(" | ".join(r) for r in rows)])
    for out in (read(word), read(page, "r.pdf"), _draft("Lee Sample", "Education", *("\t".join(r) for r in rows))):
        assert [(s["school"], s["level"]) for s in out["schools"]] == [("Mesa Community College", "")]
        assert said in out["schools"][0]["degree"]


@pytest.mark.parametrize("line", [
    "Degree or major completed: No", "Graduated from school, degree: no", "Date degree completed: no",
    "Attended college, no degree", "Did you graduate from school? Degree? No"])
def test_a_line_that_ends_in_no_is_no_heading_row(line):
    school = _draft("Lee Sample", "Education", "Mesa Community College", "AAS Electronics", line)["schools"][0]
    assert school["level"] == "" and "no" in school["degree"].lower()


_LEFT = ["Dropped out of college", "Left college early", "Withdrew from college in 2016", "Still in school",
         "College on hold", "University work incomplete", "Unable to finish college", "Haven't finished college",
         "Attended college, no degree"]


@pytest.mark.parametrize("line", _LEFT)
def test_a_line_that_says_college_was_left_counts_against_the_degree_over_it(line):
    school = _draft("Lee Sample", "Education", "Mesa Community College", "AAS Electronics, 2015", line)["schools"][0]
    assert school["level"] == ""


@pytest.mark.parametrize("line", [x for x in _LEFT if "college" in x.lower()] + ["Some college, no degree"])
@pytest.mark.parametrize("over, level", [
    (["Mesa High School", "High School Diploma, 2015"], "high_school"), (["GED, Rio Salado College, 2015"], "ged")])
def test_a_college_left_takes_nothing_from_a_high_school_finished_before_it(over, level, line):
    assert _draft("Lee Sample", "Education", *over, line)["schools"][0]["level"] == level

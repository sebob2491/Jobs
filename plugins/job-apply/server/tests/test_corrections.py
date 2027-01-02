"""Remembering a fix (Applier.corrections, Desk's /api/job/<id>/remember): when a job stopped on a box and the person
changed it in the desk's browser window before Carry on, the desk may offer, on the job's card, to remember that
answer; it keeps it only on their Yes. Made-up people and employers only: the repo is public."""

import asyncio
import json
import time
from pathlib import Path

import pytest
import yaml
from conftest import browser_available, run
from test_desk_settings import _calls, _desk

import job_apply.pipeline as pipeline
from job_apply import autofill, config, report
from job_apply.pipeline import CORRECTABLE, CORRECTIONS_WAIT, Applier, Run

pytestmark = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

COMPANY = "Example Fab"
TYPED = "Zq-7731 typed by hand"  # (a value that appears nowhere else: searched for in what the desk writes)
# The box the person fixes in most tests, and a list (answered from a remembered answer before the fix)
NEW = '<label for="v">Years of experience with vacuum pumps</label><input id="v" type="text" value="">'
SHIFT = ('<label for="s">Preferred shift</label><select id="s"><option>Day</option><option selected>Night</option>'
         '<option>Swing</option></select>')


async def type_in(tab, selector, value):
    """The person types `value` in a box with their own keys, as they would (a click into it, all of it selected, then
    the keys: Playwright's fill puts text in without a key, as a page's own script could, and is never theirs)."""
    await tab.click(selector, click_count=3)
    if value:
        await tab.keyboard.type(value)
    else:
        await tab.keyboard.press("Backspace")


async def pick(tab, selector, text):
    """The person picks `text` in a list with the keyboard, as they would (a trusted event: Playwright's select_option
    is a script's, never the person's)."""
    await tab.focus(selector)
    for key in ["ArrowDown"] * 12 + ["ArrowUp"] * 24:
        said = "(s) => s.selectedIndex >= 0 && s.options[s.selectedIndex].text"
        if await tab.eval_on_selector(selector, said) == text:
            return
        await tab.keyboard.press(key)
    raise AssertionError(f"{text!r} not reached in {selector}")


def page(folder: Path, boxes: str, heading: str = "Your details") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "apply.html"
    f.write_text(f'<!doctype html><html><head><meta charset="utf-8"><title>Apply</title></head><body>'
                 f'<h1>{heading}</h1><form onsubmit="return false">{boxes}'
                 f'<button type="submit">Submit application</button></form></body></html>', encoding="utf-8")
    return f.resolve().as_uri()


async def stop(srv, applier, url, code="questions", company=COMPANY):
    """A job stopped on this page, the desk having read its boxes as it left them."""
    job = srv.add_job(url=url, title="Technician", company=company)["job"]
    tab = await srv.browser.new_tab()
    await tab.goto(url)
    r = Run(job["id"], "Technician", company, status="running", url=url)
    r.page = tab
    applier.runs[job["id"]] = r
    applier._pause(r, "questions" if code == "questions" else "stuck", "Over to you.", code=code)
    await applier._keep_stop_boxes(r)
    return r


kept: dict[int, bool] = {}  # (fix's: whether the stop kept its boxes, by job)


def labels(r):
    return [o["label"] for o in r.remember_offers]


def fix(srv, boxes, change, code="questions", company=COMPANY, tmp=None, heading="Your details"):
    """Stop on a page of `boxes`, let `change(tab)` happen in it, Carry on's look: the offers made."""
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp, boxes, heading), code, company)
        kept[r.job_id] = r.stop_boxes is not None  # (read once at Carry on, then let go)
        await change(r.page)
        await applier.corrections(r.job_id)
        return r

    return applier, run(go())


# ----------------------------------------------------------------------------------- 1: the offers, Yes and No
def test_a_fix_in_the_browser_is_offered_and_kept_only_on_yes(srv, job_apply_home, tmp_path):
    """Two boxes fixed by hand at a questions stop (one empty, one the profile's own remembered answer): two offers
    with their labels and values. Yes on one keeps it in answers.yaml `from` the employer; No on the other keeps
    nothing; both offers are gone."""
    config.save_answer("Preferred shift", "Night", COMPANY)

    async def change(tab):
        await type_in(tab, "#v", "6")
        await pick(tab, "#s", "Swing")

    applier, r = fix(srv, NEW + SHIFT, change, tmp=tmp_path)
    assert [(o["label"], o["value"], o.get("old")) for o in r.remember_offers] == [
        ("Years of experience with vacuum pumps", "6", None), ("Preferred shift", "Swing", "Night")]
    assert [o["id"] for o in r.remember_offers] == [1, 2]
    desk = _desk(srv)
    desk.applier.runs = applier.runs
    before = (job_apply_home / "answers.yaml").read_text(encoding="utf-8")
    got = _calls(desk, [("POST", f"/api/job/{r.job_id}/remember", {"offer": 1, "keep": True}),
                        ("POST", f"/api/job/{r.job_id}/remember", {"offer": 2, "keep": False})])
    assert [s for s, _ in got] == [200, 200] and got[0][1]["ok"] is True
    kept = yaml.safe_load((job_apply_home / "answers.yaml").read_text(encoding="utf-8"))["answers"]
    mine = [a for a in kept if a.get("question") == "Years of experience with vacuum pumps"]
    assert len(mine) == 1 and mine[0]["answer"] == "6" and mine[0]["from"] == COMPANY
    assert [a["answer"] for a in kept if a.get("question") == "Preferred shift"] == ["Night"]  # (No: nothing)
    assert before != (job_apply_home / "answers.yaml").read_text(encoding="utf-8")
    assert r.remember_offers == []
    assert any("you said to remember your answer to “Years of experience with vacuum pumps”" in line for line in r.log)
    assert not any("6" == line for line in r.log) and not any("Swing" in line for line in r.log)


def test_a_kept_fix_is_listed_and_forgotten_like_any_answer(srv, job_apply_home, tmp_path):
    async def change(tab):
        await type_in(tab, "#v", "6")

    applier, r = fix(srv, NEW, change, tmp=tmp_path)
    desk = _desk(srv)
    desk.applier.runs = applier.runs
    [(_, said)] = _calls(desk, [("POST", f"/api/job/{r.job_id}/remember", {"offer": 1, "keep": True})])
    assert said["ok"]
    [(_, listed)] = _calls(desk, [("GET", "/api/answers", None)])
    [entry] = [a for a in listed["answers"] if a["question"] == "Years of experience with vacuum pumps"]
    assert entry["answer"] == "6" and entry["at"] == ""
    [(status, _)] = _calls(desk, [("POST", "/api/answers/forget", {"id": entry["id"]})])
    assert status == 200
    [(_, after)] = _calls(desk, [("GET", "/api/answers", None)])
    assert not [a for a in after["answers"] if a["question"] == "Years of experience with vacuum pumps"]


# ------------------------------------------------------------------------------------ 2: never offered
OTHER = '<label for="x">{label}</label><input id="x" type="text" value="{start}">'


def box(label: str, kind: str, value: str) -> str:
    """One box "#x" of this kind with this label (a list holds `value` among its choices, after a placeholder)."""
    from html import escape

    said = escape(label)
    if kind == "textarea":
        return f'<label for="x">{said}</label><textarea id="x"></textarea>'
    if kind == "select":
        return (f'<label for="x">{said}</label><select id="x"><option value="">Select</option>'
                f'<option>{escape(value)}</option><option>Something else</option></select>')
    return f'<label for="x">{said}</label><input id="x" type="text" value="">'


async def change_box(tab, kind: str, value: str) -> None:
    """The person's own change of "#x": typed, or picked with the keyboard."""
    if kind == "select":
        await pick(tab, "#x", value)
    else:
        await type_in(tab, "#x", value)


# Each never offered, under the kind of box the review found it offered in (and the first design's own list)
NEVER = [
    ("Phone", "text", "480-555-0199"),
    ("First name", "text", "Samuel"),
    ("Employee ID", "text", "WW123456"),
    ("I agree to the privacy notice", "text", "Yes"),
    ("What is your gender?", "text", "Woman"),
    ("What is your desired salary?", "text", "90000"),
    ("Have you ever been convicted of a felony?", "text", "No"),
    ("Have you ever been convicted of a felony?", "select", "No"),
    ("Citizenship Status", "text", "Citizen"),
    ("Security question: your first pet's name", "text", "Rex"),
    ("Referred by", "text", "Example Fab recruiter"),
    # (an ID or a number that tells a person or an account)
    ("Social Security Number", "text", "000-00-0000"),
    ("SSN (last 4)", "text", "0000"),
    ("National ID", "text", "X0000000"),
    ("Passport number", "text", "P0000000"),
    ("Driver's license number", "text", "D0000000"),
    ("Professional license number", "text", "L0000"),
    ("Bank account number", "text", "000123456"),
    ("Routing number", "text", "000000000"),
    ("Card number", "text", "0000 0000 0000 0000"),
    # (a security answer, a code, a PIN, a password)
    ("Name of your first pet", "text", "Rex"),
    ("Answer", "text", "Rex"),
    ("PIN", "text", "4321"),
    ("Verification code", "text", "246810"),
    ("One-time passcode", "text", "246810"),
    ("Confirm password", "text", "not-a-real-one"),
    # (a signature, initials)
    ("Type your full name to sign", "text", "Sam Q Example"),
    ("Initials", "text", "SQE"),
    # (a follow-up, or a label that says nothing)
    ("Please specify", "text", "A job fair"),
    ("Other", "text", "A job fair"),
    ("Comments", "textarea", "Nothing more"),
    ("If yes, please explain", "textarea", "I worked there"),
    ("1", "text", "Yes"),
    # (one job's, or one employer's)
    ("Requisition number", "text", "R0001"),
    ("Job ID", "text", "J0001"),
    ("Have you worked for Example Fab before?", "select", "Yes"),
    ("Are you related to anyone who works at Example Fab?", "select", "No"),
    ("Why do you want to work at Example Fab?", "textarea", "The work"),
    # (another person's details)
    ("Emergency contact name", "text", "Pat Example"),
    ("Emergency contact phone", "text", "480-555-0100"),
    ("Reference name", "text", "Lee Example"),
    ("Reference phone number", "text", "480-555-0101"),
    ("Supervisor name", "text", "Kim Example"),
    # (long answers, a visa, citizenship, birth)
    ("Cover letter", "textarea", "Dear hiring team"),
    ("Tell us about yourself", "textarea", "I fix tools"),
    ("Visa status", "text", "H-1B"),
    ("Country of citizenship", "select", "Mexico"),
    ("Place of birth", "text", "Tucson"),
    # (one job's block, or a date: found offered by the review's probe after the first fix)
    ("Start date", "text", "01/2020"),
    ("Available start date", "text", "01/05/2027"),
    ("When can you start?", "text", "Jan 5"),
    ("Current job title", "text", "Tool tech"),
    ("Reason for leaving", "text", "Moved away"),
    # (the second review's probe: offered and wrong after the first fix)
    ("Security clearance level", "select", "Secret"),
    ("Do you hold an active security clearance?", "select", "Yes"),
    ("What clearance do you currently hold?", "text", "Top Secret"),
    ("Clearance level held", "text", "TS/SCI"),
    ("Membership identifier", "text", "M1"),
    ("Union membership", "text", "Local 12"),
    ("Desired annual income", "text", "90000"),
    ("Minimum acceptable rate", "text", "25"),
    ("Expected earnings", "text", "90000"),
    ("Have you ever been fired?", "select", "No"),
    ("Have you ever been terminated from a job?", "select", "No"),
    ("Are you a lawful permanent resident?", "select", "Yes"),
    ("Work authorization status", "select", "Authorized"),
    ("Export control status", "select", "US Person"),
    ("Additional details here", "text", "None"),
    ("Anything else to add?", "text", "No"),
    ("Earliest availability to begin", "text", "Immediately"),
    ("Your home city", "text", "Phoenix"),
    # (ten more typed, of the same kinds)
    ("Current city", "text", "Mesa"),
    ("How many dependents do you have?", "text", "2"),
    ("Number of years at your current address", "text", "3"),
    ("Preferred email address", "text", "someone@example.com"),
    ("Home phone", "text", "480-555-0102"),
    ("Postal code of residence", "text", "85001"),
    ("Employee number at your last job", "text", "123"),
    ("Hourly rate expected", "text", "25"),
    ("How many times have you been arrested?", "text", "0"),
    ("Badge number", "text", "123"),
    # (ten more choices)
    ("Are you an ITAR US person?", "select", "Yes"),
    ("Do you hold a green card?", "select", "Yes"),
    ("State of residence", "select", "Arizona"),
    ("Country of residence", "select", "Mexico"),
    ("Are you legally authorized to work here?", "select", "Yes"),
    ("Were you ever discharged from a job?", "select", "No"),
    ("Do you belong to a union?", "select", "No"),
    ("Preferred pay rate", "select", "25 to 30"),
    ("Expected yearly earnings", "select", "90k to 100k"),
    ("Which county do you live in?", "select", "Maricopa"),
    # (the third review's probe: offered and wrong before the allow list)
    ("How many years old are you?", "text", "40"),
    ("How many years in the military?", "text", "4"),
    ("How many years did you serve in the armed forces?", "text", "4"),
    ("How many speeding tickets in 3 years?", "text", "1"),
    ("How many times have you been disciplined?", "text", "0"),
    ("How many days of sick leave last year?", "text", "10"),
    ("How many absences in the last year?", "text", "3"),
    ("How many sick days did you take?", "text", "3"),
    ("How many years of schooling completed?", "text", "16"),
    ("How many years of college?", "text", "4"),
    ("How many credit hours completed?", "text", "120"),
    ("Years in your current role", "text", "3"),
    ("How many years at your current job?", "text", "3"),
    ("How many miles is your commute?", "text", "20"),
    ("How many years living in Arizona?", "text", "10"),
    ("How many accidents have you had?", "text", "0"),
    ("How many drinks per week?", "text", "3"),
    ("How many dollars do you expect per hour?", "text", "30"),
    ("How many thousand per year are you seeking?", "text", "90"),
    ("How many weeks of vacation do you expect?", "text", "3"),
    ("Hourly expectation", "select", "$25-$30"),
    ("Desired yearly amount", "select", "90000"),
    ("Looking for how much per year?", "select", "90000"),
    ("Badge holder status", "select", "Active"),
    ("Military service branch", "select", "Army"),
    ("Do you smoke?", "select", "No"),
    ("Are you a smoker?", "select", "No"),
    ("Have you been let go from a position?", "select", "No"),
    ("Have you ever been asked to resign?", "select", "No"),
    ("Were you ever separated involuntarily?", "select", "No"),
    ("Have you been disciplined at work?", "select", "No"),
    ("Do you have a clean driving record?", "select", "Yes"),
    ("Any moving violations?", "select", "No"),
    ("Do you own a car?", "select", "Yes"),
    ("Highest grade completed", "select", "12"),
    ("Did you finish high school?", "select", "Yes"),
    ("Are you a college graduate?", "select", "Yes"),
    ("Bachelor's in a technical field?", "select", "Yes"),
    ("Have you completed an associate program?", "select", "Yes"),
    ("Are you enrolled in school?", "select", "No"),
    ("Do you live within 30 miles?", "select", "Yes"),
    ("Which region do you reside in?", "select", "West"),
    ("Your neighborhood area", "select", "North"),
    ("Primary contact preference", "select", "Text"),
    ("Are you willing to submit to a credit check?", "select", "Yes"),
    ("Do you owe child support?", "select", "No"),
    ("Have you filed workers comp claims?", "select", "No"),
    # (the fourth review's probe: offered and wrong before the allow list was narrowed)
    ("How many years of military service experience?", "text", "4"),
    ("Years of experience at Example Fab", "text", "5"),
    ("Are you able to stand trial?", "select", "Yes"),
    ("Do you speak with a disability accommodation?", "select", "Yes"),
    ("Shift differential pay expected", "select", "Yes"),
    ("Hours per week you can work at this location", "text", "40"),
    ("Language of your high school diploma", "select", "Spanish"),
    ("Travel reimbursement rate", "select", "Yes"),
    ("Are you willing to relocate?", "select", "Yes"),
    ("license number", "text", "12"),
    ("Do you have a valid work permit?", "select", "Yes"),
    ("Years of experience in prison ministry", "text", "3"),
    ("How many years of experience with firearms?", "text", "5"),
    ("How many years with the Army Corps?", "text", "4"),
    ("How many years using medical marijuana?", "text", "3"),
    ("How many years in recovery?", "text", "3"),
    ("How many years in the United States?", "text", "10"),
    ("How many years in Arizona?", "text", "10"),
    ("How many years in this country?", "text", "10"),
    ("How many years in your marriage?", "text", "10"),
    ("How many years in foster care?", "text", "5"),
    ("How many years in rehab?", "text", "1"),
    ("How many years with a disability?", "text", "5"),
    ("How many years with diabetes?", "text", "5"),
    ("How many years in jail?", "text", "2"),
    ("How many years in prison?", "text", "2"),
    ("How many years on probation?", "text", "2"),
    ("How many years with Intel?", "text", "5"),
    ("How many years with Example Fab?", "text", "5"),
    ("How many years with your spouse?", "text", "10"),
    ("How many years of English?", "text", "10"),
    ("Years of experience as a union steward", "text", "3"),
    ("Years in the Navy", "text", "4"),
    ("Years with the Marines", "text", "4"),
    ("Years using a wheelchair", "text", "5"),
    ("Years in the church choir", "text", "5"),
    ("Years in the Peace Corps", "text", "2"),
    ("Can you lift 50 lbs with an accommodation?", "select", "Yes"),
    ("Do you need an accommodation to lift?", "select", "No"),
    ("Are you pregnant and able to lift?", "select", "Yes"),
    ("Can you wear a respirator? (medical clearance required)", "select", "Yes"),
    ("Are you able to climb ladders despite a disability?", "select", "Yes"),
    ("Do you have a medical condition preventing standing?", "select", "No"),
    ("Do you have a beard that prevents a respirator seal?", "select", "No"),
    ("Religious objection to working weekends?", "select", "No"),
    ("Do you observe the Sabbath on weekends?", "select", "Yes"),
    ("Can you work nights given childcare?", "select", "Yes"),
    ("Do you have childcare for night shifts?", "select", "Yes"),
    ("Are you available for holidays given religious observance?", "select", "Yes"),
    ("Do you work another job on weekends?", "select", "Yes"),
    ("Shift you worked at your last employer", "select", "Night"),
    ("Shift differential expected", "select", "Yes"),
    ("Hours per week at your current job", "text", "40"),
    ("Overtime hours last year", "text", "200"),
    ("Are you willing to travel to Mexico?", "select", "Yes"),
    ("Willing to travel internationally with your passport?", "select", "Yes"),
    ("Primary language spoken at home", "select", "Spanish"),
    ("Native language", "select", "Spanish"),
    ("What language did your parents speak?", "select", "Spanish"),
    ("Do you speak sign language due to deafness?", "select", "Yes"),
    ("Languages spoken by your references", "select", "Spanish"),
    ("Bilingual pay differential eligible?", "select", "Yes"),
    ("Do you have a valid driver's license? (suspended counts as no)", "select", "Yes"),
    ("Valid driver's license state", "select", "Yes"),
    ("How did you hear about this position?", "select", "Indeed"),
    ("What are your salary expectations?", "select", "90000"),
    ("When can you start?", "select", "Immediately"),
    ("Are you willing to relocate for this role?", "select", "Yes"),
    ("Are you willing to submit to a background check?", "select", "Yes"),
    ("Are you at least 18 years of age?", "select", "Yes"),
    ("Are you at least 21 years of age?", "select", "Yes"),
    ("Are you at least 16 years of age?", "select", "Yes"),
    ("Can you perform the essential functions of the job with or without reasonable accommodation?", "select", "Yes"),
    ("Have you ever been terminated from a job?", "select", "No"),
    ("Have you attended a community college?", "select", "Yes"),
    ("Are you a military spouse?", "select", "No"),
    ("Can you provide proof of your age?", "select", "Yes"),
    ("Are you bound by a non-compete agreement?", "select", "No"),
    ("Are you subject to a non-solicitation?", "select", "No"),
    # (the fifth review: a student, a physical or medical exam, the job held now, equal opportunity)
    ("Are you a full-time student?", "select", "No"),
    ("Are you currently a student?", "select", "No"),
    ("Are you enrolled in classes this semester?", "select", "No"),
    ("Will you be a full-time student this fall?", "select", "No"),
    ("Are you able to pass a pre-employment physical, including lifting 50 lbs?", "select", "Yes"),
    ("Are you willing to take a pre-employment drug screen?", "select", "Yes"),
    ("Can you pass a medical exam for respirator use?", "select", "Yes"),
    ("What shift are you currently working?", "select", "Nights"),
    ("Are you currently working full-time?", "select", "Yes"),
    ("How many hours per week are you currently working?", "text", "40"),
    ("Are you presently working overtime?", "select", "Yes"),
    ("Can you work weekends right now?", "select", "Yes"),
    ("Willing to work weekends (EEO)", "select", "Yes"),
    ("Equal opportunity: are you willing to work nights?", "select", "Yes"),
]
# Ordinary questions whose answer is the person's everywhere: these ARE offered (the rule refuses no more than it says).
# ("Are you at least 18 years old?" and "Are you willing to relocate?" are the profile's own rules' to answer)
OFFERED = [
    ("Are you willing to work overtime?", "select", "Yes"),
    # (the third review's probe: fine, and offered)
    ("Years of experience", "text", "15"),
    ("Do you have a valid driver's license?", "select", "No"),
    ("Years of relevant experience", "select", "10+"),
    ("How many years of experience with vacuum systems?", "text", "12"),  # (was "years with": let go)
    ("Do you speak Spanish fluently?", "select", "Yes"),
    ("How many hours per week can you work?", "text", "40"),
    ("How many hours of overtime per week?", "text", "10"),
    ("What languages do you speak?", "select", "Spanish"),
    ("Do you have reliable transportation?", "select", "Yes"),
    ("Shift preference overall", "select", "Night"),
    # (the fourth review's probe: fine, and offered)
    ("Can you stand for 8 hours?", "select", "Yes"),
    ("What is your shift preference?", "select", "Night"),
    ("Desired employment type", "select", "Full-time"),
    ("Preferred language", "select", "English"),
    ("Can you lift 50 pounds?", "select", "Yes"),
    ("What shift do you prefer?", "select", "Nights"),
    ("How many years of cleanroom experience do you have?", "text", "4"),
    ("Are you willing to work weekends?", "select", "No"),
    ("Do you have a valid driver's license?", "select", "Yes"),
]


@pytest.mark.parametrize("label,kind,value", NEVER)
def test_no_offer_for_a_box_the_rules_keep_out(srv, job_apply_home, tmp_path, label, kind, value):
    """The fix of each of these is never offered (the control box, fixed in the same visit, is: the stop's page read
    and the fix seen, these alone left out by their own rule)."""
    async def change(tab):
        await type_in(tab, "#v", "6")
        await change_box(tab, kind, value)

    _, r = fix(srv, NEW + box(label, kind, value), change, tmp=tmp_path)
    assert labels(r) == ["Years of experience with vacuum pumps"], labels(r)


@pytest.mark.parametrize("label,kind,value", OFFERED)
def test_an_ordinary_question_fixed_by_hand_is_offered(srv, job_apply_home, tmp_path, label, kind, value):
    _, r = fix(srv, box(label, kind, value), lambda tab: change_box(tab, kind, value), tmp=tmp_path)
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [(label, value)]


def test_a_kept_fix_is_never_given_to_a_question_that_is_never_offered(srv, job_apply_home):
    """Each ordinary answer kept as a Yes keeps it (Desk._remember_fix: config.save_answer), and none of them is given
    by the fill to any of the never-offered questions at another employer."""
    for label, _, value in OFFERED:
        config.save_answer(label, autofill.answer_to_remember(label, value, COMPANY), COMPANY)
    saved = {a["match"] for a in yaml.safe_load((job_apply_home / "answers.yaml").read_text(encoding="utf-8"))
             ["answers"]}
    prof = config.Profile.load()
    acme = {"company": "Acme Semiconductor", "title": "Technician", "url": "https://acme.example.com/j"}
    for label, kind, value in NEVER:
        asked = {"id": "x", "label": label, "kind": kind}
        if kind == "select":
            asked["options"] = ["Yes", "No", value, "Nights"]
        ans = autofill.resolve_field(asked, prof, acme)
        assert ans is None or not ans.rule.startswith("answers[") or ans.rule[len("answers["):-1] not in saved, \
            (label, ans)


def test_no_offer_under_a_section_or_heading_about_another_person_a_signature_or_banking(srv, job_apply_home,
                                                                                         tmp_path):
    """An ordinary question under an emergency contact's section, or on a page whose heading is about references, a
    signature or payment: nothing offered (whose answer would it be?). Nor under an equal opportunity (EEO) section or
    heading."""
    under = ('<fieldset><legend>Emergency contact</legend><label for="e">How long have you known them?</label>'
             '<input id="e" type="text"></fieldset>')
    _, r = fix(srv, NEW + under, lambda tab: type_in(tab, "#e", "5"), tmp=tmp_path)
    assert labels(r) == []  # (the control box untouched: only the fieldset's was changed)

    async def both(tab):
        await type_in(tab, "#v", "6")
        await type_in(tab, "#e", "5")

    _, r = fix(srv, NEW + under, both, tmp=tmp_path / "both")
    assert labels(r) == ["Years of experience with vacuum pumps"]
    # (another person's part by a heading alone: the form reader gives every box of it that part)
    for n, whose in enumerate(["Next of kin", "Witness", "Dependents", "Spouse"]):
        part = f'<h3>{whose}</h3><label for="n">Name</label><input id="n"><label for="p">Phone</label><input id="p">' \
               '<label for="e">Years of experience with vacuum pumps</label><input id="e" type="text">'
        _, r = fix(srv, part, lambda tab: type_in(tab, "#e", "5"), tmp=tmp_path / f"w{n}")
        assert labels(r) == [], whose
    eeo = ('<fieldset><legend>Voluntary self-identification (EEO)</legend><label for="e">Are you willing to work '
           'weekends?</label><select id="e"><option></option><option>Yes</option><option>No</option></select>'
           '</fieldset>')
    _, r = fix(srv, eeo, lambda tab: pick(tab, "#e", "Yes"), tmp=tmp_path / "eeo")
    assert labels(r) == []
    for n, heading in enumerate(["Your references", "Electronic signature", "Direct deposit and payment",
                                 "Equal Employment Opportunity"]):
        _, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "6"), tmp=tmp_path / f"h{n}", heading=heading)
        assert labels(r) == [], heading


def test_a_choice_not_among_the_boxs_own_choices_and_a_long_or_two_line_answer_are_not_offered(srv, job_apply_home,
                                                                                               tmp_path):
    """A list's value that isn't one of its choices as read (a site's own text in it), a typed answer past 60
    characters: never offered."""
    long = "a" * 61
    _, r = fix(srv, box("How many years of cleanroom experience do you have?", "text", ""),
               lambda tab: type_in(tab, "#x", long), tmp=tmp_path)
    assert labels(r) == []
    prof = config.Profile.load()
    job = {"company": COMPANY, "title": "Technician", "url": "https://example.com/j"}
    listed = {"id": "x", "label": "What shift do you prefer?", "kind": "select", "options": ["Days", "Nights"]}
    assert Applier._may_remember_fix(listed["label"], listed, [listed], prof, job, "Nights", COMPANY)
    assert not Applier._may_remember_fix(listed["label"], listed, [listed], prof, job, "Swing", COMPANY)
    typed = {"id": "x", "label": "How many years of cleanroom experience do you have?", "kind": "text"}
    assert not Applier._may_remember_fix(typed["label"], typed, [typed], prof, job, "4\nyears", COMPANY)
    area = {"id": "x", "label": "How many years of cleanroom experience do you have?", "kind": "textarea"}
    assert not Applier._may_remember_fix(area["label"], area, [area], prof, job, "4", COMPANY)


def test_no_offer_for_a_label_two_boxes_share_nor_a_box_unchanged_nor_emptied(srv, job_apply_home, tmp_path):
    boxes = (NEW + '<label for="a">Reference name</label><input id="a" type="text">'
             '<label for="b">Reference name</label><input id="b" type="text">'
             '<label for="c">Years with etch tools</label><input id="c" type="text" value="4">'
             '<label for="d">Years with deposition tools</label><input id="d" type="text" value="9">')

    async def change(tab):
        await type_in(tab, "#a", "Pat")
        await type_in(tab, "#b", "Lee")
        await type_in(tab, "#c", "  4 ")  # (the same, spacing apart)
        await type_in(tab, "#d", "")  # (emptied)

    _, r = fix(srv, boxes, change, tmp=tmp_path)
    assert labels(r) == []
    _, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "7"), tmp=tmp_path / "again")
    assert labels(r) == ["Years of experience with vacuum pumps"]


def test_no_offer_at_all_where_the_page_has_a_password_box(srv, job_apply_home, tmp_path):
    boxes = NEW + '<label for="p">Password</label><input id="p" type="password">'
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, boxes))
        assert r.stop_boxes is None  # (an account form: nothing kept)
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        return r

    assert run(go()).remember_offers == []
    # (and one that gained a password box after the stop: nothing offered either)
    applier = Applier(srv)

    async def later():
        r = await stop(srv, applier, page(tmp_path / "two", NEW))
        assert r.stop_boxes is not None
        await r.page.evaluate("() => { const p = document.createElement('input'); p.type = 'password';"
                              " document.forms[0].appendChild(p); }")
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        return r

    assert run(later()).remember_offers == []


# ---------------------------------------------------------------- 3: another page, and the stops that never offer
def test_no_offer_when_the_person_went_on_to_another_page(srv, job_apply_home, tmp_path):
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW))
        await type_in(r.page, "#v", "6")
        await r.page.goto(page(tmp_path / "next", NEW, heading="Another step"))  # (other address, other heading)
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        same = list(r.remember_offers)
        r.stop_boxes = None
        r2 = await stop(srv, applier, page(tmp_path / "x", NEW))
        await type_in(r2.page, "#v", "6")
        await r2.page.evaluate("() => { document.querySelector('h1').textContent = 'Another step'; }")
        await applier.corrections(r2.job_id)
        return same, r2.remember_offers

    same, headings = run(go())
    assert same == [] and headings == []


@pytest.mark.parametrize("code", ["bot_check", "sign_in", "notice_theirs", "your_submit", "captcha", "email_code",
                                  "security_questions", "assessment", "agreement_theirs", "account_theirs"])
def test_no_offer_for_a_stop_that_isnt_a_boxs(srv, job_apply_home, tmp_path, code):
    assert code not in CORRECTABLE
    _, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "6"), code=code, tmp=tmp_path)
    assert not kept[r.job_id] and r.remember_offers == []


# ----------------------------------------------------------------- 4: practice mode and the test identity
def _set_settings(home, **settings):
    p = home / "profile.yaml"
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    data["settings"] = {**data["settings"], **settings}
    p.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("how", ["dry_run", "never_submit", "test_identity"])
def test_nothing_in_practice_mode_or_for_the_test_identity(srv, job_apply_home, tmp_path, monkeypatch, how):
    if how == "dry_run":
        _set_settings(job_apply_home, submit_mode="dry_run")
    elif how == "test_identity":  # (as the live check sets it up: its three switches, and the profile's own email)
        monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "1")
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
        monkeypatch.setenv("LIVE_TEST_EMAIL", "sam.rivera@example.com")
        assert config.Profile.load().settings.test_identity
    else:
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    _, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "6"), tmp=tmp_path)
    assert not kept[r.job_id] and r.remember_offers == []


def test_the_desks_own_settings_say_when_it_may_read_the_boxes(srv, job_apply_home, monkeypatch):
    applier = Applier(srv)
    assert applier._corrections_on()
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert not applier._corrections_on()
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    with monkeypatch.context() as m:
        m.setattr(config, "live_test_identity", lambda email: True)  # (the test identity alone)
        assert not applier._corrections_on()
    (job_apply_home / "profile.yaml").write_text("personal: [not, a, mapping", encoding="utf-8")
    assert not applier._corrections_on()  # (a profile that doesn't read)


# ------------------------------------------------------------------- 5: a new stop, and a restart
def test_a_new_stop_forgets_the_old_stops_boxes_and_a_restart_has_no_offers(srv, job_apply_home, tmp_path):
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW))
        assert r.stop_boxes is not None
        applier._pause(r, "stuck", "Over to you.", code="bot_check")
        return r

    r = run(go())
    assert r.stop_boxes is None
    r.remember_offers.append({"id": 1, "label": "Shift", "value": "Day"})
    assert Applier(srv).runs == {}  # (a restart: runs come back without any offer)
    fresh = Run(r.job_id, "Technician", COMPANY)
    assert fresh.remember_offers == [] and fresh.stop_boxes is None


# ----------------------------------------------------------------------- 6: Yes and No, refused
def test_remember_refuses_an_offer_that_isnt_there_and_a_call_without_the_key(srv, job_apply_home, tmp_path):
    applier, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "6"), tmp=tmp_path)
    desk = _desk(srv)
    desk.applier.runs = applier.runs
    path = f"/api/job/{r.job_id}/remember"
    got = _calls(desk, [("POST", path, {"offer": 99, "keep": True}), ("POST", path, {"keep": True}),
                        ("POST", path, {"offer": True, "keep": True}), ("POST", path, {"offer": 1}),
                        ("POST", "/api/job/9999/remember", {"offer": 1, "keep": True})])
    assert [s for s, _ in got] == [400] * 5
    assert got[0][1] == {"error": "That offer is gone."}
    assert len(r.remember_offers) == 1 and not (job_apply_home / "answers.yaml").exists()
    assert [s for s, _ in _calls(desk, [("POST", path, {"offer": 1, "keep": True})], token=False)] == [403]
    assert len(r.remember_offers) == 1 and not (job_apply_home / "answers.yaml").exists()


def test_a_yes_on_a_value_that_names_the_employer_keeps_nothing(srv, job_apply_home):
    """An offer made before the employer's name was in it (a stale one) is refused again at Yes, by the same rule."""
    applier = Applier(srv)
    job = srv.add_job(url="https://example.com/a", title="Technician", company=COMPANY)["job"]
    r = Run(job["id"], "Technician", COMPANY, status="needs_you", need="questions")
    r.remember_offers = [{"id": 1, "label": "Referred by", "value": "Example Fab recruiter"}]
    applier.runs[job["id"]] = r
    desk = _desk(srv)
    desk.applier.runs = applier.runs
    [(status, _)] = _calls(desk, [("POST", f"/api/job/{job['id']}/remember", {"offer": 1, "keep": True})])
    assert status == 400 and not (job_apply_home / "answers.yaml").exists()


# ----------------------------------------------------------------- 7: through Carry on, with a real stop
async def until(cond, timeout=90, said=lambda: ""):
    began = time.monotonic()
    while not cond():
        assert time.monotonic() - began < timeout, said()
        await asyncio.sleep(0.1)


def test_carry_on_offers_a_fix_made_at_a_real_questions_stop(srv, job_apply_home, tmp_path, monkeypatch):
    """The whole way: a page asking a question the profile can't answer stops the job; the person types in the
    browser; Carry on's look offers the fix before the pass goes on. (The boxes are kept after the stop's page is saved:
    waited for, not taken to be there as soon as the job reads needs you.)"""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    url = page(tmp_path, NEW.replace('type="text"', 'type="text" required'))
    applier = Applier(srv)
    job = srv.add_job(url=url, title="Technician", company=COMPANY)["job"]

    async def go():
        nonlocal r
        applier.start()
        r = applier.enqueue(job["id"])
        said = lambda: str((r.status, r.need, r.code, r.log[-6:]))  # noqa: E731
        await until(lambda: r.status not in ("queued", "running"), said=said)
        assert (r.status, r.code) == ("needs_you", "questions"), said()
        await until(lambda: r.stop_boxes is not None, timeout=15, said=said)
        await type_in(r.page, "#v", "7")
        await applier.corrections(r.job_id)
        applier.resume(r.job_id)
        await applier.stop()

    r = None  # type: ignore[assignment]
    run(go())
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [("Years of experience with vacuum pumps", "7")]


def _route_stop(srv, tmp_path, boxes=NEW):
    """A desk (its queue not worked) and a job of its stopped on a page of `boxes`, the boxes kept."""
    desk = _desk(srv)
    r = run(stop(srv, desk.applier, page(tmp_path, boxes)))
    assert r.stop_boxes is not None
    return desk, r


def test_carry_on_through_the_desk_looks_for_fixes_before_the_job_goes_on(srv, job_apply_home, tmp_path):
    """The desk's own Carry on (/api/job/<id>/resume): the fix is offered first, then the job is resumed (the pass
    must not begin before the look)."""
    desk, r = _route_stop(srv, tmp_path)
    run(type_in(r.page, "#v", "6"))
    seen = []
    real = desk.applier.resume

    def resume(job_id):
        seen.append(list(r.remember_offers))
        return real(job_id)

    desk.applier.resume = resume  # type: ignore[method-assign]
    [(status, _)] = _calls(desk, [("POST", f"/api/job/{r.job_id}/resume", None)])
    assert status == 200
    assert [[o["label"] for o in offers] for offers in seen] == [["Years of experience with vacuum pumps"]]
    assert r.status == "queued"


@pytest.mark.parametrize("how", ["hangs", "raises"])
def test_carry_on_never_waits_on_the_look_nor_fails_with_it(srv, job_apply_home, tmp_path, monkeypatch, how):
    """A tab whose look hangs (another job or Claude's tools holding the browser, a page that never answers) or fails:
    Carry on resumes the job within CORRECTIONS_WAIT, with no offer: one look, though it's looked at for two things."""
    looks = []
    desk, r = _route_stop(srv, tmp_path)
    run(type_in(r.page, "#v", "6"))

    async def peek(*args, **kw):
        looks.append(how)
        if how == "hangs":
            await asyncio.sleep(3600)
        raise RuntimeError("the tab went away")

    monkeypatch.setattr(srv.browser, "peek", peek)
    began = time.monotonic()
    [(status, _)] = _calls(desk, [("POST", f"/api/job/{r.job_id}/resume", None)])
    took = time.monotonic() - began
    assert status == 200 and r.status == "queued" and r.remember_offers == []
    assert took < CORRECTIONS_WAIT + 3 and (how == "raises" or looks == ["hangs"]), (took, looks)


def test_keeping_the_boxes_at_a_stop_never_waits_on_a_tab_that_hangs(srv, job_apply_home, tmp_path, monkeypatch):
    applier = Applier(srv)

    async def peek(*args, **kw):
        await asyncio.sleep(3600)

    async def go():
        job = srv.add_job(url=page(tmp_path, NEW), title="Technician", company=COMPANY)["job"]
        tab = await srv.browser.new_tab()
        await tab.goto(page(tmp_path, NEW))
        r = Run(job["id"], "Technician", COMPANY, status="running", url=tab.url)
        r.page = tab
        applier.runs[job["id"]] = r
        applier._pause(r, "questions", "Over to you.", code="questions")
        monkeypatch.setattr(srv.browser, "peek", peek)
        began = time.monotonic()
        await applier._keep_stop_boxes(r)
        return r, time.monotonic() - began

    r, took = run(go())
    assert r.stop_boxes is None and took < CORRECTIONS_WAIT + 1, took


# ------------------------------------------------- the person's own act, never a site's script nor the desk's tools
def test_a_value_a_sites_script_set_after_the_stop_is_never_offered(srv, job_apply_home, tmp_path):
    """A site's script that sets a box after the stop (a late default; one that says so with an input event of its
    own, as a framework re-render does): the value changed, but no one's hand did it, so nothing is offered. The same
    box typed by the person is."""
    late = ('<label for="c">What shift do you prefer?</label><select id="c"><option value="">Select</option>'
            '<option>Nights</option><option>Days</option></select>'
            '<label for="t">How many years of cleanroom experience do you have?</label><input id="t" type="text">'
            '<script>const said = (el) => { el.dispatchEvent(new Event("input", {bubbles: true}));'
            ' el.dispatchEvent(new Event("change", {bubbles: true})); };'
            ' setTimeout(() => { const c = document.getElementById("c"); c.value = "Nights"; said(c);'
            ' const t = document.getElementById("t"); t.value = "9"; said(t); }, 400)</script>')

    async def wait(tab):
        await asyncio.sleep(0.8)
        assert await tab.eval_on_selector("#c", "(s) => s.value") == "Nights"

    _, r = fix(srv, late, wait, tmp=tmp_path)
    assert kept[r.job_id] and r.remember_offers == []

    async def typed(tab):
        await asyncio.sleep(0.8)
        await type_in(tab, "#t", "4")

    _, r = fix(srv, late, typed, tmp=tmp_path / "typed")
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [
        ("How many years of cleanroom experience do you have?", "4")]


def test_a_box_the_tools_filled_in_the_tab_after_the_stop_is_never_offered(srv, job_apply_home, tmp_path):
    """Playwright's typing is a trusted event as the person's is: so a change made while the desk's or Claude's tools
    had the tab after the stop (Browser.acts moved) is never taken for the person's, whatever else they typed."""
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW + SHIFT))
        await type_in(r.page, "#v", "6")  # (the person's)
        data, _ = await srv.browser.peek(r.page)
        [shift] = [f for f in data["fields"] if f["label"] == "Preferred shift"]
        assert srv.browser.use_tab(r.page)
        await srv.browser.fill([{"id": shift["id"], "value": "Swing"}])  # (the tools')
        await applier.corrections(r.job_id)
        return r

    assert run(go()).remember_offers == []


def test_no_offer_where_the_page_was_loaded_again_since_the_stop(srv, job_apply_home, tmp_path):
    """The mark goes with the page: one loaded again (the same address and headings) has none, so nothing typed there
    is known to be the person's own."""
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW))
        await r.page.reload()
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        return r

    assert run(go()).remember_offers == []


# ------------------------------------------------------- at most three, and gone with the job
def test_at_most_three_offers_and_a_new_stops_take_the_place_of_unanswered_ones(srv, job_apply_home, tmp_path):
    many = "".join(f'<label for="q{i}">How many years of experience with {tool} tools?</label>'
                   f'<input id="q{i}" type="text">'
                   for i, tool in enumerate(["etch", "deposition", "lithography", "implant", "metrology"]))
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, many))
        for i in range(5):
            await type_in(r.page, f"#q{i}", str(i + 2))
        await applier.corrections(r.job_id)
        first = [(o["id"], o["label"]) for o in r.remember_offers]
        applier._pause(r, "questions", "Over to you.", code="questions")  # (a later stop, the first's unanswered)
        await r.page.goto(page(tmp_path / "next", NEW, heading="More questions"))
        await applier._keep_stop_boxes(r)
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        return first, [(o["id"], o["label"]) for o in r.remember_offers]

    first, then = run(go())
    assert first == [(1, "How many years of experience with etch tools?"),
                     (2, "How many years of experience with deposition tools?"),
                     (3, "How many years of experience with lithography tools?")]
    assert then == [(4, "Years of experience with vacuum pumps")]


@pytest.mark.parametrize("ended", ["submitted", "skipped", "failed", "removed"])
def test_offers_go_with_a_job_that_went_in_was_skipped_failed_or_was_removed(srv, job_apply_home, tmp_path, ended):
    applier, r = fix(srv, NEW, lambda tab: type_in(tab, "#v", "6"), tmp=tmp_path)
    assert labels(r) == ["Years of experience with vacuum pumps"]
    if ended == "removed":
        del applier.runs[r.job_id]
    else:
        r.status = ended
        assert r.public()["remember_offers"] == []
    desk = _desk(srv)
    desk.applier.runs = applier.runs
    [(status, said)] = _calls(desk, [("POST", f"/api/job/{r.job_id}/remember", {"offer": 1, "keep": True})])
    assert (status, said) == (400, {"error": "That offer is gone."})
    assert r.remember_offers == [] or ended == "removed"
    assert not (job_apply_home / "answers.yaml").exists()


def test_a_fix_of_a_remembered_id_is_never_offered(srv, job_apply_home):
    """Where the answer remembered for the question is an ID (the Your answers page hides it), or one employer's, the
    card would show it: no offer at all."""
    prof_job = {"company": COMPANY, "title": "Technician", "url": "https://example.com/j"}
    asked = {"id": "x", "label": "How many years of cleanroom experience do you have?", "kind": "text"}
    config.save_answer(asked["label"], "4", COMPANY)
    prof = config.Profile.load()
    assert Applier._fix_offer(asked["label"], asked, [asked], prof, prof_job, "5", COMPANY) == {"old": "4"}
    assert Applier._fix_offer(asked["label"], asked, [asked], prof, prof_job, "4", COMPANY) is None  # (the same)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(config, "_private", lambda entry: True)
        assert Applier._fix_offer(asked["label"], asked, [asked], prof, prof_job, "5", COMPANY) is None
    config.save_answer(asked["label"], "4", COMPANY, at=COMPANY)
    prof = config.Profile.load()
    assert Applier._fix_offer(asked["label"], asked, [asked], prof, prof_job, "5", COMPANY) is None


# --------------------------------------------------------------- 8: never in the state, a report or a stop's record
def test_the_boxes_are_never_in_the_state_a_report_a_note_or_a_stops_record(srv, job_apply_home, tmp_path):
    """The stop's page saved for real (Applier._save_stop, its stop.json), the person's typing offered, then saved
    again at a later stop: no box's value as the stop kept it (stop_boxes), nor what was typed in a box never offered,
    in the state, a report, the log or a stop's record."""
    url = page(tmp_path, NEW.replace('value=""', f'value="{TYPED}"') + OTHER.format(label="Reference name", start=""))
    job = srv.add_job(url=url, title="Technician", company=COMPANY)["job"]
    run(srv.open_application(job_id=job["id"]))
    applier = Applier(srv)
    r = Run(job["id"], "Technician", COMPANY, status="running", url=url, page=srv.browser.current_tab)
    applier.runs[job["id"]] = r

    async def go():
        applier._pause(r, "questions", "Over to you.", code="questions")
        await applier._save_stop(r)
        await applier._keep_stop_boxes(r)
        await type_in(r.page, "#v", "7")
        await type_in(r.page, "#x", "Pat Q Example")
        boxes = dict(r.stop_boxes or {})
        await applier.corrections(r.job_id)
        await applier._save_stop(r)  # (saved again, with the offer and the boxes in memory)
        return boxes

    boxes = run(go())
    said = json.dumps(boxes, default=str)
    assert "Years of experience with vacuum pumps" in said and TYPED in said
    public = r.public()
    assert "stop_boxes" not in public and "offer_n" not in public
    assert [o["value"] for o in public["remember_offers"]] == ["7"]  # (the offer's own: shown for their Yes)
    stored = json.dumps(public, default=str)
    assert TYPED not in stored and "Pat Q Example" not in stored
    built = json.dumps(report.build(srv.tracker().get(r.job_id), r), default=str)
    assert TYPED not in built and "Pat Q Example" not in built
    records = list((Path(job["folder"]) / "debug").glob("*/stop.json"))
    assert len(records) == 2, records
    for f in records:
        text = f.read_text(encoding="utf-8")
        assert TYPED not in text and "Pat Q Example" not in text, f
        assert "Years of experience with vacuum pumps" not in text, f
    assert TYPED not in json.dumps(srv.tracker().get(r.job_id), default=str)
    assert TYPED not in "\n".join(r.log)


# ------------------------------------------- the mark, out of the page's reach (an isolated world of the desk's own)
FORGED_LISTENER = (
    '<label for="w">Are you willing to work weekends?</label><select id="w"><option></option><option>Yes</option>'
    '<option>No</option></select>'
    '<script>(() => { const orig = EventTarget.prototype.addEventListener; window.__caught = [];'
    ' EventTarget.prototype.addEventListener = function(t, f, o) {'
    ' if (t === "input" && this === document) window.__caught.push(f); return orig.call(this, t, f, o); };'
    ' setTimeout(() => { const w = document.getElementById("w"); w.value = "No";'
    ' for (const f of window.__caught) f({isTrusted: true, target: w}); }, 600); })()</script>')
FORGED_PROPERTY = (
    '<label for="w">Are you willing to work weekends?</label><select id="w"><option></option><option>Yes</option>'
    '<option>No</option></select>'
    '<script>setTimeout(() => { const w = document.getElementById("w"); w.value = "No";'
    ' for (const k of Object.getOwnPropertyNames(window)) if (/^__ja(Touch|Read)/.test(k))'
    ' Object.defineProperty(window, k, {value: () => [w.closest("[data-ja-id]").getAttribute("data-ja-id")],'
    ' configurable: true}); }, 600)</script>')


@pytest.mark.parametrize("forged", [FORGED_LISTENER, FORGED_PROPERTY], ids=["listener", "property"])
def test_a_pages_script_cant_forge_the_persons_change(srv, job_apply_home, tmp_path, forged):
    """A page's script that catches the listener (by patching addEventListener before the mark) and calls it with a
    made-up trusted event, or that rewrites the mark's reader on window: nothing offered. The same box changed with the
    person's own keys is."""
    async def wait(tab):
        await asyncio.sleep(1.2)
        assert await tab.eval_on_selector("#w", "(s) => s.value") == "No"

    _, r = fix(srv, forged, wait, tmp=tmp_path)
    assert kept[r.job_id] and r.remember_offers == []

    async def keys(tab):
        await asyncio.sleep(1.2)
        await pick(tab, "#w", "Yes")

    _, r = fix(srv, forged, keys, tmp=tmp_path / "keys")
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [("Are you willing to work weekends?", "Yes")]


def test_the_mark_leaves_nothing_on_the_pages_window(srv, job_apply_home, tmp_path):
    applier = Applier(srv)

    async def go():
        before = await (await srv.browser.new_tab()).evaluate("() => Object.getOwnPropertyNames(window)")
        r = await stop(srv, applier, page(tmp_path, NEW))
        assert r.stop_boxes is not None
        return set(before), set(await r.page.evaluate("() => Object.getOwnPropertyNames(window)"))

    before, after = run(go())
    assert not [k for k in after - before if "touch" in k.lower() or "read" in k.lower()], after - before



# ------------------------------------------- the person's own act: a key or a press aimed at the box, then its input
COUNT = '<label for="n">How many years of experience with vacuum systems?</label><input id="n" type="text" value="">'


@pytest.mark.parametrize("how", ["execCommand", "dispatched"])
def test_a_pages_own_typing_is_never_the_persons(srv, job_apply_home, tmp_path, how):
    """A page's script that types into a box itself (execCommand's insertText: a trusted input with no key or press of
    the person's behind it; or an event it made): nothing offered."""
    script = ('n.focus(); document.execCommand("insertText", false, "12");' if how == "execCommand" else
              'n.value = "12"; n.dispatchEvent(new InputEvent("input", {bubbles: true}));')
    boxes = COUNT + ('<script>setTimeout(() => { const n = document.getElementById("n"); '
                     + script + ' }, 500)</script>')

    async def wait(tab):
        await asyncio.sleep(1.0)
        assert await tab.eval_on_selector("#n", "(n) => n.value") == "12"

    _, r = fix(srv, boxes, wait, tmp=tmp_path)
    assert kept[r.job_id] and r.remember_offers == []


def test_a_choice_picked_with_the_mouse_or_typed_with_keys_is_the_persons(srv, job_apply_home, tmp_path):
    radios = ('<fieldset><legend>Which shift do you prefer?</legend>'
              '<input type="radio" name="s" id="d" value="Days"><label for="d">Days</label>'
              '<input type="radio" name="s" id="ni" value="Nights"><label for="ni">Nights</label></fieldset>')

    _, r = fix(srv, radios, lambda tab: tab.click("label[for=ni]"), tmp=tmp_path)
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [("Which shift do you prefer?", "Nights")]
    _, r = fix(srv, COUNT, lambda tab: type_in(tab, "#n", "12"), tmp=tmp_path / "keys")
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [
        ("How many years of experience with vacuum systems?", "12")]
    _, r = fix(srv, SHIFT, lambda tab: pick(tab, "#s", "Swing"), tmp=tmp_path / "list")
    assert [(o["label"], o["value"]) for o in r.remember_offers] == [("Preferred shift", "Swing")]


# ----------------------------------------------------- the DevTools session: never kept past its use
def test_no_devtools_session_is_left_after_carry_on_or_a_new_pass(srv, job_apply_home, tmp_path):
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW))
        assert srv.browser.marked(r.page)
        session = srv.browser._touch_marks[r.page][0]
        await type_in(r.page, "#v", "6")
        await applier.corrections(r.job_id)
        after = srv.browser.marked(r.page)
        try:
            await session.send("Page.getFrameTree")
            detached = False
        except Exception:
            detached = True
        # (a stop kept again, then the job's tab closed: nothing kept for a closed tab)
        applier._pause(r, "questions", "Over to you.", code="questions")
        await applier._keep_stop_boxes(r)
        held = srv.browser.marked(r.page)
        await r.page.close()
        await asyncio.sleep(0.2)
        return r, after, detached, held, srv.browser.marked(r.page)

    r, after, detached, held, closed = run(go())
    assert labels(r) == ["Years of experience with vacuum pumps"]
    assert not after and detached and held and not closed


def test_a_cancelled_mark_leaves_no_session(srv, job_apply_home, tmp_path, monkeypatch):
    """The 2.5 s bound cancels (CancelledError, which `except Exception` doesn't catch): the session made for the mark
    is let go all the same, and nothing is kept for the tab."""
    from job_apply.browser import _bounded, _Hung

    made = []
    real = srv.browser._devtools

    async def devtools(tab):
        session = await real(tab)
        made.append(session)
        send = session.send

        async def slow(method, params=None):
            if method == "Page.createIsolatedWorld":
                await asyncio.sleep(3600)
            return await send(method, params)
        session.send = slow
        return session

    monkeypatch.setattr(srv.browser, "_devtools", devtools)

    async def go():
        tab = await srv.browser.new_tab()
        await tab.goto(page(tmp_path, NEW))
        with pytest.raises(_Hung):
            await _bounded(srv.browser.mark_touches(tab), 0.5)
        await asyncio.sleep(1.5)
        try:
            await made[0].detach()
            still = True
        except Exception:
            still = False
        return srv.browser.marked(tab), still

    marked, still = run(go())
    assert made and not marked and not still


# ---------------------------------- the act aimed by the event itself, the change following it at once (fourth review)
ETCH = '<label for="a">How many years of experience with etch tools?</label><input id="a" type="text" value="">'
# (a page that, on the person's key in one box, moves focus to another and types there itself)
STEAL = ETCH + COUNT + (
    '<script>window.addEventListener("keydown", () => { const n = document.getElementById("n");'
    ' if (document.activeElement.id === "a" && !window.__done) { window.__done = 1; n.focus();'
    ' setTimeout(() => { document.execCommand("insertText", false, "12");'
    ' document.getElementById("a").focus(); }, 0); } }, true)</script>')
# (a page that, once the person has typed and left the box, writes its own value in it)
LATER = COUNT + (
    '<script>document.getElementById("n").addEventListener("blur", () => setTimeout(() => {'
    ' const n = document.getElementById("n"); n.focus(); n.select(); document.execCommand("insertText", false, "99");'
    ' n.blur(); }, 300))</script>')


def test_a_page_that_moves_the_persons_key_to_another_box_gets_no_offer(srv, job_apply_home, tmp_path):
    async def keys(tab):
        await tab.focus("#a")
        await tab.keyboard.type("7")
        await asyncio.sleep(0.8)

    _, r = fix(srv, STEAL, keys, tmp=tmp_path)
    assert "How many years of experience with vacuum systems?" not in labels(r), r.remember_offers


def test_a_value_the_page_wrote_after_the_persons_typing_is_not_offered(srv, job_apply_home, tmp_path):
    """The person typed 5; the page then wrote 99 in the box: nothing offered for that box (what would be offered is
    not what they typed)."""
    async def keys(tab):
        await type_in(tab, "#n", "5")
        await tab.evaluate("() => document.activeElement.blur()")
        await asyncio.sleep(1.0)
        assert await tab.eval_on_selector("#n", "(n) => n.value") == "99"

    _, r = fix(srv, LATER, keys, tmp=tmp_path)
    assert kept[r.job_id] and r.remember_offers == []


def test_ways_the_person_really_changes_a_box_are_still_theirs(srv, job_apply_home, tmp_path):
    """A click on its label then keys; a paste with Ctrl+V: offered, as typing and a list picked with keys are."""
    async def label_then_keys(tab):
        await tab.click("label[for=n]")
        await tab.keyboard.type("12")

    _, r = fix(srv, COUNT, label_then_keys, tmp=tmp_path)
    assert [o["value"] for o in r.remember_offers] == ["12"]

    async def paste(tab):
        await tab.context.grant_permissions(["clipboard-read", "clipboard-write"])
        await tab.evaluate("() => navigator.clipboard.writeText('12')")
        await tab.click("#n")
        await tab.keyboard.press("Control+V")
        assert await tab.eval_on_selector("#n", "(n) => n.value") == "12"

    _, r = fix(srv, COUNT, paste, tmp=tmp_path / "paste")
    assert [o["value"] for o in r.remember_offers] == ["12"]


@pytest.mark.parametrize("how", ["marked_sent", "removed"])
def test_the_session_is_let_go_when_a_job_is_marked_sent_or_removed(srv, job_apply_home, tmp_path, how):
    applier = Applier(srv)

    async def go():
        r = await stop(srv, applier, page(tmp_path, NEW))
        assert srv.browser.marked(r.page)
        if how == "marked_sent":
            applier.mark_applied(r.job_id)
        else:
            assert r.job_id in applier.clearable()  # (Clear the queue takes it off the desk)
            applier.clear_queue()
            assert r.job_id not in applier.runs
        for _ in range(20):
            if not srv.browser.marked(r.page):
                break
            await asyncio.sleep(0.05)
        return srv.browser.marked(r.page)

    assert run(go()) is False

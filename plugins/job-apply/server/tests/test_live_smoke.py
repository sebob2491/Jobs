"""The live check's roles (scripts/live_smoke.py's ROLES, --role and each list's role in live_identity.LIST_ROLES): the
kind of job a run looks for, where, and a fake applicant with a background to match. Run in a process of its own:
live_smoke sets the environment it runs in. Nothing in a role is anyone's."""

import datetime
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

SERVER = Path(__file__).parent.parent
SCRIPTS = SERVER / "scripts"
_spec = importlib.util.spec_from_file_location("live_identity", SCRIPTS / "live_identity.py")
li = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("live_identity", li)
_spec.loader.exec_module(li)

RUN_ROLES = """
import json, sys
from pathlib import Path
sys.path.insert(0, "scripts")
import yaml
import live_smoke
out = {"roles": sorted(live_smoke.ROLES)}
for name in live_smoke.ROLES:
    for shape in ("plain", "awkward"):
        live_smoke.SHAPE = shape
        live_smoke.use_role(name)
        profile = yaml.safe_load((live_smoke._HOME / "profile.yaml").read_text(encoding="utf-8"))
        resume = Path(profile["documents"]["resume"]).read_bytes().decode("cp1252")
        out[f"{name}/{shape}"] = {"profile": profile, "state": live_smoke.STATE, "query_az": live_smoke.QUERY_AZ,
                                  "query_any": live_smoke.QUERY_ANY, "values": live_smoke.profile_values(),
                                  "resume": resume}
print("RESULT " + json.dumps(out))
"""


def _roles():
    out = subprocess.run([sys.executable, "-c", RUN_ROLES], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    return json.loads(line[len("RESULT "):])


def test_every_lists_role_is_a_role_and_finance_stays_paused():
    """Each list --everywhere applies at has a role live_smoke.py knows, and none is finance (paused: the owner's
    call, Oct 10). The Las Vegas list is IT jobs only."""
    text = (SCRIPTS / "live_smoke.py").read_text(encoding="utf-8")
    for role in li.LIST_ROLES.values():
        assert f'    "{role}": {{' in text, role
    assert "finance" not in li.LIST_ROLES.values() and li.LIST_ROLES["las-vegas"] == "it"
    assert li.LIST_ROLES["hourly-chains"] == "retail"


def test_the_it_role_is_a_coherent_las_vegas_help_desk_and_sysadmin_applicant():
    """--role it (the Las Vegas list's, live_identity.LIST_ROLES): help desk and systems administrator jobs, searched
    in Nevada first; an applicant who lives in Las Vegas, wants to work there, and whose jobs, school, degree and test
    resume all say IT. Made up: its employers are "Example ..." ones, no other role's, and its address is a public
    building's (Las Vegas' City Hall, as the plain profile's is Chandler's)."""
    got = _roles()
    assert "it" in got["roles"]
    it = got["it/plain"]
    assert it["state"] == "NV" and got["technician/plain"]["state"] == got["hr/plain"]["state"] == "AZ"
    for word in ("help desk", "systems administrator"):
        assert word in it["query_az"] and word in it["query_any"]
    profile = it["profile"]
    assert profile["personal"]["address"]["city"] == "Las Vegas" and profile["personal"]["address"]["state"] == "NV"
    assert profile["personal"]["first_name"] == "Testy" and profile["personal"]["email"].endswith("@example.com")
    assert all(p.endswith(", NV") for p in profile["preferences"]["locations"])
    assert profile["preferences"]["willing_to_relocate"] is True  # (the rest of the fake profile's preferences kept)
    jobs = profile["work_history"]
    assert [j["title"] for j in jobs] == ["Systems Administrator", "Help Desk Technician"]
    assert all(j["company"].startswith("Example ") and j["location"].endswith(", NV") and j["description"]
               for j in jobs)
    assert jobs[0]["end"] == "present" and jobs[1]["end"] < jobs[0]["start"]  # (most recent first, one after another)
    others = {j["company"] for r in ("technician", "hr", "finance")
              for j in got[f"{r}/plain"]["profile"]["work_history"]}
    assert not others & {j["company"] for j in jobs}
    school = profile["education_history"][0]
    assert school["major"] == "Information Technology" and school["end"] <= int(jobs[1]["start"][:4])
    assert profile["education"]["degrees_earned"][-1] == {"level": "bachelor", "field": school["major"]}
    assert "Help Desk Technician, Example Resorts" in it["resume"] and "Information Technology" in it["resume"]
    assert "Las Vegas, NV" in it["resume"] and "not a real applicant" in it["resume"]
    # what its review pages should show (the values audit's), and the other roles' employers never on them
    assert {w["company"] for w in it["values"]["work"]} == {j["company"] for j in jobs}
    retail = {j["company"] for j in got["retail/plain"]["profile"]["work_history"]}
    assert set(it["values"]["others"]) == others | retail
    for r in ("technician", "hr"):
        assert not {j["company"] for j in jobs} & {w["company"] for w in got[f"{r}/plain"]["values"]["work"]}
    # the awkward shape of it too (Sundays'): its current job with no end date, coursework, no degree claimed
    awkward = got["it/awkward"]["profile"]
    assert awkward["work_history"][0].get("current") is True and "end" not in awkward["work_history"][0]
    assert {s["degree"] for s in awkward["education_history"]} == {""}
    assert awkward["personal"]["address"]["state"] == "NV"
    # the other roles keep the plain profile's Arizona address
    assert got["hr/plain"]["profile"]["personal"]["address"]["state"] == "AZ"
    assert yaml.safe_dump(profile)  # (as the run writes it)


def test_the_retail_role_is_a_coherent_hourly_store_applicant_with_the_hourly_answers():
    """--role retail (the Phoenix hourly list's, live_identity.LIST_ROLES): cashier, stocker, sales and warehouse jobs,
    searched in Arizona; an applicant with a high school diploma and no college, a cashier's job and then a stocker's
    at made-up employers no other role uses, and the hourly answers a store's form asks: pay, hours, transportation
    and the days and times, each read by the desk's own rules from the role's profile."""
    from job_apply.autofill import resolve_field
    from job_apply.config import Profile
    got = _roles()
    assert "retail" in got["roles"] and li.LIST_ROLES["hourly-chains"] == "retail"
    role = got["retail/plain"]
    assert role["state"] == "AZ"
    for word in ("cashier", "stocker", "sales associate", "warehouse associate"):
        assert word in role["query_az"]
    # (the first four are what a site searched by title is asked; the rest match an employer asked once by place:
    # a coffee stand's, a restaurant's, a distributor's or a city's hourly job in Arizona, before any job anywhere)
    titles = [t.strip() for t in role["query_az"].split("|")]
    assert titles[:4] == ["cashier", "stocker", "sales associate", "warehouse associate"]
    assert {"barista", "crew member", "delivery driver", "custodian", "security officer"} <= set(titles)
    profile = role["profile"]
    assert profile["personal"]["first_name"] == "Testy" and profile["personal"]["email"].endswith("@example.com")
    assert re.fullmatch(r"\d{3}-555-01\d\d", profile["personal"]["phone"]), profile["personal"]["phone"]
    jobs = profile["work_history"]
    assert [j["title"] for j in jobs] == ["Stocker", "Cashier"]
    assert all(j["company"].startswith("Example ") and j["description"] for j in jobs)
    assert jobs[0]["end"] == "present" and jobs[1]["end"] < jobs[0]["start"]
    others = {j["company"] for r in ("technician", "hr", "finance", "it")
              for j in got[f"{r}/plain"]["profile"]["work_history"]}
    assert not others & {j["company"] for j in jobs}
    # a high school diploma and nothing past it: no degree of college level, no coursework
    assert profile["education"] == {"highest_degree": "High School Diploma",
                                    "degrees_earned": [{"level": "high_school"}]}
    assert [s["degree"] for s in profile["education_history"]] == ["High School Diploma"]
    assert "Cashier, Example Market" in role["resume"] and "not a real applicant" in role["resume"]
    assert {w["company"] for w in role["values"]["work"]} == {j["company"] for j in jobs}
    assert set(role["values"]["others"]) == others
    assert role["values"]["levels"] == ["high_school"]
    # the hourly answers, read as the desk reads them
    p = Profile(profile)
    prefs = profile["preferences"]
    assert prefs["transportation"] is True and prefs["desired_hourly"] and prefs["hours_per_week"]
    assert all(set(times) == {"morning", "afternoon", "evening"} for times in prefs["availability"].values())
    assert len(prefs["availability"]) == 7  # (every day, no overnight)

    def answer(label, kind="text", **kw):
        got_ = resolve_field({"id": "1", "label": label, "kind": kind, "value": "", **kw}, p)
        return got_ and (got_.value, got_.rule)

    assert answer("Desired hourly rate") == (prefs["desired_hourly"], "hourly_pay")
    assert answer("How many hours per week are you available to work?")[0] == prefs["hours_per_week"]
    assert answer("Do you have reliable transportation to and from work?", "radio_group",
                  options=["Yes", "No"]) == ("Yes", "transportation")
    yes_no = {"options": ["Yes", "No"]}
    assert answer("Are you available to work Saturdays?", "radio_group", **yes_no) == ("Yes", "availability")
    assert answer("Are you available to work overnight?", "radio_group", **yes_no) != ("Yes", "availability")
    # the awkward shape of it too (Sundays'): a GED, coursework with no degree, and the hourly answers kept
    awkward = got["retail/awkward"]["profile"]
    assert awkward["education"]["degrees_earned"] == [{"level": "ged"}]
    assert {s["degree"] for s in awkward["education_history"]} == {""}
    assert awkward["preferences"]["desired_hourly"] == prefs["desired_hourly"]
    assert yaml.safe_dump(profile)


RUN_FAKE = """
import json, sys
sys.path.insert(0, "scripts")
import live_smoke
qs = json.loads(sys.argv[1])
print("RESULT " + json.dumps([[live_smoke.fake_answer(q), live_smoke.asks_ssn(q)] for q in qs]))
"""


def test_the_live_checks_throwaway_answers_fit_the_box_and_never_make_up_an_ssn():
    """Run 147: UCT's UKG Pro asked "How do you rate ...? On a scale of 1-5, 5 being best." in a box that keeps only a
    number, and the run's "Test answer" was emptied again each round; Clark County School District's Taleo refused "0"
    for a Social Security Number. A scale is answered with its top, a number box with a number, and a Social Security
    Number is never made up (None: the run ends there for the test identity, as a person would be asked it)."""
    qs = [{"label": "How do you rate your ability? On a scale of 1-5, 5 being best.", "kind": "text"},
          {"label": "Rate it on a scale from 1 to 10", "kind": "text"},
          {"label": "Your rating", "kind": "text", "numeric": True},
          {"label": "Your rating", "kind": "text", "input_type": "number"},
          {"label": "Social Security Number*", "kind": "text"},
          {"label": "SSN (last 4 digits)", "kind": "text", "numeric": True},
          {"label": "Why do you want this job?", "kind": "textarea"},
          {"label": "Have you ever worked for the Social Security Administration?", "kind": "text"},
          # (Sysco's, the run of Dec 13: emptied again each round)
          {"label": "Please include the amount. (The amount should be a numeric value and greater than 0)*",
           "kind": "text"}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert json.loads(line[len("RESULT "):]) == [["5", False], ["10", False], ["1", False], ["1", False],
                                                 [None, True], [None, True], ["Test answer", False],
                                                 ["Test answer", False], ["18", False]]
    # (and the rounds end at one, never answering it: live_smoke's question rounds read asks_ssn)
    text = (SCRIPTS / "live_smoke.py").read_text(encoding="utf-8")
    assert "if any(asks_ssn(q) for q in run.questions):" in text


def test_the_live_checks_fake_applicant_never_claims_a_self_identification():
    """Run 158: Mayo Clinic's Oracle form asked its veteran classifications as checkboxes ("Disabled Veteran", ...),
    and the run's throwaway "Yes" ticked all four. Oracle kept them with the test identity's profile there, so run 160
    found them ticked again beside "Declines to Self-Identify". A box that would say who the applicant is (a veteran's
    classification, a disability, a race or an ethnicity) is answered No; any other lone box Yes, as before."""
    qs = [{"label": label, "kind": "checkbox"} for label in (
        "Disabled Veteran", "Active Duty Wartime or Campaign Badge Veterans", "Armed Forces Service Medal Veteran",
        "Recently Separated Veteran", "I am a protected veteran", "I have a disability (or previously had one)",
        "I am Hispanic or Latino.", "Black or African American", "I identify as transgender",
        "I certify that I am a disabled veteran",
        "I certify that the information above is true", "I am at least 18 years of age",
        "I have read the EEO statement: we hire without regard to race, disability or protected veteran status",
        # Hilton's privacy and e-signature box, Dec 17: "if I am ..." claims nothing, and its No left the box unticked
        "I understand and agree that Example Hotels will collect and process my personal data as described in its "
        "Applicant Privacy Notice. For contact information if I am an individual with a disability who requires "
        "accommodation during the application process, click here.")]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert [a for a, _ in json.loads(line[len("RESULT "):])] == ["No"] * 10 + ["Yes"] * 4


def test_the_live_checks_answer_for_a_list_not_drawn_yet_is_the_profiles_own():
    """Run 160: Valley Health's iCIMS Country and State lists hadn't drawn their choices when the desk read them, so it
    asked them with the profile's answer in their error ("'United States' doesn't match any option: []"); the run's
    "Test answer" matched nothing, round after round. The answer the desk tried is the one given, where the list had no
    choices to read."""
    qs = [{"label": "Country", "kind": "listbox", "options": [],
           "error": "ValueError: 'United States' doesn't match any option: []"},
          {"label": "State/Province", "kind": "listbox", "options": [],
           "error": "ValueError: 'Nevada' doesn't match any option: []"},
          {"label": "Country", "kind": "listbox", "options": [], "error": None},
          {"label": "Shift", "kind": "select", "options": ["Days", "Nights"],
           "error": "ValueError: 'Evenings' doesn't match any option: ['Days', 'Nights']"}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert [a for a, _ in json.loads(line[len("RESULT "):])] == ["United States", "Nevada", "Test answer", "Days"]


def _fake_answers(qs):
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    return [a for a, _ in json.loads(line[len("RESULT "):])]


def test_the_live_checks_answer_to_a_date_question_is_a_date():
    """The runs of Dec 23 to 26: Texas Roadhouse's "What date are you available to start?", Five Below's "Date
    available for work:" and the Venetian's "Start Date" and "End Date" were answered "Test answer", which the desk
    can't put in a date's box ("this box takes a date, like 01/04/2027, not 'Test answer'"): asked again, round after
    round."""
    ahead = ["What date are you available to start? *", "Date available for work:*", "Start Date*", "End Date*",
             "What is your desired start date?*", "Availability to Start",
             "If hired, what is the date you would be able to begin working?", "When can you start?"]
    qs = [{"label": label, "kind": "text"} for label in ahead]
    qs += [{"label": "Ready on", "kind": "text", "error": "this box takes a date, like 01/04/2027, not 'Test answer'"},
           {"label": "Please provide your graduation date (mm/yy).", "kind": "textarea"},
           {"label": "I certify that this is correct as of this date", "kind": "text"},
           {"label": "What are you available to help with?", "kind": "text"}]
    got = _fake_answers(qs)
    today = datetime.date.today()
    days = [datetime.datetime.strptime(a, "%m/%d/%Y").date() for a in got[:9]]
    assert all(today < d < today + datetime.timedelta(days=90) for d in days), got
    assert days[3] > days[2]
    assert re.fullmatch(r"\d\d/\d\d", got[9]) and got[10:] == ["Test answer", "Test answer"], got


def test_the_live_checks_hours_wages_and_least_age_are_ones_a_job_takes():
    """The runs of Dec 16 to 26: Texas Roadhouse's hours a week were given as 0 and its wages a week as 50000;
    Michaels' "are you sixteen (16) years old or older?" was answered its list's first, No, AutoZone's ages "Under 16
    years old", and Dutch Bros' shifts "None"."""
    yes_no, ages = ["No", "Yes"], ["Under 16 years old", "16-17 years old", "18+ years old"]
    cases = [("How many hours per week are you available? *", None, "30"),
             ("Desired wages per week? *", None, "700"),
             ("What is your desired hourly rate?", None, "18"),
             ("What is your desired base salary or hourly pay rate?*", None, "50000"),
             ("Expected Monthly Basic Salary:", None, "4000"), ("Desired Salary*", None, "50000"),
             ("For Applicants in the U.S., are you sixteen (16) years old or older?*", yes_no, "Yes"),
             ("Are you 16 years or older? (Applicants under age 16 are not eligible for hire) *", yes_no, "Yes"),
             ("Are you under 18 years of age?", yes_no, "No"),
             ("If under age 18, can you furnish a work permit?", yes_no, "No"),
             ("Our company requires you to be at least 16 years of age. Please select your age category as of today.",
              ages, "18+ years old"),
             ("Please indicate your age below:", ["I am at least 18 years of age", "I am 17 years of age",
                                                  "I am under 16 years of age"], "I am at least 18 years of age"),
             ("What shifts are you available to work during the week? (Select all that apply)*",
              ["None", "Morning (5am-12pm)", "Graveyard (Overnight)"], "Morning (5am-12pm)"),
             ("Are you available to work weekends?", ["Yes", "No"], "No")]
    got = _fake_answers([{"label": label, "kind": "text" if options is None else "select",
                          **({"options": options} if options else {})} for label, options, _ in cases])
    assert got == [said for _, _, said in cases], [(c[0], g) for c, g in zip(cases, got) if c[2] != g]


def test_the_live_checks_answer_to_a_signature_is_the_applicants_name():
    """TJX's signature box stands under words that name compensation: it got 50000."""
    tjx = ("READ CAREFULLY BEFORE SIGNING AS THESE ITEMS REPRESENT SIGNIFICANT MATTERS. I certify that the "
           "statements are true. I understand my salary and compensation may change.")
    got = _fake_answers([{"label": label, "kind": kind} for label, kind in (
        (tjx, "textarea"), ("Typed Signature*", "text"), ("APPLICANT/EMPLOYEE TYPED SIGNATURE:*", "text"),
        ("Signature Date", "text"), ("Desired Salary*", "text"))])
    assert got[:3] == ["Testy McTestface"] * 3, got
    assert got[3] != got[0] and got[4] == "50000", got


RUN_WAIT = """
import asyncio, json, sys, time
from types import SimpleNamespace
sys.path.insert(0, "scripts")
import live_smoke

async def main():
    run = SimpleNamespace(status="needs_you", need="stuck", code="site_error", reason="502 Bad Gateway.", log=[],
                          retry_at=time.time() + 0.6)

    async def desk():  # (the desk's try by itself when it's due, and where it ended)
        await asyncio.sleep(0.6)
        run.retry_at, run.status, run.site_retries = 0.0, "queued", 1
        await asyncio.sleep(0.3)
        run.status = "running"
        await asyncio.sleep(0.3)
        run.status, run.need, run.code, run.reason = "ready", "", "", "Ready to submit"

    began = time.monotonic()
    task = asyncio.ensure_future(desk())
    kept = []

    async def keep():  # (the first stop's page, kept while it's still there: before the try)
        kept.append((run.status, bool(run.retry_at)))

    retried = await live_smoke.wait_for_round(run, poll=0.05, on_retry=keep)
    await task
    plain = SimpleNamespace(status="needs_you", need="stuck", code="no_step_button", reason="No way on.", log=[])
    off = SimpleNamespace(status="needs_you", need="stuck", code="site_error", reason="502.", log=[],
                          retry_at=time.time() + 0.3, site_retries=0)

    async def called_off():  # (its tab changed as the try came due)
        await asyncio.sleep(0.3)
        off.retry_at = 0.0
        off.log.append("I didn't try this job again by itself: its tab was closed")

    task = asyncio.ensure_future(called_off())
    gone = await live_smoke.wait_for_round(off, poll=0.05)
    await task
    return {"retried": retried, "status": run.status, "waited": time.monotonic() - began, "off": gone,
            "plain": await live_smoke.wait_for_round(plain, poll=0.05, on_retry=keep), "kept": kept,
            "env": [__import__("os").environ[k] for k in ("JOB_APPLY_RETRY_AFTER", "JOB_APPLY_RETRY_LATER",
                                                          "JOB_APPLY_RETRY_ON_START")]}

print("RESULT " + json.dumps(asyncio.run(main())))
"""


def test_a_round_waits_out_the_desks_try_after_the_sites_error():
    """The live check (live_smoke.wait_for_round): a job stopped on the site's own error that the desk tries again by
    itself (JOB_APPLY_RETRY_AFTER: a minute in the run) is waited out in its round, and the stop it made first kept for
    the round's record ("tried again" in the compare's detail), its page kept first (pipeline/<employer>/first-stop);
    a stop with no try waiting ends the round at once."""
    out = subprocess.run([sys.executable, "-c", RUN_WAIT], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120, env={k: v for k, v in os.environ.items()
                                                             if not k.startswith("JOB_APPLY_RETRY_")})
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    got = json.loads(line[len("RESULT "):])
    assert got["retried"] == {"code": "site_error", "reason": "502 Bad Gateway.", "opened": True}, got
    assert got["off"] == {"code": "site_error", "reason": "502.", "opened": False, "called_off": "its tab was closed"}
    assert got["status"] == "ready" and got["waited"] >= 1.1, got
    assert got["plain"] is None and got["env"] == ["60", "0", "0"], got  # (one try by itself in the run, no later ones)
    assert got["kept"] == [["needs_you", True]], got  # (once, at the stop the try comes after)


def test_the_live_checks_answer_for_a_list_under_a_section_naming_a_choice_is_that_choice():
    """The runs of Nov 13 and 15, U.S. Bank's "Citizenship Status" under the section "Ireland": a list of countries
    where any but the job's own opens an empty list of statuses. The first choice, and then the next, were picked round
    after round; the section's own country is the answer a person gives."""
    countries = ["Afghanistan", "\u00c5land Islands", "Ireland", "United States of America"]
    refused = "ValueError: Picked 'Afghanistan' but the field didn't take it: 'Afghanistan' opens a list of its own"
    qs = [{"label": "Citizenship Status*", "kind": "combobox", "section": "Ireland", "options": countries},
          {"label": "Citizenship Status*", "kind": "combobox", "section": " ireland ", "options": countries,
           "error": refused},
          # no such choice, or no section: as before (the first, or the one after a refused one)
          {"label": "Citizenship Status*", "kind": "combobox", "section": "Personal", "options": countries},
          {"label": "Citizenship Status*", "kind": "combobox", "options": countries, "error": refused},
          # the list drawn only as far as its first few (the probe of Nov 15): the section, once a country opened an
          # empty list; never before one did (a section is seldom a choice)
          {"label": "Citizenship Status*", "kind": "combobox", "section": "Ireland", "options": countries[:2],
           "error": refused + ", and that list is empty; pick another"},
          {"label": "Citizenship Status*", "kind": "combobox", "section": "Ireland", "options": countries[:2]}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    got = json.loads(next(line for line in out.stdout.splitlines() if line.startswith("RESULT "))[7:])
    assert [g[0] for g in got] == ["Ireland", "Ireland", "Afghanistan", "\u00c5land Islands", "Ireland",
                                    "Afghanistan"]


def test_a_crashs_record_keeps_the_desks_own_frames_not_only_the_tracebacks_tail():
    """The run of Nov 25: the check was cut off after 45 minutes at Boeing, and the record's trace (its last 1,500
    characters) was all Playwright's and asyncio's: not which of the desk's calls had hung."""
    code = ("import sys, json; sys.argv = ['live_smoke.py']; import live_smoke as ls; "
            "print('RESULT ' + json.dumps(ls.crash_trace(sys.stdin.read())))")
    deep = "".join(f'  File "/x/.venv/lib/python3.13/site-packages/playwright/_impl/_c{n}.py", line {n}, in f\n'
                   f"    return await cb()\n" for n in range(40))
    text = ("Traceback (most recent call last):\n"
            '  File "/home/runner/work/Jobs/Jobs/plugins/job-apply/server/src/job_apply/pipeline_accounts.py", '
            "line 812, in _verify\n    await page.wait_for_url(there)\n"
            + deep + "asyncio.exceptions.CancelledError\n\n"
            '  File "C:\\a\\Jobs\\plugins\\job-apply\\server\\scripts\\live_smoke.py", line 2709, in pipeline_main\n'
            "    await asyncio.wait_for(check_pipeline(company, out, rec, fixtures), wait)\nTimeoutError\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=SERVER / "scripts", input=text, capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    got = json.loads(next(line for line in out.stdout.splitlines() if line.startswith("RESULT "))[7:])
    assert "pipeline_accounts.py\", line 812, in _verify | await page.wait_for_url(there)" in got, got[:400]
    assert "live_smoke.py\", line 2709" in got and got.endswith("TimeoutError\n")
    assert "_c3.py" not in got.split("...")[0]  # (none of Playwright's among the desk's own)
    assert json.loads(subprocess.run([sys.executable, "-c", code], cwd=SERVER / "scripts", input="ValueError: x",
                                     capture_output=True, text=True, encoding="utf-8",
                                     timeout=120).stdout.split("RESULT ")[1]) == "ValueError: x"


def test_the_live_checks_answer_for_a_phone_number_asked_in_words_is_the_fake_applicants():
    """Edward Jones's BrassRing, the run of Nov 28: "... Please enter the phone number in the following format:
    ###-###-####" got "0" (for the word "number"), and the page said "Please enter a valid value" round after round."""
    qs = [{"label": "Please enter the phone number you would like to use to receive your code(s) in the field below. "
                    "Please enter the phone number in the following format: ###-###-####.", "kind": "text"},
          {"label": "How many phone numbers do you have?", "kind": "text"},  # (a count, as before)
          {"label": "Number of years", "kind": "text"}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    got = json.loads(next(line for line in out.stdout.splitlines() if line.startswith("RESULT "))[7:])
    assert re.fullmatch(r"\d{3}-\d{3}-\d{4}", got[0][0]), got
    assert [g[0] for g in got[1:]] == ["0", "0"], got


RUN_TAKE = """
import json, sys
sys.path.insert(0, "scripts")
import live_smoke
print("RESULT " + json.dumps([live_smoke._is_take_assessment(t) for t in json.loads(sys.argv[1])]))
"""


def test_the_test_identity_takes_an_assessment_but_never_a_tax_credit_questionnaire():
    """A tax credit questionnaire asks about the person for a hiring credit (Station Casinos' "Take Tax Credit
    Assessment", Dec 4): not the test identity's to take with random answers, whatever its tail says."""
    texts = ["Take Assessment", "Take the assessment", "Start Assessment", "Take Tax Credit Assessment",
             "Take Assessment for the Work Opportunity Tax Credit", "Take WOTC Assessment"]
    out = subprocess.run([sys.executable, "-c", RUN_TAKE, json.dumps(texts)], cwd=SERVER, capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert json.loads(line[len("RESULT "):]) == [True, True, True, False, False, False]


RUN_TAKE_PAGE = """
import asyncio, json, sys
from types import SimpleNamespace
sys.path.insert(0, "scripts")
import live_smoke

class Frame:
    def __init__(self, words):
        self.words = words

    async def evaluate(self, js):
        if self.words is None:
            raise RuntimeError("gone")
        return self.words

async def take(words, heading=""):
    pressed = []

    async def inspect_form(**_):
        return {"actions": [{"id": "t1", "text": "Take the Assessment"}], "headings": [heading] if heading else []}

    async def click(id_):
        pressed.append(id_)
        return {"clicked": False, "blocked": "stub"}

    live_smoke.server.inspect_form, live_smoke.server.click = inspect_form, click
    live_smoke.server.browser = SimpleNamespace(use_tab=lambda page: None)
    frames = [Frame(w) for w in words]
    page = SimpleNamespace(url="https://jobs.example.com/apply", main_frame=frames[0], frames=frames,
                           context=SimpleNamespace(pages=[]))
    run = SimpleNamespace(page=page, url="https://jobs.example.com/apply")
    end = await live_smoke._take_assessment(run, [], {})
    return [end, pressed]

async def main():
    plain = "Application Questions\\n" + "x " * 4000 + "\\nSkills\\nTake the Assessment"
    return {"plain": await take([plain]),
            "tax": await take(["Apply\\n" + "x " * 4000 + "\\nTax Credits\\nTo be considered, take the assessment."]),
            "frame": await take([plain, "Work Opportunity questionnaire"]),
            "heading": await take([plain], heading="WOTC"),
            "unread": await take([None])}

print("RESULT " + json.dumps(asyncio.run(main())))
"""


def test_the_test_identity_never_presses_a_plain_take_the_assessment_on_a_tax_credits_page():
    """A plain "Take the Assessment" under a Tax Credits heading (the review of the pills' commit) is the tax credit
    questionnaire all the same: the test identity never presses it where the page's words (past its first 5,000
    characters, in any frame, or its headings) say tax credit, WOTC or work opportunity, nor where its words can't be
    read; a page that says none of them still has it pressed."""
    out = subprocess.run([sys.executable, "-c", RUN_TAKE_PAGE], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    got = json.loads(line[len("RESULT "):])
    assert got["plain"] == ["Take Assessment wasn't pressed: stub", ["t1"]], got
    for case in ("tax", "frame", "heading", "unread"):
        end, pressed = got[case]
        assert pressed == [] and "tax credit" in end, (case, got[case])


RUN_NO_ANSWER = """
import asyncio, json, sys
from types import SimpleNamespace
sys.path.insert(0, "scripts")
import live_smoke

class Frame:
    def __init__(self, answer):
        self.answer = answer

    async def evaluate(self, js):
        if self.answer is None:
            await asyncio.Event().wait()  # (a page that never answers)
        return self.answer

async def never(**_):
    await asyncio.Event().wait()

async def main():
    live_smoke.BAKE_SECONDS = live_smoke.SNAPSHOT_SECONDS = 0.2
    page = SimpleNamespace(frames=[Frame(2), Frame(None), Frame(3)])
    try:
        baked = await asyncio.wait_for(live_smoke.bake_values(page), 10)
    except asyncio.TimeoutError:
        baked = "waited"
    live_smoke.server.debug_snapshot = never
    try:
        snap = await asyncio.wait_for(live_smoke.snapshot("a page that never answers"), 10)
    except asyncio.TimeoutError:
        snap = "gave up"
    return [baked, snap]

print("RESULT " + json.dumps(asyncio.run(main())))
"""


def test_a_page_that_never_answers_costs_its_saved_page_not_the_checks_time():
    """Microchip's page never answered the script that writes the boxes' values into the markup (its site was saying
    429 to every request), and the accounts check waited there its whole 45 minutes (Dec 13): a frame gets
    BAKE_SECONDS to answer and is left as it is past them, the other frames' boxes still written; the snapshot gets
    SNAPSHOT_SECONDS."""
    out = subprocess.run([sys.executable, "-c", RUN_NO_ANSWER], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert json.loads(line[len("RESULT "):]) == [5, "gave up"]


def test_the_live_checks_applicant_says_it_is_old_enough_and_still_says_no_elsewhere():
    """The run of Dec 17: "No" to Dutch Bros' "Are you at least 16 years of age?" ended the application at "You've
    gotta be at least 16 to work with us". The fake applicant is an adult; any other yes or no keeps its No."""
    yes_no = {"kind": "radio_group", "options": ["Yes", "No"]}
    qs = [{"label": "Are you at least 16 years of age?", **yes_no},
          {"label": "Are you 18 years of age or older?", **yes_no},
          {"label": "Are you over the age of 21?", **yes_no},
          {"label": "Have you worked here before?", **yes_no},
          {"label": "Can you work at least 16 hours a week?", **yes_no},
          {"label": "Do you have at least 18 years of experience?", **yes_no}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert [a for a, _ in json.loads(line[len("RESULT "):])] == ["Yes", "Yes", "Yes", "No", "No", "No"]


def test_the_live_checks_applicant_can_work_the_most_hours_a_week_offered():
    """The run of Dec 18: the first choice, "15 or under", to Dutch Bros' "What's the maximum number of hours you're
    looking to work each week?" ended the application at "we're looking for people who can work more than 15 hours
    a week". Of ranges of hours a week the fake applicant takes the most; any other list keeps its first choice."""
    qs = [{"label": "What's the maximum number of hours you're looking to work each week?", "kind": "radio_group",
           "options": ["15 or under", "16-25", "25+"]},
          {"label": "How many hours per week are you available?", "kind": "select",
           "options": ["Select", "40", "Less than 20", "20 to 29", "30 to 39"]},
          {"label": "Which shift do you prefer each week?", "kind": "radio_group", "options": ["Days", "Nights"]},
          {"label": "How many years of experience do you have?", "kind": "radio_group",
           "options": ["0-1", "2-5", "6+"]}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert [a for a, _ in json.loads(line[len("RESULT "):])] == ["25+", "40", "Days", "0-1"]


def test_the_live_checks_applicant_has_never_worked_at_the_employer():
    """The probe of Dec 18: the first choice, "I currently work for Dutch Bros Coffee.", sent the application to
    "For current crew members, please apply via Workday". Where no choice is a plain No, the fake applicant takes
    the one that says neither or never."""
    qs = [{"label": "Do you currently or have you previously worked for Example Coffee?", "kind": "radio_group",
           "options": ["I currently work for Example Coffee.", "I previously worked at Example Coffee.", "Neither."]},
          {"label": "Are you a current or former contractor?", "kind": "select",
           "options": ["Current", "Former", "Never been an Example contractor"]},
          {"label": "Which store?", "kind": "select", "options": ["Tempe", "Neverland Mall", "Mesa"]}]
    out = subprocess.run([sys.executable, "-c", RUN_FAKE, json.dumps(qs)], cwd=SERVER, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    line = next((x for x in out.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, out.stdout[-2000:] + out.stderr[-3000:]
    assert [a for a, _ in json.loads(line[len("RESULT "):])] == ["Neither.", "Never been an Example contractor",
                                                                  "Tempe"]


def test_no_resume_is_pressed_where_an_oracle_site_said_to_try_later():
    """The run of Dec 23: at 18 Oracle employers the check's Resume pressed Next once more on a step the site had just
    refused. It presses none there now; at another system, or at Oracle's other stops, it still does."""
    urls = ["https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1/apply/email",
            "https://example.wd12.myworkdayjobs.com/en-US/careers/job/1"]
    cases = [("try_later", urls[0]), ("try_later", urls[1]), ("site_went_wrong", urls[0]), ("try_later", "")]
    code = ("import sys, json, types; sys.argv = ['live_smoke.py']; sys.path.insert(0, 'scripts'); "
            "import live_smoke as ls; print('RESULT ' + json.dumps([ls.refused_at_oracle(types.SimpleNamespace("
            "code=c, url=u)) for c, u in json.loads(sys.stdin.read())]))")
    out = subprocess.run([sys.executable, "-c", code], cwd=SERVER, input=json.dumps(cases), capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    got = json.loads(next(x for x in out.stdout.splitlines() if x.startswith("RESULT "))[7:])
    assert got == [True, False, False, False], got

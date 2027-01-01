"""Live smoke test against real employer career sites. Read-only by design.

    uv run python scripts/live_smoke.py --out live-report [--companies "KLA,ASM"] [--fixtures] [--parallel 4]
        [--role hr|finance]

For each company with a `search` config in data/companies.yaml:
  1. search_company_jobs for a broad query, and keep the first result;
  2. read that posting over HTTP (ingest);
  3. open it in headless Chromium, click through "Apply" / "Apply Manually" until a
     form shows, list the form's fields, and run autofill with a FAKE profile;
  4. save a debug snapshot (and, with --fixtures, a test fixture).
Companies without a search API get a lighter check of their careers page.

With --pipeline it instead runs the Job Desk's one-button pipeline on one posting per
company: through Apply, sign-in pages (where it stops), every form step and the review
page. Questions the fake profile can't answer get throwaway answers for that run only.
With --fixtures too, the page it stopped on (wherever it didn't reach the review page) becomes a test
fixture (tests/fixtures/live/pipeline-<company>), with what the desk decides on it
(pipeline-<company>.decision.json), which tests/test_live_fixtures.py decides again offline.

--parallel N runs N groups of employers at once, each in a process (and browser) of its
own; every site is still visited once. --shard I/N runs only the I-th of N groups.

Safety: JOB_APPLY_NEVER_SUBMIT=1 is forced, so nothing can be submitted. The only file
uploaded is a test resume made for the run (live_identity.resume_pdf: it says it's a test and
that nothing in it is true; with --tailored-resume, the weekly probe's own, which says so too). It never clicks sign-in,
account creation, "Autofill with Resume", "Next", or third-party apply buttons (LinkedIn, Indeed, SEEK), and LinkedIn
and Indeed are never contacted.

With LIVE_TEST_EMAIL set (and no --test-identity), the employers whose sites refuse example.com
(live_identity.INBOX_AT) get the test identity's inbox address instead, masked like the test
identity's; nothing else of the test identity's (no accounts, no mail read).

--pipeline --test-identity applies as the live check's test identity instead (live_identity.py;
setting it up: TEST_IDENTITY.md): "Jobdesk Test", a clearly fake applicant with an inbox of its own
and one password for its job-site accounts, from LIVE_TEST_EMAIL, LIVE_TEST_EMAIL_PASSWORD and
LIVE_TEST_SITE_PASSWORD (it refuses to start without them). Only at the employers in
test_identity_employers.yaml (a few per job system, each with its role; --companies narrows
them): the desk makes the accounts, reads their emailed codes, agrees to notices and uploads a test
resume made for the run, and still never submits (practice mode and JOB_APPLY_NEVER_SUBMIT stay on).
The three values are masked in everything it prints and writes. --fake-passwords, --lists and
--role don't apply. An employer whose run ends still waiting on an emailed code gets a LIVE_INBOX
line: the inbox's mail of the last 15 minutes (its Spam folder too) as sender domain, subject
(any email address shown as <email>) and arrival time, and whether the desk would read a code
from each, to say why the desk missed it.

The weekly probes (scripts/live_probes.py) run it one employer at a time with two switches of their own:
--derived-password (with --test-identity: Workday's saved password is one derived from the site password,
which the site refuses, so the desk resets the site to it; masked like the others) and --tailored-resume
(with --pipeline: a clearly marked tailored test resume in each job's folder before the desk applies,
which the desk prefers to the profile's; its file's name goes in the employer's record as "tailored").

--profile-shape awkward (with --pipeline; default plain) applies with the fake profile in an awkward shape
(live_profile.awkward: its job held with no end date, two coursework entries at one school with `degree: ""`, a GED,
a second phone): Sundays' awkward check (live-nightly.yml), which nightly_summary.py --compare-shapes compares with the
plain pipeline check of the same run. Never with --test-identity (it applies as itself) or --fixtures (a stop page is
decided again offline with the plain profile).

--save-postings DIR (the search check, not --pipeline): each job system's first posting read from its API (Workday,
Greenhouse, Lever, SmartRecruiters, Oracle, Cornerstone) goes to DIR/<system>.json, in the form of the posting readers'
offline fixtures (tests/fixtures/postings): the answers it read (a page on the way only as what the reader takes from
it), scrubbed (job_apply.fixtures' redact and scrub_others, keys naming a person left out, the test identity's details
masked), and what the desk reads from them, read again offline from the scrubbed answers. Look one over before it
replaces a made-up fixture: the repo is public.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

# (which also keeps autopilot off, whatever a desk.json says: nothing here begins a job by itself)
os.environ["JOB_APPLY_NEVER_SUBMIT"] = "1"
# each step of a Workday date said in the log (what the site does with it)
os.environ.setdefault("JOB_APPLY_DATE_TRACE", "1")
os.environ["JOB_APPLY_HEADLESS"] = "1"
# never the password vault of the computer it runs on (vault.py): its passwords are the run's own, in its environment
os.environ["JOB_APPLY_NO_VAULT"] = "1"
# A job the site's own passing error stopped is tried again by itself (pipeline.RETRY_AFTER, 20 minutes on the desk): a
# minute on here, waited out in its round (check_pipeline), so a run shows what the try does without growing much
RETRY_AFTER = 60
os.environ.setdefault("JOB_APPLY_RETRY_AFTER", str(RETRY_AFTER))
# ... and only that one: the desk's later tries (2 hours on, and as it next starts) are none here, so a round's time and
# its stop's card stay as they were (the card then says the site has refused 1 try)
os.environ.setdefault("JOB_APPLY_RETRY_LATER", "0")
os.environ.setdefault("JOB_APPLY_RETRY_ON_START", "0")
_HOME = Path(tempfile.mkdtemp(prefix="job-apply-live-"))
os.environ["JOB_APPLY_HOME"] = str(_HOME)

import secrets  # noqa: E402

import httpx  # noqa: E402
import yaml  # noqa: E402

import live_profile  # noqa: E402  (scripts/live_profile.py: the fake applicant, and its shapes)
from live_profile import FAKE_EMAIL, FAKE_PROFILE  # noqa: E402,F401

(_HOME / "profile.yaml").write_text(yaml.safe_dump(FAKE_PROFILE), encoding="utf-8")

from job_apply import pay, review_check, server, workplace  # noqa: E402
from job_apply import fixtures as fixture_files  # noqa: E402
from job_apply.config import Profile  # noqa: E402
from job_apply.fixtures import convert, personal_strings, redact, scrub_others  # noqa: E402
from job_apply.postings import (_ORACLE_HOST, USER_AGENT, FetchError, Posting, csod_context, fetch_posting,  # noqa: E402
                                finalize, parse_html)
from job_apply.search import title_matches  # noqa: E402
from job_apply.autofill import is_empty_value, polarity  # noqa: E402
from job_apply.ats import detect_ats, host_of  # noqa: E402
from job_apply import config, places  # noqa: E402
from job_apply.search import is_hourly, load_companies, oracle_area_count, sitecore_search  # noqa: E402

import live_compare  # noqa: E402  (scripts/live_compare.py: a page's form as the nightly's compare keeps it)
from live_compare import _cell, slug  # noqa: E402  (a markdown table's cell; an employer's folder in a check's)
import live_identity  # noqa: E402  (scripts/live_identity.py, beside this one)
import live_probes  # noqa: E402  (scripts/live_probes.py: the weekly probes' derived password and tailored resume)

QUERY_AZ = "field service | customer service engineer | customer engineer | equipment technician"  # in Arizona
QUERY_ANY = "engineer | technician"  # fallback so every company still gets a browser check
STATE = "AZ"  # where the first search looks (the run's role's "state": its list's area), before QUERY_ANY anywhere
# --role: the kind of job a run looks for, and the fake applicant's background to match. "query_az" is searched in
# the role's "state" (Arizona unless it says); a role may give the applicant an "address" and "preferences" of its
# own, for a list in another area (made up, or a public building's, as live_profile's: nothing in them is anyone's)
ROLES: dict[str, dict[str, Any]] = {
    "technician": {"query_az": QUERY_AZ, "query_any": QUERY_ANY},
    "hr": {
        "query_az": "human resources | recruiter | talent acquisition | hr generalist",  # (four: the most searched)
        "query_any": "human resources | recruiter",
        "work_history": [{"title": "HR Coordinator", "company": "Example Staffing", "location": "Tempe, AZ",
                          "start": "2021-03", "end": "present",
                          "description": "Coordinated hiring, onboarding and employee records for a staffing team."}],
        "education_history": [{"school": "Arizona State University", "degree": "Bachelor of Science",
                               "major": "Business Administration", "start": 2016, "end": 2020}],
        "education": {"highest_degree": "Bachelor's Degree",
                      "degrees_earned": [{"level": "high_school"},
                                         {"level": "bachelor", "field": "Business Administration"}]},
    },
    "finance": {
        "query_az": "financial analyst | accountant | accounting | finance",
        "query_any": "financial analyst | accountant",
        "work_history": [{"title": "Financial Analyst", "company": "Example Bank", "location": "Phoenix, AZ",
                          "start": "2021-03", "end": "present",
                          "description": "Built monthly forecasts and variance reports for a regional bank."}],
        "education_history": [{"school": "Arizona State University", "degree": "Bachelor of Science",
                               "major": "Finance", "start": 2016, "end": 2020}],
        "education": {"highest_degree": "Bachelor's Degree",
                      "degrees_earned": [{"level": "high_school"}, {"level": "bachelor", "field": "Finance"}]},
    },
    # IT jobs, the Las Vegas list's (live_identity.LIST_ROLES): help desk, then systems administration, in Nevada
    "it": {
        "state": "NV",
        "query_az": "help desk | it support | desktop support | systems administrator",  # (four: the most searched)
        "query_any": "help desk | systems administrator",
        # Las Vegas' City Hall: a real street (as live_profile's Chandler one), so address lookups can find it
        "address": {"line1": "495 S Main St", "city": "Las Vegas", "state": "NV", "postal_code": "89101",
                    "country": "United States"},
        "preferences": {"locations": ["Las Vegas, NV", "Henderson, NV", "North Las Vegas, NV"]},
        "work_history": [{"title": "Systems Administrator", "company": "Example Data Center",
                          "location": "Las Vegas, NV", "start": "2022-06", "end": "present",
                          "description": "Ran Windows and Linux servers, backups and patching for a colocation site."},
                         {"title": "Help Desk Technician", "company": "Example Resorts", "location": "Las Vegas, NV",
                          "start": "2019-08", "end": "2022-05",
                          "description": "Answered staff tickets, imaged laptops and reset "
                                         "accounts in Active Directory."}],
        "education_history": [{"school": "Arizona State University", "degree": "Bachelor of Science",
                               "major": "Information Technology", "start": 2015, "end": 2019}],
        "education": {"highest_degree": "Bachelor's Degree",
                      "degrees_earned": [{"level": "high_school"},
                                         {"level": "bachelor", "field": "Information Technology"}]},
    },
    # Store and warehouse jobs, the hourly lists' (live_identity.LIST_ROLES): cashier, then stocker, with a high
    # school diploma and the hourly answers (pay, hours, transportation, the days and times) a store's form asks
    "retail": {
        # (the first four are the most searched, and all a site searched by title is asked; an employer asked once by
        # place (search.BY_PLACE) is matched on every one, so a coffee stand's, a restaurant's, a distributor's or a
        # city's hourly job in Arizona is applied to before any job anywhere: Sysco's was a Houston cashier's and
        # Dutch Bros' a marketing specialist's, the run of Dec 13)
        "query_az": "cashier | stocker | sales associate | warehouse associate | store associate | team member | "
                    "crew member | barista | broista | cook | server | host | dishwasher | package handler | picker | "
                    "material handler | delivery driver | custodian | janitor | maintenance worker | "
                    "security officer | housekeeper | front desk agent",
        "query_any": "cashier | sales associate",
        "preferences": {"desired_hourly": "$18", "hours_per_week": "30", "transportation": True,
                        "availability": {day: ["morning", "afternoon", "evening"] for day in
                                         ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
                                          "sunday")}},
        "work_history": [{"title": "Stocker", "company": "Example Distribution", "location": "Phoenix, AZ",
                          "start": "2022-05", "end": "present",
                          "description": "Unloaded trucks, stocked shelves and kept the back room in order."},
                         {"title": "Cashier", "company": "Example Market", "location": "Tempe, AZ",
                          "start": "2019-06", "end": "2022-04",
                          "description": "Ran a register, bagged groceries and helped customers find items."}],
        "education_history": [{"school": "Example High School", "degree": "High School Diploma",
                               "start": 2015, "end": 2019}],
        "education": {"highest_degree": "High School Diploma", "degrees_earned": [{"level": "high_school"}]},
    },
}


ROLE = "technician"  # the run's role (--role)
SHAPE = "plain"  # the profile's shape (--profile-shape: live_profile.PROFILE_SHAPES)
# the broad check's profile has the test inbox's address now (INBOX_AT): no screenshots printed or saved.
# (The test identity keeps its own, for the accounts check: TEST_IDENTITY.md says its address can show there)
INBOX_IN_PROFILE = False
TEST_IDENTITY = False  # --test-identity: the test identity applies, in place of the throwaway profile
SECURITY_ANSWERS = False  # --security-answers: it answers an account form's security questions on the desk's card
PLUS = False  # --plus: with its inbox's own "+employer" address at each employer (which sites take one?)
TAILORED = False  # --tailored-resume: a tailored test resume in each job's folder (the weekly probe's)
ROLE_AT: dict[str, str] = {}  # with it, each of its employers' role (test_identity_employers.yaml, or --everywhere's)
EMPLOYERS: list[dict[str, str]] = []  # with it, its employers (name, list, role, system, why)
MAIL_WAIT = 4 * 60  # with it, how long a run waits for the desk to read an emailed code or link
MAIL_ROUNDS = 2  # and how many times, on top of the rounds of questions


def _no_mask(text: str) -> str:
    return text


_mask: Callable[[str], str] = _no_mask  # with it, masks its email and passwords


def use_role(name: str, email: str | None = None) -> None:
    """Search for this role's jobs, as an applicant with its background (this run's home only).
    `email`: the broad check's address at one employer (live_identity.broad_email), for its own."""
    global QUERY_AZ, QUERY_ANY, ROLE, INBOX_IN_PROFILE, STATE
    ROLE = name
    INBOX_IN_PROFILE = bool(email) and not TEST_IDENTITY
    role = ROLES[name]
    QUERY_AZ, QUERY_ANY, STATE = role["query_az"], role["query_any"], role.get("state", "AZ")
    profile: dict[str, Any] = {**FAKE_PROFILE,
                               **{k: role[k] for k in ("work_history", "education_history", "education") if k in role}}
    if "address" in role:  # (a list in another area: the applicant lives there)
        profile["personal"] = {**profile["personal"], "address": role["address"]}
    if "preferences" in role:
        profile["preferences"] = {**profile["preferences"], **role["preferences"]}
    profile = live_profile.shaped(profile, SHAPE)  # (the role's background, in the run's shape)
    if TEST_IDENTITY:  # its name and inbox (with --plus, `email` is the employer: the inbox's "+employer" address)
        inbox = live_identity.credentials(os.environ)[0]
        profile = live_identity.identity_profile(profile, live_identity.plus_address(inbox, email) if email else inbox,
                                                 _HOME / live_identity.RESUME_NAME)
    elif email:
        profile["personal"] = {**profile["personal"], "email": email}
    profile = live_identity.with_test_resume(profile, _HOME)  # a test resume with this role's background
    (_HOME / "profile.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")


# Each box's live value written into the page's markup, so a saved page shows what the boxes held: a React form's
# boxes (Oracle's, Eightfold's, UKG Pro's, Greenhouse's: run 107, 264 of Oracle's boxes without a value attribute)
# keep their values as properties, which the saved markup (frame.content()) never carries. Never a password's or a
# security answer's (data-ja-secret), nor a file box's; a list's chosen entry and a tick are marked too.
BAKE_VALUES_JS = """
() => {
  const secret = (el) => (el.type || '').toLowerCase() === 'password' || el.hasAttribute('data-ja-secret')
    || !!el.closest('[data-ja-secret]');
  let n = 0;
  for (const el of document.querySelectorAll('input')) {
    if (secret(el)) continue;
    const t = (el.type || 'text').toLowerCase();
    if (t === 'checkbox' || t === 'radio') {
      if (el.checked) el.setAttribute('checked', ''); else el.removeAttribute('checked');
      continue;
    }
    if (['file', 'hidden', 'submit', 'button', 'image', 'reset'].includes(t)) continue;
    if (el.value) { el.setAttribute('value', el.value); n += 1; } else el.removeAttribute('value');
  }
  for (const el of document.querySelectorAll('textarea')) {
    if (!secret(el) && el.textContent !== el.value) { el.textContent = el.value; n += 1; }
  }
  for (const el of document.querySelectorAll('select')) {
    for (const o of el.options) { if (o.selected) o.setAttribute('selected', ''); else o.removeAttribute('selected'); }
  }
  return n;
}
"""


BAKE_SECONDS = 10  # a frame's answer to BAKE_VALUES_JS
SNAPSHOT_SECONDS = 90  # the desk's snapshot of the page an employer's check ended on


async def bake_values(page: Any) -> int:
    """Each box's value written into the page's markup, in every frame, before a snapshot (BAKE_VALUES_JS): the
    boxes written. A frame that won't take the script, or gives no answer within BAKE_SECONDS, is left as it is
    (a page of Microchip's never answered, its site saying 429 to all, and the accounts check waited its whole 45
    minutes there: Dec 13)."""
    baked = 0
    for frame in list(getattr(page, "frames", None) or []):
        with contextlib.suppress(Exception):
            baked += int(await asyncio.wait_for(frame.evaluate(BAKE_VALUES_JS), BAKE_SECONDS) or 0)
    return baked


async def snapshot(note: str) -> dict[str, Any]:
    """The desk's snapshot of the page (server.debug_snapshot), or TimeoutError past SNAPSHOT_SECONDS: a page that
    never answers costs an employer's record its saved page, not the check its time."""
    snap: dict[str, Any] = await asyncio.wait_for(server.debug_snapshot(note=note), SNAPSHOT_SECONDS)
    return snap


def profile_values(path: Path | None = None) -> dict[str, Any]:
    """What the review page should show of this run's applicant, noted in each employer's record ("profile") for
    the live audit's values check (live_audit.py): the name, the jobs and schools (title, company, start, end;
    school, degree, start, end), the degree levels the profile holds, and the other roles' employers (never on
    this role's application). Never the email, the phone, the address or a password."""
    try:
        prof = yaml.safe_load((path or _HOME / "profile.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}

    def employers(profile: dict[str, Any]) -> set[str]:
        return {str(e["company"]) for e in profile.get("work_history") or []
                if isinstance(e, dict) and e.get("company")}

    others = set().union(employers(FAKE_PROFILE), *(employers(r) for r in ROLES.values())) - employers(prof)
    return {**review_check.profile_values(prof), "others": sorted(others)}


def start_test_identity(announce: bool = True, everywhere: bool = False, derived: bool = False) -> list[dict[str, str]]:
    """--test-identity: from here on, everything the run prints has the identity's email and
    passwords masked; its passwords are the desk's saved ones for this run (in the environment,
    which the groups --parallel starts share: never in a file); and its employers' lists are
    this run's. Its profile is written by use_role. Returns its employers. With `derived`
    (--derived-password, the weekly reset probe's first pass), Workday's saved password is
    live_probes.derived_password of the site password, masked like the rest."""
    global TEST_IDENTITY, _mask
    email, inbox, site = live_identity.credentials(os.environ)  # (trimmed; the app password without its spaces)
    away = live_probes.derived_env(site) if derived else {}
    _mask = live_identity.masker(email, [site, inbox, *(os.environ[k] for k in live_identity.ENV_VARS[1:]),
                                         *away.values()])
    sys.stdout = live_identity.MaskedStream(sys.stdout, _mask)
    sys.stderr = live_identity.MaskedStream(sys.stderr, _mask)
    employers = live_identity.everywhere_employers() if everywhere else live_identity.load_employers()
    unknown = [e["role"] for e in employers if e["role"] not in ROLES]
    if unknown:
        raise ValueError(f"{live_identity.EMPLOYERS_FILE.name}: no role named "
                         f"{unknown[0]!r}; roles: {', '.join(ROLES)}")
    os.environ.update(live_identity.secret_env(site, inbox))
    os.environ.update(away)  # (Workday's alone: the probe's tenants are Workday's)
    os.environ[live_identity.IDENTITY_SWITCH] = "1"  # (config.live_test_identity: with the profile's email)
    TEST_IDENTITY = True
    ROLE_AT.clear()
    ROLE_AT.update({e["name"]: e["role"] for e in employers})
    (_HOME / "companies.yaml").write_text(yaml.safe_dump({"lists": sorted({e["list"] for e in employers})}),
                                          encoding="utf-8")
    if announce:
        print(f"Test identity: {live_identity.FIRST_NAME} {live_identity.LAST_NAME} ({live_identity.EMAIL_MASK}), at "
              + ", ".join(f"{e['name']} ({e['system']})" for e in employers)
              + ". Its email and passwords are masked in everything this run prints and writes."
              + (" Workday's saved password this run is the one derived from its site password (the weekly reset "
                 "probe's first pass)." if away else ""), flush=True)
    return employers


def say_skipped() -> list[dict[str, str]]:
    """--everywhere: a LIVE_SKIPPED line for each employer on its lists it can't apply at (no search block), with its
    list and why (live_identity.skipped_employers), so the run's log says each one rather than leaving it out without
    a word. Its first machine's alone (--machine 0/N), once: not each group's."""
    skipped = live_identity.skipped_employers()
    for e in skipped:
        print("LIVE_SKIPPED " + json.dumps({"company": e["name"], "list": e["list"], "why": e["why"]}), flush=True)
    return skipped


def mask_broad_email() -> None:
    """The broad check with LIVE_TEST_EMAIL set (for live_identity.INBOX_AT's employers): that
    address is masked in everything the run prints and writes, as the test identity's is."""
    global _mask
    os.environ.pop(live_identity.IDENTITY_SWITCH, None)  # (never the test identity's accounts and notices here)
    email = os.environ.get(live_identity.ENV_EMAIL, "").strip()
    if email and not TEST_IDENTITY:
        _mask = live_identity.masker(email, [])
        sys.stdout = live_identity.MaskedStream(sys.stdout, _mask)
        sys.stderr = live_identity.MaskedStream(sys.stderr, _mask)


FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "live"


def make_fixture(snapshot: Path, name: str, out: Path) -> str:
    """A page the run stopped on, scrubbed (job_apply.fixtures) into the tests' live fixtures, and a copy in
    the run's own folder (out/fixtures), so a run on GitHub carries them in its artifact for
    nightly_summary.py --import-fixtures. Its name."""
    written = convert(snapshot, name, FIXTURE_DIR)
    (out / "fixtures").mkdir(parents=True, exist_ok=True)
    for path in written:
        # the test identity's email and passwords, masked here too (the scrubber takes out the profile's)
        path.write_text(_mask(path.read_text(encoding="utf-8")), encoding="utf-8")
        shutil.copy2(path, out / "fixtures" / path.name)
    return name


def stopped_short(rec: dict[str, Any]) -> bool:
    """A pipeline record whose last round didn't reach the review page (whatever stopped it: questions, a sign-in, a
    bot check, a crash's last round): its page is captured with --fixtures (one page an employer)."""
    rounds = rec.get("rounds") or []
    return bool(rounds) and rounds[-1].get("status") != "ready"


async def decide_fixture(name: str, out: Path, last: dict[str, Any] | None = None) -> None:
    """Decision replay: the scrubbed page `name` (make_fixture's) opened, and what the desk decides on it
    (job_apply.fixtures.decide, for the live check's applicant) written beside its expect.json as
    <name>.decision.json, with the run's own need and reason there (`last`: its last round), a copy in out/fixtures
    too. tests/test_live_fixtures.py decides it again offline. It takes the browser's tab to the saved page."""
    page = FIXTURE_DIR / f"{name}.html"
    data, text = await fixture_files.read_saved(server, page)
    decision = fixture_files.decide(data, text, fixture_files.replay_profile(_HOME / "replay"))
    if last is not None:
        decision["run"] = {"need": last.get("need"), "reason": str(last.get("reason") or "")[:80]}
    path = fixture_files.write_decision(FIXTURE_DIR / f"{name}{fixture_files.DECISION_SUFFIX}", decision,
                                        fixture_files.personal_strings(Profile.load()))
    path.write_text(_mask(path.read_text(encoding="utf-8")), encoding="utf-8")
    (out / "fixtures").mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, out / "fixtures" / path.name)


def _save(path: Path, text: str) -> None:
    """A file the run writes, with the test identity's email and passwords masked, as they are
    in everything it prints."""
    path.write_text(_mask(text), encoding="utf-8")


APPLY = re.compile(r"^(apply( now| for (this|the) (job|position|role)( online)?)?|quick apply|apply to (this )?job|"
                   r"i'?m interested|start (your |my )?application|apply manually)$", re.I)
NEVER = re.compile(r"autofill|resume|last application|submit|sign ?in|log ?in|create account|register|upload|"
                   r"linked ?in|indeed|seek|google|facebook|next|continue|save", re.I)
COMPANY_TIMEOUT = 150
# Cookie banners: the test always takes the privacy-preserving choice.
REJECT_COOKIES = re.compile(r"^(reject( all)?( cookies)?|decline( all)?|only (strictly )?necessary|necessary only|"
                            r"use necessary cookies only|accept (only )?necessary( cookies)?)$", re.I)


async def dismiss_cookies() -> str | None:
    form = await server.inspect_form(include_dropdown_options=False)
    for a in form["actions"]:
        if REJECT_COOKIES.match(a["text"].strip()):
            await server.click(a["id"])
            return a["text"]
    return None


def pick_action(actions: list[dict[str, Any]]) -> dict[str, Any] | None:
    usable = [a for a in actions if not a.get("disabled") and not a.get("is_submit") and APPLY.match(a["text"].strip())]
    usable = [a for a in usable if not NEVER.search(a["text"]) or re.search(r"apply manually", a["text"], re.I)]
    manual = [a for a in usable if re.search(r"manually", a["text"], re.I)]
    return next(iter(manual or usable), None)


def field_brief(f: dict[str, Any]) -> dict[str, Any]:
    out = {k: f[k] for k in ("kind", "label", "required", "section", "sublabel") if f.get(k) not in (None, "", False)}
    if f.get("options"):
        out["options"] = f["options"][:6] + (["…"] if len(f["options"]) > 6 else [])
    return out


def search_brief(found: dict[str, Any], name: str) -> dict[str, Any]:
    return {
        "count": len(found["results"]),
        "error": found["errors"].get(name),
        "sample": [{k: r.get(k) for k in ("title", "location", "url", "posted", "notes", "pay", "workplace")}
                   for r in found["results"][:4]],
    }


TAB_READ_SECONDS = 40  # a posting read in a tab, within the employer's COMPANY_TIMEOUT


async def read_posting(url: str) -> Posting:
    """A posting read as the desk reads a pasted link (desk.add_links): over HTTP, else (refused, an error, or a page
    that builds itself with script) in a background tab, an iCIMS one from the frame it's drawn in. iCIMS turns plain
    requests away with HTTP 405: run 116's reads of its postings all failed here, though the desk reads them."""
    posting: Posting | None = None
    refused: Exception | None = None
    try:
        posting = await (fetch_saving(url) if SAVE_POSTINGS is not None else fetch_posting(url))
    except Exception as e:  # as the desk: the browser gets a go
        refused = e
    if posting is None or not posting.is_useful:
        try:
            seen = await asyncio.wait_for(
                server.read_icims_posting(url) if detect_ats(url) == "icims" else _tab_posting(url), TAB_READ_SECONDS)
        except Exception as e:  # said with the HTTP read's
            if posting is None:
                raise FetchError(f"{refused}; in a tab: {type(e).__name__}: {str(e)[:150]}") from e
        else:
            if posting is None or len(seen.description) > len(posting.description):
                posting = seen
    assert posting is not None
    return posting


async def _tab_posting(url: str) -> Posting:
    return finalize(parse_html(await server.browser.background_html(url), url))


SAVE_POSTINGS: Path | None = None  # --save-postings: the folder each job system's first posting API answer goes to
POSTING_APIS = ("workday", "greenhouse", "lever", "smartrecruiters", "oracle_hcm", "csod")  # (postings._fetch_with's)
# An answer's keys that name a person (SmartRecruiters' "creator", a recruiter, a hiring manager, a contact): left out
# of a saved answer, with what's under them (none is one a reader reads)
_PERSON_KEY = re.compile(r"creator|recruiter|manager|contact|owner|author|e-?mail|phone", re.I)
POSTING_FIXTURE_FIELDS = ("title", "company", "location", "apply_url", "external_id", "employment_type", "posted_at")


async def fetch_saving(url: str) -> Posting:
    """fetch_posting, keeping each answer it reads; the first posting of its job system read from its API is saved
    (save_posting)."""
    answers: dict[str, Any] = {}

    async def keep(response: httpx.Response) -> None:
        await response.aread()
        kind = response.headers.get("content-type", "")
        if response.status_code != 200:
            return
        if "json" in kind:
            with contextlib.suppress(ValueError):
                answers[str(response.request.url)] = response.json()
        elif "html" in kind:
            answers[str(response.request.url)] = response.text

    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}  # (as fetch_posting's own client)
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=20.0,
                                 event_hooks={"response": [keep]}) as client:
        posting = await fetch_posting(url, client=client)
    if posting.parse_method.endswith("-api"):
        try:
            saved = await save_posting(url, answers)
        except Exception as e:  # (the check goes on without it)
            print(f"--save-postings: {detect_ats(url)}'s answer wasn't saved: {type(e).__name__}: {str(e)[:200]}",
                  flush=True)
        else:
            if saved is not None:
                print(f"--save-postings: {saved.as_posix()} ({url})", flush=True)
    return posting


def _without_people(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_people(v) for k, v in value.items() if not _PERSON_KEY.search(str(k))}
    if isinstance(value, list):
        return [_without_people(v) for v in value]
    return value


def _page_stand_in(page: str) -> str:
    """A page a reader read on the way to its API (Cornerstone's posting page, for its token; an employer's own address
    for its Oracle site, for the Oracle host), as only what the reader takes from it."""
    head = []
    ctx = csod_context(page)
    if ctx:
        head.append(f"<script>csod.context={json.dumps({k: ctx[k] for k in ('token', 'cultureID') if k in ctx})}"
                    ";</script>")
    if m := _ORACLE_HOST.search(page):
        head.append(f'<link rel="preconnect" href="https://{m.group(0)}">')
    return f"<html><head>{''.join(head)}</head><body></body></html>"


async def replay_posting(fixture: dict[str, Any]) -> Posting:
    """The posting fetch_posting reads at fixture["posting_url"] with each request answered from fixture["answers"]
    (as tests/test_ats_postings.py reads one)."""
    answers = fixture["answers"]

    def answer(request: httpx.Request) -> httpx.Response:
        body = answers.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, html=body) if isinstance(body, str) else httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        return await fetch_posting(fixture["posting_url"], client=client)


async def save_posting(url: str, answers: dict[str, Any]) -> Path | None:
    """The answers a posting at `url` was read from, as SAVE_POSTINGS/<system>.json, unless its system has one already
    (a run's first only, in any of its --parallel groups): scrubbed, then read again from what's left, offline, for
    what the desk reads from them (its "expect"); not saved when that read isn't the API's. Its path, or None."""
    system = detect_ats(url)
    if SAVE_POSTINGS is None or system not in POSTING_APIS or not answers:
        return None
    path = SAVE_POSTINGS / f"{system}.json"
    if path.exists():
        return None
    raw = {"system": system,
           "note": f"Recorded by live_smoke.py --save-postings on {datetime.date.today().isoformat()}, scrubbed: look "
                   "it over before committing it (the repo is public).",
           "posting_url": url,
           "answers": {u: _page_stand_in(b) if isinstance(b, str) else _without_people(b) for u, b in answers.items()}}
    text = scrub_others(redact(json.dumps(raw, ensure_ascii=False), personal_strings(Profile.load())))
    fixture = json.loads(_mask(text))
    posting = await replay_posting(fixture)
    if not posting.parse_method.endswith("-api"):
        raise ValueError(f"read again from the scrubbed answers, the posting came from {posting.parse_method!r}")
    lines = [line.strip() for line in posting.description.splitlines() if line.strip()]
    fixture["expect"] = {**{k: getattr(posting, k) for k in POSTING_FIXTURE_FIELDS
                            if getattr(posting, k) or k in ("title", "location", "apply_url")},
                         "text": list(dict.fromkeys(line[:80] for line in lines[:1] + lines[-1:]))}
    SAVE_POSTINGS.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as f:  # (another group's may have come first)
            f.write(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n")
    except FileExistsError:
        return None
    return path


async def employers_postings(name: str, query: str, location: str | None, limit: int) -> dict[str, Any]:
    """A search for one employer by name, with its own postings only. The tool finds employers as a person names
    them, by part of a name too ("Clark County" is in "Clark County School District", "TEKsystems" in "TEKsystems
    (consultant jobs)"), and the check took the best posting of all it found as this employer's: Clark County's rows
    through run 198 were the school district's Taleo application, its own NEOGOV one never tried."""
    # The MCP tool, so the Eightfold browser fallback and tracker marking run too.
    found = await server.search_company_jobs(query, companies=[name], location=location, limit_per_company=limit)
    return {**found, "results": [r for r in found["results"] if r.get("company") == name],
            "errors": {k: v for k, v in (found.get("errors") or {}).items() if k == name}}


NONE_KEPT_MILES = 25  # the distance an Oracle site with nothing kept is asked to count within


async def say_none_kept(company: dict[str, Any], answered: dict[str, Any], rec: dict[str, Any]) -> None:
    """A `::warning::` line where the employer's own site counts openings in the area and the desk kept none of them:
    what its search said, or, for an hourly Oracle site with no count, one request by distance."""
    name = company["name"]
    said = (answered.get("none_kept") or {}).get(name)
    cfg = (company.get("search") or {}).get("oracle")
    if said is None and cfg and is_hourly(company) and not answered.get("errors"):
        home, _ = places.home(config.Profile.load())
        if home is not None:
            with contextlib.suppress(Exception):
                said = await oracle_area_count(cfg, home, NONE_KEPT_MILES)
    if said:
        rec["none_kept"] = said
        print(f"::warning::{name}: its site counts {said} openings in the area and the desk kept none.", flush=True)


async def check_company(company: dict[str, Any], out: Path, fixtures: bool, rec: dict[str, Any]) -> None:
    """Fills in rec as it goes, so whatever was found survives a crash."""
    rec["search_config"] = company.get("search")
    az = await employers_postings(company["name"], QUERY_AZ, STATE, 5)
    rec["search_az"] = search_brief(az, company["name"])
    found = az
    if not az["results"]:
        await say_none_kept(company, az, rec)
        # The tool again, so boards read in the browser (iCIMS, Paycom) get a posting to check too.
        found = await employers_postings(company["name"], QUERY_ANY, None, 3)
        rec["search_any"] = search_brief(found, company["name"])
        if not found["results"] and not az["errors"] and not found["errors"]:
            # (both answered with nothing: asked once more with no title, one request a site, as any title is, so an
            # employer with openings of other work alone isn't taken for a search that no longer reads its site)
            found = await employers_postings(company["name"], "", None, 3)
            rec["search_untitled"] = search_brief(found, company["name"])
    if not found["results"]:
        return
    first = best_posting(found["results"])

    posting = None
    rec["posting"] = {"error": "its read didn't finish in the employer's time"}  # (replaced once it does)
    try:
        posting = await read_posting(first["url"])
        rec["posting"] = {
            "parse_method": posting.parse_method, "title": posting.title, "company": posting.company,
            "location": posting.location, "description_chars": len(posting.description), "ats": posting.ats,
            "apply_url": posting.apply_url, "external_id": posting.external_id, "warnings": posting.warnings,
            # its pay as the desk lists it ("" when the posting doesn't say), and its date (the list's, else the
            # posting's: "" when neither gives one), for the audit's counts per system (live_audit.posting_facts)
            "pay": pay.shown(pay.from_fields(vars(posting))), "pay_source": posting.pay_source,
            "pay_sure": posting.pay_sure,
            "posted": str(first.get("posted") or posting.posted_at or ""),
            # where it's done (remote, hybrid, onsite; "" when nothing says), the list's or the posting's, and from
            # where (live_audit.posting_facts counts it per system)
            **{k: (vars(posting) if workplace.better(vars(posting), first) else first).get(k) or ""
               for k in workplace.FIELDS},
        }
    except Exception as e:  # report everything
        rec["posting"] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}

    job = server.add_job(url=first["url"], title=first["title"], company=company["name"],
                         apply_url=(posting.apply_url if posting else "") or "")["job"]
    steps: list[dict[str, Any]] = []
    rec["steps"] = steps
    opened = await server.open_application(job_id=job["id"])
    if "error" in opened:
        rec["browser"] = {"error": opened["error"]}
        return
    steps.append({"step": "open", "url": opened["url"], "title": opened["title"], "headings": opened["headings"][:4],
                  "fields": opened["fields"], "actions": opened["actions"][:15],
                  "navigation_error": opened.get("navigation_error")})
    if dismissed := await dismiss_cookies():
        steps.append({"step": f"cookies: {dismissed}"})
    for _ in range(3):
        form = await server.inspect_form(include_dropdown_options=False)
        if len([f for f in form["fields"] if f["kind"] != "file"]) >= 3:
            break
        action = pick_action(form["actions"])
        if action is None:
            break
        step: dict[str, Any] = {"step": f"click {action['text']!r}"}
        steps.append(step)  # before clicking, so a crash shows which button it was
        clicked = await server.click(action["id"])
        step.update(clicked=clicked.get("clicked"), url=clicked.get("url"),
                    headings=(clicked.get("headings") or [])[:4], fields=clicked.get("fields"),
                    blocked=clicked.get("blocked"), note=clicked.get("note"))
        if dismissed := await dismiss_cookies():
            steps.append({"step": f"cookies: {dismissed}"})
    form = await server.inspect_form(include_dropdown_options=True)
    rec["form"] = {
        "url": form["url"], "ats": form["ats"], "headings": form["headings"][:6], "errors": form["errors"][:5],
        "fields": [field_brief(f) for f in form["fields"]],
        "actions": [a["text"] for a in form["actions"]][:30],
    }
    if form["fields"]:
        filled = await server.autofill(job_id=job["id"])
        rec["autofill"] = {
            "filled": [{"label": f["label"], "value": f["value"], "from": f["from"]} for f in filled["filled"]],
            "failed": filled["failed"],
            "needs_input": [field_brief(f) for f in filled["needs_input"]],
        }
    with contextlib.suppress(Exception):
        await bake_values(await server.browser.page())  # (the boxes' values into the saved page)
    snap = await server.debug_snapshot(note=f"live smoke: {company['name']}")
    dest = out / "snapshots" / slug(company["name"])
    shutil.copytree(snap["saved_to"], dest, dirs_exist_ok=True)
    if INBOX_IN_PROFILE:  # (as in check_pipeline)
        live_identity.drop_images(dest)
    rec["snapshot_kb"] = sum(p.stat().st_size for p in dest.iterdir()) // 1024
    if fixtures and form["fields"]:
        rec["fixture"] = make_fixture(dest, f"live-{slug(company['name'])}", out)
        try:
            await decide_fixture(rec["fixture"], out)
        except Exception as e:  # (the fixture stands without it)
            rec["decision_error"] = f"{type(e).__name__}: {str(e)[:200]}"


# Career pages whose job data comes from a call we haven't pinned down yet: record what
# the page itself requests, so the search can use it.
PROBES = {
    "Lam Research": "https://careers.lamresearch.com/careers?query=field%20service&location=Arizona",
    "Micron": "https://micron.eightfold.ai/careers?query=field%20service&domain=micron.com",
    "Infineon": "https://jobs.infineon.com/careers?query=field%20service&domain=infineon.com",
    "ASML": "https://www.asml.com/en/careers/find-your-job?query=field%20service",
    "Texas Instruments": "https://careers.ti.com/en/sites/CX/jobs?keyword=technician",
    "onsemi": "https://hctz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/"
              "CX_1001/jobs?keyword=field+service",
    # Employers not in companies.yaml go here while their job board is worked out: what it's
    # built on, and how a listing looks. (SUSS MicroTec, Oct 2026: an EQS board of 80
    # openings, none in Arizona; its US ones are in Williston, VT.)
    # Employers in companies.yaml with no search yet (SuccessFactors and unknown sites):
    # their search pages, to see whether a list of openings can be read off them.
    # (Oct 2026: TSMC Arizona shows Cloudflare's check; Qorvo's search pages are SuccessFactors
    # HTML; Amkor's older SuccessFactors list is read in the browser now, and its posting page
    # wraps the posting in a form whose submit is "Apply". Canon USA and MKS block automated
    # browsers outright. Benchmark's Infor CloudSuite board is searched through its own page now.)
    # Equipment makers with field service engineers at Arizona fabs, not in the list yet.
    # Nikon's posting page: how its Apply button is drawn (the form reader doesn't see it)
    "Nikon Precision": "https://recruiting2.ultipro.com/NIK1001NIKON/JobBoard/f11a0b52-5153-4c12-ad2c-b7f3b0a74112/"
                       "OpportunityDetail?opportunityId=532a7dc9-8394-4cbc-8184-f43e88e906bf",
}
# Pages read over plain HTTP, as a search would read them: the markup of the parts a
# reader needs. (Oct 2026: an Edwards posting names its place in the unlabelled lines under
# its title; Qorvo's search pages are HTML tables, 25 rows a page; Amkor's career site has a
# search form and no list.)
HTTP_PROBES: dict[str, tuple[str, str]] = {}


# Search forms whose results the page only draws once the form is sent: send it in the
# browser, then record the requests that brought the list, the list, and the form, to write a
# reader from. (Oct 2026: Amkor's SuccessFactors site draws its list over DWR calls, 10 to a
# page or 50 when asked, and a posting opens on its own; its search reads it that way now.)
FORM_PROBES: dict[str, tuple[str, str]] = {}
FORMS_JS = r"""() => [...document.forms].slice(0, 6).map((f) => ({
  id: f.id, name: f.getAttribute('name'), action: f.getAttribute('action'), method: f.getAttribute('method'),
  fields: [...f.elements].slice(0, 40).map((e) => ({tag: e.tagName, type: e.type, name: e.name, id: e.id,
    value: String(e.value || '').slice(0, 80), shown: !!(e.offsetWidth || e.offsetHeight),
    label: ((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || e.innerText || '')
      .replace(/\s+/g, ' ').trim().slice(0, 60)}))}))"""
REQ_LINKS_JS = r"""() => {
  const links = [...document.querySelectorAll('a[href]')]
    .filter((a) => /career_job_req_id|job_listing&|jobReqId|requisition/i.test(a.getAttribute('href') || ''));
  const first = links[0];
  const box = first && (first.closest('table') || first.parentElement);
  return {count: links.length,
          links: links.slice(0, 12).map((a) => {
            const row = a.closest('tr') || a.parentElement;
            return {href: a.href.slice(0, 400), text: (a.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 120),
                    row: (row.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300)};
          }),
          markup: box ? box.outerHTML.replace(/\s+/g, ' ').slice(0, 6000) : null};
}"""


async def probe_form(name: str, url: str, press: str) -> dict[str, Any]:
    await server.browser.page()
    ctx = server.browser._ctx  # test script reaching into the session on purpose
    assert ctx is not None  # (page() opened it)
    tab = await ctx.new_page()
    sent: list[dict[str, Any]] = []

    def on_request(r: Any) -> None:
        if r.resource_type in ("document", "xhr", "fetch"):
            sent.append({"method": r.method, "type": r.resource_type, "url": r.url[:700],
                         "post": (r.post_data or "")[:2500]})

    replies: list[Any] = []

    async def _reply(r: Any) -> dict[str, Any]:
        try:
            body = await r.text()
        except Exception as e:
            body = f"unreadable: {e}"
        return {"url": r.url[:300], "type": r.headers.get("content-type", "")[:60], "chars": len(body),
                "body": body[:6000]}

    def on_response(r: Any) -> None:
        if ".dwr" in r.url:  # SuccessFactors' older pages talk to their server over DWR
            replies.append(asyncio.ensure_future(_reply(r)))

    tab.on("request", on_request)
    tab.on("response", on_response)
    rec: dict[str, Any] = {"form_probe": name, "url": url}
    try:
        await tab.goto(url, wait_until="domcontentloaded", timeout=45000)
        await tab.wait_for_timeout(8000)
        decline = tab.get_by_role("button", name=re.compile(r"^(reject|decline)( all)?$|necessary only", re.I))
        if await decline.count():
            await decline.first.click(timeout=5000)
            rec["cookies"] = "declined"
        rec["title"] = await tab.title()
        rec["forms"] = await tab.evaluate(FORMS_JS)
        rec["frames"] = [f.url[:300] for f in tab.frames if f is not tab.main_frame][:5]
        rec["before"] = await tab.evaluate(REQ_LINKS_JS)
        rec["requests_before"] = sent[:20]
        n = len(sent)
        button = tab.get_by_role("button", name=re.compile(press, re.I)).or_(
            tab.locator(f"input[type=submit][value*='{press}' i], input[type=button][value*='{press}' i]")).first
        rec["button"] = await button.evaluate("(e) => e.outerHTML.replace(/\\s+/g, ' ').slice(0, 800)")
        await button.click(timeout=10000)
        await tab.wait_for_timeout(9000)
        rec["url_after"] = tab.url
        rec["requests_after"] = sent[n:n + 20]
        rec["after"] = await tab.evaluate(REQ_LINKS_JS)
        rec["text_after"] = re.sub(r"\s+", " ", await tab.inner_text("body"))[:2000]
        # more to a page: what's sent, and how many show
        per_page = tab.locator("li.per_page select")
        if await per_page.count():
            n = len(sent)
            await per_page.first.select_option("50")
            await tab.wait_for_timeout(6000)
            rec["requests_per_page"] = sent[n:n + 10]
            rec["after_per_page"] = (await tab.evaluate(REQ_LINKS_JS))["count"]
        rec["replies"] = [await r for r in replies[:6]]
        # a posting, opened on its own (without the session's _s.crb), in a fresh tab and over HTTP
        links = (rec["after"] or {}).get("links") or []
        if links:
            posting = re.sub(r"&_s\.crb=[^&]*", "", links[0]["href"])
            rec["posting_url"] = posting
            page = await ctx.new_page()
            try:
                await page.goto(posting, wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(6000)
                rec["posting_title"] = await page.title()
                rec["posting_url_after"] = page.url
                rec["posting_text"] = re.sub(r"\s+", " ", await page.inner_text("body"))[:3000]
            finally:
                await page.close()
            import httpx

            from job_apply.postings import USER_AGENT
            async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, follow_redirects=True,
                                         timeout=30) as client:
                r = await client.get(posting)
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
            i = text.find(links[0]["text"][:20])
            rec["posting_http"] = {"status": r.status_code, "final_url": str(r.url)[:300], "chars": len(r.text),
                                   "has_title": i >= 0, "around_title": text[max(0, i - 200):i + 1500] if i >= 0
                                   else text[:1500]}
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        await tab.close()
    return rec


# JSON a job board's page calls for, asked for directly: cold, and again after loading the
# board's page in the same client (for its cookies), then through the page itself with a
# bigger page size: {name: (call's address, board page)}. (Oct 2026: Benchmark's Infor
# CloudSuite list timed out two times in three when asked directly; its page's own call,
# asked for 200, brought all 197 postings.)
JSON_PROBES: dict[str, tuple[str, str]] = {}


async def probe_json(name: str, url: str, warm: str | None = None) -> dict[str, Any]:
    import httpx

    from job_apply.postings import USER_AGENT

    rec: dict[str, Any] = {"json_probe": name, "url": url}

    def summary(data: Any) -> dict[str, Any]:
        view = data.get("dataViewSet") if isinstance(data, dict) else None
        if not isinstance(view, dict):
            return {"keys": sorted(data)[:30] if isinstance(data, dict) else type(data).__name__}
        items = view.get("data") or []
        field = lambda it, k: ((it.get("fields") or {}).get(k) or {}).get("value")  # noqa: E731
        return {"paging": view.get("pagingInfo"), "count": len(items),
                "ids": [it.get("resourceId") for it in items[:5]], "titles": [field(it, "Description") for it in items],
                "places": [field(it, "LocationOfJobDescriptionForSort") for it in items],
                "first": [{k: str(v.get("value") if isinstance(v, dict) else v)[:600]
                           for k, v in (it.get("fields") or {}).items()} for it in items[:2]],
                "item_keys": sorted(items[0]) if items else []}

    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
                                 follow_redirects=True, timeout=45) as client:
        for label in ("warm", "cold") if warm else ("cold",):
            try:
                if label == "warm" and warm:
                    w = await client.get(warm)
                    rec["warm_page"] = {"status": w.status_code, "cookies": sorted(client.cookies.keys())}
                r = await client.get(url)
                out: dict[str, Any] = {"status": r.status_code, "type": r.headers.get("content-type", "")[:60],
                                       "chars": len(r.text)}
                try:
                    out.update(summary(r.json()))
                except ValueError:
                    out["text"] = r.text[:1500]
            except Exception as e:  # each way of asking on its own
                out = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            rec[label] = out
            client.cookies.clear()
    if warm:  # the board's page makes the call itself, asked for 200 at a time
        part = urlsplit(url).path.rsplit("/", 1)[-1]
        try:
            data = await server.browser.capture_json(
                warm, part, timeout=40000, rewrite_url=lambda u: re.sub(r"pagesize=\d+", "pagesize=200", u))
            rec["browser"] = summary(data)
        except Exception as e:
            rec["browser"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    return rec


# Buttons that open a menu drawn by the page's script: press one in the browser and record
# the menu that appears around a text it shows. (Qorvo's "Apply now ▾" opens a menu of ways
# to apply that isn't in the page's HTML.)
MENU_PROBES = {
    "Qorvo": ("https://careers.qorvo.com/job/Chandler-Analog-Design-Intern-AZ-85226/1421977600/", "Apply now",
              "Apply with LinkedIn"),
}
MENU_JS = r"""(needle) => {
  const hits = [...document.querySelectorAll('body *')].filter((e) => e.children.length < 3
    && (e.textContent || '').includes(needle));
  return hits.slice(0, 3).map((hit) => {
    let box = hit;
    for (let i = 0; i < 4 && box.parentElement && box.parentElement !== document.body; i++) box = box.parentElement;
    return {
      html: box.outerHTML.replace(/\s+/g, ' ').slice(0, 5000),
      parts: [...box.querySelectorAll('a, button, [role], li')].slice(0, 20).map((e) => ({
        tag: e.tagName, role: e.getAttribute('role'), cls: e.className && String(e.className).slice(0, 80),
        href: e.getAttribute('href'), title: e.getAttribute('title'), aria: e.getAttribute('aria-label'),
        text: (e.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 60),
        shown: !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length)})),
    };
  });
}"""


async def probe_menu(name: str, url: str, press: str, needle: str) -> dict[str, Any]:
    await server.browser.page()
    ctx = server.browser._ctx  # test script reaching into the session on purpose
    assert ctx is not None  # (page() opened it)
    tab = await ctx.new_page()
    rec: dict[str, Any] = {"menu_probe": name, "url": url}
    try:
        await tab.goto(url, wait_until="domcontentloaded", timeout=45000)
        await tab.wait_for_timeout(6000)
        rec["before"] = await tab.evaluate(MENU_JS, needle)
        button = tab.get_by_role("button", name=press).or_(tab.get_by_role("link", name=press)).first
        rec["button"] = await button.evaluate("(e) => e.outerHTML.replace(/\\s+/g, ' ').slice(0, 1500)")
        await button.click(timeout=10000)
        await tab.wait_for_timeout(2500)
        rec["after"] = await tab.evaluate(MENU_JS, needle)
        # the menu beside the button, and everything on the page labelled "apply", by text or attribute
        rec["menu_html"] = await button.evaluate("""(b) => {
          const g = b.closest('.btn-group, .dropdown, .applylink') || b.parentElement;
          const m = g && g.querySelector('.dropdown-menu, [role="menu"], ul');
          return (m || g).outerHTML.replace(/\\s+/g, ' ').slice(0, 4000);
        }""")
        rec["apply_bits"] = await tab.evaluate("""() => [...document.querySelectorAll('a, button, [role], li')]
          .filter((e) => /apply/i.test((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '')
            + ' ' + (e.children.length < 3 ? e.textContent : '')))
          .slice(0, 20).map((e) => ({tag: e.tagName, role: e.getAttribute('role'), aria: e.getAttribute('aria-label'),
            title: e.getAttribute('title'), cls: String(e.className || '').slice(0, 80), href: e.getAttribute('href'),
            text: (e.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 60),
            shown: !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length),
            html: e.outerHTML.replace(/\\s+/g, ' ').slice(0, 300)}))""")
        rec["url_after"] = tab.url
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        await tab.close()
    return rec


async def probe_http(name: str, url: str, selector: str) -> dict[str, Any]:
    import httpx
    from bs4 import BeautifulSoup

    from job_apply.postings import USER_AGENT

    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                                 follow_redirects=True, timeout=30) as client:
        r = await client.get(url)
    soup = BeautifulSoup(r.text, "html.parser")
    if selector.startswith("text:"):  # the markup around each place the page says this
        found: list[Any] = []
        for hit in soup.find_all(string=re.compile(re.escape(selector[5:])))[:4]:
            box = hit.parent
            if box is None:
                continue
            for _ in range(4):
                box = box.parent if box.parent is not None and box.parent.name != "body" else box
            found.append(box)
    else:
        found = soup.select(selector)[:8]
    return {"http_probe": name, "url": url, "status": r.status_code, "final_url": str(r.url), "chars": len(r.text),
            "parts": [re.sub(r"\s+", " ", str(e))[:4000] for e in found]}


# Job links as a page (or one of its frames) draws them, with the text of the card around
# each and a little of its markup, to write a reader for a new job board from.
JOB_LINKS_JS = r"""() => {
  const out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href;
    if (!/\/job|find-your-job\/.+|jobid|requisition|\/detail\/|\/opening|\/position/i.test(href)) continue;
    let card = a;
    for (let i = 0; i < 4 && card.parentElement && (card.innerText || '').length < 80; i++) card = card.parentElement;
    out.push({href, text: (a.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 120),
              card: (card.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300),
              html: card.outerHTML.replace(/\s+/g, ' ').slice(0, 700)});
    if (out.length >= 12) break;
  }
  return out;
}"""

# Hosts of the job systems the search knows, or might learn: a careers page's links to one
# of these say where its openings really live.
ATS_HOST = re.compile(r"myworkdayjobs|myworkdaysite|myworkday\.com|icims\.com|applicantstack|greenhouse\.io|lever\.co|"
                      r"eightfold\.ai|successfactors|sapsf|oraclecloud|smartrecruiters|phenompeople|paylocity|ultipro|"
                      r"ukg|adp\.com|bamboohr|jobvite|taleo|workable|recruitee|ashbyhq|breezy|applytojob|"
                      r"dayforce|hrmos|softgarden", re.I)


_PLACE_KEY = re.compile(r"locat|city|country|state|region|address|place|site", re.I)


def _places(value: Any, key: str = "", depth: int = 0) -> list[str]:
    """Location-like values in a job record: 'jobOpening.locations[0].city=Corona'."""
    if depth > 5:
        return []
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _places(v, f"{key}.{k}" if key else str(k), depth + 1)]
    if isinstance(value, list):
        return [p for i, v in enumerate(value[:5]) for p in _places(v, f"{key}[{i}]", depth + 1)]
    if isinstance(value, (str, int, float)) and str(value) and _PLACE_KEY.search(key):
        return [f"{key}={str(value)[:60]}"]
    return []


async def probe_page(name: str, url: str) -> dict[str, Any]:
    await server.browser.page()
    ctx = server.browser._ctx  # test script reaching into the session on purpose
    assert ctx is not None
    tab = await ctx.new_page()  # a tab of its own, not a popup, so it never becomes the current one
    seen: list[dict[str, Any]] = []

    samples: list[Any] = []

    def on_response(r: Any) -> None:
        ctype = r.headers.get("content-type", "")
        infor = "inforcloudsuite.com" in r.url and r.request.resource_type in ("xhr", "fetch")
        if "json" in ctype or "/api/" in r.url or infor:
            keep = 1500 if ("recruitingCEJobRequisitions" in r.url or "pcsx/search" in r.url) else 300
            seen.append({"method": r.request.method, "status": r.status, "url": r.url[:keep], "type": ctype[:40]})
            if "/discover/v2/" in r.url:  # ASML's job search (Sitecore Discover): keep the request and an answer
                samples.append(asyncio.ensure_future(_sample(r)))
            elif infor or any(part in r.url for part in ("jobPublication/list.json", "job-posting-previews/search",
                                                           "LoadSearchResults", "/services/recruiting/v1/jobs",
                                                           "/recruiting/career/v1/jobs")):
                # SUSS's job list; Paycom's (Ebara); UKG Pro's (Nikon); SuccessFactors' newer one
                # (Edwards), and the call its posting pages make; Infor's (Benchmark)
                samples.append(asyncio.ensure_future(_sample(r, 4000)))

    async def _sample(r: Any, keep: int = 1500) -> dict[str, Any]:
        try:
            body = await r.text()
        except Exception as e:
            body = f"unreadable: {e}"
        out: dict[str, Any] = {"url": r.url[:600], "request": (r.request.post_data or "")[:3000],
                               "response": body[:keep]}
        try:  # a list of openings (SUSS; Paycom's under a key): the fields one has, and a whole one
            items = json.loads(body)
            if isinstance(items, dict):
                out["keys"] = sorted(items)[:20]
                items = next((v for v in items.values() if isinstance(v, list) and v and isinstance(v[0], dict)), items)
            if isinstance(items, list) and items and isinstance(items[0], dict):
                out["count"] = len(items)
                out["item_keys"] = sorted(items[0])
                out["first_item"] = json.dumps({k: v for k, v in items[0].items()
                                                if not isinstance(v, str) or len(v) < 300}, default=str)[:3000]
                # where each one is: any location-like values, wherever they sit in the item
                out["places"] = [{"title": str(i.get("position") or i.get("jobTitle") or i.get("title") or "")[:80],
                                  "lang": i.get("language"), "where": _places(i)[:6]} for i in items[:100]]
        except Exception:
            pass
        try:  # the answer's shape: totals, filter names and values, where the openings are
            out["widgets"] = [{
                "keys": sorted(k for k in w if k not in ("content", "facet")),
                "total_item": w.get("total_item"),
                "facets": {f.get("name"): [v.get("text") for v in f.get("value") or []][:20]
                           for f in w.get("facet") or []},
                "locations": [c.get("job_location") for c in w.get("content") or []],
            } for w in json.loads(body).get("widgets") or []]
        except Exception:
            pass
        return out

    tab.on("response", on_response)
    rec: dict[str, Any] = {"probe": name, "url": url}
    try:
        resp = await tab.goto(url, wait_until="domcontentloaded", timeout=45000)
        rec["document_status"] = resp.status if resp else None
        await tab.wait_for_timeout(12000)
        rec["title"] = await tab.title()
        rec["json_calls"] = seen[:30]
        text = re.sub(r"\s+", " ", await tab.inner_text("body"))
        rec["text_sample"], rec["text_more"] = text[:500], text[500:3500]
        if samples:
            rec["api_samples"] = [await s for s in samples[-6:]]
        # job links as the page draws them (and its frames: iCIMS lists jobs in one), with the
        # text of the card around each and the card's markup
        job_links: list[Any] = []
        for frame in tab.frames:
            try:
                job_links += await frame.evaluate(JOB_LINKS_JS)
            except Exception:  # a frame that went away
                continue
        rec["job_links"] = job_links[:12]
        # Phenom career sites (Thermo Fisher) draw their search results from data in the page
        rec["phenom"] = await tab.evaluate("""() => {
          const d = window.phApp && window.phApp.ddo;
          if (!d) return null;
          const s = d.eagerLoadRefineSearch || d.refineSearch;
          return {keys: Object.keys(d).slice(0, 30), search: s ? JSON.stringify(s).slice(0, 3000) : null};
        }""")
        # where the page says the job is: elements named for a location, and JSON-LD
        rec["location_bits"] = await tab.evaluate("""() => {
          const bits = [...document.querySelectorAll('[class*="location" i], [id*="location" i], [class*="geo" i], '
            + '[itemprop*="address" i], [data-careersite-propertyid*="city" i], [data-careersite-propertyid*="state" i]')]
            .slice(0, 8).map((e) => e.outerHTML.slice(0, 300));
          const ld = [...document.querySelectorAll('script[type="application/ld+json"]')].map((s) => s.textContent.slice(0, 600));
          const text = document.body.innerText;
          const i = text.search(/location/i);
          return {bits, ld, around: i >= 0 ? text.slice(Math.max(0, i - 100), i + 300) : ''};
        }""")  # noqa: E501
        # the markup of anything that reads like an apply or sign-in button, whatever it's drawn with
        rec["apply_buttons"] = await tab.evaluate("""() => [...document.querySelectorAll('body *')]
          .filter((e) => /^\\s*(apply( now)?|quick apply|sign in)\\s*$/i.test(e.textContent || '') && e.children.length < 4)
          .slice(0, 8).map((e) => ({tag: e.tagName, type: e.type || null, html: e.outerHTML.slice(0, 500),
                                   form: e.form ? (e.form.id || e.form.getAttribute('name') || 'unnamed') : null,
                                   form_fields: e.form ? [...e.form.elements].filter((f) => /^(INPUT|SELECT|TEXTAREA)$/.test(f.tagName)
                                     && !/^(hidden|submit|button|image|reset)$/i.test(f.type || '')
                                     && !!(f.offsetWidth || f.offsetHeight)).length : null,
                                   parent: (e.parentElement ? e.parentElement.outerHTML : '').slice(0, 300)}))""")  # noqa: E501
        hrefs = await tab.evaluate("() => [...document.querySelectorAll('a[href], "
                                   "iframe[src]')].map(e => e.href || e.src)")
        rec["ats_links"] = sorted({h for h in hrefs if ATS_HOST.search(h)})[:10]
        rec["frames"] = [f.url[:200] for f in tab.frames if f is not tab.main_frame][:5]
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        await tab.close()
    return rec


async def check_sitecore(company: dict[str, Any]) -> dict[str, Any]:
    """Every page of one wording, before any location filter: is the user's area in there?"""
    found: list[Any] = []
    rec: dict[str, Any] = {"sitecore_check": company["name"]}
    try:
        await sitecore_search(server.browser.capture_json, company["search"]["sitecore"], "field service", found)
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    rec["count"] = len(found)
    rec["us_locations"] = sorted({f.location for f in found if re.search(r"\bUS\b|United States", f.location)})
    rec["arizona"] = [{"title": f.title, "location": f.location, "url": f.url} for f in found
                      if re.search(r"\bAZ\b|Arizona|Phoenix|Chandler", f.location)]
    return rec


async def check_careers_page(company: dict[str, Any], rec: dict[str, Any]) -> None:
    """Companies without a search API: can the browser read their careers page at all?"""
    rec.update(careers_url=company.get("careers_url"), ats=company.get("ats"))
    if company.get("no_search"):  # (its list entry's why: the compare's detail says it)
        rec["no_search"] = " ".join(str(company["no_search"]).split())
    opened = await server.open_application(url=company["careers_url"])
    if "error" in opened:
        rec["browser"] = {"error": opened["error"]}
        return
    form = await server.inspect_form(include_dropdown_options=False)
    text = await server.page_text(4000)
    rec["page"] = {
        "url": form["url"], "title": opened["title"], "headings": form["headings"][:6], "ats_detected": form["ats"],
        "navigation_error": opened.get("navigation_error"),
        "search_fields": [field_brief(f) for f in form["fields"] if f["kind"] in ("text", "combobox")][:5],
        "actions": [a["text"] for a in form["actions"]][:20],
        "text_sample": re.sub(r"\s+", " ", text)[:600],
    }


async def page_state() -> dict[str, Any]:
    """Where the browser was when something failed."""
    try:
        form = await asyncio.wait_for(server.inspect_form(include_dropdown_options=False), 20)
        return {"url": form["url"], "headings": form["headings"][:6], "fields": len(form["fields"]),
                "actions": [a["text"] for a in form["actions"]][:20]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("live-report"))
    ap.add_argument("--companies", default="", help="comma-separated names (default: all)")
    ap.add_argument("--fixtures", action="store_true", help="also write tests/fixtures/live/ fixtures")
    ap.add_argument("--pipeline", action="store_true", help="run the one-button apply pipeline instead")
    ap.add_argument("--fake-passwords", action="store_true",
                    help="with --pipeline: a throwaway saved password for each job system the desk takes one for, "
                         "so a run tries the sign-in once and fills in Create Account (it never creates one)")
    ap.add_argument("--parallel", type=int, default=1, help="run this many groups of employers at once")
    ap.add_argument("--shard", default="", help="I/N: only the I-th of N groups (what --parallel runs)")
    ap.add_argument("--lists", default="", help="the plugin's employer lists to check, comma-separated "
                                                "(default: semiconductor-az; e.g. phoenix-metro,semiconductor-az)")
    ap.add_argument("--role", choices=sorted(ROLES), default=None,
                    help="the kind of job to look for, with a fake applicant to match (default: technician with "
                         "--pipeline; in the search check, each employer's own list's, live_identity.LIST_ROLES)")
    ap.add_argument("--profile-shape", choices=live_profile.PROFILE_SHAPES, default="plain",
                    help="with --pipeline: the fake profile as it is (plain), or written as a person might by hand "
                         "(awkward: its job with no end date, two coursework entries at one school with no degree, a "
                         "GED, a second phone; live_profile.awkward). Sundays' awkward check")
    ap.add_argument("--plus", action="store_true",
                    help="with --test-identity: its inbox's own \"+employer\" address at each employer, to see which "
                         "sites take one (a probe: Gmail delivers them all to the one inbox)")
    ap.add_argument("--everywhere", action="store_true",
                    help="with --test-identity: at every employer with a search on the lists in "
                         "live_identity.LIST_ROLES, each with its list's role (semiconductor-az: technician jobs, "
                         "phoenix-metro: HR, las-vegas: IT, hourly lists: store jobs), not only "
                         "test_identity_employers.yaml's (the owner's call, Oct 11); the ones with no "
                         "search are said on LIVE_SKIPPED lines")
    ap.add_argument("--machine", default="",
                    help="with --test-identity: M/N, this machine's share of the run on N machines at once (0-based): "
                         "its groups are the M-th of every N of live_identity.arrange's, so a code-sending system's "
                         "employers stay in one group on one machine")
    ap.add_argument("--test-identity", action="store_true",
                    help="with --pipeline: apply as the test identity (LIVE_TEST_EMAIL, LIVE_TEST_EMAIL_PASSWORD and "
                         "LIVE_TEST_SITE_PASSWORD; scripts/TEST_IDENTITY.md) at the employers in "
                         "scripts/test_identity_employers.yaml: it makes accounts and reads their emailed codes, "
                         "and never submits")
    ap.add_argument("--security-answers", action="store_true",
                    help="with --test-identity: answer an account form's security questions on the desk's card, as "
                         "a person would there (a question from its list, an answer made from the site password), "
                         "so the run goes on into the application (the owner's call, Oct 14; Edward Jones' BrassRing)")
    ap.add_argument("--derived-password", action="store_true",
                    help="with --test-identity: Workday's saved password is one derived from the site password "
                         "(scripts/live_probes.py), which the site refuses, so the desk resets the site to it: the "
                         "weekly reset probe's first pass (its second, without this, resets it back)")
    ap.add_argument("--tailored-resume", action="store_true",
                    help="with --pipeline: a clearly marked tailored test resume in each job's folder before the desk "
                         "applies (the weekly tailored-resume probe, scripts/live_probes.py)")
    ap.add_argument("--save-postings", type=Path, default=None, metavar="DIR",
                    help="the search check: each job system's first posting API answer, scrubbed, as DIR/<system>.json "
                         "(the posting readers' offline fixtures, tests/fixtures/postings)")
    args = ap.parse_args()
    if args.save_postings and args.pipeline:
        print("--save-postings goes with the search check, not --pipeline. Nothing was run.", file=sys.stderr)
        return 2
    global SAVE_POSTINGS
    SAVE_POSTINGS = args.save_postings
    if args.derived_password and not args.test_identity:
        print("--derived-password goes with --test-identity. Nothing was run.", file=sys.stderr)
        return 2
    if args.tailored_resume and not args.pipeline:
        print("--tailored-resume goes with --pipeline. Nothing was run.", file=sys.stderr)
        return 2
    if args.security_answers and not args.test_identity:
        print("--security-answers goes with --test-identity. Nothing was run.", file=sys.stderr)
        return 2
    if args.machine and not args.test_identity:
        print("--machine goes with --test-identity. Nothing was run.", file=sys.stderr)
        return 2
    if args.everywhere and not args.test_identity:
        print("--everywhere goes with --test-identity. Nothing was run.", file=sys.stderr)
        return 2
    if args.plus and not args.test_identity:
        print("--plus goes with --test-identity. Nothing was run.", file=sys.stderr)
        return 2
    if args.profile_shape != "plain":
        # (the test identity applies as itself, accounts and all; a stop page is decided again offline with the
        # plain profile, fixtures.REPLAY_PROFILE; the search check applies with no profile)
        clash = next((flag for flag, on in (("--test-identity", args.test_identity), ("--fixtures", args.fixtures))
                      if on), None)
        if clash or not args.pipeline:
            said = f"goes without {clash}" if clash else "goes with --pipeline"
            print(f"--profile-shape {args.profile_shape} {said}. Nothing was run.", file=sys.stderr)
            return 2
    if args.test_identity:  # before anything else: without its inbox and passwords, nothing runs
        problem = live_identity.env_problem(os.environ) if args.pipeline else \
            "--test-identity goes with --pipeline. Nothing was run."
        if problem:
            print(problem, file=sys.stderr)
            return 2
    args.out.mkdir(parents=True, exist_ok=True)
    if args.test_identity:
        EMPLOYERS[:] = start_test_identity(announce=not args.shard, everywhere=args.everywhere,
                                           derived=args.derived_password)
        if args.everywhere and not args.shard and args.machine.split("/")[0] in ("", "0"):  # (once a run)
            say_skipped()
        global PLUS, SECURITY_ANSWERS
        PLUS = args.plus
        SECURITY_ANSWERS = args.security_answers
    else:
        mask_broad_email()
    global TAILORED, SHAPE
    TAILORED = args.tailored_resume
    SHAPE = args.profile_shape
    if SHAPE != "plain" and not args.shard:
        print(f"Profile shape: {SHAPE} (live_profile.{SHAPE}).", flush=True)
    use_role(args.role or "technician")
    if args.lists and not TEST_IDENTITY:  # as a person's own companies.yaml names them, in this run's own home
        (_HOME / "companies.yaml").write_text(yaml.safe_dump({"lists": [n.strip() for n in args.lists.split(",")
                                                                        if n.strip()]}), encoding="utf-8")
    if args.parallel > 1 and not args.shard:
        return await parallel_main(args)
    wanted = [n.strip().lower() for n in args.companies.split(",") if n.strip()]
    pool = load_companies()
    if TEST_IDENTITY:  # its employers only, in its file's order
        by_name = {c["name"]: c for c in pool}
        for name in [n for n in ROLE_AT if n not in by_name]:
            print(f"{live_identity.EMPLOYERS_FILE.name}: no employer named {name!r} in the plugin's lists", flush=True)
        pool = [by_name[n] for n in ROLE_AT if n in by_name]
    companies = [c for c in pool if not wanted or any(w in c["name"].lower() for w in wanted)]
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        if TEST_IDENTITY:  # its groups keep a system's employers together (live_identity.arrange)
            m, machines = (int(x) for x in (args.machine or "0/1").split("/"))
            mine = set(live_identity.arrange(EMPLOYERS, n * machines)[m + i * machines])
            companies = [c for c in companies if c["name"] in mine]
        elif args.pipeline:
            companies = companies[i::n]
        else:  # (the search check: a Workday data centre's employers in one process)
            companies = live_identity.data_centre_groups(companies, n)[i]
    elif TEST_IDENTITY and args.machine:  # one group on this machine
        m, machines = (int(x) for x in args.machine.split("/"))
        mine = set(live_identity.arrange(EMPLOYERS, machines)[m])
        companies = [c for c in companies if c["name"] in mine]
    if args.pipeline:
        if args.fake_passwords and not TEST_IDENTITY:  # (the test identity's own passwords are in place)
            from job_apply.pipeline import DESK_PASSWORDS
            for name in DESK_PASSWORDS:  # this run's environment only; never written anywhere
                os.environ[f"JOB_APPLY_SECRET_{name.upper()}"] = f"Throwaway-{secrets.token_urlsafe(12)}-1!"
        return await pipeline_main(companies, args.out, args.fixtures)

    roles = {} if args.role else live_identity.search_roles()  # (each employer asked for its own list's jobs)
    records = []
    for company in companies:
        if (role := roles.get(company["name"])) and role != ROLE:
            use_role(role)
        started = time.time()
        rec: dict[str, Any] = {"company": company["name"]}
        try:
            if company.get("search"):
                await asyncio.wait_for(check_company(company, args.out, args.fixtures, rec), COMPANY_TIMEOUT)
            else:
                await asyncio.wait_for(check_careers_page(company, rec), 60)
        except Exception as e:
            rec["crash"] = f"{type(e).__name__}: {str(e)[:300]}"
            rec["trace"] = crash_trace(traceback.format_exc())
            rec["page_at_crash"] = await page_state()
            await server.close_browser()  # start the next company with a fresh browser
        rec["seconds"] = round(time.time() - started, 1)
        records.append(rec)
        print("\nLIVE_RESULT " + json.dumps(rec, default=str), flush=True)

    for company in companies:
        if "sitecore" in (company.get("search") or {}):
            check = await asyncio.wait_for(check_sitecore(company), 120)
            print("LIVE_SITECORE " + json.dumps(check, default=str), flush=True)
    for name, url in PROBES.items():
        if wanted and not any(w in name.lower() for w in wanted) or args.shard and not args.shard.startswith("0/"):
            continue  # (one group checks these, not every one)
        try:
            probe = await asyncio.wait_for(probe_page(name, url), 90)
        except Exception as e:
            probe = {"probe": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        print("LIVE_PROBE " + json.dumps(probe, default=str), flush=True)
    for name, (url, press, needle) in MENU_PROBES.items():
        if wanted and not any(w in name.lower() for w in wanted):
            continue
        try:
            probe = await asyncio.wait_for(probe_menu(name, url, press, needle), 90)
        except Exception as e:
            probe = {"menu_probe": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        print("LIVE_MENU " + json.dumps(probe, default=str), flush=True)
    for name, (url, press) in FORM_PROBES.items():
        if wanted and not any(w in name.lower() for w in wanted):
            continue
        try:
            probe = await asyncio.wait_for(probe_form(name, url, press), 150)
        except Exception as e:
            probe = {"form_probe": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        print("LIVE_FORM " + json.dumps(probe, default=str), flush=True)
    for name, (url, warm) in JSON_PROBES.items():
        if wanted and not any(w in name.lower() for w in wanted):
            continue
        try:
            probe = await asyncio.wait_for(probe_json(name, url, warm), 90)
        except Exception as e:
            probe = {"json_probe": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        print("LIVE_JSON " + json.dumps(probe, default=str), flush=True)
    for name, (url, selector) in HTTP_PROBES.items():
        if wanted and not any(w in name.lower() for w in wanted):
            continue
        try:
            probe = await asyncio.wait_for(probe_http(name, url, selector), 60)
        except Exception as e:
            probe = {"http_probe": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        print("LIVE_HTTP " + json.dumps(probe, default=str), flush=True)

    await server.close_browser()
    _save(args.out / "report.json", json.dumps(records, indent=2, default=str))
    lines = ["| Company | AZ matches | Posting | Form fields | Autofilled | Failed | Notes |",
             "|---|---|---|---|---|---|---|"]
    for r in records:
        s = r.get("search_az") or {}
        p = r.get("posting") or {}
        lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(*map(_cell, (
            r["company"],
            s.get("error") or s.get("count", "–"),
            p.get("error", "")[:40] or p.get("parse_method", "–"),
            len((r.get("form") or {}).get("fields", [])) if "form" in r else "–",
            len((r.get("autofill") or {}).get("filled", [])) if "autofill" in r else "–",
            len((r.get("autofill") or {}).get("failed", [])) if "autofill" in r else "–",
            (r.get("crash") or (r.get("browser") or {}).get("error") or (r.get("page") or {}).get("title", ""))[:60],
        ))))
    _save(args.out / "report.md", "\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


# Each application goes as far as the rules let it, for the most to fix from (the owner, Oct 13): a round of the
# desk's work is given 5 minutes (ASML's and NXP's Workday took longer than 3 after their sign-in, run 56), the
# questions it asks are answered for up to 5 rounds, and a stop on a page is pressed Resume once, as a person
# would, to see what a second try does (a site's error that clears, a step that saves late). Bot checks, sign-ins
# and what the rules leave to the person stay where they stop
PIPELINE_WAIT = 300
QUESTION_ROUNDS = 5
RESUME_ROUNDS = 1


SHOT_CHARS = 48_000  # a screenshot's base64, at most, on its line of the log


async def print_shot(name: str, page: Any) -> None:
    """A small screenshot in the log, where it can be read without the run's artifacts. Never at
    the broad check's INBOX_AT employers, whose profile has the test inbox's address."""
    import base64

    if page is None or page.is_closed():
        return
    if INBOX_IN_PROFILE:  # (masking reads text: a filled box in a picture would show the test inbox's address)
        print(f"\nLIVE_SHOT {json.dumps(name)} left out: the page may show the test inbox's address", flush=True)
        return
    try:
        for quality in (35, 20, 10):  # well under 64 KiB a line: one longer was cut there, and the
            # employer's record printed after it ran on into it (lost to live_compare.py, Oct 2026)
            shot = base64.b64encode(await page.screenshot(type="jpeg", quality=quality, full_page=False,
                                                          scale="css")).decode()
            if len(shot) <= SHOT_CHARS:
                print(f"\nLIVE_SHOT {json.dumps(name)} {shot}", flush=True)
                return
        print(f"\nLIVE_SHOT {json.dumps(name)} too large to print", flush=True)
    except Exception as e:
        print(f"\nLIVE_SHOT {json.dumps(name)} failed: {e}", flush=True)


# A Social Security Number asked for: never made up, not even a throwaway one (Clark County School District's Taleo
# refused "0", run 147): the applicant's own, and as far as a run goes for the test identity
# (the number itself: never "worked for the Social Security Administration")
_SSN = re.compile(r"\bsocial security (?:number|no\b|#)|\bssn\b|\bsocial insurance number\b", re.I)
# "On a scale of 1-5", "on a scale from 1 to 10": its top (UCT's UKG Pro, run 147, kept only a number in its box)
_SCALE = re.compile(r"\bscale (?:of|from) (\d+)\s*(?:-|\u2013|\u2014|to)\s*(\d+)", re.I)


# A box that would say who the applicant is: a veteran's classification, a disability, a race or an ethnicity, a gender
# identity (Mayo Clinic's Oracle "Disabled Veteran" and three more, run 158, all ticked "Yes" and kept with the test
# identity's profile there): the fake applicant claims none
_SELF_ID_BOX = re.compile(r"\bveterans?\b|\bdisab|\bhispanic\b|\blatino|\bafrican\b|\bwhite\b|\basian\b|"
                          r"\bnative (?:american|hawaiian|alaska)|\bpacific islander|\bamerican indian|"
                          r"\btwo or more races|\btransgender\b|\bnon-?binary\b|\bsexual orientation", re.I)

# (never "if I am ...", which claims nothing: Hilton's privacy box ends "contact information if I am an individual
# with a disability who requires accommodation", and its No left the required box unticked for five rounds, Dec 17)
_CLAIMS = re.compile(r"(?<!\bif )\bI(?: am|'m| identify| have (?:a |been )?(?:disab|served))\b", re.I)
_LEAST_AGE = re.compile(r"\bat least (?:1[4-9]|2[01])(?: years)? (?:of age|old)\b"
                        # ("sixteen (16) years old or older": Michaels', the run of Dec 26, was answered No)
                        r"|\b(?:1[4-9]|2[01])\b\)?(?: years)?(?: of age| old)?,? or (?:older|over|above)\b"
                        r"|\b(?:over|above) the age of (?:1[4-9]|2[01])\b", re.I)
_AGE_RANGE = re.compile(r"\b(?:1[4-9]|2[01])\b.{0,8}(?:years?\b|\+)|\bunder (?:1[4-9]|2[01])\b", re.I)
_UNDER_AGE = re.compile(r"\b(?:under|below|less than|younger)\b", re.I)
# A question a date answers, by its words (a box that is one says so too, or in its refusal: "this box takes a date"):
# "What date are you available to start?" (Texas Roadhouse), "Date available for work:" (Five Below), "Start Date*",
# "Availability to Start"; never "true and correct as of this date", nor a period ("notice period to start")
_ASKS_DATE = re.compile(r"\b(?:what|which|earliest|the) date\b|\bdate (?:available|you|of availability|when|on which)\b"
                        r"|\b(?:start(?:ing)?|begin(?:ning)?|end(?:ing)?|available|availability|graduation|hire|"
                        r"completion|expiration) date\b|\bavailab(?:le|ility) to (?:start|begin)\b"
                        r"|\bwhen (?:can|could|would|will|are) you (?:be )?(?:able |available )?(?:to )?"
                        r"(?:start|begin)\b"
                        r"|\bdate of birth\b", re.I)


def _fake_date(q: dict[str, Any], label: str) -> str:
    """A date for a question one answers (_ASKS_DATE, or the box's own word), two weeks from now ("End Date": two
    months; a graduation's or a birth's: past), as the question writes it, else as an American form does
    ("01/04/2027"). "" for any other question."""
    if not (_ASKS_DATE.search(label) or re.search(r"\btakes a date\b", str(q.get("error") or ""))
            or q.get("input_type") in ("date", "month") or q.get("date")):
        return ""
    today = datetime.date.today()
    day = datetime.date(1995, 6, 15) if re.search(r"\bbirth\b", label, re.I) else \
        datetime.date(2015, 5, 15) if re.search(r"\bgraduat|\bcompletion\b", label, re.I) else \
        today + datetime.timedelta(days=730 if re.search(r"\bexpir", label, re.I) else
                                   60 if re.search(r"\bend(?:ing)? date\b", label, re.I) else 14)
    form = re.search(r"\bmm\s*([/-])\s*(dd\s*[/-]\s*)?(yyyy|yy)\b", f"{label} {q.get('placeholder') or ''}", re.I)
    if form is None:
        return day.strftime("%m/%d/%Y")
    parts = ["%m", *(["%d"] if form[2] else []), "%Y" if len(form[3]) == 4 else "%y"]
    return day.strftime(form[1].join(parts))


def _fake_pay(label: str) -> str:
    """The pay a box asks for, by the time it asks it for: an hour's, a week's or a month's (Texas Roadhouse's "Desired
    wages per week?" was given 50000), else a year's, which one that takes either ("hourly rate or salary") gets too."""
    if re.search(r"\bsalary\b.{0,20}\b(?:or|and|/)|(?:\bor|\band|/)\s*(?:annual )?salary\b|\bannual|\byear",
                 label, re.I) and not re.search(r"\bmonthly\b", label, re.I):
        return "50000"
    for asked, rate in ((r"\bhourly\b|\b(?:per|an|each) hour\b|/ ?h(?:ou)?r\b", "18"),
                        (r"\bweekly\b|\b(?:per|a|each) week\b", "700"),
                        (r"\bmonthly\b|\b(?:per|a|each) month\b", "4000")):
        if re.search(asked, label, re.I):
            return rate
    return "50000"


_ACKNOWLEDGES = re.compile(r"\backnowledg|\b(?:have )?read\b|\bcertif|\bagree|\bunderstand|\bconsent|\battest", re.I)


def asks_ssn(q: dict[str, Any]) -> bool:
    """Does the question ask for a Social Security Number (_SSN)?"""
    return bool(_SSN.search(str(q.get("label") or "")))


def crash_trace(text: str) -> str:
    """A crash's traceback as the record keeps it: the desk's and the check's own frames (where in job_apply or
    scripts it was, each with its line of code), then the traceback's last 1,500 characters. The tail alone was all
    Playwright's and asyncio's when a 45-minute hang at Boeing was cut off (the run of Nov 25): not which call hung."""
    lines = text.splitlines()
    own = [f"{line.strip()} | {lines[i + 1].strip() if i + 1 < len(lines) else ''}"
           for i, line in enumerate(lines)
           if line.lstrip().startswith("File ") and re.search(r"[\\/](job_apply|scripts)[\\/][^\\/]+\.py", line)
           and "site-packages" not in line]
    return "\n".join([*own[-25:], "...", text[-1500:]]) if own else text[-1500:]


_NEITHER = re.compile(r"\s*(?:neither|never|none)\b", re.I)
_WEEKS_HOURS = re.compile(r"\bhours\b.{0,60}\b(?:(?:each|per|a|every) week|weekly)\b", re.I)


def fake_answer(q: dict[str, Any]) -> Any:
    """A throwaway answer for a question the fake profile can't answer (this run only). None for a Social Security
    Number (asks_ssn): never made up."""
    if asks_ssn(q):
        return None
    options = [o for o in q.get("options") or []
               if o and not is_empty_value(o) and not re.match(r"^(select|choose|--|please)", o, re.I)]
    if q.get("kind") == "checkbox":  # (an acknowledgement naming them, "I have read the EEO statement ...", is ticked;
        label = str(q.get("label") or "")  # never one that claims one, "I certify that I am a disabled veteran")
        claims = _SELF_ID_BOX.search(label) and (not _ACKNOWLEDGES.search(label) or _CLAIMS.search(label))
        return "No" if claims else "Yes"
    # a list whose choices hadn't drawn when the desk read it: the answer it tried, the profile's (Valley Health's iCIMS
    # Country and State, run 160: "Test answer" matched nothing, round after round)
    if not options and (tried := re.search(r"'([^']+)' doesn't match any option: \[\]", str(q.get("error") or ""))):
        return tried.group(1)
    # a list of countries under a section that names one (U.S. Bank's Workday "Citizenship Status", the runs of Nov
    # 13 and 15: the country applied in, then the status there; any other country opens an empty list): that country
    section = " ".join(str(q.get("section") or "").split()).casefold()
    if section and (named := next((o for o in options if o.casefold() == section), None)):
        return named
    # (the list drawn only as far as its first dozen, the probe of Nov 15: the section's country wasn't among them, and
    # "Afghanistan" then "\u00c5land Islands" opened empty lists for eight rounds; the box takes a typed country)
    if section and "opens a list of its own, and that list is empty" in str(q.get("error") or ""):
        return " ".join(str(q["section"]).split())
    # the least age a job asks ("Are you at least 16 years of age?", Dutch Bros' form, the run of Dec 17: "No" ended
    # the application at "You've gotta be at least 16 to work with us"): the fake applicant is an adult
    yes = next((o for o in options if polarity(o) is True), None)
    if yes and _LEAST_AGE.search(str(q.get("label") or "")):
        return yes
    # (the same asked as a list of ages: AutoZone's "Under 16 years old", "16-17 years old", "18+ years old")
    if re.search(r"\bage\b|\bold\b", str(q.get("label") or ""), re.I) and len(options) > 1 \
            and all(_AGE_RANGE.search(o) for o in options) \
            and (grown := [o for o in options if not _UNDER_AGE.search(o)]):
        return max(grown, key=lambda o: max(int(n) for n in re.findall(r"\d+", o)))
    # the hours a week it can work, of ranges ("15 or under", "16-25", "25+": Dutch Bros' form, the run of Dec 18: the
    # first ended the application at "we're looking for people who can work more than 15 hours a week"): the most
    if len(options) > 1 and all(re.search(r"\d", o) for o in options) \
            and _WEEKS_HOURS.search(str(q.get("label") or "")):
        # (of "16-25" and "25+", the later)
        return max(enumerate(options), key=lambda io: (max(int(n) for n in re.findall(r"\d+", io[1])), io[0]))[1]
    if options:
        # not a choice the site just refused (a Workday source that opens a list of its own, HonorHealth's and
        # Microchip's, the probe of Oct 12: picked again and again)
        refused = re.search(r"Picked '([^']+)'", str(q.get("error") or ""))
        options = [o for o in options if not refused or o != refused.group(1)] or options
        # the days and shifts it can work ("What shifts are you available to work ...?", Dutch Bros': "None" was
        # taken, the choice that says neither)
        asks = str(q.get("label") or "")
        if re.search(r"\bavailab(?:le|ility)\b", asks, re.I) \
                and re.search(r"\b(?:shift|day|weekend|weekday|time)s?\b|\bschedule\b", asks, re.I) \
                and not any(polarity(o) is not None for o in options if not _NEITHER.match(o)) \
                and (works := [o for o in options if not re.match(r"\s*(?:none\b|never\b|neither\b|not\b)", o, re.I)]):
            return works[0]
        # "No" where there is one, as most applicants answer "applied before?", "relatives
        # here?" or "terminated?"; a "Yes" brings follow-up questions the run then has to answer
        # (and where no choice is a plain No, the one that says never or neither: "I currently work for Dutch Bros
        # Coffee." sent the probe of Dec 18 to "For current crew members, please apply via Workday")
        return next((o for o in options if polarity(o) is False),
                    next((o for o in options if _NEITHER.match(o)), options[0]))
    part = str(q.get("sublabel") or "").strip().lower()
    if part in ("month", "day", "year"):  # a date's part (GCU's "... by entering today's date below"): today's
        today = datetime.date.today()
        return {"month": f"{today.month:02d}", "day": f"{today.day:02d}", "year": str(today.year)}[part]
    label = q.get("label") or ""
    # a signature is the applicant's name, whatever else its words ask about (TJX's "READ CAREFULLY BEFORE SIGNING
    # ... compensation" got 50000)
    if q.get("kind") in ("text", "textarea") and re.search(r"\bsignature\b|\bbefore signing\b", label, re.I) \
            and not (len(label) < 80 and re.search(r"\bdate\b", label, re.I)):
        return f"{FAKE_PROFILE['personal']['first_name']} {FAKE_PROFILE['personal']['last_name']}"
    if day := _fake_date(q, label):  # ("this box takes a date, like 01/04/2027, not 'Test answer'": Texas Roadhouse's
        return day  # and Five Below's, round after round, the runs of Dec 23 to 26)
    # the hours a week it can work, in a box ("How many hours per week are you available?": "0" is no applicant)
    if _WEEKS_HOURS.search(label):
        return "30"
    # (an answer the site takes: U-Haul's and Baker Tilly's refused "0" hours, "0" salary and "Test answer" pay)
    if span := re.search(r"between (\d+) and (\d+)", label, re.I) or _SCALE.search(label):
        return span.group(2)
    if re.search(r"salary|pay requirement|compensation|desired pay|wage|earnings|\bpay rate\b|\bhourly rate\b", label,
                 re.I):  # (Taylor Morrison's "Desired Annual Earnings" refused "Test answer", run 49)
        return _fake_pay(label)
    # a phone number asked in so many words (Edward Jones's "... enter the phone number you would like to use to
    # receive your code(s) ... ###-###-####", the run of Nov 28: "0", for the word "number", was refused round after
    # round): the fake applicant's, which is written that way
    if re.search(r"\bphone number\b", label, re.I) and not options:
        return str(FAKE_PROFILE["personal"]["phone"])
    # an amount the box says must be a number above 0 (Sysco's Workday, after "What is your salary expectation?
    # Hourly": "Please include the amount. (The amount should be a numeric value and greater than 0)", the run of
    # Dec 13: "Test answer" was emptied again for five rounds)
    if re.search(r"\bamount\b.*\b(numeric|number)\b|\bgreater than 0\b", label, re.I):
        return "18"
    if re.search(r"year|salary|number|how many|zip|postal|\bgpa\b", q.get("label") or "", re.I):
        return "0"
    # a box that keeps only a number (UKG Pro's, the form reader's `numeric`; an <input type="number">): one
    if q.get("numeric") or q.get("input_type") == "number":
        return "1"
    # a skill a Workday skills search finds (HonorHealth's required "Type to Add Skills", probe 50: "Test answer"
    # matches none, and the desk would ask again and again)
    if re.search(r"\bskills?\b", label, re.I):
        return "Communication"
    return "Test answer"


def _stop_code(run: Any) -> str:
    """A round's stop code (pipeline.STOP_CODES: why it stopped, whatever words it said), or "" when it didn't stop
    for the person. The nightly's compare carries it with the reason, and nightly_summary.py sorts by it."""
    return str(getattr(run, "code", "") or "") if run.status == "needs_you" else ""


async def _question_markup(run: Any) -> list[str]:
    if run.page is None or run.page.is_closed():
        return []
    out = []
    for q in run.questions[:12]:
        try:
            out.append(await run.page.evaluate(
                """(id) => { const e = document.querySelector(`[data-ja-id="${id}"]`);
                  return e ? e.outerHTML.replace(/\\s+/g, ' ').slice(0, 700) : 'not found'; }""", str(q.get("id"))))
        except Exception as e:
            out.append(f"{type(e).__name__}: {str(e)[:100]}")
    return out


# The words just above a box, up to another box: what a question with no words of its own asks (Taylor Morrison's
# Workday "Acknowledgment*" box under its "Terms and Conditions", run 71: what it acknowledges is above it)
_WORDS_ABOVE_JS = r"""([id, label]) => {
  const el = document.querySelector(`[data-ja-id="${CSS.escape(id)}"]`)
    || document.querySelector(`[data-ja-gid-member="${CSS.escape(id)}"]`);
  if (!el) return null;
  const boxes = 'input:not([type=hidden]), select, textarea';
  const said = (n) => ((n.nodeType === 3 ? n.textContent : n.nodeType === 1 ? n.innerText : '') || '').trim();
  // (never the box's own label, wherever it sits: Arizona State University's signature box, probe 76, had its label
  // just before it, and that was all that was read)
  const bare = (t) => t.replace(/[\s*:]+$/, '').replace(/\s+/g, ' ').trim().toLowerCase();
  const own = new Set([...(el.labels || [])].map((l) => bare(l.innerText || '')).concat([bare(label || '')]));
  const out = [];
  for (let n = el, d = 0; n && n !== document.body && d < 8; n = n.parentElement, d++) {
    let boxed = false;
    for (let s = n.previousSibling; s && out.join(' ').length < 1200; s = s.previousSibling) {
      if (s.nodeType === 1 && (s.matches(boxes) || s.querySelector(boxes))) { boxed = true; break; }
      const t = said(s);
      if (t && !own.has(bare(t))) out.unshift(t);
    }
    if (boxed || out.join(' ').length > 40) break;
  }
  return out.join(' ').replace(/\s+/g, ' ').slice(-600);
}"""


async def _words_above(run: Any) -> list[str | None]:
    """Each asked-about box's words just above it (masked), or None where it's gone."""
    if run.page is None or run.page.is_closed():
        return []
    out: list[str | None] = []
    for q in run.questions[:12]:
        try:
            above = await run.page.evaluate(_WORDS_ABOVE_JS, [str(q.get("id")), str(q.get("label") or "")])
        except Exception as e:
            above = f"{type(e).__name__}: {str(e)[:100]}"
        out.append(_mask(above) if isinstance(above, str) else None)
    return out


# An element's markup and the elements around it, with only the attributes that say what
# it is and whether it shows (the page holds only the fake applicant's details)
_MARKUP_JS = r"""
(id) => {
  const el = document.querySelector(`[data-ja-id="${id}"]`);
  if (!el) return null;
  const KEEP = /^(data-automation-id|role|aria-label|aria-hidden|aria-expanded|aria-disabled|aria-modal|type|tabindex|hidden|href|inert|disabled)$/;
  const short = (node) => {
    const c = node.cloneNode(true);
    for (const n of [c, ...c.querySelectorAll('*')]) {
      if (/^(SCRIPT|STYLE|SVG|PATH)$/i.test(n.tagName)) { n.remove(); continue; }
      for (const a of [...n.attributes]) if (!KEEP.test(a.name)) n.removeAttribute(a.name);
    }
    return c.outerHTML.replace(/\s+/g, ' ');
  };
  const chain = [];
  for (let n = el.parentElement, d = 0; n && d < 8; n = n.parentElement, d++) {
    const s = getComputedStyle(n);
    chain.push([n.tagName.toLowerCase(), n.getAttribute('data-automation-id') || '', n.getAttribute('role') || '',
                n.getAttribute('aria-hidden') || '', s.display, s.visibility, s.opacity,
                Math.round(n.getBoundingClientRect().width) + 'x' + Math.round(n.getBoundingClientRect().height)].join('|'));
  }
  const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return { markup: short(el).slice(0, 600), parent: short(el.parentElement).slice(0, 1200), chain,
           box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
           on_top: hit === el || el.contains(hit) ? 'itself' : (hit ? short(hit).slice(0, 300) : null) };
}
"""  # noqa: E501


async def _account_page(press: str | None) -> dict[str, Any]:
    form = await server.inspect_form(include_dropdown_options=False)
    return {"pressed": press, "url": form["url"], "title": form.get("title"),
            "headings": form["headings"][:10], "actions": [a["text"] for a in form["actions"]][:24],
            "fields": [{k: f.get(k) for k in ("label", "kind", "required", "sublabel", "options")}
                       for f in form["fields"]][:30]}


async def account_form() -> dict[str, Any]:
    """At a sign-in the run stopped on: the form its way to a new account opens ("Create an
    account", "Register", "Sign up"), which the desk fills when a saved password doesn't sign
    in. Opened and read only, with the queue stopped, so nothing is filled in or sent. Only
    from a sign-in page (one password box): on a Create Account form, its own "Create
    Account" button would create the account.

    Each way in is recorded with its markup; when one doesn't open a form with a second
    password box, the next one is tried (up to three)."""
    from job_apply.pipeline import _CREATE_ACCOUNT

    def ways(form: dict[str, Any]) -> list[dict[str, Any]]:
        return [a for a in form["actions"] if _CREATE_ACCOUNT.match(a["text"].strip()) and not a.get("disabled")
                and not a.get("is_submit") and not a.get("form_submit") and not a.get("account_form")]

    try:
        form = await server.inspect_form(include_dropdown_options=False)
        email_step = next((a for a in form["actions"]
                           if re.match(r"^sign in with email$", a["text"].strip(), re.I)), None)
        if not form["fields"] and email_step is not None:
            # Workday's "Sign in with Apple / Google / email" step: this only shows the form
            await server.click(email_step["id"])
            await asyncio.sleep(4)
            form = await server.inspect_form(include_dropdown_options=False)
        if sum(f["kind"] == "password" for f in form["fields"]) != 1 or any(
                f.get("value") for f in form["fields"] if f["kind"] in ("text", "email", "password")):
            # an account form, or one the desk filled in (a --fake-passwords run): left as it is
            return {"skipped": "not an untouched sign-in page", "fields": [f.get("label") for f in form["fields"]][:20]}
        found = ways(form)
        if not found:
            return {"none": [a["text"] for a in form["actions"]][:20]}
        page = await server.browser.page()
        signin_url = page.url
        await print_shot("sign-in page", page)
        rec: dict[str, Any] = {"ways": [await page.evaluate(_MARKUP_JS, str(a["id"])) for a in found[:4]], "tries": []}
        for i in range(min(3, len(found))):
            if i:  # back to the sign-in page as it was
                await page.goto(signin_url)
                await asyncio.sleep(6)
                again = await server.inspect_form(include_dropdown_options=False)
                step = next((a for a in again["actions"]
                             if re.match(r"^sign in with email$", a["text"].strip(), re.I)), None)
                if not again["fields"] and step is not None:
                    await server.click(step["id"])
                    await asyncio.sleep(4)
                    again = await server.inspect_form(include_dropdown_options=False)
                found = ways(again)
                if i >= len(found):
                    break
            await server.click(found[i]["id"])
            await asyncio.sleep(6)
            after = await _account_page(f"{found[i]['text']} (way {i + 1} of {len(found)})")
            rec["tries"].append(after)
            await print_shot(f"account form, way {i + 1}", page)
            if sum(f["kind"] == "password" for f in after["fields"]) != 1:
                break
        return rec
    except Exception as e:  # a probe; the run's record stands without it
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


# (and one it picked from that didn't take the pick: TEL's Workday "How Did You Hear About Us?", Oct 11)
_NO_MATCH = re.compile(r"nothing in its list matched '(.+)'|Picked '(.+?)' but the field didn't take it|"
                       r"'(.+?)' doesn't match any suggestion")
# A search box the desk couldn't pick from: the list it shows once a value is typed. Its
# markup with only the attributes that say what each part is (the page holds only the fake
# applicant's details), and how many of each role are showing.
_LIST_JS = r"""
(id) => {
  const el = document.querySelector(`[data-ja-id="${id}"]`);
  if (!el) return null;
  const KEEP = /^(data-automation-id|role|aria-label|aria-selected|aria-hidden|aria-expanded|aria-activedescendant|id|class|tabindex|type|name)$/;
  const short = (node) => {
    const c = node.cloneNode(true);
    for (const n of [c, ...c.querySelectorAll('*')]) {
      if (/^(SCRIPT|STYLE|SVG|PATH)$/i.test(n.tagName)) { n.remove(); continue; }
      for (const a of [...n.attributes]) {
        if (!KEEP.test(a.name)) n.removeAttribute(a.name);
        else if (a.name === 'class') n.setAttribute('class', a.value.split(/\s+/).slice(0, 3).join(' '));
      }
    }
    return c.outerHTML.replace(/\s+/g, ' ');
  };
  const shown = (n) => n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  const ref = el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '';
  // (a Workday prompt names no list: its open one is the active list container)
  const box = (ref ? document.getElementById(ref.split(/\s+/)[0]) : null)
    || [...document.querySelectorAll('[data-automation-id="activeListContainer"], [role="listbox"]')].find(shown) || null;
  const roles = {};
  for (const n of (box || document).querySelectorAll('[role]')) {
    if (shown(n)) roles[n.getAttribute('role')] = (roles[n.getAttribute('role')] || 0) + 1;
  }
  return { controls: ref, box: box ? short(box).slice(0, 3000) : null, box_shown: box ? shown(box) : null,
           roles, value: el.value, expanded: el.getAttribute('aria-expanded'),
           active: el.getAttribute('aria-activedescendant'),
           around: short(el.closest('[data-automation-id="multiSelectContainer"]') || el.parentElement).slice(0, 1500) };
}
"""  # noqa: E501


# A box's open menu as the desk reads it (formjs FIELD_OPTIONS_JS: the visible options, wherever they are), and its
# chosen pills: each option's words, label and kind, a few options' markup, and the list around them, with only the
# attributes that say what each part is (the page holds only the fake applicant's details)
_MENU_JS = r"""
(el) => {
  const KEEP = /^(data-automation-id|role|aria-label|aria-selected|aria-checked|aria-expanded|aria-haspopup|aria-level|type|data-uxi-widget-type|tabindex)$/;
  const short = (node, n) => {
    const c = node.cloneNode(true);
    for (const x of [c, ...c.querySelectorAll('*')]) {
      if (/^(SCRIPT|STYLE|PATH)$/i.test(x.tagName)) { x.remove(); continue; }
      for (const a of [...x.attributes]) {
        if (!KEEP.test(a.name) && !(x.tagName === 'svg' && a.name === 'class')) x.removeAttribute(a.name);
      }
    }
    return c.outerHTML.replace(/\s+/g, ' ').slice(0, n);
  };
  const shown = (o) => o.getClientRects().length > 0 && getComputedStyle(o).visibility !== 'hidden';
  const pillsBox = el.closest('[data-automation-id="multiSelectContainer"]');
  const pills = pillsBox ? [...pillsBox.querySelectorAll('[data-automation-id="selectedItem"]')]
    .map((p) => (p.innerText || '').trim()) : null;
  const opts = [...document.querySelectorAll('[role="option"]')].filter(shown)
    .filter((o) => !o.closest('[data-automation-id="selectedItemList"]'));
  const info = opts.slice(0, 20).map((o) => ({
    text: (o.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80), label: o.getAttribute('aria-label'),
    auto: o.getAttribute('data-automation-id'), selected: o.getAttribute('aria-selected'),
    inner: [...new Set([...o.querySelectorAll('[data-automation-id]')].map((x) => x.getAttribute('data-automation-id')))],
    svg: [...o.querySelectorAll('svg')].map((x) => x.getAttribute('class') || '').join(' ').slice(0, 80),
    radio: !!o.querySelector('input[type=radio], input[type=checkbox], [role=radio], [role=checkbox]') }));
  const box = opts.length ? (opts[0].closest('[data-automation-id="activeListContainer"]')
    || opts[0].closest('[role="listbox"]') || opts[0].parentElement) : null;
  const chain = [];
  for (let n = box, d = 0; n && d < 6; n = n.parentElement, d++) {
    chain.push([n.tagName.toLowerCase(), n.getAttribute('data-automation-id') || '', n.getAttribute('role') || ''].join('|'));
  }
  const prompts = [...document.querySelectorAll('[data-automation-id]')].filter(shown)
    .map((x) => x.getAttribute('data-automation-id')).filter((a) => /prompt|menu|list|back|search|loading/i.test(a));
  return { pills, value: el.value, expanded: el.getAttribute('aria-expanded'), count: opts.length, options: info,
           first: opts.slice(0, 2).map((o) => short(o, 1200)), box: box ? short(box, 2500) : null, chain,
           automation: [...new Set(prompts)].slice(0, 40) };
}
"""  # noqa: E501


async def _desk_steps(page: Any, loc: Any, fid: str, typed: str) -> dict[str, Any]:
    """The desk's own steps for a pick from the list a box opens with (browser._type_and_pick's), each one's
    result recorded: the options read on opening, the pills a moment after the click, and the options read
    after it (a group's own list, which the desk didn't see at Air Products, ASML and Wells Fargo in run 44).
    The run is over; nothing is sent."""
    from job_apply.formjs import FIELD_OPTIONS_JS, WORKDAY_CHOSEN_JS

    b = server.browser
    out: dict[str, Any] = {}
    try:
        await b._open(page, fid, loc)
        out["options"] = opened = await b._field_options(page, fid, loc, 2500)
        out["geometry_open"] = await loc.evaluate(_GEOMETRY_JS)
        if typed not in opened:
            return out
        await b._click_option(page, fid, typed)
        await page.wait_for_timeout(150)
        out["pills"] = await loc.evaluate(WORKDAY_CHOSEN_JS)
        await page.wait_for_timeout(1600)
        out["inner"] = await b._new_options(page, fid, loc, opened, 1500)
        out["raw"] = await loc.evaluate(FIELD_OPTIONS_JS)
        out["geometry_after"] = await loc.evaluate(_GEOMETRY_JS)
        out["menu_after"] = await loc.evaluate(_MENU_JS)
    except Exception as e:  # a probe
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        with contextlib.suppress(Exception):
            await b._close_menus(page)
    return out


# Where a box, its open menu and the page's other dropdowns are (FIELD_OPTIONS_JS's measures): which menu it
# takes for the box's own
_GEOMETRY_JS = r"""
(el) => {
  const r = (n) => { const b = n.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom),
                                                                  Math.round(b.left), Math.round(b.right)]; };
  const outer = (f) => f.closest('[role="combobox"]') || f;
  const shown = (o) => o.getClientRects().length > 0 && getComputedStyle(o).visibility !== 'hidden';
  const opts = [...document.querySelectorAll('[role="option"]')].filter(shown);
  const lists = [...new Set(opts.map((o) => o.closest('[role="listbox"]') || o.parentElement))];
  const others = [...document.querySelectorAll('[role="combobox"], [aria-haspopup="listbox"], input[aria-autocomplete]')]
    .map(outer).filter((f) => f !== outer(el) && !f.contains(el) && !el.contains(f) && f.getClientRects().length > 0);
  return { el: r(el), outer: r(outer(el)), parent: r(el.closest('[role="combobox"]') || el.parentElement || el),
           controls: el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '',
           lists: lists.map((l) => ({ at: r(l), auto: l.getAttribute('data-automation-id') || l.tagName.toLowerCase(),
                                      n: opts.filter((o) => (o.closest('[role="listbox"]') || o.parentElement) === l).length,
                                      before: opts.filter((o) => o.getAttribute('data-ja-before')).length })),
           others: others.slice(0, 12).map((f) => ({ at: r(f), name: (f.getAttribute('aria-label') || f.id || '').slice(0, 40) })) };
}
"""  # noqa: E501


FINAL_BOXES = 12  # boxes final_form keeps
FINAL_CHOICES = 30  # choices it keeps of each


async def final_form() -> dict[str, Any]:
    """What the page showed where the desk stopped, so one run is enough to fix from (the run is over; nothing
    is sent): its errors, its buttons (a disabled one marked), and each box that is required and empty, marked
    invalid, or named in an error, with the choices of its list (Onto's Degree list, ASML's sign-in, Amkor's
    privacy link: live check, Oct 11)."""
    try:
        data = await asyncio.wait_for(server.inspect_form(include_dropdown_options=True), 90)
    except Exception as e:  # a diagnostic; the run's record stands without it
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    errors = [str(e)[:200] for e in data.get("errors") or []]
    said = " ".join(errors).lower()

    def wanted(f: dict[str, Any]) -> bool:
        label = str(f.get("label") or "").strip(" *").lower()
        return bool(f.get("invalid") or f.get("error") or (f.get("required") and is_empty_value(f.get("value")))
                    or (len(label) >= 3 and label in said))
    boxes = [{k: (f.get(k)[:FINAL_CHOICES] if k == "options" and isinstance(f.get(k), list) else f.get(k))
              for k in ("label", "kind", "section", "value", "required", "options", "error")
              if f.get(k) not in (None, "", [])}
             for f in data.get("fields") or [] if wanted(f)]
    return {"url": data.get("url"), "errors": errors,
            "actions": [str(a.get("text"))[:60] + (" (disabled)" if a.get("disabled") else "")
                        for a in data.get("actions") or []][:60],
            "fields": boxes[:FINAL_BOXES], "dialogs": [str(d)[:300] for d in data.get("dialogs") or []][:3]}


async def list_probe(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For up to three search boxes whose list the desk couldn't pick from: type the value
    again and record the list that shows (the run is over; nothing is sent)."""
    out: list[dict[str, Any]] = []
    try:
        page = await server.browser.page()
        for q in questions:
            m = _NO_MATCH.search(q.get("error") or "")
            if not m or len(out) >= 3:
                continue
            loc = page.locator(f'[data-ja-id="{q["id"]}"]')
            if not await loc.count():
                # drawn again since it was read (ASML's Workday, runs 45 and 46): found by its label, and given the
                # id again, for the desk's own steps below
                said = re.sub(r"\s*\*\s*$", "", q.get("label") or "")
                loc = page.locator('[data-automation-id^="formField-"]').filter(has_text=said).locator(
                    'input:not([type=hidden]), button[aria-haspopup]').first
                with contextlib.suppress(Exception):
                    await loc.evaluate("(el, id) => el.setAttribute('data-ja-id', id)", str(q["id"]), timeout=5000)
            opened: dict[str, Any] = {}
            try:
                # focus and type without a pointer click: a cookie banner may cover the page
                # (TI's has no Reject, so it stays), and typing goes in under it
                await loc.scroll_into_view_if_needed(timeout=5000)
                typed = m.group(1) or m.group(2) or m.group(3)
                if m.group(2):
                    # first as the desk picked it: from the list the box opens with, before anything is typed
                    # (Workday's groups: run 44's "Website" at Air Products, "ASML" at ASML), the menu as the desk
                    # reads it (_MENU_JS), and as it is a moment and a few seconds after the click
                    try:
                        await loc.click(timeout=3000)
                    except Exception:  # covered: as the desk does, focus and open it from the keys
                        await loc.evaluate("el => el.focus()")
                        await loc.press("ArrowDown")
                    await asyncio.sleep(2)
                    opened["on_opening"] = await loc.evaluate(_MENU_JS)
                    entry = page.locator('[role="option"]:visible').filter(
                        has_text=re.compile(rf"^\s*{re.escape(typed)}\s*$"))
                    opened["matching"] = await entry.count()
                    if opened["matching"]:
                        await entry.first.click(timeout=5000)
                        await asyncio.sleep(0.8)
                        opened["after_opening_click"] = await loc.evaluate(_MENU_JS)
                        await asyncio.sleep(2.5)
                        opened["later"] = await loc.evaluate(_MENU_JS)
                        await print_shot(f"after picking {typed!r} from the opening list", page)
                    await page.keyboard.press("Escape")
                    await asyncio.sleep(0.5)
                    opened["desk"] = await _desk_steps(page, loc, str(q["id"]), typed)
                await loc.evaluate("el => el.focus()")
                await loc.fill("")
                await loc.press_sequentially(typed, delay=80)
                if m.group(2) or m.group(3):  # (a Workday prompt lists its matches after Enter)
                    await loc.press("Enter")
                await asyncio.sleep(3)
                info = await page.evaluate(_LIST_JS, str(q["id"])) or {}
                info["menu_typed"] = await loc.evaluate(_MENU_JS)
                await print_shot(f"list for {q.get('label')}", page)
                if m.group(2):  # the entry pressed, and the box as it is a moment after (a pill, a group's list)
                    entry = page.get_by_role("option", name=typed, exact=True).first
                    if await entry.count():
                        await entry.click(timeout=5000)
                        await asyncio.sleep(2)
                        info["after_click"] = await page.evaluate(_LIST_JS, str(q["id"])) or {}
                        await print_shot(f"after picking {typed!r}", page)
                await page.keyboard.press("Escape")
            except Exception as e:
                info = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            out.append({"label": q.get("label"), "typed": m.group(1) or m.group(2) or m.group(3), **opened, **info})
    except Exception as e:  # a probe; the run's record stands without it
        out.append({"error": f"{type(e).__name__}: {str(e)[:200]}"})
    return out


_NO_CHOICES = re.compile(r"its list showed no choices")
PICK_PROBE_AT = (0.5, 2, 5, 10)  # seconds after the click a pick-only list is looked at again


def _slim(state: dict[str, Any] | None) -> dict[str, Any]:
    """A list's state as _LIST_JS reads it, its markup cut short (a timeline holds several)."""
    state = dict(state or {})
    for key in ("box", "around"):
        if state.get(key):
            state[key] = str(state[key])[:800]
    return state


async def pick_list_probe(run: Any) -> list[dict[str, Any]]:
    """For up to two pick-only lists the desk read as showing no choices (Edwards Vacuum's SuccessFactors Protected
    Veteran, run 113: its choices were read with the page, and then none showed when the desk opened it to pick, even
    after 0.3.188's wait): the list before a click, PICK_PROBE_AT seconds after it, and three seconds after a second
    opening. Nothing is picked (the run never submits; the desk fills the list again after the round's answers)."""
    out: list[dict[str, Any]] = []
    page = run.page
    if page is None or page.is_closed():
        return out
    for q in [q for q in run.questions if _NO_CHOICES.search(q.get("error") or "")][:2]:
        loc = page.locator(f'[data-ja-id="{q["id"]}"]')
        seen: dict[str, Any] = {}
        try:
            seen["before"] = _slim(await page.evaluate(_LIST_JS, str(q["id"])))
            await loc.scroll_into_view_if_needed(timeout=5000)
            await loc.click(timeout=3000)
            waited = 0.0
            for at in PICK_PROBE_AT:
                await asyncio.sleep(at - waited)
                waited = at
                seen[f"after_{at:g}s"] = {**_slim(await page.evaluate(_LIST_JS, str(q["id"]))),
                                          "menu": await loc.evaluate(_MENU_JS)}
            await page.keyboard.press("Escape")
            await asyncio.sleep(1)
            await loc.click(timeout=3000)
            await asyncio.sleep(3)
            seen["reopened_3s"] = {**_slim(await page.evaluate(_LIST_JS, str(q["id"]))),
                                   "menu": await loc.evaluate(_MENU_JS)}
            await page.keyboard.press("Escape")
        except Exception as e:  # a probe; the round's record stands without it
            seen["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        out.append({"label": q.get("label"), **seen})
    return out


def best_posting(results: list[dict[str, Any]]) -> dict[str, Any]:
    """The first posting whose title is the kind of job looked for. Workday's search matches
    words anywhere in a posting ("human resources" in its equal-opportunity text), so its first
    result for an HR applicant can be a software job: the run then tested nothing of the role."""
    return next((r for r in results if title_matches(r.get("title") or "", f"{QUERY_AZ} | {QUERY_ANY}")), results[0])


# The test identity takes an employer's assessment with random answers, to see what comes after it (the owner's
# call, Oct 13: "it shouldn't matter how well you do"; Circle K's and Taylor Morrison's Workday stopped at "Take
# Assessment"). Never the person's desk: an assessment is theirs. The application itself never goes: the assessment is
# answered and pressed on only on a vendor's site, one first reached after "Take Assessment", that no job system runs
# (detect_ats: a company's own site), and none of whose boxes hold the applicant's details, unless it's a known
# assessment vendor's (ASSESSMENT_VENDORS); on any other page (the employer's application, on its own address or
# another of its job system's) nothing is filled or pressed, and it ends. A CAPTCHA, a page it can't answer or one
# that won't move ends it too, and what it saw is kept
ASSESSMENT_PAGES = 100  # (Circle K's: a page for each statement, run 62)
ASSESSMENT_SECONDS = 600
ASSESSMENT_OPEN_WAIT = 20  # seconds for the assessment to open after Take Assessment (Circle K's: a moment after)
# seconds for the Take Assessment button itself to be drawn (a slow page, or a slow Windows runner)
TAKE_BUTTON_WAIT = 6
ASSESSMENT_LOOK = 0.5  # seconds between looks for that button, and for the assessment's tab
ASSESSMENT_TAB_WAIT = 1000  # ms for a tab just opened to have its address
ASSESSMENT_ANSWERED_WAIT = 1500  # ms for a page's way on to be drawn once it's answered (Circle K's Next)
ASSESSMENT_MARKS_WAIT = 500  # ms between a "most likely" mark and its "least likely" (Circle K's, run 64)
ASSESSMENT_CLICK_WAIT = 1500  # ms for a page to go on after a click on its answer tile or its way on
_TAKE_ASSESSMENT = re.compile(r"^(?:take|start|begin|launch|continue)\s+(?:the\s+|your\s+)?assessment\b", re.I)
# (never the tax credit questionnaire, which asks about the person for a hiring credit: not the test identity's to take)
_TAX_CREDIT = re.compile(r"tax credit|\bwotc\b|work opportunity", re.I)


def _is_take_assessment(text: str) -> bool:
    """Is this button "Take Assessment" (the test identity's to press), and not a tax credit questionnaire's?"""
    return bool(_TAKE_ASSESSMENT.match(text.strip())) and not _TAX_CREDIT.search(text)


async def _all_page_words(page: Any, data: dict[str, Any]) -> str:
    """The page's words, every frame's in full (not _PAGE_WORDS_JS's first 5,000 characters: a Tax Credits section can
    sit low on a long page), with the form reader's headings. A page whose main words can't be read gives "tax credit"
    (unread: taken as the questionnaire's, so never pressed)."""
    said = [h for h in data.get("headings") or [] if isinstance(h, str)]
    main = page.main_frame
    for frame in [main, *(f for f in page.frames if f is not main)]:
        try:
            said.append(await frame.evaluate("() => document.body ? (document.body.innerText || '') : ''"))
        except Exception:
            if frame is main:
                return "tax credit (the page's words couldn't be read)"
    return "\n".join(said)


_ASSESSMENT_ON = re.compile(r"^(?:next|continue|start|begin|get started|let'?s (?:begin|start)|proceed|ok|okay|"
                            r"i agree|agree|accept|i accept|i understand|i'?m ready|ready|"
                            r"(?:start|begin|continue|resume)\s+(?:the\s+)?(?:assessment|test|"
                            r"questionnaire|survey|section))$",
                            re.I)
_ASSESSMENT_DONE = re.compile(r"^(?:submit|finish|done|complete|submit\s+(?:the\s+)?(?:assessment|test|answers?|"
                              r"questionnaire|survey)|finish\s+(?:the\s+)?(?:assessment|test))$", re.I)
# (never these, whatever they say: a cookie banner's, a sign-in with another site, a way back, an application's)
_NOT_PRESSED = re.compile(r"cookie|google|linkedin|facebook|apple|microsoft|\bback\b|application|\bapply\b", re.I)
# (and never ticked: a sign-up of any sort)
_SIGN_UP_BOX = re.compile(r"marketing|newsletter|job alerts?|talent (?:community|network|pool)|\bsms\b|text messages?|"
                          r"promotion|offers|updates|subscribe|notify me|keep me (?:informed|updated)|contact me|"
                          r"future (?:job |career )?opportunities|share my (?:results|profile|score)", re.I)


def assessment_answer(field: dict[str, Any]) -> Any:
    """A random answer for an assessment's question (this run only): any of its choices, or a few words. None for
    a box that signs up for something (never ticked)."""
    import random
    options = [o for o in field.get("options") or [] if o and not is_empty_value(o)
               and not re.match(r"^(select|choose|--|please)", o, re.I) and not _SIGN_UP_BOX.search(o)]
    kind = field.get("kind")
    if kind == "checkbox":
        return None if _SIGN_UP_BOX.search(field.get("label") or "") else True
    if kind == "checkbox_group":
        return [random.choice(options)] if options else None
    if options:
        return random.choice(options)
    if re.search(r"year|number|how many|\bage\b|percent|amount", field.get("label") or "", re.I):
        return str(random.randint(1, 9))
    return "Test answer"


def _applicants_page(data: dict[str, Any]) -> bool:
    """A page with the applicant's own details in its boxes (an application's, not an assessment's)."""
    email = os.environ.get("LIVE_TEST_EMAIL", "").strip().lower()
    own = {v for v in (email, live_identity.LAST_NAME.lower(),
                       f"{live_identity.FIRST_NAME} {live_identity.LAST_NAME}".lower(),
                       FAKE_PROFILE["personal"]["email"].lower()) if v}
    return any(str(f.get("value") or "").strip().lower() in own for f in data.get("fields") or [])


# Assessment vendors' own sites, where a page can show the applicant's details as the employer passed them on (The
# Predictive Index's "Welcome!", its name and email filled in: Taylor Morrison's, run 61). Only these: a page with the
# applicant's details on any other site is taken for the application's (an employer's own page that greets the
# applicant by name, say), and nothing on it is filled or pressed
ASSESSMENT_VENDORS = {"predictiveindex.com", "shl.com", "hirevue.com", "criteriacorp.com", "wonderlic.com",
                      "harver.com", "testgorilla.com", "pymetrics.ai"}


def _assessment_vendor(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in ASSESSMENT_VENDORS)


_AROUND_JS = """(id) => {
  // (a group's id is its members': theirs are id.0, id.1, ...)
  let el = document.querySelector(`[data-ja-id="${CSS.escape(id)}"]`)
    || document.querySelector(`[data-ja-gid-member="${CSS.escape(id)}"]`);
  if (!el) return '';
  for (let d = 0; d < 3 && el.parentElement && el.parentElement !== document.body; d++) el = el.parentElement;
  // (without its addresses or values: a link's, a form's or a hidden box's can carry the session's token)
  return el.outerHTML.replace(/\\b(href|src|action|srcset|value)="[^"]*"/gi, '$1=""').slice(0, 3000);
}"""


# An assessment's answers drawn as tiles to click, not boxes (Circle K's "Answers", run 62: "How strongly do you agree
# or disagree with the following statement?", nothing read as a box but its Auto Advance switch): what's under its
# "Answers" heading that takes a click, with a few words of its own. Each gets data-ja-tile; their words, in order
_ANSWER_TILES_JS = """() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2
    && getComputedStyle(el).visibility !== 'hidden'; };
  const txt = (el) => (el.innerText || '').replace(/\\s+/g, ' ').trim();
  document.querySelectorAll('[data-ja-tile]').forEach((el) => el.removeAttribute('data-ja-tile'));
  const head = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"], legend, p, div, span')]
    .find((el) => /^answers?$/i.test(txt(el)) && vis(el));
  if (!head) return [];
  let tiles = [];
  for (let box = head.parentElement, d = 0; box && d < 4 && !tiles.length; box = box.parentElement, d++) {
    tiles = [...box.querySelectorAll('*')].filter((el) => !el.contains(head) && !head.contains(el) && vis(el)
      && getComputedStyle(el).cursor === 'pointer'
      // (never a link, a page's header, menu or footer, a dialog, or the Auto Advance switch)
      && !el.closest('a[href], header, nav, footer, [role="dialog"], [role="switch"], [class*="autoadvance" i]')
      && txt(el).length > 0 && txt(el).length <= 120 && !/^(continue|next|back|previous|submit|auto ?advance)\\b/i.test(txt(el)));
    // (each answer once: its outermost element that takes the click)
    tiles = tiles.filter((el) => !tiles.some((o) => o !== el && o.contains(el)));
    // (a row of answers: two or more side by side, sharing the first wrapper above them that holds more than one
    // thing (a tile can sit in a column of its own); of several rows, the one nearest the heading)
    const rowOf = (el) => {
      let up = el;
      while (up.parentElement && up.parentElement !== box && up.parentElement.childElementCount === 1) up = up.parentElement;
      return up.parentElement;
    };
    const rows = new Map();
    tiles.forEach((el) => { const r = rowOf(el); rows.set(r, [...(rows.get(r) || []), el]); });
    const after = (r) => Boolean(head.compareDocumentPosition(r[0]) & Node.DOCUMENT_POSITION_FOLLOWING);
    tiles = [...rows.values()].filter((r) => r.length > 1).sort((a, b) => after(b) - after(a))[0] || [];
  }
  return tiles.slice(0, 12).map((el, i) => { el.setAttribute('data-ja-tile', String(i)); return txt(el); });
}"""  # noqa: E501

# (never a tile that agrees to something, signs up, shares, or leaves: only an answer's)
_NOT_A_TILE = re.compile(r"\bi agree\b|\bi accept\b|consent|\bshare\b|privacy|terms|policy|\bhelp\b|\bexit\b|"
                         r"\blog ?(?:in|out)\b|\bsign ?(?:in|up|out)\b|\bsave\b|\bquit\b", re.I)

# A box about an assessment taken before (its score or results brought in), or one that shares the results: never
# ticked as an answer
_TAKEN_BEFORE = re.compile(r"(?:already|previously|before)\b.{0,40}\b(?:taken|completed|done)\b|"
                           r"\btaken\b.{0,20}\bbefore\b|score id|existing (?:score|results?)|\bshare\b", re.I)

# An assessment's "most likely / least likely" question: each answer with a check mark to pick it as the most likely
# response and an X as the least (Circle K's, run 64: "Select the ✓ next to the response you feel would be your most
# likely response. Then, select the X next to the response you feel would be your least likely response."), the marks
# icons with no words. Each gets data-ja-best / data-ja-worst; how many of each, in order
_BEST_WORST_JS = """() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2
    && getComputedStyle(el).visibility !== 'hidden'; };
  document.querySelectorAll('[data-ja-best], [data-ja-worst]').forEach((el) => {
    el.removeAttribute('data-ja-best'); el.removeAttribute('data-ja-worst'); });
  const marks = (word) => [...document.querySelectorAll(`[class*="${word}" i]`)].filter(vis)
    .filter((el, i, all) => !all.some((o) => o !== el && o.contains(el)) && !el.closest('a[href], header, nav, footer'));
  const best = marks('bestIcon'), worst = marks('worstIcon');
  if (best.length < 2 || best.length !== worst.length) return [0, 0];
  best.forEach((el, i) => el.setAttribute('data-ja-best', String(i)));
  worst.forEach((el, i) => el.setAttribute('data-ja-worst', String(i)));
  return [best.length, worst.length];
}"""  # noqa: E501

# A page's words (what a click on it changed, or not)
_PAGE_WORDS_JS = "() => (document.body.innerText || '').slice(0, 5000)"

# The markup around an assessment page's "Answers" heading (as _AROUND_JS), for the next look
_ANSWERS_AROUND_JS = """() => {
  const txt = (el) => (el.innerText || '').replace(/\\s+/g, ' ').trim();
  let el = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"], legend, p, div, span')]
    .find((e) => /^answers?$/i.test(txt(e)));
  if (!el) return '';
  for (let d = 0; d < 3 && el.parentElement && el.parentElement !== document.body; d++) el = el.parentElement;
  return el.outerHTML.replace(/\\b(href|src|action|srcset|value)="[^"]*"/gi, '$1=""').slice(0, 4000);
}"""


async def take_assessment(run: Any, rec: dict[str, Any]) -> None:
    """The assessment the desk stopped at, taken with random answers: its "Take Assessment" pressed, then page by
    page on the vendor's site, every question answered at random and the page's way on pressed, until it leaves the
    vendor's site. What it saw is kept in rec["assessment"]; anything unforeseen ends it (never the whole check)."""
    steps: list[dict[str, Any]] = []
    rec["assessment"] = {"steps": steps}
    try:
        rec["assessment"]["end"] = await _take_assessment(run, steps, rec)
    except Exception as e:
        rec["assessment"]["end"] = f"stopped: {type(e).__name__}: {str(e)[:160]}"
    browser = server.browser
    browser.use_tab(run.page)
    with contextlib.suppress(Exception):
        await run.page.reload(wait_until="load")  # (the application's step as it is now)
    print("LIVE_ASSESSMENT " + _mask(json.dumps({"company": rec.get("company"), "end": rec["assessment"].get("end"),
                                                 "pages": len(steps)}, default=str)), flush=True)


async def _take_assessment(run: Any, steps: list[dict[str, Any]], rec: dict[str, Any]) -> str:
    browser = server.browser
    browser.use_tab(run.page)
    home = host_of(run.page.url)
    application = {h for h in (home, host_of(getattr(run, "url", ""))) if h}
    start = time.monotonic()
    take = None
    while take is None:  # (drawn a moment after the page: looked for again for a few seconds, CI's Windows runner)
        data = await server.inspect_form(include_dropdown_options=False)
        take = next((a for a in data.get("actions") or [] if not a.get("disabled")
                     and _is_take_assessment(a.get("text") or "")), None)
        if take is None and time.monotonic() - start > TAKE_BUTTON_WAIT:
            return "no Take Assessment button"
        if take is None:
            await asyncio.sleep(ASSESSMENT_LOOK)
    # a plain "Take the Assessment" under a Tax Credits heading is the tax credit questionnaire all the same: refused
    # where the page's own words (every frame's, and its headings) say tax credit, WOTC or work opportunity, or can't be
    # read. Refused too often only costs the check an assessment; taken once is answers made up about a person
    if _TAX_CREDIT.search(await _all_page_words(run.page, data)):
        return "not pressed: the page speaks of a tax credit (never the test identity's to take)"
    ctx = run.page.context
    before = {id(p) for p in ctx.pages}
    out = await server.click(take["id"])  # (the desk's own guard)
    steps.append({"pressed": take["text"], "url": _mask(str(out.get("url") or ""))[:200]})
    if not out.get("clicked"):
        return f"Take Assessment wasn't pressed: {str(out.get('blocked') or '')[:120]}"
    # the assessment opens a moment after the press (Circle K's and Taylor Morrison's Workday, run 57: looked for at
    # once, it wasn't there yet): a tab new since the press, or this one gone on, on another site. Never a tab that was
    # open before it (the employer's own posting page)
    deadline = time.monotonic() + ASSESSMENT_OPEN_WAIT
    while time.monotonic() < deadline:
        fresh = [p for p in ctx.pages if not p.is_closed() and (id(p) not in before or p is run.page)]
        away = next((p for p in reversed(fresh) if (h := host_of(p.url))
                     and h not in application and detect_ats(p.url) == "company_site"), None)
        if away is not None:
            browser.use_tab(away)
            break
        await asyncio.sleep(ASSESSMENT_LOOK)
    else:
        now = await server.inspect_form(include_dropdown_options=False)
        steps.append({"after": {"headings": [h[:80] for h in (now.get("headings") or [])[:4]],
                                "buttons": [a.get("text") for a in now.get("actions") or []][:12],
                                "tabs": len([p for p in ctx.pages if not p.is_closed()])}})
    vendor: set[str] = set()  # (the hosts first reached after it that are an assessment's)
    seen: list[tuple[Any, ...]] = []
    stalls = 0  # (answer tiles clicked in a row that changed nothing)
    for _ in range(ASSESSMENT_PAGES):
        if time.monotonic() - start > ASSESSMENT_SECONDS:
            return "time limit"
        page = await browser.page()
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("load", timeout=15000)
        host = host_of(page.url)
        if not host:  # (a tab just opened, its address not there yet)
            await page.wait_for_timeout(ASSESSMENT_TAB_WAIT)
            continue
        data = await server.inspect_form(include_dropdown_options=True)
        if host not in vendor and host not in application and detect_ats(page.url) == "company_site" \
                and (not _applicants_page(data) or _assessment_vendor(host)):
            vendor.add(host)
        if host not in vendor:
            # on the application (its own address, another of its job system's, or a page with the applicant's
            # details): nothing filled or pressed there
            if vendor:
                rec["assessment"]["back_at"] = _mask(page.url)[:300]
                return "back on the application"
            # (what it was instead, for the next look: Taylor Morrison's, run 60)
            steps.append({"stopped_on": _mask(page.url)[:200], "title": _mask(data.get("title") or "")[:80],
                          "headings": [_mask(h)[:80] for h in (data.get("headings") or [])[:4]],
                          "applicants_page": _applicants_page(data), "known_system": detect_ats(page.url),
                          "buttons": [_mask(a.get("text") or "")[:40] for a in data.get("actions") or []][:12]})
            return "it opened no assessment off the application's site"
        if data.get("captcha"):
            return "a CAPTCHA (the rules: never solved)"
        actions = [a for a in data.get("actions") or [] if not a.get("disabled") and not a.get("cookie")
                   and not _NOT_PRESSED.search(a.get("text") or "")]
        # (a box unticked is a question unanswered too: Circle K's "Answers", run 60, a row of boxes to tick one of)
        fields = [f for f in data.get("fields") or []
                  if not f.get("disabled") and f.get("kind") not in ("file", "password")
                  and (is_empty_value(f.get("value")) or f.get("kind") == "checkbox" and f.get("value") is False)]
        boxes = [f for f in fields if f.get("kind") == "checkbox" and not _SIGN_UP_BOX.search(f.get("label") or "")]
        answers = [{"id": f["id"], "value": v} for f in fields if f.get("kind") != "checkbox"
                   and (v := assessment_answer(f)) is not None]
        # (a row of them is an answer's choices, one ticked; a box alone only where it's required: The Predictive
        # Index's "I have already taken the PI Behavioral Assessment and would like to enter my Behavioral Score ID"
        # took the run another way, run 62)
        if (len(boxes) > 1 or boxes and boxes[0].get("required")) \
                and not any(f.get("kind") == "checkbox" and f.get("value") is True for f in data.get("fields") or []):
            answers.append({"id": random.choice(boxes)["id"], "value": True})
        filled = (await server.fill_form(answers))["results"] if answers else []

        # (a vendor's page with the applicant's details is gone on from, never sent: some vendors run applications too)
        sends = not _applicants_page(data)

        def way_on(actions: list[dict[str, Any]], sends: bool = sends) -> dict[str, Any] | None:
            return next((a for a in actions if _ASSESSMENT_ON.match((a.get("text") or "").strip())), None) \
                or next((a for a in actions if sends and _ASSESSMENT_DONE.match((a.get("text") or "").strip())), None)

        on = way_on(actions)
        if on is None and answers:
            # its way on drawn only once it's answered (Circle K's Next), or the page gone on by itself
            await page.wait_for_timeout(ASSESSMENT_ANSWERED_WAIT)
            now = await server.inspect_form(include_dropdown_options=True)
            on = way_on([a for a in now.get("actions") or [] if not a.get("disabled") and not a.get("cookie")
                         and not _NOT_PRESSED.search(a.get("text") or "")])
            if on is None and (now.get("url"), now.get("headings")) != (data.get("url"), data.get("headings")):
                steps.append({"host": host, "title": (data.get("title") or "")[:80], "answered": sum(
                    1 for r in filled if r.get("ok")), "pressed": None, "went_on": True})
                continue
            data = now if on is not None else data
        steps.append({"host": host, "title": (data.get("title") or "")[:80],
                      "headings": [h[:80] for h in (data.get("headings") or [])[:4]],
                      "kinds": sorted({str(f.get("kind")) for f in data.get("fields") or []}),
                      "questions": [{"label": (f.get("label") or "")[:120], "kind": f.get("kind"),
                                     "options": (f.get("options") or [])[:8]} for f in fields[:12]],
                      # (what the page says, and the choices it holds: why a page didn't move on, PI's in run 62)
                      "errors": [_mask(e)[:120] for e in (data.get("errors") or [])[:3]],
                      "chosen": [[(f.get("label") or "")[:50], _mask(str(f.get("value")))[:60]]
                                 for f in (data.get("fields") or [])
                                 if f.get("kind") in ("checkbox_group", "radio_group")
                                 and not is_empty_value(f.get("value"))][:4],
                      "answered": sum(1 for r in filled if r.get("ok")),
                      "buttons": [a.get("text") for a in actions][:12], "pressed": on.get("text") if on else None})
        if on is None and not answers and sends:
            # its answers as tiles to click (Circle K's, run 62): one at random, and the page read again (its Auto
            # Advance goes on by itself; else its way on comes). Or its "most likely / least likely" marks (Circle K's,
            # run 64): one answer's check mark and another's X, at random
            tiles: list[str] = []
            with contextlib.suppress(Exception):
                tiles = await page.evaluate(_ANSWER_TILES_JS)
            usable = [i for i, t in enumerate(tiles) if not _NOT_PRESSED.search(t) and not _SIGN_UP_BOX.search(t)
                      and not _NOT_A_TILE.search(t)]
            marks = [0, 0]
            if len(usable) < 2:
                with contextlib.suppress(Exception):
                    marks = await page.evaluate(_BEST_WORST_JS)
            if len(usable) > 1 or marks[0] > 1:
                shown = await page.evaluate(_PAGE_WORDS_JS)
                if len(usable) > 1:
                    pick = random.choice(usable)
                    steps[-1]["tiles"], steps[-1]["clicked"] = [_mask(t)[:60] for t in tiles], _mask(tiles[pick])[:60]
                    await page.locator(f'[data-ja-tile="{pick}"]').first.click(timeout=10000)  # (a vendor's page)
                else:
                    best, worst = random.sample(range(marks[0]), 2)
                    steps[-1]["clicked"] = f"most likely {best + 1}, least likely {worst + 1} of {marks[0]}"
                    await page.locator(f'[data-ja-best="{best}"]').first.click(timeout=10000)  # (a vendor's page)
                    await page.wait_for_timeout(ASSESSMENT_MARKS_WAIT)
                    with contextlib.suppress(Exception):  # (gone on with the first, its Auto Advance)
                        await page.locator(f'[data-ja-worst="{worst}"]').first.click(timeout=5000)
                await page.wait_for_timeout(ASSESSMENT_CLICK_WAIT)
                # (three clicks in a row that change nothing on the page: it doesn't take them. A page gone with the
                # click, back to the application say, has changed)
                now_shown = None
                with contextlib.suppress(Exception):
                    now_shown = await page.evaluate(_PAGE_WORDS_JS)
                stalls = stalls + 1 if now_shown == shown else 0
                if stalls >= 3:
                    return "the page didn't move on"
                continue
        stalls = 0
        if on is None:
            with contextlib.suppress(Exception):
                steps[-1]["answers_markup"] = _mask(await page.evaluate(_ANSWERS_AROUND_JS))
            # every box as read, and the markup around the first, for the next look (Circle K's "Answers", run 61:
            # boxes read, none taken for a question)
            steps[-1]["fields"] = [{"label": _mask(f.get("label") or "")[:80], "kind": f.get("kind"),
                                    "value": _mask(str(f.get("value")))[:40], "disabled": bool(f.get("disabled")),
                                    "options": (f.get("options") or [])[:6]} for f in (data.get("fields") or [])[:12]]
            if data.get("fields"):
                with contextlib.suppress(Exception):
                    steps[-1]["markup"] = _mask(await page.evaluate(_AROUND_JS, str(data["fields"][0]["id"])))
            return "no way on it knows"
        key = (page.url, tuple(data.get("headings") or []), tuple(f.get("label") for f in data.get("fields") or []),
               on.get("text"))
        if seen[-2:] == [key, key]:  # pressed three times, and the page stays
            return "the page didn't move on"
        if seen and seen[-1] == key:
            # pressed once and it stayed: one more of a list's choices ticked, where it has some already (a list of
            # words to tick that wants more than one, maybe: PI's stayed, run 62); and where the page says something's
            # wrong, a box alone that the press left unticked (never one for an assessment taken before: its score ID)
            # (as many more as the page asks: "Please select 5 more words", PI's, run 63; else one)
            asked = max(1, next((int(m.group(1)) for e in data.get("errors") or [] if (m := re.search(
                r"\b(\d{1,2}) more (?:words?|options?|items?|choices?|answers?|adjectives?|selections?)\b", e,
                re.I))), 1))
            more_ticks = [{"id": f["id"], "value": [*f["value"], *random.sample(rest, min(asked, len(rest)))]}
                          for f in data.get("fields") or [] if f.get("kind") == "checkbox_group" and isinstance(
                              f.get("value"), list) and f["value"] and not _SIGN_UP_BOX.search(f.get("label") or "")
                          and (rest := [o for o in f.get("options") or [] if o and o not in f["value"]
                                        and not is_empty_value(o)
                                        and not re.match(r"^(select|choose|--|please)", o, re.I)
                                        and not _SIGN_UP_BOX.search(o)])]
            lone = [f for f in data.get("fields") or [] if f.get("kind") == "checkbox"]
            if data.get("errors") and len(lone) == 1 and lone[0].get("value") is False and not lone[0].get("disabled") \
                    and not _SIGN_UP_BOX.search(lone[0].get("label") or "") \
                    and not _TAKEN_BEFORE.search(lone[0].get("label") or ""):
                more_ticks.append({"id": lone[0]["id"], "value": True})
            if more_ticks:
                steps[-1]["ticked_more"] = sum(1 for r in (await server.fill_form(more_ticks))["results"]
                                               if r.get("ok"))
        seen.append(key)
        await browser._locator(page, on["id"]).click(timeout=10000)  # (a vendor's page: never the application's)
        await page.wait_for_timeout(ASSESSMENT_CLICK_WAIT)
    return "page limit"


ACCOUNT_MADE_WAIT = 5  # seconds for an account to be made once its button is pressed again (finish_account_choices)
_CREATED_WITH = re.compile(r"pressed \u201c([^\u201d]+)\u201d to (?:create|finish creating) your account")


async def finish_account_choices(run: Any) -> str:
    """The test identity's run stopped on a Create Account form for a choice the desk leaves to the person (Edwards
    Vacuum's "Make my profile visible to:", which recruiters see the profile, run 61): made as the person would, with
    a throwaway answer (fake_answer), and the button the desk pressed to create the account pressed again. Only on a
    form with two password boxes (a Create Account form's), only its marked or required choices left empty, and only
    that same button. What it did, or "" (nothing done)."""
    pressed = next((m.group(1) for line in reversed(run.log) if (m := _CREATED_WITH.search(line))), "")
    if not pressed or run.page is None or run.page.is_closed():
        return ""
    from job_apply import pipeline

    server.browser.use_tab(run.page)
    data = await server.inspect_form(include_dropdown_options=True)
    fields = data.get("fields") or []
    left = [f for f in fields if f.get("kind") in ("radio_group", "select", "listbox") and not f.get("disabled")
            and is_empty_value(f.get("value")) and (f.get("invalid") or f.get("required"))]
    # the account form's own button (as the desk's _make_account has it), never a footer's or a banner's
    button = next((a for a in data.get("actions") or [] if (a.get("text") or "").strip() == pressed
                   and not a.get("disabled") and not a.get("cookie") and not a.get("aside")
                   and (a.get("account_form") or a.get("in_account_form")
                        or a.get("form_submit") and a.get("after_password"))),
                  None)
    if sum(f.get("kind") == "password" for f in fields) < 2 or not left or button is None:
        return ""
    # never with a CAPTCHA or security questions on it (the person's), nor on a page that is the application too, nor
    # for a choice that signs up for anything (job alerts, a newsletter, a talent community)
    if pipeline._captcha_on(data) or pipeline._security_asked(data) or pipeline._account_and_application(data) \
            or any(pipeline._never_for_them(" ".join([f.get("label") or "", *(f.get("options") or [])]),
                                            only=pipeline._AGREEMENT_KINDS)
                   or _SIGN_UP_BOX.search(f.get("label") or "") or asks_ssn(f) for f in left):
        return ""
    answers = [{"id": f["id"], "value": fake_answer(f)} for f in left]
    filled = (await server.fill_form(answers)).get("results") or []
    if not any(r.get("ok") for r in filled):
        return ""
    # (the account's, never an application's)
    await server.browser._locator(run.page, button["id"]).click(timeout=10000)
    await asyncio.sleep(ACCOUNT_MADE_WAIT)
    return ("; ".join(f"{_mask(f.get('label') or '')[:60]}: {_mask(str(a['value']))[:60]}"
                      for f, a in zip(left, answers))
            + f"; pressed \u201c{pressed}\u201d")


def agreed_words(agreed: list[dict[str, Any]], seen: set[tuple[str, str, str]] | None = None) -> list[dict[str, Any]]:
    """What the desk agreed to for the applicant (pipeline.Run.agreed: each notice, terms gate, attestation and account
    box, in the words its rules read: their first 4,000 characters, and past them the windows around a waiver's or a
    sign-up's words), for the live audit to read again (live_audit.py's agreements): every text scrubbed as a page
    the run stopped on is (job_apply.fixtures: the profile's details taken out), and masked as all the run writes
    (the test identity's email and passwords). With `seen`, only those not in it, which it then holds."""
    secrets = personal_strings(Profile.load())

    def scrub(text: Any) -> str:
        return _mask(redact(str(text or ""), secrets))

    out = []
    for a in agreed:
        key = (str(a.get("sha") or ""), str(a.get("heading") or ""), str(a.get("button") or ""))
        if seen is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append({"what": str(a.get("what") or ""), "heading": scrub(a.get("heading")),
                    "button": scrub(a.get("button")), "words": scrub(a.get("words")),
                    "choices": [scrub(c) for c in a.get("choices") or []],
                    "windows": [scrub(w) for w in a.get("windows") or []], "sha": key[0]})
    return out


async def check_pipeline(company: dict[str, Any], out: Path, rec: dict[str, Any], fixtures: bool = False) -> None:
    from job_apply.pipeline import Applier, placed_key, question_key

    found = await employers_postings(company["name"], QUERY_AZ, STATE, 5)
    if not found["results"]:
        found = await employers_postings(company["name"], QUERY_ANY, None, 3)
    if not found["results"]:
        failed = next(iter(found["errors"].values()), "")  # (a site down for maintenance, say)
        rec["note"] = "no postings found" + (f" (the search failed: {failed[:200]})" if failed else "")
        return
    first = best_posting(found["results"])
    rec["posting"] = {k: first.get(k) for k in ("title", "location", "url")}
    apply_url = ""
    try:  # as the desk does: the posting's own apply link, when it has one
        read = await fetch_posting(first["url"])
        apply_url = read.apply_url
        rec["posting"]["pay"] = pay.shown(pay.from_fields(vars(read)))  # (nightly_summary --artifacts says it)
    except Exception as e:
        rec["posting"]["read_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    rec["posting"]["apply_url"] = apply_url
    job = server.add_job(url=first["url"], title=first["title"], company=company["name"], apply_url=apply_url)["job"]
    if TAILORED:  # (the weekly probe's: before the desk applies, as Claude's render_document would leave it)
        rec["tailored"] = await drop_tailored_resume(job)
    applier = Applier(server)
    applier.start()
    rec["rounds"] = []
    run = None
    agreed: set[tuple[str, str, str]] = set()  # (each agreement in the round it was made in: agreed_words)

    async def keep_first_stop() -> None:
        """The page the site's error stopped on, kept beside the one the run ends on (pipeline/<employer>/first-stop,
        masked as that one), before the desk's try by itself opens the job afresh in its tab."""
        try:
            while run is not None and run.job_id in applier._slots:  # (its stop's page still being saved)
                await asyncio.sleep(0.2)
            server.browser.use_tab(run.page if run is not None else None)
            snap = await server.debug_snapshot(note=f"live pipeline: {company['name']}, its first stop")
            first = out / "pipeline" / slug(company["name"]) / "first-stop"
            shutil.copytree(snap["saved_to"], first, dirs_exist_ok=True)
            if _mask is not _no_mask:
                live_identity.mask_files(first, _mask)
            if INBOX_IN_PROFILE:
                live_identity.drop_images(first)
            rec["first_stop"] = "first-stop"
        except Exception as e:  # (the run's record stands without it)
            rec["first_stop_error"] = f"{type(e).__name__}: {str(e)[:200]}"

    try:
        run = applier.enqueue(job["id"])
        rounds = QUESTION_ROUNDS + RESUME_ROUNDS + (MAIL_ROUNDS if TEST_IDENTITY else 0)
        resumes = RESUME_ROUNDS
        for n in range(rounds):
            retried = await wait_for_round(run, on_retry=None if rec.get("first_stop") else keep_first_stop)
            await pass_ended(applier, run)
            rec["rounds"].append({
                # the stop the site's error made before the desk's try by itself, where it made one (live_compare's
                # detail says "tried again")
                **({"retried": retried} if retried else {}),
                "status": run.status, "need": run.need, "code": _stop_code(run), "reason": run.reason, "url": run.url,
                "log": list(run.log),
                # where the round's (last) pass spent its time, in seconds (tally.py): nightly_summary.py --timing
                **({"parts": dict(run.parts)} if getattr(run, "parts", None) else {}),
                "questions": [{k: q.get(k)
                               for k in ("label", "kind", "required", "section", "options", "error", "account")
                               if k not in ("account", "section") or q.get(k)} for q in run.questions],
                # each asked-about field's markup, to see what kind of control it is
                "markup": await _question_markup(run),
                # and the words just above each, for one with none of its own
                "above": await _words_above(run),
                "page": run.page_info,
                # what the desk agreed to for the applicant since the last round, in the words its rules read
                "agreed": agreed_words(run.agreed, agreed),
                "look_at": run.public()["look_at"],  # (what Submit for me would leave it for: review_check)
            })
            if run.need in ("stuck", "sign_in"):  # (an account's step it stopped on, too: UKG Pro's, Oct 2026)
                await print_shot(company["name"], run.page)
            if run.status == "needs_you" and any(_NO_CHOICES.search(q.get("error") or "") for q in run.questions):
                # a pick-only list that showed no choices, looked at before it's answered (pick_list_probe)
                rec["rounds"][-1]["pick_lists"] = await pick_list_probe(run)
            if run.status == "needs_you" and run.need == "questions":
                if n == rounds - 1:
                    # the last round: its questions stay as they are, for the list probe below (answered and queued
                    # again, they were cleared, and the job was still running when the run was stopped: run 44's
                    # Workday lists at Air Products, ASML and Wells Fargo were never probed)
                    break
                if any(asks_ssn(q) for q in run.questions):
                    # a Social Security Number asked: the applicant's own, never made up (fake_answer), so as far as
                    # the run goes, as the person would be asked it here
                    rec["rounds"][-1]["expected_end"] = "a Social Security Number asked: the applicant's own"
                    break
                labels = [q.get("label") or "" for q in run.questions]
                for q in run.questions:
                    # (as the desk's card keys them: a label more than one box has, a date's Month, Day and Year,
                    # by its own box, or the year's answer goes in all three and the date is asked again and again)
                    own = bool(q.get("twin")) or labels.count(q.get("label") or "") > 1 or (
                        q.get("role") == "spinbutton"
                        and str(q.get("sublabel") or "").lower() in ("month", "day", "year"))
                    key = placed_key(q) if own else question_key(q.get("label") or "")
                    run.once[key] = fake_answer(q)
                applier.enqueue(job["id"], front=True)
                continue
            if (TEST_IDENTITY and SECURITY_ANSWERS and run.status == "needs_you" and run.need == "sign_in"
                    and "security_answered" not in rec and run.questions
                    and all(q.get("account") for q in run.questions) and n < rounds - 1):
                # an account form's security questions on the desk's card, answered as a person would there
                # (--security-answers: the owner's call, Oct 14), for the test identity alone; the desk then
                # creates the account and goes on
                rec["security_answered"] = True
                seed = live_identity.credentials(os.environ)[2]
                run.account_answers = {placed_key(q): live_identity.security_answer(q, seed) for q in run.questions}
                applier.enqueue(job["id"], front=True)
                continue
            if (TEST_IDENTITY and run.status == "needs_you" and run.need == "sign_in" and "account_choice" not in rec
                    and "that choice is yours" in (run.reason or "") and n < rounds - 1):
                # a Create Account choice the desk leaves to the person, made as they would (finish_account_choices)
                rec["account_choice"] = await finish_account_choices(run) or "none made"
                if rec["account_choice"] != "none made":
                    applier.resume(job["id"])
                    continue
            if (TEST_IDENTITY and run.status == "needs_you" and run.need == "stuck" and "assessment" not in rec
                    and re.search(r"\bassessment\b", run.reason or "", re.I) and n < rounds - 1):
                # its assessment taken with random answers, then the application carried on (take_assessment)
                await take_assessment(run, rec)
                applier.resume(job["id"])
                continue
            if (run.status == "needs_you" and run.need == "stuck" and resumes and n < rounds - 1
                    and not refused_at_oracle(run)):
                # pressed Resume once, as a person would with nothing else done: what a second try gets to
                resumes -= 1
                rec["rounds"][-1]["resumed"] = True
                applier.resume(job["id"])
                continue
            if TEST_IDENTITY and await wait_for_mail(applier, run):
                continue  # the desk read the emailed code or link, and went on by itself
            if TEST_IDENTITY and run.need == "email_code" and list(run.log) != rec["rounds"][-1]["log"]:
                # the wait ended, and the desk did something meanwhile (typed the code, said why it stopped):
                # its record as it is now, not as it was when it paused
                rec["rounds"].append({"status": run.status, "need": run.need, "code": _stop_code(run),
                                      "reason": run.reason, "url": run.url,
                                      "log": list(run.log), "questions": [], "markup": [], "page": run.page_info,
                                      "agreed": agreed_words(run.agreed, agreed),
                                      "look_at": run.public()["look_at"]})
            break
    finally:
        if TEST_IDENTITY and run is not None and (rec.get("rounds") or [{}])[-1].get("need") == "email_code":
            await report_inbox(company["name"], applier, run)
        await applier.stop()
        if run is not None:
            rec["ats"] = detect_ats(run.url) or ""  # (the job system the desk ended on: the compare says it by this)
        if run is not None and (run.draft or run.kept_unchecked):
            # (it showed answers the desk didn't give: a draft of an earlier night's, its holds counted apart)
            rec["reopened_draft"] = True
        if run is not None and run.sends_refused:  # (practice mode's lock refused a send: the audit fails the check)
            rec["sends_refused"] = list(run.sends_refused)
        if run is not None:  # what it agreed to after its last round was recorded (a code read, a time limit's end)
            rec["agreed_after"] = agreed_words(run.agreed, agreed)
        if (rec.get("rounds") or [{}])[-1].get("need") == "sign_in":
            rec["account_form"] = await account_form()
        if run is not None and any(_NO_MATCH.search(q.get("error") or "") for q in run.questions):
            rec["lists"] = await list_probe(run.questions)
        try:
            if run is not None:  # the job's own tab, not whichever the browser was last on (Benchmark's, run 11: blank)
                server.browser.use_tab(run.page)
                await bake_values(run.page)  # (the boxes' values into the saved page: the values audit reads them)
            snap = await snapshot(f"live pipeline: {company['name']}")
            dest = out / "pipeline" / slug(company["name"])
            shutil.copytree(snap["saved_to"], dest, dirs_exist_ok=True)
            # the form on the page it ended on, for the compare (a review page that asks something new: live_compare)
            with contextlib.suppress(OSError, ValueError, AttributeError):
                rec["form"] = live_compare.form_shape(
                    json.loads((dest / "snapshot.json").read_text(encoding="utf-8")).get("fields") or [])
            if _mask is not _no_mask:  # (password boxes are saved empty; the test inbox's address is masked too)
                live_identity.mask_files(dest, _mask)
            if INBOX_IN_PROFILE:
                live_identity.drop_images(dest)
            if run is not None and run.agreed:  # (all the job's agreements, beside the page: after the masking above,
                try:                            # and never in its way; written scrubbed and masked itself)
                    _save(dest / "agreed.json", json.dumps(agreed_words(run.agreed), indent=1, ensure_ascii=False))
                except Exception as e:
                    rec["agreed_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            if fixtures and stopped_short(rec):
                # the page it stopped on, whatever the stop, as a test fixture (the fake applicant's details only),
                # and what the desk decides on it (decide_fixture, below)
                try:
                    rec["fixture"] = make_fixture(dest, f"pipeline-{slug(company['name'])}", out)
                except Exception as e:  # (the page is saved all the same: not a snapshot's failure)
                    rec["fixture_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        except Exception as e:  # the record matters more than the snapshot
            rec["snapshot_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        if run is not None and (rec.get("rounds") or [{}])[-1].get("status") != "ready":
            rec["final_form"] = await final_form()  # (after the snapshot: reading lists opens them)
        if rec.get("fixture"):  # (after the final form's read too: it opens the saved page in the job's tab)
            try:
                await decide_fixture(rec["fixture"], out, rec["rounds"][-1])
            except Exception as e:  # (the fixture stands without it)
                rec["decision_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        await server.close_browser()


def refused_at_oracle(run: Any) -> bool:
    """A stop on an Oracle site's "Try again later" (its email step's, at 18 employers on the check's machine): a
    Resume there is another press the site refuses, so the check makes none."""
    return run.code == "try_later" and detect_ats(str(run.url or "")) == "oracle_hcm"


async def pass_ended(applier: Any, run: Any, seconds: float = 30) -> None:
    """Wait for the pass that stopped the job to end: it saves the stop's page after the card is up, and only then
    notes where its time went (Run.parts)."""
    until = time.monotonic() + seconds
    while (run.job_id in getattr(applier, "_slots", {}) and run.status not in ("queued", "running")
           and time.monotonic() < until):
        await asyncio.sleep(0.2)


async def wait_for_round(run: Any, poll: float = 0.5,
                         on_retry: Callable[[], Awaitable[None]] | None = None) -> dict[str, Any] | None:
    """Wait out a round of the desk's work on the job: until it stops for the person or is done, within PIPELINE_WAIT.
    A stop on the site's own passing error that the desk tries again by itself (its retry_at: pipeline.RETRY_AFTER,
    JOB_APPLY_RETRY_AFTER here) is waited out too, the round's time counted from the try (`on_retry` first: its page
    kept): the stop it made then ({"code", "reason", "opened": whether the try opened the job again, and where it
    didn't, "called_off": why}), or None where it made none."""
    start = time.monotonic()
    retried: dict[str, Any] | None = None
    tries = 0
    while run.status in ("queued", "running") or float(getattr(run, "retry_at", 0) or 0):
        if run.status == "needs_you" and retried is None:
            retried = {"code": _stop_code(run), "reason": run.reason}
            tries = int(getattr(run, "site_retries", 0) or 0)
            if on_retry is not None:
                await on_retry()
            start = time.monotonic() + max(run.retry_at - time.time(), 0.0)
        if time.monotonic() - start > PIPELINE_WAIT:
            raise TimeoutError(f"still {run.status} after {PIPELINE_WAIT}s; log: {run.log[-3:]}")
        await asyncio.sleep(poll)
    if retried is not None:
        retried["opened"] = int(getattr(run, "site_retries", 0) or 0) > tries
        if not retried["opened"]:  # (called off: its tab changed, say, as the try came due)
            off = [line for line in run.log if line.startswith("I didn't try this job again")]
            retried["called_off"] = off[-1].split(": ", 1)[-1] if off else ""
    return retried


async def drop_tailored_resume(job: dict[str, Any]) -> dict[str, Any]:
    """--tailored-resume (the weekly probe, scripts/live_probes.py): a clearly marked tailored test resume in the job's
    folder, made as render_document makes one (its Markdown printed to a PDF by render.to_html and render_pdf) from
    this run's own fake profile, under a name of its own (live_probes.tailored_name(), new each day, never the profile
    resume's live_identity.RESUME_NAME), so the review page tells the two apart. The desk prefers it to the profile's
    (autofill.tailored_document): "picked" says which file that finds. What was done, or the "error"."""
    from job_apply import render
    from job_apply.autofill import tailored_document

    name = live_probes.tailored_name()
    try:
        tracked = server.tracker().get(job["id"]) or {}
        folder = Path(tracked["folder"])
        profile = yaml.safe_load((_HOME / "profile.yaml").read_text(encoding="utf-8")) or {}
        markdown = live_probes.tailored_markdown(profile, str(job.get("title") or ""), str(job.get("company") or ""))
        folder.mkdir(parents=True, exist_ok=True)
        pages = await render.render_pdf(render.to_html(markdown, "resume", title="Tailored test resume"), folder / name)
        picked = tailored_document(tracked, "resume")
    except Exception as e:  # said in the record: the probe fails with it
        return {"file": name, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    picked_name = Path(picked).name if picked else None
    if picked_name != name:
        return {"file": name, "pages": pages, "picked": picked_name,
                "error": f"the desk would take {picked_name or 'no tailored file'} from the job's folder, not {name}"}
    return {"file": name, "pages": pages, "picked": picked_name}


async def wait_for_mail(applier: Any, run: Any) -> bool:
    """The test identity's inbox is watched: a run paused for an emailed code or password-reset
    link is carried on by the desk itself once the email comes (no one presses Resume). True once
    it has moved on, within MAIL_WAIT."""
    if not (run.status == "needs_you" and run.need == "email_code" and applier.mail_login() is not None):
        return False
    deadline = time.monotonic() + MAIL_WAIT
    while time.monotonic() < deadline:
        if (run.status, run.need) != ("needs_you", "email_code"):
            return True
        await asyncio.sleep(1)
    return False


async def report_inbox(company: str, applier: Any, run: Any) -> None:
    """--test-identity, a run that ended still waiting on an emailed code or link: print one LIVE_INBOX line
    of what the inbox held in the last 15 minutes (live_identity.inbox_report: each message's sender's
    domain, its subject, when it came, whether the desk's sender check lets it through and whether it reads
    a code from it; the Spam folder too), so the next run says why the desk missed it. Never the inbox's
    address or password, nor a message's text. A fault here is said on the line and nothing else changes."""
    report: dict[str, Any] = {"company": company}
    try:
        senders = applier._mail_senders(run)  # (who this job's code may come from)
        report.update(await asyncio.to_thread(live_identity.inbox_report, os.environ, senders, run.paused_at))
        report["mail_problem"] = applier.mail_problem  # (what the desk itself said of reading the inbox)
        # (its own looks)
        report["desk"] = {"looks": getattr(run, "mail_looks", None), "last": getattr(run, "mail_last", None)}
    except Exception as e:  # a diagnostic: the run's record stands without it
        report["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    print("LIVE_INBOX " + json.dumps(report, default=str), flush=True)


async def pipeline_main(companies: list[dict[str, Any]], out: Path, fixtures: bool = False) -> int:
    from job_apply.pipeline import _retry_after

    records = []
    wait = ((QUESTION_ROUNDS + RESUME_ROUNDS) * PIPELINE_WAIT + 60 + (MAIL_ROUNDS * MAIL_WAIT if TEST_IDENTITY else 0)
            + _retry_after() + PIPELINE_WAIT)  # (and one try by itself after a site's error, with its pass)
    for company in [c for c in companies if c.get("search")]:
        started = time.time()
        rec: dict[str, Any] = {"company": company["name"]}
        if TEST_IDENTITY:  # each of its employers with its own role: its jobs, and a background to match
            use_role(ROLE_AT.get(company["name"], "technician"), company["name"] if PLUS else None)
        else:  # the test inbox's address where a site refuses example.com, else the run's own
            use_role(ROLE, live_identity.broad_email(company["name"], os.environ))
        rec["profile"] = profile_values()  # (what its review page should show: live_audit.py's values check)
        try:
            await asyncio.wait_for(check_pipeline(company, out, rec, fixtures), wait)
        except Exception as e:
            rec["crash"] = f"{type(e).__name__}: {str(e)[:300]}"
            rec["trace"] = crash_trace(traceback.format_exc())
            await server.close_browser()
        rec["seconds"] = round(time.time() - started, 1)
        records.append(rec)
        print("\nLIVE_PIPELINE " + json.dumps(rec, default=str), flush=True)  # (on a line of its own, always)
    _save(out / "pipeline.json", json.dumps(records, indent=2, default=str))
    _pipeline_report(records, out)
    return 0


def _pipeline_report(records: list[dict[str, Any]], out: Path) -> None:
    lines = ["| Company | Posting | Ended | Waiting on | Steps | Questions answered |", "|---|---|---|---|---|---|"]
    for r in records:
        rounds = r.get("rounds") or []
        last = rounds[-1] if rounds else {}
        lines.append("| {} | {} | {} | {} | {} | {} |".format(*map(_cell, (
            r["company"], ((r.get("posting") or {}).get("title") or r.get("note") or "")[:40],
            r.get("crash", "")[:50] or last.get("status", "–"), last.get("need", ""),
            len(last.get("log") or []), sum(len(x.get("questions") or []) for x in rounds[:-1]),
        ))))
    _save(out / "report.md", "\n".join(lines) + "\n")
    print("\n".join(lines))


async def parallel_main(args: argparse.Namespace) -> int:
    """Run the employers in args.parallel groups at once, each in its own process (a home, a
    browser and a fake email of its own). Each line they print is passed on as it comes, so a
    run stopped part way (the nightly check's time limit) keeps the employers it reached."""
    n = args.parallel
    passed = [*(["--companies", args.companies] if args.companies else []), *(["--fixtures"] if args.fixtures else []),
              *(["--pipeline"] if args.pipeline else []),
              *(["--fake-passwords"] if args.fake_passwords and not args.test_identity else []),
              *(["--test-identity"] if args.test_identity else []),  # (its inbox and passwords: in the environment)
              *(["--everywhere"] if args.everywhere else []), *(["--plus"] if args.plus else []),
              *(["--security-answers"] if args.security_answers else []),
              *(["--derived-password"] if args.derived_password else []),
              *(["--tailored-resume"] if args.tailored_resume else []),
              *(["--machine", args.machine] if args.machine else []),
              *(["--save-postings", str(args.save_postings)] if args.save_postings else []),
              *(["--lists", args.lists] if args.lists else []), *(["--role", args.role] if args.role else []),
              "--profile-shape", args.profile_shape]
    children = [await asyncio.create_subprocess_exec(
        sys.executable, __file__, *passed, "--shard", f"{i}/{n}", "--out", str(args.out / f"shard-{i}"),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, limit=2 ** 24) for i in range(n)]

    async def relay(child: Any) -> None:
        while line := await child.stdout.readline():  # whole lines only: they never run into each other
            sys.stdout.write(line.decode(errors="replace"))
            sys.stdout.flush()
        await child.wait()

    await asyncio.gather(*(relay(c) for c in children))
    if args.pipeline:
        records = []
        for i in range(n):
            with contextlib.suppress(OSError, ValueError):
                records += json.loads((args.out / f"shard-{i}" / "pipeline.json").read_text(encoding="utf-8"))
        _save(args.out / "pipeline.json", json.dumps(records, indent=2, default=str))
        _pipeline_report(records, args.out)
    return max((c.returncode or 0) for c in children)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

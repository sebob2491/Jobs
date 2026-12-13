"""The YAML shipped with the plugin must load and use known values."""

from pathlib import Path

import pytest
import yaml

from job_apply import config
from job_apply.ats import ATS_NAMES


def test_profile_template_loads_with_safe_defaults(tmp_path):
    data = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    prof = config.Profile(data)
    s = prof.settings
    assert (s.submit_mode, s.auto_submit_ats, s.email_codes, s.email_tracking) == ("review", [], False, False)
    assert "personal.first_name" in prof.missing_required()
    assert data["work_history"] == [] and data["education_history"] == []
    assert data["preferences"]["how_did_you_hear"] is None  # (asked once on the desk, never preset: 0.3.175)
    assert all("match" in a for a in data["answers"])


def test_accepting_cookies_is_the_persons_choice():
    """Off unless set to true, as written: "yes" or a missing setting leaves banners to the person."""
    assert config.Settings.from_dict({}).accept_cookies is False
    assert config.Settings.from_dict({}).warnings == []
    assert config.Settings.from_dict({"accept_cookies": "yes"}).accept_cookies is False
    assert config.Settings.from_dict({"accept_cookies": True}).accept_cookies is True


def test_managing_accounts_is_on_unless_turned_off_and_never_in_practice_mode(monkeypatch):
    """On where the profile doesn't say (the owner's choice; setup and the desk page tell each
    person); off for false, no or off, and for an answer it can't read or a settings section that
    isn't one, since it acts in the person's name. Practice mode, which sends nothing, never makes
    an account or resets a password, even with it set to true."""
    def manage(settings):
        return config.Settings.from_dict(settings).may_manage_accounts

    assert manage({}) is True and manage(None) is True and manage({"manage_accounts": None}) is True
    assert manage({"manage_accounts": True}) is True and manage({"manage_accounts": "yes"}) is True
    for off in (False, "false", "no", "off", "maybe"):
        assert manage({"manage_accounts": off}) is False, off
    assert config.Settings.from_dict("review").may_manage_accounts is False  # a settings: line that isn't a section
    assert manage({"submit_mode": "dry_run"}) is False
    assert manage({"manage_accounts": True, "submit_mode": "dry_run"}) is False
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert manage({"manage_accounts": True}) is False
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    assert config.Settings.from_dict({}).manage_accounts_chosen is False
    assert config.Settings.from_dict({"manage_accounts": True}).manage_accounts_chosen is True


def test_accepting_notices_is_on_unless_turned_off_and_never_in_practice_mode(monkeypatch):
    """settings.accept_notices (agreeing to an employer's notice about AI screening, and to an
    application's attestation) is on where the profile doesn't say: the owner's choice, which setup
    tells each person. Off for false, no or off, an answer it can't read, or a settings section
    that isn't one, since it agrees in the person's name; and never in practice mode."""
    def accept(settings):
        return config.Settings.from_dict(settings).may_accept_notices

    assert accept({}) is True and accept({"accept_notices": None}) is True and accept({"accept_notices": "yes"}) is True
    for off in (False, "false", "no", "off", "maybe"):
        assert accept({"accept_notices": off}) is False, off
    assert config.Settings.from_dict("review").may_accept_notices is False
    assert accept({"accept_notices": True, "submit_mode": "dry_run"}) is False
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert accept({"accept_notices": True}) is False
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    template = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    assert template["settings"]["accept_notices"] is True  # the template says so, and how to turn it off


def test_jobs_at_once_is_two_unless_the_profile_says_and_never_past_five():
    """settings.jobs_at_once: how many jobs the Job Desk fills at once (the owner's ask, Oct 16: a queue of 76 took
    hours one at a time; Oct 24: up to 5, for a desk left to go through the whole list). Two where the profile doesn't
    say; 1 to 5 as written; anything else is said, and the nearest it can be (or two)."""
    def at_once(raw):
        s = config.Settings.from_dict({} if raw is None else {"jobs_at_once": raw})
        return s.jobs_at_once, s.warnings

    assert at_once(None) == (2, [])
    assert at_once(1) == (1, []) and at_once(5) == (5, []) and at_once("3") == (3, []) and at_once(" 1 ") == (1, [])
    for raw, n in ((0, 1), (6, 5), (-2, 1), ("many", 2), (True, 2), (2.5, 2), ([2], 2)):
        got, warnings = at_once(raw)
        assert got == n and len(warnings) == 1 and "jobs_at_once" in warnings[0], (raw, got, warnings)
    template = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    assert template["settings"]["jobs_at_once"] == 2  # the template says so, and what it does


def test_follow_up_days_is_ten_unless_the_profile_says_and_from_one_to_ninety():
    """settings.follow_up_days: how many days an application sent in waits with no reply before the desk's My
    applications marks it for a follow-up (the code review's worth building 7). Ten where the profile doesn't say; 1 to
    90 as written; anything else is said, and the nearest it can be (or ten). A key a letter short of it is said too,
    and the template has it, with nothing said of it."""
    def days(raw):
        s = config.Settings.from_dict({} if raw is None else {"follow_up_days": raw})
        return s.follow_up_days, s.warnings

    assert days(None) == (10, []) and days("") == (10, [])
    assert days(1) == (1, []) and days(90) == (90, []) and days(14) == (14, []) and days(" 7 ") == (7, [])
    for raw, n in ((0, 1), (365, 90), (-3, 1), ("soon", 10), (True, 10), (7.5, 10), ([7], 10)):
        got, warnings = days(raw)
        assert (got == n and len(warnings) == 1
                and "settings.follow_up_days should be a number from 1 to 90" in warnings[0]), (raw, got, warnings)
    assert config.Settings.from_dict({"follow_up_day": 7}).warnings == [
        "Unknown settings key 'follow_up_day' (it has no effect); did you mean 'follow_up_days'?"]
    template = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    assert template["settings"]["follow_up_days"] == 10 and config.Profile(template).settings.warnings == []


IDENTITY_EMAIL = "jobdesk.test@example.com"
PRACTICE = {"submit_mode": "dry_run", "manage_accounts": True, "accept_notices": True}


def _identity_settings(email=IDENTITY_EMAIL, settings=None):
    return config.Profile({"personal": {"email": email}, "settings": settings or PRACTICE}).settings


def test_the_live_checks_test_identity_makes_accounts_and_agrees_in_practice_mode(monkeypatch):
    """The nightly live check's test identity (scripts/live_smoke.py --test-identity; the owner's call,
    Oct 10) is the one exception to "never in practice mode": it makes accounts and agrees to notices
    there. Only with JOB_APPLY_LIVE_TEST_IDENTITY=1 and the hard switch JOB_APPLY_NEVER_SUBMIT=1 in the
    environment, and the profile's email being the environment's LIVE_TEST_EMAIL."""
    assert not _identity_settings().may_manage_accounts  # practice mode, as ever
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    monkeypatch.setenv("LIVE_TEST_EMAIL", IDENTITY_EMAIL)
    assert not _identity_settings().test_identity  # the live check's switch isn't on
    monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "1")
    s = _identity_settings()
    assert (s.test_identity, s.may_manage_accounts, s.may_accept_notices) == (True, True, True)
    assert _identity_settings(" JobDesk.Test@Example.com ").test_identity  # however a site wrote it back
    # the profile still says: off is off
    off = _identity_settings(settings={**PRACTICE, "manage_accounts": False, "accept_notices": False})
    assert off.test_identity and not off.may_manage_accounts and not off.may_accept_notices
    # without the hard switch on Submit, it isn't the live check
    monkeypatch.delenv("JOB_APPLY_NEVER_SUBMIT")
    assert not _identity_settings().test_identity and not _identity_settings().may_manage_accounts
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "true")  # only "1" turns it on
    assert not _identity_settings().test_identity


@pytest.mark.parametrize("email", ["sam.rivera@example.com", "", None, "jobdesk.test@example.com.example.net",
                                   "x.jobdesk.test@example.com"])
def test_a_persons_own_profile_is_never_the_test_identity(monkeypatch, email):
    """With the live check's switches on, a profile whose email isn't LIVE_TEST_EMAIL (a person's own)
    makes no account and agrees to nothing in practice mode, whatever its settings say; and with no
    LIVE_TEST_EMAIL at all, a profile without an email isn't the test identity either."""
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "1")
    monkeypatch.setenv("LIVE_TEST_EMAIL", IDENTITY_EMAIL)
    s = _identity_settings(email)
    assert not (s.test_identity or s.may_manage_accounts or s.may_accept_notices)
    monkeypatch.setenv("LIVE_TEST_EMAIL", "")
    assert not _identity_settings(email).test_identity


def test_the_test_identity_never_submits(monkeypatch):
    """The test identity is let make accounts and agree to notices, and nothing more: practice mode
    stays (the hard switch makes even submit_mode: auto a dry run), so no Submit is pressed for it,
    automatically or when asked."""
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "1")
    monkeypatch.setenv("LIVE_TEST_EMAIL", IDENTITY_EMAIL)
    s = _identity_settings(settings={**PRACTICE, "submit_mode": "auto", "auto_submit_ats": ["workday", "greenhouse"]})
    assert s.test_identity and s.may_manage_accounts
    assert s.dry_run and s.submit_mode == "dry_run"
    assert not s.may_auto_submit("workday") and not s.may_auto_submit("greenhouse")


def test_submit_mode_spellings():
    from job_apply.config import Settings

    for raw in ("dry_run", "dry-run", "Dry Run", "dryrun", "practice"):
        assert Settings.from_dict({"submit_mode": raw}).submit_mode == "dry_run", raw
    assert Settings.from_dict({"submit_mode": "AUTO"}).submit_mode == "auto"
    odd = Settings.from_dict({"submit_mode": "yolo"})
    assert odd.submit_mode == "review" and "yolo" in odd.warnings[0]
    assert Settings.from_dict({}).warnings == []


def test_click_guard_rules(monkeypatch):
    import pytest

    from job_apply.browser import BrowserSession, SubmitBlocked

    check = BrowserSession._check_clickable
    with pytest.raises(SubmitBlocked):
        check({"label": "Submit Application", "text": "Submit Application", "formSubmit": False})
    with pytest.raises(SubmitBlocked):
        check({"label": "Apply", "text": "Apply", "formSubmit": True})
    check({"label": "Apply", "text": "Apply", "formSubmit": False})  # Workday's start button isn't in a form
    check({"label": "Send it", "text": "Send it", "formSubmit": True})
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    check({"label": "Save and Continue", "text": "Save and Continue", "formSubmit": True})
    check({"label": "Next", "text": "Next", "formSubmit": True})
    with pytest.raises(SubmitBlocked):
        check({"label": "Send it", "text": "Send it", "formSubmit": True})


def test_practice_modes_lock_lets_through_only_the_test_identitys_agreements(monkeypatch):
    """Practice mode refuses a form's button that isn't a step button: it may send the application.
    The live check's test identity agrees to notices in practice mode, so a button the desk found
    agrees to one (`agreement`: Charles Schwab's iCIMS privacy gate, "I Acknowledge the Privacy
    Notice", a form's own) goes through for it, and nothing else does: not a "Send" or a "Finish"
    said to agree, not the final submit, not a cookie banner, not the button unsaid, not any other
    profile's, nor the test identity's with accept_notices off."""
    from job_apply.browser import BrowserSession, SubmitBlocked

    check = BrowserSession._check_clickable
    ack = {"label": "I Acknowledge the Privacy Notice", "text": "I Acknowledge the Privacy Notice", "formSubmit": True}
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    with pytest.raises(SubmitBlocked, match="^Dry run"):
        check(ack, agreement=True)  # an ordinary practice-mode profile's
    monkeypatch.setenv("JOB_APPLY_LIVE_TEST_IDENTITY", "1")
    monkeypatch.setenv("LIVE_TEST_EMAIL", "sam.rivera@example.com")  # (the conftest profile's)
    assert config.Profile.load().settings.test_identity
    check(ack, agreement=True)
    with pytest.raises(SubmitBlocked, match="^Dry run"):
        check(ack)  # not found to agree: the lock as before
    sends = ["Send", "Finish", "Send application", "Complete my application", "Confirm and send"]  # (a form's or not)
    for text, form in [*((t, True) for t in [*sends, "I Acknowledge and Send", "I Accept and Apply", "Apply"]),
                       *((t, False) for t in [*sends, "Submit application"])]:
        with pytest.raises(SubmitBlocked):
            check({"label": text, "text": text, "formSubmit": form}, agreement=True)
    with pytest.raises(SubmitBlocked, match="^Cookie"):
        check({"label": "Accept All Cookies", "text": "Accept All Cookies", "cookie": True, "formSubmit": True},
              agreement=True)
    monkeypatch.setattr(config.Settings, "may_accept_notices", property(lambda s: False))  # accept_notices: false
    with pytest.raises(SubmitBlocked, match="^Dry run"):
        check(ack, agreement=True)


def test_the_click_tool_never_says_a_press_agrees():
    """Browser.click's `agreement` is the Job Desk's, for a press it found agrees to a notice: the
    click tool Claude calls never passes it on (so the lock it loosens isn't Claude's to loosen)."""
    import inspect

    from job_apply import server

    assert list(inspect.signature(server.click).parameters) == ["target"]
    assert "agreement" not in inspect.getsource(server.click)


def test_every_employer_list_loads_with_known_values():
    """The plugin's employer lists (data/companies.yaml and data/lists/*.yaml, which a
    person's companies.yaml names) and the template that names them. A misspelt search kind
    would leave that employer out of every search, silently."""
    from job_apply.search import BROWSER_SEARCHES, SEARCHERS, employer_lists

    from job_apply.autofill import norm

    lists = employer_lists()
    assert len(yaml.safe_load(lists["semiconductor-az"].read_text(encoding="utf-8"))["companies"]) >= 20
    for name, path in lists.items():
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        names = [norm(c["name"]) for c in data["companies"]]  # as load_companies tells them apart
        assert names and len(names) == len(set(names)), name
        for c in data["companies"]:
            assert c["careers_url"].startswith("https://"), (name, c)
            assert c["ats"] in set(ATS_NAMES) | {"custom", "unknown"}, (name, c)
            assert c["confidence"] in {"high", "medium", "low"}, (name, c)
            for kind in c.get("search") or {}:
                assert kind in set(SEARCHERS) | BROWSER_SEARCHES, (name, c["name"], kind)
            # a search, or why there's none (`no_search:`, which the live check reports): never neither, never both
            why = c.get("no_search")
            assert bool(c.get("search")) != (isinstance(why, str) and bool(why.strip())), (name, c["name"])
    template = yaml.safe_load((config.PLUGIN_ROOT / "templates" / "companies.example.yaml").read_text(encoding="utf-8"))
    assert set(template["lists"]) <= set(lists) and template["companies"] == []


def test_the_templates_hospital_question_is_only_the_exclusion_question():
    """The profile template's answer for hospitals' exclusion question (Mayo Clinic's, live)
    must not answer a question that only mentions Medicare: its "No" would say the person has
    no Medicare billing experience."""
    import re

    data = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    pattern = next(a["match"] for a in data["answers"] if "medicare" in a["match"])
    for asked in ("Have you received notice from any government agency that you are or were unable to participate in "
                  "Medicare, Medicaid, or any other government program?",
                  "Have you ever been excluded from participation in any federal health care program?"):
        assert re.search(pattern, asked, re.I), asked
    assert not re.search(pattern, "Do you have experience with Medicare/Medicaid billing?", re.I)


def test_the_templates_answers_answer_only_the_question_they_are_for():
    """A pattern is searched for anywhere in a question: the template's "background check|drug
    (test|screen)", given "Yes" for "Are you willing to take a drug test?", answered "Have you
    ever failed a drug test?" with Yes, and a felony question that mentioned a background check
    too. Each pattern answers its own question, through the answer bank forms are filled from;
    a look-alike asking the opposite is the person's."""
    import re

    from job_apply.autofill import _answer_bank

    data = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    patterns = [a["match"] for a in data["answers"]]
    prof = config.Profile({"answers": [{"match": p, "answer": f"answer {i}"} for i, p in enumerate(patterns)]})

    def answered(asked: str) -> bool:
        return _answer_bank(prof, asked) is not None

    for asked in ("Are you able to work in a cleanroom environment?",
                  "Are you willing to work in a clean room wearing a full gown?",
                  "Can you lift up to 50 lbs?",
                  "Can you lift 25-50 lbs?",
                  "Are you willing to submit to a background check and drug screen?",
                  "Are you willing to submit to a criminal background check?",
                  "This position requires a pre-employment drug test. Do you consent?",
                  "Would you be able to pass a background check and drug screen?",
                  "Do you have any relatives currently employed by this company?",
                  "Do any family members work here?",
                  "Do you have any relatives at this company?",
                  "Are you currently bound by a non-compete or non-solicitation agreement?",
                  "Have you signed a non-compete with your current employer?",
                  "Are you bound by a non-compete that would prevent you from working here?",
                  "Do you consent to a credit check?",
                  "Have you been employed by any government agency in the last two years?"):
        assert answered(asked), asked
        assert len([p for p in patterns if re.search(p, asked, re.I)]) == 1, asked  # not two patterns' answers
    for asked in ("Have you ever failed a drug test?",
                  "Have you ever refused a drug screen?",
                  "Have you ever tested positive on a drug test?",
                  "Have you ever been convicted of a felony? A conviction will not automatically disqualify you; "
                  "a background check will be conducted.",
                  "Do you have any criminal convictions? A background check will be performed.",
                  "Do you have a criminal record? All offers are contingent on a background check.",
                  "Is there anything in your background that would prevent you from passing a background check or "
                  "drug screen?",
                  "Do you have any pending charges? A background check is required.",
                  "How many years of cleanroom experience do you have?",
                  "Describe your cleanroom experience.",
                  "Can you lift 150 lbs?",
                  "Are you able to lift 250 pounds?",
                  "Relative's name",
                  "Relative's work phone",
                  "Are you willing to sign a non-compete agreement as a condition of employment?",
                  "Would you accept a non-compete agreement?",
                  "Would you be able to comply with a non-compete clause?",
                  "Have you ever declared bankruptcy or had a negative item on your credit report?",
                  "Is there anything in your credit history we should know about?",
                  "Please explain any issues in your credit history.",
                  "Have you worked for a government contractor?"):
        assert not answered(asked), asked


def test_a_profile_from_an_older_template_answers_with_todays_patterns(job_apply_home):
    """Profiles made before 0.3.61 kept the old patterns, which answered "Have you ever failed a
    drug test?" with the Yes given for "willing to take one?". Read now, such a profile uses the
    template's pattern; one the person wrote themselves is theirs, and the file isn't touched."""
    from job_apply.autofill import _answer_bank

    template = [a["match"] for a in yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))["answers"]]
    assert set(config.RETIRED_ANSWER_PATTERNS.values()) <= set(template)
    old = ("answers:\n"
           "  - match: \"background check|drug (test|screen)\"\n    answer: \"Yes\"\n"
           "  - match: \"drug-free\"\n    answer: \"Yes\"\n")
    (job_apply_home / "profile.yaml").write_text(old, encoding="utf-8")
    prof = config.Profile.load()
    assert _answer_bank(prof, "Have you ever failed a drug test?") is None
    assert _answer_bank(prof, "Are you willing to take a drug test?").value == "Yes"
    assert [a["match"] for a in prof.get("answers")][-1] == "drug-free"
    assert (job_apply_home / "profile.yaml").read_text(encoding="utf-8") == old


def test_a_settings_key_the_desk_doesnt_read_is_said():
    """"accept_notice: false" (a letter short) was read as nothing, and the notices went on being agreed to (the
    review of Oct 15): a key the desk doesn't read is said (setup_status's settings_warnings, the doctor), with
    the nearest one it does read. The template's are all read."""
    s = config.Settings.from_dict({"accept_notice": False, "submit_mode": "review", "colour": "blue"})
    assert s.accept_notices is True and s.submit_mode == "review"
    assert s.warnings == ["Unknown settings key 'accept_notice' (it has no effect); did you mean 'accept_notices'?",
                          "Unknown settings key 'colour' (it has no effect)."]
    template = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    assert config.Settings.from_dict(template["settings"]).warnings == []
    # (a settings: line that isn't a section turns the accounts and notices off: said too, the review's)
    broken = config.Settings.from_dict("review")
    assert broken.manage_accounts is False and len(broken.warnings) == 1
    assert broken.warnings[0].startswith("settings: should be a section") and "'review'" in broken.warnings[0]


def test_the_templates_settings_are_the_ones_the_desk_reads():
    """The review of Oct 18 (T9): the profile template's settings are exactly the ones the desk reads
    (config.KNOWN_SETTINGS: a key it doesn't read is said as unknown), and every settings.<key> a skill tells Claude or
    the person about is one of them."""
    import re

    template = yaml.safe_load(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"))
    assert set(template["settings"]) == set(config.KNOWN_SETTINGS)
    named = {(p.parent.name, key) for p in sorted((config.PLUGIN_ROOT / "skills").glob("*/SKILL.md"))
             for key in re.findall(r"\bsettings\.([a-z_]+)", p.read_text(encoding="utf-8"))}
    assert len({key for _, key in named}) >= 10  # (the skills' are read)
    assert {(skill, key) for skill, key in named if key not in config.KNOWN_SETTINGS} == set()


# The job systems on the plugin's employer lists that no page in tests/fixtures/live comes from yet (the review of
# Oct 18, T9): the form reader and the desk's decisions are checked offline on none of their pages. This set may only
# shrink: a page imported from a run (`nightly_summary.py --import-fixtures`) takes its system off it, and a system new
# to the lists comes with a page of its own.
WITHOUT_FIXTURE_YET = frozenset({"applicantstack", "avature", "csod", "greenhouse", "icims", "infor",
                                 "jobvite", "lever", "phenom", "smartrecruiters", "ukg"})
WITHOUT_FIXTURE_ON_OCT_18 = 11  # (lower it as the set shrinks; never raise it)


def _listed_systems() -> dict[str, list[str]]:
    """Each job system on the plugin's employer lists, with its employers: the list's `ats`, or for a "custom" or
    "unknown" one, the system its careers address is on (a company's own site)."""
    from job_apply.ats import detect_ats
    from job_apply.search import employer_lists

    systems: dict[str, list[str]] = {}
    for path in employer_lists().values():
        for c in yaml.safe_load(path.read_text(encoding="utf-8"))["companies"]:
            system = c["ats"] if c["ats"] not in ("custom", "unknown") else detect_ats(c["careers_url"])
            systems.setdefault(system, []).append(c["name"])
    return systems


def _fixture_systems() -> set[str]:
    """The job systems the pages in tests/fixtures/live come from (each page's address, as its expect.json keeps it)."""
    import json

    from job_apply.ats import detect_ats

    return {detect_ats(json.loads(p.read_text(encoding="utf-8")).get("source_url"))
            for p in (Path(__file__).parent / "fixtures" / "live").glob("*.expect.json")}


def test_every_job_system_has_a_fixture_or_is_listed_as_waiting():
    """A job system the desk meets on the employer lists either has a page in tests/fixtures/live (so a change to the
    form reader or the desk's decisions that breaks its pages fails offline) or is in WITHOUT_FIXTURE_YET; and a system
    whose page has come in leaves that set."""
    systems, pages = _listed_systems(), _fixture_systems()
    assert len(systems) >= 15 and len(pages) >= 5  # (both are read)
    missing = {s: names for s, names in systems.items() if s not in pages and s not in WITHOUT_FIXTURE_YET}
    assert not missing, f"no page in tests/fixtures/live for {missing}: import one (nightly_summary --import-fixtures)"
    assert not WITHOUT_FIXTURE_YET & pages, f"{sorted(WITHOUT_FIXTURE_YET & pages)} have a page now: take them off it"
    assert WITHOUT_FIXTURE_YET <= set(systems), WITHOUT_FIXTURE_YET - set(systems)  # (none of an employer gone)
    assert len(WITHOUT_FIXTURE_YET) <= WITHOUT_FIXTURE_ON_OCT_18


def _mentions(path: Path) -> set[str]:
    """The words a test file names: each underscore-separated part of its names, attributes, functions and imports
    (search_module._careerpages, sfclassic_search, RMK_ANSWER), and the words of its strings (and the
    underscored names in them, a kind like "google_careers"), lowercased."""
    import ast
    import re

    words: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        named = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                 else node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.alias)) else None)
        if named:
            words |= {w for w in named.lower().split("_") if w}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.lower()
            words |= set(re.findall(r"[a-z]+", text)) | set(re.findall(r"[a-z]+(?:_[a-z]+)+", text))  # "google_careers"
    return words


def test_every_search_kind_is_tested():
    """The review of Oct 18 (T9): each kind of employer search (search.SEARCHERS and BROWSER_SEARCHES) is named in
    tests/test_search.py (its reader called, or a list entry of its kind searched): a new kind comes with its test."""
    from job_apply.search import BROWSER_SEARCHES, SEARCHERS

    kinds = set(SEARCHERS) | BROWSER_SEARCHES
    assert len(kinds) >= 25
    assert kinds - _mentions(Path(__file__).parent / "test_search.py") == set()
    assert "nosuchkind" not in _mentions(Path(__file__).parent / "test_search.py")


def test_job_kinds_file_parses_with_unique_ids_and_text_titles():
    data = yaml.safe_load((config.PLUGIN_ROOT / "data" / "job_kinds.yaml").read_text(encoding="utf-8"))
    kinds = data["kinds"]
    ids = [k["id"] for k in kinds]
    assert len(ids) == 10 and len(set(ids)) == len(ids)
    assert len({k["label"] for k in kinds}) == len(kinds)
    for k in kinds:
        assert isinstance(k["label"], str) and k["label"].strip()
        assert k["titles"] and all(isinstance(t, str) and t.strip() for t in k["titles"])
        # (other ways of writing a title: text, each under one of the kind's own titles, none a title itself)
        for title, ways in (k.get("also") or {}).items():
            assert title in k["titles"] and ways and all(isinstance(w, str) and w.strip() for w in ways), (title, ways)
            assert not {w.casefold() for w in ways} & {t.casefold() for t in k["titles"]}, (title, ways)
    assert config.job_kinds() == [{"id": k["id"], "label": k["label"], "titles": k["titles"],
                                   "also": k.get("also") or {}} for k in kinds]

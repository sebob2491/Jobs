"""The common questions (data/question_bank.yaml): asked once on the Job Desk, each answer kept in answers.yaml with
the bank's pattern fills that question however an employer words it. Wordings from the nightly live check, Oct 11."""

import json
import re
from pathlib import Path

import pytest
import yaml

from job_apply import autofill, config

BANK = {q["id"]: q for q in config.question_bank()}


@pytest.mark.parametrize("bank_id, label", [
    ("heard_about", "How Did You Hear About Us?*"),
    ("heard_about", "How did you hear about this job posting? (please make only 1 selection)"),
    ("heard_about", "How did you happen to apply here? Please specify source."),
    ("heard_about", "Source Type . Required"),
    ("desired_pay", "What are your salary expectations for this role?"),
    ("desired_pay", "What is your desired annual salary?"),
    ("desired_pay", "This is an hourly position. What is your desired compensation for this position?"),
    ("desired_pay", "What is your expected fixed annual salary?"),
    ("desired_pay", "Desired Salary"),
    ("start_date", "What is your desired start date?"),
    ("start_date", "When would you be available if an offer was accepted?"),
    ("relocate", "Would you consider relocating, either now or in the future?"),
    ("background_check", "Would you be willing to submit to a background check if a job is offered?"),
    ("adult", "Are you age 18 or over?"),
    ("adult", "Are you 18 years of age or older?"),
    ("essential_functions",
     "Are you able to perform the essential functions of the job, with or without reasonable accommodations?"),
    # run 177's (Nov 2): EMD's, a casino's, Circle K's, and a degree program asked at Micron
    ("essential_functions", "Are you able to perform the job functions for the position(s) you are seeking with or "
                            "without reasonable accommodations?"),
    ("adult_21", "Are you 21 years of age or older?"),
    ("adult_21", "Are you at least 21?"),
    ("age_16", "Are you at least 16 years old or older?"),
    ("age_16", "Are you 16 years of age or older?"),
    # (and "and older": the third review)
    ("adult", "Are you 18 years of age and older?"),
    ("adult_21", "Are you 21 years of age and over?"),
    ("age_16", "Are you 16 years and older?"),
    ("terminated",
     "Have you ever been terminated or asked to resign by any former employer for the following reasons?"),
    ("shift", "What is your shift preference?"),
    ("schedule_type", "What is your desired schedule type?"),
    ("language", "Language of Application"),
    ("language", "Preferred Locale/Language"),
    ("community_college",
     "Have you ever attended a community college or taken classes/certifications at a community college?"),
    ("military_spouse", "Are you a current or former military spouse or domestic partner?"),
    ("proof_of_age", "If hired, can you furnish proof of age?"),
    # run 88's (Oct 14): the HR applications at BDO, Knight-Swift and Robert Half, and EMD, ASM and Matheson
    ("non_compete", "Are you currently subject to a non-compete or employment agreement with another employer?"),
    ("non_compete", "Do you have a Non-Solicitation or Non-Compete Agreement?"),
    ("non_compete", "Have you entered into any restrictive covenant, non-compete agreement, or nondisclosure agreement "
                    "with your current or any former employer that would restrict your employment?"),
    ("non_compete", "Have you ever entered in to a non-disclosure or non-compete agreement or any other agreement to "
                    "restrict your employment?"),
    ("non_compete", "Are you a party to any agreement(s) that would: (a) prohibit you from working for Example Corp; "
                    "(b) restrict your ability to solicit clients?"),
])
def test_each_common_question_covers_the_wordings_employers_asked(bank_id, label):
    hits = [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)]
    assert hits == [bank_id], (label, hits)


def test_the_non_compete_question_has_the_rules_own_words_for_an_agreement_that_limits_the_work():
    """autofill._LIMITS_THE_WORK reads norm()'s words, the entry's pattern the label as written: the same words else."""
    words = autofill._LIMITS_THE_WORK.pattern.replace("(?<!n t )", "(?<!n['\u2019]t )")
    assert words in BANK["non_compete"]["match"]


@pytest.mark.parametrize("label", [
    "Start Date",  # a past job's
    # (questions91: a confidentiality agreement with no word that it limits the work, which most people have signed,
    # and a competitor, which the profile doesn't name)
    "Do you have any agreement with your current employer or any other employer that you had in the past 2 years (such "
    "as any non-solicit, non-competition, or non-disclosure agreement)?",
    "Are you bound by a non-compete with any of our competitors?",
    "Have you received notice from any government agency in the last 18 months?",
    # the review of Oct 15: another question about a background check, not consent to one; a count of 18, not an age
    "Have you ever refused to consent to a background check?",
    "Have you ever declined to agree to a background check?",
    "Do you have 18 years of experience?",
    "Have you completed at least 18 credits?",
    "Over the past 18 months, have you worked for a competitor?",
    "Employment Type",  # a past job's
    "Current/Last drawn monthly basic salary",
    "Do you require relocation assistance?",
    "Were you referred by a current Carvana or ADESA employee?",
    "Have you ever been employed by APS?",
    "Do you have any relatives employed by this organization?",
    "SMS Consent - I consent to Swift Transportation contacting me via text message",
    "Use of your profile: please select Yes if you wish your profile to be kept in our global talent community",
    # the review's (0.3.118): another question that shares words with one of the bank's
    "Were you ever discharged from the military?",
    "Have you ever been dismissed from school?",
    "Are you able to work at least 16 hours?",
    "Which shift did you work?",
    # (run 177's, the new entries') a count that's no age, a degree program gone by, a job's own requirement
    "Do you have at least 21 credits of college coursework?",
    "Are you willing to work 16 hour shifts?",
    "Have you ever been enrolled in a degree program?",
    "Were you enrolled in college in the past year?",
    "Are you willing to perform the job functions listed in the description?",
    # (the review of 0.3.244) an age range, an age and something more, a weight, a vehicle's, someone else's; and being
    # enrolled now, never a common question (a degree's level or major, "or graduated": the person's each time)
    "Are you at least 18 but not yet 21?",
    "Are you between 16 and 21 years of age?",
    "Are you aged 16 to 17?",
    "Are you aged 16-17?",
    "Do you hold a CDL and are at least 21 years of age?",
    "Are you able to lift at least 16 lbs?",
    "Is your vehicle at least 16 years old?",
    "Are all drivers in your household at least 21 years old?",
    "Are you NOT 21 years of age or older?",
    "Are you currently enrolled in an accredited degree program (Bachelor's, Master's or PhD)?",
    "Are you currently enrolled in a Master's degree program in Engineering?",
    "Are you currently enrolled in a degree program or have you graduated in the last 12 months?",
    "Is your dependent currently enrolled in college?",
    "Referral source name",
    "How did you hear about us? (If employee referral, please provide their name)",
    "Willing to relocate with relocation assistance?",
    # another employer's own (a competitor of this one), or whether they'd sign one: not whether they're bound by one
    "Do you currently work for a competitor of Example Corp and/or are you subject to any post-employment "
    "restrictions, such as a noncompete?",
    "Are you willing to sign a non-compete agreement?",
    "If hired, will you agree to sign a non-disclosure and non-solicitation agreement?",
    "Do you agree to the terms of our confidentiality agreement?",
    # a consent to an agreement of the employer's (the review's): the person's each time, never their non-compete answer
    "Do you agree to the arbitration agreement, which prohibits class action lawsuits?",
    "I have read and agree to the confidentiality agreement that restricts use of company data.",
    "Do you acknowledge the employment agreement restricts outside employment?",
    "I acknowledge that I may be asked to sign a non-compete agreement.",
])
def test_no_common_question_takes_one_that_isnt_the_persons_alone(label):
    """A past job's dates and type, the employer's own (worked there, relatives, a referral), a consent: never the
    bank's (each employer's or job's own, or the person's every time)."""
    assert not [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)], label


def test_an_answer_given_once_fills_every_wording_and_can_be_changed_or_taken_out(job_apply_home):
    config.save_answer("Are you willing to relocate?", "No")  # one given on a job's card stays as it was
    config.save_bank_answer("heard_about", "Company website")
    config.save_bank_answer("desired_pay", " $28 per hour ")
    bank = {q["id"]: q for q in config.question_bank()}
    assert (bank["heard_about"]["answer"], bank["desired_pay"]["answer"], bank["shift"]["answer"]) == \
        ("Company website", "$28 per hour", None)
    config.save_bank_answer("shift", "Days")
    prof = config.Profile.load()
    for label, company in (("What is your shift preference?*", "KLA"), ("Preferred Shift", "Linde")):
        got = autofill.resolve_field({"kind": "select", "label": label, "options": ["Select One", "Days", "Nights"]},
                                     prof, {"company": company})
        assert got is not None and got.value == "Days", (label, got)
    # the tests' profile says how it heard of jobs: that comes first, and the card doesn't ask it
    heard = autofill.resolve_field({"kind": "text", "label": "How did you hear about us?"}, prof, {"company": "KLA"})
    assert heard is not None and heard.rule == "how_heard", heard
    pay = autofill.resolve_field({"kind": "text", "label": "What is your desired annual salary?"}, prof,
                                 {"company": "X"})
    assert pay is not None and pay.value == "$28 per hour", pay
    with pytest.raises(ValueError):
        config.save_bank_answer("relocate", "Maybe")  # (a choice question's answer is one of its choices)
    with pytest.raises(ValueError):
        config.save_bank_answer("no_such_question", "Yes")
    config.save_bank_answer("heard_about", "")
    kept = yaml.safe_load(config.answers_path().read_text(encoding="utf-8"))["answers"]
    assert [a.get("bank") for a in kept] == ["shift", "desired_pay", None], kept
    assert kept[2]["question"] == "Are you willing to relocate?"


def test_a_common_answer_comes_last_and_never_in_a_past_jobs_block(job_apply_home):
    """The review of 0.3.118: the profile's own rules (desired salary) and an answer the person gave for that exact
    question come before a common one; a block about one past job or school never takes one."""
    import yaml as _yaml
    path = job_apply_home / "profile.yaml"
    profile = _yaml.safe_load(path.read_text(encoding="utf-8"))
    profile.setdefault("preferences", {})["desired_salary"] = "65000"
    path.write_text(_yaml.safe_dump(profile), encoding="utf-8")
    config.save_bank_answer("desired_pay", "$28 per hour")
    config.save_bank_answer("shift", "Days")
    prof = config.Profile.load()
    pay = autofill.resolve_field({"kind": "text", "label": "Desired Salary"}, prof, {"company": "X"})
    assert pay is not None and pay.rule != "answers" and "28" not in str(pay.value), pay
    config.save_answer("What is your shift preference?", "Nights", "X")
    prof = config.Profile.load()
    own = autofill.resolve_field({"kind": "text", "label": "What is your shift preference?"}, prof, {"company": "X"})
    assert own is not None and own.value == "Nights", own
    common = autofill.resolve_field({"kind": "text", "label": "Preferred shift"}, prof, {"company": "X"})
    assert common is not None and common.value == "Days", common
    past = autofill.resolve_field({"kind": "text", "label": "Preferred shift", "section": "Work Experience 2"},
                                  prof, {"company": "X"})
    assert past is None or past.value != "Days", past


def test_an_account_forms_security_questions_are_never_listed_for_the_bank():
    """scripts/question_bank.py lists the questions a nightly asked that no common question covers. An account form's
    security questions (BrassRing's, on the desk's card) are that account's alone, never a common question."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "question_bank.py"
    spec = importlib.util.spec_from_file_location("question_bank", path)
    qb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qb)
    rounds = [{"need": "sign_in", "questions": [
        {"label": "* Question 1", "kind": "listbox", "options": ["In what city were you born?"], "account": True},
        {"label": "Question 1 Answer", "kind": "text", "account": True}]},
        {"need": "questions", "questions": [{"label": "Do you have a forklift license?", "kind": "select"}]}]
    found = qb.uncovered([{"company": "Example Corp", "rounds": rounds}], [])
    assert [label for label, _, _ in found] == ["Do you have a forklift license"], found


def test_a_start_given_before_reaches_the_labels_added_since(job_apply_home):
    """answers.yaml keeps the pattern of the day it was answered; the bank's own of today is the one read."""
    config.answers_path().write_text(json.dumps({"answers": [
        {"match": "(?:desired|earliest|preferred) start", "answer": "Immediately", "bank": "start_date"}]}),
        encoding="utf-8")
    ans = _resolve("Date available for work", config.Profile.load(), "text")
    assert ans is not None and ans.value == "Immediately"


def test_an_answer_saved_with_an_older_bank_pattern_takes_the_banks_current_one(job_apply_home):
    """An answer saved on the desk keeps the bank's pattern of that day in answers.yaml, so a pattern corrected since
    (background_check's, 0.3.175: "have you ever refused to consent to a background check?" matched it) never
    reached anyone who had answered before (the review's). The bank's pattern of today is used; the file is the
    person's and stays as it is."""
    old = ("(?:willing|agree|consent)\\b.{0,20}\\b(?:submit to|undergo|complete|to)?\\s*(?:a )?"
           "background (?:check|screening|investigation)")
    (job_apply_home / "answers.yaml").write_text(
        yaml.safe_dump({"answers": [{"match": old, "answer": "Yes", "bank": "background_check"}]}), encoding="utf-8")
    prof = config.Profile.load()

    def answer(label):
        a = autofill.resolve_field({"id": "q", "label": label, "kind": "radio_group", "options": ["Yes", "No"],
                                    "value": ""},
                                   prof, {})
        return a and a.value

    assert answer("Are you willing to submit to a background check?") == "Yes"
    assert answer("Have you ever refused to consent to a background check?") is None
    kept = yaml.safe_load((job_apply_home / "answers.yaml").read_text(encoding="utf-8"))
    assert kept["answers"][0]["match"] == old  # (the file is the person's: as they saved it)


# Package 1a: the common questions an hourly job's form asks (weekends, holidays, standing, lifting, uniform)

HOURLY_IDS = ("weekends", "holidays", "stand_long", "lift_50", "uniform", "open_availability",
              "service_experience", "warehouse_experience")
# (the common questions that came with the hourly answers or after them and are `plain` as they are: a drug test is
# one now, the owner's call of Dec 13, and the fixture's drug-test wordings with a note, a kind of test, a time or who
# pays are still left to the person: the review of 0.4.55, whose first cut answered them)
_NOT_BEFORE = set(HOURLY_IDS) | {"drug_test"}
YES_NO = ["Yes", "No"]


def _hourly_profile(said: str, hourly: bool = True, **prefs) -> config.Profile:
    """A profile with every common question with a Yes or No answered `said`, as the desk keeps them (answers.yaml's
    entry with the bank's pattern), the common pay question answered with a yearly figure, and the hourly keys set.
    Without `hourly`: neither the hourly keys nor the plain entries' answers (what the desk answered before them)."""
    answers = [{"match": q["match"], "answer": said, "bank": q["id"]} for q in BANK.values()
               if q.get("kind") == "choice" and said in (q.get("choices") or []) and (hourly or not q.get("plain"))]
    answers.append({"match": BANK["desired_pay"]["match"], "answer": "$85,000 per year", "bank": "desired_pay"})
    keys = {"desired_hourly": "$18", "hours_per_week": "30", "transportation": True} if hourly else {}
    return config.Profile({"preferences": {"desired_salary": "$85,000", **keys, **prefs}, "answers": answers})


def _new_answer(ans) -> bool:
    """Was it answered by one of the hourly answers (their rules, or a common question added with them)?"""
    old = {f"answers[{q['match']}]" for q in BANK.values() if q["id"] not in _NOT_BEFORE}
    return ans is not None and (ans.rule in {"hourly_pay", "hours_per_week", "transportation"}
                                or ans.rule.startswith("answers[") and ans.rule not in old)


def _resolve(label, prof, kind="radio_group", **kw):
    field = {"id": "q", "label": label, "kind": kind, "value": "", **kw}
    if kind in ("radio_group", "select"):
        field.setdefault("options", YES_NO)
    return autofill.resolve_field(field, prof, {"company": "Acme"})


@pytest.mark.parametrize("bank_id, label", [
    ("weekends", "Are you available to work weekends?"), ("weekends", "Are you able to work weekends?"),
    ("weekends", "Are you willing to work on weekends?"), ("weekends", "Would you be willing to work weekends?"),
    ("weekends", "Are you available to work Saturdays and Sundays?"), ("weekends", "Can you work weekends?*"),
    ("holidays", "Are you able to work holidays?"), ("holidays", "Are you available to work on holidays?"),
    ("holidays", "Would you be available to work holidays?"),
    ("stand_long", "Are you able to stand for long periods of time?"),
    ("stand_long", "Are you able to stand for an entire shift?"), ("stand_long", "Can you stand for extended periods?"),
    ("stand_long", "Are you able to stand and walk for the duration of your shift?"),
    ("stand_long", "Are you physically able to be on your feet for a full shift?"),
    ("lift_50", "Are you able to lift up to 50 pounds?"), ("lift_50", "Can you lift 50 lbs?"),
    ("lift_50", "Are you able to lift 25 lbs?"), ("lift_50", "Are you able to lift and carry up to 40 pounds?"),
    ("lift_50", "Are you physically able to lift fifty (50) pounds?"), ("lift_50", "Can you lift 50 lbs.?"),
    ("uniform", "Are you willing to wear a uniform?"), ("uniform", "Are you willing to follow the dress code?"),
    ("uniform", "Are you willing to wear a uniform and follow the company dress code?"),
    ("uniform", "Will you comply with our uniform policy?"),
    ("uniform", "Are you willing to comply with the dress code policy?"),
    ("open_availability", "Do you have open availability Monday through Sunday?"),
    ("open_availability", "Do you have open availability Monday through Sunday"),
    ("open_availability", "Do you have full availability?"), ("open_availability", "Do you have open availability?*"),
    ("open_availability", "Do you have open and flexible availability 7 days a week?"),
    ("open_availability", "Can you offer open availability Monday - Sunday?"),
    ("service_experience", "Do you have previous experience in customer service, food service, or retail?"),
    ("service_experience", "Do you have previous experience in customer service, food service, or retail"),
    ("service_experience", "Do you have any prior experience in customer service, food service and/or retail?*"),
    ("service_experience", "Have you had experience with customer service, food service or retail?"),
    ("warehouse_experience", "Do you have any warehouse associate experience?"),
    ("warehouse_experience", "Do you have any warehouse associate experience"),
    ("warehouse_experience", "Do you have warehouse experience?"),
    ("warehouse_experience", "Do you have previous warehouse work experience?*"),
    ("warehouse_experience", "Do you have any experience working in a warehouse?"),
])
def test_each_hourly_common_question_covers_its_wordings(bank_id, label):
    hits = [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)]
    assert hits == [bank_id], (label, hits)  # (and no wording is claimed by two entries)
    for said in YES_NO:
        ans = _resolve(label, _hourly_profile(said))
        assert ans is not None and (ans.value, ans.rule) == (said, f"answers[{BANK[bank_id]['match']}]"), (label, ans)


@pytest.mark.parametrize("label", [
    # weekends and holidays: worked before, or with other times in the same question, or a count, or a condition
    "Have you worked weekends before?", "Are you available to work nights and weekends?",
    "Are you available to work weekends and holidays?", "Are you willing to work weekends, evenings or overnight?",
    "Are you able to work 2 weekends a month?", "Do you have experience working weekends?",
    "Are you available to work weekends, including shifts that start before 6:00 AM?",
    "Are you able to work holidays and weekends?", "Are you willing to work nights, weekends and holidays?",
    "Do you observe any religious holidays that would prevent you from working?",
    "Have you ever worked holidays?", "Are you able to work 3 holidays a year?",
    "Can you work weekends if needed?", "Are you willing to work major holidays?",
    # standing: lifting or other physical work in the same question, essential functions, accommodation, hours
    "Are you able to stand for long periods and lift 50 pounds?", "Are you able to stand, bend and climb ladders?",
    "Are you able to perform the essential functions, including standing for long periods?",
    "Have you ever worked a job where you stood for 8 hours?",
    "Are you able to stand for long periods with or without reasonable accommodation?",
    "Can you stand for 8 hours?", "Are you able to stand for 8 hours?",
    # lifting a heavier weight, a range up to one, other words
    "Are you able to lift 75 pounds?", "Can you lift 100 lbs?", "Are you able to lift up to 75 lbs?",
    "Are you able to lift 50 to 75 pounds?", "Can you lift 25 lbs frequently and up to 75 lbs occasionally?",
    "Are you able to lift over 50 pounds?", "Are you able to lift more than 40 pounds?",
    "Are you able to lift 1,000 pounds?", "Are you able to lift 150 lbs?", "Can you lift 51 pounds?",
    "Are you able to lift 50+ pounds?", "Do you have any restrictions that prevent you from lifting 50 pounds?",
    "Are you able to lift 50 pounds with the assistance of a co-worker?",
    "Are you able to lift 20 lbs with or without reasonable accommodation?",
    "Can you lift 50 lbs constantly?", "Are you able to lift 25 pounds and stand for 8 hours?",
    "Have you ever lifted 50 pounds at work?", "Are you able to lift 20 kg?",
    "Can you lift 10 lbs. without assistance?", "Are you able to lift 35-50 lbs?", "Will you lift 50 pounds?",
    "Can you lift five (50) pounds?", "Can you lift twenty (50) lbs?", "Can you lift fifty ( 5 ) pounds?",
    # a uniform: bought, sized, grooming, another question, "if hired"
    "Are you willing to pay for your uniform?", "What is your uniform size?",
    "Have you ever worn a uniform at work?",
    "Are you willing to follow the dress code, including hair and beard rules?",
    "Do you mind wearing a uniform?", "Are you willing to wear safety shoes?",
    "If hired, are you able to comply with our uniform policy?",
    # open availability: hours, shifts, some days, a condition, a second question, what it is
    "Do you have open availability for 40 hours a week?", "Do you have open availability for morning shifts?",
    "Do you have open availability Monday through Sunday? If not, which days are you available?",
    "Do you have availability on weekends?", "Do you have open availability Monday through Friday?",
    "What is your availability?", "Do you have open availability during the holiday season?",
    "Do you have any limits on your availability?", "If hired, do you have open availability?",
    "Do you have flexible availability?", "Can you give flexible availability?",
    # experience: one or two of the three, a count, a place, a kind of equipment, a second question, "if so"
    "Do you have previous experience in customer service?", "Do you have experience in retail?",
    "Do you have previous experience in customer service or retail?",
    "Do you have previous experience in food service or retail?",
    "How many years of experience do you have in customer service, food service, or retail?",
    "Do you have 2 years of experience in customer service, food service, or retail?",
    "Do you have previous experience in customer service, food service, or retail? If so, where?",
    "Do you have previous experience in customer service, food service, retail, or hospitality?",
    "Do you have experience in customer service, food service and retail?",
    "Do you have experience in customer service, food service, and retail?",
    "Do you have warehouse experience with a forklift?", "Do you have forklift experience?",
    "Do you have 1 year of warehouse experience?", "How many years of warehouse experience do you have?",
    "Do you have warehouse experience? If yes, please describe.", "Do you have warehouse or retail experience?",
    "Do you have experience working in a warehouse with an RF scanner?", "Do you have warehouse management experience?",
    "Do you have experience as a warehouse supervisor?", "Have you worked in a warehouse before?",
])
def test_the_hourly_common_questions_never_take_what_isnt_theirs(label):
    taken = [q["id"] for q in BANK.values() if q["id"] in HOURLY_IDS and re.search(q["match"], label, re.I)]
    assert not taken, (label, taken)
    for said in YES_NO:
        assert not _new_answer(_resolve(label, _hourly_profile(said))), label


def _asked_cases():
    data = yaml.safe_load((Path(__file__).parent / "fixtures" / "hourly_asked.yaml").read_text(encoding="utf-8"))
    return [(label, "") for label in data["labels"]] + [(c["label"], c["section"]) for c in data["in_sections"]]


@pytest.mark.parametrize("label, section", _asked_cases())
def test_what_the_hourly_answers_leave_to_the_person(label, section):
    """Each wording a first version of the hourly answers took (a condition, a time, a place, a weight, a note read out
    of the label, someone else, another job's or a school's block, a drug test) is answered exactly as a profile
    without the hourly keys and the plain common questions' answers has it, whatever those say (all Yes, or all No);
    and a question about pay gets no figure at all (never the yearly one)."""
    where = {"section": section} if section else {}
    pay = re.search(r"(?i)\b(?:hourly|per hour|rate|wage|pay)\b", label)
    for said in YES_NO:
        prof, before = _hourly_profile(said), _hourly_profile(said, hourly=False)
        for kind, extra in (("radio_group", {}), ("select", {"options": ["Select", "Yes", "No"]}), ("text", {}),
                            ("text", {"input_type": "number"})):
            ans = _resolve(label, prof, kind, **extra, **where)
            was = _resolve(label, before, kind, **extra, **where)
            assert (ans and (ans.value, ans.rule)) == (was and (was.value, was.rule)), (label, section, kind, extra)
            assert not _new_answer(ans), (label, section, kind, extra, ans)
            if pay:
                assert ans is None or not re.search(r"\d", str(ans.value)), (label, section, kind, extra, ans)


def test_the_hourly_wordings_tested_include_the_notes_and_the_drug_tests():
    labels = {label for label, _ in _asked_cases()}
    assert {"Can you lift 50 lbs? (Note: up to 75 lbs occasionally)",
            "Do you have reliable transportation? (Note: you must have a vehicle)",
            "Are you willing to take a drug test? (Note: we test for marijuana)",
            "Are you willing to undergo random drug testing throughout employment?",
            "Do you have your own reliable transportation?",
            "Minimum hourly rate you would accept"} <= labels


def test_a_plain_common_answer_is_never_given_to_a_label_a_note_was_read_out_of():
    """The desk reads a "(Note: ...)" out of a label before matching it; what the note says may change a plain
    question ("up to 75 lbs occasionally"), so a `plain` common question's answer isn't given there: asked."""
    for said in YES_NO:
        prof = _hourly_profile(said)
        assert _resolve("Can you lift 50 lbs?", prof).value == said
        assert _resolve("Can you lift 50 lbs? (Note: up to 75 lbs occasionally)", prof) is None
        assert _resolve("Are you able to stand for long periods? (Note: up to 12 hours in a freezer)", prof) is None
        assert _resolve("Are you available to work weekends? (Please note: every weekend)", prof) is None
        assert _resolve("Are you able to work holidays? (Note: all of them)", prof) is None
        assert _resolve("Are you willing to wear a uniform? (Note: at your own expense)", prof) is None


@pytest.mark.parametrize("bank_id, answer, plain, noted, kind", [
    ("heard_about", "Indeed", "How did you hear about us?",
     "How did you hear about us? (Please note: we ask every applicant)", "text"),
    ("start_date", "Two weeks after an offer", "When can you start?", "When can you start? (Note: required)", "text"),
    ("relocate", "Yes", "Are you willing to relocate?", "Are you willing to relocate? We are unable to sponsor visas.",
     "radio_group"),
    ("background_check", "Yes", "Are you willing to submit to a background check?",
     "Are you willing to submit to a background check? (Note: required for all hires)", "radio_group"),
    ("adult", "Yes", "Are you 18 years of age or older?",
     "Are you 18 years of age or older? (Note: proof of age is required)", "radio_group"),
    ("adult_21", "Yes", "Are you 21 years of age or older?",
     "Are you 21 years of age or older? (Note: we serve alcohol)", "radio_group"),
    ("shift", "Any shift", "What is your shift preference?", "What is your shift preference? (Note: rotating)", "text"),
])
def test_an_older_common_answer_is_given_with_a_note_as_before(bank_id, answer, plain, noted, kind):
    """The older common questions keep answering a label a note was read out of, as before the plain ones: the owner's
    "as automatic as possible". Only the `plain` entries are asked there."""
    assert not BANK[bank_id].get("plain")
    prof = config.Profile({"answers": [{"match": BANK[bank_id]["match"], "answer": answer, "bank": bank_id}]})
    want = (answer, f"answers[{BANK[bank_id]['match']}]")
    for label in (plain, noted):
        got = _resolve(label, prof, kind)
        assert got is not None and (got.value, got.rule) == want, (label, got)


# A plain Yes or No and a list of choices that say more (the second review's tables): only the choice that is the
# answer itself is taken, else the question is asked
_STRONGER = [
    ["Yes, every weekend", "Some weekends", "No"], ["Yes - every weekend", "Yes - some weekends", "No"],
    ["Yes, any time", "Only Saturdays", "Only Sundays", "No"], ["Select", "Yes, both days", "Yes, one day", "No"],
    ["Yes, all holidays", "Some holidays", "No"], ["Yes, including Christmas", "Yes, except religious holidays", "No"],
    ["Yes", "Yes – with accommodation", "No"], ["Yes, without accommodation", "Yes, with accommodation", "No"],
    ["Yes, up to 12 hours", "Yes, up to 4 hours", "No"], ["Yes, without assistance", "Yes, with assistance", "No"],
    ["Yes, frequently", "Yes, occasionally", "No"], ["Yes (more than 50 lbs)", "Yes (up to 50 lbs)", "No"],
    ["Yes, 75 lbs or more", "Yes, 50 lbs", "No, less than 50 lbs"], ["Yes, and I will purchase it", "Yes", "No"],
    ["Yes, at my own expense", "Yes, if provided", "No"], ["Yes, I own a car", "Yes, public transit", "No"],
    ["Yes - personal vehicle", "Yes - other", "No"], ["Yes, my own vehicle", "Yes, I get a ride", "No"],
    ["Car", "Bus", "None"], ["Yes, my own vehicle", "No"], ["Yes, I have a car", "No"], ["Yes, every weekend", "No"],
    ["Yes, all holidays", "No"], ["Yes, 12+ hours", "No"], ["Yes, 100 lbs", "No"], ["Yes, at my own expense", "No"],
    ["Yes, including Saturdays and Sundays all year", "No, but some weekends"],
    ["I am available every weekend", "I am available some weekends", "I am not available weekends"],
    ["Available", "Not available"], ["Yes, with or without accommodation", "No"], ["Yes, with accommodation", "No"],
    ["Yes, without accommodation", "No"], ["No, I cannot", "Yes, with restrictions", "Yes, without restrictions"],
    ["Yes - 25%", "No"], ["Yes 50", "No"], ["Yes 100", "No 0"], ["Y", "N"],
]
_PLAIN_QUESTIONS = ["Are you available to work weekends?", "Are you able to work holidays?",
                    "Are you able to stand for long periods of time?", "Can you lift 50 lbs?",
                    "Are you willing to wear a uniform?", "Do you have reliable transportation?"]


@pytest.mark.parametrize("options", _STRONGER)
@pytest.mark.parametrize("label", _PLAIN_QUESTIONS)
def test_a_plain_yes_or_no_never_picks_a_choice_that_says_more(label, options):
    for said in YES_NO:
        prof = _hourly_profile(said, transportation=said == "Yes")
        exact = [o for o in options if o.strip().lower() == said.lower()]
        for kind, opts in (("radio_group", options), ("select", ["Select one", *options]),
                           ("listbox", options), ("combobox", options)):
            ans = _resolve(label, prof, kind, options=opts)
            assert (ans and ans.value) == (exact[0] if exact else None), (label, kind, opts, said, ans)


@pytest.mark.parametrize("label", _PLAIN_QUESTIONS)
def test_a_plain_yes_or_no_is_given_in_a_plain_list_and_asked_where_the_choices_are_unknown(label):
    for said in YES_NO:
        prof = _hourly_profile(said, transportation=said == "Yes")
        for kind in ("radio_group", "select", "listbox", "combobox"):
            for options in (["Yes", "No"], ["Select", "Yes", "No"], ["No", "Yes"], ["YES", "NO"], ["Yes.", "No."]):
                ans = _resolve(label, prof, kind, options=options)
                assert ans is not None and ans.value.strip(".").lower() == said.lower(), (label, kind, options, ans)
            # (a list read closed, its choices unknown: asked, never a "Yes" left to the browser to match loosely)
            assert _resolve(label, prof, kind, options=[]) is None, (label, kind)
            field = {"id": "q", "label": label, "kind": kind, "value": ""}
            assert autofill.resolve_field(field, prof, {"company": "Acme"}) is None, (label, kind)
        if label != "Do you have reliable transportation?":  # (the rule: a list of choices only)
            assert _resolve(label, prof, "text").value == said  # (a box to type in: the answer as it is)


def test_an_older_common_answer_in_a_list_is_given_as_before():
    """Only the `plain` entries take the exact path: an older one's Yes is given as it was (the browser matches it to
    the list), whatever the list says."""
    prof = config.Profile({"answers": [{"match": BANK["adult"]["match"], "answer": "Yes", "bank": "adult"}]})
    for kind in ("radio_group", "select", "listbox", "combobox"):
        for options in (["Yes, I am 18 or older", "No"], [], ["Yes", "No"]):
            ans = _resolve("Are you 18 years of age or older?", prof, kind, options=options)
            assert ans is not None and (ans.value, ans.rule) == ("Yes", f"answers[{BANK['adult']['match']}]"), (
                kind, options, ans)


def test_a_common_questions_essential_functions_answer_stays_its_own():
    for said in YES_NO:
        ans = _resolve("Can you perform the essential functions of the job, including lifting 50 lbs?",
                       _hourly_profile(said))
        assert ans is not None and (ans.value, ans.rule) == (said, f"answers[{BANK['essential_functions']['match']}]")


def test_each_hourly_common_question_is_anchored_at_both_ends():
    """Only the plain question and its few wordings: nothing before or after it (a later edit can't widen one)."""
    for bank_id in HOURLY_IDS:
        match = BANK[bank_id]["match"]
        assert match.startswith("^\\s*") and match.endswith("\\s*\\??\\s*\\*?\\s*$"), bank_id
        assert "(?!" not in match and "[^" not in match, bank_id
        assert not re.search(r"(?<!\\)\.[*+?{]|\\S[*+]", match), bank_id  # (no ".*", ".+", ".{0,40}", "\S+")
        example = BANK[bank_id]["example"]
        assert re.search(match, example, re.I), bank_id
        for more in (f"{example[:-1]} occasionally?", f"{example} If no, please explain.", f"Note: {example}",
                     f"If hired, {example[0].lower()}{example[1:]}", f"Do you know: {example}"):
            assert not re.search(match, more, re.I), (bank_id, more)


def test_the_hourly_common_questions_ask_a_yes_or_no_and_lift_50_says_it_is_asked_again_for_more():
    for bank_id in HOURLY_IDS:
        assert BANK[bank_id]["kind"] == "choice" and BANK[bank_id]["choices"] == ["Yes", "No"], bank_id
        assert BANK[bank_id]["plain"] is True, bank_id
        assert re.search(BANK[bank_id]["match"], BANK[bank_id]["example"], re.I), bank_id
    assert {q["id"] for q in BANK.values() if q.get("plain")} == {
        *HOURLY_IDS, "drug_test", "military_service", "government_employee", "board_of_directors", "medicare_exclusion",
        "travel", "prominent_government_position", "work_permit", "background_and_drug", "other_name",
        "restaurant_experience", "second_job", "notice_period", "climb_ladder", "confined_spaces",
        "work_with_chemicals", "wear_ppe", "cleanroom_attire", "ppe_and_cleanroom", "felony"}
    assert all("plain" not in q for q in autofill.common_questions(config.Profile({})))  # (the desk's own)
    assert BANK["lift_50"]["ask"] == "Can you lift up to 50 pounds? (Asked again for heavier weights.)"


def test_a_profile_that_answers_one_of_them_still_does_and_the_bank_comes_last(job_apply_home):
    """The profile's own rule (a flexible schedule says weekends) and the person's own answers (profile.yaml's
    `answers:` for lifting or a drug test) come before a common question's answer: none is changed by the bank."""
    import yaml as _yaml
    path = job_apply_home / "profile.yaml"
    profile = _yaml.safe_load(path.read_text(encoding="utf-8"))
    profile.setdefault("preferences", {})["flexible_schedule"] = True
    profile["answers"] = [{"match": "lift .*\\b(25|35|50) ?(lb|pound)", "answer": "No"},
                          {"match": "drug (test|screen)", "answer": "Yes"}]
    path.write_text(_yaml.safe_dump(profile), encoding="utf-8")
    for bank_id in HOURLY_IDS:
        config.save_bank_answer(bank_id, "No")
    prof = config.Profile.load()

    def answer(label):
        got = autofill.resolve_field({"id": "q", "label": label, "kind": "radio_group", "options": ["Yes", "No"],
                                      "value": ""}, prof, {"company": "X"})
        return got and (got.value, got.rule.split("[")[0])

    assert answer("Are you able to work weekends?") == ("Yes", "shift")  # (the profile's flexible schedule)
    assert answer("Are you able to lift up to 50 pounds?") == ("No", "answers")  # (the person's own pattern)
    assert answer("Are you willing to take a drug test?") == ("Yes", "answers")
    assert answer("Are you able to lift 75 pounds?") is None  # (a heavier weight: asked)
    assert answer("Are you able to work holidays?") == ("No", "answers")  # (the bank's: nothing else answers)
    assert answer("Are you able to stand for long periods of time?") == ("No", "answers")
    assert answer("Are you able to stand for 8 hours?") is None  # (a count of hours: not what was answered)
    assert answer("Are you willing to wear a uniform?") == ("No", "answers")


@pytest.mark.parametrize("label", [
    "Are you at least 18 years of age and able to lift 50 lbs?", "Are you 18 or older and can you lift 50 pounds?",
    "Are you willing to take a drug test and do you have a valid driver's license?",
    "Are you available to work weekends and do you have reliable transportation?",
    "Are you able to work holidays, or are you able to work nights?",
    "Are you able to stand for 8 hours and can you lift 25 pounds?",
    "Are you willing to wear a uniform and are you at least 18?",
])
def test_a_second_question_in_the_same_label_is_never_a_common_one(label):
    taken = [q["id"] for q in BANK.values() if q["id"] in HOURLY_IDS and re.search(q["match"], label, re.I)]
    assert not taken, (label, taken)


def _availability_cases():
    data = yaml.safe_load((Path(__file__).parent / "fixtures" / "availability_asked.yaml").read_text(encoding="utf-8"))
    return data["cases"]


def test_a_profile_without_an_availability_grid_is_answered_as_before():
    """Each schedule and availability wording of the fixture (what the desk gave before the `availability` rule) is
    answered exactly so by a profile with no `preferences.availability`, whatever the common questions say."""
    cases = _availability_cases()
    assert len(cases) >= 150
    for case in cases:
        for said in YES_NO:
            prof = _hourly_profile(said)
            for kind, extra in (("radio_group", {}), ("select", {"options": ["Select", "Yes", "No"]}), ("text", {})):
                ans = _resolve(case["label"], prof, kind, **extra)
                got = f"{ans.value} ({ans.rule.split('[')[0]})" if ans else None
                assert got == case[f"{said.lower()}_{kind}"], (case["label"], said, kind, got)
                assert ans is None or ans.rule != "availability", (case["label"], ans)


# Dec 13 (the owner's call: a question that isn't one employer's or one job's own, whose answer is the person's own
# everywhere, becomes a common question): a drug test, travel, military service, a government job, a board seat,
# Medicare, the best time to call, and more ways of asking the start date, the kind of work and the shift (run 0455's)

NEW_IDS = ("drug_test", "travel", "military_service", "government_employee", "board_of_directors",
           "medicare_exclusion", "best_contact_time", "prominent_government_position", "work_permit")
_MORNING = ["Morning (8:00 am to 12:00 pm)", "Afternoon (12:00 pm to 04:00 pm)", "Evening (04:00 pm to 06:00 pm)",
            "Anytime"]


def _kept(bank_id, answer) -> config.Profile:
    """A profile holding only the person's answer to one common question, as the desk keeps it."""
    return config.Profile({"answers": [{"match": BANK[bank_id]["match"], "answer": answer, "bank": bank_id}]})


def _all_answered(said: str = "Yes") -> config.Profile:
    """Every common question with a Yes or No answered `said`, the others with their first choice."""
    answers = [{"match": q["match"], "bank": q["id"],
                "answer": said if said in (q.get("choices") or []) else (q.get("choices") or ["x"])[0]}
               for q in BANK.values() if q.get("kind") == "choice"]
    return config.Profile({"answers": answers})


def _rule(bank_id) -> str:
    return f"answers[{BANK[bank_id]['match']}]"


@pytest.mark.parametrize("bank_id, label", [
    ("drug_test", "Are you willing to take a drug test?"),
    ("drug_test", "Are you willing to submit to a pre-employment drug screen?"),
    ("drug_test", "Do you consent to a drug test?"),
    ("drug_test", "Will you submit to a drug test?"),
    ("drug_test", "Would you be willing to take a drug screen?"),
    ("drug_test", "Do you agree to drug testing?"),
    ("drug_test", "If hired, are you willing to undergo a drug screening?*"),
    ("travel", "Are you willing to travel?"), ("travel", "Are you willing to Travel"),
    ("travel", "Are you able to travel for work?"), ("travel", "Are you willing to travel for this position?"),
    ("travel", "Will you travel as needed?"),
    ("military_service", "Have you ever served in the U.S. military?"),
    ("military_service", "Have you ever served in the United States Armed Forces?"),
    ("military_service", "Have you ever served in the U.S. Armed Services?*"),
    ("military_service", "Please indicate if you currently or have ever served in the United States Armed Services"),
    ("government_employee",
     "In the last 5 years, have you been an employee of a U.S. federal, state, or local government?"),
    ("government_employee", "In the past five years, have you worked for a federal, state or local government?"),
    ("government_employee",
     "Within the last five years, have you been employed by a United States federal, state, and local government?"),
    ("board_of_directors", "Are you currently serving on the board of directors of any for-profit company?"),
    ("board_of_directors", "Do you currently serve on the board of directors of any for-profit company?"),
    ("board_of_directors", "Are you serving on the board of directors of a for profit corporation?"),
    ("medicare_exclusion", "Have you received notice from any government agency that you are or were unable to "
                           "participate in Medicare, Medicaid, or any other government program?"),
    ("medicare_exclusion", "Have you received notice from any government agency that you are or were excluded from "
                           "Medicare, Medicaid, or any other government program?"),
    ("medicare_exclusion", "Have you ever received a notice from a government agency that you are unable to "
                           "participate in Medicare or Medicaid?"),
    ("prominent_government_position",
     "Do you currently hold or have you held a prominent government position in the last 5 years"),
    ("prominent_government_position", "Have you held a prominent public position in the past five years?"),
    ("work_permit", "If under age 18, can you furnish a work permit"),
    ("work_permit", "If you are under 18, can you provide a work permit?*"),
    ("best_contact_time", "What is the best time to contact you?"), ("best_contact_time", "Best time to reach you"),
    ("best_contact_time", "What is the best time to call you?"),
    ("best_contact_time", "What's the best time to contact you?*"),
    ("best_contact_time", "Best Time to Contact"),
    # the older entries, asked more ways
    ("start_date", "If hired, what is the date you would be able to begin working"),
    ("start_date", "Date available to begin work"), ("start_date", "What date are you available to begin?"),
    ("start_date", "Date you are available to start work"),
    ("schedule_type", "What type of employment are you looking for"),
    ("schedule_type", "What type of employment are you seeking?"),
    ("schedule_type", "What type of employment are you interested in?*"),
    ("shift", "Shift Availability (check all that apply)"), ("shift", "Shift Availability"),
    ("shift", "Shift availability:*"), ("shift", "Shift Availability (Select all that apply)"),
])
def test_each_new_way_of_asking_is_one_entrys(bank_id, label):
    hits = [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)]
    assert hits == [bank_id], (label, hits)


@pytest.mark.parametrize("label", [
    # a drug test: ever failed or refused, a kind of test, who pays, a time, another check or a record in the same label
    "Have you ever failed a drug test?", "Have you ever refused to take a drug test?",
    "Have you ever tested positive on a drug test?",
    "Are you willing to submit to a drug test and background check?",
    "Are you willing to take a drug test? Kratom and CBD are tested.",
    "Are you willing to undergo random drug testing throughout employment?",
    "If hired, are you willing to undergo random drug testing?",
    "Do you agree to take a drug test at your own expense?",
    "Will you submit to a DOT drug test?", "Are you willing to take a drug screen and COVID vaccine?",
    "Can you take a drug test within 24 hours?", "Do you have a family member who will take a drug test?",
    "Are you willing to take a drug test and do you have a criminal record?",
    "Do you agree to a background check and/or a drug screen?",
    "Our policy requires that if offered a position, you must successfully complete a background and/or a drug test "
    "prior to starting work. A criminal conviction will not necessarily disqualify you. Do you understand?",
    # travel: a share of the time, a distance, nights, abroad, a place, more than one thing
    "Are you willing to travel 25%?", "Are you willing to travel up to 50% of the time?",
    "Are you willing to travel overnight?", "Are you willing to travel internationally?",
    "Are you willing to travel to work at this location?", "Are you willing to travel 3 nights a month?",
    "Are you able to travel more than 100 miles?",
    "Are you willing to travel if needed to other stores in the district?", "Are you able to travel to the work site?",
    "Willing to travel? Select percentage", "If hired, are you willing to travel?",
    # military service: veteran status, a spouse, a discharge, a notice, one more thing, no U.S. named
    "Are you a protected veteran?", "Please indicate your protected veteran status",
    "Were you ever discharged from the military?",
    "Have you ever served in the U.S. military and been discharged under other than honorable conditions?",
    "Have you ever served in the US Military? Choose",
    "Have you ever served in the U.S. military? If yes, branch and dates",
    "Have you ever served in the military?", "Do you have a family member who served in the U.S. military?",
    "Are you currently serving in the U.S. Armed Forces Reserves?",
    "In addition to our affirmative action obligations under Section 4212, our company values all forms of military "
    "service. If you are not a protected veteran but have served in the U.S. military, please indicate",
    # a government job: a relative, a contractor, a clearance, one level, no time
    "Are you a relative of a government official?", "Have you been an employee of a government contractor?",
    "In the last 5 years, have you been an employee of a U.S. federal government contractor?",
    "Do you hold a government security clearance?",
    "In the last 5 years, have you been an employee of any state government?",
    "Have you ever been an employee of a federal, state, or local government?",
    "In the last 5 years, have you been an employee of a federal, state, or local government and do you have a "
    "relative who is?",
    # a board seat: plans to join, a non-profit, a competitor, ever, a follow-up
    "Do you have any plans to join the board of directors of a for-profit company prior to starting a job with Micron?",
    "Are you currently serving on the board of directors of any non-profit organization?",
    "Are you currently serving on the board of directors of a competitor of Example Corp?",
    "Have you ever served on the board of directors of any for-profit company?",
    "Are you currently serving on the board of directors of any for-profit company? If yes, please explain.",
    "Are you a member of a board of directors?",
    # Medicare: another notice, another subject, a second question
    "Have you received notice from any government agency in the last 18 months?",
    "Have you ever been excluded from Medicare?",
    "Have you received notice from any government agency that you are a veteran?",
    "Are you currently excluded from participation in federal health care programs?",
    "Have you received notice from any government agency that you are or were unable to participate in Medicare, and "
    "do you have a criminal record?",
    "Have you received notice from any government agency that you are or were unable to participate in Medicare?"
    " If yes, please explain.",
    # Dec 14's: anyone else's government post, or another span; a permit with another document
    "Were you or any members of your Immediate Family or any Close Associate a Prominent Government Official in the "
    "last 5 years",
    "Do you or a family member currently hold a prominent government position?",
    "Have you held a prominent government position in the last 10 years?",
    "If under age 18, can you furnish a work permit or a parent's consent?",
    # the best time to be reached: a consent to be called or texted, a best day, a meeting, one more question
    "By selecting “yes” below, you agree that we may call you at the number you entered above with "
    "reminders, offers, and other info related to your application. What is the best time to contact you?",
    "What is the best time to schedule an interview?", "What is the best day to contact you?",
    "What is the best time to contact you? I consent to be called",
    "Do you consent to being contacted at the best time to call you?",
    "Best time to text you via text message", "Best time to contact you by SMS",
    "What is the best time to contact you? (check all that apply)", "What is the best time to start?",
    "What is the best way to contact you?",
    # the start date, the kind of work and the shift: a past job's, another word
    "Start Date", "End Date", "Date of birth", "What date did you begin working at your last job?",
    "Are you ready to begin the assessment?", "Date you were hired by your last employer",
    "Schedule", "Schedule (check all that apply)", "Employment Type", "Type of employment",
    "What type of employment did you have at your last job?", "What type of employment are you currently in?",
    "What type of employment are you looking for? Please explain.",
    "Availability", "Work Availability", "Shift Availability for the holiday season", "Weekend availability",
    "Please describe your shift availability", "Shift Availability on weekdays?", "Which shift did you work?",
    # the review of 0.4.55: passing a test is no question of willingness; a span of years other than the one asked
    # about; the date to begin something other than the work
    "Can you pass a drug test?", "Are you able to pass a drug screen?", "Would you be able to pass a drug test?",
    "Could you pass a pre-employment drug screen?", "Will you be able to pass a drug test?",
    "Are you willing to take and pass a drug test?",
    "In the last 10 years, have you worked for the federal, state, or local government?",
    "In the past seven years, have you been employed by a federal, state and local government",
    "In the last 2 years, have you been an employee of a federal, state, or local government?",
    "In the past 3 years, have you been an employee of a federal, state or local government?",
    "Please indicate if you currently served in the United States Armed Services",
    "What date are you available to begin training?", "Date you would be able to start the assessment",
    "Date you are able to begin the onboarding process", "Date you would be able to begin the interview process",
    "What date are you available to begin the drug test", "Graduation date you are able to start the program",
])
def test_the_new_wordings_leave_the_near_misses_to_the_person(label):
    """Near misses: no entry of the bank takes any of these, and a person who answered every common question (Yes,
    or No) is still asked each. (The older entries' own: Start Date, Employment Type, Which shift did you work?)"""
    assert not [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)], label
    for said in YES_NO:
        for kind, extra in (("radio_group", {}), ("select", {"options": ["Select", "Yes", "No"]}), ("text", {})):
            ans = _resolve(label, _all_answered(said), kind, **extra)
            assert ans is None or ans.rule.split("[")[0] != "answers", (label, kind, ans)


def test_a_military_spouse_is_still_the_military_spouse_entrys():
    assert [q["id"] for q in BANK.values() if re.search(q["match"], "Are you a military spouse?", re.I)] == \
        ["military_spouse"]


@pytest.mark.parametrize("bank_id, label", [
    ("drug_test", "Are you willing to take a drug test?"), ("drug_test", "Do you consent to a drug test?"),
    ("drug_test", "Would you be willing to take a pre-employment drug screen?"),
    ("government_employee", "In the last 5 years, have you been an employee of a U.S. federal, state, or local "
                            "government?"),
    ("board_of_directors", "Are you currently serving on the board of directors of any for-profit company?"),
    ("prominent_government_position",
     "Do you currently hold or have you held a prominent government position in the last 5 years"),
    ("work_permit", "If under age 18, can you furnish a work permit"),
    ("medicare_exclusion", "Have you received notice from any government agency that you are or were unable to "
                           "participate in Medicare, Medicaid, or any other government program?"),
])
@pytest.mark.parametrize("said", ["Yes", "No"])
def test_the_new_yes_or_no_questions_are_answered_from_a_kept_answer(bank_id, label, said):
    """The example wording and real variants: the kept answer goes to the site's Yes or No (its list as the site has it,
    in either order), and into a box to type in; a list that says more is matched as every older common question is."""
    assert BANK[bank_id]["choices"] and said in BANK[bank_id]["choices"]
    prof = _kept(bank_id, said)
    for kind in ("radio_group", "select", "listbox"):
        for options in (["Yes", "No"], ["No", "Yes"], ["Select One", "No", "Yes"]):
            ans = _resolve(label, prof, kind, options=options)
            assert ans is not None and (ans.value, ans.rule) == (said, _rule(bank_id)), (label, kind, options, ans)
            assert autofill.choose_option(ans.value, options) == said
    assert _resolve(label, prof, "text").value == said


@pytest.mark.parametrize("label", ["Are you willing to travel?", "Are you able to travel for work?",
                                   "Will you travel as needed?"])
@pytest.mark.parametrize("said", ["Yes", "No"])
def test_travel_is_given_as_a_plain_yes_or_no_and_asked_with_a_share_of_the_time(label, said):
    prof = _kept("travel", said)
    for kind in ("radio_group", "select", "listbox", "combobox"):
        ans = _resolve(label, prof, kind, options=["Yes", "No"])
        assert ans is not None and (ans.value, ans.rule) == (said, _rule("travel")), (kind, ans)
        # (the list of shares the Travel question had, and any list that says more: asked, unless a choice is the answer
        # itself, word for word)
        for options in (["0%", "10%", "100%", "25%", "50%", "75%"], ["Yes - 25%", "Yes - 50%", "No"],
                        ["Yes, up to 50%", "No"], ["Occasionally", "Frequently", "Never"], []):
            exact = [o for o in options if o.strip().lower() == said.lower()]
            got = _resolve(label, prof, kind, options=options)
            assert (got and got.value) == (exact[0] if exact else None), (label, kind, options, said, got)
            if options[:1] == ["0%"]:
                assert got is None
    assert _resolve(f"{label} (Note: up to 50% of the time)", prof) is None  # (a note read out of the label: asked)


@pytest.mark.parametrize("options", [
    ["Choose...", "No", "Yes - Active - Discharged in next 12 months", "Yes - Discharged - Over 12 months",
     "Yes - Recent Discharge - Within last 12 months", "Yes - Reserves/National Guard"],
    ["Active Military", "No Military Service", "Other Military", "Prefer Not To Disclose", "Retired Military",
     "Select One"],
    ["I am either currently serving, or have served, in the U.S. Armed Forces (including the Reserves and the "
     "National Guard).", "I do not wish to respond.",
     "I have never served in the U.S. Armed Forces (including the Reserves and the National Guard)."],
    ["Yes, active duty", "Yes, reserves", "No, never served"], ["Veteran", "Not a veteran"], [],
])
@pytest.mark.parametrize("said", ["Yes", "No"])
def test_military_service_is_asked_where_the_choices_say_more_than_yes_or_no(said, options):
    """Plain: only a choice that is the answer itself ("No", "Yes", "I do not wish to answer") is picked: "No Military
    Service" or "Yes - Discharged - Over 12 months" is the person's to choose; a "No" is given only where the list's
    own choice is that word for word."""
    prof = _kept("military_service", said)
    exact = [o for o in options if o.strip().lower() == said.lower()]
    for label in ("Have you ever served in the U.S. military?",
                  "Please indicate if you currently or have ever served in the United States Armed Services"):
        for kind in ("radio_group", "select", "listbox", "combobox"):
            ans = _resolve(label, prof, kind, options=options)
            assert (ans and ans.value) == (exact[0] if exact else None), (label, kind, options, said, ans)


@pytest.mark.parametrize("said", ["No", "Yes", "I do not wish to answer"])
def test_military_service_is_given_from_a_plain_list(said):
    prof = _kept("military_service", said)
    for options in (["No", "Yes", "I do not wish to answer"], ["Select One", "Yes", "No", "I do not wish to answer"]):
        ans = _resolve("Have you ever served in the U.S. military?", prof, "select", options=options)
        assert ans is not None and (ans.value, ans.rule) == (said, _rule("military_service")), (said, ans)
    # (a list with no such choice, or a note read out of the label: asked)
    assert _resolve("Have you ever served in the U.S. military? (Note: reserves count)", prof, "select",
                    options=["No", "Yes"]) is None
    if said == "I do not wish to answer":
        assert _resolve("Have you ever served in the U.S. military?", prof, "select", options=["No", "Yes"]) is None


@pytest.mark.parametrize("said, picked", [("Morning", "Morning (8:00 am to 12:00 pm)"),
                                          ("Afternoon", "Afternoon (12:00 pm to 04:00 pm)"),
                                          ("Evening", "Evening (04:00 pm to 06:00 pm)"), ("Anytime", "Anytime")])
def test_the_best_time_to_contact_you_is_given_and_picks_the_lists_own_choice(said, picked):
    """The existing choice mechanics pick "Morning (8:00 am to 12:00 pm)" for "Morning", the answer within the choice's
    words, with no change to them; Anytime is the list's own."""
    prof = _kept("best_contact_time", said)
    for label in ("What is the best time to contact you?", "Best time to reach you"):
        for kind in ("radio_group", "select", "listbox"):
            ans = _resolve(label, prof, kind, options=_MORNING)
            assert ans is not None and (ans.value, ans.rule) == (said, _rule("best_contact_time")), (label, kind, ans)
            assert autofill.choose_option(ans.value, _MORNING) == picked
        assert _resolve(label, prof, "text").value == said


def test_the_best_time_to_contact_you_never_answers_a_consent_to_be_called():
    """Sysco's "By selecting yes below, you agree that we may call you at the number you entered above ..." is a
    consent: the person's each time, whatever they said about the best time (and a "Yes" to it is never given)."""
    consent = ("“By selecting “yes” below, you agree that we may call you at the number you entered above "
               "with reminders, offers, and other info related to your application")
    for said in ("Morning", "Afternoon", "Evening", "Anytime"):
        prof = _kept("best_contact_time", said)
        for options in (["No", "Select One", "Yes"], _MORNING, []):
            for kind in ("radio_group", "select"):
                assert _resolve(consent, prof, kind, options=options) is None, (said, options)
    for said in YES_NO:
        assert _resolve(consent, _all_answered(said), "select", options=["No", "Select One", "Yes"]) is None
        assert _resolve("SMS Consent - By selecting yes, I consent to Swift Transportation or Knight Transportation "
                        "contacting me via text message regarding potential job opportunities",
                        _all_answered(said), "select", options=["No", "Select an option...", "Yes"]) is None


def test_the_kind_of_work_and_the_shift_are_answered_as_the_older_ways_of_asking_are():
    """Full Time and Part Time go to a list's "Full-Time" and "Part-Time"; "Either" has no choice there, so it is
    asked. The shift: "Days", "Evenings", "Nights" and "Any shift" have no choice in a list of "Day", "Early Morning",
    "Evening", "Overnight", "Weekend" (the existing choice mechanics, unchanged), so a list like that is asked."""
    kinds = ["Contract", "Full-Time", "Intern", "Part-Time", "Seasonal"]
    for said, picked in (("Full Time", "Full-Time"), ("Part Time", "Part-Time"), ("Either", None)):
        ans = _resolve("What type of employment are you looking for", _kept("schedule_type", said), "select",
                       options=["Select One", *kinds])
        assert (ans is None if picked is None
                else ans is not None and ans.value == said and autofill.choose_option(ans.value, kinds) == picked), ans
    shifts = ["Day", "Early Morning", "Evening", "Overnight", "Weekend"]
    for said in ("Days", "Evenings", "Nights", "Any shift"):
        ans = _resolve("Shift Availability (check all that apply)", _kept("shift", said), "select", options=shifts)
        assert ans is not None and ans.value == said and autofill.choose_option(ans.value, shifts) is None, ans


def test_a_common_answer_for_the_start_date_goes_into_the_new_wordings_box():
    ans = _resolve("If hired, what is the date you would be able to begin working",
                   _kept("start_date", "Two weeks after an offer"), "text")
    assert ans is not None and (ans.value, ans.rule) == ("Two weeks after an offer", _rule("start_date")), ans


BARE_STARTS = ("Date available for work:*", "Available start date", "Date available", "Earliest available start date",
               "Start date available", "Date available for employment")


@pytest.mark.parametrize("label", BARE_STARTS)
def test_the_start_given_once_goes_into_the_bare_labels_for_it(label):
    """A box for words gets the words; one that takes a date the day they make, where its label says that it is the
    start ("Available start date", as "Desired start date"), and else nothing: never the words."""
    from datetime import date, timedelta
    prof = _kept("start_date", "Two weeks after an offer")
    for kind in ("text", "textarea"):
        ans = _resolve(label, prof, kind)
        assert ans is not None and (ans.value, ans.rule) == ("Two weeks after an offer", _rule("start_date")), label
    day = (date.today() + timedelta(days=14)).isoformat()
    ans = _resolve(label, prof, "text", input_type="date")
    assert (ans and ans.value) == (day if "available start date" in label.lower() else None), (label, ans)
    for section in ("Work Experience 1", "Education", "Certification 2", "Reference 1", "Emergency contact"):
        assert _resolve(label, prof, "text", section=section) is None, (label, section)


def test_a_start_kept_never_puts_its_words_in_a_box_that_takes_a_date():
    prof = _kept("start_date", "Two weeks after an offer")
    label = "If hired, what is the date you would be able to begin working"
    assert _resolve(label, prof, "text", date="mm/dd/yyyy") is None
    assert _resolve(label, prof, "text").value == "Two weeks after an offer"


@pytest.mark.parametrize("label, section", [
    ("Start Date", ""), ("Start date:*", ""), ("Start Date", "Work Experience 1"), ("Available date", ""),
    ("Date available for interview", ""), ("Date available", "Interview"), ("Date available", "Phone call"),
    ("Date last available for work", ""), ("Date available for overtime", ""), ("Dates available", ""),
    ("Date available for work travel", ""), ("Date you were available for work at your last job", ""),
    ("Available start date for a second shift", ""), ("Available start date of degree", ""),
    ("Actual start date", ""), ("Position start date", ""), ("Date available for training", ""),
    ("Is the start date available to you?", ""), ("End date available", ""),
])
def test_a_start_kept_goes_to_no_other_date(label, section):
    prof = _kept("start_date", "Two weeks after an offer")
    for kw in ({}, {"input_type": "date"}):
        assert _resolve(label, prof, "text", section=section, **kw) is None, (label, section, kw)


STARTS = ("Immediately", "Two weeks after an offer", "One month after an offer")
# Each of setup's three starts: the day it makes in a date box, and what it picks in a list that has its words, and in
# one that has others (None: asked)
START_LISTS = {
    "Immediately": [(["Immediately", "Within 2 weeks", "Within 1 month"], "Immediately"),
                    (["Immediately after two weeks' notice", "Later"], None), (["ASAP", "2 weeks"], None),
                    (["Immediately, no notice required", "2 weeks"], "Immediately, no notice required"),
                    (["Immediately with two weeks' notice", "In a month"], None),
                    (["Immediately, 2 weeks notice required", "In a month"], None),
                    (["Immediately but need 2 weeks", "In a month"], None),
                    (["Immediately if notice is given", "In a month"], None),
                    (["Immediately upon offer, no notice needed", "In a month"],
                     "Immediately upon offer, no notice needed"),
                    (["Immediately (0-2 weeks)", "2-4 weeks"], "Immediately (0-2 weeks)")],
    "Two weeks after an offer": [(["As soon as possible", "Two weeks from offer", "One month from offer"],
                                  "Two weeks from offer"),
                                 (["Immediately", "Two weeks", "A month"], "Two weeks"),
                                 (["Three weeks after an offer", "Six weeks after an offer"], None),
                                 (["Immediately", "Two months after an offer"], None),
                                 (["Immediately", "More than two weeks after an offer"], None),
                                 (["Two weeks after an offer and a background check"], None),
                                 (["Immediately after an offer", "1-2 weeks after an offer", "2-4 weeks after an offer",
                                   "More than 4 weeks after an offer"], None),
                                 (["Immediately after an offer", "Two to four weeks after an offer",
                                   "More than a month after an offer"], None),
                                 (["Upon an offer", "After an offer", "Later"], None),
                                 (["Immediately", "Within 2 weeks", "Within 1 month"], None)],
    "One month after an offer": [(["As soon as possible", "Two weeks from offer", "One month from offer"],
                                  "One month from offer"),
                                 (["Two weeks after an offer", "Three months after an offer"], None),
                                 (["Immediately after an offer", "1-2 weeks after an offer", "2-4 weeks after an offer",
                                   "More than 4 weeks after an offer"], None),
                                 (["Less than one month after an offer", "More than one month after an offer"], None)]}


@pytest.mark.parametrize("said", STARTS)
def test_a_start_kept_picks_no_other_start_in_a_list(said):
    """"Two weeks after an offer" picked "Three weeks after an offer", and "Immediately" "Immediately after two weeks'
    notice": a list with no such start is asked."""
    for options, picked in START_LISTS[said]:
        assert autofill.choose_option(said, options) == picked, (said, options)
        for prof in (_kept("start_date", said), config.Profile({"preferences": {"earliest_start": said}})):
            ans = autofill.resolve_field({"id": "x", "kind": "select", "label": "When can you start?",
                                          "options": options}, prof)
            chosen = ans and autofill.choose_option(ans.value, options)
            assert chosen is None or not autofill._another_start(said, chosen), (said, options, ans)


def test_what_setups_three_starts_put_into_a_date_box_and_a_text_box():
    """The words setup's buttons type (desk.html's SETUP_STARTS): the day each makes, and themselves."""
    from datetime import date, timedelta
    page = (Path(autofill.__file__).parent / "static/desk.html").read_text(encoding="utf-8")
    assert f"const SETUP_STARTS = {json.dumps(list(STARTS))};" in page
    for said, wait in zip(STARTS, (0, 14, 30)):
        prof = _kept("start_date", said)
        for kind in ("text", "textarea"):
            ans = _resolve("When can you start?", prof, kind)
            assert ans is not None and ans.value == said, (said, kind, ans)
        ans = _resolve("Date available to start", prof, "text", date="mm/dd/yyyy")
        assert ans is not None and ans.value == (date.today() + timedelta(days=wait)).strftime("%m/%d/%Y"), (said, ans)


def test_a_combined_background_and_drug_test_label_is_never_answered_from_either_entry():
    """Albertsons' "you must successfully complete a background and/or a drug test ... A criminal conviction will not
    necessarily disqualify you": neither the background check's answer nor the drug test's is given for it, and the
    plain background check is answered as before."""
    combined = [
        "Our policy requires that if offered a position, you must successfully complete a background and/or a drug "
        "test prior to starting work. A criminal conviction will not necessarily disqualify you. Do you agree to a "
        "background check and/or a drug test?",
        "Do you agree to a background check and/or a drug screen?",
        "Do you consent to a background check? A criminal conviction does not automatically disqualify you.",
        "Are you willing to submit to a background check if you have a felony conviction?",
    ]
    for label in combined:
        assert not [q["id"] for q in BANK.values() if q["id"] in ("background_check", "drug_test")
                    and re.search(q["match"], label, re.I)], label
        for said in YES_NO:
            assert _resolve(label, _all_answered(said)) is None, label
    for label in ("Are you willing to submit to a background check?", "Do you consent to a criminal background check?",
                  "Would you be willing to submit to a background check if a job is offered?"):
        assert [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)] == ["background_check"], label


def test_every_common_questions_example_is_its_own_and_no_other_entry_takes_it():
    """No entry's example is newly taken by another entry (the older ones' too); each entry's own pattern takes it."""
    for q in BANK.values():
        hits = [o["id"] for o in BANK.values() if re.search(o["match"], q["example"], re.I)]
        assert hits == [q["id"]], (q["id"], hits)


def test_the_profile_answers_a_common_question_first_so_the_desk_doesnt_ask_it():
    """The desk doesn't ask a common question the profile already answers (tried with the entry's example): the tests'
    profile says it is willing to travel, so the travel question isn't asked of it, and that they're over 18, so no work
    permit is; a profile that says nothing is asked every new one. The tests' profile holds no answer to the others."""
    from job_apply import autofill as af

    asked = {q["id"] for q in af.common_questions(config.Profile.load())}
    assert "travel" not in asked  # (the profile's willing_to_travel)
    assert "work_permit" not in asked
    assert set(NEW_IDS) - {"travel", "work_permit"} <= asked, set(NEW_IDS) - asked
    bare = {q["id"] for q in af.common_questions(config.Profile({}))}
    # (never by itself; hourly work's alone; only while a job is held)
    not_asked = {i for i, q in BANK.items() if q.get("all_of") or q.get("hourly_only") or q.get("job_held_only")}
    assert set(NEW_IDS) <= bare and bare == set(BANK) - not_asked and len(BANK) == 47
    assert "current_pay" not in BANK  # (a rule leaves one's current pay to the person on purpose: `other_salary`)


def test_a_common_answer_to_current_pay_would_never_be_given():
    """Why there is no `current_pay` entry: `other_salary` (a _LEAVE_IT rule) leaves "current / last drawn" pay to the
    person on purpose, so an answer kept on the card would be asked for and never used. Checked here with the entry as
    it would have been written (an answer with the pattern)."""
    prof = config.Profile({"answers": [{"match": "(?:current|last drawn)\\b.{0,20}\\b(?:salary|compensation|pay)",
                                        "answer": "$60,000", "bank": "current_pay"}]})
    for label in ("What is your current salary?", "Current/Last drawn monthly basic salary",
                  "Please describe your current compensation package"):
        assert _resolve(label, prof, "text") is None, label


@pytest.mark.parametrize("bank_id, label, options", [
    ("drug_test", "Are you willing to take a drug test?",
     ["Yes, I agree to a drug test and background check", "No"]),
    ("drug_test", "Are you willing to take a drug test?",
     ["Yes, I agree to random drug testing during employment", "No, I decline"]),
    ("drug_test", "Are you willing to take a drug test?", ["Yes, at my own expense", "No"]),
    ("drug_test", "Are you willing to take a drug test?", ["Yes, including hair testing", "No"]),
    ("government_employee", "In the last 5 years, have you been an employee of a U.S. federal, state, or local "
     "government?", ["No, I have not", "Yes, I have been a government employee and was involved in procurement "
                     "decisions with Example Corp"]),
    ("board_of_directors", "Are you currently serving on the board of directors of any for-profit company?",
     ["No, I am not", "Yes, and it is a supplier or customer of Example Corp"]),
    ("medicare_exclusion", "Have you received notice from any government agency that you are or were unable to "
     "participate in Medicare, Medicaid, or any other government program?", ["No, never", "Yes, and I was reinstated"]),
])
def test_a_kept_yes_never_picks_a_choice_that_says_more(bank_id, label, options):
    """The review of 0.4.55: a kept Yes picked "Yes, I agree to a drug test and background check", "Yes, at my own
    expense", "Yes, ... involved in procurement decisions": more than the person said. These are `plain`: in a list
    only the choice that is the answer itself, so a list that says more is asked."""
    assert re.search(BANK[bank_id]["match"], label, re.I)
    for kind in ("radio_group", "select"):
        assert _resolve(label, _kept(bank_id, "Yes"), kind, options=options) is None, (label, kind)
        no = _resolve(label, _kept(bank_id, "No"), kind, options=options)  # (the list's own bare "No", or asked)
        assert no is None or (no.value == "No" and "No" in options), (label, kind, no)


@pytest.mark.parametrize("bank_id, label", [
    ("drug_test", "Are you willing to take a drug test? (Note: this includes a hair follicle test)"),
    ("drug_test", "Are you willing to take a drug test? (please note the test is at your own expense)"),
    ("drug_test", "Are you willing to take a drug test? (Note: we test for marijuana)"),
    ("government_employee", "In the last 5 years, have you been an employee of a U.S. federal, state, or local "
                            "government? (Note: this includes public schools and universities)"),
    ("board_of_directors", "Are you currently serving on the board of directors of any for-profit company? (Note: "
                           "including your own company)"),
])
def test_a_note_in_the_label_leaves_these_to_the_person(bank_id, label):
    for said in YES_NO:
        assert _resolve(label, _kept(bank_id, said)) is None, (label, said)


@pytest.mark.parametrize("section", ["References", "Reference 1", "Emergency Contact Information",
                                     "Spouse Information"])
def test_a_common_answer_is_never_given_under_another_persons_section(section):
    """The review of 0.4.55: a reference's "Best time to contact" took the person's own "Morning". A common answer is
    the person's about themselves: under another person's section it's asked."""
    times = ["Morning (8:00 am to 12:00 pm)", "Afternoon (12:00 pm to 04:00 pm)", "Anytime"]
    prof = _kept("best_contact_time", "Morning")
    assert _resolve("Best time to contact", prof, options=times).value == "Morning"  # (the person's own: given)
    assert _resolve("Best time to contact", prof, options=times, section=section) is None
    assert _resolve("Best time to contact", prof, "text", section=section) is None
    for bank_id, label, said in (("military_service", "Have you ever served in the U.S. military?", "No"),
                                 ("schedule_type", "What is your desired schedule type?", "Full Time")):
        assert _resolve(label, _kept(bank_id, said), "text", section=section) is None, (bank_id, section)


def test_the_card_doesnt_ask_what_the_profiles_background_answers():
    """The review of 0.4.55: the card tried each question as a box to type in, and the profile's background answers
    only lists, so military service, a board seat and a government job were asked again after setup had them."""
    asked = {q["id"] for q in autofill.common_questions(config.Profile({}))}
    assert {"military_service", "board_of_directors"} <= asked
    told = config.Profile({"background": {"military": False, "board_member": False}})
    left = {q["id"] for q in autofill.common_questions(told)}
    assert not {"military_service", "board_of_directors"} & left, sorted(left)


@pytest.mark.parametrize("label", ["Are you serving on the board of directors of a for profit corporation?",
                                   "Best time to reach you", "What is the best time of day to reach you?"])
def test_a_fix_is_never_offered_for_a_board_seat_or_when_the_person_is_reached(label):
    """The fix offers take a question of the bank: never an answer that goes out of date (a board seat held now) nor
    how the person is reached (the review of 0.4.55)."""
    import job_apply.pipeline as pipeline
    assert any(re.search(q["match"], label, re.I) for q in BANK.values()), label
    assert pipeline._FIX_LABEL_NEVER.search(label), label


# The review of open_availability (Dec 19): its ask covers the days and the shifts a "full availability" means; a looser
# "flexible availability" is the person's to answer; and a profile's availability grid answers it, before a kept answer
_FULL_DAY = ["morning", "afternoon", "evening"]


@pytest.mark.parametrize("label", ["Do you have open availability Monday-Sunday?",
                                   "Do you have open availability Monday \u2013 Sunday?",
                                   "Do you have open availability, Monday through Sunday?",
                                   "Do you have open availability (Monday through Sunday)?",
                                   "Do you currently have open availability?",
                                   "Do you have open availability Mon-Sun?"])
def test_open_availability_takes_its_other_spellings(label):
    assert [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)] == ["open_availability"], label


def test_open_availability_asks_the_days_and_the_shifts_and_leaves_flexible_to_the_person():
    ask = BANK["open_availability"]["ask"]
    assert "any shift" in ask and "Monday through Sunday" in ask, ask
    for label in ("Do you have flexible availability?", "Can you give flexible availability?",
                  "Do you have flexible availability all week?"):
        assert not [q["id"] for q in BANK.values() if re.search(q["match"], label, re.I)], label


@pytest.mark.parametrize("grid, said", [
    ({d: list(_FULL_DAY) for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")},
     "Yes"),
    ({d: ["morning"] for d in ("monday", "tuesday", "wednesday", "thursday", "friday")}, "No"),
    ({**{d: list(_FULL_DAY) for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
      "sunday": ["morning", "afternoon"]}, "No"),
])
def test_a_profiles_availability_grid_answers_open_availability_before_a_kept_answer(grid, said):
    for kept in YES_NO:
        prof = config.Profile({"preferences": {"availability": grid},
                               "answers": [{"match": BANK["open_availability"]["match"], "answer": kept,
                                            "bank": "open_availability"}]})
        for label in ("Do you have open availability Monday through Sunday?", "Do you have full availability?"):
            ans = _resolve(label, prof)
            assert ans is not None and (ans.value, ans.rule) == (said, "open_availability"), (label, kept, ans)
        # (and a note read out of the label is still asked)
        assert _resolve("Do you have open availability? (Note: we are open 24 hours)", prof) is None
    asked = {q["id"] for q in autofill.common_questions(config.Profile({"preferences": {"availability": grid}}))}
    assert "open_availability" not in asked


_WEEKDAYS = {d: ["morning"] for d in ("monday", "tuesday", "wednesday", "thursday", "friday")}
_EVERY_DAY = {d: list(_FULL_DAY)
              for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}


@pytest.mark.parametrize("grid, options", [(_EVERY_DAY, ["Yes, I have open availability", "No"]),
                                           (_WEEKDAYS, ["Yes", "No, limited availability"]),
                                           (_EVERY_DAY, ["Y", "N"]), (_WEEKDAYS, ["Y", "N"])])
def test_the_grids_open_availability_answer_picks_only_a_plain_choice(grid, options):
    """The second review of open_availability: the grid's Yes or No goes only to the choice that is that word."""
    prof = config.Profile({"preferences": {"availability": grid}})
    assert _resolve("Do you have open availability Monday through Sunday?", prof, options=options) is None, options


@pytest.mark.parametrize("section", ["Emergency Contact", "Reference 1", "Spouse Information"])
def test_the_availability_grid_never_answers_under_another_persons_section(section):
    prof = config.Profile({"preferences": {"availability": _WEEKDAYS}})
    for label in ("Do you have open availability Monday through Sunday?",
                  "Are you available to work Monday mornings?"):
        assert _resolve(label, prof, section=section) is None, (label, section)
        assert _resolve(label, prof) is not None, label  # (the applicant's own: answered)


def test_a_text_box_gets_the_grids_open_availability_answer_too():
    prof = config.Profile({"preferences": {"availability": _WEEKDAYS},
                           "answers": [{"match": BANK["open_availability"]["match"], "answer": "Yes",
                                        "bank": "open_availability"}]})
    ans = _resolve("Do you have open availability Monday through Sunday?", prof, "text")
    assert ans is not None and (ans.value, ans.rule) == ("No", "open_availability"), ans


@pytest.mark.parametrize("label", ["Do you have open availability Monday, Sunday?",
                                   "Do you have open availability Monday/Sunday?",
                                   "Do you have open availability. Monday through Sunday"])
def test_the_grid_takes_no_open_availability_wording_the_common_question_refuses(label):
    assert not re.search(BANK["open_availability"]["match"], label, re.I), label
    prof = config.Profile({"preferences": {"availability": _EVERY_DAY}})
    assert _resolve(label, prof) is None, label


def _value(label, prof, options=("Yes", "No"), kind="radio_group"):
    field = {"kind": kind, "label": label} | ({"options": list(options)} if kind != "text" else {})
    ans = autofill.resolve_field(field, prof)
    return None if ans is None else ans.value


def _sections(**sections):
    return config.Profile({k: dict(v) if isinstance(v, dict) else v for k, v in sections.items()})


def _own(bank_id, answer):
    return {"match": BANK[bank_id]["match"], "answer": answer, "bank": bank_id}


def _card(prof):
    return [q["id"] for q in autofill.common_questions(prof)]


# each pair in both questions' words: the fact as the card asks it, then the common question's example
_NO_FROM = [
    ("background.government_employee", "Do you work for a federal, state or local government, or have you in the last "
     "5 years?", "government_employee"),
    ("background.board_member", "Do you sit on a board of directors, or plan to?", "board_of_directors"),
    ("background.military", "Have you ever served in any country's armed forces?", "military_service"),
    ("background.outside_work", "If hired, will you keep another job or a business of your own?", "second_job"),
    ("history.us_military", "Have you ever served in the U.S. military (active duty, the Reserves or the National "
     "Guard)?", "military_service"),
]


def test_the_pairs_of_facts_and_questions_are_these():
    assert dict(config.PROFILE_FACTS).keys() >= {fact for fact, _, _ in _NO_FROM}
    for fact, words, _ in _NO_FROM:
        assert dict(config.PROFILE_FACTS)[fact] == words
    assert sorted((fact, i) for i, q in BANK.items() for fact in q.get("no_from", [])) == \
        sorted((fact, i) for fact, _, i in _NO_FROM)


@pytest.mark.parametrize("fact, words, bank_id", _NO_FROM)
def test_a_no_to_the_wider_fact_answers_the_common_question(fact, words, bank_id):
    section, key = fact.split(".")
    q = BANK[bank_id]
    prof = _sections(**{section: {key: False}})
    assert _value(q["example"], prof, q["choices"]) == "No"
    assert bank_id not in _card(prof)
    # never from a Yes, never where nothing is said, and the person's own answer wins
    yes = _sections(**{section: {key: True}})
    assert _value(q["example"], yes, q["choices"]) != "No"
    assert _value(q["example"], _sections(), q["choices"]) is None and bank_id in _card(_sections())
    own = _sections(**{section: {key: False}, "answers": [_own(bank_id, "Yes")]})
    if fact == "background.government_employee":  # (no rule of the profile's reads this wording itself)
        assert _value(q["example"], own, q["choices"]) == "Yes"


@pytest.mark.parametrize("label", [
    "In the last 10 years, have you been an employee of a U.S. federal, state, or local government?",
    "In the last 5 years, have you been a contractor for the federal, state, or local government?",
    "In the last 5 years, has a family member been an employee of a U.S. federal, state, or local government?",
    "Do you currently hold or have you held a prominent government position in the last 5 years?",
    "Are you currently subject to a non-compete or employment agreement with another employer?",
])
def test_a_wider_no_answers_no_other_wording(label):
    prof = _sections(background={"government_employee": False}, history={"us_government_employee": False})
    assert _value(label, prof) is None


def test_someone_who_served_in_the_us_military_is_never_answered_no():
    prof = _sections(history={"us_military": True}, background={"military": False})
    assert _value(BANK["military_service"]["example"], prof, BANK["military_service"]["choices"]) != "No"


def test_an_implied_answer_is_never_written_down():
    prof = _sections(background={"government_employee": False})
    assert _value(BANK["government_employee"]["example"], prof) == "No"
    assert config.saved_answers() == [] and not prof.get("answers")


@pytest.mark.parametrize("sections", [
    {"work_authorization": {"over_18": True}}, {"work_authorization": {"over_21": True}},
    {"answers": [_own("adult", "Yes")]}, {"answers": [_own("adult_21", "Yes")]}])
def test_no_one_18_or_older_is_asked_about_a_work_permit(sections):
    assert "work_permit" not in _card(_sections(**sections))


@pytest.mark.parametrize("sections", [
    {}, {"work_authorization": {"over_18": False}}, {"answers": [_own("adult", "No")]},
    {"work_authorization": {"over_18": False}, "answers": [_own("adult_21", "Yes")]}])
def test_the_work_permit_is_asked_of_everyone_else(sections):
    assert "work_permit" in _card(_sections(**sections))


def test_an_answered_work_permit_stays_and_an_adults_is_never_made_up():
    config.save_bank_answer("work_permit", "No")
    assert "work_permit" in _card(config.Profile.load())
    assert _value(BANK["work_permit"]["example"], _sections(work_authorization={"over_18": True})) is None


def _hourly(home):
    home.mkdir(parents=True, exist_ok=True)
    (home / "desk.json").write_text('{"setup_path": "hourly"}', encoding="utf-8")


def test_hourly_work_is_asked_what_its_forms_ask_first(job_apply_home):
    bare = config.Profile({})
    by_seen = [q["id"] for q in sorted(config.question_bank(), key=lambda q: -(q.get("seen") or 0))]
    card = _card(bare)
    ages = ["adult_21", "adult", "age_16"]
    assert [i for i in card if i not in ages] == [i for i in by_seen if i in card and i not in ages]
    assert [i for i in card if i in ages] == ages
    before = [q["id"] for q in autofill.common_questions_now(config.Profile.load())]
    _hourly(job_apply_home)
    card = _card(bare)
    first = [i for i in ("weekends", "holidays", "open_availability", "stand_long", "lift_50", "uniform", "drug_test")]
    assert [i for i in card if i != "hours_per_week"][:len(first)] == first, card
    assert card[-2:] == ["government_employee", "prominent_government_position"], card
    assert [q["id"] for q in autofill.common_questions_now(config.Profile.load())] != before
    facts = [f["key"] for f in config.profile_facts(bare)]
    assert set(facts[-4:]) == {"background.government_employee", "history.us_government_employee",
                               "background.defense_department", "background.intellectual_property"}, facts
    assert sorted(facts) == sorted(k for k, _ in config.PROFILE_FACTS)


_AGE_PAIRS = [("adult_21", "Are you 21 or older? (Casinos and bars ask.)", "adult", "Are you 18 or older?"),
              ("adult_21", "Are you 21 or older? (Casinos and bars ask.)", "age_16", "Are you 16 or older?"),
              ("adult", "Are you 18 or older?", "age_16", "Are you 16 or older?")]
_AGE_16_BRACKET = "Are you 16 years or older? (Applicants under age 16 are not eligible for hire)"


def test_the_pairs_of_ages_are_these():
    assert sorted((w, n) for n, q in BANK.items() for w in q.get("yes_from", [])) == \
        sorted((w, n) for w, _, n, _ in _AGE_PAIRS)


@pytest.mark.parametrize("wider, wider_words, narrower, words", _AGE_PAIRS)
def test_a_yes_to_an_older_age_is_a_yes_to_a_younger_one_and_never_the_other_way(wider, wider_words, narrower, words):
    assert BANK[wider]["ask"] == wider_words and BANK[narrower]["ask"] == words
    yes = _sections(answers=[_own(wider, "Yes")])
    assert _value(BANK[narrower]["example"], yes) == "Yes" and narrower not in _card(yes)
    no = _sections(answers=[_own(wider, "No")])
    assert _value(BANK[narrower]["example"], no) is None and narrower in _card(no)
    back = _sections(answers=[_own(narrower, "Yes")])
    assert _value(BANK[wider]["example"], back) is None


@pytest.mark.parametrize("sections", [
    {"work_authorization": {"over_18": False}, "answers": [_own("adult_21", "Yes")]},
    {"answers": [_own("adult_21", "Yes"), _own("adult", "No")]},
    {"work_authorization": {"over_18": False}, "answers": [_own("adult", "Yes")]}])
def test_an_older_yes_their_own_word_is_against_answers_nothing(sections):
    assert _value(BANK["age_16"]["example"], _sections(**sections)) is None


def test_age_16_takes_a_bracket_that_only_says_the_same_age_again():
    prof = _sections(answers=[_own("age_16", "Yes")])
    assert _value(_AGE_16_BRACKET, prof) == "Yes"
    assert _value(_AGE_16_BRACKET + "*", _sections(answers=[_own("adult_21", "Yes")])) == "Yes"


@pytest.mark.parametrize("label", [
    "Are you 16 years or older? (Applicants under age 18 are not eligible for hire)",
    "Are you 16 years or older? (Applicants under age 16 need a work permit)",
    "Are you 16 years or older? (Applicants under age 16 are not eligible for hire) Do you have a car?",
    "Are you 16 years or older? (Must be able to lift 50 lbs)",
    "Are you under 16 years of age?",
    "Are you 18 years or older? (Applicants under age 16 are not eligible for hire)",
])
def test_any_other_bracket_about_age_is_asked(label):
    assert _value(label, _sections(answers=[_own("age_16", "Yes"), _own("adult", "Yes")])) is None \
        or not re.search(BANK["age_16"]["match"], label, re.I), label
    assert not re.search(BANK["age_16"]["match"], label, re.I), label


_BOTH = "Are you willing to submit to a post-offer, pre-employment background check and drug test"


def _two(background, drug):
    return _sections(answers=[_own(i, a) for i, a in (("background_check", background), ("drug_test", drug)) if a])


def test_the_two_questions_it_joins_are_these():
    assert BANK["background_and_drug"]["all_of"] == ["background_check", "drug_test"]
    assert BANK["background_check"]["ask"] == "Would you agree to a background check if offered a job?"
    assert BANK["drug_test"]["ask"] == "Would you take a drug test if offered a job?"


@pytest.mark.parametrize("background, drug, want", [
    ("Yes", "Yes", "Yes"), ("No", "Yes", "No"), ("Yes", "No", "No"), ("No", None, "No"), (None, "No", "No"),
    ("Yes", None, None), (None, "Yes", None), (None, None, None)])
@pytest.mark.parametrize("label", [_BOTH, _BOTH + "?*", "Are you willing to submit to a background and/or drug test?",
                                   "Would you be willing to undergo a background check and drug screen?"])
def test_a_question_of_both_is_answered_only_from_both(label, background, drug, want):
    assert _value(label, _two(background, drug)) == want


@pytest.mark.parametrize("label", [
    "Are you willing to submit to a background check, credit check and drug test?",
    "Are you willing to submit to a post-offer background check, drug test and physical?",
    "Are you willing to submit to a background check and drug test and driving record review?",
    "Are you willing to submit to a background check and drug test at your own expense?",
    "Have you ever failed a background check and drug test?",
    "Can you pass a background check and drug test?",
])
def test_a_third_thing_in_the_question_is_asked(label):
    assert _value(label, _two("Yes", "Yes")) is None, label


def test_the_question_of_both_is_never_asked_by_itself():
    assert "background_and_drug" not in _card(config.Profile({}))


_DEC23 = [
    ("other_name", "Have you used any other name other than those listed? (For identification purposes only)"),
    ("other_name", "Have you ever used another name?"),
    ("restaurant_experience", "Have you ever worked in the restaurant business before"),
    ("second_job", "Do you have a second job, outside business, or other employment that you will continue"),
    ("notice_period", "If hired, how much time do you need to give notice for your current position"),
    ("hours_per_week", "How many hours per week are you available"),
    ("hours_per_week", "What's the maximum number of hours you're looking to work each week"),
    ("schedule_type", "Type of Employment Desired"),
]
_DEC23_NEAR = [
    "Nickname", "Preferred name", "Other name", "Have you ever used a nickname?",
    "Have you ever used another name at this company?", "Have you used any other name while working for us?",
    "Do you have any other names? If yes, please list them",
    "Have you ever worked at one of our restaurants?", "Have you ever worked in the restaurant business for 2 years?",
    "How many years have you worked in the restaurant business?",
    "Do you have a second job?", "Does your spouse have a second job that they will continue?",
    "Do you have a second job, outside business, or other employment that conflicts with this schedule?",
    "How much notice did you give at your last position?", "How much time do you need to give notice of an absence?",
    "When can you give notice for your current position?",
    "How many hours per week did you work?", "What is the minimum number of hours you're looking to work each week",
    "How many hours per week are you available to work at your second job?", "Are you available 40 hours per week?",
    "Type of Employment", "Type of Employment (last job)",
    "Will your availability change in the next 90 days?", "May we contact your current employer?",
]
_HELD = [{"company": "Example Co", "title": "Cashier", "start": "2024-01", "end": "present"}]
_LEFT = [{"company": "Example Co", "title": "Cashier", "start": "2024-01", "end": "2025-01"}]
_NOTICE = ["None", "Less than two weeks", "Two weeks", "More than two weeks"]


@pytest.mark.parametrize("bank_id, label", _DEC23)
def test_the_questions_of_dec_23_are_their_own_entrys(bank_id, label):
    assert [i for i, q in BANK.items() if re.search(q["match"], label, re.I)] == [bank_id], label


@pytest.mark.parametrize("label", _DEC23_NEAR)
def test_what_is_near_them_is_asked(label):
    new = {i for i, _ in _DEC23}
    assert not [i for i in new if re.search(BANK[i]["match"], label, re.I)], label


@pytest.mark.parametrize("bank_id, said", [
    ("other_name", "No"), ("other_name", "Yes"), ("restaurant_experience", "Yes"), ("second_job", "No")])
def test_the_new_yes_or_no_ones_give_the_plain_answer_and_nothing_longer(bank_id, said):
    prof = _sections(answers=[_own(bank_id, said)])
    label = BANK[bank_id]["example"]
    assert _value(label, prof, ["No", "Yes"]) == said
    assert _value(label, prof, ["Yes, and more", "No, never"]) is None
    assert _value(label, _sections(answers=[_own(bank_id, said)]), kind="text") == said


def test_another_persons_other_name_is_never_answered():
    field = {"kind": "radio_group", "label": BANK["other_name"]["example"], "options": ["Yes", "No"],
             "section": "Reference 1"}
    assert autofill.resolve_field(field, _sections(answers=[_own("other_name", "No")])) is None


def test_a_second_job_is_no_from_the_outside_work_fact():
    assert dict(config.PROFILE_FACTS)["background.outside_work"] == "If hired, will you keep another job or a " \
        "business of your own?"
    assert BANK["second_job"]["ask"] == "Do you have a second job, outside business or other work that you would " \
        "keep if hired?"
    no = _sections(background={"outside_work": False})
    assert _value(BANK["second_job"]["example"], no) == "No" and "second_job" not in _card(no)
    assert _value(BANK["second_job"]["example"], _sections(background={"outside_work": True})) is None


def test_notice_is_given_only_as_the_lists_own_choice_and_only_while_a_job_is_held():
    label = BANK["notice_period"]["example"]
    held = config.Profile({"work_history": _HELD, "answers": [_own("notice_period", "Two weeks")]})
    assert _value(label, held, _NOTICE) == "Two weeks"
    assert _value(label, held, ["1 week", "2 weeks", "3 weeks"]) is None
    left = config.Profile({"work_history": _LEFT, "answers": [_own("notice_period", "Two weeks")]})
    assert _value(label, left, _NOTICE) is None
    assert "notice_period" in _card(config.Profile({"work_history": _HELD}))
    for other in ({"work_history": _LEFT}, {}):
        assert "notice_period" not in _card(config.Profile(other))


@pytest.mark.parametrize("hours, options, want", [
    ("12", ["15 or under", "16-25", "25+"], "15 or under"), ("15", ["15 or under", "16-25", "25+"], "15 or under"),
    ("20", ["15 or under", "16-25", "25+"], "16-25"), ("40", ["15 or under", "16-25", "25+"], "25+"),
    ("25", ["15 or under", "16-25", "25+"], None),  # (two hold it)
    ("20", ["Select One", "Less than 20 hours", "20 to 30 hours per week", "More than 30 hours"],
     "20 to 30 hours per week"),
    ("35", ["10-20", "21-30"], None), ("20", ["15 or under", "16-25", "Flexible"], None),
    ("30", ["Yes", "No"], None),
])
def test_hours_go_to_the_one_range_that_holds_them(hours, options, want):
    prof = _sections(answers=[_own("hours_per_week", hours)])
    assert _value("What's the maximum number of hours you're looking to work each week", prof, options) == want


def test_hours_are_a_number_typed():
    label = BANK["hours_per_week"]["example"]
    assert _value(label, _sections(answers=[_own("hours_per_week", "30 hours")]), kind="text") == "30"
    for junk in ("20-30", "full time", "200"):
        assert _value(label, _sections(answers=[_own("hours_per_week", junk)]), kind="text") is None, junk
        with pytest.raises(ValueError):
            config.save_bank_answer("hours_per_week", junk)
    config.save_bank_answer("hours_per_week", "32 hrs/week")
    assert config.saved_answers()[0]["answer"] == "32"


def test_the_restaurant_question_is_asked_for_hourly_work_alone(job_apply_home):
    assert "restaurant_experience" not in _card(config.Profile({}))
    _hourly(job_apply_home)
    assert "restaurant_experience" in _card(config.Profile({}))


def test_type_of_employment_desired_takes_the_kind_and_either_picks_nothing():
    kinds = ["Full Time", "Part Time", "Seasonal"]
    for said, picked in (("Full Time", "Full Time"), ("Part Time", "Part Time"), ("Either", None)):
        value = _value("Type of Employment Desired", _sections(answers=[_own("schedule_type", said)]), kinds)
        assert value == picked


_NOT_THE_AGE_ASKED = [
    "Are you less than 18 years of age?", "Are you a minor (less than 18 years of age)?",
    "Are you less than 16 years old?", "Are you a minor (16 years or 17 years old)?",
    "Are you 16 years old or 17 years old?", "Are you a minor aged 16 or 17?", "Are you aged 16?",
    "Are you currently 16 years of age?", "Are you 16 years of age or older? Do you have a felony?",
    "Have you lived in Arizona for at least 16 years?", "Have you held a license for at least 16 years?",
]


@pytest.mark.parametrize("label", _NOT_THE_AGE_ASKED + [
    "Are you 18 years or older? (Certain positions require 21)", "Were you at least 18 years old when you left?",
    "Are you 16 years old or 17?", "Please confirm: are you at least 18 years of age"])
def test_an_age_worked_out_answers_only_the_plain_question(label):
    assert _value(label, _sections(answers=[_own("adult_21", "Yes")])) is None, label


@pytest.mark.parametrize("label", _NOT_THE_AGE_ASKED)
def test_an_age_the_person_answered_isnt_given_to_these_either(label):
    prof = _sections(answers=[_own(i, "Yes") for i in ("adult", "adult_21", "age_16")])
    assert _value(label, prof) is None, label


@pytest.mark.parametrize("label", ["Are you at least 18 years of age?*", "Are you 18 or older?",
                                   "Are you 18 years or over", "* Are you at least 16 years old:"])
def test_the_plain_age_question_still_takes_the_age_worked_out(label):
    assert _value(label, _sections(answers=[_own("adult_21", "Yes")])) == "Yes", label


@pytest.mark.parametrize("label", ["Type of Employment Desired", "What type of employment are you looking for?",
                                   "What is your desired schedule type?"])
@pytest.mark.parametrize("options", [
    ["Full Time Temporary", "Full Time Regular", "Part Time"], ["Full Time Seasonal", "Part Time Seasonal", "Seasonal"],
    ["Full or Part Time", "Seasonal"], ["Full-Time (nights)", "Part-Time"], ["Full Time or Part Time", "Temporary"],
    ["Permanent Full-time", "Contract"], ["Full Time 32", "Seasonal"]])
def test_full_time_never_picks_a_choice_that_says_more(label, options):
    prof = _sections(answers=[_own("schedule_type", "Full Time")])
    assert _value(label, prof, options) is None, options


@pytest.mark.parametrize("choice", ["Full-Time", "FT", "Full-time employment", "Full Time (FT)", "full time"])
def test_full_time_takes_the_same_answer_spelled_another_way(choice):
    prof = _sections(answers=[_own("schedule_type", "Full Time")])
    options = [choice, "Part Time", "Full Time Temporary"]
    value = _value("Type of Employment Desired", prof, options)
    assert value is not None and autofill.choose_option(value, options) == choice, value


@pytest.mark.parametrize("label", ["If hired, how much time do you need to give notice for your current position",
                                   "How much notice do you need to give your current employer?",
                                   "How many weeks' notice do you need for your current job?"])
def test_a_length_of_notice_never_goes_into_a_number_box(label):
    prof = config.Profile({"work_history": _HELD, "answers": [_own("notice_period", "Two weeks")]})
    assert _value(label, prof, kind="text") == "Two weeks", label
    for extra in ({"input_type": "number"}, {"numeric": True}):
        assert autofill.resolve_field({"kind": "text", "label": label, **extra}, prof) is None, extra


@pytest.mark.parametrize("label", ["How much time do you need at your current job?",
                                   "How much time do you need for your current position?",
                                   "How much time do you need to give to your current job?"])
def test_time_that_is_no_notice_is_asked(label):
    assert not re.search(BANK["notice_period"]["match"], label, re.I), label


_HOURS_ASKED = ["How many hours per week are you available",
                "How many hours per week are you looking to work?"]


@pytest.mark.parametrize("section", ["Second Job", "Other Employment", "Additional Job", "Outside Employment",
                                     "Overtime", "Weekend Availability", "Volunteer Work", "Internship",
                                     "SecondJob"])
def test_hours_a_week_are_asked_under_another_jobs_or_times_section(section):
    prof = config.Profile({"preferences": {"hours_per_week": "30"}, "answers": [_own("hours_per_week", "30")]})
    for label in _HOURS_ASKED:
        assert autofill.resolve_field({"kind": "text", "label": label, "section": section}, prof) is None, label


@pytest.mark.parametrize("section", ["", "Availability", "Work Preferences", "Job Details"])
def test_hours_a_week_are_still_given_under_the_applications_own_sections(section):
    prof = config.Profile({"preferences": {"hours_per_week": "30"}, "answers": [_own("hours_per_week", "30")]})
    for label in _HOURS_ASKED:
        ans = autofill.resolve_field({"kind": "text", "label": label, "section": section}, prof)
        assert ans is not None and ans.value == "30", label


def _hours_on_form(prof):
    return [_value(label, prof, kind="text") for label in _HOURS_ASKED]


def test_the_profiles_hours_are_the_one_answer_and_the_question_isnt_asked(job_apply_home):
    config.profile_path().write_text("preferences:\n  hours_per_week: '40'  # mine\n", encoding="utf-8")
    prof = config.Profile.load()
    assert _hours_on_form(prof) == ["40", "40"]
    assert "hours_per_week" not in [q["id"] for q in autofill.common_questions(prof)]


def test_hours_typed_on_the_card_are_written_to_the_profile_and_answer_every_wording(job_apply_home):
    config.profile_path().write_text("preferences:\n  hours_per_week: ~   # e.g. \"30\"\n", encoding="utf-8")
    config.save_bank_answer("hours_per_week", "20 hrs/week")
    prof = config.Profile.load()
    assert prof.get("preferences.hours_per_week") == "20"
    assert '# e.g. "30"' in config.profile_path().read_text(encoding="utf-8")
    assert _hours_on_form(prof) == ["20", "20"]
    card = {q["id"]: q for q in autofill.common_questions(prof)}
    assert card["hours_per_week"]["answer"] == "20"
    config.save_bank_answer("hours_per_week", "")
    prof = config.Profile.load()
    assert prof.get("preferences.hours_per_week") is None and _hours_on_form(prof) == [None, None]
    assert "hours_per_week" in [q["id"] for q in autofill.common_questions(prof)]


def test_hours_changed_in_the_profile_after_the_card_are_the_newest(job_apply_home):
    config.profile_path().write_text("preferences:\n  hours_per_week: ~\n", encoding="utf-8")
    config.save_bank_answer("hours_per_week", "20")
    config.profile_path().write_text("preferences:\n  hours_per_week: '35'\n", encoding="utf-8")
    prof = config.Profile.load()
    assert _hours_on_form(prof) == ["35", "35"]
    assert {q["id"]: q["answer"] for q in autofill.common_questions(prof)}["hours_per_week"] == "35"


def test_hours_stay_as_they_were_where_the_profile_cant_be_changed(job_apply_home):
    config.profile_path().write_text("preferences: {hours_per_week: '40'}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="hours_per_week"):
        config.save_bank_answer("hours_per_week", "20")
    assert _hours_on_form(config.Profile.load()) == ["40", "40"]


# What the second review of Dec 31 found asked though the person's own answer covers it
@pytest.mark.parametrize("bank_id, age", [("age_16", 16), ("adult", 18), ("adult_21", 21)])
@pytest.mark.parametrize("label", [
    "Are you currently {n} years of age or older?", "Are you currently {n} or older?", "Are you aged {n} or over?",
    "Are you at least {n} years of age? (Minors must provide a permit)"])
def test_an_age_the_person_answered_goes_to_its_everyday_wordings(label, bank_id, age):
    assert _value(label.format(n=age), _sections(answers=[_own(bank_id, "Yes")])) == "Yes"


@pytest.mark.parametrize("kind, options, picked", [
    ("Full Time", ["Full Time (40 hours)", "Part Time (20 hours)"], "Full Time (40 hours)"),
    ("Part Time", ["Full time (30+ hours/week)", "Part time (less than 30 hours/week)"],
     "Part time (less than 30 hours/week)"),
    ("Full Time", ["Regular Full Time", "Regular Part Time"], "Regular Full Time"),
    ("Full Time", ["Full-Time Regular", "Part-Time Regular", "Seasonal"], "Full-Time Regular"),
    ("Full Time", ["Full Time Only", "Part Time Only", "Both"], "Full Time Only"),
    ("Full Time", ["Full-Time Employee", "Intern"], "Full-Time Employee"),
    ("Part Time", ["Full time hours", "Part time hours"], "Part time hours"),
    ("Full Time", ["I am looking for full-time", "I am looking for part-time"], "I am looking for full-time"),
    ("Part Time", ["Full", "Part"], "Part"),
    ("Either", ["Full Time", "Part Time", "Open to either"], "Open to either"),
    ("Full Time", ["Full Time Regular", "Full Time Temporary", "Part Time"], None),
    ("Full Time", ["Full Time (40 hours, nights)", "Part Time"], None),
    ("Full Time", ["Full Time (weekends)", "Part Time"], None)])
def test_a_kind_of_work_goes_to_its_plain_equivalents_and_no_further(kind, options, picked):
    prof = _sections(answers=[_own("schedule_type", kind)])
    value = _value("What type of employment are you looking for?", prof, options)
    assert (value and autofill.choose_option(value, options)) == picked, value


def test_a_range_of_hours_in_the_profile_is_kept_and_the_question_still_asked(job_apply_home):
    config.profile_path().write_text('preferences:\n  hours_per_week: "25-35"\n', encoding="utf-8")
    assert "hours_per_week" in [q["id"] for q in autofill.common_questions(config.Profile.load())
                                if q["answer"] in (None, "")]
    config.save_bank_answer("hours_per_week", "30")
    prof = config.Profile.load()
    assert prof.get("preferences.hours_per_week") == "25-35"
    assert _value("How many hours per week are you available", prof, kind="text") == "30"


def test_an_empty_answer_takes_no_hours_the_person_wrote_themselves(job_apply_home):
    config.profile_path().write_text("preferences:\n  hours_per_week: 40\n", encoding="utf-8")
    config.save_bank_answer("hours_per_week", "")
    assert config.Profile.load().get("preferences.hours_per_week") == 40


def test_hours_are_kept_where_the_profile_has_no_room_for_them(job_apply_home):
    config.profile_path().write_text("preferences: {remote: true}\n", encoding="utf-8")
    config.save_bank_answer("hours_per_week", "30")
    assert _value("How many hours per week are you available", config.Profile.load(), kind="text") == "30"


def test_a_profile_that_doesnt_read_is_said_plainly_as_hours_are_saved(job_apply_home):
    config.profile_path().write_text("preferences: [\n", encoding="utf-8")
    with pytest.raises(ValueError, match="couldn't be changed"):
        config.save_bank_answer("hours_per_week", "30")


@pytest.mark.parametrize("label", ["Are you 16 years of age (a minor)?", "Are you 16 years old? (Minors only)"])
def test_a_bracket_that_makes_the_age_a_minors_is_asked(label):
    assert _value(label, _sections(answers=[_own(i, "Yes") for i in ("adult", "adult_21", "age_16")])) is None


@pytest.mark.parametrize("options, picked", [
    (["Full Time (50+ hours)", "Part Time"], None), (["Full Time (over 40 hours)", "Part Time"], None),
    (["Full Time (more than 45 hours/week)", "Part Time"], None),
    (["Full Time (more than 30 hours)", "Part Time"], "Full Time (more than 30 hours)"),
    (["Regular Full Time", "FT Temp"], None), (["Regular Full Time", "Limited Term FT"], None),
    (["Full Time", "Full Time Only", "Part Time"], "Full Time")])
def test_full_time_never_takes_longer_hours_and_the_exact_words_win(options, picked):
    value = _value("Type of Employment Desired", _sections(answers=[_own("schedule_type", "Full Time")]), options)
    assert (value and autofill.choose_option(value, options)) == picked, value


@pytest.mark.parametrize("path", ["hourly", "technician"])
def test_the_card_asks_the_rare_ones_and_the_ones_never_seen_last(job_apply_home, path):
    """The card's order and Apply's window's, alone: what no application asked (`seen` 0) comes after what some did,
    but for what hourly forms ask first, and the government's, a board's and Medicare's come last of all. The bank
    and common_questions keep theirs."""
    job_apply_home.mkdir(parents=True, exist_ok=True)
    (job_apply_home / "desk.json").write_text(json.dumps({"setup_path": path}), encoding="utf-8")
    asked = [q for q in autofill.common_questions(config.Profile({"personal": {"first_name": "Sam"}}))
             if not q.get("card_only")]  # (the card's own: the test after this one)
    card = autofill.for_the_card(asked)
    ids = [q["id"] for q in card]
    assert sorted(ids) == sorted(q["id"] for q in asked) and ids != [q["id"] for q in asked]
    rare = {"government_employee", "board_of_directors", "prominent_government_position", "medicare_exclusion"}
    assert set(ids[-4:]) == rare, ids
    first = set(autofill._HOURLY_FIRST) if path == "hourly" else set()
    seen = [q["seen"] for q in card[:-4] if q["id"] not in first]
    never = seen.count(0)
    assert not any(seen[len(seen) - never:]) and bool(never) == (path != "hourly"), seen
    assert ids[0] == ("weekends" if path == "hourly" else "heard_about"), ids


# The questions the card alone asks: what the work is like, and one about a record

CARD_ONLY = ("climb_ladder", "confined_spaces", "work_with_chemicals", "wear_ppe", "cleanroom_attire", "felony")
_FELONY_TR = ("Have you ever been convicted of a felony? *Conviction of a crime does not necessarily bar you from "
              "employment. *")


@pytest.mark.parametrize("path, order", [
    ("technician", CARD_ONLY), ("hourly", ("felony", *CARD_ONLY[:-1])), (None, ("felony", *CARD_ONLY[:-1]))])
def test_the_cards_own_questions_come_after_every_other_and_are_asked_nowhere_else(srv, job_apply_home, path, order):
    """Last on the card, by the kind of work; not in setup's list or counts, nor in what Apply says is left. One the
    person answered is theirs to see and change anywhere."""
    from job_apply.desk import Desk
    (job_apply_home / "desk.json").write_text(json.dumps({"setup_path": path}), encoding="utf-8")
    card = autofill.for_the_card(autofill.common_questions(config.Profile({"personal": {"first_name": "Sam"}})))
    assert tuple(q["id"] for q in card[-len(order):]) == order
    assert all(q.get("card_only") is True for q in card[-len(order):])  # (the page reads it: never asked before Apply)
    assert "ppe_and_cleanroom" not in {q["id"] for q in card}  # (worked out from the two)
    assert all("no_only" not in q for q in card)
    told = srv.common_questions()
    assert not set(CARD_ONLY) & {q["id"] for q in told["questions"]}
    assert srv.setup_status()["common_questions_unanswered"] == told["unanswered"]
    left = Desk(srv).questions_left()
    config.save_bank_answer("climb_ladder", "Yes")
    assert Desk(srv).questions_left() == left
    assert "climb_ladder" in {q["id"] for q in srv.common_questions()["questions"]}
    assert not set(CARD_ONLY) & {*config.SETUP_BASIC, *config.SETUP_BASIC_OTHER}


@pytest.mark.parametrize("bank_id, label", [
    ("climb_ladder", "* Are you able to climb a ladder?:"), ("climb_ladder", "Can you climb ladders?"),
    ("climb_ladder", "Are you physically able to climb up a ladder?*"),
    ("confined_spaces", "* Are you able to work in confined or small spaces?:"),
    ("confined_spaces", "Can you work in confined spaces?"),
    ("confined_spaces", "Are you able to work in small/confined spaces?"),
    ("confined_spaces", "Are you able to work in a confined space?"),
    ("work_with_chemicals", "* Are you able to work around or with chemicals?:"),
    ("work_with_chemicals", "Can you work with or around chemicals?"),
    ("wear_ppe", "Are you able to wear PPE?"), ("wear_ppe", "Can you wear personal protective equipment (PPE)?"),
    ("cleanroom_attire", "Are you able to wear cleanroom attire?"),
    ("cleanroom_attire", "Can you wear a clean room suit?"),
    ("felony", "Have you ever been convicted of a felony?"), ("felony", "Have you been convicted of a felony?*"),
    ("felony", _FELONY_TR),
])
def test_a_card_only_answer_goes_in_the_plain_question(bank_id, label):
    """Yes and No as given, but a Yes to a felony: that one is asked each time. Never in a list that says more, with a
    note, in a box for words, or about someone else or a past job."""
    for said in YES_NO:
        prof = _kept(bank_id, said)
        want = None if (bank_id, said) == ("felony", "Yes") else said
        for kind, options in (("radio_group", YES_NO), ("select", ["Please Select", *YES_NO])):
            ans = _resolve(label, prof, kind, options=options)
            assert (ans and ans.value) == want, (label, said, kind, ans)
            assert ans is None or ans.rule == _rule(bank_id)
        assert _resolve(label, prof, options=["Yes, with training", "No, never, not at all"]) is None
        assert _resolve(label, prof, "textarea") is None
        for section in ("Reference 1", "Emergency contact", "Work Experience 2"):
            assert _resolve(label, prof, section=section) is None, (label, section)
    for said in YES_NO:  # (and by no other answer of theirs)
        others = config.Profile({"answers": [a for a in _all_answered(said).data["answers"] if a["bank"] != bank_id]})
        assert _resolve(label, others) is None, label


def test_ppe_and_cleanroom_attire_together_is_worked_out_from_the_two():
    label = "* Are you able to wear PPE and cleanroom attire?:"

    def said(ppe, suit):
        kept = [{"match": BANK[i]["match"], "answer": v, "bank": i}
                for i, v in (("wear_ppe", ppe), ("cleanroom_attire", suit)) if v]
        ans = _resolve(label, config.Profile({"answers": kept}))
        return ans and ans.value
    assert said("Yes", "Yes") == "Yes"
    assert said("Yes", "No") == said("No", "Yes") == said("No", "No") == said("No", None) == said(None, "No") == "No"
    assert said("Yes", None) is None and said(None, "Yes") is None and said(None, None) is None
    assert _resolve("Can you wear a cleanroom suit and PPE?", _all_answered()).value == "Yes"


@pytest.mark.parametrize("label", [
    "Are you able to climb a ladder up to 20 feet?", "Are you able to climb a ladder while carrying 50 pounds?",
    "Are you able to climb ladders and work at heights?", "Are you able to work at heights?",
    "Are you comfortable climbing a 30-foot ladder?", "Are you willing to climb a ladder?",
    "Are you able to climb a ladder repeatedly throughout a shift?", "Are you unable to climb a ladder?",
    "Do you need help to climb a ladder?", "Are you able to climb stairs and ladders?",
    "Are you able to work in small spaces?", "Are you claustrophobic?",
    "Are you able to work in confined spaces for long periods?",
    "Are you certified to work in confined spaces?", "Are you able to work in permit-required confined spaces?",
    "Are you able to work in confined spaces and at heights?", "Do you have confined space training?",
    "Are you able to work with chemicals?", "Are you able to work around chemicals?",
    "Are you able to work with or around hazardous chemicals?", "Have you worked with or around chemicals?",
    "Are you able to work around or with chemicals and biological agents?", "Are you allergic to any chemicals?",
    "Are you able to wear PPE for 12 hours?", "Are you able to wear PPE, including a respirator?",
    "Are you able to wear a respirator?", "Are you willing to wear PPE at your own expense?",
    "Are you able to wear cleanroom attire for an entire shift?", "Are you able to wear attire?",
    "Are you able to wear cleanroom attire without makeup or perfume?",
    "Are you able to wear PPE or cleanroom attire?", "Are you able to wear PPE, cleanroom attire and steel toes?",
    "Have you ever been convicted of a felony or misdemeanor?", "Have you ever been convicted of a misdemeanor?",
    "Have you ever been convicted of a crime?", "Have you ever been arrested?",
    "Have you ever been convicted of a felony in the last 7 years?",
    "In the last 7 years, have you been convicted of a felony?",
    "Have you ever been charged with or convicted of a felony?", "Do you have any pending felony charges?",
    "Have you ever pled guilty to or been convicted of a felony?",
    "Have you ever been convicted of a felony in Arizona?",
    "Have you ever been convicted of a felony? If yes, explain.",
    "Have you ever been convicted of a felony? Do not include sealed or expunged records.",
    "Have you ever been convicted of a felony? By answering you agree to a background check.",
    "Have you ever been convicted of a felony involving theft, fraud or violence?",
    "Has anyone in your household ever been convicted of a felony?", "Have you never been convicted of a felony?",
    "Has your spouse ever been convicted of a felony?", "Have you not been convicted of a felony?",
    "Are you willing to work flexible work schedule? Overtime? Nights and weekend shifts?",
    "Are you able to pass Background and Drug Screenings?", "Are you able to pass a background check and drug test?",
])
def test_the_cards_own_answers_leave_everything_near_them_to_the_person(label):
    for said in YES_NO:
        for kind in ("radio_group", "select", "text"):
            assert _resolve(label, _all_answered(said), kind) is None, (label, said, kind)


FELONY = "Have you ever been convicted of a felony?"


@pytest.mark.parametrize("bank, card, want", [
    ("Yes", "No", None), ("Yes", "Yes", None), ("No", "Yes", None), (None, "Yes", None), (None, "No", "No"),
    ("No", "No", "No"), ("Yes", None, None)])
def test_a_record_is_never_said_from_memory_but_as_the_no_they_still_say(job_apply_home, bank, card, want):
    """Remembered from a job's card, a felony's Yes went in by itself, and an old No did after they had said Yes."""
    if bank:
        config.save_bank_answer("felony", bank)
    if card:
        config.save_answer(FELONY, card)
    prof = config.Profile({"answers": config.saved_answers()})
    got = _resolve(FELONY, prof, options=["Yes", "No"])
    assert (got and got.value) == want
    if want is None:  # (nor with a mark on it)
        for marked in (f"{FELONY} (Required)", f"*{FELONY}", f"{FELONY} (Yes/No)", f"1. {FELONY}",
                       f"{FELONY} Required"):
            assert _resolve(marked, prof, options=["Yes", "No"]) is None, marked


def test_claude_is_never_told_a_record(job_apply_home):
    from job_apply import server

    config.save_bank_answer("felony", "Yes")
    config.save_answer(f"{FELONY} (Required)", "Yes")
    config.save_answer("Are you willing to relocate?", "No")
    said = json.dumps([server.get_profile()["profile"]["answers"], server.common_questions()])
    assert "relocate" in said and "felony" not in said.lower()


@pytest.mark.parametrize("own, want", [("2 weeks", 14), ("Immediately", 0), ("2020-02-01", 21)])
def test_a_date_box_gets_a_day_never_words_nor_one_gone_by(job_apply_home, own, want):
    from datetime import date, timedelta

    config.save_bank_answer("start_date", "Three weeks after an offer")
    prof = config.Profile({"answers": config.saved_answers(), "preferences": {"earliest_start": own}})
    got = _resolve("Date available to begin work", prof, "text", input_type="date")
    assert got.value == str(date.today() + timedelta(days=want))


@pytest.mark.parametrize("section", ["Screening Questions", "Application Screening", "Physical Requirements",
                                     "Apartment Maintenance Technician", "Shift availability", "Test Technician"])
def test_an_ordinary_heading_is_no_other_days(job_apply_home, section):
    config.save_bank_answer("start_date", "Two weeks after an offer")
    prof = config.Profile({"answers": config.saved_answers()})
    assert _resolve("Available start date", prof, "text", section=section).value == "Two weeks after an offer"


@pytest.mark.parametrize("label", ["Date available", "Date available for work", "Available start date",
                                   "Start date available", "Date available to begin work"])
def test_one_form_gets_one_start_the_profiles_first(job_apply_home, label):
    config.save_bank_answer("start_date", "Immediately")
    prof = config.Profile({"answers": config.saved_answers(), "preferences": {"earliest_start": "2027-03-01"}})
    got = _resolve(label, prof, "text")
    assert got is not None and "Immediately" not in str(got.value) and "2027" in str(got.value), (label, got)


@pytest.mark.parametrize("section", ["Interview", "Phone screen", "Onsite visit", "Drug screen", "Physical exam",
                                     "Housing"])
@pytest.mark.parametrize("label", ["Date available", "Available start date", "Start date available"])
def test_a_bare_date_under_another_days_heading_is_asked(job_apply_home, section, label):
    config.save_bank_answer("start_date", "Two weeks after an offer")
    prof = config.Profile({"answers": config.saved_answers()})
    assert _resolve(label, prof, "text", section=section) is None
    assert _resolve(label, prof, "text").value == "Two weeks after an offer"


@pytest.mark.parametrize("kept, label", [
    ("$900/wk hourly", "Desired hourly rate"), ("$1000 per pay period, hourly", "Desired hourly rate"),
    ("$250 per diem, hourly", "Desired hourly rate"), ("$200 per shift, hourly", "Desired hourly rate"),
    ("$25 per hour", "Desired hourly rate? (Please note: enter your current rate)")])
def test_a_pay_in_another_unit_or_for_another_question_is_asked(job_apply_home, kept, label):
    config.save_bank_answer("desired_pay", kept)
    assert _resolve(label, config.Profile({"answers": config.saved_answers()}), "text") is None


def test_a_us_person_defined_without_citizens_is_asked(job_apply_home):
    prof = config.Profile({"work_authorization": {"us_citizen": True, "authorized_us": True}})
    label = "Are you a U.S. person (defined as a {}permanent resident, refugee, or asylee)?"
    assert _resolve(label.format(""), prof, options=["Yes", "No"]) is None
    for bare in ("Are you a U.S. person (a permanent resident, refugee, or asylee)?",
                 "Are you a U.S. person? (A U.S. person is a lawful permanent resident, refugee or asylee)"):
        assert _resolve(bare, prof, options=["Yes", "No"]) is None, bare
    assert _resolve(label.format("U.S. citizen, "), prof, options=["Yes", "No"]).value == "Yes"


@pytest.mark.parametrize("label", [
    "Are you a U.S. citizen or U.S. person (permanent resident, refugee or asylee)?",
    "Are you a U.S. citizen, or a lawful permanent resident (refugee or asylee)?"])
def test_a_bracket_after_the_citizens_need_not_name_them_again(job_apply_home, label):
    prof = config.Profile({"work_authorization": {"us_citizen": True, "authorized_us": True}})
    assert _resolve(label, prof, options=["Yes", "No"]).value == "Yes"

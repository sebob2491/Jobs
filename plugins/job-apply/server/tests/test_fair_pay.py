"""The pay wanted, from the job's own posting, where the person chose "The fair pay for each job" (fair_pay.py): what it
puts in, in which unit, and, mostly, every question and posting it leaves as they were. Made-up jobs and people only:
the repo is public."""

import json
import time
from datetime import date

import pytest
from conftest import browser_available, open_desk, person_browser, run

from job_apply import autofill, config, fair_pay, pipeline, review_check
from job_apply.tracker import Tracker

FAIR = "The fair pay for each job"
JOB = {"company": "Example Fab", "title": "Equipment Technician", "location": "Chandler, AZ",
       "description": "Fix tools.", "salary": "",
       "pay_min": 25.0, "pay_max": 30.0, "pay_period": "hour", "pay_source": "structured",
       "pay_sure": 1}
YEARLY = {"pay_min": 60_000.0, "pay_max": 70_000.0, "pay_period": "year"}


def prof(answer=FAIR, remembered=(), **prefs) -> config.Profile:
    match = next(q["match"] for q in config.question_bank() if q["id"] == "desired_pay")
    kept = [{"match": match, "answer": answer, "bank": "desired_pay"}] if answer else []
    return config.Profile({"personal": {"first_name": "Sam", "last_name": "Rivera"}, "preferences": prefs,
                           "answers": [*remembered, *kept]})


def given(label="What is your desired salary?", who=None, kind="text", box=None, **job):
    asked = {"id": "b", "label": label, "kind": kind, **(box or {})}
    ans = autofill.resolve_field(asked, who or prof(), {**JOB, **job})
    return None if ans is None else ans.value


@pytest.mark.parametrize("label, job, want", [
    ("What is your desired salary?", {}, "$27.50 per hour"),
    ("Desired Salary*", YEARLY, "$65,000 per year"),
    ("What are your salary expectations for this role?", YEARLY, "$65,000 per year"),
    ("Expected compensation", {"pay_max": 25.0}, "$25 per hour"),
    ("Desired pay", {"pay_max": None}, "$25 per hour"),  # (one figure: as it is)
    # the unit asked, by 2,080 hours, only where the box names it
    ("Desired hourly rate", {}, "$27.50 per hour"),
    ("Desired hourly rate", YEARLY, "$31.25 per hour"),
    ("What is your expected pay rate per hour?", YEARLY, "$31.25 per hour"),
    ("What is your desired annual salary?", {}, "$57,200 per year"),
    ("Desired salary ($/hour)", YEARLY, "$31.25 per hour"),
    ("This is an hourly position. What is your desired compensation for this position?", {}, "$27.50 per hour"),
    ("What is your desired salary/hourly rate?", YEARLY, "$65,000 per year"),
    # a range box: the range
    ("Desired salary range", {}, "$25 - $30 per hour"),
    ("Desired hourly pay range", YEARLY, "$28.85 - $33.65 per hour"),
])
def test_the_plain_question_gets_the_middle_of_the_postings_pay_in_the_unit_asked(label, job, want):
    assert given(label, **job) == want


def test_a_box_for_a_number_gets_one_only_where_its_unit_is_plain():
    number = {"numeric": True}
    assert given("Desired hourly rate", box=number) == "27.50"
    assert given("Desired annual salary", box=number, **YEARLY) == "65000"
    assert given("Desired salary", box=number, **YEARLY) == "65000"
    assert given("Desired salary", box=number) is None  # (27.50 there may be read as a yearly figure)
    assert given("Desired pay", box=number, **YEARLY) is None
    assert given("Desired salary range", box=number, **YEARLY) is None
    assert given("Desired pay", kind="number") is None


@pytest.mark.parametrize("label", [
    "What is your current salary?", "Current hourly rate", "Most recent salary", "What was your last salary?",
    "Previous desired salary", "Ending pay rate", "Salary history", "What did you earn at your last job?",
    "Minimum acceptable salary", "What is the minimum salary you would accept?", "Minimum desired salary",
    "Lowest desired hourly rate", "Maximum desired hourly rate", "What is the least pay you would accept?",
    "Desired overtime rate", "Expected overtime pay", "Desired bonus", "Expected annual bonus",
    "What are your salary and bonus expectations?", "Desired total compensation", "Expected commission",
    "Desired hourly rate for night shift", "Desired monthly salary", "Expected weekly pay",
    "Desired salary for your second choice", "What are your salary expectations and why?",
    "Do your salary expectations fit the posted range?", "Are you comfortable with the salary range?",
    "Is the expected pay of $16 an hour acceptable?", "Desired salary currency", "Desired pay frequency",
    "Your spouse's expected salary", "Reason for your expected salary", "Salary", "Compensation", "Pay type",
])
def test_any_other_question_about_pay_is_left_as_it_was(label):
    before = given(label, prof(answer=None))
    assert before is None and given(label) is None
    assert given(label, prof(desired_salary="$50,000", desired_hourly="$20")) \
        == given(label, prof(None, desired_salary="$50,000", desired_hourly="$20"))


@pytest.mark.parametrize("box", [
    {"section": "Work Experience 1"}, {"section": "Reference 1"}, {"section": "Current compensation"},
    {"sublabel": "Minimum"}, {"sublabel": "Per month"}, {"around": "Your overtime"}, {"above": "Previous pay"},
    {"kind": "select", "options": ["$25 - $30", "$30 - $35"]}, {"kind": "checkbox"}, {"whose": "other"},
    {"unasked": True},  # (the same words as a box the person answered on this job's card: theirs to say)
])
def test_the_plain_words_under_another_pays_heading_are_asked(box):
    assert given("Desired salary", box=box) is None


def test_a_unit_beside_the_box_is_the_one_asked_and_two_that_disagree_are_asked():
    assert given("Desired salary", box={"sublabel": "Per hour"}, **YEARLY) == "$31.25 per hour"
    assert given("Desired hourly rate", box={"sublabel": "Per year"}) is None


@pytest.mark.parametrize("job", [
    {"pay_min": None, "pay_max": None, "pay_period": "", "pay_source": "", "pay_sure": 0},  # (none stated)
    {"pay_source": "text", "pay_sure": 0}, {"pay_source": "estimate"},  # (not read for sure)
    {"pay_min": None},  # ("up to $30")
    {"pay_period": "week", "pay_min": 900.0, "pay_max": 1000.0},
    {"description": "$25 to $30 an hour including tips."}, {"description": "Base pay plus commission."},
    {"description": "Tipped position"}, {"description": "OTE $30"},
    {"title": "Server"}, {"title": "Bartender - Nights"},
    {"pay_min": 12.0, "pay_max": 16.0},  # (its middle under Arizona's minimum wage)
    {"location": "Flagstaff, AZ", "pay_min": 16.0, "pay_max": 18.0},
    {"location": "Seattle, WA", "pay_min": 18.0, "pay_max": 20.0},
    {"location": "", "pay_min": 18.0, "pay_max": 20.0}, {"location": "Remote - AZ", "pay_min": 18.0, "pay_max": 20.0},
])
def test_a_posting_that_doesnt_say_it_for_sure_leaves_the_question_to_the_person(job):
    assert given(**job) is None


def test_a_job_whose_posting_isnt_at_hand_is_asked():
    row = {k: v for k, v in JOB.items() if k != "description"}
    box = {"label": "Desired salary", "kind": "text"}
    assert autofill.resolve_field(box, prof(), row) is None
    assert autofill.resolve_field(box, prof()) is None and autofill.resolve_field(box, prof(), {}) is None


def test_words_that_only_look_like_tips_or_commission_take_nothing_away():
    assert given(description="Contact the Equal Employment Opportunity Commission. Read our safety tips.")
    assert given(title="Server Technician")


def test_never_under_the_least_the_person_would_take():
    assert given(who=prof(f"{FAIR}, never less than $29 per hour")) == "$29 per hour"
    assert given(who=prof(f"{FAIR}, never less than $20 per hour")) == "$27.50 per hour"
    assert given(who=prof(f"{FAIR}, never less than $31 per hour")) is None  # (it pays less: theirs to say)
    assert given("Desired pay range", prof(f"{FAIR}, never less than $29 per hour")) == "$29 - $30 per hour"
    assert given(who=prof(f"{FAIR}, never less than $60,320 per year")) == "$29 per hour"
    assert given(who=prof(f"{FAIR}, never less than what I get now")) is None
    # the profile's lowest pay, where the choice names none; over the range, the profile's figure goes in as before
    assert given("Desired hourly rate", prof(desired_hourly="$29")) == "$29 per hour"
    assert given(who=prof(desired_salary="$60,320")) == "$29 per hour"
    assert given(who=prof(desired_salary="$90,000")) == "$90,000"


def test_the_lowest_wage_rises_with_the_years_the_table_is_behind():
    year = fair_pay.FLOOR.year
    wage = fair_pay.FLOOR.states["AZ"]
    assert fair_pay.lowest_wage("Mesa, Arizona", date(year, 6, 1)) == wage
    assert fair_pay.lowest_wage("Mesa, Arizona", date(year + 1, 1, 1)) > wage * 1.03
    assert fair_pay.lowest_wage("Mesa, AZ; Henderson, NV", date(year, 6, 1)) == wage
    assert fair_pay.lowest_wage("Mesa, AZ; Austin, TX", date(year, 6, 1)) == fair_pay.ELSEWHERE


@pytest.mark.parametrize("label", ["Desired salary", "What is your desired salary/hourly rate?", "Desired hourly rate",
                                   "What is your expected fixed annual salary?", "Target compensation and benefits",
                                   "This is an hourly position. What is your desired compensation?"])
@pytest.mark.parametrize("answer", [FAIR, f"{FAIR}, never less than $18 per hour", FAIR.lower()])
@pytest.mark.parametrize("kind", ["text", "textarea"])
def test_the_choices_own_words_never_go_into_a_box(label, answer, kind):
    assert given(label, prof(answer), kind, pay_sure=0, pay_source="text") is None


def test_it_is_only_ever_the_persons_choice():
    assert given(who=prof(None)) is None
    assert given(who=prof("$28 per hour")) == "$28 per hour"  # ("Always this")
    assert given(who=prof(None, desired_salary="$60,000")) == "$60,000"


def test_a_figure_remembered_from_one_jobs_card_doesnt_take_the_next_jobs_pay():
    """Asked at a job with no pay listed and remembered, it answers the next such job as before, and no job that says
    what it pays."""
    old = [{"match": "^what is your desired salary", "answer": "$21 per hour",
            "question": "What is your desired salary?"}]
    assert given(who=prof(remembered=old)) == "$27.50 per hour"
    assert given(who=prof(remembered=old), pay_sure=0, pay_source="text") == "$21 per hour"


def test_a_figure_already_in_a_saved_draft_is_never_changed():
    box = {"id": "b", "label": "Desired salary", "kind": "text", "value": "$33 per hour"}
    plan = autofill.plan_autofill([box], prof(), JOB, refresh=True)
    assert plan["to_fill"] == [] and plan["already_filled"] == ["b"]


def test_the_choice_is_kept_as_written_and_a_least_with_no_unit_is_turned_away(job_apply_home):
    def kept():
        return next(q["answer"] for q in config.question_bank() if q["id"] == "desired_pay")
    config.save_bank_answer("desired_pay", "the fair pay for each job")
    assert kept() == FAIR
    config.save_bank_answer("desired_pay", f"{FAIR}, never less than $18/hr")
    assert kept() == f"{FAIR}, never less than $18 per hour"
    for bad in (f"{FAIR}, never less than lots", f"{FAIR} and a car"):
        with pytest.raises(ValueError, match="with its unit"):
            config.save_bank_answer("desired_pay", bad)
    assert kept() == f"{FAIR}, never less than $18 per hour"
    config.save_bank_answer("desired_pay", "$28 per hour")
    assert kept() == "$28 per hour"


def test_the_card_offers_it_to_someone_whose_profile_has_a_figure_but_asks_it_nowhere_else(job_apply_home):
    def asked(who):
        return next(q for q in autofill.common_questions(who) if q["id"] == "desired_pay")
    assert asked(prof(None, desired_hourly="$18"))["card_only"] is True
    assert "card_only" not in asked(prof(None))
    config.save_bank_answer("desired_pay", FAIR)
    assert "card_only" not in asked(prof(FAIR, desired_hourly="$18"))


def test_what_went_in_says_the_figure_and_where_it_came_from_and_the_look_holds_nothing_back(tmp_path):
    """From the tracker's own row for the job, as the desk has it at the fill and at the look before a send."""
    tracker = Tracker(tmp_path / "jobs.db")
    row, _ = tracker.upsert({"url": "https://jobs.example.com/1", "company": "Example Fab",
                             "title": "Equipment Technician", "location": "Chandler, AZ", "description": "Fix tools.",
                             "pay_min": 25, "pay_max": 30, "pay_period": "hour", "pay_source": "structured",
                             "pay_sure": True})
    job = tracker.get(row["id"])
    box = {"id": "b", "label": "Desired salary", "kind": "text", "value": "", "required": True}
    plan = autofill.plan_autofill([box], prof(), job)
    filled = [{**f, "from": f["rule"]} for f in plan["to_fill"]]
    assert [f["value"] for f in filled] == ["$27.50 per hour"]
    shown = {"url": "https://jobs.example.com/1", "fields": [{**box, "value": "$27.50 per hour"}]}
    went = pipeline.Run(1, "https://jobs.example.com/1", "Example Fab", "Equipment Technician")
    pipeline._went_in(went, filled, {**shown, "fields": [box]}, shown=shown)
    assert [a["value"] for a in went.went_in.public()["answers"]] == [
        "$27.50 per hour (the middle of the posting's pay, $25 to $30 per hour)"]
    put = {"b": review_check.Put("$27.50 per hour", "$27.50 per hour")}
    for mine in (put, {}):  # (as the desk left it, and read on its own)
        assert list(review_check.boxes(shown, prof(), job, mine=mine)) == []
    for value in ("27.50", "$27.5/hr"):  # (as a site writes it)
        as_shown = {**shown, "fields": [{**box, "value": value}]}
        assert list(review_check.boxes(as_shown, prof(), job, mine={})) == [], value
    for value in ("$99 per hour", "$27.50 per year", "negotiable"):  # (not the desk's: a saved draft's, say)
        other = {**shown, "fields": [{**box, "value": value}]}
        look, = [look for _, look in review_check.boxes(other, prof(), job, mine={})]
        assert look.code == "other_answer" and "the fair pay, from the posting, is" in look.why, value


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_card_opens_on_the_fair_pay_and_keeps_nothing_until_save(srv, job_apply_home):
    from job_apply.desk import Desk
    desk = Desk(srv)
    desk.applier.start = lambda: None
    desk.search.update(status="done", at=time.time())
    posts: list[dict] = []
    row = ".bankq:has([data-pay])"

    async def go():
        await desk.start(port=0, open_browser=False)
        seen = []
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1200, "height": 900})
                page.on("request", lambda r: posts.append(json.loads(r.post_data))
                        if r.url.endswith("/api/bank") else None)
                await open_desk(page, desk, "answers")
                await page.wait_for_selector(row, state="attached")
                await page.evaluate("document.querySelectorAll('#bank-card details').forEach((d) => d.open = true)")
                seen.append(await page.input_value(f"{row} [data-pay=how]"))
                assert posts == []
                await page.fill(f"{row} [data-pay=figure]", "$18/hr")
                await page.click(f"{row} [data-pay=save]")
                await page.wait_for_selector(f"#bank-given {row}", state="attached")
                await page.evaluate("document.querySelectorAll('#bank-card details').forEach((d) => d.open = true)")
                seen.append(await page.input_value(f"{row} [data-pay=figure]"))
                await page.select_option(f"{row} [data-pay=how]", "own")
                seen.append(await page.is_hidden(f"{row} [data-pay-note]"))
                await page.fill(f"{row} [data-pay=figure]", "$28 per hour")
                await page.press(f"{row} [data-pay=figure]", "Enter")
                await page.wait_for_function("""() =>
                    document.querySelector('[data-pay=how]').value === 'own'
                    && document.querySelector('[data-pay=figure]').defaultValue === '$28 per hour'""")
                await browser.close()
                return seen
        finally:
            await desk.stop()
    assert run(go()) == ["fair", "$18 per hour", True]
    assert posts == [{"id": "desired_pay", "answer": f"{FAIR}, never less than $18/hr"},
                     {"id": "desired_pay", "answer": "$28 per hour"}]

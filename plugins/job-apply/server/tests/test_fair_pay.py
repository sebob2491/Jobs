"""The pay wanted, from the job's own posting, where the person chose "The fair pay for each job" (fair_pay.py): what it
puts in, in which unit, and, mostly, every question and posting it leaves as they were. Made-up jobs and people only:
the repo is public."""

import json
import time
from datetime import date

import pytest
from conftest import browser_available, fixture_url, open_desk, person_browser, run

from job_apply import autofill, config, fair_pay, pay, pipeline, review_check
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
    assert given("Desired salary", box=number, **YEARLY) is None  # (its own label names no unit)
    assert given("Desired salary", box={**number, "sublabel": "Per year"}, **YEARLY) is None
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
    assert fair_pay.lowest_wage("Mesa, AZ; Henderson, NV", date(year, 6, 1)) == fair_pay.ELSEWHERE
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
def test_the_card_opens_on_nothing_chosen_keeps_at_save_alone_and_takes_an_answer_away(srv, job_apply_home):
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
                seen.append(await page.inner_text(f"{row} [data-pay=how] option:checked"))
                seen.append("Suggested: " + FAIR in await page.inner_text(f"{row} [data-pay-note]"))
                seen.append(await page.is_hidden(f"{row} [data-pay=save]"))
                await page.select_option(f"{row} [data-pay=how]", "fair")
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
                await page.select_option(f"{row} [data-pay=how]", "")
                await page.click(f"{row} [data-pay=save]")
                await page.wait_for_selector(f"{row}:not([data-pay-kept])", state="attached")
                seen.append(await page.input_value(f"{row} [data-pay=how]"))
                assert next(q.get("answer") for q in config.question_bank() if q["id"] == "desired_pay") in (None, "")
                await browser.close()
                return seen
        finally:
            await desk.stop()
    assert run(go()) == ["", "Choose...", True, True, "$18 per hour", True, ""]
    assert posts == [{"id": "desired_pay", "answer": f"{FAIR}, never less than $18/hr"},
                     {"id": "desired_pay", "answer": "$28 per hour"}, {"id": "desired_pay", "answer": ""}]


def from_text(text, label="What is your desired salary?", **job):
    """The answer where the posting's words alone state the pay, as the tracker keeps what was read."""
    return given(label, **{**pay.fields(pay.parse_pay(text)), "description": text, **job})


@pytest.mark.parametrize("text, want", [
    ("Pay Range: $25.00 - $30.00 per hour", "$27.50 per hour"),
    ("Starting pay: $20 per hour", "$20 per hour"),
    ("Base Salary Range (Arizona): $60,000 - $70,000 per year", "$65,000 per year"),
    ("Arizona Pay Range: $25 - $30 per hour", "$27.50 per hour"),
    ("Pay Range\n$25 - $30 per hour, depending on experience", "$27.50 per hour"),
    ("Pay: $25 - $30 per hour\nWe do great work.\nPay: $25 - $30 per hour", "$27.50 per hour"),
    ("Pay: $25 - $30 per hour\nBenefits include a 401(k) and an annual bonus.", "$27.50 per hour"),
])
def test_one_pay_plainly_labelled_in_the_postings_words_is_used(text, want):
    assert from_text(text) == want


@pytest.mark.parametrize("text", [
    "Pay Range (Arizona): $25.00 - $30.00 per hour\nPay Range (California): $38.00 - $52.00 per hour",
    "Level 1 pay range: $22 - $26 per hour\nLevel 3 pay range: $40 - $55 per hour",
    "Technician I Pay Range: $22 - $26 per hour\nTechnician IV Pay Range: $48 - $60 per hour",
    "Salary Range: $60,000 - $70,000 per year\nSan Francisco Salary Range: $95,000 - $120,000 per year",
    "Hourly rate: $25 - $30 per hour\nSalary: $90,000 - $110,000 per year",
    "California Pay Range: $38 - $52 per hour",
    "Weekend Pay: $40 per hour", "Night Shift Pay: $32 per hour", "Training Pay: $30 per hour",
    "Intern Pay: $30 per hour", "Total compensation: $120,000 - $150,000 per year",
    "Total target compensation: $150,000 - $200,000 per year",
    "Salary: $90,000 - $150,000 per year, including annual bonus",
    "Pay Range: $25 - $35 per hour (includes shift differential)",
    "Pay: $25 - $45 per hour including performance incentives", "Pay: $30 per hour. This includes overtime.",
    "Pay: $30 per hour for nights", "Night shift\nPay: $32 per hour",
])
def test_several_pays_or_one_that_isnt_this_jobs_wage_is_asked(text):
    assert pay.parse_pay(text).sure  # (sure enough for the filter, which goes on as it did)
    assert from_text(text) is None


@pytest.mark.parametrize("description", [
    "Salary includes a 15% annual bonus.", "Pay includes shift differential", "including overtime",
    "Pay Range (Arizona): $25 - $30 per hour\nPay Range (California): $38 - $52 per hour",
    "Total compensation: $25 - $30 per hour", "x" * 20_000,
])
def test_a_figure_from_the_postings_data_is_asked_where_its_words_say_otherwise(description):
    assert given(description=description) is None


@pytest.mark.parametrize("box", [{"sublabel": s} for s in (
    "In thousands", "(K)", "$ / mo", "per pay period", "Fortnightly", "Semi-annual", "Total", "Net", "Night shift",
    "Hourly rate, in cents", "The pay we offer")] + [{"pay_near": "In thousands, e.g. 65"}])
def test_words_beside_the_box_that_arent_its_unit_are_asked(box):
    assert given("Desired salary", box=box, **YEARLY) is None
    assert given("Desired annual salary", box={**box, "numeric": True}, **YEARLY) is None


@pytest.mark.parametrize("location", [
    "Chandler, AZ and 3 more", "Chandler, AZ +2 more", "Chandler, AZ, +1 other location", "Chandler, AZ | Denver",
    "Chandler, AZ / Los Angeles", "Chandler, AZ; Seattle; Boston", "Seattle, Chandler, AZ", "Phoenix, AZ (Hybrid)",
    "Work from home, AZ", "Coconino County, AZ", "2 Locations", "United States", "Nevada, MO",
])
def test_the_states_wage_is_the_floor_only_for_one_place_read_whole(location):
    assert fair_pay.lowest_wage(location, date(fair_pay.FLOOR.year, 6, 1)) == fair_pay.ELSEWHERE
    assert given(location=location, pay_min=16, pay_max=17) is None


@pytest.mark.parametrize("location, wage", [
    ("Chandler, AZ", 15.65), ("US-AZ-Chandler", 15.65), ("AZ", 15.65), ("Chandler, AZ 85224", 15.65),
    ("Chandler, Arizona, United States of America", 15.65), ("Las Vegas, Nevada", 12.00), ("Tucson, AZ, US", 16.00),
    ("Flagstaff, AZ", 19.00),
])
def test_one_place_has_its_own_lowest_wage(location, wage):
    assert fair_pay.lowest_wage(location, date(fair_pay.FLOOR.year, 6, 1)) == wage


@pytest.mark.parametrize("job", [
    {"title": "Part-time Technician"}, {"employment_type": "Part-time"}, {"employment_type": "PART_TIME"},
    {"description": "Part time, 20 hours a week"}, {"title": "Seasonal Technician"}, {"description": "Paid per diem."},
    {"description": "10-month position"}, {"description": "A temporary role."}, {"description": "32-36 hours per week"},
    {"description": "Expected hours: 24 per week"},
])
def test_hour_and_year_arent_turned_into_one_another_for_less_than_a_full_years_work(job):
    assert given("What is your desired annual salary?", **job) is None
    assert given("Desired hourly rate", **{**YEARLY, **job}) is None
    assert given("What is your desired annual salary?", **{**YEARLY, **job}) is None
    assert given("Desired hourly rate", **job) == "$27.50 per hour"
    assert given("Desired hourly rate", prof(desired_salary="$60,320"), **job) is None


def test_full_time_words_change_nothing():
    for said in ("40 hours per week", "6 months of experience", "Hours: 7:00 am - 3:30 pm", "Full-time"):
        assert given("What is your desired annual salary?", description=said) == "$57,200 per year", said


@pytest.mark.parametrize("heading", [
    "Night shift", "Weekend shift", "Alternate position", "Second choice", "On-call", "Contract work", "Part-time",
    "Recruiter use only", "For office use only", "Posted pay range", "To be completed by HR", "Seasonal position"])
@pytest.mark.parametrize("key", ["section", "pay_under"])
def test_a_heading_that_isnt_a_plain_one_is_asked(heading, key):
    assert given("Desired salary", box={key: heading}) is None


@pytest.mark.parametrize("heading", ["Application", "Compensation", "Salary", "Pay", "Preferences", "Job details",
                                     "Position details", "Additional Questions", "General questions",
                                     "Equipment Technician"])
def test_a_plain_heading_or_the_jobs_title_is_filled_under(heading):
    assert given("Desired salary", box={"section": heading, "pay_under": heading}) == "$27.50 per hour"


@pytest.mark.parametrize("label", [
    "What is the target pay range for this position?", "The anticipated pay range for this position",
    "What is the expected pay for this role?", "Expected salary range"])
def test_the_employers_own_range_is_asked(label):
    assert given(label) is None
    assert given("What is your target pay range for this position?") == "$25 - $30 per hour"


def test_a_box_too_short_for_the_words_gets_the_figure_alone_or_is_asked():
    short = {"max_length": 6}
    assert given("Desired annual salary", box=short, **YEARLY) == "65000"
    assert given("Desired hourly rate", box=short) == "27.50"
    assert given("Desired salary", box=short, **YEARLY) is None
    assert given("Desired annual salary", box={"max_length": 4}, **YEARLY) is None
    assert given("Desired hourly pay range", box=short) is None


def test_an_answer_typed_on_this_applications_card_wins_in_it_and_only_in_it(srv, job_apply_home):
    from job_apply.desk import Desk
    label = "What is your desired salary?"
    config.save_bank_answer("desired_pay", FAIR)
    desk = Desk(srv)
    job = srv.add_job(url="https://example.com/c", title="Technician", company="Example Fab")["job"]
    desk.applier.runs[job["id"]] = pipeline.Run(
        job["id"], "Technician", "Example Fab", status="needs_you", need="questions",
        questions=[{"id": "b", "kind": "text", "label": label, "required": True}])
    assert desk.answer(job["id"], [{"label": label, "value": "$33 per hour", "remember": True}]) is None
    who = config.Profile.load()
    assert given(label, who, id=job["id"]) == "$33 per hour"  # (and after a restart: it's in the answers' file)
    assert given(label, who, id=job["id"] + 1) == "$27.50 per hour"


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_words_beside_and_over_a_pay_box_on_a_real_page(srv):
    html = """<h1>Apply</h1><form>
    <label for=a>Desired annual salary</label><input id=a type=number aria-describedby=h><p id=h>In thousands</p>
    <label for=b>Desired hourly rate</label><input id=b type=text placeholder="$ / mo"><br>
    <div><label for=c>Desired salary</label><div><input id=c type=text></div><span>per pay period</span></div>
    <label for=d>Desired hourly rate</label><input id=d type=number placeholder="$ per hour"><br>
    <label for=e>Expected pay</label><input id=e type=text maxlength=6><br>
    <h2>Night shift</h2><label for=f>Desired pay rate</label><input id=f type=text>
    <h2>Compensation</h2><label for=g>Target salary</label><input id=g type=text>
    <button type=submit>Submit</button></form>"""
    run(srv.open_application(url=fixture_url("jsonld_posting.html")))
    page = run(srv.browser.page())
    run(page.set_content(html))
    plan = autofill.plan_autofill(run(srv.inspect_form())["fields"], prof(), JOB)
    assert [(f["label"], f["value"]) for f in plan["to_fill"]] == [
        ("Desired hourly rate", "27.50"), ("Target salary", "$27.50 per hour")]

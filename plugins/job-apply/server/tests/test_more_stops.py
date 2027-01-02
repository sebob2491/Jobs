"""More of what stopped applications for the person: a high school's field of study, an age asked with a list, a
"worked here or a subsidiary?" question, an emailed code not found, and the count on a skills card."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from conftest import browser_available, run
from test_desk_similar_page import LABEL, _card, _stops_state
from test_mail_wait import _waiting

from job_apply import autofill, config, mailbox
from job_apply.config import Profile
from job_apply.desk import Desk
from job_apply.pipeline import MAIL_READ_QUIET, _asks_said

_SCHOOLS = [{"school": "Example State University", "degree": "Bachelor of Science", "major": "Business"},
            {"school": "Example High School", "degree": "High School Diploma"}]


def _prof(answers=None, **more):
    return Profile({"education": {"major": "Business"}, "education_history": _SCHOOLS,
                    "answers": answers or [], **more})


def _box(label, section, kind="text"):
    return {"id": "a", "kind": kind, "label": label, "section": section, "required": True}


def test_a_high_schools_field_of_study_is_remembered_for_high_schools_only(srv, job_apply_home):
    from job_apply.pipeline import Run

    (job_apply_home / "profile.yaml").write_text(
        "education_history:\n- {school: Example State University, degree: Bachelor of Science, major: Business}\n"
        "- {school: Example High School, degree: High School Diploma}\n", encoding="utf-8")
    desk = Desk(srv)
    asked = [_box("Area of Study", "Education 2")]
    job = srv.add_job(url="https://example.com/h", title="Operator", company="Example Market")["job"]
    run = Run(job["id"], "Operator", "Example Market", status="needs_you", need="questions", questions=asked)
    desk.applier.runs[job["id"]] = run
    desk.answer(job["id"], [{"label": "Area of Study", "value": "General Studies", "remember": True}])
    assert [(a["answer"], a.get("study")) for a in config.saved_answers()] == [("General Studies", "high_school")]
    prof = Profile.load()
    other = {"company": "Other Fab"}
    for label, section in (("Major", "Education 2"), ("Field of study", "High School"), ("Area of Study", "GED")):
        got = autofill.resolve_field(_box(label, section), prof, other)
        assert got is not None and got.value == "General Studies", (label, section)
    # never a college's
    for section in ("Education 1", "Education", "College", ""):
        got = autofill.resolve_field(_box("Area of Study", section), prof, other)
        assert got is None or got.value == "Business", (section, got)
    row = config.remembered_answers()[0]
    assert row["question"] == "Area of Study (high school)"


def test_a_college_answer_is_never_a_high_schools(job_apply_home):
    kept = [{"match": "area of study", "question": "Area of Study", "answer": "Physics", "section": ""}]
    for section in ("High School", "Education 2", "Secondary Education"):
        assert autofill.resolve_field(_box("Area of Study", section), _prof(kept), {}) is None, section


def test_the_two_are_kept_side_by_side(job_apply_home):
    config.save_answer("Area of Study", "Physics", "Example Market")
    config.save_answer("Area of Study", "General Studies", "Example Market", study="high_school")
    assert sorted(a["answer"] for a in config.saved_answers()) == ["General Studies", "Physics"]
    ids = [r["id"] for r in config.remembered_answers()]
    assert len(set(ids)) == 2
    config.forget_answer(ids[0])
    assert len(config.saved_answers()) == 1


def _age(options, over_18=None, over_21=None, label="Please indicate your age below", kind="select"):
    facts = {k: v for k, v in (("over_18", over_18), ("over_21", over_21)) if v is not None}
    got = autofill.resolve_field({"id": "a", "kind": kind, "label": label, "options": options, "required": True},
                                 Profile({"work_authorization": facts}), {})
    return got.value if got else None


def test_an_age_list_is_answered_only_where_one_choice_is_certain():
    assert _age(["Under 18", "18 or older"], True) == "18 or older"
    assert _age(["Under 18", "Yes, I am at least 18"], True, label="Please select your age") == "Yes, I am at least 18"
    assert _age(["Under 21", "21+"], True, True, label="Your age", kind="radio_group") == "21+"
    assert _age(["Under 18", "18 or older", "21 or older"], True, True) == "21 or older"
    assert _age(["Under 18", "18 or older", "21 or older"], True) == "18 or older"
    assert _age(["Under 18", "18 or older"], False) == "Under 18"
    assert _age(["18-24", "25-34", "35 or older"], True, True) is None
    assert _age(["Under 18", "18-20", "21 or older"], True) is None
    assert _age(["18 or older", "18-24"], True) == "18 or older"
    assert _age(["Under 40", "40 or older"], True, True) is None
    assert _age(["Under 18", "18 or older"]) is None
    assert _age(["Under 18", "18 or older", "Something else entirely"], True) is None
    assert _age(["Under 18", "18 or older"], True, label="Please indicate your child's age below") is None


def test_a_subsidiaries_question_is_asked_with_no_offered(job_apply_home):
    prof = Profile({"work_history": [{"company": "Acme Widgets", "title": "Operator"}]})
    job = {"company": "Example Market"}
    label = "Have you ever worked for Example Market or any of its subsidiaries/affiliates?"
    field = {"id": "w", "kind": "radio_group", "label": label, "options": ["Yes", "No"], "required": True}
    assert autofill.resolve_field(field, prof, job) is None  # (still asked)
    assert autofill.suggested_no(field, prof, job) == "No"
    assert autofill.suggested_no({**field, "kind": "text", "options": []}, prof, job) == "No"
    # not the plain question, nor a wider one, nor where the profile may name the employer
    for other in ("Have you ever worked for Example Market?",
                  "Have you or a relative ever worked for Example Market or its affiliates?",
                  "Have you ever worked for Example Market, its predecessors or affiliates?",
                  "Have you ever worked for Other Fab or any of its subsidiaries?"):
        assert autofill.suggested_no({**field, "label": other}, prof, job) is None, other
    for companies in (["Example Market"], ["Example Market Distribution"]):
        theirs = Profile({"work_history": [{"company": c} for c in companies]})
        assert autofill.suggested_no(field, theirs, job) is None, companies
    assert autofill.suggested_no(field, Profile({}), job) is None


def test_the_card_carries_the_suggestion(srv, job_apply_home):
    from job_apply.pipeline import Run

    (job_apply_home / "profile.yaml").write_text("work_history:\n- {company: Acme Widgets, title: Operator}\n",
                                              encoding="utf-8")
    desk = Desk(srv)
    job = srv.add_job(url="https://example.com/w", title="Operator", company="Example Market")["job"]
    run = Run(job["id"], "Operator", "Example Market", status="running")
    desk.applier.runs[job["id"]] = run
    label = "Have you ever worked for Example Market or any of its subsidiaries/affiliates?"
    desk.applier._pause(run, "questions", "Answer these.",
                        [{"id": "w", "kind": "radio_group", "label": label, "options": ["Yes", "No"],
                          "required": True}], code="questions")
    assert run.questions[0].get("suggest") == "No"


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_suggested_no_is_chosen_only_on_the_persons_press(srv, job_apply_home, monkeypatch):
    state = _stops_state(similar=False, options=["Select One", "Yes", "No"])
    mine = next(r["run"] for r in state["listings"] if r.get("run") and r["run"]["job_id"] == 1)
    mine["questions"][0]["suggest"] = "No"

    async def go():
        async with _card(srv, monkeypatch, state) as (page, calls):
            box = page.locator(f'form[data-answer="1"] [data-q="{LABEL}"]')
            await page.wait_for_selector("[data-suggest-use]")
            before = await box.input_value()
            await page.click("[data-suggest-use]")
            return before, await box.input_value(), calls["answered"]

    assert run(go()) == ("", "No", [])


def test_a_code_not_found_says_how_often_the_inbox_was_looked_in(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch)
    monkeypatch.setattr(mailbox, "search", lambda *args, **kwargs: None)

    async def peek(page):
        return {"fields": [], "actions": []}, "Enter the code"

    monkeypatch.setattr(a.srv.browser, "peek", peek)
    r.page = SimpleNamespace(is_closed=lambda: False, url="https://example.com/code")
    for _ in range(3):
        r.mail_checked = 0.0
        run(a._look_in_mail(r, None))
    assert r.mail_looks == 3, r.mail_last
    r.paused_at -= MAIL_READ_QUIET + 1
    how, said = a.mail_wait(r)
    at = time.strftime("%H:%M", time.localtime(r.mail_looked))
    assert how == "late"
    assert said.endswith(f" The desk looked in your inbox 3 times, last at {at}, and found no mail from this site's "
                         "known senders."), said
    r.mail_passed.add("unread")  # (a mail of theirs did come: only the looks are said)
    assert a.mail_wait(r)[1].endswith(f" The desk looked in your inbox 3 times, last at {at}.")


def _skills(n):
    return [{"id": f"s{i}", "kind": "select", "label": f"Skill level {i}", "required": True, "skill_row": f"Skill {i}",
             "options": ["Beginner", "Expert"]} for i in range(n)]


def test_a_block_of_skill_rows_is_counted_as_one_question():
    one = {"id": "q", "kind": "text", "label": "Desired salary", "required": True}
    assert _asks_said(_skills(56) + [one]).startswith("2 questions your profile doesn't answer.")
    assert _asks_said(_skills(56)).startswith("1 question your profile doesn't answer.")
    assert _asks_said(_skills(2) + [one]).startswith("3 questions your profile doesn't answer.")  # (too few: no block)


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_page_counts_a_skills_block_as_one_too(srv, job_apply_home, monkeypatch):
    qs = _skills(56)
    r = {"job_id": 7, "company": "Example Market", "need": "questions", "status": "needs_you", "questions": qs,
         "skill_block": {"rows": list(range(56)), "history": []}}

    async def go():
        async with _card(srv, monkeypatch, _stops_state(similar=False)) as (page, _):
            return await page.evaluate("""(r) => {
                const said = turnsSaid([{kind: "questions", time: "questions", r}]);
                renderSheet([r]);
                return [said, $("qsheet-line").textContent];
            }""", r)

    said, line = run(go())
    assert "1 question" in said and "with questions" not in said, said
    assert line.startswith("1 question from 1 job."), line


def test_an_older_answer_under_a_numbered_block_may_be_a_colleges(job_apply_home):
    kept = [{"match": "area of study", "question": "Area of Study", "answer": "Physics", "section": "Education 2"}]
    assert autofill.resolve_field(_box("Area of Study", "Education 2"), _prof(kept), {}) is None


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_the_suggested_no_works_on_the_questions_sheet_too(srv, job_apply_home, monkeypatch):
    r = {"job_id": 7, "company": "Example Market", "need": "questions", "status": "needs_you",
         "questions": [{"id": "w", "kind": "select", "label": "Worked here or a subsidiary?", "required": True,
                        "options": ["Yes", "No"], "suggest": "No"}]}

    async def go():
        async with _card(srv, monkeypatch, _stops_state(similar=False)) as (page, _):
            return await page.evaluate("""(r) => {
                renderSheet([r]);
                const sheet = $("qsheet"), button = sheet.querySelector("[data-suggest-use]");
                button.click();
                return [...sheet.querySelectorAll("[data-q]")].map((x) => x.value);
            }""", r)

    assert run(go()) == ["No"]

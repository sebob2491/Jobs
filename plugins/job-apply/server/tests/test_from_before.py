"""The questions on a waiting job's card that are answered from before (from_before.py), and a way on without a resume:
what the desk marks, says and carries on with. Made-up people and employers only: the repo is public."""

import json

import pytest
import yaml
from conftest import run as run_async
from test_desk import _client
from test_desk_sheet import _ask, _stopped
from test_simple_resume import JOB

from job_apply import config, pipeline
from job_apply.autofill import choose_option, plan_autofill
from job_apply.desk import Desk
from job_apply.pipeline import Applier, Run, question_key

START, WEEKENDS, WELD = "When can you start?", "Are you available to work weekends?", "Years of welding"
NO_RESUME = "You have no resume. Many forms ask for one."


@pytest.fixture
def desk(srv):
    d = Desk(srv)
    d.applier.start = lambda: None
    return d


@pytest.fixture
def no_resume(job_apply_home):
    """The test profile with its resume never given: the template's own line, with no file there."""
    (job_apply_home / "resume.pdf").unlink()
    path = config.profile_path()
    path.write_text(config.set_yaml_value(path.read_text(encoding="utf-8"), ("documents", "resume"), None),
                    encoding="utf-8")
    return job_apply_home


def _pdf(home):
    (home / "resume.pdf").write_bytes(b"%PDF-1.4\n% mine\n")
    path = config.profile_path()
    path.write_text(config.set_yaml_value(path.read_text(encoding="utf-8"), ("documents", "resume"),
                                          str(home / "resume.pdf")), encoding="utf-8")


def _calls(desk, *calls):
    """Each call's answer: (path, body), a GET where the body is None."""
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                h, out = {"x-desk-token": desk.token}, []
                for path, body in calls:
                    r = await (c.get(path, headers=h) if body is None else c.post(path, headers=h, json=body))
                    out.append(r.json())
                return out
        finally:
            await desk.stop()
    return run_async(go())


def _shown(desk, job_id):
    """The job's run as the page's state has it."""
    state = desk.state()
    return next(r["run"] for r in [*state["listings"], *state["others"]] if r["job_id"] == job_id)


def _marked(desk, job_id):
    return [bool(q.get("before")) for q in _shown(desk, job_id)["questions"]]


def _wants_resume(srv, desk, company="Example Fab", asks=(), files=({"label": "Resume/CV*", "kind": "file"},), gaps="",
                  **more):
    """A job the desk's own stop paused for these files."""
    job_id = _stopped(srv, desk, company, [], **more)
    run = desk.applier.runs[job_id]
    run.status = "running"
    assert desk.applier._stop_for_what_is_left(run, gaps, list(asks), list(files))
    return run


# ------------------------------------------------------------------ no resume
def test_apply_is_told_first_that_there_is_no_resume(srv, desk, no_resume):
    url = srv.add_job(url="https://example.com/a", title="FSE", company="Example Fab")["job"]["url"]
    [out] = _calls(desk, ("/api/preflight", {"urls": [url]}))
    assert out["lines"][0] == NO_RESUME and out["no_resume"] == NO_RESUME
    _pdf(no_resume)
    assert NO_RESUME not in desk.preflight([url])
    (no_resume / "resume.pdf").unlink()  # (named, its file gone)
    assert desk.preflight([url])[0] == NO_RESUME


def test_a_card_stopped_for_the_resume_says_how_to_add_one_and_then_that_there_is_one(srv, desk, no_resume):
    alone, asks = _wants_resume(srv, desk), _wants_resume(srv, desk, "Example Litho", asks=[_ask()])
    first = _shown(desk, alone.job_id)
    assert first["reason"] == ("The form wants a file (Resume/CV*) and your profile doesn't have one. Add one here, "
                               "and the job carries on by itself.")
    assert first["no_resume"] == "make" and "wants_resume" not in first
    assert _shown(desk, asks.job_id)["reason"] == (
        "The form wants a file (Resume/CV*) and your profile doesn't have one. It also has 1 question your profile "
        "doesn't answer. Add one here, and answer the rest.")
    _pdf(no_resume)
    now = _shown(desk, asks.job_id)
    assert now["reason"] == ("The form wants a file (Resume/CV*). You have a resume now: press Carry on, and it goes "
                             "in. It also has 1 question your profile doesn't answer.") and "no_resume" not in now


def test_the_desk_offers_to_make_none_where_a_file_of_theirs_is_gone(srv, desk, job_apply_home):
    _pdf(job_apply_home)
    desk.resume_given = True
    (job_apply_home / "resume.pdf").unlink()
    assert _shown(desk, _wants_resume(srv, desk).job_id)["no_resume"] == "pick"
    assert desk.state()["profile"]["can_make_resume"] is False


def test_the_jobs_that_stopped_for_a_resume_carry_on_once_one_is_picked(srv, desk, no_resume):
    config.save_answer(START, "At once")
    alone, answered = _wants_resume(srv, desk), _wants_resume(srv, desk, "Example Litho", asks=[_ask(START)])
    asks = _wants_resume(srv, desk, "Example Optics", asks=[_ask(WELD)])
    [out] = _calls(desk, ("/api/profile/resume", {"name": "mine.pdf", "data": "JVBERi0xLjQKJSBtaW5lCg=="}))
    assert out["carried"] == [alone.job_id, answered.job_id]
    # (only put at the front of the queue: not pressed, so it waits while the queue is paused, and not to be sent)
    assert alone.status == "queued" and not {alone.job_id, answered.job_id} & desk.applier.pressed
    assert not alone.submit and asks.status == "needs_you"


def test_they_carry_on_once_the_desks_own_is_kept_too(srv, desk, no_resume, monkeypatch):
    async def pdf(page):
        return b"%PDF-1.4\n% made\n"
    monkeypatch.setattr("job_apply.render.print_pdf", pdf)
    path = config.profile_path()
    path.write_text(config.set_yaml_value(path.read_text(encoding="utf-8"), ("work_history",), [JOB]), encoding="utf-8")
    alone = _wants_resume(srv, desk)
    [shown] = _calls(desk, ("/api/profile/simple-resume", {}))
    assert alone.status == "needs_you"  # (shown, and nothing kept)
    [kept] = _calls(desk, ("/api/profile/simple-resume", {"keep": shown["seen"]}))
    assert kept == {"ok": True, "carried": [alone.job_id]} and alone.status == "queued"


@pytest.mark.parametrize("held", ["a cover letter too", "a transcript too", "a gap too", "the queue", "a restart",
                                  "a try later", "maybe sent", "pressed before", "looks sent", "a bot check",
                                  "a sign-in"])
def test_a_job_that_waits_for_anything_else_never_carries_on_for_a_resume(srv, desk, no_resume, held):
    resume = {"label": "Resume/CV*", "kind": "file"}
    files = {"a cover letter too": [resume, {"label": "Cover Letter*", "kind": "file"}],
             "a transcript too": [resume, {"label": "Unofficial Transcripts*", "kind": "file"}]}.get(held, [resume])
    run = _wants_resume(srv, desk, files=files, gaps="Add a school." if held == "a gap too" else "")
    other = _wants_resume(srv, desk, "Example Litho")
    for name, value in {"the queue": {"blocking": True}, "a restart": {"left_at_restart": True},
                        "a try later": {"retry_at": 9e9}, "maybe sent": {"maybe_sent": "https://example.com/a"},
                        "pressed before": {"pressed_before": True}, "looks sent": {"looks_sent": "Thank you"},
                        }.get(held, {}).items():
        setattr(run, name, value)
    if held in ("a bot check", "a sign-in"):
        desk.applier._pause(run, held[2:].replace(" ", "_").replace("-", "_"), "Yours.", code="bot_check")
    # (nor is it said to, on its card)
    assert pipeline.ADD_RESUME not in _shown(desk, run.job_id)["reason"]
    assert pipeline.ADD_RESUME in _shown(desk, other.job_id)["reason"]
    _pdf(no_resume)
    assert desk.carry_on_answered() == [other.job_id] and run.status == "needs_you"


def test_the_log_never_says_that_a_job_skipped_meanwhile_carries_on(srv, desk, no_resume):
    run = _wants_resume(srv, desk)
    srv.tracker().update(run.job_id, status="skipped")
    _pdf(no_resume)
    assert desk.carry_on_answered() == [] and not any("so it carries on" in str(line) for line in run.log)


# ------------------------------------------------------------------ asked again
def test_a_question_answered_from_before_is_marked_counted_out_and_never_said_in_the_state(srv, desk):
    job_id = _stopped(srv, desk, "Example Fab", [_ask(START), _ask(WEEKENDS, ["Yes", "No"]), _ask(WELD)])
    run = desk.applier.runs[job_id]
    desk.applier._pause(run, "questions", "", run.questions, code="questions")
    run.status = "running"
    desk.applier._stop_for_what_is_left(run, "", run.questions, [])
    assert _shown(desk, job_id)["reason"].startswith("3 questions your profile doesn't answer. Answer them here")
    config.save_answer(START, "The first of May")
    config.save_answer(WEEKENDS, "Yes")
    now = _shown(desk, job_id)
    assert _marked(desk, job_id) == [True, True, False] and [q.get("given") for q in now["questions"]][:2] == [True] * 2
    assert now["reason"] == ("1 question your profile doesn't answer. Answer it here: the desk fills it in, and "
                             "remembers it for next time unless you untick that.")
    assert "The first of May" not in json.dumps(desk.state())
    [out] = _calls(desk, (f"/api/before?job_id={job_id}", None))
    assert out["answers"] == [{"i": 0, "label": START, "answer": "The first of May"},
                              {"i": 1, "label": WEEKENDS, "answer": "Yes"}]


def test_a_card_stopped_for_something_else_marks_its_answered_questions_too(srv, desk):
    config.save_answer(START, "At once")
    run = _wants_resume(srv, desk, asks=[_ask(START), _ask(WELD)],
                        files=[{"label": "Please upload a writing sample.*", "kind": "file"}])
    assert _marked(desk, run.job_id) == [True, False]
    assert _shown(desk, run.job_id)["reason"].endswith(" It also has 1 question your profile doesn't answer.")


YES_NO = ["Yes", "No"]


@pytest.mark.parametrize("kind, answer, q", [
    ("other choices", "At once", _ask(START, ["In two weeks", "In a month"])),
    ("its choices not read", "At once", _ask(START, kind="combobox")),
    ("another person's", "480-555-0177", _ask("Phone number", section="Emergency Contact")),
    ("a follow-up", "Because", _ask("If yes, please explain")),
    ("one job's number", "12345", _ask("Requisition number")),
    ("an ID", "A1234567", _ask("Passport number")),
    ("an ID here", "40213", _ask("Employee ID", own_id=True)),
    ("a consent", "No", _ask("Do you consent to a talent community?", YES_NO)),
    ("an agreement", "Yes", _ask("I agree to binding arbitration", YES_NO)),
    ("words it agrees to", "Yes", _ask("Acknowledgment", YES_NO, about="You waive a jury trial")),
    ("a security question", "Rex", _ask("What was your first pet's name?", account=True)),
    ("one past job's", "2021", _ask(START, one_entrys=True)),
    ("one of several", "At once", _ask(START, twin=True)),
    ("turned down", "At once", _ask(START, error="didn't take")),
    ("a skill's", "Expert", _ask("Type", ["Expert"], skill_row="Welding")),
])
def test_what_must_still_be_asked_is_asked(srv, desk, kind, answer, q):
    """A remembered answer beside one that does answer (so that the mark itself is there)."""
    config.save_answer(WEEKENDS, "Yes")
    config.save_answer(q["label"], answer)
    job_id = _stopped(srv, desk, "Example Fab", [_ask(WEEKENDS, YES_NO), q])
    assert _marked(desk, job_id) == [True, False], kind


def test_an_answer_about_one_employer_is_asked_at_another(srv, desk):
    where = "Can you work the hours listed in this posting?"
    config.save_answer(where, "Yes", "Example Litho")
    here = _stopped(srv, desk, "Example Litho", [_ask(where, YES_NO)])
    there = _stopped(srv, desk, "Example Fab", [_ask(where, YES_NO)])
    assert _marked(desk, here) == [True] and _marked(desk, there) == [False]


def test_an_answer_for_one_application_is_asked_in_the_next(srv, desk):
    first = _stopped(srv, desk, "Example Litho", [_ask(WELD), _ask(START)])
    second = _stopped(srv, desk, "Example Fab", [_ask(WELD), _ask(START)])
    desk.applier.runs[first].once[question_key(WELD)] = "4"
    assert _marked(desk, first) == [True, False] and _marked(desk, second) == [False, False]


@pytest.mark.parametrize("q, answer", [
    (_ask(START), "The first of May"), (_ask(WEEKENDS, ["Yes, any", "No"]), "Yes"),
    (_ask("How many years of retail experience do you have?", ["None", "1 to 3", "More than 3"]), "1 to 3")])
def test_the_answer_shown_is_the_one_the_fill_puts_in(srv, desk, q, answer):
    config.save_answer(q["label"], answer)
    job_id = _stopped(srv, desk, "Example Fab", [q])
    [out] = _calls(desk, (f"/api/before?job_id={job_id}", None))
    [fill] = plan_autofill([q], config.Profile.load(), {"company": "Example Fab"})["to_fill"]
    went = choose_option(fill["value"], q["options"]) if q.get("options") else fill["value"]
    assert [a["answer"] for a in out["answers"]] == [went]


def _filled_then_stopped(desk, run, asks, filled_with=None):
    """A pass that filled its page with the answers as they were (`filled_with`: now), then stopped for these."""
    run.status, run.filled_with = "running", filled_with or config.answers_key()
    desk.applier._stop_for_what_is_left(run, "", asks, [])
    if (stopped := getattr(desk.applier, "stopped", None)) is not None:
        stopped(run)


def test_a_job_whose_answers_came_while_it_was_being_filled_carries_on_once(srv, desk):
    run = desk.applier.runs[_stopped(srv, desk, "Example Fab", [])]
    before = config.answers_key()
    config.save_answer(START, "At once")
    _filled_then_stopped(desk, run, [_ask(START)], before)
    assert run.status == "queued" and run.job_id not in desk.applier.pressed
    # (filled again with that answer there, and asked for it all the same: theirs, on the card and on the sheet)
    _filled_then_stopped(desk, run, [_ask(START)])
    shown = _shown(desk, run.job_id)["questions"][0]
    assert run.status == "needs_you" and "before" not in shown and "given" not in shown
    # (nor twice on one answer, whatever else changed meanwhile)
    _filled_then_stopped(desk, run, [_ask(START)], before)
    assert run.status == "needs_you"
    config.save_answer(START, "In a week")
    assert _marked(desk, run.job_id) == [True]


@pytest.mark.parametrize("more", [{"blocking": True}, {"left_at_restart": True},
                                  {"maybe_sent": "https://example.com/a"}, {"led_off": True}])
def test_one_held_for_something_else_waits_all_the_same(srv, desk, more):
    """(one that may have been sent too: the next step is the person's to take)"""
    run = desk.applier.runs[_stopped(srv, desk, "Example Fab", [_ask(START)])]
    config.save_answer(START, "At once")
    for name, value in more.items():
        setattr(run, name, value)
    desk.applier.stopped(run)
    assert run.status == "needs_you"
    assert desk.carry_on_answered() == [] and run.status == "needs_you"


def test_one_whose_page_never_takes_the_answer_isnt_sent_round_for_another_question(srv, desk):
    """Each answer saved elsewhere sent it on again, to stop on the same question."""
    config.save_answer(START, "At once")
    run = desk.applier.runs[_stopped(srv, desk, "Example Fab", [])]
    for n in range(2):
        _filled_then_stopped(desk, run, [_ask(START)])
        config.save_answer(f"Question {n} of another job", "Yes")
        assert desk.carry_on_answered() == [] and run.status == "needs_you"


@pytest.mark.parametrize("answer, takes", [
    ("The first of May", {"input_type": "date"}), ("The first of May", {"date": "dd/mm/yyyy"}),
    ("2027-05-01", {"date": "dd/mm/yyyy"}), ("2027-05-01", {"input_type": "date"})])
def test_a_date_box_shows_what_goes_in_it_or_is_asked(srv, desk, answer, takes):
    """A date picker takes a day: the card showed the words as they were kept, and the fill put in another thing, or
    nothing."""
    box = {"id": "a1", "required": True, "kind": "text", "label": START, **takes}
    [asked] = plan_autofill([box], config.Profile.load(), {"company": "Example Fab"})["needs_input"]
    job_id = _stopped(srv, desk, "Example Fab", [asked])
    config.save_answer(START, answer)
    [out] = _calls(desk, (f"/api/before?job_id={job_id}", None))
    plan = plan_autofill([box], config.Profile.load(), {"company": "Example Fab"})
    assert [a["answer"] for a in out["answers"]] == [f["value"] for f in plan["to_fill"]]


def test_an_answer_from_before_changed_on_the_card_goes_in_this_application(srv, desk):
    """The common question's answer would still come first: the one they gave here is what goes in."""
    bank = next(q for q in config.question_bank() if q["id"] == "weekends")
    config.save_bank_answer(bank["id"], "Yes")
    job_id = _stopped(srv, desk, "Example Fab", [_ask(WEEKENDS, YES_NO), _ask(WELD)])
    assert _marked(desk, job_id) == [True, False]
    desk.answer(job_id, [{"label": WEEKENDS, "value": "No", "remember": True}, {"label": WELD, "value": "3"}])
    assert desk.applier.runs[job_id].once.get(question_key(WEEKENDS)) == "No"


def test_the_applier_alone_still_stops_for_a_missing_resume(srv, no_resume):
    """(the live check's, with no desk beside it)"""
    run = Run(1)
    assert Applier(srv)._stop_for_what_is_left(run, "", [], [{"label": "Resume", "section": "Resume/CV"}])
    assert run.need == "stuck" and run.code == "profile_gap" and "Add one here" in run.reason
    assert yaml.safe_load(config.profile_path().read_text(encoding="utf-8"))["documents"]["resume"] is None

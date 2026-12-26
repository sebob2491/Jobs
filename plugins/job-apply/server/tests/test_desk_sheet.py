"""Waiting jobs carry on by themselves once every question they asked is answered (Desk.carry_on_answered), and the
Questions sheet (/api/sheet, similar.sheet_key). Made-up people and employers only: the repo is public."""

import pytest
from conftest import run as run_async
from test_desk import _client

from job_apply import config
from job_apply.autofill import resolve_field
from job_apply.desk import Desk
from job_apply.pipeline import Run, question_key

HEARD = "When can you start?"  # (a common question the test profile leaves to the person)


def _ask(label=HEARD, options=None, **more):
    q = {"label": label, "kind": "combobox" if options else "text", "required": True, "id": label[:6], **more}
    if options:
        q["options"] = options
    return q


def _stopped(srv, desk, company, questions, code="questions", **more):
    job = srv.add_job(url=f"https://example.com/{company.replace(' ', '-')}", title="FSE", company=company)["job"]
    desk.applier.runs[job["id"]] = Run(job["id"], "FSE", company, status="needs_you", need="questions", code=code,
                                       questions=questions, paused_at=1000.0 + job["id"], **more)
    return job["id"]


@pytest.fixture
def desk(srv):
    d = Desk(srv)
    d.applier.start = lambda: None
    return d


def test_an_answer_remembered_on_one_card_carries_on_the_jobs_waiting_on_the_same_question(srv, desk):
    heard = _ask()
    a = _stopped(srv, desk, "Acme", [heard])
    b = _stopped(srv, desk, "Example Fab", [heard])
    refused = _stopped(srv, desk, "Example Litho", [heard], code="box_refused_answer")
    more = _stopped(srv, desk, "Example Foundry", [heard, _ask("Name your favorite etching tool brand")])
    assert desk.carry_on_answered() == []  # (nothing answered yet)
    desk.answer(a, [{"label": HEARD, "value": "Two weeks after an offer", "remember": True}])
    assert desk.last_carried == [b]
    assert desk.applier.runs[b].status == "queued" and desk.applier.tasks[0] == ("apply", b)
    assert b not in desk.applier.pressed and a in desk.applier.pressed
    for waiting in (refused, more):
        assert desk.applier.runs[waiting].status == "needs_you"


def test_a_job_holding_the_queue_or_waiting_to_try_again_is_left_alone(srv, desk):
    held = _stopped(srv, desk, "Acme", [_ask()], blocking=True)
    later = _stopped(srv, desk, "Example Fab", [_ask()], retry_at=9e9)
    restarted = _stopped(srv, desk, "Example Litho", [_ask()], left_at_restart=True)
    config.save_answer(HEARD, "Two weeks after an offer")
    assert desk.carry_on_answered() == []
    assert {desk.applier.runs[j].status for j in (held, later, restarted)} == {"needs_you"}


def test_a_common_question_answered_on_the_bank_carries_on_its_job_and_a_fact_the_relatives_one(srv, desk):
    heard = _ask()
    micron = _ask("Do you have any relatives currently employed by Micron?", ["Yes", "No"], id="rel1")
    pwc = _ask("Do you have any relatives currently employed by PwC?", ["Yes", "No"], id="rel2")
    bank_job = _stopped(srv, desk, "Acme", [heard])
    at_micron = _stopped(srv, desk, "Micron", [micron])
    at_pwc = _stopped(srv, desk, "Micron Two", [pwc])

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                h = {"x-desk-token": desk.token}
                first = (await c.post("/api/bank", headers=h,
                                      json={"id": "start_date", "answer": "Two weeks after an offer"})).json()
                config.save_profile_fact("background.relatives_at_employer", None)
                fact = (await c.post("/api/profile/fact", headers=h,
                                     json={"key": "background.relatives_at_employer", "answer": "No"})).json()
                return first, fact
        finally:
            await desk.stop()

    first, fact = run_async(go())
    assert first["carried"] == [bank_job] and fact["carried"] == [at_micron]
    assert desk.applier.runs[at_pwc].status == "needs_you"


@pytest.mark.parametrize("kind,over,sent", [
    ("checkbox_group", {"above": "By ticking Yes you agree to binding arbitration."}, False),
    ("radio", {"around": "I agree to binding arbitration of any dispute."}, False),
    ("checkbox_group", {}, True), ("radio", {}, True)])
def test_a_question_whose_remembered_answer_the_fill_withholds_is_not_answered(srv, desk, kind, over, sent):
    """What stands over its ticks came with the question and was dropped: the sheet left it out as answered, and the
    job went on again and again to the same stop."""
    asked = _ask("Dispute program", ["Yes", "No"], kind=kind, **over)
    config.save_answer("Dispute program", "Yes", "Example Litho")
    job = _stopped(srv, desk, "Acme", [asked])
    waiting, prof = desk.applier.runs[job], config.Profile.load()
    assert desk._answered(waiting, asked, prof, {}) is sent
    assert (resolve_field(asked, prof) is not None) is sent
    assert desk.carry_on_answered() == ([job] if sent else [])


def test_the_recheck_sends_a_job_on_once_a_stop_and_never_while_updating(srv, desk):
    heard = _ask()
    job = _stopped(srv, desk, "Acme", [heard], once={question_key(HEARD): "Two weeks after an offer"})
    desk.applier.updating = True
    assert desk.carry_on_answered() == []
    desk.applier.updating = False
    assert desk.carry_on_answered() == [job]
    run = desk.applier.runs[job]
    assert run.rechecked == run.paused_at
    # stopped again on the same questions, the same stop: it waits for the person
    run.status, run.need, run.code, run.questions = "needs_you", "questions", "questions", [heard]
    assert desk.carry_on_answered() == []
    run.paused_at += 5  # (a new stop)
    assert desk.carry_on_answered() == [job]
    assert "rechecked" not in run.public()


@pytest.mark.parametrize("more", [{"error": "refused"}, {"account": True}, {"about": True}, {"employer_id": True}])
def test_a_card_with_a_question_that_is_the_persons_alone_is_never_carried_on(srv, desk, more):
    job = _stopped(srv, desk, "Acme", [_ask(**more)], once={question_key(HEARD): "Two weeks after an offer"})
    assert desk.carry_on_answered() == []
    assert desk.applier.runs[job].status == "needs_you"


# ------------------------------------------------------------------ the sheet
CHOICES = ["Company website", "LinkedIn", "Other"]
STARTS = ["Right away", "In two weeks", "Other"]


def test_sheet_key_is_shared_by_the_same_words_and_choices_and_by_nothing_the_person_keeps_to_one_employer():
    from job_apply.similar import sheet_key

    heard = {"label": HEARD, "kind": "combobox", "options": STARTS}
    again = {"label": " when can  you start? ", "kind": "radio_group",
             "options": ["other", "RIGHT AWAY", "In two  weeks"]}
    assert sheet_key(heard, "Acme") is not None and sheet_key(heard, "Acme") == sheet_key(again, "Example Fab")
    assert sheet_key({**heard, "options": [*STARTS, "In a month"]}, "Acme") != sheet_key(heard, "Acme")
    assert sheet_key({"label": HEARD, "kind": "text"}, "Acme") != sheet_key(heard, "Acme")
    never = [
        # (how they heard: its remembered answer is the fill's at the employer it was given for alone)
        {"label": "How did you hear about us?", "kind": "combobox", "options": CHOICES},
        {"label": "Employee ID", "kind": "text"},
        {"label": "Mother's maiden name", "kind": "text", "account": True},
        {"label": "I agree to the terms", "kind": "checkbox"},
        {"label": "What is your gender?", "kind": "combobox", "options": ["Male", "Female"]},
        {"label": "What is your desired salary?", "kind": "text"},
        {"label": "Have you ever been convicted of a felony?", "kind": "radio_group", "options": ["Yes", "No"]},
        {"label": "Citizenship Status", "kind": "combobox", "options": ["Citizen", "Permanent Resident"]},
        {"label": "Have you worked for Micron before?", "kind": "radio_group", "options": ["Yes", "No"]},
        {"label": "Do you agree to the terms described above?", "kind": "radio_group", "options": ["Yes", "No"]},
        {**heard, "error": "refused"},
        {**heard, "about": True}, {**heard, "employer_id": True}, {**heard, "unmatched": "x"},
        {"label": "Tools | Which do you use?", "kind": "text"}, {"label": "", "kind": "text"},
        {"label": "Interests", "kind": "checkbox_group", "options": ["a", "b"]},
        {"label": "Date", "kind": "text", "role": "spinbutton", "sublabel": "Month"},
    ]
    for q in never:
        assert sheet_key(q, "Micron") is None, q
    assert sheet_key({"label": "Would you work at Acme again?", "kind": "radio_group", "options": ["Yes", "No"]},
                     "Acme") is None  # (it names this employer)
    assert sheet_key({"label": "Where did you see this job?", "kind": "combobox", "options": ["Acme site", "Other"]},
                     "Acme") is None  # (a choice names this employer)


def _post(desk, path, body, keyed=True):
    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with _client(desk) as c:
                r = await c.post(path, headers={"x-desk-token": desk.token} if keyed else {}, json=body)
                return r.status_code, r.json()
        finally:
            await desk.stop()
    return run_async(go())


def test_the_sheet_remembers_a_merged_answer_once_and_sends_on_each_job_it_finishes(srv, desk):
    heard = _ask(HEARD, STARTS)
    other = _ask("Name your favorite etching tool brand")
    a = _stopped(srv, desk, "Acme", [heard])
    b = _stopped(srv, desk, "Example Fab", [heard])
    c = _stopped(srv, desk, "Example Litho", [heard, other])
    gone = _stopped(srv, desk, "Example Optics", [heard])
    desk.applier.runs[gone].status = "queued"
    items = [{"job_id": j, "label": HEARD, "value": "In two weeks", "remember": True}
             for j in (a, b, c, gone)]
    status, out = _post(desk, "/api/sheet", {"answers": items})
    assert status == 200 and out["ok"] and out["sent"] == [a, b]
    assert out["problems"] == ["That job isn't waiting for answers any more."]
    assert [e["answer"] for e in config.saved_answers()] == ["In two weeks"]  # (once)
    assert desk.applier.runs[a].status == "queued" and a in desk.applier.pressed
    assert desk.applier.runs[c].status == "needs_you"
    def shown(job_id):
        return next(r["run"] for r in desk.state()["listings"] if r["job_id"] == job_id)

    # (its remembered answer, which the fill gives there, shows as given: its row isn't asked again)
    assert [(q["label"], q.get("given")) for q in shown(c)["questions"]] == [
        (HEARD, True), ("Name your favorite etching tool brand", None)]
    # the answer on a card for this application only shows as given (and never its value)
    desk.applier.runs[c].once[question_key("Name your favorite etching tool brand")] = "Lam"
    assert [q.get("given") for q in shown(c)["questions"]] == [True, True]
    assert "Lam" not in str(shown(c)["questions"])  # (the question never carries it; Run.once is public() as before)
    assert len({q["sheet"] for q in shown(c)["questions"]}) == 2 and shown(c)["questions"][0]["sheet"]


def test_the_sheet_refuses_without_the_pages_key_and_a_stale_job_alone(srv, desk):
    heard = _ask(HEARD, STARTS)
    a = _stopped(srv, desk, "Acme", [heard])
    item = {"job_id": a, "label": HEARD, "value": "Other", "remember": True}
    status, _ = _post(desk, "/api/sheet", {"answers": [item]}, keyed=False)
    assert status in (401, 403) and desk.applier.runs[a].status == "needs_you" and config.saved_answers() == []
    status, out = _post(desk, "/api/sheet", {"answers": [{**item, "label": "Something else"}]})
    assert status == 200 and out["sent"] == [] and out["problems"]
    assert _post(desk, "/api/sheet", {"answers": [{"job_id": "x"}]})[0] == 400


def test_an_employee_id_answered_on_the_sheet_is_kept_for_that_employer_alone(srv, desk):
    ident = _ask("Acme Employee ID", employer_id=True, own_id=True, required=False)
    a = _stopped(srv, desk, "Acme", [ident])
    status, out = _post(desk, "/api/sheet", {"answers": [
        {"job_id": a, "label": "Acme Employee ID", "value": "EX-000111", "remember": True}]})
    assert status == 200 and out["sent"] == [a]
    saved = config.saved_answers()
    assert len(saved) == 1 and saved[0].get("at") == "Acme"


# ------------------------------------------------------------------ what the sheet never merges (the review of A2)
YES_NO = ["Yes", "No"]
ONE_EMPLOYER_OR_JOB = [
    # (common questions, whose bank entry once let them merge: each asks about this employer or this job)
    "Have you ever been terminated from employment with this company?",
    "Have you ever been discharged or asked to resign from a position with our organization?",
    "Can you perform the essential functions of this job with or without reasonable accommodation?",
    "When are you available to start in this role?",
    "What is your desired start date for this position?",
    "Are you willing to relocate to this location?",
    # (and others, about one job, its place, or a question before them)
    "Are you legally authorized to work in the country where the job is located?",
    "Do you meet the minimum qualifications for the position?",
    "Which location are you applying for?",
    "Requisition number",
    "Do you know anyone who works at the hiring company?",
    "If yes, please explain",
    "Social Security Number",
]


@pytest.mark.parametrize("label", ONE_EMPLOYER_OR_JOB)
def test_the_sheet_never_merges_a_question_about_one_employer_or_one_job(label):
    from job_apply.similar import sheet_key

    for q in ({"label": label, "kind": "radio_group", "options": YES_NO}, {"label": label, "kind": "text"}):
        assert sheet_key(q, "Acme") is None, q


def test_the_sheet_keeps_apart_what_its_place_on_the_form_or_its_box_tells_apart():
    from job_apply.similar import sheet_key

    def key(**q):
        return sheet_key({"kind": "text", **q}, "Acme")

    # (a name under Emergency contact is not one under Reference 2; a sub-label is part of the question)
    assert key(label="Name", section="Emergency contact") is not None
    assert key(label="Name", section="Emergency contact") != key(label="Name", section="Reference 2")
    assert key(label="Name", section="Emergency contact") == key(label="Name", section=" emergency  CONTACT ")
    assert key(label="Start", sublabel="Day") != key(label="Start", sublabel="Hour")
    # (a tick box is its own kind of box: its answer is a tick, not words)
    assert key(label="Do you have a valid driver's license?", kind="checkbox") is not None
    assert key(label="Do you have a valid driver's license?", kind="checkbox") != key(
        label="Do you have a valid driver's license?")
    # (a group's questions are a country's own: never merged)
    for country in ("Canada", "United States"):
        assert sheet_key({"label": "Are you legally authorized to work?", "kind": "radio_group", "options": YES_NO,
                          "group": country}, "Acme") is None


MERGED_HERE = [
    ("How did you hear about us?", CHOICES),
    ("How did you hear about our company?", CHOICES),
    ("How did you hear about this position?", CHOICES),
    ("When can you start?", None),
    ("Are you willing to relocate?", YES_NO),
    ("Have you ever been terminated from employment?", YES_NO),
    ("Do you have a valid driver's license?", YES_NO),
    ("Do you speak Spanish?", YES_NO),
    ("Are you willing to work overtime?", YES_NO),
    ("Have you worked in a cleanroom?", YES_NO),
    ("Do you have a security clearance?", YES_NO),
    ("Name", None),
    *[(label, YES_NO) for label in ONE_EMPLOYER_OR_JOB],
]


@pytest.mark.parametrize("label,options", MERGED_HERE)
def test_every_question_the_sheet_merges_is_one_the_fill_carries_to_the_other_employer(label, options,
                                                                                         job_apply_home):
    """The sheet must never merge what the fill would refuse to carry: an answer remembered at Acme (as a card or the
    sheet remembers it) is the very answer autofill.resolve_field gives at Example Fab for each merged pair asked at
    both (the profile answering neither)."""
    import yaml

    from job_apply import autofill
    from job_apply.similar import sheet_key

    path = job_apply_home / "profile.yaml"
    mine = yaml.safe_load(path.read_text(encoding="utf-8"))
    (mine.get("preferences") or {}).pop("how_did_you_hear", None)  # (so how they heard is asked)
    path.write_text(yaml.safe_dump(mine), encoding="utf-8")
    q = {"label": label, "kind": "radio_group" if options else "text", **({"options": options} if options else {})}
    if sheet_key(q, "Acme") is None or sheet_key(q, "Acme") != sheet_key(q, "Example Fab"):
        return  # (shown for each job alone)
    prof = config.Profile.load()
    if any(autofill.resolve_field(q, prof, {"company": c}) is not None for c in ("Acme", "Example Fab")):
        return  # (the profile answers it: not on either card)
    value = options[-1] if options else "Two weeks after an offer"
    kept = autofill.answer_to_remember(label, value, "Acme")
    assert kept is not None
    config.save_answer(label, kept, "Acme")
    prof = config.Profile.load()
    here = autofill.resolve_field(q, prof, {"company": "Acme"})
    there = autofill.resolve_field(q, prof, {"company": "Example Fab"})
    assert here is not None and there is not None, label
    if options:
        assert autofill.choose_option(there.value, options) == autofill.choose_option(here.value, options), label
    else:
        assert there.value == here.value, label


@pytest.mark.parametrize("code", ["box_refused_answer", "box_not_filled", "review_errors", "profile_gap",
                                  "security_questions", "screening", "agreement_theirs", "bot_check"])
def test_the_recheck_never_sends_on_a_job_stopped_for_anything_but_its_questions(srv, desk, code):
    from job_apply.pipeline import STOP_CODES

    assert code in STOP_CODES
    job = _stopped(srv, desk, "Acme", [_ask()], code=code, once={question_key(HEARD): "Two weeks after an offer"})
    assert desk.carry_on_answered() == []
    assert desk.applier.runs[job].status == "needs_you" and not desk.applier.tasks


SECURITY = [{"label": "Security question 1", "kind": "text", "required": True, "account": True, "section": "Account",
             "id": "s1"},
            {"label": "Security question 2", "kind": "text", "required": True, "account": True, "section": "Account",
             "id": "s2"}]


def test_security_answers_given_on_one_save_of_the_sheet_stay_for_the_next(srv, desk):
    """(the review's 3) A first save answers the job's security questions alone, a second its other question: the
    security answers are kept for that form (never remembered, never in the state), and the job goes on."""
    from job_apply.pipeline import placed_key

    brand = _ask("Name your favorite etching tool brand")
    a = _stopped(srv, desk, "Acme", [*SECURITY, brand])
    first = [{"job_id": a, "label": f"Account | {q['label']} | ", "value": f"made-up answer {n}", "remember": False}
             for n, q in enumerate(SECURITY)]
    status, out = _post(desk, "/api/sheet", {"answers": first})
    assert status == 200 and out["sent"] == [] and out["problems"] == []
    run = desk.applier.runs[a]
    assert set(run.account_answers) == {placed_key(q) for q in SECURITY}
    shown = next(r["run"] for r in desk.state()["listings"] if r["job_id"] == a)
    assert [q.get("given") for q in shown["questions"]] == [True, True, None]
    assert "made-up answer" not in str(desk.state())
    status, out = _post(desk, "/api/sheet", {"answers": [
        {"job_id": a, "label": brand["label"], "value": "Lam", "remember": False}]})
    assert status == 200 and out["sent"] == [a], out
    assert set(run.account_answers) == {placed_key(q) for q in SECURITY}
    assert config.saved_answers() == []
    assert "made-up answer" not in str(desk.state())


def test_an_answer_remembered_on_the_sheet_that_the_fill_would_not_carry_here_is_kept_for_this_application(srv, desk):
    """No loop: a job the sheet sends on has each answer where the fill finds it. An answer the person remembered
    whose question the fill keeps to the employer it was given for (two jobs, one save, the later employer's entry
    replacing the earlier's) goes into the earlier job's application too."""
    from job_apply import autofill

    label = "Have you ever been terminated from employment with this company?"
    asked = _ask(label, YES_NO)
    a = _stopped(srv, desk, "Acme", [asked])
    b = _stopped(srv, desk, "Example Fab", [asked])
    status, out = _post(desk, "/api/sheet", {"answers": [
        {"job_id": j, "label": label, "value": "No", "remember": True} for j in (a, b)]})
    assert status == 200 and sorted(out["sent"]) == [a, b]
    prof = config.Profile.load()
    for j in (a, b):
        run = desk.applier.runs[j]
        found = run.once.get(question_key(label)) or (autofill.resolve_field(asked, prof, {"company": run.company})
                                                      or autofill.Answer("", "")).value
        assert found == "No", run.company

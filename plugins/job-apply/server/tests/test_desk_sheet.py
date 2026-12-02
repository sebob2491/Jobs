"""Waiting jobs carry on by themselves once every question they asked is answered (Desk.carry_on_answered), and the
Questions sheet (/api/sheet, similar.sheet_key). Made-up people and employers only: the repo is public."""

import pytest
from conftest import run as run_async
from test_desk import _client

from job_apply import config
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

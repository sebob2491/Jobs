"""A hiring chatbot's page was called ready with a Submit button after three Yes/No answers: its "Next" only may send,
and the person's name was on no page of it. Neither that nor a page that applies by chat is ready."""

import pytest

from test_look_over import look_over_run, quick  # noqa: F401 (a fixture)

pytestmark = pytest.mark.usefixtures("quick")

PAGE = "site/chat-apply.html"


def asked(r):
    return [q["label"] for q in r.questions]


def test_no_name_and_a_button_that_may_send_is_not_ready(srv):
    first, r, sent = look_over_run(srv, "nochat", page=PAGE)
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert "isn't sure this is the whole application" in first["reason"], first
    assert "then press Carry on" in first["reason"], first
    bench = next(q for q in r.public()["questions"] if "tidy bench" in q["label"])
    assert (bench["required"], bench.get("optional")) == (False, True), bench  # (optional, and asked all the same)


def test_an_answer_given_on_that_card_goes_in(srv):
    async def answer(applier, r):
        from job_apply.desk import Desk
        desk = Desk(srv)
        desk.applier = applier
        desk.answer(r.job_id, [{"label": "Do you keep a tidy bench?", "value": "Yes", "remember": False}])

    first, r, sent = look_over_run(srv, "nochat", then=answer, page=PAGE)
    assert (r.status, r.code, sent, asked(r)) == ("needs_you", "not_ready", 0, []), (r.reason, r.questions, r.log)


def test_a_page_that_applies_by_chat_says_so_and_the_chat_is_never_typed_into(srv):
    first, r, sent = look_over_run(srv, "", page=PAGE)
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert first["reason"].startswith("Not ready yet: this employer applies by chat. Finish it in the desk's browser "
                                      "window"), first
    assert any("tidy bench" in q for q in asked(r)) and not any("Chatbot" in q for q in asked(r)), r.questions


def test_a_chat_helper_beside_an_application_changes_nothing(srv):
    first, r, sent = look_over_run(srv, "form", page=PAGE)
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)

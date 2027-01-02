"""A job was called filled and waiting on its review page with its jobs and school not on the form and no resume in,
and another on the first page of several. Neither is ready: a stop of its own, which nothing sends by itself."""

import pytest

from test_look_over import look_over_run, quick, state, until  # noqa: F401 (a fixture)

from job_apply import pipeline

pytestmark = pytest.mark.usefixtures("quick")


def test_a_resume_asked_for_that_did_not_go_in_is_not_ready(srv):
    first, r, sent = look_over_run(srv, "noresume")
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert first["reason"].startswith("Not ready yet: your resume didn't go in (add it on the "), first
    assert "then press Carry on" in first["reason"], first


def test_jobs_that_are_not_on_the_form_are_not_ready(srv):
    first, r, sent = look_over_run(srv, "", page="site/oracle-profile-step.html")
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert ("your 2 jobs and your school aren't on this form: add them on its step with Experience and Education"
            in first["reason"]), first
    assert "or send it without" not in first["reason"], first


@pytest.mark.parametrize("query, says", [("", "step 1 of 3"), ("list", "\u201cWork history\u201d still to come")])
def test_a_first_page_of_several_is_not_ready(srv, query, says):
    first, r, sent = look_over_run(srv, query, page="site/first-of-several.html")
    assert (first["status"], first["code"], sent) == ("needs_you", "not_ready", 0), (first, r.log)
    assert says in first["reason"], first


@pytest.mark.parametrize("query", ["last", "last&list"])
def test_the_last_of_its_steps_is_sent(srv, query):
    first, r, sent = look_over_run(srv, query, page="site/first-of-several.html")
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)


def test_carry_on_after_the_resume_was_added_is_not_the_same_stop_again(srv):
    async def then(applier, r):
        applier.resume(r.job_id)

    first, r, sent = look_over_run(srv, "noresume", then=then)
    assert first["code"] == "not_ready", first
    assert (r.status, sent) == ("ready", 0), (r.reason, r.log)  # (Submit for me holds it all the same)
    assert any("resume" in line for line in r.look_at), r.look_at


def test_the_persons_submit_goes_from_that_ready_card(srv):
    async def then(applier, r):
        applier.resume(r.job_id)
        await until(lambda: r.status == "ready", about=state(r))
        applier.submit_now(r.job_id)

    first, r, sent = look_over_run(srv, "noresume", then=then)
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)


@pytest.mark.parametrize("word", ["talent", "kept", "optional"])
def test_a_complete_one_page_form_is_ready_not_stopped(srv, word):
    first, r, sent = look_over_run(srv, word, page="site/one-page.html")
    assert first["status"] == "ready" or r.status == "submitted", (first, r.log)


@pytest.mark.parametrize("word", ["sections", "process", "hiring", "sent", "busy"])
def test_nothing_says_more_of_a_complete_form_follows(srv, word, monkeypatch):
    monkeypatch.setattr(pipeline, "LOADING_LAYER_WAIT", 3)
    first, r, sent = look_over_run(srv, word, page="site/one-page.html")
    assert (r.status, sent) == ("submitted", 1), (r.reason, r.log)


@pytest.mark.parametrize("mine", [False, True])
def test_a_required_list_still_greyed_once_its_parent_is_picked_is_looked_at(srv, monkeypatch, mine):
    monkeypatch.setattr(pipeline, "DEPENDENT_WAIT", 2, raising=False)
    async def submit(applier, r):
        applier.submit_now(r.job_id)

    first, r, sent = look_over_run(srv, "never", page="site/waiting-list.html", then=submit if mine else None)
    assert (first["status"], first["code"]) == ("ready", ""), (first, r.log)  # (Submit for me holds it)
    assert any("Region" in line and "greyed" in line for line in first["look_at"]), first
    assert (r.status, sent) == (("submitted", 1) if mine else ("ready", 0)), (r.reason, r.log)


def test_a_greyed_list_on_a_step_before_is_still_looked_at_under_one_heading(srv, monkeypatch):
    """Steps drawn in place under one heading were one page to the desk: the next one's empty list of greyed boxes took
    the first one's place, and the application was sent with nothing said."""
    monkeypatch.setattr(pipeline, "DEPENDENT_WAIT", 2, raising=False)
    first, r, sent = look_over_run(srv, "never&steps", page="site/waiting-list.html")
    assert (first["status"], r.status, sent) == ("ready", "ready", 0), (first, r.log)
    assert any("Region" in line for line in first["look_at"]), first


def test_a_greyed_list_whose_parent_is_not_picked_is_not_counted(srv, monkeypatch):
    monkeypatch.setattr(pipeline, "DEPENDENT_WAIT", 2, raising=False)
    first, r, sent = look_over_run(srv, "nopick", page="site/waiting-list.html")
    assert r.code != "review_errors", (r.reason, r.log)

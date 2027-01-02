"""Oracle's draft showed "resume.pdf" with a Remove Resume button from an earlier visit, and the card said "It asks
for a resume, and none went in"."""

import pytest

from conftest import fixture_url, run

from job_apply.pipeline import Applier
from job_apply.review_check import resume_asked

DATA = {"fields": [{"id": "f1", "kind": "file", "label": "Upload Resume", "value": ""}],
        "actions": [{"text": "REMOVE RESUME"}], "headings": ["Experience"], "errors": [], "dialogs": []}
SAID = "it holds a resume from an earlier visit (\u201cresume.pdf\u201d). Check it\u2019s the right one"


def test_a_page_with_a_remove_resume_button_holds_one():
    assert resume_asked(DATA, "Upload Resume resume.pdf") is True
    assert resume_asked({**DATA, "actions": [{"text": "Remove Resume", "disabled": True},
                                             {"text": "Add Resume"}]}, "") is False


@pytest.mark.parametrize("uploaded", [False, True])
def test_the_card_says_it_came_from_an_earlier_visit(srv, monkeypatch, uploaded):
    async def words(most):
        return "Experience Upload Resume resume.pdf REMOVE RESUME"

    async def none(*a):
        return []

    monkeypatch.setattr(srv.browser, "all_words", words)
    monkeypatch.setattr(srv.browser, "steps_bar", none)
    monkeypatch.setattr(srv.browser, "still_there", none)
    applier = Applier(srv)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]

    async def go():
        r = applier.enqueue(job["id"])
        if uploaded:
            from job_apply import pipeline_sending
            monkeypatch.setattr(pipeline_sending, "_put_a_resume_in", lambda *a: True)
        await applier._look_over(r, dict(DATA, url=r.url))
        return r.went_in.over

    over = run(go())
    said = [look.said() for look in over.looks.values()]
    assert (SAID.replace("\u2019", "'") in said) is not uploaded, said
    assert over.resume_in and not any("none went in" in line for line in said), said


def _looks(srv, monkeypatch, then):
    """A page looked over with its resume box empty, then `then(run)`, then the same page holding one."""
    page = {"words": "Experience Upload Resume"}

    async def words(most):
        return page["words"]

    async def none(*a):
        return []

    monkeypatch.setattr(srv.browser, "all_words", words)
    monkeypatch.setattr(srv.browser, "steps_bar", none)
    monkeypatch.setattr(srv.browser, "still_there", none)
    applier = Applier(srv)
    job = srv.add_job(url=fixture_url("site/hangs.html"), title="Technician", company="Example Market")["job"]

    async def go():
        r = applier.enqueue(job["id"])
        await applier._look_over(r, dict(DATA, url=r.url, actions=[]))
        then(r)
        page["words"] = "Experience Upload Resume resume.pdf REMOVE RESUME"
        await applier._look_over(r, dict(DATA, url=r.url))
        return [look.code for look in r.went_in.over.looks.values()]

    return run(go())


def test_one_the_person_attached_is_not_said_to_be_from_an_earlier_visit(srv, monkeypatch):
    def theirs(r):
        r.hands_on = True

    assert "earlier_resume" not in _looks(srv, monkeypatch, theirs)

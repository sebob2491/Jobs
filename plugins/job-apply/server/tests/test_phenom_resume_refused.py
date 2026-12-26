"""A resume the site says it didn't take, on Phenom's older form (the Venetian's, live, Dec 26: "Unable to upload the
file. Please choose another one.", and a Next that did nothing). On phenom-resume-refused.html."""

import pytest

from job_apply import pipeline
from job_apply.pipeline import Applier

from conftest import fixture_url
from test_pipeline import run, state, until

SAYS = "Unable to upload the file. Please choose another one."


def apply(srv, monkeypatch, query):
    monkeypatch.setattr(pipeline, "STEP_SAVE_WAIT", 1)
    monkeypatch.setattr(pipeline, "NEW_TAB_WAIT", 1)
    job = srv.add_job(url=fixture_url("site/phenom-resume-refused.html") + query, title="Agent",
                      company="Example Resort")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, r.page.url
        finally:
            await applier.stop()
    return run(go())


def test_a_resume_the_site_turned_down_goes_up_once_more(srv, monkeypatch):
    """The desk took the file for in (the box held it), pressed Next again and again, typed the boxes again and stopped
    with "The page didn't move on"."""
    r, url = apply(srv, monkeypatch, "")
    assert "review.html" in url, (r.reason, r.log)
    assert sum("hadn't taken" in line and "uploaded it again" in line for line in r.log) == 1, r.log
    assert not any("required box(es) again" in line for line in r.log) and "didn't take" not in " ".join(r.look_at), \
        (r.log, r.look_at)


def test_a_resume_it_never_takes_is_said_in_its_words(srv, monkeypatch):
    r, _ = apply(srv, monkeypatch, "?never")
    assert (r.status, r.code) == ("needs_you", "upload_not_kept"), (r.reason, r.log)
    assert SAYS in r.reason and "I uploaded it twice" in r.reason and "didn't move on" not in r.reason, r.reason
    assert not any("required box(es) again" in line for line in r.log), r.log


@pytest.mark.parametrize("query, held", [("?optional", True), ("?optional&takes", False)])
def test_an_application_that_went_on_without_it_isnt_sent_by_itself(srv, monkeypatch, query, held):
    """A form that only offers a resume box goes on without one: Submit for me never sends it so."""
    r, _ = apply(srv, monkeypatch, query)
    if held:
        assert r.status == "ready" and SAYS in " ".join(r.look_at), (r.status, r.reason, r.look_at, r.log)
    else:
        assert not any("didn't take" in line for line in r.look_at), r.look_at

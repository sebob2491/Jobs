"""A site that ends the application over the answers (Dutch Bros' Phenom form: "we're looking for people who can work
more than 15 hours a week", "You've gotta be at least 16 to work with us"): the stop `application_ended`, which the desk
never watches, listens at or learns a press from; and the page without those words is still `no_step_button`."""

from pathlib import Path

import pytest
from conftest import browser_available
from test_learned import job_at, over, state, until

import job_apply.pipeline as pipeline
from job_apply import learned
from job_apply.pipeline import Applier

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")

HOURS = ("Thanks for wanting to join the Example Coffee crew! Right now, we're looking for people who can work more "
         "than 15 hours a week. If that changes for you, we'd love for you to reapply. In the meantime, join our "
         "talent community to stay in the loop on future opportunities.")
HOURS_SENTENCE = ("Right now, we're looking for people who can work more than 15 hours a week.")
YOUNG = "You\u2019ve gotta be at least 16 to work with us"
SORRY = "Sorry!\n"  # (what such a page says beside it: _TURNED_SIGN)


@pytest.mark.parametrize("text, said", [
    (HOURS, HOURS_SENTENCE),
    (SORRY + YOUNG, YOUNG),
    ("Header\nSorry\n" + YOUNG + ".\nFooter", YOUNG + "."),
    ("Unfortunately, no.\nWe are only looking for applicants who have a car.",
     "We are only looking for applicants who have a car."),
    ("You must be at least 18 years of age to apply. Please reapply then.",
     "You must be at least 18 years of age to apply."),
    ("You do not currently meet the minimum requirements for this role.",
     "You do not currently meet the minimum requirements for this role."),
    ("We're unable to move forward with your application.", "We're unable to move forward with your application."),
    ("Sorry, we can't proceed with your application at this time.",
     "Sorry, we can't proceed with your application at this time."),
    ("You are not eligible for this position.", "You are not eligible for this position."),
])
def test_the_sites_sentence_that_ends_the_application_is_found(text, said):
    assert pipeline._ended_notice({}, text) == said


@pytest.mark.parametrize("text", [
    "If you do not meet the minimum requirements, your application will not be considered.",
    "Applicants must be at least 18 years of age to apply.",
    "If you are under 18: you must be at least 16 to work with us.",
    "When we are unable to move forward with your application, we will tell you.",
    "Unless you are not eligible for this position, apply today.",
    "Thanks for applying! Your application has been received.",
    "We're looking for a technician to join our crew.",
    "",
    # (the review of Dec 18) a step the person takes, said after the words: never an ending
    "We cannot proceed with your application until you verify your email address.",
    "We're unable to continue with your application until the assessment is complete.",
    "We can't move forward with your application without a resume.",
    "You are not eligible for this position if you answered No above.",
    # a welcome step's or a thank-you page's own words, with nothing that says an ending beside them
    "Before you begin\nYou must be at least 18 years old to apply. Let's get started.",
    "Note: you must be at least 21 to work in our tasting room.",
    YOUNG,
    "We're looking for people who love coffee as much as we do.",
    # a page that says the application went in, whatever else it says
    "Thank you for applying! Sorry for the wait. We're looking for people who love coffee as much as we do.",
])
def test_a_condition_or_other_words_are_never_a_turn_away(text):
    assert pipeline._ended_notice({}, text) == ""


def test_the_sentence_is_cut_to_200_characters_within_its_line():
    long = "We're looking for people who " + "can work late " * 30 + "."
    assert len(pipeline._ended_notice({}, "Sorry\n" + long)) == 200
    assert pipeline._ended_notice({}, "Sorry\nWe're looking for people who x\nSecond line.") \
        == "We're looking for people who x"


def test_the_stop_has_a_code_and_a_line_in_the_nightly_summary():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import nightly_summary
    assert "application_ended" in pipeline.STOP_CODES and "application_ended" not in pipeline.WATCHED_STOPS
    assert nightly_summary.CODE_WHY["application_ended"] == ("Site ended the application",
                                                             "Look at it, then skip the job")
    assert nightly_summary._EXPECTED.match("Site ended the application")


# ------------------------------------------------------------------------------------------------ the pipeline
PAGE = """<!doctype html><html><head><title>Apply</title></head><body>
<h1 id="h">Your hours</h1>
<div id="one"><label for="y">Hours a week you can work</label><input id="y" type="text" value="">
<button type="button" onclick="document.getElementById('one').hidden=true;
  document.getElementById('h').textContent='Thanks';document.getElementById('two').hidden=false">Next</button>
</div>
<div id="two" hidden>{words}<a href="#talent" id="talent">Talent Community</a></div>
</body></html>"""


def site(folder: Path, words: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / "apply.html"
    page.write_text(PAGE.format(words=f"<p>{words}</p>" if words else ""), encoding="utf-8")
    return page.resolve().as_uri()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)


@pytest.fixture
def learned_tries(monkeypatch):
    """The pages a learned press was looked for at (Applier._press_learned's calls), as it goes on to do."""
    tries: list[str] = []
    real = Applier._press_learned

    async def press(self, run, ps, data):
        tries.append(str(data.get("title") or ""))
        return await real(self, run, ps, data)
    monkeypatch.setattr(Applier, "_press_learned", press)
    return tries


def _run(srv, url):
    applier = Applier(srv)

    async def body(applier):
        r = applier.enqueue(job_at(srv, url)["id"])
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return r
    return over(applier, body)


@needs_browser
def test_a_page_after_the_questions_that_ends_the_application_is_a_turn_away_nothing_is_done_about(
        srv, job_apply_home, quick, tmp_path, learned_tries):
    r = _run(srv, site(tmp_path / "acme", HOURS))
    assert learned_tries == [], learned_tries  # (no learned press is looked for there, whatever was learned)
    assert (r.status, r.code) == ("needs_you", "application_ended"), state(r)()
    assert f"\u201c{HOURS_SENTENCE}\u201d" in r.reason and "press Skip job" in r.reason, r.reason
    assert "Press the page's Next" not in r.reason
    assert not r.watched() and not r.watch_for and not r.hand_listening and r.hand_stop is None, state(r)()
    assert learned.all() == []
    assert not any("pressed" in line.lower() and "talent" in line.lower() for line in r.log), r.log


@needs_browser
def test_the_same_end_page_without_the_words_is_still_no_step_button(srv, job_apply_home, quick, tmp_path,
                                                                     learned_tries):
    r = _run(srv, site(tmp_path / "acme", "Thanks for stopping by."))
    assert (r.status, r.code) == ("needs_you", "no_step_button"), state(r)()
    assert r.watch_for  # (the stop is watched, as ever)
    # (and there a learned press is looked for, which an ended application's page never is)
    assert learned_tries == ["Apply"], (learned_tries, state(r)())


@needs_browser
def test_a_first_page_that_only_states_requirements_is_never_a_turn_away(srv, job_apply_home, quick, tmp_path):
    """No application entered yet (nothing was seen of a form): the posting's own words, never read as an ending."""
    folder = tmp_path / "posting"
    folder.mkdir()
    page = folder / "posting.html"
    page.write_text("<!doctype html><html><head><title>Technician</title></head><body><h1>Technician</h1>"
                    f"<p>{HOURS}</p></body></html>", encoding="utf-8")
    r = _run(srv, page.resolve().as_uri())
    assert (r.status, r.code) == ("needs_you", "no_step_button"), state(r)()

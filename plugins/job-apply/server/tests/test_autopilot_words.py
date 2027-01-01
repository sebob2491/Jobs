"""What the desk says about autopilot and the person's own acts, in words that are true."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_autopilot import THANKED, a_desk_on, locked, needs_browser, on_the_page, one_pass
from test_first_step import begin, the_pages
from test_hands import BOXES, Site, goes

from job_apply import autopilot, pipeline
from job_apply import desk as desk_module
from job_apply.desk import Desk

FIRST_CHECK = "Autopilot leaves such a button to you until you have checked a first application."
THEY_WENT_ON = "you went on from pages of it before the desk had looked them over"
NEVER_ASKED = "no page the desk went through asked for it"


@pytest.mark.parametrize("name, value, words", [("daily_cap", 0, "Type a number from 1 to 25."),
                                                ("per_employer_week", 6, "Type a number from 1 to 5.")])
def test_a_wrong_number_is_answered_without_a_code_name(name, value, words):
    assert autopilot.setting_problem(name, value) == words


def test_a_file_locked_as_the_desk_opens_is_no_change_of_the_persons(srv, job_apply_home, monkeypatch):
    a_desk_on(srv, job_apply_home)
    with locked(monkeypatch):
        desk = Desk(srv)
        desk.saw()  # (the page loads: the desk's own write, not a press)
        assert desk.state()["settings_problem"] == desk_module._SETTINGS_UNREAD
        desk._save_settings(pressed=("auto_submit",))
        assert desk.state()["settings_problem"] == desk_module._SETTINGS_UNSAVED
    desk._save_settings()
    assert desk.state()["settings_problem"] is None and not desk._pressed


def kept(srv, job_apply_home, said: dict) -> Desk:
    """A desk started on a kept queue saying `said`, autopilot on."""
    a_desk_on(srv, job_apply_home)
    pipeline.queue_path().write_text(json.dumps({"jobs": [], **said}), encoding="utf-8")
    desk = Desk(srv)
    desk.applier.keep_queue = desk.applier._queue_owner = True
    desk.applier._restore_queue()
    return desk


def test_a_pause_an_older_version_kept_is_not_called_the_persons(srv, job_apply_home):
    """It wrote "paused" alone, for a restart's pause as for the person's."""
    desk = kept(srv, job_apply_home, {"paused": True})
    assert desk.autopilot.why() == ("paused", "The queue is paused. Press Carry on with the queue to let autopilot "
                                    "work.")
    assert desk.applier._send_stopped().startswith(("The queue is paused,", "Sending by itself"))


@pytest.mark.parametrize("by_you", [True, False])
def test_the_persons_own_pause_is_said_as_theirs_after_a_restart(srv, job_apply_home, by_you):
    a = kept(srv, job_apply_home, {"paused": False}).applier
    a.pause_queue(by_you=by_you)
    again = Desk(srv)
    again.applier.keep_queue = again.applier._queue_owner = True
    again.applier._restore_queue()
    assert again.autopilot.why()[1].startswith("You paused the queue." if by_you else "The queue is paused.")


def test_practice_mode_names_the_switch_where_it_is(srv, job_apply_home, monkeypatch):
    desk = a_desk_on(srv, job_apply_home)
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    assert desk.autopilot.why_not().endswith("Turn practice mode off in Settings, Applying.")


@needs_browser
def test_a_waiting_step_stops_naming_the_first_check_once_one_is_checked(srv, job_apply_home, monkeypatch):
    one, a = begin(srv, job_apply_home, monkeypatch)
    r = one_pass(srv, a, the_pages(), [], lambda: a.enqueue(one, by="autopilot"))
    assert FIRST_CHECK in r.reason, r.reason
    said = r.reason.replace(f" {FIRST_CHECK}", "")
    a.send_the_next(999)
    assert r.reason == said and "until you have checked" not in r.reason


@needs_browser
def test_pages_gone_on_from_before_they_were_looked_over_are_said_so(srv, job_apply_home):
    """The person presses the first step's Continue as the desk fills it: it never says the pages asked nothing."""
    first = ('<html><head><title>Acme Fab application</title></head><body><h1>Apply: Field Service Engineer</h1>'
             f'<form method="post" action="/posted">{BOXES}<button id="s" type="submit">Continue</button></form>'
             '</body></html>')
    last = ('<html><head><title>Acme Fab application</title></head><body><h1>Review your application</h1><p>Sam '
            'Rivera</p><form method="post" action="/sent"><button type="submit">Submit Application</button></form>'
            '</body></html>')
    site = Site({"/apply/1": first, "POST /posted": last, "POST /sent": THANKED}, {})

    async def person(srv, a):
        real, done = a._autofill, []

        async def fill(r, *args, **kwargs):
            out = await real(r, *args, **kwargs)
            if not done:
                done.append(True)
                async with r.page.expect_navigation():
                    await r.page.click("#s")
            return out

        a._autofill = fill

    r = goes(srv, job_apply_home, site, "person", person)
    assert site.sent() == [] and THEY_WENT_ON in " ".join(r.look_at), (r.reason, r.look_at, r.log)
    assert NEVER_ASKED not in " ".join(r.look_at)


@needs_browser
def test_a_card_that_went_on_to_a_step_waits_and_is_not_stuck(srv, job_apply_home):
    desk = a_desk_on(srv, job_apply_home)

    async def steps(page):
        return await page.evaluate("""() => [{}, {went_on: true}].map((more) => {
            const r = {status: "needs_you", need: "stuck", ...more};
            return [needPill(r), stopOf({run: r, status: "saved"})];
        })""")

    assert on_the_page(desk, 1280, "home", steps) == [[["Stuck", "bad"], "stuck"], [["Waiting for you", "warn"], "you"]]


def test_a_first_one_checked_on_another_desk_takes_the_words_off_the_cards_too(srv, job_apply_home):
    desk = a_desk_on(srv, job_apply_home)
    desk._save_settings()
    run = desk.applier.runs[1] = pipeline.Run(1, "Technician", "Acme Fab")
    run.status, run.reason = "ready", f"Press Submit. {FIRST_CHECK}"
    path = desk_module._settings_path()
    there = json.loads(path.read_text(encoding="utf-8"))
    there["autopilot_checked"] = {"at": "2026-12-01T09:00:00", "job_id": 2}
    path.write_text(json.dumps(there), encoding="utf-8")
    assert desk.refresh_settings() and run.reason == "Press Submit."


@needs_browser
def test_a_press_after_a_page_was_looked_over_is_not_said_to_be_before_it(srv, job_apply_home):
    """The person presses Continue once the desk has looked that page over, on pages asking nothing of who they are."""
    first = ('<html><head><title>Acme Fab application</title></head><body><h1>Apply: Field Service Engineer</h1>'
             '<form method="post" action="/posted"><label>Years of experience <input name="y"></label>'
             '<button id="s" type="submit">Continue</button></form></body></html>')
    last = ('<html><head><title>Acme Fab application</title></head><body><h1>Review your application</h1><p>Sam '
            'Rivera</p><form method="post" action="/sent"><button type="submit">Submit Application</button></form>'
            '</body></html>')
    site = Site({"/apply/1": first, "POST /posted": last, "POST /sent": THANKED}, {})

    async def person(srv, a):
        real, done = a._pick_action, []

        async def pick(r, ps, lap):
            if not done and await r.page.query_selector("#s"):
                done.append(True)
                async with r.page.expect_navigation():
                    await r.page.click("#s")
            return await real(r, ps, lap)

        a._pick_action = pick

    r = goes(srv, job_apply_home, site, "person", person)
    said = " ".join(r.look_at)
    assert THEY_WENT_ON not in said and NEVER_ASKED in said, (r.reason, r.log)


ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.parametrize("doc, said", [
    ("README.md", ["click in one of its boxes, or click anywhere once the desk has filled the page",
                   "press **Carry on** and the desk fills that step"]),
    ("docs/RULES.md", ["A key, a press in a box, or a press anywhere once the desk has filled the page"]),
    ("plugins/job-apply/skills/desk/references/applying.md", [
        "clicks in one of its boxes, or clicks anywhere on a page once the desk has filled it"]),
    ("plugins/job-apply/skills/desk/references/autopilot.md", ["**Carry on** has the desk fill that step"])])
def test_the_docs_say_what_is_waited_for(doc, said):
    text = " ".join((ROOT / doc).read_text(encoding="utf-8").split())
    assert [words for words in said if words not in text] == []

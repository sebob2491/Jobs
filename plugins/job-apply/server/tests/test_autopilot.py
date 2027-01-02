"""Autopilot: the ledger of who took and sent what, its limits asked at the press, and whose job a run is."""

import asyncio
import contextlib
import json
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from conftest import browser_available, fixture_url, open_desk, person_browser, run
from test_desk import _fit
from test_pipeline import _form, _serve, state, until
from test_search_as_they_come import reader, shared_systems

from job_apply import autofill, config, desk_link, desk_open, history, pipeline, search, startup, updates
from job_apply import desk as desk_module
from job_apply.browser import SubmitBlocked
from job_apply.desk import Desk
from job_apply.limited import server_of
from job_apply.pipeline import Applier, Run
from job_apply.review_check import Look
from job_apply.tracker import Tracker, pressed_by, week_key

NOON = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
DAY = 86400


def job(t: Tracker, n: int, company: str = "Example Fab") -> int:
    return t.upsert({"url": f"https://careers.example.com/fab/{n}", "title": f"Technician {n}",
                     "company": company})[0]["id"]


def row(t: Tracker, job_id: int) -> dict | None:
    found = t.conn.execute("SELECT * FROM sends WHERE job_id = ?", (job_id,)).fetchone()
    return dict(found) if found else None


def press(t: Tracker, job_id: int, by: str = "autopilot", cap: int = 10, per_employer: int = 2,
          now: float = NOON, ends: str = "confirmed") -> str:
    held = t.may_press(job_id, by, cap, per_employer, now)
    if not held:
        t.pressed(job_id, ends)
    return held


# ---------------------------------------------------------------------------------------------------- the ledger
def test_a_job_taken_then_pressed_keeps_who_and_how_far_it_got(job_apply_home):
    t = Tracker()
    one = job(t, 1, "The Example Fab, Inc.")
    t.take(one, NOON)
    taken = row(t, one)
    assert (taken["employer"], taken["by"], taken["state"], taken["sent_at"]) == ("example fab", "autopilot",
                                                                                  "taken", "")
    assert t.may_press(one, "autopilot", 10, 2, NOON + 60) == ""
    assert row(t, one)["state"] == "pressing" and row(t, one)["taken_at"] == taken["taken_at"]
    t.pressed(one, "confirmed")
    assert row(t, one)["state"] == "confirmed"
    t.take(one, NOON + DAY)  # (one already pressed keeps its row)
    assert row(t, one)["state"] == "confirmed" and row(t, one)["taken_at"] == taken["taken_at"]


def test_the_days_cap_counts_autopilots_presses_today_only(job_apply_home):
    t = Tracker()
    first, second, theirs, yesterday, last = (job(t, n, f"Fab {n}") for n in range(5))
    assert press(t, yesterday, cap=2, now=NOON - DAY) == ""
    assert press(t, theirs, by="person", cap=2) == ""
    assert press(t, first, cap=2) == "" and press(t, second, cap=2) == ""
    assert t.may_press(last, "autopilot", 2, 2, NOON) == "day_full"
    assert row(t, last) is None
    assert press(t, last, cap=2, now=NOON + DAY) == ""


def test_a_clock_set_back_frees_no_place(job_apply_home):
    t = Tracker()
    one, two = job(t, 1, "Fab 1"), job(t, 2, "Fab 2")
    assert press(t, one, cap=1, now=NOON + 3 * DAY) == ""
    assert press(t, two, cap=1) == "day_full"


@pytest.mark.parametrize("how", ["person", "marked", "history", "crash", "mixed"])
def test_an_employers_week_counts_every_send_by_anyone(job_apply_home, how):
    """Rows pressed, jobs marked applied and jobs whose history says Submit was pressed (a week begun before the ledger
    was kept), each job once."""
    t = Tracker()
    one, two, three, other = job(t, 1), job(t, 2), job(t, 3), job(t, 4, "Other Litho")
    now = time.time()

    def send(job_id, way):
        if way == "person":
            assert press(t, job_id, by="person", now=now) == ""
        elif way == "marked":
            t.update(job_id, status="applied")
        elif way == "history":
            t.update(job_id, note="pressed Submit; no confirmation showed")
        else:
            assert t.may_press(job_id, "person", 10, 2, now) == ""  # (left at "pressing", as by a crash)

    ways = ("person", "marked") if how == "mixed" else (how, how)
    send(one, ways[0])
    if how == "mixed":  # (the same job, counted once however many ways it shows)
        send(one, "marked")
        send(one, "history")
    assert t.may_press(three, "autopilot", 10, 2, now) == ""
    t.pressed(three, "")
    send(two, ways[1])
    assert t.may_press(three, "autopilot", 10, 2, now) == "employer_week"
    assert t.may_press(other, "autopilot", 10, 2, now) == ""
    assert t.may_press(three, "autopilot", 10, 2, now + 8 * DAY) == ""  # (a week on)


def test_three_sends_with_no_confirmation_stop_autopilot_until_settled(job_apply_home):
    t = Tracker()
    ids = [job(t, n, f"Fab {n}") for n in range(6)]
    for job_id in ids[:3]:
        assert press(t, job_id, ends="unconfirmed") == ""
    assert t.may_press(ids[3], "autopilot", 10, 2, NOON + 60) == "unconfirmed"
    assert t.may_press(ids[3], "person", 10, 2, NOON + 60) == ""  # (the person is never refused)
    t.pressed(ids[3], "")
    t.update(ids[0], status="applied")  # (settled by the person)
    assert t.may_press(ids[4], "autopilot", 10, 2, NOON + 60) == ""
    t.pressed(ids[4], "")
    t.update(ids[0], status="ready_to_submit")
    assert t.may_press(ids[4], "autopilot", 10, 2, NOON + 60) == "unconfirmed"
    assert t.may_press(ids[4], "autopilot", 10, 2, NOON + DAY + 60) == ""  # (a day on)


@pytest.mark.parametrize("taken", [True, False])
@pytest.mark.parametrize("by", ["autopilot", "person"])
def test_a_steps_press_counts_until_a_further_step_shows(job_apply_home, taken, by):
    """As a Submit's press does, in the day (autopilot's) and the employer's week; among those with no confirmation only
    once the desk has seen none; never against its own job, and never in place of a Submit's."""
    t = Tracker()
    one, two, there = job(t, 1, "Fab 1"), job(t, 2, "Fab 2"), job(t, 3, "Fab 1")
    if taken:
        t.take(one, NOON - 60)
    before = row(t, one)
    for _ in range(2):  # (a step, and the next)
        t.step_pressed(one, by, NOON)
        assert t.held(two, 1, 1, NOON) == ("day_full" if by == "autopilot" else "")
        assert t.held(there, 9, 1, NOON) == "employer_week" and t.held(one, 1, 1, NOON) == ""
        assert t.unsure(NOON) == 0
        t.step_over(one, sent=False)
        assert row(t, one) == before and t.held(two, 1, 1, NOON) == t.held(there, 9, 1, NOON) == ""
    t.step_pressed(one, by, NOON)
    t.step_over(one, sent=True)
    assert t.unsure(NOON) == t.unsure(NOON + 60) == (by == "autopilot")
    assert press(t, one, cap=1, per_employer=1) == ""  # (its Submit after all: the one row, confirmed)
    t.step_pressed(one, by, NOON)
    t.step_over(one, sent=False)
    assert row(t, one)["state"] == "confirmed" and t.unsure(NOON) == 0
    assert len(t.sends()) == 1 and t.held(two, 1, 1, NOON) == "day_full"


@pytest.mark.parametrize("how", ["row", "applied", "history"])
def test_a_job_pressed_already_is_never_autopilots_again(job_apply_home, how):
    t = Tracker()
    one = job(t, 1)
    if how == "row":
        assert press(t, one, by="person", ends="unconfirmed") == ""
    elif how == "applied":
        t.update(one, status="applied")
    else:
        t.update(one, note="pressed Submit; it didn't finish, so it may or may not have gone")
    assert t.may_press(one, "autopilot", 10, 2, NOON) == "pressed_before"
    assert t.may_press(one, "person", 10, 2, NOON) == ""


@pytest.mark.parametrize("before", ["none", "taken", "unconfirmed"])
def test_a_press_that_pressed_nothing_leaves_the_row_as_it_was(job_apply_home, before):
    t = Tracker()
    one = job(t, 1)
    if before == "taken":
        t.take(one, NOON)
    elif before == "unconfirmed":
        press(t, one, by="person", now=NOON - 60, ends="unconfirmed")
    was = row(t, one)
    assert t.may_press(one, "person", 10, 2, NOON) == ""
    t.pressed(one, "")
    assert row(t, one) == was


@pytest.mark.parametrize("taken", [True, False])
def test_a_press_the_page_proves_only_went_to_a_step_counts_as_no_send(srv, taken):
    """0.4.89's Submit that led to a further step (Applier._nothing_sent): the ledger says no more than the folder's
    record and the tracker's note that it may have gone."""
    t = srv.tracker()
    one = srv.add_job(url="https://jobs.example.com/1", title="Technician", company="Example Fab")["job"]
    if taken:
        t.take(one["id"], NOON)
    was = row(t, one["id"])
    assert t.may_press(one["id"], "person", 10, 2, NOON) == ""
    t.update(one["id"], note="pressed Submit; no confirmation showed")
    t.pressed(one["id"], "unconfirmed")
    assert t.send_state(one["id"]) == "unconfirmed" and t.week_counts(NOON) == {week_key("Example Fab"): 1}
    Applier(srv)._nothing_sent(one, None)
    assert row(t, one["id"]) == was
    assert t.week_counts(NOON) == ({week_key("Example Fab"): 1} if taken else {})
    assert t.may_press(one["id"], "autopilot", 10, 2, NOON) == ""  # (no press before this one)
    t.pressed(one["id"], "")
    t.update(one["id"], note="pressed Submit; no confirmation showed")  # (a later one that shows nothing still counts)
    assert t.may_press(one["id"], "autopilot", 10, 2, NOON) == "pressed_before"


@pytest.mark.parametrize("further", ["kept", "gone"])
def test_two_jobs_made_one_keep_the_send_further_on(job_apply_home, further):
    t = Tracker()
    keep, drop = job(t, 1), job(t, 2)
    t.take(keep if further == "gone" else drop, NOON)
    press(t, drop if further == "gone" else keep, by="person")
    t._fold(keep, drop)
    t.conn.commit()
    assert row(t, drop) is None and (row(t, keep)["state"], row(t, keep)["by"]) == ("confirmed", "person")


def test_two_processes_racing_for_the_last_place_give_one(job_apply_home, tmp_path):
    t = Tracker()
    ids = [job(t, n, f"Fab {n}") for n in range(6)]
    go = tmp_path / "go"
    code = ("import sys, time, pathlib\n"
            "from job_apply.tracker import Tracker\n"
            "t = Tracker()\n"
            "pathlib.Path(sys.argv[3]).write_text('', encoding='utf-8')\n"
            "while not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.005)\n"
            f"print(t.may_press(int(sys.argv[1]), 'autopilot', 1, 2, {NOON!r}) or 'given')\n")
    ready = [tmp_path / f"ready-{job_id}" for job_id in ids]
    racers = [subprocess.Popen([sys.executable, "-c", code, str(job_id), str(go), str(here)], stdout=subprocess.PIPE,
                               text=True) for job_id, here in zip(ids, ready)]
    start = time.monotonic()
    while not all(p.exists() for p in ready):
        assert time.monotonic() - start < 60
        time.sleep(0.01)
    go.write_text("", encoding="utf-8")
    said = sorted(p.communicate(timeout=60)[0].strip() for p in racers)
    assert said == ["day_full"] * 5 + ["given"], said


# ------------------------------------------------------------------------------- the press (server.submit_application)
def review_page(srv, monkeypatch, job_id: int, press_submit=None, confirmed: bool = True) -> list[str]:
    """submit_application on a made-up review page of this job: what was pressed."""
    pressed: list[str] = []

    async def inspect(include_dropdown_options=True):
        return {"url": "https://careers.example.com/fab/review", "fields": [], "actions": []}

    async def none():
        return None

    async def buttons():
        return [{"id": "send", "text": "Submit Application"}]

    async def press_it(action_id):
        pressed.append(action_id)
        return {"confirmed": confirmed, "url": "https://careers.example.com/fab/done", "errors": [],
                "text_excerpt": ""}

    async def screenshot(**kw):
        return b""

    monkeypatch.setattr(srv.browser, "inspect", inspect)
    monkeypatch.setattr(srv.browser, "human_submit_ats", none)
    monkeypatch.setattr(srv.browser, "find_submit", buttons)
    monkeypatch.setattr(srv.browser, "press_submit", press_submit or press_it)
    monkeypatch.setattr(srv.browser, "screenshot", screenshot)
    srv.browser.current_job_id = job_id
    return pressed


def passing_page(srv, monkeypatch, job_id: int) -> list[str]:
    """review_page whose page the desk's look before a send passes (pipeline_sending): the person's own name and email
    in its boxes, its own words, one Submit. So a send that doesn't happen is for the reason a test gives it, never
    because the look held the page. What was pressed."""
    pressed = review_page(srv, monkeypatch, job_id)
    prof = config.Profile.load()
    boxes = [{"id": key, "kind": "text", "label": label, "value": prof.get(f"personal.{key}"), "required": True}
             for key, label in (("first_name", "First Name"), ("last_name", "Last Name"), ("email", "Email"))]
    data = {"url": "https://careers.example.com/fab/review", "title": "Review", "headings": [], "fields": boxes,
            "actions": [{"id": "send", "text": "Submit Application", "is_submit": True}], "dialogs": []}
    words = "Review your application. " + " ".join(f"{box['label']}: {box['value']}" for box in boxes)

    async def page(include_dropdown_options=True):
        return {**data, "fields": [dict(box) for box in boxes]}

    async def all_words(max_chars):
        return words

    async def none_on_the_bar():
        return []

    async def none_folded(ids):
        return set()

    async def press_it(action_id, sure=None):
        if sure is not None and (why := sure(await page(), words)):
            raise SubmitBlocked(why)
        pressed.append(action_id)
        return {"confirmed": True, "url": "https://careers.example.com/fab/done", "errors": [], "text_excerpt": ""}

    for name, fake in (("inspect", page), ("read_again", page), ("all_words", all_words),
                       ("steps_bar", none_on_the_bar), ("still_there", none_folded), ("press_submit", press_it)):
        monkeypatch.setattr(srv.browser, name, fake)
    monkeypatch.setattr(srv, "inspect_form", page)
    monkeypatch.setattr(srv.browser, "use_tab", lambda page: True)
    return pressed


def submit(srv, job_id: int, by: str, cap: int = 10, per_employer: int = 2) -> dict:
    with pressed_by(by, lambda: (cap, per_employer)):
        return run(srv.submit_application(job_id=job_id, user_confirmed=True))


@pytest.mark.parametrize("code, words", [
    ("day_full", "Today's limit of 1 is reached"),
    ("employer_week", "went to this employer in the last 7 days"),
    ("unconfirmed", "showed no confirmation"),
    ("pressed_before", "Submit was pressed for this one before"),
])
def test_each_refusal_presses_nothing_and_leaves_no_record(srv, monkeypatch, code, words):
    t = srv.tracker()
    one = job(t, 1)
    now = time.time()
    others = [job(t, n, "Example Fab" if code == "employer_week" else f"Fab {n}") for n in range(2, 5)]
    if code == "day_full":
        press(t, others[0], cap=10, now=now)
    elif code == "employer_week":
        for other in others[:2]:
            press(t, other, by="person", now=now)
    elif code == "unconfirmed":
        for other in others:
            press(t, other, now=now, ends="unconfirmed")
    else:
        press(t, one, by="person", now=now, ends="unconfirmed")
    pressed = review_page(srv, monkeypatch, one)
    was = row(t, one)
    out = submit(srv, one, "autopilot", cap=1 if code == "day_full" else 10)
    assert not out["submitted"] and out["held"] == code and words in out["reason"], out
    assert pressed == [] and row(t, one) == was
    assert not (Path(t.get(one)["folder"]) / "submission.json").exists()


@pytest.mark.parametrize("confirmed", [True, False])
def test_a_press_by_anyone_is_kept_with_how_it_ended(srv, monkeypatch, confirmed):
    """A call that says nothing of who presses (Claude's tool) is the person's, and never refused."""
    t = srv.tracker()
    one, two = job(t, 1), job(t, 2, "Other Litho")
    pressed = review_page(srv, monkeypatch, one, confirmed=confirmed)
    assert run(srv.submit_application(job_id=one, user_confirmed=True))["submitted"]
    assert (row(t, one)["by"], row(t, one)["state"]) == ("person", "confirmed" if confirmed else "unconfirmed")
    srv.browser.current_job_id = two
    assert submit(srv, two, "autopilot")["submitted"]
    assert row(t, two)["by"] == "autopilot" and pressed == ["send", "send"]


@pytest.mark.parametrize("how", ["blocked", "broke"])
def test_a_press_the_browser_stopped_goes_back_and_one_that_broke_may_have_gone(srv, monkeypatch, how):
    t = srv.tracker()
    one = job(t, 1)
    t.take(one, time.time())
    was = row(t, one)

    async def press_it(action_id):
        raise srv.SubmitBlocked("Not this one") if how == "blocked" else RuntimeError("the tab closed")

    review_page(srv, monkeypatch, one, press_submit=press_it)
    if how == "blocked":
        assert submit(srv, one, "autopilot")["submitted"] is False
        assert row(t, one) == was
    else:
        with pytest.raises(RuntimeError):
            submit(srv, one, "autopilot")
        assert row(t, one)["state"] == "unconfirmed"


def test_a_ledger_that_cant_be_written_stops_autopilot_and_never_the_person(srv, monkeypatch):
    import sqlite3

    t = srv.tracker()
    one = job(t, 1)

    def locked(*a):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Tracker, "may_press", locked)
    pressed = review_page(srv, monkeypatch, one)
    out = submit(srv, one, "autopilot")  # (said for what it is, never as an error on the site)
    assert pressed == [] and out["held"] == "unread" and "couldn't check its limits" in out["reason"], out
    assert submit(srv, one, "person")["submitted"] and pressed == ["send"]


# ------------------------------------------------------------------------------------------------- whose job it is
def test_a_taken_job_is_autopilots_until_the_persons_apply(srv):
    """The desk going on with a job (an answer, a resume written for it) keeps whose it was; autopilot never takes over
    one the person queued; the person's own Apply makes one theirs."""
    from job_apply.desk import Desk

    t = srv.tracker()
    taken, theirs = job(t, 1), job(t, 2)
    applier = Applier(srv)
    assert applier.enqueue(taken, by="autopilot").by == "autopilot"
    assert row(t, taken)["by"] == "autopilot" and row(t, taken)["state"] == "taken"
    assert applier.enqueue(theirs).by == "person"
    assert applier.enqueue(theirs, by="autopilot").by == "person" and row(t, theirs) is None
    assert applier.enqueue(taken, front=True).by == "autopilot"
    desk = Desk(srv)
    desk.applier = applier
    assert desk.apply([], [taken], False) == ([taken], [])
    assert applier.runs[taken].by == "person"
    applier.runs.clear()
    # (one the ledger holds is never taken again; a new one is autopilot's)
    assert desk.apply([], [taken], False, by="autopilot") == ([], []) and not applier.runs
    queued, refused = desk.apply(["https://careers.example.com/fab/3"], [], False, by="autopilot")
    assert not refused and len(queued) == 1
    new = queued[0]
    assert applier.runs[new].by == "autopilot"


def test_whose_job_it_is_outlasts_a_restart_and_goes_into_the_history(srv, job_apply_home):
    t = srv.tracker()
    taken, theirs, begun = job(t, 1), job(t, 2), job(t, 3)
    before = Applier(srv, keep_queue=True)
    before._queue_owner = True
    before.enqueue(taken, by="autopilot")
    before.enqueue(theirs)
    before.enqueue(begun, by="autopilot").started = True
    before.tasks.remove(("apply", begun))
    before.runs[begun].status = "needs_you"
    before._save_queue()
    kept = json.loads(pipeline.queue_path().read_text(encoding="utf-8"))["jobs"]
    assert {e["id"]: e.get("by") for e in kept} == {taken: "autopilot", theirs: None, begun: "autopilot"}

    after = Applier(srv, keep_queue=True)
    after._queue_owner = True
    after._restore_queue()
    assert {j: r.by for j, r in after.runs.items()} == {taken: "autopilot", theirs: "person", begun: "autopilot"}
    after.mark_applied(begun)
    run(after.skip(theirs))
    said = {e["job_id"]: e["by"] for e in history.read()}
    assert said == {begun: "autopilot", theirs: "person"}


def test_two_entries_made_one_are_autopilots_only_if_both_were(srv, job_apply_home):
    applier = Applier(srv)
    t = srv.tracker()
    one, two = job(t, 1), job(t, 2)
    t._fold(one, two)
    t.conn.execute("DELETE FROM jobs WHERE id = ?", (two,))
    t.conn.commit()
    for mine, other, expected in (("autopilot", "autopilot", "autopilot"), ("autopilot", None, None),
                                  (None, "autopilot", None)):
        entries = [{"id": one, "state": "queued", **({"by": mine} if mine else {})},
                   {"id": two, "state": "queued", **({"by": other} if other else {})}]
        merged = applier._merged_entries(entries)
        assert len(merged) == 1 and merged[0].get("by") == expected, (mine, other, merged)


@pytest.mark.parametrize("cap, goes", [(10, True), (0, False)])
def test_a_taken_job_is_sent_within_the_days_cap_and_else_waits_for_the_person(srv, monkeypatch, cap, goes):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    url = "https://careers.acme-fab.example/apply/1"
    posts: list[str] = []
    one = srv.add_job(url=url, title="FSE", company="Acme Fab")["job"]["id"]
    applier = Applier(srv)
    applier.auto_submit, applier.daily_cap = True, cap

    async def go():
        await _serve(srv, {url: _form("Acme Fab")}, posts)
        applier.start()
        try:
            r: Run = applier.enqueue(one, submit=True, by="autopilot")
            await until(lambda: r.status == ("submitted" if goes else "ready") and not r.sending, about=state(r))
            await asyncio.sleep(1)
            if goes:
                return posts[:], r.status, r.reason
            held = posts[:], r.status, r.reason
            applier.submit_now(one)  # (the person's own Submit goes, whatever the cap)
            await until(lambda: r.status == "submitted", about=state(r))
            return held
        finally:
            await applier.stop()

    sent, status, reason = run(go())
    if goes:
        assert sent == ["https://careers.acme-fab.example/posted"] and status == "submitted", (sent, status, reason)
        assert (row(srv.tracker(), one)["by"], row(srv.tracker(), one)["state"]) == ("autopilot", "confirmed")
    else:
        assert (sent, status) == ([], "ready") and reason == (
            "Filled and waiting on the review page. Today's limit of 0 is reached, so this one waits for your Submit.")
        assert posts == ["https://careers.acme-fab.example/posted"]
        assert (row(srv.tracker(), one)["by"], row(srv.tracker(), one)["state"]) == ("person", "confirmed")
    assert config.Profile.load().settings.submit_mode == "review"


# ================================================================================= Part 3: the day (autopilot.py)
HOUR = 3600


def wanted(job_apply_home, **preferences) -> None:
    """The profile with job titles and a place to search, as autopilot needs."""
    path = job_apply_home / "profile.yaml"
    said = yaml.safe_load(path.read_text(encoding="utf-8"))
    said["preferences"].update({"titles": ["Technician"], "locations": ["Chandler, AZ"], **preferences})
    path.write_text(yaml.safe_dump(said), encoding="utf-8")


def profile_with(job_apply_home, key: str, value) -> None:
    path = job_apply_home / "profile.yaml"
    said = yaml.safe_load(path.read_text(encoding="utf-8"))
    at = said
    *rest, last = key.split(".")
    for part in rest:
        at = at[part]
    at[last] = value
    path.write_text(yaml.safe_dump(said), encoding="utf-8")


def listing(n: int, company: str) -> dict:
    return {"url": f"https://careers.{company.split()[0].lower()}-fab.example/apply/{n}", "title": f"Technician {n}",
            "company": company, "location": "Chandler, AZ", "ats": "company_site",
            "fit": _fit(90 - n, recommended=True, facts={"read": True, "level": ""})}


class Clock:
    def __init__(self, at: float):
        self.at = at

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def auto(srv, job_apply_home, monkeypatch):
    """A desk with autopilot on, on a clock of the test's own (noon today), and openings already found: a pass needs
    no search and no browser (the applier isn't started)."""
    wanted(job_apply_home)
    desk = Desk(srv)
    clock = Clock(NOON)
    desk.autopilot.now = clock
    desk.autopilot.on = True
    desk.autopilot.sync()
    desk.listings = [listing(1, "Acme Fab"), listing(2, "Beta Fab")]
    desk.search["at"] = NOON
    desk.clock = clock

    async def no_search(auto: bool = False) -> None:  # (never a real employer's site from a test)
        desk.search.update(status="done", at=clock.at)

    async def no_employers(*a, **kw):
        raise AssertionError("a test reached the employers' search")

    desk.real_search = srv.search_company_jobs
    monkeypatch.setattr(desk, "find_jobs", no_search)
    monkeypatch.setattr(srv, "search_company_jobs", no_employers)
    return desk


def taken(desk) -> list[str]:
    return sorted(desk.srv.tracker().get(j)["company"] for j in desk.autopilot.record().get("taken", []))


def test_a_pass_takes_the_recommended_through_apply_and_keeps_what_it_did(auto):
    run(auto.autopilot.tick())
    record = auto.autopilot.record()
    assert taken(auto) == ["Acme Fab", "Beta Fab"] and record["ended"] == NOON and record["how"] == "done"
    assert record["found"] == 2 and record["skipped"] == []
    assert [(r.by, r.submit, r.status) for r in auto.applier.runs.values()] == [("autopilot", False, "queued")] * 2
    assert {r["by"] for r in auto.srv.tracker().sends()} == {"autopilot"}
    run(auto.autopilot.tick())  # (one pass a day)
    assert len(auto.applier.runs) == 2


@pytest.mark.parametrize("checked, submit_for_me, sends", [(True, True, True), (False, True, False),
                                                           (True, False, False), (False, False, False)])
def test_nothing_is_queued_to_send_without_a_checked_first_one_and_submit_for_me(auto, checked, submit_for_me, sends):
    auto.autopilot.checked = {"at": "2026-12-01", "job_id": 1} if checked else None
    auto.applier.auto_submit = submit_for_me
    run(auto.autopilot.tick())
    assert {r.submit for r in auto.applier.runs.values()} == {sends}
    assert auto.autopilot.state()["sending"] == ("yes" if sends else "first one to check" if not checked
                                                 else "Submit for me is off")


def test_a_pass_takes_at_most_the_days_room(auto):
    auto.autopilot.daily_cap = 1
    run(auto.autopilot.tick())
    assert taken(auto) == ["Acme Fab"]
    auto.autopilot.record()
    assert run(run_now(auto)) is True and taken(auto) == ["Acme Fab"]  # (Run now: no room left)
    auto.clock.at += DAY
    run(auto.autopilot.tick())
    assert taken(auto) == ["Beta Fab"]


async def run_now(desk) -> bool:
    said = desk.autopilot.run_now()
    if desk.autopilot._pass is not None:
        await desk.autopilot._pass
    return said


def test_an_employers_week_counts_what_it_took_and_has_not_sent(auto):
    auto.autopilot.per_employer_week = 2
    auto.listings = [listing(n, "Acme Fab") for n in (1, 2, 3)]
    run(auto.autopilot.tick())
    assert taken(auto) == ["Acme Fab", "Acme Fab"]
    assert [s["code"] for s in auto.autopilot.skipped()] == ["employer_week"]
    assert "this week" in auto.autopilot.skipped()[0]["words"]
    auto.clock.at += DAY
    auto.listings.append(listing(4, "Acme Fab"))
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert auto.autopilot.record()["taken"] == []


def test_a_job_it_took_and_the_person_cleared_is_never_taken_again(auto):
    run(auto.autopilot.tick())
    assert auto.applier.clear_queue()
    auto.clock.at += DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert auto.autopilot.record()["taken"] == [] and not auto.applier.runs


def test_the_pass_searches_as_find_jobs_does_when_the_openings_are_old(auto, monkeypatch):
    searched: list[bool] = []
    desk = auto

    async def find_jobs(auto: bool = False) -> None:
        searched.append(auto)
        desk.listings = [listing(3, "Gamma Fab")]
        desk.search.update(status="done", at=desk.clock.at)

    monkeypatch.setattr(auto, "find_jobs", find_jobs)
    auto.search["at"] = NOON - 7 * HOUR
    run(auto.autopilot.tick())
    assert searched == [True] and taken(auto) == ["Gamma Fab"]


@pytest.mark.parametrize("how", ["stopped", "failed"])
def test_a_stopped_or_failed_search_still_picks_from_what_is_there(auto, monkeypatch, how):
    desk = auto

    async def find_jobs(auto: bool = False) -> None:
        if how == "failed":
            desk.search.update(status="failed")
            return
        asyncio.get_running_loop().call_soon(desk._search_task.cancel)
        await asyncio.sleep(10)

    monkeypatch.setattr(auto, "find_jobs", find_jobs)
    auto.search["at"] = NOON - 7 * HOUR
    run(auto.autopilot.tick())
    assert taken(auto) == ["Acme Fab", "Beta Fab"]
    assert auto.autopilot.record()["how"] == f"the search {'was stopped' if how == 'stopped' else 'failed'}"


def test_a_pass_killed_half_way_goes_on_at_the_next_start(auto, monkeypatch):
    auto.autopilot.daily_cap = 2
    auto.listings.append(listing(3, "Gamma Fab"))
    real, seen = auto.apply, []

    def apply(*a, **kw):
        if seen:
            raise RuntimeError("killed")
        seen.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(auto, "apply", apply)
    with pytest.raises(RuntimeError):
        run(auto.autopilot.tick())
    assert auto.autopilot.record()["ended"] is None and len(auto.autopilot.record()["taken"]) == 1
    monkeypatch.setattr(auto, "apply", real)
    auto.clock.at += HOUR
    run(auto.autopilot.tick())
    assert len(auto.autopilot.record()["taken"]) == 2 and auto.autopilot.record()["ended"] == auto.clock.at


@pytest.mark.parametrize("busy", ["round", "browser", "search"])
def test_a_pass_waits_while_the_person_is_busy(auto, busy):
    async def go():
        search = None
        if busy == "round":
            r = auto.applier.runs[99] = Run(99, "T", "C", status="ready")
            auto.applier.round_job, auto.applier.round_at = r.job_id, time.time()
        elif busy == "browser":
            auto.applier.runs[99] = Run(99, "T", "C", status="needs_you", paused_at=NOON - 1000, active_at=NOON - 100)
        else:
            search = auto._search_task = asyncio.get_running_loop().create_task(asyncio.sleep(30))
        await auto.autopilot.tick()
        assert not auto.autopilot.record()
        if search is not None:
            search.cancel()
            await asyncio.wait({search})
        auto.applier.runs.clear()
        auto.applier.round_job = None
        await auto.autopilot.tick()
        assert auto.autopilot.record()["taken"]

    run(go())


def test_the_first_pass_waits_two_minutes_after_the_desk_starts(auto):
    auto.autopilot.started = NOON
    auto.clock.at = NOON + 119
    run(auto.autopilot.tick())
    assert not auto.autopilot.record()
    assert auto.autopilot.next_at("") == NOON + 120
    auto.clock.at = NOON + 120
    run(auto.autopilot.tick())
    assert auto.autopilot.record()


def ran(desk, day: datetime, ended: bool = True) -> None:
    desk.autopilot._write({"day": day.date().isoformat(), "began": day.timestamp(),
                           "ended": day.timestamp() if ended else None, "taken": []})


TODAY = datetime.fromtimestamp(NOON).replace(hour=0, minute=0)


@pytest.mark.parametrize("last, at, hour, due", [
    (None, "09:00", 7, True),                  # never: turned on, begins the first
    (None, "09:00", 12, True),
    (-1, "09:00", 8, False),                   # yesterday's done: not before the time
    (-1, "09:00", 9, True),
    (0, "09:00", 23, False),                   # today's done
    (-3, "09:00", 7, True),                    # asleep three days: one pass when back
    (-2, "09:00", 0, True),
    (1, "09:00", 12, False),                   # a clock set back: no second pass
])
def test_when_a_pass_is_due(auto, last, at, hour, due):
    auto.autopilot.at = at
    if last is not None:
        ran(auto, TODAY + timedelta(days=last, hours=10))
    auto.clock.at = (TODAY + timedelta(hours=hour)).timestamp()
    assert auto.autopilot.due() is due


def test_a_pass_cut_short_today_is_due_and_a_clock_back_an_hour_is_not(auto):
    ran(auto, TODAY + timedelta(hours=9), ended=False)
    auto.clock.at = (TODAY + timedelta(hours=8)).timestamp()
    assert auto.autopilot.due()
    ran(auto, TODAY + timedelta(hours=9))
    assert not auto.autopilot.due()
    assert auto.autopilot.next_at("") == (TODAY + timedelta(days=1, hours=9)).timestamp()


@pytest.mark.skipif(sys.platform == "win32", reason="no tzset")
@pytest.mark.parametrize("day", ["2026-03-08", "2026-11-01"])
def test_summer_times_change_gives_one_pass_at_the_clocks_time(auto, monkeypatch, day):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        noon = datetime.fromisoformat(f"{day}T12:00")
        ran(auto, noon - timedelta(days=1))
        auto.clock.at = datetime.fromisoformat(f"{day}T08:59").timestamp()
        assert not auto.autopilot.due()
        assert auto.autopilot.next_at("") == datetime.fromisoformat(f"{day}T09:00").timestamp()
        auto.clock.at = datetime.fromisoformat(f"{day}T09:00").timestamp()
        assert auto.autopilot.due()
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("case, words", [
    ("off", "Autopilot is off."),
    ("dry_run", "Practice mode"),
    ("never_submit", "Practice mode"),
    ("troubleshoot", "Troubleshooting is on"),
    ("elsewhere", "Another Job Desk"),
    ("updating", "updating"),
    ("paused", "You paused the queue"),
    ("missing", "missing: phone"),
    ("unreadable", "can't be read"),
    ("titles", "no job title"),
    ("places", "no place"),
])
def test_each_reason_alone_starts_nothing(auto, job_apply_home, monkeypatch, case, words):
    if case == "off":
        auto.autopilot.on = False
    elif case == "dry_run":
        profile_with(job_apply_home, "settings.submit_mode", "dry_run")
    elif case == "never_submit":
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    elif case == "troubleshoot":
        auto.troubleshoot = True
    elif case == "elsewhere":
        auto.applier.queue_elsewhere = True
    elif case == "updating":
        auto.applier.updating = True
    elif case == "paused":
        auto.applier.pause_queue()
    elif case == "missing":
        profile_with(job_apply_home, "personal.phone", None)
    elif case == "unreadable":
        (job_apply_home / "profile.yaml").write_text("a: [", encoding="utf-8")
    else:
        profile_with(job_apply_home, f"preferences.{'titles' if case == 'titles' else 'locations'}", [])
    said = auto.autopilot.why_not()
    assert words in said, said
    run(auto.autopilot.tick())
    assert not auto.applier.runs and not auto.autopilot.record()
    assert auto.autopilot.run_now() is False and auto.autopilot.state()["next"] is None


def test_a_queue_paused_only_by_a_restart_is_no_reason_to_wait(auto):
    auto.applier.paused = auto.applier._restore_held = True
    assert auto.autopilot.why_not() == ""


def line(company: str, ago: float, outcome: str = "needs_you", code: str = "try_later", job_id: int = 500,
         need: str = "stuck") -> None:
    history.append({"job_id": job_id, "company": company, "ended": history.stamp(NOON - ago), "outcome": outcome,
                    "need": need, "code": code})


@pytest.mark.parametrize("lines, resting", [
    ([("Acme Fab", HOUR)], True),
    ([("Acme Fab", HOUR, "needs_you", "site_blocks")], True),
    ([("Acme Fab", HOUR, "needs_you", "questions")], False),
    ([("Acme Fab", 25 * HOUR)], False),
    ([("Acme Fab", 2 * HOUR), ("Acme Fab", HOUR, "ready", "")], False),  # (its last job got through)
    ([("Acme Fab", 2 * HOUR), ("Acme Fab", HOUR, "skipped", "")], True),  # (a Skip is no word of the site)
])
def test_an_employer_whose_site_turned_the_desk_away_rests_a_day(auto, lines, resting):
    for entry in lines:
        line(*entry)
    assert ("acme fab" in auto.autopilot.resting()) is resting
    run(auto.autopilot.tick())
    assert taken(auto) == (["Beta Fab"] if resting else ["Acme Fab", "Beta Fab"])
    assert [s["code"] for s in auto.autopilot.skipped()] == (["resting"] if resting else [])


def bot_day(desk, count: int, met: int, ago: int = 1) -> None:
    """`count` jobs taken `ago` days back, `met` of them meeting a bot check."""
    t = desk.srv.tracker()
    for n in range(count):
        job_id = job(t, 100 + n, f"Fab {n}")
        t.take(job_id, NOON - ago * DAY)
        if n < met:
            line(f"Fab {n}", ago * DAY, code="bot_check", job_id=job_id, need="bot_check")


@pytest.mark.parametrize("count, met, ago, cap, halved", [
    (4, 2, 1, 10, 5), (4, 1, 1, 10, 10), (3, 3, 1, 10, 10), (6, 3, 3, 4, 3), (4, 4, 1, 2, 2), (4, 4, 8, 10, 10)])
def test_bot_checks_at_half_of_a_days_jobs_halve_todays_cap(auto, count, met, ago, cap, halved):
    bot_day(auto, count, met, ago)
    auto.autopilot.daily_cap = cap
    said, why = auto.autopilot.cap_today()
    assert said == halved and bool(why) is (halved != cap), why
    auto.autopilot.sync()
    assert auto.applier.daily_cap == halved


def test_three_unconfirmed_sends_stop_the_sending_and_not_the_filling(auto):
    t = auto.srv.tracker()
    for n in range(3):
        press(t, job(t, 200 + n, f"Fab {n}"), ends="unconfirmed")
    auto.autopilot.checked = {"at": "2026-12-01", "job_id": 1}
    auto.applier.auto_submit = True
    assert auto.autopilot.sending().startswith("stopped: 3 sends")
    auto.autopilot.daily_cap = 20
    run(auto.autopilot.tick())
    assert len(auto.autopilot.record()["taken"]) == 2


def test_a_bad_look_never_ends_the_loop(auto, monkeypatch):
    from job_apply import autopilot

    looks = []

    async def tick():
        looks.append(1)
        raise RuntimeError("no")

    monkeypatch.setattr(autopilot, "TICK", 0.01)
    monkeypatch.setattr(auto.autopilot, "tick", tick)

    async def go():
        task = asyncio.get_running_loop().create_task(auto.autopilot.run_loop())
        await until(lambda: len(looks) >= 3, 10)
        task.cancel()

    run(go())


def test_state_and_the_route(auto):
    import httpx

    auto.autopilot.daily_cap = 1
    auto.listings.append(listing(3, "Acme Fab"))

    async def go():
        await auto.start(port=0, open_browser=False)
        try:
            h = {"x-desk-token": auto.token}
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{auto.port}", timeout=20, trust_env=False) as c:
                assert (await c.get("/api/autopilot")).status_code == 403
                for bad in ({"daily_cap": 26}, {"daily_cap": 0}, {"daily_cap": True}, {"per_employer_week": 6},
                            {"autopilot_at": "9:00"}, {"autopilot_at": "24:00"}, {"autopilot": "yes"},
                            {"autopilot_checked": {"at": "x", "job_id": 1}}):
                    assert (await c.post("/api/settings", headers=h, json=bad)).status_code == 400, bad
                auto.autopilot.checked = {"at": "2026-12-01", "job_id": 1}
                said = (await c.post("/api/settings", headers=h, json={
                    "autopilot": True, "autopilot_at": "10:30", "daily_cap": 3, "per_employer_week": 1,
                    "autopilot_checked": None})).json()
                assert (said["autopilot_at"], said["daily_cap"], said["per_employer_week"],
                        said["autopilot_checked"]) == ("10:30", 3, 1, None)
                auto.autopilot.started = NOON - DAY
                out = (await c.post("/api/autopilot", headers=h, json={"run": True})).json()
                assert out["started"] is True
                await until(lambda: not auto.autopilot.running(), 20)
                state = (await c.get("/api/state", headers=h)).json()["autopilot"]
                full = (await c.get("/api/autopilot", headers=h)).json()
                assert (await c.post("/api/search", headers=h, json={"auto": True})).json() == {"started": False}
                return state, full
        finally:
            await auto.stop()

    state, full = run(go())
    assert state["on"] and state["why_not"] == "" and state["cap"] == 3 and state["cap_why"] == ""
    assert state["today"]["taken"] == 2 and state["sending"] == "first one to check"
    assert "skipped" not in state["last"] and [s["code"] for s in full["skipped"]] == ["employer_week"]
    again = Desk(auto.srv)
    assert (again.autopilot.on, again.autopilot.at, again.autopilot.daily_cap) == (True, "10:30", 3)


# ================================================================================= Part 4: restart, closed, failed
def keeping(srv) -> Applier:
    a = Applier(srv, keep_queue=True)
    a._queue_owner = True
    return a


def begun(a: Applier, job_id: int, by: str = "autopilot", **said) -> Run:
    """A job begun and stopped: off the queue's tasks, as after its pass."""
    r = a.enqueue(job_id, by=by)
    a.tasks.remove(("apply", job_id))
    r.started, r.status = True, "needs_you"
    r.need, r.code = "questions", "questions"
    for key, value in said.items():
        setattr(r, key, value)
    a._save_queue()
    return r


def restarted(srv, **hooks) -> Applier:
    a = keeping(srv)
    for key, value in hooks.items():
        setattr(a, key, value)
    a._restore_queue()
    return a


@pytest.fixture
def mixed(srv, job_apply_home):
    """A queue of every kind, kept: one of autopilot's waiting, one begun, one pressed, one begun with the person's
    hands on it, one at a bot check, and one of the person's own."""
    t = srv.tracker()
    ids = {name: job(t, n, f"Fab {n}") for n, name in
           enumerate(("waiting", "begun", "pressed", "hands", "checked", "theirs"))}
    before = keeping(srv)
    before.enqueue(ids["waiting"], by="autopilot")
    before.enqueue(ids["theirs"])
    begun(before, ids["begun"])
    begun(before, ids["pressed"], status="ready", need="", sending=True)
    begun(before, ids["hands"], hands_on=True)
    begun(before, ids["checked"], need="bot_check", code="bot_check")
    return ids


def test_a_restart_lets_autopilots_waiting_and_begun_jobs_go_on_and_holds_only_the_persons(srv, mixed):
    after = restarted(srv)
    runs = after.runs
    queued = [j for k, j in after.tasks]
    assert sorted(queued) == sorted(mixed[n] for n in ("waiting", "begun", "theirs"))
    assert not after.paused and after._restored_ids == {mixed["theirs"]}
    assert not after._held_back(("apply", mixed["waiting"])) and after._held_back(("apply", mixed["theirs"]))
    again = runs[mixed["begun"]]
    assert (again.status, again.by, again.retry_held, again.held_why, again.submit, again.started) == (
        "queued", "autopilot", True, "restart", False, True)
    assert (runs[mixed["pressed"]].need, runs[mixed["pressed"]].code) == ("check_submit", "check_submit")
    for name in ("hands", "checked"):
        assert (runs[mixed[name]].status, runs[mixed[name]].need) == ("needs_you", "restarted"), name
    said = after.restored_notice()
    assert said.startswith("1 job ") and "held" in said and "paused" not in said
    assert after.clearable() == [mixed["waiting"], mixed["theirs"]] or set(after.clearable()) == {
        mixed["waiting"], mixed["theirs"]}
    after.resume_queue()
    assert not after._held_back(("apply", mixed["theirs"]))


def test_a_card_a_restart_left_stays_a_card_at_the_next(srv, mixed):
    restarted(srv)
    again = restarted(srv)
    for name in ("hands", "checked", "pressed"):
        assert again.runs[mixed[name]].status == "needs_you", name
        assert ("apply", mixed[name]) not in again.tasks
    assert again.runs[mixed["begun"]].held_why == "restart"  # (still to fill: held for the person's Submit)


def test_the_persons_own_pause_holds_autopilots_too(srv, mixed):
    before = restarted(srv)
    before.pause_queue()
    after = restarted(srv)
    assert after.paused and not after._restore_held
    assert all(after._held_back(t) for t in after.tasks)
    assert "paused" in after.restored_notice()


def test_a_pause_that_only_a_restart_made_never_holds_autopilot_the_next_time(srv, job_apply_home):
    t = srv.tracker()
    mine, taken_job = job(t, 1, "Fab 1"), job(t, 2, "Fab 2")
    before = keeping(srv)
    before.enqueue(mine)
    first = restarted(srv)
    assert first.paused and first._restore_held
    first.enqueue(taken_job, by="autopilot")  # (autopilot queues into it: the person's stay held, its own goes)
    assert not first.paused and first._held_back(("apply", mine)) and not first._held_back(("apply", taken_job))
    second = restarted(srv)
    assert not second.paused and second._restored_ids == {mine}


def test_autopilot_off_holds_its_jobs_as_the_persons(srv, mixed):
    after = restarted(srv, taken_may_go=lambda: False)
    assert after.paused and after._restore_held
    assert after.runs[mixed["begun"]].need == "restarted"
    assert after._restored_ids == {mixed["waiting"], mixed["theirs"]}


def test_a_press_only_the_ledger_holds_may_have_gone(srv, job_apply_home):
    t = srv.tracker()
    one = job(t, 1)
    begun(keeping(srv), one, status="ready", need="")
    assert t.may_press(one, "autopilot", 10, 2, time.time()) == ""  # (and the desk ended before the press was kept)
    after = restarted(srv)
    assert after.runs[one].need == "check_submit" and not after.tasks


def test_an_update_that_didnt_finish_lets_autopilots_go_on(srv, job_apply_home):
    t = srv.tracker()
    mine, taken_job = job(t, 1, "Fab 1"), job(t, 2, "Fab 2")
    before = keeping(srv)
    before.enqueue(mine)
    before.enqueue(taken_job, by="autopilot")
    before.pause_queue()
    after = restarted(srv)
    assert after.paused
    after.end_update_pause()
    assert not after.paused and after._restored_ids == {mine}


def test_taken_jobs_never_hold_the_others_at_a_sign_in(srv, job_apply_home):
    t = srv.tracker()
    mine, taken_job = job(t, 1, "Fab 1"), job(t, 2, "Fab 2")
    a = Applier(srv)
    theirs, its = a.enqueue(mine), a.enqueue(taken_job, by="autopilot")
    a._pause(theirs, "sign_in", "Sign in.", code="sign_in_refused")
    a._pause(its, "sign_in", "Sign in.", code="sign_in_refused")
    assert theirs.blocking and not its.blocking and its.left


class _Gone:
    """A tab whose browser is closed."""

    url = "https://careers.example.com/fab/1"

    def is_closed(self) -> bool:
        return True


def fail_a_pass(srv, monkeypatch, a: Applier, r: Run, error: str) -> None:
    """One pass of `r` that dies: the browser closed under it, or a site that didn't answer."""
    async def drive(x):
        x.status = "running"
        x.page = _Gone()
        raise asyncio.TimeoutError() if error == "timeout" else RuntimeError("Target page has been closed")

    monkeypatch.setattr(a, "_drive_again_if_redrawn", drive)
    monkeypatch.setattr(srv.browser, "lost", lambda page: "" if error == "timeout" else "browser")

    async def go():
        a.tasks.remove(("apply", r.job_id))
        a._slots[r.job_id] = asyncio.get_running_loop().create_task(a._run_task("apply", r))
        await a._slots[r.job_id]

    run(go())


@pytest.mark.parametrize("error", ["closed", "timeout"])
def test_a_taken_job_cut_short_is_tried_once_more_and_then_stays_failed(srv, monkeypatch, error):
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 0)
    t = srv.tracker()
    one, mine = job(t, 1, "Fab 1"), job(t, 2, "Fab 2")
    a = keeping(srv)
    r = a.enqueue(one, by="autopilot", submit=True)
    a.enqueue(mine)
    fail_a_pass(srv, monkeypatch, a, r, error)
    assert r.status == "failed" and r.again_at and "once more" in r.reason
    assert any(e["id"] == one and e.get("again") for e in a._saved_queue()["jobs"])
    a._again_due()
    assert list(a.tasks)[-1] == ("apply", one)  # (the back of the queue)
    assert (r.status, r.submit, r.retry_held, r.held_why) == ("queued", False, True, "again")
    fail_a_pass(srv, monkeypatch, a, r, error)
    assert r.status == "failed" and not r.again_at
    a._again_due()
    assert ("apply", one) not in a.tasks
    if error == "closed":  # (a card after a restart, and after the next: never filled by itself)
        a._save_queue()
        for _ in range(2):
            after = restarted(srv)
            assert after.runs[one].need == "restarted" and ("apply", one) not in after.tasks


@pytest.mark.parametrize("who, hands, pressed", [("person", False, False), ("autopilot", True, False),
                                                 ("autopilot", False, True)])
def test_no_second_try_for_the_persons_their_hands_or_a_press(srv, monkeypatch, who, hands, pressed):
    t = srv.tracker()
    one = job(t, 1)
    a = Applier(srv)
    r = a.enqueue(one, by=who)
    r.hands_on, r.pressed_before = hands, pressed
    fail_a_pass(srv, monkeypatch, a, r, "closed")
    assert r.status == "failed" and not r.again_at


# ================================================================================= the whole thing
def test_two_days_left_alone(srv, job_apply_home, monkeypatch):
    """A desk left alone for two days with a made-up employer site: it searches twice, takes up to the cap and two an
    employer, sends what passes the look, parks the rest, and tries none twice."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    wanted(job_apply_home)
    desk = Desk(srv)
    clock = Clock(time.time())
    desk.autopilot.now = clock
    desk.autopilot.on, desk.autopilot.checked = True, {"at": "2026-12-01", "job_id": 1}
    desk.autopilot.at = "00:00"
    desk.applier.auto_submit = True
    desk.autopilot.sync()
    posts: list[str] = []
    found = {0: [listing(1, "Acme Fab"), listing(2, "Acme Fab"), listing(3, "Acme Fab"), listing(4, "Beta Fab"),
                 listing(5, "Gamma Fab")],
             1: [listing(6, "Acme Fab"), listing(7, "Delta Fab")]}
    pages = {}
    for items in found.values():
        for item in items:
            asks = ("Are you willing to repaint the moon?",) if item["company"] == "Gamma Fab" else ()
            pages[item["url"]] = _form(item["company"], *asks, action=item["url"] + "/posted")
    searches: list[int] = []

    async def find_jobs(auto: bool = False) -> None:
        day = len(searches)
        searches.append(day)
        desk.listings = found[day]
        desk.search.update(status="done", at=clock.at)

    monkeypatch.setattr(desk, "find_jobs", find_jobs)

    async def go():
        await _serve(srv, pages, posts)
        desk.applier.start()
        runs = desk.applier.runs
        try:
            for day in (0, 1):
                await desk.autopilot.tick()
                await until(lambda: all(r.status in ("submitted", "needs_you", "ready") and not r.sending
                                        for r in runs.values()) and not desk.applier._slots,
                            about=lambda: [(r.job_id, r.status, r.reason) for r in runs.values()])
                clock.at += DAY
        finally:
            await desk.applier.stop()

    run(go())
    sent = sorted(u.removesuffix("/posted").rsplit("/", 1)[1] for u in posts)
    assert searches == [0, 1] and sent == ["1", "2", "4", "7"], (sent, [(r.title, r.reason) for r in
                                                                          desk.applier.runs.values()])
    by_title = {r.title: r for r in desk.applier.runs.values()}
    assert by_title["Technician 5"].status == "needs_you" and by_title["Technician 5"].need == "questions"
    assert "Technician 3" not in by_title and "Technician 6" not in by_title  # (two an employer in 7 days)
    assert [r["state"] for r in srv.tracker().sends()].count("confirmed") == 4


def test_a_begun_job_marked_not_interested_since_stays_a_card(srv, job_apply_home):
    t = srv.tracker()
    one = job(t, 1)
    begun(keeping(srv), one)
    t.set_not_interested("https://careers.example.com/fab/1", company="Example Fab", title="Technician 1", job_id=one)
    after = restarted(srv)
    assert after.runs[one].need == "restarted" and not after.tasks


@pytest.mark.parametrize("said", [{"need": "check_submit", "code": "check_submit"},
                                  {"need": "stuck", "code": "site_error", "seen_sent": True},
                                  {"need": "stuck", "code": "no_step_button", "looks_sent": "Thank you"}])
def test_a_taken_job_that_may_have_gone_without_a_press_of_the_desks_is_never_filled_again(srv, job_apply_home, said):
    one = job(srv.tracker(), 1)
    begun(keeping(srv), one, **said)
    after = restarted(srv)
    assert after.runs[one].need == "check_submit" and after.runs[one].pressed_before and not after.tasks


@pytest.mark.parametrize("code", ["sign_in_refused", "reset_failed", "reset_pending", "verify_pending"])
def test_a_restart_never_tries_a_refused_sign_in_again_by_itself(srv, job_apply_home, code):
    one = job(srv.tracker(), 1)
    begun(keeping(srv), one, need="sign_in", code=code)
    after = restarted(srv)
    assert after.runs[one].need == "restarted" and not after.tasks


@pytest.mark.parametrize("error, again", [("Timeout 30000ms exceeded.", True),
                                          ("net::ERR_CONNECTION_TIMED_OUT", True),
                                          ("net::ERR_NAME_NOT_RESOLVED", False)])
def test_a_page_that_never_answered_is_tried_once_more(srv, monkeypatch, error, again):
    one = job(srv.tracker(), 1)
    a = Applier(srv)
    r = a.enqueue(one, by="autopilot")

    async def open_application(job_id=None):
        return {"navigation_error": error}

    async def drive(x):
        x.status = "running"
        await a._open(x)

    monkeypatch.setattr(srv, "open_application", open_application)
    monkeypatch.setattr(a, "_drive_again_if_redrawn", drive)

    async def go():
        a.tasks.remove(("apply", one))
        a._slots[one] = asyncio.get_running_loop().create_task(a._run_task("apply", r))
        await a._slots[one]

    run(go())
    assert r.status == "failed" and bool(r.again_at) is again, r.reason
    # (one thing said to do: nothing, while the desk tries it again itself; and once it won't, one button)
    assert "once more" in r.reason and "Press" not in r.reason if again else r.reason.count("Press Try again") == 1
    a._no_again(r)
    assert r.reason.count("Press Try again") == 1 and "once more" not in r.reason, r.reason


def test_a_job_the_desk_already_has_is_left_as_it_is(auto, monkeypatch):
    """The person presses Apply on an opening the pass had already chosen: autopilot's Apply neither queues it again
    nor changes whether it is sent; nor does it take again one in the ledger."""
    real = auto.apply
    first = auto.listings[0]["url"]
    persons: list = []

    def apply(urls, job_ids, submit, notes=None, by="person"):
        if urls == [first] and not persons:
            queued, _ = real(urls, [], submit=True, by="person")
            persons.extend(queued)
            auto.applier.tasks.clear()
            auto.applier.runs[queued[0]].status = "ready"
        return real(urls, job_ids, submit=submit, notes=notes, by=by)

    monkeypatch.setattr(auto, "apply", apply)
    run(auto.autopilot.tick())
    r = auto.applier.runs[persons[0]]
    assert (r.by, r.status, r.submit) == ("person", "ready", True)
    assert ("apply", r.job_id) not in auto.applier.tasks
    assert r.job_id not in auto.autopilot.record()["taken"] and len(auto.autopilot.record()["taken"]) == 1
    other = auto.autopilot.record()["taken"][0]
    assert auto.applier.clear_queue()
    assert real([], [other], submit=False, by="autopilot")[0] == [] and other not in auto.applier.runs


# ================================================================== Part 5: the first one, checked by the person
def waiting_jobs(desk) -> dict[str, int]:
    """Autopilot's and the person's jobs where each can stand, on a desk whose applier isn't driving: two of autopilot's
    on their review page, one queued, one with a question, one whose Submit may have gone, and the person's own."""
    desk.applier.start = lambda: None  # (nothing is filled: what a press asks is what's looked at)
    t, ids = desk.srv.tracker(), {}
    for n, (name, status, need, by) in enumerate((
            ("first", "ready", "", "autopilot"), ("second", "ready", "", "autopilot"),
            ("queued", "queued", "", "autopilot"), ("asked", "needs_you", "questions", "autopilot"),
            ("maybe", "needs_you", "check_submit", "autopilot"), ("theirs", "queued", "", "person"),
            ("captcha", "needs_you", "captcha", "autopilot")), 1):
        ids[name] = job(t, n, f"{name.title()} Fab")
        run_ = desk.applier.runs[ids[name]] = Run(ids[name], f"Technician {n}", f"{name.title()} Fab")
        run_.by, run_.status, run_.need, run_.first_wait = by, status, need, by == "autopilot"
    desk.listings = [{**listing(n, f"{name.title()} Fab"), "title": f"Technician {n}",
                      "url": f"https://careers.example.com/fab/{n}"} for n, name in enumerate(ids, 1)]
    return ids


def post(desk, path: str, body: dict) -> tuple[int, dict]:
    import httpx

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            h = {"x-desk-token": desk.token}
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{desk.port}", timeout=20, trust_env=False) as c:
                out = await c.post(path, headers=h, json=body)
                return out.status_code, out.json()
        finally:
            await desk.stop()

    return run(go())


def test_sending_the_first_one_turns_it_on_for_the_next_and_never_for_those_waiting(auto):
    ids = waiting_jobs(auto)
    a = auto.applier
    assert post(auto, f"/api/job/{ids['first']}/submit", {"send_next": True}) == (200, {"ok": True})
    assert ("submit", ids["first"]) in a.tasks and a.runs[ids["first"]].submit_pressed
    assert a.auto_submit and auto.autopilot.checked["job_id"] == ids["first"]
    assert {name: a.runs[job_id].submit for name, job_id in ids.items()} == {
        "first": False, "second": False, "queued": True, "asked": True, "maybe": False, "theirs": False,
        "captcha": False}
    again = Desk(auto.srv)
    assert again.applier.auto_submit and again.autopilot.checked == auto.autopilot.checked


@pytest.mark.parametrize("case, words", [
    ("off", "Autopilot is off"), ("practice", "Practice mode"), ("theirs", "didn't pick"),
    ("not_there", "review page"), ("troubleshoot", "Troubleshooting")])
def test_a_refused_first_one_presses_nothing_and_turns_nothing_on(auto, monkeypatch, case, words):
    ids = waiting_jobs(auto)
    target = ids["first"]
    if case == "off":
        auto.autopilot.on = False
    elif case == "practice":
        monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    elif case == "theirs":
        target = ids["theirs"]
    elif case == "not_there":
        target = ids["asked"]
    else:
        auto.applier.hold_submits = auto.troubleshoot = True
    code, said = post(auto, f"/api/job/{target}/submit", {"send_next": True})
    assert code == 400 and words in said["error"], said
    assert not auto.applier.auto_submit and auto.autopilot.checked is None
    assert not [t for t in auto.applier.tasks if t[0] == "submit"]
    assert not any(r.submit for r in auto.applier.runs.values())


def test_neither_switch_touches_the_other_or_a_job_already_waiting(auto):
    ids = waiting_jobs(auto)
    a = auto.applier
    a.auto_submit, auto.autopilot.checked = True, {"at": "2026-12-01", "job_id": ids["first"]}
    post(auto, "/api/settings", {"autopilot": False})
    assert a.auto_submit and not auto.autopilot.may_send() and a.runs[ids["first"]].status == "ready"
    post(auto, "/api/settings", {"autopilot": True})
    assert a.auto_submit and auto.autopilot.may_send()
    post(auto, "/api/settings", {"auto_submit": False})
    assert auto.autopilot.on and a.runs[ids["first"]].status == "ready" and ("submit", ids["first"]) not in a.tasks


@pytest.mark.parametrize("off", ["nothing", "submit_for_me", "autopilot", "unchecked"])
def test_a_send_by_itself_turned_off_before_the_press_presses_nothing(srv, monkeypatch, off):
    """The switches are asked again up to the press: turned off while the page was read once more, nothing goes."""
    one = job(srv.tracker(), 1)
    desk = Desk(srv)
    a = desk.applier
    presses = passing_page(srv, monkeypatch, one)
    desk.autopilot.on, desk.autopilot.checked = True, {"at": "2026-12-01", "job_id": 9}
    a.auto_submit = True
    if off == "submit_for_me":
        a.auto_submit = False
    elif off == "autopilot":
        desk.autopilot.on = False
    elif off == "unchecked":
        desk.autopilot.checked = None
    desk.autopilot.sync()
    r = a.runs[one] = Run(one, "Technician 1", "Example Fab")
    r.by, r.status, r.submit = "autopilot", "running", True
    run(a._submit(r, by_person=False))
    assert r.look_at == [] and not r.went_in.over.looks, r.look_at
    if off == "nothing":  # (the page is one the check passes: nothing turned off, it goes)
        assert presses == ["send"] and r.status == "submitted", r.reason
        return
    assert presses == [] and r.status == "ready" and "turned off" in r.reason and not r.sending


async def see_them(page) -> None:
    """With autopilot on, Home's cards show on "See them"."""
    await page.wait_for_selector("#plugin-version:not(:empty)", state="attached")
    if await page.evaluate("() => !!(state.autopilot || {}).on"):
        await page.wait_for_selector("[data-act=ap-see]")
        if await page.get_attribute("[data-act=ap-see]", "aria-expanded") == "false":
            await page.click("[data-act=ap-see]")


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("width", [390, 1280])
def test_the_first_ones_card_offers_to_send_the_next_ones(auto, width):
    ids = waiting_jobs(auto)
    sent: list[dict] = []
    offers = "[data-job-act='send_next']"

    async def go():
        await auto.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": width, "height": 900})
                await open_desk(page, auto, "home")
                await see_them(page)
                task = f".task[data-task='{ids['first']}']"
                await page.click(f"{task} [data-open-row]")
                said = await page.inner_text(f"{task} [data-body]")
                beside = await page.locator(f"{task} [data-body] .actions [data-job-act='submit']").count()
                offered = sorted(await page.eval_on_selector_all(offers, "(all) => all.map((b) => +b.dataset.job)"))
                page.on("dialog", lambda d: d.accept())
                page.on("request", lambda r: sent.append(r.post_data_json) if r.url.endswith("/submit") else None)
                await page.click(f"{task} {offers}")
                await page.wait_for_function(f"!document.querySelector(\"{offers}\")")
                await browser.close()
                return said, beside, offered
        finally:
            await auto.stop()

    said, beside, offered = run(go())
    assert "Autopilot filled this one. If everything on it is right, it can send the next ones by itself." in said
    assert beside == 1 and offered == sorted([ids["first"], ids["second"], ids["captcha"]])
    assert sent == [{"send_next": True}] and auto.autopilot.checked["job_id"] == ids["first"]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
@pytest.mark.parametrize("why", ["off", "checked", "a_step"])
def test_no_offer_with_autopilot_off_or_a_first_one_checked(auto, why):
    ids = waiting_jobs(auto)
    if why == "off":
        auto.autopilot.on = False
    elif why == "a_step":  # (it waits on a step whose button may send it: no review page to check)
        for r in auto.applier.runs.values():
            r.look_at = [Look("may_send", label="Continue").said()]
    else:
        auto.autopilot.checked = {"at": "2026-12-01", "job_id": 1}

    async def go():
        await auto.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, auto, "home")
                await see_them(page)
                await page.wait_for_selector(f".task[data-task='{ids['first']}']")
                count = await page.locator("[data-job-act='send_next']").count()
                await browser.close()
                return count
        finally:
            await auto.stop()

    assert run(go()) == 0


# ============================================================================== Part 6: the page and the words
_LINE = "#ap-line"


def on_the_page(desk, width: int, path: str, steps):
    """The real page at `width` pixels, `steps(page)` done on it, on a desk that fills nothing."""
    desk.applier.start = lambda: None

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": width, "height": 900})
                await open_desk(page, desk, path)
                out = await steps(page)
                await browser.close()
                return out
        finally:
            await desk.stop()

    return run(go())


needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")


@needs_browser
@pytest.mark.parametrize("width", [390, 1280])
def test_homes_line_says_how_it_stands_and_pauses(auto, width):
    auto.autopilot.started = NOON
    ran(auto, datetime.fromtimestamp(NOON))  # (today's pass is done: the next is tomorrow)
    auto.autopilot.now = Clock(time.time())
    ran(auto, datetime.now())

    async def steps(page):
        await page.wait_for_selector(f"{_LINE}:not([hidden])")
        first = await page.inner_text("#ap-said")
        fits = await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        await page.click(f"{_LINE} [data-act='pause']")
        await page.wait_for_selector(f"{_LINE} [data-act='resume']")
        paused = await page.inner_text("#ap-said")
        role = await page.get_attribute("#ap-said", "role")
        nums = await page.locator("#ap-nums li").all_text_contents()
        return first, paused, role, fits, nums

    first, paused, role, fits, nums = on_the_page(auto, width, "home", steps)
    assert first.startswith("Autopilot is on. Next: tomorrow at ") and first.endswith("."), first
    assert nums[:2] == ["0Sent today", "0Being filled"], nums
    assert paused == ("Autopilot is on, but not running. You paused the queue. Press Carry on with the queue to let "
                      "autopilot work.")
    assert role == "status" and fits and auto.applier.paused


@needs_browser
def test_run_now_begins_a_pass(auto):
    ran(auto, datetime.fromtimestamp(NOON))

    async def steps(page):
        await page.click(f"{_LINE} [data-act='ap-run']")
        await page.wait_for_function(
            "document.querySelector('#ap-said').textContent.includes('2 in the queue')")

    on_the_page(auto, 1280, "home", steps)
    assert len(auto.autopilot.record()["taken"]) == 2


@needs_browser
def test_why_it_isnt_running_comes_with_the_one_thing_to_do(auto, job_apply_home):
    profile_with(job_apply_home, "personal.phone", "")

    async def steps(page):
        await page.wait_for_selector(f"{_LINE}:not([hidden])")
        return await page.inner_text("#ap-said"), await page.locator("#ap-acts button").all_inner_texts()

    said, acts = on_the_page(auto, 390, "home", steps)
    assert "not running. Your profile is missing: phone." in said and acts == ["Finish your profile"], (said, acts)


@needs_browser
def test_off_it_is_offered_once_in_a_line_that_not_now_hides_for_good(auto):
    auto.autopilot.on = False

    async def steps(page):
        await page.wait_for_selector(f"{_LINE}:not([hidden])")
        said = await page.inner_text(_LINE)
        await page.click(f"{_LINE} [data-act='dismiss']")
        await page.wait_for_selector(_LINE, state="hidden")
        await page.reload()
        await page.wait_for_function("typeof state === 'object' && !!state && !!state.autopilot")
        return said, await page.is_hidden(_LINE)

    said, gone = on_the_page(auto, 1280, "home", steps)
    assert "Autopilot can find, fill and send applications for you every day." in said and gone


@needs_browser
def test_off_it_isnt_offered_while_the_profile_is_incomplete(auto, job_apply_home):
    auto.autopilot.on = False
    profile_with(job_apply_home, "personal.phone", "")

    async def steps(page):
        await page.wait_for_function("typeof state === 'object' && !!state && !!state.autopilot")
        return await page.is_hidden(_LINE)

    assert on_the_page(auto, 1280, "home", steps)


@needs_browser
@pytest.mark.parametrize("width", [390, 1280])
def test_settings_has_autopilot_first_and_saves_each_of_its_rows(auto, width):
    auto.autopilot.on = False
    auto.autopilot.checked = {"at": "2026-12-01", "job_id": 1}

    async def saved(page, what: str) -> None:
        await page.wait_for_function(f"state.settings.{what}")

    async def steps(page):
        await page.wait_for_function("document.querySelector('#ap-sending').textContent !== ''")
        order = await page.eval_on_selector("#panel-applying", "(p) => p.querySelector('.card').id")
        await page.check("#ap-on")
        await saved(page, "autopilot === true")
        await page.fill("#ap-at", "10:30")
        await page.locator("#ap-at").blur()
        await saved(page, "autopilot_at === '10:30'")
        await page.fill("#ap-cap", "4")
        await page.locator("#ap-cap").blur()
        await saved(page, "daily_cap === 4")
        await page.fill("#ap-week", "9")
        await page.locator("#ap-week").blur()
        await page.wait_for_selector("#ap-group .set-err:not([hidden])")
        said = await page.text_content("#ap-on-said")
        await page.click("#ap-uncheck")
        await saved(page, "autopilot_checked === null")
        await page.wait_for_function("document.querySelector('#ap-sending').textContent.startsWith('Not yet.')")
        fits = await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        return order, said, await page.input_value("#ap-week"), fits

    order, said, week, fits = on_the_page(auto, width, "settings/applying", steps)
    assert order == "ap-group" and "fills up to 4 openings" in said and week == "2" and fits
    assert (auto.autopilot.on, auto.autopilot.at, auto.autopilot.daily_cap, auto.autopilot.per_employer_week,
            auto.autopilot.checked) == (True, "10:30", 4, 2, None)


@needs_browser
def test_a_job_it_picked_says_so_on_its_card(auto):
    ids = waiting_jobs(auto)

    async def steps(page):
        await see_them(page)
        await page.wait_for_selector(f".task[data-task='{ids['first']}']")
        return await page.eval_on_selector_all(
            ".task", "(all) => Object.fromEntries(all.map((t) => [t.dataset.task, !!t.querySelector('.picked')]))")

    said = on_the_page(auto, 1280, "home", steps)
    assert said[str(ids["first"])] and said[str(ids["asked"])] and str(ids["theirs"]) not in {
        k for k, v in said.items() if v}


@pytest.mark.parametrize("on, value", [(False, "off"), (True, "on")])
def test_the_safety_window_lists_what_it_may_do(auto, on, value):
    auto.autopilot.on = on
    line_ = {x["key"]: x for x in auto.safety()["lines"]}["autopilot"]
    assert line_["value"] == value and line_["where"] == "Settings, Applying: Autopilot"
    for words in ("at most 2 to one employer", "Submit for me on", "checked a first one", "LinkedIn or Indeed",
                  "past a bot check"):
        assert words in line_["said"], line_["said"]


# ================================================================================ Part 7: starting with the computer
class FakeWinreg:
    """winreg's calls startup.py makes, over a dict: {key path: {value name: data}}."""
    HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SZ = "HKCU", 1, 2, 1

    def __init__(self):
        self.keys: dict[str, dict] = {startup.RUN_KEY: {}}
        self.refuses = False

    def OpenKey(self, root, path, reserved=0, access=0):
        assert root == self.HKEY_CURRENT_USER
        if path not in self.keys:
            raise FileNotFoundError(path)
        return contextlib.nullcontext(path)

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        if self.refuses:
            raise PermissionError("Access is denied")
        self.keys.setdefault(path, {})
        return self.OpenKey(root, path)

    def QueryValueEx(self, key, name):
        if name not in self.keys[key]:
            raise FileNotFoundError(name)
        return self.keys[key][name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, data):
        self.keys[key][name] = data

    def DeleteValue(self, key, name):
        if name not in self.keys[key]:
            raise FileNotFoundError(name)
        del self.keys[key][name]


@pytest.fixture
def windows(monkeypatch):
    reg = FakeWinreg()
    monkeypatch.setattr(config, "USUAL_HOME", str(config.home()))  # (the desk run is the usual folder's)
    monkeypatch.setattr(startup, "_windows", lambda: True)
    monkeypatch.setattr(startup, "_winreg", lambda: reg)
    monkeypatch.setattr(updates, "installed_copy", lambda: True)
    return reg


@pytest.mark.parametrize("win, installed", [(False, True), (True, False), (False, False)])
def test_only_the_installed_copy_on_windows_can_start_itself(monkeypatch, win, installed):
    monkeypatch.setattr(startup, "_windows", lambda: win)
    monkeypatch.setattr(updates, "installed_copy", lambda: installed)
    monkeypatch.setattr(startup, "_winreg", lambda: pytest.fail("the registry was touched"))
    assert not startup.can() and not startup.is_on()
    with pytest.raises(ValueError):
        startup.set_on(True)


def test_the_switch_writes_the_shortcuts_command_and_takes_it_away(windows):
    assert startup.can() and not startup.is_on()
    startup.set_on(True)
    said = windows.keys[startup.RUN_KEY]["Job Desk"]
    assert said.startswith('"') and "uvw.exe" in said and said.endswith("job-apply-desk --no-browser")
    # the installer's own shortcut, its {app} and {#Python} filled in
    iss = (config.PLUGIN_ROOT / "setup" / "windows" / "JobDeskSetup.iss").read_text(encoding="utf-8")
    assert f'#define Python "{startup.PYTHON}"' in iss
    shortcut = re.search(r'Name: "\{autoprograms\}\\Job Desk".*?Parameters: "(.*?)"; Working', iss).group(1)
    wanted_ = shortcut.replace('""', '"').replace("{#Python}", startup.PYTHON).replace(
        "{app}\\plugin\\server", str(config.PLUGIN_ROOT / "server"))
    assert said.split('uvw.exe" ', 1)[1] == f"{wanted_} --no-browser"
    assert startup.is_on()
    startup.set_on(False)
    startup.set_on(False)  # (twice is no error)
    assert windows.keys[startup.RUN_KEY] == {} and not startup.is_on()


def test_each_desk_folder_has_a_start_of_its_own(windows, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("JOB_APPLY_HOME")
    monkeypatch.setattr(config, "USUAL_HOME", "~/.job-apply")
    startup.set_on(True)
    first = windows.keys[startup.RUN_KEY]["Job Desk"]
    assert "--folder" not in first
    sams = tmp_path / "Sam Rivera" / ".job-apply"
    monkeypatch.setenv("JOB_APPLY_HOME", str(sams))
    assert not startup.is_on()
    startup.set_on(True)
    [(mine, said)] = [(k, v) for k, v in windows.keys[startup.RUN_KEY].items() if k != "Job Desk"]
    assert mine.startswith("Job Desk (") and said.endswith(f'--no-browser --folder "{sams}"')
    assert windows.keys[startup.RUN_KEY]["Job Desk"] == first and startup.is_on()
    startup.mend()
    assert windows.keys[startup.RUN_KEY] == {"Job Desk": first, mine: said}
    startup.set_on(False)
    assert windows.keys[startup.RUN_KEY] == {"Job Desk": first}


def test_a_folder_moved_for_the_whole_account_keeps_its_one_start(windows, monkeypatch, tmp_path):
    """JOB_APPLY_HOME set in the person's own environment (HKCU\\Environment): sign-in starts that folder's desk with
    no --folder, so the value from before stays the one the switch shows and removes."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(config, "USUAL_HOME", "~/.job-apply")
    moved = tmp_path / "JobDesk"
    monkeypatch.setenv("JOB_APPLY_HOME", str(moved))
    windows.keys["Environment"] = {"JOB_APPLY_HOME": str(moved)}
    windows.keys[startup.RUN_KEY]["Job Desk"] = startup.command()  # (written before each folder had its own)
    assert startup.name() == "Job Desk" and "--folder" not in startup.command() and startup.is_on()
    monkeypatch.setenv("JOB_APPLY_HOME", "~/.job-apply")  # (sign-in wouldn't start this one without naming it)
    assert startup.name() != "Job Desk" and "--folder" in startup.command() and not startup.is_on()
    monkeypatch.setenv("JOB_APPLY_HOME", str(moved))
    startup.set_on(False)
    assert windows.keys[startup.RUN_KEY] == {}


def test_the_desk_started_for_a_folder_uses_that_folder(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(desk_open, "running_desk", lambda port: seen.append(str(config.home())))
    monkeypatch.setattr(desk_link, "find", lambda: None)
    monkeypatch.setattr(desk_module, "serve", lambda port, open_browser: 0)
    monkeypatch.setenv("JOB_APPLY_HOME", str(tmp_path / "first"))
    assert desk_open.main(["--no-browser", "--folder", str(tmp_path / "sam's desk")]) == 0
    assert seen == [str(tmp_path / "sam's desk")]


def test_turned_off_under_startup_apps_it_reads_as_off_until_switched_on_again(windows):
    startup.set_on(True)
    windows.keys[startup.APPROVED_KEY] = {"Job Desk": b"\x03\x00\x00\x00"}
    assert not startup.is_on()
    windows.keys[startup.APPROVED_KEY] = {"Job Desk": b"\x02\x00\x00\x00"}
    assert startup.is_on()
    windows.keys[startup.APPROVED_KEY] = {"Job Desk": b"\x03\x00\x00\x00"}
    startup.set_on(True)
    assert startup.is_on() and windows.keys[startup.APPROVED_KEY] == {}


def test_an_update_that_changes_the_command_is_put_right_at_the_desks_start(windows, monkeypatch):
    startup.mend()
    assert windows.keys[startup.RUN_KEY] == {}  # (never added: the switch is the person's)
    startup.set_on(True)
    windows.keys[startup.APPROVED_KEY] = {"Job Desk": b"\x03\x00\x00\x00"}
    monkeypatch.setattr(startup, "PYTHON", "9.99")
    startup.mend()
    assert windows.keys[startup.RUN_KEY]["Job Desk"] == startup.command() and "9.99" in startup.command()
    assert not startup.is_on()  # (turned off under Startup apps: it stays off)
    del windows.keys[startup.RUN_KEY]
    startup.mend()


def test_the_uninstaller_takes_the_value_away_and_setup_never_adds_it():
    iss = (config.PLUGIN_ROOT / "setup" / "windows" / "JobDeskSetup.iss").read_text(encoding="utf-8")
    section = iss.split("[Registry]", 1)[1].split("\n[", 1)[0]
    entries = [x for x in section.splitlines() if x.startswith("Root:")]
    assert len(entries) == 1 and f'Subkey: "{startup.RUN_KEY}"' in entries[0]
    assert 'ValueType: none; ValueName: "Job Desk"' in entries[0]
    assert "Flags: dontcreatekey uninsdeletevalue" in entries[0]


def test_the_route_sets_it_and_turning_autopilot_on_never_does(auto, windows):
    assert post(auto, "/api/settings", {"autopilot": True})[0] == 200
    assert windows.keys[startup.RUN_KEY] == {}  # (offered on the page, never set)
    assert post(auto, "/api/settings", {"start_at_sign_in": "yes"})[0] == 400
    assert post(auto, "/api/settings", {"start_at_sign_in": True})[0] == 200
    assert startup.is_on() and auto.state()["startup"] == {"can": True, "on": True}
    windows.refuses = True
    code, said = post(auto, "/api/settings", {"start_at_sign_in": False})
    assert code == 400 and "Windows didn't let the desk" in said["error"]


@needs_browser
@pytest.mark.parametrize("can", [True, False])
def test_settings_offers_the_switch_only_where_it_can_be(auto, monkeypatch, can):
    if can:
        reg = FakeWinreg()
        monkeypatch.setattr(startup, "_windows", lambda: True)
        monkeypatch.setattr(startup, "_winreg", lambda: reg)
        monkeypatch.setattr(updates, "installed_copy", lambda: True)

    async def steps(page):
        await page.wait_for_function("document.querySelector('#ap-sending').textContent !== ''")
        shown = await page.is_visible("#ap-start"), await page.is_visible("#ap-open-row")
        said = await page.inner_text("#ap-group")
        if can:
            await page.check("#ap-start")
            await page.wait_for_function("state.startup.on")
        return shown, said

    shown, said = on_the_page(auto, 1280, "settings/applying", steps)
    assert shown == (can, not can)
    assert ("Start the Job Desk when I sign in" in said) == can
    assert ("Autopilot works while the desk is open." in said) == (not can)
    if can:
        assert "Turn this on so it goes on by itself" in said and startup.is_on()


# ======================================================================================== two days, from the switch
@needs_browser
def test_two_days_from_the_switch_through_the_first_one_checked(srv, job_apply_home, monkeypatch):
    """End to end on a made-up employer site, with the desk served and the person's page open. Day one: autopilot is on
    and nothing is checked, so it takes up to the cap and two an employer, fills them and sends none. The person presses
    "Submit, and send the next ones for me" on one: that one goes, the others already waiting don't. Day two: it sends
    what passes the look, parks the rest, and leaves out an employer whose week is full."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    wanted(job_apply_home)
    desk = Desk(srv)
    clock = Clock(time.time())
    desk.autopilot.now = clock
    desk.autopilot.on, desk.autopilot.at, desk.autopilot.daily_cap = True, "00:00", 4
    desk.autopilot.sync()
    days = [[listing(1, "Acme Fab"), listing(2, "Acme Fab"), listing(3, "Acme Fab"), listing(4, "Beta Fab"),
             listing(5, "Gamma Fab"), listing(6, "Delta Fab")],
            [listing(7, "Acme Fab"), listing(8, "Delta Fab"), listing(9, "Gamma Fab"), listing(10, "Zeta Fab"),
             listing(11, "Eta Fab"), listing(12, "Theta Fab")]]
    posts: list[str] = []
    pages = {item["url"]: _form(item["company"], *(("Are you willing to repaint the moon?",)
                                                   if item["company"] == "Gamma Fab" else ()),
                                action=item["url"] + "/posted")
             for items in days for item in items}
    searches: list[int] = []

    async def find_jobs(auto: bool = False) -> None:
        searches.append(len(searches))
        desk.listings = days[searches[-1]]
        desk.search.update(status="done", at=clock.at)

    monkeypatch.setattr(desk, "find_jobs", find_jobs)

    def sent() -> list[int]:
        return sorted(int(u.removesuffix("/posted").rsplit("/", 1)[1]) for u in posts)

    def runs() -> dict[int, Run]:
        return {int(r.title.split()[1]): r for r in desk.applier.runs.values()}

    async def settled() -> None:
        await until(lambda: all(r.status in ("submitted", "needs_you", "ready") and not r.sending
                                for r in desk.applier.runs.values()) and not desk.applier._slots,
                    about=lambda: [(r.title, r.status, r.reason) for r in desk.applier.runs.values()])

    async def go():
        await _serve(srv, pages, posts)
        await desk.start(port=0, open_browser=False)
        try:
            await asyncio.sleep(0)
            desk.autopilot.started = clock.at - HOUR
            await desk.autopilot.tick()
            await settled()
            first_day = ({n: r.status for n, r in runs().items()}, sent(),
                         {s["url"].rsplit("/", 1)[1]: s["code"] for s in desk.autopilot.record()["skipped"]})
            first = runs()[1].job_id
            async with person_browser() as browser:
                page = await browser.new_page()
                await open_desk(page, desk, "home")
                page.on("dialog", lambda d: d.accept())
                await see_them(page)
                await page.click(f".task[data-task='{first}'] [data-open-row]")
                await page.click(f".task[data-task='{first}'] [data-job-act='send_next']")
                await until(lambda: runs()[1].status == "submitted" and not runs()[1].sending)
                await page.wait_for_function(
                    "document.querySelector('#ap-said').textContent.startsWith('Autopilot is on.')")
                await browser.close()
            await settled()
            checked = (sent(), {n: r.status for n, r in runs().items()})
            clock.at += DAY
            await desk.autopilot.tick()
            await settled()
            return first_day, checked
        finally:
            await desk.stop()

    (statuses, sent_one, skipped), (sent_checked, after) = run(go())
    # day one: four taken (the cap), two at Acme, nothing sent
    assert statuses == {1: "ready", 2: "ready", 4: "ready", 5: "needs_you"} and sent_one == []
    assert skipped == {"3": "employer_week"}, skipped
    # the person's own press sends that one alone
    assert sent_checked == [1] and after[2] == after[4] == "ready"
    # day two
    assert searches == [0, 1] and desk.autopilot.checked["job_id"] == runs()[1].job_id and desk.applier.auto_submit
    assert sent() == [1, 8, 10, 11], (sent(), [(r.title, r.reason) for r in desk.applier.runs.values()])
    assert runs()[9].status == "needs_you" and runs()[9].need == "questions"
    assert runs()[2].status == runs()[4].status == "ready"
    assert 7 not in runs() and 12 not in runs()  # (Acme's week is full; the day's four are taken)
    assert len(desk.autopilot.record()["taken"]) == 4
    ledger = srv.tracker().sends()
    assert [r["state"] for r in ledger].count("confirmed") == 4
    by_employer: dict[str, int] = {}
    for r in ledger:
        if r["state"] != "taken":
            by_employer[r["employer"]] = by_employer.get(r["employer"], 0) + 1
    assert max(by_employer.values()) <= 2, by_employer


@pytest.mark.parametrize("how", ["skip_undone", "left_by_a_restart"])
def test_a_first_one_checked_later_never_sends_one_the_desk_said_it_wont(srv, job_apply_home, how):
    """A Skip undone stops at its review page, and a card a restart left is filled again but never sent: a first one
    checked afterwards turns neither into one autopilot sends."""
    desk = Desk(srv)
    a = desk.applier
    one, two = job(srv.tracker(), 1), job(srv.tracker(), 2, "Other Litho")
    r = a.enqueue(one, by="autopilot")
    a.enqueue(two, by="autopilot")
    if how == "skip_undone":
        r.started = True
        run(a.skip(one))
        run(a.unskip(one))
        assert r.status == "queued"
    else:
        r.status, r.need, r.left_at_restart, r.first_wait = "needs_you", "restarted", True, False
    a.send_the_next(999)
    assert not r.submit and a.runs[two].submit


def test_one_queued_unsent_is_still_one_to_send_after_a_restart(srv, job_apply_home):
    one = job(srv.tracker(), 1)
    keeping(srv).enqueue(one, by="autopilot")
    after = restarted(srv)
    after.send_the_next(999)
    assert after.runs[one].submit


# ================================================================================= what the review of the package found
def two_desks(srv, job_apply_home) -> tuple[Desk, Desk]:
    """Desk A, which the person uses, and another open desk B that read the same desk.json when it started."""
    wanted(job_apply_home)
    a = Desk(srv)
    a.autopilot.change({"autopilot": True})
    a.autopilot.check(9)
    a.applier.auto_submit = True
    a._save_settings()
    b = Desk(srv)
    assert b.autopilot.on and b.applier.auto_submit
    a.autopilot.change({"autopilot": False, "autopilot_checked": None})
    a.applier.auto_submit = False
    a._save_settings()
    return a, b


def saved_settings(job_apply_home) -> dict:
    return json.loads((job_apply_home / "desk.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("how", ["its own save", "a takeover", "a look", "the press"])
def test_another_desk_never_keeps_or_writes_back_switches_turned_off(srv, job_apply_home, monkeypatch, how):
    a, b = two_desks(srv, job_apply_home)
    if how == "its own save":
        b.saw()
        said = saved_settings(job_apply_home)
        assert (said["autopilot"], said["auto_submit"], said["autopilot_checked"]) == (False, False, None)
        return
    if how == "a takeover":
        monkeypatch.setattr(pipeline, "_take_queue_lock", lambda: "mine")
        b.applier._lock_refused = True
        b.applier.restore()
    elif how == "a look":
        run(b.autopilot.tick())
    else:
        assert b.applier.taken_sends() is False
    assert (b.autopilot.on, b.applier.auto_submit, b.autopilot.checked) == (False, False, None)


def test_a_desk_json_that_cant_be_read_sends_nothing(srv, job_apply_home):
    a, b = two_desks(srv, job_apply_home)
    a.autopilot.change({"autopilot": True})
    a.autopilot.check(9)
    a._save_settings()
    assert a.applier.taken_sends() is True
    (job_apply_home / "desk.json").write_text("{torn", encoding="utf-8")
    assert a.applier.taken_sends() is False


@pytest.mark.parametrize("holds", [b"{torn", b"", b"\x00\x00\x00\x00", b"[1]", b"\xff\xfe{"])
@pytest.mark.parametrize("when", ["at the start", "as it runs"])
def test_a_damaged_settings_file_is_put_aside_and_the_desk_goes_on(srv, job_apply_home, holds, when):
    """A power cut's file: it stays so for good, so the desk would have picked and sent nothing until the person moved
    the file away. Both sending switches are off, the page says why, and what is set next is kept."""
    if when == "as it runs":
        desk, _ = two_desks(srv, job_apply_home)
        desk.autopilot.change({"autopilot": True})
        desk.applier.auto_submit = True
        desk._save_settings()
    (job_apply_home / "desk.json").write_bytes(holds)
    if when == "at the start":
        desk = Desk(srv)
    assert desk.applier.taken_sends() is False and not desk.applier.auto_submit and not desk.autopilot.on
    assert (job_apply_home / "desk-damaged.json").read_bytes() == holds
    assert "were damaged" in desk.state()["settings_problem"]
    assert post(desk, "/api/settings", {"autopilot": True, "min_pay": 70000})[0] == 200
    assert desk.state()["settings_problem"] is None
    now = saved_settings(job_apply_home)
    assert (now["autopilot"], now["auto_submit"], now["min_pay"]) == (True, False, 70000)


@pytest.mark.parametrize("restart_hold", [False, True])
def test_the_persons_pause_holds_on_the_desk_that_takes_the_queue_over(srv, job_apply_home, restart_hold):
    kept = {"paused": True, "jobs": [], **({"restart_hold": True} if restart_hold else {})}
    pipeline.queue_path().parent.mkdir(parents=True, exist_ok=True)
    pipeline.queue_path().write_text(json.dumps(kept), encoding="utf-8")
    applier = keeping(srv)
    applier._restore_queue(takeover=True)
    assert applier.paused is not restart_hold


def test_the_persons_press_never_erases_autopilots(job_apply_home):
    t = Tracker()
    one, two, three = job(t, 1, "Fab 1"), job(t, 2, "Fab 2"), job(t, 3, "Fab 3")
    assert press(t, one, cap=2, ends="unconfirmed") == ""
    assert press(t, one, by="person") == ""  # (and the person's confirms it: it is settled, and still counted today)
    assert press(t, two, cap=2) == ""
    assert t.may_press(three, "autopilot", 2, 2, NOON) == "day_full"
    ids = [job(t, n, f"Fab {n}") for n in range(4, 8)]
    for job_id in ids[:3]:
        assert press(t, job_id, ends="unconfirmed") == ""
        assert press(t, job_id, by="person", ends="unconfirmed") == ""  # (pressed again, still no confirmation)
    assert t.may_press(ids[3], "autopilot", 10, 2, NOON + 60) == "unconfirmed"


@pytest.mark.parametrize("how", ["merged", "maybe the same"])
def test_a_job_that_turns_out_to_be_the_persons_is_left_to_them(auto, how):
    t = auto.srv.tracker()
    mine = t.upsert({"url": "https://www.linkedin.com/jobs/view/4012345678", "title": "Technician",
                     "company": "Acme Fab", "location": "Chandler, AZ", "source": "claude"})[0]["id"]
    two = [{**listing(n, "Acme Fab"), "title": "Technician", "external_id": f"JR10000{n}"} for n in (1, 2)]
    if how == "maybe the same":
        t.conn.execute("UPDATE jobs SET created_at = '2026-10-20T10:00:00+00:00' WHERE id = ?", (mine,))
        t.conn.commit()
        two = two[:1]
    auto.listings = two
    run(auto.autopilot.tick())
    assert mine not in auto.applier.runs and row(t, mine) is None
    assert not [j for j in auto.applier.runs if t.maybe_same(j)]
    codes = [s["code"] for s in auto.autopilot.skipped()]
    assert ("theirs_to_send" if how == "merged" else "maybe_same") in codes, codes


def test_a_job_list_that_cant_be_read_takes_nothing(auto, monkeypatch):
    real = auto.state
    monkeypatch.setattr(auto, "state", lambda: {**real(), "tracker_problem": "database is locked"})
    run(auto.autopilot.tick())
    assert not auto.applier.runs and auto.autopilot.record()["ended"] is None and auto.autopilot.due()
    monkeypatch.setattr(auto, "state", real)
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 2


def test_an_employers_other_names_still_count_while_the_lists_cant_be_read(job_apply_home, monkeypatch):
    """A list file held by another program for a moment: the names read before it are still each employer's."""
    from job_apply import tracker as tracker_module

    name, other = "TSMC Arizona", "TSMC"
    assert tracker_module.week_key(name) == tracker_module.week_key(other)

    def held(*a):
        raise PermissionError("locked")

    monkeypatch.setattr(search, "employer_lists", held)
    listed = tracker_module._listed_names(fresh=True)
    assert tracker_module.week_key(name, listed) == tracker_module.week_key(other, listed)


@pytest.mark.parametrize("which", ["daily_cap", "per_employer_week"])
def test_a_limit_lowered_while_the_press_is_prepared_is_obeyed(srv, job_apply_home, monkeypatch, which):
    """Two went today at this employer, and the person lowers the limit to 2 while the desk looks for the button: the
    third isn't sent. It waits for their Submit in the job list too, not as one only begun."""
    wanted(job_apply_home)
    desk = Desk(srv)
    a, t = desk.applier, srv.tracker()
    desk.autopilot.change({"autopilot": True, "daily_cap": 5, "per_employer_week": 5})
    desk.autopilot.check(9)
    a.auto_submit = True
    one = job(t, 1)
    for n in (2, 3):
        press(t, job(t, n), cap=5, per_employer=5, now=time.time())
    t.update(one, status="in_progress")
    r = a.enqueue(one, submit=True, by="autopilot")
    pressed = passing_page(srv, monkeypatch, one)

    async def buttons():
        desk.autopilot.change({which: 2})
        return [{"id": "send", "text": "Submit Application"}]

    monkeypatch.setattr(srv.browser, "find_submit", buttons)
    r.status = "running"
    run(a._submit(r, by_person=False))
    assert not pressed and r.status == "ready", r.reason
    assert ("limit of 2" if which == "daily_cap" else "2 went to this employer") in r.reason, r.reason
    assert (row(t, one)["state"], t.get(one)["status"]) == ("taken", "ready_to_submit")


@pytest.mark.parametrize("off", ["nothing", "submit for me", "autopilot", "pause"])
def test_a_switch_turned_off_while_the_press_is_prepared_is_obeyed(srv, job_apply_home, monkeypatch, off):
    wanted(job_apply_home)
    desk = Desk(srv)
    a = desk.applier
    desk.autopilot.change({"autopilot": True})
    desk.autopilot.check(9)
    a.auto_submit = True
    desk.autopilot.sync()
    one = job(srv.tracker(), 1)
    r = a.enqueue(one, submit=True, by="autopilot")
    pressed = passing_page(srv, monkeypatch, one)

    async def buttons():  # (the person, while the desk looks for the button)
        if off == "submit for me":
            a.auto_submit = False
        elif off == "autopilot":
            desk.autopilot.on = False
        elif off == "pause":
            a.pause_queue()
        return [{"id": "send", "text": "Submit Application"}]

    monkeypatch.setattr(srv.browser, "find_submit", buttons)
    r.status = "running"
    srv.tracker().update(one, status="in_progress")
    run(a._submit(r, by_person=False))
    assert r.look_at == [] and not r.went_in.over.looks, r.look_at
    if off == "nothing":  # (the page is one the check passes: nothing turned off, it goes)
        assert pressed == ["send"] and r.status == "submitted", r.reason
        return
    assert not pressed and r.status == "ready", r.reason
    assert srv.tracker().get(one)["status"] == "ready_to_submit"  # (never left as one only begun)
    assert ("paused" if off == "pause" else "turned off") in r.reason
    assert row(srv.tracker(), one)["state"] == "taken"


def test_a_refused_employers_next_job_waits(auto):
    a = auto.applier
    one, two = job(auto.srv.tracker(), 1, "Acme Fab"), job(auto.srv.tracker(), 2, "Acme Fab")
    a.enqueue(two, by="autopilot")
    history.append(line("Acme Fab", 60, code="site_blocks", job_id=one))
    assert not a._site_free(two) and "left alone" in a.runs[two].reason
    a.pressed.add(two)  # (the person's own press goes)
    assert a._site_free(two)


def test_a_restart_keeps_the_bot_check_holding_the_employers_jobs(srv, job_apply_home):
    t = srv.tracker()
    one, two = job(t, 1), job(t, 2)
    before = keeping(srv)
    before.enqueue(two, by="autopilot")
    begun(before, one, need="bot_check", code="bot_check")
    for _ in range(2):  # (and at the next restart too)
        after = restarted(srv)
        assert after.runs[one].need == "restarted" and not after._site_free(two)
        assert "asking for a check" in after.runs[two].reason
        after._queue_owner = True
        after._save_queue()
    run(after.skip(one))
    assert after._site_free(two)


def test_an_employer_only_a_list_update_names_is_left_out(auto, monkeypatch):
    monkeypatch.setattr(autofill, "pack_added_employers", lambda companies: {c for c in companies if c == "Beta Fab"})
    run(auto.autopilot.tick())
    assert taken(auto) == ["Acme Fab"]
    assert [(s["company"], s["code"]) for s in auto.autopilot.skipped()] == [("Beta Fab", "new_employer")]


@pytest.mark.parametrize("said, listed", [("Tokyo Electron", "Tokyo Electron (TEL)"), ("TEL", "Tokyo Electron (TEL)"),
                                          ("Ultra Clean Holdings, Inc.", "Ultra Clean Holdings (UCT)"),
                                          ("Example Fab (EF)", "Example Fab")])
def test_the_week_counts_the_employers_other_names(job_apply_home, said, listed):
    t = Tracker()
    first, second, third = job(t, 1, said), job(t, 2, said), job(t, 3, listed)
    assert press(t, first, by="person") == "" and press(t, second, by="person") == ""
    assert t.may_press(third, "autopilot", 10, 2, NOON) == "employer_week"
    assert t.week_counts(NOON)[week_key(listed)] == 2


def test_the_persons_apply_goes_ahead_of_autopilots(srv):
    t = srv.tracker()
    mine, theirs, later = [job(t, n) for n in (1, 2)], job(t, 3), job(t, 4)
    applier = Applier(srv)
    for job_id in mine:
        applier.enqueue(job_id, by="autopilot")
    applier.enqueue(theirs, by="person")
    applier.enqueue(later, by="person")
    assert [j for _, j in applier.tasks] == [theirs, later, *mine]


def test_turning_it_off_takes_what_it_queued_out(auto):
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 2
    theirs = job(auto.srv.tracker(), 7)
    auto.applier.enqueue(theirs)
    assert auto.autopilot.change({"autopilot": False}) == 2
    assert list(auto.applier.runs) == [theirs] and [j for _, j in auto.applier.tasks] == [theirs]
    assert not auto.srv.tracker().sends()


def test_todays_counts_say_what_happened(auto):
    ids = waiting_jobs(auto)
    t, a = auto.srv.tracker(), auto.applier
    t.take(ids["first"], NOON - 3 * DAY)
    assert press(t, ids["first"], by="person", now=NOON) == ""  # (autopilot filled it, the person sent it)
    a.runs.pop(ids["first"])
    a.runs[ids["second"]].status, a.runs[ids["second"]].again_at = "failed", NOON + 60
    a.runs[ids["asked"]].need = "tailor"
    said = auto.autopilot.state()["today"]
    assert (said["sent"], said["waiting"]) == (1, 2), said  # (the maybe-sent and the CAPTCHA wait)


@pytest.mark.parametrize("how", ["due", "off"])
def test_a_second_try_that_wont_come_is_no_longer_promised(srv, job_apply_home, how):
    a = Applier(srv)
    r = a.enqueue(job(srv.tracker(), 1), by="autopilot")
    a.tasks.clear()
    r.status, r.started = "failed", True
    r.reason = "The browser window was closed. The desk tries it once more at 6:18 AM."
    r.again_at = time.time() - 1 if how == "due" else time.time() + 600
    if how == "due":
        a.taken_may_go = lambda: False
        a._again_due()
    else:
        a.autopilot_off()
    assert r.again_at == 0 and r.reason == ("The browser window was closed. Press Try again to start this application "
                                            "again.")


@pytest.mark.parametrize("dont_wait", [False, True])
def test_the_words_for_going_on_name_the_right_reason(auto, monkeypatch, dont_wait):
    a = auto.applier
    a.dont_wait = dont_wait
    r = a.runs[1] = Run(1, "Technician", "Acme Fab", by="autopilot", status="needs_you", need="email_code",
                        blocking=True, reason="The site emailed you a code.", paused_at=time.time(),
                        active_at=time.time(), mail_done=True)

    async def no(*_a, **_k):
        return False

    monkeypatch.setattr(a, "_moved_on", no)
    monkeypatch.setattr(a, "_check_mail_safely", no)
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(a, "_poll_for", lambda _r: 0.01)
    run(a._tick())
    assert ("Keep other jobs going is on" in r.reason) == dont_wait and "went ahead" in r.reason


@pytest.mark.parametrize("why", [False, True])
def test_the_12_hour_search_runs_while_autopilot_is_held(auto, why):
    auto.auto_search = True
    auto.troubleshoot = why
    assert post(auto, "/api/search", {"auto": True}) == (200, {"started": why})


def test_an_update_that_finished_leaves_autopilot_going(job_apply_home, monkeypatch):
    record = updates.updates_folder() / updates.UPDATED_TO
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{config.plugin_version()}\n{updates.WAS_GOING}\n", encoding="utf-8")
    check = updates.UpdateCheck()
    check.note_updated()
    assert check.unpause_queue and check.updated_to == config.plugin_version()


# ------------------------------------------------------------- the pass and the day
def store(n: int, town: str) -> dict:
    return {**listing(n, "Acme Stores"), "title": "Cashier", "location": f"{town}, AZ",
            "url": f"https://careers.acme.example/job/{n}"}


@pytest.mark.parametrize("first", ["the person's", "autopilot's"])
def test_one_store_of_a_chain_under_way_takes_no_other(auto, first):
    auto.listings = [store(1, "Chandler"), store(2, "Mesa"), store(3, "Tempe")]
    if first == "the person's":
        auto.apply([auto.listings[0]["url"]], [], submit=False)
    else:
        run(auto.autopilot.tick())
    for r in auto.applier.runs.values():
        r.status = "ready"
    for _ in range(3):
        auto.clock.at += DAY
        auto.search["at"] = auto.clock.at
        run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 1


def test_a_cleared_store_opens_no_other(auto):
    auto.listings = [store(1, "Chandler"), store(2, "Mesa")]
    run(auto.autopilot.tick())
    auto.applier.clear_queue()
    auto.clock.at += DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert not auto.applier.runs


def searches(auto, monkeypatch) -> None:
    """The desk's own search, of made-up sites (the test's client answers for them)."""
    monkeypatch.setattr(auto, "find_jobs", Desk.find_jobs.__get__(auto))
    monkeypatch.setattr(auto.srv, "search_company_jobs", auto.real_search)
    auto.fetch = reader([])


def test_a_search_no_site_answered_keeps_the_openings_and_looks_again(auto, job_apply_home, monkeypatch):
    """The page says a lost connection once, not once an employer: the day's pass took that for a search that was done,
    and never looked again."""
    wanted(job_apply_home, titles=["Technician", "Field Service Engineer"], locations=["AZ"])
    down, _ = shared_systems(job_apply_home, monkeypatch, "ab")
    searches(auto, monkeypatch)
    run(auto.find_jobs())
    assert len(auto.listings) == 3 and auto.search["status"] == "done"
    down.update(["boards-api", "sitea", "siteb"])
    auto.search["at"] = NOON - 7 * HOUR
    run(auto.autopilot.tick())
    assert list(auto.search["errors"]) == ["Your connection"] and auto.search["at"] == NOON - 7 * HOUR
    assert [bool(r.get("as_of")) for r in auto.listings] == [True] * 3
    assert auto.search["status"] == "failed" and not auto.applier.runs, auto.search
    assert auto.autopilot.record()["ended"] is None and not auto.autopilot.due()
    assert auto.autopilot.next_at("") == NOON + 15 * 60
    for _ in range(3):  # (after the last try it picks from what is there, and the day is done)
        auto.clock.at += 15 * 60
        run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 3 and auto.autopilot.record()["ended"] == auto.clock.at


def test_a_job_system_that_is_down_is_no_lost_connection(auto, job_apply_home, monkeypatch):
    """One employer answered, with nothing: its system's one line for the others doesn't make it three of three."""
    wanted(job_apply_home, locations=["AZ"])
    down, _ = shared_systems(job_apply_home, monkeypatch, "ab")
    down.update(["sitea", "siteb"])
    searches(auto, monkeypatch)
    run(auto.find_jobs())
    assert auto.search["status"] == "done" and not auto.search["unreachable"] and not auto.listings, auto.search


def test_a_search_says_how_many_it_asked(srv):
    import httpx

    from job_apply import search

    async def go():
        def refuse(request):
            raise httpx.ConnectError("getaddrinfo failed", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
            return await search.search_companies("Technician", client=client, companies=[
                {"name": "Acme Fab", "search": {"greenhouse": "acme"}}, {"name": "By Hand Co"}])

    out = run(go())
    assert out["asked"] == 1 and list(out["errors"]) == ["Acme Fab"] and not out["results"]


def test_titles_changed_while_it_searches_are_searched_again(auto, monkeypatch):
    searches = []

    async def recommend(*a, **k):
        searches.append(1)
        if len(searches) == 1:
            auto._forget_openings()  # (what /api/area does)
        return {"results": [listing(5, "Gamma Fab")], "query": "", "location": "", "errors": {}, "browser_only": []}

    monkeypatch.setattr(desk_module, "recommend", recommend)
    monkeypatch.setattr(auto, "find_jobs", Desk.find_jobs.__get__(auto))
    auto.search["at"] = NOON - 7 * HOUR
    run(auto.autopilot.tick())
    assert len(searches) == 2 and taken(auto) == ["Gamma Fab"]


def test_a_pass_made_with_the_clock_ahead_doesnt_stop_it(auto):
    auto.autopilot.daily_cap = 2
    auto.clock.at = NOON + 365 * DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 2
    auto.clock.at = NOON
    auto.listings = [listing(8, "Delta Fab")]
    auto.search["at"] = NOON
    run(auto.autopilot.tick())  # (the clock set right: that pass is today's, once)
    assert auto.autopilot.record()["day"] == datetime.fromtimestamp(NOON).date().isoformat()
    assert len(auto.applier.runs) == 2
    auto.clock.at = NOON + DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 3


def test_the_next_pass_said_stays_the_same_while_one_is_due(auto, monkeypatch):
    """The page asks every few seconds, and the whole state is sent again whenever a value in it changed."""
    monkeypatch.setattr(auto.autopilot, "_waits_said", lambda: "It begins once the search is done.")
    said = set()
    for _ in range(5):
        run(auto.autopilot.tick())
        said.add(auto.autopilot.state()["next"])
        auto.clock.at += 37.3
    assert said == {NOON}
    ran(auto, datetime.fromtimestamp(NOON))  # (over: the next day's, and that one's own moment once it's due)
    assert auto.autopilot.next_at("") == (TODAY + timedelta(days=1, hours=9)).timestamp()
    auto.clock.at = NOON + DAY
    assert auto.autopilot.next_at("") == NOON + DAY
    auto.clock.at -= HOUR  # (a clock set back never leaves it in the days to come)
    assert auto.autopilot.next_at("") == NOON + DAY - HOUR


def test_a_clock_set_back_since_the_desk_started_doesnt_hold_the_first_pass(auto):
    auto.autopilot.started = NOON + 7 * HOUR
    assert auto.autopilot.next_at("") == NOON
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 2


# ------------------------------------------------------------- on the page
@needs_browser
def test_a_time_typed_is_saved_whole(auto):
    auto.autopilot.on = False

    async def steps(page):
        await page.wait_for_function("document.querySelector('#ap-at').value === '09:00'")
        await page.focus("#ap-at")
        for key in "1030PM":
            await page.keyboard.press(key)
            await page.wait_for_timeout(150)
        await page.keyboard.press("Tab")
        await page.keyboard.press("Tab")
        await page.wait_for_function("state.settings.autopilot_at !== '09:00'")
        return await page.input_value("#ap-at")

    assert on_the_page(auto, 1280, "settings/applying", steps) == "22:30"
    assert auto.autopilot.at == "22:30"


@needs_browser
def test_jobs_held_since_a_restart_are_said_apart(auto):
    a = auto.applier
    for n, by in ((1, "person"), (2, "person"), (3, "autopilot")):
        job_id = job(auto.srv.tracker(), n, f"Fab {n}")
        a.runs[job_id] = Run(job_id, f"Technician {n}", f"Fab {n}", by=by, status="queued")
        a.tasks.append(("apply", job_id))
        if by == "person":
            a._restored_ids.add(job_id)

    async def steps(page):
        await page.wait_for_function("document.querySelector('#next-said').textContent !== ''")
        return (await page.inner_text("#next-said"), await page.inner_text("#next-act"),
                await page.inner_text("#tile-work"),
                await page.locator("[data-act=resume]:visible").all_inner_texts())

    said, button, tile, carry = on_the_page(auto, 1280, "home", steps)
    assert said == "The desk is filling 1 application. 2 of yours are held since the restart."
    assert button == "See the jobs" and "2 held since the restart" in tile
    assert carry == ["Carry on with the queue"]  # (once: in autopilot's line)


def test_the_queue_pauses_again_once_only_the_held_are_left(srv):
    a = Applier(srv)
    held, going = job(srv.tracker(), 1), job(srv.tracker(), 2)
    a.enqueue(held)
    a.paused = a._restore_held = True  # (as a restart leaves the person's)
    a.enqueue(going, by="autopilot")
    a._pause_as_things_stand()
    assert not a.paused
    a.tasks.remove(("apply", going))
    a._pause_as_things_stand()
    assert a.paused and a._restore_held
    a.enqueue(going)  # (autopilot's own try, say)
    a.runs[going].by = "autopilot"
    a._pause_as_things_stand()
    assert not a.paused and a._restored_ids == {held}


@needs_browser
def test_the_keyboard_stays_on_the_line(auto):
    ran(auto, datetime.fromtimestamp(NOON))

    async def steps(page):
        focused = "document.activeElement.dataset.act || document.activeElement.tagName"
        await page.focus(f"{_LINE} [data-act='pause']")
        await page.keyboard.press("Enter")
        await page.wait_for_selector(f"{_LINE} [data-act='resume']")
        first = await page.evaluate(focused)
        await page.keyboard.press("Enter")
        await page.wait_for_selector(f"{_LINE} [data-act='pause']")
        return first, await page.evaluate(focused)

    assert on_the_page(auto, 1280, "home", steps) == ("resume", "pause")


@needs_browser
def test_the_keyboard_goes_on_after_not_now(auto):
    auto.autopilot.on = False

    async def steps(page):
        await page.focus(f"{_LINE} [data-act='dismiss']")
        await page.keyboard.press("Enter")
        await page.wait_for_selector(_LINE, state="hidden")
        return await page.evaluate("document.activeElement.tagName")

    assert on_the_page(auto, 1280, "home", steps) != "BODY"


@needs_browser
def test_run_now_says_what_came_of_it_and_the_line_what_it_waits_for(auto, monkeypatch):
    auto.autopilot.daily_cap = 1
    run(auto.autopilot.tick())
    auto.clock.at += 60
    busy = {"on": False}
    monkeypatch.setattr(auto.autopilot, "_waits_said", lambda: "It begins once you are done." if busy["on"] else "")

    async def steps(page):
        await page.click(f"{_LINE} [data-act='ap-run']")
        await page.wait_for_function("document.body.textContent.includes('Today\\'s 1 are taken already.')")
        busy["on"] = True
        ran(auto, datetime.fromtimestamp(NOON - DAY))
        await page.wait_for_function("document.querySelector('#ap-said').textContent.includes('It begins once you')")

    on_the_page(auto, 1280, "home", steps)


def test_a_restart_beside_autopilots_job_pauses_again_once_only_the_persons_are_left(srv, job_apply_home):
    t = srv.tracker()
    held, going = job(t, 1), job(t, 2)
    before = keeping(srv)
    before.enqueue(held)
    before.enqueue(going, by="autopilot")
    after = restarted(srv, taken_may_go=lambda: True)
    assert not after.paused and after.held_jobs() == [held]
    after.tasks.remove(("apply", going))
    after._pause_as_things_stand()
    assert after.paused and after._restore_held


# ------------------------------------------------------------- the desk answers while it looks and picks
def counted(monkeypatch, *named) -> list[str]:
    """Each call to one of these (module or object, name), by name, as they come."""
    calls: list[str] = []
    for owner, name in named:
        def wrapped(real, said):
            def spy(*a, **kw):
                calls.append(said)
                return real(*a, **kw)
            return spy
        monkeypatch.setattr(owner, name, wrapped(getattr(owner, name), name))
    return calls


def test_the_queues_looks_read_no_list_and_no_history_while_jobs_rest(auto, monkeypatch):
    """Each look of the queue asks, for each of autopilot's waiting jobs, whether its employer rests: it listed every
    employer file and went through the whole history each time, and the desk froze for seconds."""
    a, t = auto.applier, auto.srv.tracker()
    for n in range(200):
        line(f"Fab {n}", 3 * DAY + n, outcome="ready", code="", job_id=1000 + n)
    line("Acme Fab", 60, code="site_blocks", job_id=900)
    ids = [job(t, 700 + n, "Acme Fab") for n in range(3)]
    for job_id in ids:
        a.enqueue(job_id, by="autopilot")
    assert not a._site_free(ids[0])
    calls = counted(monkeypatch, (search, "employer_lists"), (search, "_companies_in"), (history, "read"),
                    (history, "when"))
    for _ in range(10):
        assert not any(a._site_free(job_id) for job_id in ids)
        a.work_going()
    assert calls == []
    line("Acme Fab", 1, outcome="ready", code="", job_id=901)  # (a new line is still taken up at once)
    assert a._site_free(ids[0])


def test_a_weeks_count_looks_at_the_employer_files_once_however_many_were_sent(job_apply_home, monkeypatch):
    t = Tracker()
    for n in range(40):
        t.update(job(t, n, f"Fab {n % 20}"), status="applied")
    calls = counted(monkeypatch, (search, "employer_lists"))
    assert t.week_counts(time.time())["fab 1"] == 2
    assert len(calls) == 1
    assert t.may_press(job(t, 99, "Fab 1"), "autopilot", 10, 2, time.time()) == "employer_week"
    assert len(calls) == 2


def test_a_pass_looks_at_the_files_no_more_for_many_openings(auto, monkeypatch):
    auto.listings = [listing(n, f"Maker{n} Fab") for n in range(40)]
    for n in range(20):
        auto.srv.tracker().update(job(auto.srv.tracker(), n, f"Other {n}"), status="applied")
    calls = counted(monkeypatch, (search, "employer_lists"), (config, "pack_lists"))
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 10
    assert calls.count("pack_lists") <= 10 and calls.count("employer_lists") <= 10, calls


def test_a_pass_makes_the_openings_rows_off_the_desks_loop(auto, monkeypatch):
    on_the_loop: list[bool] = []
    real = auto._make_rows

    def make(*a):
        on_the_loop.append(threading.current_thread() is threading.main_thread())
        return real(*a)

    monkeypatch.setattr(auto, "_make_rows", make)
    run(auto.autopilot.tick())
    assert on_the_loop and on_the_loop[0] is False and len(auto.applier.runs) == 2


# ------------------------------------------------------------- a desk.json that can't be read just now
@contextlib.contextmanager
def locked(monkeypatch):
    """desk.json there and not to be read, as while another program holds it."""
    path, real = desk_module._settings_path(), Path.read_text

    def read_text(self, *a, **kw):
        if self == path:
            raise PermissionError("locked")
        return real(self, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", read_text)
        yield


def all_on(auto) -> None:
    auto.applier.auto_submit, auto.autopilot.checked = True, {"at": "2026-12-01", "job_id": 1}
    auto._save_settings()


def switches(job_apply_home) -> tuple:
    said = saved_settings(job_apply_home)
    return said["autopilot"], said["auto_submit"], said["autopilot_checked"]


def turned_off_elsewhere(job_apply_home) -> None:
    said = saved_settings(job_apply_home)
    said.update(autopilot=False, auto_submit=False, autopilot_checked=None)
    (job_apply_home / "desk.json").write_text(json.dumps(said), encoding="utf-8")


def test_a_settings_file_that_cant_be_read_is_never_written_over(auto, monkeypatch, job_apply_home):
    all_on(auto)
    turned_off_elsewhere(job_apply_home)
    with locked(monkeypatch):
        auto.saw()
        auto._save_settings()
    assert switches(job_apply_home) == (False, False, None)
    assert auto.autopilot._sends_now() is False and switches(job_apply_home) == (False, False, None)


@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_switch_pressed_while_the_file_cant_be_read_is_kept_and_said(auto, monkeypatch, job_apply_home, elsewhere):
    all_on(auto)
    if elsewhere:  # (off here by what this desk knows, while another turned it on since: the press still counts)
        auto.applier.auto_submit = False
        auto._save_settings()
        said = saved_settings(job_apply_home)
        said["auto_submit"] = True
        (job_apply_home / "desk.json").write_text(json.dumps(said), encoding="utf-8")
    with locked(monkeypatch):
        assert post(auto, "/api/settings", {"auto_submit": False})[0] == 200
        assert "isn't saved yet" in auto.state()["settings_problem"]
        assert auto.applier.taken_sends() is False
    assert saved_settings(job_apply_home)["auto_submit"] is True
    run(auto.autopilot.tick())  # (the next look writes it)
    assert saved_settings(job_apply_home)["auto_submit"] is False and auto.applier.auto_submit is False
    assert auto.state()["settings_problem"] is None


def test_while_the_file_cant_be_read_home_says_why_nothing_begins(auto, monkeypatch, job_apply_home):
    """Home's line said "Next: in a minute" for as long as it lasted, and Run now did nothing that showed."""
    all_on(auto)
    with locked(monkeypatch):
        run(auto.autopilot.tick())
        said = auto.state()["autopilot"]
        assert (said["why_code"], said["next"]) == ("settings", None) and "can't read its settings" in said["why_not"]
        assert auto.autopilot.run_now() is False and not auto.applier.runs
    run(auto.autopilot.tick())  # (read again: it goes on)
    assert auto.state()["autopilot"]["why_not"] == "" and len(auto.applier.runs) == 2


@needs_browser
def test_nothing_is_offered_while_the_switches_arent_known(auto, monkeypatch):
    """Off by default only: the file, once it's read, may say autopilot is on."""
    auto.autopilot.on = False

    async def steps(page):
        await page.wait_for_selector(f"{_LINE}:not([hidden])")
        return await page.evaluate(f"""() => {{ state.settings_problem = "x"; renderAutopilot();
                                       return document.querySelector("{_LINE}").hidden; }}""")

    assert on_the_page(auto, 1280, "home", steps) is True


def test_a_switch_turned_on_meanwhile_loses_to_another_desks_off(auto, monkeypatch, job_apply_home):
    all_on(auto)
    turned_off_elsewhere(job_apply_home)
    with locked(monkeypatch):
        post(auto, "/api/settings", {"autopilot": True})
    auto.refresh_settings()
    assert switches(job_apply_home) == (False, False, None) and not auto.autopilot.on


@pytest.mark.parametrize("unreadable", [False, True])
def test_nothing_is_sent_by_itself_for_the_person_while_the_file_cant_be_read(srv, job_apply_home, monkeypatch,
                                                                             unreadable):
    one = job(srv.tracker(), 1)
    desk = Desk(srv)
    a = desk.applier
    a.auto_submit = True
    desk._save_settings()
    presses = passing_page(srv, monkeypatch, one)
    r = a.runs[one] = Run(one, "Technician 1", "Example Fab")
    r.status, r.submit = "running", True
    with locked(monkeypatch) if unreadable else contextlib.nullcontext():
        run(a._submit(r, by_person=False))
    if unreadable:
        assert presses == [] and r.status == "ready" and "settings file" in r.reason, r.reason
    else:
        assert presses == ["send"] and r.status == "submitted", r.reason


# ------------------------------------------------------------- what the last check left open
def test_an_update_pressed_while_a_restart_holds_the_persons_jobs_is_not_their_pause(auto, srv, job_apply_home):
    a = auto.applier
    a._queue_owner = a._queue_restored = a.keep_queue = True
    mine = job(srv.tracker(), 1, "Acme Fab")
    a.enqueue(mine)
    a.paused = a._restore_held = True
    a._restored_ids = {mine}
    assert auto.autopilot.why_not() == ""
    auto._pause_for_update()
    record = updates.updates_folder() / updates.UPDATED_TO
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{config.plugin_version()}\n{updates.WAS_PAUSED}\n", encoding="utf-8")
    auto._save_settings()
    after = Desk(srv)
    after.applier.keep_queue = after.applier._queue_owner = after.applier._queue_restored = True
    after.applier._restore_queue()
    assert after.autopilot.why_not() == "" and after.applier.held_jobs() == [mine]


def test_an_earlier_search_that_reached_no_site_doesnt_hold_fresh_openings(auto):
    auto.search.update(at=NOON - HOUR, unreachable=True)
    run(auto.autopilot.tick())
    record = auto.autopilot.record()
    assert taken(auto) == ["Acme Fab", "Beta Fab"] and record["ended"] == NOON and "tries" not in record


def test_sends_at_an_employers_parent_count_for_its_week(job_apply_home):
    t = Tracker()
    first, second, third = job(t, 1, "TSMC"), job(t, 2, "TSMC"), job(t, 3, "TSMC Arizona")
    assert press(t, first, by="person") == "" and press(t, second, by="person") == ""
    assert t.may_press(third, "autopilot", 10, 2, NOON) == "employer_week"
    assert t.week_counts(NOON)[week_key("TSMC Arizona")] == 2


# ------------------------------------------------------------- with 0.4.88's search, which lists openings as they come
@pytest.mark.parametrize("begun_at", ["the rows", "the first job"])
def test_nothing_is_picked_while_a_search_runs(auto, monkeypatch, begun_at):
    """The person's Find jobs, pressed while the pass picks, puts its openings in the list one employer at a time: the
    pass stops there, and goes on once that search has ended."""
    rows, apply = auto._rows, auto.apply

    def search_begins(*a) -> None:
        if auto._search_task is None:
            auto._search_task = loop.create_task(asyncio.sleep(60))

    def as_the_rows_are_made(*a, **kw):
        if begun_at == "the rows" and not auto.applier.runs:
            loop.call_soon_threadsafe(search_begins)
        return rows(*a, **kw)

    def as_it_queues(*a, **kw):
        search_begins()
        return apply(*a, **kw)

    monkeypatch.setattr(auto, "_rows", as_the_rows_are_made)
    if begun_at == "the first job":
        monkeypatch.setattr(auto, "apply", as_it_queues)

    async def go():
        nonlocal loop
        loop = asyncio.get_running_loop()
        await auto.autopilot.tick()
        assert len(auto.applier.runs) == (begun_at == "the first job") and auto.autopilot.record()["ended"] is None
        await auto.autopilot.tick()
        assert auto.autopilot._waits_said() == "It begins once the search is done."
        auto._search_task.cancel()
        await asyncio.wait({auto._search_task})
        await auto.autopilot.tick()
        assert taken(auto) == ["Acme Fab", "Beta Fab"] and auto.autopilot.record()["ended"] == NOON

    loop: asyncio.AbstractEventLoop
    run(go())


def test_an_employer_whose_site_refused_the_search_is_left_alone(auto, job_apply_home, monkeypatch):
    """Its openings stay listed, as of the last search, and the person may apply to them; autopilot goes nowhere near a
    site that has just turned the desk away."""
    import httpx

    wanted(job_apply_home, titles=["Field Service Engineer"], locations=["AZ"])
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": name, "search": {"greenhouse": name.lower()}} for name in ("Alpha", "Bravo")]}), encoding="utf-8")
    refuses: set[str] = set()

    def answer(request):
        board = request.url.path.split("/")[3]
        return httpx.Response(403) if board in refuses else httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Field Service Engineer", "absolute_url": "", "location": {"name": "Phoenix, AZ"}}]})

    monkeypatch.setattr(search, "_plain_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(search, "RETRY_DELAY", 0)
    searches(auto, monkeypatch)
    run(auto.find_jobs())
    refuses.add("alpha")
    auto.search["at"] = NOON - 7 * HOUR
    run(auto.autopilot.tick())
    assert {r["company"]: bool(r.get("as_of")) for r in auto.listings} == {"Alpha": True, "Bravo": False}
    assert taken(auto) == ["Bravo"]
    assert [(s["company"], s["code"]) for s in auto.autopilot.skipped()] == [("Alpha", "resting")]
    refuses.clear()
    run(auto.find_jobs())  # (it answers again)
    auto.clock.at += DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert taken(auto) == ["Alpha"]


def test_a_site_that_refuses_is_no_lost_connection(auto, job_apply_home, monkeypatch):
    """A person's only employer turned the search away: it answered, so the page never asks about the internet."""
    import httpx

    wanted(job_apply_home, titles=["Field Service Engineer"], locations=["AZ"])
    (job_apply_home / "companies.yaml").write_text(yaml.safe_dump({"companies": [
        {"name": "Alpha", "search": {"greenhouse": "alpha"}}]}), encoding="utf-8")
    monkeypatch.setattr(search, "_plain_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(403))))
    monkeypatch.setattr(search, "RETRY_DELAY", 0)
    searches(auto, monkeypatch)
    run(auto.find_jobs())
    assert (auto.search["status"], auto.search["error"], auto.search["unreachable"]) == ("done", None, False)
    assert "Alpha" in auto.search["errors"]


def test_an_employer_on_a_host_that_asked_for_checks_comes_after_the_rest(auto):
    """As the queue puts them (likely_order): the best score on that host is taken after an opening elsewhere."""
    host = "wd5.myworkdayjobs.com"
    history.append({"job_id": 500, "company": "Walled Co", "ended": history.stamp(NOON - 2 * DAY), "need": "bot_check",
                    "outcome": "needs_you", "code": "bot_check", "host": f"walled.{host}"})
    auto.listings = [{**listing(1, "Acme Fab"), "url": f"https://acme.{host}/External/job/1", "ats": "workday"},
                     listing(2, "Beta Fab")]
    assert [j["company"] for j in desk_module.likely_order(auto.listings)] == ["Beta Fab", "Acme Fab"]
    auto.autopilot.daily_cap = 1
    run(auto.autopilot.tick())
    assert taken(auto) == ["Beta Fab"]


def as_of(auto, answer) -> list[int]:
    """The day's pass over one opening kept from an earlier search, whose address `answer` reads now; the jobs whose
    page is opened (none is: that's all it does)."""
    auto.listings = [{**listing(1, "Acme Fab"), "as_of": NOON - 2 * DAY, "read_plain": True,
                      "posting": {"title": "Technician 1", "description": "Repair the tools. " * 30}}]
    auto.fetch = answer
    opened: list[int] = []

    async def open_(r, fresh=False):
        opened.append(r.job_id)
        return False

    auto.applier._open = open_
    run(auto.autopilot.tick())
    return opened


async def nothing_said(job_id):
    """Applier.still_posted where the list no longer says anything of the opening (a search listed it anew)."""
    return None


def its_turn(auto) -> Run:
    [r] = auto.applier.runs.values()
    auto.applier.tasks.clear()
    run(auto.applier._drive(r))
    return r


def test_an_opening_gone_before_its_turn_is_skipped_and_counts_as_nothing_sent(auto):
    """Kept from an earlier search and taken, then read again just before its page would open: nothing went to that
    employer, so it takes no place of the day's nor of the week's."""
    from job_apply.postings import FetchError

    async def gone(url):
        raise FetchError(f"HTTP 404 from {url}", status=404)

    opened = as_of(auto, gone)
    assert taken(auto) == ["Acme Fab"] and auto.autopilot.state()["today"]["taken"] == 1
    r = its_turn(auto)
    assert (r.status, opened, auto.listings) == ("skipped", [], []) and "no longer posts it" in r.reason
    assert auto.autopilot.state()["today"] == {"taken": 0, "sent": 0, "filling": 0, "queued": 0, "waiting": 0}
    assert auto.srv.tracker().week_counts(auto.clock.at).get(week_key("Acme Fab"), 0) == 0
    auto.listings = [listing(2, "Acme Fab"), listing(3, "Acme Fab")]
    assert run(run_now(auto)) and len(auto.srv.tracker().sends()) == 2  # (the employer's two, still)


def test_a_posting_that_changed_waits_for_the_person_whatever_autopilot_does(auto):
    """Its card's Carry on is the person's: not the first one checked, nor a restart, nor another day's pass goes past
    it, and nothing is counted as sent."""
    from job_apply.postings import Posting

    async def other(url):
        return Posting(url=url, title="Payroll Manager", description="Run the payroll. " * 30, parse_method="page-text")

    opened = as_of(auto, other)
    r = its_turn(auto)
    assert (r.status, r.code, opened) == ("needs_you", "posting_changed", []), r.reason
    assert auto.autopilot.state()["today"] == {"taken": 1, "sent": 0, "filling": 0, "queued": 0, "waiting": 1}
    auto.applier.auto_submit = True
    auto.autopilot.check(999)
    auto.applier.send_the_next(999)
    auto.clock.at += DAY
    auto.search["at"] = auto.clock.at
    run(auto.autopilot.tick())
    assert (r.status, r.code, r.change_ok, opened) == ("needs_you", "posting_changed", False, [])
    auto.applier.keep_queue = auto.applier._queue_owner = auto.applier._queue_restored = True
    auto.applier._save_queue()
    after = restarted(auto.srv, _open=auto.applier._open, still_posted=nothing_said)
    [again] = after.runs.values()
    assert (again.by, again.status, again.change_ok) == ("autopilot", "queued", False)
    run(after._drive(again))
    assert (again.status, again.code, opened) == ("needs_you", "posting_changed", [])
    after.resume(again.job_id)
    run(after._drive(again))
    assert opened == [again.job_id]


@pytest.mark.parametrize("now", ["gone", "changed", "there"])
def test_a_job_filled_again_by_itself_has_its_posting_read_again_first(srv, job_apply_home, now):
    """A taken job begun before a restart is opened afresh, days later perhaps: it was opened unread, whatever its
    address had become."""
    one = job(srv.tracker(), 1)
    begun(keeping(srv), one)
    asked: list[int] = []
    opened: list[int] = []

    async def still_posted(job_id):
        asked.append(job_id)
        return {"gone": ("gone", "It's gone."), "changed": ("changed", "its page is another's"), "there": None}[now]

    async def open_(r, fresh=False):
        opened.append(r.job_id)
        return False

    after = restarted(srv, still_posted=still_posted, _open=open_)
    r = after.runs[one]
    after.tasks.clear()
    run(after._drive(r))
    assert asked == [one] and opened == ([one] if now == "there" else [])
    if now == "gone":
        assert r.status == "skipped" and srv.tracker().get(one)["status"] == "skipped"
    if now != "changed":
        return
    assert (r.status, r.code) == ("needs_you", "posting_changed"), r.reason
    after._save_queue()
    third = restarted(srv, still_posted=nothing_said, _open=open_)  # (its card not answered: asked again)
    r = third.runs[one]
    assert (r.held_why, r.submit) == ("restart", False)
    third.tasks.clear()
    run(third._drive(r))
    assert (r.status, r.code, opened) == ("needs_you", "posting_changed", [])
    third.resume(one)
    third.tasks.clear()
    run(third._drive(r))
    assert opened == [one]


@needs_browser
@pytest.mark.parametrize("page, ends", [
    ("ukg-cards.html", ("needs_you", "submit_failed")),  # (the control: pressed; the page only counts its presses)
    ("ukg-cards.html?bare&refuse", ("ready", "")),  # (a job still held, shown as ended)
    ("email-gate.html", ("needs_you", "sends_first")),
    ("eightfold-create-profile.html?full", ("needs_you", "profile_dialog"))])
def test_what_holds_submit_for_me_holds_autopilots_sends(srv, monkeypatch, page, ends):
    """A taken job goes through the same look before a send as any with "Submit for me": what 0.4.85 to 0.4.87 hold is
    held for autopilot too, and counts as nothing sent."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    name, _, query = page.partition("?")
    one = srv.add_job(url=fixture_url(f"site/{name}") + (f"?{query}" if query else ""), title="Technician",
                      company="Example Fab")["job"]["id"]
    a = Applier(srv)
    a.auto_submit = True

    async def go():
        a.start()
        try:
            r = a.enqueue(one, submit=True, by="autopilot")
            await until(lambda: r.status not in ("queued", "running") and not r.sending, about=state(r))
            return r
        finally:
            await a.stop()

    r = run(go())
    said = row(srv.tracker(), one)
    sent = ends[1] == "submit_failed"
    assert r.status == ends[0] and (not ends[1] or r.code == ends[1]), (r.status, r.code, r.reason, r.log)
    assert (said["state"], bool(said["auto_at"])) == ("unconfirmed" if sent else "taken", sent), said


# ------------------------------------------------------------- a step's button that may have sent the application
STEP = "https://careers.acme-fab.example"
THANKED = "<html><body><h1>Thank you for applying</h1></body></html>"
NO_WORDS = "<html><head><title>Careers</title></head><body><h1>All done, Jordan</h1><p>See you soon.</p></body></html>"


def step_two(*questions: str, button: str = "Continue") -> str:
    """A second step of _form's application, whose button posts to /sent."""
    asked = "".join(f'<label for="q{i}">{q} *</label><input id="q{i}" name="q{i}" required>'
                    for i, q in enumerate(questions))
    return ('<html><head><title>Acme Fab application</title></head><body><h1>Your contact details</h1><form '
            'method="post" action="/sent"><label for="em">Email *</label><input id="em" name="em" type="email" '
            f'required>{asked}<button type="submit">{button}</button></form></body></html>')


def a_desk_on(srv, job_apply_home, checked: bool = True) -> Desk:
    """A desk with autopilot on, its first application checked (else no step's button that may send is pressed:
    test_first_step.py)."""
    wanted(job_apply_home)
    desk = Desk(srv)
    desk.autopilot.change({"autopilot": True})
    if checked:
        desk.autopilot.check(0)
    desk._save_settings()
    a = desk.applier
    a.keep_queue = a._queue_owner = a._queue_restored = True
    return desk


def one_pass(srv, a: Applier, pages: dict, posts: list, begin, after=None) -> Run:
    async def go():
        await _serve(srv, pages, posts)
        if after is not None:
            await after()
        a.start()
        try:
            r = begin()
            await until(lambda: r.status not in ("queued", "running") and r.job_id not in a._slots, about=state(r))
            return r
        finally:
            await a.stop()

    return run(go())


def next_start(srv) -> Applier:
    """The desk's next start, on the queue it kept."""
    a = Desk(srv).applier
    a.keep_queue = a._queue_owner = True
    a._restore_queue()
    return a


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("steps, then", [(1, THANKED), (2, THANKED), (1, NO_WORDS), (2, NO_WORDS)])
def test_a_continue_that_sends_is_never_pressed_again_after_a_restart(srv, job_apply_home, monkeypatch, who, steps,
                                                                      then):
    """A last step whose button reads Continue and sends: the page after it is no further step of the application, so
    neither desk nor restart fills it again. The restart after that one keeps the card."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    pages = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"),
             ("POST", f"{STEP}/posted"): then if steps == 1 else step_two(), ("POST", f"{STEP}/sent"): then}
    posts: list[str] = []
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by=who))
    sent = [f"{STEP}/posted", f"{STEP}/sent"][:steps]
    assert posts == sent
    if then is THANKED:  # (said for what it is, never a step button not found)
        assert (r.need, r.code) == ("check_submit", "check_submit") and "thank you for applying" in r.reason, r.reason
    else:
        assert r.code == "no_step_button"
    for _ in range(2):
        after = next_start(srv)
        assert not after.tasks and after.runs[one].status == "needs_you"
        if who == "autopilot" or then is THANKED:
            assert after.runs[one].need == "check_submit" and after.runs[one].reason == pipeline.RESTART_MAYBE
            # (filled again, that same button sends it: said to be theirs)
            assert "nothing is sent" not in after.runs[one].reason and "left to you" in after.runs[one].reason
        after._save_queue()


@needs_browser
def test_a_desk_ended_during_the_press_keeps_that_it_may_have_sent(srv, job_apply_home, monkeypatch):
    """The program killed while the site takes the press: what the queue file held at that moment is all the next start
    has."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    kept: list[str] = []

    class Posts(list):
        def append(self, url):
            kept.append(pipeline.queue_path().read_text(encoding="utf-8"))

    one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue")}, Posts(),
             lambda: a.enqueue(one, submit=True, by="autopilot"))
    pipeline.queue_path().write_text(kept[0], encoding="utf-8")
    after = next_start(srv)
    assert not after.tasks and after.runs[one].need == "check_submit"


@needs_browser
@pytest.mark.parametrize("button", ["Continue", "Submit Application"])
def test_a_job_on_a_further_step_is_still_filled_again_after_a_restart(srv, job_apply_home, monkeypatch, button):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    pages = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"),
             ("POST", f"{STEP}/posted"): step_two("Which moon would you repaint?", button=button)}
    posts: list[str] = []
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert (r.need, posts, r.maybe_sent) == ("questions", [f"{STEP}/posted"], ""), r.reason
    after = next_start(srv)
    assert list(after.tasks) == [("apply", one)] and after.runs[one].held_why == "restart"


@needs_browser
def test_a_browser_closed_after_a_continue_that_sends_gets_no_second_try(srv, job_apply_home, monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 0)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    posts: list[str] = []

    class Closing(list):
        def append(self, url):
            posts.append(url)
            asyncio.get_running_loop().create_task(srv.browser._ctx.close())

    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue")}, Closing(),
                 lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [f"{STEP}/posted"] and not r.again_at
    assert (r.status, r.need) == ("needs_you", "check_submit") and "\u201cContinue\u201d" in r.reason, r.reason
    a._again_due()
    assert not a.tasks
    after = next_start(srv)
    assert not after.tasks and after.runs[one].need == "check_submit"


@needs_browser
@pytest.mark.parametrize("by", ["autopilot", ""])
def test_a_blank_page_after_a_continue_that_may_send_asks_whether_it_went_in(srv, job_apply_home, monkeypatch, by):
    """CI, Dec 31: the page after such a press read as blank said only that the site may be slow ("reload the page")."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "BLANK_PAGE_WAIT", 1.0)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    empty, posts = "<!doctype html><html><head></head><body></body></html>", []
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"), ("POST", f"{STEP}/posted"): empty,
                          f"{STEP}/posted": empty}, posts,
                 lambda: a.enqueue(one, submit=True, **({"by": by} if by else {})))
    assert posts == [f"{STEP}/posted"] and not r.again_at
    assert (r.status, r.need, r.code) == ("needs_you", "check_submit", "check_submit"), r.reason
    assert "I submitted it myself" in r.reason and "reload the page" not in r.reason


@needs_browser
@pytest.mark.parametrize("error", ["closed", "timeout"])
def test_the_one_more_try_never_sends_a_second_time(srv, job_apply_home, monkeypatch, error):
    """The browser lost, or the site not answering, right after the press that sent it: the try once more would fill it
    from its start and press Continue again."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 0)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    pages, posts = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"), ("POST", f"{STEP}/posted"): NO_WORDS}, []
    look, lost, cut = a._look, srv.browser.lost, []

    async def cut_short(*args, **kw):
        if posts and not cut:
            cut.append(True)
            raise asyncio.TimeoutError() if error == "timeout" else RuntimeError("Target page has been closed")
        return await look(*args, **kw)

    monkeypatch.setattr(a, "_look", cut_short)
    monkeypatch.setattr(srv.browser, "lost", lambda page: "browser" if cut == [True] and error == "closed"
                        else lost(page))
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    cut.append(False)  # (the browser is there again)
    a._again_due()
    if a.tasks:
        one_pass(srv, a, pages, posts, lambda: r)
    assert cut[0] and posts == [f"{STEP}/posted"], r.log
    assert r.need == "check_submit" and not r.again_at


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_a_site_error_after_a_step_that_may_send_is_not_tried_again_by_itself(srv, job_apply_home, monkeypatch, who):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "_retry_after", lambda: 600.0)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    broken = "<html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1></body></html>"
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"),
                          ("POST", f"{STEP}/posted"): broken}, [], lambda: a.enqueue(one, submit=True, by=who))
    assert r.code == "site_error" and not r.retry_at, (r.reason, r.log)


@needs_browser
def test_a_taken_jobs_tab_gone_after_such_a_press_isnt_opened_afresh_by_itself(srv, job_apply_home, monkeypatch):
    """The pass goes on by itself once more (a code read, say) with its tab gone: asked, not filled again. The person's
    Carry on opens it, and leaves the button that may have sent it to them."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    pages, posts = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"), ("POST", f"{STEP}/posted"): NO_WORDS}, []
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))

    async def close():
        await r.page.close()

    one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True), after=close)
    assert (r.need, posts) == ("check_submit", [f"{STEP}/posted"]), (r.reason, r.log)
    one_pass(srv, a, pages, posts, lambda: a.resume(one))
    assert (r.status, posts) == ("ready", [f"{STEP}/posted"]), (r.reason, r.log)
    one_pass(srv, a, pages, posts, lambda: a.submit_now(one))
    assert posts == [f"{STEP}/posted"] * 2


def saving(moves: str, heading: str = "Apply: Field Service Engineer", error: str = "") -> str:
    """A step whose Continue sends by script to /save. `moves`: the page's own code once that is answered (`a`), at
    the n-th press (`n`). `error`: words marked as an error that stand there all along."""
    alert = f'<div role="alert" class="error">{error}</div>' if error else ""
    return ('<html><head><title>Acme Fab application</title></head><body><h1 id="h">' + heading + f'</h1><form id="f">'
            f'{alert}<label for="fn">First Name *</label><input id="fn" name="fn" required><label for="ln">Last Name *'
            '</label><input id="ln" name="ln" required><button type="submit">Continue</button></form><script>let n=0;'
            'const go=()=>{document.body.innerHTML=' + json.dumps(step_two("Which moon would you repaint?")) + '};'
            'f.onsubmit=async e=>{e.preventDefault();n++;const send=()=>fetch("/save",{method:"POST"});'
            + moves + '}</script></body></html>')


SAVED = "const a=await send();"


@needs_browser
@pytest.mark.parametrize("who, moves, more, posted, ends", [
    # taken by the site, and nothing shown since: it may have gone in, so the person is asked
    ("autopilot", SAVED, {}, 1, "check_submit"),
    ("autopilot", SAVED, {"error": "Please enter your last name"}, 1, "check_submit"),
    # the person's own job too (the owner's call, Dec 31; it was pressed three times), a site's own error included
    ("person", SAVED, {}, 1, "check_submit"),
    ("person", SAVED + "if(n>1)go()", {}, 1, "check_submit"),
    ("person", SAVED, {"answers": [500]}, 1, "check_submit"),
    ("person", SAVED, {"error": "Please enter your last name"}, 1, "check_submit"),
    # the site is still at it: not pressed again under it, whoever's job it is
    ("autopilot", "await send();", {"answers": [None]}, 1, "check_submit"),
    ("person", "await send();", {"answers": [None]}, 1, "check_submit"),
    # a step slow to show is waited for
    ("autopilot", SAVED + "setTimeout(go,1500)", {}, 1, "questions"),
    ("person", SAVED + "setTimeout(go,1500)", {}, 1, "questions"),
    # pressed again as ever: a press the page lost, one the site turned down, and a step its page says isn't the last
    ("autopilot", "if(n>1){await send();go()}", {}, 1, "questions"),
    ("autopilot", SAVED + "if(a.ok)go()", {"answers": [422, 200]}, 2, "questions"),
    ("autopilot", SAVED + "if(n>1)go()", {"heading": "Current step 1 of 3"}, 2, "questions"),
    ("person", "if(n>1){await send();go()}", {}, 1, "questions"),
    ("person", SAVED + "if(a.ok)go()", {"answers": [422, 200]}, 2, "questions"),
    ("person", SAVED + "if(n>1)go()", {"heading": "Current step 1 of 3"}, 2, "questions"),
])
def test_a_step_the_site_took_is_not_pressed_again_while_nothing_shows(srv, job_apply_home, monkeypatch, who, moves,
                                                                      more, posted, ends):
    """A slow last step: the desk, seeing the page as it was, pressed its Continue two to four times in one pass, and
    the site took an application each time."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    posts: list[str] = []
    answers, more = list(more.get("answers", [])), {k: v for k, v in more.items() if k != "answers"}

    async def save(route):
        posts.append(route.request.url)
        status = answers.pop(0) if answers else 200
        if status is not None:
            await route.fulfill(status=status, content_type="application/json", body="{}")

    async def beside():
        await srv.browser._ctx.route(f"{STEP}/save", save)

    r = one_pass(srv, a, {f"{STEP}/apply/1": saving(moves, **more)}, [],
                 lambda: a.enqueue(one, submit=True, by=who), beside)
    assert (len(posts), r.need) == (posted, ends), (r.reason, r.log)
    if ends == "check_submit":
        assert "\u201cContinue\u201d" in r.reason and "may have gone in" in r.reason, r.reason
        # (what the page marks as wrong is on the card, as likely why nothing followed)
        assert ("The page says: Please enter your last name. Check your email" in r.reason) == ("error" in more)
        after = next_start(srv)
        assert not after.tasks and after.runs[one].need == "check_submit"
    else:
        assert not r.maybe_sent


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_their_press_that_takes_the_page_on_as_the_desk_would_press_isnt_followed_by_the_desks(
        srv, job_apply_home, monkeypatch, who):
    """The person presses Continue at the instant the desk reads that button for its own press, and the site shows the
    same form again: the desk forgot their press with its own that never came, and pressed that form's Continue (the
    review of 0.4.93)."""
    from playwright.async_api import Error as PlaywrightError

    from job_apply.browser import BrowserSession
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    form = _form("Acme Fab", button="Continue").replace("/posted", "/apply/1")
    pages, posts, theirs, real = {f"{STEP}/apply/1": form, ("POST", f"{STEP}/apply/1"): form}, [], [], \
        BrowserSession._clickable

    async def read(self, page, loc, *args, **kwargs):
        if not theirs and page.url == f"{STEP}/apply/1" and "Continue" in (await loc.inner_text(timeout=1000)):
            theirs.append(1)
            async with page.expect_navigation():
                await page.get_by_role("button", name="Continue").click()
            raise PlaywrightError("Locator.evaluate: Execution context was destroyed, most likely because of a "
                                  "navigation")
        return await real(self, page, loc, *args, **kwargs)

    monkeypatch.setattr(BrowserSession, "_clickable", read)
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by=who))
    assert theirs and len(posts) == 1 and r.need == "check_submit", (posts, r.reason, r.log)
    assert "You pressed \u201cContinue\u201d yourself" in r.reason, r.reason
    # (and so do its notes: they said "the site was sent something by" it, as if by the desk)
    assert any(line.startswith("you pressed \u201cContinue\u201d yourself") for line in r.log), r.log


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
def test_another_button_they_press_just_then_is_no_send(srv, job_apply_home, monkeypatch, who):
    """A "Show tips" of the page's own that posts to its site, pressed by the person as the desk's Continue was about
    to land, was said to have sent the application (the review of 0.4.94)."""
    from job_apply.browser import CHANGED_AS_PRESSED, BrowserSession
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    form = _form("Acme Fab", button="Continue").replace(
        "</form>", """</form><button type="button" onclick="fetch('/tips',{method:'POST'})">Show tips</button>""")
    posts, theirs, tips, real = [], [], [], BrowserSession._clickable

    async def beside():
        async def tip(route):
            tips.append(1)
            await route.fulfill(status=200, body="{}")
        await srv.browser._ctx.route(f"{STEP}/tips", tip)

    async def read(self, page, loc, *args, **kwargs):
        if not theirs and page.url == f"{STEP}/apply/1" and "Continue" in (await loc.inner_text(timeout=1000)):
            theirs.append(1)
            await page.get_by_role("button", name="Show tips").click()
            await page.wait_for_timeout(300)
            raise KeyError(CHANGED_AS_PRESSED)
        return await real(self, page, loc, *args, **kwargs)

    monkeypatch.setattr(BrowserSession, "_clickable", read)
    r = one_pass(srv, a, {f"{STEP}/apply/1": form}, posts,
                 lambda: a.enqueue(one, submit=True, by=who), beside)
    assert theirs and tips and len(posts) == 1 and r.reason.startswith("I pressed \u201cContinue\u201d"), (
        posts, r.reason, r.log)


@pytest.mark.parametrize("url, frame, method, kind, answer, says", [
    ("https://careers.acme-fab.example/save", "", "POST", "fetch", 200, "took"),
    ("https://api.acme-fab.example/save", "", "PUT", "xhr", 500, "took"),
    ("https://careers.acme-fab.example/save", "", "POST", "document", None, "waiting"),
    ("https://careers.acme-fab.example/save", "", "POST", "fetch", 422, ""),
    ("https://careers.acme-fab.example/save", "", "POST", "fetch", "net::ERR_CONNECTION_REFUSED", ""),
    ("https://careers.acme-fab.example/save", "", "POST", "fetch", "net::ERR_CONNECTION_RESET", "took"),
    ("https://boards.greenhouse.io/x", "https://boards.greenhouse.io/embed", "POST", "fetch", 200, "took"),
    ("https://boards.greenhouse.io/x", "", "POST", "fetch", 200, "took"),  # (a job system's own address)
    ("https://stats.example.net/hit", "", "POST", "fetch", 200, ""),
    ("https://careers.acme-fab.example/hit", "", "POST", "ping", 200, ""),
    ("https://careers.acme-fab.example/save", "", "GET", "fetch", 200, "")])
def test_what_a_press_sent_the_site(url, frame, method, kind, answer, says):
    from types import SimpleNamespace

    from job_apply import browser_tabs

    tab = SimpleNamespace(url=f"{STEP}/apply/1", main_frame=None)
    request = SimpleNamespace(url=url, method=method, resource_type=kind, frame=SimpleNamespace(url=frame or tab.url),
                              failure=answer if isinstance(answer, str) else None, is_navigation_request=lambda: False)
    at = time.monotonic()
    browser_tabs._note_sent(tab, request)
    if isinstance(answer, str):
        browser_tabs._note_failed(tab, request)
    elif answer:
        browser_tabs._note_status(tab, SimpleNamespace(url=url, status=answer, request=request, frame=None))
    assert browser_tabs.sent_since(tab, at) == says
    assert browser_tabs.sent_since(tab, time.monotonic() + 1) == "" and browser_tabs.sent_since(None, at) == ""


@pytest.mark.parametrize("kind, body, counts", [
    ("multipart/form-data; boundary=x", None, True), ("application/json", b'{"email":"Sam.Rivera@Example.com"}', True),
    ("application/x-www-form-urlencoded", b"mail=sam.rivera%40example.com", True),
    ("application/json", b'{"event":"click","page":"/apply/1"}', False), ("", None, False),
    # (an "@" alone is no application: a script's address, another's email; nor is what can't be read)
    ("application/json", b'{"src":"https://cdn.example/npm/lib@3.1/x.js","event":"click"}', False),
    ("application/json", b'{"contact":"help@counter.example"}', False),
    ("application/json", b'\x1f\x8b\x08\x00@ sam.rivera@example.com\xff\xfe', False)])
def test_a_form_sent_to_another_sites_server_counts_and_a_counter_doesnt(job_apply_home, kind, body, counts):
    from types import SimpleNamespace

    from job_apply import browser_tabs

    tab = SimpleNamespace(url=f"{STEP}/apply/1", main_frame=None)
    at = time.monotonic()
    browser_tabs._note_sent(tab, SimpleNamespace(
        url="https://api.smallvendor.example/v1/applications", method="POST", resource_type="fetch",
        frame=SimpleNamespace(url=tab.url), headers={"content-type": kind}, post_data_buffer=body))
    assert browser_tabs.sent_since(tab, at) == ("waiting" if counts else "")


NOTICES = {
    "privacy": ("Privacy Notice", "Please read our privacy notice. We process the personal data you give in this "
                "application as our privacy notice describes. By selecting I Agree you agree to the privacy notice."),
    "ai": ("Notice about AI screening", "We use artificial intelligence tools to help screen applications. By "
           "continuing you agree to the use of AI in the review of your application."),
    "terms": ("Terms of Use", "Please read and agree to the terms of use to continue with your application."),
}


def noticed(kind: str, then: str, form: str = "", opens: str = "f.onsubmit", tag: str = "h2") -> str:
    """A step whose Continue (`opens`: or its own opening) shows a notice over it, with a heading of its own, whose
    I Agree posts to /posted and draws `then` ("": only closes it)."""
    heading, words = NOTICES[kind]
    form = form or ('<label for="fn">First Name *</label><input id="fn" name="fn" required><label for="ln">Last Name *'
                    '</label><input id="ln" name="ln" required>')
    show = 'd.style.display="block"'
    agreed = (f'fetch("/posted",{{method:"POST"}});document.body.innerHTML={json.dumps(then)}' if then
              else 'd.style.display="none"')
    return ('<html><head><title>Acme Fab application</title></head><body><h1>Apply: Field Service Engineer</h1>'
            f'<form id="f">{form}<button type="submit">Continue</button></form>'
            '<div id="d" role="dialog" aria-modal="true" aria-labelledby="dh" style="display:none;position:fixed;'
            f'top:50px;left:50px;width:500px;height:300px;background:#fff"><{tag} id="dh">{heading}</{tag}>'
            f'<p>{words}</p><button type="button" id="ag">I Agree</button></div><script>'
            + (f"f.onsubmit=e=>{{e.preventDefault();{show}}};" if opens == "f.onsubmit" else f"{show};")
            + f"ag.onclick=()=>{{{agreed}}}</script></body></html>")


@needs_browser
@pytest.mark.parametrize("cut", ["restart", "browser"])
@pytest.mark.parametrize("then", ["<h1>Thank you for applying</h1>", "<h1>All done, Jordan</h1><p>See you soon.</p>"])
@pytest.mark.parametrize("kind, tag", [("privacy", "h2"), ("ai", "h2"), ("terms", "h2"), ("privacy", "div")])
def test_a_notices_agree_that_sends_is_never_pressed_again_by_itself(srv, job_apply_home, monkeypatch, kind, tag, then,
                                                                     cut):
    """The last step's Continue opens a notice over it, and agreeing to that is what sends: the notice's own heading
    makes it no further step, and neither a restart nor a closed browser fills the job again."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "AGAIN_AFTER", 0)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    sent: list[str] = []

    class Posts(list):
        def append(self, url):
            sent.append(url)
            if cut == "browser":
                asyncio.get_running_loop().create_task(srv.browser._ctx.close())

    pages = {f"{STEP}/apply/1": noticed(kind, then, tag=tag)}
    r = one_pass(srv, a, pages, Posts(), lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert sent == [f"{STEP}/posted"] and (cut == "browser" or "agreed to" in " ".join(r.log)), r.log
    if cut == "browser" or "Thank" in then:  # (said for what it is)
        assert r.need == "check_submit" and "\u201cI Agree\u201d" in r.reason, r.reason
    a._again_due()
    assert not a.tasks and not r.again_at
    after = next_start(srv)
    assert not after.tasks and after.runs[one].need == "check_submit", after.runs[one].reason


@needs_browser
def test_a_notice_over_a_further_step_leaves_the_job_to_be_filled_again(srv, job_apply_home, monkeypatch):
    """A step that opens with a notice of its own is a further step all the same, once that is answered."""
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    asks = '<label for="q">Which moon would you repaint? *</label><input id="q" name="q" required>'
    pages = {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"),
             ("POST", f"{STEP}/posted"): noticed("privacy", "", form=asks, opens="at once")}
    posts: list[str] = []
    r = one_pass(srv, a, pages, posts, lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert (r.need, posts, r.maybe_sent) == ("questions", [f"{STEP}/posted"], ""), (r.reason, r.log)
    assert "agreed to" in " ".join(r.log), r.log
    after = next_start(srv)
    assert list(after.tasks) == [("apply", one)] and after.runs[one].held_why == "restart"


@pytest.mark.parametrize("who, presses, held", [
    ("autopilot", [True], False), ("autopilot", [True, True], False),  # (the email, then the page of its code)
    ("autopilot", [True, False], True),
    ("autopilot", [False, True], True),  # (after a step of the application's own, an email box may be its last)
    ("person", [False], False),
])
def test_an_email_step_before_the_application_holds_nothing(srv, who, presses, held):
    """A press on a step that only asks for an email, before the application's own, is no reason to hold autopilot's
    job. What the page says after it still counts, as after any (Applier._says_it_went), for anyone's."""
    a, r = Applier(srv), Run(1, "Technician", "Acme Fab", by=who)
    for email in presses:
        a._may_send(r, the_page("Next", "Email", is_submit=False), "Next", email=email)
    assert r.maybe_sent == "Next" and r.may_have_sent is held
    before = r.maybe
    a._may_send(r, the_page("I Agree", is_submit=False), "I Agree", over=True)
    assert r.may_have_sent is held and r.maybe_from == before[1]
    a._sent_nothing(r, before)
    assert r.maybe == before
    a._sent_nothing(r)
    assert not r.maybe_sent and not r.may_have_sent


@pytest.mark.parametrize("now, further", [
    ({"headings": ["Privacy Notice"]}, False),  # (a notice drawn in the page, a dialog to no reader)
    ({"dialogs": [{"heading": "Privacy Notice", "text": "Our notice", "buttons": [{"id": "x", "text": "I Agree"}]}],
      "label": "Years repairing pumps"}, False),
    ({"label": "Years repairing pumps"}, True),
    ({"url": f"{STEP}/y"}, True),
])
def test_what_takes_back_that_a_press_may_have_sent_it(srv, now, further):
    def step(label="First Name", headings=(), url=f"{STEP}/x", dialogs=()):
        return {**the_page("Continue", label, heading="Your details", is_submit=False), "url": url,
                "headings": ["Your details", *headings], "dialogs": list(dialogs)}

    a, r = Applier(srv), Run(1, "Technician", "Acme Fab")
    a._may_send(r, step(), "Continue")
    a._step_shown(r, pipeline._Pass(began=0.0), step(**now), "")
    assert bool(r.maybe_sent) is not further


def the_page(button: str = "", *labels: str, heading: str = "Almost there", is_submit: bool = True) -> dict:
    fields = [{"id": f"f{i}", "kind": "text", "label": label, "value": ""} for i, label in enumerate(labels)]
    actions = [{"id": "b", "text": button, "is_submit": is_submit}] if button else []
    return {"url": f"{STEP}/x", "title": "Careers", "headings": [heading], "fields": fields, "actions": actions}


@pytest.mark.parametrize("data, text, on", [
    (the_page("Next", "How many years have you repaired pumps?", is_submit=False), "", True),
    (the_page("Submit application"), "", True),
    (the_page("Submit", heading="Review"), "", True),
    (the_page("Submit", heading="Review your application"), "", True),
    (the_page("Submit", heading="Current step 4 of 4"), "", True),
    (the_page("Submit", "Are you authorized to work in the U.S.?"), "", True),
    (the_page("Submit", "How was it to use our site?", "Your age group", "Anything to add?"), "", False),  # a survey
    (the_page("Submit", heading="Review us"), "", False),
    (the_page("Submit another application"), "", False),
    (the_page("Submit application"), "Thank you for applying.", False),
    (the_page("Back to jobs", is_submit=False), "", False),
    (the_page(), "", False)])
def test_what_shows_an_application_is_still_being_filled(data, text, on):
    assert pipeline._goes_on_with_it(data, text) is on


# ------------------------------------------------------------- the person's filters, whatever desk read them when
CHOSEN = {"autopilot": True, "auto_submit": True, "autopilot_checked": {"at": "2026-12-01T10:00:00", "job_id": 1},
          "daily_cap": 3, "min_pay": 62000, "within_miles": 25, "companies": ["Beta"], "requirements": ["not_senior"],
          "learn_from_me": False, "dont_wait": True, "last_seen": 1000.0, "seen_since": 500.0,
          "made_passwords": {"workday_password": "2026-12-01"}}


def choose(job_apply_home, **said) -> None:
    (job_apply_home / "desk.json").write_text(json.dumps({**CHOSEN, **said}), encoding="utf-8")


def three_fabs(desk, monkeypatch) -> None:
    """Openings already found, at noon, of which the person's filters allow Beta Fab's alone."""
    desk.autopilot.now = Clock(NOON)
    desk.autopilot.sync()
    desk.listings = [listing(1, "Acme Fab"), listing(2, "Beta Fab"), listing(3, "Gamma Fab")]
    desk.search["at"] = NOON

    async def no_search(auto: bool = False) -> None:
        raise AssertionError("searched")

    monkeypatch.setattr(desk, "find_jobs", no_search)


@pytest.mark.parametrize("first", ["the pass", "the page", "a look at the page", "a setting", "the press"])
def test_a_desk_started_while_its_settings_couldnt_be_read_takes_them_all_up(srv, job_apply_home, monkeypatch, first):
    """desk.json locked for the one read at the desk's start (an antivirus, a sync program): whatever reads it next
    takes up the filters and every switch, not those for sending alone, and autopilot picks nothing before."""
    wanted(job_apply_home)
    choose(job_apply_home)
    with locked(monkeypatch):
        desk = Desk(srv)
        three_fabs(desk, monkeypatch)
        run(desk.autopilot.tick())
        assert not desk.autopilot.run_now() and not desk.applier.taken_sends()
        assert desk.state()["settings_problem"] and not desk.applier.runs
    if first == "the page":
        assert desk.state()["settings"]["companies"] == ["Beta"]
    elif first == "a look at the page":
        desk.saw(1000.0 + desk_module.VISIT_GAP)
        assert (desk.last_seen, desk.seen_since) == (1000.0 + desk_module.VISIT_GAP, 1000.0)
    elif first == "a setting":
        post(desk, "/api/settings", {"posted_within": 14})
        assert desk.posted_within == 14
        desk.autopilot.started = None  # (it ran for the request: past its first two minutes)
    elif first == "the press":
        assert desk.applier.taken_sends()
    run(desk.autopilot.tick())
    assert [(r.company, r.submit) for r in desk.applier.runs.values()] == [("Beta Fab", True)]
    said = desk.state()
    settings = said["settings"]
    assert (settings["min_pay"], settings["within_miles"], settings["companies"], settings["requirements"],
            settings["learn_from_me"], settings["dont_wait"]) == (62000, 25, ["Beta"], ["not_senior"], False, True)
    assert said["settings_problem"] is None and desk.autopilot.daily_cap == 3
    desk._save_settings()
    now = saved_settings(job_apply_home)
    assert {k: now[k] for k in CHOSEN if k not in ("last_seen", "seen_since")} == {
        k: v for k, v in CHOSEN.items() if k not in ("last_seen", "seen_since")}


def test_what_was_set_before_the_settings_could_be_read_stays(srv, job_apply_home, monkeypatch):
    """Set on the page meanwhile, over the defaults it showed: kept, and written with the rest of the file as it was. A
    switch the file has off is never turned on for it."""
    wanted(job_apply_home)
    choose(job_apply_home, auto_submit=False, troubleshoot=True)
    with locked(monkeypatch):
        desk = Desk(srv)
        post(desk, "/api/settings", {"min_pay": 70000, "learn_from_me": True, "suggest_similar": False})
        desk.made_passwords["icims_password"] = "2026-12-02"
        desk._save_settings()
    assert desk.refresh_settings()
    now = saved_settings(job_apply_home)
    assert (now["min_pay"], now["suggest_similar"], now["companies"], now["within_miles"]) == (70000, False, ["Beta"],
                                                                                               25)
    assert (now["auto_submit"], now["troubleshoot"], desk.applier.hold_submits) == (False, True, True)
    assert now["learn_from_me"] is True and desk.applier.learn_from_me  # (pressed, though it was the default shown)
    assert now["made_passwords"] == desk.made_passwords == {"workday_password": "2026-12-01",
                                                            "icims_password": "2026-12-02"}


@pytest.mark.parametrize("name", list(CHOSEN))
@pytest.mark.parametrize("value", [None, 5, "x", [5], {"a": 1}])
def test_a_setting_that_isnt_one_never_stops_the_rest(srv, job_apply_home, monkeypatch, name, value):
    choose(job_apply_home, **{name: value})
    with locked(monkeypatch):
        desk = Desk(srv)
    assert desk.refresh_settings() and desk.within_miles in ((25,) if name != "within_miles" else (None, 5))


@pytest.mark.parametrize("when", ["before", "while it searches", "while it picks"])
def test_filters_set_on_another_desk_count_in_autopilots_pick(srv, job_apply_home, monkeypatch, when):
    wanted(job_apply_home)
    choose(job_apply_home, companies=[])
    desk, other = Desk(srv), Desk(srv)
    three_fabs(desk, monkeypatch)

    def set_there():
        other.companies = ["Beta"]
        other._save_settings(pressed=["companies"])

    if when == "before":
        set_there()
    elif when == "while it searches":
        desk.search["at"] = 0

        async def search(auto: bool = False) -> None:
            set_there()
            desk.search.update(status="done", at=NOON)

        monkeypatch.setattr(desk, "find_jobs", search)
    else:
        real = desk.apply

        def apply(*a, **kw):
            out = real(*a, **kw)
            set_there()
            return out

        monkeypatch.setattr(desk, "apply", apply)
    run(desk.autopilot.tick())
    first = ["Acme Fab"] if when == "while it picks" else []
    if first:
        assert [r.company for r in desk.applier.runs.values()] == first
        run(desk.autopilot.tick())  # (the day's pass goes on, by the filters as they are now)
    assert sorted(r.company for r in desk.applier.runs.values()) == [*first, "Beta Fab"]
    assert desk.state()["settings"]["companies"] == ["Beta"] and desk.autopilot.record()["ended"]


def sending(srv, job_apply_home) -> Desk:
    """A desk whose autopilot may send: a first one checked, and Submit for me on."""
    desk = a_desk_on(srv, job_apply_home)
    desk.autopilot.check(999)
    desk.applier.auto_submit = True
    desk._save_settings()
    return desk


TURNED_DOWN = {"skipped": lambda srv, one: srv.update_job(one, status="skipped"),  # (what Claude does on a Skip)
               # (the other open desk's page, whose applier has no card for the job)
               "not_interested": lambda srv, one: Desk(srv).not_interested(srv.tracker().get(one)["url"]),
               # (and what isn't turned down, but is no longer the desk's to send)
               "applied": lambda srv, one: srv.update_job(one, status="applied"),
               "withdrawn": lambda srv, one: srv.update_job(one, status="withdrawn")}


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("when", ["queued", "opened", "looked over", "at the press"])
@pytest.mark.parametrize("how", TURNED_DOWN)
def test_a_job_turned_down_where_this_desk_didnt_hear_it_is_never_sent(srv, job_apply_home, monkeypatch, how, when,
                                                                       who):
    """Skipped by Claude, or marked Not interested on another open desk: only the tracker says so. Nothing goes, at
    whatever moment, for the person's own job with Submit for me too; and their Undo brings it back."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    at = {"opened": (a, "_open"), "looked over": (a, "_last_looked_over"), "at the press": (srv.browser, "screenshot")}

    def begin() -> Run:
        r = a.enqueue(one, submit=True, by=who)
        if when == "queued":
            TURNED_DOWN[how](srv, one)
        return r

    if when in at:
        real = getattr(*at[when])

        async def then(*args, **said):
            out = await real(*args, **said)
            if srv.tracker().get(one)["status"] in ("saved", "in_progress", "ready_to_submit"):
                TURNED_DOWN[how](srv, one)
            return out

        monkeypatch.setattr(*at[when], then)
    posts: list[str] = []
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab")}, posts, begin)
    if how in ("applied", "withdrawn"):
        assert (posts, r.status, r.marked) == ([], "submitted", True), state(r)
        return
    assert (posts, r.status) == ([], "skipped"), state(r)
    assert srv.tracker().get(one)["status"] == "skipped" and srv.tracker().send_state(one) in ("", "taken")
    assert ("Not interested" in r.reason) == (how == "not_interested")
    run(a.unskip(one))
    assert r.status == "queued" and not r.submit and list(a.tasks) == [("apply", one)]


@needs_browser
def test_a_job_skipped_and_put_back_by_claude_before_its_turn_still_goes(srv, job_apply_home):
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier

    def begin() -> Run:
        r = a.enqueue(one, submit=True, by="autopilot")
        srv.update_job(one, status="skipped")
        srv.update_job(one, status="saved")
        return r

    posts: list[str] = []
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab")}, posts, begin)
    assert (r.status, len(posts)) == ("submitted", 1), state(r)


@needs_browser
def test_a_job_turned_down_while_a_step_is_filled_goes_no_further(srv, job_apply_home):
    """Two steps whose Continue goes on: skipped as the first is pressed, the second is never pressed."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier

    class Posts(list):
        def append(self, url):
            super().append(url)
            srv.update_job(one, status="skipped")

    posts = Posts()
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue"),
                          ("POST", f"{STEP}/posted"): step_two(button="Submit Application")}, posts,
                 lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert (list(posts), r.status) == ([f"{STEP}/posted"], "skipped"), state(r)


@needs_browser
def test_a_slow_last_step_sent_to_another_sites_server_goes_once(srv, job_apply_home, monkeypatch):
    """The last step's Continue sends the form to a vendor's server that takes its time: pressed once, whoever looks."""
    monkeypatch.setattr(pipeline, "STEP_SAVE_WAIT", 1)
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    vendor = "https://api.smallvendor.example/v1/applications"
    page = saving("const a=await send();").replace(
        'fetch("/save",{', f'fetch("{vendor}",{{body:new FormData(f),')
    assert vendor in page
    posts: list[str] = []

    async def slow(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
        await asyncio.sleep(6)
        with contextlib.suppress(Exception):
            await route.fulfill(status=200, body="{}", headers={"access-control-allow-origin": "*",
                                                                 "access-control-allow-headers": "*"})

    r = one_pass(srv, a, {f"{STEP}/apply/1": page}, [], lambda: a.enqueue(one, submit=True, by="autopilot"),
                 after=lambda: srv.browser._ctx.route("https://api.smallvendor.example/**", slow))
    assert len(posts) == 1 and r.need == "check_submit", state(r)


@needs_browser
def test_a_step_that_cant_be_kept_is_not_pressed(srv, job_apply_home, monkeypatch):
    """The queue file held by another program (or a full disk) as a step that may send is about to be pressed."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    real, may = config.write_text_atomic, a._may_send
    stuck: list[bool] = []

    def write(path, text, *args, **said):
        if stuck and path == pipeline.queue_path():
            raise PermissionError("held")
        return real(path, text, *args, **said)

    def _may(*args, **said):
        stuck.append(True)
        return may(*args, **said)

    monkeypatch.setattr(config, "write_text_atomic", write)
    monkeypatch.setattr(a, "_may_send", _may)
    posts: list[str] = []
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab", button="Continue")}, posts,
                 lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [] and not r.maybe_sent, state(r)
    assert (r.need, r.code) == ("stuck", "not_submitted") and "didn't press it" in r.reason


@needs_browser
def test_a_notice_that_opens_over_the_form_by_itself_sends_nothing(srv, job_apply_home, monkeypatch):
    """Drawn once the form is being filled, with no step pressed before it: its I Agree keeps the consent alone, and
    the application goes on to its next step."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    page = noticed("privacy", "", opens="at once").replace('d.style.display="block";ag', (
        'fn.addEventListener("input",()=>{d.style.display="block"},{once:true});ag')).replace(
        'd.style.display="none"}', 'fetch("/consent",{method:"POST"});d.style.display="none"}').replace(
        '<form id="f">', '<form id="f" method="post" action="/posted">')
    assert "/consent" in page and "once:true" in page
    posts: list[str] = []
    r = one_pass(srv, a, {f"{STEP}/apply/1": page,
                          ("POST", f"{STEP}/posted"): step_two("Which moon would you repaint?")}, posts,
                 lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert posts == [f"{STEP}/consent", f"{STEP}/posted"] and r.need == "questions", (r.reason, r.log)


@needs_browser
def test_a_submit_the_site_never_answered_asks_whether_it_went_in(srv, job_apply_home, monkeypatch):
    """Never "Press Try again": the press went. Its card outlasts a restart."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    real = srv.browser.press_submit

    async def press(*args, **said):
        await real(*args, **said)
        raise pipeline.PlaywrightTimeout("Timeout 30000ms exceeded.")

    monkeypatch.setattr(srv.browser, "press_submit", press)
    posts: list[str] = []
    r = one_pass(srv, a, {f"{STEP}/apply/1": _form("Acme Fab")}, posts,
                 lambda: a.enqueue(one, submit=True, by="autopilot"))
    assert len(posts) == 1 and (r.status, r.need) == ("needs_you", "check_submit"), state(r)
    assert "Try again" not in r.reason and srv.tracker().send_state(one) == "unconfirmed"
    after = next_start(srv)
    assert not after.tasks and after.runs[one].need == "check_submit"


def test_a_job_list_that_cant_be_written_queues_nothing(auto, monkeypatch):
    def take(*args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(auto.srv.tracker(), "take", take)
    with contextlib.suppress(sqlite3.Error):
        run(auto.autopilot.tick())
    assert not auto.applier.runs and not auto.applier.tasks


def test_an_indeed_form_met_at_the_press_is_said_to_the_person(srv, monkeypatch):
    """Its Submit is theirs, in words for them: submit_application's are for Claude."""
    one = job(srv.tracker(), 1)
    a = Desk(srv).applier
    r = a.runs[one] = Run(one, "Technician", "Example Fab", status="ready")

    async def refused(**said):
        return {"submitted": False, "theirs_to_press": "Indeed", "reason": "Ask the user, then call update_job(...)"}

    async def nothing(*args, **said):
        return {}

    monkeypatch.setattr(srv, "submit_application", refused)
    monkeypatch.setattr(srv, "inspect_form", nothing)
    monkeypatch.setattr(srv.browser, "use_tab", lambda tab: True)
    run(a._submit(r))
    assert (r.need, r.code) == ("your_submit", "submit_not_allowed") and "update_job" not in r.reason, r.reason
    assert "Indeed doesn't allow" in r.reason


def test_a_restart_fills_only_a_few_of_autopilots_begun_jobs_again(srv, job_apply_home):
    """Ten at their review page: five are filled again, the rest keep a card, at the next start too."""
    before = keeping(srv)
    ids = [job(srv.tracker(), n, f"Fab {n}") for n in range(10)]
    for one in ids:
        before.enqueue(one, by="autopilot")
        begun(before, one, status="ready", need="")
    for _ in range(2):
        after = restarted(srv)
        assert [j for _, j in after.tasks] == ids[:pipeline.FILL_AGAIN_MOST]
        assert all(after.runs[j].reason == pipeline.RESTART_BEGUN for j in ids[pipeline.FILL_AGAIN_MOST:])


# ----------------------------------------------------------------------------- left alone for days
def left_waiting(desk, many: int) -> None:
    """`many` jobs autopilot took on an earlier day, all waiting for the person."""
    for n in range(100, 100 + many):
        one = job(desk.srv.tracker(), n, f"Old {n}")
        desk.applier.runs[one] = Run(one, "Technician", f"Old {n}", status="needs_you", need="questions",
                                     by="autopilot")


def test_autopilot_picks_no_more_while_two_days_worth_wait(auto):
    auto.autopilot.daily_cap = 3
    left_waiting(auto, 6)
    run(auto.autopilot.tick())
    said = auto.state()["autopilot"]
    assert len(auto.applier.runs) == 6 and said["why_code"] == "piled" and "6 wait for you" in said["why_not"]
    assert auto.autopilot.may_go_on()  # (what it took already goes on)
    auto.applier.runs.popitem()
    run(auto.autopilot.tick())
    assert len(auto.applier.runs) == 6 and sum(r.status == "queued" for r in auto.applier.runs.values()) == 1


def test_what_the_person_picked_never_counts_as_autopilots_pile(auto):
    auto.autopilot.daily_cap = 1
    left_waiting(auto, 5)
    for r in auto.applier.runs.values():
        r.by = "person"
    run(auto.autopilot.tick())
    assert auto.state()["autopilot"]["why_not"] == "" and len(auto.applier.runs) == 6


@needs_browser
def test_home_says_why_autopilot_sends_none_yet(auto):
    ran(auto, datetime.fromtimestamp(NOON))
    auto.applier.auto_submit = True

    async def steps(page):
        await page.wait_for_function("document.querySelector('#ap-note').textContent !== ''")
        first = await page.inner_text("#ap-note")
        await page.evaluate("state.autopilot.sending = 'Submit for me is off'; renderAutopilot()")
        off = await page.inner_text("#ap-note")
        await page.evaluate("state.autopilot.sending = 'yes'; renderAutopilot()")
        return first, off, await page.inner_text("#ap-note")

    first, off, sends = on_the_page(auto, 1280, "home", steps)
    assert "checked a first one" in first and "waits for your Submit" in off and sends == ""


@needs_browser
def test_turning_autopilot_off_says_submit_for_me_is_still_on(auto):
    auto.applier.auto_submit = True
    auto._save_settings()

    async def steps(page):
        await page.wait_for_function("document.querySelector('#ap-on').checked")
        await page.uncheck("#ap-on")
        await page.wait_for_function("document.body.innerText.includes('Submit for me is still on')")
        await page.wait_for_function("state.settings.autopilot === false")
        off = await page.text_content("#ap-on-said")
        await page.evaluate("location.hash = '#home'")
        await page.wait_for_function("document.querySelector('#ap-line').hidden")  # (offered to nobody who used it)
        return off

    assert "within a few minutes" in on_the_page(auto, 1280, "settings/applying", steps)


@needs_browser
@pytest.mark.parametrize("who", ["autopilot", "person"])
@pytest.mark.parametrize("when", ["before the look", "after it"])
def test_the_persons_own_press_on_the_page_as_it_is_looked_over_goes_alone(srv, job_apply_home, monkeypatch, when, who):
    """The person presses the page's Submit as the desk looks it over, and a slow site shows nothing for it yet."""
    one = srv.add_job(url=f"{STEP}/apply/1", title="Field Service Engineer", company="Acme Fab")["job"]["id"]
    a = sending(srv, job_apply_home).applier
    page = saving('await send();document.body.innerHTML="<h1>Thank you for applying</h1>";').replace(
        ">Continue<", ' id="s">Submit Application<', 1)
    posts, real = [], a._last_looked_over

    async def slow(route):
        posts.append(route.request.url)
        await asyncio.sleep(6)
        with contextlib.suppress(Exception):
            await route.fulfill(status=200, body="{}")

    async def look(r, press):
        if when == "before the look" and not posts:
            await r.page.locator("#s").click()
        out = await real(r, press)
        if not posts:
            await r.page.locator("#s").click()
        return out

    monkeypatch.setattr(a, "_last_looked_over", look)
    r = one_pass(srv, a, {f"{STEP}/apply/1": page}, [], lambda: a.enqueue(one, submit=True, by=who),
                 after=lambda: srv.browser._ctx.route(f"{STEP}/save", slow))
    assert len(posts) == 1 and r.need == "check_submit" and "You pressed its" in r.reason, (posts, r.reason, r.log)


def test_no_new_job_is_taken_on_a_server_that_said_too_many_requests(auto, monkeypatch):
    # (a real desk's Workday: its server answered 429, and every job queued there after met the same)
    monkeypatch.setattr(auto.applier, "server_held", lambda url: "acme" in url, raising=False)
    run(auto.autopilot.tick())
    assert taken(auto) == ["Beta Fab"]


def test_openings_left_out_for_a_server_that_said_429_are_said(auto):
    auto.applier.limits.met(server_of(auto.listings[0]["url"]), time.time() - 1)
    run(auto.autopilot.tick())
    held = [s for s in auto.autopilot.skipped() if s["code"] == "server_limit"]
    assert taken(auto) != ["Acme Fab", "Beta Fab"] and held and "too many requests" in held[0]["words"], held

"""What the desk keeps of the forms it got through (formseen.py), and the stop that says the form changed since
(pipeline._pause, report.note, the job's card). Made-up values only: the repo is public."""

import json
import os
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from conftest import browser_available
from test_learned import job_at, over, state, until

import job_apply.pipeline as pipeline
from job_apply import config, formseen, learned, report
from job_apply.pipeline import Applier, Run

needs_browser = pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
TODAY = time.strftime("%Y-%m-%d")
PLACE = "careers.example.org|acme"


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(pipeline, "POLL_SECONDS", 0.3)
    monkeypatch.setattr(pipeline, "LATE_BUTTONS_WAIT", 1)


def _day(ago: int) -> str:
    return (date.today() - timedelta(days=ago)).isoformat()


def _shape(heads, labels, own=()):
    got = formseen.shape(heads, labels, own)
    assert got is not None
    return got


def _file(home: Path) -> Path:
    return home / "formseen.json"


# ------------------------------------------------------------------------------------------------- the module
def test_a_shape_holds_only_hashes(job_apply_home):
    got = _shape(["Your experience for Sam Rivera", "Contact sam.rivera@example.com", "Call 5550100"],
                 ["Years of experience", "Email sam.rivera@example.com", "Phone 555 0100 4471", "Reference name"])
    formseen.keep(PLACE, [got], TODAY)
    text = _file(job_apply_home).read_text(encoding="utf-8")
    for never in ("experience", "Sam", "Rivera", "example.com", "5550100", "4471", "Reference", "Years", "Contact"):
        assert never not in text, never
    [entry] = json.loads(text)
    assert set(entry) == {"place", "on", "pages", "labels", "heads"}
    for name in ("pages", "labels", "heads"):
        assert entry[name] and all(re.fullmatch(r"[0-9a-f]{16}", k) for k in entry[name])
    assert len(entry["labels"]) == 2 and len(entry["heads"]) == 1  # (the email and the digits left out)


def test_a_page_got_through_is_never_called_changed(job_apply_home):
    page = _shape(["Your experience"], ["Years of experience"])
    formseen.keep(PLACE, [page], TODAY)
    assert formseen.check(PLACE, page, TODAY) is None


def test_another_postings_questions_say_nothing(job_apply_home):
    """Same headings, new labels (a posting's own screening questions)."""
    formseen.keep(PLACE, [_shape(["Application Questions"], ["First Name", "Email", "Resume"])], TODAY)
    assert formseen.check(PLACE, _shape(["Application Questions"], ["Shift you can work", "Own tools"]), TODAY) is None


def test_a_conditional_box_says_nothing(job_apply_home):
    formseen.keep(PLACE, [_shape(["Your experience"], ["Years of experience"])], TODAY)
    assert formseen.check(PLACE, _shape(["Your experience"], ["Years of experience", "Which licence"]), TODAY) is None


def test_a_one_page_form_titled_with_the_job_but_common_labels_says_nothing(job_apply_home):
    formseen.keep(PLACE, [_shape(["Apply for Technician"], ["First Name", "Email", "Resume"])], TODAY)
    new = _shape(["Apply for Line Operator"], ["First Name", "Email", "Resume", "Shift"])
    assert formseen.check(PLACE, new, TODAY) is None


def test_a_wholly_new_page_says_the_day_it_last_got_through(job_apply_home):
    formseen.keep(PLACE, [_shape(["Your experience"], ["Years of experience"])], TODAY)
    assert formseen.check(PLACE, _shape(["Tell us more"], ["Referee name"]), TODAY) == TODAY


def test_a_page_without_boxes_says_it_only_with_a_heading_none_of_which_were_seen(job_apply_home):
    formseen.keep(PLACE, [_shape(["Your experience", "Details"], ["Years of experience"])], TODAY)
    assert formseen.check(PLACE, _shape(["Details", "Something new"], []), TODAY) is None
    assert formseen.check(PLACE, _shape(["Something new"], []), TODAY) == TODAY


def test_a_heading_with_the_persons_name_is_never_kept(job_apply_home):
    own = {"jordan", "example"}
    got = _shape(["Welcome back, Jordan Example", "Your experience"], ["Years of experience"], own)
    formseen.keep(PLACE, [got], TODAY)
    [entry] = json.loads(_file(job_apply_home).read_text(encoding="utf-8"))
    assert len(entry["heads"]) == 1 and formseen.hash16("Welcome back, Jordan Example") not in entry["heads"]
    only = _shape(["Welcome back, Jordan Example"], ["Years of experience"], own)
    assert only["heads"] == []  # (treated as having no headings)
    assert formseen.shape(["Hello Jordan"], [], own) is None


def test_another_employer_on_the_same_job_system_has_no_record(job_apply_home):
    url = "https://jobs.example.org/apply"
    page = _shape(["Your experience"], ["Years of experience"])
    formseen.keep(learned.place_key(url, "Acme"), [page], TODAY)
    new = _shape(["Another step"], ["Another box"])
    assert formseen.check(learned.place_key(url, "Acme"), new, TODAY) == TODAY
    assert formseen.check(learned.place_key(url, "Bolt"), new, TODAY) is None
    assert formseen.check("", page, TODAY) is None and formseen.check(PLACE, None, TODAY) is None


def test_a_record_older_than_180_days_is_none_and_old_hashes_go(job_apply_home):
    old, new = _shape(["Old"], ["Old box"]), _shape(["New"], ["New box"])
    formseen.keep(PLACE, [old], _day(200))
    assert formseen.check(PLACE, new, TODAY) is None
    formseen.keep(PLACE, [old], _day(179))
    assert formseen.check(PLACE, new, TODAY) == _day(179)
    formseen.keep(PLACE, [new], TODAY)  # (179 days on: the old hashes are still kept)
    [entry] = json.loads(_file(job_apply_home).read_text(encoding="utf-8"))
    assert old["page"] in entry["pages"] and new["page"] in entry["pages"]
    formseen.keep(PLACE, [new], _day(-2))  # (181 days on: gone)
    [entry] = json.loads(_file(job_apply_home).read_text(encoding="utf-8"))
    assert old["page"] not in entry["pages"] and new["page"] in entry["pages"]


def test_the_caps_drop_the_oldest_first(job_apply_home, monkeypatch):
    monkeypatch.setattr(formseen, "MOST_PAGES", 2)
    monkeypatch.setattr(formseen, "_SETS", (("pages", 2), ("labels", 2), ("heads", 2)))
    monkeypatch.setattr(formseen, "MOST_PLACES", 2)
    a, b, c = (_shape([f"H{n}"], [f"L{n}"]) for n in "abc")
    formseen.keep(PLACE, [a], _day(3))
    formseen.keep(PLACE, [b], _day(2))
    formseen.keep(PLACE, [c], _day(1))
    [entry] = json.loads(_file(job_apply_home).read_text(encoding="utf-8"))
    assert set(entry["pages"]) == {b["page"], c["page"]}
    assert set(entry["labels"]) == set(b["labels"]) | set(c["labels"])
    formseen.keep("x.example.org|one", [a], _day(5))
    formseen.keep("y.example.org|two", [a], _day(4))
    places = {e["place"] for e in json.loads(_file(job_apply_home).read_text(encoding="utf-8"))}
    assert places == {PLACE, "y.example.org|two"}  # (the oldest place out)


def test_a_file_that_doesnt_read_is_nothing_kept_and_nothing_raises(job_apply_home):
    page = _shape(["Your experience"], ["Years of experience"])
    for junk in ("", "not json", "{}", '[1, "a", {"place": 3}]', '[{"place": "p", "on": "soon", "pages": {}}]'):
        _file(job_apply_home).write_text(junk, encoding="utf-8")
        assert formseen.check(PLACE, page, TODAY) is None
    _file(job_apply_home).write_text("not json", encoding="utf-8")
    formseen.keep(PLACE, [page], TODAY)
    assert formseen.check(PLACE, _shape(["Other"], ["Other box"]), TODAY) == TODAY
    formseen.forget_all()
    assert not _file(job_apply_home).exists()
    formseen.forget_all()


def test_every_desk_fault_is_a_stop_code():
    assert formseen.DESK_FAULTS <= pipeline.STOP_CODES
    assert not formseen.DESK_FAULTS & {"questions", "bot_check", "captcha", "your_submit", "email_code",
                                       "security_questions"}


# ------------------------------------------------------------------------------------------ the pipeline
PAGE = """<!doctype html><html><head><title>Apply</title></head><body>
<h1 id="h">Your experience</h1>
<div id="one"><label for="y">Years of experience</label><input id="y" type="text" value="">
<button type="button" onclick="document.getElementById('one').hidden=true;
  document.getElementById('h').textContent='References';document.getElementById('two').hidden=false">Next</button>
</div>
<div id="two" hidden><label for="r">Reference name</label><input id="r" type="text">{extra}
<button type="button" onclick="document.getElementById('two').hidden=true;
  document.getElementById('h').textContent='Review';document.getElementById('three').hidden=false">{words}</button>
</div>
<div id="three" hidden><p>Look it over.</p><button type="submit">Submit application</button></div>
</body></html>"""
NEW_BOX = '<label for="c">Favourite colour</label><input id="c" type="text">'


def site(folder: Path, words="Next", extra="") -> str:
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / "apply.html"
    page.write_text(PAGE.format(words=words, extra=extra), encoding="utf-8")
    return page.resolve().as_uri()


def _go(srv, url):
    applier = Applier(srv)

    async def body(applier):
        r = applier.enqueue(job_at(srv, url)["id"])
        await until(lambda: r.status not in ("queued", "running"), about=state(r))
        return r
    return applier, over(applier, body)


def _entries(home: Path):
    return json.loads(_file(home).read_text(encoding="utf-8"))


def _kept_run(srv, home, tmp_path, quick_):
    url = site(tmp_path / "acme")
    _, r = _go(srv, url)
    assert r.status == "ready", (r.status, r.code, r.reason, r.log)
    return url


@needs_browser
def test_a_run_to_the_review_page_keeps_the_pages_it_got_through(srv, job_apply_home, quick, tmp_path):
    _kept_run(srv, job_apply_home, tmp_path, quick)
    [entry] = _entries(job_apply_home)
    assert entry["on"] == TODAY and len(entry["pages"]) == 3 and entry["place"].endswith("|acme")
    text = _file(job_apply_home).read_text(encoding="utf-8")
    for never in ("Years of experience", "Reference name", "Review", "acme/apply", "apply.html"):
        assert never not in text, never


@needs_browser
def test_a_stop_at_a_changed_step_says_so_on_the_card_and_in_the_note(srv, job_apply_home, quick, tmp_path):
    _kept_run(srv, job_apply_home, tmp_path, quick)
    url = site(tmp_path / "acme", words="Go to next section", extra=NEW_BOX)
    page = tmp_path / "acme" / "apply.html"
    page.write_text(page.read_text(encoding="utf-8").replace("References", "Tell us more")
                    .replace("Reference name", "Referee name"), encoding="utf-8")
    _, r = _go(srv, url)
    assert (r.status, r.code) == ("needs_you", "no_step_button"), (r.status, r.code, r.reason, r.log)
    assert r.form_check == {"last": TODAY}
    assert r.public()["form_check"] == {"last": TODAY}
    job = srv.tracker().get(r.job_id)
    assert f"**Page not seen here before:** yes (last through {TODAY})" in report.note(job, r)


@needs_browser
def test_a_stop_at_a_step_got_through_before_says_nothing(srv, job_apply_home, quick, tmp_path):
    _kept_run(srv, job_apply_home, tmp_path, quick)
    url = site(tmp_path / "acme", words="Go to next section")
    _, r = _go(srv, url)
    assert (r.status, r.code) == ("needs_you", "no_step_button"), (r.status, r.code, r.reason, r.log)
    assert r.form_check is None
    assert "Page not seen here before" not in report.note(srv.tracker().get(r.job_id), r)
    assert "Form changed" not in report.note(srv.tracker().get(r.job_id), r)


@needs_browser
def test_nothing_is_said_where_the_desk_never_got_through(srv, job_apply_home, quick, tmp_path):
    url = site(tmp_path / "acme", words="Go to next section", extra=NEW_BOX)
    _, r = _go(srv, url)
    assert (r.status, r.code) == ("needs_you", "no_step_button")
    assert r.form_check is None
    assert "Page not seen here before" not in report.note(srv.tracker().get(r.job_id), r)


@needs_browser
def test_the_live_check_and_never_submit_keep_nothing(srv, job_apply_home, quick, tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    _kept_run(srv, job_apply_home, tmp_path, quick)
    assert not _file(job_apply_home).exists()
    _, r = _go(srv, site(tmp_path / "acme", words="Go to next section", extra=NEW_BOX))
    assert r.code == "no_step_button" and r.form_check is None


@needs_browser
def test_practice_mode_keeps_what_it_got_through(srv, job_apply_home, quick, tmp_path, monkeypatch):
    monkeypatch.setattr(config.Settings, "dry_run", property(lambda s: True))
    assert not os.environ.get("JOB_APPLY_NEVER_SUBMIT")
    _kept_run(srv, job_apply_home, tmp_path, quick)
    [entry] = _entries(job_apply_home)
    assert len(entry["pages"]) == 3


def _stopped(srv, code, need="stuck", seen=True):
    url = "https://careers.example.org/apply"
    job = srv.add_job(url=url, title="Technician", company="Acme")["job"]
    applier = Applier(srv)
    r = Run(job["id"], "Technician", "Acme", status="running", url=url)
    r.seen_form = seen
    r.page_info = {"headings": ["A new step"], "fields": [{"label": "A box nobody saw", "kind": "text"}]}
    applier.runs[job["id"]] = r
    formseen.keep(learned.place_key(url, "Acme"), [_shape(["Old step"], ["Old box"])], TODAY)
    applier._pause(r, need, "Over to you.", code=code)
    return r


@pytest.mark.parametrize("code,need", [("questions", "questions"), ("bot_check", "bot_check"), ("captcha", "captcha"),
                                       ("your_submit", "your_submit"), ("email_code", "email_code"),
                                       ("security_questions", "stuck"), ("try_later", "stuck")])
def test_never_said_for_a_question_a_bot_check_a_sign_in_or_the_persons_submit(srv, job_apply_home, code, need):
    assert code in pipeline.STOP_CODES and code not in formseen.DESK_FAULTS
    assert _stopped(srv, code, need).form_check is None


def test_said_at_a_desk_fault_inside_the_application_only(srv, job_apply_home):
    assert _stopped(srv, "no_step_button").form_check == {"last": TODAY}
    assert _stopped(srv, "no_step_button", seen=False).form_check is None

"""A simple resume for someone who has none: made only from what they entered, shown before it's kept, made again when
that changes, and never over a resume they gave. Made-up people only."""

import asyncio
import base64
import hashlib
import html
import json
import logging
import re
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

import httpx
import pytest
import yaml
from conftest import browser_available, run
from test_answers_changed import quick  # noqa: F401  (a fixture)
from test_answers_changed import answer, profile, stopped, waits
from test_pipeline import _serve, state, until
from test_setup_first_run import _data, _next, _on_page
from test_setup_screens import _about

from job_apply import config, profile_setup, render
from job_apply.desk import Desk
from job_apply.pipeline import Applier, Run

needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser")

JOB = {"title": "Cashier", "company": "Example Market", "location": "Chandler, AZ", "start": "2022-05",
       "end": "present"}
SCHOOL = {"school": "Example Community College", "degree": "Some college (no degree)", "major": "Accounting",
          "end": "2021"}


@pytest.fixture
def none_given(job_apply_home):
    """A profile with a job and a school, and no resume: the template's own line, with no file there."""
    text = config.TEMPLATE_PROFILE.read_text(encoding="utf-8")
    config.profile_path().write_text(text, encoding="utf-8")
    for keys, value in ((("personal", "first_name"), "Sam"), (("personal", "last_name"), "Rivera"),
                        (("personal", "email"), "sam@example.com"), (("personal", "phone"), "480-555-0123"),
                        (("work_history",), [JOB]), (("education_history",), [SCHOOL])):
        data = config.profile_path().read_text(encoding="utf-8")
        config.profile_path().write_text(config.set_yaml_value(data, keys, value), encoding="utf-8")
    (job_apply_home / "resume.pdf").unlink()
    return job_apply_home


def _rewrite(**changes):
    data = _data()
    data.update(changes)
    config.profile_path().write_text(yaml.safe_dump(data), encoding="utf-8")


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() for page in PdfReader(str(path)).pages)


def _page() -> str:
    return render.simple_resume_html(config.Profile.load())


def _words(page: str) -> str:
    """The page's words, a line an element, without its style."""
    return html.unescape(re.sub(r"<[^>]+>", " ", page.split("<body>")[1]))


def _make(desk) -> Path:
    assert run(render.make_resume(config.Profile.load(), _page()))
    return Path(config.expand(config.Profile.load().get("documents.resume")))


def _printed(monkeypatch) -> None:
    """The resume "printed" as a few bytes that differ each time, with no browser."""
    times = [0]

    async def pdf(page):
        times[0] += 1
        return f"%PDF-1.4\n%{times[0]} {hashlib.sha256(page.encode()).hexdigest()}\n".encode()

    monkeypatch.setattr(render, "print_pdf", pdf)


def _mark_of(made: Path) -> Path:
    return made.parent / f"{hashlib.sha256(made.read_bytes()).hexdigest()}.json"


def _theirs() -> None:
    profile_setup.save_resume("mine.pdf", base64.b64encode(b"%PDF-1.4\n% mine\n").decode())


def test_only_what_was_entered_and_an_unfinished_school_stays_unfinished(none_given):
    page = _page()
    words = _words(page)
    assert "<h1>Sam Rivera</h1>" in page and "sam@example.com" in words and "480-555-0123" in words
    assert "<h3>Cashier, Example Market, Chandler, AZ <em>May 2022 – Present</em></h3>" in page, page
    assert "<h3>Example Community College <em>Ended 2021</em></h3>" in page
    assert "Some college (no degree), Accounting" in words
    for never in ("Summary", "Objective", "Skills", "Bachelor", "Associate", "GPA"):
        assert never not in words, never
    _rewrite(education_history=[{"school": "Example High School", "degree": "", "major": "Welding"}])
    assert "Studied Welding" in _page() and "Diploma" not in _page()
    _rewrite(work_history=[], education_history=[])
    assert _page() == ""


@pytest.mark.parametrize("dates, said", [
    ({"end": "2099-05"}, "In progress, expected May 2099"),
    ({"start": "2024-08", "end": "2099-05"}, "Started Aug 2024, in progress, expected May 2099"),
    ({"start": "2024-08", "end": "present"}, "Started Aug 2024, in progress"),
    ({"start": "2024-08", "current": True}, "Started Aug 2024, in progress"),
    ({"end": "May 2028 (expected)"}, "In progress, expected May 2028"),
    ({"end": "did not finish"}, "did not finish"),
    ({"end": "2019-05"}, "Ended May 2019"),
])
def test_a_school_under_way_never_reads_as_finished(none_given, dates, said):
    _rewrite(work_history=[], education_history=[{"school": "Example State", "degree": "Bachelor's Degree", **dates}])
    assert f"<h3>Example State <em>{said}</em></h3>" in _page(), _page()


def test_a_date_to_come_is_never_ended(none_given):
    _rewrite(work_history=[{**JOB, "start": "", "end": "2099-05"}], education_history=[])
    assert "<em>Ends May 2099</em>" in _page(), _page()


TODAY = date.today()
YEAR, MONTH = str(TODAY.year), f"{TODAY.year}-{TODAY.month:02d}"


@pytest.mark.parametrize("level, degree", [("associate", ""), ("other", "Welding Certificate")])
@pytest.mark.parametrize("end, plain", [(YEAR, YEAR), (MONTH, f"{TODAY:%b} {YEAR}")], ids=["year", "month"])
def test_a_school_finished_this_year_is_never_in_progress(none_given, level, degree, end, plain):
    """Saved in the setup window with finished Yes, or No."""
    for start, finished, said in (("", True, plain), ("2022", True, f"2022 \u2013 {plain}"),
                                  ("", False, f"In progress, expected {plain}")):
        form = profile_setup.form_of(config.Profile.load())
        row = {**form["schools"][0], "school": "Example State", "finished": finished, "degree": degree, "start": start,
               "level": level if finished or level == "other" else "college", "end": end}
        profile_setup.save_form({"schools": [row], "version": form["version"]})
        assert f"<h3>Example State <em>{said}</em></h3>" in _page(), (finished, _page())


@pytest.mark.parametrize("school", [
    {"degree": "Bachelor's Degree", "end": YEAR}, {"degree": "Bachelor's Degree", "end": MONTH},
    {"degree": "Bachelor's Degree", "end": f"May {YEAR} (expected)"},
    {"degree": "Certificate in progress", "end": YEAR},
    {"degree": "Associate's Degree", "major": "Accounting", "end": YEAR, "current": True}])
def test_a_degree_the_person_never_said_they_finished_still_isnt(none_given, school):
    """Written by hand, or read from a resume: no degrees_earned entry is its own, or it says it's still going."""
    _rewrite(work_history=[], education={"degrees_earned": [{"level": "associate", "field": "Accounting"}]},
             education_history=[{"school": "Example State", **school}])
    assert "<h3>Example State <em>In progress, expected " in _page(), _page()


@pytest.mark.parametrize("end, plain", [(YEAR, YEAR), (int(YEAR), YEAR), (MONTH, f"{TODAY:%b} {YEAR}")])
def test_a_job_that_ended_this_year_never_reads_as_still_to_end(none_given, end, plain):
    _rewrite(work_history=[{**JOB, "start": "", "end": end}], education_history=[])
    assert f"<em>{plain}</em>" in _page(), _page()


@pytest.mark.parametrize("typed", ["C#", "`<b>x</b>`", "Clerk <!-- a", "a --> b", "[x](javascript:1)", "24*7 * _x_",
                                   "R&D &copy;", "# 1 | Lead", "<img src=https://example.com/a.png>"])
def test_what_they_typed_prints_as_typed(none_given, typed):
    _rewrite(work_history=[{"title": typed, "description": ["Ran the till", typed]}], education_history=[])
    page = _page()
    assert f"<h3>{html.escape(typed)}</h3>" in page, page
    assert f"<ul><li>Ran the till</li><li>{html.escape(typed)}</li></ul>" in page, page


@needs_browser
def test_it_is_made_again_by_any_desk_and_never_over_a_file_of_theirs(srv, none_given, caplog):
    made = _make(Desk(srv))
    assert made.name == "Sam_Rivera_Resume.pdf" and made.parent.name == "made-resume"
    assert "Cashier" in _pdf_text(made)
    mark = _mark_of(made).read_text(encoding="utf-8")
    assert "Cashier" not in mark and "Example Market" not in mark
    # another desk, its settings damaged meanwhile, knows the desk made it
    (config.home() / "desk.json").write_text("{bad", encoding="utf-8")
    other = Desk(srv)
    _rewrite(work_history=[{**JOB, "title": "Shift Lead"}])
    run(other.refresh_made_resume())
    assert "Shift Lead" in _pdf_text(made)
    # a file of theirs written over it is theirs: never made over, even with none named
    made.write_bytes(b"%PDF-1.4\n% their own\n")
    _rewrite(work_history=[{**JOB, "title": "Manager"}])
    run(other.refresh_made_resume())
    assert made.read_bytes() == b"%PDF-1.4\n% their own\n" and not other.can_make_resume(config.Profile.load())
    _rewrite(documents={"resume": ""})
    second = _make(other)
    assert second.name == "Sam_Rivera_Resume_2.pdf" and b"their own" in made.read_bytes()
    # and a new name whose file is theirs
    named = made.with_name("Sam_Stone_Resume.pdf")
    named.write_bytes(b"%PDF-1.4\n% their own too\n")
    _rewrite(personal={**config.Profile.load().get("personal"), "last_name": "Stone"})
    run(other.refresh_made_resume())
    now = Path(config.expand(config.Profile.load().get("documents.resume")))
    assert now.name == "Sam_Stone_Resume_2.pdf" and b"their own too" in named.read_bytes()
    assert "Manager" in _pdf_text(now)
    assert not [r for r in caplog.records if "Shift Lead" in r.getMessage() or "Manager" in r.getMessage()]


@needs_browser
def test_their_own_saved_while_it_was_being_made_wins(srv, none_given, monkeypatch):
    desk = Desk(srv)
    _make(desk)
    real = render.print_pdf

    async def slow(page_html):
        pdf = await real(page_html)
        _theirs()  # picked on the page meanwhile
        return pdf

    monkeypatch.setattr(render, "print_pdf", slow)
    _rewrite(work_history=[{**JOB, "title": "Shift Lead"}])
    run(desk.refresh_made_resume())
    assert config.Profile.load().get("documents.resume").endswith("job-apply/resume.pdf")
    assert not desk.can_make_resume(config.Profile.load())
    # and saved while the very first one was being made, under the template's own line
    (config.home() / "resume.pdf").unlink()
    assert run(render.make_resume(config.Profile.load(), _page())) is None
    assert (config.home() / "resume.pdf").read_bytes() == b"%PDF-1.4\n% mine\n"


@needs_browser
def test_a_swap_or_a_naming_that_fails_is_made_good_later(srv, none_given, monkeypatch):
    desk = Desk(srv)
    made = _make(desk)
    for step, title in (("_write_bytes_atomic", "Shift Lead"), ("name_resume", "Manager")):
        real = getattr(profile_setup, step)

        def locked(*_):
            raise OSError("locked")

        monkeypatch.setattr(profile_setup, step, locked)
        _rewrite(work_history=[{**JOB, "title": title}])
        run(desk.refresh_made_resume())
        monkeypatch.setattr(profile_setup, step, real)
        assert render.made_current(config.Profile.load()), step  # still the desk's
        _rewrite(work_history=[{**JOB, "title": title + " II"}])
        run(desk.refresh_made_resume())
        assert title + " II" in _pdf_text(made), step


def test_their_own_resume_is_never_unnamed(srv, none_given, monkeypatch):
    """Picked while a page still planned the made one, with every job and school taken out since."""
    _printed(monkeypatch)
    made = _make(None)
    _theirs()
    _rewrite(work_history=[], education_history=[])
    assert run(render.up_to_date(made)) is None
    assert _data()["documents"]["resume"].endswith("job-apply/resume.pdf"), _data()["documents"]


def test_their_own_saved_by_another_desk_right_before_it_is_named_wins(srv, none_given, monkeypatch):
    """Another process, which this one's lock doesn't hold back: saved as the made one's file was put in its place."""
    _printed(monkeypatch)
    _make(None)
    _rewrite(personal={**_data()["personal"], "last_name": "Stone"})
    real = profile_setup._write_bytes_atomic

    def written(target, data):
        real(target, data)
        monkeypatch.setattr(profile_setup, "_write_bytes_atomic", real)
        _theirs()

    monkeypatch.setattr(profile_setup, "_write_bytes_atomic", written)
    assert run(render.make_resume(config.Profile.load(), _page())) is None
    assert _data()["documents"]["resume"].endswith("job-apply/resume.pdf"), _data()["documents"]


def test_one_made_again_under_its_name_leaves_the_profile_as_it_is(srv, none_given, monkeypatch):
    _printed(monkeypatch)
    made = _make(None)
    _rewrite(work_history=[{**JOB, "title": "Shift Lead"}])
    real, wrote = config.write_text_atomic, []
    monkeypatch.setattr(config, "write_text_atomic", lambda path, text: (wrote.append(path), real(path, text)))
    old = made.read_bytes()
    assert run(render.up_to_date(made)) == made and made.read_bytes() != old
    assert config.profile_path() not in wrote and len(wrote) == 1, wrote


@pytest.mark.parametrize("trouble", ["in use", "cut off"])
def test_a_mark_that_cannot_be_read_never_makes_it_theirs(srv, none_given, monkeypatch, trouble):
    _printed(monkeypatch)
    made = _make(None)
    _rewrite(work_history=[{**JOB, "title": "Shift Lead"}])
    real = Path.read_text

    def read(self, *args, **kwargs):
        if self.parent.name == "made-resume":
            if trouble == "in use":
                raise PermissionError(13, "in use")
            return "{"
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(render.StaleResume):
        run(render.up_to_date(made))

    async def go():  # (nor does the window fail for it)
        desk = Desk(srv)
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient() as client:
                url = desk.url.split("#")[0].split("?")[0].rstrip("/") + "/api/profile/form"
                return await client.get(url, headers={"X-Desk-Token": desk.token})
        finally:
            await desk.stop()

    out = run(go())
    assert out.status_code == 200 and out.json()["form"]["resume"]["can_make"] is False, out.text


def test_two_desks_making_it_step_by_step_leave_it_the_desks(srv, none_given, monkeypatch):
    """All of one desk's making, between the other's mark and its file."""
    _printed(monkeypatch)
    made = _make(None)
    _rewrite(work_history=[{**JOB, "title": "Shift Lead"}])
    real, prof, page = profile_setup._write_bytes_atomic, config.Profile.load(), _page()

    def written(target, data):
        monkeypatch.setattr(profile_setup, "_write_bytes_atomic", real)
        lock = config.PROFILE_LOCK
        monkeypatch.setattr(config, "PROFILE_LOCK", threading.RLock())  # (another process has its own)
        other = threading.Thread(target=lambda: asyncio.run(render.make_resume(prof, page)))
        other.start()
        other.join()
        monkeypatch.setattr(config, "PROFILE_LOCK", lock)
        real(target, data)

    monkeypatch.setattr(profile_setup, "_write_bytes_atomic", written)
    run(render.make_resume(prof, page))
    old = made.read_bytes()
    _rewrite(work_history=[{**JOB, "title": "Manager"}])
    assert run(render.up_to_date(made)) == made and made.read_bytes() != old


# A desk of its own process, that makes the resume again each time the profile it's told of is there
OTHER_DESK = """
import asyncio, hashlib, os, sys, time
from job_apply import config, render
times = [0]
async def pdf(page):
    times[0] += 1
    return f"%PDF {os.getpid()} {times[0]} {hashlib.sha256(page.encode()).hexdigest()}".encode()
render.print_pdf = pdf
print("ready", flush=True)
for line in sys.stdin:
    at = float(line)
    while time.time() < at:
        pass
    made = config.expand(config.Profile.load().get("documents.resume"))
    try:
        out = asyncio.run(render.up_to_date(made))
        print("given" if out else "none", flush=True)
    except render.StaleResume:
        print("stale", flush=True)
"""


@pytest.mark.slow
def test_two_processes_making_it_at_once_never_leave_it_without_its_mark(srv, none_given, monkeypatch):
    _printed(monkeypatch)
    _make(None)
    desks = [subprocess.Popen([sys.executable, "-c", OTHER_DESK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8") for _ in range(2)]
    try:
        for each in desks:
            assert each.stdout.readline().strip() == "ready"
        lost, said = [], []
        for i in range(150):
            _rewrite(work_history=[{**JOB, "title": f"Clerk {i}"}])
            at = time.time() + 0.02
            for each in desks:
                each.stdin.write(f"{at}\n")
                each.stdin.flush()
            said += [each.stdout.readline().strip() for each in desks]
            if not render.made_current(config.Profile.load()):
                lost.append(i)
                _rewrite(documents={"resume": ""})
                _make(None)
        assert not lost and set(said) <= {"given", "stale"} and "given" in said, (lost, said)
    finally:
        for each in desks:
            each.stdin.close()
            each.wait(10)


def test_the_window_saves_again_after_the_name_changed(srv, none_given, monkeypatch):
    """The made resume goes by a new name then, in the profile too: no change of anyone else's."""
    _printed(monkeypatch)
    _make(None)
    desk = Desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(headers={"X-Desk-Token": desk.token}) as client:
                url = desk.url.split("#")[0].split("?")[0].rstrip("/") + "/api/profile"
                form = (await client.get(f"{url}/form")).json()["form"]
                personal, version, out = {**form["personal"], "last_name": "Stone"}, form["version"], []
                for phone in ("480-555-0123", "480-555-0199"):
                    personal["phone"] = phone
                    out.append(await client.post(f"{url}/save", json={"form": {"personal": personal,
                                                                               "version": version}}))
                    version = out[-1].json().get("version")
                return out
        finally:
            await desk.stop()

    first, second = run(go())
    assert first.status_code == 200 and "Sam_Stone" in _data()["documents"]["resume"], first.text
    assert second.status_code == 200, second.text


def test_a_change_made_elsewhere_while_it_is_made_again_is_never_saved_over(srv, none_given, monkeypatch):
    """Another desk changes a job's title while the save's resume prints: the window's next save is refused."""
    _printed(monkeypatch)
    _make(None)
    desk, print_pdf = Desk(srv), render.print_pdf

    async def printed(page):
        _rewrite(work_history=[{**JOB, "title": "Changed elsewhere"}])
        return await print_pdf(page)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(headers={"X-Desk-Token": desk.token}) as client:
                url = desk.url.split("#")[0].split("?")[0].rstrip("/") + "/api/profile"
                form = (await client.get(f"{url}/form")).json()["form"]
                monkeypatch.setattr(render, "print_pdf", printed)
                sent = {"personal": {**form["personal"], "phone": "480-555-0111"}, "jobs": form["jobs"]}
                first = await client.post(f"{url}/save", json={"form": {**sent, "version": form["version"]}})
                return first, await client.post(f"{url}/save", json={"form": {**sent,
                                                                             "version": first.json()["version"]}})
        finally:
            await desk.stop()

    first, second = run(go())
    assert first.status_code == 200 and second.status_code == 400, (first.text, second.text)
    assert _data()["work_history"][0]["title"] == "Changed elsewhere"


@pytest.mark.parametrize("degree", ["B.Sc.", "B.Tech", "LLB", "Currently studying welding",
                                    "HVAC certificate, ongoing", "Certificate not earned"])
def test_a_school_written_by_hand_that_never_says_it_was_finished_still_isnt(none_given, degree):
    _rewrite(work_history=[], education={"degrees_earned": []},
             education_history=[{"school": "Example State", "degree": degree, "end": YEAR}])
    assert f"In progress, expected {YEAR}" in _words(_page()), _words(_page())


def test_none_is_made_with_no_name_to_head_it(srv, none_given, monkeypatch):
    _printed(monkeypatch)
    _rewrite(personal={**_data()["personal"], "first_name": None, "last_name": None})
    desk = Desk(srv)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient(headers={"X-Desk-Token": desk.token}) as client:
                url = desk.url.split("#")[0].split("?")[0].rstrip("/") + "/api/profile/simple-resume"
                return await client.post(url, json={})
        finally:
            await desk.stop()

    out = run(go())
    assert out.status_code == 400 and "your name" in out.json()["error"].lower(), out.text
    # and one made before the name was taken out isn't sent
    _rewrite(personal={**_data()["personal"], "first_name": "Sam", "last_name": "Rivera"})
    made = _make(None)
    _rewrite(personal={**_data()["personal"], "first_name": None, "last_name": None})
    with pytest.raises(render.StaleResume):
        run(render.up_to_date(made))


@needs_browser
def test_a_very_long_word_stays_on_the_page(srv, none_given):
    _rewrite(work_history=[{**JOB, "title": "W" * 300, "description": ["x" * 600]}])

    async def go():
        page = await srv.browser.page()
        await page.set_viewport_size({"width": 816, "height": 1056})
        await page.set_content(_page())
        return await page.evaluate("[document.documentElement.scrollWidth, innerWidth]")

    wide, page = run(go())
    assert wide <= page, (wide, page)


@needs_browser
def test_every_job_and_school_removed_and_it_is_no_longer_named(srv, none_given):
    desk = Desk(srv)
    made = _make(desk)
    _rewrite(work_history=[], education_history=[])
    run(desk.refresh_made_resume())
    assert not config.Profile.load().get("documents.resume") and "Cashier" in _pdf_text(made)


FORM = """<!doctype html><title>Apply</title><h1>Application</h1><form onsubmit="return false">
<label for=f>First Name*</label><input id=f required><label for=cv>Resume*</label><input id=cv type=file required>
<label for=q>Favourite tool of the trade?*</label><input id=q required><button type=button>Next</button></form>
<script>window.got=[];document.getElementById('cv').onchange=async(e)=>{
const b=new Uint8Array(await e.target.files[0].arrayBuffer());
window.got.push(btoa(String.fromCharCode(...b)))}</script>"""


def _apply(srv, desk, before):
    """The job queued on a made-up form; `before` runs once it's queued. (the run, the files the page was given)"""
    job = srv.add_job(url="https://example.com/apply", title="Clerk", company="Example")["job"]
    applier = desk.applier

    async def serve(route):
        await route.fulfill(status=200, content_type="text/html", body=FORM)

    async def go():
        await srv.browser.page()
        await srv.browser._ctx.route("https://example.com/**", serve)
        applier.start()
        try:
            r = applier.enqueue(job["id"])
            before()
            await until(lambda: r.status not in ("queued", "running"), about=state(r))
            return r, await r.page.evaluate("window.got")
        finally:
            await applier.stop()

    return run(go())


@needs_browser
def test_it_is_never_uploaded_old(srv, none_given, tmp_path):
    desk = Desk(srv)
    _make(desk)
    r, got = _apply(srv, desk, lambda: _rewrite(work_history=[{**JOB, "title": "Shift Lead"}]))  # by hand, or Claude
    sent = tmp_path / "sent.pdf"
    sent.write_bytes(base64.b64decode(got[0]))
    assert "Shift Lead" in _pdf_text(sent) and "Cashier" not in _pdf_text(sent), r.log


@needs_browser
def test_their_own_given_as_it_was_about_to_go_up_goes_up_instead(srv, none_given, monkeypatch):
    _printed(monkeypatch)
    _make(None)
    real, given = render.up_to_date, []

    async def asked(path):
        if not given:
            given.append(path)
            _theirs()
        return await real(path)

    monkeypatch.setattr(render, "up_to_date", asked)
    r, got = _apply(srv, Desk(srv), lambda: None)
    assert r.code == "questions" and [base64.b64decode(x) for x in got] == [b"%PDF-1.4\n% mine\n"], (r.reason, r.log)
    assert not r.went_in.over.made_of


@needs_browser
def test_one_that_cannot_be_made_again_stops_the_job_and_nothing_goes_up(srv, none_given, monkeypatch, caplog):
    desk = Desk(srv)
    _make(desk)

    async def broken(page_html):
        raise RuntimeError(page_html)

    monkeypatch.setattr(render, "print_pdf", broken)
    with caplog.at_level(logging.DEBUG):
        r, got = _apply(srv, desk, lambda: _rewrite(work_history=[{**JOB, "title": "Shift Lead"}]))
    assert got == [] and (r.status, r.code) == ("needs_you", "resume_not_remade"), (r.reason, r.log)
    assert "Shift Lead" not in f"{r.reason} {r.log}"
    assert not [x for x in caplog.records if "Shift Lead" in x.getMessage()]
    # (and what went in before the stop is on the job's "What went in" panel)
    assert [a["value"] for a in r.went_in.answers.values()] == ["Sam"], r.went_in.answers


def _named_made(home) -> Path:
    """conftest's profile with a resume the desk made in the stead of its own."""
    profile(home, lambda data: data.update(documents={"resume": ""}))
    return _make(None)


def _lead(data) -> None:
    data["work_history"][0]["title"] = "Shift Lead"


def _none_left(data) -> None:
    data.update(work_history=[], education_history=[], education={})


@pytest.mark.parametrize("rows, was, now", [
    ([{"from": "documents.resume", "uploaded": True}], "old", "new"),
    ([{"from": "documents.resume"}], "old", "old"),  # (on the page already)
    ([{"from": "documents.resume"}], "", "kept"),  # (there before the desk came: from no one knows when)
    ([], "", "new"), (None, "", "new"), (None, "old", "old")])  # (it may have gone in as the fill failed)
def test_what_went_in_was_made_of_is_kept(srv, monkeypatch, rows, was, now):
    applier, r = Applier(srv), Run(job_id=srv.add_job(url="https://example.com/1", title="Clerk",
                                                      company="Example")["job"]["id"])
    r.went_in.over.made_of = was

    async def fill(**_):
        srv.browser.made_resumes[r.page] = "new"
        if rows is None:
            raise RuntimeError("the tab closed")
        return {"filled": rows}

    monkeypatch.setattr(srv, "autofill", fill)
    try:
        run(applier._profile_fill(r))
    except RuntimeError:
        assert rows is None
    assert r.went_in.over.made_of == now


ONE_PAGE = """<!doctype html><title>Apply</title><h1>Application</h1><form onsubmit="event.preventDefault();sent()">
<label for=f>First Name*</label><input id=f required><label for=l>Last Name*</label><input id=l required>
<label for=e>Email*</label><input id=e type=email required>
<label for=cv>Resume*</label><input id=cv type=file required>
<label for=q>Which locker room do you want?*</label><input id=q required>
<button type=submit>Submit Application</button></form>
<script>function sent(){localStorage.setItem("sent",'{"it":"went"}');
document.body.innerHTML="<h1>Thank you for applying!</h1>"}</script>"""


@needs_browser
@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("change, saved_on_the_page, gone", [
    (None, False, True), (_lead, False, False), (_lead, True, False), (_lead, False, True), (_lead, True, True),
    (_none_left, False, True)],
    ids=["nothing", "by-hand", "on-the-page", "by-hand-box-gone", "on-the-page-box-gone", "every-job-gone"])
def test_an_old_one_already_on_the_page_is_never_sent_by_itself(srv, job_apply_home, monkeypatch, change,
                                                                saved_on_the_page, gone):
    """Submit for me, on a page whose Submit is its own, with what the resume was made of changed while the job waits
    on a question; `gone`: the site takes its resume box off once it has the file. Their own Submit still sends it."""
    _printed(monkeypatch)
    _named_made(job_apply_home)
    body = ONE_PAGE if not gone else ONE_PAGE.replace("<script>", """<script>
document.getElementById("cv").onchange=(e)=>{document.querySelector("label[for=cv]").remove();
const p=document.createElement("p");p.textContent="Resume: "+e.target.files[0].name;e.target.replaceWith(p)};""")
    job = srv.add_job(url="https://jobs.fab.example/apply", title="Clerk", company="Example Fab")["job"]
    applier = Applier(srv)
    applier.auto_submit = True

    async def go():
        await _serve(srv, {"https://jobs.fab.example/apply": body}, [])
        applier.start()
        try:
            r = applier.enqueue(job["id"], submit=True)
            await stopped(applier, r)
            assert r.code == "questions", (r.reason, r.log)
            if change:
                profile(job_apply_home, change)
            if saved_on_the_page:
                await Desk(srv).refresh_made_resume()
            await answer(applier, r)
            await stopped(applier, r)
            held = r.status, list(r.look_at), await r.page.evaluate("localStorage.getItem('sent')")
            if r.status == "ready":
                applier.submit_now(r.job_id)
                await stopped(applier, r)
            return r, held
        finally:
            await applier.stop()

    r, (status, look_at, sent) = run(go())
    if change is None:
        assert status == "submitted" and sent, (r.reason, r.log)
        return
    assert status == "ready" and sent is None, (r.reason, r.log)
    assert len(look_at) == 1 and "resume" in look_at[0].lower() and "before you changed" in look_at[0], look_at
    assert r.status == "submitted", (r.reason, r.log)  # (their own Submit)
    assert "Shift Lead" not in f"{r.log} {look_at}"


@needs_browser
@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("change", [None, _lead])
@pytest.mark.parametrize("submit", [True, False])
def test_a_step_that_may_send_an_old_one_is_theirs_to_press(srv, job_apply_home, monkeypatch, submit, change):
    """answers.html's second step doesn't say that another follows: its button may be what sends it, for the person's
    own job as for autopilot's."""
    _printed(monkeypatch)
    _named_made(job_apply_home)
    pressed = []
    real = Applier._may_send
    monkeypatch.setattr(Applier, "_may_send", lambda self, r, data, *a, **k: (
        pressed.append(data["title"]), real(self, r, data, *a, **k))[1])

    async def then(applier, r):
        if change:
            profile(job_apply_home, change)
        r.submit = submit
        await answer(applier, r)

    async def theirs(applier, r):
        held.append((r.status, list(pressed), r.reason, list(r.look_at)))
        applier.submit_now(r.job_id)

    held: list = []
    r, sent = waits(srv, "file", then=[then, *([theirs] if change else [])])
    if change is None:
        assert "Questions" in pressed and r.status == ("submitted" if submit else "ready"), (r.reason, r.log)
        return
    status, before, reason, look_at = held[0]
    assert status == "ready" and "Questions" not in before, (reason, r.log)
    assert "may send the application" in reason and any("resume" in line.lower() for line in look_at), (reason, look_at)
    assert "went on to another step" in r.reason, (r.reason, r.log)  # (their Submit presses it)


@needs_browser
def test_a_resume_named_and_gone_is_theirs_and_a_failure_says_none_of_its_words(srv, none_given, monkeypatch, caplog):
    _rewrite(documents={"resume": str(none_given / "elsewhere.pdf")})
    desk = Desk(srv)
    assert not desk.can_make_resume(config.Profile.load())
    _rewrite(documents={"resume": ""})
    assert desk.can_make_resume(config.Profile.load())

    async def broken(page_html):
        raise RuntimeError(page_html)

    monkeypatch.setattr(render, "print_pdf", broken)

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with httpx.AsyncClient() as client:
                headers = {"X-Desk-Token": desk.token}
                url = desk.url.split("#")[0].split("?")[0].rstrip("/") + "/api/profile/simple-resume"
                shown = (await client.post(url, json={}, headers=headers)).json()
                return (await client.post(url, json={"keep": shown["seen"]}, headers=headers))
        finally:
            await desk.stop()

    with caplog.at_level(logging.DEBUG):
        out = run(go())
    assert out.status_code == 500 and "Cashier" not in out.text, out.text
    assert not [r for r in caplog.records if "Cashier" in r.getMessage()]
    assert not (config.home() / "made-resume").exists() and not config.Profile.load().get("documents.resume")


@needs_browser
def test_setup_shows_it_before_keeping_it(srv, job_apply_home):
    (job_apply_home / "resume.pdf").unlink()  # (the template names its own folder's resume: none there yet)
    config.profile_path().write_text(config.TEMPLATE_PROFILE.read_text(encoding="utf-8"), encoding="utf-8")
    (job_apply_home / "resume.pdf").unlink()

    async def body(page, desk):
        await _about(page)
        await _next(page)
        await _next(page)  # (past the quick questions)
        await page.wait_for_selector("[data-step='6']:not([hidden]) [data-act=setup-make]")
        said = await page.inner_text("#setup-make")
        await page.click("[data-act=setup-make]")
        await page.wait_for_selector("#setup-error:not(:empty)")
        empty = await page.inner_text("#setup-error")
        await page.click("[data-act=setup-add-job]")
        for key, value in (("title", "Cashier"), ("company", "Example Market"), ("start", "2022-05"),
                           ("end", "present")):
            await page.fill(f"[data-sf-row=jobs][data-k={key}]", value)
        await page.click("[data-act=setup-make]")
        await page.wait_for_selector("#setup-make iframe")
        shown = await page.get_attribute("#setup-make iframe", "srcdoc")
        kept_yet = _data()["documents"]["resume"]
        # typing on takes the preview away
        await page.fill("[data-sf-row=jobs][data-k=title]", "Lead Cashier")
        gone = await page.locator("#setup-make iframe").count()
        await page.click("[data-act=setup-make]")
        await page.wait_for_selector("#setup-make iframe")
        await page.click("[data-act=setup-make-keep]")
        await page.wait_for_function("document.querySelector('#setup-make').innerText.includes('The desk made it')")
        state = json.dumps(await page.evaluate("state"))
        return said, empty, shown, kept_yet, gone, state

    said, empty, shown, kept_yet, gone, state = _on_page(srv, body)
    assert "You see it before it is kept" in said and "employers whose form asks for a resume" in said, said
    assert "Add a job or a school first" in empty
    assert "Cashier, Example Market" in shown and "Summary" not in shown
    assert kept_yet.endswith("resume.pdf") and "made-resume" not in kept_yet and gone == 0
    made = Path(config.expand(_data()["documents"]["resume"]))
    assert made.parent.name == "made-resume" and "Lead Cashier" in _pdf_text(made)
    assert "Lead Cashier" not in state and _mark_of(made).is_file()

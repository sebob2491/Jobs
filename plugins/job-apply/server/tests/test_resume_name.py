"""The resume said by the name of the file the person picked and the day, not "resume.pdf", with an Open of that one
file (/api/open/resume). Made-up files and names only: the repo is public."""

import base64
import json
import os
import sys
from datetime import date, datetime

import pytest
from conftest import browser_available, open_desk, person_browser, run
from test_desk_buttons import _idle_desk
from test_desk_settings import _calls, _desk

from job_apply import config, pipeline, profile_setup, window

PDF = b"%PDF-1.4\n% a made-up resume\n"
NAME = "Sam Rivera, technician (final).pdf"
TODAY = date.today().isoformat()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
DAY = f"{MONTHS[date.today().month - 1]} {date.today().day}"


def _pick(name=NAME, raw=PDF):
    return ("POST", "/api/profile/resume", {"name": name, "data": base64.b64encode(raw).decode()})


def _said(desk) -> dict:
    return _calls(desk, [("GET", "/api/state", None)])[0][1]["profile"]["resume_file"]


def _old(path) -> None:
    """The copy as an earlier version left it: no note of its name, saved on Dec 3."""
    then = datetime(2026, 12, 3, 12).timestamp()
    os.utime(path, (then, then))


def test_the_resume_is_said_by_the_picked_files_name_and_day(srv, job_apply_home):
    want = {"name": NAME, "day": TODAY, "how": "added"}
    asks = [_pick(), ("GET", "/api/state", None), ("GET", "/api/profile/form", None)]
    picked, state, form = _calls(_desk(srv), asks)
    assert (job_apply_home / "resume.pdf").read_bytes() == PDF  # (the copy's name is the desk's own, as before)
    assert picked[1]["resume"]["file"] == want and state[1]["profile"]["resume_file"] == want
    assert form[1]["form"]["resume"]["file"] == want


def test_an_older_copy_and_one_put_there_since_are_said_by_their_day(srv, job_apply_home):
    resume = job_apply_home / "resume.pdf"
    _old(resume)
    older = {"name": "", "day": "2026-12-03", "how": "added"}
    assert _said(_desk(srv)) == older
    _calls(_desk(srv), [_pick()])
    resume.write_bytes(PDF + b"another, put over it by hand")
    _old(resume)
    assert _said(_desk(srv)) == older  # (never the picked one's name on a file that isn't it)
    resume.unlink()
    assert _said(_desk(srv)) is None


def test_a_file_named_elsewhere_has_its_own_name(tmp_path):
    mine = tmp_path / "Documents" / "resume.pdf"
    mine.parent.mkdir()
    mine.write_bytes(PDF)
    _old(mine)
    assert profile_setup.file_said(mine) == {"name": "resume.pdf", "day": "2026-12-03", "how": "changed"}


@pytest.mark.parametrize("name, shown", [
    (r"C:\Users\Sam\Desktop\CV.pdf", "CV.pdf"), ("/home/sam/CV.pdf", "CV.pdf"),
    ("a\u202efdp.\n CV.pdf", "afdp. CV.pdf"),
    ("x" * 300 + ".pdf", "x" * 109 + "\u2026" + "x" * 6 + ".pdf")])
def test_the_name_is_the_files_last_part_alone_and_plain(job_apply_home, name, shown):
    profile_setup.save_resume(name, base64.b64encode(PDF).decode())
    assert profile_setup.file_said(job_apply_home / "resume.pdf")["name"] == shown


def test_a_note_that_cant_be_read_says_the_day(job_apply_home):
    _old(job_apply_home / "resume.pdf")
    for note in ("{", "[]", '{"name": 3}', "\udcff"):
        (job_apply_home / "resume.picked.json").write_text(note, encoding="utf-8", errors="surrogateescape")
        assert profile_setup.file_said(job_apply_home / "resume.pdf")["day"] == "2026-12-03"


def test_open_opens_the_profiles_resume_alone_whatever_the_request_holds(srv, job_apply_home, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(window, "open_document", lambda path: opened.append(path) or True)
    other = tmp_path / "other.pdf"
    other.write_bytes(PDF)
    asks = [("POST", "/api/open/resume", body) for body in (None, {"path": str(other)}, "not json")]
    assert _calls(_desk(srv), asks) == [(200, {"opened": True})] * 3
    assert opened == [job_apply_home / "resume.pdf"] * 3
    desk = _desk(srv)
    assert [s for s, _ in _calls(desk, asks[:1], token=False)] == [403]
    monkeypatch.setattr(window, "open_document", lambda path: False)
    assert _calls(_desk(srv), asks[:1]) == [(502, {"error": "The file couldn't be opened."})]
    (job_apply_home / "resume.pdf").unlink()
    [(status, said)] = _calls(_desk(srv), asks[:1])
    assert status == 404 and str(job_apply_home) not in json.dumps(said)


def test_open_document_opens_a_document_and_nothing_that_runs(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(window.subprocess, "Popen", lambda args, **kw: started.append((args[-1], kw.get("shell"))))
    if sys.platform == "win32":
        monkeypatch.setattr(window.os, "startfile", lambda path: started.append((path, None)))
    for name in ("cv.pdf", "cv.DOCX", "cv.exe", "cv.bat", "cv.desktop", "cv"):
        (tmp_path / name).write_bytes(PDF)
    assert [n for n in ("cv.pdf", "cv.DOCX", "cv.exe", "cv.bat", "cv.desktop", "cv", "gone.pdf")
            if window.open_document(tmp_path / n)] == ["cv.pdf", "cv.DOCX"]
    assert started == [(str((tmp_path / n).resolve()), None) for n in ("cv.pdf", "cv.DOCX")]
    assert not window.open_document(tmp_path)


def test_what_went_in_names_the_picked_file_and_a_later_pick_changes_nothing(job_apply_home):
    def fill(path):
        r = pipeline.Run(job_id=1)
        box = {"id": "r", "kind": "file", "label": "Resume", "value": ""}
        pipeline._went_in(r, [{"id": "r", "value": str(path), "from": "documents.resume"}],
                          {"url": "https://jobs.example.com/1", "fields": [box]})
        return r
    profile_setup.save_resume(NAME, base64.b64encode(PDF).decode())
    was = fill(job_apply_home / "resume.pdf")
    profile_setup.save_resume("Other.pdf", base64.b64encode(PDF + b"2").decode())
    assert was.went_in.public()["files"] == [{"label": "Resume", "name": "resume.pdf", "picked": NAME, "day": TODAY}]
    assert not [line for line in was.log if NAME in line]
    job = job_apply_home / "applications" / "1" / "resume.pdf"  # (one written for the job is no picked file)
    job.parent.mkdir(parents=True)
    job.write_bytes(PDF)
    assert fill(job).went_in.public()["files"] == [{"label": "Resume", "name": "resume.pdf"}]


@pytest.mark.parametrize("note", [{}, {"day": 3}, {"day": None}])
def test_a_note_with_no_day_or_one_that_isnt_text_says_the_day(job_apply_home, note):
    resume = job_apply_home / "resume.pdf"
    _old(resume)
    (job_apply_home / "resume.picked.json").write_text(
        json.dumps({"name": NAME, "sha256": config.file_sha256(resume), **note}), encoding="utf-8")
    assert profile_setup.file_said(resume) == {"name": "", "day": "2026-12-03", "how": "added"}


def test_open_takes_the_first_of_a_list_of_resumes(srv, job_apply_home, monkeypatch):
    opened = []
    monkeypatch.setattr(window, "open_document", lambda path: opened.append(path) or True)
    path = job_apply_home / "profile.yaml"
    path.write_text(config.set_yaml_value(path.read_text(encoding="utf-8"), ("documents", "resume"),
                                          [str(job_apply_home / "gone.pdf"), str(job_apply_home / "resume.pdf")]),
                    encoding="utf-8")
    assert _calls(_desk(srv), [("POST", "/api/open/resume", None)]) == [(200, {"opened": True})]
    assert opened == [job_apply_home / "resume.pdf"]


@pytest.mark.skipif(not browser_available(), reason="no Playwright Chromium installed")
def test_settings_and_the_setup_window_say_it_and_open_it(srv, job_apply_home, monkeypatch):
    opened = []
    monkeypatch.setattr(window, "open_document", lambda path: opened.append(path) or True)
    _old(job_apply_home / "resume.pdf")
    desk = _idle_desk(srv)
    text = "(id) => document.getElementById(id).textContent"

    async def go():
        await desk.start(port=0, open_browser=False)
        try:
            async with person_browser() as browser:
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await open_desk(page, desk, "settings/documents")
                seen = {"old": await page.evaluate(text, "set-resume-said")}
                await page.click("#set-resume-open")
                await page.wait_for_function("() => !document.querySelector('[data-saving]')")
                async with page.expect_file_chooser() as chooser:
                    await page.click("#set-resume")
                await (await chooser.value).set_files({"name": NAME, "mimeType": "application/pdf", "buffer": PDF})
                await page.wait_for_function("() => !document.querySelector('[data-saving]')")
                await page.evaluate("() => refresh()")
                seen["new"] = await page.evaluate(text, "set-resume-said")
                await page.evaluate("() => openSetup(false, 'list')")
                await page.evaluate("() => { setupStep = 4; renderSetup(); }")
                seen["setup"] = await page.evaluate(text, "setup-resume-now")
                await page.click("#setup-open button")
                await page.wait_for_function("() => !busy")
                await browser.close()
                return seen
        finally:
            await desk.stop()

    seen = run(go())
    assert seen["old"] == "Added Dec 3"
    assert seen["new"] == f"{NAME}, added {DAY}"
    assert seen["setup"].startswith(f"Your resume: {NAME}, added {DAY}.")
    assert opened == [config.home() / "resume.pdf"] * 2


def test_a_resume_read_by_the_page_at_that_moment_is_replaced_a_moment_later(job_apply_home, monkeypatch):
    """Windows refuses to replace a file that is open, and the page's poll reads the resume to say which it is."""
    replace, refused = os.replace, []

    def busy(src, dst):
        if str(dst).endswith("resume.pdf") and len(refused) < 2:
            refused.append(dst)
            raise PermissionError(13, "in use")
        return replace(src, dst)
    monkeypatch.setattr(os, "replace", busy)
    saved = profile_setup.save_resume("Sam Rivera.pdf", base64.b64encode(b"%PDF-1.4 a new one").decode())
    assert saved.read_bytes() == b"%PDF-1.4 a new one" and len(refused) == 2

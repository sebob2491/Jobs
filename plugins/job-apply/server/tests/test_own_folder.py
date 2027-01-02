"""A second person's desk folder (JOB_APPLY_HOME=~/.job-apply-sam) never uses the first one's files."""

import sys
from pathlib import Path, PureWindowsPath

import pytest
import yaml
from conftest import run

from job_apply import config, doctor, letters, pipeline
from job_apply.autofill import resolve_field

TEMPLATES = "~/.job-apply/resume.pdf"  # the template's own line before a new folder's named its own
SLOTS = ("resume", "cover_letter", "transcripts", "references", "certificates")


def made(folder, content=None, **documents):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profile.yaml").write_text(yaml.safe_dump(
        {"personal": {"first_name": "Sam", "last_name": "Rivera"}, "documents": documents}), encoding="utf-8")
    if content:
        (folder / "resume.pdf").write_bytes(content)
    return folder


@pytest.fixture
def top(tmp_path, monkeypatch):
    """A home folder with the first person's desk in it, its resume there; the desk run is the first person's."""
    top = tmp_path / "home"
    made(top / ".job-apply", b"%PDF-1.4 the first's", resume=TEMPLATES)
    monkeypatch.setenv("HOME", str(top))
    monkeypatch.setenv("USERPROFILE", str(top))
    monkeypatch.delenv("JOB_APPLY_HOME")
    return top


@pytest.fixture
def sam(top, monkeypatch):
    """...and a second one's beside it, whose desk is the one run, made from the template as it was."""
    folder = made(top / ".job-apply-sam", resume=TEMPLATES)
    monkeypatch.setenv("JOB_APPLY_HOME", "~/.job-apply-sam")
    return folder


def test_the_second_folder_uses_its_own_resume(sam):
    (sam / "resume.pdf").write_bytes(b"%PDF-1.4 sam's")
    prof = config.Profile.load()
    assert prof.document_files("resume") == [sam / "resume.pdf"]
    assert not [m for m in prof.missing_required() if "documents.resume" in m]
    box = {"id": "r", "kind": "file", "label": "Resume", "required": True}
    assert resolve_field(box, prof, {}).value == str(sam / "resume.pdf")


def test_with_a_resume_only_in_the_first_the_second_has_none(sam):
    prof = config.Profile.load()
    assert prof.document_files("resume") == []
    assert f"documents.resume (file not found: {sam / 'resume.pdf'})" in prof.missing_required()
    box = {"id": "r", "kind": "file", "label": "Resume", "required": True}
    got = resolve_field(box, prof, {})
    assert got is None or "job-apply" not in str(got.value)
    assert letters.resume_source(prof) == ("", None)


def refused(written, own):
    """A path into another's folder: no file is found at it, in this folder or theirs."""
    found = config.expand(written)
    return found and own in found.parents and not found.exists()


@pytest.mark.parametrize("slot", SLOTS)
def test_another_path_into_the_firsts_folder_is_missing_and_said_never_swapped(top, sam, slot):
    for folder, words in ((top / ".job-apply", b"the first's"), (sam, b"sam's")):
        (folder / "documents").mkdir()
        (folder / "documents" / "x.pdf").write_bytes(b"%PDF-1.4 " + words)
    made(sam, **{slot: "~/.job-apply/documents/x.pdf"})
    prof = config.Profile.load()
    assert prof.document_files(slot) == []
    if slot != "resume":
        [line] = [g for g in prof.profile_gaps() if g.startswith(f"documents.{slot} ")]
    else:
        [line] = [m for m in prof.missing_required() if m.startswith("documents.resume ")]
    assert line == f"documents.{slot} (that file is in another desk's folder: pick it again)"


def test_a_third_folders_resume_is_never_swapped_for_the_firsts(top, monkeypatch):
    made(top / ".job-apply-backup", b"%PDF-1.4 a backup", resume="~/.job-apply-backup/resume.pdf")
    made(top / ".job-apply", b"%PDF-1.4 the first's", resume="~/.job-apply-backup/resume.pdf")
    assert config.Profile.load().document_files("resume") == []
    assert f"documents.resume ({config.ANOTHERS})" in config.Profile.load().missing_required()


@pytest.mark.parametrize("desk, named", [
    ("~/Sam", "~/Alex/resume.pdf"),  # a second desk whose profile was copied from another, both kept elsewhere
    ("~/.job-apply", "~/Alex/resume.pdf"),  # the usual desk naming another's
    ("~", "~/.job-apply/./resume.pdf"),  # a desk folder that holds the other one
    ("~", "{top}/.job-apply/resume.pdf"),
])
def test_another_desks_file_wherever_that_desk_is_kept(top, monkeypatch, desk, named):
    alex = made(top / "Alex", b"%PDF-1.4 alex's", resume="~/Alex/resume.pdf")
    (alex / "applications").mkdir()
    (top / ".job-apply" / "applications").mkdir()
    monkeypatch.setenv("JOB_APPLY_HOME", desk)
    made(config.home(), resume=named.replace("{top}", top.as_posix()))
    assert config.Profile.load().document_files("resume") == []


@pytest.mark.skipif(sys.platform == "win32", reason="a link takes rights Windows may not give")
def test_the_desks_own_folder_is_its_own_through_a_link(top, monkeypatch):
    real = made(top / "Synced" / "jobs", b"%PDF-1.4 mine", resume=TEMPLATES)
    (real / "applications").mkdir()
    (top / ".job-apply").rename(top / "was")
    (top / ".job-apply").symlink_to(real)
    monkeypatch.setenv("JOB_APPLY_HOME", str(real))
    assert config.Profile.load().document_files("resume") == [top / ".job-apply" / "resume.pdf"]


def test_a_folder_that_is_no_desk_is_used_as_named(top, monkeypatch):
    (top / "Documents" / "applications").mkdir(parents=True)  # (no profile.yaml: the person's own folder)
    (top / "Documents" / "cv.pdf").write_bytes(b"%PDF-1.4 mine")
    made(top / ".job-apply", resume="~/Documents/cv.pdf")
    assert config.Profile.load().document_files("resume") == [top / "Documents" / "cv.pdf"]


def test_however_the_first_folders_file_is_written(top, sam, monkeypatch):
    first, own = top / ".job-apply" / "resume.pdf", sam / "resume.pdf"
    own.write_bytes(b"%PDF-1.4 sam's")
    monkeypatch.setenv("WHERE", str(top))
    monkeypatch.chdir(top)
    assert config.expand(TEMPLATES) == own
    for written in (str(first), first.as_posix(), "$WHERE/.job-apply/resume.pdf",
                    "~/.job-apply-sam/../.job-apply/resume.pdf", ".job-apply/resume.pdf"):
        assert refused(written, sam), written
    elsewhere = top / "Documents" / "mine.pdf"
    for theirs in (elsewhere, own, top / ".job-applying.pdf", top / "job-apply" / "resume.pdf"):
        assert config.expand(str(theirs)) == theirs


def test_however_the_second_folder_is_named(top, sam, tmp_path, monkeypatch):
    _link(tmp_path / "sams", sam, folder=True)
    for desk in (top / "Documents" / ".." / ".job-apply-sam", tmp_path / "sams"):
        monkeypatch.setenv("JOB_APPLY_HOME", str(desk))
        assert config.expand(TEMPLATES) == desk / "resume.pdf"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own paths")
def test_however_windows_writes_it(top, sam):
    first = str(top / ".job-apply" / "resume.pdf")
    for written in (r"~\.job-apply\resume.pdf", r"%USERPROFILE%\.job-apply\resume.pdf", first.upper(),
                    "\\\\?\\" + first):
        assert refused(written, sam), written


@pytest.mark.parametrize("written, within", [
    (r"C:\Users\Sam\.job-apply\resume.pdf", "resume.pdf"),
    ("c:/users/sam/.JOB-APPLY/documents/resume.pdf", r"documents\resume.pdf"),
    (r"\\?\C:\Users\Sam\.job-apply\resume.pdf", "resume.pdf"),
    (r"C:\Users\Sam\.job-apply-kim\resume.pdf", None),
    (r"D:\Users\Sam\.job-apply\resume.pdf", None)])
def test_a_windows_path_is_read_as_windows_reads_it(written, within):
    got = config._inside(PureWindowsPath(written), PureWindowsPath(r"C:\Users\Sam\.job-apply"))
    assert got == (PureWindowsPath(within) if within else None)


def _link(at: Path, to: Path, folder=False):
    try:
        at.symlink_to(to, target_is_directory=folder)
    except OSError:
        pytest.skip("no links here")


def test_a_link_to_the_firsts_file_is_the_firsts(top, sam):
    first = top / ".job-apply" / "resume.pdf"
    _link(top / "resume.pdf", first)
    assert refused("~/resume.pdf", sam)
    _link(sam / "resume.pdf", first)
    for written in (TEMPLATES, "~/.job-apply-sam/resume.pdf"):
        found = config.expand(written)
        assert found and sam in found.parents and not found.exists()


def test_folders_that_are_links_themselves(top, tmp_path, monkeypatch):
    """The second's folder kept on another drive, by a link; and a link that is only another name of the first's."""
    there = made(tmp_path / "drive", b"%PDF-1.4 sam's", resume=TEMPLATES)
    _link(top / ".job-apply-sam", there, folder=True)
    _link(top / ".job-apply-me", top / ".job-apply", folder=True)
    monkeypatch.setenv("JOB_APPLY_HOME", str(top / ".job-apply-sam"))
    assert config.Profile.load().document_files("resume") == [top / ".job-apply-sam" / "resume.pdf"]
    monkeypatch.setenv("JOB_APPLY_HOME", str(top / ".job-apply-me"))
    assert config.expand(TEMPLATES) == top / ".job-apply" / "resume.pdf"
    monkeypatch.delenv("JOB_APPLY_HOME")
    assert refused(str(there / "resume.pdf"), top / ".job-apply")


def test_the_first_folder_is_as_it_was(top, sam, monkeypatch):
    monkeypatch.delenv("JOB_APPLY_HOME")
    first = top / ".job-apply"
    assert config.Profile.load().document_files("resume") == [first / "resume.pdf"]
    assert config.expand("~/Documents/a.pdf") == top / "Documents" / "a.pdf"
    notes = top / ".job-apply-notes"  # (no desk's folder: no profile in it)
    notes.mkdir()
    assert config.expand(str(notes / "a.pdf")) == notes / "a.pdf"
    (first / "profile.yaml").unlink()
    config.ensure_home()
    assert (first / "profile.yaml").read_bytes() == config.TEMPLATE_PROFILE.read_bytes()


def test_the_first_never_uses_the_seconds_either(top, sam, monkeypatch):
    monkeypatch.delenv("JOB_APPLY_HOME")
    (sam / "only.pdf").write_bytes(b"%PDF-1.4 sam's")
    assert refused("~/.job-apply-sam/only.pdf", top / ".job-apply")


ELSEWHERE = ["job-apply-sam", ".jobapply-sam", "Sam/.job-apply", ".job-apply/sam", "../outside home"]


@pytest.mark.parametrize("name", ELSEWHERE)
def test_a_folder_kept_anywhere_never_reads_the_firsts_resume(top, monkeypatch, name):
    folder = made(top / name, resume=TEMPLATES)
    monkeypatch.setenv("JOB_APPLY_HOME", str(folder))
    assert config.Profile.load().document_files("resume") == []
    assert refused(str(top / ".job-apply" / "resume.pdf"), folder)
    (folder / "resume.pdf").write_bytes(b"%PDF-1.4 sam's")
    [found] = config.Profile.load().document_files("resume")
    assert found.resolve() == (folder / "resume.pdf").resolve()


@pytest.mark.parametrize("name", [".job-apply-sam", ".job-apply-sam b #2", *ELSEWHERE])
def test_a_new_folders_template_names_its_own(top, monkeypatch, name):
    folder = top / name
    monkeypatch.setenv("JOB_APPLY_HOME", str(folder))
    config.ensure_home()
    said = config.Profile.load().get("documents.resume")
    assert Path(said).expanduser().resolve() == (folder / "resume.pdf").resolve()
    assert said.startswith("~/") != (name == "../outside home")
    text = (folder / "profile.yaml").read_text(encoding="utf-8")
    assert "~/.job-apply/r" not in text and "# default resume (PDF or DOCX)" in text
    assert "sam/sam" not in text


def test_moved_to_another_folder_alone_the_old_ones_files_are_still_found(top, monkeypatch):
    old = top / ".job-apply"
    (old / "profile.yaml").unlink()
    (old / "cv.pdf").write_bytes(b"%PDF-1.4 mine")
    folder = made(top / ".job-apply-2", resume="~/.job-apply/cv.pdf")
    monkeypatch.setenv("JOB_APPLY_HOME", str(folder))
    assert config.Profile.load().document_files("resume") == [old / "cv.pdf"]
    made(folder, resume=TEMPLATES)
    assert config.Profile.load().document_files("resume") == [old / "resume.pdf"]
    assert config.own_file((old / "secrets.yaml").as_uri())


def test_where_names_are_read_in_any_case_the_folders_are_too(top, sam, monkeypatch):
    monkeypatch.setattr(config, "NAMES_ANY_CASE", True, raising=False)
    assert refused("~/.Job-Apply/documents/x.pdf", sam)
    assert config.own_file((top / ".JOB-APPLY" / "secrets.yaml").as_uri())
    monkeypatch.setenv("JOB_APPLY_HOME", str(top / ".JOB-APPLY"))
    assert config.expand(str(top / ".job-apply" / "resume.pdf")) == top / ".job-apply" / "resume.pdf"


@pytest.mark.parametrize("line", ["old", "new"])
def test_the_templates_line_is_no_resume_given_in_the_second_folder(sam, line):
    from job_apply.desk import Desk

    if line == "new":
        (sam / "profile.yaml").unlink()
        config.ensure_home()
    assert Desk._no_resume(config.Profile.load())
    made(sam, resume="~/Documents/sam.pdf")
    assert not Desk._no_resume(config.Profile.load())


def test_no_file_of_either_folder_is_opened_as_a_page(top, sam, tmp_path, monkeypatch):
    for desk in ("~/.job-apply-sam", "~/.job-apply", str(tmp_path / "elsewhere")):
        monkeypatch.setenv("JOB_APPLY_HOME", desk)
        for folder in (sam, top / ".job-apply"):
            assert config.own_file((folder / "profile.yaml").as_uri()), desk
        assert not config.own_file((top / "posting.html").as_uri())


def test_the_firsts_file_is_never_uploaded(srv, top, sam):
    page = top / "apply.html"
    page.write_text("<!doctype html><form><label for=r>Resume</label><input type=file id=r></form>", encoding="utf-8")
    run(srv.browser.goto(page.as_uri()))
    [field] = [f for f in run(srv.browser.inspect())["fields"] if f["kind"] == "file"]
    sent = "async () => { const f = document.querySelector('input').files[0]; return f ? await f.text() : null; }"
    first = str(top / ".job-apply" / "resume.pdf")
    [done] = run(srv.browser.fill([{"id": field["id"], "value": first}]))
    assert run(run(srv.browser.page()).evaluate(sent)) is None and not done["ok"]
    (sam / "resume.pdf").write_bytes(b"%PDF-1.4 sam's")
    [done] = run(srv.browser.fill([{"id": field["id"], "value": first}]))
    assert not done["ok"]  # (still the first's, though sam has one by that name)
    [done] = run(srv.browser.fill([{"id": field["id"], "value": TEMPLATES}]))
    assert done["ok"] and run(run(srv.browser.page()).evaluate(sent)) == "%PDF-1.4 sam's"


def test_another_desks_file_is_said_in_words_never_as_a_path(srv, top, sam):
    made(sam, resume=str(top / ".job-apply" / "resume.pdf"),
         transcripts=str(top / ".job-apply" / "t.pdf"), cover_letter="~/gone.pdf")
    prof = config.Profile.load()
    said = [m for m in prof.missing_required() + prof.profile_gaps() if m.startswith("documents.")]
    words = "that file is in another desk's folder: pick it again"
    assert f"documents.resume ({words})" in said and f"documents.transcripts ({words})" in said
    assert "not in this folder" not in "".join(said)
    assert [m for m in said if m.startswith("documents.cover_letter (file not found: ")]  # (an ordinary gone file)
    assert words in pipeline._slots_said([{"label": "Unofficial Transcript", "kind": "file"}], last=True)
    assert words in doctor.check_resume(prof).fix.lower()
    run(srv.browser.goto((config.PLUGIN_ROOT / "server/src/job_apply/static/desk.html").as_uri()))
    page = run(srv.browser.page())
    for slot, mine in (("resume", "your resume file"), ("transcripts", "your transcripts file")):
        assert run(page.evaluate("k => profileField(k)", f"documents.{slot} ({words})")) == f"{mine} ({words})"

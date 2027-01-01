"""Who uses the desk on this computer (people.py): each person a folder found by looking, and nothing of one person's in
another's."""

import json
import os
import sys
from pathlib import Path

import pytest
import yaml

from job_apply import config, desk_open, people


def made(home, folder, first_name=None, **more):
    """A person's folder by hand, as JOB_APPLY_HOME and a first start leave one."""
    there = home / folder
    there.mkdir(parents=True)
    (there / "profile.yaml").write_text(yaml.safe_dump({"personal": {"first_name": first_name}, **more}),
                                        encoding="utf-8")
    return there


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder with one person's desk in it, Alex's, and no folder named in the environment."""
    top = tmp_path / "home"
    made(top, ".job-apply", "Alex")
    monkeypatch.setenv("HOME", str(top))
    monkeypatch.setenv("USERPROFILE", str(top))
    monkeypatch.delenv("JOB_APPLY_HOME")
    return top


def shown(everyone):
    return [(p.slug, p.name) for p in everyone]


def test_people_are_found_by_looking_for_their_folders(home):
    assert shown(people.found()) == [("", "Alex")]
    made(home, ".job-apply-sam", "Sam")
    made(home, ".job-apply-kim")  # (set up by hand, half done: the template's empty name)
    (home / ".job-apply-empty").mkdir()
    made(home, ".job-apply-", "Nobody")
    made(home, "job-apply-other", "Nobody")
    assert shown(people.found()) == [("", "Alex"), ("kim", "Kim"), ("sam", "Sam")]
    assert people.here().name == "Alex"


def test_the_first_person_is_there_before_they_have_set_anything_up(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("JOB_APPLY_HOME")
    assert shown(people.found()) == [("", "You")]
    assert not (tmp_path / ".job-apply").exists()  # (looking makes nothing)


def test_two_of_one_name_are_told_apart_by_their_folders(home):
    made(home, ".job-apply-junior", "Alex")
    assert [p.name for p in people.found()] == ["Alex (job-apply)", "Alex (job-apply-junior)"]
    assert len(people.matching("alex", people.found())) == 2  # (never a guess between them)
    assert [p.slug for p in people.matching("Junior", people.found())] == ["junior"]
    assert [p.slug for p in people.matching("alex (job-apply)", people.found())] == [""]


@pytest.mark.skipif(sys.platform == "win32", reason="a link needs rights there")
def test_a_link_out_of_the_home_folder_is_nobody(home, tmp_path):
    made(tmp_path / "elsewhere", "kept", "Sam")
    (home / ".job-apply-sam").symlink_to(tmp_path / "elsewhere" / "kept")
    (home / ".job-apply-too").symlink_to(home / ".job-apply")
    assert shown(people.found()) == [("", "Alex")]


def test_a_folder_named_in_the_environment_wins(home, tmp_path, monkeypatch):
    sam = made(home, ".job-apply-sam", "Sam")
    people.choose(people.found()[0])
    monkeypatch.setenv("JOB_APPLY_HOME", str(sam))
    assert people.here().name == "Sam" and people.set_outside()
    monkeypatch.setenv("JOB_APPLY_HOME", str(made(tmp_path, "anywhere", "Test")))
    assert people.found() == [] and people.here() is None and people.chosen() == (None, "")
    with pytest.raises(ValueError, match="nobody can be added"):
        people.add("Kim")


def test_the_live_check_sees_nobody(home, monkeypatch):
    made(home, ".job-apply-sam", "Sam")
    monkeypatch.setenv(config.LIVE_TEST_IDENTITY_ENV, "1")
    assert people.found() == []


def test_who_was_chosen_last_is_kept(home):
    made(home, ".job-apply-sam", "Sam")
    assert people.chosen()[0].name == "Alex"
    people.choose(people.found()[1])
    assert json.loads((home / ".job-apply" / "person.json").read_text(encoding="utf-8")) == {"person": "sam"}
    assert people.chosen() == (people.found()[1], "")


@pytest.mark.parametrize("kept", ["", "{", "[]", '{"person": 3}', '{"who": "sam"}', "\udcff"])
def test_a_choice_that_cannot_be_read_is_the_first_person_and_said(home, kept):
    made(home, ".job-apply-sam", "Sam")
    (home / ".job-apply" / "person.json").write_bytes(kept.encode("utf-8", "surrogateescape"))
    person, said = people.chosen()
    assert person.slug == "" and "couldn't be read" in said and "Alex's" in said


@pytest.mark.parametrize("gone", ["kim", "../elsewhere", "..", "/etc"])
def test_a_choice_whose_folder_is_gone_is_the_first_person_and_said(home, gone):
    made(home, ".job-apply-sam", "Sam")
    (home / ".job-apply" / "person.json").write_text(json.dumps({"person": gone}), encoding="utf-8")
    person, said = people.chosen()
    assert person.slug == "" and "folder is gone" in said


@pytest.mark.parametrize("typed, slug", [("Sam", "sam"), (" Mary  Ann ", "mary-ann"), ("José", "jose"),
                                         ("O'Brien", "obrien"), ("Sam_2", "sam-2")])
def test_a_folder_is_named_after_what_was_typed(typed, slug):
    assert people.slug_of(typed) == slug


@pytest.mark.parametrize("typed", ["", "  ", "..", "../sam", "sam/kim", "C:\\sam", "sam\\kim", "~sam", ".sam", "nul",
                                   "CON", "com1", "Lpt9", "李", "---", "x" * 41, "a\x00b"])
def test_what_is_no_name_makes_no_folder(home, typed):
    before = sorted(home.iterdir())
    with pytest.raises(ValueError):
        people.add(typed)
    assert sorted(home.iterdir()) == before


def test_somebody_added_starts_with_nothing_of_anybodys(home):
    (home / ".job-apply" / "resume.pdf").write_bytes(b"%PDF Alex's")
    (home / ".job-apply" / "companies.yaml").write_text("lists: [phoenix-metro]\n", encoding="utf-8")
    added = people.add("Sam")
    assert added == people.Person("sam", home / ".job-apply-sam", "Sam")
    assert sorted(f.name for f in added.folder.iterdir()) == ["applications", "profile.yaml"]
    words = (added.folder / "profile.yaml").read_text(encoding="utf-8")
    assert "~/.job-apply-sam/resume.pdf" in words and "~/.job-apply/" not in words
    for again in ("sam", "SAM"):
        with pytest.raises(ValueError, match="here already"):
            people.add(again)
    (home / ".job-apply-kim").mkdir()
    with pytest.raises(ValueError, match="already something called"):
        people.add("Kim")


def test_one_persons_resume_is_never_anothers(home, monkeypatch):
    """A folder made by hand has the template's ~/.job-apply/resume.pdf, which is the first person's."""
    (home / ".job-apply" / "resume.pdf").write_bytes(b"%PDF Alex's")
    sam = made(home, ".job-apply-sam", "Sam", documents={
        "resume": "~/.job-apply/resume.pdf", "references": str(home / ".job-apply-sam" / ".." / ".job-apply" / "r.pdf"),
        "transcripts": str(home / "Documents" / "t.pdf")})
    (home / ".job-apply" / "r.pdf").write_bytes(b"%PDF Alex's")
    monkeypatch.setenv("JOB_APPLY_HOME", str(sam))
    prof = config.Profile.load()
    assert prof.document_files("resume") == [] and prof.document_files("references") == []
    assert any("documents.resume" in m for m in prof.missing_required())
    assert prof.document_paths("transcripts") == [home / "Documents" / "t.pdf"]
    (sam / "resume.pdf").write_bytes(b"%PDF Sam's")
    assert prof.document_files("resume") == [sam / "resume.pdf"]
    monkeypatch.setenv("JOB_APPLY_HOME", str(home / ".job-apply"))  # (and the other way round)
    assert config.expand("~/.job-apply-sam/resume.pdf") == home / ".job-apply" / "resume.pdf"


def test_no_page_of_anybodys_folder_is_opened_as_a_posting(home, tmp_path, monkeypatch):
    sam = made(home, ".job-apply-sam", "Sam")
    for folder in (sam, home / ".job-apply"):
        assert config.own_file((folder / "profile.yaml").as_uri())
    assert not config.own_file((home / "posting.html").as_uri())
    monkeypatch.setenv("JOB_APPLY_HOME", str(made(tmp_path, "anywhere", "Test")))
    assert config.own_file((sam / "profile.yaml").as_uri())


def test_a_second_persons_first_run_is_told_from_their_own_template(srv, home, monkeypatch):
    """The template's own resume line, with nothing at it, is no file the person named."""
    from job_apply.desk import Desk

    monkeypatch.setenv("JOB_APPLY_HOME", str(people.add("Sam").folder))
    desk = Desk(srv)
    said = desk.state()["profile"]
    assert said["first_run"] and desk._no_resume(config.Profile.load())


def test_a_password_set_for_one_person_does_not_go_along_to_another(home, monkeypatch):
    sam = people.Person("sam", made(home, ".job-apply-sam", "Sam"), "Sam")
    monkeypatch.setenv("JOB_APPLY_SECRET_WORKDAY_PASSWORD", "alex-only")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "alex-only")
    monkeypatch.setenv("JOB_APPLY_NEVER_SUBMIT", "1")
    monkeypatch.setenv(people.SECOND, "1")
    env = people.environment(sam)
    assert env["JOB_APPLY_HOME"] == str(sam.folder) and "alex-only" not in env.values()
    assert env["JOB_APPLY_NEVER_SUBMIT"] == "1" and people.SECOND not in env
    monkeypatch.setenv("JOB_APPLY_HOME", str(sam.folder))  # (set for Sam's own process: theirs)
    assert people.environment(sam)["ANTHROPIC_API_KEY"] == "alex-only"


class _Run(Exception):
    pass


def test_the_shortcut_runs_again_over_the_folder_of_who_was_chosen(home, monkeypatch):
    sam = made(home, ".job-apply-sam", "Sam")
    ran = []

    def execve(program, command, env):
        ran.append((program, command, env["JOB_APPLY_HOME"]))
        raise _Run

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "execve", execve)
    monkeypatch.setattr(desk_open, "running_desk", lambda port: pytest.fail("looked for a desk of the first person's"))
    people.choose(people.found()[1])
    with pytest.raises(_Run):
        desk_open.main(["--no-browser"])
    assert ran == [(sys.executable, [sys.executable, "-m", "job_apply.desk_open", "--no-browser"], str(sam))]

    class Process:
        waits = 0

        def __init__(self, command, env):
            ran.append((command, env["JOB_APPLY_HOME"]))

        def wait(self):
            Process.waits += 1
            if Process.waits == 1:
                raise KeyboardInterrupt  # (Ctrl+C goes to both: the other one stops its desk, and is waited for)
            return 3

    monkeypatch.setattr(sys, "platform", "win32")  # (no exec there that the shortcut would wait for)
    monkeypatch.setattr(people.subprocess, "Popen", Process)
    assert desk_open.main(["--no-browser"]) == 3
    assert ran[1:] == [([sys.executable, "-m", "job_apply.desk_open", "--no-browser"], str(sam))]
    monkeypatch.setenv("JOB_APPLY_HOME", str(sam))  # (the one run again: no further)
    assert people.over_the_chosen("job_apply.desk_open", []) is None


def test_the_shortcut_says_when_the_choice_cannot_be_read(home, monkeypatch, capsys):
    made(home, ".job-apply-sam", "Sam")
    Path(home / ".job-apply" / "person.json").write_text("{", encoding="utf-8")
    assert people.over_the_chosen("job_apply.desk_open", []) is None
    assert "this is Alex's" in capsys.readouterr().err


def test_starting_at_sign_in_is_the_first_persons_alone(home, monkeypatch):
    from job_apply import startup, updates

    sam = made(home, ".job-apply-sam", "Sam")
    monkeypatch.setattr(startup, "_windows", lambda: True)
    monkeypatch.setattr(updates, "installed_copy", lambda: True)
    monkeypatch.setattr(startup, "_winreg", lambda: pytest.fail("the registry was touched"))
    assert startup.can() and not startup.anothers()
    people.choose(people.found()[1])
    opened = []
    monkeypatch.setattr(desk_open, "running_desk", lambda port: port)
    monkeypatch.setattr(desk_open, "open_running", lambda link, browser: opened.append(config.home()))
    assert desk_open.main(startup.command().split("job-apply-desk ", 1)[1].split()) == 0
    assert opened == [home / ".job-apply"]  # (whoever was chosen last)
    monkeypatch.setenv("JOB_APPLY_HOME", str(sam))
    assert not startup.can() and startup.anothers() and not startup.is_on()
    startup.mend()
    with pytest.raises(ValueError):
        startup.set_on(True)


def test_the_doctor_and_the_mail_watch_are_over_the_folder_of_who_was_chosen(home, monkeypatch, tmp_path):
    from job_apply import doctor, mailwatch

    made(home, ".job-apply-sam", "Sam")
    people.choose(people.found()[1])
    ran = []
    monkeypatch.setattr(people, "over_the_chosen", lambda module, argv: ran.append((module, argv)) or 7)
    assert doctor.main(["--json"]) == 7 and mailwatch.main(["--for", "1"]) == 7
    assert ran == [("job_apply.doctor", ["--json"]), ("job_apply.mailwatch", ["--for", "1"])]
    assert mailwatch.main(["--desk", str(tmp_path / "desk_watch_9.json")]) == 1  # (the desk named, whoever's it is)
    assert len(ran) == 2

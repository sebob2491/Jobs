"""Two people's desks at once (people.py, desk_link, desk_open): each holds only its own, and no link crosses over."""

import json
import os
import shutil
import signal
import sys
import time

import pytest
from two_people import RunningDesk, person, raw

from job_apply import config, desk_link, mailwatch


@pytest.fixture
def top(tmp_path, monkeypatch):
    """A home folder with Alex's desk in the usual place and Sam's beside it, and this process Alex's."""
    home = tmp_path / "home"
    person(home, ".job-apply", "Alex", "Avery")
    person(home, ".job-apply-sam", "Sam", "Stone")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("JOB_APPLY_HOME")
    return home


@pytest.fixture
def desks(top):
    """Both desks, running."""
    running = []
    try:
        for folder in (".job-apply", ".job-apply-sam"):
            running.append(RunningDesk(top, top / folder))
        yield running
    finally:
        for desk in running:
            desk.stop()


def test_each_desk_holds_only_its_own_persons(top, desks):
    alex, sam = desks
    for desk, own, other in ((alex, "Alex", "Sam"), (sam, "Sam", "Alex")):
        said = {path: json.dumps(desk.get(path)) for path in ("/api/profile/form", "/api/answers", "/api/safety")}
        state = desk.get("/api/state")
        state.pop("people", None)  # (who there are to choose between: their names alone)
        said["/api/state"] = json.dumps(state)
        for path, words in said.items():
            assert other not in words and other.lower() + "@" not in words, path
        assert f"{own}s-wrench" in said["/api/answers"] and f"{own.lower()}@example.com" in said["/api/profile/form"]
    # a job in one's tracker and queue is in nobody else's
    assert alex.post("/api/add", url="http://127.0.0.1:9/job/1")[0] in (200, 400)
    status, _ = raw(alex.port, "/api/state", sam.key)
    assert status == 403


def test_a_link_goes_to_its_own_folders_desk_alone(top, desks):
    alex, sam = desks
    assert desk_link.find().port == alex.port
    assert desk_link.find(sam.folder).port == sam.port
    assert desk_link.at(sam.port) is None and desk_link.at(alex.port, folder=sam.folder) is None


def test_a_folder_copied_with_a_running_desks_watch_file_is_not_linked_to_it(top, monkeypatch):
    """The key in it is good at that desk: one person's jobs went into the other's queue."""
    alex = RunningDesk(top, top / ".job-apply")
    try:
        shutil.copytree(alex.folder, top / ".job-apply-kim")
        kim = top / ".job-apply-kim"
        kept = kim / f"desk_watch_{alex.port}.json"
        assert desk_link.find(kim) is None
        older = json.loads(kept.read_text(encoding="utf-8"))
        older.pop("folder")  # (as an older version's desk wrote it)
        kept.write_text(json.dumps(older), encoding="utf-8")
        assert desk_link.find(kim) is None
        monkeypatch.setattr(desk_link, "_copied", lambda *a: False)  # (and were it taken for that folder's)
        assert desk_link.find(kim) is None
        link = desk_link.Link(alex.port, older["token"], folder=config.folder_mark(kim))
        for asked in (lambda: link.call("desk_jobs", {}), link.about):
            with pytest.raises(desk_link.DeskGone):
                asked()
        assert not link.open_window() and not alex.opened()
        assert "isn't the desk that wrote" in mailwatch.watch(kept, wait=1)[1]
        # the first person's own is still found by what it wrote, and by an older version's file
        assert desk_link.find().port == alex.port
        (alex.folder / kept.name).write_text(json.dumps(older), encoding="utf-8")
        assert desk_link.find().port == alex.port
        status, said = raw(alex.port, "/api/safety", older["token"])
        assert status == 200 and json.loads(said) == {"lines": [], "folder": config.folder_mark(alex.folder)}
    finally:
        alex.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="what the person's browser is can't be said there")
def test_another_persons_desk_really_opens_from_the_page(top, tmp_path, monkeypatch):
    """Started over their own folder, in a process of its own that outlives the one that started it, with nothing of the
    first person's in its environment; asked again, that one opens its window."""
    opened = tmp_path / "opened"
    browser = tmp_path / "browser"
    browser.write_text(f'#!/bin/sh\necho "$1 ${{JOB_APPLY_SECRET_WORKDAY_PASSWORD:-none}}" >> "{opened}"\n',
                       encoding="utf-8")
    browser.chmod(0o755)
    profile = top / ".job-apply-sam" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("browser_channel: chromium",
                                                                   "browser_channel: chromium\n  desk_window: tab"),
                       encoding="utf-8")
    monkeypatch.setenv("BROWSER", str(browser))
    monkeypatch.setenv("JOB_APPLY_SECRET_WORKDAY_PASSWORD", "alex-only")
    alex, sam = RunningDesk(top, top / ".job-apply"), None
    try:
        assert alex.post("/api/people/open", person="sam") == (200, {"opened": "Sam"})
        sam = desk_link.find(top / ".job-apply-sam")
        assert sam is not None and sam.port != alex.port
        for _ in range(100):  # (its window is opened a moment after it answers)
            if opened.exists():
                break
            time.sleep(0.1)
        address, secret = opened.read_text(encoding="utf-8").split()
        assert address.startswith(f"http://127.0.0.1:{sam.port}/?c=") and secret == "none"
        assert json.loads((top / ".job-apply" / "person.json").read_text(encoding="utf-8")) == {"person": "sam"}
        assert json.loads((top / ".job-apply-sam" / f"desk_watch_{sam.port}.json").read_text(encoding="utf-8"))["pid"] \
            != alex.process.pid
        alex.stop()
        assert desk_link.find(top / ".job-apply-sam") is not None
    finally:
        alex.stop()
        for file in (top / ".job-apply-sam").glob("desk_watch_*.json"):
            os.kill(json.loads(file.read_text(encoding="utf-8"))["pid"], signal.SIGTERM)

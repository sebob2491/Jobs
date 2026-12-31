"""scripts/ship.py: what it says of a pull request's checks, and what it won't merge. Nothing here reaches GitHub."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ship.py"
_spec = importlib.util.spec_from_file_location("ship", SCRIPT)
ship = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ship)


def _runs(n=20, **changed):
    runs = [{"id": i, "name": f"check {i}", "status": "completed", "conclusion": "success"} for i in range(n)]
    for i, conclusion in changed.items():
        runs[int(i[1:])].update(status="in_progress" if conclusion is None else "completed", conclusion=conclusion)
    return runs


PULL = {"state": "open", "mergeable": True, "title": "0.0.1: a change",
        "head": {"sha": "a" * 40, "ref": "claude/a-branch"}}
GOOD = {"pull": PULL, "runs": _runs(), "open_threads": 0, "here": "a" * 40, "dirty": False, "reviewed": True}


def test_a_failed_log_is_cut_to_its_failed_tests_and_errors():
    log = "\n".join(["2026-01-01T00:00:00.1Z " + line for line in (
        "collecting", "E       AssertionError: assert 1 == 2", "FAILED tests/test_a.py::test_b - AssertionError",
        "FAILED tests/test_a.py::test_b - AssertionError", "##[error]Process completed with exit code 1.", "1 failed")])
    assert ship.told(log) == ["E       AssertionError: assert 1 == 2",
                              "FAILED tests/test_a.py::test_b - AssertionError"]
    many = "\n".join(f"FAILED tests/test_a.py::test_{i}" for i in range(30))
    assert len(ship.told(many)) == 13 and ship.told(many)[-1] == "... and 18 more"


def test_a_ready_pull_request_is_held_by_nothing():
    assert ship.held(**GOOD) == []


@pytest.mark.parametrize("change, said", [
    ({"runs": _runs(c3="failure")}, "not passed: check 3"), ({"runs": _runs(c3="cancelled")}, "not passed: check 3"),
    ({"runs": _runs(c3=None)}, "aren't all done"), ({"runs": _runs(5)}, "aren't all done"), ({"runs": []}, "all done"),
    ({"reviewed": False}, "--reviewed"), ({"open_threads": 1}, "1 review thread"), ({"dirty": True}, "committed"),
    ({"here": "b" * 40}, "last one"), ({"pull": PULL | {"mergeable": None}}, "can't merge"),
    ({"pull": PULL | {"state": "closed"}}, "isn't open")])
def test_what_holds_a_merge(change, said):
    why = ship.held(**GOOD | change)
    assert len(why) == 1 and said in why[0], why


def _github(monkeypatch, runs, threads=()):
    asked = []

    def run(*args):
        asked.append(args)
        if args[0] == "git":
            return "a" * 40 if "rev-parse" in args else ""
        path = args[2].split("repos/sebob2491/Jobs/")[1]
        return json.dumps({"check_runs": runs} if "check-runs" in path else list(threads) if "threads" in path
                          else {"sha": "c" * 40} if path.endswith("/merge") else PULL)

    monkeypatch.setattr(ship, "_run", run)
    return asked


def test_a_release_merges_only_the_commit_looked_at(monkeypatch, capsys):
    asked = _github(monkeypatch, _runs())
    assert ship.main(["release", "7", "--reviewed", "--no-version"]) == 0
    merge = next(a for a in asked if any(str(x).endswith("/merge") for x in a))
    assert "sha=" + "a" * 40 in merge and "merge_method=squash" in merge
    assert ("git", "push", "-q", "--force-with-lease=claude/a-branch:" + "a" * 40, "origin", "claude/a-branch") in asked
    assert "merged as ccccccc" in capsys.readouterr().out


@pytest.mark.parametrize("args, runs, threads", [([], _runs(), []), (["--reviewed"], _runs(c1="failure"), []),
                                                 (["--reviewed"], _runs(), [{"id": 1}])])
def test_a_release_that_is_held_changes_nothing(monkeypatch, capsys, args, runs, threads):
    asked = _github(monkeypatch, runs, threads)
    assert ship.main(["release", "7", *args]) == 1
    assert not any("PUT" in a or "push" in a or "checkout" in a for a in asked)
    assert "not merged" in capsys.readouterr().out


def test_waiting_ends_only_once_every_check_is_done(monkeypatch, capsys):
    looks = [[], _runs(6), _runs(c2=None), _runs(c2="failure")]
    monkeypatch.setattr(ship, "_run", lambda *a: json.dumps(PULL))
    monkeypatch.setattr(ship, "_checks", lambda sha: looks.pop(0))
    monkeypatch.setattr(ship.time, "sleep", lambda s: None)
    failed = subprocess.CompletedProcess([], 0, "FAILED tests/x.py::y")
    monkeypatch.setattr(ship.subprocess, "run", lambda *a, **k: failed)
    assert ship.main(["wait", "7"]) == 1 and looks == []
    out = capsys.readouterr().out
    assert "1 not passed" in out and "- check 2: failure" in out and "FAILED tests/x.py::y" in out

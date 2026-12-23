"""The warm-up before a run's workers start (scripts/warm_tests.py): stand-in processes, no pytest run."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
WORKFLOWS = Path(__file__).resolve().parents[4] / ".github" / "workflows"
_spec = importlib.util.spec_from_file_location("warm_tests", SCRIPTS / "warm_tests.py")
wt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wt)


@pytest.mark.parametrize("sizes, groups, expected", [
    ({"a": 100, "b": 60, "c": 50, "d": 10}, 2, [["a", "d"], ["b", "c"]]),
    ({"a": 5, "b": 5}, 4, [["a"], ["b"]]),  # (fewer files than groups: no empty one, which would collect everything)
    ({}, 4, []),
])
def test_the_files_are_shared_out_by_size(sizes, groups, expected):
    assert wt.shared_out(sizes, groups) == expected


class Stand:
    """A process that ends with `code`, or never does (None)."""

    started: list = []

    def __init__(self, command, code):
        self.command, self.code, self.killed = command, code, False
        Stand.started.append(self)

    def wait(self, timeout=None):
        if self.code is None and not self.killed:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.code or 0

    def kill(self):
        self.killed = True


@pytest.mark.parametrize("codes", [[0, 0, 0, 0], [2, 0, 0, 0], [0, None, 0, 0]])
def test_a_warm_up_that_fails_or_hangs_never_stops_the_run(codes, monkeypatch, capsys):
    Stand.started = []
    left = list(codes)
    monkeypatch.setattr(wt.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(wt.subprocess, "Popen", lambda command, **_: Stand(command, left.pop(0)))
    assert wt.main([]) == 0
    every = [name for p in Stand.started for name in p.command if name.endswith(".py")]
    assert sorted(every) == sorted(str(p) for p in wt.TESTS.glob("test_*.py"))
    assert all("--collect-only" in p.command for p in Stand.started)
    assert [p.killed for p in Stand.started] == [code is None for code in codes]
    assert ("didn't finish" in capsys.readouterr().out) is (codes != [0, 0, 0, 0])


def test_the_browser_check_answers_by_its_exit_code(monkeypatch):
    for starts, code in ((True, 0), (False, 1)):
        monkeypatch.setattr(wt, "browser_starts", lambda starts=starts: starts)
        assert wt.main(["--browser"]) == code


def test_every_part_of_the_suite_is_run_once():
    """The matrix's parts (tests.yml) are 1 to N of N for each Python: a part left out would leave its tests unrun, with
    every check green."""
    import yaml
    jobs = yaml.safe_load((WORKFLOWS / "tests.yml").read_text(encoding="utf-8"))["jobs"]
    include = jobs["tests"]["strategy"]["matrix"]["include"]
    for python in ("3.10", "3.13"):
        rows = [row for row in include if row["python"] == python]
        assert sorted(row["part"] for row in rows) == list(range(1, rows[0]["parts"] + 1)), python
        assert len({row["parts"] for row in rows}) == 1, python
    windows = jobs["windows"]["strategy"]["matrix"]["part"]
    shards = [step["env"]["JOB_APPLY_TEST_SHARD"] for step in jobs["windows"]["steps"] if "env" in step]
    assert windows == list(range(1, len(windows) + 1)) and shards == ["${{ matrix.part }}/%d" % len(windows)]

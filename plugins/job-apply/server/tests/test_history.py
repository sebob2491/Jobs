"""The desk's history baseline (package 0): the summary's counts of the person's touches, their time and the bot checks,
from made-up lines, and that lines from an older version or changed by hand never break it."""

from __future__ import annotations

import json
import time

from job_apply import history


def _line(now: float, job_id: int, outcome: str, company: str = "Acme Fab", hours_ago: float = 1.0, **more) -> dict:
    return {"job_id": job_id, "company": company, "title": "Technician", "outcome": outcome,
            "ended": history.stamp(now - hours_ago * 3600), **more}


def _write(home, lines) -> None:
    (home / history.HISTORY_FILE).write_text("".join(json.dumps(e) + "\n" for e in lines), encoding="utf-8")


def test_the_summary_counts_untouched_sent_touches_time_and_bot_checks(job_apply_home):
    now = time.time()
    _write(job_apply_home, [
        # job 1: sent with no touch at all (two lines, both say so)
        _line(now, 1, "ready", hours_ago=3, touches=0, active_seconds=0),
        _line(now, 1, "submitted", hours_ago=2, touches=0, active_seconds=0),
        # job 2: stopped at a bot check, the person pressed twice, then sent
        _line(now, 2, "needs_you", "Example Stores", hours_ago=5, need="bot_check", touches=0, active_seconds=0,
              system="workday"),
        _line(now, 2, "submitted", "Example Stores", hours_ago=4, touches=2, active_seconds=75),
        # job 3: a CAPTCHA, and failed
        _line(now, 3, "needs_you", hours_ago=6, need="captcha", touches=1, active_seconds=30),
        _line(now, 3, "failed", hours_ago=5.5, touches=0, active_seconds=0),
        # job 4: an account's CAPTCHA, by its code
        _line(now, 4, "needs_you", hours_ago=7, need="sign_in", code="account_captcha", touches=0, active_seconds=0),
        # job 5: a sign-in stop is no bot check
        _line(now, 5, "needs_you", "Other Litho", hours_ago=8, need="sign_in", touches=0, active_seconds=0),
    ])
    s = history.summary(now=now)
    assert (s["untouched_sent"], s["sent_counted"]) == (1, 2), s
    assert s["touches"] == 3 and s["active_minutes"] == 1.8, s  # (105 seconds)
    assert s["bot_checks"]["jobs"] == 3 and s["bot_checks"]["of"] == 5, s["bot_checks"]
    assert s["bot_checks"]["employers"] == [
        {"company": "Acme Fab", "times": 2, "system": ""},
        {"company": "Example Stores", "times": 1, "system": "workday"}], s["bot_checks"]


def test_a_line_from_an_older_version_reads_and_is_not_counted_as_untouched(job_apply_home):
    now = time.time()
    _write(job_apply_home, [
        _line(now, 1, "submitted", hours_ago=2),  # (no touches field: unknown is not zero)
        _line(now, 2, "needs_you", "Example Stores", hours_ago=3, need="bot_check"),
        # (a line of job 2 lacks it, so it isn't counted untouched even though this one says 0)
        _line(now, 2, "submitted", "Example Stores", hours_ago=2, touches=0, active_seconds=0),
        _line(now, 3, "submitted", "Third Tool", hours_ago=1, touches=0, active_seconds=0),
    ])
    s = history.summary(now=now)
    assert (s["untouched_sent"], s["sent_counted"]) == (1, 1), s
    assert s["touches"] == 0 and s["active_minutes"] == 0.0, s
    assert (s["bot_checks"]["jobs"], s["bot_checks"]["of"]) == (1, 3), s["bot_checks"]
    assert [e["system"] for e in s["recent"] if "system" in e] == []


def test_a_touches_value_changed_by_hand_breaks_nothing(job_apply_home):
    now = time.time()
    _write(job_apply_home, [
        _line(now, 1, "submitted", touches="three", active_seconds="a lot"),
        _line(now, 2, "submitted", "Example Stores", touches=float("inf"), active_seconds=float("nan")),
        _line(now, 3, "submitted", "Third Tool", touches=True, active_seconds=-5),
        _line(now, 4, "submitted", "Fourth Fab", touches=1, active_seconds=30),
    ])
    s = history.summary(now=now)
    json.dumps(s, allow_nan=False)
    assert (s["untouched_sent"], s["sent_counted"]) == (0, 1), s
    assert s["touches"] == 1 and s["active_minutes"] == 0.5, s


def test_bot_check_employers_come_most_first_and_at_most_ten(job_apply_home):
    now = time.time()
    lines = [_line(now, 100 + i, "needs_you", f"Fab {i:02d}", need="bot_check", hours_ago=2 + i / 100)
             for i in range(12)]
    lines += [_line(now, 200 + n, "needs_you", "Busy Fab", need="captcha", hours_ago=1) for n in range(3)]
    _write(job_apply_home, lines)
    employers = history.summary(now=now)["bot_checks"]["employers"]
    assert len(employers) == 10 and employers[0] == {"company": "Busy Fab", "times": 3, "system": ""}, employers
    assert all(e["times"] == 1 for e in employers[1:]), employers


def _stop(now: float, job: int, hours_ago: float, need: str, after: int, **more) -> list[dict]:
    """A job's stop and the line that follows it, `after` seconds of the person's presses later."""
    return [_line(now, job, "needs_you", hours_ago=hours_ago, need=need, **more),
            _line(now, job, "submitted", hours_ago=hours_ago - 0.1, active_seconds=after)]


def test_attention_is_the_middle_of_the_presses_after_each_kind_of_stop(job_apply_home):
    """The person's seconds on a line were spent on the stop the job's line before it ended with: the middle of them
    for each group, only where there are 5 or more, from the last 60 days. A stop the person did nothing about on the
    page (0 seconds), an assessment and a tax credit questionnaire give no time."""
    now = time.time()
    lines: list[dict] = []
    for i, seconds in enumerate((10, 20, 30, 40, 1000)):
        lines += _stop(now, i, 20, "bot_check", seconds)
        lines += _stop(now, 100 + i, 19, "sign_in" if i % 2 else "email_code", seconds * 2)
        lines += _stop(now, 200 + i, 18, "questions", seconds * 3)
        lines += _stop(now, 300 + i, 17, "stuck", seconds * 4)
        lines += _stop(now, 400 + i, 16, "stuck", 500, code="assessment" if i % 2 else "screening")
        lines += [_line(now, 500 + i, "ready", hours_ago=15),
                  _line(now, 500 + i, "submitted", hours_ago=14.9, active_seconds=seconds * 5)]
    for i in range(4):  # (the fifth review stop by its need, and two that say nothing)
        lines += _stop(now, 600 + i, 13, "captcha", 0)
    lines += _stop(now, 700, 24 * 70, "bot_check", 900)  # (older than 60 days)
    _write(job_apply_home, lines)
    assert history.attention(history.read(), now) == {"bot_check": 30, "sign_in": 60, "questions": 90, "look": 120,
                                                      "review": 150}


def test_attention_says_nothing_of_a_group_with_fewer_than_five(job_apply_home):
    now = time.time()
    lines: list[dict] = []
    for i in range(4):
        lines += _stop(now, i, 5, "bot_check", 100)
    lines += [_line(now, 9, "submitted", hours_ago=1, active_seconds=100),  # (no stop of this job's before it)
              {"job_id": "x", "outcome": "needs_you", "need": "bot_check"}]
    assert history.attention(lines, now) == {}

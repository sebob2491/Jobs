"""B1: a job waiting on an emailed code the desk reads itself is Working on for its first minutes, then the person's
(Applier.mail_wait). No browser; made-up names only."""

import io
import json
import time
from types import SimpleNamespace

import pytest

from job_apply import config, desk_link, mailbox, mailwatch, pipeline
from job_apply.pipeline import MAIL_READ_QUIET, Applier, Run
from job_apply.pipeline_mail import MailAsk

CODE_LATE = ("The code hasn't come in 3 minutes. Look for it in your email (its spam folder too) and enter it in the "
             "desk's browser window.")
KEEPS = " The desk keeps looking meanwhile."
PROBLEM = ("The desk couldn't read your email: refused. Save a new email app password in Settings, under Email "
           "codes, to try again.")


def _waiting(srv, monkeypatch, login=True, code="email_code", resetting=False):
    a = Applier(srv)
    monkeypatch.setattr(Applier, "mail_login",
                        lambda self: ("someone@example.com", "an-app-password") if login else None)
    r = Run(1, "Field Service Engineer", "Example Fab")
    r.resetting = resetting
    a.runs[1] = r
    a._pause(r, "email_code", "The site emailed you a code.", code=code)
    return a, r


def test_a_code_the_desk_reads_is_working_for_three_minutes_then_the_persons(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch)
    assert a.mail_wait(r) == ("reading", "Reading the emailed code from your inbox")
    r.paused_at -= MAIL_READ_QUIET + 1
    assert a.mail_wait(r) == ("late", CODE_LATE + KEEPS)
    r.paused_at = time.time()
    assert a.mail_wait(r)[0] == "late"  # (told once, it stays)
    a._pause(r, "email_code", "The site emailed you a code.", code="email_code")
    assert a.mail_wait(r)[0] == "reading"


def test_a_link_and_a_reset_say_what_the_desk_reads(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch, code="verify_pending")
    assert a.mail_wait(r) == ("reading", "Reading the emailed link from your inbox")
    r.paused_at -= MAIL_READ_QUIET + 1
    assert a.mail_wait(r)[1].startswith("The link hasn't come in 3 minutes. Look for it in your email")
    a, r = _waiting(srv, monkeypatch, code="reset_pending", resetting=True)
    assert a.mail_wait(r) == ("reading", "Reading the password reset email from your inbox")
    r.paused_at -= MAIL_READ_QUIET + 1
    assert a.mail_wait(r)[1].startswith("The password reset email hasn't come in 3 minutes.")


def test_claudes_gmail_counts_as_reading_until_its_looks_are_spent(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch, login=False)
    monkeypatch.setattr(Applier, "_email_codes_on", staticmethod(lambda: True))
    a.mail_watched_at = time.time()
    a._pause(r, "email_code", "The site emailed you a code.", code="email_code")
    assert a.mail_wait(r) == ("reading", "Reading the emailed code from your inbox")
    a.mail_asks[1] = MailAsk(1, paused_at=r.paused_at, looks=pipeline.GMAIL_LOOKS_MOST)
    assert a.mail_wait(r) == ("late", a.gmail_note(1))
    b, rr = _waiting(srv, monkeypatch, login=False, code="reset_pending", resetting=True)
    b.mail_watched_at = time.time()
    assert b.mail_wait(rr) == ("", "")  # (a reset's email is never read through Claude)


def test_an_inbox_the_desk_cant_read_is_the_persons_at_once(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch)
    a.mail_problem = PROBLEM
    r.mail_looked, r.mail_looks = time.time(), 0
    assert a.mail_wait(r) == ("unread", PROBLEM)
    a, r = _waiting(srv, monkeypatch)
    a.mail_problem = PROBLEM
    r.mail_looked = 0.0  # (a problem from before this wait: no look of this job's failed yet)
    assert a.mail_wait(r)[0] == "reading"


def test_no_inbox_set_up_is_the_persons_as_before(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch, login=False)
    monkeypatch.setattr(Applier, "_email_codes_on", staticmethod(lambda: False))
    assert a.mail_wait(r) == ("", "")
    a2, r2 = _waiting(srv, monkeypatch)
    for need in ("sign_in", "questions"):
        r2.need = need
        assert a2.mail_wait(r2) == ("", "")


def test_mail_wait_never_reads_mail_nor_changes_the_problem(srv, job_apply_home, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("mail_wait read the inbox")

    monkeypatch.setattr(mailbox, "search", refuse)
    monkeypatch.setattr(mailbox, "pick", refuse)
    for login, problem, looked in ((True, None, 0.0), (True, PROBLEM, time.time()), (True, PROBLEM, 0.0),
                                   (False, PROBLEM, 0.0)):
        a, r = _waiting(srv, monkeypatch, login=login)
        a.mail_problem, r.mail_looked = problem, looked
        a.mail_wait(r)
        assert a.mail_problem == problem
        r.paused_at -= MAIL_READ_QUIET + 1
        a.mail_wait(r)
        assert a.mail_problem == problem


def test_the_quiet_time_runs_by_the_clock_whatever_the_inbox_held(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch, code="reset_pending", resetting=True)
    r.paused_at -= 4 * 60
    r.mail_held_at = r.paused_at + 30  # (looks held off for another job: _mail_waited stands still at 30 s)
    assert a.mail_wait(r)[0] == "late"


def test_a_wait_shown_as_the_persons_never_goes_back_to_reading(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch, login=False)
    monkeypatch.setattr(Applier, "_email_codes_on", staticmethod(lambda: True))
    assert a.mail_wait(r) == ("", "")  # (Claude not watching)
    a.mail_watched_at = time.time()  # (its watch starts)
    assert a.mail_wait(r) == ("", "")
    a._pause(r, "email_code", "The site emailed you a code.", code="email_code")
    assert a.mail_wait(r)[0] == "reading"  # (a new wait)


def test_a_second_wait_counts_its_own_looks(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch)
    r.mail_looks = 3
    a._pause(r, "email_code", "The site emailed you a code.", code="email_code")
    assert r.mail_looks == 0
    a.mail_problem, r.mail_looked = PROBLEM, time.time()
    assert a.mail_wait(r) == ("unread", PROBLEM)


def test_a_code_the_desk_typed_that_the_site_didnt_take_has_its_own_words(srv, job_apply_home, monkeypatch):
    a, r = _waiting(srv, monkeypatch)
    r.mail_done, r.desk_at = True, time.time() - pipeline.DESK_SETTLE - 10
    assert a.mail_wait(r) == ("late", "The desk entered the emailed code, but Example Fab's site hasn't moved on. "
        "Check it in "
                                      "the desk's browser window, then press Carry on.")


def test_a_texted_code_is_the_persons_at_once(srv, job_apply_home, monkeypatch):
    assert pipeline._texted({"fields": [{"label": "Enter the code we sent by text message", "kind": "text"}]})
    assert pipeline._texted({"fields": [{"label": "Code", "kind": "text"}],
                             "headings": ["We sent a code to your phone"]})
    assert not pipeline._texted({"fields": [{"label": "Verification code", "kind": "text"}],
                                 "headings": ["Check your email"]})
    a, r = _waiting(srv, monkeypatch)
    r.mail_texted = True
    assert a.mail_wait(r) == ("", "")


def test_a_refused_app_password_is_the_persons_at_once(srv, job_apply_home, monkeypatch):
    a = Applier(srv)
    monkeypatch.setattr(pipeline, "_secret", lambda name: "refused-password")
    monkeypatch.setattr(config.Profile, "load", classmethod(lambda cls: cls({"personal": {"email": "a@example.com"}})))
    a._mail_refused = "refused-password"  # (what a refusal leaves: mail_login gives None)
    assert a.mail_login() is None
    r = Run(1, "Field Service Engineer", "Example Fab")
    a.runs[1] = r
    a._pause(r, "email_code", "The site emailed you a code.", code="email_code")
    a.mail_problem = PROBLEM
    r.mail_looked = time.time()
    assert a.mail_wait(r) == ("unread", PROBLEM)


def _watched(monkeypatch, tmp_path, capsys, answer, held=True):
    """job-apply-wait-mail run on a faked clock against a desk that holds each request as long as it is asked to
    (`held` False: answers at once): the seconds each request asked for, its exit status and its line. `answer` is
    given the request's number."""
    clock = [0.0]
    asked: list[int] = []
    desk = tmp_path / "desk_watch_1.json"
    desk.write_text(json.dumps({"port": 1, "token": "a-desks-key"}), encoding="utf-8")

    def opened(request, timeout):
        wait = int(request.full_url.rsplit("wait=", 1)[1])
        asked.append(wait)
        clock[0] += wait if held else 0
        assert len(asked) < 50
        return io.BytesIO(json.dumps(answer(len(asked), desk)).encode("utf-8"))

    monkeypatch.setattr(desk_link, "straight_opener", lambda: SimpleNamespace(open=opened))

    def slept(seconds):
        clock[0] += seconds

    monkeypatch.setattr(mailwatch, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=slept), raising=False)
    status = mailwatch.main(["--desk", str(desk)])
    return asked, status, capsys.readouterr().out.strip()


NOTHING = {"due": False, "watch": True}


def test_the_watch_asks_the_desk_again_itself_for_110_minutes(monkeypatch, tmp_path, capsys):
    asked, status, line = _watched(monkeypatch, tmp_path, capsys, lambda n, desk: NOTHING)
    assert asked == [19 * 60] * 5 + [15 * 60] and sum(asked) == 110 * 60
    assert status == 0 and line.startswith("Nothing yet.") and "\n" not in line


@pytest.mark.parametrize("last, begins", [
    ({"due": True, "watch": True}, "A job on the Job Desk is waiting"),
    ({"due": False, "watch": False, "why": "no job is queued or waiting on the desk"}, "Nothing left to watch"),
])
def test_the_watch_ends_at_once_when_something_is_due_or_nothing_is_left(monkeypatch, tmp_path, capsys, last, begins):
    asked, status, line = _watched(monkeypatch, tmp_path, capsys, lambda n, desk: last if n == 3 else NOTHING)
    assert len(asked) == 3 and status == 0 and line.startswith(begins)


def test_the_watch_ends_when_the_desk_has_gone(monkeypatch, tmp_path, capsys):
    def answer(n, desk):
        if n == 2:
            desk.unlink()  # (a stopping desk takes its watch file away first)
        return NOTHING

    asked, status, line = _watched(monkeypatch, tmp_path, capsys, answer)
    assert len(asked) == 2 and status == 1 and "stop watching" in line


def test_a_desk_that_answers_at_once_isnt_asked_in_a_tight_loop(monkeypatch, tmp_path, capsys):
    """A desk that is closing answers every request at once, and was asked again at once: a pause stands between."""
    said = []

    def answer(n, desk):
        said.append(mailwatch.time.monotonic())
        if n == 4:
            desk.unlink()
        return NOTHING

    _watched(monkeypatch, tmp_path, capsys, answer, held=False)
    assert [b - a for a, b in zip(said, said[1:])] == [mailwatch.SOON] * 3

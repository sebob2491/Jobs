"""Autopilot: with the person's one switch on, the desk searches once a day, takes the openings that fit (picks.py)
and queues them, and Applier fills them and, where it may, sends them. This module says who begins a job, how many and
when; the check before a send is the desk's own (review_check.py, Applier._finish), and the limits are asked again at
the press itself (Tracker.may_press).

It slows and stops itself from what is already kept, the ledger and the desk's history, with no state of its own. What
a day's pass did is kept in autopilot.json, written whole, so a pass cut short goes on at the next start. The only
clock read here is the one it is given (`now`)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any

from . import autofill, config, history, picks
from .tracker import SEND_STATES, UNCONFIRMED_MOST, _listed_names, week_key

AT_DEFAULT = "09:00"
CAP_DEFAULT, CAP_MOST = 10, 25
WEEK_DEFAULT, WEEK_MOST = 2, 5
TICK = 60  # seconds between looks
START_DELAY = 2 * 60  # seconds after the desk starts before the first pass may begin
AT_BROWSER = 5 * 60  # a pass waits while the person was at the desk's browser this lately
FRESH = 6 * 60 * 60  # openings found this lately aren't searched for again
RESTING = 24 * 60 * 60  # how long an employer whose site turned the desk away is left alone
# the codes that say a site turned the desk away (pipeline.STOP_CODES)
REFUSED = frozenset({"site_blocks", "try_later"})
# when a day's bot checks make today's cap half: a day of this many jobs or more, within this long
MANY_JOBS, HALVE_WITHIN, CAP_LEAST = 4, 7, 3
SKIPPED_MOST = 200
# how long a pass lets the desk's loop go between its pieces: a sleep of none would let only what is already waiting
# take one turn, and a page's request takes several
BREATH = 0.01
CLOCK_AHEAD = 24 * 60 * 60  # a time kept further ahead than this was made by a clock that was wrong
# a search no employer's site answered (no network): tried again this often, this many times a day, before the pass
# picks from what was there
SEARCH_AGAIN, SEARCH_TRIES = 15 * 60, 4
# it takes nothing more while this many days' worth of what it took waits for the person: left alone for two weeks it
# would otherwise fill the desk's browser with tabs nobody looks at
PILE_DAYS = 2
SEARCHES_MOST = 3  # searches of one pass, when the titles or places change while it looks
_AT = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
RECORD_FILE = "autopilot.json"
_log = logging.getLogger(__name__)

# the profile's keys a pass can't go without, in the words the person knows them by
_MISSING = {
    "personal.first_name": "first name", "personal.last_name": "last name", "personal.email": "email",
    "personal.phone": "phone", "personal.address.city": "city", "personal.address.state": "state",
    "personal.address.country": "country", "documents.resume": "resume",
    "work_authorization.authorized_to_work": "whether you may work in the country",
    "work_authorization.requires_sponsorship": "whether you need a visa sponsored",
}


def setting_problem(name: str, value: Any) -> str | None:
    """Why the page's value for one of autopilot's settings isn't one, or None."""
    if name == "autopilot" and not isinstance(value, bool):
        return "autopilot should be true or false"
    if name == "autopilot_at" and not (isinstance(value, str) and _AT.fullmatch(value)):
        return "autopilot_at should be a time such as 09:00"
    if name == "daily_cap" and not (type(value) is int and 1 <= value <= CAP_MOST):
        return f"Type a number from 1 to {CAP_MOST}."
    if name == "per_employer_week" and not (type(value) is int and 1 <= value <= WEEK_MOST):
        return f"Type a number from 1 to {WEEK_MOST}."
    if name == "autopilot_checked" and value is not None:  # (set only by the person's press on a card)
        return "autopilot_checked can only be cleared (null)"
    return None


SETTINGS = ("autopilot", "autopilot_at", "daily_cap", "per_employer_week", "autopilot_checked")
_NO_LINES: list[dict[str, Any]] = []  # (a history that isn't there: the one list, so what is kept of it holds)


class Autopilot:
    def __init__(self, desk: Any, now: Callable[[], float]):
        self.desk, self.now = desk, now
        self.on = False
        self.at = AT_DEFAULT
        self.daily_cap, self.per_employer_week = CAP_DEFAULT, WEEK_DEFAULT
        self.checked: dict[str, Any] | None = None  # the first application the person checked: {"at", "job_id"}
        self.started: float | None = None
        self._due_at: float | None = None  # when the pass that is due was first said to be (next_at)
        self._pass: asyncio.Task | None = None
        self._history: tuple[tuple[int, int], list[dict[str, Any]]] | None = None
        # (each employer's last pass in the history, kept for the lines and the names it was worked out from)
        self._last: tuple[list, dict[str, str], dict[str, tuple[float, dict[str, Any]]]] | None = None

    # ------------------------------------------------------------- settings
    def load(self, saved: dict[str, Any]) -> None:
        """The settings as desk.json keeps them: anything that isn't one stays at its default."""
        self._set_on(saved.get("autopilot") is True)
        for name, attr in (("autopilot_at", "at"), ("daily_cap", "daily_cap"),
                           ("per_employer_week", "per_employer_week")):
            if name in saved and setting_problem(name, saved[name]) is None:
                setattr(self, attr, saved[name])
        checked = saved.get("autopilot_checked")
        self.checked = checked if (isinstance(checked, dict) and isinstance(checked.get("at"), str)
                                   and type(checked.get("job_id")) is int) else None
        self.sync()

    def saved(self) -> dict[str, Any]:
        return {"autopilot": self.on, "autopilot_at": self.at, "daily_cap": self.daily_cap,
                "per_employer_week": self.per_employer_week, "autopilot_checked": self.checked}

    def _set_on(self, on: bool) -> int:
        """Switch it; turned off, what it queued and hasn't begun leaves the queue (how many)."""
        was, self.on = self.on, on
        return self.desk.applier.autopilot_off() if was and not on else 0

    def change(self, body: dict[str, Any]) -> int:
        """The page's settings, each already checked (setting_problem). How many waiting jobs turning it off took."""
        dropped = self._set_on(body["autopilot"]) if "autopilot" in body else 0
        if "autopilot_at" in body:
            self.at = body["autopilot_at"]
        if "daily_cap" in body:
            self.daily_cap = body["daily_cap"]
        if "per_employer_week" in body:
            self.per_employer_week = body["per_employer_week"]
        if "autopilot_checked" in body:
            self.checked = None
        self.sync()
        return dropped

    def check(self, job_id: int) -> None:
        """The person checked the application autopilot filled for `job_id` and sent it: it may send the next ones."""
        self.checked = {"at": datetime.fromtimestamp(self.now()).isoformat(timespec="seconds"), "job_id": job_id}
        self.sync()

    def in_practice(self) -> bool:
        """Whether practice mode holds it (or the live check, or its identity)."""
        prof = None
        with contextlib.suppress(Exception):
            prof = config.Profile.load()
        return bool(self._practice(prof))

    def sync(self) -> None:
        """What the applier asks of autopilot, set on it: the clock its ledger is stamped by, whether its jobs may go on
        and be sent, and the limits asked at each of its presses, as they are today."""
        applier = self.desk.applier
        applier.clock, applier.taken_may_go, applier.taken_sends = self.now, self.may_go_on, self._sends_now
        applier.first_checked = lambda: self.checked is not None
        applier.employer_rests = lambda company: week_key(company) in self.resting()
        applier.before_takeover = self.desk.refresh_settings
        cap = self.daily_cap
        if self.on:  # (off, the desk opens no tracker to work it out)
            with contextlib.suppress(sqlite3.Error, OSError):
                cap = self.cap_today()[0]
        self.desk.applier.daily_cap, self.desk.applier.per_employer_week = cap, self.per_employer_week

    # ------------------------------------------------------------- may it work
    def why_not(self, prof: config.Profile | None = None, problem: str | None = None) -> str:
        """Why autopilot does nothing now, in words for the page; "" when it may. The first that holds."""
        return self.why(prof, problem)[1]

    def why(self, prof: config.Profile | None = None, problem: str | None = None) -> tuple[str, str]:
        """why_not with its code, by which the page offers the one thing to do; ("", "") when it may."""
        if not self.on:
            return "off", "Autopilot is off."
        if self.desk.settings_unread:
            return "settings", ("The desk can't read its settings just now, so autopilot waits. It goes on by itself "
                                "once they can be read.")
        if prof is None and problem is None:
            try:
                prof = config.Profile.load()
            except Exception as e:
                problem = str(e).splitlines()[0] if str(e) else type(e).__name__
        if practice := self._practice(prof):
            return "practice", practice
        a = self.desk.applier
        if self.desk.troubleshoot:
            return "troubleshoot", ("Troubleshooting is on, so autopilot waits. Turn Troubleshooting off to let it "
                                    "work.")
        if a.queue_elsewhere:
            return "elsewhere", "Another Job Desk on this computer keeps the queue, so autopilot waits. Use that one."
        if a.updating:
            return "updating", "The desk is updating. Autopilot starts again after the update."
        if a.paused and not a._restore_held:
            return "paused", f"{a.paused_said()}. Press Carry on with the queue to let autopilot work."
        if prof is None or problem:
            return "unreadable", f"Your profile can't be read. Fix it, then autopilot goes on. ({problem})"
        if self.desk.setup_due():
            return "setup", "Setting up isn't finished, so autopilot waits. It asks what the desk may do for you."
        if missing := self.desk._missing(prof):
            names = ", ".join(_MISSING.get(m.split(" ")[0], m) for m in missing)
            return "missing", f"Your profile is missing: {names}. Add it in Settings."
        # (the profile's titles and places alone, as search.search_area reads them: that lists every employer file
        # too, and this is asked of each opening a pass takes)
        try:
            places, titles, kinds = (config.listed(prof.get("preferences.locations")),
                                     config.listed(prof.get("preferences.titles")), config.kind_titles(prof))
        except ValueError:
            places, titles, kinds = [], [], []
        if not (any(str(t).strip() for t in titles) or kinds):
            return "titles", "There is no job title to look for. Add one under What and where."
        if not any(str(p).strip() for p in places):
            return "places", "There is no place to search. Add one under What and where."
        if (waiting := len(self._waiting())) >= self.daily_cap * PILE_DAYS:
            return "piled", f"{waiting} wait for you, so it picks no more until you have gone through some of them."
        return "", ""

    def _waiting(self) -> list[Any]:
        """The jobs it took that wait for the person now, whenever they were taken (not one the desk tries again itself,
        nor one Claude is writing a resume for)."""
        return [r for r in self.desk.applier.runs.values() if r.by == "autopilot"
                and r.status in ("needs_you", "ready", "failed")
                and not (r.again_at or r.retry_at or r.retry_on_start or r.need == "tailor")]

    def _practice(self, prof: config.Profile | None) -> str:
        if (config.never_submit() or prof is not None and (
                prof.settings.dry_run or config.live_test_identity(prof.get("personal.email")))):
            return "Practice mode is on, so autopilot does nothing. Turn practice mode off in Settings, Applying."
        return ""

    def may_go_on(self) -> bool:
        """Whether jobs autopilot took may go on by themselves (after a restart, or a closed browser): on, not in
        practice, not troubleshooting. A pause is the queue's own to keep."""
        prof = None
        with contextlib.suppress(Exception):
            prof = config.Profile.load()
        return self.on and not self.desk.troubleshoot and not self._practice(prof)

    def _sends_now(self) -> bool:
        """may_send as desk.json says now (another desk may have turned it off): False where it can't be read."""
        return self.desk.refresh_settings() and self.may_send()

    def may_send(self) -> bool:
        """Whether a job autopilot took may be sent: it may go on, and a first one was checked. ("Submit for me" and
        the look before a send are the applier's own.)"""
        return self.checked is not None and self.may_go_on()

    # ------------------------------------------------------------- what is kept and worked out
    def _day(self, at: float | None = None) -> date:
        return datetime.fromtimestamp(self.now() if at is None else at).date()

    def record(self) -> dict[str, Any]:
        """The last pass as autopilot.json keeps it; {} with none, or one that won't read."""
        try:
            found = json.loads((config.home() / RECORD_FILE).read_text(encoding="utf-8"))
            date.fromisoformat(found["day"])
            float(found["began"])
        except (OSError, ValueError, TypeError, KeyError):
            return {}
        return found

    def _write(self, record: dict[str, Any]) -> None:
        config.ensure_home()
        config.write_text_atomic(config.home() / RECORD_FILE, json.dumps(record))

    def _lines(self) -> list[dict[str, Any]]:
        """The desk's history, read again only when its file changes (the page asks often)."""
        try:
            stat = history.history_path().stat()
        except OSError:
            return _NO_LINES
        key = (stat.st_mtime_ns, stat.st_size)
        if self._history is None or self._history[0] != key:
            self._history = (key, history.read())
        return self._history[1]

    def _taken(self) -> dict[date, list[int]]:
        """The jobs autopilot took, by the local day it took them."""
        days: dict[date, list[int]] = {}
        for row in self.desk.srv.tracker().sends():
            with contextlib.suppress(ValueError, TypeError, OverflowError, OSError):
                at = datetime.fromisoformat(row["taken_at"]).timestamp()
                days.setdefault(self._day(at), []).append(row["job_id"])
        return days

    def _taken_today(self, days: dict[date, list[int]]) -> list[int]:
        """Those taken today. A day after today (a clock set back) is today's: it frees no place."""
        today = self._day()
        return [job_id for day, ids in days.items() if day >= today for job_id in ids]

    def cap_today(self) -> tuple[int, str]:
        """The most to take and send today, and why it is lower than the person's figure ("" when it isn't): half,
        at least CAP_LEAST, where half or more of the jobs taken on the last day of MANY_JOBS or more met a bot check
        (a day of the last HALVE_WITHIN: an old one doesn't hold the cap down for ever). It never tries another way
        past a check."""
        today = self._day()
        days = self._taken()
        many = [d for d, ids in days.items()
                if len(ids) >= MANY_JOBS and today - timedelta(days=HALVE_WITHIN) <= d < today]
        if not many:
            return self.daily_cap, ""
        ids = set(days[max(many)])
        met = {e.get("job_id") for e in self._lines()
               if e.get("job_id") in ids and "bot_check" in (e.get("need"), e.get("code"))}
        half = min(self.daily_cap, max(CAP_LEAST, self.daily_cap // 2))
        if 2 * len(met) < len(ids) or half >= self.daily_cap:
            return self.daily_cap, ""
        return half, (f"Today's limit is {half} instead of {self.daily_cap}, because {len(met)} of the {len(ids)} jobs "
                      "taken last time met a bot check.")

    def resting(self) -> set[str]:
        """The employers (week_key) whose last job stopped, within RESTING, because the site turned the desk away."""
        lines, listed = self._lines(), _listed_names()
        if self._last is None or self._last[0] is not lines or self._last[1] is not listed:
            # (worked out again only when a line is added or a list changed: the queue asks at each look, for each
            # job waiting, and going through a long history each time froze the desk)
            found: dict[str, tuple[float, dict[str, Any]]] = {}
            for entry in lines:
                at = history.when(entry)
                if at is None or entry.get("outcome") not in ("needs_you", "ready", "submitted", "failed"):
                    continue
                key = week_key(str(entry.get("company") or ""), listed)
                if key and (key not in found or at >= found[key][0]):
                    found[key] = (at, entry)
            self._last = (lines, listed, found)
        now, last = self.now(), self._last[2]
        return {key for key, (at, e) in last.items()
                if e.get("outcome") == "needs_you" and e.get("code") in REFUSED and abs(now - at) < RESTING}

    def sending(self) -> str:
        """Whether it sends by itself, in the words the page says."""
        if self.desk.srv.tracker().unsure(self.now()) >= UNCONFIRMED_MOST:
            return (f"stopped: {UNCONFIRMED_MOST} sends in the last day showed no confirmation. Check them on their "
                    "cards. It goes on filling meanwhile.")
        if self.checked is None:
            return "first one to check"
        return "yes" if self.desk.applier.auto_submit else "Submit for me is off"

    # ------------------------------------------------------------- the day
    def _at_today(self, day: date) -> float:
        hour, minute = map(int, self.at.split(":"))
        return datetime.combine(day, time(hour, minute)).timestamp()

    def due(self) -> bool:
        """At most one pass a local day: today has had none (or one cut short), and it is past `at`, or the day before
        had none either, or there never was one. Wall clock only, so a computer asleep or off for days gives one."""
        record = self.record()
        today = self._day()
        if not record:
            return True
        last = date.fromisoformat(record["day"])
        if last >= today:  # (a day ahead of today is a clock set back: never a second pass)
            return last == today and record.get("ended") is None and self.now() >= _retry_at(record)
        return last < today - timedelta(days=1) or self.now() >= self._at_today(today)

    def next_at(self, why: str) -> float | None:
        """When the next pass begins, or None while it may not."""
        if why:
            return None
        now = self.now()
        started = self.started if self.started is not None and self.started <= now else None
        soonest = max(now, started + START_DELAY) if started is not None else now
        if self.due():
            # (the same moment for as long as it is due: the page is sent everything again when a value changes)
            self._due_at = soonest if self._due_at is None else min(self._due_at, soonest)
            return self._due_at
        self._due_at = None
        record = self.record()
        today = self._day()
        if record and record.get("ended") is None and record["day"] == today.isoformat() and _retry_at(record) > now:
            return _retry_at(record)
        if record and date.fromisoformat(record["day"]) >= today:
            return self._at_today(today + timedelta(days=1))
        return self._at_today(today)

    def _searching(self) -> bool:
        """Is a search under way? Its openings are listed as they come, so nothing is picked until it has ended."""
        task = self.desk._search_task
        return task is not None and not task.done()

    def _waits(self) -> bool:
        """Is this a bad moment: the person in a round or at the desk's browser lately, or a search under way?"""
        return bool(self._waits_said())

    def _waits_said(self) -> str:
        """What a due pass waits for, in words for the page; "" when nothing."""
        a = self.desk.applier
        if a._in_round() or any(r.active_at > r.paused_at and self.now() - r.active_at < AT_BROWSER
                                for r in a.runs.values()):
            return "It begins once you are done in the desk's browser."
        if self._searching():
            return "It begins once the search is done."
        return ""

    async def run_loop(self) -> None:
        self.started = self.now()
        while True:
            try:
                await self.tick()
            except Exception:  # (one bad look never ends the looking)
                _log.warning("autopilot's look failed", exc_info=True)
            await asyncio.sleep(TICK)

    def mend_clock(self) -> None:
        """What was kept while the clock was wrongly ahead counts as today's, once: a pass dated days ahead would
        otherwise stop autopilot until then, and its jobs would fill every day's room."""
        record = self.record()
        now, today = self.now(), self._day()
        if record and date.fromisoformat(record["day"]) > today + timedelta(days=1):
            self._write({**record, "day": today.isoformat(), "began": now, "ended": now})
        with contextlib.suppress(sqlite3.Error):
            self.desk.srv.tracker().mend_clock(now, CLOCK_AHEAD)

    async def tick(self) -> None:
        """One look: begin today's pass when it is due and nothing stands in its way."""
        if self.running() or not self.desk.refresh_settings():
            return
        self.sync()
        if self.started is not None and 0 <= self.now() - self.started < START_DELAY:
            return
        if self.on:
            self.mend_clock()
        await self.let_go()
        if self.why_not() or not self.due() or self._waits():
            return
        self._pass = asyncio.ensure_future(self._run_pass())
        await asyncio.shield(self._pass)

    async def let_go(self) -> None:
        """One of the jobs it took that nobody attended to is let go (Applier.let_go_one), where autopilot is at work:
        on, not in practice or troubleshooting, the queue this desk's and not paused by the person. (A pile of them
        waiting is no reason to hold it: it is what this clears.)"""
        if self.why()[0] in ("", "piled", "missing", "titles", "places"):
            await self.desk.applier.let_go_one()

    def running(self) -> bool:
        return self._pass is not None and not self._pass.done()

    def run_now(self) -> bool:
        """The person's Run now: a pass at once, at most the day's room. False when why_not holds it."""
        if not self.desk.refresh_settings() or self.why_not():
            return False
        self.mend_clock()
        if not self.running():
            self._pass = asyncio.get_running_loop().create_task(self._run_pass())
            self._pass.add_done_callback(_said)
        return True

    async def stop(self) -> None:
        if self._pass is not None and not self._pass.done():
            self._pass.cancel()
            await asyncio.wait({self._pass}, timeout=5)

    async def _run_pass(self) -> None:
        """Search, pick up to the day's room and queue each. Cut short, its record has no end, and the day's pass goes
        on at the next look, what was taken counted."""
        today = self._day().isoformat()
        record = self.record()
        if record.get("day") != today:
            record = {"day": today}
        record.setdefault("taken", [])
        record.update(began=self.now(), ended=None, found=0, skipped=[], how="", said="")
        record.pop("retry_at", None)
        self._write(record)
        self.sync()
        done = await self._search()
        if done is None:  # (the titles or places kept changing: the next look goes on)
            return
        how, searched = done
        # (only a search this pass made or waited for: an earlier one that reached no site says nothing of openings
        # still fresh)
        if searched and self.desk.search.get("unreachable"):
            record["tries"] = record.get("tries", 0) + 1
            if record["tries"] < SEARCH_TRIES:
                record.update(retry_at=self.now() + SEARCH_AGAIN, how=how, said="No employer's site answered.")
                self._write(record)
                return
        # the openings' rows made in a thread, as the desk's first state is (Desk._make_ready), so that the state
        # read below only takes them up: made on the event loop they held the page and its buttons for a moment
        with contextlib.suppress(Exception):  # (whatever is wrong, the state below meets it and says it)
            prof, problem = self.desk._profile()
            await asyncio.to_thread(self.desk._rows, prof, problem, prof.settings, self.desk.srv.tracker(),
                                    self.desk.seen_since)
        if self._searching():  # (the person's Find jobs begun meanwhile: its openings come in one employer at a time)
            return
        if not self.desk.refresh_settings():  # (picked by the filters as desk.json has them, another desk's too)
            return
        if why := self.why_not():  # (paused, or switched off, while it searched: it goes on once that is over)
            record["how"] = why
            self._write(record)
            return
        searches, filters = self.desk._searches, self.desk.filters()
        state = self.desk.state()
        if state.get("tracker_problem"):  # (without it the person's own jobs look like new openings)
            record["how"] = "The desk's job list couldn't be read just now."
            self._write(record)
            return
        # (none on a server left alone after "too many requests": not taken, so not counted)
        rows: list[dict[str, Any]] = []
        held: list[dict[str, Any]] = []
        for r in state["listings"]:
            url = str(r.get("apply_url") or r.get("url") or "")
            (held if self.desk.applier.server_held(url) else rows).append(r)
        record["found"] = len(rows)
        # (from here the desk's loop is let go between the pieces, so the page and its buttons answer while it picks;
        # Desk.apply and why_not ask again of each job what may have changed meanwhile)
        await asyncio.sleep(BREATH)
        tracker = self.desk.srv.tracker()
        sends = tracker.sends()
        ledger = {r["job_id"] for r in sends if r["state"] in SEND_STATES}
        cap, _ = self.cap_today()
        judged = self.judged(rows, tracker)
        walled = judged["walled"]
        await asyncio.sleep(BREATH)
        taken_today = set(self._taken_today(self._taken()))
        names = tracker.employers_of(r["job_id"] for r in sends if r["job_id"] in taken_today)
        week = tracker.week_counts(self.now())
        await asyncio.sleep(BREATH)
        # (those still to be filled may wait for the person too, once they are)
        under_way = sum(r.by == "autopilot" and r.status in ("queued", "running")
                        for r in self.desk.applier.runs.values())
        pile = self.daily_cap * PILE_DAYS - len(self._waiting()) - under_way
        rules = picks.Rules(
            room=max(min(cap - len(taken_today), pile), 0), per_employer=self.per_employer_week,
            week=week, had=ledger, **judged,
            walled_taken=sum(1 for name in names.values() if name.strip().casefold() in walled))
        chosen, skipped = picks.for_autopilot(rows, state["settings"], state["profile"]["degree"], rules)
        record["skipped"] = [{"title": s.title, "company": s.company, "url": s.url, "code": s.code}
                             for s in skipped[:SKIPPED_MOST]]
        # (said, as a shared server's last hold leaves many employers out for days)
        record["skipped"] += [{**{name: str(r.get(name) or "") for name in ("title", "company", "url")},
                               "code": "server_limit"}
                              for r in picks.recommended(held, state["settings"], state["profile"]["degree"])
                              ][:SKIPPED_MOST]
        record["hidden"] = _hidden(rows, state["settings"], state["profile"]["degree"])
        self._write(record)
        await asyncio.sleep(BREATH)
        full = len(taken_today) >= cap
        left = 0
        prof = None
        with contextlib.suppress(Exception):  # (read once for them all; a press asks it again)
            prof = config.Profile.load()
        no_password = ""  # (why a password couldn't be made: asked of a vault once a pass, not once a job)
        for row in chosen:
            # (paused, switched off, the openings cleared, or searched for again, or the filters changed or not to be
            # read: the next look goes on; asked again after the password, which can take a while to save)
            def stopped() -> bool:
                return bool(not self.desk.refresh_settings() or self.why_not(prof) or self.desk._searches != searches
                            or self._searching() or self.desk.filters() != filters)

            if stopped():
                return
            if not no_password:
                no_password = await self.desk.ready_passwords([row["url"]], [])
            if stopped():
                return
            submit = self.desk.applier.auto_submit and self.checked is not None
            notes: dict[str, Any] = {}
            queued, _ = self.desk.apply([row["url"]], [], submit=submit, by="autopilot", notes=notes)
            for code in notes.get("left_to_person", []):
                left += 1
                about = {name: str(row.get(name) or "") for name in ("title", "company", "url")}
                record["skipped"].append({**about, "code": code})
            record["taken"] = list(dict.fromkeys(record["taken"] + [
                j for j in queued if self.desk.applier.runs[j].by == "autopilot"]))
            self._write(record)
            await asyncio.sleep(BREATH)  # (the page and the queue go on between them)
        count = len(chosen) - left
        said = (f"Autopilot picked {count} opening{'s' if count != 1 else ''}." if count > 0 else
                f"Today's {cap} are taken already." if full else
                "It picked no more: enough are being filled or wait for you." if pile <= 0 else "Nothing new fits.")
        record.update(ended=self.now(), how=how, said=f"{said} {no_password}".rstrip())
        self._write(record)

    def judged(self, rows: list[dict[str, Any]], tracker: Any) -> dict[str, Any]:
        """What picks.Rules holds about these openings whoever picks, autopilot or the person's own batch: the employers
        left alone or asked of less often, the openings that may be a job the desk has, and how employers are named."""
        from .desk import bot_check_employers, bot_check_hosts, on_checked_host, usual_systems  # (it imports this one)

        walled = bot_check_employers()
        checked = bot_check_hosts(walled)
        listed, alike = _listed_names(fresh=True), tracker.with_maybe_same()
        return {
            "walled": walled, "usual": usual_systems(),
            # (and one whose site refused this search: its openings are kept from before, and it is left alone too)
            "resting": self.resting() | {week_key(name, listed) for name in self.desk.refused_search},
            "checked_hosts": {r["url"] for r in rows if on_checked_host(r, checked)},
            "key": lambda name: week_key(name, listed),
            "pack_added": autofill.pack_added_employers(str(r.get("company") or "") for r in rows),
            "maybe_same": {r["url"] for r in rows if r.get("job_id") in alike}}

    async def _search(self) -> tuple[str, bool] | None:
        """_search_once, again while the titles or places change under it; None when they kept changing. How it went,
        and whether it searched (not where the openings were fresh)."""
        desk = self.desk
        for _ in range(SEARCHES_MOST):
            searches = desk._searches
            how, task = await self._search_once()
            if desk._searches == searches and (task is None or desk._search_task is task):
                return how, task is not None
        return None

    async def _search_once(self) -> tuple[str, asyncio.Task | None]:
        """The page's own Find jobs (so the page shows it, and Stop search stops it), unless the openings are fresh
        enough or one is under way, which is waited for. How it went, in words."""
        desk = self.desk
        task = desk._search_task
        if task is None or task.done():
            at = desk.search.get("at")
            if isinstance(at, (int, float)) and 0 <= self.now() - at < FRESH and desk.listings:
                return "done", None
            desk.search["by_autopilot"] = True
            task = desk._search_task = asyncio.get_running_loop().create_task(desk.find_jobs(auto=True))
        await asyncio.wait({task})
        if task.cancelled():
            return "the search was stopped", task
        return ("the search failed" if desk.search.get("status") == "failed" else "done"), task

    # ------------------------------------------------------------- said on the page
    def state(self, prof: config.Profile | None = None, problem: str | None = None) -> dict[str, Any]:
        """What the page shows of autopilot: never more than counts, times and the desk's own words."""
        record = self.record()
        code, why = self.why(prof, problem)
        out: dict[str, Any] = {"on": self.on, "running": self.running(), "why_not": why, "why_code": code,
                               "waits": "",
                               "next": None, "today": None, "cap": self.daily_cap, "cap_why": "", "sending": "",
                               "last": {k: v for k, v in record.items() if k not in ("skipped", "hidden")} or None}
        try:
            out["next"] = self.next_at(out["why_not"])
            out["waits"] = self._waits_said() if not out["why_not"] and not out["running"] and self.due() else ""
            out["cap"], out["cap_why"] = self.cap_today()
            out["sending"] = self.sending()
            out["today"] = self._today()
        except sqlite3.Error:  # (a tracker that can't be read is said elsewhere on the page)
            pass
        return out

    def _today(self) -> dict[str, int]:
        """Today's taken jobs, and those sent today (by autopilot or the person); the taken jobs being filled, those
        waiting their turn, and those that wait for the person now, whenever they were taken."""
        sent = 0
        for row in self.desk.srv.tracker().sends():
            if row["taken_at"] and (row["state"] in ("confirmed", "unconfirmed")
                                    or row["state"] == "step" and row["auto_state"] == "unconfirmed"):
                with contextlib.suppress(ValueError, TypeError, OverflowError, OSError):
                    sent += self._day(datetime.fromisoformat(row["sent_at"]).timestamp()) >= self._day()
        mine = [r for r in self.desk.applier.runs.values() if r.by == "autopilot"]
        return {"taken": len(self._taken_today(self._taken())), "sent": sent,
                "filling": sum(r.status == "running" for r in mine),
                "queued": sum(r.status == "queued" for r in mine),
                "waiting": len(self._waiting())}

    def left_out(self) -> list[dict[str, Any]]:
        """What today's pass didn't apply to, each with its reason's code: the openings it left out, and those the
        page's filters hid from it."""
        record = self.record()
        if record.get("day") != self._day().isoformat():
            return []
        return [{name: str(s.get(name) or "") for name in ("title", "company", "url", "code")}
                for key in ("hidden", "skipped") for s in record.get(key) or [] if isinstance(s, dict)]

    def skipped(self) -> list[dict[str, Any]]:
        """The last pass's openings left out, each with why in words."""
        return [{**s, "words": picks.SKIP_WORDS.get(str(s.get("code")), "")} for s in self.record().get("skipped") or []
                if isinstance(s, dict)]


def _hidden(rows: list[dict[str, Any]], settings: dict[str, Any], degree: str | None) -> list[dict[str, str]]:
    """The openings that would be recommended but for a filter, each with the filter's code. Only said on the page: it
    changes nothing of what is picked."""
    kept = {r.get("url") for r in picks.recommended(rows, settings, degree)}
    return [{**{name: str(r.get(name) or "") for name in ("title", "company", "url")}, "code": code}
            for r in picks.recommended(rows, {}, degree)
            if r.get("url") not in kept and (code := picks.hides(r, settings, degree))][:SKIPPED_MOST]


def _retry_at(record: dict[str, Any]) -> float:
    """When a pass whose search nothing answered looks again; 0 with none to come."""
    at = record.get("retry_at")
    return float(at) if isinstance(at, (int, float)) else 0.0


def _said(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        _log.warning("autopilot's pass failed", exc_info=task.exception())

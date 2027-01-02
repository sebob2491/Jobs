"""The Job Desk: a page on this computer that lists recommended openings and applies to
the ones picked with one button.

It is served by the plugin on 127.0.0.1 and drives the same browser session as Claude's
tools. Every API call needs the random token in the page's address and a local Host
header, so other websites open in the same browser can't reach it. The token is new at
each start; the queue outlasts a restart of the desk (pipeline.QUEUE_FILE).

    uv run --project <plugin>/server job-apply-desk      # on its own, without Claude (desk_open.py)
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import hashlib
import inspect
import json
import logging
import math
import os
import re
import secrets
import socket
import sqlite3
import time
import webbrowser
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from . import (agreements, autofill, autopilot, config, datapack, employers, employment, from_before,
               hand_over, history, indeed,
               letters, mailbox, never_reached, outcomes, pay, phone, picks, places, profile_setup, report,
               resume_local, same_job, similar, startup, vault, window, workplace)
from . import desk_link
from . import learned as learned_buttons
from .browser import _cookie_setting
from .desk_open import DEFAULT_PORT, _desk_window, main, on_a_terminal, watch_path
from .desk_open import open_running
from .desk_open import running_desk as running_desk  # (kept here too, where they've always been)
from .desk_open import window_address as window_address
from . import render
from .review_check import agrees_to
from .systems import SYSTEMS
from .pipeline_filling import skill_block
from .pipeline import (_CLOSED_IF, _KEPT_OUT, _SECURITY_QUESTION, DESK_PASSWORDS, FINISHED, MAIL_WATCH_MAX, OFFERS_GONE,
                       QUEUE_NO_LOCK, TAKE_OUT, Applier, _closed_notice, _keep_asked_once, _maintenance_page,
                       _may_accept_notices, _may_manage_accounts, _secret, _test_identity, once_key, own_key,
                       password_for, placed_key, question_key, reason_now)
from .ats import ATS_NAMES, JOB_BOARDS, detect_ats, host_of, job_board
from .postings import FetchError, Posting, fetch_posting, finalize, moved, names_a_job, own_apply, parse_html, titled
from .recommend import (applicant_degree, days_since, keep_last, not_interested_in, read_again, recommend, reread,
                        rank_again, score_listing, target_titles, with_last_posting, WORKED_BEFORE_CAP, worked_before)
from .search import (MAX_ALTERNATIVES, alternatives, every_employer, hourly_kept, load_companies, within_distance,
                     own_companies_path, search_area,
                     set_search_area)
from .tracker import (APPLICATION_STATUSES, LET_GO, SENT_STATUSES, NotInterested, company_key, damaged, normalize_url,
                      standing)
from .updates import UpdateCheck

PAGE = Path(__file__).resolve().parent / "static" / "desk.html"
TURN_READ = 10  # the most seconds a job's posting is read again for before its page is opened, its waits included
SHOW_SECONDS = 1.0  # a running search's openings are merged into the list at most this often
HISTORY_DAYS_MAX = 366  # the most days This week (/api/history) looks back over
HISTORY_RECENT_MAX = 200  # and the most of its newest lines it lists
VISIT_GAP = 30 * 60  # a look at the openings this long (seconds) after the one before begins a new visit
SEEN_WRITE = 60  # the time of the last look is written to desk.json at most this often (the page looks again and again)
FOUND_KEEP = 5000  # the openings whose first-found time is kept (openings_found.json): the newest
WHATS_NEW_MOST = 50  # the openings whats_new lists (it counts them all)
# a job card's buttons that start something in the browser (a pass, a Submit, a round): refused while an update holds
# the applier (Applier.updating)
_STARTS = frozenset({"resume", "carry_same", "retry", "submit", "round", "usual_resume", "letter_ok", "letters_off",
                     "apply_anyway",
                     "apply_again"})
# The job actions that are the person's own presses for a job (Applier.touched counts each); not Show, a round's tab,
# or the report, which open or read things and decide nothing
_TOUCHES = frozenset({"resume", "retry", "later", "skip", "unskip", "submit", "usual_resume", "letter_ok",
                      "letters_off", "apply_anyway", "applied", "apply_again", "went_in", "mail_from",
                      "mail_forget"})
OPEN_URL_MOST = 2000  # the longest address /api/open hands to the person's usual browser
# The desk's own window is started with a one-time code in its address, never the page's key: a program's command
# line can be read by the computer's other accounts for as long as it runs. A code is good for one use and this many
# seconds, and the desk keeps at most WINDOW_CODES_MOST at a time (the oldest goes first)
STOP_WAIT = 5  # the seconds a stop waits on a watch slow to end (a look at the network closing its connection)
ROWS_FOR = 60  # the openings' rows are made again at least this often (seconds), for what goes by the clock
WINDOW_CODE_LIFE = 60
WINDOW_CODES_MOST = 5
# Seconds after the desk's window was opened in which, asked again, the desk opens no other (Desk.open_its_window): a
# shortcut pressed twice, or Claude asking again before the first has drawn
WINDOW_GAP = 5
_clock = time.monotonic  # the clock the codes' age is told by (the tests move it)
# a job's statuses once it's sent in, or waiting on its review page (APPLICATION_STATUSES): no opening to turn down
SENT = frozenset(APPLICATION_STATUSES)
NOT_QUEUED = frozenset({*FINISHED, "skipped"})  # what Apply never queues (ready_passwords)
# and once it's done with on the desk (the page's DONE): sent in, closed, or skipped. An opening in one is no news
DONE = frozenset({"applied", "interviewing", "offer", "rejected", "withdrawn", "skipped"})
# the statuses the person may set on one of their applications themselves (its Change status: /api/job/{id}/status)
MARKED_STATUSES = ("applied", "interviewing", "offer", "rejected", "withdrawn")
# and so the only ones a job's status is changed from there: one filled but never sent isn't the menu's
NOT_SENT_YET = ("That job hasn't been sent yet. If you sent it on the site yourself, press I submitted it myself on "
                "its card on Home (under More, if it isn't in view).")
# What the password routes say of a name that is never shown, and of a password set in the environment
# (JOB_APPLY_SECRET_<NAME>), which the desk neither replaces nor forgets
NEVER_SHOWN = "That one is never shown."
FROM_ENVIRONMENT = "This one comes from your computer's own settings, not from the desk."
# What Show and Copy say inside Claude (Desk.standalone false): there the page's key is in Claude's hands (the tool that
# opens the desk gives the address with it), so no password is given to the page
SHOWN_ON_ITS_OWN = "Passwords are shown only when the Job Desk is opened on its own, not inside Claude."


def _recommendations_path() -> Path:
    return config.home() / "recommendations.json"


SETUP_PATHS = ("hourly", "office", "technician")  # the first-run setup's three kinds of work
SETUP_SCREENS = range(2, 8)  # its screens after the first (desk.html numbers them), and the one with the consents:
SETUP_CONSENTS = 7
SETUP_FIRST = ("Finish setting up first: it asks what the desk may do for you. Press Finish setting up on the desk's "
               "Home page.")


class SettingsUnread(ValueError):
    """Nothing is queued: desk.json couldn't be read as the desk started, and still can't be."""


def _setup_left(said: Any) -> list[int]:
    """desk.json's setup_left as the desk keeps it: the screens of an unfinished first setup not passed yet, in their
    order. Empty (nothing left to ask) for anything else there, as for a file from before it was kept."""
    return sorted({n for n in said if type(n) is int and n in SETUP_SCREENS}) if isinstance(said, list) else []


def _settings_path() -> Path:
    return config.home() / "desk.json"


def _settings_there() -> dict[str, Any] | None:
    """desk.json as it is now; None where there is none. Raises OSError or ValueError where it's there and can't be
    read, or doesn't hold settings."""
    try:
        text = _settings_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    there = json.loads(text)
    if not isinstance(there, dict):
        raise ValueError(f"{_settings_path()} doesn't hold the desk's settings")
    return there


def _yes_or_no(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _lets_more_go(name: str, value: Any) -> bool:
    """Would this value of a setting let something be sent that another value holds back?"""
    if name == "troubleshoot":
        return not value
    return name in ("auto_submit", "autopilot", "autopilot_checked", "makes_passwords") and bool(value)


# said on the page while desk.json is there and can't be read
_IF_IT_STAYS = "If this stays, close other programs that may be using its folder (a backup or an antivirus, say)."
_SETTINGS_UNREAD = f"The desk can't read its settings just now, so nothing is sent by itself. {_IF_IT_STAYS}"
_SETTINGS_UNSAVED = ("Your last change to the settings isn't saved yet, because the desk can't read them just now. It "
                     f"saves it once it can, and sends nothing by itself until then. {_IF_IT_STAYS}")


# and once a damaged one was put aside (Desk._read_settings), until the person changes a setting
_SETTINGS_DAMAGED = ("The desk's saved settings were damaged and couldn't be used, so Submit for me and autopilot are "
                     "off. Look over your switches in Settings.")


def _found_path() -> Path:
    """When each opening was first found by a search, by its address (seconds): what's New is what came after the
    person's last visit, and whats_new lists what came after its last call. Kept apart from recommendations.json, which
    a change of what and where to search clears."""
    return config.home() / "openings_found.json"


def _whats_new_path() -> Path:
    """When Claude's whats_new was last called: the next call without `since` lists what came after it."""
    return config.home() / "whats_new.json"


def _seconds(value: Any) -> float | None:
    """A time kept as seconds, or None for anything else (a file changed by hand)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _iso_seconds(said: Any) -> float | None:
    """The tracker's time ("2026-10-17T08:00:00+00:00") as seconds, or None for one that doesn't read."""
    try:
        t = datetime.fromisoformat(str(said or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.astimezone()).timestamp()


def read_found() -> dict[str, float]:
    try:
        data = json.loads(_found_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = data.get("found") if isinstance(data, dict) else None
    if not isinstance(found, dict):
        return {}
    return {u: t for u, at in found.items() if isinstance(u, str) and (t := _seconds(at)) is not None}


def _count_param(request: Request, name: str, default: int, most: int) -> int:
    """A whole number from 1 to `most` in the request's address (?days=7), or `default` without one."""
    said = request.query_params.get(name)
    if said is None:
        return default
    if not re.fullmatch(r"[0-9]{1,6}", said.strip()) or not 1 <= int(said) <= most:
        raise ValueError(f"{name} should be a whole number from 1 to {most}")
    return int(said)


def _web_address(url: str) -> bool:
    """May /api/open hand this to the person's usual browser? Only a web address: at most OPEN_URL_MOST characters,
    with no space or control character among them (nor any other that doesn't show), http or https, and with a host.
    Never a file, another program's own kind of link (ms-settings:, javascript:) or anything else the computer would
    open with something other than the browser."""
    if not 0 < len(url) <= OPEN_URL_MOST:
        return False
    if any(c.isspace() or not c.isprintable() for c in url):  # (before it's parsed: urlsplit drops some of these)
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


class _QuietServer(uvicorn.Server):
    """uvicorn inside the MCP server: no signal handlers of its own (Claude Code owns them)."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


# "This role has been filled." in so many words, at the end of its sentence: what a role does is said otherwise ("in
# this role you ensure every order is closed on time", "the role was filled by"). Told at a job's turn alone, on a card
_ROLE_CLOSED = re.compile(r"\b(?:this|the) role (?:has|is|was)(?: already| now)?(?: been)? (?:filled|closed|expired|"
                          r"no longer (?:available|open|active))(?=\s*(?:[.!]|\n|$))", re.I)
CLAUDE_LINKED_SECONDS = 600  # how long Claude counts as linked to this desk after a call on the link (claude_linked)
START_TRIES = 5  # the ports the desk tries to serve on before it says it can't start


def _role_closed(text: str) -> str:
    """The words of `text` that say its role is closed (_ROLE_CLOSED), or "": none with a condition before them in their
    sentence ("this posting stays open until the role is filled", "we will write once the role is closed")."""
    for m in _ROLE_CLOSED.finditer(text):
        start = max(text.rfind(mark, 0, m.start()) for mark in ".!?\n") + 1
        if not _CLOSED_IF.search(text, start, m.end()):
            return m[0]
    return ""


def _no_such_number(said: str) -> None:
    """NaN and Infinity, which Python's json reads and JSON doesn't have."""
    raise ValueError(f"{said} isn't JSON")


async def _serve(server: uvicorn.Server) -> None:
    """uvicorn ends a start that fails (the port taken meanwhile) with sys.exit(1); inside the
    MCP server that would end it too. Here it only ends the desk's own task."""
    try:
        await server.serve()
    except SystemExit as e:
        raise RuntimeError(f"the Job Desk's server stopped (exit {e.code})") from None


def _free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise OSError("No free local port")


def _json(said: Any) -> bytes:
    """`said` as JSONResponse writes it."""
    return json.dumps(said, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _digest(body: bytes) -> str:
    return hashlib.blake2b(body, digest_size=9).hexdigest()


class _Rows(list):
    """state()'s "listings": the kept rows (Desk._rows), each with its job's run joined on. It remembers what it was
    made from, so the page can be sent the kept rows' JSON, made once, without the runs."""

    def __init__(self, made: dict[str, Any], runs: dict[int, Any]):
        self.made = made
        super().__init__()
        for row in made["rows"]:
            run = runs.get(row["job_id"]) if row["job_id"] is not None else None
            self.append({**row, "run": run, "new": row["new"] and run is None})

    def sent(self) -> tuple[str, bytes]:
        """The kept rows' listings_rev (a hash of their JSON) and that JSON, each made once."""
        if "wire" not in self.made:
            body = _json(self.made["rows"])
            self.made["wire"] = (_digest(body), body)
        return self.made["wire"]


def _local_day() -> date:
    """The person's calendar day: this computer's own."""
    return datetime.now().astimezone().date()


class _AsTheyCome:
    """A search's openings merged into the desk's list while it runs: at most once a SHOW_SECONDS, an employer's
    openings from before staying until its new answer is in. A search whose openings were cleared merges nothing.
    Each row keeps when its employer answered ("seen_at") and for which titles and places ("seen_for")."""

    def __init__(self, desk: "Desk", searching: int, before: list[dict[str, Any]]) -> None:
        self.desk, self.searching, self.before = desk, searching, list(before)
        # (the search they're from)
        self.said_before = {k: desk.search.get(k) for k in ("query", "location", "at", "miles")}
        self.miles = desk.within_miles  # (the distance this search asks sites for)
        self.prof: Any = None  # (the profile the search started with: never read again while it runs)
        self.answered_at: dict[str, float] = {}  # employer -> when its answer came
        self.shown_before = {r["url"]: r for r in self.before}
        self.scored: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}  # address -> a row, and as it's shown
        self.latest: Any = None  # (recommend.Progress)
        self.shown = 0.0
        self.later: asyncio.TimerHandle | None = None

    def said(self, progress: Any) -> None:
        self.latest = progress
        for name in progress.answered:
            self.answered_at.setdefault(name, time.time())
        if self.later is None:
            wait = self.shown + SHOW_SECONDS - time.monotonic()
            if wait <= 0:
                self.merge()
            else:
                self.later = asyncio.get_running_loop().call_later(wait, self.merge)

    def merge(self) -> None:
        self.stop()
        desk, progress = self.desk, self.latest
        if progress is None or self.searching != desk._searches:
            return
        self.shown = time.monotonic()
        errors = {k: v for k, v in progress.answered.items() if v}
        desk.search.update(query=progress.query, location=progress.location, errors=errors)
        rows = self.seen(progress.rows(), progress.query, progress.location, self.shown_before)
        urls = {r["url"] for r in rows}
        rows += [r for r in self.before if r.get("company") not in progress.answered and r["url"] not in urls]
        rows = self.with_kept(rows, errors, progress.query, progress.location)
        desk.listings = rows
        for row in rows:  # (first found now: New while the search still runs)
            desk.found.setdefault(row["url"], time.time())
        desk.search.update(looked=len(progress.answered), of=progress.total)
        if progress.answered:
            desk.search.update(miles=self.miles_searched())

    def miles_searched(self) -> int | None:
        """The distance the openings were searched for while only some of the employers have answered: the shorter of
        this search's and the last one's (None: any distance), for the others' are still the last one's. Changed only
        once an answer of this search's is in the list, so after a Stop the page still says when to look farther."""
        if not self.before and self.said_before["at"] is None:
            return self.miles
        both = [m for m in (self.miles, _seconds(self.said_before["miles"])) if m]
        return int(min(both)) if both else None

    def seen(self, rows: list[dict[str, Any]], query: str, location: str | None,
             read: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        """This search's `rows`, each marked with when its employer answered and for what; one not read yet shows
        the posting the list had (`read`), scored against the profile again and held as it was, until it's read."""
        out = []
        for row in rows:
            row = {**row, "seen_at": self.answered_at.get(str(row.get("company")), time.time()),
                   "seen_for": [query, location]}
            old = read.get(row["url"])
            if "posting" not in row and old and (old.get("posting") or {}).get("description"):
                # (scored once, not at every merge: scoring a long list again held the desk's page up)
                if (scored := self.scored.get(row["url"])) is None or scored[0] != row:
                    scored = self.scored[row["url"]] = (row, with_last_posting(self.prof, row, old, location))
                row = {**scored[1]}
            out.append(row)
        return out

    def with_kept(self, rows: list[dict[str, Any]], failed: Collection[str], query: str,
                  location: str | None) -> list[dict[str, Any]]:
        """`rows` with the openings kept of the employers whose search failed (keep_last), best first: only those
        found for these titles and places. None that was found gone since this search began."""
        said = [self.said_before["query"], self.said_before["location"]]
        before = [r for r in self.before if r.get("seen_for", said) == [query, location]]
        rows = rows + keep_last(self.prof, before, rows, failed, _seconds(self.said_before["at"]), location)
        rows = [r for r in rows if r["url"] not in self.desk.gone]
        return sorted(rows, key=lambda r: (-int((r.get("fit") or {}).get("score") or 0), str(r.get("company")),
                                           str(r.get("title"))))

    def keep(self) -> None:
        """The search ended before it was done: what came in is shown, and saved, as the list."""
        if self.latest is None or self.searching != self.desk._searches:
            return
        with contextlib.suppress(Exception):  # (the search's end is said whatever this finds)
            self.merge()
            self.desk._save_found()
            self.desk._save_listings()

    def stop(self) -> None:
        if self.later is not None:
            self.later.cancel()
            self.later = None


class Desk:
    def __init__(self, srv: Any):
        self.srv = srv
        # (its queue kept as it changes, and picked up again as the desk starts after a restart: pipeline.QUEUE_FILE)
        self.applier = Applier(srv, keep_queue=True)
        self.applier.stopped = self._answered_meanwhile
        self.applier.listed = lambda: self.listings  # (the openings listed here: for its Not interested check)
        self.applier.still_posted = self.still_posted
        self.gone: set[str] = set()  # openings read again and found gone since the last search began
        self.refused_search: set[str] = set()  # the employers whose site refused the last search (autopilot's rest)
        # host -> when it refused such a read, or a search (not asked so again for an hour, whatever is searched since)
        self._turned_away: dict[str, float] = {}
        self.fetch = fetch_posting  # reads each recommended posting's requirements
        self.token = secrets.token_urlsafe(18)  # the page's key: in no file, log or tool's answer
        # the link's key, in the watch file: what another process may ask of this desk (desk_link), and no more
        self.link_key = secrets.token_urlsafe(18)
        self._window_opened_at = float("-inf")  # when its window was last opened (_clock)
        self._opening_window = asyncio.Lock()
        self._window_codes: dict[str, float] = {}  # one-time codes for the desk's window, each with when it was made
        self.port: int | None = None
        self._listed = 0  # (raised each time the openings are replaced: the kept rows' key)
        self._rows_kept: tuple[Any, dict[str, Any]] | None = None  # (_rows)
        self.listings = []
        self.indeed_why = ""  # (why no Indeed request was made, in words)
        self.indeed = indeed.IndeedBoard()  # (what Claude found on Indeed: never applied to here)
        self.resume_given = False  # a resume was picked on the page (so one gone later is said, on the hourly path too)
        self.setup_path: str | None = None  # the kind of work the first-run setup was done for (SETUP_PATHS)
        # the screens of a first setup that was begun and not finished (setup_left_view): empty once Done was pressed,
        # and for whoever set up before this was kept
        self.setup_left: list[int] = []
        self.handled_only = False  # the page shows only openings where the desk goes all the way (desk_handled.yaml)
        # the page's filters (the design of Oct 18, Part 7): "Pay at least $__/yr" hides an opening whose pay is listed
        # and below it, and "Posted" one posted more days ago than it; neither hides one that doesn't say (None: off)
        self.min_pay: int | None = None
        self.posted_within: int | None = None
        # "Within __ miles" of home (places.py): hides an opening surely farther from the person's home town (None: off)
        self.within_miles: int | None = None
        # and its chips (CHIP_FILTERS: the requirements an opening may not ask), each hiding an opening only for a fact
        # it says and that fails it ([]: none pressed)
        self.chips: dict[str, list[str]] = {name: [] for name in CHIP_FILTERS}
        # and its Company box (the owner, Oct 24): the companies whose openings alone show, each any part of a name as
        # the person typed it or picked it ([]: every company's)
        self.companies: list[str] = []
        # Troubleshooting (the owner, Oct 12, to get the desk going at more employers): Find jobs searches every
        # list's employers, for the profile's titles and HR ones, and the page shows only the openings where the desk
        # doesn't go all the way yet, whatever their fit. Nothing is sent meanwhile (Applier.hold_submits)
        self.troubleshoot = False
        # what suggested answers would ask (_similar_by), and when that was looked at (time.monotonic)
        self._similar_by_said: tuple[float, str | None] | None = None
        # The terms each card's press agreed to ahead, by job: {job id: (place, fingerprint)}, for "Carry on those too"
        self.agreed_terms: dict[int, tuple[str, str]] = {}
        self.last_carried: list[int] = []  # (the jobs the last card answer carried on: answer_view says them)
        # profile.yaml's settings.jobs_at_once as written when "Jobs at once" was chosen on the desk (_load)
        self._at_once_profile: Any = None
        # Find jobs searches when the person presses it. With this on (off unless they turn it on: issue #112, note
        # 44), the page also searches by itself once the openings are 12 hours old, but not while the queue is paused
        self.auto_search = False
        # run on its own (job-apply-desk: main sets it), not inside Claude's plugin (the `standalone` property, kept on
        # the applier). Only then can the page stop the desk (its Quit the Job Desk: /api/quit sets `quitting`, which
        # main waits on); inside Claude it stops with Claude
        self.standalone = False
        self.window_opened = False  # did the page open as the desk last started (start)?
        self.claude_linked_at = 0.0  # when Claude last called this desk from another process (claude_view)
        self.quitting = asyncio.Event()
        self.search: dict[str, Any] = {"status": "idle", "at": None, "error": None, "query": "", "location": None,
                                       "errors": {}, "browser_only": [], "auto": False, "stopped": None}
        self._search_task: asyncio.Task | None = None
        self._searches = 0  # (counts the openings cleared: a search started before keeps none of what it finds)
        self._left_searches: set[asyncio.Task] = set()  # (still running after a clear: held until they end)
        self._serve_task: asyncio.Task | None = None
        self._starting = asyncio.Lock()
        self._watch_file_atexit = False
        self.updates = UpdateCheck()  # a newer published version, said on the page
        self.datapack = datapack.DataPack()  # the list updates between versions (datapack.py)
        self._update_task: asyncio.Task | None = None
        self._ready_task: asyncio.Task | None = None  # (what the first state needs, being read: start)
        self._server: uvicorn.Server | None = None
        # when the person last looked at the openings (the page loaded, or came to the front: saw), and the last look
        # before this visit began: an opening first saved after that one is New, all visit long (both in desk.json)
        self.last_seen: float | None = None
        self.seen_since: float | None = None
        self._seen_written = 0.0
        self.found: dict[str, float] = read_found()  # when each opening was first found (openings_found.json)
        # Phone alerts (phone.py): what's new pushed to the person's phone, with the page closed too; the day its daily
        # summary last went is kept in desk.json
        self.phone = phone.PhoneAlerts(self.applier, self.srv.tracker, saved=self._save_settings_quietly)
        self.phone.answered = self._card_answered
        self.phone.attention = self.attention
        self._day: tuple[Any, float, str] = (None, 0.0, "")  # (day_line's words, with what they said and when)
        self._phone_task: asyncio.Task | None = None
        # The day the desk made each job system's password that is of its own making (/api/password/make), by the
        # password's name ("workday_password": "2026-11-10"), kept in desk.json: a day, never a password. One typed over
        # it, or forgotten, loses its day
        self.made_passwords: dict[str, str] = {}
        self.makes_passwords: bool | None = None  # (the person's answer to the desk making passwords; None: not asked)
        # (a password is made, typed or forgotten one at a time, each with its day)
        self._passwords_turn = asyncio.Lock()
        # (one employer is added at a time: its test search is on the site, and the person's list is written)
        self._adding_employer = False
        self._unsent: list[dict[str, Any]] | None = None  # (never_reached's jobs, once looked for)
        self._attention: tuple[tuple[int, int], dict[str, float]] | None = None  # (attention, with the history's size)
        self._unsent_as_of: tuple[int, ...] = ()  # (and what the tracker and the history held then)
        # autopilot (autopilot.py): its settings are desk.json's too, and its loop runs as long as the desk serves
        self.autopilot = autopilot.Autopilot(self, now=time.time)
        self.phone.autopilot = self.autopilot
        self._settings_seen: dict[str, Any] = {}  # desk.json as last read or written (refresh_settings)
        # the settings set here that desk.json doesn't hold yet, as it couldn't be read; and whether it couldn't be
        self._unsaved: set[str] = set()
        self._pressed: set[str] = set()  # (of those, the ones the person pressed)
        self._settings_unread = False
        self._settings_damaged = False  # it held no settings, and was put aside: the page says so
        self._settings_unloaded = False  # it couldn't be read as the desk started: read whole once it can be (_take_up)
        self.applier.settings_read = self.refresh_settings  # (asked before anything is sent by itself)
        self._autopilot_task: asyncio.Task | None = None
        self._load()
        self.autopilot.sync()

    @property
    def listings(self) -> list[dict[str, Any]]:
        """The openings listed (Find jobs' last results). Replaced whole, never changed in place."""
        return self._listings

    @listings.setter
    def listings(self, found: list[dict[str, Any]]) -> None:
        self._listings = found
        self._listed += 1

    @property
    def standalone(self) -> bool:
        return self.applier.standalone

    @standalone.setter
    def standalone(self, on: bool) -> None:
        """Run on its own or not, kept on the applier (the driver reads it there): on its own, no job waits for a
        resume, whatever desk.json says (Applier.tailoring_on), and one waiting already goes on."""
        self.applier.set_standalone(on)

    # ------------------------------------------------------------- persistence
    def _load(self) -> None:
        try:
            saved = json.loads(_recommendations_path().read_text(encoding="utf-8"))
            results = saved.get("results")
            # a hand-edited file: only listings with an address (the page and state() need one)
            self.listings = [r for r in results if isinstance(r, dict) and isinstance(r.get("url"), str)] \
                if isinstance(results, list) else []
            self.search.update({k: saved.get(k) for k in ("query", "location", "errors", "browser_only", "miles")
                                if k in saved}, status="done", at=saved.get("at"))
            # (openings found before their times were kept: found by the search that saved them, none of them news)
            if (at := _seconds(saved.get("at"))) is not None:
                for item in self.listings:
                    self.found.setdefault(item["url"], at)
        except (OSError, ValueError, AttributeError):
            pass
        try:
            there = self._read_settings()
            if there is not None:
                self._take_settings(there)
        except (OSError, ValueError, AttributeError):
            self._settings_unread = self._settings_unloaded = True
        self._settings_seen = self._settings_now()

    def _read_settings(self) -> dict[str, Any] | None:
        """_settings_there, with a damaged file (no settings in it: a power cut's, say) put aside as desk-damaged.json,
        as it would stay so for good: None then, and nothing is sent by itself until the person turns it on again.
        OSError where the file can't be read, or put aside, just now."""
        try:
            return _settings_there()
        except ValueError:
            _settings_path().replace(_settings_path().with_name("desk-damaged.json"))
            logging.getLogger(__name__).warning("the desk's settings were damaged, and put aside", exc_info=True)
        self._settings_damaged = True
        self.applier.auto_submit = False
        self.makes_passwords = None  # (a damaged file is no yes: asked again)
        if self.autopilot.on:
            self.autopilot.change({"autopilot": False})
        return None

    def _take_settings(self, saved: dict[str, Any]) -> None:
        """Every setting as desk.json (`saved`) has it: what it doesn't say is at its default."""
        self.last_seen, self.seen_since = _seconds(saved.get("last_seen")), _seconds(saved.get("seen_since"))
        self.made_passwords = _made_days(saved.get("made_passwords"))
        self.makes_passwords = _yes_or_no(saved.get("makes_passwords"))
        self.applier.auto_submit = saved.get("auto_submit") is True
        self.applier.tailor = saved.get("tailor_resumes") is True
        self.applier.letters = saved.get("cover_letters") is True
        self.applier.letters_approved = saved.get("cover_letters_approved") is True
        self._take_filters(saved)
        self.setup_path = saved.get("setup_path") if saved.get("setup_path") in SETUP_PATHS else None
        self.setup_left = _setup_left(saved.get("setup_left"))
        self.resume_given = saved.get("resume_given") is True
        self.auto_search = saved.get("auto_search") is True
        if isinstance(saved.get("phone_summary_day"), str):
            self.phone.summary_day = saved["phone_summary_day"]
        self.applier.dont_wait = saved.get("dont_wait") is True
        self.applier.learn_from_me = saved.get("learn_from_me") is not False  # (on unless turned off)
        self.applier.suggest_similar = saved.get("suggest_similar") is not False  # (on unless turned off)
        self.troubleshoot = saved.get("troubleshoot") is True and not self.handled_only
        self.applier.hold_submits = self.troubleshoot
        # "Jobs at once" as chosen on the desk, while profile.yaml's settings.jobs_at_once is still as it was
        # written then (changed there since, that's the newer choice; a profile that doesn't read just now keeps it)
        chosen, written = saved.get("jobs_at_once"), _profile_jobs_at_once()
        if type(chosen) is int and 1 <= chosen <= config.JOBS_AT_ONCE_MAX and (
                written is _UNREAD or saved.get("jobs_at_once_profile") == written):
            self.applier.jobs_at_once = chosen
            self._at_once_profile = saved.get("jobs_at_once_profile")
        self.autopilot.load(saved)

    def _take_filters(self, saved: dict[str, Any]) -> None:
        """The page's filters as desk.json (`saved`) has them (FILTER_SETTINGS)."""
        self.handled_only = saved.get("handled_only") is True
        self.min_pay = _min_pay(saved.get("min_pay"))
        self.posted_within = saved.get("posted_within") if saved.get("posted_within") in POSTED_WITHIN else None
        self.within_miles = saved.get("within_miles") if saved.get("within_miles") in WITHIN_MILES else None
        self.chips = {name: _chips(name, saved.get(name)) or [] for name in CHIP_FILTERS}
        self.companies = _companies(saved.get("companies")) or []

    def filters(self) -> dict[str, Any]:
        """The page's filters as they stand (FILTER_SETTINGS): which openings it shows, and autopilot picks from."""
        return {"handled_only": self.handled_only, "min_pay": self.min_pay, "posted_within": self.posted_within,
                "within_miles": self.within_miles, **{k: list(v) for k, v in self.chips.items()},
                "companies": list(self.companies)}

    def _take_up(self, there: dict[str, Any]) -> None:
        """desk.json couldn't be read as the desk started, and now it can: every setting as it has it, as at a start,
        but for those the person set here meanwhile, which stay (never one that lets more be sent than the file does,
        where the file's isn't the default this desk had). Until this, the filters and switches are only defaults."""
        a, now, seen = self.applier, self._settings_now(), self._settings_seen
        mine = {k: v for k, v in now.items() if (k in self._unsaved or v != seen.get(k)) and not (
            _lets_more_go(k, v) and k in there and there[k] != seen.get(k))}
        looked, before = self.last_seen if "last_seen" in mine else None, self.troubleshoot
        for name in ("last_seen", "seen_since"):  # (worked out again below, from the last look the file has)
            mine.pop(name, None)
        if "made_passwords" in mine:
            mine["made_passwords"] = {**_made_days(there.get("made_passwords")), **self.made_passwords}
        if mine.get("troubleshoot"):  # (one or the other: settings_view)
            mine["handled_only"] = False
        was = {name: getattr(a, name) for name in ("tailor", "letters", "dont_wait", "learn_from_me",
                                                   "suggest_similar")}
        self._take_settings({**there, **mine})
        self._settings_unloaded = False
        for name, before_it in was.items():  # (each as if switched now: what waits on it, or is under way, follows)
            if (on := getattr(a, name)) != before_it:
                getattr(a, f"set_{name}")(on)
        if self.troubleshoot != before and self._search_task is not None:
            self.listings = []  # (found the other way since the start: never applied to from here)
            self.search.update(at=None)
        now = self._settings_now()
        self._settings_seen = {**now, **{k: there[k] for k in now if k in there}}
        if looked is not None:
            self.seen_since, self.last_seen = self._seen_since_at(looked), looked
        self._unsaved = set(mine)
        a.wake()

    def _save_settings(self, pressed: Collection[str] = ()) -> None:
        """desk.json, all or nothing (it's written at each look at the page too): a write cut short (a full disk, the
        program ending) leaves it as it was, never torn, which would turn every switch back to its default,
        Troubleshooting's hold on sending among them. One that's there and can't be read just now (another program
        holds it, say) is left alone: writing this desk's whole memory over it would undo what another desk set. What
        was set here (`pressed`, the page's settings, and whatever else changed) is written once it can be read."""
        config.ensure_home()
        mine = self._settings_now()
        self._unsaved |= set(pressed) & mine.keys()
        self._pressed |= set(pressed) & mine.keys()
        try:
            there = self._read_settings()
            if there is None:  # (switches a damaged one turned off among them)
                mine = self._settings_now()
        except OSError:
            self._unsaved |= {k for k, v in mine.items() if v != self._settings_seen.get(k)}
            self._settings_unread = True
            return
        if self._settings_unloaded:
            if there is not None:
                self._take_up(there)
                mine = self._settings_now()
            self._settings_unloaded = False
        out = mine
        if there is not None:
            # (only what this desk changed goes over the file: another desk's switches stay as it set them)
            theirs = {k for k, v in there.items() if k not in mine or (
                _lets_more_go(k, mine[k]) and v != self._settings_seen.get(k) if k in self._unsaved
                else k in self._settings_seen and mine[k] == self._settings_seen[k])}
            out = {**mine, **{k: there[k] for k in theirs}}
        try:
            config.write_text_atomic(_settings_path(), json.dumps(out))
        except OSError:
            self._unsaved |= {k for k, v in mine.items() if v != self._settings_seen.get(k)}
            raise
        self._settings_seen = mine
        self._unsaved, self._pressed, self._settings_unread = set(), set(), False

    def _settings_now(self) -> dict[str, Any]:
        """desk.json as this desk holds it (through json, so it compares with what is read back)."""
        return json.loads(json.dumps({
            "auto_submit": self.applier.auto_submit, "tailor_resumes": self.applier.tailor,
            "cover_letters": self.applier.letters, "cover_letters_approved": self.applier.letters_approved,
            "handled_only": self.handled_only, "setup_path": self.setup_path, "resume_given": self.resume_given,
            "setup_left": self.setup_left, "makes_passwords": self.makes_passwords,
            "min_pay": self.min_pay, "posted_within": self.posted_within, "within_miles": self.within_miles,
            **self.chips, "companies": self.companies, "troubleshoot": self.troubleshoot,
            "auto_search": self.auto_search, "dont_wait": self.applier.dont_wait,
            "learn_from_me": self.applier.learn_from_me, "suggest_similar": self.applier.suggest_similar,
            "jobs_at_once": self.applier.jobs_at_once, "jobs_at_once_profile": self._at_once_profile,
            "phone_summary_day": self.phone.summary_day, "made_passwords": self.made_passwords,
            **self.autopilot.saved(), "last_seen": self.last_seen, "seen_since": self.seen_since}))

    @property
    def settings_unread(self) -> bool:
        """Is desk.json there, and couldn't be read at the last look?"""
        return self._settings_unread

    def refresh_settings(self) -> bool:
        """Read again from desk.json the switches that decide what is sent and the filters autopilot picks by, where
        another desk changed them since this one last read or wrote them, and write what couldn't be written before
        (_save_settings). All of it, where it couldn't be read as the desk started (_take_up). False when the file is
        there and can't be read: nothing is picked or sent by itself then."""
        try:
            there = self._read_settings()
        except OSError:
            self._settings_unread = True
            return False
        self._settings_unread = False
        if self._settings_unloaded:
            if there is not None:
                self._take_up(there)
            self._settings_unloaded = False
        if there is None:
            if self._unsaved or self._settings_damaged:
                self._save_settings_quietly()
            return True
        changed = {k: there[k] for k in ("auto_submit", "troubleshoot", "setup_left", "makes_passwords",
                                          *autopilot.SETTINGS, *FILTER_SETTINGS)
                   if k in there and there[k] != self._settings_seen.get(k)}
        if self._unsaved:  # (set here and not yet written: this desk's, unless theirs holds more back)
            mine = self._settings_now()
            changed = {k: v for k, v in changed.items() if k not in self._unsaved or _lets_more_go(k, mine[k])}
            self._unsaved -= changed.keys()
        if not changed:
            if self._unsaved:
                self._save_settings_quietly()
            return True
        self._settings_seen.update(changed)
        if "auto_submit" in changed:
            self.applier.auto_submit = changed["auto_submit"] is True
        if "makes_passwords" in changed:  # (answered on another open desk)
            self.makes_passwords = _yes_or_no(changed["makes_passwords"])
        if "setup_left" in changed:  # (setup gone on with, or finished, on another open desk)
            self.setup_left = _setup_left(changed["setup_left"])
        if changed.keys() & set(FILTER_SETTINGS):
            self._take_filters({**self.filters(), **changed})
        if "troubleshoot" in changed:
            was, self.troubleshoot = self.troubleshoot, changed["troubleshoot"] is True and not self.handled_only
            self.applier.hold_submits = self.troubleshoot
            if was != self.troubleshoot:  # (openings found the other way are never applied to from here)
                self.listings = []
                self.search.update(at=None)
        if changed.keys() & set(autopilot.SETTINGS):
            self.autopilot.load({**self.autopilot.saved(), **changed})
            if self.autopilot.checked is not None:  # (checked on another open desk)
                self.applier.drop_first_check_said()
        if self._unsaved:
            self._save_settings_quietly()
        return True

    def _save_settings_quietly(self) -> None:
        with contextlib.suppress(OSError):
            self._save_settings()

    def _seen_since_at(self, now: float) -> float | None:
        """`seen_since` as a look at `now` leaves it: the look before, where this one begins a new visit (None at the
        very first look: nothing is news to someone who hasn't looked before)."""
        last = self.last_seen
        return last if last is None or now - last >= VISIT_GAP else self.seen_since

    def saw(self, now: float | None = None) -> None:
        """The person looked at the openings (the page loaded, or came to the front). A look VISIT_GAP or more after the
        last one begins a new visit: the openings first saved after that last look are New, and stay so all visit long
        (a reload, or the page coming to the front again, doesn't take their mark away). Written to desk.json at most
        every SEEN_WRITE seconds, and at each new visit."""
        now = time.time() if now is None else now
        last = self.last_seen
        visit = last is None or now - last >= VISIT_GAP
        self.seen_since = self._seen_since_at(now)
        self.last_seen = now
        if visit or now - self._seen_written >= SEEN_WRITE:
            self._seen_written = now
            with contextlib.suppress(OSError):
                self._save_settings()

    def _save_found(self) -> None:
        """The openings' first-found times, the newest FOUND_KEEP."""
        if len(self.found) > FOUND_KEEP:
            self.found = dict(sorted(self.found.items(), key=lambda kv: kv[1])[-FOUND_KEEP:])
        config.ensure_home()
        config.write_text_atomic(_found_path(), json.dumps({"found": self.found}))

    # ------------------------------------------------------------- serving
    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def window_url(self) -> str:
        """The page's address for a window or tab to open with: a new one-time code (WINDOW_CODE_LIFE) in place of
        the key, which the page's address (/) trades for the key's address once."""
        now = _clock()
        codes = {code: made for code, made in self._window_codes.items() if now - made < WINDOW_CODE_LIFE}
        while len(codes) >= WINDOW_CODES_MOST:
            del codes[min(codes, key=codes.__getitem__)]
        code = secrets.token_urlsafe(18)
        codes[code] = now
        self._window_codes = codes
        return f"http://127.0.0.1:{self.port}/?c={code}"

    def _use_window_code(self, code: str) -> bool:
        """Whether `code` is one of window_url's, unused and in time; used up either way once it's found."""
        now = _clock()
        found = None
        for kept in list(self._window_codes):
            # bytes: compare_digest refuses non-ASCII text (and every kept code is compared: no telling by the time)
            if secrets.compare_digest(kept.encode(), code.encode()):
                found = kept
        if found is None:
            return False
        return now - self._window_codes.pop(found) < WINDOW_CODE_LIFE

    def app(self) -> Starlette:
        r = Route
        return Starlette(routes=[
            r("/", self.page_view),
            r("/api/state", self.state_view),
            r("/api/history", self.history_view),
            r("/api/safety", self.safety_view),
            r("/api/seen", self.seen_view, methods=["POST"]),
            r("/api/not_interested/{action}", self.not_interested_view, methods=["POST"]),
            r("/api/search", self.search_view, methods=["POST"]),
            r("/api/setup/done", self.setup_done_view, methods=["POST"]),
            r("/api/setup/left", self.setup_left_view, methods=["POST"]),
            r("/api/setup/resume", self.setup_resume_view, methods=["POST"]),
            r("/api/search/stop", self.search_stop_view, methods=["POST"]),
            r("/api/apply", self.apply_view, methods=["POST"]),
            r("/api/pick", self.pick_view, methods=["POST"]),
            r("/api/preflight", self.preflight_view, methods=["POST"]),
            r("/api/answer", self.answer_view, methods=["POST"]),
            r("/api/page/{job_id:int}", self.stopped_view, methods=["GET"]),
            r("/api/job/{job_id:int}/letter", self.letter_view, methods=["GET"]),
            r("/api/handoff/{job_id:int}", self.handoff_view, methods=["GET"]),
            r("/api/sent/{job_id:int}/picture", self.picture_view, methods=["GET"]),
            r("/api/job/{job_id:int}/status", self.status_view, methods=["POST"]),
            r("/api/job/{job_id:int}/{action}", self.job_view, methods=["POST"]),
            r("/api/notes/{action}", self.notes_view, methods=["POST"]),
            r("/api/queue/{action}", self.queue_view, methods=["POST"]),
            r("/api/autopilot", self.autopilot_view, methods=["GET", "POST"]),
            r("/api/settings", self.settings_view, methods=["POST"]),
            r("/api/password", self.password_view, methods=["POST"]),
            r("/api/password/make", self.password_make_view, methods=["POST"]),
            r("/api/password/show", self.password_show_view, methods=["POST"]),
            r("/api/password/forget", self.password_forget_view, methods=["POST"]),
            r("/api/phone/{action}", self.phone_view, methods=["POST"]),
            r("/api/add", self.add_view, methods=["POST"]),
            r("/api/bank", self.bank_view, methods=["POST"]),
            r("/api/sheet", self.sheet_view, methods=["POST"]),
            r("/api/area", self.area_view, methods=["POST"]),
            r("/api/employers/{action}", self.employers_view, methods=["POST"]),
            r("/api/profile/form", self.profile_form_view),
            r("/api/setup/town", self.setup_town_view, methods=["POST"]),
            r("/api/profile/resume", self.profile_resume_view, methods=["POST"]),
            r("/api/profile/read", self.profile_read_view, methods=["POST"]),
            r("/api/profile/simple-resume", self.simple_resume_view, methods=["POST"]),
            r("/api/profile/save", self.profile_save_view, methods=["POST"]),
            r("/api/profile/settings", self.profile_settings_view, methods=["POST"]),
            r("/api/profile/fact", self.profile_fact_view, methods=["POST"]),
            r("/api/profile/document", self.profile_document_view, methods=["POST"]),
            r("/api/learned", self.learned_view),
            r("/api/learned/forget", self.learned_forget_view, methods=["POST"]),
            r("/api/similar", self.similar_view),
            r("/api/before", self.from_before_view),
            r("/api/similar/decline", self.similar_decline_view, methods=["POST"]),
            r("/api/terms", self.terms_view),
            r("/api/agreements", self.agreements_view),
            r("/api/agreements/forget", self.agreements_forget_view, methods=["POST"]),
            r("/api/answers", self.answers_view),
            r("/api/answers/{action}", self.answers_change_view, methods=["POST"]),
            r("/api/mail/test", self.mail_test_view, methods=["POST"]),
            r("/api/open/home", self.open_home_view, methods=["POST"]),
            r("/api/open/resume", self.open_resume_view, methods=["POST"]),
            r("/api/mail/wait", self.mail_wait_view),
            r("/api/open", self.open_view, methods=["POST"]),
            r("/api/quit", self.quit_view, methods=["POST"]),
            r("/api/window", self.window_view, methods=["POST"]),
            r("/api/window/open", self.window_open_view, methods=["POST"]),
            r("/api/claude", self.claude_view, methods=["GET", "POST"]),
            r("/api/update/check", self.update_check_view, methods=["POST"]),
            r("/api/update/start", self.update_start_view, methods=["POST"]),
        ])

    def serving(self) -> bool:
        """Is its page served now?"""
        return self._serve_task is not None and not self._serve_task.done()

    async def start(self, port: int = DEFAULT_PORT, open_browser: bool = True) -> str:
        """Serve the desk in the running event loop (inside the MCP server)."""
        startup.mend()
        if self._settings_unloaded:  # (a desk.json locked for a moment: whether autopilot's jobs go on is in it)
            self.refresh_settings()
        # the queue kept before a restart, back before the page is served: a call from it never meets (nor writes over)
        # the queue before that
        self.applier.restore()
        async with self._starting:  # (a second start meanwhile waits for the port this one is served on)
            served = not self.serving()  # (a new server, not one asked for again)
            if served:
                app = self.app()
                for _ in range(START_TRIES):  # (another program can take a port found free before it's served on)
                    self.port = _free_port(port)
                    self._server = _QuietServer(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_config=None,
                                                               access_log=False, log_level="warning", lifespan="off"))
                    self._serve_task = asyncio.get_running_loop().create_task(_serve(self._server))
                    for _ in range(200):
                        if self._server.started or self._serve_task.done():
                            break
                        await asyncio.sleep(0.05)
                    if not self._serve_task.done():
                        break
                    with contextlib.suppress(asyncio.CancelledError):
                        self._serve_task.exception()  # (said below, once no port would do)
                else:
                    raise RuntimeError(f"The Job Desk couldn't start on port {self.port}")
        # secrets.yaml's passwords into the computer's password vault, where there's one, before the desk reads any
        # (each once: one moved is out of the file; vault.py finds out once whether the vault works)
        try:
            await asyncio.get_running_loop().run_in_executor(None, config.move_secrets_to_vault)
        except Exception as e:  # (they stay where they are, and are read there)
            logging.getLogger(__name__).warning("Saved passwords weren't moved into the password vault (%s)",
                                                type(e).__name__)
        self.applier.start()
        with contextlib.suppress(OSError):  # (without it, Claude's watch for mail requests says the desk isn't open)
            self._write_watch_file()
            if not self._watch_file_atexit:  # (the MCP server ends with Claude Code, never stopping the desk)
                self._watch_file_atexit = True
                atexit.register(self._remove_watch_file)
        self.updates.note_updated()  # (an update this desk's Update button started, said once: _state's restored)
        await asyncio.to_thread(self.datapack.verify_active)  # (a pack changed on disk or older than this version goes)
        if self.updates.unpause_queue:  # (one that didn't finish, and had paused a queue going before it)
            self.updates.unpause_queue = False
            self.applier.end_update_pause()
        if served:  # (beside the page's loading; a first state asked for meanwhile waits for it: state_view)
            self._ready_task = asyncio.get_running_loop().create_task(asyncio.to_thread(self._make_ready))
        if self._update_task is None or self._update_task.done():
            self._update_task = asyncio.get_running_loop().create_task(self._watch_updates())
        if self._phone_task is None or self._phone_task.done():
            self._phone_task = asyncio.get_running_loop().create_task(self._watch_phone())
        if self._autopilot_task is None or self._autopilot_task.done():
            self._autopilot_task = asyncio.get_running_loop().create_task(self.autopilot.run_loop())
        if open_browser:
            self.window_opened = await self.open_its_window()
        return self.url

    async def open_its_window(self) -> bool:
        """The desk's own page opened in a window of its own, or a tab of the person's usual browser
        (settings.desk_window: window.py), with a one-time code, never the key (window_url). Whether anything opened it.
        Asked again within WINDOW_GAP of opening one, it opens no other: that one is on its way."""
        async with self._opening_window:
            if _clock() - self._window_opened_at < WINDOW_GAP:
                return True
            # (the profile is read off the event loop, with the opening)
            opened = await asyncio.get_running_loop().run_in_executor(None, _open_window, self.window_url())
            if opened:
                self._window_opened_at = _clock()
            return opened

    def _make_ready(self) -> None:
        """What the page's first state is made from, read before it asks: the profile, the common questions, where Find
        jobs searches with the employer lists' sizes, and the openings' rows, which read the towns, the data files and
        the tracker. Never the runs, which change as the desk works. Run in a thread, so the desk answers meanwhile.
        The rows' New is that of the visit the page's look, told before its first state, will find."""
        try:
            prof, problem = self._profile()
            if problem is None:
                autofill.common_questions_now(prof)
            search_area()
            config.answers_problem()
            self._rows(prof, problem, prof.settings, self.srv.tracker(), self._seen_since_at(time.time()))
        except Exception:  # (whatever is wrong, the state meets it again and says it on the page)
            logging.getLogger(__name__).debug("The first look wasn't made ready", exc_info=True)

    async def _watch_updates(self) -> None:
        """Look for a newer published version now and then (UpdateCheck keeps to its own pace)."""
        while True:
            with contextlib.suppress(Exception):
                await self.updates.refresh(standalone=self.standalone)
                await self.datapack.refresh(kind=self.updates.kind(self.standalone), filling=self._filling)
            await asyncio.sleep(600)

    async def _watch_phone(self) -> None:
        """Phone alerts' look at the jobs, every phone.TICK seconds while the desk runs (it never raises)."""
        while True:
            await self.phone.tick()
            await asyncio.sleep(phone.TICK)

    def _write_watch_file(self) -> None:
        """The port and the link's key other processes reach this desk with (desk_link, and Claude's watch,
        job-apply-wait-mail): written anew, readable and writable by the person alone (on Windows, a file in their own
        folder already is). Never the page's key: Claude's own shell can read this file. The key stands under "token",
        where a version before 0.4.106 looks for one; "page_key" tells a newer one that it isn't the page's."""
        if self.port is None:
            return
        config.ensure_home()
        path = watch_path(self.port)
        for left in range(5, 0, -1):
            try:
                path.unlink()  # (made anew: an older file's wider permissions aren't kept)
            except FileNotFoundError:
                break
            except OSError:  # (Windows keeps a file another start is reading at that moment)
                if left == 1:
                    raise
                time.sleep(0.02)
            else:
                break
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"port": self.port, "token": self.link_key, "page_key": False, "pid": os.getpid()}, f)

    def _remove_watch_file(self) -> None:
        """This desk's watch file, gone as it stops (one another desk has written since is left)."""
        if self.port is None:
            return
        path = watch_path(self.port)
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("token") == self.link_key:
                path.unlink()
        except (OSError, ValueError, AttributeError):
            pass

    def watch_command(self) -> str:
        """The command Claude runs in the background to wait for this desk's mail requests: the same in Git Bash,
        PowerShell and a Unix shell, and with no key in it (the watch reads this desk's watch file)."""
        return desk_link.watch_command(self.port or DEFAULT_PORT)

    def mail_watch(self) -> dict[str, Any]:
        """For Claude (open_job_desk, mail_requests): whether it should watch for the desk's mail requests (`watch`:
        settings.email_codes on, and no email app password the desk can use), the command that waits for one, and
        how long to let it run."""
        a = self.applier
        codes = a._email_codes_on()
        before = a.mail_problem  # (a look at the login, said nowhere from here)
        try:
            working = a.mail_login() is not None
        except Exception:
            working = False
        finally:
            a.mail_problem = before
        saved = _saved(["email_password"])["email_password"]
        return {"email_codes": codes,
                "app_password": "saved" if working else "saved, but the desk can't use it" if saved else "not saved",
                "watch": codes and not working, "watch_command": self.watch_command(),
                "watch_timeout_ms": desk_link.WATCH_TIMEOUT_MS}

    async def stop(self) -> None:
        self._remove_watch_file()
        if self._autopilot_task is not None:
            self._autopilot_task.cancel()
        await self.autopilot.stop()
        await self.applier.stop()
        if self._ready_task is not None:  # (a thread can't be cancelled: waited on before what it reads is closed)
            await asyncio.wait({self._ready_task}, timeout=STOP_WAIT)
            self._ready_task = None
        # (each is cancelled and waited on STOP_WAIT at most: a look at the network that is closing its connection can
        # outlast its cancel, and a stop that waited on it never ended)
        for task in (self._update_task, self._phone_task, self._autopilot_task, self._search_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.wait({task}, timeout=STOP_WAIT)
        if self._server is not None:
            self._server.should_exit = True
        if self._serve_task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._serve_task, 5)
        self._serve_task = self._server = None

    # ------------------------------------------------------------- views
    def _allowed(self, request: Request, api: bool, link: bool = False) -> bool:
        """May this be answered: asked of this computer by its own name and, for `api`, with the page's key. Only the
        routes another process asks take the link's key too (`link`): a route that forgets to say so refuses it."""
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False  # DNS rebinding: someone else's name pointing here
        # bytes: compare_digest refuses non-ASCII text, and a stray header must be a 403, not a 500
        key = request.headers.get("x-desk-token", "").encode()
        return (not api or secrets.compare_digest(key, self.token.encode())
                or link and secrets.compare_digest(key, self.link_key.encode()))

    def _forbidden(self) -> Response:
        return JSONResponse({"error": "forbidden"}, status_code=403)

    @staticmethod
    async def _body(request: Request) -> dict[str, Any]:
        """The request's JSON object; a ValueError for anything else (the page only sends objects)."""
        try:
            body = await request.json()
        except ValueError:
            raise ValueError("The request isn't JSON.") from None
        if not isinstance(body, dict):
            raise ValueError("The request should be a JSON object.")
        return body

    @staticmethod
    def _bad(e: Exception) -> Response:
        return JSONResponse({"error": str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)},
                            status_code=400)

    async def page_view(self, request: Request) -> Response:
        if not self._allowed(request, api=False):
            return self._forbidden()
        # the desk's window, opened with a one-time code (window_url): to the page's own address, with its key, once.
        # A code that's wrong, used or too old gets the page as a wrong key does, and no key
        code = request.query_params.get("c")
        if code is not None and self._use_window_code(code):
            own = request.query_params.get("w") == "app"
            return RedirectResponse(self.url + ("&w=app" if own else ""), status_code=303,
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    async def state_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        if self._ready_task is not None and not self._ready_task.done():
            await asyncio.wait({self._ready_task})  # (the rows being made now: never made a second time beside it)
        headers = {"Cache-Control": "no-store"}
        have, rev = request.query_params.get("have"), request.query_params.get("rev")
        if have is None and rev is None:
            return JSONResponse(self.state(), headers=headers)
        return Response(self.wire(have or "", rev or ""), media_type="application/json", headers=headers)

    async def history_view(self, request: Request) -> Response:
        """The page's This week: what the last `days` days of the desk's history (history.HISTORY_FILE) come to, with
        its newest `recent` lines."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            days = _count_param(request, "days", 7, HISTORY_DAYS_MAX)
            recent = _count_param(request, "recent", 20, HISTORY_RECENT_MAX)
        except ValueError as e:
            return self._bad(e)
        return JSONResponse(await asyncio.to_thread(history.summary, days, recent),
                            headers={"Cache-Control": "no-store"})

    async def mail_wait_view(self, request: Request) -> Response:
        """Claude's watch for the desk's mail requests (settings.email_codes, no working email app password:
        job-apply-wait-mail): answers as soon as a job's emailed code or link is asked of Claude (`due`), or after
        `wait` seconds (MAIL_WATCH_MAX at most) with none. `watch` says whether there's anything left to wait for, and
        `why` why not. Only whether there's something to do, never what: mail_requests() says that. Claude counts as
        watching while a wait is open, and a few minutes after."""
        if not self._allowed(request, api=True, link=True):
            return self._forbidden()
        try:
            wait = _count_param(request, "wait", MAIL_WATCH_MAX, MAIL_WATCH_MAX)
        except ValueError as e:
            return self._bad(e)
        a = self.applier
        why = a.mail_watch_unwanted(queue=False)  # (the queue may be empty for a while yet: only at the end)
        if why is None:
            if await a.wait_for_mail_ask(wait, request.is_disconnected):
                return JSONResponse({"due": True, "watch": True}, headers={"Cache-Control": "no-store"})
            why = a.mail_watch_unwanted()
        return JSONResponse({"due": False, "watch": why is None, "why": why}, headers={"Cache-Control": "no-store"})

    async def safety_view(self, request: Request) -> Response:
        """The page's Safety window: each setting that decides what the desk does in the person's name, as it is now.
        With the link's key it says only that a desk is here (desk_link.at): the window with no line in it."""
        if not self._allowed(request, api=True, link=True):
            return self._forbidden()
        said = self.safety() if self._allowed(request, api=True) else {"lines": []}
        return JSONResponse(said, headers={"Cache-Control": "no-store"})

    async def open_view(self, request: Request) -> Response:
        """A link pressed in the desk's own window (window.py): opened in the person's usual browser, where they're
        signed in to LinkedIn and the rest. A web address and nothing else (_web_address), whatever is sent."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            url = (await self._body(request)).get("url")
        except ValueError:
            url = None
        if not isinstance(url, str) or not _web_address(url):
            return JSONResponse({"error": "Only web addresses can be opened."}, status_code=400)
        if not await asyncio.get_running_loop().run_in_executor(None, webbrowser.open, url):
            # (no browser took it: the page opens the link the ordinary way, as it does for any refusal)
            return JSONResponse({"error": "No browser opened it."}, status_code=502)
        return JSONResponse({"opened": True})

    async def quit_view(self, request: Request) -> Response:
        """The page's Quit the Job Desk: a desk run on its own stops (main, which waits on `quitting`, stops it as
        Ctrl+C does: the queue is kept, as at any restart). One inside Claude's plugin isn't the page's to stop."""
        allowed = self._allowed(request, api=True)
        await request.body()  # (read before the answer: Windows resets a connection closed with its body unread)
        if not allowed:
            return self._forbidden()
        if not self.standalone:
            return JSONResponse({"error": "The desk runs inside Claude here: close Claude to stop it."},
                                status_code=409)
        self.quitting.set()
        return JSONResponse({"quitting": True})

    async def window_view(self, request: Request) -> Response:
        """An address for this desk's page with a one-time code (window_url), which trades for the page's key: for the
        page's key alone. (What a second start asked for before 0.4.106, whose watch file had that key.)"""
        if not self._allowed(request, api=True):
            return self._forbidden()
        await request.body()  # (read before the answer, whatever an older second start sent: see window_address)
        return JSONResponse({"url": self.window_url()}, headers={"Cache-Control": "no-store"})

    async def window_open_view(self, request: Request) -> Response:
        """A second start of the desk, and Claude's open_job_desk in another process: this desk opens its own page
        itself (open_its_window) and says whether it did. Nothing in the request is read, and no address is given."""
        allowed = self._allowed(request, api=True, link=True)
        await request.body()  # (read before the answer: see window_address)
        if not allowed:
            return self._forbidden()
        return JSONResponse({"opened": await self.open_its_window()}, headers={"Cache-Control": "no-store"})

    async def claude_view(self, request: Request) -> Response:
        """Claude in another process, linked to this desk (desk_link). A GET says whether Claude should watch for the
        desk's mail requests, whether the desk's browser is open or a job going (`browser`: then Claude's process starts
        none on the same profile), and whether this process is in practice mode (`never_submit`). A POST,
        {"tool": name, "args": {...}}, runs that tool of server.py in this process and
        answers its result, for the names in desk_link.LINKED alone: no setting, password, profile, quit, submit or
        browser tool is reached from here. A name outside them is 404, what the tool refuses 400 with its words."""
        allowed = self._allowed(request, api=True, link=True)
        # (read before any answer, a refusal's too: Windows resets a connection closed with its body unread, and the
        # caller sees no answer. Only so far: a body past twice the most is answered, and cut off, there)
        raw, size = bytearray(), 0
        async for chunk in request.stream():
            size += len(chunk)
            if allowed and size <= desk_link.MOST_BYTES:
                raw += chunk
            if size > 2 * desk_link.MOST_BYTES:
                break
        if not allowed:
            return self._forbidden()
        no_store = {"Cache-Control": "no-store"}
        if request.method == "GET":
            if request.query_params.get("linked") == "1":  # (open_job_desk; a browser tool's question is no link)
                self.claude_linked_at = time.time()
            going = bool(self.srv.browser.is_open or self._filling() or self.applier.work_going())
            return JSONResponse({"emailed_codes": self.mail_watch(), "browser": going,
                                 "never_submit": config.never_submit()}, headers=no_store)
        if size > desk_link.MOST_BYTES:
            return JSONResponse({"error": desk_link.TOO_MUCH}, status_code=413)
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_no_such_number)
        except (ValueError, RecursionError):  # (NaN and the like, or nested past reading, too)
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("args", {}), dict):
            return self._bad(ValueError("The request should be a JSON object with a tool and its args."))
        name = body.get("tool")
        if not isinstance(name, str) or name not in desk_link.LINKED:
            return JSONResponse({"error": "The Job Desk doesn't run that for Claude."}, status_code=404)
        tool = getattr(self.srv, name)
        args = body.get("args", {})
        try:
            inspect.signature(tool).bind(**args)
        except TypeError:
            return self._bad(ValueError(f"Those aren't the arguments {name} takes."))
        self.claude_linked_at = time.time()
        try:
            return JSONResponse(await tool(**args), headers=no_store)  # (what can't be said in JSON is refused too)
        except Exception as e:
            if isinstance(e, self.srv._ANTICIPATED):  # (a refusal, in the tool's own words: as server.tool says it)
                said = str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)
                return self._bad(ValueError(said.strip().split("\n", 1)[0].strip() or type(e).__name__))
            logging.getLogger(__name__).warning("%s failed for Claude's link (%s)", name, type(e).__name__)
            return JSONResponse({"error": f"The Job Desk couldn't do that ({type(e).__name__})."}, status_code=500)

    def claude_linked(self) -> bool:
        """Is Claude at work with this desk from outside: a call on the link, or a watch of its mail requests, in the
        last CLAUDE_LINKED_SECONDS (or a watch open now)?"""
        now = time.time()
        return (self.applier.mail_watchers > 0
                or now - max(self.claude_linked_at, self.applier.mail_watched_at) < CLAUDE_LINKED_SECONDS)

    async def update_check_view(self, request: Request) -> Response:
        """The page's Check now: a look for a newer version now (never more than once a minute: UpdateCheck), and the
        state's `update`. Nothing is read from what the page sends."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        await self.updates.refresh(standalone=self.standalone, now=True)
        return JSONResponse(self.updates.state(self.standalone))

    async def update_start_view(self, request: Request) -> Response:
        """The page's Update now: the update for this copy's kind (updates.py), unless there's nothing newer, it's a
        copy the desk can't update, one is already under way, or a job is being filled (409, with why). Nothing is read
        from what the page sends: where the update comes from is the installed plugin.json's alone."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        why = self.updates.why_not(self.standalone, self._filling())
        if why is not None:
            return JSONResponse({"error": why}, status_code=409)
        self.updates.start(self.standalone, filling=self._filling, pause=self._pause_for_update,
                           quit=self.quitting.set, paused=lambda: self.applier.paused)
        return JSONResponse({"started": True})

    def _filling(self) -> bool:
        """Is a job being filled now, or about to be: its pass's task made (the applier's _slots, from the moment the
        queue begins it, before its first step runs), its step holding the browser, its run running, or what the
        person asked for that waits its turn in the applier's tasks and goes even while the queue is paused (a Submit
        they pressed, a job they pressed Carry on for or answered: pressed)? A job merely queued isn't: the update's
        pause holds it, and it's kept for after."""
        a = self.applier
        return (a.current is not None or bool(a._slots)
                or any(run.status == "running" for run in a.runs.values())
                or any(kind == "submit" or job_id in a.pressed for kind, job_id in a.tasks))

    def _pause_for_update(self) -> Callable[[], None]:
        """The queue paused for an update, as the Pause queue button pauses it (queue_view), and the applier held
        (Applier.updating: from here until the desk quits nothing starts, not even a job or a Submit the person
        presses); what undoes both, should the installer not start (the queue left paused when it was already)."""
        a = self.applier
        was = a.paused
        # (paused by an earlier restart alone, never the person's own Pause: it stays that, so the new desk neither says
        # the person paused it nor holds autopilot's jobs for it)
        restarts = was and a._restore_held
        a.pause_queue(by_you=False)
        if restarts:
            a.hold_as_restarted()
        a.updating = True

        def undo() -> None:
            a.updating = False
            if not was:
                a.resume_queue()
            else:
                a.wake()

        return undo

    async def seen_view(self, request: Request) -> Response:
        """The page loaded, or came to the front: the person looked at the openings (saw)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        self.saw()
        return JSONResponse({"since": self.seen_since, "last": self.last_seen})

    async def not_interested_view(self, request: Request) -> Response:
        """Not interested on an opening (with its reason, or none: tracker.NOT_INTERESTED_REASONS), and its Undo."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        if action not in ("mark", "undo"):
            return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        try:
            body = await self._body(request)
            url, reason = body.get("url"), body.get("reason") or ""
            if not isinstance(url, str) or not url.strip():
                raise ValueError("url should be an opening's address")
            if not isinstance(reason, str):
                raise ValueError("reason should be a word")
            if action == "undo":
                if not self.interested_again(url):  # (said, never silent: the page shows it)
                    return JSONResponse({"undone": False, "error": "There was nothing to undo: this opening isn't "
                                         "marked Not interested (any more). The list shows it as it is now."},
                                        status_code=409)
                return JSONResponse({"undone": True})
            self.not_interested(url, reason.strip().lower())
        except (KeyError, ValueError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True})

    async def search_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            auto = (await self._body(request)).get("auto") is True
        except ValueError as e:
            return self._bad(e)
        if auto and (not self.auto_search or self.applier.paused
                     or self.autopilot.on and not self.autopilot.why_not()):
            # (a page that asks by itself: only with the switch on, never while the queue is paused, and not while
            # autopilot searches for itself)
            return JSONResponse({"started": False})
        if self._search_task is None or self._search_task.done():
            self.search["by_autopilot"] = False
            self._search_task = asyncio.get_running_loop().create_task(self.find_jobs(auto=auto))
        return JSONResponse({"started": True})

    async def setup_done_view(self, request: Request) -> Response:
        """The setup window closed after saving: the openings found while the profile wasn't complete are ranked again
        from what was read of them, with no request. A search still under way does that as it ends (find_jobs)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        if self._search_task is None or self._search_task.done():
            with contextlib.suppress(OSError, ValueError):  # (a profile with a typo: said on the page)
                prof = config.Profile.load()
                before = self.indeed.items
                board = await asyncio.to_thread(
                    lambda: [{**i, "fit": score_listing(i, prof).to_dict()} for i in before])
                if self.indeed.items is before:  # (else: cleared, or given anew, meanwhile)
                    self.indeed.items = board
                if await self._rank_listings_again(prof, self.search.get("location")) and self.search.get("at"):
                    self._save_listings()
        return JSONResponse({"ok": True})

    def setup_due(self) -> bool:
        """Is a first setup under way whose consents (accounts, notices, cookies) the person hasn't passed yet? Nothing
        is queued until they have: each is on unless they turn it off, and setup is where they are told."""
        return SETUP_CONSENTS in self.setup_left

    async def setup_left_view(self, request: Request) -> Response:
        """How far a first setup has come, kept in desk.json: {} as its first screen is about to be saved (nothing
        happens for anyone past a first run), {"passed": n} for a screen passed, {"done": true} for Done."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            passed = body.get("passed")
            if passed is not None and not (type(passed) is int and passed in SETUP_SCREENS):
                raise ValueError("passed should be the number of a setup screen")
        except ValueError as e:
            return self._bad(e)
        self.refresh_settings()
        left = list(self.setup_left)
        if not left and passed is None and body.get("done") is not True and self._first_run(*self._profile()):
            left = list(SETUP_SCREENS)
        self.setup_left = [] if body.get("done") is True else [n for n in left if n != passed]
        if self.setup_left != left or left:
            self._save_settings_quietly()
        return JSONResponse({"setup_left": self.setup_left})

    async def setup_resume_view(self, request: Request) -> Response:
        """The resume the profile names, read again on this computer into the form's empty boxes ({form}, as the page
        has it): as profile_read_view answers. Nothing is saved."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            resume = profile_setup.form_of(config.Profile.load())["resume"]
            if not resume["found"]:
                raise ValueError("Your resume's file isn't there any more. Pick it again.")
            out = await asyncio.to_thread(profile_setup.read_here, Path(resume["path"]), body.get("form"))
        except (ValueError, OSError) as e:  # (an OSError's words would name the file)
            return self._bad(e if isinstance(e, ValueError) else ValueError(resume_local.UNREADABLE))
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def _rank_listings_again(self, prof: config.Profile, location: str | None) -> bool:
        """The openings listed, ranked again (rank_again) in a thread: a long list takes seconds, and the page and the
        jobs being filled go on meanwhile. Whether it was kept: not where a search began or the openings were cleared
        meanwhile (what they list is newer), and ranked once more where the list or the profile changed otherwise."""
        searches, task = self._searches, self._search_task
        for _ in range(3):
            before = self.listings
            ranked = await asyncio.to_thread(rank_again, prof, before, location)
            if searches != self._searches or self._search_task is not task:
                return False
            if self.listings is not before:
                continue
            self.listings = ranked
            now = config.Profile.load()
            if now.made_from == prof.made_from:
                return True
            prof = now
        return True

    async def search_stop_view(self, request: Request) -> Response:
        """Stop search: the search under way ends, and the openings found before it stay."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        return JSONResponse({"stopped": await self.stop_search()})

    async def stop_search(self) -> bool:
        """The search under way, if any, stopped (find_jobs says so in self.search). Whether one was."""
        task = self._search_task
        if task is None or task.done():
            return False
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
        return True

    async def apply_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            urls, job_ids = body.get("urls") or [], body.get("job_ids") or []
            # lists of addresses and of whole numbers: "13" is no list of jobs (read letter by
            # letter it was jobs 1 and 3), nor is true a job's number
            if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
                raise ValueError("urls should be a list of web addresses")
            if (not isinstance(job_ids, list)
                    or not all(isinstance(j, int) and not isinstance(j, bool) for j in job_ids)):
                raise ValueError("job_ids should be a list of job numbers")
        except ValueError as e:
            return self._bad(e)
        self.refresh_settings()  # (setup finished on another open desk)
        # (nor for a first run that never saved a screen, so has no mark: it hasn't been asked either)
        if self.setup_due() or self._first_run(*self._profile()):
            return JSONResponse({"error": SETUP_FIRST, "setup": True}, status_code=409)
        # (the job sites' passwords these need, made before they're queued: none stops at a sign-in for want of one)
        no_password = await self.ready_passwords(urls, job_ids)
        # (never Submit for me while troubleshooting: a job queued now could go once it's off)
        notes: dict[str, Any] = {}
        try:
            queued, refused = self.apply(urls=urls, job_ids=job_ids,
                                         submit=body.get("submit") is True and not self.troubleshoot,
                                         notes=notes)
        except SettingsUnread as e:
            return JSONResponse({"error": str(e)}, status_code=503)
        return JSONResponse({"queued": queued, "already_applied": refused,
                             **({"indeed": notes["indeed"],
                                 "indeed_said": "Openings tagged On Indeed are yours to open and apply to on Indeed: "
                                                "the desk doesn't fill or send them."} if notes.get("indeed") else {}),
                             **({"not_interested": notes["not_interested"]} if notes.get("not_interested") else {}),
                             **({"ordered": True} if notes.get("ordered") else {}),
                             **({"password_problem": no_password} if no_password else {})})

    async def pick_view(self, request: Request) -> Response:
        """The best openings for the person's own batch: {"n": 10} (null for all) answers their addresses in the order
        autopilot would take them (picks.for_autopilot: what it leaves out is left out, but no limit of the day's or an
        employer's week holds), among "only" where the page names the ones it shows. It only reads: nothing is ticked,
        queued or saved, and Apply stays the person's press. With it, the minutes a pass at a job has taken lately
        (null with too few to say) and the jobs filled at once, for the page's "about N minutes"."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            n, only = body.get("n"), body.get("only")
            if n is not None and not (type(n) is int and n > 0):
                raise ValueError("n should be a number above 0, or null for all")
            if only is not None and not (isinstance(only, list) and all(isinstance(u, str) for u in only)):
                raise ValueError("only should be a list of web addresses")
        except ValueError as e:
            return self._bad(e)
        state = self.state()
        if state.get("tracker_problem"):  # (without it the person's own jobs look like new openings)
            return self._bad(ValueError("The desk's job list can't be read just now. Try again in a moment."))
        rows = state["listings"]
        no_limit = len(rows) + 1
        rules = picks.Rules(room=no_limit, per_employer=no_limit, walled_most=no_limit,
                            **self.autopilot.judged(rows, self.srv.tracker()))
        chosen, _ = picks.for_autopilot(rows, state["settings"], state["profile"]["degree"], rules)
        shown = None if only is None else set(only)
        urls = [r["url"] for r in chosen if shown is None or r["url"] in shown]
        return JSONResponse({"urls": urls[:n], "minutes_each": history.pass_minutes(history.read(), time.time()),
                             "at_once": self.applier.at_once()}, headers={"Cache-Control": "no-store"})

    async def preflight_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            urls = body.get("urls") or []
            if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
                raise ValueError("urls should be a list of web addresses")
        except ValueError as e:
            return self._bad(e)
        lines = self.preflight(urls)
        return JSONResponse({"lines": lines, "questions": self.questions_left(),
                             "no_resume": NO_RESUME if NO_RESUME in lines else ""})

    async def answer_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            job_id, answers = body.get("job_id"), body.get("answers") or []
            if not isinstance(job_id, int) or isinstance(job_id, bool):
                raise ValueError("job_id should be a job number")
            if not isinstance(answers, list) or not all(isinstance(a, dict) for a in answers):
                raise ValueError("answers should be a list of questions and answers")
            self.applier.touched(job_id)  # (the person's own press: counted for the history's baseline)
            self.applier.attended(job_id)
            await self.applier.hear(job_id)
            note = self.answer(job_id, answers)
        except (KeyError, ValueError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True, "note": note, "carried": self.last_carried})

    async def job_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        job_id, action = request.path_params["job_id"], request.path_params["action"]
        a = self.applier
        if job_id >= 2 ** 63:  # past what the tracker can hold: no such job
            return JSONResponse({"error": f"No job with id {job_id}"}, status_code=404)
        try:
            if action in _STARTS:  # (refused before anything is done: a round's tab isn't even brought up)
                a.refuse_while_updating()
            known = job_id in a.runs
            a.attended(job_id)  # (any press on its card starts a taken job's days again)
            if action in _TOUCHES:  # (the person's own press: counted for the history's baseline, before the press
                a.touched(job_id)  # writes the job's line, so the line carries it)
            if action == "resume":
                await a.hear(job_id)
                await a.corrections(job_id)  # (what they changed in the browser, offered to remember: before the pass)
                a.resume(job_id)
            elif action == "carry_same":  # "Carry on those too": each as its own Carry on would
                for other in self._same_box(job_id):
                    a.attended(other)
                    a.touched(other)
                    await a.hear(other)
                    await a.corrections(other)
                    a.resume(other)
                self.agreed_terms.pop(job_id, None)
            elif action == "remember":  # Yes or No to an offer to remember a fix made in the browser
                return await self._remember_fix(job_id, await self._body(request))
            elif action == "mail_from":  # "It came from ...": where the emailed code's mail came from, as they saw
                said = (await self._body(request)).get("domain")
                return JSONResponse({"ok": True, "note": a.name_mail_domain(job_id, str(said or ""))})
            elif action == "mail_forget":  # "Remove" beside a domain they named
                said = (await self._body(request)).get("domain")
                return JSONResponse({"ok": True, "note": a.forget_mail_domain(job_id, str(said or ""))})
            elif action == "retry":  # Try now, on a job waiting to be tried again after the site's error
                a.retry_now(job_id)
            elif action == "later":
                a.later(job_id)
            elif action == "skip":
                await a.skip(job_id)
            elif action == "unskip":  # Undo on a skipped job
                await a.unskip(job_id)
            elif action == "submit":
                await a.hear(job_id)
                # ("send_next": Submit, and send the next ones for me, on the first application autopilot filled)
                if await request.body() and (await self._body(request)).get("send_next") is True:
                    self._send_next(job_id)
                else:
                    a.submit_now(job_id)
            elif action == "show":
                if not await a.focus(job_id):
                    # (tab_closed: the page says it with the name of that card's own button that opens it again;
                    # an older page says this sentence)
                    return JSONResponse({"error": "Its tab is closed. Press Carry on to open it again.",
                                         "tab_closed": True}, status_code=409)
            elif action == "round":  # the desk's Bot checks round: this check's tab up, nothing started over it
                if not await a.focus(job_id):
                    return JSONResponse({"error": "Its tab is closed. Press Carry on to open it again."},
                                        status_code=409)
                a.start_round(job_id)
            elif action == "round_end":
                a.end_round()
            elif action == "usual_resume":
                a.use_usual_resume(job_id)
            elif action in ("letter_ok", "letters_off"):
                # Use it, on the first cover letter's card (the rest go in without asking), or Turn cover letters off:
                # kept in desk.json whatever comes after (the job queued again may be refused: marked Not interested)
                try:
                    (a.approve_letter if action == "letter_ok" else a.letters_off_for)(job_id)
                finally:
                    self._save_settings(pressed=("cover_letters", "cover_letters_approved"))
            elif action == "apply_anyway":  # a job that may be one begun or applied to on another site: it isn't
                a.apply_anyway(job_id)
            elif action == "applied":
                self.srv.tracker().update(job_id, status="applied", note=never_reached.MARKED)
                a.mark_applied(job_id)
            elif action in ("apply_again", "went_in"):  # one that may never have reached the employer
                self._settle_unsent(job_id, again=action == "apply_again")
            elif action == "report":  # a scrubbed report to file on GitHub: shown first, filed by the person
                job = self.srv.tracker().get(job_id)
                if job is None:
                    raise KeyError(f"No job with id {job_id}")
                anonymous = False  # (the page's box for a report that doesn't say which job it was)
                with contextlib.suppress(ValueError):
                    anonymous = (await self._body(request)).get("anonymous") is True
                run = a.runs.get(job_id)  # (and what the desk's history keeps out of a line on it, the report too)
                hide = await asyncio.to_thread(Applier._report_hidden, run) if run is not None else set()
                # (and every employer the tracker's jobs name: an anonymous report names none but as "another employer")
                return JSONResponse(await asyncio.to_thread(report.build, job, run, anonymous=anonymous, hide=hide,
                                                            employers=self.srv.tracker().companies()))
            else:
                return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        except (KeyError, ValueError) as e:
            return self._bad(e)
        if action in _TOUCHES and not known:
            a.touched(job_id)  # (a job with no run until this press, a Skip say: counted now it has one)
        return JSONResponse({"ok": True})

    def attention(self) -> dict[str, float]:
        """The person's own middle seconds for each kind of stop (history.attention), for Home's minutes: read again
        only when the history file has changed."""
        size = history.size()
        if self._attention is None or self._attention[0] != size:
            self._attention = (size, history.attention(history.read(), time.time()) if any(size) else {})
        return self._attention[1]

    def day_line(self) -> str:
        """The words the phone's daily summary would send now, made again when a job's state changes, or after
        DAY_LINE_KEPT seconds: the page asks for its state every second or two."""
        of = [(r.job_id, r.status, r.need, r.code) for r in self.applier.runs.values()]
        if self._day[0] != of or not 0 <= time.time() - self._day[1] < DAY_LINE_KEPT:
            self._day = (of, time.time(), self.phone.summary(time.time()))
        return self._day[2]

    def never_reached(self, t: Any) -> list[dict[str, Any]]:
        """The applications that may never have reached the employer (never_reached.py), for Home: looked for in
        what this computer kept once, as the fault was an earlier version's, and while there are any, again whenever
        something was noted on a job or a pass ended: one goes once it's settled, skipped, filled for real (its card's
        Carry on), or an email of the employer's is logged for it."""
        try:
            if self._unsent is None or self._unsent:
                noted = t.last_event(), *history.size()
                if self._unsent is None or noted != self._unsent_as_of:
                    self._unsent, self._unsent_as_of = never_reached.found(t), noted
            if self._unsent:
                still = {j["id"] for j in t.sent_unheard()}
                self._unsent = [j for j in self._unsent if j["job_id"] in still]
            return self._unsent
        except Exception:  # (a tracker or a file that can't be read just now: the page goes on without it)
            return []

    def _settle_unsent(self, job_id: int, again: bool) -> None:
        """The person's answer about one of those: Apply again (`again`: back in the queue, filled afresh up to its
        review page, for their own Submit), or It went in (applied, and never named again). No other job: one sent
        where applications are is never queued again."""
        t = self.srv.tracker()
        if job_id not in {j["job_id"] for j in self.never_reached(t)}:
            raise ValueError("That application isn't one that may not have gone in.")
        if again:
            self.applier.begin_again(job_id)
        else:
            t.update(job_id, status="applied", note=never_reached.WENT_IN)
            self.applier.mark_applied(job_id)
        self._unsent = [j for j in self._unsent or [] if j["job_id"] != job_id]

    def _send_next(self, job_id: int) -> None:
        """"Submit, and send the next ones for me": the person looked at an application autopilot filled, and sends it
        themselves. Only for a job autopilot took, waiting on its review page, with autopilot on. Their Submit goes
        first, with every refusal it has; then "Submit for me" is on, the first one is checked, and autopilot's jobs
        not yet at their review page may be sent. Those already waiting there stay the person's."""
        a = self.applier
        run = a.runs[job_id]
        if not self.autopilot.on:
            raise ValueError("Autopilot is off. Press Submit to send this one.")
        if self.autopilot.in_practice():
            raise ValueError("Practice mode is on, so autopilot sends nothing.")
        if run.by != "autopilot":
            raise ValueError("Autopilot didn't pick this one. Press Submit to send it.")
        if not (run.status == "ready" or run.status == "needs_you" and run.need == "captcha"):
            raise ValueError("It isn't waiting on its review page. Press Submit there once it is.")
        if run.at_a_step():
            raise ValueError("It waits on a step whose button may or may not send it, so it can't be the first one you "
                             "check. Press Submit to go on with this one.")
        a.submit_now(job_id)
        a.auto_submit = True
        self.autopilot.check(job_id)
        a.send_the_next(job_id)
        self._save_settings(pressed=("auto_submit", "autopilot_checked"))

    async def _remember_fix(self, job_id: int, body: dict[str, Any]) -> Response:
        """Yes or No to an offer on a job's card to remember an answer the person fixed in the desk's browser
        (Applier.corrections). Only Yes keeps it, as an answer given on a card with Remember ticked (the same rules:
        answer_to_remember), and the log says which question (never the value)."""
        run = self.applier.runs.get(job_id)
        if run is not None and run.status in OFFERS_GONE:  # (it went in, was skipped or failed: its offers went too)
            run.remember_offers = []
        offer, keep = body.get("offer"), body.get("keep")
        found = next((o for o in run.remember_offers if o.get("id") == offer), None) \
            if run is not None and isinstance(offer, int) and not isinstance(offer, bool) else None
        if run is None or found is None or not isinstance(keep, bool):
            raise ValueError("That offer is gone.")
        run.remember_offers = [o for o in run.remember_offers if o is not found]  # (taken off, Yes or No)
        self.applier.touched(job_id)  # (the person's own press, Yes or No: counted for the history's baseline)
        if not keep:
            return JSONResponse({"ok": True, "carried": []})
        label, value = str(found["label"]), found["value"]
        kept = autofill.answer_to_remember(label, value, run.company)
        if kept is None:
            raise ValueError("That answer names this employer, so it isn't remembered.")
        try:
            config.save_answer(label, kept, run.company)
        except (ValueError, OSError) as e:
            return self._bad(ValueError(f"Couldn't remember it ({e})"))
        self.applier._log(run, f"you said to remember your answer to \u201c{label}\u201d")
        return JSONResponse({"ok": True, "carried": self.carry_on_answered()})

    async def status_view(self, request: Request) -> Response:
        """An application's Change status, on the Applications page (the design's C8): one of MARKED_STATUSES, for a
        job the tracker holds as sent or further along (one of MARKED_STATUSES too; not one filled and never sent,
        ready_to_submit) alone, written to the tracker as the person's own. Only the tracker's status changes: nothing
        is filled, pressed or sent. Anything else is a 400."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        job_id = request.path_params["job_id"]
        try:
            status = (await self._body(request)).get("status")
            if not isinstance(status, str) or status not in MARKED_STATUSES:
                raise ValueError(f"The status should be one of {', '.join(MARKED_STATUSES)}.")
            t = self.srv.tracker()
            job = t.get(job_id, with_description=False) if job_id < 2 ** 63 else None
            if job is not None and job.get("status") == "ready_to_submit":
                # (filled, never sent: marked applied it would have a time it went in, its card waiting for Submit)
                raise ValueError(NOT_SENT_YET)
            if job is None or job.get("status") not in MARKED_STATUSES:  # (sent, or further along)
                raise ValueError("That job isn't one of your applications.")
            t.update(job_id, status=status, note="set on the Job Desk")
        except (KeyError, ValueError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True, "status": status})

    async def letter_view(self, request: Request) -> Response:
        """The cover letter the desk wrote for a job (its card's Cover letter), from the job's folder: a PDF there
        alone, behind the page's key like the rest."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        job_id = request.path_params["job_id"]
        job = self.srv.tracker().get(job_id, with_description=False) if job_id < 2 ** 63 else None
        found = autofill.tailored_document(job, "cover_letter") if job else None
        if (job is None or found is None or Path(found).suffix.lower() != ".pdf"
                or Path(found).parent != Path(job["folder"])):
            return JSONResponse({"error": "No cover letter is in this job's folder."}, status_code=404)
        self.applier.attended(job_id)
        return FileResponse(found, media_type="application/pdf", headers={"Cache-Control": "no-store"})

    async def picture_view(self, request: Request) -> Response:
        """See what was sent: the picture of the page taken just before Submit was pressed (before-submit.jpg), of this
        job alone, from the folder the tracker names for it (the address says only the job's number). It may show an ID
        number, so it is given behind the page's key, only on a desk run on its own (as a saved password is), never
        kept by a browser, and never in the state, a log, a report or a tool's answer. 404, with why in words, where
        there is none to show."""
        if not self._allowed(request, api=True):
            answer = self._forbidden()
        elif not self.standalone:
            answer = JSONResponse({"error": PICTURE_ON_ITS_OWN}, status_code=409)
        else:
            picture, said = await asyncio.to_thread(sent_picture, self.srv.tracker(), request.path_params["job_id"])
            answer = JSONResponse({"error": said}, status_code=404) if picture is None else Response(
                picture, media_type="image/jpeg", headers={"X-Sent-By": said})
        answer.headers["Cache-Control"] = "no-store"
        return answer

    async def handoff_view(self, request: Request) -> Response:
        """Your details to copy (a stopped job's card, for applying in the person's own browser): the profile's own
        details, its jobs and schools as written, and what went into this application, as rows to copy. Asked by the
        page alone when the person opens the panel, never part of /api/state; never a password, an ID number, an
        emailed code or a security answer."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        job_id = request.path_params["job_id"]
        run = self.applier.runs.get(job_id) if job_id < 2 ** 63 else None
        if run is None:
            return JSONResponse({"error": "That job isn't one of the desk's applications."}, status_code=404)
        self.applier.attended(job_id)
        prof = await asyncio.to_thread(config.Profile.load)
        return JSONResponse(handoff_details(prof, run), headers={"Cache-Control": "no-store"})

    async def queue_view(self, request: Request) -> Response:
        """Pause queue / Resume queue: the job under way finishes its pass, and no other starts while paused. Clear the
        queue: the jobs never begun are taken out (Applier.clear_queue), back in the openings."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        if action == "clear":
            return JSONResponse({"cleared": len(self.applier.clear_queue()), "paused": self.applier.paused})
        if action not in ("pause", "resume"):
            return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        # (while an update holds the applier, its record says whether the queue was paused before it: kept true by
        # refusing a press that would change that, as a Submit is refused then)
        try:
            self.applier.refuse_while_updating()
        except ValueError as e:
            return self._bad(e)
        (self.applier.pause_queue if action == "pause" else self.applier.resume_queue)()
        return JSONResponse({"paused": self.applier.paused})

    async def autopilot_view(self, request: Request) -> Response:
        """Autopilot's state with the last pass's left-out openings; POST {"run": true} begins a pass now, where
        nothing stands in its way (never more than the day's room)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        started = False
        if request.method == "POST":
            try:
                body = await self._body(request)
            except ValueError as e:
                return self._bad(e)
            if body.get("run") is True:
                started = self.autopilot.run_now()
        return JSONResponse({**self.autopilot.state(), "skipped": self.autopilot.skipped(), "started": started},
                            headers={"Cache-Control": "no-store"})

    async def notes_view(self, request: Request) -> Response:
        """The notes the desk took on its stops (report.take_note): shown as the one issue they'd
        make, filed on GitHub by the person, then cleared."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        if action == "show":
            return JSONResponse(await asyncio.to_thread(report.notes))
        if action != "clear":
            return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        try:
            ids = (await self._body(request)).get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise ValueError("ids should be a list of the notes shown")
        except ValueError as e:
            return self._bad(e)
        return JSONResponse({"cleared": report.clear_notes(ids)})

    async def settings_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
        except ValueError as e:
            return self._bad(e)
        at_once = body.get("jobs_at_once")
        if "jobs_at_once" in body and not (type(at_once) is int and 1 <= at_once <= config.JOBS_AT_ONCE_MAX):
            return self._bad(ValueError(f"jobs_at_once should be a number from 1 to {config.JOBS_AT_ONCE_MAX}"))
        if "min_pay" in body and body["min_pay"] is not None and _min_pay(body["min_pay"]) is None:
            return self._bad(ValueError("min_pay should be a yearly figure in dollars, or null for any pay"))
        if "posted_within" in body and body["posted_within"] not in (None, *POSTED_WITHIN):
            return self._bad(ValueError("posted_within should be 7, 14, 30 or null for any day"))
        if "within_miles" in body and body["within_miles"] not in (None, *WITHIN_MILES):
            return self._bad(ValueError(f"within_miles should be {', '.join(map(str, WITHIN_MILES))} or null for any "
                                        "distance"))
        for name, choices in CHIP_FILTERS.items():
            if name in body and body[name] is not None and _chips(name, body[name]) is None:
                return self._bad(ValueError(f"{name} should be a list of some of {', '.join(choices)} "
                                            "(an empty list, or null, for none)" if choices else
                                            f"{name} should be a list of job systems' keys, such as workday or "
                                            "oracle_hcm (an empty list, or null, for none)"))
        if "companies" in body and _companies(body["companies"]) is None:
            return self._bad(ValueError(f"companies should be a list of up to {COMPANIES_MOST} company names, each up "
                                        f"to {COMPANY_LONGEST} characters (an empty list, or null, for every company)"))
        if "makes_passwords" in body and not isinstance(body["makes_passwords"], bool):
            return self._bad(ValueError("makes_passwords should be true or false"))
        for name in autopilot.SETTINGS:
            if name in body and (problem := autopilot.setting_problem(name, body[name])):
                return self._bad(ValueError(problem))
        self.refresh_settings()  # (another desk's switches first: what this page sends goes over them)
        self._settings_damaged = False  # (they are at their switches now: said until then)
        # (starting at sign-in is the computer's own setting, not desk.json's: startup.py)
        if "start_at_sign_in" in body:
            if not isinstance(body["start_at_sign_in"], bool):
                return self._bad(ValueError("start_at_sign_in should be true or false"))
            try:
                startup.set_on(body["start_at_sign_in"])
            except ValueError as e:
                return self._bad(e)
            except OSError as e:
                return self._bad(ValueError(f"Windows didn't let the desk change that ({_first_line(e)})."))
        dropped = self.autopilot.change(body)
        if "makes_passwords" in body:  # (the person's answer on the page, never Claude's)
            self.makes_passwords = body["makes_passwords"]
        for name in CHIP_FILTERS:
            if name in body:
                self.chips[name] = _chips(name, body[name]) or []
        if "companies" in body:
            self.companies = _companies(body["companies"]) or []
        if "min_pay" in body:
            self.min_pay = _min_pay(body["min_pay"])
        if "posted_within" in body:
            self.posted_within = body["posted_within"]
        if "within_miles" in body:
            self.within_miles = body["within_miles"]
        if "jobs_at_once" in body:
            self.applier.jobs_at_once = at_once
            written = _profile_jobs_at_once()  # (as profile.yaml has it now: a later change there is the newer choice)
            self._at_once_profile = self._at_once_profile if written is _UNREAD else written
            self.applier.wake()  # (more at once: the next job begins now)
        if "auto_submit" in body:
            self.applier.auto_submit = body["auto_submit"] is True  # not "false", which bool() calls true
        if "tailor_resumes" in body:
            self.applier.set_tailor(body["tailor_resumes"] is True)
        if "cover_letters" in body:
            self.applier.set_letters(body["cover_letters"] is True)
        # the two employer switches are one or the other: either turned on turns the other off
        if "handled_only" in body:
            self.handled_only = body["handled_only"] is True
            self.troubleshoot = self.troubleshoot and not self.handled_only
        if "auto_search" in body:
            self.auto_search = body["auto_search"] is True
        if "dont_wait" in body:
            self.applier.set_dont_wait(body["dont_wait"] is True)
        if "learn_from_me" in body:
            self.applier.set_learn_from_me(body["learn_from_me"] is True)
        if "suggest_similar" in body:
            self.applier.set_suggest_similar(body["suggest_similar"] is True)
        if "troubleshoot" in body:
            was, self.troubleshoot = self.troubleshoot, body["troubleshoot"] is True
            self.handled_only = self.handled_only and not self.troubleshoot
            if was != self.troubleshoot:
                # the openings found one way aren't the other's (troubleshooting's: every list's employers, HR jobs):
                # cleared, for Find jobs to search again, so none is applied to by mistake
                self._forget_openings()
        self.applier.hold_submits = self.troubleshoot
        if any(k in body for k in ("auto_submit", "tailor_resumes", "cover_letters", "handled_only", "troubleshoot",
                                   "auto_search", "dont_wait", "learn_from_me", "suggest_similar", "jobs_at_once",
                                   "min_pay", "posted_within", "within_miles", "companies", *CHIP_FILTERS,
                                   "makes_passwords", *autopilot.SETTINGS)):
            self._save_settings(pressed=body)
        return JSONResponse({"auto_submit": self.applier.auto_submit, "tailor_resumes": self.applier.tailoring_on(),
                             "cover_letters": self.applier.letters,
                             "handled_only": self.handled_only, "troubleshoot": self.troubleshoot,
                             "min_pay": self.min_pay, "posted_within": self.posted_within,
                             "within_miles": self.within_miles, **self.chips, "companies": self.companies,
                             "auto_search": self.auto_search, "dont_wait": self.applier.dont_wait,
                             "learn_from_me": self.applier.learn_from_me,
                             "suggest_similar": self.applier.suggest_similar,
                             "jobs_at_once": self.applier.at_once(), **self.autopilot.saved(),
                             "makes_passwords": self.makes_passwords is True,
                             **({"autopilot_dropped": dropped} if dropped else {})})

    def _forget_openings(self) -> None:
        """The openings found so far cleared, for Find jobs to search again (where or how it searches changed). A
        search under way keeps none of what it finds, and the next Find jobs starts a new one."""
        self._searches += 1
        if self._search_task is not None and not self._search_task.done():
            self._left_searches.add(self._search_task)
            self._search_task.add_done_callback(self._left_searches.discard)
        self._search_task = None
        self.listings = []
        self.indeed.clear()
        self.search.update(status="idle", at=None, auto=False, stopped=None)
        with contextlib.suppress(OSError):
            _recommendations_path().unlink()

    async def area_view(self, request: Request) -> Response:
        """What and where Find jobs searches (the What and where to search window): the job titles, the titles to
        leave out, the places, and the plugin's employer lists. The openings found for others are cleared, for Find
        jobs to search again."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            places, lists, titles = body.get("places"), body.get("lists"), body.get("titles")
            avoid, kinds = body.get("avoid_titles"), body.get("kinds")
            for value, what in ((places, "places"), (lists, "lists"), (titles, "titles"), (avoid, "avoid_titles"),
                                (kinds, "kinds")):
                if value is not None and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
                    raise ValueError(f"{what} should be a list of words")
            area = set_search_area(places=places, lists=lists, titles=titles, avoid_titles=avoid, kinds=kinds)
        except ValueError as e:
            return self._bad(e)
        self._forget_openings()
        return JSONResponse(area)

    async def employers_view(self, request: Request) -> Response:
        """Add an employer by a pasted link (employers.add: one test search on its site, then the person's own
        employer list), or take one the desk added out. Nothing is cleared: Find jobs searches the employer from its
        next search."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        try:
            body = await self._body(request)
        except ValueError as e:
            return self._bad(e)
        if action == "remove":
            try:
                name = body.get("name")
                if not isinstance(name, str):
                    raise ValueError("Pick an employer to remove.")
                employers.remove(name)
            except ValueError as e:
                return self._bad(e)
            return JSONResponse({"area": search_area()})
        if action != "add":
            return JSONResponse({"error": "unknown"}, status_code=404)
        link, name = body.get("link"), body.get("name", "")
        if not isinstance(link, str) or not link.strip() or not isinstance(name, str):
            return JSONResponse({"error": "Paste a link first."}, status_code=400)
        if self._adding_employer:
            return JSONResponse({"error": "Adding another employer: wait for it to finish."}, status_code=409)
        self._adding_employer = True
        try:
            done = await employers.add(link, name)
        except employers.CantSearch as e:
            return JSONResponse({"error": str(e), "paste": e.paste}, status_code=400)
        except OSError:  # (the list couldn't be written)
            return JSONResponse({"error": employers.MESSAGES["unwritable"], "paste": False}, status_code=400)
        finally:
            self._adding_employer = False
        if "ask_name" in done:
            return JSONResponse({"ask_name": True})
        return JSONResponse({"added": done["added"], "area": search_area()})

    # ------------------------------------------------------------- Set up your profile (profile_setup.py)
    # (the form's values and the resume pass between the page and profile_setup alone: never in the page's state, a
    # log or a problem report)
    async def profile_form_view(self, request: Request) -> Response:
        """The Set up your profile window's form as the profile fills it, and whether a saved API key can read the
        resume for it (never the key)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            config.ensure_home()  # (the template first, when there's no profile: the form's version is the file's)
            prof = config.Profile.load()
            form = profile_setup.form_of(prof)
        except (ValueError, OSError) as e:  # (a profile.yaml with a typo: said in the window)
            return self._bad(e)
        form["resume"].update(can_make=False, made=False)
        with contextlib.suppress(ValueError, OSError):  # (whose it is can't be told just now: none is offered)
            form["resume"].update(can_make=self.can_make_resume(prof), made=render.made_current(prof))
        # (the answer kept to "Are you 16 or older?": "Under 16" and "16 or 17" are one profile answer, told apart so)
        bank = {q["id"]: q for q in config.question_bank()}
        # (what the profile has a line for already, a start date or moving, isn't asked again: its line comes first when
        # a form is filled. The screen's other questions no line answers)
        said = {i for i in config.SETUP_BASIC_OTHER if bank[i]["answer"] in (None, "")
                and autofill.profile_answers_it(prof, bank[i])}
        form["basic"] = [i for i in config.SETUP_BASIC if i not in said]
        form["basic_other"] = [i for i in config.SETUP_BASIC_OTHER if i not in said]
        # (their words from here, not from the state: the state may have been read before the age was saved, and leaves
        # out what isn't asked of an adult)
        shown = {*config.SETUP_BASIC, *config.SETUP_BASIC_OTHER}
        form["basic_asks"] = {i: q["ask"] for i, q in bank.items() if i in shown}
        form["basic_choices"] = {i: q.get("choices") or [] for i, q in bank.items() if i in shown}
        form["age_16"] = next((a.get("answer") for a in config.saved_answers() if a.get("bank") == "age_16"), None)
        return JSONResponse({"form": form, "can_read": letters.api_key() is not None,
                             "resume_most": profile_setup.RESUME_MOST}, headers={"Cache-Control": "no-store"})

    def _first_run(self, prof: config.Profile, problem: str | None = None) -> bool:
        """Nothing of the person's own in the profile and no setup done; never for a profile that doesn't read."""
        return self.setup_path is None and not problem and not prof.get("personal.first_name") \
            and not prof.get("personal.email")

    @staticmethod
    def _no_resume(prof: config.Profile) -> bool:
        """No resume named at all: none in the profile, or the template's own default line, untouched (a path that
        was written since, by the installer or the page, is a resume that was given)."""
        if not prof.get("documents.resume"):
            return True
        try:
            text = config.profile_path().read_text(encoding="utf-8")
        except OSError:
            return False
        # (a second person's folder from before the template named its own: the usual one's line is there untouched)
        lines = "|".join(re.escape(line) for line in (f"{config.USUAL_HOME}/resume.pdf",
                                                         config.template_resume(config.home())))
        return re.search(rf"^\s*resume:\s*(?:{lines})\s*(#.*)?$", text, re.M) is not None

    def _missing(self, prof: config.Profile) -> list[str]:
        """What the page's notices say the profile lacks: config's list, but for someone who set up for hourly work
        not the resume (optional there) nor visa sponsorship (not asked there: the desk asks when a form does)."""
        missing = prof.missing_required()
        if self.setup_path == "hourly":
            # (the resume is optional there: a resume never given isn't said, a file named and gone always is)
            missing = [m for m in missing if m != "work_authorization.requires_sponsorship"
                       and (self.resume_given or not m.startswith("documents.resume") or not self._no_resume(prof))]
        return missing

    def _can_make(self, prof: config.Profile) -> bool:
        """can_make_resume, False where whose the resume is can't be told just now."""
        with contextlib.suppress(ValueError, OSError):
            return self.can_make_resume(prof)
        return False

    def can_make_resume(self, prof: config.Profile) -> bool:
        """May the desk make a resume? Only where the person gave none: none named, the template's own line with no file
        there, or one the desk made (still its own, or gone). Never over a file of theirs, wherever it is."""
        named = prof.get("documents.resume")
        if not named or render.made_current(prof):
            return True
        path = config.expand(str(named).strip())
        if path is None or path.is_file():
            return False
        return path.parent == render.made_folder() or not self.resume_given and self._no_resume(prof)

    async def refresh_made_resume(self) -> None:
        """After a save on the page: the resume the desk made, made again from what was saved (or no longer named, with
        every job and school gone), so what the person sees is current. Each upload checks again (render.up_to_date),
        so a failure here holds nothing."""
        path = config.expand(str(config.Profile.load().get("documents.resume") or "").strip())
        if path is not None:
            with contextlib.suppress(render.StaleResume):
                await render.up_to_date(path)

    async def simple_resume_view(self, request: Request) -> Response:
        """A simple resume from what the person entered, for someone who has none. {} shows it ({html}, and `seen`,
        the mark of what was shown); {keep: seen} keeps it as their resume, only while it's still what they were
        shown. The words go to the page alone: never into the state, a log or an error."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            prof = config.Profile.load()
            theirs = JSONResponse({"error": "You already have a resume, so the desk won't make one over it."},
                                  status_code=409)
            if not self.can_make_resume(prof):
                return theirs
            page = render.simple_resume_html(prof)
            if not page:
                return self._bad(ValueError("Add a job or a school first."))
            seen = hashlib.sha256(page.encode("utf-8")).hexdigest()
            if "keep" not in body:
                return JSONResponse({"html": page, "seen": seen}, headers={"Cache-Control": "no-store"})
            changed = JSONResponse({"error": "What you entered changed. Look it over again.", "changed": True},
                                   status_code=409)
            if body["keep"] != seen:
                return changed
            if await render.make_resume(prof, page) is None:  # (saved meanwhile: theirs, or other jobs and schools)
                return changed if self.can_make_resume(config.Profile.load()) else theirs
            carried = self.carry_on_answered()
        except ValueError as e:
            return self._bad(e)
        except Exception as e:
            logging.getLogger(__name__).warning("couldn't make the simple resume (%s)", type(e).__name__)
            return JSONResponse({"error": "The desk couldn't make the resume just now. Try again."}, status_code=500)
        return JSONResponse({"ok": True, "carried": carried})

    async def setup_town_view(self, request: Request) -> Response:
        """The setup's Where screen asks about the town the person typed ({town}, a few words): the same reading the
        save makes (places.read_place), with which of the plugin's lists cover it. Nothing is written."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
        except ValueError as e:
            return self._bad(e)
        town = body.get("town")
        if not isinstance(town, str):
            return self._bad(ValueError("Type your town and state, like Chandler, AZ."))
        return JSONResponse(places.read_place(town[:places.READ_MOST]))

    async def profile_resume_view(self, request: Request) -> Response:
        """The resume picked in the window ({name, data: its bytes in base64}), saved as ~/.job-apply/resume.pdf (or
        .docx), documents.resume set to it, and read on this computer into the form's empty boxes ({form}, as the page
        has it): "read" as profile_read_view answers, or "read_problem" where it can't be read (the file is still
        saved)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            saved, version = await asyncio.to_thread(profile_setup.save_resume_for, body.get("form"),
                                                     body.get("name"), body.get("data"))
        except (ValueError, OSError) as e:
            return self._bad(e)
        self.resume_given = True
        self._save_settings_quietly()
        # (and the profile's version, for the window's form to go on from: the one it had where the profile was
        # changed since it was made, so that its next save is refused as any stale one is)
        out: dict[str, Any] = {"resume": {"path": str(saved), "found": True,
                                          "file": profile_setup.file_said(saved)}, "version": version,
                               "carried": self.carry_on_answered()}  # (the jobs that stopped for want of it)
        try:
            out["read"] = await asyncio.to_thread(profile_setup.read_here, saved, body.get("form"))
        except (ValueError, OSError) as e:  # (resume_local's own words; an OSError's would name the file alone)
            out["read_problem"] = str(e) if isinstance(e, ValueError) else resume_local.UNREADABLE
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def profile_read_view(self, request: Request) -> Response:
        """Read my resume: Claude's reading of it (with the saved API key) put into the form's empty boxes ({form}, as
        the page has it), and which boxes it filled."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            out = await profile_setup.read_resume(body.get("form"))
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def profile_save_view(self, request: Request) -> Response:
        """The window's form saved to profile.yaml: only what it changed, every other line and comment kept."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            form = body.get("form")
            if isinstance(form, dict) and isinstance(body.get("town"), str):
                # (the town as typed, read first, before anything is written: its city, state and ZIP code)
                read = places.read_place(body["town"])
                if not read["ok"]:
                    return JSONResponse({"error": read["message"], "step": 2, "where": True}, status_code=400)
                personal = dict(form.get("personal") or {})
                personal.update(city=read["city"], state=read["state"])
                if read["zip"]:
                    personal["postal_code"] = read["zip"]
                form = {**form, "personal": personal}
            out = await asyncio.to_thread(profile_setup.save_form, form)
            if isinstance(body.get("age_bracket"), str) and body["age_bracket"] in config.AGE_BANK:
                # (the bracket picked here; an answers file that can't be read keeps the rest of the save: the age
                # questions are then asked on a form, and the Your answers page says the file's trouble)
                with contextlib.suppress(ValueError, OSError):
                    await asyncio.to_thread(config.save_age_answers, body["age_bracket"])
            if body.get("path") in SETUP_PATHS:  # (the kind of work the first-run setup was done for)
                self.setup_path = body["path"]
                self._save_settings_quietly()
        except profile_setup.FormError as e:  # (with the window's step it's on, for the page to go back to)
            return JSONResponse({"error": str(e), "step": e.step, "box": e.box}, status_code=400)
        except (ValueError, OSError) as e:
            return self._bad(e)
        saved = profile_setup.but_resume(out.get("version"))
        await self.refresh_made_resume()  # (made from the jobs, schools and contact details just changed)
        # (its new name in the profile, after the person's changed, is no change of anyone else's; anything else that
        # changed while it was made is, and the window's next save is refused for it as ever)
        version = profile_setup.profile_version()
        if saved is not None and profile_setup.but_resume(version) == saved:
            out["version"] = version
        return JSONResponse(out)

    # ------------------------------------------------------------- Settings (Version D)
    async def profile_settings_view(self, request: Request) -> Response:
        """One of the profile's settings changed on the Settings page ({key, value}): only a key of PROFILE_SETTINGS,
        to a value it takes (profile_setting_problem), written to profile.yaml's settings with config.set_setting
        (every other line and comment kept). The settings as they now stand."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            key, value = body.get("key"), body.get("value")
            if not isinstance(key, str) or key not in PROFILE_SETTINGS:
                raise ValueError("That setting can't be changed here.")
            wrong = profile_setting_problem(key, value)
            if wrong:
                raise ValueError(wrong)
            if not config.profile_path().exists():
                raise ValueError("Set up your profile first.")
            await asyncio.to_thread(config.set_setting, key, profile_setting_value(key, value))
            if key == "data_updates":  # (off: the pack is deleted and the lists that came with this version are used)
                if value is True:
                    self.datapack.due_now()
                else:
                    self.datapack.remove()  # (on the loop, never between an install's steps: _look has no await there)
            return JSONResponse(profile_settings(config.Profile.load().settings))
        except (ValueError, OSError) as e:
            return self._bad(e)

    async def profile_fact_view(self, request: Request) -> Response:
        """One of the Common questions card's yes/no facts about the person's background answered ({key, answer}:
        "Yes", "No", or empty to take the answer out; the companies a placement was at, a list of names), written to
        profile.yaml by config.save_profile_fact: only a path of config.PROFILE_FACTS, never another line (this is not
        the settings route). Answers {"ok": True, "carried"}.
        """
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            key, answer = body.get("key"), body.get("answer")
            if not isinstance(key, str) or not (answer is None or isinstance(answer, str)
                                                or key == config.PLACEMENTS and isinstance(answer, list)):
                raise ValueError("That question can't be answered here.")
            await asyncio.to_thread(config.save_profile_fact, key, answer)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True, "carried": self.carry_on_answered()})

    async def profile_document_view(self, request: Request) -> Response:
        """The usual cover letter, picked on the Settings page ({kind: "cover_letter", name, data: its bytes in
        base64}), saved as profile_setup.save_resume saves the resume; or, with `remove`, documents.cover_letter
        emptied (the file stays). The same for the transcripts, reference list and certificates ({kind: "transcripts" |
        "references" | "certificates", name, data} adds one file to the list; {kind, remove: "<file name>"} takes
        one out, its file staying). Any other kind is refused. Answers with the documents' file names."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            kind = body.get("kind")
            if kind not in ("cover_letter", *config.EXTRA_DOCUMENTS):
                raise ValueError("That kind of document isn't saved here.")
            if not config.profile_path().exists():
                raise ValueError("Set up your profile first.")
            if kind == "cover_letter":
                if body.get("remove") is True:
                    await asyncio.to_thread(profile_setup.forget_cover_letter)
                else:
                    await asyncio.to_thread(profile_setup.save_cover_letter, body.get("name"), body.get("data"))
            elif "remove" in body:
                if not isinstance(body["remove"], str) or not body["remove"]:
                    raise ValueError("Say which file to remove.")
                await asyncio.to_thread(profile_setup.forget_extra_document, kind, body["remove"])
            else:
                await asyncio.to_thread(profile_setup.save_extra_document, kind, body.get("name"), body.get("data"))
            documents = document_names(config.Profile.load())
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"documents": documents, "version": profile_setup.profile_version()})

    async def learned_view(self, request: Request) -> Response:
        """The buttons the desk learned from the person's presses (learned.py), newest first: an opaque id, the
        employer's place (its host, and a tenant on a shared one), the job system's name, the button's words, the day
        and how many presses of it moved the page on. Never the page's key. Asked by the page alone, never part
        of /api/state."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        rows = await asyncio.to_thread(learned_buttons.all)
        return JSONResponse({"learned": [
            {"id": learned_buttons.entry_id(e["place"], e["page"]),
             "employer": "an application saved on this computer" if e["place"].startswith("file:")
             else e.get("employer") or learned_buttons.shown_place(e["place"]),
             "system": ATS_NAMES.get(e["system"], ""), "button": e["button"], "on": e["on"], "worked": e["worked"]}
            for e in rows]}, headers={"Cache-Control": "no-store"})

    async def learned_forget_view(self, request: Request) -> Response:
        """Forget one learned press: {"id": an id /api/learned gave}."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            which = (await self._body(request)).get("id")
            if not isinstance(which, str) or not which:
                raise ValueError("id should be one /api/learned gave")
        except ValueError as e:
            return self._bad(e)
        return JSONResponse({"forgotten": await asyncio.to_thread(learned_buttons.forget_id, which)})

    def _similar_by(self) -> str | None:
        """_similar_by's answer, kept SIMILAR_BY_SECONDS: the page's polls of the state look in neither the password
        vault nor the PATH each time."""
        now = time.monotonic()
        if self._similar_by_said is None or now - self._similar_by_said[0] >= SIMILAR_BY_SECONDS:
            self._similar_by_said = (now, _similar_by())
        return self._similar_by_said[1]

    async def similar_view(self, request: Request) -> Response:
        """The earlier answers offered for a job's questions (Run.similar): {"offers": [{"label", "earlier",
        "answer"}]}, the page's only way to them (never in /api/state, nor a report). Shown on the card; used only after
        the person's yes (/api/answer's use_similar)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            job_id = int(request.query_params.get("job_id", ""))
        except ValueError:
            return self._bad(ValueError("job_id should be a job number"))
        run = self.applier.runs.get(job_id)
        offers = []
        if run is not None and run.status == "needs_you" and run.need == "questions":
            for q in run.questions:
                offer = run.similar.get(question_key(q.get("label") or ""))
                if offer is not None and q.get("similar"):
                    offers.append({"label": q.get("label") or "", "earlier": offer["earlier"],
                                   "answer": offer["answer"]})
        return JSONResponse({"offers": offers}, headers={"Cache-Control": "no-store"})

    async def stopped_view(self, request: Request) -> Response:
        """"The page it stopped on" (page_view): its words, fetched as a card's fold is opened, never in /api/state nor
        a report."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            return JSONResponse(self.applier.page_shown(request.path_params["job_id"]))
        except ValueError as e:
            return self._bad(e)

    async def from_before_view(self, request: Request) -> Response:
        """What answers a job's questions from before (from_before.answers): {"answers": [{"i": its place among the
        card's questions, "label", "answer"}]}, for "See them" on its card, asked as the person opens it: never in
        /api/state, nor a report."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            job_id = int(request.query_params.get("job_id", ""))
        except ValueError:
            return self._bad(ValueError("job_id should be a job number"))
        run = self.applier.runs.get(job_id)
        shown: dict[int, str] = {}
        if run is not None and run.status == "needs_you" and run.questions:
            with contextlib.suppress(ValueError):  # (a profile that doesn't read answers nothing)
                shown = from_before.answers(run, config.Profile.load(), self._run_job(run))
        return JSONResponse({"answers": [{"i": i, "label": run.questions[i].get("label") or "", "answer": said}
                                         for i, said in shown.items()] if run is not None else []},
                            headers={"Cache-Control": "no-store"})

    async def similar_decline_view(self, request: Request) -> Response:
        """The person said no to an offer: {job_id, label}. That pair is kept (similar.decline) and never offered again,
        and the offer is dropped."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            job_id, label = body.get("job_id"), body.get("label")
            if not isinstance(job_id, int) or isinstance(job_id, bool) or not isinstance(label, str):
                raise ValueError("job_id should be a job number and label a question")
            run = self.applier.runs.get(job_id)
            offer = run.similar.get(question_key(label)) if run is not None else None
            if run is None or offer is None:
                raise ValueError("That question has no suggested answer any more.")
            await asyncio.to_thread(similar.decline, label, offer["match"])
        except (ValueError, OSError) as e:
            return self._bad(e)
        run.similar.pop(question_key(label), None)
        for q in run.questions:
            if question_key(q.get("label") or "") == question_key(label):
                q.pop("similar", None)
        return JSONResponse({"ok": True})

    async def terms_view(self, request: Request) -> Response:
        """The whole terms of the boxes a job's card asks about ({job_id}), for the page alone to show: never part of
        /api/state."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            job_id = int(request.query_params.get("job_id") or "")
        except ValueError as e:
            return self._bad(e)
        run = self.applier.runs.get(job_id)
        shown = [] if run is None or run.status != "needs_you" else [
            {"id": str(q.get("id")), "label": t["label"], "text": t["text"], "sha": t["sha"]} for q in run.questions
            if (t := run.terms.get(str(q.get("id")))) and q.get("next_time")]
        return JSONResponse({"terms": shown}, headers={"Cache-Control": "no-store"})

    async def agreements_view(self, request: Request) -> Response:
        """Your answers' terms agreed to for next time (agreements.py), newest first."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        return JSONResponse({"agreements": await asyncio.to_thread(agreements.listed)},
                            headers={"Cache-Control": "no-store"})

    async def agreements_forget_view(self, request: Request) -> Response:
        """Forget one ({"id": an id /api/agreements gave}): its box is the person's again at once."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            if not await asyncio.to_thread(agreements.forget, str(body.get("id") or "")):
                return JSONResponse({"error": "That one is already gone."}, status_code=404)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True})

    async def answers_view(self, request: Request) -> Response:
        """The Your answers page's Answers the desk remembers (config.remembered_answers), newest first. Asked by the
        page alone, never part of /api/state; an ID's value isn't in it (its answer
        is null: /api/answers/show)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            answers = await asyncio.to_thread(config.remembered_answers)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"answers": answers}, headers={"Cache-Control": "no-store"})

    async def answers_change_view(self, request: Request) -> Response:
        """A remembered answer `change`d ({id, answer}) or `forget`ten ({id}): that one entry of answers.yaml and no
        other; or an ID's value `show`n ({id}: the page's Show, the one place it leaves the desk). An id that names
        none is a 404."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        if action not in ("change", "forget", "show"):
            return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        try:
            body = await self._body(request)
            if action == "show":  # (an ID's value, only when the person presses Show: never in the list)
                said = await asyncio.to_thread(config.private_answer, body.get("id"))
                return JSONResponse({"answer": said}, headers={"Cache-Control": "no-store"})
            if action == "change":
                await asyncio.to_thread(config.change_answer, body.get("id"), body.get("answer"))
                carried = self.carry_on_answered()
                return JSONResponse({"ok": True, "carried": carried})
            await asyncio.to_thread(config.forget_answer, body.get("id"))
        except LookupError as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True})

    async def mail_test_view(self, request: Request) -> Response:
        """The Email codes panel's Test it: a sign-in to the person's inbox with the saved app password, and straight
        out again (mailbox.try_sign_in: no folder opened, no message read), given up after mailbox.SIGN_IN_TEST_WAIT
        seconds. {"ok": true}, or {"ok": false, "why": one of mailbox.SIGN_IN_SAID}, with what to look at where the
        password was refused ("look": mailbox.refused_because): never the password or the address."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        password = await asyncio.to_thread(_secret, "email_password")
        if not password:
            return JSONResponse({"error": "Save your email's app password first."}, status_code=400)
        try:
            address = str(config.Profile.load().get("personal.email") or "").strip()
        except Exception:  # (a profile that doesn't read: no address to sign in with)
            address = ""
        wait = mailbox.SIGN_IN_TEST_WAIT
        try:
            why = await asyncio.wait_for(asyncio.to_thread(mailbox.try_sign_in, address, password, wait), wait)
        except asyncio.TimeoutError:  # (the thread is left to end at its own timeout: its answer is no longer wanted)
            why = mailbox.SIGN_IN_SAID["unreachable"]
        said: dict[str, Any] = {"ok": True} if why is None else {"ok": False, "why": why}
        if why == mailbox.SIGN_IN_SAID["refused"]:
            said["look"] = mailbox.refused_because(address, password)
        return JSONResponse(said, headers={"Cache-Control": "no-store"})

    async def open_home_view(self, request: Request) -> Response:
        """Updates and about's Open the folder: the desk's own folder (config.home) in the system's file manager, and
        only that one. Nothing in the request is read: it names no path."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        folder = config.ensure_home()
        if not await asyncio.to_thread(window.open_folder, folder):
            return JSONResponse({"error": "The folder couldn't be opened."}, status_code=502)
        return JSONResponse({"opened": True})

    async def open_resume_view(self, request: Request) -> Response:
        """Your resume's Open: the one file the profile names as the resume, in the person's own program for it.
        Nothing in the request is read: it names no path, and the answer doesn't either."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            path = next(iter(config.Profile.load().document_files("resume")), None)
        except (ValueError, OSError) as e:
            return self._bad(e)
        if path is None:
            return JSONResponse({"error": "Your resume's file isn't there any more. Pick it again."}, status_code=404)
        if not await asyncio.to_thread(window.open_document, path):
            return JSONResponse({"error": "The file couldn't be opened."}, status_code=502)
        return JSONResponse({"opened": True})

    async def bank_view(self, request: Request) -> Response:
        """An answer to one of the common questions (data/question_bank.yaml), kept in answers.yaml for
        every application that asks it; an empty one takes it out."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            answer = body.get("answer")
            if answer is not None and not isinstance(answer, str):
                raise ValueError("An answer is a few words")
            config.save_bank_answer(str(body.get("id") or ""), answer)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True, "carried": self.carry_on_answered()})

    async def password_view(self, request: Request) -> Response:
        """A career-site password typed into the page goes straight to the computer's password vault (secrets.yaml
        where there's none: config.save_site_password). It is never logged, put in the page's state or handed to Claude
        by a tool; only a job system's is ever sent back, for the page's Show or Copy (password_show_view), behind the
        page's key."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
            name = str(body.get("name") or "")
            if re.sub(r"[^a-z0-9]", "_", name.strip().lower()) == config.NTFY_TOPIC_NAME:
                # (the phone alerts' topic is made by the Phone alerts card alone: long and random, never typed)
                raise ValueError("The phone alerts topic is made on the Phone alerts card, not saved here.")
            env = "JOB_APPLY_SECRET_" + re.sub(r"[^A-Z0-9]", "_", name.upper())
            if name and os.environ.get(env):
                # the environment's wins (config.get_secret): saved here, it would never be used
                raise ValueError(f"This password is set in your environment ({env}), which comes before one saved "
                                 "here. Change it there, or remove it there and save it here.")
            async with self._passwords_turn:
                # (off the event loop: the vault's call can wait VAULT_WAIT seconds)
                await asyncio.to_thread(config.save_site_password, name, str(body.get("value") or ""))
                # (typed over one the desk made, it's no longer of the desk's making: its day goes)
                if self.made_passwords.pop(name, None) is not None:
                    self._save_settings_quietly()
        except ValueError as e:
            return self._bad(e)
        if name == "email_password":
            # the new one is tried at the next emailed code, even if it's the one turned down before
            # (a mail service's hiccup could be taken for a refusal)
            self.applier.mail_problem = self.applier._mail_refused = None
        if name == config.API_KEY_NAME and self.applier.letters and self.applier.letters_problem is not None \
                and not self.applier._letters_tripped:
            # (letters stopped for want of one, or by a key turned down: tried again now with this one, not in 10
            # minutes: the review of 0.3.246)
            self.applier.letters_problem = None
            self.applier._letters_next()
        return JSONResponse({"saved": True})

    # ------------------------------------------------------------- passwords made, shown and forgotten
    async def _password_route(self, request: Request,
                              act: Callable[[dict[str, Any]], Awaitable[Response]]) -> Response:
        """One of the three routes below, answered: behind the page's key as every route is, and never kept by a browser
        or a proxy (Cache-Control: no-store on every answer, a refusal's and a failure's too). No password is logged,
        nor said in a failure's words: a failure the route didn't foresee is answered and logged by its kind alone,
        never in its own words (which, where a password is at hand, could be about it)."""
        try:
            if not self._allowed(request, api=True):
                answer = self._forbidden()
            else:
                try:
                    body = await self._body(request)
                except ValueError as e:  # (not JSON, or not an object: said as every route says it)
                    answer = self._bad(e)
                else:
                    answer = await act(body)
        except Exception as e:
            logging.getLogger(__name__).warning("%s failed (%s)", request.url.path, type(e).__name__)
            answer = JSONResponse({"error": "The desk couldn't do that just now. Try again in a moment."},
                                  status_code=500)
        answer.headers["Cache-Control"] = "no-store"
        return answer

    async def password_make_view(self, request: Request) -> Response:
        """Make my passwords ({}: one for each job system that has none saved; the saved ones are left alone), Make one
        ({name}: for that job system, while it has none) and Make a new one ({name, replace: true}: for that job
        system, saved or not). Each is made and saved by config.make_site_password, as a typed one is saved, and never
        passes through here: the answer names the ones made ({"made": [...]}, never a password), and desk.json keeps
        the day each was made (made_passwords). Only a job system's (DESK_PASSWORDS, by its exact name): never the
        email app password, the Anthropic API key or the phone alerts' topic. One set in the environment is left
        alone, and Make a new one says so (409). Nothing is made while the password vault is out of use (409,
        config.vault_unreachable: it can't say what it holds), and Make a new one waits while a job is being filled on
        that job system (409: the site would be left on one password and the desk on another)."""
        return await self._password_route(request, self._make_passwords)

    async def _make_passwords(self, body: dict[str, Any]) -> Response:
        name, replace = body.get("name"), body.get("replace") is True  # (not "false", which bool() calls true)
        if name is None:
            if replace:  # (never a new one for every job system at once)
                return JSONResponse({"error": "Making a new one needs its job system's name."}, status_code=400)
            names = list(DESK_PASSWORDS)
        elif isinstance(name, str) and name in DESK_PASSWORDS:
            if replace and _from_environment(name):
                return JSONResponse({"error": FROM_ENVIRONMENT}, status_code=409)
            if replace and (busy := self._being_filled_on(name)) is not None:
                return JSONResponse({"error": busy}, status_code=409)
            names = [name]
        else:
            return JSONResponse({"error": "The desk makes a password for a job system only."}, status_code=400)
        made: list[str] = []
        try:
            await self._make_for(names, made, replace)
        except config.VaultUnreachable as e:  # (one plain sentence of the desk's own: never a password's)
            return JSONResponse({"error": str(e)}, status_code=409)
        except OSError as e:
            # (a save the file couldn't take, in the system's own words: they name the file, never a password. Any
            # other failure is _password_route's, said by its kind alone: a secrets.yaml that isn't text fails in words
            # that quote a byte of it)
            return self._bad(e)
        return JSONResponse({"made": made})

    async def _make_for(self, names: list[str], made: list[str], replace: bool = False,
                        may: Callable[[], bool] = lambda: True) -> None:
        """config.make_site_password for each of these job systems, those made put in `made` with their day in
        desk.json (kept for the ones made before a save that failed, too). `may` is asked before each, in this press's
        turn: Apply's, whose yes may be taken back while one is made. Settings' own Make asks nothing."""
        async with self._passwords_turn:
            await asyncio.to_thread(vault.try_again)  # (a vault out of use, asked once more for this press)
            try:
                for each in names:
                    if not may():
                        break
                    # (off the event loop: the vault's call can wait VAULT_WAIT seconds)
                    if await asyncio.to_thread(config.make_site_password, each, replace):
                        made.append(each)
                        self.made_passwords[each] = _today()
            finally:
                if made:
                    self._save_settings_quietly()

    async def password_show_view(self, request: Request) -> Response:
        """Show and Copy: a job system's saved password, the one the desk would type (config.get_secret), given to the
        page that asked ({"value": ...}) and nowhere else: never its state, a log or a report. Only a job system's, by
        its exact name (DESK_PASSWORDS): never the email app password, the Anthropic API key, the phone alerts' topic,
        a password under a name of the person's own, or a name spelled another way (get_secret reads the environment's
        by the name in capitals). Only on a desk run on its own (standalone): inside Claude, whose tool hands out the
        page's key, it answers 409 and gives nothing. With none found while the password vault is out of use, 409
        (config.vault_unreachable), never "none saved": the vault may hold one. Each password given is logged by its
        job system's name alone."""
        return await self._password_route(request, self._show_password)

    async def _show_password(self, body: dict[str, Any]) -> Response:
        if not self.standalone:
            return JSONResponse({"error": SHOWN_ON_ITS_OWN}, status_code=409)
        name = body.get("name")
        if not isinstance(name, str) or name not in DESK_PASSWORDS:
            return JSONResponse({"error": NEVER_SHOWN}, status_code=400)
        # (off the event loop, as a save is; a vault out of use asked once more for this press first)
        await asyncio.to_thread(vault.try_again)
        value = await asyncio.to_thread(_secret, name)
        if not value:
            # (one the vault can't be asked for just now isn't "none": the page says the vault isn't answering)
            if (why := await asyncio.to_thread(config.vault_unreachable)) is not None:
                return JSONResponse({"error": why}, status_code=409)
            return JSONResponse({"error": f"No password is saved for {DESK_PASSWORDS[name]}."}, status_code=404)
        # (the system's name alone: never the value)
        logging.getLogger(__name__).warning("%s password shown on the desk page", DESK_PASSWORDS[name])
        # (one that can't be written as an answer fails by its kind alone, in _password_route: never in words about it)
        return JSONResponse({"value": value})

    async def password_forget_view(self, request: Request) -> Response:
        """Forget: a saved password taken out of the password vault and secrets.yaml (config.forget_password: a job
        system's, the email app password or the Anthropic API key, by its exact name; all or nothing), and its day out
        of made_passwords. One set in the environment isn't the desk's to forget (409), and the phone alerts' topic
        keeps its own card's Turn off. Nothing is forgotten while the password vault is out of use (409,
        config.vault_unreachable), nor a job system's while a job is being filled on that job system (409)."""
        return await self._password_route(request, self._forget_password)

    async def _forget_password(self, body: dict[str, Any]) -> Response:
        name = body.get("name")
        if isinstance(name, str) and re.sub(r"[^a-z0-9]", "_", name.strip().lower()) == config.NTFY_TOPIC_NAME:
            return JSONResponse({"error": "Phone alerts are turned off on the Phone alerts card, not forgotten here."},
                                status_code=400)
        if not isinstance(name, str) or name not in config.FORGETTABLE:
            return JSONResponse({"error": "That isn't a password the desk keeps."}, status_code=400)
        if _from_environment(name):
            return JSONResponse({"error": FROM_ENVIRONMENT}, status_code=409)
        if (busy := self._being_filled_on(name)) is not None:
            return JSONResponse({"error": busy}, status_code=409)
        async with self._passwords_turn:
            await asyncio.to_thread(vault.try_again)  # (a vault out of use, asked once more for this press)
            try:
                await asyncio.to_thread(config.forget_password, name)  # (off the event loop, as a save is)
            except config.VaultUnreachable as e:  # (one plain sentence of the desk's own)
                return JSONResponse({"error": str(e)}, status_code=409)
            except UnicodeError:  # (a secrets.yaml that isn't text: the failure's words quote a byte of it)
                raise
            except (ValueError, OSError) as e:  # (the vault wouldn't let it go, or secrets.yaml couldn't be changed)
                return self._bad(e)
            if self.made_passwords.pop(name, None) is not None:
                self._save_settings_quietly()
        if name == "email_password":
            # (the page's note about the app password turned down goes with it, as it does when a new one is saved)
            self.applier.mail_problem = self.applier._mail_refused = None
        return JSONResponse({"forgotten": True})

    def _being_filled_on(self, name: str) -> str | None:
        """What Make a new one and Forget say while a job is being filled at an employer on the job system whose
        password `name` is (a job under way: Applier._under_way, its step holding the browser, or its pass running),
        by the job system's name as the page names it; None otherwise, and for a name that isn't a job system's. The
        job's system is the one its addresses are on (pipeline.password_for: its posting's, its application's, where
        it paused, its tab's now and each of that tab's frames', as the driver types a password into a job system's
        frame inside an employer's own page: pipeline._password_place), as the desk picks the password it types there.
        A tab that can't be read (closed, broken) adds no address: can't tell, so not refused. A job waiting on the
        person (needs_you, its step not holding the browser) is deliberately not counted: it could wait for days, and
        a password changed meanwhile is put right by the site's reset the next time the desk signs in there."""
        system = DESK_PASSWORDS.get(name)
        if system is None:
            return None
        a = self.applier
        runs = {id(run): run for run in [*a._under_way(), *(r for r in a.runs.values() if r.status == "running")]}
        if a.current is not None and (driving := a.runs.get(a.current)) is not None:
            runs[id(driving)] = driving
        t = self.srv.tracker()
        for run in runs.values():
            job = t.get(run.job_id, with_description=False) or {}
            urls = [run.url, job.get("url"), job.get("apply_url"),
                    f"https://{run.paused_host}/" if run.paused_host else ""]
            urls += _tab_addresses(run.page)
            if any(password_for(u) == name for u in urls if u):
                article = "An" if system[0].lower() in "aeio" else "A"  # An iCIMS, an Infor; a UKG Pro, a Workday
                return f"{article} {system} job is being filled now. Try again when it is done."
        return None

    async def phone_view(self, request: Request) -> Response:
        """The Phone alerts card: `make` a new topic (saved as a password is, in the password vault or secrets.yaml,
        and given to this page alone to show, never in its state), `show` it again, turn alerts `off` (the topic
        forgotten), send a `test`, or change its `settings` ({details, summary_at}, written to profile.yaml's
        settings)."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        action = request.path_params["action"]
        if action not in ("make", "show", "off", "test", "settings"):
            return JSONResponse({"error": f"unknown action {action!r}"}, status_code=404)
        try:
            body = await self._body(request)
            settings = config.Profile.load().settings
            if action in ("make", "off") and phone.in_environment():
                raise ValueError("Your phone alerts topic is set in your environment (JOB_APPLY_SECRET_NTFY_TOPIC), "
                                 "which comes before one saved here. Change or remove it there.")
            if action == "make":
                if phone.topic() is not None and body.get("replace") is not True:
                    # (a new topic cuts off the phone subscribed to the old one: only when the page says so)
                    return JSONResponse({"error": "Phone alerts are on already: making a new topic needs replace.",
                                         "exists": True}, status_code=409)
                name = phone.make_topic()
                await asyncio.to_thread(config.save_site_password, config.NTFY_TOPIC_NAME, name)
                self.phone.problem = None
                return JSONResponse({"topic": name, "server": phone.server(settings)},
                                    headers={"Cache-Control": "no-store"})
            if action == "show":
                kept = phone.topic()
                if kept is None:
                    return JSONResponse({"error": "Phone alerts are off: press Turn on phone alerts."}, status_code=409)
                return JSONResponse({"topic": kept, "server": phone.server(settings)},
                                    headers={"Cache-Control": "no-store"})
            if action == "off":
                await asyncio.to_thread(config.forget_secret, config.NTFY_TOPIC_NAME)
                self.phone.problem = None
                return JSONResponse({"on": False})
            if action == "test":
                why = await self.phone.test(settings)
                if why is not None:
                    return JSONResponse({"error": why if why.startswith("Phone alerts")
                                         else f"The test couldn't be sent: {why}."}, status_code=400)
                return JSONResponse({"sent": True})
            details, summary_at = body.get("details"), body.get("summary_at")
            if details is not None and not isinstance(details, bool):
                raise ValueError("details should be true or false")
            if summary_at is not None:  # ("" for no summary: written as off)
                said, wrong = config._phone_summary_at(summary_at or "off") if isinstance(summary_at, str) else ("", "")
                if wrong or not isinstance(summary_at, str):
                    raise ValueError("summary_at should be a time of day, such as 18:00 (empty for no summary)")
                config.set_setting("phone_summary_at", said or "off")
            if details is not None:
                config.set_setting("phone_alert_details", details)
        except (ValueError, OSError) as e:
            return self._bad(e)
        return JSONResponse({"ok": True})

    async def add_view(self, request: Request) -> Response:
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            body = await self._body(request)
        except ValueError as e:
            return self._bad(e)
        links = [u for u in re.split(r"\s+", str(body.get("text") or "")) if u]
        if not links:
            return JSONResponse({"error": "Paste a job link first."}, status_code=400)
        added = await self.add_links(links[:MAX_LINKS], unread=hand_over.to_the_list)
        # the rest stay in the page's box, for another Add, rather than vanishing unread
        return JSONResponse({"added": added, "left": links[MAX_LINKS:]})

    # ------------------------------------------------------------- actions
    async def read_in_browser(self, url: str) -> Posting:
        """A posting that turns away plain requests, read in a background tab: iCIMS's (HTTP
        405), from the frame its posting is drawn in. Others aren't read this way: Find jobs
        reads dozens, and the browser is shared with the applications."""
        if detect_ats(url) != "icims":
            raise FetchError(f"not read in the browser: {url}")
        return await self.srv.read_icims_posting(url)

    async def find_jobs(self, auto: bool = False) -> None:
        """Every employer's career site searched for the profile's titles and places (`auto`: the page's own search
        of openings 12 hours old, said as such while it runs). Stopped (Stop search), the openings before it stay."""
        self.search.update(status="running", error=None, started=time.time(), auto=auto, stopped=None,
                           unreachable=False)
        self.ask_indeed()  # (Claude looks while the desk searches: the desk's own openings never wait on it)
        searching = self._searches  # (a search started before the openings were cleared keeps none it finds)
        self.search.update(looked=0, of=0)
        come = _AsTheyCome(self, searching, self.listings)
        listed = False  # (the whole of what was found is in the list)
        self.gone.clear()
        try:
            every = self.troubleshoot  # (as it was when Find jobs was pressed)

            async def run_search(query: str, location: str | None, limit: int) -> dict[str, Any]:
                if every:
                    return await self.srv.search_company_jobs(troubleshoot_query(query), location=location,
                                                              limit_per_company=limit, every_list=True)
                return await self.srv.search_company_jobs(query, location=location, limit_per_company=limit)

            # (a chain's dozens of one starter title: ten of them were all a person saw; a site that can be asked by
            # distance is asked for the miles the person will go)
            come.prof = config.Profile.load()
            with hourly_kept(), within_distance(come.miles):
                out = await recommend(come.prof, run_search, limit_per_company=10, read_postings=40,
                                      fetch=self.fetch, fetch_hard=self.read_in_browser,
                                      on_progress=come.said, busy=self._jobs_going, rank=self._search_rank())
            come.stop()
            if searching != self._searches:
                return
            rows = come.seen(out["results"], out["query"], out["location"], {})
            self.listings = come.with_kept(rows, out.get("failed", out["errors"]), out["query"], out["location"])
            with contextlib.suppress(OSError, ValueError):  # (the profile finished while the search ran)
                if (now := config.Profile.load()).made_from != come.prof.made_from:
                    listed = True
                    await self._rank_listings_again(now, out["location"])
                    if searching != self._searches:
                        return
            if out.get("none_answered"):  # (no network, or every site down: no newer than the search before it)
                self.search.update(status="failed", unreachable=True, errors=out["errors"],
                                   error="No employer's site answered. Is this computer online?")
                self._save_listings()
                return
            at = time.time()
            for item in self.listings:  # (first found now, unless an earlier search found it)
                self.found.setdefault(item["url"], at)
            with contextlib.suppress(OSError):
                self._save_found()
            self.search.update(status="done", at=at, query=out["query"], location=out["location"],
                               errors=out["errors"], browser_only=out["browser_only"], miles=come.miles)
            config.ensure_home()
            _recommendations_path().write_text(json.dumps({**out, "results": self.listings, "at": at,
                                                            "miles": self.search.get("miles")}, default=str),
                                               encoding="utf-8")
        except asyncio.CancelledError:
            if listed and searching == self._searches:  # (stopped as it was only ranked again: all of it was found)
                with contextlib.suppress(OSError):
                    self._save_listings()
            else:
                come.keep()  # (Stop search: what was found stays, those not yet read held)
            if searching == self._searches:
                self.search.update(status="done" if self.listings or self.search.get("at") else "idle",
                                   stopped=time.time())
            raise
        except Exception as e:
            come.keep()
            if searching == self._searches:
                self.search.update(status="failed", error=f"{type(e).__name__}: {str(e)[:300]}")
        finally:
            come.stop()
            refused = come.latest.refused if come.latest is not None else set()
            if searching == self._searches:
                self.refused_search = set(refused)
            for row in self.listings:  # (a site that refused the search isn't asked at one of its jobs' turn either)
                if row.get("company") in refused:
                    self._turned_away[urlsplit(str(row["url"])).hostname or ""] = time.monotonic()

    def _save_listings(self) -> None:
        """The openings as they are now, saved with what is known of their search."""
        config.ensure_home()
        _recommendations_path().write_text(json.dumps(
            {**{k: self.search.get(k) for k in ("query", "location", "errors", "browser_only", "at", "miles")},
             "results": self.listings}, default=str), encoding="utf-8")

    async def still_posted(self, job_id: int) -> tuple[str, str] | None:
        """Just before the desk opens a job's page (never at Apply, so nothing waits on it), an opening kept from an
        earlier search (its "as_of": the site didn't answer since), or whose posting's text is from the desk's folder
        ("posting_kept"), is read again, once, in its site's own turn (recommend._read: its pace and its Workday data
        centre; not while that rests, when the desk's own page load shows the site's word). Only one a plain read of
        that same address gave before ("read_plain"): an address that never did (read in the browser, or on the
        employer's own page) says nothing by a 404, so that job goes on as any, and nothing is asked. TURN_READ seconds
        at most, whatever it waits on: then the job goes on unread.
        One its site says is gone (a 404 or 410; its job system's own, where its page then holds no posting or is
        another; a page at its address that has lost its own Apply and says the job has closed) is taken out of the
        list, and ("gone", what to say of it) returned. ("changed", what it now shows) is for the person to decide, said
        again until they do: one whose address now opens another page (moved), another job's or a list of them, or whose
        page has another title than the list gave and than it had, or has only another job's Apply (own_apply); and one
        whose words would no longer be preselected, where those it had were. Else None: one the site refuses, or that
        can't be read, or whose site is down, goes on as any, and a site that refused isn't asked so again for an hour.
        None ever changes where the job is applied to."""
        t = self.srv.tracker()
        # (the job's address may be written otherwise than the listing's: by the job each row is)
        item = next((r for r in self.listings if (r.get("as_of") or r.get("posting_kept") or r.get("changed"))
                     and (t.find_by_url(r["url"]) or {}).get("id") == job_id), None)
        if item is not None and item.get("changed"):
            return "changed", str(item["changed"])
        if item is None or not item.get("read_plain"):
            return None
        url = str(item["url"])
        host = urlsplit(url).hostname or ""
        if time.monotonic() - self._turned_away.get(host, float("-inf")) < 3600:
            return None
        answered: list[int | None] = []

        async def reader(address: str) -> Posting:
            try:
                return await self.fetch(address)
            except FetchError as e:
                answered.append(e.status)
                raise

        try:
            posting = await asyncio.wait_for(read_again(item, reader), TURN_READ)
        except asyncio.TimeoutError:
            return None
        if any(s in (401, 403, 429) for s in answered):
            self._turned_away[host] = time.monotonic()
        shown = self._shows_now(item, posting)
        if shown is None:
            return None
        gone, said = shown
        if posting is None and any(s in (404, 410) for s in answered):
            gone = "Its site no longer posts it (read again just now)."
        if gone:
            self.gone.add(url)
            self.listings = [r for r in self.listings if r.get("url") != url]
            with contextlib.suppress(OSError):
                self._save_listings()
            return "gone", gone
        if posting is None or not said and not posting.is_useful:
            return None
        with contextlib.suppress(OSError, ValueError):  # (saved with a typo meanwhile: left as it was)
            if not said:
                now, said = reread(config.Profile.load(), item, posting, self.search.get("location"),
                                   keep=self.fetch is fetch_posting)
                item.pop("posting_kept", None)
                item.update(now)
            if said:
                item["changed"] = said
            self.listings = list(self.listings)  # (the list put in anew, so its rows on the page are made again)
        with contextlib.suppress(OSError):
            self._save_listings()
        return ("changed", said) if said else None

    @staticmethod
    def _shows_now(item: dict[str, Any], posting: Posting | None) -> tuple[str, str] | None:
        """What an opening's address showed, read again, against what it was at the search (Posting.seen): (what to say
        of it where its site plainly says it's gone, what it now shows where that is plainly another job); ("", "") for
        the posting, and for a page that says neither; None for its site's own maintenance page (the job's own opening
        says that, and tries again). While its own Apply is there, no words on it count: a site's questions, a hidden
        note or another job's teaser say "the position has been filled" on an open posting too."""
        if posting is None or posting.parse_method.endswith("-api"):  # (a system's own API, asked by the job's number)
            return "", ""
        had, listed = item.get("posting") or {}, str(item.get("title") or "")
        was, title = had.get("seen") or {}, f"\u201c{posting.title[:100]}\u201d" if posting.title else "no job"
        elsewhere = moved(posting) and not (posting.seen["landed"] == was.get("landed") and titled(posting, listed))
        gone = any("HTTP 404" in w or "HTTP 410" in w for w in posting.warnings)
        landed = posting.seen.get("landed") or ""
        headings = [] if posting.is_useful else posting.description.split("\n")
        # (sent to an address that names a job, with an Apply on its page, it's that job's: /jobs/999/maintenance)
        if not (elsewhere and posting.applies and names_a_job(landed)) and _maintenance_page(
                {"url": landed, "title": posting.title, "headings": headings}, listed):
            return None  # (first of all: a system that is down may answer 404 for every job it has)
        if was.get("api") and (elsewhere or not posting.is_useful) and gone:
            # (its system's own word, whatever page its address then sends to: Greenhouse's board)
            return "Its site no longer posts it (read again just now).", ""
        there = f"its address now opens another page, {title}"
        if was.get("api") and not gone:  # (its system's API failed just now, and its page wasn't read at the search)
            return "", there if elsewhere and (names_a_job(landed) or not titled(posting, listed)) else ""
        if elsewhere:
            return "", there
        own = own_apply(posting, was)
        if not own and posting.parse_method == "page-text":
            before = str(had.get("description") or "")
            if (closed := _closed_notice({}, posting.description).rstrip(" .")) and not _closed_notice({}, before):
                if was.get("apply"):
                    return f"Its page says \u201c{closed}\u201d.", ""
            elif (role := _role_closed(posting.description)) and not _role_closed(before):
                closed = role
            else:
                closed = ""
            if closed and (was.get("apply") or posting.seen.get("others")):
                # (its Apply was a button, say, and the only one left is another job's)
                return "", f"its page now says \u201c{closed}\u201d"
        if posting.is_useful and not titled(posting, listed) \
                and autofill.norm(posting.title) != autofill.norm(str(had.get("title") or "")):
            return "", f"its page is now titled {title}"
        return "", "its page no longer has its own Apply, only another job's" if own is False else ""

    def _search_rank(self) -> Callable[[str], int]:
        """Which employers a search asks first, for the openings to show the soonest: those with an opening of one of
        the titles last time, then those where the desk goes all the way, then the rest."""
        matched = {str(r.get("company") or "").casefold() for r in self.listings if r.get("title_match")}
        handled = config.handled_employers()
        return lambda name: 0 if name.casefold() in matched else 1 if name.casefold() in handled else 2

    def _jobs_going(self) -> bool:
        """Is a job queued or being filled? (A search's browser pages then take one tab, not several.)"""
        return any(run.status in ("queued", "running") for run in self.applier.runs.values())

    def ask_indeed(self) -> None:
        """Find jobs ran: keep the Indeed request for Claude (indeed.py), if the person's setting is on and Claude is
        there to answer it (the desk is opened from Claude, or Claude is linked to one run on its own: claude_linked):
        the titles being looked for and the town, nothing else of the profile. With the setting off, none is kept."""
        self.indeed_why = ""
        try:
            on = config.Profile.load().settings.indeed_search
        except ValueError:
            on = False
        if not on:
            self.indeed.clear()  # (off means off: what was listed goes too)
            return
        # (no Claude to reach the connector; the live check asks nothing of anyone)
        if (self.standalone and not self.claude_linked()) or config.never_submit():
            self.indeed.request = None
            return
        area = search_area()
        titles = [*area["titles"], *area["kind_titles"]] or list(area["default_titles"])
        town = next((t for t in map(indeed.town_of, area["places"]) if t), "")
        if self.indeed.ask(titles, town) is None:
            self.indeed_why = ("No request made: the desk needs a town it knows in Settings, Job search, What and "
                               "where (such as Phoenix, AZ), and a job title to look for.")

    def indeed_request(self) -> dict[str, Any] | None:
        """The request waiting for Claude (indeed_requests), or None: none made, answered, too old or off."""
        try:
            if not config.Profile.load().settings.indeed_search:
                self.indeed.clear()
        except ValueError:
            return None
        pending = self.indeed.pending()
        return pending.public() if pending else None

    def give_indeed(self, results: Any) -> dict[str, Any]:
        """What Claude read on Indeed for the request (give_indeed): checked and listed (indeed.IndeedBoard.give), never
        with the setting off or with no request waiting."""
        try:
            prof = config.Profile.load()
        except ValueError:
            prof = None
        if prof is None or not prof.settings.indeed_search:
            self.indeed.clear()
            return {"listed": 0, "doubles": 0, "refused": 0,
                    "said": "Nothing listed: looking on Indeed is off in the desk's Settings, under Job search."}
        return self.indeed.give(results, self.listings, lambda item: score_listing(item, prof).to_dict())

    def indeed_rows(self, prof: config.Profile, home: Any, own: list[dict[str, Any]],
                    listings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The Indeed results as Openings rows: scored as the desk's own are, tagged, with an address to open on Indeed
        and no job, so nothing selects, queues or sends one (apply refuses them too)."""
        if not prof.settings.indeed_search:
            self.indeed.clear()
        rows = []
        # (an opening listed from the employer's own site, as the listings are now, is not shown twice; nor is one the
        # person has as a job of their own: the tracked one shows)
        mine = {normalize_url(r["url"]) for r in own}
        for item in sorted(self.indeed.items, key=lambda i: -int((i["fit"] or {}).get("score") or 0)):
            if normalize_url(item["url"]) in mine or indeed.is_double(item, listings):
                continue
            rows.append({
                "url": item["url"], "title": item["title"], "company": item["company"],
                "location": item.get("location"), "posted": item.get("posted"),
                "posted_days": days_since(str(item.get("posted") or "")),
                "pay": pay_of(item, None), "ats": "indeed", "system": system_of(item, None),
                "workplace": None, "job_types": job_types_of(item, None),
                "miles": places.away(home, item.get("location")) if home else None,
                "fit": item["fit"], "notes": [], "job_id": None, "status": None, "desk_saved": False, "run": None,
                "handled": False, "also_on": [], "saved_at": self.indeed.at, "new": False, "not_interested": None,
                "indeed": True, "indeed_tag": indeed.TAG,
            })
        return rows

    def preflight(self, urls: list[str]) -> list[str]:
        """What will stop these jobs, said before Apply sends them off (the review of Oct 15: a batch of 30 found it
        out one stop at a time): a job system with no password saved that Apply won't make one for (its jobs stop at
        the sign-in), no email app password while one of them is on a system that mails a sign-up code or link, and the
        common questions not answered yet; and, first, that there's no resume to send. None when nothing will."""
        by_system: dict[str, int] = {}
        mailing = False
        for ats in (self._system_of(url) for url in urls):
            if f"{ats}_password" in DESK_PASSWORDS:
                by_system[f"{ats}_password"] = by_system.get(f"{ats}_password", 0) + 1
            mailing = mailing or f"{ats}_password" in DESK_PASSWORDS or ats in MAILS_CODES
        saved = _saved([*by_system, "email_password"])
        # (those Apply makes itself aren't listed; with the vault out of use none can be made, so they still are)
        made = self._makes_passwords() and config.vault_unreachable() is None
        lines = [NO_RESUME] if self._without_resume() else []
        for name, n in sorted(by_system.items(), key=lambda kv: (-kv[1], kv[0])):
            if not saved[name] and not made:
                lines.append(f"{DESK_PASSWORDS[name]}: no password saved, so {n} of these jobs "
                             f"{'stop' if n != 1 else 'stops'} at the sign-in for you. Make one in Settings, under "
                             "Accounts and passwords, and the desk signs in itself.")
        if mailing and not saved["email_password"]:
            lines.append("No email app password saved: a site that emails a sign-up code or link waits for you to "
                         "enter it. Save one in Settings, under Email codes, and the desk reads it from your inbox.")
        left = self.questions_left()
        if left:
            lines.append(f"Answer {left} common question{'s' if left != 1 else ''} first? Each is one stop fewer.")
        return lines

    @staticmethod
    def _without_resume() -> bool:
        """Has the profile no resume, or is its file gone? (No for one that doesn't read: the page says that.)"""
        try:
            return not config.Profile.load().document_files("resume")
        except ValueError:
            return False

    def _system_of(self, url: str) -> str:
        """The job system an opening or a saved job's address is on, or ""."""
        item = self._listing(url) or self.srv.tracker().find_by_url(url) or {}
        return str(item.get("ats") or detect_ats(str(item.get("apply_url") or url)) or "")

    def _could_make_passwords(self) -> bool:
        """Does Apply make the passwords its jobs' job systems lack? Only with Make my accounts on, once a first setup's
        consents were passed (they say so), and never in practice mode or with the desk told never to submit."""
        if config.never_submit() or self._settings_unloaded or self.setup_due():
            return False
        if self._first_run(*self._profile()):
            return False
        try:
            settings = config.Profile.load().settings
        except ValueError:  # (a profile that doesn't read: the queue says so itself)
            return False
        return settings.manage_accounts and not settings.dry_run

    def _makes_passwords(self) -> bool:
        """_could_make_passwords, once the person has said yes to it (desk.json's makes_passwords, as it is now): on
        setup's consents screen, Make my accounts' switch, or the page's own button. Nobody is made one before."""
        return self.refresh_settings() and self.makes_passwords is True and self._could_make_passwords()

    async def ready_passwords(self, urls: list[str], job_ids: list[int]) -> str:
        """Before Apply's jobs are queued (the person's, or autopilot's): a password of the desk's own made, as Make my
        passwords makes one, for each job system among them that has none saved (never over one, nor one the
        environment gives), so no job stops at a sign-in for want of it. Nothing where _makes_passwords says so, and
        nothing for a job Apply won't queue. Why one couldn't be made, in words for the page, or "": the jobs are
        queued either way. No password is ever said or logged here."""
        if not self._makes_passwords():
            return ""
        t = self.srv.tracker()
        rows = self._row_jobs() if any(self._listing(str(url)) is not None for url in urls) else {}
        systems = []
        for url in map(str, urls):
            if not re.match(r"(?i)^(https?|file)://", url) or self.unwanted(url, rows):
                continue
            job = self._job_of(url, rows)
            if job is None and indeed.indeed_url(url) or job is not None and job.get("status") in NOT_QUEUED:
                continue
            systems.append(self._system_of(url))
        for job_id in job_ids:
            job = t.get(job_id, with_description=False)
            if job is None or job.get("status") in NOT_QUEUED:
                continue
            systems.append(str(job.get("ats") or detect_ats(str(job.get("apply_url") or job.get("url") or "")) or ""))
        names = list(dict.fromkeys(f"{ats}_password" for ats in systems if f"{ats}_password" in DESK_PASSWORDS))
        saved = await asyncio.to_thread(_saved, names)
        names = [name for name in names if not saved[name]]
        if not names:
            return ""
        try:
            await self._make_for(names, [], may=self._makes_passwords)
        except config.VaultUnreachable as e:  # (the desk's own sentence, never a password's)
            return f"The desk couldn't make a password. {e}"
        except Exception as e:  # (a save's own words name files; by its kind alone, as the password routes say it)
            logging.getLogger(__name__).warning("making a password for Apply failed (%s)", type(e).__name__)
            return "The desk couldn't make a password just now. Make one in Settings, under Accounts and passwords."
        return ""

    def questions_left(self) -> int:
        """The Common questions card's questions not answered yet that Apply speaks of: the bank's, but for
        those only the card asks, and the profile's yes/no facts."""
        try:
            prof = config.Profile.load()
            bank = sum(1 for q in autofill.not_the_cards_own(autofill.common_questions(prof))
                       if q.get("answer") in (None, ""))
            return bank + sum(1 for f in config.profile_facts(prof) if f["answer"] is None)
        except ValueError:  # a profile that doesn't read: the queue says so itself
            return 0

    def _listing(self, url: str) -> dict[str, Any] | None:
        return next((item for item in self.listings if item.get("url") == url), None)

    def not_interested(self, url: str, reason: str = "") -> None:
        """The person's Not interested on an opening, with its reason or none (tracker.NOT_INTERESTED_REASONS): hidden
        from the openings, but for their Not interested group, and never queued until their Undo (kept in the tracker).
        Not one the desk has a card for (begun, or skipped from its card, whose Undo would queue it again: Skip job is
        for those), nor one sent in already."""
        t = self.srv.tracker()
        item, job = self._listing(url), self._job_of(url)
        if item is None and job is None:
            raise KeyError("That opening isn't in the list any more.")
        if job is not None and job["id"] in self.applier.runs:
            raise ValueError("The desk has a card for this job (under Needs you, Working on, or Ready and done): "
                             "Skip job there takes it out.")
        if job is not None and job.get("status") in SENT:
            raise ValueError("This job is already sent in, or waiting on its review page.")
        said = item or job or {}
        posting = (item or {}).get("posting") or {}
        # (with the requisition numbers it gives, for a job saved since that is surely this posting: never another's)
        t.set_not_interested(url, company=str(said.get("company") or ""), title=str(said.get("title") or ""),
                             reason=reason, job_id=job["id"] if job is not None else None,
                             location=str(said.get("location") or ""),
                             external_id=str((item or {}).get("external_id") or posting.get("external_id") or ""),
                             description=str(posting.get("description") or ""))

    def interested_again(self, url: str) -> bool:
        """Undo on an opening's Not interested: the opening, and the job its row is (_job_of: the job saved from a job
        board that an employer's posting not saved yet is), shown again. Whether anything was marked."""
        job = self._job_of(url)
        return self.srv.tracker().undo_not_interested(url, job_id=job["id"] if job is not None else None,
                                                      listed=self.listings)

    def unwanted(self, url: str, rows: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The person's Not interested mark on an opening, if any: on its address, or on the job its row is (_job_of),
        by that job's number or any of its addresses, or a mark made before that job was saved that is surely its
        posting (Tracker.marked_not_interested, with the openings listed here: JR1 marked is never JR2's)."""
        t = self.srv.tracker()
        mark = t.marked_not_interested(url=url, listed=self.listings)
        if mark is None and (job := self._job_of(url, rows)) is not None:
            mark = t.marked_not_interested(job_id=job["id"], listed=self.listings)
        return mark

    def _row_jobs(self) -> dict[str, Any]:
        """The job each opening's row is, by its address, as state() lists them: the one at its address (or with it
        among its other addresses), or, for an opening on the employer's site not saved yet, the job saved from a job
        board that it surely is, unless another opening is alike that job too (Tracker.same_posting, all at once)."""
        t = self.srv.tracker()
        tracked = [t.find_by_url(item["url"]) for item in self.listings]
        copies = iter(t.same_posting([item for item, job in zip(self.listings, tracked) if job is None]))
        return {item["url"]: job if job is not None else next(copies) for item, job in zip(self.listings, tracked)}

    def _job_of(self, url: str, rows: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """The job an opening's row is (_row_jobs: `rows`, worked out once for many), or the job at an address not
        listed."""
        if self._listing(url) is not None:
            return (rows if rows is not None else self._row_jobs()).get(url)
        return self.srv.tracker().find_by_url(url)

    def save_opening(self, url: str) -> tuple[dict[str, Any], bool]:
        """An opening on the list saved as a job, as Apply saves it, and whether it's a new one."""
        item = self._listing(url) or {"url": url}
        posting = item.get("posting") or {}
        return self.srv.tracker().upsert({
            "url": url, "apply_url": posting.get("apply_url") or "",
            "title": item.get("title") or posting.get("title"), "company": item.get("company"),
            "location": item.get("location") or posting.get("location"),
            "ats": item.get("ats") or posting.get("ats"), "source": "job desk",
            "external_id": item.get("external_id") or posting.get("external_id"),
            "salary": posting.get("salary"),
            "employment_type": posting.get("employment_type") or item.get("employment_type"),
            "posted_at": posting.get("posted_at") or item.get("posted"), "description": posting.get("description"),
            **{k: (item if item.get("pay_period") else posting).get(k) for k in PAY_KEYS},
            **{k: (posting if workplace.better(posting, item) else item).get(k) for k in workplace.FIELDS},
        })

    def apply(self, urls: list[str], job_ids: list[int], submit: bool,
              notes: dict[str, Any] | None = None, by: str = "person",
              leave: Callable[[int], str] | None = None) -> tuple[list[int], list[str]]:
        """Queue these jobs. Returns the ids queued, and the titles of any already applied to,
        which are never queued again (with "Submit for me" on, that would apply twice), or
        skipped (queued once the person's Undo puts them back). Never one the person said Not interested in (until its
        Undo): their titles go in `notes["not_interested"]`. Two or more queued together go the likeliest to go all the
        way first (likely_order; `notes["ordered"]` when that changed their order); one alone keeps its place, after
        those queued before it. `by` is who queues them: "person" (their Apply), or "autopilot", which leaves
        out a job the desk has or took before. `leave`: why a job is left as it is, or "" (Claude's hand-over,
        hand_over.take: asked of each job right before it's queued; those left go in `notes["left"]`, each with why). A
        ValueError, with nothing queued, while a first setup's consents haven't been passed (setup_due), whoever asks;
        nor while desk.json hasn't been readable since the desk started (SettingsUnread), as whether they were is in
        it."""
        if self._settings_unloaded and not self.refresh_settings():
            raise SettingsUnread(_SETTINGS_UNREAD)
        if self.setup_due():
            raise ValueError(SETUP_FIRST)
        t = self.srv.tracker()
        left_out: list[str] = []
        ids = [int(j) for j in job_ids]
        made: set[int] = set()  # (the jobs this call saved: autopilot's to take)
        # (an Indeed address the person has no job for is theirs to open and apply on there, whether listed or not: a
        # job they added themselves is a tracked job, and goes as it always did)
        titles = {i["url"]: i["title"] for i in self.indeed.items}
        theirs = [str(u) for u in urls if indeed.indeed_url(str(u)) and t.find_by_url(str(u)) is None]
        if notes is not None and theirs:
            notes["indeed"] = [titles.get(u, "an opening on Indeed") for u in theirs]
        urls = [u for u in urls if str(u) not in theirs]
        rows = self._row_jobs() if any(self._listing(str(url)) is not None for url in urls) else {}
        for url in urls:
            if not re.match(r"(?i)^(https?|file)://", str(url)) or config.own_file(str(url)):
                continue  # a listing whose link isn't a web address ("javascript:…"), or is one of the desk's own files
            if self.unwanted(url, rows):  # (never saved for Apply either: by its address, or the job its row is)
                left_out.append(str((self._listing(url) or self._job_of(url, rows) or {}).get("title") or "a job"))
                continue
            tracked = t.find_by_url(url)
            if tracked is not None and self._listing(url) is None:
                ids.append(tracked["id"])  # added by Claude or by hand
                continue
            job, created = self.save_opening(url)
            ids.append(job["id"])
            if created:
                made.add(job["id"])
        # and by the job each is (by its number, or any of its addresses: one made one with a job marked on another
        # site is that job)
        kept = []
        for j in dict.fromkeys(ids):
            if t.marked_not_interested(job_id=j, listed=self.listings) is None:
                kept.append(j)
            else:
                left_out.append(str((t.get(j, with_description=False) or {}).get("title") or f"job {j}"))
        ids = kept
        if len(ids) > 1:  # (queued together: the likeliest to go all the way first, each tier in the person's order)
            jobs = {j: t.get(j, with_description=False) or {"id": j} for j in ids}
            mine, ids = ids, [job["id"] for job in likely_order([jobs[j] for j in ids])]
            if notes is not None and ids != mine:
                notes["ordered"] = True
        if notes is not None and left_out:
            notes["not_interested"] = left_out
        queued, refused = [], []
        for job_id in ids:
            if leave is not None and (why := leave(job_id)):
                if notes is not None:
                    notes.setdefault("left", []).append((job_id, why))
                continue
            begun = self.applier.runs.get(job_id)
            # (autopilot never takes over a job the desk has, the person's Apply during its pass included, nor takes
            # one the ledger holds again: it isn't queued, and whether it's sent stays as it was)
            if by == "autopilot" and (begun is not None or t.send_state(job_id)):
                continue
            # (nor one the person has: an opening can turn out to be their job only as it is saved, made one with it or
            # marked maybe the same)
            if by == "autopilot" and (why := self._not_autopilots(t, job_id, job_id in made)):
                if notes is not None:
                    notes.setdefault("left_to_person", []).append(why)
                continue
            if by == "person" and begun is not None and begun.started and begun.status not in ("queued", "running"):
                begun.in_their_hands = True  # (Apply on a job begun before: its tab may hold what they did in it)
            try:
                self.applier.enqueue(job_id, submit=submit, by=by)
                if by == "person" and len(ids) == 1:  # (their press for this job alone, never a list's)
                    self.applier.by_hand(job_id)
                queued.append(job_id)
            except KeyError:  # no such job (a stale page)
                continue
            except ValueError:
                job = t.get(job_id, with_description=False) or {}
                refused.append(job.get("title") or f"job {job_id}")
        return queued, refused

    def _not_autopilots(self, t: Any, job_id: int, made: bool) -> str:
        """Why autopilot leaves a job the tracker just gave back to the person, or "": one this call didn't save that
        is theirs (not one the desk saved and never began), or one that may be the same as another job."""
        job = t.get(job_id, with_description=False) or {}
        if not made and not (job.get("status") == "saved" and job.get("source") == "job desk"
                             and not t.aliases().get(job_id)):
            return "theirs_to_send"
        return "maybe_same" if t.maybe_same(job_id) else ""

    async def add_links(self, links: list[str], refuse: Callable[[list[str]], str] | None = None,
                        unread: Callable[[Posting, list[str]], str] | None = None) -> list[dict[str, Any]]:
        """Pasted job links (LinkedIn, Indeed, a company site): read each posting, save it to
        the tracker, and so to the list, ready for Apply. LinkedIn and Indeed usually turn
        away plain requests, so those are read in a background tab of the browser, where the
        person may be signed in. A link that leads to a posting on Indeed isn't saved: as another site's, it would be
        filled there (Indeed's own address is the person's to add). `refuse`, for the links Claude gives (hand_over):
        why a posting just read isn't saved, or "", by its addresses (its own, where it sends the applicant, and those
        its link led to, in a plain read and in the browser). `unread`: why what was read in the end, and where, isn't
        a posting (hand_over._no_posting for Claude's links, to_the_list for the page's)."""
        out: list[dict[str, Any]] = []

        def no(url: str, posting: Posting | None, landed: list[str]) -> str:
            if refuse is not None:
                return refuse([a for a in (posting and posting.url, posting and posting.apply_url, *landed) if a])
            return indeed.ON_INDEED if any(map(indeed.on_indeed, landed)) and not indeed.on_indeed(url) else ""

        for url in links:
            if not re.match(r"(?i)^(https?|file)://", url):
                out.append({"url": url, "error": "not a web address"})
                continue
            if config.own_file(url):  # its text would be saved as a posting, where Claude could read it
                out.append({"url": url, "error": "that's one of the desk's own files, not a job posting"})
                continue
            posting = None
            landed: list[str] = []  # (where the link led: each read's)
            try:
                posting = await self.fetch(url)
                landed += [str(posting.seen["landed"])] if posting.seen.get("landed") else []
                if not posting.is_useful and detect_ats(url) in ("linkedin", "indeed"):
                    posting = None  # their sign-in page, not the posting
            except Exception:  # FetchError, a timeout, an odd page: the browser gets a go
                posting = None
            if landed and (why := no(url, posting, landed)):  # (nor is that address opened in the browser)
                out.append({"url": url, "error": why})
                continue
            if posting is None or not posting.is_useful:  # or a page that builds itself with script
                try:
                    if detect_ats(url) == "icims":
                        seen = await self.srv.read_icims_posting(url)
                    else:
                        drawn, address = await self.srv.browser.background_page(url)
                        landed.append(address)
                        seen = finalize(parse_html(drawn, url))
                    if posting is None or len(seen.description) > len(posting.description):
                        posting = seen
                except Exception as e:  # report it on the page; the other links still go in
                    if posting is None:
                        out.append({"url": url, "error": f"couldn't read the posting: {_first_line(e)}"})
                        continue
            if why := no(url, posting, landed) or (unread(posting, landed) if unread is not None else ""):
                out.append({"url": url, "error": why})
                continue
            posting.company = self.srv.listed_employer(url) or posting.company
            job, _ = self.srv.tracker().upsert(posting.to_dict())
            out.append({"url": job["url"], "job_id": job["id"], "title": job.get("title"),
                        "company": job.get("company"), "status": job.get("status"), "warnings": posting.warnings})
        return out

    def answer(self, job_id: int, answers: list[dict[str, Any]]) -> str | None:
        """Fill the person's answers in. Returns a note if some couldn't be remembered (they
        still go into this application)."""
        self.applier.refuse_while_updating()  # (nothing remembered, nothing started: the desk is about to quit)
        run = self.applier.runs.get(job_id)
        if run is None or run.status != "needs_you":
            # nothing is remembered for a job that isn't asking (a stale page)
            raise ValueError("That job isn't waiting for answers any more.")
        before = self._from_before(run)
        problem = self._take_answers(run, answers)
        self._changed_here(run, answers, before)
        problem = self._agree_next_time(run, answers, self.agreed_terms) or problem
        self._note_unread_terms(run, answers)
        self._go_on(run, {question_key(str(a.get("label") or "")) for a in answers
                          if a.get("value") not in (None, "")}, pressed=True)
        self.last_carried = self.carry_on_answered(but=job_id)  # (for answer_view's "carried")
        return problem

    def _same_box(self, job_id: int) -> list[int]:
        """The other waiting jobs of this job's employer stopped on the very box the person just agreed to."""
        agreed = self.agreed_terms.get(job_id)
        return [other for other, run in self.applier.runs.items()
                if other != job_id and run.status == "needs_you"
                and any(q.get("next_time") and (t := run.terms.get(str(q.get("id"))))
                        and (t["place"], t["sha"]) == agreed for q in run.questions)]

    def _note_unread_terms(self, run: Any, answers: list[dict[str, Any]]) -> None:
        """The person agreed to terms that aren't on the read list (agreements.known): one line in the job's log."""
        yes = {question_key(str(a.get("label") or "")) for a in answers if str(a.get("value")) == "Yes"}
        for q in run.questions:
            t = run.terms.get(str(q.get("id")))
            if t and t.get("unread") and question_key(q.get("label") or "") in yes:
                self.applier._log(run, f"terms not on the read list: {t.pop('unread')}")

    @staticmethod
    def _agree_next_time(run: Any, answers: list[dict[str, Any]],
                         agreed: dict[int, tuple[str, str]] | None = None) -> str | None:
        """The person's own press of "Agree to these same terms next time" on a card, with their Yes to the box: the
        fingerprint of the terms the card showed kept (agreements.py). Only from the page's card: no tool of Claude's
        sends it. Returns a note where it couldn't be kept: the box has other terms now than were shown, or the file
        couldn't be written."""
        note = None
        for a in answers:
            if a.get("agree_next") is not True or str(a.get("value")) != "Yes":
                continue
            which = str(a.get("terms_id") or "")
            t = run.terms.get(which)
            if (not t or t["sha"] != a.get("terms_sha")
                    or not any(str(q.get("id")) == which and q.get("next_time") for q in run.questions)):
                note = ("I didn't keep “agree next time”: these aren't the terms the card showed. Read them "
                        "again next time.")
                continue
            try:
                agreements.add(t["place"], t["employer"], t["label"], t["sha"])
                if agreed is not None:
                    agreed[run.job_id] = (t["place"], t["sha"])
            except (OSError, ValueError):
                note = "I couldn't keep “agree next time” on this computer, so I'll ask you again next time."
        return note

    def _from_before(self, run: Any) -> dict[str, str]:
        """The answers a card shows as answered from before, by their questions' keys."""
        with contextlib.suppress(Exception):
            return {question_key(run.questions[i].get("label") or ""): said for i, said in
                    from_before.answers(run, config.Profile.load(), self._run_job(run)).items()}
        return {}

    @staticmethod
    def _changed_here(run: Any, answers: list[dict[str, Any]], before: dict[str, str]) -> None:
        """An answer from before the person changed on the card, remembered: this application gets it all the same,
        where what answered the question before (a common question, the profile) would still come first."""
        for a in answers:
            key, value = question_key(str(a.get("label") or "")), a.get("value")
            if key in before and value not in (None, "", before[key]):
                run.once[key] = value

    def _take_answers(self, run: Any, answers: list[dict[str, Any]], kept_keys: set[str] | None = None,
                      keep_account: bool = False) -> str | None:
        """The person's answers for a stopped job's card, each remembered or kept for this application only (the rules
        of `answer`). Returns a note if some couldn't be remembered. `kept_keys` collects the keys of the answers
        remembered in answers.yaml (which leave no entry in run.once). `keep_account` (the Questions sheet, whose saves
        each hold only the rows answered): a save holding none of the account form's security answers keeps those an
        earlier save gave, where a card, which sends every question it shows, sets them anew."""
        answers, problem = self._told_apart(run, answers)
        # (a box the desk ticked from memory, answered on a card since, is the person's: never unticked after)
        answered = {question_key(str(a.get("label") or "")) for a in answers if a.get("value") not in (None, "")}
        for q in run.questions:
            if question_key(q.get("label") or "") in answered:
                run.from_terms.pop(str(q.get("id")), None)
        # (an answer sent as "use it" for a suggested one: its value is the offer's, taken here, never the page's; one
        # with no offer refuses the whole answer before anything is filled)
        # (and only while the job is at the questions stop the offer was made for, the question on its card: a stale
        # page's "use it" fills nothing)
        used: dict[str, dict[str, str]] = {}
        offered = {question_key(q.get("label") or "") for q in run.questions if q.get("similar")}
        for a in answers:
            if a.get("use_similar") is True:
                key = question_key(str(a.get("label") or ""))
                offer = run.similar.get(key)
                if offer is None or run.need != "questions" or key not in offered \
                        or offer.get("stop") != repr(run.paused_at):
                    raise ValueError("That question has no suggested answer any more.")
                used[key] = offer
        # an account form's security questions, the person's for that form alone: kept apart (Run.account_answers),
        # never remembered, never among the application's answers, never shown again. By each box's own key, as the
        # card sends it, or by its label alone where that's one box's (a page from before)
        own = [placed_key(q) for q in run.questions if q.get("account")]
        bare = [question_key(q.get("label") or "") for q in run.questions if q.get("account")]
        account = {**{b: k for b, k in zip(bare, own) if bare.count(b) == 1}, **{k: k for k in own}}
        given = {account[question_key(str(a.get("label") or ""))]: a.get("value") for a in answers
                 if question_key(str(a.get("label") or "")) in account and a.get("value") not in (None, "")}
        if given and len(given) < len(own):  # (all of them, or none: the form takes them together)
            raise ValueError("Answer each of its security questions here, or none of them (and fill them in in the "
                             "desk's browser window).")
        if given or not keep_account:
            run.account_answers = given
        # (the card's questions by their keys: a box's own, and its label's)
        # (a job's or school's own by its box's key: its label's only where no other question of the card has it)
        by_label: dict[str, list[dict[str, Any]]] = {}
        for q in run.questions:
            by_label.setdefault(question_key(q.get("label") or ""), []).append(q)
        on_card = {k: q for q in run.questions for k in (question_key(q.get("label") or ""), placed_key(q))}
        for key, same in by_label.items():
            on_card[key] = next((q for q in reversed(same) if not autofill.one_entrys(q)), same[-1])
        prof = None  # (the person's employers, for whose ID a box asks: employer_id_box)
        with contextlib.suppress(Exception):
            prof = config.Profile.load()
        for a in answers:
            label, value = str(a.get("label") or ""), a.get("value")
            if not label or question_key(label) in account:
                continue
            if question_key(label) in used:
                value = used[question_key(label)]["answer"]
            if value in (None, ""):
                # (an optional ID at this employer left empty on a questions card with Remember ticked, sent with
                # Fill these in: left empty at this employer from now on. Carry on leaves it for this job alone)
                if run.need == "questions" and a.get("remember") is True \
                        and (said := self._keep_left_empty(run, label)):
                    problem = f"{problem} {said}" if problem else said
                continue
            if any(autofill.no_only_entry(part) for part in label.split(" | ")) \
                    and autofill.polarity(str(value)) is not False:
                # (a Yes to having a record, remembered or not: a No kept before is no longer what they say)
                with contextlib.suppress(ValueError):  # (an answers file that can't be read: nothing goes in from it)
                    config.forget_records()
            # (an ID typed in stays out of reports and the history for the whole run, whatever becomes of the answer)
            if autofill.typed_id(on_card.get(question_key(label)) or {"label": label}):
                run.ids_typed.add(str(value))
            # (answered again: a box the site had emptied of it, left empty while optional, is filled again)
            its = on_card.get(question_key(label))
            for box, asked in list(run.once_left.items()):
                if question_key(label) in (box, asked) or its is not None and own_key(its) == box:
                    del run.once_left[box]
            if its is not None and autofill.one_entrys(its):
                # one past job's or school's: for that one in this application, whatever Remember says. Remembered by
                # its words it would go in at other employers, as their "Available Start Date"'s answer or another job's
                said = ""
                if question_key(label) != placed_key(its) and len(by_label[question_key(label)]) > 1:
                    said = (f'"{label}" is asked about more than one job or school on this form, so your answer '
                            "wasn't used. Answer each one in its own box on the card.")
                else:
                    run.once[own_key(its)] = value
                    if a.get("remember") is True:
                        said = (f'Your answer to "{its.get("label") or ""}" is used for this application only: it is '
                                "about one job or school on this form.")
                if said and said not in (problem or ""):
                    problem = f"{problem} {said}" if problem else said
                continue
            if value == TAKE_OUT and its is not None:
                # (the person's word for this application alone: never an answer, never kept)
                run.take_out[own_key(its)] = str(its["skill_row"])
                run.once.pop(own_key(its), None)
                continue
            if its is not None and its.get("skill_row"):
                run.take_out.pop(own_key(its), None)
            # (never remembered: one box's own answer, nor several ticked, this application's alone as its card says)
            if a.get("remember", True) and " | " not in label and not isinstance(value, list):
                # an ID at this employer (a text box's) is remembered as it was given, for this employer alone
                # (answers.yaml's `at`): it's never another's (with no employer named, it's for this application
                # only). A text box whose words alone would ask the person's ID here but that is another's or someone
                # else's (an "Employee ID" under References) is for this application only: remembered by its words, it
                # would go into their own ID's box. A list or a tick box is remembered as any other question. Any other
                # answer naming this employer ("Acme website") is remembered as "Company Website", or not at all: it
                # isn't the answer at another employer's
                if autofill.asks_citizenship_status(label):
                    # a citizenship status is the person's status in the country this job is in, picked in that
                    # country's own list where the list has two levels ("Canada", then "Permanent Resident"): neither
                    # answer alone is another employer's, or another country's, so it's for this application only
                    said = (f'Your answer to "{label}" is used for this application only: a citizenship status is '
                            "asked for the country the job is in.")
                    if said not in (problem or ""):
                        problem = f"{problem} {said}" if problem else said
                    run.once[question_key(label)] = value
                    continue
                employer = {"company": run.company}
                card_box = on_card.get(question_key(label)) or {"label": label}
                why = autofill.kept_for_one_application(label, str(card_box.get("kind") or "text"),
                                                        card_box)
                words = f"{card_box.get('words_before') or ''} {card_box.get('about') or ''}".strip()
                if not why and autofill.named_by_its_choices(card_box):
                    why = ("the form gives this question no name of its own, so the desk can't tell it from another "
                           "with the same choices.")
                if not why and agrees_to({**card_box, "words_before": words}, value):
                    why = "an agreement like this is yours to give each time."
                if not why and autofill.no_only_entry(label) and autofill.polarity(str(value)) is not False:
                    why = "a Yes to this is asked each time."
                if why:
                    # (a job's number, a bare follow-up, an identity number: never given again from memory, so never
                    # kept, nor listed on the Your answers page as if it were)
                    said = f'Your answer to "{label}" is used for this application only: {why}'
                    problem = f"{problem} {said}" if problem else said
                    run.once[question_key(label)] = value
                    continue
                id_box = autofill.employer_id_box(card_box, employer, prof) is True
                own_id = id_box and autofill.id_names_this_employer(card_box, employer)
                if id_box and not own_id:
                    # (its words may name another organization's ID, "Microchip Employee ID": asked, and its answer
                    # for this application only, as its card says)
                    run.once[question_key(label)] = value
                    continue
                mistaken = not id_box and card_box.get("kind", "text") in ("text", "textarea") \
                    and autofill.employer_id_box({"label": label}, employer, prof) is True
                if own_id:
                    kept = value if autofill.norm(run.company) else None
                else:
                    kept = None if mistaken else autofill.answer_to_remember(label, value, run.company)
                if kept is None:
                    said = (f'Your answer to "{label}" is used for this application only: the job names no employer.'
                            if own_id else
                            f'Your answer to "{label}" is used for this application only: on another form, those '
                            f"words ask for your own ID at {run.company}." if mistaken else
                            f'"{value}" names {run.company}, so it\'s used for this application only, not remembered.')
                    problem = f"{problem} {said}" if problem else said
                    run.once[question_key(label)] = value
                    continue
                try:
                    # (under another person's or thing's section, with it: given under that section alone)
                    section = str(card_box.get("section") or "")
                    config.save_answer(label, kept, run.company, at=run.company if own_id else "",
                                       matched=used.get(question_key(label), {}).get("earlier", ""),
                                       section=section if autofill.anothers_section(section) else "",
                                       # (one answer for every box of these words on the card: kept as the
                                       # high school's only where each of them is one)
                                       study="high_school" if prof is not None and all(
                                           autofill.high_school_study(q, prof)
                                           for q in by_label.get(question_key(label)) or [card_box]) else "")
                    if kept_keys is not None:
                        kept_keys.add(question_key(label))
                    self._remembered_here(run, question_key(label), its)
                    if kept == value and not (its or {}).get("twin") \
                            and not (prof is not None and autofill.keeps_the_pick(prof, label, card_box)):
                        run.once.pop(question_key(label), None)  # an earlier answer for this application only
                        continue
                    # (remembered in its general form: this application gets the choice as picked, which a
                    # list with two of the employer's own sites can't be told from "Company Website")
                except (ValueError, OSError) as e:
                    problem = f"Couldn't remember your answers ({e}); they're used for this application only."
            run.once[question_key(label)] = value
        return problem

    def _remembered_here(self, run: Any, key: str, asked: dict[str, Any] | None) -> None:
        """A card's answer was remembered: which boxes it asked (Run.remembered), so that in this application no other
        box with the same words takes it (autofill.not_asked)."""
        boxes, new = run.once_boxes.get(key), key not in run.remembered
        ids = boxes.ids if boxes is not None else {str((asked or {}).get("id"))}
        run.remembered[key] = run.remembered.get(key, set()) | ids
        if new:
            _keep_asked_once(self.srv, run)

    @staticmethod
    def _told_apart(run: Any, answers: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
        """The answers the desk can tell the box of, and what's said of the others. Several boxes that one key answers
        (rows with no words of their own) take one answer: two different ones are never put one over the other, nor one
        given for one box put in the rest, a box of the page the card didn't ask about too (`alike`: how many the fill
        would put it in). The card's other answers go in all the same; where none is left, refused (ValueError)."""
        boxes: dict[str, list[str]] = {}
        alike: dict[str, int] = {}
        for q in run.questions:
            if q.get("twin"):
                key = placed_key(q)
                boxes.setdefault(key, []).append(str(q.get("label") or ""))
                alike[key] = max(alike.get(key, 0), int(q.get("alike") or 0))
        # (words alone never say which box of a row's: an answer sent so would go to them all, or be remembered)
        bare = {question_key(q.get("label") or "") for q in run.questions if q.get("twin")} - {
            question_key(q.get("label") or "") for q in run.questions if not q.get("twin")} - set(boxes)
        offered = {placed_key(q) for q in run.questions if q.get("take_out")}
        # (one whose answer was held back already: the person's to fill in the browser, as its card says)
        theirs = {k: str(q.get("label") or "") for q in run.questions if q.get("in_browser")
                  for k in (placed_key(q), once_key((), q))}
        given: dict[str, list[str]] = {}
        for a in answers:
            if a.get("value") not in (None, ""):
                given.setdefault(question_key(str(a.get("label") or "")), []).append(str(a["value"]))
        untold: dict[str, str] = {}  # (the keys whose answers aren't used: their question, as the form asks it)
        undone: set[str] = set()  # (and those that would take out a row the desk can't)
        for key, values in given.items():
            labels = boxes.get(key, [])
            total = max(len(labels), alike.get(key, 0))
            if TAKE_OUT in values and key not in offered:
                undone.add(key)
            elif key in theirs:
                untold[key] = theirs[key]
            elif key in bare:
                untold[key] = next(str(q["label"]) for q in run.questions if question_key(q.get("label") or "") == key)
            elif total > 1 and (len(labels) < total or len(values) < total or len(set(values)) > 1):
                untold[key] = labels[0]
        if not untold and not undone:
            return answers, None
        said = []
        if untold:
            named = " and ".join(f'"{label}"' for label in dict.fromkeys(untold.values()))
            said.append(f"The form asks {named} in more than one row and the desk can't tell those rows apart, so your "
                        "answer to it wasn't used. Answer it in the desk's browser window, then Carry on.")
        if undone:
            said.append("The desk can't take that skill out here. Delete it in the desk's browser window, then "
                        "Carry on.")
        told = [a for a in answers if question_key(str(a.get("label") or "")) not in {*untold, *undone}]
        if not any(a.get("value") not in (None, "") or a.get("use_similar") for a in told):
            raise ValueError(" ".join(said))
        return told, " ".join(said)

    def _go_on(self, run: Any, given: set[str], *, pressed: bool) -> None:
        """Send a job whose card is answered on (`given`: the keys the person answered). `pressed`: the person's own
        answer, so it goes even while the queue is paused and takes the queue from another job held for them. Without
        it (carry_on_answered), the job only goes to the front of the queue: it waits while the queue is paused, and
        never takes the queue from a job held for a sign-in."""
        # (an optional question of theirs on the card that they left empty, an ID at this employer: left empty from
        # here on, never asked again for the job)
        self.applier.went_on_from_card(run, given)
        if run.started and not run.put_away:  # (one put away has no tab to have done anything in)
            # (its tab may hold what they did while its card was up: a file kept there is theirs)
            run.in_their_hands = True
        queued = self.applier.enqueue(run.job_id, submit=run.submit, front=True)
        if pressed:
            self.applier.go_on_for(queued)
            self.applier.pressed.add(run.job_id)  # (answered on its card: it goes even while the queue is paused)

    def _answered(self, run: Any, q: dict[str, Any], prof: config.Profile, job: dict[str, Any],
                  kept: set[str] | None = None, looked: from_before.Looked | None = None) -> bool:
        """Is this question of a stopped job's card answered now: by the person (an answer of theirs for this
        application, or one just remembered: `kept`), or by autofill.resolve_field, the very function the fill uses,
        with an answer the box's own choices have (a tick box: one that says yes or no)? Fills nothing."""
        label = q.get("label") or ""
        if {once_key(run.once, q), own_key(q)} & set(run.once) or own_key(q) in run.take_out \
                or kept and not autofill.one_entrys(q) and question_key(label) in kept \
                and not autofill.not_asked(q, run.remembered):
            return True
        ans = from_before.found(run, q, prof, job, looked)
        if ans is None:
            return False
        if q.get("options"):
            return autofill.choose_option(ans.value, q["options"]) is not None
        if q.get("kind") == "checkbox":
            return autofill.polarity(ans.value) is not None
        return True

    def carry_on_answered(self, but: int | None = None) -> list[int]:
        """Carry on the waiting jobs whose every question is answered now (an answer remembered on another card, a
        common question or a fact about the person's background saved, the sheet), or which have the resume they
        stopped for (one just made or picked on the page). Only a job stopped for its questions alone (code
        "questions") or for a missing resume with nothing else wanting but those (_waits_for_this), not held for the
        queue, restarted or waiting to try again, whose card holds no question that is the person's alone (a refused
        answer, an account form's, an ID at this employer, one about their own details). Each question is answered when
        the person answered it or the fill's own resolve_field answers it, so nothing is answered that the fill
        wouldn't. Sent on once a stop (Run.rechecked),
        at the front of the queue but not pressed: it waits while the queue is paused. Returns the jobs sent on."""
        if self.applier.updating:
            return []
        try:
            prof = config.Profile.load()
        except Exception:  # (a profile that doesn't read: nothing is answered from it)
            return []
        sent: list[int] = []
        for run in list(self.applier.runs.values()):
            if run.job_id == but or not self._waits_for_this(run, prof):
                continue
            job = self._run_job(run)
            # (_given: never round again for one the page didn't take, which its card asks)
            if not all(self._given(run, q, prof, job) for q in run.questions):
                continue
            if self._carry(run):
                sent.append(run.job_id)
        return sent

    @classmethod
    def _waits_for_this(cls, run: Any, prof: config.Profile) -> bool:
        """Does a waiting job wait for answers alone, or for a resume the profile has by now and nothing else but
        answers (_may_carry)?"""
        return cls._may_carry(run) and (not run.wants_resume or bool(prof.document_files("resume")))

    @staticmethod
    def _may_carry(run: Any) -> bool:
        """May a waiting job go on by itself once its questions are answered, or once there is a resume where it stopped
        for one? Never one held for the queue, restarted, waiting to try again, sent on from this stop before, that may
        have been sent or was led off its application, or whose card holds a question that is the person's alone."""
        if run.status != "needs_you" or run.blocking or run.left_at_restart or run.retry_at \
                or run.rechecked == run.paused_at or run.maybe_sent or run.led_off:
            return False
        if any(q.get(k) for q in run.questions for k in ("error", "account", "about", "employer_id")):
            return False
        if run.need == "questions" and run.code == "questions":
            return bool(run.questions)
        return run.wants_resume == "only" and not any(q.get("in_browser") for q in run.questions) \
            and not (run.pressed_before or run.looks_sent or run.seen_sent)

    def _carry(self, run: Any) -> bool:
        """Send a waiting job on by itself, once a stop: False where it was marked finished or skipped meanwhile, and
        for a begun one while its server is left alone (its card stays; a queued one would lose it)."""
        if run.started and self.applier.server_wait(run):
            return False
        run.rechecked = run.paused_at
        said = ("you have a resume now, so it carries on by itself" if run.wants_resume else
                "every question on its card is answered now, so it carries on by itself")
        try:
            self._go_on(run, set(), pressed=False)
        except (KeyError, ValueError):  # (it stays as it is)
            return False
        self.applier._log(run, said)
        return True

    def _answered_meanwhile(self, run: Any) -> None:
        """A job's pass has just stopped for the person (Applier.stopped). Where all it waits for came while it was
        being filled (an answer given on another card, a resume), it carries on by itself as if it had stopped before
        that: only on answers its card shows as answered from before (from_before.answers), so never on one the fill
        had and the page didn't take, and never twice on the same answers."""
        if self.applier.updating or run.need not in ("questions", "stuck") or not (run.questions or run.wants_resume):
            return
        prof = config.Profile.load()
        if not self._waits_for_this(run, prof) or run.wants_resume and run.filled_with == config.answers_key():
            return
        given = from_before.answers(run, prof, self._run_job(run))
        now = {f"{own_key(run.questions[i])} | {said}" for i, said in given.items()}
        if len(given) < len(run.questions) or now and now <= run.carried_for:
            return
        run.carried_for |= now
        self._carry(run)

    def _settled(self, run: Any, q: dict[str, Any], prof: config.Profile, job: dict[str, Any]) -> bool:
        """A question on a card the sheet's answers settle: an account form's security question the person answered
        (for that form alone), an optional question of theirs (an ID at this employer) that a card's Fill these in
        leaves empty too, or one _answered: by the person for this application, or by what the fill itself finds (a
        remembered answer only where autofill.resolve_field gives it at this employer)."""
        if q.get("account"):
            return placed_key(q) in run.account_answers or question_key(q.get("label") or "") in run.account_answers
        if q.get("employer_id") and not q.get("required"):
            return True
        return self._answered(run, q, prof, job)

    def _given(self, run: Any, q: dict[str, Any], prof: config.Profile, job: dict[str, Any],
               looked: from_before.Looked | None = None) -> bool:
        """Is this question of a waiting job's card answered (the Questions sheet leaves it out)? An account form's
        security question by the answers given for that form; any other as _answered, but an optional ID left empty."""
        if q.get("account"):
            return self._settled(run, q, prof, job)
        # (nor one whose answer the fill had and the page didn't take: asked, here and on its card)
        return self._answered(run, q, prof, job, looked=looked) and (
            own_key(q) not in run.wont_take or from_before.answer(run, q, prof, job, looked) is not None)

    def _card_answered(self, run: Any, question: dict[str, Any]) -> bool:
        """Is this question of a card's answered for its application already (the day's summary doesn't time it)?"""
        try:
            return bool(self._given(run, question, config.Profile.load(), self._run_job(run)))
        except Exception:
            return False

    def _run_job(self, run: Any, tracker: Any = None) -> dict[str, Any]:
        """The job a stopped run applies to, as the fill reads it (the tracker's row, its company the run's)."""
        job: dict[str, Any] = {"company": run.company}
        with contextlib.suppress(Exception):
            job = {**((tracker or self.srv.tracker()).get(run.job_id, with_description=False) or {}), **job}
        return job

    async def sheet_view(self, request: Request) -> Response:
        """The Questions sheet's save ({"answers": [{job_id, label, value, remember}]}, one item for each job a
        merged row fills): each job's items go through _take_answers as its own card's would, so nothing is remembered
        that a card wouldn't remember. A job whose card is then fully answered goes on as if the person pressed Fill
        these in on it; the others are checked by carry_on_answered. Answers {"ok", "sent", "carried", "notes",
        "problems"}."""
        if not self._allowed(request, api=True):
            return self._forbidden()
        try:
            self.applier.refuse_while_updating()
            body = await self._body(request)
            items = body.get("answers") or []
            if not isinstance(items, list) or not all(
                    isinstance(a, dict) and isinstance(a.get("job_id"), int) and not isinstance(a.get("job_id"), bool)
                    and isinstance(a.get("label"), str) and isinstance(a.get("value"), str) for a in items):
                raise ValueError("answers should be a list of jobs, questions and answers")
        except (KeyError, ValueError) as e:
            return self._bad(e)
        by_job: dict[int, list[dict[str, Any]]] = {}
        for a in items:
            by_job.setdefault(a["job_id"], []).append({"label": a["label"], "value": a["value"],
                                                       "remember": a.get("remember") is not False})
        notes: list[str] = []
        problems: list[str] = []
        sent: list[int] = []
        taken: list[tuple[Any, list[dict[str, Any]], set[str]]] = []
        gone = "That job isn't waiting for answers any more."
        for job_id, given in by_job.items():
            run = self.applier.runs.get(job_id)
            on_card = {k for q in (run.questions if run is not None else []) for k in
                       (question_key(q.get("label") or ""), placed_key(q))}
            if run is None or run.status != "needs_you" or run.need != "questions" \
                    or any(question_key(a["label"]) not in on_card for a in given):
                if gone not in problems:
                    problems.append(gone)
                continue
            kept: set[str] = set()
            try:
                note = self._take_answers(run, given, kept, keep_account=True)
            except ValueError as e:
                problems.append(str(e))
                continue
            if note:
                notes.append(note)
            taken.append((run, given, kept))
            self.applier.attended(job_id)
        # (then, every job's answers taken: whether each is settled is read from answers.yaml as the save left it)
        prof: config.Profile | None = None
        with contextlib.suppress(Exception):  # (a profile that doesn't read: each job waits on its card)
            prof = config.Profile.load()
        for run, given, kept in taken:
            if prof is None:
                break
            job = self._run_job(run)
            # (an answer remembered just now that the fill doesn't give here, one it keeps to the employer it was given
            # for, whose entry another job's answer in this save replaced: this application keeps it, so the job never
            # goes on only to stop again on the same question)
            for a in given:
                key = question_key(a["label"])
                asked = next((q for q in run.questions if key in (question_key(q.get("label") or ""), placed_key(q))),
                             None)
                if key in kept and a["value"] != "" and asked is not None and not asked.get("account") \
                        and not self._answered(run, asked, prof, job):
                    run.once[key] = a["value"]
            if run.questions and all(self._settled(run, q, prof, job) for q in run.questions):
                self._go_on(run, {question_key(a["label"]) for a in given if a["value"] != ""}, pressed=True)
                sent.append(run.job_id)
        carried = self.carry_on_answered()
        return JSONResponse({"ok": True, "sent": sent, "carried": carried, "notes": notes, "problems": problems})

    def _keep_left_empty(self, run: Any, label: str) -> str | None:
        """An optional question of the person's own on a questions card (their ID at this employer: "employer_id") left
        empty with its Remember ticked and Fill these in pressed, the person's own choice: kept so in answers.yaml (an
        entry `at` this employer with no answer), so it's never asked at this employer again
        (autofill._left_at_employer) until they ask Claude to clear it, or put the ID in the profile's
        history.employee_ids. Returns a note if that couldn't be kept."""
        asked = next((q for q in run.questions
                      if question_key(label) in (placed_key(q), question_key(q.get("label") or ""))), None)
        # (and only one whose words name this employer's own ID, "own_id": one that may be another's is this job's)
        if asked is None or not asked.get("employer_id") or not asked.get("own_id") or " | " in label \
                or not autofill.norm(run.company):
            return None
        try:
            config.save_answer(label, None, run.company, at=run.company)
        except (ValueError, OSError) as e:
            return f"Couldn't remember that you left “{label}” empty ({e}); it's left empty for this application only."
        return None

    # ------------------------------------------------------------- state
    @staticmethod
    def _profile() -> tuple[config.Profile, str | None]:
        """The profile as the state reads it, and why it can't be read where it can't (an empty one then)."""
        try:
            return config.Profile.load(), None
        except Exception as e:  # a typo in profile.yaml: said on the page, which keeps working
            return config.Profile({}), _first_line(e)

    def state(self) -> dict[str, Any]:
        # (the page's filters and switches are only defaults until desk.json is read; and a first setup under way here
        # may have been finished on another open desk)
        if self._settings_unloaded or self.setup_left:
            self.refresh_settings()
        prof, profile_problem = self._profile()
        try:
            return self._state(prof, profile_problem, self.srv.tracker(), None)
        except sqlite3.Error as e:
            # a tracker.db that isn't a database any more (or one another program holds past the wait): said on the
            # page, which keeps working without the jobs it holds, instead of failing every poll and staying blank
            # (the review of Oct 18)
            return self._state(prof, profile_problem, _NoJobs(), _first_line(e))

    def wire(self, have: str, rev: str) -> bytes:
        """The state as the page is sent it: {"same": rev} where nothing it has is out of date; else the whole of it,
        without the openings where it has them already (`have`, their listings_rev). The openings go without their
        runs, which go beside them for the page to join on. A state not made here (no _Rows) goes whole."""
        said = self.state()
        rows = said.get("listings")
        if not isinstance(rows, _Rows):
            return _json(said)
        listings_rev, listed = rows.sent()
        small = {k: v for k, v in said.items() if k != "listings"}
        small["listings_rev"] = listings_rev
        small["runs"] = {r["job_id"]: r["run"] for r in rows if r["run"] is not None}
        body = _json(small)
        now = _digest(body)
        if now == rev:
            return _json({"same": now})
        head = b'{"rev":"' + now.encode() + b'",'
        if have == listings_rev:
            return head + body[1:]
        return head + b'"listings":' + listed + b"," + body[1:]

    def _restored(self) -> str | None:
        """The notice about jobs back in the queue after a restart, with a line before it when the restart was an
        update this desk's Update button installed (said in that desk alone, which noted it as it started)."""
        said = self.applier.restored_notice()
        if said and self.updates.updated_to:
            return f"The Job Desk was updated to {self.updates.updated_to}. {said}"
        return said

    def _rows(self, prof: config.Profile, profile_problem: str | None, settings: config.Settings,
              t: Any, since: float | None) -> dict[str, Any]:
        """What the openings and the tracker come to (_make_rows), made again only when something it's made from has
        changed: the openings, the tracker, the profile and the saved answers, the data files, the day. Anything else
        that goes by the clock is at most ROWS_FOR seconds old."""
        key = (t, t.stamp(), self._listed, len(self.listings), self.indeed.changes, len(self.found), since,
               prof.made_from, profile_problem, config.data_stamp(),
               config.file_key(config.data_file("desk_handled.yaml")), _local_day(), int(time.time() // ROWS_FOR))
        kept = self._rows_kept
        if kept is not None and kept[0] == key:
            return kept[1]
        made = self._make_rows(prof, profile_problem, settings, t, since)
        self._rows_kept = (key, made)  # (the key as it was before: a write made meanwhile is seen next time)
        return made

    def _make_rows(self, prof: config.Profile, profile_problem: str | None, settings: config.Settings,
                   t: Any, since: float | None) -> dict[str, Any]:
        """The openings' rows, without their runs (state() joins them on), with what goes with them: the job numbers
        they cover, the person's applications, what's worked, the counts and the home town."""
        rows, seen = [], set()
        listings = self.listings  # (replaced whole, so this stays one list though a search ends meanwhile)
        handled = config.handled_employers()  # (where the desk goes all the way, in the live check)
        tracked_at = [t.find_by_url(item["url"]) for item in listings]
        # one row per posting: an opening on the employer's site that Claude saved from Indeed already is that job's
        # row (Apply makes them one job, applied for on the employer's site: Tracker.upsert)
        copies = iter(t.same_posting([item for item, job in zip(listings, tracked_at) if job is None]))
        also = t.aliases()
        # the openings the person said Not interested in (shown only in that group of the bar), and the employers they
        # said it of for reason Company, whose other openings score lower
        marks = t.not_interested_marks(listings)  # (by the job each row is too: NotInterested)
        employers = unwanted_employers(marks)
        # the person's home town, for each opening's distance ("Within __ miles"), or why there's none
        home, home_problem = places.home(prof)
        if profile_problem:  # (a profile.yaml that doesn't read: not one without a home town)
            home_problem = ("Within N miles can't find your home town just now: your profile can't be read "
                            f"({profile_problem}).")
        # what worked before: the person's own applications' outcomes, counted here each time (outcomes.py), for the
        # What's working card and, unless settings.learn_from_responses is off, each opening's "worked before" part
        titles = target_titles(prof)
        learned = outcomes.learn([{**o, "ats": system_of(None, o)["key"]} for o in t.outcomes()], titles,
                                 (lambda j: _miles(places.away(home, j.get("location")))) if home else None)

        def lean(row: dict[str, Any], item: dict[str, Any] | None, job: dict[str, Any] | None) -> int:
            """Where what worked before places the row (recommend.worked_before: its fit's `rank` and `placed`, its
            score as it was), and the points of order that is."""
            if not settings.learn_from_responses or not learned.overall.n or not isinstance(row["fit"], dict):
                return 0
            said = {"company": row["company"], "title": row["title"], "ats": row["system"]["key"],
                    "source": (job or {}).get("source") or "job desk",
                    "workplace": (item or {}).get("workplace") or (job or {}).get("workplace"),
                    **{k: ((item or {}) if (item or {}).get("pay_period") else (job or {})).get(k) for k in PAY_KEYS}}
            row["fit"] = worked_before(row["fit"], learned, outcomes.keys_of(said, titles, _miles(row["miles"])))
            return int(row["fit"].get("rank", row["fit"].get("score", 0)) - row["fit"].get("score", 0))

        def news(url: str, job: dict[str, Any] | None) -> tuple[float | None, bool]:
            """When an opening was first saved (found by a search, or saved to the tracker), and whether it's New: first
            saved since the visit before this one, and not sent or skipped since (one with a run is no news either:
            state() joins the runs on)."""
            at = [s for s in (self.found.get(url), _iso_seconds(job.get("created_at")) if job else None)
                  if s is not None]
            first = min(at) if at else None
            return first, (since is not None and first is not None and first > since
                           and (job is None or job.get("status") not in DONE))

        kinds: dict[str, str] = {}  # (each opening's employment type words, for same_job)
        moved: list[int] = []  # (each row's points of order from what worked before: lean)
        for item, job in zip(listings, tracked_at):
            copy = next(copies) if job is None else None
            job = job or copy
            jid = job["id"] if job else None
            seen.add(jid)
            said = marks.mark(item["url"], job, also.get(jid, []) if jid is not None else ()) if marks else None
            first, new = news(item["url"], job)
            kinds[item["url"]] = str(item.get("employment_type") or (item.get("posting") or {}).get("employment_type")
                                     or (job or {}).get("employment_type") or "")
            rows.append({
                "url": item["url"], "title": item.get("title"), "company": item.get("company"),
                "location": item.get("location"), "posted": item.get("posted"),
                "as_of": _seconds(item.get("as_of")),
                "posted_days": days_since(str(item.get("posted") or "")),
                "pay": pay_of(item, job), "ats": item.get("ats") or (job or {}).get("ats") or "",
                "system": system_of(item, job), "workplace": workplace_of(item, job),
                "job_types": job_types_of(item, job),
                "miles": places.away(home, item.get("location"), (item.get("posting") or {}).get("location"),
                                     (job or {}).get("location")) if home else None,
                "fit": item.get("fit") if said else fit_for(item.get("fit"), item.get("company"), employers),
                "notes": item.get("notes") or [], "job_id": jid, "status": job["status"] if job else None,
                # (saved only by the desk's Apply, never begun: Clear the queue took it out, say. An opening as any,
                # which the filters hide; never the person's own, as one Claude saved for them is, made one with it)
                "desk_saved": bool(job and job.get("status") == "saved" and job.get("source") == "job desk"
                                   and not also.get(jid)),
                "run": None,
                "handled": str(item.get("company") or "").strip().casefold() in handled,
                "also_on": _also_on(([copy["url"]] if copy else []) + (also.get(jid, []) if jid is not None else [])),
                "saved_at": first, "new": new and not said,
                "not_interested": {"reason": said["reason"], "at": said["at"]} if said else None,
            })
            moved.append(lean(rows[-1], item, job))
        tracked = t.list(limit=300)
        # what the person applied to, and where each stands (the page's My applications): the newest email logged for
        # it, how many there are, whether it's time to follow up, and its group
        heard = t.last_heard()
        # (who sent it, as the ledger has it: one autopilot only took, and the person sent on the site, is theirs)
        theirs = {r["job_id"] for r in t.sends() if r["by"] == "autopilot" and r["state"] != "taken"}
        applications = [{**{k: j.get(k)
                            for k in ("id", "title", "company", "url", "status", "applied_at", "updated_at",
                                      "location")},
                         **({"by": "autopilot"} if j["id"] in theirs else {}),
                         **standing(j, heard.get(j["id"]), settings.follow_up_days)}
                        for j in tracked if j["status"] in APPLICATION_STATUSES]
        # jobs added another way (Claude from Indeed or LinkedIn, or by hand) and not finished yet
        for brief in tracked[:200]:
            if brief["id"] in seen or brief["status"] not in ("saved", "in_progress", "ready_to_submit"):
                continue
            job = t.get(brief["id"]) or brief
            seen.add(job["id"])
            listing = {"title": job.get("title"), "location": job.get("location"), "posted": job.get("posted_at"),
                       **{k: job.get(k) for k in PAY_KEYS}}
            said = marks.mark(job["url"], job, also.get(job["id"], [])) if marks else None
            fit = score_listing(listing, prof, job.get("description") or "").to_dict()
            first, new = news(job["url"], job)
            rows.append({
                "url": job["url"], "title": job.get("title"), "company": job.get("company"),
                "location": job.get("location"), "posted": job.get("posted_at"),
                "posted_days": days_since(str(job.get("posted_at") or "")),
                "pay": pay_of(None, job), "ats": job.get("ats") or "", "system": system_of(None, job),
                "workplace": workplace_of(None, job), "job_types": job_types_of(None, job),
                "miles": places.away(home, job.get("location")) if home else None,
                "fit": fit if said else fit_for(fit, job.get("company"), employers), "notes": [],
                "job_id": job["id"], "status": job["status"], "run": None, "added": True,
                "handled": str(job.get("company") or "").strip().casefold() in handled,
                "also_on": _also_on(also.get(job["id"], [])),
                "saved_at": first, "new": new and not said,
                "not_interested": {"reason": said["reason"], "at": said["at"]} if said else None,
            })
            moved.append(lean(rows[-1], None, job))
        if any(moved):
            # what worked before moves rows in the list's order (the page's Fit; their scores don't change): the
            # openings by the score their search gave them and those points; the jobs added another way, kept in their
            # own order after them, by the points alone
            opened = len(listings)
            base = [item["fit"].get("score") or 0 if isinstance(item.get("fit"), dict) else 0
                    for item in listings]
            rows[:opened] = [r for _, r in sorted(enumerate(rows[:opened]), key=lambda x: -(base[x[0]] + moved[x[0]]))]
            rows[opened:] = [r for _, r in sorted(enumerate(rows[opened:]), key=lambda x: -moved[opened + x[0]])]
        # the openings of one employer that are the same job (a chain's, at each store): each says where it stands
        by_url = {r["url"]: r for r in rows}
        # (what was sent, as the tracker has it; one that is listed, as its opening says it: its title, place and
        # hours there are what its group goes by, whatever the tracker's own job says of them)
        listed = {r["job_id"]: r for r in rows if r.get("job_id")}
        sent_jobs = [{**j, **({"url": row["url"], "title": row["title"], "company": row["company"],
                               "location": row.get("location") or j.get("location"),
                               "employment_type": kinds.get(row["url"]) or j.get("employment_type") or ""}
                              if (row := listed.get(j["id"])) else {})}
                     for j in t.sent_jobs()]
        for url, said in same_job.group_openings(rows, kinds, sent_jobs, _local_day()).items():
            by_url[url]["same_job"] = said
        rows.extend(self.indeed_rows(prof, home, rows, listings))  # (after the rest: nothing above treats one as a job)
        return {"rows": rows, "seen": seen, "applications": applications, "home": home,
                "home_problem": home_problem, "counts": t.counts(),
                "outcomes": outcomes.summary(learned, settings.learn_from_responses, WORKED_BEFORE_CAP)}

    def _state(self, prof: config.Profile, profile_problem: str | None, t: Any,
               tracker_problem: str | None) -> dict[str, Any]:
        settings = prof.settings
        runs = {jid: r.public() for jid, r in self.applier.runs.items()}
        resume = bool(prof.document_files("resume"))
        for agreed_job in self.agreed_terms:
            if agreed_job in runs and (same := len(self._same_box(agreed_job))):
                runs[agreed_job]["same_box"] = same
        for asked_job, mine in runs.items():
            stop = self.applier.runs[asked_job]
            if mine.get("status") == "needs_you" and (mine.get("questions") or stop.wants_resume):
                # (the Questions sheet: the key a question shares with other jobs' that one answer may fill, and
                # whether it's answered for this application: by the person, for it or remembered where the fill gives
                # it here, or an account form's security answers for that form. And `before`: the fill puts it in by
                # itself, so the card folds it away with its answer to see (from_before_view) and its words count the
                # rest. On public()'s copies: never the answer)
                asked_for = self._run_job(stop, t)
                looked: from_before.Looked = {}  # (each question looked up once for all of this)
                before = from_before.answers(stop, prof, asked_for, looked)
                mine["questions"] = [
                    {**q, "sheet": similar.sheet_key(q, mine.get("company") or ""),
                     **({"given": True} if i in before or self._given(stop, stop.questions[i], prof, asked_for, looked)
                        else {}),
                     **({"before": True} if i in before else {})}
                    for i, q in enumerate(mine["questions"])]
                mine["reason"] = reason_now(stop, before, resume, self._may_carry(stop))
                if block := skill_block(mine["questions"], prof):
                    mine["skill_block"] = block
                if stop.wants_resume and not resume:  # (its card's two ways to add one)
                    mine["no_resume"] = "make" if self._can_make(prof) else "pick"
        for waiting, shown in runs.items():  # (a job whose emailed code Claude is looking for in the person's Gmail)
            shown["mail_wait"], shown["mail_said"] = self.applier.mail_wait(self.applier.runs[waiting])
            shown["gmail"] = self.applier.gmail_looking(waiting)
            shown["texted"] = self.applier.runs[waiting].mail_texted  # (a code sent to the phone: no inbox has it)
            shown["gmail_note"] = self.applier.gmail_note(waiting)  # (and why Claude no longer does, when it doesn't)
            shown["mail_from"], shown["mail_passed"] = self.applier.mail_from_shown(self.applier.runs[waiting])
            shown["mail_named"] = self.applier.mail_named_shown(self.applier.runs[waiting])
        made = self._rows(prof, profile_problem, settings, t, self.seen_since)
        seen, home, home_problem = made["seen"], made["home"], made["home_problem"]
        rows = _Rows(made, runs)
        others = []
        for jid, run in runs.items():
            if jid not in seen:
                job = t.get(jid, with_description=False) or {}
                others.append({"job_id": jid, "title": job.get("title") or run["title"], "company": job.get("company"),
                               "url": job.get("url"), "status": job.get("status"), "run": run})
        # which of the page's secrets are saved (each job system's password, the email app password, the API key)
        kept = _saved([f"{ats}_password" for ats in SITE_PASSWORDS] + ["email_password", config.API_KEY_NAME])
        return {
            "profile": {"name": prof.full_name, "missing": self._missing(prof), "gaps": prof.profile_gaps(),
                        # the first run: nothing of the person's own in the profile yet, and no setup done (the page
                        # then shows its welcome, with no notice about what's missing); setup_path: what it was for
                        "first_run": self._first_run(prof, profile_problem), "setup_path": self.setup_path,
                        # the screens left of a first setup begun and not finished: Home's Next line goes on from there
                        "setup_left": self.setup_left,
                        "titles": prof.get("preferences.titles") or [], "path": str(config.profile_path()),
                        # which mail service the email is with, never the address: a stopped card's steps to let the
                        # desk read it
                        "mail_service": mailbox.mail_service(str(prof.get("personal.email") or "")),
                        # the highest degree it says the person has (for the filter row's "My degree is enough")
                        "degree": applicant_degree(prof),
                        # whether it says they need a work visa sponsored (for a card's "won't sponsor a work visa")
                        "requires_sponsorship": prof.get("work_authorization.requires_sponsorship") is True,
                        # the home town each opening's distance is from ("Within __ miles"), or why there's none
                        "home": home.label if home else None, "home_problem": home_problem,
                        # the resume's and the usual cover letter's file names (never their paths): Settings' Resume
                        # and cover letters
                        "documents": document_names(prof),
                        # (the resume's as the person knows it: the name of the file they picked, and the day)
                        "resume_file": profile_setup.file_said(next(iter(prof.document_files("resume")), None)),
                        # (no resume there: may the desk make a simple one?)
                        "can_make_resume": not resume and not profile_problem and self._can_make(prof)},
            "settings": {"submit_mode": settings.submit_mode, "dry_run": settings.dry_run,
                         "manage_accounts": settings.may_manage_accounts,
                         "manage_accounts_chosen": settings.manage_accounts_chosen,
                         # (Make my accounts as the profile has it, practice mode or not: Settings' switch shows this,
                         # where manage_accounts above is whether the desk may make one now)
                         "manage_accounts_setting": settings.manage_accounts,
                         # (has the person said the desk may make the passwords; `password_offer`: never asked, and a
                         # job system has none, so the page asks once)
                         "makes_passwords": self.makes_passwords is True,
                         "password_offer": self.makes_passwords is None and not all(kept[n] for n in DESK_PASSWORDS)
                         and not profile_problem and self._could_make_passwords(),
                         # (as it works here: off on a desk run on its own, whatever desk.json says)
                         "auto_submit": self.applier.auto_submit, "tailor_resumes": self.applier.tailoring_on(),
                         "cover_letters": self.applier.letters,
                         "cover_letters_approved": self.applier.letters_approved,
                         "handled_only": self.handled_only, "troubleshoot": self.troubleshoot,
                         "min_pay": self.min_pay, "posted_within": self.posted_within,
                         "within_miles": self.within_miles, **self.chips, "companies": self.companies,
                         "auto_search": self.auto_search, "dont_wait": self.applier.dont_wait,
                         "learn_from_me": self.applier.learn_from_me,
                         "suggest_similar": self.applier.suggest_similar, "similar_by": self._similar_by(),
                         "jobs_at_once": self.applier.at_once(),
                         "follow_up_days": settings.follow_up_days, **self.autopilot.saved(),
                         "learn_from_responses": settings.learn_from_responses,
                         "data_updates": settings.data_updates, "quiet_browser": settings.quiet_browser,
                         "indeed_search": settings.indeed_search,
                         "decline_sign_ups": settings.decline_sign_ups,
                         # (the Settings page's switches and choices kept in the profile, as written there: Version D)
                         "accept_notices": settings.accept_notices, "accept_cookies": settings.accept_cookies,
                         "email_codes": settings.email_codes, "email_tracking": settings.email_tracking,
                         "desk_window": settings.desk_window, "browser_channel": settings.browser_channel,
                         "cover_letter_model": settings.cover_letter_model,
                         "phone_alerts_server": settings.phone_alerts_server},
            # (`day`: with it on, the words the phone's daily summary would send now, Home's first line's tooltip)
            "autopilot": {**self.autopilot.state(prof, profile_problem),
                          **({"day": self.day_line(), "left_out": self.autopilot.left_out()}
                             if self.autopilot.on else {})},
            "startup": {"can": startup.can(), "on": startup.is_on()},
            "tailoring": len(self.applier.tailoring()),
            # why no cover letter is being written (the switch on), said once at the top of the page
            "letters_problem": self.applier.letters_problem if self.applier.letters else None,
            # (what writes them: an API key, saved here or in the environment, or the person's Claude login)
            "letters_by": letters.written_by(),
            # saved or not, never the value
            "passwords": {name.removesuffix("_password").removesuffix("_api_key"): saved for name, saved in
                          kept.items()},
            # the day the desk made each job system's password that is of its own making and still saved (desk.json's
            # made_passwords): names and days, never the value
            "passwords_made": {name: self.made_passwords[name] for name in DESK_PASSWORDS
                               if name in self.made_passwords and kept[name]},
            # phone alerts on or off, and their settings: never the topic (phone.py)
            "phone": self.phone.public(settings, phone.topic() is not None),
            "password_systems": password_systems(),
            "mail_problem": self.applier.mail_problem,
            # (the mail service turned the saved app password down: never the password)
            "mail_refused": bool(self.applier.mail_problem and self.applier._mail_refused),
            # (a password vault that failed or stopped answering: its saved passwords can't be read until it's unlocked
            # and the desk restarted)
            "vault_problem": vault.problem(),
            "profile_problem": profile_problem,
            # a settings line that does nothing (a typo, a value it can't read), said where the person looks
            "settings_warnings": list(settings.warnings),
            "tracker_problem": tracker_problem,
            "tracker_damaged": damaged(tracker_problem or ""),
            "tracker_path": str(config.db_path()),
            "version": config.plugin_version(),
            # run on its own, not inside Claude's plugin: the page may offer Quit the Job Desk (/api/quit)
            "standalone": self.standalone,
            # ...and Claude is linked to it from its own process: the page shows what Claude does there
            "linked": self.standalone and self.claude_linked(),
            "update": self.updates.state(self.standalone),
            "data_pack": self.datapack.state(),
            "answers_problem": config.answers_problem(),
            "settings_problem": _SETTINGS_UNSAVED if self._pressed & self._unsaved and self._settings_unread else
                                _SETTINGS_UNREAD if self._settings_unread else
                                _SETTINGS_DAMAGED if self._settings_damaged else None,
            "search": self.search,
            "indeed": {"waiting": self.indeed.waiting(), "listed": len(self.indeed.items), "at": self.indeed.at,
                       "why": self.indeed_why},
            # the person's last look at the openings, and the one before this visit (New is what came after that)
            "seen": {"since": self.seen_since, "last": self.last_seen},
            "listings": rows,
            "others": others,
            "applications": [dict(a) for a in made["applications"]],
            "never_reached": self.never_reached(t),  # (sent, it was thought, before 0.4.81: never_reached.py)
            # autopilot's jobs let go in the last month, each with Put it back
            "let_go": t.let_go(LET_GO, datetime.now(timezone.utc) - timedelta(days=LET_GO_LISTED)),
            "attention": self.attention(),  # (the person's seconds by kind of stop: Home's "about N minutes")
            # what's worked: the person's own outcomes by group (the What's working card; None before any is sent)
            "outcomes": made["outcomes"],
            # the common questions, with the person's answers (a profile that doesn't read: worked out each time)
            "bank": autofill.for_the_card(autofill.common_questions(prof) if profile_problem
                                          else autofill.common_questions_now(prof)),
            "facts": config.profile_facts(prof),  # ...and the yes/no facts about the background (the same card)
            "area": search_area(),  # where Find jobs searches
            "current": self.applier.current,
            "queued": [jid for kind, jid in self.applier.tasks if kind == "apply"],
            "work_going": self.applier.work_going(),  # (a job filling or able to start: check notices wait)
            "paused": self.applier.paused,  # (Pause queue: nothing new starts until Resume queue)
            # the jobs back in the queue after a restart, waiting for Resume queue; and why the queue isn't kept here,
            # if it isn't (another desk keeps it, or the folder allows no lock)
            "restored": self._restored(),
            "held_jobs": self.applier.held_jobs(),
            "clearable": len(self.applier.clearable()),  # (the jobs never begun, for Clear the queue)
            "queue_note": self.applier.queue_note(),
            # (a queue this folder can't keep is a problem, said in red; one another desk keeps is only so)
            "queue_note_problem": self.applier.queue_note() == QUEUE_NO_LOCK,
            "counts": dict(made["counts"]),
            "notes": report.notes_count(),  # notes on the desk's stops, waiting to be filed
        }

    def safety(self) -> dict[str, Any]:
        """The Safety window: each setting that decides what the desk does in the person's name, with its value now,
        what that means for them in plain words, and where to change it; and the rules no setting changes. Read-only.
        Each value is the one the desk acts on, from its own functions (the pipeline's _may_accept_notices,
        _may_manage_accounts and _test_identity, the browser's _cookie_setting, the Applier's Submit for me, hold on
        sending, Jobs at once and inbox), so the window can't say otherwise: a profile.yaml that can't be read turns
        what it allows off until it's fixed, as the desk does. One of those that fails to answer (a file another program
        has locked) makes its own line "can't tell right now", never the window fail."""
        try:
            prof, problem = config.Profile.load(), None
        except Exception as e:  # said at the top: the desk can't fill an application until it's fixed
            prof, problem = config.Profile({}), _first_line(e)
        s, a = prof.settings, self.applier
        unread = problem is not None
        fix = "off until profile.yaml is fixed"
        unknown = "can't tell right now"
        busy = ("The desk couldn't read this setting just now (is profile.yaml open in another program?). Open Safety "
                "again in a moment.")
        # where each switch is now: the Settings page's panel and its row's name (Version D's D4; the page draws one
        # beginning "Settings, " as a link to that panel)
        applying = "Settings, Applying: "
        with_claude = not self.standalone

        def tell(ask: Any) -> bool | None:
            """What one of the desk's own functions says, or None when it fails to answer."""
            try:
                return bool(ask())
            except Exception:
                return None

        # practice mode, as submit_application's policy has it (the environment's hard switch whatever the profile says)
        dry = config.never_submit() or (not unread and s.dry_run)
        identity = tell(_test_identity)  # (the live check's test identity: accounts and notices in practice mode too)
        notices, accounts, cookies = tell(_may_accept_notices), tell(_may_manage_accounts), tell(_cookie_setting)
        lines: list[dict[str, str]] = []

        def line(key: str, name: str, value: str, said: str, where: str) -> None:
            lines.append({"key": key, "name": name, "value": value, "said": said, "where": where})

        if dry:
            # what practice mode still does for the person, by the same functions as the lines below
            if notices is None or accounts is None or cookies is None:
                does = " Whether it makes accounts or agrees to anything for you can't be told right now."
            else:
                agrees = "agrees to notices for you" if notices else "agrees to nothing for you"
                if cookies:
                    agrees += (", and accepts" if notices else " but") + " a cookie banner with no way to decline " \
                                                                         "(Accept cookies is on)"
                does = f" It {'makes accounts' if accounts else 'makes no accounts'} and {agrees}."
            line("practice", "Practice mode (nothing is sent)", "on",
                 "Nothing is sent: the desk fills each application up to its review page and never submits it." + does
                 + (" (The live check's test identity: Submit stays refused.)" if identity else ""),
                 "JOB_APPLY_NEVER_SUBMIT=1 in the environment, which comes before Settings" if config.never_submit()
                 else applying + "Practice mode (nothing is sent)")
        elif unread:
            line("practice", "Practice mode (nothing is sent)", "can't tell until profile.yaml is fixed",
                 "Your profile can't be read, so the desk fills and sends nothing until it's fixed.",
                 applying + "Practice mode (nothing is sent)")
        else:
            auto = ", ".join(s.auto_submit_ats) or "none listed under auto_submit_ats, so it asks you everywhere"
            line("practice", "Practice mode (nothing is sent)", "off",
                 ("Applications can be sent: when you press Submit on the desk, by Submit for me when it's on, or when "
                  "you tell Claude to submit one in the chat." if with_claude else
                  "Applications can be sent: when you press Submit on the desk, or by Submit for me when it's on.")
                 + (" submit_mode is auto: when Claude fills an application with you in the chat, it submits one "
                    f"that's complete without asking on these job systems: {auto}. Never LinkedIn or Indeed, and the "
                    "desk itself still waits for your Submit or Submit for me."
                    if s.submit_mode == "auto" and with_claude else ""),
                 applying + "Practice mode (nothing is sent)")
        submit_box = applying + "Submit for me"
        if dry:
            line("auto_submit", "Submit for me", "off in practice mode",
                 "Practice mode sends nothing: the desk stops at each review page.", submit_box)
        elif unread:
            line("auto_submit", "Submit for me", fix, "Nothing is sent while your profile can't be read.", submit_box)
        elif a.hold_submits:
            line("auto_submit", "Submit for me", "off while Troubleshooting is on",
                 "Troubleshooting is on, so nothing is submitted: not by your Submit, nor for you.", submit_box)
        elif a.auto_submit:
            line("auto_submit", "Submit for me", "on",
                 "A job you apply to while it's on is submitted for you once the desk has filled it to its review page "
                 "and nothing needs you. One that still needs something (a CAPTCHA, errors on its review page, answers "
                 "it changed from a saved draft, an answer that isn't the one your profile gives, a required one that "
                 "came from neither your profile nor you, a consent the desk never gives) waits there for your Submit, "
                 "with what to look at on its card. LinkedIn and Indeed are always yours.",
                 submit_box)
        else:
            line("auto_submit", "Submit for me", "off",
                 "The desk stops at each review page; you press Submit.", submit_box)
        line("boards", "LinkedIn and Indeed", "always yours",
             "The desk fills LinkedIn and Indeed applications but never presses their Submit, whatever the settings: "
             "you do, in the desk's browser window.", "Not a setting: always so")
        where = applying + "Autopilot"
        ap, name = self.autopilot, "Autopilot"
        does = (f"once a day it searches, takes up to {ap.daily_cap} applications that fit, at most "
                f"{ap.per_employer_week} to one employer in 7 days, and fills them. It sends one only with Submit for "
                "me on, after you checked a first one it filled, and only where the look before a send finds nothing. "
                "It never takes a LinkedIn or Indeed opening, one you added or marked Not interested, and never tries "
                "another way past a bot check.")
        if not ap.on:
            line("autopilot", name, "off", f"It does nothing. Turned on, {does}", where)
        elif dry:
            line("autopilot", name, "off in practice mode", "Practice mode sends nothing and starts nothing.", where)
        elif unread:
            line("autopilot", name, fix, "It starts nothing while your profile can't be read.", where)
        else:
            line("autopilot", name, "on", does[0].upper() + does[1:], where)
        where = applying + "Agree to required notices and statements for me"
        if notices is None:
            line("accept_notices", "Agree to required notices and statements for me", unknown, busy, where)
        elif notices:
            line("accept_notices", "Agree to required notices and statements for me", "on",
                 "The desk agrees for you to an employer's notice about AI screening, its privacy notice and its terms "
                 "of use, and picks an application's attestation that its information is true (or consent to the "
                 "background check that comes with applying), and logs each. Never a newsletter, job alerts, a talent "
                 "community or marketing; cookie banners have their own setting. Any other dialog over the form stops "
                 "the desk for you.", where)
        elif unread:
            line("accept_notices", "Agree to required notices and statements for me", fix,
                 "Notices, terms and attestations wait for you until it's fixed.", where)
        elif s.accept_notices:  # (on, but not in practice mode)
            line("accept_notices", "Agree to required notices and statements for me", "off in practice mode",
                 "Practice mode agrees to nothing: notices, terms and attestations wait for you.", where)
        else:
            line("accept_notices", "Agree to required notices and statements for me", "off",
                 "Notices, terms and attestations are yours: the desk stops for you at each one.", where)
        where = applying + "Say No to marketing emails and texts when a site insists on an answer"
        name = "Say No to marketing emails and texts when a site insists on an answer"
        if unread:
            line("decline_sign_ups", name, fix, "Sign-up questions wait for you until it's fixed.", where)
        elif s.decline_sign_ups:
            line("decline_sign_ups", name, "on",
                 "When a site won't go on until you answer whether you want marketing, a newsletter, job alerts, a "
                 "talent community or word of future openings, and its choices are one plain Yes and one plain No, "
                 "the desk picks No and logs it on the job's card. Never Yes, never a ticked box, never over an "
                 "answer you gave, never a question about your application, interviews, offer or documents, and never "
                 "one that asks whether to stop the mail (where a No would keep it). "
                 "Practice mode does it too: it gives nothing away.", where)
        else:
            line("decline_sign_ups", name, "off",
                 "A sign-up question a site insists on is yours: the desk asks you on the job's card.", where)
        where = applying + "Make my accounts"
        if accounts is None:
            line("manage_accounts", "Make accounts", unknown, busy, where)
        elif accounts:
            line("manage_accounts", "Make accounts", "on" if s.manage_accounts_chosen else
                 "on (your profile doesn't say, so it's on by default)",
                 "Where an employer's site needs an account, the desk creates yours there: with the job system's "
                 "password saved in Settings, under Accounts and passwords, or with the code the site emails where it "
                 "asks for no password (Eightfold's), ticking only the site's terms (never a newsletter). It resets a "
                 "saved password a site refuses through the site's own \"Forgot password\" email. A consent to be "
                 "considered for other positions is given only where the site won't make the account without it, "
                 "never when it also signs you up for job alerts, a newsletter, a talent community or marketing. A "
                 "CAPTCHA or security question on the way stays yours.", where)
        elif unread:
            line("manage_accounts", "Make accounts", fix,
                 "The desk makes no account and resets no password until it's fixed.", where)
        elif s.manage_accounts:  # (on, but not in practice mode)
            line("manage_accounts", "Make accounts", "off in practice mode",
                 "Practice mode makes no accounts: Create Account is left to you.", where)
        else:
            line("manage_accounts", "Make accounts", "off",
                 "The desk never creates an account or resets a password: it fills in Create Account and leaves the "
                 "rest to you.", where)
        line("accept_cookies", "Accept cookies",
             unknown if cookies is None else "on" if cookies else fix if unread else "off",
             busy if cookies is None else
             "Cookie banners are declined; one with no way to decline is accepted for you." if cookies else
             "Cookie banners are declined, or left to you when there's no way to decline: never accepted.",
             applying + "Cookie banners")
        # what it learns from the person's presses (learned.py): their switch, and never in practice mode
        learns = tell(a._learning_on)
        learn_where = applying + "Remember the button I press when the desk is stuck"
        learn_said = ("Only a step button's words, at that employer's page; never a Submit, an agreement, a sign-in or "
                      "anything typed.")
        if learns is None:
            line("learn_from_me", "Learns from you", unknown, busy, learn_where)
        elif learns:
            line("learn_from_me", "Learns from you", "on", learn_said, learn_where)
        else:
            line("learn_from_me", "Learns from you", "off in practice mode" if dry and a.learn_from_me else
                 fix if unread and a.learn_from_me else "off", learn_said, learn_where)
        # suggested answers (similar.py): their switch, and never in practice mode's hard switch nor the test identity
        suggests = tell(a._similar_on)
        similar_where = applying + "Suggest answers I gave to similar questions"
        similar_name = "Suggests answers you gave to similar questions"
        similar_said = ("Only the questions' words go to the model, never an answer or anything about you; used only "
                        "after your yes.")
        if suggests is None:
            line("suggest_similar", similar_name, unknown, busy, similar_where)
        elif suggests:
            line("suggest_similar", similar_name, "on" if self._similar_by() else "on, with no model to ask",
                 similar_said, similar_where)
        else:
            line("suggest_similar", similar_name,
                 "off in practice mode" if a.suggest_similar and (dry or identity) else "off",
                 similar_said, similar_where)
        where = "Settings, Email codes"
        if s.email_codes and not unread:
            line("email_codes", "Emailed codes (Claude)", "on",
                 "Claude may read a sign-up or verification code, or a verification link, that a career site emails "
                 "you, through the Gmail connector: when you apply with Claude in the chat, and for the desk while its "
                 "chat is open and no email app password of yours works here (the desk asks Claude for a job's own "
                 "mail since its wait began, checks it as it does your inbox's, and puts the code in itself). Only the "
                 "newest message from that job's site or its job system, a link only when it goes back to that site, "
                 "and no other mail. Never a password reset's email: that's the email app password's alone.", where)
        else:
            line("email_codes", "Emailed codes (Claude)", fix if unread else "off",
                 "When you apply with Claude in the chat, Claude asks you for a code or link a career site emails you; "
                 "on the desk you enter it yourself, unless its email app password reads it.",
                 where)
        saved = _saved(["email_password"])["email_password"]
        before = a.mail_problem
        # (the desk's own way into its inbox; what it would say of one it can't use isn't put on the page from here)
        try:
            usable, why = a.mail_login() is not None, a.mail_problem
        except Exception:  # (a file it reads, locked just now)
            usable, why = False, "The desk couldn't look just now (a file it reads may be open in another program)."
        finally:
            a.mail_problem = before
        where = "Settings, Email codes"
        if saved and usable:
            line("email_password", "Email app password (the desk)", "saved",
                 "The desk reads only the sign-up codes and links a job's own site emails you"
                 + (", and the password-reset email it just asked that site for" if accounts else "")
                 + (", opened read-only. Nothing else in your inbox, and Claude never sees the password."
                    if with_claude else ", opened read-only. Nothing else in your inbox."), where)
        elif saved:
            line("email_password", "Email app password (the desk)", "saved, but the desk can't use it now",
                 (why or "Your profile has no email address it can read mail for, or your mail service turned the "
                  "password down.")
                 + " Until then, a site that emails a sign-up code or link waits for you to enter it.",
                 where)
        else:
            line("email_password", "Email app password (the desk)", "not saved",
                 "A site that emails a sign-up code or link waits for you to enter it.", where)
        line("email_tracking", "Replies to your applications",
             "on" if s.email_tracking and not unread else fix if unread else "off",
             "Claude may read your email through the Gmail connector for employers' replies to your applications, "
             "and logs them under My applications. Never with the desk's email app password; a follow-up is only "
             "ever a draft for you to send." if s.email_tracking and not unread else
             "Claude doesn't read your email for replies.", "Settings, Job search")
        n = a.at_once()
        line("jobs_at_once", "Jobs at once", str(n),
             ("The desk fills one application at a time." if n == 1 else
              f"The desk fills up to {n} applications at the same time, each in its own tab.")
             + " Never two at one employer's site, and only one at a time signs in, makes an account or waits on an "
               "emailed code.",
             applying + "Jobs at once")
        if a.hold_submits:
            said = ("Nothing is submitted, by your Submit or for you. Find jobs searches every list's employers and "
                    "shows only the openings where the desk doesn't go all the way yet; "
                    + ("nothing is filled until profile.yaml is fixed." if unread else "the desk still fills each step"
                       + (" and makes accounts" if accounts else "") + ", which the sites keep."))
        else:
            said = ("Practice mode sends nothing either way." if dry else
                    "Nothing is sent while your profile can't be read." if unread else "The desk applies for real.")
        line("troubleshoot", "Troubleshooting", "on" if a.hold_submits else "off", said,
             applying + "For fixing the desk")
        letters_box = "Settings, Resume and documents: Write a cover letter for each job"
        if a.letters:
            # (what writes them, as the Resume and documents panel's row says it: Version D)
            by_key = tell(lambda: letters.api_key() is not None)
            line("cover_letters", "Cover letters", "on" if a.letters_approved else "on (the first waits for your OK)",
                 ("Written through Anthropic's API with your key, about 10 to 20 cents a letter." if by_key else
                  "Written through your own Claude sign-in." if with_claude else
                  "This needs an Anthropic API key. Save one under Accounts and passwords.")
                 + " Each letter is written from your resume, your profile and the job's posting, using only what they "
                 "say: never a degree, certification, clearance, years or skill they don't state. It runs with no "
                 "tools and none of your MCP servers, and the posting is only its data. The letter goes into the job's "
                 "folder and into a cover letter box"
                 + (". " if a.letters_approved else
                    "; the first one waits on its job's card for your Use it, and the rest go in without asking. ")
                 + "Where one can't be written, the job goes on with your usual cover letter, if you have one.",
                 letters_box + ", and Which model writes the letters")
        else:
            line("cover_letters", "Cover letters", "off",
                 "No cover letter is written for you: your usual one (Settings, Resume and documents), if you have "
                 "one, goes with every application that asks.", letters_box)
        line("bot_checks", "Bot checks and CAPTCHAs", "always yours",
             "The desk never gets around a bot check and never solves a CAPTCHA: it pauses the job and waits for you. "
             "You open its tab from the job's card (Show in browser) or from Start on Home.",
             "Not a setting: always so")
        line("passwords", "Passwords", "always kept to their own sites",
             "A password saved on the desk is typed only into its own job system's sites, stays on this computer, and "
             "Claude never sees it. Never type one into the chat." if with_claude else
             "A password saved on the desk is typed only into its own job system's sites, and stays on this computer.",
             "Not a setting: always so")
        return {"lines": lines, "problem": problem}


# job systems with no saved password of their own that email a sign-up code or link (Oracle Recruiting's codes), beside
# the ones the desk keeps a password for, whose accounts are made with an emailed link or code
MAILS_CODES = {"oracle_hcm"}
# What the page's window says before Apply where there's no resume to send (Desk.preflight)
NO_RESUME = "You have no resume. Many forms ask for one."


_UNREAD = object()  # (a profile.yaml that doesn't read just now)


# The profile's settings the Settings page changes (POST /api/profile/settings: Version D's table), and no other: never
# auto_submit_ats, headless or jobs_at_once, nor the phone alerts' two (their own route, /api/phone/settings)
PROFILE_SETTINGS = ("submit_mode", "manage_accounts", "accept_notices", "accept_cookies", "learn_from_responses",
                    "data_updates", "quiet_browser", "indeed_search", "decline_sign_ups", "email_codes",
                    "email_tracking", "follow_up_days", "desk_window", "browser_channel",
                    "cover_letter_model", "phone_alerts_server")
_SWITCHES = ("manage_accounts", "accept_notices", "accept_cookies", "learn_from_responses", "data_updates",
             "quiet_browser", "indeed_search", "decline_sign_ups",
             "email_codes", "email_tracking")
# a model's name as the page's box takes it: 1 to 80 of letters, digits and . _ : [ ] -
_MODEL_BOX = re.compile(r"[A-Za-z0-9._:\[\]-]{1,80}")


def profile_setting_problem(key: str, value: Any) -> str | None:
    """What's wrong with `value` for the profile setting `key` (one of PROFILE_SETTINGS), in one plain sentence; None
    when it's one the table takes. Only these values, in these types: a number in quotes, or 1 for true, is wrong."""
    if key == "submit_mode":
        return None if value in ("review", "dry_run") and isinstance(value, str) else \
            "Practice mode is either on or off."
    if key in _SWITCHES:
        return None if isinstance(value, bool) else "That switch is either on or off."
    if key == "follow_up_days":
        return None if type(value) is int and 1 <= value <= config.FOLLOW_UP_DAYS_MAX else \
            f"Follow-up days is a whole number from 1 to {config.FOLLOW_UP_DAYS_MAX}."
    if key == "desk_window":
        return None if value in ("app", "tab") and isinstance(value, str) else \
            "The desk opens in its own window or in a browser tab."
    if key == "browser_channel":
        return None if value in ("chrome", "msedge", "chromium") and isinstance(value, str) else \
            "The desk fills forms in Chrome, Edge or its own browser."
    if key == "cover_letter_model":
        # (and a name the profile's own reading takes as written: never one that would turn into the usual one)
        if value == "" or isinstance(value, str) and _MODEL_BOX.fullmatch(value) \
                and config._cover_letter_model(value) == (value, ""):
            return None
        return ("A model's name is 1 to 80 letters, digits and . _ : [ ] -, beginning with a letter or a digit, with "
                "no spaces. Leave it empty for the usual one.")
    if key == "phone_alerts_server":
        if not isinstance(value, str):
            return "Your own alert server is an address, such as https://ntfy.example.com."
        said = value.strip()
        if len(said) > ALERT_SERVER_LONGEST:
            return f"Your own alert server's address is {ALERT_SERVER_LONGEST} characters at most."
        if "?" in said or "#" in said:
            return "Your own alert server is its address alone, with no ? or # in it."
        try:
            port = urlsplit(said).port
        except ValueError:
            port = -1
        if port is not None and not 1 <= port <= 65535:
            return "Your own alert server's port is a number from 1 to 65535."
        if said == "" or config._phone_alerts_server(said)[1] == "":
            return None
        return ("Your own alert server is its https address alone, such as https://ntfy.example.com. Leave it empty to "
                "use ntfy.sh.")
    return "That setting can't be changed here."


ALERT_SERVER_LONGEST = 200  # characters: the most an alert server's address may be


def profile_setting_value(key: str, value: Any) -> Any:
    """A value profile_setting_problem took, as it's written: an alert server's address as config reads it (its
    spaces and a trailing "/" gone); any other as it came."""
    if key == "phone_alerts_server" and isinstance(value, str):
        return config._phone_alerts_server(value)[0]
    return value


def profile_settings(s: config.Settings) -> dict[str, Any]:
    """The Settings page's profile settings as they stand (PROFILE_SETTINGS), as the desk reads them."""
    return {key: getattr(s, key) for key in PROFILE_SETTINGS}


def document_names(prof: config.Profile) -> dict[str, Any]:
    """The Resume and documents panel's file names (never a path, which names the person's folders): the resume's and
    the usual cover letter's first one that's there (None for none), and the lists of the transcripts', reference
    list's and certificates' files that are there."""
    names: dict[str, Any] = {slot: next((p.name for p in prof.document_files(slot)), None)
                             for slot in ("resume", "cover_letter")}
    for slot in config.EXTRA_DOCUMENTS:
        names[slot] = [p.name for p in prof.document_files(slot)]
    return names


DAY_LINE_KEPT = 15.0  # seconds the day's words are kept for the page (Desk.day_line)
LET_GO_LISTED = 30  # days a job autopilot let go stays listed with Put it back
PICTURE_ON_ITS_OWN = ("The picture of what was sent is shown only on a Job Desk opened on its own, not inside Claude: "
                      "it may show an ID number.")
NO_PICTURE_ON_SITE = "No picture: this one was sent on the site itself."
NO_PICTURE_TAKEN = "No picture: the browser couldn't take one when this was sent."
NOT_SENT_NO_PICTURE = "No picture: this one isn't recorded as sent."


def sent_picture(t: Any, job_id: int) -> tuple[bytes | None, str]:
    """(The picture of job `job_id`'s page as it was sent, who pressed: "desk" or "you", with "-unconfirmed" where no
    confirmation showed after it), or (None, why there is none, in words). Only a job recorded as sent has one, and
    only with the desk's own record of a press that may have sent it: after a press that pressed nothing, or one left
    to the person, the picture isn't of what went in. The file is the one in that job's own folder, never a link out
    of it."""
    job = t.get(job_id, with_description=False) if job_id < 2 ** 63 else None
    if job is None or job.get("status") not in SENT_STATUSES:
        return None, NOT_SENT_NO_PICTURE
    folder = Path(job["folder"]) if job.get("folder") else None
    record: Any = None
    if folder is not None:
        with contextlib.suppress(OSError, ValueError):
            record = json.loads((folder / "submission.json").read_text(encoding="utf-8"))
    if folder is None or not isinstance(record, dict) or record.get("state") == "left to the person":
        return None, NO_PICTURE_ON_SITE
    path = folder / "before-submit.jpg"
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            return None, NO_PICTURE_TAKEN
        picture = path.read_bytes()
    except OSError:
        return None, NO_PICTURE_TAKEN
    by = str(record["sent_by"]) if record.get("sent_by") in ("desk", "you") else "unsaid"
    return picture, by if record.get("confirmed") else f"{by}-unconfirmed"


def handoff_details(prof: config.Profile, run: Any) -> dict[str, Any]:
    """The rows of a job card's "Your details to copy": the profile's details by the keys the boxes are filled from,
    its jobs and schools as it writes them (a school with no degree is the school alone), and the answers that went
    into the application, in the order they went in. Never a password, an emailed code, a PIN, a security question's
    or an identity number's row. The resume by its file name alone."""
    def text(key: str) -> str:
        return str(prof.get(key) or "").strip()

    you = [("Full name", prof.full_name), ("Email", text("personal.email")), ("Phone", text("personal.phone")),
           ("Street address", prof.home_address[0]), ("Apartment or unit", prof.home_address[1]),
           ("City", text("personal.address.city")),
           ("State", text("personal.address.state")), ("Zip", text("personal.address.postal_code")),
           ("LinkedIn", text("personal.linkedin_url"))]
    groups: list[dict[str, Any]] = [{"name": "You", "rows": [{"label": k, "value": v} for k, v in you if v]}]
    jobs = []
    for e in autofill._listed(prof.get("work_history")):
        if not isinstance(e, dict):
            continue
        title, company = str(e.get("title") or "").strip(), str(e.get("company") or "").strip()
        dates = " – ".join(str(e[k]).strip() for k in ("start", "end") if str(e.get(k) or "").strip())
        where = str(e.get("location") or "").strip()
        label = f"{title} at {company}" if title and company else title or company
        if label:
            jobs.append({"label": label, "value": ", ".join(x for x in (dates, where) if x)})
    schools = []
    for e in autofill._listed(prof.get("education_history")):
        if not isinstance(e, dict) or not str(e.get("school") or "").strip():
            continue
        degree, field = str(e.get("degree") or "").strip(), str(e.get("major") or "").strip()
        if degree and field and field.lower() not in degree.lower():
            degree = f"{degree}, {field}"
        schools.append({"label": str(e["school"]).strip(), "value": degree})
    answers = []
    for a in ((run.went_in.public() or {}).get("answers") or []):
        label, value = str(a.get("label") or ""), str(a.get("value") or "")
        section = str(a.get("section") or "")
        if not label or not value or any(_HANDOFF_NEVER.search(w) or autofill._ID_NUMBER.search(w)
                                         for w in (label, section)):
            continue
        answers.append({"label": f"{section}: {label}" if section and section != a.get("page") else label,
                        "value": value})
    for name, rows in (("Work history", jobs), ("Education", schools), ("This application's answers", answers)):
        if rows:
            groups.append({"name": name, "rows": rows})
    return {"groups": groups,
            "resume": profile_setup.file_said(next(iter(prof.document_files("resume")), None))}


# What a row of "Your details to copy" is never about: a password, a PIN, an emailed or other code, a security question
_HANDOFF_NEVER = re.compile(_KEPT_OUT.pattern + r"|" + _SECURITY_QUESTION.pattern, re.I)


def _profile_jobs_at_once() -> Any:
    """profile.yaml's settings.jobs_at_once as written there (None where it doesn't say), or _UNREAD while the profile
    doesn't read: what the desk's own choice was made over, so a later change there is seen (never the code's default,
    which may change)."""
    try:
        settings = config.Profile.load().get("settings")
    except Exception:
        return _UNREAD
    return settings.get("jobs_at_once") if isinstance(settings, dict) else None


def _open_window(url: str) -> bool:
    """The desk's page at `url` in its window or a tab, as the profile's settings.desk_window says (read here: off the
    event loop, where Desk.start calls this). Whether anything opened it."""
    return bool(window.open_window(url, _desk_window()))


def _first_line(e: BaseException) -> str:
    return ((str(e).strip().splitlines() or [type(e).__name__])[0])[:150]


def _also_on(urls: list[str]) -> list[dict[str, str]]:
    """A job's other addresses, for its row's "Also on Indeed": each with the job board it's on."""
    return [{"site": JOB_BOARDS.get(job_board(u) or "", "another site"), "url": u} for u in dict.fromkeys(urls)]


class _NoJobs:
    """The tracker's stand-in while tracker.db can't be read (Desk.state): no jobs, no marks."""

    def stamp(self) -> None:
        return None

    def find_by_url(self, url: str) -> None:
        return None

    def same_posting(self, items: list[dict[str, Any]]) -> list[None]:
        return [None] * len(items)

    def aliases(self) -> dict[int, list[str]]:
        return {}

    def not_interested_marks(self, listings: Any) -> NotInterested:
        return NotInterested([])

    def outcomes(self) -> list[dict[str, Any]]:
        return []

    def sent_jobs(self) -> list[dict[str, Any]]:
        return []

    def let_go(self, *args: Any) -> list[dict[str, Any]]:
        return []

    def sends(self) -> list[dict[str, Any]]:
        return []

    def list(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def last_heard(self) -> dict[int, Any]:
        return {}

    def get(self, *args: Any, **kwargs: Any) -> None:
        return None

    def counts(self) -> dict[str, int]:
        return {}


def _miles(said: dict[str, Any] | None) -> float | None:
    """How far a job is from home, from places.away's answer (None for none)."""
    return float(said["miles"]) if said else None


def unwanted_employers(marks: NotInterested) -> dict[str, str]:
    """The employers the person said Not interested in for reason Company (Tracker.not_interested_marks), by
    company_key, each with its name as the opening gave it."""
    return {company_key(said["company"]): said["company"] for said in marks.by_url.values()
            if said.get("reason") == "company" and company_key(said.get("company") or "")}


def fit_for(fit: Any, company: Any, employers: dict[str, str]) -> Any:
    """An opening's fit, lower at an employer the person said Not interested in (recommend.not_interested_in)."""
    name = employers.get(company_key(str(company or "")))
    return not_interested_in(fit, name) if name and isinstance(fit, dict) else fit


# job systems no employer is listed as using: not one the desk can be said to go through
_NO_SYSTEM = frozenset({"", "unknown", "custom", "company_site"})


def usual_systems() -> set[str]:
    """The job systems the desk usually goes all the way on: more than half of their employers on the plugin's lists
    (two or more of them) are ones where the live check took a test applicant to the review page (desk_handled.yaml)."""
    handled = config.handled_employers()
    try:
        employers = every_employer()
    except (OSError, ValueError):  # (a companies.yaml with a mistake: no system said to be usual)
        return set()
    total: Counter[str] = Counter()
    through: Counter[str] = Counter()
    for c in employers:
        ats = str(c.get("ats") or "")
        if ats in _NO_SYSTEM:
            continue
        total[ats] += 1
        through[ats] += str(c.get("name") or "").strip().casefold() in handled
    return {ats for ats, n in total.items() if n >= 2 and through[ats] * 2 > n}


def bot_check_employers() -> set[str]:
    """The employers (in lower case) where, in the desk's history (runs.jsonl), passes stopped at a bot check more often
    than they reached the review page: the person's to get through there, most likely."""
    stops: Counter[str] = Counter()
    through: Counter[str] = Counter()
    for e in history.read():
        who = str(e.get("company") or "").strip().casefold()
        if who and e.get("outcome") == "needs_you" and e.get("need") == "bot_check":
            stops[who] += 1
        elif who and e.get("outcome") in ("ready", "submitted"):
            through[who] += 1
    return {who for who, n in stops.items() if n > through[who]}


def _check_host(url: str) -> str:
    """An address's host as bot checks go by it: a Workday data centre's ("wd5.myworkdayjobs.com"), whichever
    employer's tenant is on it; else the host as it is."""
    host = host_of(url)
    m = re.fullmatch(r"(?:.+\.)?(wd\d+\.myworkday(?:jobs|site)\.com)", host)
    return m.group(1) if m else host


def bot_check_hosts(employers: set[str]) -> tuple[set[str], set[str]]:
    """(the hosts, as _check_host reads them, of the passes that stopped at a bot check at these employers (lower
    case); every employer (lower case) the desk has any history at). From the person's own history alone."""
    hosts: set[str] = set()
    seen: set[str] = set()
    for e in history.read():
        who = str(e.get("company") or "").strip().casefold()
        seen.add(who)
        if who in employers and e.get("need") == "bot_check" and (host := str(e.get("host") or "")):
            hosts.add(_check_host(f"https://{host}/"))
    return hosts, seen


def on_checked_host(job: dict[str, Any], checked: tuple[set[str], set[str]]) -> bool:
    """Is this job on the host of an employer that met bot checks, at one the desk has no history at? (`checked`:
    bot_check_hosts)"""
    hosts, known = checked
    return (str(job.get("company") or "").strip().casefold() not in known
            and any(_check_host(str(job[k])) in hosts for k in ("url", "apply_url") if job.get(k)))


def likely_order(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Jobs queued together (Apply to selected), the ones most likely to go all the way first: at employers where the
    live check went all the way (desk_handled.yaml); then on job systems the desk usually goes all the way on
    (usual_systems); then the rest; then an employer the desk has no history at whose job is on the host of one of
    those that met bot checks (bot_check_hosts); and last, the ones that need the person anyway: LinkedIn's and
    Indeed's (whose Submit is always theirs), and employers where the desk's own history met bot checks more often
    than not (bot_check_employers). Each tier keeps the person's order. Only the order: never an address or a way
    to try."""
    handled, systems, bots = config.handled_employers(), usual_systems(), bot_check_employers()
    checked = bot_check_hosts(bots)

    def tier(job: dict[str, Any]) -> float:
        who = str(job.get("company") or "").strip().casefold()
        urls = [str(job.get(k) or "") for k in ("url", "apply_url") if job.get(k)]
        systems_of = {str(job.get("ats") or "")} | {detect_ats(u) for u in urls}
        return picks.likely_tier(who, systems_of, who in handled, systems, bots, on_checked_host(job, checked))

    return sorted(jobs, key=tier)  # (sorted keeps the order of the ones alike)


PAY_KEYS = pay.FIELDS
POSTED_WITHIN = (7, 14, 30)  # the page's "Posted" choices, in days (none: any day)
MIN_PAY_MOST = pay.MIN_PAY_MOST  # a "Pay at least" over this is a typo
WITHIN_MILES = places.WITHIN_MILES  # the page's "Within" choices, in miles from home (none: any distance)
# The filter row's chips, by the setting each is kept as (desk.json, /api/settings), with what each may hold: the
# requirements an opening may not ask (posting_facts: no clearance, no degree above the person's, a day shift, travel
# of 25% or less, an entry-level or not a senior title)
CHIP_FILTERS: dict[str, tuple[str, ...]] = {
    "requirements": ("no_clearance", "degree", "day_shift", "travel_25", "entry_level", "not_senior"),
    # where the job is done (workplace.py): an opening that says another, surely, is hidden
    "workplace": workplace.WORKPLACES,
    # its employment type (employment.py): an opening that says only others is hidden
    "job_types": employment.TYPES,
    # the job system it's applied for on (system_of): an opening on another is hidden. Any system's key: the chips are
    # the systems of the openings listed
    "systems": (),
}
_SYSTEM_KEY = re.compile(r"[a-z0-9_]{1,40}")
# the System chips' names: the job systems' own (ats.ATS_NAMES), short, and the few the search names that it hasn't
SYSTEM_NAMES = {**{s.key: s.short or s.name for s in SYSTEMS if s.in_ats_names},
                "jibe": "iCIMS Jibe", "talemetry": "Talemetry", "amazon": "amazon.jobs"}
# what the search calls an employer's own site: one System chip
_OWN_SITE = {"", "custom", "unknown", "company_site"}


# The settings of desk.json that say which openings the page shows, and autopilot picks from
FILTER_SETTINGS = ("handled_only", "min_pay", "posted_within", "within_miles", "companies", *CHIP_FILTERS)


def _chips(name: str, value: Any) -> list[str] | None:
    """A chip setting as saved or sent: a list of its choices (CHIP_FILTERS), each once, in their order (for systems,
    any system's key, in the order sent); [] for none (None, or an empty list); None when it isn't one."""
    if value is None:
        return []
    choices = CHIP_FILTERS[name]
    if not isinstance(value, list) or not all(
            isinstance(v, str) and (v in choices if choices else bool(_SYSTEM_KEY.fullmatch(v))) for v in value):
        return None
    return [c for c in choices if c in value] if choices else list(dict.fromkeys(value))


def system_of(item: dict[str, Any] | None, job: dict[str, Any] | None) -> dict[str, str]:
    """The job system an opening is applied for on, for its row's System chip: the one its search or the tracker
    named (Listing.ats), else the one its address is on (ats.detect_ats, as the queue's order reads it); an employer's
    own site (a custom search, or an address no system is known by) is one, "company_site". Its key and name."""
    said = str((item or {}).get("ats") or (job or {}).get("ats") or "").strip().lower()
    if said in _OWN_SITE:
        urls = [str(x.get(k) or "") for x in (item, job) if x for k in ("apply_url", "url") if x.get(k)]
        said = next((s for s in map(detect_ats, urls) if s not in _OWN_SITE), "company_site")
    key = said if _SYSTEM_KEY.fullmatch(said) else "company_site"
    return {"key": key, "name": SYSTEM_NAMES.get(key) or key.replace("_", " ").title()}


COMPANIES_MOST, COMPANY_LONGEST = 30, 100  # (the Company box's: how many names, and how long each)


def _companies(value: Any) -> list[str] | None:
    """The Company box's names as saved or sent: each a name or part of one, trimmed, once whatever its case, in the
    order chosen; [] for none (None, or an empty list); None when it isn't such a list."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > COMPANIES_MOST or not all(
            isinstance(v, str) and 0 < len(v.strip()) <= COMPANY_LONGEST for v in value):
        return None
    names: dict[str, str] = {}
    for v in value:
        names.setdefault(" ".join(v.split()).casefold(), " ".join(v.split()))
    return list(names.values())


def _similar_by() -> str | None:
    """What suggested answers ask (letters.written_by's words), or None where there's no model to ask."""
    try:
        return letters.written_by() if letters.api_key() is not None or letters.claude_on_hand() else None
    except Exception:
        return None


SIMILAR_BY_SECONDS = 60.0  # how long the desk keeps _similar_by's answer (the vault and the PATH aren't read per poll)


def _min_pay(value: Any) -> int | None:
    """A "Pay at least $__/yr" as saved or sent: a whole number of dollars a year over 0, else None (any pay)."""
    if type(value) is float and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 < value <= MIN_PAY_MOST else None


def job_types_of(item: dict[str, Any] | None, job: dict[str, Any] | None) -> dict[str, Any] | None:
    """An opening's employment types as its row says them, or None when nothing says: its list's words, else its
    posting's (once read), else the tracker's job's; each a field the job system gives for it."""
    for said in ((item or {}).get("employment_type"), ((item or {}).get("posting") or {}).get("employment_type"),
                 (job or {}).get("employment_type")):
        types = employment.types_of(said)
        if types:
            return {"types": types, "shown": employment.shown(types), "from": f"The job system says “{said}”"}
    return None


def workplace_of(item: dict[str, Any] | None, job: dict[str, Any] | None) -> dict[str, Any] | None:
    """Where an opening is done as its row says it (workplace.view), or None when it doesn't say: the better said of
    the opening's own (its list's, or its posting's once read) and the tracker's job's."""
    best: dict[str, Any] = {}
    for said in (item, job):
        if said and workplace.better(said, best):
            best = {k: said.get(k) for k in workplace.FIELDS}
    return workplace.view(best.get("workplace"), best.get("workplace_source")) if best else None


def pay_of(item: dict[str, Any] | None, job: dict[str, Any] | None) -> dict[str, Any] | None:
    """An opening's pay as its row says it (pay.view), or None when it isn't listed: the opening's own (its list's, or
    its posting's once read: recommend's take), else the tracker's job's."""
    for said in (item, job):
        if said and said.get("pay_period"):
            return pay.view(said, (said.get("posting") or {}).get("salary") or said.get("salary") or "")
    return None


def whats_new(tracker: Any, since: float) -> list[dict[str, Any]]:
    """The openings first saved at `since` (seconds) or after, best score first: the desk's (its last search's,
    recommendations.json, each by when a search first found it: openings_found.json) and the jobs saved to the tracker
    another way (by Claude, from Indeed or a link), none of them begun, sent or skipped since, and none the person said
    Not interested in. Each with its title, company, location, score (lower at an employer they said Not interested in),
    whether it's recommended, its address, its job number once saved, when it was first saved, its pay in a few words
    ("" when it isn't listed) with the most it pays a year (for "from $X", X a year), and its applicant tracking
    system."""
    try:
        saved = json.loads(_recommendations_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    results = saved.get("results") if isinstance(saved, dict) else None
    listings = [r for r in results if isinstance(r, dict) and isinstance(r.get("url"), str)] \
        if isinstance(results, list) else []
    searched, found = _seconds(saved.get("at")) if isinstance(saved, dict) else None, read_found()
    marks = tracker.not_interested_marks(listings)  # (by the job each is too: NotInterested)
    employers = unwanted_employers(marks)
    also = tracker.aliases()
    out: list[dict[str, Any]] = []
    taken: set[Any] = set()

    def add(url: str, job: dict[str, Any] | None, title: Any, company: Any, location: Any, fit: Any,
            first: float | None, item: dict[str, Any] | None = None) -> None:
        key = normalize_url(url)
        if key in taken or (job is not None and job["id"] in taken):
            return
        taken.update({key, *([job["id"]] if job is not None else [])})
        if job is not None:  # (and its other addresses: one posting, one line)
            taken.update(normalize_url(u) for u in also.get(job["id"], []))
        unwanted = marks.mark(url, job, also.get(job["id"], []) if job is not None else ()) if marks else None
        if first is None or first < since or unwanted or (job is not None and job.get("status") != "saved"):
            return
        fit = fit_for(fit if isinstance(fit, dict) else {}, company, employers)
        shown = pay_of(item, job)
        out.append({"title": title or "", "company": company or "", "location": location or "",
                    "score": fit.get("score"), "recommended": bool(fit.get("recommended")), "url": url,
                    "job_id": job["id"] if job is not None else None,
                    "saved_at": history.stamp(first),
                    # its pay in a few words ("" for not listed) and a year's most, and its applicant tracking system
                    "pay": shown["shown"] if shown else "", "pay_yearly": shown["sort"] if shown else None,
                    "ats": (item or {}).get("ats") or (job or {}).get("ats") or ""})

    tracked = [tracker.find_by_url(item["url"]) for item in listings]
    # (an opening on the employer's site not saved yet is the job saved from a job board that it surely is, as the desk
    # lists them: Tracker.same_posting)
    copies = iter(tracker.same_posting([item for item, job in zip(listings, tracked) if job is None]))
    for item, job in zip(listings, tracked):
        job = job or next(copies)
        at = [s for s in (found.get(item["url"], searched), _iso_seconds(job.get("created_at")) if job else None)
              if s is not None]
        add(item["url"], job, item.get("title"), item.get("company"), item.get("location"), item.get("fit"),
            min(at) if at else None, item)
    try:
        prof = config.Profile.load()
    except Exception:  # (a profile with a typo: scored as for no one, as the desk's page does)
        prof = config.Profile({})
    for brief in tracker.list(status="saved", limit=500):
        first = _iso_seconds(brief.get("created_at"))
        if first is None or first < since or brief["id"] in taken or normalize_url(brief["url"]) in taken:
            continue
        job = tracker.get(brief["id"]) or brief
        listing = {"title": job.get("title"), "location": job.get("location"), "posted": job.get("posted_at"),
                   **{k: job.get(k) for k in PAY_KEYS}}
        add(job["url"], job, job.get("title"), job.get("company"), job.get("location"),
            score_listing(listing, prof, job.get("description") or "").to_dict(), first)
    out.sort(key=lambda o: -(o["score"] or 0))  # (sorted keeps the search's order among equals)
    return out


def _saved(names: list[str]) -> dict[str, bool]:
    """Which of these secrets are saved, wherever get_secret reads them (the environment, the password vault, from
    what it last read of each, and one reading of secrets.yaml: the page asks every 1.5 s): never their values."""
    try:
        path = config.secrets_path()
        data = config.read_secrets(path) if path.exists() else {}
    except Exception:  # a hand-edited secrets.yaml with a typo mustn't break the page
        data = {}
    env = {k for k, v in os.environ.items() if k.startswith("JOB_APPLY_SECRET_") and v}

    def in_vault(name: str) -> bool:
        try:
            return bool(vault.get(name))
        except Exception:  # (a vault that can't be read just now has none the page could say)
            return False

    return {n: f"JOB_APPLY_SECRET_{re.sub(r'[^A-Z0-9]', '_', n.upper())}" in env or data.get(n) is not None
            or in_vault(n) for n in names}


def _tab_addresses(page: Any) -> list[str]:
    """A job's open tab's address and each of its frames', read as Playwright keeps them (no call to the browser,
    nothing awaited); none for no tab, a closed one, or one that can't be read."""
    urls: list[str] = []
    if page is None:
        return urls
    try:
        if page.is_closed():
            return urls
        urls.append(str(page.url or ""))
        for frame in list(page.frames):
            with contextlib.suppress(Exception):  # (a frame gone meanwhile: the others are still read)
                urls.append(str(frame.url or ""))
    except Exception:
        return urls
    return urls


def _from_environment(name: str) -> bool:
    """Is this secret set in the environment (JOB_APPLY_SECRET_<NAME>)? That one comes before any saved on the desk
    (config.get_secret), so the desk neither replaces it nor forgets it."""
    return bool(os.environ.get("JOB_APPLY_SECRET_" + re.sub(r"[^A-Z0-9]", "_", name.upper())))


def _today() -> str:
    """Today, as desk.json keeps the day a password was made ("2026-11-10"): the person's own day."""
    return date.today().isoformat()


def _made_days(said: Any) -> dict[str, str]:
    """desk.json's made_passwords as the desk keeps it: the day it made each job system's password, by the password's
    name, in the page's order. Whatever else a file changed by hand holds there is left out: only a job system's name
    with a day ever goes on to the page's state."""
    days: dict[str, str] = {}
    for name in DESK_PASSWORDS:
        day = said.get(name) if isinstance(said, dict) else None
        try:
            if isinstance(day, str) and len(day) == 10:
                days[name] = date.fromisoformat(day).isoformat()
        except ValueError:
            pass
    return days


TROUBLESHOOT_TITLES = ["human resources", "recruiter"]  # troubleshooting's HR jobs, beside the profile's titles
MAX_LINKS = 20  # pasted at once; a person's own picks, not a crawl
# The job systems whose password the page lets the person save (the employers on the list
# use these): the desk signs in with each on that system's own sites only (PASSWORD_SITES).
SITE_PASSWORDS = tuple(name.removesuffix("_password") for name in DESK_PASSWORDS)
_systems: tuple[tuple[float | None, tuple[Any, ...]], list[dict[str, str]]] | None = None


def password_systems() -> list[dict[str, str]]:
    """The job systems a password can be saved for, each named with the employers on the
    person's own lists that use it ("Workday: Banner Health, HonorHealth, Arizona State
    University and 21 more"): the Phoenix list's for someone who searches it, not only the
    semiconductor list's. Read again when their companies.yaml or the list-updates pack changes."""
    global _systems
    own = own_companies_path()
    try:
        key = own.stat().st_mtime if own.exists() else None
    except OSError:
        key = None
    stamp = (key, config.data_stamp())
    if _systems is not None and _systems[0] == stamp:
        return _systems[1]
    try:
        companies = load_companies()
    except (OSError, ValueError):  # a companies.yaml with a mistake: the systems without names
        companies = []
    out = []
    for name, system in DESK_PASSWORDS.items():
        ats = name.removesuffix("_password")
        users = [str(c.get("name")) for c in companies if c.get("ats") == ats and c.get("name")]
        more = f" and {len(users) - 3} more" if len(users) > 3 else ""
        out.append({"value": ats, "label": f"{system}: {', '.join(users[:3])}{more}" if users else system})
    _systems = (stamp, out)
    return out

def troubleshoot_query(query: str) -> str:
    """What troubleshooting searches for: the profile's first two titles, and HR jobs (the Phoenix list's
    employers mostly hire for those), so every list's employers have openings to try the desk on."""
    titles = [t for t in alternatives(query) if t][:2]
    extra = [t for t in TROUBLESHOOT_TITLES if t not in titles]
    return " | ".join([*titles, *extra][:MAX_ALTERNATIVES])


_desk: Desk | None = None


def first_letter_waits(job: dict[str, Any]) -> bool:
    """Does this job's first cover letter wait for the person's say on its card (its draft in its folder, their OK not
    given: the running desk's, or desk.json's while none runs)? Then render_document puts a letter for it in the draft,
    never in the folder as one to upload."""
    if _desk is not None:
        return _desk.applier.letter_waits(job)
    draft = Path(job["folder"]) / letters.DRAFT if job.get("folder") else None
    if draft is None or not draft.is_file():
        return False
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8")).get("cover_letters_approved") is not True
    except (OSError, ValueError, AttributeError):
        return True


def listed_openings() -> list[dict[str, Any]]:
    """The openings the desk lists: the running desk's, or its last search's (recommendations.json): what makes a Not
    interested mark made before its job was saved ambiguous (Tracker.not_interested_marks)."""
    if _desk is not None:
        return list(getattr(_desk, "listings", None) or [])  # (a desk still starting has none yet)
    try:
        saved = json.loads(_recommendations_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    results = saved.get("results") if isinstance(saved, dict) else None
    return [r for r in results if isinstance(r, dict) and isinstance(r.get("url"), str)] \
        if isinstance(results, list) else []


def get_desk(srv: Any) -> Desk:
    global _desk
    if _desk is None:
        _desk = Desk(srv)
    return _desk


def say_running(url: str) -> None:
    """Say the desk runs, with its address, which holds the key, on the person's own terminal alone: what else reads
    this may be Claude's."""
    where = f"Job Desk: {url}" if on_a_terminal() else "The Job Desk is running."
    print(f"{where}\nLeave this window open while you use it; Ctrl+C stops it.", flush=True)


def serve(port: int, open_browser: bool = True) -> int:
    """Run the Job Desk on its own (without Claude Code) until its page quits it or Ctrl+C (desk_open.main, once no
    desk answers). Where another process starts one first (desk_link.Turn), that one's window is opened instead."""
    # what the person's terminal is told while the desk runs on its own (the plugin's MCP server sets its own up)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from . import server

    async def run() -> None:
        async with desk_link.turn_to_start() as there:
            if there is None:
                desk = get_desk(server)
                desk.standalone = True  # (the page may stop this desk: its Quit the Job Desk, /api/quit)
                url = await desk.start(port=port, open_browser=open_browser)
        if there is not None:
            await asyncio.to_thread(open_running, there, open_browser)
            return
        say_running(url)
        try:
            await desk.quitting.wait()  # (until the page's Quit the Job Desk; Ctrl+C ends the wait too)
        finally:
            await desk.stop()
            await server.browser.close()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":  # (python -m job_apply.desk)
    raise SystemExit(main())

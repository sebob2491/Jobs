"""One-button applying: carry each queued job from its posting to the review page.

The pipeline drives the same tools Claude uses (open_application, autofill, click,
add_entries, submit_application), so every guard still holds: final submit buttons are
only pressed through submit_application, LinkedIn and Indeed are left for the person to
submit, and nothing is answered that the profile or the person's saved answers don't
cover. Each job gets its own browser tab, and up to settings.jobs_at_once are filled at
once (Applier says what stays one at a time).

Whatever needs the person pauses that job with a plain reason. Questions wait in the
Job Desk while other jobs carry on. A bot check, a sign-in or an emailed code needs
their hands in the browser window, so the queue holds there (that tab is brought to the
front) and carries on by itself once the page moves past it, or when they choose
"later".
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Sequence
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from . import (autofill, config, formseen, from_before, history, mailbox, never_reached, report, similar, tally, vault)
from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from .systems import SYSTEMS
from . import browser as browser_module, learned as learned_buttons
from .search import TITLE_IDEAS, every_employer, hourly_title_matches, no_answer, unreached_at
from .tracker import LET_GO, ONLY_A_STEP, city_key, held_says, pressed_by, title_key
from .ats import ATS_NAMES, JOB_BOARDS, detect_ats, host_of, job_board, shared_system
from .autofill import (_ID_NUMBER, _OTHER_DOCUMENT, SIGN_UP_DECLINED, clean_label, documents_asked, documents_named,
                       entry_list_unloaded,
                       _CHOICE_KINDS, is_empty_value, kept_documents, norm, opens_with_email, phone_digits,
                       asked_with, in_rows, named_by_its_choices, one_entrys, resolve_field,
                       not_asked, site_default, unset_choice,
                       polarity, tailored_document,
                       works_there_now)
from .browser_hands import Hands
from .browser_tabs import doc_status, limited_at, sent_since
from .browser import (_SENDS, _SENDS_TOO, CONFIRMATION_RE, FINALISH_RE, NAVIGATION_RE, SUBMIT_RE, ChallengeOver,
                      SubmitBlocked, TabClosed, _accepts_cookies, _bounded, _Hung, _cookie_setting, at_press,
                      confirmations, decided_on, declines_cookies, final_text, may_accept_cookies, page_read,
                      questions_shown)
from .never import (ANYWHERE, CALLS_OR_TEXTS, EMAILS, FUTURE_ROLES, GATE_OWN, GATE_PAGE, MAIL, NEVER,
                    PARAGRAPH_WORDS, PRECISE, _never_for_them)
from .pipeline_accounts import AccountsMixin, account_known, note_account
from .pipeline_filling import AskedBoxes, FillingMixin
from .pipeline_letters import LettersMixin
from .pipeline_mail import MailAsk, MailMixin
from .pipeline_sending import (ANSWER_WAIT, HANDS_SAY, HANDS_STILL, HANDS_WAIT, LAST_LOOKS, LookedOver, OwnPress,
                               SendingMixin, _asks, _asks_the_same, begun_before, boxes_as_shown, its_submit,
                               lines_said, looks_said, step_numbers, own_press, things_said)
from .review_check import (_NAMES_TERMS, ABOUT_WHOLE, MAY_SEND_SAYS, Look, Put, box_agrees, from_the_box_before,
                           goes_on_by, going_on_agrees, going_on_said, names_agreement, signatures_in,
                           takes_it_for_them, waiver_above, window_agrees, words_above, yes_agrees, _shows)

# ---------------------------------------------------------- timings and limits
LOOK_AGAIN_MOST = 2  # looks again at a step whose filled boxes the page emptied (Applier._still_filled)
TAKEN_BACK_MOST = 3  # presses on one step taken back as they landed that count as none (_Pass.taken_back)
NEW_TAB_WAIT = 4  # seconds to wait for a tab opened late by a click before calling it a stall
PRESS_LOOK = 0.25  # seconds between looks, in that wait, at whether a form's next step has been drawn (_drawn_next)
ONCE_SETTLE = 1.0  # seconds after filling the person's answers before checking they stayed in
# seconds after typing again a box the review says is blank though it shows its answer, before leaving it (a page
# that takes a change a moment after it's made), and after leaving it, before the page is read again
REVIEW_RETYPE_SETTLE = 1.0
MAX_STEPS = 30  # passes over a job's pages (Avnet's Workday, run 53: an account and seven steps took 15)
# seconds a pass over a job's pages may take before it stops where it is: its waits (a page's buttons, a step saving, a
# list's choices) add up, and one job held the queue for as long as they took (the review of Oct 15)
PASS_SECONDS = 25 * 60
LATE_BUTTONS_WAIT = 10  # seconds for a page's buttons to be drawn
SIGN_IN_SETTLE = 10  # seconds a sign-in sent, its form still on show, may take before it counts as refused
REFUSAL_SETTLE = 2  # seconds a refused sign-in's alert may still take to show once it counts as refused (Workday's)
RESET_SETTLE = 15  # the same for a new password sent: its reset form still on show, no error yet (Workday's)
EMAIL_STEP_WAIT = 20  # for a step that may email, pressed and unchanged, to answer before its button is pressed again
STEP_SAVE_WAIT = 20  # for a step pressed three times that's still saving (KLA's Workday), before it counts as stuck
PHENOM_STEP_WAIT = 10  # for Phenom's newer form to say which step is on show, before its button is held as Submit
PHENOM_STEP_LOOK = 0.5  # and how often it's read meanwhile
STEP_LOAD_WAIT = 30  # for a step still loading its questions, its loading dots on show (KLA's Workday)
INDICATOR_GONE_SETTLE = 3  # seconds more, the indicator gone and nothing to press yet, for the step's button to follow
BLANK_PAGE_WAIT = 30  # for a page with nothing on it yet to draw (Infineon's application, now and then)
# times a page a press led to, with nothing drawn on it after the wait, is loaded again (on a pass at the job) before
# the person is asked to (Eightfold's apply page after its Apply Now came up blank white, and drew its form once the
# person reloaded it: issue #112, note 40)
BLANK_RELOADS = 2
SIGN_IN_STEP_WAIT = 25  # Workday's sign-in step can take longer to draw its buttons (Applied's)
LEFT_SIGN_IN_SETTLE = 3  # seconds before a sign-in page that led elsewhere is taken for one with no sign-in
ACCOUNT_DRAW_WAIT = 4  # for the application below a Create Account form to be drawn (Qorvo's)
# and on a job system that isn't SuccessFactors, whose alone draws one there, how long the page stays quiet instead
ACCOUNT_QUIET_WAIT = 1
LOADING_WAIT = 20  # for a window that says the site is loading to go, before the page is looked over
# seconds between the looks of the waits above (a page's change, its step, a sign-in settling, an account made: half
# this for a change and an emailing step's answer, a quarter for a new tab). The tests look more often (conftest's
# FAST_WAITS): their mock sites answer at once
WAIT_STEP = 1.0
# A job stopped by the site's own passing trouble (SITE_ERRORS: its error page, "Something went wrong" again after its
# reload, "try again later", a page that never loaded) is tried again by itself this many seconds later, opened afresh
# in its own tab; its card says when, with Try now (Applier._retry_later, the owner's call of Oct 24); then again
# RETRY_LATER seconds after that, and once more RETRY_NEXT_DAY seconds after that or as the desk next starts,
# RETRY_AT_START seconds after it does, whichever comes first (the queue file keeps the count: Applier._saved_queue).
# After the last, the card says plainly that the site keeps refusing, with the posting to open in the person's own
# browser (Run.site_gave_up). Never a site that turned the browser away (site_blocks: trying again would look like
# getting round it; nor a page that came with HTTP 403 or 429, REFUSED_STATUS), a rate limit, a bot check or CAPTCHA,
# a sign-in or account, a question, a notice, a Submit or a practice stop;
# never once the person's hands were on the job, nor where its tab changed since the stop (they may have gone on, even
# sent it, there). A try the desk made by itself never sends by itself: Submit for me waits for the person's Submit
# (Run.retry_held: they may have applied meanwhile in another tab or their own browser).
# JOB_APPLY_RETRY_AFTER (seconds) sets the first for a test or the live check; 0 turns all of them off
RETRY_AFTER = 20 * 60
# The second try by itself, this long after the first (JOB_APPLY_RETRY_LATER: seconds; 0: none)
RETRY_LATER = 2 * 60 * 60
# The third, as the desk next starts, this long after it starts (JOB_APPLY_RETRY_ON_START=0: none)
RETRY_AT_START = 60
# or this long after the second, on a desk left running (JOB_APPLY_RETRY_NEXT_DAY: seconds; 0: only at the next start)
RETRY_NEXT_DAY = 20 * 60 * 60
# The HTTP statuses of a page that turn a stop into one never tried by itself, whatever the page says: the site
# turning the browser away (403) or limiting how often it's asked (429). Seen: the status the tab's own page (its main
# frame's document) came with (browser_tabs.doc_status), and a 429 on any call the page makes to its own site during the
# pass (Workday's, Oracle's and SuccessFactors' pages ask their servers from inside the page: browser_tabs.limited_at).
# Not seen: a 403 on such a call (often only "not signed in"), a frame's or another site's answers, and a status a
# single-page app's own route change never brings (the last document's stays, which errs toward no try)
REFUSED_STATUS = frozenset({403, 429})
SITE_RETRIES = 3  # tries by itself at most: after RETRY_AFTER, after RETRY_LATER, and at the next start or next day
# The tries by itself a job makes in all, whatever happens: its count starts again at most once (a try that got further
# than the step refused), and the queue file keeps this one too ("all"), so a restart never adds any
SITE_TRIES_MOST = 6
# A count of tries kept in the queue file past this is no count of the desk's (an edited file): not picked up
SITE_RETRIES_KEPT = 20
# nor a first refusal older than this (seconds), or still to come
SITE_RETRY_KEPT_FOR = 30 * 24 * 60 * 60
HANDS_ON = {"sign_in", "email_code"}
# A bot check or CAPTCHA the person solves: while a job waits on one, no other job at its site or employer begins
CHECK_NEEDS = {"bot_check", "captcha"}
# The stops after which a saved draft's answers are still re-checked (Run.draft_off): what the person answers without
# the application's own boxes (a questions card, an emailed code, a sign-in, a bot check). After any other, or a Resume,
# what they change in the tab is theirs
_DRAFT_GOES_ON = {"questions", "email_code", "sign_in", "bot_check"}
# What the desk's rounds take the person to, one tab at a time, starting no other job meanwhile: bot checks to solve,
# and applications filled to the step the person sends (a ready one's review page is "ready", not a need; one with a
# CAPTCHA before its Submit is "captcha": the person ticks it, then sends it)
ROUND_NEEDS = {"bot_check", "captcha", "your_submit", "check_submit", "submit_failed"}
# A bot check never holds the queue (the owner's call, Oct 11): its job waits in its tab, watched, while the other
# jobs go on, and the person solves the checks waiting in a round of their own from the desk ("Bot checks"); each
# job carries on by itself once its tab is past the check. The desk never solves one.
# A pause that needs the person (a sign-in, an emailed code) holds the queue while they're at it. Nothing done in its
# tab for HANDS_ON_IDLE (no one's at the browser) and the other jobs go ahead; it's watched still,
# and carried on with once its tab is past the pause.
HANDS_ON_IDLE = 5 * 60
HANDS_ON_TIMEOUT = 45 * 60  # the longest it holds the queue, even for someone at work in the tab
# Stops the desk most likely got wrong, noted for the developer with nothing pressed (report.take_note),
# as are questions whose answers didn't go in. A bot check, a CAPTCHA, an emailed code, the person's
# own Submit, a tailored resume and a question the profile doesn't answer are the person's by design.
# Practice mode notes them too: practice runs are where they're looked for
NOTED = {"stuck", "sign_in", "submit_failed", "check_submit"}
STOP = "stop"  # the page a job stopped on, saved for a problem report: its folder's debug/<time>-stop
POLL_SECONDS = 3.0
# A start asked for while an installed copy's update holds the applier (Applier.updating): refused with this
UPDATING = "The Job Desk is updating. Try again when it is back."
# A tab waiting on the person that hasn't changed (nor paused) for STILL_SECONDS is looked at this often instead: each
# look reads every frame of it, every few seconds for up to 45 minutes (the review of Oct 15)
SLOW_POLL_SECONDS = 10.0
STILL_SECONDS = 60
# With an email app password saved, a job waiting on an emailed code or link has the inbox
# looked at this often, for this long after it began waiting
MAIL_POLL_SECONDS = 20
MAIL_WINDOW = 15 * 60
# A job waiting on an email the desk reads itself shows under Working on for this long (of _mail_waited), then the
# person is told (Needs you, the alerts): about 3 minutes, as a code most often comes in one
MAIL_READ_QUIET = 3 * 60
READING_SAYS = {"code": "Reading the emailed code from your inbox",
                "link": "Reading the emailed link from your inbox",
                "reset": "Reading the password reset email from your inbox"}


def _late_says(want: str, still: bool) -> str:
    """What a card says once the desk has read the inbox for MAIL_READ_QUIET without the email coming in."""
    minutes = MAIL_READ_QUIET // 60
    spam = "Look for it in your email (its spam folder too)"
    if want == "link":
        said = f"The link hasn't come in {minutes} minutes. {spam} and open it."
    elif want == "reset":
        said = f"The password reset email hasn't come in {minutes} minutes. {spam}."
    else:
        said = f"The code hasn't come in {minutes} minutes. {spam} and enter it in the desk's browser window."
    return said + (" The desk keeps looking meanwhile." if still else "")
# Without one, with settings.email_codes on, Claude reads it through the Gmail connector (pipeline_mail.MailAsk): it
# counts as watching while its watch (Desk's /api/mail/wait) is open, and this long after its last wait or call ends
CLAUDE_WATCH_GRACE = 180
# A watch's longest wait for a request (seconds): under Claude Code's half hour for a quiet MCP server, and the
# background command's own limit
MAIL_WATCH_MAX = 19 * 60
GIVE_MAIL_WAIT = 30  # seconds give_mail waits for the desk to use what Claude handed it (between jobs, as the inbox's)
# A wait's requests of Claude come further apart each time nothing usable came back (MAIL_POLL_SECONDS, twice that, four
# times...), this far apart at most, and this many at most: each one is a turn of Claude's, its Gmail searched and read
GMAIL_WAIT_MOST = 240
GMAIL_LOOKS_MOST = 8
INBOX_TAKES_KEPT = 500  # when the newest jobs began steps that may email the person (Applier._inbox_takes)
# Mail Claude reads in Gmail for a job is read only from before another job on its senders began a step that may email
# the person: this much before, for this computer's clock against Gmail's (as RESET_CLOCK_SKEW). And a window that ended
# this long before Claude's search was all there for it to find (Gmail's search a moment behind its mail)
STEP_CLOCK_SKEW = 30
MAIL_SETTLE = 60
# seconds with nothing done in a tab holding the queue before the person's press on another job lets that one go
RELEASE_IDLE = 60
DESK_SETTLE = 30  # seconds a paused tab may go on changing after the desk typed its emailed code or opened its link
# (a queued job's card, its end, while a job left on its site waits on the person: Applier._site_free)
_HELD_AT_SITE = "on the same site waits for you on its card. This one goes once that's done."
_HELD_AT_CHECK = " is asking for a check on another of your applications. This one goes once that's done."
_HELD_RESTING = "site turned the desk away, so it is left alone for a day."
_TRIES_AGAIN = " The desk tries it once more "
# A password reset asked for with the inbox watched: when no email has come by then, the email most
# likely has no account there (most sites won't say), so the desk makes one instead
RESET_MAIL_WAIT = 3 * 60
# A reset email from before the desk asked for the reset, by this computer's clock: an earlier reset's, its link spent
# (KLA's Workday, the reset probe's second pass, run 136), or this one's with the two clocks apart (the mail service's
# INTERNALDATE against this computer's time). A newer one is waited for this long after the reset was asked for, and
# that one is used only if none comes
RESET_FRESH_WAIT = 30
# ...but only within this much of the request: one from further back is an earlier reset's, whatever the clocks say,
# never opened (the review of 0.3.209: after the fresh wait, run 136's spent email was opened all the same). Its link
# was the account's, so its wait running out is said on a card (Run.reset_spent), never taken for no email
RESET_CLOCK_SKEW = 45
# How long a site may take over a new account before the page is looked at again (a Workday site goes on
# to its Sign In page a few seconds after Create Account is pressed)
ACCOUNT_WAIT = 15
ACCOUNT_STEP_WAIT = 10  # for an email-first site's next step of making an account to draw (Eightfold's)
# A site locks an account after a few refused sign-ins: a job's sign-in is pressed with the same saved
# password this many times at most (once more after a password reset or an account the desk made, and
# after each Resume the person presses on a sign-in card)
SIGN_IN_TRIES = 2
NOTICE_WAIT = 5  # seconds for a notice agreed to for the person to go (one may fade out)
# What was agreed to for the person, in the words the rules read (Run.agreed): this many characters of them, and this
# many agreements a job at most (the newest)
AGREED_WORDS = 4000
AGREED_KEPT = 20
AGREED_WINDOW = 300  # and past those characters, this many either side of a waiver's or a sign-up's words
AGREED_WINDOWS = 10
_ANYWHERE_WORDS = re.compile("|".join(f"(?:{NEVER[kind].pattern})" for kind in sorted(ANYWHERE)), re.I | re.S)
# A job that went in keeps its tab (its confirmation, for the person to see) while it's among the newest
# this many: one tab per job adds up over a long queue
DONE_TABS_KEPT = 3
AGREEMENT_SAID = 300  # characters of an agreement's own words said on the card that leaves it to the person
PAGE_WORDS = 200_000  # characters of a page read for what stands above a box; a longer page isn't read whole
ABOUT_SAID = 400  # characters of the words above a box that says little, on its question card (their end)
ABOUT_LOOKS = 6  # and how many such boxes on one card are looked at (one gone since takes a few seconds)
SHARED_LOOK_BACK = 30  # seconds looked back for a job's code while an earlier job waits on the same sender
# A job's "What went in" panel on its desk card (the desk page alone): at most this many of its answers, each shown this
# long at most (a long text area's start), and at most this many lines of what was agreed to, accounts made and
# questions left empty, so the page's state stays small with 30 jobs on it (a Workday application with four jobs and
# two schools fills about 100 boxes)
WENT_IN_ANSWERS = 150
WENT_IN_CHARS = 200
WENT_IN_LINES = 30


# ------------------------------------------ the codes and links the inbox gave
# The codes the inbox gave, each with the job it went to: one is never another job's (Mayo Clinic's
# Oracle site, run 49, was given onsemi's code, mailed from the same Oracle address a minute before and put in
# there). And the password reset links it gave, each opened once: a reset's link works once, and one opened again
# sets nothing (KLA's Workday, the reset probe's second pass, run 136). For the whole process: the live check gives
# each employer a desk of its own.
_MAIL_TAKEN: dict[tuple[str, str, float], int] = {}


def _take_code(mail: tuple[str, str, float], job_id: int) -> None:
    """A code the inbox gave (or a reset link opened), noted as the job's it went to. A day's are kept: one is looked
    for within minutes of its mail, and the map grew for as long as the desk ran (the review of Oct 15)."""
    for old in [k for k in _MAIL_TAKEN if k[2] < time.time() - 86400]:
        del _MAIL_TAKEN[old]
    _MAIL_TAKEN[mail] = job_id


def _link_opened(link: str) -> bool:
    """A password reset's link opened already, for any job: spent."""
    return any(k[1] == link for k in list(_MAIL_TAKEN))


# ------------------------------- statuses, and the queue kept across a restart
FINISHED = {"applied", "interviewing", "offer", "rejected", "withdrawn"}  # tracker statuses never applied to again
BEGUN = {"in_progress", "ready_to_submit"}  # tracker statuses of a job begun and not sent in yet
UNSKIP_WAIT = 10  # seconds an Undo waits for the worker to finish the step a job was skipped in
# The Job Desk's queue, kept in the person's own folder as it changes so a restart of the desk (a Claude app restart, a
# crash, a plugin update) picks it up again (the review of Oct 15): each job's number in its place in line, whether it
# was queued (never begun), under way or waiting on the person, whether Submit for me was on for it and whether a Submit
# was pressed for it; and whether the queue was paused. Never an answer, a code, a password or a page's words
# (Applier._saved_queue). One desk keeps it at a time (QUEUE_LOCK: two Claude sessions share the folder)
QUEUE_FILE = "desk-queue.json"
# The person's attention, as the history reckons it (Applier.touched): presses this close together (seconds) count the
# time between them, and a press alone counts this many seconds
TOUCH_GAP_SECONDS = 300
TOUCH_LONE_SECONDS = 30
QUEUE_LOCK = "desk-queue.lock"
# A kept queue older than this (days) is said with its age as it comes back (paused, as any)
QUEUE_STALE_DAYS = 7
# seconds after the person's last press on any job's card before a job is let go: none goes while they read the cards
LET_GO_QUIET = 900
LEFT_CHARS = 200_000  # of a page's words, read whole where a change anywhere on it counts (_as_left)
# A job autopilot took that has waited this long with no press of the person's is let go (Applier.let_go_one:
# tracker.LET_GO says so in its history, which lists it with Put it back, after a restart too)
LET_GO_SAYS = (f"Let go after {QUEUE_STALE_DAYS} days waiting for you. Put it back, then press Carry on to have it "
               "filled again.")
PUT_BACK_SAYS = ("You put it back. Press Carry on and the desk fills it in again up to its review page, for your "
                 "Submit.")
# said on the review card of a job whose Submit the person pressed before the desk restarted (never carried over)
SUBMIT_UNSENT = "Your Submit from before the desk restarted wasn't sent: press Submit again to send it."
# what a ready job's card says was checked on its review page before it was called ready (Applier._unready)
READY_CHECKED = "Checked: no required box is left empty, and the page shows no error."
# ...and where nothing on it is for the person to look at first (Applier._to_look_at)
READY_SOURCED = "Every required answer is your profile's or yours."
# ...or where the desk gave one, a No to a sign-up the site wouldn't go on without (settings.decline_sign_ups)
READY_DECLINED = ("Every required answer is your profile's or yours, but for the No the desk gave to a sign-up (see "
                  "What went in).")
# on the card of a job begun before the desk restarted (under way, or waiting on the person): it isn't queued again by
# itself, as the person may have worked in its tab (sent it on the site, say). Resume fills it again, never sending it
RESTART_BEGUN = ("The desk restarted before this application was finished. If you sent it yourself on the site, press "
                 "I submitted it myself. Otherwise Carry on fills it again up to its review page "
                 "(nothing is sent), or Skip job.")
# and on the card of one whose Submit was pressed (or being pressed) then: it may have gone, so it isn't queued again
RESTART_CHECK = ("Submit was pressed for this job before the desk restarted, and it may have gone in, so the desk "
                 "didn't queue it again. Check your email or the site: if it went in, press I submitted it myself; if "
                 "it didn't, press Carry on and it's filled again up to its review page (nothing is sent).")
# and on the card of one that may have gone in with no Submit pressed: a step's button sent it, or its tab looked sent
# (filled again, that same button may send it: it waits for their Submit, Run.filled_again)
RESTART_MAYBE = ("This application may have gone in before the desk restarted, so the desk didn't fill it again. Check "
                 "your email or the site: if it went in, press I submitted it myself; if it didn't, press Carry on and "
                 "it's filled again. On this site a step's own button may send it, so that button is left to you.")
# and where the button was the person's own press, in the desk's browser window
RESTART_YOURS = ("You pressed this application's Submit, or a step's button that may send it, yourself before the desk "
                 "restarted, so it may have gone in and the desk didn't fill it again. Check your email or the site: "
                 "if it went in, press I submitted it myself; if it didn't, press Carry on and it's filled again.")
# said on a desk that another one (another Claude session's, or one started on its own) keeps the queue for (looked at
# again about this often, seconds: once that one has ended, this one keeps it, and picks up what it kept), or that
# can't keep one at all
QUEUE_ELSEWHERE = ("Another Job Desk is already running on this computer, and the queue is kept there: this "
                   "one's queue isn't picked up again after a restart.")
QUEUE_LOCK_RETRY = 60
QUEUE_NO_LOCK = "The desk can't keep its queue across a restart here (its folder doesn't allow a lock)."


def queue_path() -> Path:
    return config.home() / QUEUE_FILE


# The queue lock this process holds, by its file: the open file (the operating system's lock on it goes with the
# process, however it ends) and how many of this process's desks keep the queue with it (one in the app; a test's few)
_QUEUE_LOCKS: dict[str, list[Any]] = {}


def _take_queue_lock() -> str:
    """Keep the desk's queue in this process: "mine"; "theirs" while another process's desk keeps it (its lock held);
    or "none" when the lock can't be had here at all (a folder that can't be written, or a file system
    with no locks)."""
    path = config.home() / QUEUE_LOCK
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = str(path.resolve())
        held = _QUEUE_LOCKS.get(key)
        if held is not None:
            held[1] += 1
            return "mine"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        return "none"
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        # held by another (EWOULDBLOCK; Windows' lock violation, as EACCES), or no locks to be had (ENOLCK, ENOTSUP)
        held_errors = ({errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)} if sys.platform == "win32"
                       else {errno.EAGAIN, errno.EWOULDBLOCK})
        return "theirs" if e.errno in held_errors else "none"
    with contextlib.suppress(OSError):  # (which process holds it, for anyone looking)
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
    _QUEUE_LOCKS[key] = [fd, 1]
    return "mine"


def _give_back_queue_lock() -> None:
    key = str((config.home() / QUEUE_LOCK).resolve())
    held = _QUEUE_LOCKS.get(key)
    if held is None:
        return
    held[1] -= 1
    if held[1] <= 0:
        del _QUEUE_LOCKS[key]
        with contextlib.suppress(OSError):
            if sys.platform == "win32":
                import msvcrt
                os.lseek(held[0], 0, os.SEEK_SET)
                msvcrt.locking(held[0], msvcrt.LK_UNLCK, 1)
        with contextlib.suppress(OSError):
            os.close(held[0])


# ------------------------ what a page says: bot checks, errors, closed, verify
_BOT_TITLE = re.compile(r"just a moment|attention required|access denied|pardon our interruption|security check|"
                        r"are you a robot|bot (?:check|detection)", re.I)
# A bare "403 Forbidden" (Valleywise Health's postings, to the desk's browser) or "406 Not Acceptable"
# (Deloitte's sign-in, to a headless browser): the site turns the browser away. There's nothing to
# solve, so it holds nothing up: the person applies elsewhere
_RESET_DONE = re.compile(r"\b(?:your )?password (?:has been|was|is)(?: successfully)? (?:reset|changed|updated)\b|"
                         r"\bpassword (?:reset|change|changed|updated?) (?:was |is )?(?:a )?success", re.I)
# A reset's page saying it set nothing (opened from its email, or once its button is pressed). Its link spent: "This
# link has expired", "The password reset link is invalid or has expired", "This reset link is no longer active", "The
# password reset has timed out", "The link you clicked has already been used", "Invalid Password Reset Request". Or the
# password one the site had before: "Password was recently used", "You can't reuse a recent password", "Password cannot
# be the same as your previous 5 passwords". The usual words (none of Workday's is on record: KLA's, the reset probe's
# second pass, run 136, opened a spent link, saw its form go and said the password was set), and only said of a link, a
# token, a reset or a password: never "Your session has expired. Please sign in again." after a reset that went in, nor
# a posting's "non-expired driver's license" beside a sign-in
_LINK_SPENT = re.compile(r"\b(?:link|token|reset|url)s?\b[^.!?\n]{0,40}?\b(?:expired|no longer (?:valid|active)|"
                         r"(?:already )?been used|already used|invalid|not valid|timed out)\b|"
                         r"\b(?:expired|invalid)(?: or expired)? (?:(?:password )?reset (?:link|token|request)|link|"
                         r"token|url)\b|\b(?:this|your|the) (?:password )?(?:reset )?request (?:has )?expired\b|"
                         r"\bpassword reset failed\b", re.I)
# ...unless said only of what may be, or what to do if it were
_ONLY_IF = re.compile(r"^\W*(?:if|in case|should|when)\b|\b(?:may|might|could) be\b", re.I)
# A file box for a document the profile has no place for (it holds a resume and a cover letter): its words name
# another (references, a transcript, a veteran's or an additional document), and no resume or cover letter
_PROFILE_FILE = re.compile(r"\b(?:resume|résumé|cv|curriculum|cover)", re.I)
_OTHER_FILE = re.compile(_OTHER_DOCUMENT.pattern + r"|\b(?:additional|supporting|other|veterans?'?)\s+"
                         r"(?:documents?|files?|attachments?)\b", re.I)


def _slots_said(files: list[dict[str, Any]], last: bool, folder: Path | None = None) -> str:
    """Required file boxes for the profile's other documents (autofill.documents_asked) that it has none of, as a stop
    says them: what each asks for and its words, then where to add it, or the person's attach (“your transcripts
    (“Please upload your Unofficial Transcripts”). Add it in Settings, under Resume and documents, or attach it in the
    desk's browser window”); `last`, the stop's own sentence, ending in its Carry on. The desk's page has a place for
    each (Settings, Resume and documents), so a desk on its own and one inside Claude say the same. Never the profile's
    key for it (the live run of Nov 11: "add documents.certificates to your profile"). A file the profile names that
    isn't there says so. A reference list's names the references: entries the desk makes a page of; where the profile
    has them, why there's no page of them (in the job's `folder`: one that ran past a page, or one the desk couldn't
    make just now, which the next fill makes again)."""
    prof = config.Profile.load()
    wanted = " and ".join(f"your {' or '.join(config.EXTRA_DOCUMENTS[s] for s in documents_asked(f))} "
                          f"(“{clean_label(f.get('label') or '').rstrip(' .')}”)" for f in files)
    slots = list(dict.fromkeys(s for f in files for s in documents_asked(f)))
    too_long = folder is not None and any(folder.glob("*References.too-long"))
    entries = "references" in slots and not prof.document_paths("references") and bool(prof.references())
    why = ("" if not entries else
           " (the references in your profile run past one page, so the desk's page of them isn't sent: shorten "
           "them)" if too_long else
           " (the desk couldn't make its page of the references in your profile just now: Carry on tries again)")
    gone = [s for s in slots if prof.document_paths(s) and not prof.document_files(s)]
    gone_said = (f" (the {'file' if len(gone) == 1 else 'files'} your profile names for "
                 + " and ".join(f"your {config.EXTRA_DOCUMENTS[s]}" for s in gone)
                 + f" {'is' if len(gone) == 1 else 'are'}n't there)" if gone else "")
    them = "it" if len(files) == 1 else "them"
    add = (f"{them} in Settings, under Resume and documents, or attach {them} in the desk's browser window")
    return (f"{wanted}{gone_said}{why}. Add {add}, then press Carry on." if last
            else f"{wanted}{gone_said}{why}: add {add}")


_PASSWORD_USED = re.compile(r"\bpasswords?\b[^.!?\n]{0,40}?\b(?:(?:recently|previously) used|used (?:recently|before|"
                            r"previously)|(?:already )?been used|can(?:not|'t|\u2019t| not) be re-?used|"
                            r"same as (?:your |the |a |any of your )?(?:current|old|previous|last|recent)|"
                            r"different from (?:your |the )?(?:current|old|previous)|(?:last|previous|recent) (?:\d+ )?"
                            r"passwords)\b|\bcan(?:not|'t|\u2019t| not) (?:re-?use|use a password)\b[^.!?\n]{0,40}?"
                            r"\b(?:password|used)\b", re.I)
# The site's password rules, shown beside its boxes ("Passwords must not match your last 5 passwords"): no refusal
# unless an alert says them
_PASSWORD_RULES = re.compile(r"\bpasswords (?:must|should|may|cannot|can't)\b|\b(?:must|should) (?:not )?(?:contain|"
                             r"include|match|have|be at least)\b|\bat least \d", re.I)
_STEPISH = re.compile(r"\b(next|continue|save|submit|review|apply|finish|done|proceed)\b", re.I)
# Workday saving again what a step saved a moment ago: "A phone number already exists for this application. Update or
# delete the phone number." (PayPal's, run 56; Grand Canyon Education's address, run 55)
_SAVED_ALREADY = re.compile(r"\balready exists for this application\b", re.I)
# A part of a page that failed to load, in the words of Hotwire's Turbo (the State of Arizona's posting page, run 63)
_CONTENT_MISSING = re.compile(r"\bcontent missing\b", re.I)
_REFRESH_ASKED = re.compile(r"\bsomething went wrong\b.{0,200}\b(?:refresh|reload) (?:the|this) page\b", re.I | re.S)
_TURNED_AWAY = re.compile(r"^\s*(?:403\s*)?forbidden\s*$|^\s*(?:406\s*)?(?:request )?not acceptable\s*$|"
                          r"^\s*your request has been blocked\.?\s*$|"  # (Workday's, its title empty)
                          r"^\s*403 error\s*$", re.I)  # (CloudFront's heading over "Request blocked")
# a bare 403 or 406 as a page's whole title (UKG Pro's sign-in, run 147: "403" over a body of "403 Forbidden" alone)
_TURNED_AWAY_CODE = re.compile(r"^\s*(?:(?:http\s+)?(?:error|status)\s+)?40[36]\s*$", re.I)
# A firewall's refusal page, known by its title alone (Deloitte's, "Request not processed", live check of Dec 23): its
# words say "try again later", and its source "while the request is blocked"
_REQUEST_REFUSED = re.compile(r"^\s*request not processed\s*$", re.I)
# A job system's own error page (iCIMS's, run 74: "Oops, something went wrong", then "Technical Details:")
_ERROR_PAGE = re.compile(r"\bsomething went wrong\b|\btechnical details\b", re.I)
# A web server's own error page, bare: its title or first heading a 5xx's words as a whole and nothing else (nginx's
# "502 Bad Gateway" where UKG Pro's new sign-in should be, run 106, at three employers at once, after the desk's Apply
# now; IIS's "500 - Internal server error.", Tomcat's "HTTP Status 500 – Internal Server Error", Apache's "Proxy
# Error", Varnish's "503 Backend fetch failed"); a bare number ("Error 503", "HTTP Error 502") only as the page's title
_5XX = r"(?:(?:http\s+(?:status|error)\s+|error\s+)?50[0-4]\s*[-\u2013\u2014:.]?\s*)"
# ... and CloudFront's first heading, "504 Gateway Timeout ERROR" (an iCIMS board's, at every employer on it, the live
# check of Dec 18: read as no button to press). Never by its title, "ERROR: The request could not be satisfied",
# which heads its "403 ERROR ... Request blocked" too: a refusal (_TURNED_AWAY), not the site's passing trouble
_SERVER_ERROR = re.compile(r"^\s*(?:" + _5XX
                           + r"?(?:internal server error|bad gateway|proxy error|service (?:temporarily )?"
                           r"unavailable|gateway time-?out|server error|backend fetch failed)(?:\s+error)?"
                           r")\.?\s*$", re.I)
_SERVER_ERROR_CODE = re.compile(r"^\s*(?:http\s+(?:status|error)\s+|error\s+)?50[0-4]\s*\.?\s*$", re.I)
# A page's own language picker: nothing to apply with (iCIMS's error page, run 74: "Language", English (US))
_LANGUAGE_PICKER = re.compile(r"^\W*(?:language|select (?:a |your )?language)\W*$", re.I)


def _page_chrome(f: dict[str, Any]) -> bool:
    """A list that's the page's, not the application's: its language picker (iCIMS's error page's "Language", run 74),
    or a list with no label and nothing in it (Cornerstone's language list on Linde's empty requisition page, run 75).
    Never one the page requires or marks wrong: that's a question."""
    if f.get("required") or f.get("invalid") or f.get("kind") not in ("select", "listbox", "combobox"):
        return False
    label = clean_label(f.get("label") or "")
    return bool(_LANGUAGE_PICKER.match(label)) or (f.get("kind") == "select" and not label and not f.get("options"))


def _app_fields(data: dict[str, Any]) -> list[dict[str, Any]]:
    """A page's boxes that are the application's: all but its own language picker (_page_chrome). Whether a page is a
    form, and has a way on, is told by these alone; the page as read keeps them all (what's filled, and what's
    compared from one look to the next, sees every box)."""
    return [f for f in data.get("fields") or [] if not _page_chrome(f)]
# A posting that has closed: "The job posting you are looking for has expired or the position has
# already been filled" (Edward Jones' BrassRing), "This job is no longer available"
_CLOSED = re.compile(
    r"\b(?:posting|job|position|requisition|opening|vacancy)\b[^.]{0,60}?\b(?:has|have|is|was)\b(?: already)?(?: been)?"
    r" (?:expired|filled|closed|no longer (?:available|open|active|accepting))|no longer accepting applications", re.I)
# A posting's words that only say when or how it closes, never that it has (the review of note 39's): a condition before
# them in their sentence ("Applications will be accepted until the position has been filled", "If this job has
# expired, ..."), and after them, how it's filled or what it's closed for or to ("filled on a rolling basis", "closed
# for maintenance", "closed to external applicants")
_CLOSED_IF = re.compile(r"\b(?:until|till|unless|if|when|whenever|once|after|before|as soon as)\b", re.I)
# The site telling this applicant, inside the application, that it has ended over what they answered (Dutch Bros'
# "Right now, we're looking for people who can work more than 15 hours a week. If that changes for you, we'd love
# for you to reapply", "You've gotta be at least 16 to work with us"). Narrow on purpose: a "you" it is said to, never
# "Applicants must be at least 18"; and _ended_notice drops a sentence with a condition before it ("If you do not
# meet the minimum requirements, ..."). A posting's own "we're looking for people who ..." matches too: only where the
# application has no boxes and no step button left (the last stop of _step_lap) is it read at all.
_APPLICATION_ENDED = re.compile(
    r"(?P<soft>\bwe(?:['\u2019]re| are)\s+(?:(?:only|currently|presently)\s+)?looking\s+for\s+"
    r"(?:people|candidates|applicants|individuals|folks)\s+who\b"
    r"|\byou(?:['\u2019]ve|['\u2019]d| have| will)?\s+(?:must|have\s+to|gotta|got\s+to|need\s+to)\s+be\s+at\s+least"
    r"\s+\d{1,2}(?:\s+years(?:\s+(?:old|of\s+age))?)?\s+to\s+(?:work|apply)\b)"
    r"|\byou\s+(?:do\s+not|don['\u2019]t)\s+(?:currently\s+)?meet\s+the\s+(?:minimum|basic|required)\s+"
    r"(?:requirements|qualifications)\b"
    r"|\b(?:we(?:['\u2019]re| are)\s+unable\s+to|we\s+cannot|we\s+can['\u2019]t|cannot|can['\u2019]t)\s+"
    r"(?:move\s+forward|proceed|continue)\s+with\s+your\s+application\b"
    r"|\byou\s+(?:are|['\u2019]re)(?:\s+not|n['\u2019]t)\s+eligible\s+(?:to\s+apply|for\s+this\s+(?:position|job|role))\b",
    re.I)
# What a page that ends an application says beside a sentence a welcome or a thank-you page may say too (the first
# two of _APPLICATION_ENDED: "Before you begin: you must be at least 18 to apply", "Thank you for applying! We're
# looking for people who love coffee"): without one of these on the page, those two are no ending (the review of Dec 18)
_TURNED_SIGN = re.compile(r"\bre-?apply\b|\bapply again\b|\bat this time\b|\bright now\b|\bunfortunately\b|\bsorry\b"
                          r"|\bthanks for wanting\b|\bthank you for your interest\b", re.I)
# ... and a condition anywhere in the sentence: "We cannot proceed with your application until you verify your email",
# "... without a resume" are a step the person takes, not an ending
_TURNED_IF = re.compile(_CLOSED_IF.pattern + r"|\bwithout\b", re.I)
# A posting's page that isn't there: Workday's "The page you are looking for doesn't exist." where a posting was (Taylor
# Morrison's, live check Dec 3 2026). Narrow on purpose: the noun comes right before "you are looking for" / "you
# requested" (a "that" or "which" between), never a bare "not found" or "a job like the one you're looking for"
_GONE = re.compile(
    r"\b(?:page|job|posting|position|requisition|opening)\b(?: (?:that|which))? "
    r"(?:you(?:['\u2019]re| are| were) looking for|you requested)\b[^.\n]{0,20}?\b(?:does(?:n['\u2019]t| not) exist|"
    r"no longer exists|(?:could not|couldn['\u2019]t|cannot|can['\u2019]t|can not) be found|"
    r"was(?:n['\u2019]t| not) found)", re.I)
_SIGN_IN_WORDS = re.compile(r"\b(?:sign(?:ing)? in|log(?:ging)? in)\b", re.I)
_CLOSED_HOW = re.compile(r"\s*(?:on (?:a |an )?(?:rolling|ongoing|first)|for (?:maintenance|"
                         r"the (?:day|weekend|holidays?)|"
                         r"today|now)|on weekends|to (?:external|internal|outside)\b|quickly|soon|as soon)", re.I)
# The site saying this person applied for this job before (issue #112, note 30: Workday's job page "You applied for
# this job on <date>." over its View Application, an Eightfold application saying it was applied to already): a
# sentence of its own that starts with it, never "If you are an internal candidate or you have already applied for
# this position, sign in", "Already applied? Sign in", a limit on applications, or a question asking whether they have.
# And the site's own word that names no job, or names it by its title (the owner's note 49, Oct 20: "You have already
# applied.", "It looks like you have already applied", "You have already applied for <the job's title>"): one naming no
# job only in the page's own notices (an alert, a banner, a heading) or as its whole message, never a card in a list of
# other postings ("Similar jobs": the review); one naming a title only where it's this job's (_applied_before). Never
# another position, a list of them ("for the following jobs:"), a number of jobs or "a position", nor where a limit
# on applications follows (_APPLY_LIMIT)
_APPLIED_BEFORE = re.compile(
    r"\byou applied (?:for|to) this (?:job|position|role|posting|requisition|opening|vacancy) on\b|"
    r"\b(?:it (?:looks|seems|appears) (?:like|that|as if|as though) )?you(?:'ve| have)? already "
    r"(?:(?:applied|submitted an application) (?:for|to) this "
    r"(?:job|position|role|posting|requisition|opening|vacancy)\b(?!\s*(?:\?|before|within|in the))|"
    r"(?P<bare>applied)(?=\s*[.!]|\s*$)|"
    r"applied (?:for|to) (?P<named>(?!this\b|(?:an)?other\b|a different\b|(?:the following|following|these|those|"
    r"some|similar|all)\b|(?:a|an|any|one|more|several|multiple|too many|the (?:maximum|max|limit|same))\b|\d|"
    r"(?:jobs|positions|roles|openings|requisitions)\b)(?:\b(?:Sr|Jr|Mgr|No)\.\s|[^.!?\n:]){1,150}?)"
    # (a title's "Sr." isn't its sentence's end: the review of fix-ready-check, round 2)
    r"(?<!\bSr)(?<!\bJr)(?<!\bMgr)(?<!\bNo)(?=\s*[.!]|\s*$))", re.I | re.M)
# ...what says it's a limit on how many applications are taken, not this job's ("You have already applied. You may
# apply to 3 jobs every 30 days.")
_APPLY_LIMIT = re.compile(r"\b(?:may|can) (?:only )?(?:apply|submit)\b[^.!?]{0,60}?\b(?:\d+|one|two|three|once)\b|"
                          r"\blimit\b|\bmaximum\b|\bevery \d+ (?:days?|weeks?|months?)\b|"
                          r"\bper (?:day|week|month|year)\b|"
                          r"\bwithin (?:the )?(?:last|past) \d+", re.I)
_WRAPPED = re.compile(r"(?:,|\b(?:or|and|the|an?|to|for|of|if|that|who|you|have|whether|unless|when|once))\s*$", re.I)
_BOT_TEXT = re.compile(r"verify (?:that )?you are (?:a )?human|are you a robot|"
                       r"checking (?:if the site connection is secure|"
                       r"your browser)|press (?:&|and) hold|complete the security check|unusual traffic from your|"
                       r"enable javascript and cookies to continue|request unsuccessful|you have been blocked", re.I)
_CAPTCHA = re.compile(r"i'?m not a robot|i am human|hcaptcha|recaptcha challenge", re.I)
# A bot-protection service's block page, whatever boxes it shows (DataDome's over Wynn's and Boyd's SmartRecruiters
# postings, live run 144: "Access is temporarily restricted", and a feedback form with a Comment box): the person's
_BLOCK_PAGE = re.compile(r"you have been blocked", re.I)
# ...and its words that a sign-in's lockout may say too ("Access is temporarily restricted" after too many tries): a
# block only where there's no password box (the review of the DataDome fix)
_BLOCK_WORDS = re.compile(r"access is temporarily restricted|we detected unusual activity from your (?:device|network)",
                          re.I)
_VERIFY_EMAIL = re.compile(r"verif(?:y|ication)\b.{0,40}\b(?:e-?mail|account|link)|check your (?:e-?mail|inbox)", re.I)
# A sign-in refused because the account's email was never verified (Workday's "Verify your account before you sign in
# or request a verification email.", beside its "Resend Account Verification": the test identity's Vanguard, run 98,
# an account from an earlier run whose link went unopened). Said only after a refusal: the sign-in page as it opens
# has neither (live, Oct 2026: Vanguard's, Banner Health's, HonorHealth's)
_VERIFY_FIRST = re.compile(r"\bverify your (?:account|e-?mail(?: address)?)\b[^.?!]{0,40}\bbefore (?:you )?(?:can )?"
                           r"(?:sign(?:ing)?|log(?:ging)?) ?in\b|\byou need to verify your (?:account|e-?mail)\b|"
                           r"\b(?:account|e-?mail(?: address)?) (?:has not|hasn'?t|is not|isn'?t|was not|"
                           r"wasn'?t) (?:been )?(?:verified|confirmed|activated)\b", re.I)
# The site's word that it couldn't send that email (Workday's "Failed to resend verification email")
_SEND_FAILED = re.compile(r"\b(?:failed|unable|couldn'?t|could not|can'?t|cannot) to (?:re-?)?send\b|"
                          r"\b(?:failed|unable|couldn'?t|could not|can'?t|cannot) (?:to )?(?:re-?)?send(?:ing)?\b",
                          re.I)
# The page's word that the verification email was just sent (Banner Health's "An email has been sent to you. Please
# verify your account"): that one is waited for, not asked for again
_VERIFY_SENT = re.compile(r"\b(?:e-?mail|link|message)\b[^.?!]{0,40}\b(?:has been|have been|was|were|is|been) "
                          r"(?:sent|e-?mailed)\b|\bwe(?:'ve| have)? (?:just )?(?:sent|e-?mailed)\b|"
                          r"\bsent (?:you )?(?:an? )?(?:new )?(?:verification |confirmation |"
                          r"activation )?(?:e-?mail|link)\b", re.I)
# A sign-in page's button that sends the verification email again (Workday's "Resend Account Verification")
_RESEND_VERIFY = re.compile(r"^(?:re-?send|request|send)(?: (?:the|a|an|me|my|another|new))*(?: account)?"
                            r"(?: (?:e-?mail|verification|confirmation|activation))+(?: (?:e-?mail|link|again))?$",
                            re.I)


# ------------------------------------------- emailed codes and sign-in buttons
_CODE_FIELD = re.compile(r"verification code|one[- ]time (?:pass)?code|passcode|security code|\bcode\b.{0,40}"
                         r"(?:sent|email)|enter (?:the )?(?:\d-digit )?code|\botp\b", re.I)


# A box that asks for a phone number, though its words speak of codes sent to it (Edward Jones' BrassRing, run 85:
# "... an Authentication Code sent to you ... Please enter the phone number you would like to use to receive your
# code(s) ... in the following format: ###-###-####"): the application's, never a code's. (Not a code the number names,
# "Enter your phone number verification code", "the mobile number OTP", nor a "Re-enter your phone number" beside one:
# the review's)
_ASKS_A_PHONE = re.compile(r"(?<![\w-])enter (?:the|your|a) (?:\w+ ){0,2}(?:phone|mobile|cell|telephone) number\b"
                           r"(?!'?s? (?:verification |security |one[- ]time |sms )?(?:code|otp|"
                           r"passcode|pin)\b)|#{3}-#{3}-#{4}",
                           re.I)


# A code sent to the phone, not the inbox: its box's label, or the page's words, say so
_TEXTED = re.compile(r"text message|\bsms\b|texted|\btext(?:ed)? (?:you|to)\b|(?:to|on) your (?:phone|mobile)|"
                     r"\bmobile (?:phone|number)\b", re.I)


def _texted(data: dict[str, Any]) -> bool:
    """Does the stopped page say its code was sent by text message rather than email?"""
    words = [str(f.get("label") or "") for f in data.get("fields") or []]
    words += [str(h) for h in data.get("headings") or []] + [str(data.get("title") or "")]
    return any(_TEXTED.search(w) for w in words)


def _code_box(f: dict[str, Any]) -> bool:
    """An emailed code's box: a text or number box named for one, or a password box named for one
    (SuccessFactors' "*Passcode:" after making an account, live, Oct 2026: the desk put the saved
    password in it). Never the saved password's, nor one that asks for a phone number (_ASKS_A_PHONE)."""
    label = f.get("label") or ""
    return f.get("kind") in ("text", "number", "password") and not _ASKS_A_PHONE.search(label) and bool(
        _CODE_FIELD.search(label) or f.get("kind") == "password" and re.search(r"one[- ]time password", label, re.I))
_SIGN_IN_ACTION = re.compile(r"^(sign in|log ?in|sign in with email)$", re.I)
# What else a form holding only the sign-in calls its button (SuccessFactors': "Submit")
_SIGN_IN_SUBMIT = re.compile(r"^(submit|continue|next|go|enter|log ?on|sign ?on|sign in now|log ?in now)$", re.I)
# The button pressed once the emailed code is in; one labelled Submit is left to the person (but on
# the code step of an account the desk is making, with nothing else on it: _account_code_button)
_AFTER_CODE = re.compile(r"^(verify|confirm|continue|next)( ((?:pass)?code|e-?mail|account|my e-?mail))?$", re.I)
# With settings.manage_accounts, the buttons of an email-first site's steps of making an account (an
# Eightfold site's: its agreement's "Submit", the email's "Continue", "Use a one-time code" in place of
# a password, and the code's "Submit")
_ACCOUNT_ON = re.compile(r"^(submit|continue|next|agree|i agree|accept|create(?: an| my| a new)? account)$", re.I)
_ONE_TIME_CODE = re.compile(r"^(?:use an? )?(?:one[- ]time (?:pass)?code|e-?mail (?:me )?an? code)(?: instead)?$", re.I)
_CODE_SENDS = re.compile(r"^submit$", re.I)
_APPLICATION_WORD = re.compile(r"\bapplication\b|\bapply\b", re.I)
_TRY_LATER = re.compile(r"\btoo many\b.{0,30}\b(?:attempts|requests|tries)\b|"
                        r"\btry again (?:later|in \d+)|\brate[- ]limit",
                        re.I)
# A "try again later" that is the site turning the browser away all the same ("Your request has been blocked. Please try
# again later."): said as the block it is (site_blocks), never tried again by itself
_BLOCKED_LATER = re.compile(r"\bblocked\b|\baccess (?:is |was |has been )?denied\b|\bforbidden\b|\bnot acceptable\b|"
                            r"\bunusual (?:traffic|activity)\b|\bautomated\b|\bsecurity check\b|\b(?:ro)?bots?\b|"
                            r"\btemporarily restricted\b", re.I)


# ------------------------ accounts: their buttons, boxes and terms, and resets
_CREATE_ACCOUNT = re.compile(r"^(?:proceed to |continue to )?(create (?:an |your |a new )?account|sign up|register)"
                             r"(?: now)?[.!]?$|^don['\u2019]?t have an account(?: yet)?\??$|"  # (SuccessFactors' link)
                             r"^new user\??$", re.I)  # (Taleo's button)
# A sign-in or Create Account box for a user name, not the email (Taleo's "User Name"): the desk
# puts the profile email in it, and signs in with that later
_USER_NAME = re.compile(r"\buser ?name\b|\blog ?in\b", re.I)
# A Create Account form's security question or its answer (some Taleo sites ask for them): the
# person's to choose and answer, never made up
_SECURITY_QUESTION = re.compile(r"\b(?:security|secret|challenge|password (?:reminder|recovery|hint))\b[^.?!]{0,20}?"
                                r"\b(?:questions?|answers?)\b|\bpassword hint\b", re.I)
# A picture code's box, a CAPTCHA the site draws itself (BrassRing's "Enter Captcha", Benchmark's Infor
# registration's "Enter the text in image above"): the person's to solve
_PICTURE_CODE = re.compile(r"captcha|text in (?:the )?(?:image|picture)", re.I)
# With settings.manage_accounts: a Create Account form's own button, the boxes on it that agree to
# the site's terms (required ones, or its terms, or a privacy policy or notice read: "Yes, I confirm that
# I have read the privacy notice", a Workday site's; never a newsletter's, job alerts', being kept informed
# or contacted), the site saying the email already has an account (said of the account or
# email, not "Already have an account? Sign in"), the way to a password reset (not a username
# reminder), the buttons of a reset's pages, and its "we've emailed you a link"
_MAKE_ACCOUNT = re.compile(r"^(create(?: an| my| your| a new)? account|register|sign ?up|create|submit|continue|"
                           # (NEOGOV's Create an account: "Continue with Email", beside "Continue with Google", which
                           # _account_button never takes: _SOCIAL)
                           r"continue with (?:your )?e-?mail)$", re.I)
# and the button of its second step, on a page of its own (UKG Pro's "Create account" after a name and phone)
_ACCOUNT_BUTTON = re.compile(r"^(create(?: an| my| your| a new)? account|register|sign ?up)$", re.I)
_TERMS_ONLY = re.compile(r"terms|conditions|(?:privacy|data protection) (?:policy|notice|statement)"
                         # (and what a Workday Create Account's own box says in their place, never marked required:
                         # the first nightly at every employer, Oct 11, nine stopped on it) the account itself
                         # ("I agree to create(ing) a candidate home account"), a bare "I agree" or "I consent", the
                         # processing of one's personal data (a GDPR notice), the documents above read
                         r"|\b(?:agree|consent)\w*\b.{0,40}\bcreat\w*\b.{0,60}\baccount\b|"
                         r"^\s*(?:yes,? )?i (?:agree|consent|accept)\W*$"
                         r"|\bgdpr\b|process\w* (?:of )?my personal data|acknowledge having read", re.I)
_TERMS_BOX = re.compile(r"terms|conditions|privacy|consent|agree|acknowledge|policy|notice", re.I)
# What tells a sign-up's page or box from an account's, where the desk only reads what step a page is
# (_email_first_account, _email_account_view) or names a box still empty (_account_wants). What's ticked or agreed to
# is _never_for_them's, and each word here is one of its (the tests check). A wider list here would move a step to
# another way of being taken (an account's agreement read as the application), not keep a tick or a press from it
_NOT_TERMS = re.compile(r"newsletter|mailing list|marketing|job alerts?|text messages?|\bsms\b|promotion|"
                        r"offers|subscribe|similar jobs|"
                        r"talent (?:community|network)|keep me|stay informed|send me|contact(?:ed)? me|be contacted|"
                        r"share my|other (?:\w+ )?(?:roles|positions|jobs|openings|opportunities)|affiliat|"
                        + CALLS_OR_TEXTS, re.I)
# How long a box's agreement lasts, which is no more than it (Air Liquide's Workday, live run 41, Oct 12: "You
# acknowledge having read the documents above. Your agreement is valid for any future visits."): not "future" news
_LASTS = re.compile(r"\byour (?:agreement|consent|acceptance) (?:is|will be|"
                    r"remains) valid for (?:any|all) future visits\b"
                    # and a privacy notice received, which is no more than it (Boeing's Workday Create Account, run 44,
                    # Oct 13: "I have received the Boeing Applicant Privacy Notice."): not "receive" emails
                    # (only the verb taken out: the notice's own name is still read, "the Talent Pool Privacy Notice")
                    r"|\bhave (?:read and )?received(?= (?:a copy of )?(?:the|a|an|our|its)\b[^.]{0,60}?"
                    r"\b(?:privacy|data protection) (?:notice|policy|statement)\b)", re.I)
# A box whose words say it agrees to the words above it ("the documents above"): what it agrees to is up there
_READ_ABOVE = re.compile(r"\b(?:documents?|terms|text|information|notices?|statements?|policy|policies) above\b", re.I)
# A box that says only that the words above it were read (Avnet's Workday Create Account, run 44: "Yes, I have read and
# understood." under "you acknowledge Avnet will collect and process your personal data as outlined in our Applicant
# Data Protection and Privacy Statement"): ticked only where those words are the site's terms or privacy statement
_READ_UNDERSTOOD = re.compile(r"^\W*(?:yes,? )?i have read,? and (?:understood|"
                              r"understand)(?: (?:it|this|them|the above))?\W*$",
                              re.I)
# What the words above any such box (a bare "I agree", "the documents above", "read and understood") must name for the
# desk to tick it: the site's terms or privacy statement, or its processing of personal data; never the terms of
# employment, and never an attestation (the reviews of 0.3.133's: a paragraph that names none of these, "Join our
# Careers Community", is the person's however it's worded). In the plural too (Resorts World's Workday, live run 144:
# "you consent to Resorts World privacy statements")
_SITES_TERMS = re.compile(r"\b(?:privacy|data protection)\b[\w ]{0,25}\b(?:polic(?:y|ies)|notices?|statements?)\b|"
                          r"\bterms (?:of (?:use|service)|and conditions)\b|\bpersonal (?:data|information)\b|\bgdpr\b",
                          re.I)
_ATTESTS_ABOVE = re.compile(r"of employment|certif|true and complete|background check", re.I)
# The kinds of what's never agreed to (never.py) each path reads: what it read before 0.3.208, and besides only words
# that are a sign-up or a consent wherever they stand (PRECISE: the review of 0.3.208)
# - an agreement's own words (_agrees_to_terms, the consent to other positions), a notice's heading and opening, a terms
#   gate's headings, as the agreements' and notices' own list read them: with the future roles kept on file for. What
#   a sign-up sends and the mail received beyond the application are an attestation's to read (_ATTESTED_KINDS), as
#   before: elsewhere they're said in passing ("you consent to receive communications electronically")
_AGREEMENT_KINDS = PRECISE | {FUTURE_ROLES}
# - a Create Account box's own words (_more_than_terms): every kind but a paragraph's, and neither cookies nor their
#   data kept, as before: a box that names the site's cookie policy beside its terms isn't a cookie banner, which keeps
#   its own rule ("I have read and agree to the Terms and Conditions, Privacy Policy and Cookie Policy"), and how long
#   the site keeps the account's data is its terms' ("... Acme may keep my data for 12 months": the review of 0.3.208)
_BOX_KINDS = frozenset(NEVER) - {PARAGRAPH_WORDS, "cookies", "their data kept"}
# - the words above a bare "I agree" (_terms_above): an agreement's, a paragraph's sign-up words, and what a sign-up
#   sends (not the account's own mail: MAIL)
_ABOVE_KINDS = PRECISE | {PARAGRAPH_WORDS, FUTURE_ROLES, EMAILS}


# A Create Account box that agrees to the account itself and nothing else, in words that name what it is made with ("I
# consent to give information and creation of the account with my email and password": a Workday's, never marked
# required). Making the account is what manage_accounts allows, and its "email" is no sign-up's. The whole box, so a
# word more ("and to receive updates") is read as ever
_ACCOUNT_ITSELF = re.compile(r"\W*(?:yes,? )?i (?:consent|agree) to "
                             r"(?:(?:giv\w*|provid\w*) (?:my |the )?information and (?:the )?)?"
                             r"(?:the )?creat(?:ion|ing|e) (?:of )?(?:the |an? |my )?account with my "
                             r"e-?mail(?: address)? and password\W*", re.I)


def _more_than_terms(label: str) -> str | None:
    """What a Create Account's terms box agrees to, by its own words, that's never agreed to for the person
    (_never_for_them, _BOX_KINDS: a terms box says no more than its terms), less how long its agreement lasts or a
    privacy notice received (_LASTS). None when it's no more than the terms."""
    if _ACCOUNT_ITSELF.fullmatch(label):
        return None
    return _never_for_them(_LASTS.sub(" ", label), only=_BOX_KINDS)


def _terms_above(above: str) -> bool:
    """Do the words just above a box that says only that it agrees (a bare "I agree", "the documents above", "read and
    understood") name the site's terms or privacy statement, or its processing of personal data, and nothing more?
    Never anything never agreed to for the person (_never_for_them, _ABOVE_KINDS: a sign-up, texts or calls, a waiver;
    the safety audit of Oct 12, the reviews of 0.3.126's and 0.3.133's), nor an attestation (_ATTESTS_ABOVE). The
    account's own mail it names isn't a sign-up ("You will receive an email to verify your account")."""
    return bool(above and not _never_for_them(above, only=_ABOVE_KINDS)
                and _SITES_TERMS.search(above) and not _ATTESTS_ABOVE.search(above))


# A box whose own words say only that the person agrees: what it agrees to is in the words above it
_BARE_AGREE = re.compile(r"^\W*(?:yes,? )?i (?:agree|consent|accept)\W*$", re.I)
# (and one on a line of its own among a page's words)
_BARE_AGREE_LINE = re.compile(_BARE_AGREE.pattern.replace(r"\W", "[^\\w\\n]"), re.I | re.M)
# A box that says only that the words above it were understood and agreed to (BrassRing's "Employment At Will", Edward
# Jones' run 89: "I understand and agree"): on the card with those words. Never ticked for that alone
_UNDERSTOOD_AGREE = re.compile(r"^\W*(?:yes,? )?i (?:understand|acknowledge),? and (?:agree|accept)\W*$", re.I)
# A Create Account box that says the person applies from outside, not as one of the employer's staff
# (Banner Health's Workday, live, Oct 2026: "Yes, I am a new candidate and not a current employee"; no
# account without it, though it isn't marked required). That and nothing more: a box that says more
# about the person is theirs
_NEW_CANDIDATE = re.compile(r"^(?:yes,? )?i am (?:a |an )?(?:new|external) (?:candidate|"
                            r"applicant)(?:,? and (?:i am )?not (?:a |an )?(?:current|existing) (?:employee|associate|"
                            r"team member))?|^(?:yes,? )?i am not "
                            r"(?:a |an )?(?:current|existing) (?:employee|associate|team member)(?: of [\w&.' -]+)?",
                            re.I)
_ACCOUNT_EXISTS = re.compile(r"\b(?:account|e-?mail(?: address)?|user(?: ?name)?|"
                             r"login|profile)\b[^.?!]{0,40}\balready\b\s*(?:exists|"
                             r"registered|in use|in our system|on file|associated|taken|used|created|"
                             r"been (?:registered|used|taken|created))|"
                             # (and the site's other words for it, now that a Create Account comes first where the desk
                             # knows of none there: the owner's note 46 and its review. "There is already an account
                             # associated with...", "It looks like you already have an account", "We found an existing
                             # account", and a sentence of its own, "You already have an account."; never "Already have
                             # an account? Sign in", nor "If you already have an account, sign in")
                             r"\bthere(?: is|'s) already an? (?:account|profile)\b|"
                             r"\b(?:it )?looks like you(?:'ve| have)? already (?:have |got |created )?an? "
                             r"(?:account|profile)\b|\bwe found an? existing (?:account|profile)\b|"
                             r"(?:^|[.!]\s+)you already have an? account(?: with (?:us|this e-?mail(?: address)?))?"
                             r"\s*[.!]", re.I | re.M)
# (never in a sign-in's own help, which says it of an account the person may have: "Sign in with the email address
# you already used to apply", "If your profile was already created, sign in below", "Returning user? Sign in with the
# account you already created": the review of fix-ready-check, round 2)
_SIGN_IN_HELP = re.compile(r"^\W*(?:if|when|once|returning|already|with the|"
                           r"(?:please |to )?(?:sign|log)(?: |-)?in|login)\b", re.I)


def _says_account_exists(text: str) -> bool:
    """Does the page say the email has an account there already (_ACCOUNT_EXISTS), in a sentence of its own words,
    never in a sign-in's help on what to do with one (_SIGN_IN_HELP)?"""
    for m in _ACCOUNT_EXISTS.finditer(text):
        before = text[:m.start()]
        cut = max(before.rfind(c) for c in ".!?:\n")  # ("Login failed: an account with this email already…")
        if not _SIGN_IN_HELP.match(text[cut + 1:m.end()]):
            return True
    return False


_FORGOT = re.compile(r"\b(?:forgot|reset|recover)\b[^.?!]{0,20}\bpassword|trouble (?:signing|logging) in|"
                     r"can'?t (?:sign|log) in", re.I)
_RESET_PAGE = re.compile(r"forgot|reset|recover|new password|change (?:your )?password|"
                         r"set (?:a |your )?(?:new )?password", re.I)
_RESET_ASK = re.compile(r"\b(?:send|reset|request|submit|continue|next|e-?mail me)\b", re.I)
_RESET_SET = re.compile(r"\b(?:reset|update|change|save|set|submit|continue|confirm)\b", re.I)
_NOT_A_STEP = re.compile(r"\b(?:back|cancel|sign in|log ?in|return)\b", re.I)
_NEW_PASSWORD = re.compile(r"\bnew\b|confirm|verify|re-?enter|re-?type|again", re.I)
_OLD_PASSWORD = re.compile(r"\b(?:current|old|existing|temporary)\b", re.I)
# A page's title or heading that makes an account (BrassRing's "Create new account" over its "Account Information")
_MAKES_ACCOUNT = re.compile(r"\b(?:create|new|register|sign ?up|open)\b[^.]{0,20}\baccount\b|"
                            r"\baccount (?:creation|registration|set ?up)\b", re.I)
# A reset's page saying its email is on the way: "We have sent a link", "Check your inbox", and Workday's
# "You will receive an email with instructions ... if an account exists for this email address"
_RESET_SENT = re.compile(r"\b(?:sent|emailed)\b.{0,80}\b(?:link|e-?mail|instructions)|check your (?:e-?mail|inbox)|"
                         r"\byou(?:'ll| will) (?:receive|get) an? e-?mail\b|\bif an account exists\b", re.I)
# A reset's page saying there's no account for the email ("There is no user with that username or email")
_NO_ACCOUNT = re.compile(r"\bno (?:user|account|record|match)\b|"
                         r"\b(?:not|isn'?t|wasn'?t) (?:found|registered|recogni[sz]ed)|"
                         r"\b(?:don'?t|do not|didn'?t|did not) recogni[sz]e (?:this|that|your|the) e-?mail|"
                         r"does(?:n'?t| not) (?:exist|have an account|match (?:any|an) account)|"
                         r"\b(?:unknown|unrecogni[sz]ed) (?:user|e-?mail|account)|could(?:n'?t| not) find (?:an? |"
                         r"your )?(?:account|user)", re.I)
# A page that can't be opened again: SuccessFactors' sign-in page (career?_s.crb=...), good for one visit
_SPENT_PAGE = re.compile(r"an error occurred while processing your request|please go back to your original page|"
                         r"\b(?:session|page|link) (?:has )?expired\b", re.I)
# A page about making an account ("Create an account", amazon.jobs after an email it doesn't know)
_ACCOUNT_PAGE = re.compile(r"\b(create (?:an |your |a new )?account|sign up|register)\b", re.I)
_ACCOUNT_KINDS = {"text", "email", "tel", "select", "combobox", "listbox"}  # not check boxes or files
# A Create Account's own details, the only ones filled beside security questions (_fill_account_details)
_ACCOUNT_DETAIL_RULES = {"email", "first_name", "middle_name", "last_name", "preferred_last_name", "preferred_name",
                         "preferred_full_name", "full_name", "phone_type", "phone_code", "phone_ext",
                         "phone", "country"}
# A box that asks a question of its own ("In what town were you born?", "Name of your first pet")
# (never a plain "First name": a first pet's, car's, school's or street's is a question's)
_QUESTION_LIKE = re.compile(r"\?|^\s*(?:what|which|who|whose|where|when|why|how|in what|name of)\b|"
                            r"\b(?:maiden|born|birth|childhood|favou?rite|first (?:pet|car|school|job|employer|street|"
                            r"teacher|concert))\b", re.I)
_SOCIAL = re.compile(r"\b(google|apple|linked ?in|facebook|microsoft|indeed|seek)\b", re.I)


# ------------------------------------------------- steps, sign-ups and ways in
# (and BrassRing's "Let's get started", its application's first page once the account is made: probe 81)
_STEP = re.compile(r"^(save (?:and|&) continue|continue|next|next step|review|review (?:and|&) submit|"
                   r"review application|proceed|go to next step|start|let[\u2019']?s get started)$", re.I)
_FORWARD = re.compile(r"^(save (?:and|&) continue|continue|next|next step|review|review application|proceed|"
                      r"go to next step)$", re.I)


def _pressed_on(hands: Hands, over: Collection[Any] = ()) -> str | None:
    """The words of the button the person pressed last in the tab, None for none since the desk's own last press there
    (`over`: presses that say nothing more).
    While the desk fills a page its presses in it are heard too (a list it opens, a block it adds): of those, only a
    step's button or a Submit is theirs."""
    return next((p.words for p in reversed(hands.buttons) if p not in over and (
        0 < hands.filled < p.at or _forward({"text": p.words})
        or SUBMIT_RE.search(p.words) or FINALISH_RE.match(final_text(p.words)))), None)


def _forward(a: dict[str, Any]) -> bool:
    """Is this button a step's way on (_FORWARD: Next, Continue, Review)? Never a progress bar's own entry (the form
    reader's step_tab: Phenom's "Review" tab names the last step, on every step: Dutch Bros, the live check of
    Dec 13)."""
    return not a.get("step_tab") and bool(_FORWARD.match(final_text(str(a.get("text") or ""))))


_STEP_OF = re.compile(r"\bstep (\d+) of (\d+)\b", re.I)  # a progress bar's place: "current step 3 of 6"
# A sign-up for job alerts, a newsletter or a talent community (the form reader's SIDE_BOX), beside an
# application or on the page that thanks the person for one: its boxes and button are never the application's. What
# tells such a form from the application, as _NOT_TERMS tells an account's step: each word is _never_for_them's too (the
# tests check), and a wider list would take the application's own boxes for a sign-up's (a page taken for sent)
_SIDE_BOX =re.compile(r"job alerts?|alerts? by e-?mail|e-?mail alerts?|newsletter|\bsubscribe\b|talent (?:community|"
                       r"network|pool)|notify me|similar (?:jobs|openings|roles)|stay (?:connected|in touch)", re.I)
# A button that signs the person up, whose words say so ("Subscribe", "Join our Talent Community", "Sign up for job
# alerts"): never pressed for them in an account's or a reset's steps, wherever it stands (_account_button, _sign_in,
# _sign_in_ways, the Resend, a Create Account's last step). The kinds of _never_for_them's that a sign-up's button
# says, texts or calls among them, and a button's own ways of saying job alerts ("Email me jobs like this", "Send me
# jobs", "Email me new jobs", "Set up an alert"), which a box's or a page's words may say of something else ("text
# messages about jobs like this one" beside a consent): a button's alone. Never an account's or a reset's own ("Email
# me a reset link", "Send me a code", "Resend verification email")
_SIGN_UP_KINDS = ("signs up", "newsletter", "job alerts", "talent community", "marketing", "texts or calls")
_SIGN_UP_BUTTON = re.compile(r"\bjobs like (?:this|these)\b|\b(?:e-?mail|send|text) me\b.{0,40}?\b(?:jobs?|openings|"
                             r"roles|positions|opportunities|updates|alerts?|texts|news)\b|\bjobs? to my e-?mail\b|"
                             r"\bsave (?:this |my )?search\b|\b(?:set up|create|get|add)\b.{0,12}\balerts?\b|"
                             r"\b(?:notify|keep|update) me\b|\bget (?:notified|updates)\b|\bsign me up\b|"
                             r"\bopt[- ]?in\b|\bstay (?:connected|in touch)\b|\bsubscribe\b|"
                             r"\bsign ?up (?:for|to)\b(?! (?:an? |your |my )?account)",
                             re.I)


def _signs_them_up(action: dict[str, Any]) -> bool:
    """Does this button's own text sign the person up for job alerts, a newsletter, a talent community, marketing or
    texts?"""
    said = final_text(action.get("text") or "")
    return _never_for_them(said, only=_SIGN_UP_KINDS) is not None or bool(_SIGN_UP_BUTTON.search(said))
# Words that ask the person to go on with the form, after a step of it thanks them for applying
# ("Thank you for your application. Please complete the below questions.")
_GO_ON = re.compile(r"\bplease (?:complete|continue|answer|proceed|fill|finish|go on)\b|\b(?:complete|answer|"
                    r"fill (?:in|out)|respond to) (?:the |these |all )?(?:following|below|remaining)\b|"
                    r"\b(?:following|below|remaining) questions\b|\bquestions below\b", re.I)
# The same said more loosely, which a sent application's thanks may say too ("a few more steps in our hiring process"):
# read only on the page that the desk's own press of a step led to, never where the person may have sent it since
_NOT_UNTIL = re.compile(r"\bnot (?:yet )?(?:complete|completed|finished|submitted) (?:until|unless)\b", re.I)
# (after thanks that don't say it went in; never a survey)
_MORE_TO_DO = re.compile(r"(?:\b(?:few|some|several) (?:more|additional|final|last) (?:questions|steps)\b|"
                         r"\b(?:click|press|select|tap)\W+(?:continue|next)\W+to (?:begin|start|complete|finish|go on)"
                         r"\b)(?![^.]*\b(?:survey|feedback|experience|search)\b)", re.I)
_SIGN_IN_STEP = re.compile(r"create account\s*/\s*sign in|sign in\s*/\s*create account", re.I)  # Workday's step name
_ENTRY = re.compile(r"^(apply manually|apply now|apply online|apply|easy apply|quick apply|"
                    r"apply for (?:this|the) (?:job|position|role)(?: online)?|"
                    r"apply to (?:this )?job|start (?:your |my )?application|i'?m interested|"
                    r"continue to application|apply on (?:the )?(?:company|employer)(?:'s)? (?:site|website))$", re.I)
# The way back into an application the site kept from an earlier visit (Workday's job page shows "Continue Application"
# where its Apply was, its data-automation-id "continueButton": issue #112, note 38): a draft, whose answers are checked
# against the profile (Run.draft). The way in only on a page whose one way in it is, and only where it's this job's
# (_own_draft); never a dialog's way on (_notice), nor a sign-up's or an account page's button: those stop as before
_DRAFT_ENTRY = re.compile(r"^continue (?:your |my )?(?:saved )?application$", re.I)


# the way on of a form's first boxes to the application itself (Paycom's "Getting You Started")
_GOES_TO_APPLICATION = re.compile(r"^continue to application$", re.I)


# A link that reads as going on with an application already begun ("Complete Your Application"): a kept draft's, as
# Continue Application is, though a button of these words may send what's filled in, so a link alone (the reader's
# way_link)
_FINISH_DRAFT = re.compile(r"^complete (?:your|the) application$", re.I)


def _is_draft(action: dict[str, Any]) -> bool:
    """Is a button or link one of an application kept from an earlier visit (_DRAFT_ENTRY, _FINISH_DRAFT)?"""
    said = final_text(action.get("text") or "")
    return bool(_DRAFT_ENTRY.match(said) or action.get("way_link") and _FINISH_DRAFT.match(said))


def _way_in(text: str) -> bool:
    """A posting's way into its application: an Apply (_ENTRY), or a saved draft's Continue Application."""
    return bool(_ENTRY.match(text) or _DRAFT_ENTRY.match(text))


def _action_in(action: dict[str, Any]) -> bool:
    """A way into the application by its words (_way_in), or a link the form reader marks as one that goes on to the
    rest of it ("Fill Out Application": Five Guys' Phenom, the live check of Dec 23)."""
    return bool(action.get("way_link")) or _way_in(final_text(action.get("text") or ""))
# The words of a button that sends an application once it's filled in: on a form, never the way in
_APPLY_SENDS = re.compile(r"^(apply|apply now|apply online|easy apply|quick apply|apply for (?:this|the) (?:job|"
                          r"position|role)(?: online)?|apply to (?:this )?job)$", re.I)
_AVOID = re.compile(r"autofill|with resume|resume parse|sign ?in|log ?in|create account|register|upload|back|"
                    r"previous|cancel|save for later|withdraw|delete|remove|search|share|print|email (?:me|this)", re.I)


# ---------------------------------------- notices, agreements and attestations
# A button that agrees to something ("I Acknowledge the Privacy Notice", Schwab's iCIMS sign-in):
# never pressed for the person
_AGREEMENT = re.compile(r"^(?:i )?(?:acknowledge|agree|accept|consent)\b.*\b(?:notice|terms|policy|privacy|statement|"
                        r"agreement|conditions)\b|^i (?:acknowledge|agree|accept|consent)\b", re.I)
# A decline button's own words that say it's a cookie banner's ("Decline cookies", "Necessary only", "Reject optional")
_NAMES_COOKIES = re.compile(r"cookie|necessary|essential|optional", re.I)
_EXPERIENCE_PAGE = re.compile(r"my experience|work experience|employment history", re.I)
# A note laid over the page (Nikon's UKG board: "Accessibility Note") with nothing else to press.
_DISMISS_NOTE = re.compile(r"^(dismiss(?: (?:note|notice|message))?|close (?:note|notice|message))$", re.I)
# With settings.accept_notices: an employer's notice about AI or automated screening of applications
# (Eightfold's: "… uses an artificial intelligence ("AI") recruiting software …"), and its button that
# agrees to it
_AI_NOTICE = re.compile(r"\bartificial intelligence\b|\b(?-i:AI)\b|\bmachine learning\b|\bautomated (?:employment )?"
                        r"decision|\bautomated (?:screening|assessment|evaluation|processing|tools?|systems?)\b", re.I)
_ABOUT_APPLYING = re.compile(r"recruit|applica|candidate|hiring|resume|screening", re.I)
_AGREES = re.compile(r"^(?:yes,? )?(?:i )?(?:agree|accept|consent|acknowledge)(?: (?:and|&) (?:continue|proceed))?$|"
                     r"^i understand$", re.I)
# and an application's attestation: that its information is true and complete ("I certify that the
# information contained in the application … is correct"), or consent to the background check that
# comes with applying. Never a newsletter's, job alerts' or marketing's (_attests_more)
_ATTESTS = re.compile(r"\b(?:certif(?:y|ies)|attest|affirm|declare|acknowledge|confirm)\b.{0,200}?\b(?:information|"
                      r"answers?|statements?|responses?|facts)\b.{0,200}?\b(?:true|correct|complete|accurate)\b|"
                      r"\b(?:consent|authori[sz]e|agree)\b.{0,120}?\bbackground (?:check|screening|investigation)",
                      re.I | re.S)
_ATTEST_KINDS = {"select", "listbox", "combobox", "checkbox", "checkbox_group", "radio_group"}
# and, the owner's call (Oct 10), an employer's privacy notice and terms of use: a gate's "I Accept"
# (Kforce's Taleo privacy agreement), "I Acknowledge the Privacy Notice" (Schwab's iCIMS), a dialog,
# or a required box ("I have read and agree to the Privacy notice and Terms of use": ASM's;
# "Terms of Use & Data Privacy Statement: Please accept ...": EMD's)
_TERMS = re.compile(r"\bprivacy\b|\bdata protection\b|\bterms (?:of (?:use|service)|and conditions|& conditions)\b|"
                    r"\b(?:candidate|applicant) (?:notice|statement|agreement)\b|\bpersonal (?:data|information)\b|"
                    r"\b(?:gdpr|ccpa)\b", re.I)
_ACCEPTS = re.compile(r"\b(?:agree|accept|acknowledge|consent|have read|understand)\b", re.I)
_TAKES_IN = re.compile(r"^(?:ok|okay|got it|continue|proceed)$", re.I)
# A dialog that offers how to start an application's profile (Eightfold's "Profile Bootstrapping", Northrop
# Grumman's, live, Oct 2026: "Create your profile with existing information"): a button to upload the resume,
# with its file box in the dialog, and one to enter the information by hand. A choice, not an agreement
_UPLOAD_RESUME = re.compile(r"^(?:upload|attach|choose|select)(?: (?:your|my|a|the))? (?:resume|cv|résumé)"
                            r"(?: ?/ ?(?:resume|cv|résumé))?(?: file)?$", re.I)
_ENTER_INFO = re.compile(r"^(?:(?:enter|fill in|add)(?: (?:your|my|the))? (?:information|info|details|profile)"
                         r"(?: manually| myself)?|(?:enter|fill in) manually)$", re.I)
# A Create Account form's link that opens the site's data privacy statement to be read and accepted: the site
# makes no account without it (SuccessFactors', live, Oct 10, 2026: "Read and accept the data privacy statement.",
# which opens the statement in a dialog with Accept and Decline). Its words accept a privacy notice or terms
# (_agrees_to_terms), and nothing more
_STATEMENT_LINK = re.compile(r"^(?:please )?(?:read|view|open)\b", re.I)
# How much of a notice named for the employer's privacy statement or terms (in its heading) is read for what's
# never agreed to: its opening. The statement's long text speaks of its affiliates, marketing and cookies as
# its practices (APS's, live: "... Company and its affiliated companies ..."), which don't sign anyone up
NOTICE_OPENING = 300
# (but a legal waiver, an arbitration agreement or a jury trial waived, and a sign-up in so many words, are never agreed
# to for the person however deep in its text they sit: ANYWHERE)
# A consent to be considered for other open positions as well as the one applied to (Northrop Grumman's
# Eightfold "Contact Consent", live, Oct 2026: "I understand that I may be considered for other open
# positions in my country, in addition to the role(s) to which I apply"). The owner's call (Oct 10): given
# for the person on an account form the site won't make the account without it (marked required, or
# refused until it's given), never otherwise, nor with a newsletter, job alerts or the like in its words
_OTHER_POSITIONS = re.compile(r"\bconsider(?:ed|ation)?\b.{0,60}?\bother (?:open |suitable |relevant |available )?"
                              r"(?:positions|roles|jobs|openings|opportunities)\b", re.I | re.S)
# A box that also says something about the person ("... and confirm I am authorized to work in the US"):
# theirs, as the profile answers those
_CLAIMS = re.compile(r"\b(?:authori[sz]ed|sponsor\w*|eligib\w*|citizen\w*|years? (?:old|of age)|at least \d+|"
                     r"over (?:the age|\d+)|or older|licen[cs]e|degree|convict\w*|felon\w*|criminal|drug|relocat\w*|"
                     r"willing|veteran|disabilit\w*|cdl|i am|i have (?:a|an|been|never|not))\b", re.I)
# and a question about something else beside the agreement ("Have you ever been convicted ...? I certify ...")
_OTHER_QUESTION = re.compile(r"\b(?:have|do|are|will|can|did|were|would|has|is) you\b(?! (?:agree|accept|acknowledge|"
                             r"consent|certify|understand|have read|read|confirm)\b)", re.I)
# An attestation's consequence clauses, which say nothing about the person: "I understand that if I am employed,
# false statements are cause for dismissal", "this is a drug-free workplace", "eligibility for employment is
# contingent on a background check", "I may be required to present a valid driver's license" (the review of 0.3.175);
# and an agreement's own asides ("I am aware that I can withdraw my consent", "I understand that I am providing my
# information voluntarily", "I have a copy of it": the review of 0.3.176). Blanked before _CLAIMS and _OTHER_QUESTION
# read a label
_CONSEQUENCE = re.compile(r"\b(?:if|when|should|once) i am\b|\bi (?:understand|acknowledge)(?: that)? i am (?:subject|"
                          r"not guaranteed|applying|required|being considered|providing)\b|\bdrug[- ]free\b|"
                          r"\beligibility for (?:employment|hire)\b|"
                          r"\b(?:may|will|would) be required to (?:present|provide|show|obtain|pass|submit)\b[^.;]*|"
                          r"\bi am aware\b|\bi have a copy\b", re.I)
# A Create Account box's age statement ("I am 16 years or older, and I have read the Privacy Notice": Microchip's
# Workday), which the profile answers (work_authorization.over_18) when it says the person is over 18
_AGE_STATED = re.compile(r"\bi am (?:at least )?(?:1[3-8]|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen)"
                         r"(?: years?)?(?: of age| old)?(?: or (?:older|over|above))?\b", re.I)


def _about_person(label: str) -> bool:
    """An attestation's words that also say something about the person, or ask them another question (_CLAIMS,
    _OTHER_QUESTION), its consequence clauses aside: such a box is theirs."""
    said = _CONSEQUENCE.sub(" ", label)
    return bool(_CLAIMS.search(said) or _OTHER_QUESTION.search(said))


# A bot check's badge on a page ("Protected by hCaptcha", reCAPTCHA's): a press it holds is the person's
_BOT_BADGE = re.compile(r"\bh ?captcha\b|\brecaptcha\b", re.I)
# A dialog that mentions personal data but isn't a notice to take in ("could not be saved", "overwrite?")
_NOT_A_NOTICE = re.compile(r"\berror\b|could ?n[o']t|failed|signed? (?:you )?out|overwrite|existing (?:profile|"
                           r"account)|\bdelete|\bremove|withdraw|expired?\b", re.I)

# An attestation's words that certify the application's own information (beside which an at-will sentence may stand:
# the second review of 0.3.170)
_OWN_INFO_TRUE = re.compile(r"\b(?:information|answers?|responses?)\b[^.]{0,80}\b(?:true|correct|complete|accurate)\b",
                            re.I)
# What an attestation names in passing that signs no one up: the employer's affiliates and its offers of employment
# ("... and authorize Acme and its affiliates to conduct a background check": the review's). Those words alone are taken
# out, and only for the kinds they'd be read as (_PASSING_KINDS): every other kind is read in the whole label
_ATTESTED_IN_PASSING = re.compile(r"\baffiliat\w*|\boffers? of employment", re.I)
_PASSING_KINDS = frozenset({"their data shared", "offers"})
# - an attestation's label: the precise kinds and the mail it may sign up for. Not the future opportunities false
#   statements cost ("... may disqualify me from future opportunities"), which a certification names, nor the site's
#   cookie policy it has read or how long it keeps the application ("I understand Acme will retain my application"),
#   as before (the review of 0.3.208); an agreement's are _agrees_to_terms's to read. Being considered for similar
#   roles is refused (job alerts' "similar roles"): a consent to other roles, which CLAUDE.md keeps narrow
_ATTESTED_KINDS = (PRECISE - {"cookies", "their data kept"}) | {EMAILS, MAIL}
# - a group of ticks' own label: a legal waiver and the terms of employment alone, as before ("Privacy and Marketing
#   Preferences" over its "I accept the privacy notice": the review of 0.3.208); each tick's words are read in full
_GROUP_LABEL_KINDS = frozenset({"arbitration", "waiver", "at-will"})


def _attests_more(label: str, group: bool = False) -> str | None:
    """What an attestation's label takes in that's never agreed to for the person (_never_for_them, _ATTESTED_KINDS, or
    a group's _GROUP_LABEL_KINDS), less what such words name in passing: its affiliates and its offers of employment
    (_ATTESTED_IN_PASSING), and an at-will sentence beside a certification of the application's own information
    (_OWN_INFO_TRUE: the second review of 0.3.170). None when it's no more than that."""
    kinds = (_GROUP_LABEL_KINDS if group else _ATTESTED_KINDS) - ({"at-will"}
                                                                  if _OWN_INFO_TRUE.search(label) else set())
    return _never_for_them(label, only=kinds - _PASSING_KINDS) \
        or _never_for_them(_ATTESTED_IN_PASSING.sub(" ", label), only=kinds & _PASSING_KINDS)


def _agrees_to_terms(text: str) -> bool:
    """Words that accept an employer's privacy notice or terms of use, and nothing more: nothing never agreed to for the
    person (_never_for_them, _AGREEMENT_KINDS: a newsletter's or the like, the terms of employment, a waiver), not a
    fact about the person, not another question."""
    return bool(_TERMS.search(text) and _ACCEPTS.search(text) and not _never_for_them(text, only=_AGREEMENT_KINDS)
                and not _CLAIMS.search(text) and not _OTHER_QUESTION.search(text))


def _terms_notice(heading: str, text: str) -> tuple[bool, bool]:
    """Is a dialog the employer's privacy notice or terms to take in, and may its Ok do it? Named so
    in its heading ("Privacy Policy of Example Corp": its Ok too), or asking in its words to accept
    them; never one about an error, a profile to overwrite or the like, nor what's never agreed to (_never_for_them).
    One named in its heading is the statement itself, and only its opening is read for those (NOTICE_OPENING),
    but all of it for a legal waiver or a sign-up in so many words (ANYWHERE)."""
    named = bool(_TERMS.search(heading))
    said = f"{heading} {text[:NOTICE_OPENING] if named else text}"
    if (_never_for_them(said, only=_AGREEMENT_KINDS) or _never_for_them(text, only=ANYWHERE)
            or _NOT_A_NOTICE.search(said)):
        return False, False
    return named or bool(_TERMS.search(text) and _ACCEPTS.search(text)), named


# ---------------------------------------------------------------- what went in
# A fill the page never let happen (it timed out, its script failed, a dialog stood over the box):
# the profile has the answer, so it's no question for the person
_FILL_BROKE = re.compile(r"^(?:TimeoutError|Error|TargetClosedError|DialogOpen)\b")


def _quietly(fn: Callable[..., None]) -> Callable[..., None]:
    """For the "What went in" panel's record: whatever goes wrong keeping it, the job goes on as it would have (nothing
    logged, that much of the record not kept)."""
    @functools.wraps(fn)
    def kept(*args: Any, **kwargs: Any) -> None:
        with contextlib.suppress(Exception):
            fn(*args, **kwargs)
    return kept


@dataclass
class WentIn:
    """What went into one application, for its card's "What went in" panel on the desk page, so the person can check
    the answers at a glance instead of reading each review page again. Only there: never logged, noted, reported or
    saved with a page. Each box's last answer (by its place: key_for), a file by its name, what was agreed to for the
    person, the account made, and the optional questions left empty. Never a password, an emailed code or a security
    question's answer (_kept_out), and bounded (WENT_IN_ANSWERS, WENT_IN_CHARS, WENT_IN_LINES). Plain text alone, so
    Run.public() stays JSON's."""
    # by place: page, section, label, value, kind ("answer", "choice": one of a list's own, "file")
    answers: dict[str, dict[str, str]] = field(default_factory=dict)
    left: dict[str, dict[str, str]] = field(default_factory=dict)  # optional questions left empty, by place
    agreed: list[str] = field(default_factory=list)  # notices, terms and attestations agreed to for the person
    accounts: list[str] = field(default_factory=list)  # accounts made
    # a saved draft's answers the desk changed to the profile's, "<label>: <old> → <new>" (issue #112, note 38's
    # review): here alone, as the draft's old answers are no detail of the profile's that a report's scrubber knows
    changed: list[str] = field(default_factory=list)
    full: bool = False  # answers past WENT_IN_ANSWERS went in too, not kept here
    # Each box's place as first kept, by its page's address and its id (a box keeps its place while the page around it
    # changes: an error heading drawn over it, a block added), and the page each place was first taken on. Never in
    # public()
    places: dict[str, str] = field(default_factory=dict)
    claimed: dict[str, str] = field(default_factory=dict)
    # For the look over it before the desk sends it by itself (pipeline_sending), never in public(): what each box the
    # desk put an answer in was given and showed then, by place (None for one whose answer is never kept: an ID, a
    # code), and what that look has found
    put_in: dict[str, Put | None] = field(default_factory=dict)
    put_asks: dict[str, str] = field(default_factory=dict)  # and what each of them asked
    over: LookedOver = field(default_factory=LookedOver)
    # What the desk's fills put in the boxes of the step it is on, by the box's id: the box as it was read then, and
    # what went in (None for one never kept): whether the page still holds it is looked at before its button is pressed
    # (_answers_gone). A lap's fill begins with those still there (still_in); `words`: the page's, as that fill began
    fresh: dict[str, tuple[dict[str, Any], Any]] = field(default_factory=dict)
    words: Counter[str] = field(default_factory=Counter)
    # the boxes of a step the person's Carry on went on from with what the desk filled in gone: said on the ready card
    emptied: dict[tuple[Any, ...], list[Look]] = field(default_factory=dict)
    declined: bool = False  # the desk gave a No of its own to a sign-up (settings.decline_sign_ups)

    def still_in(self, data: dict[str, Any]) -> None:
        """The page as a lap's fill begins on it: what went in before and shows no more is that fill's to put in."""
        full = {str(f.get("id")) for f in data.get("fields") or [] if isinstance(f, dict) and not _no_answer(f)}
        self.fresh = {fid: put for fid, put in self.fresh.items() if fid in full}

    def key_for(self, url: str, box_id: str, base: str, page: str) -> str:
        """The place a box is kept under: its first one, by its page's address and its id (an id alone is its page
        load's three letters and a count, which a load elsewhere can repeat). New, it's `base` (the page's address, the
        box's section, label and sub-label, and which of the boxes so placed it is: _went_bases) where that place is
        free or was taken on the same page: the box drawn again (a Workday address block redrawn after its Country
        changed, a step gone back to) or the page loaded again, whose last answer is this one's. Taken on another page
        at the same address (a step drawn in place, or loaded afresh: Taleo's flow.jsf), this is another box: `base`
        with its page's name."""
        at = f"{url} {box_id}"
        if at in self.places:
            return self.places[at]
        for kept in (self.places, self.claimed):  # (the oldest go: boxes of pages long gone)
            if len(kept) >= 4 * WENT_IN_ANSWERS:
                for old in list(kept)[:WENT_IN_ANSWERS]:
                    del kept[old]
        first = self.claimed.setdefault(base, page)
        self.places[at] = key = base if first == page else f"{base} | {question_key(page)}"
        return key

    @_quietly
    def put(self, key: str, entry: dict[str, str]) -> None:
        """A box's answer: its last one stands, where (and under the page) its first one was."""
        if key in self.answers:
            entry = {**entry, "page": self.answers[key].get("page", entry.get("page", ""))}
        elif len(self.answers) >= WENT_IN_ANSWERS:
            self.full = True
            return
        self.answers[key] = entry
        self.left.pop(key, None)

    @_quietly
    def leave(self, here: set[str], left: dict[str, dict[str, str]]) -> None:
        """The optional questions a fill left empty, `here` the places of the boxes on its page: what an earlier fill
        left empty of those boxes is gone."""
        self.left = {k: v for k, v in self.left.items() if k not in here}
        for key, entry in left.items():
            if key not in self.answers and len(self.left) < WENT_IN_LINES:
                self.left[key] = entry

    @_quietly
    def forget(self, places: set[str]) -> None:
        """A block deleted from the page (a school's), with what went into it and what was left empty in it."""
        for kept in (self.answers, self.left, self.put_in):
            for key in places & set(kept):
                del kept[key]

    @staticmethod
    def _say(lines: list[str], line: str) -> None:
        line = " ".join(line.split())
        line = line if len(line) <= WENT_IN_CHARS else line[:WENT_IN_CHARS - 1].rstrip() + "…"
        if line and line not in lines and len(lines) < WENT_IN_LINES:
            lines.append(line)

    @_quietly
    def agree(self, line: str) -> None:
        self._say(self.agreed, line)

    @_quietly
    def change(self, line: str) -> None:
        self._say(self.changed, line)

    @_quietly
    def account(self, line: str) -> None:
        # (without the log's hint of where to turn the setting off)
        self._say(self.accounts, re.sub(r"\s*\(manage_accounts: false[^)]*\)\s*$", "", line))

    def public(self) -> dict[str, Any] | None:
        if not (self.answers or self.left or self.agreed or self.accounts or self.changed):
            return None
        return {"answers": [{k: v for k, v in e.items() if k != "kind"} for e in self.answers.values()
                            if e.get("kind") != "file"],
                "files": [{"label": e["label"], "name": e["value"]} for e in self.answers.values()
                          if e.get("kind") == "file"],
                "agreed": list(self.agreed), "accounts": list(self.accounts),
                **({"changed": list(self.changed)} if self.changed else {}),  # (a saved draft's only)
                "left": [dict(e) for e in self.left.values()], "full": self.full}


# -------------------------------------- a job's run, and a pass over its pages
LAST_ACTION_KEPT = 300  # characters of a last action's target kept (Run.did): scrubbed, then cut, where it's said

# Why a job stopped for the person, as a word that stays put when the words said to them change (the review of Oct 18:
# the nightly sorted its stops by their messages' words, and a message reworded moved an employer between "look at"
# and "expected"). Every Applier._pause names one (tests/test_pause_messages.py reads each call); it's the run's
# `code`, kept in its history line, the live check's rounds, a report's and a note's header and the desk's card
# (data-code), and the nightly's scripts/nightly_summary.py why() sorts by it. A new kind of stop gets a code of its
# own here, and a why() line there.
STOP_CODES = frozenset({
    # what the form asks that the desk can't answer from the profile
    "questions", "profile_gap", "degree_list", "box_refused_answer", "box_not_filled", "upload_not_kept",
    # a skill the person chose to take out, left for them to finish
    "skill_theirs",
    "resume_not_remade",
    # a step that wouldn't go on, or no way found into or through the application
    "step_not_saved", "no_step_button", "button_greyed", "no_way_in", "too_long", "agreement_stayed",
    # the site's own trouble (or one the desk can't tell from it: a host that couldn't be reached)
    "blank_page", "page_not_loaded", "site_error", "site_went_wrong", "site_unreachable", "site_down",
    "site_blocks", "try_later", "posting_closed", "application_ended",
    # the person's by the rules
    "bot_check", "captcha", "cookie_banner", "notice_theirs", "agreement_theirs", "sends_first", "practice_stop",
    "profile_dialog", "assessment", "screening", "maybe_duplicate", "tailor", "cover_letter", "posting_changed",
    # accounts, sign-ins and emails: the person's steps, then the desk's own that didn't work
    "account_theirs", "account_form_filled", "account_captcha", "security_questions", "email_code",
    "verify_pending", "account_form_more", "account_step_failed", "sign_in_refused", "reset_failed",
    "reset_pending",
    # the send
    "your_submit", "submit_not_allowed", "account_as_you_apply", "review_errors", "not_submitted", "submit_failed",
    "check_submit", "restarted",
})
# The stops where a box may be fixed by hand, so the desk may offer to remember the fix (Applier.corrections). Never a
# sign-in, account, security question, emailed code, bot check, CAPTCHA, notice, agreement, assessment or Submit stop
CORRECTABLE = frozenset({"questions", "box_refused_answer", "box_not_filled", "review_errors", "step_not_saved",
                         "degree_list", "profile_gap"})
# The stops whose page's boxes are the application's, where what the person puts in one is told (Applier.hear): never a
# bot check, a CAPTCHA, a sign-in, an emailed code or an account's page
HEARD = CORRECTABLE | {"button_greyed", "no_step_button", "upload_not_kept", "not_submitted", "your_submit",
                       "skill_theirs"}
# The kinds of box a fix is read from (never a tick box, a file or a password): a choice, or a count typed in a
# one-line box (never a paragraph's box: Applier._fix_offer)
_CORRECTED_CHOICES = frozenset({"select", "radio_group", "combobox", "listbox"})
_CORRECTED_KINDS = _CORRECTED_CHOICES | {"text"}
# Offers at one Carry on, at most
CORRECTIONS_MOST = 3
# A job's states in which its offers are gone (it went in, was skipped or failed): none shown, a Yes refused
OFFERS_GONE = frozenset({"submitted", "skipped", "failed"})
CORRECTIONS_WAIT = 2.5  # seconds the boxes' look at a stop, or at Carry on, may take: past it, no offer
# The places on a page where no fix is ever offered (a box's section or sub-label, or the page's headings): security
# questions, a signature, an attestation or acknowledgement, another person's details (an emergency contact, a
# reference, a supervisor), banking or payment, and equal opportunity (EEO) self-identification
_FIX_PLACE_NEVER = re.compile(
    r"\bsecurity\b|\bsecret\b|\bchallenge\b|signat|\bsign\b|\be-?sign|\battest|acknowledg|\bemergency\b|"
    r"\breferences?\b|\breferees?\b|\bsupervisor|\bmanager\b|\bbank|\bdirect deposit\b|\bpayment|\bpayroll\b|"
    r"\b(?:credit|debit) card\b|\bbilling\b|\beeo\b|equal (?:employment )?opportunit", re.I)
# The questions whose answer is never offered to be remembered, by their words: a number that tells a person or an
# account (an ID, a licence's, a bank's or a card's), a code, a PIN or a passcode, a name (to sign with, or anyone's),
# initials, a visa, immigration or citizenship status or country, a place or date of birth, another person's details,
# banking, a person's education (the profile's to say: coursework is not a degree), a job's own block (its dates, title,
# employer, why it was left) or a start date, an identifier or membership, residence, legal or work authorization,
# export control or a clearance, where the person lives or is reached (city, address, phone, email, zip, state,
# country, a link or handle), a firing, pay in any words, being a student, a pre-employment physical, medical exam or
# drug screen, the job the person holds now (current, present: an answer that goes out of date), equal opportunity
# (EEO), and a label that is only "Answer"
_FIX_LABEL_NEVER = re.compile(
    r"\bbest times?\b|\bboard of directors\b|"  # (when the person is reached; a seat held now: 0.4.55's review)
    r"\bnumbers?\b|\bno\.|#|\bids?\b|\bssn\b|\bsin\b|social security|passport|licen[cs]e (?:number|no)|\baccounts?\b|"
    r"\brouting\b|\bcards?\b|\biban\b|\bswift\b|\bcodes?\b|\bpins?\b|pass ?codes?|password|\botp\b|one[- ]time|"
    r"\bverif|\bsign\b|signat|\binitials?\b|\bnames?\b|\bvisas?\b|immigra|\bpermits?\b|green card|citizen|"
    r"nationalit|\bbirth|\bborn\b|\bdob\b|\bemergency\b|\breferences?\b|\breferees?\b|\bsupervisor|\bmanager\b|"
    r"\bbank|\bdeposits?\b|\bpayment|\bpayroll\b|degree|diploma|\bged\b|educat|\bgpa\b|"
    r"\bdates?\b|\bstart\b|\bwhen\b|\btitles?\b|\bemployer|\bcompany\b|\bleaving\b|\bleft\b|"
    r"identif|\bresiden(?:t|ts|ce|cy)\b|\blawful|\blegal|authori[sz](?:ation|ed)|\bexport|\bitar\b|\bclearance\b|"
    r"\bcity\b|\btown\b|\baddress|\bstreet\b|\bphones?\b|\bmobile\b|\be-?mail|\bzip\b|\bpostal\b|\bstate\b|"
    r"\bcountry\b|\bcounty\b|\blocation\b|\bwhere do you live\b|\bmember(?:ship)?\b|\bunion\b|\bfired\b|"
    r"\bterminat|\bdischarg|\bdismiss|\bincome\b|\bearnings?\b|\brate\b|\bsalar|\bwages?\b|\bpay\b|"
    r"\burl\b|\bwebsite\b|\blinkedin\b|\bprofile\b|\bhandle\b|\busername\b|\bdependents?\b|\bkids\b|"
    r"\bold\b|\bmilitary\b|\barmed\b|\bveteran|\bserv(?:e|ed|ice)\b|\bsick\b|\babsen|\bsmok|\bdrinks?\b|"
    r"\balcohol|\bdisciplin|\blet go\b|\bresign|\bseparat|\bdriving record\b|\bviolations?\b|\bspeeding\b|"
    r"\btickets?\b|\baccidents?\b|\bcredit\b|\bbankrupt|\bchild support\b|\bgarnish|\bworkers.? comp|\bgrade\b|"
    r"\bhigh school\b|\bschool|\bcollege\b|\buniversit|\bgraduat|\bbachelor|\bassociate\b|\benrolled\b|"
    r"\bmiles?\b|\bcommute\b|\breside\b|\bneighbo|\bregion\b|\bcontact\b|\btext (?:you|messages?)\b|"
    r"\b(?:to|time to) call\b|\bcall you\b|\bbadge|\bdollars?\b|\bthousand\b|\bper (?:hour|year|annum)\b|"
    r"\bhow much\b|\bvacation\b|\bpto\b|\btime off\b|\bown a (?:car|vehicle)\b|"
    r"\baccommodat|\bdisabil|\bchild ?care\b|\bfamily\b|\bmarri|\bspouse|\bfoster\b|\brehab|\brecovery\b|"
    r"\bdiabet|\bhealth|\bmedical\b|\bconditions?\b|\bdifferential\b|\bnavy\b|\bmarines?\b|\barmy\b|"
    r"\bair force\b|\bcoast guard\b|\bcorps\b|\bnational guard\b|\breserves?\b|\btrial\b|\bhome\b|"
    r"\bparents?\b|\bunited states\b|\bnative\b|\bmother|\bfirst language\b|\bprimary language\b|"
    r"\breligio|\bchurch\b|\bpregnan|\banother job\b|\bsecond job\b|\bother job\b|\bdeaf|\bblind\b|"
    r"\bwheelchair\b|\bprison\b|\bjail\b|\bprobation\b|\bsabbath\b|\bpassport\b|\blast employer\b|"
    r"\blast year\b|\bsuspended\b|\bfirearms?\b|\bweapons?\b|\bguns?\b|"
    r"\bstudents?\b|\benroll|\bclasses\b|\bcoursework\b|\bsemester\b|\bgraduat|"
    r"\bpass\b.{0,30}\bphysical\b|\bphysical exam|\bmedical exam|\bdrug\b|\bscreen(?:ing)?\b|"
    r"\bcurrent(?:ly)?\b|\bpresent(?:ly)?\b|\bright now\b|\beeo\b|equal (?:employment )?opportunit|"
    r"^\W*(?:your\s+)?(?:answer|response|reply)\W*$", re.I)
# WHAT IS OFFERED, the whole of it (Applier._fix_offer): a fix is offered only for a question of one of these ordinary
# kinds, by its label's words (or one of the question bank's, data/question_bank.yaml: its questions are by rule the
# person's own everywhere), and then only where every never above and the rest of _fix_offer's tests allow it
FIX_OFFERED: tuple[tuple[str, re.Pattern[str]], ...] = (
    # a count of experience with a skill, a tool or a kind of work, in so many words: "Years of experience", "Years of
    # relevant experience", "How many years of experience with PLCs?", "Experience with vacuum pumps (years)"; or years
    # spent at a hands-on task on a thing ("Years operating a forklift", "Years maintaining CNC machines"). Never a bare
    # "years with" or "years in" (with the Marines, in recovery: a rule can't tell those from a tool), nor years at an
    # employer, at a current job, of age, of schooling, of service or of residence (the lookahead, and the never words)
    ("experience", re.compile(
        r"^(?!.*\b(?:at (?:this|our|the|your)|for (?:us|this|our)|here|current (?:role|job|position|employer)|"
        r"military|armed|serv(?:e|ed|ice)|school\w*|college|universit\w*|grade|age|old|resid\w*|living|live)\b)"
        r"(?:.*\byears? of (?:\w+ ){0,3}experience\b|.*\bexperience (?:with|in|using|operating)\b.*\byears?\b|"
        r"\W*(?:how many )?years (?:of experience )?(?:operating|programming|maintaining|repairing|troubleshooting|"
        r"calibrating|servicing|machining|welding|soldering)\s)", re.I)),
    # a physical requirement of the work (never "stand" alone: "stand trial")
    ("physical", re.compile(
        r"\b(?:lift(?:ing)?|carry|stand(?:ing)? for|on your feet|climb(?:ing)?|ladders?|respirators?|clean ?rooms?|"
        r"gowns?|bunny suit|safety (?:shoes|boots|glasses)|steel[- ]toe\w*|ppe|personal protective|bend(?:ing)?|"
        r"kneel(?:ing)?)\b", re.I)),
    # the schedule asked and the person's availability to work it (never with childcare, family, another job, nor a
    # differential: the never words)
    ("schedule", re.compile(
        r"\b(?:shifts?|nights?|weekends?|overtime|holidays?|on[- ]call|rotating|hours (?:per|a|each) week|"
        r"full[- ]time|part[- ]time|schedules?|12[- ]hour)\b", re.I)),
    # willingness to travel (or commute) for the work, in general terms: never where the person lives or how far
    ("travel", re.compile(
        r"\b(?:willing|able|open|available) to (?:travel|commute)\b|\btravel (?:up to|requirements?|required)\b|"
        r"\b\d{1,3} ?%(?: of the time)? travel\b|\bpercent(?:age)? (?:of )?travel\b", re.I)),
    # a language the person speaks (never at home, their parents', a native, first, mother or primary language: the
    # never words)
    ("language", re.compile(r"\b(?:do you speak|can you speak|speak \w+ fluently|fluent in|fluency in|bilingual|"
                            r"languages? (?:do|can) you speak)\b", re.I)),
    # reliable transportation, or a valid driver's license: Yes or No alone
    ("transport", re.compile(r"\breliable transportation\b|\bvalid driver'?s'? licen[cs]e\b", re.I)),
)


def _fix_kind(label: str, value: str) -> str | None:
    """The ordinary kind of question a label asks that a fix may be offered for (FIX_OFFERED's, or "bank" for one of
    the question bank's), or None: no offer."""
    for kind, pattern in FIX_OFFERED:
        if pattern.search(label):
            if kind == "transport" and not re.fullmatch(r"\W*(?:yes|no)\W*", value, re.I):
                return None
            return kind
    for entry in config._bank_entries():
        try:
            if re.search(str(entry["match"]), label, re.I):
                return "bank"
        except re.error:
            continue
    return None


# A typed answer offered at all: a count (a whole number of three figures at most), to a question that asks one
_FIX_COUNT_VALUE = re.compile(r"\d{1,3}")
_FIX_COUNT_ASKED = re.compile(r"\bhow many\b|\b(?:years|months)\s+(?:of|with|in|as|at|working)\b|"
                              r"\bnumber of (?:years|months)\b", re.I)
# An answer that is a date (a job's or school's, a start date): one block's or one day's, never offered
_FIX_DATE = re.compile(r"\d{1,4}\s*[/.-]\s*\d{1,2}(?:\s*[/.-]\s*\d{1,4})?|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|"
                       r"nov|dec)[a-z]*\.?\s+\d", re.I)
# The stops that are the site's own passing trouble, not the person's nor the desk's: tried again by itself
# (RETRY_AFTER, RETRY_LATER, RETRY_AT_START), where the card asks nothing and no Submit was pressed. Never
# site_blocks, nor a person's stop
# (never site_unreachable: its card says to apply in the person's own browser, which a try after it could send twice)
SITE_ERRORS = frozenset({"try_later", "site_error", "site_went_wrong", "site_down", "blank_page", "page_not_loaded"})
# B2: stops whose tab the desk watches, carrying on by itself once the person has done the one thing it waits on there
# (_obstacle_gone's condition for each, read from the tab, never by pressing anything); never one it would have to
# press anything for, never a Submit's
WATCHED_STOPS = frozenset({"step_not_saved", "no_step_button", "button_greyed", "agreement_stayed", "cookie_banner",
                           "notice_theirs", "agreement_theirs", "sends_first", "assessment", "screening"})
# Stops already watched by their need (a bot check: _pause's `left`; a sign-in or emailed code: _tick's blocker, then
# _pick_up_left), unchanged here. A code also used with need "stuck" is watched only as WATCHED_STOPS says
WATCHED_BY_NEED = frozenset({"bot_check", "captcha", "account_theirs", "account_form_filled", "account_captcha",
                             "security_questions", "email_code", "verify_pending", "account_form_more",
                             "account_step_failed", "sign_in_refused", "reset_failed", "reset_pending"})
# Never watched: the answers are the person's to type (nothing tells when they're done), or the site's own trouble
# (SITE_ERRORS: tried again by the desk's own timed tries), or a send's, or no tab to read
NEVER_WATCHED = STOP_CODES - WATCHED_STOPS - WATCHED_BY_NEED
# seconds a watched tab must have stood still (no address or box changed: _note_activity) with its obstacle gone,
# before the desk carries on: the person may still be at work there
CARRY_ON_SETTLE = 8
# The most times the desk carries one job on by itself from the same stop (its code) at the same address: after that,
# the stop's card says to press Carry on and its tab isn't watched (a page that keeps stopping it isn't carried on for
# ever)
CARRY_ON_MOST = 2
# What a watched stop's card says besides its Carry on (put after the sentence that says to press it: Applier._watch),
# and only while it's watched, as _obstacle_gone reads it done: a step's (no_step_button, step_not_saved: a further
# step), an assessment's or screening's (on the stop's own page alone), and any other's (there, or a further step).
# While the person has paused the queue, _BY_ITSELF_PAUSED
_BY_ITSELF_STEP = " If you go on to a next step with boxes to fill there, the desk carries on by itself."
_BY_ITSELF_HERE = " The desk also carries on by itself once it sees that done on the page it stopped on."
_BY_ITSELF = " The desk also carries on by itself once it sees that done, on the page it stopped on or the next step."
_BY_ITSELF_PAUSED = " The queue is paused, so the desk won't carry on by itself until you carry the queue on."
# Said instead, where the person's tab came to show a Submit while it was watched: the watch ends there (never carried
# on onto one by itself, nor from that stop after it)
_NOT_ONTO_A_SUBMIT = (" The page there now offers its Submit, so the desk no longer carries on by itself from this "
                      "stop: press Carry on when you're ready.")
# Said where the desk carries on by itself and then sends nothing by itself (Run.carried_held)
# the card of a job whose button, pressed by the person's Submit, only went on to a step (Run.public's "went_on")
WENT_ON_SAYS = "That button went on to another step"
_MAY_BE_IN = "was pressed just before, and may have sent it"  # (on the card of a site's error right after that press)
# and why a step's button is left to the person before a first application is checked: dropped once one is
FIRST_CHECK_SAYS = "Autopilot leaves such a button to you until you have checked a first application."
_SETTINGS_WAIT = ("The desk couldn't read its settings file just now, so it wasn't sent by itself: press Submit to "
                  "send it.")
_CARRIED_HELD_SAYS = ("The desk carried on by itself after what you did in the desk's browser window, so Submit is "
                      "yours to press: check the page, then press Submit.")
# What a "try again later" stop says the person does (the card of one tried again by itself says when instead)
_LEAVE_IT = " Leave this job for a while, then press Carry on."
# A site's words that it limits how often it's asked (a bare "429 Too Many Requests", Cloudflare's 1015 "You are being
# rate limited", Oracle's "Too Many Attempts" after its sign-up emails): its defence, never tried again by itself
_RATE_LIMITED = re.compile(r"\btoo many\b|\brate[- ]limit", re.I)
# What a page that didn't finish loading says the person does, and what a site-trouble card says in its place (or in
# _LEAVE_IT's) where the site answered "too many requests" (HTTP 429) during the pass: a reload then gets the same
# (Arizona State University's and Taylor Morrison's Workday, the live check of Dec 4)
_RELOAD_IT = "Reload it in the desk's browser window (or try again later), then press Carry on."
_LIMITED_SAYS = ("The site answered that it has had too many requests for now, so a reload right away gets the same. "
                 "Leave this job for a few minutes, then press Carry on.")


def _limited_says(reason: str) -> str:
    """A site-trouble card's words where the site limited how often it's asked: the limit said in place of "reload
    it" or "leave it for a while" (after other words, added); a card whose own words say it already stays as it is."""
    if _RATE_LIMITED.search(reason):
        return reason
    for tail in (_RELOAD_IT, _LEAVE_IT.strip()):
        if reason.endswith(tail):
            return reason[:-len(tail)] + _LIMITED_SAYS
    return f"{reason} {_LIMITED_SAYS}"
# What a changed posting's card says after a restart (what its page showed isn't kept in the queue's file)
_CHANGED_STILL = "look it over before you apply"
_BOT_CHECK_SHOWN = "its tab shows a bot check"  # (why a try is called off, where a bot check stands there)
# Why a try is called off, where the job's tab says it went in (its card then offers "I submitted it myself" first)
_WENT_IN_SAYS = "its tab says the application went in"
# autopilot's job whose pass the browser's closing or a site that didn't answer cut short is tried once more, this
# many seconds later (Applier._again_later)
AGAIN_AFTER = 10 * 60
# after a restart, at most this many of autopilot's begun jobs are filled again by themselves (Applier._fill_again):
# each start would otherwise open and fill every one that waits; the others keep a card
FILL_AGAIN_MOST = 5
# why a taken job is filled again and held for the person's Submit (Run.held_why; _RETRY_HELD_SAYS's place)
_HELD_AGAIN_SAYS = {
    "restart": ("The desk restarted before this was finished, so it filled it again. Check that it didn't go in "
                "meanwhile (on the site or by email), then press Submit."),
    "again": ("The desk's browser closed or the site didn't answer, so it tried once more. Check the page, then "
              "press Submit."),
}
# the stops a taken job is never filled again after on its own: the site turned the desk away or asked for a person, or
# filling it again would try a refused sign-in once more or ask the site for another email
_STAYS_CODES = frozenset({"bot_check", "captcha", "account_captcha", "site_blocks", "try_later", "sign_in_refused",
                          "reset_failed", "reset_pending", "verify_pending"})
# a page that didn't open because nothing answered in time (the browser's own words)
_NO_ANSWER = re.compile(r"(?i)timeout|timed[ _]out")
# what a failure's card says to press, taken off where the desk tries the job once more by itself (_again_later)
_TRY_AGAIN_SAID = re.compile(r"\s*Press Try again (?:later|to start this application again)\.")
# Said on the review page of a job the desk tried again by itself: Submit for me waits for the person's Submit
_RETRY_HELD_SAYS = ("Tried again by itself after the site's error: check it didn't go in meanwhile (in another tab or "
                    "your own browser), then press Submit.")


def _retry_after() -> float:
    """How long a job stopped by the site's own passing trouble waits before it's tried again by itself (seconds):
    JOB_APPLY_RETRY_AFTER where it's set (0: never), else RETRY_AFTER."""
    said = os.environ.get("JOB_APPLY_RETRY_AFTER", "").strip()
    try:
        return max(float(said), 0.0) if said else float(RETRY_AFTER)
    except ValueError:
        return float(RETRY_AFTER)


def _retry_later_wait() -> float:
    """Seconds between the first try by itself and the second: JOB_APPLY_RETRY_LATER where it's set (0: none), else
    RETRY_LATER."""
    said = os.environ.get("JOB_APPLY_RETRY_LATER", "").strip()
    try:
        return max(float(said), 0.0) if said else float(RETRY_LATER)
    except ValueError:
        return float(RETRY_LATER)


def _retry_on_start() -> bool:
    """Is there a try by itself as the desk next starts? On unless JOB_APPLY_RETRY_ON_START is "0"."""
    return os.environ.get("JOB_APPLY_RETRY_ON_START", "").strip() != "0"


def _retry_next_day() -> float:
    """Seconds after the second try by itself that the third goes on a desk left running, if it hasn't started again
    before: JOB_APPLY_RETRY_NEXT_DAY where it's set (0: only at the next start), else RETRY_NEXT_DAY."""
    said = os.environ.get("JOB_APPLY_RETRY_NEXT_DAY", "").strip()
    try:
        return max(float(said), 0.0) if said else float(RETRY_NEXT_DAY)
    except ValueError:
        return float(RETRY_NEXT_DAY)


def _next_try(tries: int) -> float | str | None:
    """The desk's next try by itself, after `tries` of them: seconds from now, "start" (as the desk next starts), or
    None (no more: the card says the site keeps refusing). None throughout while _retry_after() is 0 (off)."""
    if _retry_after() <= 0:
        return None
    if tries <= 0:
        return _retry_after()
    if tries == 1 and (later := _retry_later_wait()) > 0:
        return later
    if tries <= 2 and _retry_on_start():
        return "start"
    return None


def _clock(at: float) -> str:
    """A time of day by this computer's clock, as the person reads one: "3:40 PM"."""
    return time.strftime("%I:%M %p", time.localtime(at)).lstrip("0")


def _when(at: float) -> str:
    """A time to come as the person reads one: "at 3:40 PM" today on this computer's clock, "tomorrow at 3:40 PM" the
    next day, "on Dec 4 at 3:40 PM" after that (never %-d: not on Windows)."""
    t = time.localtime(at)
    if t[:3] == time.localtime()[:3]:
        return f"at {_clock(at)}"
    if t[:3] == time.localtime(time.mktime((*time.localtime()[:3], 12, 0, 0, 0, 0, -1)) + 86400)[:3]:
        return f"tomorrow at {_clock(at)}"
    return f"on {time.strftime('%b', t)} {t.tm_mday} at {_clock(at)}"


def _since(at: float) -> str:
    """A time gone by as the person reads one: "2:10 PM" today, else "Dec 1 at 2:10 PM" (never %-d: not on Windows)."""
    t = time.localtime(at)
    if t[:3] == time.localtime()[:3]:
        return _clock(at)
    return f"{time.strftime('%b', t)} {t.tm_mday} at {_clock(at)}"

# the choice a skill row's question has after the site's own, on the card alone: never a box's choice, never kept
TAKE_OUT = "Not one of my skills: take it out"
# What a card that asks about such rows says of them, only on the pages known to do it (Cornerstone's: `site_adds`)
SITE_ADDS = "This site may have added these skills to the form by itself, from your resume."


@dataclass
class Run:
    job_id: int
    title: str = ""
    company: str = ""
    status: str = "queued"  # queued | running | needs_you | ready | submitted | failed | skipped
    # questions | sign_in | bot_check | email_code | captcha | your_submit | stuck
    # | submit_failed (pressed, the form is still there) | check_submit (pressed, no confirmation)
    # | tailor (waiting for Claude to write a resume for this job) | restarted (begun before the desk restarted)
    # | cover_letter (the first cover letter the desk wrote, waiting for the person's say: pipeline_letters)
    need: str = ""
    reason: str = ""
    code: str = ""  # its stop's (STOP_CODES), while it needs the person: set with need and reason by Applier._pause
    # the desk's last press, typing, pick or upload on its pages in this pass, {"at", "what", "target"} (Run.did: a
    # record only)
    last_action: dict[str, Any] | None = None
    questions: list[dict[str, Any]] = field(default_factory=list)
    # earlier answers offered for the stop's new questions (similar.py), by question key: {"earlier", "answer",
    # "match", "stop" (the stop's paused_at, as repr writes it)}. Never in public(): the page asks for them
    # (/api/similar), and the card's questions only say `similar`
    similar: dict[str, dict[str, str]] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    logged: int = 0  # lines ever logged (the log keeps the last 40): something done since
    url: str = ""
    blocking: bool = False  # the queue waits on this one
    paused_at: float = 0.0
    paused_host: str = ""  # and the exact address host (one employer's Workday, not any)
    hold_host: str = ""  # an account site paused on: nothing there is past the pause (amazon.jobs' passport)
    submit: bool = False  # submit once the review page is reached
    # whose job it is: "autopilot" for one autopilot queued (its presses are limited: tracker.may_press), "person" for
    # one the person queued, and from their own Apply on it on
    by: str = "person"
    # autopilot queued it unsent: the only jobs "Submit, and send the next ones for me" turns to being sent (never one
    # whose Submit was taken off for a reason of its own: a Skip undone, a card a restart left)
    first_wait: bool = False
    usual_resume: bool = False  # the person chose to go ahead without a tailored resume
    once: dict[str, Any] = field(default_factory=dict)  # answers for this application only, by question
    # the posting whose way in the desk pressed (its address), and the boxes and the ways on (a Next) it had then, by
    # their words: a box drawn since, with a way on of its own, is the application's (_drawn_by_apply)
    before_apply: tuple[str, Counter[str], Counter[str]] | None = None
    form_at: str = ""  # the address of the first form filled for it, which may name the job by the site's own id
    profile_name_redone: bool = False  # a "Create your profile" name box put right once (_profile_dialog_pause)
    by_way_link: bool = False  # a "Fill Out Application" link pressed, and the form it opens not looked at yet
    seen_form: bool = False  # got into the application itself (so a page with only Submit is its review page)
    cookies_asked: set[str] = field(default_factory=set)  # sites paused on once for a cookie banner
    resetting: bool = False  # asked the site for a password reset (settings.manage_accounts): its link is awaited
    reset_asked: bool = False  # (once a job: a reset that didn't get in isn't asked for again)
    reset_from: str = ""  # the sign-in page a reset was asked from: back there once it's done elsewhere
    reset_waited: bool = False  # paused for the reset email (a Resume after that means it's done)
    # when the reset was asked for (the desk's press of its button, or the pause for the person's past a picture code):
    # its email comes after that, and one from before is an earlier reset's, its link spent (_check_mail)
    reset_at: float = 0.0
    # the saved password set as the site's new one through its reset (_set_new_password); or a reset link opened for the
    # account (the desk's, from the inbox, for this job; or one it found opened already, said on a card): the account is
    # there, so a sign-in refused after it is said for what it is, and never goes on to a Create Account. Until a
    # sign-in gets in, or another password is saved
    reset_set: bool = False
    reset_opened: bool = False
    # the reset email found was one whose link was opened already (_link_opened): an email came, so its wait running
    # out is said on a card, never taken for "no email: no account there"
    reset_spent: bool = False
    # ...and, for the job, whatever password is saved since: the site emailed a reset for the account, or the desk set
    # or opened one, so the account is there and never gets a Create Account (the re-review of 0.3.209: a password saved
    # since cleared the flags above, and its refusal pressed Create Account). Never cleared for the job
    account_known: bool = False
    # the card for a spent reset link was shown: its Resume goes back to the sign-in and tries the saved password, which
    # the person may have set through a new email's link in their own browser (the review of 0.3.209: on the same spent
    # page, the card came back on every Resume)
    reset_spent_said: bool = False
    refreshed: bool = False  # reloaded once for a page that asked for it ("Please refresh the page")
    start_reloaded: bool = False  # reloaded once for a posting page with no way on (the State of Arizona's, run 63)
    # a resume the page showed but never kept: its Delete tried, to upload it again (EMD's, once a job)
    reuploaded: bool = False
    # the documents ("resume", "cover_letter") settled for this job: a file kept from before replaced with the one
    # tailored for the job, or tried, or left as the person's, or the desk's own put in (_replace_kept). Once a job, so
    # a page that draws the old file's name again isn't deleted from again and again
    kept_replaced: set[str] = field(default_factory=set)
    opened_fresh: bool = False  # this pass opened the job in a new tab (its page the posting's own, by its address)
    listed_at: str = ""  # the list of jobs the job's link opened, stopped on (_opened_on_a_list), its address bare
    account_in: bool = False  # an account made for this job, and signed in to (Run.account_made said)
    # reloaded once for a step still loading after its wait (Workday's placeholders, run 57)
    load_reloaded: bool = False
    list_reloaded: bool = False  # reloaded once for a school's list with no choices at all (GCU's Degree list, run 61)
    # gone in through the site's "Continue Application" (a draft it kept from an earlier visit, issue #112, note 38):
    # its boxes are given the profile's answer where they show another, once a page (draft_pages), until draft_off: the
    # person's Resume, or a stop other than one they answer without the application's boxes (a questions card, an
    # emailed code, a sign-in, a bot check: _DRAFT_GOES_ON), after which what they change in the tab is theirs.
    # draft_changed: a box the draft had filled holds another answer since (never sent by Submit for me: _finish)
    draft: bool = False
    net_error: str = ""  # Chromium's error code on the last page that couldn't be reached
    draft_off: bool = False
    draft_changed: bool = False
    draft_pages: set[tuple] = field(default_factory=set)
    # skipped by the desk itself, its posting closed (issue #112, note 39); and that skip undone by the person: a closed
    # posting is theirs then, never skipped by itself again
    closed_skipped: bool = False
    closed_undone: bool = False
    changed_since: str = ""  # its posting isn't what it was when they picked it (still_posted): what it now shows
    change_ok: bool = False  # ... and they pressed Carry on
    hands_on: bool = False  # the person pressed Resume on it: what they did in the browser is never reloaded away
    tab_touched: bool = False  # they did what its stop waited on in its tab, and the desk went on by itself
    # a taken job filled again (after a restart, or a closed browser) is held for the person's Submit: why
    # (_HELD_AGAIN_SAYS); and its one more try, when it's due, and whether it has had it
    held_why: str = ""
    again_at: float = 0.0
    tried_again: bool = False
    wall: bool = False  # its card a restart left was waiting on a bot check: its employer's taken jobs wait for it
    no_answer: bool = False  # this pass's page didn't open: nothing answered in time
    # the words of a step's button the desk pressed on its form, while no further step of the application has shown
    # since: on some sites a last step's Continue sends it. With it, the last step so pressed on (_step_place; kept once
    # a further one has shown); whether it was one before the application's own, that only asks for an email; whether
    # the person pressed Carry on since (then autopilot's job may be opened afresh: Applier._open); when it was pressed
    # (time.monotonic()), and what the page marked as wrong before it
    maybe_sent: str = ""
    maybe_from: tuple[Any, ...] = ()
    maybe_email: bool = False
    maybe_theirs: bool = False
    maybe_at: float = 0.0
    maybe_said: tuple[str, ...] = ()
    maybe_yours: bool = False  # it was the person who pressed it, in the desk's window (_theirs_first)
    maybe_step: bool = False  # the page it was pressed on said that another step follows (_another_follows): no send
    # the person pressed Submit on the card of a step whose button may be what sends it (_waits_first): that step
    # (_this_step), theirs until a further one shows; the next that may send waits for them again
    step_theirs: tuple[Any, ...] = ()
    # opened afresh on the person's Carry on after it may have gone in ("step": by a step's button) or after a restart:
    # what may send it, a step's button too, is theirs to press, whoever's job it is (_step_held)
    filled_again: str = ""
    # a stop that said such a press may have sent it: the page (_step_place), its thanks, and pressed_before as it was;
    # and, once the person's Carry on said that it didn't go in, that page's thanks, which say nothing more
    # (Applier.resume, _denied)
    thanked: tuple[Any, ...] = ()
    not_gone: tuple[Any, ...] = ()
    part_way: tuple[Any, ...] = ()  # the page (_thanks_place) that a step's press led to, its thanks with more to come
    # meanwhile: what such a page said of an application gone in; the other jobs one listed, by name, and that page's
    # address; and the first step pressed on with boxes in it (_step_asks), which the way on may lead back to (_led_off)
    said_in: str = ""
    listed: tuple[str, frozenset[str]] = ("", frozenset())
    first_step: tuple[Any, ...] = ()
    led_off: bool = False  # it did (_led_off): from then on, what may send this application is the person's to press
    # the desk went on with it, begun, without the person's Resume, where they may have worked in its tab meanwhile:
    # the queue picked it up by itself past its pause (_pick_up_left), their Undo of its Skip, or Apply on it again
    # (desk.apply). A file in its upload may be their own pick: never replaced (Applier._replace_kept: the
    # re-review of 0.3.209)
    in_their_hands: bool = False
    invalid_redone: bool = False  # the review page's invalid lists answered again from the profile (once a job)
    # steps the page emptied again after each fill, said on a card: gone on with after it, that's the person's word
    emptied_told: set[tuple[Any, ...]] = field(default_factory=set)
    met_check: bool = False  # it has waited on a bot check (the site's error after one: _site_lap)
    checks_met: int = 0  # presses in a row not made for a CAPTCHA drawn just before them (Applier._check_met)
    review_retyped: set[str] = field(default_factory=set)  # boxes the review typed again (_shown_but_lost: once a box)
    # the step a fill last went over, and the boxes its plan left empty on purpose (a current job's end date):
    # _form_lap's, never counted as left empty by the check before the job is called ready (_unready)
    skipped_on: tuple[Any, ...] = ()
    sends_refused: list[str] = field(default_factory=list)  # sends practice mode's lock refused (Applier._send_refused)
    refused_told: int = 0  # and how many of them a card has said
    # the agreements that give up a right which a page asks the person to sign (its boxes' `signs`), by step and what
    # they say: told of on a card, and the pass that last saw one with no name on it (Applier._theirs_to_sign)
    sign_told: set[tuple[Any, ...]] = field(default_factory=set)
    sign_empty: dict[tuple[Any, ...], Any] = field(default_factory=dict)
    # its wait ran out in RESET_MAIL_WAIT with no email it could use: none came (no account there, most likely, so one
    # is made), or only one whose link was opened already (reset_spent: said on a card)
    reset_no_mail: bool = False
    reopened_elsewhere: bool = False  # its sign-in page, opened again, led elsewhere: the job opened again (once a job)
    schools_dropped: list[str] = field(default_factory=list)  # education blocks deleted (_drop_unfit_school)
    # skill rows the person chose on the card to take out (the box's key: the row's words), those the desk has pressed
    # the delete of (never offered again), and every skill row asked about (kept out of reports: the card's alone)
    take_out: dict[str, str] = field(default_factory=dict)
    took_out: set[str] = field(default_factory=set)
    # the row whose delete the desk pressed and couldn't tell what came of it, until the page shows it gone: no other
    # row's delete is pressed before that; and whether other rows chosen to go were left for it (said on the next card)
    row_pressed: str = ""
    rows_left: bool = False
    skill_words: set[str] = field(default_factory=set)
    schools_tried: list[str] = field(default_factory=list)  # and those whose Delete was pressed, gone or not
    reopened: int = 0  # times _back_to_sign_in opened the job again: a press before one is another visit's
    # The job's sign-ins pressed with the saved password, and which password that was (a digest): a Run
    # outlasts Resume and the queue, so these hold for the job, not for one pass at it
    sign_in_tries: int = 0
    sign_in_key: str = ""
    accounts_tried: int = 0  # Create Account pressed for this job (settings.manage_accounts): never again
    account_made: str = ""  # what to log once the site shows the account made (not just the form gone)
    # An email-first sign-in said it has no account for the email here (an Eightfold site's modal): the
    # page (its address, bare) whose next steps make one (_email_account_view), until the application shows
    account_page: str = ""
    statement_accepted: bool = False  # a Create Account's data privacy statement accepted for them (_accept_statement)
    # the employers and schools its form shows of the person's past that the profile doesn't have (the site's reading of
    # the resume): kept out of reports, notes and the run history
    past_places: set[str] = field(default_factory=set)
    # the end dates of jobs still held that a pass of the desk's has been over (own_key): one there after that may be
    # the person's, and is left
    ends_looked: set[str] = field(default_factory=set)
    # date boxes left showing a date the desk's pick put in by mistake and couldn't take out (browser.DateLeft), by
    # placed_key: that date, and the question to put to the person, once ("told")
    left_wrong: dict[str, dict[str, Any]] = field(default_factory=dict)
    account_finished: bool = False  # pressed the Create Account's second step (UKG Pro's "Almost there!"): never again
    # the person's answers to an account form's security questions, given on the desk's card, by box (placed_key): for
    # that form alone, used once, never remembered, logged, nor shown anywhere (never in public())
    account_answers: dict[str, Any] = field(default_factory=dict)
    try_later: bool = False  # left on a "Try Again Later" page: only the person's Resume goes on from it
    # Stopped by the site's own passing trouble (SITE_ERRORS): when it's tried again by itself (time.time(); 0 for no
    # try waiting: Skip, I submitted it, Carry on, Submit and Try now end the wait, Applier._cancel), the times it was
    # (opened afresh for it: once a job in a run of the desk), whether its next pass opens it afresh for that (until
    # it has, through the holds before its tab opens: Skip, I submitted it, Submit and Carry on end it), what the
    # stop said and its code (its card again, where the try is called off: _leave_for_person), and its tab as it was
    # at the stop (_tab_mark: changed since, it's the person's). no_retry: a stop of those codes that's never tried
    # again by itself (a rate limit, a sign-in's or an account's step: the try_later stop's), set after its _pause
    retry_at: float = 0.0
    site_retries: int = 0
    fresh_retry: str = ""  # ("desk": its own try; "person": their Try now)
    retry_stop: tuple[str, str] = ("", "")
    retry_mark: tuple = ()
    no_retry: bool = False
    # the tabs open as it stopped (one opened since, from its tab or on its site, calls the try off); the page this lap
    # is on is a step that may email the person (a sign-in, an account's, a reset, an emailed code: _may_email), whose
    # stop is never tried again (another try asks for a code again: never one merely after a sign-in earlier in the
    # pass, as Workday's nearly every pass begins with, the coordinator's call); its tab said it went in when the try
    # was called off (its card's "I submitted it myself" first); and its application was opened again by the desk's own
    # try: never sent by Submit for me, nor by Claude's submit_application unasked, until the person's Submit
    retry_tabs: list[Any] = field(default_factory=list)
    email_step: bool = False
    seen_sent: bool = False
    retry_held: bool = False
    retry_on_start: bool = False  # its next try by itself is at the desk's next start
    site_gave_up: bool = False  # tried by itself as often as it is (SITE_RETRIES), refused each time: said plainly
    refused_at: float = 0.0  # when the site first refused it (its first SITE_ERRORS stop the desk would try again)
    restart_retry: bool = False  # its try is the one at a start: no tab from before to compare (_touched_since_stop)
    # the buttons the desk pressed on its pass so far (_press), and on the pass the site last refused (-1: not known,
    # as after a restart): a try that gets further than that is no refusal of the same step (_retry_later)
    pass_presses: int = 0
    refused_depth: int = -1
    count_restarted: bool = False  # its count of refusals started again once (a try got further): never twice
    auto_tries: int = 0  # the tries the desk made by itself in all (SITE_TRIES_MOST at most, kept across a restart)
    auto_trying: bool = False  # its try by itself is queued or under way: its employer's others wait their turn
    turn_held: bool = False  # waiting for another job's try at its employer to go first: said once (_turn_says)
    pass_mono: float = 0.0  # when its pass began (time.monotonic()): a 429 from its site since is a limit
    # since when (the desk's clock, Applier.clock) a job autopilot took has had no press of the person's on it while it
    # waited for them (0: not counted yet), the tab's last change already counted for it, and whether it was let go
    idle_since: float = 0.0
    idle_seen: float = 0.0
    let_go: bool = False
    # ...and its tab as the pass that stopped left it (_stop_mark), with the tabs open then: let go only while that
    # stands (Applier._as_left)
    left_mark: tuple = ()
    left_tabs: list[Any] = field(default_factory=list)
    left_at: float = 0.0  # (when, by time.monotonic())
    active_at: float = 0.0  # when its paused tab last changed: someone at work in it
    captcha: bool = False  # paused on a bot check or CAPTCHA (the person's to solve): marked so on the desk
    tab_mark: int = 0  # what its paused tab looked like then (address and box values)
    desk_at: float = 0.0  # when the desk last typed or opened a link in its paused tab itself (its emailed code's)
    desk_code: int = 0  # and the code it typed then, as _code_mark has it (never the code itself, nor in public())
    left: bool = False  # paused for the person, and the queue went on without it
    moved_since: float = 0.0  # since when every look has found its paused tab past the pause
    pause_sig: tuple | None = None  # how the paused page looked: the same page is never past itself
    # B2: what a watched stop waits on (WATCHED_STOPS): {"code", "sig" (_page_sig of the stop's page), "at" (its
    # address, bare), "said" (the sentence its card got for the watch), "before" (its greyed way-on buttons, as
    # _came_on reads them), "button", "heading", "buttons" (a cookie banner's own)}: the stop's page words only
    watch_for: dict[str, Any] | None = None
    looks_sent: str = ""  # its tab came to say the application went in while it was watched (the card's first button)
    # B2: the times the desk carried this job on by itself, by its stop's code and address ("<code> <address>": at most
    # CARRY_ON_MOST each); the stop the pass under way began from (_carried_key: its code and page as read), its card's
    # words and code then, and its tab's look (_tab_mark) that said so, looked at again as the pass takes the tab
    carried: dict[str, int] = field(default_factory=dict)
    carried_from: str = ""
    carried_stop: tuple[str, str] = ("", "")
    carried_mark: int | None = None
    # carried on by itself after the person's act (B2): never sent by Submit for me, nor by Claude's submit_application
    # unasked, until the person's own Submit (as Run.retry_held)
    carried_held: bool = False
    carried_prior: bool = False  # (the hold as it was before the carry on under way: put back if it's called off)
    # the same stop (code and page as read) that the pass carried on by itself from, come back, watched again: no new
    # alert while it is (Run.quiet_repeat), its tab not brought up (Applier._bring_forward)
    repeat_stop: bool = False
    once_page: dict[str, tuple] = field(default_factory=dict)  # where each this-application answer went in
    # by an answer's key: the boxes a card asked under it, and those it didn't (FillingMixin._boxes_asked); and the
    # answers held back since the page has other boxes than those, with the page and how many times (_hold_answer)
    once_boxes: dict[str, AskedBoxes] = field(default_factory=dict)
    once_held: dict[str, tuple[tuple, int]] = field(default_factory=dict)
    # the questions this job's cards asked whose answers were remembered (question_key), with the ids of the boxes
    # asked: no other box with the same words takes that answer here (autofill.not_asked). Their keys are kept in the
    # job's folder (ASKED_FILE): after a restart a box alone with its words still takes it, one of several is asked
    remembered: dict[str, set[str]] = field(default_factory=dict)
    # each ID typed on this job's cards, kept out of its reports and history for the whole run: Run.once may drop it
    ids_typed: set[str] = field(default_factory=set)
    # optional boxes (placed_key) the site emptied of the person's answer after its second try, each with its label's
    # key: left empty, not filled again while they stay optional and unflagged (_fill_once); the person's answer to the
    # question again takes it off (Desk's answers)
    once_left: dict[str, str] = field(default_factory=dict)
    # optional questions of the person's own that a card put to them (an ID at this employer: plan_autofill's
    # "employer_id"), which they went on from leaving empty: by placed_key, each with its label's key. Never asked again
    # for the job (_pending), and listed under "Left empty" as theirs (_went_left); kept in its folder (ASKED_FILE), so
    # a restart of the desk doesn't ask them again either
    asked_once: dict[str, str] = field(default_factory=dict)
    mail_checked: float = 0.0  # when the inbox was last looked at for its emailed code or link
    mail_done: bool = False  # the code or link from the inbox went in: no more looking
    mail_theirs: bool = False  # this wait was shown as the person's from the first (nothing read its mail): it stays so
    mail_texted: bool = False  # its code box or page says the code was sent by text, not email: always the person's
    mail_told: bool = False  # this wait was put to the person (Needs you): it stays theirs until the next pause
    # An Oracle application, which the site fills with the answers it kept from the person's earlier applications once
    # its emailed code signs them in (NV Energy's, runs 176 and 177: "No" to being over 18 among them): looked at for
    # them on the first of its pages with a list or choices (kept_looked); those answers checked as a saved draft's
    # (kept_answers, with draft: Applier._autofill), or, where the person had worked in its tab before, left as they
    # are and never sent by Submit for me (kept_unchecked: _finish)
    kept_looked: bool = False
    kept_answers: bool = False
    kept_unchecked: bool = False
    # Saved job cards (UKG Pro's, made from the resume: Applier._end_held_jobs) whose end date the desk has been to
    # take off, once a card a job, by employer and start; and whether one of a job the person still holds still shows an
    # end (never sent by Submit for me: _finish)
    cards_ended: list[str] = field(default_factory=list)
    cards_theirs: list[str] = field(default_factory=list)  # (on the page at a Carry on: _note_theirs)
    end_shown: bool = False
    # A stop from which the person may go on by hand to the job cards, save one and come back, not looked at yet; and
    # that they may have, at any stop so far (Applier._drop_mark, _drive): an end date there may be theirs
    cards_open: bool = False
    cards_by_hand: bool = False
    # the employer's own mail domains, from its list (looked up once), and _another_employers_mail's answer for this
    # job (False: not looked up yet): the desk's own, never in public() (a frozenset and a function aren't JSON's)
    employer_mail: frozenset[str] | None = None
    others_mail: Any = False
    # what the desk's looks in the inbox came to, for the live check's LIVE_INBOX line (not the person's)
    mail_looks: int = 0
    mail_last: str = ""
    # when its mail was last looked for (found or not); and how long its looks were held off meanwhile (another job
    # under way in a step that may email), and since when they are now: its waits don't run on while they are
    mail_looked: float = 0.0
    mail_held: float = 0.0
    mail_held_at: float = 0.0
    # This pause waits for the verification email of the account the desk just made (_await_verify_email):
    # a Resume after it, or its link opened from the inbox, means the account is verified: signed in to once
    verifying: bool = False
    # its "Resend Account Verification" pressed for this job (an account there from before, never verified): once
    verify_resent: bool = False
    # Submit was pressed for this job before and no confirmation showed (its folder keeps the
    # record): it may have gone, so it's never pressed again without the person
    pressed_before: bool = False
    # Kept in the desk's saved queue (QUEUE_FILE), for a restart: its pass has begun (in this run of the desk, or one
    # before a restart: such a job comes back on a card, never queued by itself); the person pressed Submit for it and
    # that Submit hasn't gone yet (waiting its turn, or under way); its Submit is being pressed this moment (a restart
    # meanwhile never queues it again: it may have gone); and its pass was cut short by the desk stopping or the browser
    # closing, not by anything of its own. After a restart: left for the person on a card with no tab (RESTART_BEGUN,
    # or RESTART_CHECK for a Submit pressed then that may have gone in), whose Resume fills it again and never sends it;
    # and a Submit the person pressed before it, which wasn't sent (its review card says to press it again)
    started: bool = False
    submit_pressed: bool = False
    sending: bool = False
    cut_short: bool = False
    submit_unsent: bool = False
    left_at_restart: bool = False
    # The stop (paused_at) the desk last carried the job on from by itself, its questions all answered (Desk.
    # carry_on_answered): once for each stop. Never in public()
    rechecked: float = 0.0
    # What the profile and the remembered answers were as its page was last filled (config.answers_key), and the
    # questions of its stop that they answer all the same, by their own keys, with that answer: the fill had it and it
    # didn't go in, so the card asks them (from_before.py). Never in public()
    filled_with: Any = None
    wont_take: dict[str, str] = field(default_factory=dict)
    # Stopped for a resume the profile hasn't got (_stop_for_what_is_left): "only" where its page wants nothing else but
    # the questions on its card, "more" where it does; "" for any other stop. The card then offers to make one or to
    # choose a file, and with "only" the job carries on by itself once there is one (Desk.carry_on_answered)
    wants_resume: str = ""
    # The answers from before it has carried on with by itself as its pass stopped (Desk._answered_meanwhile)
    carried_for: set[str] = field(default_factory=set)
    # Its reload for "Something went wrong" brought back only the site's header and footer, and that was said: a Resume
    # on that page, still so, is said the same (Northern Trust's and Axcelis' Workday, runs 88 and 90)
    came_back_empty: bool = False
    # Sections ("work", "education") whose Add button stayed covered with fewer blocks on the page than the profile
    # has entries, as (blocks there, entries wanted): the job stops for them (issue #112, note 32). What a card said
    # of them, and what a Resume was pressed on: an unchanged shortfall is gone on with once, noted on the review card
    entries_short: dict[str, tuple[int, int]] = field(default_factory=dict)
    # The Add buttons never pressed again in this application (_add_blocks), by section, page address and where each
    # stands: one whose press drew no row of the kind ("wrong", 0) or none at all ("nothing", the rows there then:
    # pressed again only once there are more)
    entries_closed: dict[str, tuple[str, int]] = field(default_factory=dict)
    # A section whose rows were all there, and the step they were on (_step_loaded: a later pass that reads fewer of
    # them there adds none; the form loaded again, or another step, is looked at afresh)
    entries_whole: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    entries_told: dict[str, tuple[int, int]] = field(default_factory=dict)
    entries_ok: dict[str, tuple[int, int]] = field(default_factory=dict)
    page_info: dict[str, Any] = field(default_factory=dict)  # what the page looked like when it paused
    form_shapes: list[dict[str, Any]] = field(default_factory=list)  # pages got through (formseen), until kept
    form_check: dict[str, Any] | None = None  # {"changed": bool, "last": day}: for the stop it is at
    # what went into the application, for its card's "What went in" panel on the desk page alone (WentIn)
    went_in: WentIn = field(default_factory=WentIn)
    # A stop's page as the desk left it, to tell what the person put in its boxes since (Applier.hear): each box's value
    # by its place, and how often the tools had taken the tab. In memory only, never in public()
    left_page: dict[str, Any] | None = None
    driven: bool = False  # a pass of this run was begun (pipeline_sending.begun_before)
    begun_before: bool = False  # begun before the desk was started, and what was found on it then is forgotten
    look_at: list[str] = field(default_factory=list)  # what to look at before it goes, said on its ready card
    # What was agreed to for the person (a notice, a terms gate, an attestation: settings.accept_notices; an account's
    # terms boxes: settings.manage_accounts), each in the words its rules read: {"what", "heading", "button", "words"
    # (their first AGREED_WORDS characters), "choices", "windows", "sha" (sha1 of them all)} (keep_agreed). For the live
    # check's audit, which reads
    # them again (scripts/live_audit.py); never in public(): Claude and the desk's page have the log's line
    agreed: list[dict[str, Any]] = field(default_factory=list)
    # Filled at once with other jobs (settings.jobs_at_once): in a step that may email the person now (a sign-in, an
    # account, a password reset, an emailed code), which one job under way at a time is; the site its tab is on (a
    # job system's host, or an employer's own domain) and since when; and its place in the order the jobs began
    inbox: bool = False
    inbox_since: float = 0.0  # when its step that may email began, on the way to this pause: others' mail ends there
    site: str = ""
    site_since: float = 0.0
    began: int = 0
    # When each line of the log was logged (time.time(), 0 for one put there some other way), beside it and cut with it
    log_at: list[float] = field(default_factory=list)
    # For its lines in the desk's history (history.HISTORY_FILE): the steps the desk pressed the way on from in this
    # pass (_step_key's, each once), and how many times one of the desk's rounds took the person to it and they pressed
    # its Resume, since it came to the desk
    pass_steps: set[tuple] = field(default_factory=set)
    # where its last pass spent its time, in seconds (tally.Tally.said): numbers only
    parts: dict[str, float | int] = field(default_factory=dict)
    rounds: int = 0
    resumes: int = 0
    # The person's own presses for this job since its last line in the history (Applier.touched), and the seconds of
    # their attention those are reckoned at; each line carries them, then they start again. Not kept in the saved queue
    touches: int = 0
    active_seconds: float = 0.0
    # gone in, but not sent by the desk: the person's "I submitted it", the tracker saying so already, or the site
    # saying it went in (its lines' outcome is "marked_applied", not "submitted")
    marked: bool = False
    # the jobs its "may be one already begun or applied to" card named (_held_for_maybe_same): the ones its Apply anyway
    # clears, never another (a restart asks again, the card worked out anew as it goes)
    maybe_shown: list[int] = field(default_factory=list)
    # Its cover letter (pipeline_letters): the file the desk wrote for it, in its folder (its card links it); the first
    # letter's text, while it waits for the person's say on the card (or, written, to be shown there); whether one was
    # tried for it (once a job: a retry or a Carry on uses what's there, or goes on without); and whether it waits,
    # before its tab opens, for its first letter being written
    letter: str = ""
    letter_text: str = ""
    letter_tried: bool = False
    letter_wait: bool = False
    # What the desk hears of the person's press at a "no step button" stop (learned.py; the Learning from the person
    # rule): the stop as it began (its place, job system, page key and its buttons' words and kinds: in memory only),
    # the words of the last button the person pressed in the tab since (60 characters: never logged, nor in public(),
    # a report or a stop's record), whether the tab's listener is on, the tab it's bound to, the pages a learned press
    # was tried on this run, and the learned press this run made (its words and day, for its card)
    hand_stop: dict[str, Any] | None = None
    hand_press: str = ""
    hand_heard: set[str] = field(default_factory=set)  # (every button's words heard at the stop, case aside)
    hand_listening: bool = False
    hand_bound: Any = None
    learned_tried: set[str] = field(default_factory=set)
    learned_press: dict[str, str] | None = None
    # Remembering a fix (Applier.corrections): the boxes of the page a CORRECTABLE stop left, as the desk left them
    # (in memory only: never logged, noted, reported, saved with a page, nor in public()), and what the person was
    # offered to remember at Carry on ({"id", "label", "value"}: their card's, till their Yes or No; a restart
    # forgets them)
    stop_boxes: dict[str, Any] | None = None
    remember_offers: list[dict[str, Any]] = field(default_factory=list)
    offer_n: int = 0
    page: Any = None  # its browser tab
    opened_tabs: list[Any] = field(default_factory=list)  # the tabs _open gave it, still open (Skip's)
    updated: float = field(default_factory=time.time)

    @property
    def maybe(self) -> tuple[str, tuple[Any, ...], bool, bool, float, tuple[str, ...], bool, bool]:
        """What a step's press may have done, as it stands (Applier._may_send): put back where a press wasn't made."""
        return (self.maybe_sent, self.maybe_from, self.maybe_email, self.maybe_theirs, self.maybe_at,
                self.maybe_said, self.maybe_yours, self.maybe_step)

    @property
    def may_have_sent(self) -> bool:
        """Autopilot's job that a step's press may have sent: never filled again by itself, in this run of the desk or
        after a restart, whatever its page said."""
        return self.by == "autopilot" and bool(self.maybe_sent) and not self.maybe_email

    @property
    def maybe_in(self) -> bool:
        """Anyone's job that the desk never fills again by itself for that: the person's own too, unless the page
        pressed on said that another step follows."""
        return self.may_have_sent or bool(self.maybe_sent) and not self.maybe_email and not self.maybe_step

    @property
    def may_resend(self) -> bool:
        """A press may have sent it, on a page that didn't say another step follows: what the press led to is never
        loaded again by the desk (a reload of a form's answer sends the form again, and a page loaded afresh may show
        the form again, to be filled and sent once more)."""
        return bool(self.maybe_sent) and not self.maybe_email and not self.maybe_step

    def watched(self) -> bool:
        """Its tab is watched for the person's one act there (B2: Applier._watch), the desk carrying on by itself."""
        return bool(self.watch_for) and self.left and self.status == "needs_you"

    def quiet_repeat(self) -> bool:
        """No new alert for this stop (phone and desk): the same one the desk carried the job on by itself from, come
        back and watched again. Only while it is watched: a stop it no longer carries on from by itself is alerted."""
        return self.repeat_stop and self.watched()

    def public(self) -> dict[str, Any]:
        return {**{k: v for k, v in self.__dict__.items()
                   if k not in ("page", "tab_mark", "desk_at", "desk_code", "cookies_asked", "resetting", "reset_asked",
                                "reset_from", "reset_waited", "reset_at", "reset_set", "reset_opened", "reset_spent",
                                "reset_spent_said", "account_known", "reset_no_mail", "reopened_elsewhere", "reopened",
                                "sign_in_tries", "sign_in_key", "accounts_tried", "account_made", "account_in",
                                "account_page", "account_finished", "verifying", "verify_resent", "mail_looks",
                                "mail_last", "entries_short", "entries_told", "entries_ok", "entries_closed",
                                "entries_whole",
                                "take_out", "took_out", "row_pressed", "rows_left", "skill_words",
                                "account_answers", "past_places", "ends_looked", "form_at", "left_wrong",
                                "employer_mail", "others_mail", "went_in", "left_page", "begun_before",
                                "cards_open", "cards_by_hand",
                                "agreed", "draft_pages",
                                "submit_pressed",
                                "sending", "cut_short", "started", "pass_steps", "rounds", "resumes", "marked",
                                "maybe_shown", "kept_replaced", "once_left", "opened_tabs", "letter_tried",
                                "letter_text", "letter_wait", "asked_once", "skipped_on", "site_retries",
                                "emptied_told", "checks_met", "met_check", "sign_told", "sign_empty", "sends_refused",
                                "refused_told",
                                "fresh_retry", "retry_stop", "retry_mark", "no_retry", "retry_tabs", "email_step",
                                "seen_sent", "refused_at", "restart_retry", "retry_on_start", "site_gave_up",
                                "pass_presses", "refused_depth", "count_restarted", "auto_tries", "auto_trying",
                                "turn_held", "pass_mono", "watch_for", "carried", "carried_from",
                                "carried_stop", "carried_mark", "carried_prior",
                                "review_retyped", "idle_since", "idle_seen", "left_mark", "left_tabs", "left_at",
                                "maybe_sent", "maybe_from",
                                "maybe_email", "maybe_theirs",
                                "maybe_at", "maybe_said", "maybe_yours", "maybe_step", "step_theirs", "filled_again",
                                "thanked", "not_gone", "part_way",
                                "said_in", "listed", "first_step", "led_off",
                                "hand_stop", "hand_press", "hand_heard", "hand_listening",
                                "hand_bound", "learned_tried", "similar", "stop_boxes",
                                "offer_n", "mail_told", "mail_theirs",
                                "mail_texted", "form_shapes", "rechecked", "before_apply",
                                "filled_with", "wont_take", "wants_resume", "carried_for",
                                # (the person's answers for this application alone, as typed on its card: never sent
                                # to the page, which has no use for them, on every poll of the state)
                                "once", "once_page", "once_boxes", "once_held", "remembered", "ids_typed")},
                # (its try by itself after the site's error, on its card alone: Try now; and a try called off where its
                # tab said it went in: I submitted it myself first)
                "retry_at": self.retry_at if self.status == "needs_you" else 0.0,
                "retry_on_start": self.retry_on_start and self.status == "needs_you",
                "site_gave_up": self.site_gave_up and self.status == "needs_you",
                "seen_sent": self.seen_sent and self.status == "needs_you",
                # (B2: its tab is watched, and the desk carries on by itself once the person has done what it waits
                # on there; or its tab came to say the application went in: Looks sent first)
                "watching": self.watched(),
                "repeat_stop": self.quiet_repeat(),
                "looks_sent": self.looks_sent if self.status == "needs_you" else "",
                # (the first cover letter's text, on its card alone)
                "letter_text": self.letter_text if self.status == "needs_you" and self.need == "cover_letter" else "",
                # (only for the cards that show it: a job queued or under way has none, and 30 of them made the
                # page's state megabytes, every poll)
                "went_in": None if self.status in ("queued", "running") else self.went_in.public(),
                "form_check": self.form_check if self.status == "needs_you" else None,
                # (it waits on a step whose button may send it, not on its review page: no first one to check there)
                "at_a_step": self.at_a_step(),
                # (the person's Submit only went on to a step: nothing is stuck)
                "went_on": self.status == "needs_you" and self.reason.startswith(WENT_ON_SAYS),
                # (what to look at before it goes, on the cards that wait for its Submit)
                "look_at": list(self.look_at) if self.status == "ready" or self.status == "needs_you"
                and self.need in ("your_submit", "captcha") else [],
                "code": self.code if self.status == "needs_you" else "",  # (a stop's alone: never one gone by)
                # (an offer to remember a fix, while the job is still the person's to finish: Applier.corrections)
                "remember_offers": [] if self.status in OFFERS_GONE else list(self.remember_offers)}

    def at_a_step(self) -> bool:
        """Does it wait on a page whose button may be a mere step's (review_check's "may_send"), not its review page?"""
        return (self.status == "ready" or self.status == "needs_you" and self.need == "captcha") and any(
            MAY_SEND_SAYS in line for line in self.look_at)

    def did(self, what: str, target: Any, data: dict[str, Any] | None = None) -> None:
        """A record only (the review of Oct 18, T10): what the desk last did on the job's pages, for the stop's record
        (stop.json beside its saved page), the desk's state and a problem report's "Last action". Nothing reads it to
        decide anything, and nothing here can fail the step it's written before or after.
        `what`: "pressed", "typed", "picked" or "uploaded"; "" for a box's, by its kind (`data`: the page it's on).
        `target`: the button or the box (its words or its label), several (the last of them: where a fill ended), or
        its name written out. Only ever its words or label: never what was typed (a fill's value isn't read), and never
        the label of a box the "What went in" panel keeps out (_kept_out, _guarded: a security question's, which says
        the question chosen; a password's or an emailed code's), said only as what kind of box it was. Kept to
        LAST_ACTION_KEPT characters: a report or a stop's record scrubs it, then cuts it shorter."""
        try:
            last = target[-1] if isinstance(target, (list, tuple)) and target else target
            if isinstance(last, dict):
                box = next((f for f in (data or {}).get("fields") or [] if isinstance(f, dict)
                            and last.get("id") is not None and f.get("id") == last.get("id")), {})
                kind = last.get("kind") or box.get("kind")
                what = what or ("uploaded" if last.get("uploaded") or kind == "file"
                                else "picked" if kind in _CHOICE_KINDS else "typed")
                said = (last.get("text") or last.get("label")) if what == "pressed" else \
                    (last.get("label") or box.get("label") or last.get("text"))
                whole = {**box, **{k: v for k, v in last.items() if k != "value"}}
                if what != "pressed" and (_kept_out(whole, "", set())
                                          or str(whole.get("id")) in _guarded(({**(data or {})},) if data else ())):
                    said = "a password box" if kind == "password" else "a box whose words are kept out of view"
            else:
                said = last if isinstance(last, str) else ""
            said = " ".join(final_text(str(said or "")).split())[:LAST_ACTION_KEPT]
            if said and what in ("pressed", "typed", "picked", "uploaded"):
                self.last_action = {"at": round(time.time(), 3), "what": what, "target": said}
        except Exception:  # (a record: never the step's trouble)
            pass

    def keep_agreed(self, what: str, heading: str, button: str, words: str, choices: list[str] | None = None) -> None:
        """What was just agreed to for the person, in the words its rules read (Run.agreed): kept, never shown.
        `what`: "notice" (heading: its heading; words: its text), "terms gate" (a privacy agreement's or a statement
        of truth's: heading: the page's first heading; words: the whole page's), "attestation" (heading: its label;
        choices: what was picked from a list or a group, none for a box ticked) or "account box" (heading: its label;
        choices: its options; words: the words above it that it agrees to, where they were read). Each kept apart, as
        the desk read each. Past the first AGREED_WORDS characters of the words, only the AGREED_WINDOW characters
        either side of each of never.ANYWHERE's words (a waiver, arbitration, a sign-up in so many words) are kept
        ("windows"), at most AGREED_WINDOWS."""
        words = str(words or "")
        windows = []
        for m in _ANYWHERE_WORDS.finditer(words, AGREED_WORDS):
            windows.append(words[max(0, m.start() - AGREED_WINDOW):m.end() + AGREED_WINDOW])
            if len(windows) == AGREED_WINDOWS:
                break
        self.agreed.append({"what": what, "heading": str(heading or ""), "button": str(button or ""),
                            "words": words[:AGREED_WORDS], "choices": [str(c) for c in choices or []],
                            "windows": windows,
                            "sha": hashlib.sha1(words.encode("utf-8", "surrogatepass")).hexdigest()})
        del self.agreed[:-AGREED_KEPT]


@dataclass
class _Pass:
    """What one pass of Applier._drive over a job's pages has done so far, lap by lap: made afresh as the pass begins
    (the job's tab open), and gone with it. The parts of the lap with methods of their own (_site_lap to _press, and
    _no_way_on and _after_a_stall) read it and add to it as the lap does."""
    # when the pass began (time.monotonic()), later by the waits that are no part of its own time: PASS_SECONDS from it
    began: float
    stalls: int = 0
    others: set[str] = field(default_factory=set)  # the Applies on the lap's page that are other jobs' (_other_jobs)
    at: tuple[Any, ...] = ()  # the page the lap began on, and whether it had boxes of the application (_took_it_on)
    # the lap's page asked for an email or a code (a step that may email the person, but a sign-in with its password):
    # a stop on the next lap is never tried again by itself either (a 5xx right after the email step's NEXT: another
    # try would go through the email step again and ask for another code, the coordinator's call)
    email_lap: bool = False
    # presses on each step taken back as they landed, the page having gone on by then: no press of the desk's (the first
    # few of a step, so a page that never holds still ends as one that doesn't go on)
    taken_back: Counter[tuple[Any, ...]] = field(default_factory=Counter)
    # the page as the lap's fill read it, and the looks again since the last press for what went in (_still_filled)
    filling: dict[str, Any] = field(default_factory=dict)
    looked_again: Counter[tuple[Any, ...]] = field(default_factory=Counter)
    # the presses made by the time a lap last filled a form, how often a page was loaded again by itself, and the
    # sections ("work", "education") whose blocks the page took away since, as a card, say: never added again
    filled_at: int = -1
    loaded_again: int = 0
    folded: set[str] = field(default_factory=set)
    lap_presses: int = 0  # the buttons pressed on this pass as the lap began (len(pressed)): a lap that pressed none
    email_carried: bool = False  # the lap began with the mark of an email step before it (email_lap, or carried on)
    entries_done: set[tuple[Any, ...]] = field(default_factory=set)
    refilled: set[tuple[Any, ...]] = field(default_factory=set)
    dismissed: set[str] = field(default_factory=set)
    # the blocks the desk added on this pass, by kind, and the empty ones past the profile's entries whose Delete it
    # pressed (_drop_added_extra)
    blocks_added: dict[str, int] = field(default_factory=dict)
    filled_ids: set[str] = field(default_factory=set)  # the boxes (by id) the desk's own fills went into on this pass
    # and what they put there (norm), the person's once-answers too
    filled_values: set[str] = field(default_factory=set)
    extra_tried: set[str] = field(default_factory=set)
    stalled_on: tuple[Any, ...] = ()  # the step (address and headings) the stalls were counted on
    stalled_in_a_row: int = 0  # and the stalls since a press last moved a page on, whatever step they were on
    # pages waited on to draw their buttons late, once a page each time it's reached (Baker Tilly's Workday, run 44:
    # the step after its sign-in drew them late too, and once a pass left it unwaited)
    waited: set[tuple[Any, ...]] = field(default_factory=set)
    # pages (as drawn) waited on for a greyed-out step button
    step_waited: set[tuple[Any, ...]] = field(default_factory=set)
    retyped: set[tuple[Any, ...]] = field(default_factory=set)  # pages whose lost boxes were typed again (once a page)
    # pages whose emptied boxes were filled again (once a page)
    refilled_pages: set[tuple[Any, ...]] = field(default_factory=set)
    # pages whose boxes said wrong were answered again (once a page)
    redone_pages: set[tuple[Any, ...]] = field(default_factory=set)
    # pages whose phone said invalid was typed again in its digits alone (once a page)
    digit_pages: set[tuple[Any, ...]] = field(default_factory=set)
    # steps gone back to for the boxes their errors name (once a step)
    asked_back: set[tuple[Any, ...]] = field(default_factory=set)
    # pages filled once more for required boxes still empty after their fill (once a page: _form_lap)
    rechecked: set[tuple[Any, ...]] = field(default_factory=set)
    back_from: tuple[tuple[Any, ...], str] | None = None  # the step gone back to, and its stop as it would be said
    saved_waited: set[tuple[Any, ...]] = field(default_factory=set)  # steps waited on as still saving (once a step)
    email_waited: set[tuple[Any, ...]] = field(default_factory=set)  # steps that may email, waited on once
    # forms with no step button yet, waited on to be drawn (once a page)
    bare_waited: set[tuple[Any, ...]] = field(default_factory=set)
    sends_waited: set[tuple[Any, ...]] = field(default_factory=set)  # (Phenom's newer form, its step not said: once)
    # steps reloaded for saying what they saved already exists (once a page)
    reloaded: set[tuple[Any, ...]] = field(default_factory=set)
    # pages a press led to loaded again for coming up blank, by address (_nothing_drawn)
    blank_loads: dict[str, int] = field(default_factory=dict)
    account_waited: bool = False
    sign_ins: dict[str, int] = field(default_factory=dict)  # what the saved password was used for on this pass
    pressed: list[tuple[Any, ...]] = field(default_factory=list)  # (page, button) for each button pressed on this pass
    # of those, the ones pressed on a page with no form (a list of jobs)
    on_pages: set[tuple[Any, ...]] = field(default_factory=set)
    pressed_on: list[str] = field(default_factory=list)  # and where, in words
    # notices agreed to for the person on this pass (settings.accept_notices)
    agreed: set[str] = field(default_factory=set)
    since: int = 0  # where the presses that count for a circle start (after a refresh the site asked for)
    refreshed_at: int | None = None  # the presses made on this pass when the page was reloaded for its "went wrong"
    fixed_at: int = 0  # and those that count as a step pressed again and again (after the desk set right what it said)
    steps: int = 0
    more: int = 0  # (more: the steps that refresh made it take again)
    # a way in just pressed on a page (its address, and the button): where it lands is looked at (_off_to_the_list)
    entry_from: tuple[str, str] | None = None
    list_returns: int = 0  # the times a way in landed on the site's list of jobs, and the desk went back


@dataclass
class _Lap:
    """One lap of Applier._drive's pass: the page as the lap's look read it, and what the lap has made of it so far.
    Made once the look has settled what the page is, and passed to the parts of the lap with methods of their own
    (_site_lap, _reset_lap, _sign_in_lap, _code_and_notice_lap, _form_lap, _pick_action, _before_press, _press), which
    read and set it as they did the lap's own locals before. Gone with the lap: the next one looks again."""
    data: dict[str, Any]  # the page as last looked at (a part that looks again, as the form's fill does, sets it)
    text: str  # and its words
    kind: str  # what the page is (classify, as the lap's look settled it)
    view: str | None  # a step of making an account on the email-first sign-in (_email_account_view)
    finish: dict[str, Any] | None  # the button of the rest of a Create Account, on a page of its own (_finish_button)
    entry_here: bool  # a way into the application on the page (_way_in)
    manage: bool = False  # the account's steps are the desk's on this page (settings.manage_accounts): _site_lap's
    # when the lap read the page: an experience page's saved blocks are given their time to be drawn from here
    # (browser.page_read), so a page loaded again is given it again
    read: float = field(default_factory=time.monotonic)
    action: dict[str, Any] | None = None  # the button the lap presses: _pick_action's
    key: tuple[Any, ...] = ()  # and its press, as the circle and stall checks compare them: _before_press's


class _NotKept(Exception):
    """Autopilot's job, about to press a button that may send it, couldn't be kept so (Applier._may_send)."""


class _Then(Enum):
    """What Applier._drive's lap does after a part of it with a method of its own (_site_lap to _press, and
    _no_way_on and _after_a_stall): AGAIN looks at the page again (the lap's `continue`), STOP ends the pass (its
    `return`), and ON goes on with the rest of the lap."""
    AGAIN = "again"
    STOP = "stop"
    ON = "on"


# -------------------------------------------------------------- reading a page
def classify(data: dict[str, Any], text: str) -> str:
    """bot_check, sign_in, email_code, form or page."""
    if data.get("challenge"):  # a CAPTCHA's pictures over the page (iCIMS after its email step)
        return "bot_check"
    said = f"{data.get('title') or ''}\n{text[:3000]}"
    if _BLOCK_PAGE.search(said) or _BLOCK_WORDS.search(said) and not any(
            f.get("kind") == "password" or _code_box(f) for f in data.get("fields") or []):
        return "bot_check"  # (a block page's own feedback form is no application: DataDome's, run 144; a sign-in's
        # lockout or an emailed code asked for after "unusual activity" is still the site's own)
    # (never the page's own language picker: Linde's Cornerstone requisition page, run 75, came up empty but for its
    # unlabelled language list, and was read as a form, so it was never reloaded)
    fields = [f for f in _app_fields(data) if not f.get("disabled")]
    if not fields and (_BOT_TITLE.search(data.get("title") or "") or _BOT_TEXT.search(text[:3000])
                       or data.get("captcha")):  # (a page with only a CAPTCHA's box on it, and its button)
        return "bot_check"
    if any(f["kind"] == "password" and not _code_box(f) for f in fields):
        return "sign_in"
    ways = data.get("actions", [])
    actions = [a.get("text", "") for a in ways]
    if not fields and any(re.match(r"^sign in with ", a, re.I) for a in actions):
        return "sign_in"  # Workday: "Sign in with email / Google / Apple"
    if any(_code_box(f) for f in fields):
        return "email_code"
    if not fields and _VERIFY_EMAIL.search(text[:3000]) and not any(_action_in(a) for a in ways):
        return "email_code"  # "we sent you a link to verify your account"
    return "form" if fields else "page"


def pick_next(actions: list[dict[str, Any]], in_form: bool) -> dict[str, Any] | None:
    """The button that moves the application on: a step button inside a form, otherwise
    the way into it ("Apply Manually" before "Apply")."""
    # (never a progress bar's own entry: its "Review" names a step, and pressing it isn't this step's Next)
    usable = [a for a in actions if not a.get("disabled") and not a.get("is_submit") and not a.get("same_page")
              and not a.get("step_tab")]
    steps = [a for a in usable if _STEP.match(final_text(a["text"]))]
    # (never the site's own header or navigation link to its list of jobs: Station Casinos' Oracle, live run 144, has
    # an "Apply Now" there, to <site>/requisitions, before the posting's own)
    entries = [a for a in usable if (_ENTRY.match(final_text(a["text"])) or a.get("way_link") and not _is_draft(a))
               and not _SOCIAL.search(a["text"])
               and not (_AVOID.search(a["text"]) and "manually" not in a["text"].lower())
               and not (a.get("site_nav") and _job_list(a.get("goes_to")))]
    # (a "Fill Out Application" link beside the page's own Apply, a paper form's maybe, is never the way in)
    if any(not a.get("way_link") and not a.get("site_nav") for a in entries):
        entries = [a for a in entries if not a.get("way_link")]
    # a saved draft's "Continue Application", on a page (never a form's step), where it's the page's one way in: beside
    # an Apply, or with others like it (a list of applications kept, each another job's, as a candidate home lists
    # them), it's not (issue #112, note 38's review). Whose draft it is, _drive asks (_own_draft)
    drafts = [a for a in usable if _is_draft(a)]
    if not in_form and not entries and len(drafts) == 1:
        entries = drafts
    # an open menu's own entry ("Apply Now" under Qorvo's "Apply now ▾") before the toggle again; and the page's own
    # before one in the site's header or navigation
    if in_form and any(_GOES_TO_APPLICATION.match(final_text(a["text"])) for a in actions):
        # Paycom's "Getting You Started" boxes open beside the posting's own Apply, which still shows: their "Continue
        # To Application" is the way on, and that Apply, which opened them, is never pressed again here (Ebara's and
        # Konami's, live check of Dec 23: it was taken for the button that sends the application)
        entries = [a for a in entries if not _APPLY_SENDS.match(final_text(a["text"]))]
    entries.sort(key=lambda a: (not a.get("menu"), "manually" not in a["text"].lower(), bool(a.get("site_nav"))))
    order = (steps + entries) if in_form else (entries + steps)
    return order[0] if order else None


# A query parameter that's a session's or a request's, not the page's: by its name (a number under "token" is a job's
# id: Greenhouse's), or a time in milliseconds near now. (Not any long value: a step's own id can be one, Eightfold's
# pid is 13 to 15 digits, and two steps alike but for it are two steps: the review of 0.3.189)
_TOKEN_PARAM = re.compile(r"^(?:_|t|ts|time(?:stamp)?|nonce|csrf\w*|xsrf\w*|_?token|access_token|auth\w*|sid|"
                          r"session\w*|jsessionid|state|rnd|rand\w*|cache\w*|cb)$", re.I)


def _request_token(name: str, value: str) -> bool:
    """A query parameter a request carries, not its page: _TOKEN_PARAM's names, or a time in milliseconds."""
    if _TOKEN_PARAM.match(name):
        return not (name.lower().lstrip("_") == "token" and value.isdigit())
    return value.isdigit() and len(value) == 13 and abs(int(value) - time.time() * 1000) < 86_400_000


def _steady_url(url: Any) -> str:
    """A page's address as the same step keeps it: without a session's or a request's tokens (a fresh one on each
    visit made every press look new, so going round in a circle or pressing one step again and again was never seen:
    the review of Oct 15), nor ";jsessionid=" path parameters. The step's own parameters stay ("?step=2")."""
    text = str(url or "")
    try:
        parts = urlsplit(text)
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _request_token(k, v)]
    except ValueError:
        return text
    return urlunsplit((parts.scheme, parts.netloc, re.sub(r";[^/]*", "", parts.path), urlencode(query), parts.fragment))


def _step_key(data: dict[str, Any], button: str, run: "Run") -> tuple:
    """A press of a step's button, as the circle and stall checks compare them: the step's address (without a
    request's tokens), its headings, the button, which visit to the job, and which questions it shows (a
    questionnaire drawing its next one in place is a step further on: the review of Oct 15)."""
    return (_steady_url(data.get("url")), tuple(data.get("headings") or []), button.strip().lower(), run.reopened,
            questions_shown(data.get("fields") or []))


def _fingerprint(page: dict[str, Any]) -> tuple:
    fields = page.get("fields")
    count = fields if isinstance(fields, int) else len(fields or [])
    # (which questions it shows: a click's summary says it in short, a page read lists them)
    questions = page.get("questions") if isinstance(fields, int) else questions_shown(fields or [])
    # (its headings and buttons less those saying what's wrong: an "Errors Found" drawn within a press's look at the
    # page read as the page gone on, and the step was pressed again, CI's run under load; Workday's is a button in its
    # heading, its list "Error - <the question>" buttons)
    actions = tuple(t for t in (a if isinstance(a, str) else a.get("text", "") for a in page.get("actions") or [])
                    if not _says_wrong(t) and not _ERROR_LINK.match(t))
    return _steady_url(page.get("url")), _step_headings(page), count, actions, questions


# (said only with Claude beside the desk: a desk run on its own never holds a job for a resume, Applier.tailoring_on)
_TAILOR_SAYS = ("Waiting for a resume written for this job. In your chat with Claude, say \u201ctailor my "
                "resumes\u201d; the desk carries on with this job as soon as its resume is ready. Or press Use my "
                "usual resume.")
_BOT_CHECK_SAYS = ("Pass the site's check that you're a person in the desk's browser window (a bot check or CAPTCHA: "
                   "the desk never does that for you). This job then carries on by itself. Other employers' jobs go on "
                   "meanwhile, but not another at this site. Start, on Home, takes you to each one waiting.")
# a section's count, not what's wrong: "1 error found", "(2) issues"
_ERROR_COUNT = re.compile(r"^\(?\d+\)?\s+(?:errors?|issues?|problems?)(?:\s+found)?\.?$", re.I)
# the page's errors (norm) saying a box isn't written as it takes it: "Invalid Phone Number", "enter a valid phone
# number", "incorrect format", "digits only"
_SAID_INVALID = re.compile(r"\b(?:invalid|not valid|valid (?:phone|mobile|telephone|number)|incorrect|format|"
                           r"(?:digits|numbers) only|only (?:digits|numbers))\b")


def _count(n: int, noun: str) -> str:
    """'1 question', '3 questions'."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


# What a card stopped for a missing resume alone says to do: its buttons add one (desk.html's makeResume, pickResume)
ADD_RESUME = "Add one here, and the job carries on by itself."
ADD_RESUME_ASKS = "Add one here, and answer the rest."
ADD_RESUME_THEN = "Add one here, then press Carry on."  # (a job that doesn't go on by itself: Desk._may_carry)


def _a_resume(f: dict[str, Any]) -> bool:
    """Is this required file box one for a resume, and for nothing else?"""
    said = norm(f"{clean_label(f.get('label') or '')} {clean_label(f.get('section') or '')}")
    return re.search(r"\b(?:resume|cv|curriculum)\b", said) is not None and "cover" not in said


_NO_RESUME = re.compile(r" and your profile doesn't have one\.(?: Add it in Settings, under Resume and documents, then "
                        r"press Carry on\.)?")


def _also_asks(n: int, noun: str = "question") -> str:
    """What a card stopped for something else says of its questions too; nothing for none."""
    return "" if not n else f" It also has {_count(n, noun)}" + (
        ", here." if noun != "question" else " your profile doesn't answer.")


def _asks_said(asks: list[dict[str, Any]]) -> str:
    """What a questions card says of the questions it asks: how many, and what becomes of the answers."""
    them = "it" if len(asks) == 1 else "them"
    # (an optional question of theirs alone, an ID at this employer: Save and carry on with it left empty leaves it
    # empty)
    optional = all(q.get("employer_id") and not q.get("required") for q in asks)
    # (what's asked about one past job or school is never remembered, Desk._take_answers, nor is an answer that agrees
    # to what the desk never agrees to: the card says each)
    of_one = [one_entrys(q) for q in asks]
    # (nor is one of several boxes with the same words, a row's)
    never = [one or named_by_its_choices(q) or bool(q.get("twin")) for q, one in zip(asks, of_one)]
    keeps = ", for this application only." if all(never) else "." if all(
        n or yes_agrees(q) for q, n in zip(asks, never)) else (
        f", and remembers {them} for next time unless you untick that."
        + (" What's asked about one past job or school is for this application only." if any(of_one) else "")
        + (" What's asked about one row of the form is for this application only."
           if any(q.get("twin") for q in asks) else ""))
    return (f"{_count(len(asks), 'question')} your profile doesn't answer. Answer {them} here: the desk fills "
            f"{them} in{keeps}"
            + (f" {'It is' if len(asks) == 1 else 'They are'} optional: to leave {them} empty, press "
               "Save and carry on." if optional else ""))


def reason_now(run: Run, before: Collection[int], resume: bool, by_itself: bool = True) -> str:
    """A waiting job's words as its card says them now: counting only the questions it still asks, without those
    answered from before (`before`, their places: from_before.answers), and, where it stopped for a resume the profile
    has by now (`resume`), saying so; `by_itself`: whether it goes on by itself once it does. The stop's own words
    (Run.reason) stay as they are."""
    asked = [q for q in run.questions if not q.get("in_browser")]
    left = [q for i, q in enumerate(run.questions) if i not in before and not q.get("in_browser")]
    said = run.reason
    if before and run.need == "questions":
        said = said.replace(_asks_said(asked), _asks_said(left) if left else
                            "Everything it asks is answered from before. Press Save and carry on.")
    elif before:
        for noun in ("question", "other question"):
            said = said.replace(_also_asks(len(asked), noun), _also_asks(len(left), noun))
    if run.wants_resume and resume:
        said = _NO_RESUME.sub(". You have a resume now: press Carry on, and it goes in.", said)
        said = said.replace(f" {ADD_RESUME_ASKS}", "").replace(f" {ADD_RESUME}", "")
    elif run.wants_resume and not left:
        said = said.replace(ADD_RESUME_ASKS, ADD_RESUME)
    return said if by_itself else said.replace(ADD_RESUME, ADD_RESUME_THEN)


_ROBOT = re.compile(r"not a robot|captcha|verify (?:that )?you(?:'re| are) (?:a )?human", re.I)
# A page that still asks the person to prove they're one (not a "protected by reCAPTCHA" badge's words): a bot
# check waiting on them isn't past it while it does (a form's "please verify you're not a robot" error, say)
_STILL_CHECKING = re.compile(r"(?:verify|confirm|prove) (?:that )?you(?:'re| are) (?:a )?(?:human|not a robot)|"
                             r"i'?m not a robot|complete the (?:captcha|security check|challenge)|"
                             r"captcha (?:is )?(?:required|incorrect|failed)|solve the (?:captcha|puzzle)", re.I)
_ERRORISH = re.compile(r"error|required|invalid|please|must|enter |select |missing|problem|fix|can'?t be blank", re.I)
# a note that only asks the person to look over what's there, which nothing on the page is wrong for: Nikon's UKG
# Pro after its resume parse (live run 16, Oct 11), "jobdesk-test-resume.pdf has been used to pre-fill part of
# your application. Please verify that all of your information is correct."
_ADVISORY = re.compile(r"has been used to (?:pre-?fill|populate)|^\W*please (?:verify|review|check|confirm) (?:that )?"
                       r"(?:all (?:of )?)?your (?:information|details) (?:is|are) (?:correct|accurate)\W*$", re.I)


def _errorish(said: str) -> bool:
    """Words the page shows that say something on it is wrong (not a note to look things over)."""
    # sentence by sentence, so a real error in the same message as the note still counts
    return any(_ERRORISH.search(part) and not _ADVISORY.search(part) for part in re.split(r"(?<=[.!?])\s+", said))


_UNREACHED = [re.compile(p) for p in (r"\bhttps?://([\w.-]+)", r"([\w.-]+\.[a-z]{2,})(?:\u2019|')s server IP address",
                                     r"([\w.-]+) refused to connect", r"([\w.-]+) took too long to respond")]


def unreached_host(data: dict[str, Any], text: str) -> str:
    """The host Chrome's "This site can't be reached" page names: in its text ("The webpage at
    https://...", "127.0.0.1 refused to connect"), or its title, which some versions set to it."""
    for pattern in _UNREACHED:
        if m := pattern.search(text or ""):
            return m.group(1)
    title = (data.get("title") or "").strip()
    return title if re.fullmatch(r"[\w.-]+\.[\w-]+|\d+(?:\.\d+){3}", title) else ""


def _flagged(data: dict[str, Any]) -> list[str]:
    """What a page marks as wrong: its error messages, Workday's "Error-Email" links in its
    "Errors Found" box, and fields marked invalid."""
    out = [e for e in data.get("errors") or [] if _errorish(e)]
    for a in data.get("actions") or []:
        m = re.match(r"^error\s*-\s*(.+)$", (a if isinstance(a, str) else a.get("text", "")).strip(), re.I)
        if m:
            out.append(f"\u201c{_short(m.group(1))}\u201d needs fixing")
    fields = data.get("fields")  # a click's summary carries only how many there are
    # (a question in a few words: Maricopa County's salary question, whole, left "is mar" of what was said, run 49)
    out += [f"\u201c{_short(f.get('label') or '')}\u201d is marked invalid"
            for f in (fields if isinstance(fields, list) else [])
            if isinstance(f, dict) and f.get("invalid") and f.get("label")]
    return list(dict.fromkeys(out))


def _page_info(data: dict[str, Any]) -> dict[str, Any]:
    """Enough to see why a job paused, without any of the values typed into the page. Room for
    a whole Workday My Experience page (four jobs and two schools: 70 boxes and more): a
    report that stops at its 40th box shows the last blocks as never read."""
    return {
        "url": data.get("url"), "title": data.get("title"), "headings": (data.get("headings") or [])[:8],
        "actions": [a.get("text", "") + (" (disabled)" if a.get("disabled") else "")
                    for a in data.get("actions") or []][:60],
        "fields": [{**{k: f.get(k) for k in ("label", "kind", "required", "section", "sublabel")
                       if f.get(k) is not None},
                    "empty": is_empty_value(f.get("value"))} for f in data.get("fields") or []][:150],
        "errors": (data.get("errors") or [])[:5],
    }


# ------------------------------------------------------ the Job Desk's applier
class Applier(MailMixin, FillingMixin, AccountsMixin, LettersMixin, SendingMixin):
    """Works through queued jobs in the background: up to settings.jobs_at_once at a time (the desk's "Jobs at once"),
    each in a task and a browser tab of its own.

    What runs at once: the jobs' passes (_run_task), each held to its own tab (BrowserSession.desk_view). What stays
    one at a time: the jobs on one site (a job system's host, or an employer's own: _site_free, _site_holder), the
    steps that may email the person (a sign-in, an account, a password reset, an emailed code: _take_inbox), and the
    person's own attention: while a pause needs their hands (Run.blocking) or they're in one of the desk's rounds, no
    job starts, and no other tab comes to the front (_bring_forward, keep_front); the jobs under way go on in theirs."""

    def __init__(self, srv: Any, keep_queue: bool = False):
        self.srv = srv  # the server module: its tools, tracker() and browser
        if (browser := getattr(srv, "browser", None)) is not None:  # (a test's own stand-in has none)
            browser.on_send_refused = self._send_refused
        # (the desk's: reads a job's opening again before its page opens: ("gone" or "changed", what to say of it), or
        # None where the job goes on)
        self.still_posted: Callable[[int], Awaitable[tuple[str, str] | None]] | None = None
        # The Job Desk's own queue is kept in QUEUE_FILE as it changes, and picked up again as the desk starts after a
        # restart (keep_queue: the desk's; the live check's appliers and a test's own keep none). Whether this desk
        # keeps it (QUEUE_LOCK, taken as it starts: None until then, and nothing is written before it's read back), or
        # another desk does (queue_elsewhere); what was written last (the same queue isn't written again); and whether
        # the desk is stopping: what that cuts short stays as it was kept, under way. The jobs queued again as it
        # started (they wait for the person's Resume queue, said on the desk until then), and how old
        # their kept queue was (days)
        self.keep_queue = keep_queue
        self._queue_owner: bool | None = None
        self.queue_elsewhere = self.queue_unlockable = False
        self._lock_refused = False  # (once refused: a queue picked up later is a takeover's, the desk's own going on)
        self._lock_tried = 0.0
        self._queue_restored = self._restoring = False
        self._queue_said = ""
        self._queue_since: float | None = None  # (when the queue kept now began: its age outlasts the restarts)
        self._last_touch: float | None = None  # (when the person last pressed something for any job: time.time())
        self._closing = False
        self._restored_ids: set[int] = set()
        self._filled_again = 0  # (autopilot's begun jobs a restart fills again: FILL_AGAIN_MOST)
        self._hold_freed = False  # autopilot's job ended a restart's pause: it comes back once only the held are left
        self._restored_days = 0
        self._taken_over = False
        self.runs: dict[int, Run] = {}
        self.tasks: deque[tuple[str, int]] = deque()
        self.auto_submit = False
        # autopilot's limits, asked at each of its presses (tracker.may_press): the most it sends a day, and the most
        # applications to one employer in 7 days, the person's counted
        self.daily_cap, self.per_employer_week = 10, 2
        # set by the desk for autopilot: the clock its ledger is stamped by, whether its jobs may go on by themselves
        # (after a restart, or a closed browser), and whether it may send one now (on, and a first one checked)
        self.clock: Callable[[], float] = time.time
        self.taken_may_go: Callable[[], bool] = lambda: True
        self.taken_sends: Callable[[], bool] = lambda: True
        self._hears: dict[int, Hands] = {}  # (each job the desk may send by itself: the person in its tab, _hear)
        self.first_checked: Callable[[], bool] = lambda: True  # (has the person checked a first one it filled?)
        # (the desk's: its settings file read again, False where it can't be: nothing is sent by itself then)
        self.settings_read: Callable[[], bool] = lambda: True
        self.employer_rests: Callable[[str], bool] = lambda company: False  # (autopilot's: a refused site's day off)
        # read again what another desk may have changed, before the queue is taken over from it (set by the desk)
        self.before_takeover: Callable[[], object] = lambda: None
        # the desk's troubleshooting is on: nothing is sent, by the person's Submit or for them
        self.hold_submits = False
        # the openings the desk lists (set by the desk): one marked Not interested before its job was saved is that
        # job's only when nothing listed makes it ambiguous (Tracker.not_interested_marks)
        self.listed: Callable[[], list[dict[str, Any]]] = lambda: []
        # "Tailor my resume for each job" as the person chose it (kept in desk.json): hold each job until Claude has
        # written a resume for it. Whether a job waits is tailoring_on()'s to say, never this alone
        self.tailor = False
        # a desk run on its own (Desk.standalone: job-apply-desk), with no Claude beside it to write a resume or to be
        # asked anything: its words leave Claude out, and no job waits for a resume (set_standalone)
        self.standalone = False
        # "Write a cover letter for each job" (pipeline_letters, kept in desk.json): on; the person's OK of the first
        # one given; what stops every letter now, said on the desk (and since when: tried again LETTER_RETRY seconds
        # on); each job's letter being written; how many at a time; and the jobs whose first letter waits for the
        # person's say, its draft in their folder (read from the folders when first asked: _drafts)
        self.letters = False
        self.letters_approved = False
        self.letters_problem: str | None = None
        self._letters_problem_at = 0.0
        self._letter_tasks: dict[int, asyncio.Task] = {}
        self._letter_slots: asyncio.Semaphore | None = None
        self._draft_ids: set[int] | None = None
        self._letters_retried_at = 0.0  # (what stopped every letter, tried again once for each time it was said)
        self._letters_refused = 0  # (letters refused for what they claim, in a row)
        self._letters_tripped = False  # (LETTERS_REFUSED_MOST of them: none until the switch goes off and on)
        # The person pressed Pause queue: no new job starts until Resume queue (in memory, like the queue it holds),
        # but those they pressed Resume on, or answered on their card (pressed)
        self.paused = False
        # (the pause is one the person pressed, here or as the kept queue says: never read off "paused" alone, which an
        # older version wrote for a restart's pause too)
        self.paused_by_you = False
        self.pressed: set[int] = set()
        self._letting_go: set[asyncio.Task] = set()  # (DevTools sessions being let go: _let_go_mark)
        # the jobs whose Carry on the person pressed, their changes being read for offers (corrections): never carried
        # on by itself meanwhile (B2: _pick_up_left), as their own press takes them
        self._correcting: set[int] = set()
        # An installed copy's update holds the applier (set with its pause, before the installer starts: the desk is
        # about to quit for it; cleared should the update fail): nothing starts, not a queued job, nor one the person
        # pressed, nor their Submit, nor a round (refuse_while_updating)
        self.updating = False
        # (paused only by a restart's jobs back in the queue, not by the person's Pause queue: Clear the queue ends it)
        self._restore_held = False
        # the employers (by name, lower case) whose site has refused every try the desk made by itself at a job, in this
        # run of the desk: another job there gets no try by itself (_retry_later)
        self._refusing: set[str] = set()
        # when the desk last began a try by itself at each employer (by name, lower case): its others wait their turn,
        # one at a time and _retry_after() apart (_retry_due)
        self._employer_tried: dict[str, float] = {}
        # "Don't wait for me" (desk.json, the owner, Oct 24: the desk left to go through the whole list): no sign-in or
        # emailed code holds the queue for the person's hands; each waits on its card, watched, as after Later
        self.dont_wait = False
        # "Learn from my presses" (desk.json, default on): the desk hears the button the person presses at a stop where
        # it found no step button, and presses it itself at the same employer's page (learned.py)
        self.learn_from_me = True
        # "Suggest answers I gave to similar questions" (desk.json, default on): at a stop with questions, a model is
        # asked which earlier question a new one repeats (similar.py); each task is the job's, ended with its stop
        self.suggest_similar = True
        self._similar_tasks: dict[int, asyncio.Task] = {}
        # (each run's results so far, by card question as asked: similar.suggest's `kept`)
        self._similar_kept: dict[int, dict[tuple, similar.Offer | None]] = {}
        self.jobs_at_once: int | None = None  # the desk's own "Jobs at once" (desk.json); None: the profile's setting
        # the jobs under way, each in a task of its own (_run_task), and how many have begun (their order: Run.began)
        self._slots: dict[int, asyncio.Task] = {}
        self._began = 0
        # the jobs whose steps hold the browser's tools now (Claude's acting tools wait meanwhile: current)
        self._driving: list[int] = []
        # the desk's look at each job as its pass has stopped for the person (Desk._answered_meanwhile)
        self.stopped: Callable[[Run], None] | None = None
        # jobs that paused for the person's hands while they were at another job's: theirs next, its tab brought up then
        self._behind: set[int] = set()
        self._shown: set[int] = set()  # jobs whose tab the person brought up themselves (focus)
        # the jobs under way waiting between their steps (_hold_for_site, _take_inbox)
        self._waiting: set[int] = set()
        # how many times a job has taken the inbox: a look in it begun before another did isn't used (_check_mail)
        self._inbox_gen = 0
        # jobs that may go beside as many as go at once (jobs_at_once of 2 or more): the one whose check the person
        # just solved in the desk's round, as a Submit they pressed may
        self._first: set[int] = set()
        # The bot check the person is solving in the desk's round (Bot checks: "Solve them"), and since when: while
        # it waits, no other job is started (nothing opens over the tab they're at), and the solved one is noticed
        # at once. Not the person's otherwise: bot checks wait in their tabs while the queue goes on.
        self.round_job: int | None = None
        self.round_at = 0.0
        self._wake = asyncio.Event()
        self._worker_task: asyncio.Task | None = None
        self.mail_problem: str | None = None  # why the inbox couldn't be read, for the desk page
        self._mail_refused: str | None = None  # the app password the mail service turned down
        # the jobs' emailed codes and links asked of Claude, by job (settings.email_codes, no app password: MailAsk),
        # and Claude's watch for them: how many waits are open, and when the last one (or a call) ended
        self.mail_asks: dict[int, MailAsk] = {}
        self.mail_watchers = 0
        self.mail_watched_at = 0.0
        # when each job began a step that may email the person (_take_inbox), oldest first: mail Claude hands back for a
        # job waiting on its own is read only from before another job on the same senders began one (_others_step_since)
        self._inbox_takes: deque[tuple[float, int]] = deque(maxlen=INBOX_TAKES_KEPT)
        # where each skipped job was, for Undo: its run's status ("" with no run yet) and its place in the queue
        self._before_skip: dict[int, tuple[str, int | None]] = {}

    # ------------------------------------------------- queue and lifecycle
    def restore(self) -> None:
        """The desk starting: keep its queue from now on, unless another desk does (QUEUE_LOCK), and, at its first
        start, pick up the queue it kept before a restart (_restore_queue). Before it serves its page (Desk.start): a
        call from a page left open must never meet the queue before it's back, nor write it over."""
        self._closing = False
        if not self.keep_queue:
            return
        if not self._queue_owner:
            taken = _take_queue_lock()
            self._lock_tried = time.monotonic()
            self._queue_owner = taken == "mine"
            self.queue_elsewhere, self.queue_unlockable = taken == "theirs", taken == "none"
            self._lock_refused = self._lock_refused or not self._queue_owner
        if self._queue_owner and not self._queue_restored:
            self._queue_restored = True
            if self._lock_refused:
                self.before_takeover()
            self._restore_queue(takeover=self._lock_refused)
        self._save_queue()  # (as it is now: anything queued before it was back is kept from here on)

    def queue_note(self) -> str | None:
        """Said on the desk while its queue isn't kept: another desk keeps it, or the lock can't be had here."""
        return QUEUE_ELSEWHERE if self.queue_elsewhere else QUEUE_NO_LOCK if self.queue_unlockable else None

    def _retry_queue_lock(self) -> None:
        """While another desk keeps the queue, look again about every QUEUE_LOCK_RETRY seconds: once it has ended, this
        one keeps the queue, and picks up what it kept (held for the person, this desk's own queue going on)."""
        if (self.keep_queue and self.queue_elsewhere and not self._closing
                and time.monotonic() - self._lock_tried >= QUEUE_LOCK_RETRY):
            self.restore()

    def start(self) -> None:
        self.restore()
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.get_running_loop().create_task(self._worker())
        # (a tab a job filled meanwhile opens never stays over the one the person is at for another)
        with contextlib.suppress(AttributeError):
            self.srv.browser.keep_front = self._front_tab

    async def stop(self) -> None:
        # the queue kept as it stands, the jobs under way among it: what stopping cuts short is picked up again at the
        # next start, so nothing is kept from here on (each job cut short would be kept as failed)
        self._save_queue()
        self._closing = True
        # (cancelled until it has ended: a cancellation dropped on the way (Python 3.10's wait_for drops one that
        # comes as what it waits on ends) left the worker going on for ever, and this waiting on it, CI's 3.10
        # run of 0.3.188). The worker first, so it starts no job meanwhile, then the jobs under way
        for task in [self._worker_task, *self._slots.values()]:
            if task is None:
                continue
            while not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=1)
            if not task.cancelled():
                with contextlib.suppress(Exception):
                    task.result()
        self._worker_task = None
        self._slots.clear()
        for job_id in list(self._similar_tasks):
            self._end_similar(job_id)
        await self._stop_letters()
        with contextlib.suppress(AttributeError):
            if self.srv.browser.keep_front == self._front_tab:
                self.srv.browser.keep_front = None
        if self._queue_owner:  # (another desk may keep it now: this one takes it again as it starts, if it can)
            self._queue_owner = None
            _give_back_queue_lock()

    @property
    def current(self) -> int | None:
        """A job whose step holds the browser's tools now (the last to take them), if any: Claude's tools that act in
        the browser wait meanwhile (server._desk_driving)."""
        return self._driving[-1] if self._driving else None

    @current.setter
    def current(self, job_id: int | None) -> None:
        self._driving = [] if job_id is None else [job_id]

    def at_once(self) -> int:
        """How many jobs are filled at once: the desk's own choice, else settings.jobs_at_once (1 to 5)."""
        if self.jobs_at_once is not None:
            return min(max(self.jobs_at_once, 1), config.JOBS_AT_ONCE_MAX)
        try:
            return config.Profile.load().settings.jobs_at_once
        except Exception:  # (a typo in profile.yaml: said on the desk; the queue goes on, a job at a time meanwhile)
            return 1

    def enqueue(self, job_id: int, submit: bool = False, front: bool = False, by: str | None = None) -> Run:
        """Queue a job, `front` ahead of those waiting. `by`: who asks, where it's an Apply ("person") or autopilot
        queueing it ("autopilot"); None where the desk goes on with a job it has, which stays whose it was. A person's
        Apply makes it theirs; autopilot never takes over one the desk already has."""
        job = self.srv.tracker().get(job_id)
        if job is None:
            raise KeyError(f"No job with id {job_id}")
        run = self.runs.get(job_id)
        if job.get("status") in FINISHED or run is not None and run.status == "submitted":
            # applying again could send a second application ("Submit for me")
            raise ValueError(f"{job.get('title') or 'That job'} is already marked {job.get('status') or 'submitted'}")
        if job.get("status") == "skipped":  # never applied to until the person's Undo
            raise ValueError(f"{job.get('title') or 'That job'} is skipped. Press Undo on it first.")
        # nor one the person said Not interested in on the desk (by its number or any of its addresses), however it
        # comes: Apply, a Resume, a queue picked up from another desk
        if self.srv.tracker().marked_not_interested(job_id=job_id, listed=self.listed()) is not None:
            raise ValueError(f"{job.get('title') or 'That job'} is marked Not interested. Press Undo on it (under Not "
                             "interested) first.")
        new = run is None
        if by == "autopilot" and (run is None or run.by == by):
            self.srv.tracker().take(job_id, self.clock())  # (first: a tracker that can't be written queues nothing)
        run = run or Run(job_id, job.get("title", ""), job.get("company", ""))
        self.runs[job_id] = run
        if by == "person" or new and by:
            run.by = by
        if by == "autopilot" and run.by == by:
            run.first_wait = not submit
            if not self._restoring:
                self._free_restart_hold()
        if run.status == "running" and (job_id in self._slots or job_id in self._driving):
            self._save_queue()
            return run
        run.status, run.need, run.reason, run.blocking, run.questions = "queued", "", "", False, []
        run.begun_before = run.begun_before or run.left_at_restart
        run.left = run.cut_short = run.left_at_restart = False
        run.watch_for, run.looks_sent = None, ""  # (its stop is over: nothing is waited on in its tab)
        run.again_at, run.wall = 0.0, False  # (going on now: no try of its own still to come, no card holding)
        self._behind.discard(job_id)  # (its pause, waiting to be brought up, is over)
        # a Submit pressed earlier with no confirmation (in this run of the desk or before it was
        # restarted) may have sent the application: Submit for me doesn't press it again
        run.pressed_before = run.pressed_before or self._press_recorded(job)
        run.submit = submit and not run.pressed_before
        run.updated = time.time()
        self._cancel(job_id)
        if front:
            self.tasks.appendleft(("apply", job_id))
        else:
            # (the person's own Apply goes ahead of what autopilot queued and hasn't begun)
            at = next((i for i, (kind, j) in enumerate(self.tasks) if kind == "apply" and self.runs[j].by == "autopilot"
                       and j not in self.pressed), len(self.tasks)) if by == "person" else len(self.tasks)
            self.tasks.insert(at, ("apply", job_id))
        self._letter_soon(job_id)  # (its cover letter, written meanwhile: the switch on)
        self._wake.set()
        self._save_queue()
        return run

    def went_on_from_card(self, run: Run, given: set[str] | frozenset[str] = frozenset()) -> None:
        """The person went on from the job's card (its answers sent, `given` by their keys, or Carry on pressed): an
        optional question of theirs it asked (an ID at this employer: "employer_id") that they left empty is left empty
        from here on, never asked again for the job (Run.asked_once), and kept in its folder for after a restart."""
        left = {placed_key(q): question_key(q.get("label") or "") for q in run.questions
                if q.get("employer_id") and not q.get("required")
                and not {placed_key(q), question_key(q.get("label") or "")} & given}
        if left.keys() - run.asked_once.keys():
            run.asked_once.update(left)
            _keep_asked_once(self.srv, run)

    def _press_recorded(self, job: dict[str, Any]) -> bool:
        """Was Submit pressed for this job with no confirmation showing: its folder's record (submission.json), or the
        tracker's note (none from before the person's Apply again on one that never was the application's:
        never_reached.py)? It may have gone."""
        notes = [str(e.get("note") or "") for e in self.srv.tracker().events(job["id"])]
        if never_reached.AGAIN in notes:
            notes = notes[len(notes) - notes[::-1].index(never_reached.AGAIN):]
        # (one the page proved went on to a step alone is answered by the note after it: _nothing_sent)
        return _pressed_before(job) or any(note.startswith("pressed Submit;") and after != ONLY_A_STEP
                                           for note, after in zip(notes, [*notes[1:], ""]))

    def begin_again(self, job_id: int) -> Run:
        """The person applies again to a job whose Submit was never its application's (never_reached.py): begun as a new
        one, at the end of the queue, in a tab of its own, up to its review page for their own Submit. Its run before
        goes, with its card; the tab that left is the person's to close."""
        self.refuse_while_updating()
        run = self.runs.get(job_id)
        if run is not None and (run.status == "running" or job_id in self._slots or job_id in self._driving):
            raise ValueError("That job is being filled just now. Try again in a moment.")
        never_reached.put_back(self.srv.tracker(), job_id)
        self._cancel(job_id)
        if run is not None:
            self._let_go_mark(run)
            del self.runs[job_id]
        return self.enqueue(job_id)

    def _free_restart_hold(self) -> None:
        """Autopilot queues a job into a queue paused only by a restart: the person's jobs stay held, each by itself
        (_restored_ids), and the pause over the whole queue ends, so the taken one goes."""
        if not (self.paused and self._restore_held):
            return
        self._restored_ids.update(job_id for kind, job_id in self.tasks
                                  if kind == "apply" and job_id not in self.pressed
                                  and self.runs[job_id].by != "autopilot")
        self.paused = self._restore_held = False
        self._hold_freed = True

    def resume(self, job_id: int) -> Run:
        """The person pressed Resume. On a sign-in card, a saved password the site refused gets one more
        press: they may have reset the password to it by hand, as the card asks. One for each such Resume;
        none for a Resume on any other card (a question, a stuck page), nor when the queue carries on with
        the job by itself."""
        self.refuse_while_updating()
        run = self.runs.get(job_id)
        signing_in = run is not None and run.need == "sign_in"  # (before enqueue clears it)
        if run is not None and run.status == "needs_you":
            self.went_on_from_card(run)  # (before enqueue clears its questions: one of theirs not answered is left)
        if run is not None and run.entries_told:
            run.entries_ok = dict(run.entries_told)  # (a card said a section was short: gone on with, if unchanged)
        if run is not None and run.need == "posting_changed":
            run.change_ok = True
        if run is not None and run.need == "check_submit" and run.thanked:
            # (the card's "if it didn't, press Carry on": their word that it hasn't gone in)
            *run_at, run.pressed_before = run.thanked
            run.not_gone, run.thanked = tuple(run_at), ()
        if run is not None and run.need in ("stuck", "sign_in", "bot_check"):
            run.load_reloaded = True  # (what they did in the browser is never reloaded away: a loading page is said)
        if run is not None:
            run.maybe_step = run.maybe_step and bool(run.maybe_sent)  # (a restart's card said it: over with it)
            run.hands_on = True  # (on any card: a questions card's Resume is for answers typed into the page itself)
            run.maybe_theirs = True
            self._draft_off(run)  # (and a saved draft's boxes are theirs too from here on)
            # (and a try after the site's error, queued as a card left open still offered Carry on: theirs instead, in
            # their tab, never opened afresh over it; not counted, as it never opened)
            run.fresh_retry = ""
            run.carried_from = ""  # (their own press: no carry on by itself to look again at, nor a stop it repeats)
        run = self.enqueue(job_id, submit=bool(run and run.submit), front=True)
        run.resumes += 1  # (for its lines in the desk's history)
        self.go_on_for(run)
        self.pressed.add(job_id)  # (the person's own press: it goes even while the queue is paused)
        self._letter_soon(job_id)  # (its cover letter: one held back after a restart is pressed on now)
        if signing_in:
            run.sign_in_tries = min(run.sign_in_tries, SIGN_IN_TRIES - 1)
        return run

    def go_on_for(self, run: Run) -> None:
        """The person pressed Resume on this job, or answered its card, while another holds the queue for them (a
        sign-in, an emailed code): this one goes now, and the other is left to be watched between jobs (as its Later
        leaves it), unless someone is at work in its tab (anything there in the last RELEASE_IDLE seconds: the keys
        they type mustn't land in a tab this job brings forward) or the desk is reading its code from the inbox
        itself (a code only looked for between jobs could run out meanwhile). Then this one waits, and says why (the
        reviews of Oct 15 and 0.3.189)."""
        for other in [r for r in self.runs.values() if r.blocking and r.job_id != run.job_id]:
            waits = other.need == "email_code" and not other.mail_done and _mail_waited(other) < MAIL_WINDOW
            inbox = waits and self.mail_login() is not None
            # (or Claude reading it from the person's Gmail: settings.email_codes, the review of 0.3.228)
            gmail = waits and not inbox and self.gmail_looking(other.job_id) is not None
            reading = inbox or gmail
            # (a tab still a minute is looked at every SLOW_POLL_SECONDS: work begun in it since may not be seen yet)
            if reading or time.time() - other.active_at < RELEASE_IDLE + SLOW_POLL_SECONDS:
                what = ("its emailed code, which the desk is reading from your inbox" if inbox else
                        "its emailed code, which Claude is reading from your Gmail" if gmail else
                        "you, at work in its tab")
                run.reason = (f"Waiting: {other.company or 'another job'} holds the queue for {what}. This one goes "
                              "as soon as that's done.")
                continue
            self.later(other.job_id)
            self._log(other, "the queue went on: you pressed Carry on for (or answered) another job. This one's tab is "
                      "watched between jobs, and the desk carries on with it once it's past this step.")

    def refuse_while_updating(self) -> None:
        """A start the person asked for, refused while an update holds the applier (updating): ValueError, with why."""
        if self.updating:
            raise ValueError(UPDATING)

    def submit_now(self, job_id: int) -> Run:
        """The person pressed Submit for a job that's waiting on its review page."""
        self.refuse_while_updating()
        run = self.runs[job_id]
        if self.hold_submits:
            raise ValueError("Troubleshooting is on, so nothing is sent. Turn it off on the desk to send this one.")
        if run.status not in ("ready", "needs_you"):
            raise ValueError(f"Job {job_id} isn't waiting on a review page")
        run.status, run.reason = "queued", "Submitting…"
        # (no try after a site's error: the person's Submit goes, one the desk tried again by itself too)
        run.retry_at, run.fresh_retry, run.retry_held = 0.0, "", False
        run.carried_held = False  # (nor one carried on by itself after their act: their Submit goes, B2)
        run.retry_on_start = False
        run.submit_pressed, run.submit_unsent = True, False  # (pressed again, after a restart that didn't send it)
        self.tasks.appendleft(("submit", job_id))
        self._wake.set()
        self._save_queue()
        return run

    def send_the_next(self, checked: int) -> None:
        """The person checked a first application (`checked`): autopilot's jobs not yet at their review page are sent
        when they get there, where nothing holds them. One already waiting there is never sent by this, nor one whose
        Submit may have gone before."""
        self.drop_first_check_said()
        for job_id, run in self.runs.items():
            if job_id != checked and run.by == "autopilot" and run.first_wait and not run.pressed_before and (
                    run.status in ("queued", "running")
                    or run.status == "needs_you" and run.need not in ("captcha", "your_submit", "check_submit",
                                                                     "submit_failed")):
                run.submit = True
        self._save_queue()

    def drop_first_check_said(self) -> None:
        """A first application is checked: no waiting card says any more that one isn't."""
        for run in self.runs.values():
            run.reason = run.reason.replace(f" {FIRST_CHECK_SAYS}", "")

    def wake(self) -> None:
        """Look again now (a tailored resume was just written)."""
        self._wake.set()

    def paused_said(self) -> str:
        """The pause over the whole queue, in words: the person's only where that is known."""
        return "You paused the queue" if self.paused_by_you else "The queue is paused"

    def pause_queue(self, by_you: bool = True) -> None:
        """The person pressed Pause queue: the job under way finishes its pass, and none starts after it
        until Resume queue (issue #112, note 36: a queue of about 90 had no way to stop but quitting Claude
        Code, which broke the job in progress). A Submit they press still goes, and the tabs left waiting
        are still watched. Kept with the queue: a restarted desk is still paused. `by_you` False: an update's pause."""
        self.paused = True
        self.paused_by_you = self.paused_by_you or by_you
        self._restore_held = False  # (the person's own pause now)
        self._say_watches()  # (a watched card says it won't carry on by itself now)
        self._save_queue()

    def resume_queue(self) -> None:
        self.paused = self._restore_held = self.paused_by_you = False
        for run in self.runs.values():  # (the person is back: autopilot's waiting jobs' days start again, let_go_one)
            if run.by == "autopilot" and run.idle_since:
                run.idle_since = self.clock()
        self._say_watches()  # (a watched card says again that it carries on by itself)
        self._restored_ids.clear()  # (the jobs back from before a restart go on: said no more)
        self._letters_next()  # (and their cover letters are written now)
        self._wake.set()
        self._save_queue()

    def hold_as_restarted(self) -> None:
        """A pause only a restart made, put back as that after an update paused the queue (desk._pause_for_update)."""
        self._restore_held = True
        self._say_watches()
        self._save_queue()

    def end_update_pause(self) -> None:
        """The desk's start after an update that didn't finish, whose pause was the only one (the queue was going
        before it: updates.note_updated): the queue as any restart leaves it. Going on; or, with jobs back from before
        the restart, held for the person's Carry on as those always are, a pause that ends with them (_restore_held),
        never the person's own Pause queue. Held by any job back (_restore_queue's own test): one waiting for its
        tailored resume isn't a task yet, and resuming would begin it, Submit for me and all, once its resume came."""
        if not self.paused:
            return
        taken = {job_id for job_id in self._restored_ids
                 if job_id in self.runs and self.runs[job_id].by == "autopilot"} if self.taken_may_go() else set()
        if taken:  # (autopilot's go on by themselves; the person's stay held, each by itself)
            self._restored_ids -= taken
            self.paused = self._restore_held = False
            self._hold_freed = True
            self._say_watches()
            self._wake.set()
            self._save_queue()
        elif self._restored_ids:
            self._restore_held = True
            self._save_queue()
        else:
            self.resume_queue()

    def clearable(self) -> list[int]:
        """The jobs Clear the queue takes out: each the desk never began, waiting its turn or held before its tab opens
        (for its tailored resume, its first cover letter's say, or a check that it may be begun elsewhere), none under
        way. A job begun (in this run of the desk, or before a restart) keeps its card, and a Submit the person pressed
        goes on."""
        return [job_id for job_id, run in self.runs.items()
                if not run.started and run.status in ("queued", "needs_you") and not run.submit_pressed
                and job_id not in self._slots and job_id not in self._driving]

    def clear_queue(self) -> list[int]:
        """The person's Clear the queue (the owner, Oct 24: 58 jobs back after a restart, and no way to empty the queue
        to search again but Carry on or a Skip on each): the jobs never begun (clearable) are taken out, never skipped,
        back in the openings as they were before Apply, to apply to again; before the person's OK on the first cover
        letter, their letters being written, or a first one waiting for their say, dropped. A pause that came only with
        a restart's jobs back ends with them; the person's own Pause queue stays. Which jobs went."""
        dropped = self.clearable()
        self._take_out(dropped)
        self._wake.set()
        self._save_queue()
        return dropped

    def _take_out(self, dropped: list[int]) -> None:
        """These jobs, never begun, taken out of the queue (clear_queue, autopilot_off)."""
        gone = set(dropped)
        self.tasks = deque(t for t in self.tasks if not (t[0] == "apply" and t[1] in gone))
        for job_id in dropped:
            # (after the person's OK a letter goes into the job's folder, kept for a later Apply: one they just said Use
            # it to among them)
            if not self.letters_approved and (task := self._letter_tasks.get(job_id)) is not None:
                task.cancel()
            if job_id in self._drafts() or self.runs[job_id].letter_text:
                self._drop_draft(job_id)
            self._let_go_mark(self.runs[job_id])
            del self.runs[job_id]
            for held in (self.pressed, self._first, self._restored_ids, self._behind):
                held.discard(job_id)
        # (the restart's jobs still held, as restored_notice counts them: none once some left by a Skip, I submitted it
        # or a Resume and the rest were cleared)
        if self._restore_held and not any(kind == "apply" and job_id in self._restored_ids
                                          for kind, job_id in self.tasks):
            self.paused = self._restore_held = False
        if dropped and self.letters and not self.letters_approved:
            self._letters_next()  # (the first letter, its job gone: the next job's)

    def restored_notice(self) -> str | None:
        """Said on the desk while jobs queued again after a restart (or picked up from a desk that has ended) wait for
        the person's Resume queue, with how many of them Submit for me sends once they're filled."""
        held = [job_id for kind, job_id in self.tasks if kind == "apply" and job_id in self._restored_ids]
        n = len(held)
        if not n:
            return None
        kept = f" (kept {self._restored_days} days ago)" if self._restored_days > QUEUE_STALE_DAYS else ""
        whose = (" the Job Desk before this one kept (it has ended)" if self._taken_over else
                 " from before the desk restarted")
        said = (f"{n} job{'s' if n != 1 else ''}{whose}{kept} {'are' if n != 1 else 'is'} back in the queue, "
                f"{'held' if self._taken_over or not self.paused else 'paused'}. Press Carry on with the queue.")
        sends = (sum(1 for job_id in held if self.runs[job_id].submit)
                 if self.auto_submit and not self.hold_submits else 0)
        if sends and n == 1:
            said += (" It goes in by Submit for me once it's filled, if nothing on it needs a look from you; turn "
                     "Submit for me off first if you'd rather check it.")
        elif sends:
            goes, filled, it = ("goes", "it's", "it") if sends == 1 else ("go", "they're", "them")
            said += (f" {sends} of them {goes} in by Submit for me once {filled} filled, if nothing on {it} needs a "
                     "look from you; turn Submit for me off first if you'd rather check each.")
        return said

    def held_jobs(self) -> list[int]:
        """The jobs in the queue that wait for the person's Carry on since a restart (the page counts them apart)."""
        return [task[1] for task in self.tasks if self._held_back(task)]

    def _pause_as_things_stand(self) -> None:
        """A pause only a restart made ends where a job of autopilot's can go (its own tries, queued again, among
        them), the person's held each by itself; and it comes back once only those are left."""
        if self.paused and self._restore_held:
            if any(kind == "apply" and self.runs[job_id].by == "autopilot" and job_id not in self._restored_ids
                   for kind, job_id in self.tasks):
                self._free_restart_hold()
                self._save_queue()
        elif (self._hold_freed and not self.paused and self.tasks and not self._slots
              and len(self.held_jobs()) == len(self.tasks)):
            self.paused = self._restore_held = True
            self._hold_freed = False
            self._save_queue()

    def _held_back(self, task: tuple[str, int]) -> bool:
        """A job queued again after a restart (or from a desk that has ended), waiting for the person's Resume queue."""
        return task[0] == "apply" and task[1] in self._restored_ids and task[1] not in self.pressed

    def tailoring_on(self) -> bool:
        """Whether a job waits for a resume written for it: the person's "Tailor my resume" on, and Claude there to
        write one. A desk run on its own never holds a job for a resume, whatever desk.json says (the design's C7)."""
        return self.tailor and not self.standalone

    def set_tailor(self, on: bool) -> None:
        self.tailor = on
        self._release_tailoring()

    def set_standalone(self, on: bool) -> None:
        self.standalone = on
        self._release_tailoring()

    def _release_tailoring(self) -> None:
        """With tailoring off now, each job waiting for a resume goes on: nothing to wait for any more."""
        if self.tailoring_on():
            return
        for run in self.tailoring():
            with contextlib.suppress(KeyError, ValueError):
                self.enqueue(run.job_id, submit=run.submit)

    def use_usual_resume(self, job_id: int) -> Run:
        """Go ahead with this job without a tailored resume."""
        self.refuse_while_updating()
        run = self.runs[job_id]
        run.usual_resume = True
        return self.enqueue(job_id, submit=run.submit, front=True)

    def apply_anyway(self, job_id: int) -> Run:
        """The person's Apply anyway on a job that may be one they began or applied to on another site
        (_maybe_done_elsewhere): it isn't, for this job only (the other is still asked about), and it goes on now."""
        self.refuse_while_updating()
        run = self.runs.get(job_id)
        if run is None or run.status != "needs_you" or run.need != "maybe_duplicate":
            raise ValueError("That job isn't waiting on that question any more.")
        # (only the jobs its card named: one begun since, which the card didn't name, is asked about on its own card)
        self.srv.tracker().clear_maybe_same(job_id, run.maybe_shown)
        self._log(run, "Apply anyway: you said it isn't the job begun or applied to on the other site")
        run = self.enqueue(job_id, submit=run.submit, front=True)
        self.go_on_for(run)
        self.pressed.add(job_id)  # (the person's own press: it goes even while the queue is paused)
        return run

    def retry_now(self, job_id: int) -> Run:
        """The person's Try now on a job waiting to be tried again by itself after the site's error (_retry_later): it
        goes now, opened afresh, as the one try (even while the queue is paused: their own press)."""
        self.refuse_while_updating()
        run = self.runs.get(job_id)
        if run is None or run.status != "needs_you" or not (run.retry_at or run.retry_on_start or run.site_gave_up):
            raise ValueError("That job isn't waiting to be tried again any more.")
        if not self._retry(run, "person"):
            raise ValueError(f"{run.title or 'That job'} can't be tried again now: {run.reason}")
        self.go_on_for(run)
        self.pressed.add(job_id)
        return run

    def tailoring(self) -> list[Run]:
        """The jobs waiting for a resume written for them."""
        return [r for r in self.runs.values() if r.status == "needs_you" and r.need == "tailor"]

    def _resume_tailored(self) -> None:
        """Carry on with each waiting job whose tailored resume is now in its folder."""
        for run in self.tailoring():
            job = self.srv.tracker().get(run.job_id, with_description=False)
            if job and tailored_ready(job):
                with contextlib.suppress(KeyError, ValueError):
                    self.enqueue(run.job_id, submit=run.submit)

    def later(self, job_id: int) -> Run:
        """Stop holding the queue for this job. It stays paused until resumed, or until its tab
        is past the pause (then the desk carries on with it between jobs)."""
        run = self.runs[job_id]
        run.left = run.left or run.blocking
        run.blocking = False
        self._wake.set()
        return run

    def set_learn_from_me(self, on: bool) -> None:
        """Learn from my presses, turned on or off (desk.json). Off, nothing more is heard, kept or used; what's kept
        is left as it is."""
        self.learn_from_me = on

    def set_suggest_similar(self, on: bool) -> None:
        """Suggested answers, turned on or off (desk.json). Off, no question's words go to a model from now on: a call
        under way is called off, and the offers on the cards are gone."""
        self.suggest_similar = on
        if not on:
            for job_id in list(self._similar_tasks):
                self._end_similar(job_id)
            for run in self.runs.values():
                self._drop_similar(run)

    def _similar_on(self) -> bool:
        """May a model be asked about a stop's questions? Their setting, never in practice mode (submit_mode: dry_run,
        or its hard switch JOB_APPLY_NEVER_SUBMIT=1) nor the live check's test identity: _learning_on's test, with a
        switch of its own. (With no model to ask, similar.suggest asks nothing: it looks for one only when there is a
        question to ask about.)"""
        if not self.suggest_similar or config.never_submit():
            return False
        try:
            settings = config.Profile.load().settings
        except Exception:  # (a profile that doesn't read: nothing asked)
            return False
        return not settings.dry_run and not settings.test_identity

    def _suggest_soon(self, run: Run, need: str) -> None:
        """A new stop: the last one's task ended, and at a stop with questions one background task asks the model
        (similar.suggest). Nothing waits for it: the card is up as it is, and an offer that comes marks its question."""
        self._end_similar(run.job_id)
        if run.similar:
            run.similar = {}
        if need != "questions" or not self.suggest_similar or not self._similar_on():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._similar_tasks[run.job_id] = loop.create_task(self._suggest_for(run, run.questions))

    def _end_similar(self, job_id: int) -> None:
        task = self._similar_tasks.pop(job_id, None)
        if task is not None and not task.done():
            task.cancel()

    @staticmethod
    def _drop_similar(run: Run) -> None:
        """A stop's offers gone (it ended, or the switch was turned off), and their marks on its card."""
        if run.similar:
            run.similar = {}
            for q in run.questions:
                q.pop("similar", None)

    def _employers(self) -> list[str]:
        """Every employer the tracker's jobs name (for suggested answers: an earlier question naming one isn't sent)."""
        return self.srv.tracker().companies()

    async def _suggest_for(self, run: Run, questions: list[dict[str, Any]]) -> None:
        stop = repr(run.paused_at)  # (the stop the offers are for: Desk.answer takes one only while it's still up)
        try:
            kept = self._similar_kept.setdefault(run.job_id, {})
            offers = await similar.suggest(questions, run.company, run.title, self._employers, kept)
            # (only at the stop it was asked for: an answer, a skip or a later stop has ended it)
            if not offers or run.status != "needs_you" or run.need != "questions" or run.questions is not questions \
                    or repr(run.paused_at) != stop or not self.suggest_similar:
                return
            run.similar = {k: {"earlier": o.earlier, "answer": o.answer, "match": o.match, "stop": stop}
                           for k, o in offers.items()}
            for q in questions:
                if question_key(q.get("label") or "") in run.similar:
                    q["similar"] = True
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).debug("suggested answers: failed", exc_info=False)

    def _learning_on(self) -> bool:
        """May the desk hear, keep and make again the person's presses? Their setting, and never in practice mode
        (submit_mode: dry_run, or JOB_APPLY_NEVER_SUBMIT=1: the live check and its test identity too): nothing there
        is theirs, and a press made again there could send what practice mode never sends."""
        if not self.learn_from_me or config.never_submit():
            return False
        try:
            settings = config.Profile.load().settings
        except Exception:  # (a profile that doesn't read: nothing learned or used)
            return False
        return not settings.dry_run and not settings.test_identity

    def _corrections_on(self) -> bool:
        """May the desk read the boxes of a stopped page, to offer to remember a fix the person made there? Never in
        practice mode (submit_mode: dry_run, or JOB_APPLY_NEVER_SUBMIT=1) nor for the live check's test identity: as
        _learning_on, without the switch."""
        if config.never_submit():
            return False
        try:
            settings = config.Profile.load().settings
        except Exception:  # (a profile that doesn't read: nothing offered)
            return False
        return not settings.dry_run and not settings.test_identity

    @staticmethod
    def _correctable(data: dict[str, Any]) -> dict[str, dict[str, str]] | None:
        """The boxes of a page that a fix may be read from, by placed_key, or None for a page with a password box (an
        account form: nothing is kept) or no box."""
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        if any(f.get("kind") == "password" for f in fields):
            return None
        boxes: dict[str, dict[str, str]] = {}
        for f in fields:
            if f.get("kind") not in _CORRECTED_KINDS or f.get("hidden") or f.get("disabled"):
                continue
            value = f.get("value")
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v) for v in value)
            boxes[placed_key(f)] = {"id": str(f.get("id")), "label": str(f.get("label") or ""),
                                    "section": str(f.get("section") or ""), "sublabel": str(f.get("sublabel") or ""),
                                    "kind": str(f.get("kind")), "value": "" if value is None else str(value)}
        return boxes

    @tally.timed("save")
    async def _keep_stop_boxes(self, run: Run) -> None:
        """A CORRECTABLE stop's page, its boxes as the desk left them, to see at Carry on what the person changed in the
        browser (Applier.corrections); and, from now on, which boxes the person changes there by hand (Browser's
        mark_touches, set after the desk's last act at the stop: its own typing is never heard), with how often the
        tools had taken the tab then (Browser.acts). Never longer than CORRECTIONS_WAIT. Whatever goes wrong: nothing
        kept, the stop as it is."""
        run.stop_boxes = run.left_page = None
        await self._drop_mark(run)  # (an earlier stop's, if any: the pass is over, whatever it ended in)
        try:
            heard = run.status == "needs_you" and run.code in HEARD or run.status == "ready" and bool(run.look_at)
            run.cards_open = heard or run.status in ("needs_you", "ready") and run.seen_form
            if not heard or run.page is None or self.srv.browser.lost(run.page):
                return
            if not self._corrections_on():  # (nothing kept nor offered: only whether they were at its job cards)
                await _bounded(self.srv.browser.mark_touches(run.page), CORRECTIONS_WAIT)
                return
            await _bounded(self._keep_boxes(run, run.page), CORRECTIONS_WAIT)
        except asyncio.CancelledError:
            run.stop_boxes = run.left_page = None
            raise
        except Exception:
            run.stop_boxes = run.left_page = None

    async def _keep_boxes(self, run: Run, tab: Any) -> None:
        browser = self.srv.browser
        data, _ = await browser.peek(tab)
        data = _rowed(data)
        boxes = self._correctable(data)
        if boxes is None:
            return
        if not await browser.mark_touches(tab):  # (in a world of the desk's own, out of the page's reach)
            return
        browser.files_listed(tab, data.get("fields") or [], data.get("errors") or [])
        shown = {str(f.get("id")): f.get("value") for f in data.get("fields") or [] if isinstance(f, dict)}
        asks = {str(f.get("id")): _asks(f) for f in data.get("fields") or [] if isinstance(f, dict)}
        run.left_page = {"boxes": {place: shown.get(fid) for fid, place in _places_of(run, data).items()},
                         "asks": {place: asks.get(fid) for fid, place in _places_of(run, data).items()},
                         "acts": browser.acts(tab)}
        if run.status != "needs_you" or run.code not in CORRECTABLE:
            return
        run.stop_boxes = {"url": _bare(str(data.get("url") or "")),
                          "headings": tuple(str(h) for h in data.get("headings") or []), "boxes": boxes,
                          "acts": browser.acts(tab)}

    async def hear(self, job_id: int) -> None:
        """At the person's Carry on, answer or Submit, before the pass starts: what they put in the application's boxes
        themselves since the stop, in the desk's browser, is theirs for the look over it (LookedOver.by_hand). A box
        that shows another answer than the stop left there, or than the desk left on that page of it, where they have
        pressed or typed in the tab (or gone to another page) and no tool has taken it since. Told so from the page
        alone, it's never enough for a consent, nor for another answer than their profile's: only for one that would
        be nobody's. In practice mode, where none of that is read, only a file they put in is heard, for the desk's own
        never to go in over it. Never longer than CORRECTIONS_WAIT; whatever goes wrong, nothing is heard."""
        run = self.runs.get(job_id)
        if run is None or run.page is None or run.status not in ("needs_you", "ready") \
                or self.srv.browser.lost(run.page):
            return
        try:
            if run.left_page is not None:
                await _bounded(self._heard(run, run.page, run.left_page), CORRECTIONS_WAIT)
            elif self.srv.browser.marked(run.page):  # (before the listening is let go: _drop_mark)
                await _bounded(self._files_only(run.page), CORRECTIONS_WAIT)
        except asyncio.CancelledError:
            raise
        except _Hung:
            run.stop_boxes = None  # (a tab that hangs isn't waited on again for an offer: Applier.corrections)
        except Exception:
            logging.getLogger(__name__).debug("what the person put in by hand wasn't read", exc_info=False)

    async def _files_only(self, tab: Any) -> None:
        data, _ = await self.srv.browser.peek(tab)
        await self.srv.browser.their_files(tab, data.get("fields") or [], data.get("errors") or [])

    async def _heard(self, run: Run, tab: Any, left: dict[str, Any]) -> None:
        browser, over = self.srv.browser, run.went_in.over
        if browser.acts(tab) != left["acts"] or await browser.acted(tab) is False:
            return
        data, _ = await browser.peek(tab)
        data = _rowed(data)
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        if any(f.get("kind") == "password" for f in fields) or browser.acts(tab) != left["acts"]:
            return
        # (a resume they added under its heading is that box's value now)
        await browser.their_files(tab, fields, data.get("errors") or [])
        places = _places_of(run, data)
        for f in fields:
            place = places.get(str(f.get("id")), "")
            before = over.left(place)
            if place in left["boxes"]:
                was, asked = left["boxes"][place], left["asks"].get(place)
            elif before is not None:
                was, asked = before.value, before.label
            else:
                continue
            # (never a next step's box, drawn in the same element: what it holds is the site's)
            if _asks_the_same(asked, f) and not is_empty_value(f.get("value")) and f.get("value") != was:
                over.by_hand(place, f, sure=False, was=was)

    async def corrections(self, job_id: int) -> None:
        """At Carry on, before the pass starts: the boxes the person changed by hand in the desk's browser on the page
        the job stopped on, offered to remember (Run.remember_offers) where the rules allow it (_fix_offer), at most
        CORRECTIONS_MOST; an earlier stop's offers still unanswered give way to this one's. Never longer than
        CORRECTIONS_WAIT, and writes nothing. Whatever goes wrong (a tab that hangs, the browser held by another job):
        no offer, and the job carries on as it does."""
        run = self.runs.get(job_id)
        self._correcting.add(job_id)  # (their own Carry on: _pick_up_left leaves the job to it)
        try:
            if run is None or run.stop_boxes is None or run.page is None or not self._corrections_on() \
                    or run.status != "needs_you" or self.srv.browser.lost(run.page):
                return
            offers = await _bounded(self._offers(run, run.page, run.stop_boxes), CORRECTIONS_WAIT)
            if offers:
                for o in offers:
                    run.offer_n += 1
                    o["id"] = run.offer_n
                run.remember_offers = offers  # (an earlier stop's unanswered ones give way)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).debug("remembering a fix: no offer", exc_info=False)
        finally:
            try:
                if run is not None:  # (read once: its DevTools session let go, cancelled or not)
                    run.stop_boxes = None
                    await self._drop_mark(run)
            finally:
                self._correcting.discard(job_id)

    async def _drop_mark(self, run: Run) -> None:
        """The job's tab no longer listened to for the person's own changes (Browser.unmark): its DevTools session let
        go, once it's known whether they were at its job cards (Run.cards_by_hand). Never raises."""
        if run.page is not None:
            with contextlib.suppress(Exception):
                try:
                    if run.cards_open and self.srv.browser.marked(run.page):
                        run.cards_by_hand = await self.srv.browser.at_job_cards(run.page) or run.cards_by_hand
                        run.cards_open = False
                finally:
                    await asyncio.shield(self.srv.browser.unmark(run.page))

    def _let_go_mark(self, run: Run | None) -> None:
        """_drop_mark from code that can't wait (a job removed, or marked as sent): begun on the desk's loop, if one
        runs."""
        if run is None or run.page is None or not self.srv.browser.marked(run.page):
            return
        try:
            task = asyncio.get_running_loop().create_task(self._drop_mark(run))
        except RuntimeError:  # (no loop: nothing to let go from here; the tab's close lets it go)
            return
        self._letting_go.add(task)
        task.add_done_callback(self._letting_go.discard)

    async def _offers(self, run: Run, tab: Any, kept: dict[str, Any]) -> list[dict[str, Any]]:
        """corrections' offers, without their ids: the boxes the person changed by hand (heard by the page's mark, the
        tools not having taken the tab since) whose value differs from the one the stop left."""
        browser = self.srv.browser
        if browser.acts(tab) != kept.get("acts"):
            return []  # (the desk's or Claude's tools took the tab since: a change may be theirs)
        data, _ = await browser.peek(tab)
        data = _rowed(data)
        now = self._correctable(data)
        if now is None or _bare(str(data.get("url") or "")) != kept["url"] \
                or tuple(str(h) for h in data.get("headings") or []) != kept["headings"]:
            return []
        touched = await browser.touched(tab)
        if not touched or browser.acts(tab) != kept.get("acts"):
            return []  # (no mark: the page was loaded again; or nothing changed by the person's own hand)
        # (theirs, for the look over the application before the desk sends it: pipeline_sending)
        places = _places_of(run, data)
        for f in data.get("fields") or []:
            if isinstance(f, dict) and str(f.get("id")) in touched:
                place = places[str(f["id"])]
                run.went_in.over.by_hand(place, f, sure=True, was=((run.left_page or {}).get("boxes") or {}).get(place))
        prof = config.Profile.load()
        job = {"company": run.company, "title": run.title, "url": run.url}
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        headings = [str(h) for h in data.get("headings") or []]
        offers: list[dict[str, Any]] = []
        for f in fields:
            if len(offers) >= CORRECTIONS_MOST:
                break
            key = placed_key(f)
            before, after = kept["boxes"].get(key), now.get(key)
            if before is None or after is None or before["id"] != after["id"] or before["label"] != after["label"] \
                    or after["id"] not in touched:
                continue
            value = after["value"].strip()
            if not value or len(value) > 200 or norm(value) == norm(before["value"]):
                continue
            label = after["label"].strip()
            if not label or any(o["label"] == label for o in offers):
                continue
            said = self._fix_offer(label, f, fields, prof, job, value, run.company, headings)
            if said is not None:
                offers.append({"label": label, "value": value, **said})
        return offers

    @staticmethod
    def _may_remember_fix(label: str, box: dict[str, Any], fields: list[dict[str, Any]], prof: Any,
                          job: dict[str, Any], value: str, company: str, headings: Iterable[str] = ()) -> bool:
        """May the fix of this box be offered to be remembered? (_fix_offer)"""
        return Applier._fix_offer(label, box, fields, prof, job, value, company, headings) is not None

    @staticmethod
    def _fix_offer(label: str, box: dict[str, Any], fields: list[dict[str, Any]], prof: Any, job: dict[str, Any],
                   value: str, company: str, headings: Iterable[str] = ()) -> dict[str, Any] | None:
        """The offer to remember the person's fix of this box ({} or {"old": the remembered answer it would replace}),
        or None for none. Offered only when ALL hold (when in doubt, none: a missed offer costs one more answer later,
        a wrong one puts an ID, a signature or a false answer on other employers' forms):
        - a question of one of FIX_OFFERED's ordinary kinds, or the question bank's (_fix_kind);
        - a question whose answer the desk would carry between employers, by the Questions sheet's own tests
          (similar.sheet_key and similar.may_ask: never an ID, a follow-up, one job's or one employer's question, a
          consent or notice, a security question, self-identification, pay, a criminal record or background check, a
          citizenship status, nor one whose words or answer hold the person's or the job's details);
        - a choice (a list, radio buttons) whose value is one of its own choices as read, or, typed in a one-line box,
          a count (a whole number of three figures at most) to a question that asks one ("how many", "years of");
        - its label of two words or more and 8 letters or more, none of _FIX_LABEL_NEVER's (a number that tells a
          person or an account, an identifier, a code or PIN, a name or initials, a visa, residence, authorization,
          export or citizenship status, a birth, where the person lives or is reached, another person's details,
          banking, pay, education, a job's block); not under a section, sub-label or heading of _FIX_PLACE_NEVER's;
        - nothing the desk never does for the person, no consent, no ID (autofill's tests too), no label two boxes
          share, nothing the profile's own rules answer or name a rule for (without any remembered answer); a
          remembered answer, not an ID nor one employer's, is replaced ("old"); and an answer that doesn't name this
          employer."""
        kind = str(box.get("kind") or "")
        if kind in _CORRECTED_CHOICES:
            choices = similar.choices_of(box)
            if not any(similar._own(c) == similar._own(value) for c in choices):
                return None
            asked = box
        elif kind == "text":
            # (a typed answer only as a count: a whole number of three figures at most, to a question that asks one;
            # never words, which may hold anything of the person's)
            if not _FIX_COUNT_VALUE.fullmatch(value) or not _FIX_COUNT_ASKED.search(label):
                return None
            asked = {**box, "options": [value]}  # (may_ask's tests of a choice's words, on what they typed)
        else:
            return None
        letters = re.findall(r"[^\W\d_]", label)
        if len(re.findall(r"[^\W\d_]+", label)) < 2 or len(letters) < 8:
            return None
        if _fix_kind(label, value) is None:
            return None  # (not one of the ordinary kinds of question offered: FIX_OFFERED)
        if _FIX_LABEL_NEVER.search(label) or _FIX_LABEL_NEVER.search(str(box.get("sublabel") or "")) \
                or _FIX_DATE.search(value):
            return None
        places = [str(box.get("section") or ""), str(box.get("sublabel") or ""), *[str(h) for h in headings]]
        if any(_FIX_PLACE_NEVER.search(p) for p in places) or autofill.another_persons(places[0]):
            return None
        if similar.sheet_key(box, company) is None or not similar.may_ask(asked, company):
            return None
        if _never_for_them(label) is not None or similar._consent(label) or similar.sensitive(label) \
                or similar._security(label) or autofill._asks_an_id(label) or autofill.asks_citizenship_status(label):
            return None
        if autofill.employer_id_box(box, job, prof):
            return None
        if sum(1 for f in fields if question_key(f.get("label") or "") == question_key(label)) > 1:
            return None
        # (the profile's own rules, with no remembered answer: any answer, or a rule of its for the box, and the fix
        # belongs in the profile; the person's home city typed over the profile's says nothing to keep)
        own = config.Profile({k: v for k, v in (getattr(prof, "data", None) or {}).items() if k != "answers"})
        if resolve_field(box, own, job) is not None:
            return None
        # (and asked as a plain box, its choices aside: a profile that says No to relocating, asked a list holding only
        # Yes, still has a value this label is about)
        plain = {k: v for k, v in box.items() if k not in ("options", "value")}
        if resolve_field({**plain, "kind": "text"}, own, job) is not None:
            return None
        said: dict[str, Any] = {}
        ans = resolve_field(box, prof, job)
        if ans is not None:
            if not ans.rule.startswith("answers["):
                return None  # (the profile's own: the fix belongs there)
            old = Applier._remembered_answer(ans.rule[len("answers["):-1])
            if old is None or similar._own(old) == similar._own(value):
                return None  # (an ID, one employer's, or the same answer)
            said["old"] = old
        return said if autofill.answer_to_remember(label, value, company) is not None else None

    @staticmethod
    def _remembered_answer(match: str) -> str | None:
        """The remembered answer kept with this pattern, as the card may show it, or None where any kept with it is an
        ID (the Your answers page hides it until Show), is kept for one employer alone, or isn't one answer in words."""
        try:
            entries = config._answers_file().get("answers")
        except Exception:
            return None
        found = [a for a in entries if isinstance(a, dict) and a.get("match") == match] \
            if isinstance(entries, list) else []
        if not found or any(str(a.get("at") or "").strip() or config._private(a) for a in found):
            return None
        answer = found[0].get("answer")
        return answer.strip() if isinstance(answer, str) and answer.strip() else None

    def set_dont_wait(self, on: bool) -> None:
        """Don't wait for me, turned on or off. On, a job holding the queue for the person now lets go of it (Later),
        but one whose emailed code the desk is reading itself: that one once its code is in, or no longer looked for
        (_tick)."""
        self.dont_wait = on
        if on:
            for run in [r for r in self.runs.values() if r.blocking and not self._desk_reads_code(r)]:
                self.later(run.job_id)
        self._wake.set()

    def _dont_wait(self, run: Run) -> bool:
        """Does this job's sign-in or code leave the queue going? With "Don't wait for me", and always for autopilot's:
        a taken job never holds the others."""
        return self.dont_wait or run.by == "autopilot"

    def mark_applied(self, job_id: int) -> None:
        """The person (or Claude) says this job is applied to: it leaves the queue, and any
        hold on the queue for it ends. The tracker already says so."""
        self._cancel(job_id)
        _forget_draft_changes(self.srv, job_id)  # (gone in: a draft's changes kept for it go)
        run = self.runs.get(job_id)
        if run is not None:
            run.fresh_retry = ""  # (nor tried again after a site's error: it's in)
            was = run.status
            run.status, run.need, run.blocking, run.reason = "submitted", "", False, "Marked as applied."
            self._let_go_mark(run)  # (no Carry on now: the person's changes are no longer listened for)
            run.left = run.submit_unsent = run.left_at_restart = False
            # (one the desk sent stays its own, as does one its press may have sent: no confirmation came)
            run.marked = run.marked or was != "submitted" and not run.pressed_before
            if was != "submitted" and job_id not in self._slots:  # (one under way: its pass's line says it)
                self._note_history(run, "marked_applied" if run.marked else "submitted")
            self._wake.set()
        self._letter_dropped(job_id)  # (its cover letter being written, or its first one's card: dropped)
        self._save_queue()

    async def skip(self, job_id: int, closed: str = "", elsewhere: str = "", let_go: bool = False) -> Run:
        """The person's Skip, or, with `closed` (what the site says, in its words), the desk's own Skip of a job whose
        posting has closed (issue #112, note 39: nothing about it needs the person), or, with `elsewhere`, one the
        person turned down where this desk didn't hear it (_says_no), or, with `let_go`, one of autopilot's left too
        long (let_go_one). Undo puts any of them back."""
        job = self.srv.tracker().get(job_id, with_description=False)
        if job is None:
            raise KeyError(f"No job with id {job_id}")  # a stale page: no entry is made for it
        run = self.runs.get(job_id)
        was = run.status if run else ""
        if run is None or run.status != "skipped":  # (a second Skip keeps where it was before the first)
            place = next((i for i, task in enumerate(self.tasks) if task == ("apply", job_id)), None)
            self._before_skip[job_id] = (run.status if run else "", place)
        run = run or Run(job_id)
        self.runs[job_id] = run
        self._cancel(job_id)
        run.fresh_retry = ""  # (a try after the site's error, queued: gone with it)
        run.status, run.need, run.blocking, run.reason = "skipped", "", False, "Skipped. Undo puts it back."
        run.closed_skipped, run.let_go = bool(closed), let_go
        if let_go:
            run.reason = LET_GO_SAYS
        elif closed:
            run.reason = f"Skipped: posting closed. {closed} Undo puts it back."
        elif elsewhere == "not_interested":
            run.reason = "Skipped: it was marked Not interested. Undo puts it back."
        run.account_answers = {}  # (an account form's answers from its card, for that form alone: never kept)
        run.submit_unsent = run.left_at_restart = False
        self._log(run, LET_GO if let_go else f"skipped by itself: posting closed ({closed})" if closed else "skipped")
        self._letter_dropped(job_id)  # (its cover letter being written, or its first one's card: dropped)
        if job.get("status") != "skipped":  # (skipped by Claude: its history says so already)
            self.srv.tracker().update(job_id, status="skipped", note="skipped by the Job Desk: posting closed" if closed
                                      else LET_GO if let_go else
                                      "marked Not interested" if elsewhere else "skipped in the Job Desk")
        if closed and run.by == "autopilot" and not run.started:
            self.srv.tracker().untake(job_id)  # (gone before it was opened: no place of the day's or the week's used)
        # (a job on the desk, not under way: one under way has its pass's line, which says it)
        if was not in ("", "skipped") and job_id not in self._slots:
            self._note_history(run, "skipped")
        self._save_queue()
        await self._drop_mark(run)
        await self._close_job_tabs(run)
        # run.page stays, closed: put back by Undo, the job opens again in a new tab, and says why it starts over
        return run

    def attended(self, job_id: int) -> None:
        """The person pressed something on this job's card: its days waiting for them start again (let_go_one). Kept
        with the queue."""
        run = self.runs.get(job_id)
        if run is not None and run.by == "autopilot":
            run.idle_since = self.clock()
            self._save_queue()

    async def let_go_one(self, days: int = QUEUE_STALE_DAYS) -> int | None:
        """One job autopilot took that has waited for the person `days` days with no press of theirs is let go, as
        Skip lets one go (its tab closed, off the queue), with a line in its history saying why; its number, or None.
        It is not marked Not interested, stays one autopilot had (never taken again), and Put it back restores it.
        Only one the desk is surely not waiting on the person to settle (_may_let_go): never the person's own job,
        nor one that may have gone in, nor one whose tab isn't just as the desk left it (_as_left): the person may have
        worked there, even sent it. Never while a round is on or the person is at the desk's page. The days are counted
        by the desk's clock from the first look that found it waiting, and again from each press."""
        def busy() -> bool:
            return self._in_round() or (self._last_touch is not None
                                        and time.time() - self._last_touch < LET_GO_QUIET)

        if busy():
            return None
        now, changed, gone = self.clock(), False, None
        for run in list(self.runs.values()):
            if not self._may_let_go(run):
                continue
            moved = run.active_at > max(run.paused_at, run.idle_seen)  # (someone at work in its tab)
            if moved:
                run.idle_seen = run.active_at
            # (a time ahead of the clock was made by a wrong one: counted from now)
            if moved or run.idle_since <= 0 or run.idle_since > now:
                run.idle_since, changed = now, True
                continue
            if now - run.idle_since >= days * 86400:
                since = run.idle_since
                if not await self._as_left(run):
                    run.left_mark, run.left_tabs = (), []  # (kept from here on, until a pass leaves its tab again)
                    continue
                if busy() or run.idle_since != since or not self._may_let_go(run):  # (pressed on as its tab was read)
                    continue
                gone = run.job_id
                await self.skip(run.job_id, let_go=True)
                break
        if changed:
            self._save_queue()
        return gone

    async def _as_left(self, run: Run) -> bool:
        """Is nothing changed in this job's tab since the desk's pass there ended (its address, boxes and all its words,
        no tab opened from it or on its site, and nothing sent from it)? What the person did there, a Submit of their
        own too, isn't heard at every stop, and a page may show nothing of it, so a tab that has changed in any way or
        sent anything, was closed, went with a restart or can't be read says no. A bot check still standing may be
        drawn anew, but what was sent or opened beside it counts the same. One never opened has no tab."""
        if run.page is None and not run.started and not run.left_at_restart:
            return True
        if not run.left_mark:
            return False
        why = await self._touched_since_stop(run, run.left_mark, run.left_tabs)
        if why == _BOT_CHECK_SHOWN and run.need == "bot_check":
            why = self._tab_opened(run, run.left_tabs)
        return not why and not self._may_be_sent_since(run, run.left_at)

    def _may_be_sent_since(self, run: Run, at: float) -> bool:
        """Did this job's tab, or any that isn't another job's (one the person opened, wherever it stands now), send
        something since `at`, or was a tab opened from it closed since? Its site had an answer to it, or may have."""
        browser = self.srv.browser
        if run.page is None:
            return False  # (never opened)
        if browser.sent_beside(run.page, at) or getattr(run.page, "_ja_child_closed", 0.0) >= at:
            return True
        return bool(sent_since(run.page, at)) or any(
            sent_since(tab, at) for tab in run.page.context.pages if not self._anothers_tab(run, tab))

    def _anothers_tab(self, run: Run, tab: Any) -> bool:
        """Is a tab another job's, the desk's own for it or one opened from there (jobs filled at once)?"""
        browser = self.srv.browser
        others = [t for r in self.runs.values() if r is not run for t in [r.page, *r.opened_tabs] if t is not None]
        return any(t in others or browser.tab_jobs.get(t, run.job_id) != run.job_id for t in browser.lineage(tab))

    @tally.timed("save")
    async def _mark_as_left(self, run: Run) -> None:
        """Its tab as the pass just ended leaves it (_as_left): autopilot's job that now waits for the person."""
        run.left_mark, run.left_tabs, run.left_at = (), [], time.monotonic()
        if run.by != "autopilot" or run.status not in ("needs_you", "ready") or run.page is None:
            return
        with contextlib.suppress(Exception):  # (one that can't be read is never let go)
            run.left_mark = _stop_mark(*await self.srv.browser.peek(run.page, LEFT_CHARS))
            run.left_tabs = [t for t in run.page.context.pages if not t.is_closed()]

    def _may_let_go(self, run: Run) -> bool:
        """Is this a job let_go_one may let go once its days are up: autopilot's, waiting for the person (not for the
        desk's own next try, nor for Claude's resume), with no pass of it under way or queued, no sign anywhere that
        a press may have sent it, and not one the person turned down or applied to already. Whatever can't be read
        keeps it."""
        if (run.by != "autopilot" or run.status not in ("needs_you", "ready", "failed") or run.again_at or run.retry_at
                or run.retry_on_start or run.need == "tailor" or run.job_id in self._slots
                or run.job_id in self._driving or any(task[1] == run.job_id for task in self.tasks)):
            return False
        if (run.sending or run.submit_pressed or run.submit_unsent or run.pressed_before or run.maybe_sent
                or run.may_have_sent or run.maybe_in or run.seen_sent or run.looks_sent or run.thanked
                or run.filled_again == "step" or {run.need, run.code} & {"check_submit", "submit_failed"}
                or time.time() - run.active_at < RELEASE_IDLE + SLOW_POLL_SECONDS):
            return False
        try:
            t = self.srv.tracker()
            job = t.get(run.job_id, with_description=False)
            sends = [r for r in t.sends() if r["job_id"] == run.job_id]
            if job is None or any(r["state"] not in ("", "taken") or r["auto_state"] for r in sends):
                return False
            return not (self._press_recorded(job) or self._says_no(run.job_id))
        except (sqlite3.Error, OSError):
            return False

    def _says_no(self, job_id: int) -> str:
        """What the tracker says the person turned this job down by, wherever they said it (Claude's update_job, another
        open desk's page): "skipped", "not_interested", or "" for neither. "applied" where it's applied to since, or
        past that (_already_done's)."""
        t = self.srv.tracker()
        status = (t.get(job_id, with_description=False) or {}).get("status")
        if status == "skipped" or status in FINISHED:
            return "skipped" if status == "skipped" else "applied"
        return "not_interested" if t.marked_not_interested(job_id=job_id, listed=self.listed()) is not None else ""

    async def _turned_down(self, run: Run) -> bool:
        """The person turned this job down since it was queued, or applied to it, where this desk didn't hear it
        (_says_no): it ends here as their Skip does, or as applied to. Asked as its turn comes, at each of its pages,
        and before the desk sends it by itself."""
        if run.status in ("skipped", "submitted"):
            return True
        try:
            said = self._says_no(run.job_id)
        except sqlite3.Error:  # (can't be read just now: asked again, and the desk sends nothing without it)
            return False
        if said == "applied":
            return self._already_done(run)
        if said:
            await self.skip(run.job_id, elsewhere=said)
        return bool(said)

    async def _close_job_tabs(self, run: Run) -> None:
        """Close a skipped job's tabs: its application tab, the tab that opened it, and any tab either opened (a
        sign-in window, a policy page). Never a tab another job still has."""
        browser = self.srv.browser
        # (a list: a tab is never hashed here, as a stand-in's can't be)
        others = [r.page for r in self.runs.values() if r.job_id != run.job_id and r.page is not None]
        tabs = browser.job_tabs(run.job_id, run.page, others)
        # and a tab the desk opened for it before that still shows the job's own place: its posting tab from before it
        # was opened again in a new tab (its tab closed, or gone on to another page). That tab alone, and only the
        # desk's own: one it gave up that went on elsewhere (the person's mail), what such a tab opened, and a tab
        # Claude opened for the job (it may have gone on to another posting on the same site) stay
        tabs += [t for t in run.opened_tabs if t not in tabs and t not in others and not t.is_closed()
                 and browser.tab_jobs.get(t, run.job_id) == run.job_id and self._own_place(run, t.url)]
        for tab in tabs:
            with contextlib.suppress(Exception):
                await tab.close()

    async def unskip(self, job_id: int) -> Run | None:
        """The person's Undo on a skipped job. The tracker gets back the status the job had before
        (its history keeps it), and the job goes back where it was: one the desk had begun goes back
        in the queue (at its place, if it was waiting there), opened again in a new tab when Skip
        closed its own; one it hadn't, back to the list, unselected. Its log, notes and answers stay.
        Undo never sends anything: the job goes back with Submit for me off for it (it stops at its
        review page for the person's Submit), and one sent or marked applied isn't queued again. A
        job that isn't skipped is left as it is."""
        tracker = self.srv.tracker()
        if tracker.get(job_id, with_description=False) is None:
            raise KeyError(f"No job with id {job_id}")
        run = self.runs.get(job_id)
        # Skipped while the worker was still on it (saving the page it paused on, or mid-step): its
        # step ends first, or it would carry on in the tab Skip closed
        deadline = time.monotonic() + UNSKIP_WAIT
        while run is not None and run.status == "skipped" and (job_id in self._driving or job_id in self._slots):
            if time.monotonic() > deadline:
                raise ValueError("That job is still stopping after its Skip. Press Undo again in a moment.")
            await asyncio.sleep(0.1)
        let_go = any(j["job_id"] == job_id for j in tracker.let_go(LET_GO))
        tracker.unskip(job_id, note="skip undone in the Job Desk")
        if (mark := tracker.marked_not_interested(job_id=job_id, listed=self.listed())) is not None:
            tracker.undo_not_interested(str(mark.get("url") or ""), job_id=job_id, listed=self.listed())
        if let_go:
            return self._put_back_let_go(job_id, run)
        before, place = self._before_skip.pop(job_id, (None, None))
        try:
            return self._put_back(job_id, run, before, place)
        finally:
            self._save_queue()

    def _put_back_let_go(self, job_id: int, was: Run | None) -> Run | None:
        """Put it back, on one let go: its card again, and nothing is filled until the person's Carry on on it, which
        fills it as after a restart: up to what may send it, for their own press."""
        self._before_skip.pop(job_id, None)
        job = self.srv.tracker().get(job_id, with_description=False) or {}
        run = was or Run(job_id)
        if job.get("status") in FINISHED:  # (marked applied since: never queued again)
            return was
        card = Run(job_id, job.get("title") or run.title, job.get("company") or run.company, status="needs_you",
                   need="restarted", code="restarted", reason=PUT_BACK_SAYS, by="autopilot", started=True,
                   left_at_restart=True, filled_again="restart", paused_at=time.time(), idle_since=self.clock())
        card.url, card.log = run.url, run.log
        self.runs[job_id] = card
        self._note_letter(card)
        self._log(card, "put back after it was let go")
        self._save_queue()
        return card

    def _put_back(self, job_id: int, run: Run | None, before: str | None, place: int | None) -> Run | None:
        """Undo's second half: the job back where it was before its Skip (unskip)."""
        if run is None or run.status != "skipped":
            return run
        if run.closed_skipped:  # (the desk's own Skip of a closed posting, undone: that posting is the person's now)
            run.closed_skipped, run.closed_undone = False, True
        if before == "":  # skipped before the desk began it
            self._let_go_mark(run)
            del self.runs[job_id]
            return None
        if self._already_done(run):  # marked applied (or past that): never queued again
            return run
        if before == "submitted":
            run.status, run.reason = "submitted", "Skip undone. It went in before, so it isn't applied to again."
            self._log(run, run.reason)
            return run
        self._log(run, "Skip undone: back in the queue")
        run.in_their_hands = run.in_their_hands or run.started  # (its tab was theirs before the Skip)
        run.first_wait = False  # (nor by a first one checked later: it stops at its review page)
        self.enqueue(job_id)  # (submit=False: Undo is no Submit)
        if place is not None:
            self._cancel(job_id)
            self.tasks.insert(min(place, len(self.tasks)), ("apply", job_id))
        return run

    async def focus(self, job_id: int) -> bool:
        run = self.runs.get(job_id)
        if run is None or run.page is None or self.srv.browser.lost(run.page):
            return False
        self._shown.add(job_id)  # (the person went to it: with a quiet browser, the one tab kept in front of new ones)
        await run.page.bring_to_front()
        return True

    def _cancel(self, job_id: int) -> None:
        if job_id in self.runs:  # (and its wait for a try by itself after the site's error: Skip, I submitted it,
            # Carry on and Try now end it. A try queued already goes on through a hold's own queueing again: a cover
            # letter's, a tailored resume's, a maybe-begun job's)
            self.runs[job_id].retry_at = 0.0
            # (and its last card's: the job goes on, or is left, and that card isn't its own any more)
            self.runs[job_id].retry_on_start = self.runs[job_id].site_gave_up = False
            self.runs[job_id].auto_trying = self.runs[job_id].turn_held = False
            self.runs[job_id].watch_for = None  # (and what its tab was watched for: Skip, Carry on, an answer)
            self.runs[job_id].carried_mark = None  # (and a carry on by itself's look to come: a press of theirs)
        if ("submit", job_id) in self.tasks and job_id in self.runs:
            self.runs[job_id].submit_pressed = False  # (the person's Submit, waiting its turn, is gone with its task)
        self.tasks = deque(t for t in self.tasks if t[1] != job_id)
        if self._similar_tasks:
            self._end_similar(job_id)  # (its stop ends: Carry on, an answer, Skip, Undo, Mark applied)
        if job_id in self.runs:
            self._drop_similar(self.runs[job_id])
        self.pressed.discard(job_id)  # (a press for a task that's gone isn't one for the next: the re-check of 0.3.196)
        self._first.discard(job_id)  # (and a solved check's place beside the others is that task's alone)

    def _go_on_without(self, run: Run, why: str) -> None:
        """Stop holding the queue for a job that waits on the person; it's still watched."""
        run.blocking, run.left = False, True
        run.reason += " (" + why + ": finish it in its tab and the desk carries on with it, or press Carry on)"
        self._log(run, why)
        self._wake.set()

    # ------------------------------- autopilot's job cut short, tried once more
    def _again_later(self, run: Run) -> None:
        """A taken job that failed with the browser closed or no answer in time, with no Submit pressed and nothing
        done by the person in its tab, goes to the back of the queue AGAIN_AFTER seconds on, once, held for the
        person's Submit. A second time, it stays failed."""
        if (run.status != "failed" or run.by != "autopilot" or run.tried_again or run.pressed_before or run.sending
                or run.submit_pressed or _persons_hands(run) or not self.taken_may_go()):
            return
        job = self.srv.tracker().get(run.job_id, with_description=False)
        if job is None or self._press_recorded(job):
            return
        run.again_at, run.tried_again = time.time() + AGAIN_AFTER, True
        run.reason = _TRY_AGAIN_SAID.sub("", run.reason).strip()
        run.reason += f"{_TRIES_AGAIN}{_when(run.again_at)}."
        self._log(run, "the desk tries this one once more by itself")

    def _again_due(self) -> None:
        """Each taken job whose one more try is due, back at the end of the queue."""
        for run in [r for r in self.runs.values() if r.again_at and r.again_at <= time.time()]:
            if run.status != "failed" or not self.taken_may_go():
                self._no_again(run)
                continue
            try:
                self.enqueue(run.job_id, submit=False)
            except (KeyError, ValueError):  # (marked applied, skipped or Not interested since)
                self._no_again(run)
                continue
            run.started, run.retry_held, run.held_why = True, True, "again"
            run.step_theirs = ()  # (their Submit of a step was for the one cut short)

    def _no_again(self, run: Run) -> None:
        """The one more try that won't come: its card no longer promises it, and says what to press."""
        run.again_at = 0.0
        if _TRIES_AGAIN in run.reason and run.status == "failed":
            run.reason = run.reason.split(_TRIES_AGAIN)[0] + " Press Try again to start this application again."
            run.updated = time.time()

    def autopilot_off(self) -> int:
        """Autopilot was turned off: what it queued and hasn't begun leaves the queue (back to the openings, as Clear
        the queue does, and free for it to take again), a job it was to fill again gets a card of its own, and no try
        of its own is still to come. How many left the queue. What the person pressed goes on."""
        def its(run: Run) -> bool:
            return (run.by == "autopilot" and run.job_id not in self.pressed and not run.submit_pressed
                    and run.job_id not in self._slots and run.job_id not in self._driving)

        gone = [j for j in self.clearable() if its(self.runs[j])]
        self._take_out(gone)
        for job_id in gone:
            self.srv.tracker().untake(job_id)
        for run in list(self.runs.values()):
            if its(run) and run.status == "queued" and run.started:
                self.tasks = deque(t for t in self.tasks if t[1] != run.job_id)
                run.status, run.need, run.code, run.paused_at = "needs_you", "restarted", "restarted", time.time()
                run.left_at_restart, run.blocking = True, False
                run.reason = "Autopilot is off, so the desk didn't fill this one again. Press Carry on to fill it."
                self._restored_ids.discard(run.job_id)
            elif run.by == "autopilot" and run.again_at:
                self._no_again(run)
        self._wake.set()
        self._save_queue()
        return len(gone)

    # ------------------------------------------ the site's errors, tried again
    @staticmethod
    def _site_error(run: Run, kind: str = "apply") -> bool:
        """Did this pass stop on the site's own passing trouble (SITE_ERRORS), on a card that asks nothing, with no
        Submit pressed for the job? Never a Submit's pass, a stop that says it's never tried again (Run.no_retry: a rate
        limit, a page read as a bot check), nor one that stopped on a step that may email the person (Run.email_step:
        a sign-in's, an account's, a reset's, an emailed code's page) or on the page right after one that asked for an
        email or a code, nor a job the person's hands were on (their Carry on, or the queue going on with it after they
        worked in its tab), nor one that a step's press may have sent (Run.maybe_in)."""
        return (kind != "submit" and run.status == "needs_you" and run.need == "stuck" and run.code in SITE_ERRORS
                and not run.questions and not run.pressed_before and not run.submit_pressed and not run.no_retry
                and not run.email_step and not run.hands_on and not run.in_their_hands
                and not run.maybe_in)

    def _retry_later(self, run: Run, kind: str) -> None:
        """A pass that stopped on the site's own passing trouble (_site_error): its job is tried again by itself
        (_next_try: _retry_after() seconds on, again _retry_later_wait() seconds after that, then _retry_next_day()
        seconds after that or as the desk next starts, whichever comes first: _retry_due, Applier.restore), its card
        saying when and that there's nothing to do (with Try now). After the last, or once another job at the same
        employer has had its last (Applier._refusing), the card says plainly that the site keeps refusing
        (_refused_says). Said with the stop, as the pass ends (nothing awaited between: the card never shows without
        it); its tab as it was then is looked at next (_mark_stop_tab). Any other end of a pass ends the count: the site
        let it through (or the stop is the person's, never the desk's to try again). A page that came with HTTP 403 or
        429 (REFUSED_STATUS) is never tried by itself, whatever it says."""
        presses, run.pass_presses = run.pass_presses, 0
        run.auto_trying = False  # (its try, if it was one, is over: its employer's next may take its turn)
        if (run.status == "needs_you" and run.need == "stuck" and run.code in SITE_ERRORS and kind != "submit"
                and (doc_status(run.page) == 429 or (run.pass_mono and limited_at(run.page) >= run.pass_mono))):
            # (the site limited how often it's asked, this pass: the card says so, whoever started the pass, in place
            # of "reload it", which gets the same)
            run.reason = _limited_says(run.reason)
        if (run.maybe_in and not run.maybe_theirs and kind != "submit" and run.status == "needs_you"
                and run.code in SITE_ERRORS and _MAY_BE_IN not in run.reason):
            # (a reload there may send it again: never the card's one word)
            run.reason += f" First check your email or the site: \u201c{_short(run.maybe_sent)}\u201d {_MAY_BE_IN}."
        if (self._site_error(run, kind) and (status := doc_status(run.page)) in REFUSED_STATUS):
            # (its page came as a refusal of the browser, whatever its words: a block or a limit, never tried by itself)
            run.no_retry = True
            self._log(run, f"the site's page came with HTTP {status}, so the desk won't try this job again by itself")
        elif self._site_error(run, kind) and run.pass_mono and limited_at(run.page) >= run.pass_mono:
            # (a call the page made to its own site came back 429 during the pass: a limit, never tried by itself)
            run.no_retry = True
            self._log(run, "the site answered the page with HTTP 429 (too many requests), so the desk won't try this "
                      "job again by itself")
        if not self._site_error(run, kind):
            run.site_gave_up = run.retry_on_start = False  # (a card of another stop: never the last card's buttons)
            if not (run.status == "needs_you" and run.code in SITE_ERRORS):
                # (past the step the site refused, or stopped for another reason: no refusal of the desk's any more)
                run.site_retries, run.refused_at, run.refused_depth, run.retry_stop = 0, 0.0, -1, ("", "")
            return
        run.seen_sent = False
        if _retry_after() <= 0:
            return
        if run.site_retries and not run.count_restarted and 0 <= run.refused_depth < presses:
            # (the try got further than the step the site refused before: that one let it through, so the tries so far
            # aren't refusals, and the count starts again here; once a job, and SITE_TRIES_MOST in all whatever happens)
            run.site_retries, run.refused_at, run.count_restarted = 0, 0.0, True
        run.refused_depth = max(run.refused_depth, presses) if run.site_retries else presses
        run.refused_at = run.refused_at or run.paused_at or time.time()
        run.retry_stop = (run.reason, run.code)
        employer = self._employer_key(run)
        elsewhere = bool(employer) and employer in self._refusing and run.site_retries < SITE_RETRIES
        nxt = None if elsewhere or run.auto_tries >= SITE_TRIES_MOST else _next_try(run.site_retries)
        who = _cap(_site(run, {}))
        again = " again" if run.site_retries else ""
        if nxt is None:
            run.site_gave_up = True
            run.reason = _refused_says(run, elsewhere)
            self._log(run, "the site refused this job again, so the desk won't try it again by itself")
            if employer and not elsewhere:
                self._employer_refused(employer, run)
            return
        if nxt == "start":
            run.retry_on_start = True
            if (later := _retry_next_day()) > 0:
                run.retry_at = time.time() + later
                run.reason = (f"{who} had an error{again}. Nothing to do: the desk tries once more by itself "
                              f"{_when(run.retry_at)}, or the next time it starts.")
                self._log(run, f"the site had an error; I'll try this job once more {_when(run.retry_at)}, or the "
                          "next time the desk starts")
                self._wake.set()
                return
            run.reason = (f"{who} had an error{again}. Nothing to do: the desk tries again by itself the next time it "
                          "starts.")
            self._log(run, "the site had an error; I'll try this job again the next time the desk starts")
            return
        run.retry_at = time.time() + float(nxt)
        at = _when(run.retry_at)
        run.reason = f"{who} had an error{again}. Nothing to do: the desk tries again by itself {at}."
        self._log(run, f"the site had an error; I'll try this job again {at}")
        self._wake.set()

    def _employer_key(self, run: Run) -> str:
        """A job's employer as the desk's tries by itself go by it (Applier._refusing, _employer_tried): its name, lower
        case; where it has none, its posting's site ("site:example.com"); "" where it has neither."""
        if name := (run.company or "").strip().lower():
            return name
        url = run.url
        if not url and self.srv is not None:
            with contextlib.suppress(Exception):
                url = str((self.srv.tracker().get(run.job_id, with_description=False) or {}).get("url") or "")
        return f"site:{site}" if (site := _site_of(url or "")) else ""

    def _employer_refused(self, employer: str, but: Run) -> None:
        """Every try by itself at a job of this employer's was refused (`but`'s, the last card's): its other jobs
        waiting on a try by itself get no more in this run of the desk, and say so now (_last_card_elsewhere)."""
        self._refusing.add(employer)
        for other in list(self.runs.values()):
            if (other is not but and self._employer_key(other) == employer and other.status == "needs_you"
                    and (other.retry_at or other.retry_on_start) and other.job_id not in self._slots):
                self._last_card_elsewhere(other)

    def _last_card_elsewhere(self, run: Run) -> None:
        """A job waiting on a try by itself at an employer whose site refused every try at another job: its last card
        instead, saying so (with its own count where it has had them all)."""
        run.retry_at, run.retry_on_start, run.auto_trying, run.fresh_retry = 0.0, False, False, ""
        run.site_gave_up = True
        run.reason = _refused_says(run, run.site_retries < SITE_RETRIES)
        self._log(run, "the site refused the desk on another job too, so the desk won't try this one again by itself")

    @tally.timed("save")
    async def _mark_stop_tab(self, run: Run) -> None:
        """Its tab as the stop left it (Run.retry_mark: its whole address, title, headings, boxes and words), and the
        tabs open then (Run.retry_tabs): a change since calls the try off. One that can't be read: no try by itself."""
        try:
            if run.page is None or self.srv.browser.lost(run.page):
                raise TabClosed("its tab is gone")
            data, text = await self.srv.browser.peek(run.page)
            run.retry_mark = _stop_mark(data, text)
            run.retry_tabs = [t for t in run.page.context.pages if not t.is_closed()]
        except Exception:
            self._leave_for_person(run, "its tab couldn't be read")

    async def _touched_since_stop(self, run: Run, mark: tuple | None = None, tabs: list[Any] | None = None) -> str:
        """Why a job stopped on the site's error is left for the person instead of tried again: its tab closed, on a
        page that says it went in, showing a bot check, or changed since the stop (another address, boxes filled in, or
        another page drawn: the person may have gone on there, even sent it); or a tab opened since from its tab or on
        its site (they may be applying there); "" when all is as the stop left it. A false change only costs the try.
        `mark` and `tabs`: held against these instead of the stop's own (_as_left)."""
        at_stop = mark is None
        mark, tabs = run.retry_mark if mark is None else mark, run.retry_tabs if tabs is None else tabs
        page = run.page
        if page is None or self.srv.browser.lost(page):
            return "its tab was closed"
        try:
            data, text = await (self.srv.browser.peek(page) if at_stop else self.srv.browser.peek(page, LEFT_CHARS))
        except Exception:
            return "its tab couldn't be read"
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        if _sent_already(data, text, True, run.title or str(job.get("title") or ""), str(job.get("location") or "")):
            return _WENT_IN_SAYS
        if classify(data, text) == "bot_check":
            return _BOT_CHECK_SHOWN
        if changed := _mark_changed(mark, _stop_mark(data, text)):
            return changed
        return self._tab_opened(run, tabs)

    def _tab_opened(self, run: Run, tabs: list[Any]) -> str:
        """Why it's the person's where a tab was opened from its tab or on its site beside `tabs`; "" with none."""
        for tab in [t for t in run.page.context.pages if t not in tabs and not t.is_closed()]:
            if self._anothers_tab(run, tab):
                continue
            if run.page in self.srv.browser.lineage(tab) or self._own_place(run, tab.url):
                return "a tab was opened on its site after the site's error"
        return ""

    def _leave_for_person(self, run: Run, why: str, person: bool = False) -> None:
        """Call a job's try after the site's error off: its card the stop's own again, for the person (alerted now),
        saying why where there is one (`person`: the try was their Try now). Where its tab says it went in, its card
        offers "I submitted it myself" first (never marked so by itself). Its tab is never touched."""
        run.retry_at = 0.0
        run.retry_on_start = run.site_gave_up = False
        run.fresh_retry = ""
        run.seen_sent = why == _WENT_IN_SAYS
        how = "" if person else " by itself"
        if run.status == "needs_you":
            run.reason = run.retry_stop[0] or run.reason
            if why:
                run.reason += f" I didn't try it again{how}, as {why}."
        if why:
            self._log(run, f"I didn't try this job again{how}: {why}")

    def _stop_again(self, run: Run, why: str, person: bool = False) -> None:
        """The stop a try after the site's error came after, said again as it was (its words and code: no stop of its
        own, nor noted again), with why it wasn't tried (the person has been at its tab meanwhile): theirs."""
        run.status, run.need = "needs_you", "stuck"
        run.reason, run.code = run.retry_stop[0] or run.reason, run.retry_stop[1] or run.code
        self._end_similar(run.job_id)  # (a questions stop's offers end with it: its card asks nothing now)
        self._drop_similar(run)
        run.questions, run.blocking, run.left = [], False, False
        run.paused_at = run.active_at = time.time()
        run.no_retry = True
        run.repeat_stop = False  # (a card said again for the person: alerted)
        self._leave_for_person(run, why, person)

    async def _retry_due(self) -> None:
        """Between jobs: the jobs whose try after the site's error is due, each tab still as the stop left it, go back
        in the queue, first (a paused queue holds them as any job, until the person's Carry on with the queue); one
        whose tab the person has been at is left for them (_touched_since_stop). One whose pass hasn't ended yet
        waits."""
        now = time.time()
        for run in [r for r in self.runs.values() if r.retry_at and r.retry_at <= now and r.job_id not in self._slots]:
            if self.updating:  # (an update's hold: nothing looked at or queued again)
                return
            if not run.retry_at:  # (given its last card meanwhile: another job at its employer's)
                continue
            if employer := self._employer_key(run):
                if employer in self._refusing:  # (the site refused every try at another job there)
                    self._last_card_elsewhere(run)
                    continue
                # one try by itself at an employer at a time, _retry_after() apart: the others wait their turn
                last = self._employer_tried.get(employer, 0.0)
                busy = any(r is not run and r.auto_trying and r.status in ("queued", "running")
                           and self._employer_key(r) == employer for r in self.runs.values())
                if busy or now - last < _retry_after():
                    run.retry_at = max(last + _retry_after(), now + (60 if busy else 0))
                    if not run.turn_held:  # (said once: never a time that keeps moving, card or log)
                        run.turn_held = True
                        run.reason = _turn_says(run)
                        self._log(run, "another job at this employer is tried first; this one waits its turn")
                    continue
            try:
                why = "" if run.restart_retry and run.page is None else await self._touched_since_stop(run)
                if self.updating:
                    return
                if not run.retry_at:  # (ended meanwhile: Skip, Carry on)
                    continue
                if why:
                    self._leave_for_person(run, why)
                elif self._retry(run) and run.restart_retry and self._restore_held:
                    # (the pause that came only with the restart doesn't hold the desk's own try: the person's own does)
                    self.pressed.add(run.job_id)
            except Exception:  # (one job's trouble never holds the queue: its card is the person's, as before)
                logging.getLogger(__name__).warning("couldn't try job %s again", run.job_id, exc_info=True)
                self._leave_for_person(run, "its tab couldn't be read")

    def _retry(self, run: Run, by: str = "desk") -> bool:
        """Put a job stopped on the site's error back in the queue, first, to be opened afresh in its tab
        (Run.fresh_retry: `by` the desk itself, or the "person"'s Try now), as its one try. False when it can't go (gone
        on meanwhile, no longer one tried again, or the queue refuses it now): its card stays, the wait taken off it."""
        if by == "desk" and self._employer_key(run) in self._refusing:  # (every try at another job there was refused)
            self._last_card_elsewhere(run)
            return False
        run.retry_at = 0.0
        run.retry_on_start = run.site_gave_up = False
        if not self._site_error(run):
            self._leave_for_person(run, "")
            return False
        try:
            self.enqueue(run.job_id, submit=run.submit, front=True)
        except (KeyError, ValueError):  # (marked applied, skipped or Not interested since: never tried again)
            self._leave_for_person(run, "")
            return False
        run.fresh_retry, run.turn_held = by, False
        if by == "desk" and (employer := self._employer_key(run)):
            run.auto_trying = True  # (its employer's other jobs wait their turn: _retry_due)
            self._employer_tried[employer] = time.time()
        return True

    def _retry_wait(self) -> float:
        """Seconds until the next try after a site's error is due (30 at most: the worker's longest sleep). One whose
        pass hasn't ended yet isn't counted: its end wakes the worker."""
        due = [r.retry_at for r in self.runs.values() if r.retry_at and r.job_id not in self._slots]
        due += [r.again_at for r in self.runs.values() if r.again_at]
        return min(30.0, max(min(due) - time.time(), 0.05)) if due else 30.0

    async def _pick_up_left(self) -> None:
        """Between jobs: carry on with any the queue went on without whose tab the person has
        since got past its sign-in, check or code. A closed tab waits for Resume. A watched stop (B2: Run.watch_for)
        carries on only where it could start at once (_may_carry_on_now: never while the person has paused the queue),
        one at a time, and not through a pause as a press of theirs would."""
        carried_one = False
        self._say_watches()  # (a paused queue's watched cards say so; carried on, they say again that it carries on)
        for run in [r for r in self.runs.values() if r.left and r.status == "needs_you" and not r.blocking]:
            if self.updating:  # (an update's hold, set before or during a look: nothing typed in or carried on)
                return
            if run.page is None or self.srv.browser.lost(run.page):
                if run.watch_for is not None:
                    self._unwatch(run)  # (no tab to watch: its card says press Carry on, as its Carry on opens one)
                continue
            if run.job_id in self._correcting:  # (the person's own Carry on is taking it: never carried on by itself)
                continue
            if run.job_id in self._slots:  # (its pass isn't over: the page it stopped on is being saved in its tab)
                continue
            if run.need == "email_code":
                await self._check_mail_safely(run)  # the code or link came after the queue went on
            watched = run.watch_for is not None  # (B2: a stop waiting on the person's one act in its tab)
            if run.need == "stuck" and (not watched or run.retry_at or run.retry_on_start or run.site_gave_up
                                        or run.auto_trying or run.code != (run.watch_for or {}).get("code")):
                # (a stuck stop is watched for its one act or not at all: the desk's own timed tries, and any stop
                # whose watch ended, are left as they are, never read as "past a sign-in" by _looks_past, which
                # never names a stuck need)
                self._unwatch(run)
                continue
            if self._reset_overdue(run):
                run.reset_no_mail = True  # none it could use: _drive makes an account, or says so
                moved = True
            else:
                try:
                    moved = await (self._watched_past(run) if watched else self._past_pause(run))
                except Exception:  # a tab mid-way through loading: looked at again next time, not holding the rest
                    continue
            if self.updating:
                return
            if watched and moved and (carried_one or not self._may_carry_on_now(run)):
                continue  # (past it, but it couldn't start now: still watched, and looked at again)
            if moved and run.left and run.status == "needs_you":
                # (carried on by itself: the person may have changed later pages of a saved draft by hand in its tab,
                # or put a file of their own in its upload)
                watch = run.watch_for or {}
                await self.hear(run.job_id)  # (what they put in its boxes there is theirs, as at their Carry on)
                if self.updating or run.status != "needs_you":
                    return
                if watched:  # (as the person's Carry on does, but for what it releases: this wasn't their press)
                    # (nor their Carry on for remembering a fix: no offer, and the stop's boxes and the listening for
                    # their own changes in its tab are let go, never left open: Applier.corrections)
                    run.stop_boxes = None
                    await self._drop_mark(run)
                    if self.updating or run.status != "needs_you":
                        return
                if run.job_id in self._correcting:  # (their own Carry on came during the looks above: it takes it)
                    continue
                if watched:
                    run.hands_on = run.load_reloaded = True
                    stop = (run.reason.replace(str(watch.get("said") or ""), "", 1), run.code)
                    run.watch_for = None
                    self._log(run, "you did that in the desk's browser window, so the desk carried on by itself")
                self._draft_off(run)
                run.in_their_hands = True
                if run.need != "email_code" or run.active_at > run.paused_at:
                    run.tab_touched = True
                    run.idle_since = 0.0  # (their own act there: its days start again, let_go_one)
                solved = run.job_id == self.round_job  # (its check solved in the desk's round, the person at its tab)
                try:
                    self.enqueue(run.job_id, submit=run.submit, front=True)
                    if watched:
                        # (counted for its stop and page, said once more as its pass takes the tab, and never sent by
                        # itself after: Run.carried_held)
                        key = f"{watch.get('code')} {watch.get('at')}"
                        run.carried[key] = run.carried.get(key, 0) + 1
                        run.carried_from = _carried_key(str(watch.get("code") or ""), watch.get("sig") or ())
                        run.carried_stop, run.carried_mark = stop, run.tab_mark
                        run.carried_prior, run.carried_held = run.carried_held, True
                        carried_one = True
                        continue
                    self.pressed.add(run.job_id)  # (it was under way: it carries on, Pause queue or not, as in _tick)
                    if solved:
                        self._first.add(run.job_id)
                except (KeyError, ValueError):  # gone, or marked applied meanwhile: nothing to watch for
                    run.left = False
                    if watched:  # (nor said any more on its card)
                        run.reason = stop[0]

    def _may_carry_on_now(self, run: Run) -> bool:
        """Could a watched job whose tab is past its stop start at once (B2)? Not while the person has paused the
        queue, an update holds it, as many jobs as go at once are under way, a job holds the queue for the person, a
        round is on, a Submit waits its turn, or a job is under way on its site or waits there for a sign-in or code
        (as _site_free, read without saying anything on its card). Otherwise it stays watched: carried on later, as
        its pass takes the tab once it can, never queued to wait with its card gone."""
        if (self.paused or self.updating or self._full() or self._blocker() is not None or self._in_round()
                or any(t[0] == "submit" for t in self.tasks)):
            return False
        # (nor while the jobs about to take a slot first, each carried on by itself or pressed for, fill them)
        first = {t[1] for t in self.tasks if t[1] != run.job_id and (
            t[1] in self.pressed or getattr(self.runs.get(t[1]), "carried_mark", None) is not None)}
        if len(self._slots) + len(first) >= self.at_once():
            return False
        if self._left_on_site(run) is not None:
            return False
        mine = self._sites(run)
        return not any(mine & self._sites(other) for other in self._under_way() if other is not run)

    def _unwatch(self, run: Run, instead: str = "") -> None:
        """End a watch (B2): its card's sentence about carrying on by itself goes (or `instead` takes its place)."""
        said = str((run.watch_for or {}).get("said") or "")
        if said and said in run.reason:
            run.reason = run.reason.replace(said, instead, 1)
        run.watch_for, run.left, run.moved_since, run.repeat_stop = None, False, 0.0, False

    async def _watched_past(self, run: Run) -> bool:
        """Has the person done, in a watched stop's tab, the one thing it waits on (B2: _obstacle_gone's condition for
        its code, on the stop's own page or a further step of this application), and been still there for
        CARRY_ON_SETTLE seconds, on two looks a poll apart? Read only, as _past_pause: nothing is pressed, typed or
        agreed to to make it so. Never while the tab loads, is no longer this job's (_own_place), shows a bot check
        (still watched, the person's) or offers a Submit (still watched; its card then says it won't carry on from
        there), and never from a page that looks sent: then the watch ends, and the card's first button is Looks
        sent: mark as applied (only the person marks it)."""
        watch = run.watch_for or {}
        data, text = await self.srv.browser.peek(run.page)
        self._note_activity(run, data)
        if (data.get("loading") or not self._own_place(run, data.get("url") or "")
                or classify(data, text) == "bot_check"):
            run.moved_since = 0.0
            return False
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        sent = _sent_already(data, text, _page_sig(data) != watch.get("sig"),
                             run.title or str(job.get("title") or ""), str(job.get("location") or ""))
        if sent:
            self._unwatch(run)
            run.looks_sent = sent
            run.reason += _looks_sent_says(sent)
            self._log(run, f"its page says \u201c{sent}\u201d after what you did there, so the desk didn't carry "
                      "on")
            return False
        if any(isinstance(a, dict) and a.get("is_submit") for a in data.get("actions") or []):
            # (never carried on onto a page that offers a Submit, greyed or not: the person's to press there. The watch
            # ends, its card says so: nor carried on by itself if the person goes back from there)
            self._unwatch(run, _NOT_ONTO_A_SUBMIT)
            self._log(run, "its page now offers its Submit, so the desk no longer carries on by itself from this stop")
            return False
        return (self._twice(run, _obstacle_gone(watch, data, text))
                and time.time() - run.active_at >= CARRY_ON_SETTLE)

    def _watch(self, run: Run, data: dict[str, Any], **marks: Any) -> bool:
        """Called right after a _pause for a stop in WATCHED_STOPS, with the page it stopped on: its tab is watched (by
        _pick_up_left, from _watched_past) for the one thing it waits on, which `marks` name (the page's words only,
        never a value), and its card says so after its Carry on (_BY_ITSELF). Not the queue's to hold (these stops
        never held it). Declined (False, the card's words as they were: press Carry on) where the tab is gone, the
        page offers a Submit (greyed or not), what it waits on can't be seen there, or the desk has carried this job on
        by itself from the same stop on the same page CARRY_ON_MOST times already."""
        repeats = self._repeats(run, run.code, data)  # (read before anything declines: never alerted less then)
        run.carried_from = ""
        if (run.status != "needs_you" or run.code not in WATCHED_STOPS or run.page is None
                or self.srv.browser.lost(run.page)):
            return False
        at = _bare(str(data.get("url") or ""))
        actions = [a for a in data.get("actions") or [] if isinstance(a, dict)]
        if run.carried.get(f"{run.code} {at}", 0) >= CARRY_ON_MOST:
            self._log(run, f"the desk carried this job on by itself from this stop {CARRY_ON_MOST} times already, so "
                      "it waits for your Carry on")
            return False
        if any(a.get("is_submit") for a in actions):
            return False  # (never for a stop at a Submit, nor one whose page offers one)
        watch: dict[str, Any] = {"code": run.code, "sig": _page_sig(data), "at": at, **marks}
        if run.code == "cookie_banner":
            # (the banner's own buttons as the stop saw them: gone once it's answered, whatever cookie links stay)
            watch["buttons"] = sorted({final_text(str(a.get("text") or "")) for a in actions
                                       if a.get("cookie") and not a.get("disabled")})
            if not watch["buttons"]:
                return False
        if _obstacle_gone(watch, data, ""):
            return False  # (what it waits on can't be seen going on this page: the person's act can't be told)
        run.watch_for = watch
        watch["said"] = self._watch_says(run)
        run.reason = _after_carry_on(run.reason, watch["said"])
        run.left, run.moved_since = True, 0.0
        run.repeat_stop = repeats  # (the same stop it carried on from, back: no new alert while it's watched)
        return True

    def _repeats(self, run: Run, code: str, data: dict[str, Any]) -> bool:
        """Is this stop (its code, on this page as read) the very one the desk carried the pass under way on by itself
        from (Run.carried_from), and will it be watched again (not at CARRY_ON_MOST: that one is the person's press,
        alerted and brought up)? A single-address site's other step, or another code, is a new stop."""
        if not run.carried_from or code not in WATCHED_STOPS:
            return False
        if run.carried.get(f"{code} {_bare(str(data.get('url') or ''))}", 0) >= CARRY_ON_MOST:
            return False
        return run.carried_from == _carried_key(code, data)

    def _watch_says(self, run: Run) -> str:
        """The sentence a watched stop's card says about carrying on by itself, now (Run.watch_for's "said")."""
        code = (run.watch_for or {}).get("code")
        return (_BY_ITSELF_PAUSED if self.paused else _BY_ITSELF_STEP if code in ("no_step_button", "step_not_saved")
                else _BY_ITSELF_HERE if code in ("assessment", "screening") else _BY_ITSELF)

    def _say_watches(self) -> None:
        """Each watched card's sentence as it is now: while the person has paused the queue, that the desk won't carry
        on by itself until they carry the queue on; else that it will."""
        for run in list(self.runs.values()):
            watch = run.watch_for
            if not watch or not run.watched():
                continue
            said, want = str(watch.get("said") or ""), self._watch_says(run)
            if said and said != want and said != _NOT_ONTO_A_SUBMIT and said in run.reason:
                run.reason = run.reason.replace(said, want, 1)
                watch["said"] = want

    async def _carried_still(self, run: Run) -> bool:
        """As the pass of a job carried on by itself takes its tab (B2), the tab looked at once more: still as the look
        that carried it on saw it (address and boxes: Run.carried_mark)? Where it changed since (the person still at
        work there) or now looks sent, the job stops for the person instead, its stop's card again (never marked
        applied by itself: Looks sent first). False when it stopped."""
        mark, run.carried_mark = run.carried_mark, None
        if mark is None:
            return True
        reason, code = run.carried_stop
        why, sent = "", ""
        if run.page is None or self.srv.browser.lost(run.page):
            why = "its tab was closed"
        else:
            try:
                data, text = await self.srv.browser.peek(run.page)
            except Exception:
                data, text = None, ""
            if data is None:
                why = "its tab couldn't be read"
            else:
                job = self.srv.tracker().get(run.job_id, with_description=False) or {}
                sent = _sent_already(data, text, True, run.title or str(job.get("title") or ""),
                                     str(job.get("location") or ""))
                if not sent and _tab_mark(data) != mark:
                    why = "the page changed just then"
        if not why and not sent:
            return True
        run.status, run.need, run.code = "needs_you", "stuck", code or run.code
        run.questions, run.blocking, run.left, run.watch_for = [], False, False, None
        run.paused_at = run.active_at = time.time()
        # (it never carried on: no hold on its Submit for that, though one an earlier carry on by itself set stays
        # till the person's Submit; and its card is a new one, alerted)
        run.carried_from, run.carried_held, run.repeat_stop = "", run.carried_prior, False
        if sent:
            run.looks_sent = sent
            run.reason = reason + _looks_sent_says(sent)
            self._log(run, f"its page says \u201c{sent}\u201d after what you did there, so the desk didn't carry on")
        else:
            run.reason = (reason + f" The desk was about to carry on by itself, but {why}, so it didn't. Press Carry "
                          "on when you're done there.")
            self._log(run, f"the desk didn't carry on by itself after all: {why}")
        return False

    async def _past_pause(self, run: Run) -> bool:
        """Is a job's tab, left waiting for the person, past its sign-in, check or code? Read
        without taking over the tools' tab (Claude may be using it), and only while it's on the
        address it paused on: a tab the person has taken to another posting, even one on the
        same job system, is no application of this job's."""
        data, text = await self.srv.browser.peek(run.page)
        self._note_activity(run, data)
        return self._twice(run, self._looks_past(run, data, text))

    # ----------------------------------------------- kept across a restart
    def _kept(self, run: Run) -> bool:
        """Is this job among the queue kept for a restart, outside the queue's own tasks: under way (or its pass cut
        short by the desk stopping or the browser closing), waiting on the person, or with a Submit pressed for it?"""
        if run.status in ("submitted", "skipped"):
            return False
        return (run.job_id in self._slots or run.status in ("running", "needs_you", "ready") or run.sending
                or run.submit_pressed or run.status == "failed" and (run.cut_short or bool(run.again_at)))

    def _saved_queue(self) -> dict[str, Any]:
        """The queue as QUEUE_FILE keeps it: the jobs begun (under way, or waiting on the person) in the order they
        began, then the queue's in its order; for each only its number, where it was ("queued" for one whose
        application was never begun: waiting its turn, for a tailored resume, or for the person's say on a posting that
        has changed, the last two said so; the last of a taken job filled again too), whether the person put it back
        after the desk skipped it as closed, whether Submit for me was on for it (for one never begun: the only kind
        it goes on for after a restart), whether the person had pressed Submit for it, and whether a Submit pressed
        for it may have gone in; and since when the queue has been kept (its age outlasts the restarts, until it
        empties). Nothing the person typed or a page said."""
        in_line = list(dict.fromkeys(job_id for _, job_id in self.tasks))
        waiting = set(in_line)
        begun = sorted((r for r in self.runs.values() if r.job_id not in waiting and self._kept(r)),
                       key=lambda r: (r.began, r.job_id))
        jobs: list[dict[str, Any]] = []
        for job_id in [r.job_id for r in begun] + in_line:
            run = self.runs.get(job_id)
            if run is None:
                continue
            state = ("queued" if not run.started else
                     "waiting" if run.status in ("needs_you", "ready") else "under_way")
            entry: dict[str, Any] = {"id": job_id, "state": state}
            if run.submit and state == "queued":
                entry["submit"] = True
            if run.first_wait and state == "queued":
                entry["first_wait"] = True
            if run.by != "person":
                entry["by"] = run.by
            if state == "queued" and run.status == "needs_you" and run.need == "tailor":
                entry["tailor"] = True
            if (state == "queued" or run.held_why) and (run.changed_since or run.change_ok):  # (its card, or past it)
                entry["change_ok" if run.change_ok else "changed"] = True
            if state == "queued" and run.closed_undone:  # (put back after the desk's Skip of it: never skipped again)
                entry["put_back"] = True
            if run.submit_pressed or run.submit_unsent:  # (and one not sent before an earlier restart: said still)
                entry["pressed"] = True
            # (autopilot's is filled again after a restart, so any sign it went in counts, a press the desk made or not)
            # (their own press in the desk's window, with no answer to it seen, or no further step of the application)
            theirs = bool(self._their_send(run)) or (bool(run.maybe_sent) and run.maybe_yours
                                                     and run.need != "bot_check")
            if run.sending or run.pressed_before or theirs or run.by == "autopilot" and (
                    "check_submit" in (run.need, run.code) or run.seen_sent or run.looks_sent) or (
                    # (a bot check's card stays the person's as it is, and holds its employer's other jobs still)
                    run.maybe_in and run.need != "bot_check"):
                entry["may_have_gone"] = True
                if not run.sending and (run.maybe_in or theirs or run.thanked or run.led_off
                                        or run.reason in (RESTART_MAYBE, RESTART_YOURS)):
                    entry["by_a_step"] = True  # (no Submit was: its card says so)
                    if run.maybe_step:  # (its page said another step follows: it counts as no send, _count_step)
                        entry["a_step"] = True
                if theirs or run.reason == RESTART_YOURS:
                    entry["yours"] = True  # (their own press was, whatever its button reads)
            if run.by == "autopilot" and run.idle_since:  # (a restart never starts its days again: let_go_one)
                entry["idle_since"] = run.idle_since
            if run.by == "autopilot":  # (what a restart may do with a taken job: flags alone)
                if _persons_hands(run):
                    entry["hands"] = True
                if (run.status == "needs_you" and (run.code in _STAYS_CODES or run.need in CHECK_NEEDS or run.no_retry)
                        or run.status == "failed" and run.tried_again and not run.again_at
                        or run.left_at_restart):  # (a card a restart left stays one at the next)
                    entry["stays"] = True
                if run.tried_again:
                    entry["again"] = True
            if run.status == "needs_you" and (run.need == "bot_check" or run.wall and run.need == "restarted"):
                entry["wall"] = True
            # (counts and a time and a code: no words. Only while its stop is still the site's passing error, never
            # from a try's words of before: a stop since that's a block or a bot check is never tried after a restart)
            if (run.status == "needs_you" and (run.retry_at or run.retry_on_start or run.site_gave_up)
                    and run.code in SITE_ERRORS):
                entry["site_retry"] = {"tries": run.site_retries, "since": run.refused_at, "code": run.code,
                                       "all": run.auto_tries}
                if run.retry_at:  # (a timed try still to come: kept, should the one at the start be off)
                    entry["site_retry"]["at"] = run.retry_at
            jobs.append(entry)
        if not jobs:
            self._queue_since = None  # (emptied: the next queue's age starts with it)
            return self._paused_said({"jobs": jobs})
        if self._queue_since is None:
            self._queue_since = time.time()
        return self._paused_said({"jobs": jobs, "since": self._queue_since})

    def _paused_said(self, rest: dict[str, Any]) -> dict[str, Any]:
        """The kept queue's "paused", and "restart_hold" where only a restart paused it (never the person's pause)."""
        said = "restart_hold" if self._restore_held else "paused_by_you" if self.paused_by_you else ""
        return {"paused": self.paused, **({said: True} if self.paused and said else {}), **rest}

    def _save_queue(self) -> bool:
        """Keep the queue (QUEUE_FILE) as it is now, whole or not at all, if this desk keeps it (only once it's been
        read back: Applier.restore). Whatever goes wrong, the queue goes on. False when it couldn't be kept."""
        if not self.keep_queue or not self._queue_owner or self._closing or self._restoring:
            return True
        try:
            text = json.dumps(self._saved_queue())
            if text == self._queue_said:
                return True
            path = queue_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            config.write_text_atomic(path, text)
            self._queue_said = text
            return True
        except Exception:
            logging.getLogger(__name__).warning("couldn't keep the desk's queue", exc_info=True)
            return False

    def _restore_queue(self, takeover: bool = False) -> None:
        """The desk starting after a restart, with the queue it kept (QUEUE_FILE). The jobs never begun are queued again
        in their order, each with Submit for me only if it had it and it's still on, as for any job queued now (one
        waiting for a tailored resume waits for it again); and the queue comes back paused, said on the desk, so none
        starts without the person's Resume queue (a queue kept weeks ago too, said with its age). A job begun before
        the restart (under way, or waiting on the person) isn't queued again: the person may have worked in its tab,
        even sent it on the site, so its card asks them to say so, and its Resume fills it again up to its review page,
        never sending it; a Submit they pressed then wasn't sent (its card and its review card say so). One whose Submit
        was pressed and may have gone in (its folder's record, the tracker's note, or a press under way as the desk
        stopped) is said so on its card. A job gone in since (applied, or past that), skipped, or no longer in the
        tracker is left out. Once back, they take their slots as any job does (Jobs at once).

        `takeover`: the queue of another desk that has ended, picked up by this one as it runs: only the jobs it adds
        wait for the person's Resume queue, this desk's own going on."""
        saved = _read_queue()
        if saved is None:
            return
        held_before = set(self._restored_ids)
        self._filled_again = 0
        # (paused by the person, here or before the restart: autopilot's jobs wait for them too)
        self._person_paused = bool(self.paused and not self._restore_held
                                   or saved["paused"] and not saved.get("restart_hold"))
        self.paused_by_you = self.paused_by_you or saved["paused_by_you"]
        self._restoring = True  # (the kept queue isn't written over until it's all back)
        try:
            try:
                entries = self._merged_entries(saved["jobs"])
            except Exception:  # (the queue comes back as it was kept)
                logging.getLogger(__name__).warning("couldn't look for jobs made one in the kept queue", exc_info=True)
                entries = saved["jobs"]
            for entry in entries:
                try:
                    self._restore_job(entry)
                    back = self.runs.get(entry["id"])
                    if (back is not None and not back.idle_since  # (never over a press on this desk since)
                            and (since := entry.get("idle_since")) and type(since) in (int, float)):
                        back.idle_since = float(since)
                except Exception:  # (one job that won't come back never keeps the others out)
                    logging.getLogger(__name__).warning("couldn't pick job %s up again", entry.get("id"), exc_info=True)
        finally:
            self._restoring = False
        if saved["jobs"]:
            self._queue_since = min(t for t in (self._queue_since, saved["since"]) if t is not None)
        self._restored_days = int(max(time.time() - saved["since"], 0.0) // 86400)
        self._taken_over = takeover and self._restored_ids != held_before
        if takeover and self._person_paused:  # (the person's pause on the desk that ended holds here too)
            self.paused, self._restore_held = True, False
        elif not takeover:
            going = any(kind == "apply" and job_id not in self._restored_ids and self.runs[job_id].by == "autopilot"
                        for kind, job_id in self.tasks)
            if self._person_paused:
                self.paused = True
            elif self._restored_ids and not going:  # (only the person's: the whole queue waits for them, as ever)
                self.paused = self._restore_held = True
            elif self._restored_ids:  # (held beside autopilot's: paused again once only they are left)
                self._hold_freed = True
        self._wake.set()
        self._save_queue()

    def _merged_entries(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The kept queue's entries with one posting saved twice (from Indeed and the employer's site, say), made one
        job as the tracker opened, named by the job kept: once, in the first one's place. Submit for me only if each
        entry for it had it, and the job kept was never begun (begun on the job board, it may have gone in there); a
        Submit pressed, or one that may have gone in, for either holds for it, and so does either being begun."""
        t, out = self.srv.tracker(), dict[int, dict[str, Any]]()
        for entry in entries:
            into = t.merged_into(entry["id"]) if t.get(entry["id"], with_description=False) is None else None
            if into is not None:
                kept = t.get(into, with_description=False) or {}
                entry = {**entry, "id": into, "submit": entry.get("submit") is True and kept.get("status") == "saved"}
                entry.pop("change_ok", None)  # (said of the address it had, not of the one kept)
            was = out.get(entry["id"])
            if was is None:
                out[entry["id"]] = entry
                continue
            both = {**was, "submit": was.get("submit") is True and entry.get("submit") is True}
            if entry.get("change_ok") is not True:
                both.pop("change_ok", None)
            if entry.get("a_step") is not True:
                both.pop("a_step", None)
            if was.get("by") != entry.get("by"):  # (autopilot's only where every entry for it was)
                both.pop("by", None)
            for flag in ("pressed", "may_have_gone", "by_a_step", "yours", "tailor", "changed", "put_back", "hands",
                         "stays", "again", "wall"):
                if entry.get(flag) is True:
                    both[flag] = True
            if entry.get("state") != "queued":
                both["state"] = entry.get("state")
            out[entry["id"]] = both
        return list(out.values())

    def _restore_job(self, entry: dict[str, Any]) -> None:
        job_id, t = entry["id"], self.srv.tracker()
        if job_id in self.runs:  # (queued already, since the desk started)
            return
        job = t.get(job_id, with_description=False)
        if job is None or job.get("status") in FINISHED or job.get("status") == "skipped":
            return
        pressed = entry.get("pressed") is True
        by = "autopilot" if entry.get("by") == "autopilot" else "person"
        # (autopilot's job goes on by itself while autopilot may work and the person hadn't paused the queue)
        goes = by == "autopilot" and self.taken_may_go()
        # (and a press the ledger holds for it, which a crash may have kept from the folder, may have gone)
        ledger = by == "autopilot" and t.send_state(job_id) not in ("", "taken", "step")
        if entry.get("may_have_gone") is True or ledger or self._press_recorded(job):
            card, pressed = RESTART_CHECK, False
            said = "the desk restarted after Submit was pressed for it, so it wasn't queued again: it may have gone in"
            if (entry.get("by_a_step") or entry.get("yours")) is True and not ledger and not self._press_recorded(job):
                card = RESTART_YOURS if entry.get("yours") is True else RESTART_MAYBE
                said = "the desk restarted, and it may have gone in, so it wasn't filled again"
                if by == "autopilot" and entry.get("a_step") is not True:
                    # (one of its sends, with no confirmation seen: _count_step)
                    with contextlib.suppress(sqlite3.Error):
                        if t.send_state(job_id) != "step":
                            t.step_pressed(job_id, "person" if card == RESTART_YOURS else by, self.clock())
                        t.step_over(job_id, sent=True)
        elif not pressed and self._restore_site_retry(entry, job):
            return
        elif (goes and not pressed and entry.get("state") != "queued" and entry.get("hands") is not True
                and entry.get("stays") is not True and self._filled_again < FILL_AGAIN_MOST
                and t.marked_not_interested(job_id=job_id, listed=self.listed()) is None):
            self._fill_again(job_id, entry)
            return
        elif entry.get("state") != "queued" or pressed:
            card = RESTART_BEGUN + (" Your Submit from before the restart wasn't sent." if pressed else "")
            said = "the desk restarted before it was finished, so it wasn't queued again: it's on its card for you"
        else:
            if t.marked_not_interested(job_id=job_id, listed=self.listed()) is not None:  # (said Not interested since)
                return
            # (never begun: queued again, Submit for me only if it had it and it's still on; held for Resume queue)
            submit = entry.get("submit") is True and self.auto_submit and not self.hold_submits
            if not goes or self._person_paused:
                self._restored_ids.add(job_id)
            if entry.get("tailor") is True and self.tailoring_on() and not tailored_ready(job):
                # (waiting for its tailored resume still: listed for Claude to write it, queued once it's there)
                run = Run(job_id, job.get("title") or "", job.get("company") or "", status="needs_you", need="tailor",
                          reason=_TAILOR_SAYS, code="tailor", submit=submit, by=by, paused_at=time.time())
                self.runs[job_id] = run
            else:
                run = self.enqueue(job_id, submit=submit)
                run.by = by
                run.first_wait = entry.get("first_wait") is True
                run.reason = ("Picked up again after the desk restarted: waiting for Carry on with the queue."
                              if job_id in self._restored_ids else "Picked up again after the desk restarted.")
            if entry.get("changed") is True:  # (its card wasn't answered: asked again, never gone past)
                run.changed_since = _CHANGED_STILL
            run.change_ok = entry.get("change_ok") is True and not run.changed_since
            run.closed_undone = entry.get("put_back") is True
            self._log(run, "picked up again after the desk restarted")
            return
        check = card in (RESTART_CHECK, RESTART_MAYBE, RESTART_YOURS)
        run = Run(job_id, job.get("title") or "", job.get("company") or "", status="needs_you",
                  need="check_submit" if check else "restarted", reason=card,
                  code="check_submit" if check else "restarted",
                  pressed_before=check, left_at_restart=True, started=True, submit_unsent=pressed,
                  by=by, paused_at=time.time(), wall=entry.get("wall") is True and not check,
                  # (its card's Carry on fills it again up to what may send it, and no further)
                  maybe_step=check and entry.get("a_step") is True,
                  filled_again="step" if card in (RESTART_MAYBE, RESTART_YOURS) else "restart")
        self.runs[job_id] = run
        self._note_letter(run)  # (the cover letter in its folder: its card links it)
        self._log(run, said)

    def _fill_again(self, job_id: int, entry: dict[str, Any]) -> None:
        """A taken job begun before the restart, with no Submit pressed and nothing done by the person in its tab:
        filled again up to its review page and held there for the person's Submit (FILL_AGAIN_MOST at a start)."""
        self._filled_again += 1
        run = self.enqueue(job_id, submit=False)
        run.by, run.started, run.retry_held, run.held_why = "autopilot", True, True, "restart"
        run.tried_again = entry.get("again") is True
        if entry.get("changed") is True:  # (its card wasn't answered)
            run.changed_since = _CHANGED_STILL
        run.reason = "Picked up again after the desk restarted: it's filled again, then waits for your Submit."
        if self._person_paused:
            self._restored_ids.add(job_id)
        self._log(run, "picked up again after the desk restarted, to fill again")

    def _restore_site_retry(self, entry: dict[str, Any], job: dict[str, Any]) -> bool:
        """A job that was waiting for the desk's own try after the site's error (its entry's "site_retry": the tries so
        far, since when, and the stop's code), picked up again as it was: its next try by itself comes a minute after
        the desk starts, or, with none left, its card says the site has refused them all. A try held for review as ever
        (Run.retry_held): never sent by itself. False for an entry that doesn't say so well enough (not a number, a code
        that isn't the site's own passing trouble, a time to come or more than SITE_RETRY_KEPT_FOR ago, more tries than
        SITE_RETRIES_KEPT): it comes back as any job begun before a restart."""
        kept = entry.get("site_retry")
        if not isinstance(kept, dict):
            return False
        tries, since, code = kept.get("tries"), kept.get("since"), kept.get("code")
        made, at = kept.get("all", tries), kept.get("at", 0)
        now = time.time()
        if (not isinstance(tries, int) or isinstance(tries, bool) or not 0 <= tries <= SITE_RETRIES_KEPT
                or not isinstance(made, int) or isinstance(made, bool) or not 0 <= made <= SITE_RETRIES_KEPT
                or not isinstance(at, (int, float)) or isinstance(at, bool) or not 0 <= at <= now + RETRY_NEXT_DAY * 2
                or not isinstance(since, (int, float)) or isinstance(since, bool)
                or not now - SITE_RETRY_KEPT_FOR <= since <= now
                or not isinstance(code, str) or code not in SITE_ERRORS):
            return False
        job_id = entry["id"]
        run = Run(job_id, job.get("title") or "", job.get("company") or "", status="needs_you", need="stuck",
                  started=True, site_retries=tries, refused_at=float(since), retry_held=True, restart_retry=True,
                  by="autopilot" if entry.get("by") == "autopilot" else "person",
                  paused_at=now, auto_tries=max(made, tries))  # (a file never grants more tries than were made)
        run.code = code  # (one of SITE_ERRORS, as checked above: the stop it waited on)
        who = _cap(_site(run, {}))
        run.retry_stop = (f"{who} had an error before the desk restarted. Press Carry on to open this job again, or "
                          "skip it.", code)
        employer = self._employer_key(run)
        self.runs[job_id] = run
        left = tries < SITE_RETRIES and run.auto_tries < SITE_TRIES_MOST and _retry_after() > 0
        if left and employer in self._refusing:  # (listed after a job there whose every try was refused)
            self._last_card_elsewhere(run)
        elif left and (_retry_on_start() or at):  # (the one at the start, or a timed one still to come)
            run.retry_at = now + RETRY_AT_START if _retry_on_start() else max(float(at), now + RETRY_AT_START)
            run.reason = (f"{who} had an error before the desk restarted. Nothing to do: the desk tries again by "
                          f"itself {_when(run.retry_at)}.")
        else:
            run.site_gave_up = True
            run.reason = _refused_says(run)
            if employer:  # (its others get no try by itself in this run of the desk, listed before it or after)
                self._employer_refused(employer, run)
        self._log(run, "picked up again after the desk restarted, to try again after the site's error")
        return True

    # ------------------------------------------------------------- history
    def touched(self, job_id: int) -> None:
        """The person pressed something for this job on the desk page: one touch, and a share of their attention
        (TOUCH_GAP_SECONDS: a press within that many seconds of the last one, for any job, counts the gap since it;
        a lone press counts TOUCH_LONE_SECONDS). Only counted, for the history's lines: nothing about the job changes.
        Never raises; a job the desk doesn't know is ignored."""
        try:
            run = self.runs.get(job_id)
            if run is None:
                return
            now = time.time()
            last = self._last_touch
            run.touches += 1
            run.active_seconds += (max(now - last, 0.0) if last is not None and now - last <= TOUCH_GAP_SECONDS
                                   else TOUCH_LONE_SECONDS)
            self._last_touch = now
        except Exception:
            logging.getLogger(__name__).warning("couldn't count a touch for job %s", job_id, exc_info=True)

    def _note_history(self, run: Run, outcome: str, began: float | None = None, kind: str = "",
                      at_once: int | None = None, need: str | None = None, reason: str | None = None,
                      code: str | None = None) -> None:
        """A line in the desk's history (history.HISTORY_FILE): for a pass at this job that has ended (`began`: when it
        began, `kind` its task's; `need`, `reason` and the stop's `code` as it ended, where they've changed since), or
        for the person's Skip or I submitted it while it wasn't under way (no pass: no minutes). The job's number,
        employer, title and site; how it ended and why (a stop's code too), in the desk's own words with anything the
        person or the inbox gave taken out, as far as can be told (_history_hidden); the steps it went through, its
        rounds and Resumes, and Jobs at once. Whatever goes wrong, the job goes on."""
        try:
            ended = time.time()
            company, title, url = run.company, run.title, run.url
            if not (company and title and url):  # (skipped before it was ever begun, say)
                job = self.srv.tracker().get(run.job_id, with_description=False) or {}
                company, title, url = (company or job.get("company") or "", title or job.get("title") or "",
                                       url or job.get("url") or "")
            entry: dict[str, Any] = {"job_id": run.job_id, "company": company, "title": title, "host": host_of(url)}
            if began is not None:
                entry.update(started=history.stamp(began), ended=history.stamp(ended),
                             minutes=round(max(ended - began, 0.0) / 60, 1))
            else:
                entry["ended"] = history.stamp(ended)
            entry["outcome"] = outcome
            if outcome == "needs_you":
                entry["need"] = run.need if need is None else need
                if stop := run.code if code is None else code:
                    entry["code"] = stop
            entry["reason"] = history.short_reason(run.reason if reason is None else reason, self._history_hidden(run))
            if began is not None and kind != "submit":  # (a Submit's pass presses no step of the form)
                entry["pages"] = len(run.pass_steps)
            entry.update(rounds=run.rounds, resumes=run.resumes,
                         jobs_at_once=at_once if at_once is not None else self.at_once(),
                         touches=run.touches, active_seconds=round(run.active_seconds), by=run.by,
                         version=config.plugin_version())
            if began is not None and run.parts:
                entry["parts"] = run.parts
            run.touches, run.active_seconds = 0, 0.0  # (each line carries the touches since the line before)
            if (system := detect_ats(url)) and system != "company_site":
                entry["system"] = system
            history.append(entry)
        except Exception:
            logging.getLogger(__name__).warning("couldn't note job %s in the desk's history", run.job_id, exc_info=True)

    @staticmethod
    def _history_hidden(run: Run) -> set[str]:
        """What a line of the history keeps out, should a reason quote a page that shows it: the desk's secrets (each
        job system's password, the inbox's), the codes the inbox gave for this job, the digest of the password it signed
        in with, every answer it has (the person's for this application alone, an account form's security answers, what
        went into the form) and the profile's own words (but its settings, its files' paths, and a saved answer's
        question and where it was given). Not the desk's own
        words for a box ("ticked", "Yes"): history.short_reason takes them out as whole words, 4 characters or more."""
        hidden = set(_secret_values()) | {mail[1] for mail, job_id in list(_MAIL_TAKEN.items()) if job_id == run.job_id}
        hidden |= _texts(run.once) | run.ids_typed | _texts(run.account_answers) | {run.sign_in_key}
        hidden |= {str(e.get("value") or "") for e in list(run.went_in.answers.values())} | _past_places(run)
        try:
            data = config.Profile.load().data
            # (a saved answer's question, its core and the employer it was given at are no answer of the person's)
            hidden |= _texts({k: v for k, v in data.items() if k not in ("settings", "documents")},
                             skip=("match", "question", "core", "from"))
        except Exception:  # (a profile that won't load: nothing more is hidden)
            pass
        return {v for v in hidden if " ".join(v.split()).casefold() not in _DESK_WORDS}

    @staticmethod
    def _report_hidden(run: Run) -> set[str]:
        """What a problem report or a note on this run keeps out on top of the profile's details (report.report_strings
        has those, as a report says them): what's this run's alone, should a page's error the desk quotes echo it. The
        desk's secrets, the digest of the password it signed in with, the person's answers for this application and
        what was typed into the form (4 characters or more; not a choice a list offered: "Mobile Phone"), and an account
        form's security answers, the codes the inbox gave for this job and the past employers its form shows that the
        profile doesn't have (3 or more: report.build takes them out as
        whole words). Never the profile's own words, which a report also says as a page's ("Workday", a job's title)."""
        hidden = {v for v in set(_secret_values()) | _texts(run.once) | run.ids_typed | {run.sign_in_key}
                  | {str(e.get("value") or "") for e in list(run.went_in.answers.values()) if e.get("kind") == "answer"}
                  if len(v.strip()) >= 4}
        hidden |= {v for v in _texts(run.account_answers) | _past_places(run) | run.skill_words
                   | {mail[1] for mail, job_id in list(_MAIL_TAKEN.items()) if job_id == run.job_id}
                   if len(v.strip()) >= 3}
        return {v for v in hidden if " ".join(v.split()).casefold() not in _DESK_WORDS}

    # --------------------- the worker: rounds, tabs, sites and inbox holds
    async def _worker(self) -> None:
        while True:
            try:
                self._retry_queue_lock()
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # the worker must outlive any one job's surprise
                await asyncio.sleep(POLL_SECONDS)

    def start_round(self, job_id: int) -> None:
        """The person is at this job's tab in one of the desk's rounds (focus() brought it up): its bot check, or
        its review page to check before they press Submit."""
        self.refuse_while_updating()
        if self.round_job != job_id and job_id in self.runs:
            self.runs[job_id].rounds += 1  # (for its lines in the desk's history)
        self.round_job, self.round_at = job_id, time.time()
        self._wake.set()

    def end_round(self) -> None:
        self.round_job = None
        self._wake.set()

    def _in_round(self) -> bool:
        """Is the person at a job in one of the desk's rounds still: its bot check, or its review page waiting on
        their Submit (it waits on them, for no longer than a sign-in would hold the queue)?"""
        run = self.runs.get(self.round_job) if self.round_job is not None else None
        theirs = run is not None and (run.status == "ready" or run.status == "needs_you" and run.need in ROUND_NEEDS)
        if not theirs or time.time() - self.round_at > HANDS_ON_TIMEOUT:
            self.round_job = None
            return False
        return True

    async def _tick(self) -> None:
        if self.updating:  # (the desk is about to quit for its installer: nothing starts, nor is looked at, meanwhile)
            self._wake.clear()
            await self._sleep(POLL_SECONDS)
            return
        self._site_holds_said()
        if self._full() and not (self._slots.keys() <= self._waiting) and not self._may_go_beside():
            # as many jobs under way as go at once: nothing else is begun or looked at until one is done (with one at
            # once, between jobs, as ever). Unless each of them waits on the person's pause (Jobs at once lowered
            # meanwhile, say): that's looked at still, or they'd wait for ever; or the person pressed Submit, or solved
            # a check in the round, which goes beside them (two or more at once)
            await self._until_one_is_done()
            return
        self._resume_tailored()
        self._letters_retry()
        await self._retry_due()  # (a job stopped on the site's error, its try by itself due: back in the queue)
        self._again_due()
        # (and after every await below: an update's hold set meanwhile ends the tick there, nothing begun or put in)
        if self.updating:
            return
        await self._front_next()
        if self.updating:
            return
        # the person at a job in a round (a bot check, a review page): nothing else started over it, a solved check
        # noticed; a Submit they pressed (the round's own "Submit this one") still goes
        if self._in_round() and not any(t[0] == "submit" for t in self.tasks):
            await self._pick_up_left()
            if self.updating:
                return
            self._wake.clear()
            await self._sleep(POLL_SECONDS)
            return
        # A Submit the person pressed goes first, even while the queue holds for a sign-in.
        submit = next((t for t in self.tasks if t[0] == "submit"), None)
        blocker = self._blocker()
        if blocker is not None and submit is None:
            if blocker.job_id in self._slots:
                # its pass isn't over (the page it stopped on is being saved in its tab): looked at once it is, so a
                # code is never typed there meanwhile
                self._wake.clear()
                await self._sleep(POLL_SECONDS / 3)
                return
            if blocker.job_id in self._behind:
                # paused for the person while they were at another job's tab: theirs now, its tab brought up (once
                # they're done there), and the wait for them in it begins then
                await self._bring_forward(blocker)
                if self.updating:
                    return
                if blocker.job_id not in self._behind:
                    blocker.active_at = time.time()
            if blocker.need == "email_code":
                await self._check_mail_safely(blocker)
            try:
                moved = await self._strict(self._moved_on(blocker))
            except Exception:  # a tab that can't be read just now (mid-load, crashed): not past it, and the
                moved = False  # idle and long-wait releases below still apply
            if self.updating:
                return
            if not moved and self._reset_overdue(blocker):
                blocker.reset_no_mail = moved = True  # (none it could use: as above)
            if time.time() - blocker.paused_at > HANDS_ON_TIMEOUT:
                self._go_on_without(blocker, "the other jobs went ahead after a long wait")
            elif moved:
                blocker.blocking = False
                if blocker.status != "needs_you":
                    # skipped (or resumed) while its tab was being looked at: a tab closed by
                    # Skip reads as moved on, and the job would start again by itself
                    return
                if blocker.need != "email_code" or blocker.active_at > blocker.paused_at:
                    blocker.tab_touched = True
                    blocker.idle_since = 0.0  # (as in _pick_up_left)
                try:
                    self.enqueue(blocker.job_id, submit=blocker.submit, front=True)
                    # the job under way, past its sign-in or code, carries on: Pause queue holds new jobs only (issue
                    # #112, note 43: Oracle's, past Verify, waited as "queued" with its tab half-filled and no card)
                    self.pressed.add(blocker.job_id)
                except ValueError:  # marked applied meanwhile
                    pass
            elif self._dont_wait(blocker) and not self._desk_reads_code(blocker):
                # (Don't wait for me: held only while the desk read its code itself; in now, or no longer looked for)
                self._go_on_without(blocker, "Keep other jobs going is on, so the other jobs went ahead"
                                    if self.dont_wait else
                                    "autopilot's jobs never hold the others, so the other jobs went ahead")
            elif (time.time() - max(blocker.active_at, blocker.desk_at) > HANDS_ON_IDLE
                  and blocker.job_id not in self._behind):
                # (its idle wait begins as its tab is brought up: never while it waits its turn behind another's; and
                # again as the desk put its emailed code in, as ever: the person may be putting the right one in after)
                self._go_on_without(blocker, f"nothing happened in its tab for {HANDS_ON_IDLE // 60} minutes, "
                                    "so the other jobs went ahead")
            else:
                self._wake.clear()  # sleep the poll out, unless something new comes in
                await self._sleep(self._poll_for([blocker]))
                return
        await self._pick_up_left()
        if self.updating:
            return
        self._pause_as_things_stand()
        if not self.tasks:
            self._wake.clear()
            # with a job left waiting on the person, look at its tab again soon
            left = [r for r in self.runs.values() if r.left and r.status == "needs_you"]
            # (and, while another desk keeps the queue, back in time to look again: _retry_queue_lock; and for the next
            # try after a site's error)
            await self._sleep(min(self._poll_for(left) if left else 30,
                                  QUEUE_LOCK_RETRY if self.queue_elsewhere else 30, self._retry_wait()))
            return
        # paused: only what the person pressed for a job goes (its Submit, its Resume, its answers on its card)
        pressed = (next((t for t in self.tasks if t[1] in self.pressed), None)
                   if self.paused and submit is None else None)
        if self.paused and submit is None and pressed is None:
            self._wake.clear()
            await self._sleep(POLL_SECONDS)
            return
        if submit is None and self._in_round():
            return  # a round begun meanwhile (the desk's Solve them): nothing started over the tab the person is at
        # the first of those whose site no job under way is on (one at a time there: its sign-ins, accounts and codes
        # are the site's own); a Submit the person pressed first, and only that while the queue holds for them
        held = self._blocker() is not None or self._in_round()
        order = [t for t in self.tasks if t[0] == "submit"] + (
            [] if held else [t for t in self.tasks if t[1] in self.pressed] if self.paused else
            [t for t in self.tasks if not self._held_back(t)])
        task = next((t for t in order if (self._submit_free(t[1]) if t[0] == "submit" else self._site_free(t[1]))),
                    None)
        if self._full() and not (task is not None and self._goes_beside(task)):
            # (each under way waiting on the person: none begun beside them, but the person's own
            # Submit or solved check)
            await self._until_one_is_done()
            return
        if task is None:  # each waits for a job under way on its site
            self._wake.clear()
            await self._sleep(POLL_SECONDS)
            return
        if self.updating:  # (the point of no return: no await since the last look, but said here too)
            return
        self.pressed.discard(task[1])
        self._first.discard(task[1])
        self.tasks.remove(task)
        kind, job_id = task
        run = self.runs[job_id]
        self._began += 1
        run.began, run.site, run.site_since = self._began, "", 0.0
        self._slots[job_id] = asyncio.get_running_loop().create_task(self._run_task(kind, run))
        self._save_queue()  # (under way now)
        if self._full():
            await self._until_one_is_done()  # (one at once: the job's whole pass, as ever)

    def _full(self) -> bool:
        """As many jobs under way as go at once."""
        return len(self._slots) >= self.at_once()

    def _goes_beside(self, task: tuple[str, int]) -> bool:
        """May this task begin beside as many jobs as go at once: a Submit the person pressed, or the job whose check
        they just solved in the desk's round (it carries on as they watch)? One more at most, and only with two or more
        at once: with one, each waits for the job under way's pass, as ever (the review of jobs at once)."""
        n = self.at_once()
        return n > 1 and len(self._slots) < n + 1 and (task[0] == "submit" or task[1] in self._first)

    def work_going(self) -> bool:
        """Is any job being filled, or able to start now? The alerts for bot checks and CAPTCHAs wait for this to be no
        (phone.py, the desk page's notices): one notice for all that wait, once nothing else is going. Read only."""
        if self._slots or any(r.status == "running" for r in self.runs.values()):
            return True
        if self.updating or self._blocker() is not None or self._in_round():
            return False
        for task in self.tasks:
            run = self.runs.get(task[1])
            if run is None or self.paused and task[1] not in self.pressed:
                continue
            if task[0] == "submit" or not (self._held_back(task) or self._resting(run)
                                           or self._left_on_site(run) is not None):
                return True
        return False

    def _may_go_beside(self) -> bool:
        return any(self._goes_beside(t) for t in self.tasks)

    async def _front_next(self) -> None:
        """A job whose tab wasn't brought to the front as it paused (the person was at another's: _bring_forward) is
        brought up once they're done there: the first to pause."""
        for job_id in [j for j in self._behind if j not in self.runs or self.runs[j].status != "needs_you"]:
            self._behind.discard(job_id)  # (resumed, skipped or sent meanwhile)
        waiting = [self.runs[j] for j in self._behind if j not in self._slots and not self.runs[j].blocking]
        if not waiting or self._person_at(None) is not None:
            return
        for r in waiting:  # (one brought up: the rest are on the desk's cards, never brought over it one by one)
            self._behind.discard(r.job_id)
        await self._bring_forward(min(waiting, key=lambda r: r.paused_at))

    async def _until_one_is_done(self) -> None:
        """Wait until a job under way is done (or the queue is woken: a setting changed, say)."""
        self._wake.clear()
        waiter = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({waiter, *self._slots.values()}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()

    async def _run_task(self, kind: str, run: Run) -> None:
        """One job's pass (or the Submit the person pressed), in a task and a browser view of its own: up to
        settings.jobs_at_once go at once, each in its own tab."""
        cancelled = False  # (the desk stopping, or the program ending: kept as it was, for the next start)
        spent = tally.begin()  # (where the pass's time goes, for its line in the history)
        cut = False  # (and its pass cut short by that, not ended by itself)
        broke = False  # (the browser closed, or the site didn't answer: autopilot's job is tried once more)
        began, at_once = time.time(), self.at_once()  # (for the pass's line in the desk's history)
        run.pass_steps = set()
        run.no_answer = False
        run.left_mark, run.left_tabs = (), []  # (a new pass: how it leaves its tab is seen as it ends)
        run.last_action = None  # (a new pass: a stop's record never names what an earlier one did)
        ended_as: tuple[str, str, str, str] | None = None  # (how its pages ended, before its stop's page was saved)
        try:
            with self.srv.browser.desk_view(run.job_id):
                held = self._hold_tools(run.job_id)
                try:
                    if kind != "submit":
                        run.inbox_since = 0.0  # (a new pass: its mail, if it waits on any, begins in this one)
                        await self._hold_for_site(run)
                        if self._mails(run):
                            # a job system that emails codes and links: any step before the application's first form may
                            # send one (Workday's sign-in drawn without its buttons, Oracle's email step): the inbox is
                            # this job's from its start until then (the review of jobs at once)
                            await self._take_inbox(run, step=False)
                    await self._strict(self._submit(run) if kind == "submit" else self._drive_again_if_redrawn(run))
                    await self._mark_as_left(run)
                    self._retry_later(run, kind)  # (the site's passing error: tried again later)
                    if run.retry_at or run.retry_on_start or run.site_gave_up:
                        await self._mark_stop_tab(run)
                    ended_as = (run.status, run.need, run.reason, run.code)
                    await self._strict(self._save_stop(run))
                    await self._keep_stop_boxes(run)
                except asyncio.CancelledError:
                    cancelled = cut = True
                    raise
                except TabClosed:
                    # (skipped, or marked applied, as it went: that stands)
                    if run.status not in ("skipped", "submitted"):
                        run.status, run.need, run.blocking = "failed", "", False
                        run.reason = "Its tab was closed. Press Try again to start this application again."
                        # (every tab goes with the browser: a pass the browser's closing cut short is picked up again
                        # after a restart, as one the desk's stopping cut short is)
                        run.cut_short = run.page is not None and self.srv.browser.lost(run.page) == "browser"
                        broke = run.cut_short
                        self._log(run, run.reason)
                except Exception as e:
                    if run.status not in ("skipped", "submitted"):
                        run.status, run.need = "failed", ""
                        # (the error itself goes in the log, which Report a problem sends; the card says what to do)
                        where = _site(run, {"url": run.url})
                        run.reason = (f"{_cap(where)} didn't answer in time, or the page changed under the desk. "
                                      "Press Try again. If it stops again, press Report a problem."
                                      if isinstance(e, (PlaywrightTimeout, asyncio.TimeoutError)) else
                                      e.said if isinstance(e, browser_module.BrowserHeld) else
                                      f"The desk ran into an error on {where}, so this application stopped. Press Try "
                                      "again. If it stops again, press Report a problem.")
                        self._log(run, f"stopped on an error: {_error_said(e)}")
                        broke = isinstance(e, (PlaywrightTimeout, asyncio.TimeoutError))
                        lost = self.srv.browser.lost(run.page) if run.page is not None else ""
                        if lost == "crashed":  # (Playwright: "Page crashed")
                            run.reason = "Its tab crashed. Press Try again to start this application again."
                        elif lost == "browser":
                            broke = True
                            # (Playwright: "Target page, context or browser has been closed", issue #112, note 36)
                            run.reason = ("The desk's browser window was closed. Press Try again "
                                          "to start this application again.")
                            run.cut_short = True
                        self._log(run, run.reason)
                    # (said in the log either way: a skipped or marked applied job's status stands,
                    # the error's still one)
                    logging.getLogger(__name__).warning("job %s stopped on an error", run.job_id, exc_info=True)
                finally:
                    self._give_back_tools(held)
                    run.inbox = False  # (a code it waits on now holds the others as the person's pause does)
                    # the desk was stopped part-way (or before the pass had begun its pages): kept as under way
                    if run.status == "running" or cancelled and kind != "submit" and run.status == "queued":
                        run.status, run.reason = ("failed",
                                                  "Stopped before it finished. Press Try again to go on with it.")
                        run.cut_short = cancelled
                    if kind == "submit" and not cancelled:
                        run.submit_pressed = False  # (the person's Submit has had its go)
                    run.updated = time.time()
            with contextlib.suppress(Exception):  # (a tab that won't close: never the job's surprise)
                if run.status == "skipped":  # skipped as its step went: a tab the step opened after the Skip
                    await self._close_job_tabs(run)
                await self._close_done_tabs()
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            if run.status not in ("queued", "running"):
                run.auto_trying = False  # (its try is over, however it ended: a pass that raised too)
            if self._slots.get(run.job_id) is asyncio.current_task():
                del self._slots[run.job_id]
            if self.stopped is not None and not cancelled and run.status == "needs_you":
                try:
                    self.stopped(run)
                except Exception:  # (its card waits for the person, as it would have)
                    logging.getLogger(__name__).warning("couldn't look over job %s's stop", run.job_id, exc_info=True)
            if not cancelled:  # (cut short: the queue stays as it was kept, this job under way in it)
                if run.status == "failed" and kind != "submit" and (run.maybe_in
                                                                    or run.maybe_sent and run.maybe_yours):
                    self._said_maybe_sent(run)
                self._step_unanswered(run)
                if (broke or run.no_answer) and kind != "submit":
                    self._again_later(run)
                self._save_queue()
            outcome, need, reason, code = run.status, run.need, run.reason, run.code
            if cut and outcome in ("failed", "queued", "running"):
                outcome = "stopped"
            elif outcome in ("queued", "running") and ended_as is not None:
                outcome, need, reason, code = ended_as  # (queued again as its stop's page was saved: a Resume then)
            if outcome == "submitted" and run.marked:
                outcome = "marked_applied"
            if ((run.retry_at or run.retry_on_start or run.site_gave_up)
                    and run.code in SITE_ERRORS):  # (the schedule's words are the card's alone)
                reason = run.retry_stop[0] or reason
            if (run.form_shapes and not config.never_submit()
                    and (outcome in ("ready", "submitted")
                         or outcome == "needs_you" and code in ("your_submit", "submit_not_allowed"))):
                with contextlib.suppress(Exception):
                    formseen.keep(_learn_place(run, run.url), run.form_shapes, time.strftime("%Y-%m-%d"))
                run.form_shapes = []
            run.parts = spent.said()
            if outcome in history.OUTCOMES:
                self._note_history(run, outcome, began, kind, at_once, need, reason, code)
            self._wake.set()

    # -------------------------------------------------------- jobs at once
    def _blocker(self) -> Run | None:
        """The job holding the queue for the person's hands (the first to pause, of those that do): one whose tab is up
        before those waiting their turn to be brought up (_behind), whose turn comes once it's done."""
        return min((r for r in self.runs.values() if r.blocking), key=lambda r: (r.job_id in self._behind, r.paused_at),
                   default=None)

    def _person_at(self, run: Run | None) -> Run | None:
        """The job whose tab the person is at for the desk, other than `run`: a round's, a pause holding the queue for
        their hands, or a sign-in or code the queue went on without that they're still at work in (anything done in its
        tab in the last RELEASE_IDLE seconds). No other job's tab is brought over it (_bring_forward, keep_front)."""
        return next((r for r in self._persons_tabs(run) if r is not run), None)

    def _persons_tabs(self, run: Run | None = None) -> Iterator[Run]:
        """The jobs whose tab the person may be at for the desk, the likeliest first: a round's, the pauses holding the
        queue for their hands (the first to pause first), then sign-ins and codes the queue went on without that they've
        been at work in since (_at_work_in). For `run`, a pause already holding the queue that waits its turn to be
        brought up (_behind) counts only when it paused before `run` did: the first of those comes up first, the next
        once it's done (the final check of jobs at once: two waiting so, each kept the other down for 45 minutes)."""
        if self._in_round() and (r := self.runs.get(self.round_job) if self.round_job is not None else None):
            yield r
        mine = run.paused_at if run is not None and run.status == "needs_you" and run.blocking else float("inf")
        yield from sorted((r for r in self.runs.values() if r.blocking
                           and (r.job_id not in self._behind or r.paused_at < mine)), key=lambda r: r.paused_at)
        yield from sorted((r for r in self.runs.values() if self._at_work_in(r)), key=lambda r: r.paused_at)

    @staticmethod
    def _at_work_in(run: Run) -> bool:
        """Is the person at work in a job's tab the queue went on without: a sign-in or code that's theirs, changed
        since it paused by something the desk didn't do (Run.active_at, _note_activity) in the last RELEASE_IDLE
        seconds? Never a wait that's the desk's own (a reset or verification email it reads from the inbox itself: the
        re-check of jobs at once, its tab was taken for the person's for a minute after every new Workday account)."""
        if not (run.left and run.status == "needs_you" and run.need in HANDS_ON):
            return False
        desks_own = run.need == "email_code" and (run.resetting and run.reset_waited or run.verifying)
        return (not desks_own and run.active_at > run.paused_at
                and time.time() - run.active_at < RELEASE_IDLE + SLOW_POLL_SECONDS)

    def _front_tab(self) -> Any:
        """The tab the person is at for the desk (BrowserSession.keep_front), if any: never one waiting its turn to be
        brought up (_behind), but the one they're at instead."""
        quiet = _quiet_browser()
        for r in self._persons_tabs():
            if quiet and r.job_id not in self._shown and r.job_id != self.round_job and not self._at_work_in(r):
                continue  # (never brought up by the desk itself: only a tab the person went to, or is at work in)
            page = r.page if r.job_id not in self._behind else None
            if page is not None and not page.is_closed():
                return page
        return None

    def _mails(self, run: Run) -> bool:
        """Is the job on a job system that emails codes or links (an account's, a sign-in's)?"""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        return any(detect_ats(u) in mailbox.ATS_MAIL_DOMAINS for u in (run.url, job.get("url"), job.get("apply_url"))
                   if u)

    def _under_way(self) -> list[Run]:
        return [self.runs[j] for j in list(self._slots) if j in self.runs]

    def _site_key(self, url: str) -> str:
        """A page's site, as jobs at once keep to one each: a job system's host (one employer's Workday, not
        another's), or an employer's own domain ("acme.com" for careers.acme.com and jobs.acme.com)."""
        host = (urlparse(url or "").hostname or "").lower()
        if not host:
            return ""
        return host if shared_system(url) is not None else mailbox.site_domain(host)

    def _sites(self, run: Run) -> set[str]:
        """Where a job is, or may go: its employer, its posting's and application's sites, where it paused, and its
        tab's now; and the posting, shared with every job that may be the same one (Tracker.linked: an Indeed job and
        the employer's posting kept apart), so two of those are never under way at once (the review of 0.3.206: both
        passed the card as each other was still saved, and both were filled)."""
        t = self.srv.tracker()
        job = t.get(run.job_id, with_description=False) or {}
        urls = [run.url, job.get("url"), job.get("apply_url"), f"https://{run.paused_host}/" if run.paused_host else ""]
        if run.page is not None and not run.page.is_closed():
            urls.append(run.page.url)
        sites = {self._site_key(u) for u in urls if u} - {""}
        company = norm(str(run.company or job.get("company") or ""))
        postings = {f"posting:{j}" for j in (run.job_id, *t.linked(run.job_id))}
        return sites | postings | ({f"employer:{company}"} if company else set())

    def _site_free(self, job_id: int) -> bool:
        """May this job begin now: no job under way is at its employer or on its sites (one at a time on a site: its
        sign-ins, accounts, password resets and emailed codes are the site's own), nor one the queue went on without
        that waits on its site (not just its employer) for the person's sign-in or emailed code (Don't wait for me,
        Later: another job there would try the same refused password, or bring on another code; the review of 0.3.240),
        unless the person pressed for this one (their Carry on, their answers, a check solved in the round). One held
        so says why on its card."""
        run = self.runs.get(job_id)
        if run is None or job_id in self._slots:
            return run is None
        if self._held_at_site(run) or self._held_resting(run):
            return False
        under_way = self._under_way()
        if not under_way:
            return True
        mine = self._sites(run)
        return not any(mine & self._sites(other) for other in under_way)

    def _left_on_site(self, run: Run) -> Run | None:
        """The job the queue went on without that waits on this one's site for the person's sign-in or emailed code
        (_held_at_site), or that waits on a bot check at this one's employer (one wall, one check:
        another job there would meet the same check, so it waits until that one is past it, skipped or removed), if
        any: read only. A job itself waiting on a check is held only by one that began waiting before it did, so two
        never wait on each other."""
        if run.job_id in self.pressed or run.job_id in self._first:
            return None
        sign_ins = [r for r in self.runs.values() if r is not run and r.left and r.status == "needs_you"
                    and r.need in HANDS_ON]
        here = {key for key in self._sites(run) if not key.startswith("employer:")} if sign_ins else set()
        holder = next((other for other in sign_ins if here & self._sites(other)), None)
        if holder is not None:
            return holder
        # (a bot check alone: a form's CAPTCHA before Submit is already filled, and the others there can be too. By the
        # employer, never the host: Lever's or Greenhouse's one host is every employer's, the review of Dec 14)
        walls = [r for r in self.runs.values() if r is not run and r.status == "needs_you"
                 and (r.need == "bot_check" or r.wall and r.need == "restarted" and run.by == "autopilot")
                 and not (run.status == "needs_you" and r.paused_at > run.paused_at)]
        if not walls:
            return None
        mine = {key for key in self._sites(run) if key.startswith(("employer:", "posting:"))}
        return next((other for other in walls if mine & self._sites(other)), None)

    def _held_at_site(self, run: Run) -> bool:
        """Does a job the queue went on without wait on this one's site for the person's sign-in or emailed code, or on
        a check (_site_free)? Said on its card while it does, and no more once it doesn't."""
        holder = self._left_on_site(run)
        if holder is not None and (holder.need == "bot_check" or holder.wall and holder.need == "restarted"):
            who = f"{holder.company}'s site" if holder.company else "The site"
            run.reason = f"Waiting: {who}{_HELD_AT_CHECK}"
        elif holder is not None:
            what = "sign-in" if holder.need == "sign_in" else "emailed code"
            run.reason = f"Waiting: {holder.company or 'another job'}'s {what} {_HELD_AT_SITE}"
        elif run.reason.endswith((_HELD_AT_SITE, _HELD_AT_CHECK)):
            run.reason = ""
        return holder is not None

    def _resting(self, run: Run) -> bool:
        """Is this autopilot's job, not pressed by the person, at an employer that is resting?"""
        return (run.by == "autopilot" and run.job_id not in self.pressed and run.job_id not in self._first
                and self.employer_rests(run.company))

    def _held_resting(self, run: Run) -> bool:
        """Is this job held while its employer rests (said on its card while it is, and no more once it isn't)?"""
        if self._resting(run):
            run.reason = f"Waiting: {run.company or 'the employer'}'s {_HELD_RESTING}"
            return True
        if run.reason.endswith(_HELD_RESTING):
            run.reason = ""
        return False

    def _site_holds_said(self) -> None:
        """Each queued job's "waits for you on its card" (_held_at_site) said again as things stand now, between jobs:
        the job left on its site may be past its stop, skipped or marked applied since, while the jobs under way fill
        every slot (the review of 0.3.240)."""
        for run in [r for r in self.runs.values() if r.status == "queued"]:
            if run.reason.endswith((_HELD_AT_SITE, _HELD_AT_CHECK)):
                self._held_at_site(run)
            elif run.reason.endswith(_HELD_RESTING):
                self._held_resting(run)

    def _submit_free(self, job_id: int) -> bool:
        """May the Submit the person pressed go now? It presses Submit in its own tab alone: never while another job
        under way is in a step that may email the person on the very host its tab is on (a sign-in there, say), but
        beside any other job at its site (the review of jobs at once)."""
        run = self.runs.get(job_id)
        if run is None or job_id in self._slots:
            return run is None
        page = run.page if run.page is not None and not run.page.is_closed() else None
        host = host_of(page.url if page is not None else run.url)
        return not any(o.inbox and host and host_of(o.page.url if o.page is not None and not o.page.is_closed()
                                                     else o.url) == host
                       for o in self._under_way() if o is not run)

    def _site_holder(self, run: Run) -> Run | None:
        """Another job under way that got to the site this job's tab is on first (two employers' applications can lead
        to one job system's host): this one waits for it there. Never one in a step that may email the person: the
        other may be waiting for that."""
        page = run.page if run.page is not None and not run.page.is_closed() else None
        site = self._site_key(page.url if page is not None else run.url)
        if site != run.site:
            run.site, run.site_since = site, time.monotonic()
        if not site or run.inbox:
            return None
        return next((o for o in self._under_way() if o is not run and o.site == site
                     and (o.site_since, o.began) < (run.site_since, run.began)), None)

    @tally.timed("turn")
    async def _hold_for_site(self, run: Run) -> float:
        """Before each step of a job under way: wait while another job got to this one's site first (never one in a
        step that may email the person: _site_holder). The person's pauses and rounds hold no job under way: those go
        on in their tabs, never brought to the front over the person's (_bring_forward, keep_front), and only new jobs
        wait (the review of jobs at once: a job held for a round kept its place, and the person's Submit waited for
        the whole round). Returns the seconds waited (a pass's own time doesn't count them), 0 for none."""
        began, said = time.monotonic(), ""
        try:
            while run.status not in ("skipped", "submitted"):
                o = self._site_holder(run)
                if o is None:
                    break
                why = f"{o.company or 'another job'} is on the same site"
                if why != said:
                    said = why
                    self._log(run, f"waiting: {why}; this one carries on after that")
                self._waiting.add(run.job_id)
                await asyncio.sleep(max(POLL_SECONDS / 3, 0.05))
        finally:
            self._waiting.discard(run.job_id)
        return time.monotonic() - began if said else 0.0

    def _inbox_holder(self, run: Run) -> Run | None:
        """Another job under way in a step that may email the person (Run.inbox), if any. One still "queued" counts
        too: it takes the inbox as its pass begins, a few looks before it's said to be running (_drive)."""
        return next((o for o in self._under_way()
                     if o is not run and o.inbox and o.status in ("queued", "running")), None)

    def _reads_mail(self, run: Run) -> bool:
        """Can the desk read this job's emailed code itself: from the inbox (the email app password), or Claude from
        the person's Gmail (settings.email_codes, while it watches; never a password reset's email)?"""
        return self.mail_login() is not None or (not run.resetting and self._email_codes_on()
                                                  and self.claude_watching())

    def _desk_reads_code(self, run: Run) -> bool:
        """Is the desk reading this job's emailed code itself (_reads_mail), the code not in yet and its window not
        over, or just typed by the desk, its page still settling (DESK_SETTLE: it carries on from there, at the front)?
        Then "Don't wait for me" holds the queue for it still (_pause)."""
        looking = not run.mail_done and _mail_waited(run) <= MAIL_WINDOW
        settling = run.mail_done and time.time() - run.desk_at <= DESK_SETTLE
        return run.need == "email_code" and (looking or settling) and self._reads_mail(run)

    def mail_wait(self, run: Run) -> tuple[str, str]:
        """How a job waiting on an email is shown (the desk's page, phone alerts): ("reading", words) while the desk
        reads the inbox for it itself (_desk_reads_code) and less than MAIL_READ_QUIET of its wait has gone, never once
        put to the person; ("late", words) once it has been put to them for this wait; ("unread", words) when every
        look the desk made in the inbox for this wait failed (mail_problem says why); ("", "") for any other job, or
        one whose inbox the desk can't read at all (not set up: its card says to enter the code, as before). Reads only
        what the applier knows: it never looks in the inbox, and leaves mail_problem as it was."""
        if run.status != "needs_you" or run.need != "email_code" or run.mail_texted:
            return "", ""
        problem = self.mail_problem
        try:
            want = "reset" if run.code == "reset_pending" or run.resetting else (
                "link" if run.code == "verify_pending" else "code")
            if problem and run.mail_looked >= run.paused_at and run.mail_looks == 0:
                run.mail_told = True  # (this wait's own look failed: the person's at once)
                return "unread", problem
            if run.mail_theirs and not run.mail_told:
                return "", ""
            if not self._reads_mail(run) and not run.mail_told:
                run.mail_theirs = True  # (not set up, or Claude not watching: theirs for this wait, as shown first)
                return "", ""
            if self.mail_login() is None and (note := self.gmail_note(run.job_id)):
                run.mail_told = True
                return "late", note
            reads = self._desk_reads_code(run)
            # (by the clock since the pause: the inbox's own wait stands still while its looks are held off)
            if reads and not run.mail_told and time.time() - run.paused_at <= MAIL_READ_QUIET:
                return "reading", READING_SAYS[want]
            run.mail_told = True
            if run.mail_done:
                return "late", (f"The desk entered the emailed code, but {_site(run, {'url': run.url})} hasn't moved "
                                "on. Check it in the desk's browser window, then press Carry on.")
            return "late", _late_says(want, still=reads)
        finally:
            self.mail_problem = problem

    def _hands_on(self, run: Run) -> Run | None:
        """Another job holding the queue for the person's sign-in or emailed code (an email step of theirs, in its
        tab), if any."""
        return min((r for r in self.runs.values() if r is not run and r.blocking and r.need in HANDS_ON),
                   key=lambda r: r.paused_at, default=None)

    @tally.timed("inbox")
    async def _take_inbox(self, run: Run, step: bool = True) -> float:
        """Before a step that may email the person (a sign-in, making an account, a password reset, an emailed code):
        one job at a time is in such steps, one under way until it's into its application (or its pass ends), or one
        holding the queue for the person's sign-in or code. The inbox is one: a code meant for one job is never
        another's. Returns the seconds waited, 0 for none."""
        began, waited, said, before = time.monotonic(), False, "", run.reason
        try:
            while run.status not in ("skipped", "submitted"):
                other = self._inbox_holder(run) or self._hands_on(run)
                if other is None:
                    break
                why = f"{other.company or 'another job'} is signing in or waiting on an email"
                if why != said:
                    # (which job, on the card meanwhile; the job's log, which a report or a note on it carries, names
                    # no other job's employer: the owner's note 51, Oct 20, an anonymous report named another one)
                    if not said:
                        self._log(run, "waiting: another job is signing in or waiting on an email; this one carries "
                                  "on after that")
                    said = why
                    run.reason = f"Waiting: {why}. This one carries on after that."
                waited = True
                self._waiting.add(run.job_id)
                await asyncio.sleep(max(POLL_SECONDS / 3, 0.05))
        finally:
            self._waiting.discard(run.job_id)
            if said and run.reason == f"Waiting: {said}. This one carries on after that.":
                run.reason = before
        if not run.inbox:
            run.inbox = True
            self._inbox_gen += 1
            self._inbox_takes.append((time.time(), run.job_id))
        if step and not run.inbox_since:
            # (a step that may email: its code is sent from here on, the job's own mail. Never as a pass begins on a
            # system that emails (step False): mail from before its step then is no more its own than on its own: the
            # re-check of jobs at once, an earlier job's code found as this one's)
            run.inbox_since = time.time()
        return time.monotonic() - began if waited else 0.0

    async def _close_done_tabs(self) -> None:
        """Close the tabs of jobs that went in, but the newest DONE_TABS_KEPT. With one tab per
        job, a long queue left dozens open (a long live run's Chrome crashed with them, Oct 2026).
        A job waiting on the person, ready for their Submit, or failed (Resume carries on in its
        tab) keeps its tab with the work in it."""
        done = sorted((r for r in self.runs.values() if r.status == "submitted" and r.page is not None),
                      key=lambda r: r.updated, reverse=True)
        closing = done[DONE_TABS_KEPT:]
        # never a tab another job still has (each job opens its own, but a tab never goes twice)
        gone = {r.job_id for r in closing}
        kept = {t for r in self.runs.values() if r.job_id not in gone and r.page is not None
                for t in self.srv.browser.lineage(r.page)}
        for run in closing:
            for tab in self.srv.browser.lineage(run.page):  # its application tab, and the tab that opened it
                if tab not in kept and not tab.is_closed():
                    with contextlib.suppress(Exception):
                        await tab.close()
            run.page = None

    def _stop_for_what_is_left(self, run: Run, gaps: str, pending: list[dict[str, Any]],
                               missing_files: list[dict[str, Any]], gap_code: str = "profile_gap") -> bool:
        """Pause a filled page for what it still needs, if anything: a file the profile doesn't
        point to, entries the profile lacks (gaps, its stop code `gap_code`: _entry_gaps'), questions
        it doesn't answer, or boxes the desk couldn't fill. The questions come along on each card, so
        they can be answered meanwhile. True when it paused."""
        unfilled, pending = _unfilled(pending)
        asks = [q for q in pending if not q.get("in_browser")]  # (the rest is theirs to fill in the browser)
        more = _more_boxes_said(pending)
        couldnt = (f" {more}, then press Carry on." if more else "") + (
            f" {_couldnt_fill(unfilled)}" if unfilled else "")
        # a file for one of the profile's other documents (transcripts, a reference list, certificates: NSHE's Workday
        # and Las Vegas Valley Water District's, the live check) that it has none of: the slot to fill is named, or the
        # person attaches it
        slotted = [f for f in missing_files if documents_asked(f)]
        folder = None
        if slotted:
            with contextlib.suppress(Exception):  # (the job's folder: why its references page isn't there)
                folder = Path((self.srv.tracker().get(run.job_id) or {})["folder"])
        # a file the profile has no place for (only a resume and a cover letter: NSU's Workday "Reference Contact
        # Information", live run 144) is the person's to attach, named; never "set documents.resume" for it. So is one
        # whose words name one of its other documents but that the desk doesn't give it to (a "Reference Release
        # Form", an "Attach" under "Reference Information"): where the profile has that document, it isn't said to have
        # no place for it
        prof = config.Profile.load()
        others = [f for f in missing_files if f not in slotted and not _PROFILE_FILE.search(f.get("label") or "")
                  and (_OTHER_FILE.search(f.get("label") or "") or documents_named(f))]
        documents = [f for f in missing_files if f not in others and f not in slotted]
        named = " and ".join(f"“{clean_label(f.get('label') or '').rstrip(' .')}”" for f in others)
        attach = f"attach {'it' if len(others) == 1 else 'them'} in the desk's browser window"
        held = any(prof.document_files(s) or s == "references" and prof.references()
                   for f in others for s in documents_named(f))
        noplace = "a file the desk doesn't attach by itself" if held else "a file your profile has no place for"
        # (a resume the profile hasn't got: none, or saved only since the page was filled)
        resumes = [f for f in documents if _a_resume(f)] if (
            not prof.document_files("resume") or run.filled_with not in (None, config.answers_key())) else []
        only = bool(resumes) and len(resumes) == len(missing_files) and not gaps and not couldnt
        if only:
            self._pause(run, "stuck", "The form wants a file (" + ", ".join(str(f["label"]) for f in documents)
                        + ") and your profile doesn't have one." + _also_asks(len(asks))
                        + f" {ADD_RESUME_ASKS if asks else ADD_RESUME}", pending, code="profile_gap")
        elif missing_files:
            self._pause(run, "stuck", ("The form wants a file (" + ", ".join(f["label"] for f in documents)
                                       + ") and your profile doesn't have one. Add it in Settings, under "
                                       "Resume and documents, then press Carry on."
                                       + (f" It also wants {_slots_said(slotted, False, folder)}."
                                          if slotted else "")
                                       + (f" It also wants {noplace}: {named}: {attach}." if others else "")
                                       if documents else
                                       f"The form wants {_slots_said(slotted, True, folder)}"
                                       + (f" It also wants {noplace}: {named}: {attach}." if others else "")
                                       if slotted else
                                       f"The form wants {noplace}: {named}. "
                                       f"{attach[0].upper()}{attach[1:]}, then press Carry on.")
                        + (f" {gaps}" if gaps else "")
                        + _also_asks(len(asks))
                        + couldnt, pending, code="profile_gap")
        elif gaps:
            self._pause(run, "stuck",
                        gaps + _also_asks(len(asks), "other question")
                        + couldnt, pending, code=gap_code)
        elif pending and not asks:
            self._pause(run, "stuck", (f"{_couldnt_fill(unfilled)} " if unfilled else "")
                        + f"{more}, then press Carry on.", pending, code="questions")
        elif pending:
            self._pause(run, "questions", _asks_said(asks)
                        + couldnt, pending, code="questions")
        elif unfilled:
            late = _fill_timed_out(unfilled)
            self._pause(run, "stuck", f"Fill in {_unfilled_names(unfilled)} in the desk's browser window, then press "
                                      "Carry on here; or press Carry on now and the desk tries again. The desk "
                                      f"couldn't fill {'it' if len(unfilled) == 1 else 'them'}"
                                      + (" (the page didn't respond in time)." if late else "."),
                        code="box_not_filled")
        else:
            return False
        if resumes:
            run.wants_resume = "only" if only else "more"
        return True

    def _stop_for_left_empty(self, run: Run, data: dict[str, Any], left: list[dict[str, Any]],
                             filled: set[str]) -> None:
        """Pause a page for its required boxes still empty once the desk has filled it twice (_left_empty): its Next
        is never pressed past them, nor the job called ready. The boxes go on the questions card, each said for what
        it is (one the desk filled that the page didn't keep, `filled`; one holding what the page's own rules refuse;
        one nothing answered), and an answer given there goes in as any card's does. A file box is the person's to
        attach in the browser window."""
        whose = _whose(run, data)
        files = [f for f in left if f.get("kind") == "file"]
        boxes = [f for f in left if f.get("kind") != "file"]
        # (a box to tick the profile's no left unticked wasn't lost: a required one is theirs to say, ticked or not)
        lost = [f for f in boxes if str(f.get("id")) in filled and f.get("kind") != "checkbox"]
        refused = [f for f in boxes if f.get("bad") and not is_empty_value(f.get("value")) and f not in lost]
        questions = [{**asked_with(f, _QUESTION_KEYS), "required": True,
                      **({"error": "the page didn't keep what was filled in"} if f in lost
                         else {"error": "the page doesn't take what's in it"} if f in refused else {})}
                     for f in boxes]
        questions = self._boxes_asked(run, data, questions)
        them = "it" if len(boxes) == 1 else "them"
        more = _more_boxes_said(questions)
        lead = (f"{more}, then press Carry on." if boxes and all(q.get("in_browser") for q in questions) else
                f"Answer {them} here and the desk fills {them} in, or fill {them} in in the desk's browser window "
                "and press Carry on." + (f" {more}, then press Carry on." if more else "") if boxes
                else f"Attach the file {_left_said(files)} wants in the desk's browser window, then press Carry on.")
        self._pause(run, "questions" if any(not q.get("in_browser") for q in questions) else "stuck",
                    lead + f" {_cap(whose)} page still has {_boxes_said(len(left))} empty ({_left_said(left)})"
                    + (f"; I filled {_left_said(lost)}, but the page didn't keep {'it' if len(lost) == 1 else 'them'}"
                       if lost else "")
                    + (f"; the page doesn't take what's in {_left_said(refused)}" if refused else "") + "."
                    + "".join(f" The site turned down the file put in {_left_said([f])}: \u201c{f['refused']}\u201d."
                              for f in files if f.get("refused"))
                    + (f" Attach the file {_left_said(files)} wants there too, then press Carry on."
                       if files and boxes else ""),
                    questions,
                    code="box_not_filled" if lost or files and not boxes else "box_refused_answer" if refused
                    else "questions")

    def _hold_tools(self, job_id: int) -> tuple[Any, Any, Any]:
        """Take the browser tools for one of this job's steps: Claude's calls that act in the
        browser wait meanwhile (server._desk_driving). Returns what to give back."""
        browser = self.srv.browser
        held = (job_id, browser.current_tab, browser.current_job_id)
        self._driving.append(job_id)
        return held

    def _give_back_tools(self, held: tuple[Any, Any, Any]) -> None:
        """Hand the tools back on the tab, and with the job, they had before: Claude may be at
        work in a tab of its own, and its next fill or click mustn't land in this job's tab."""
        mine, tab, job_id = held
        with contextlib.suppress(ValueError):  # (set straight by hand meanwhile: current)
            self._driving.remove(mine)
        browser = self.srv.browser
        if tab is not None and browser.use_tab(tab):
            browser.current_job_id = job_id

    async def _strict(self, step: Any) -> Any:
        """Run a job's step with the browser held to that job's tab (and tabs it opens)."""
        browser = self.srv.browser
        browser.strict_tabs = True
        try:
            return await step
        finally:
            browser.strict_tabs = False

    async def _sleep(self, seconds: float) -> None:
        """Wait `seconds`, or until something wakes the queue. (Not asyncio.wait_for, which on Python 3.10 drops a
        stop that comes as the wake does: stop.)"""
        waiter = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({waiter}, timeout=seconds)
        finally:
            waiter.cancel()

    async def _moved_on(self, run: Run) -> bool:
        """Has the person got the paused tab past its sign-in, check or code? Only on the
        same site, or on into an application system: a tab they've taken to their webmail
        or a sign-in provider isn't the application moving on."""
        if run.page is None or self.srv.browser.lost(run.page):
            return True  # they closed it (or it crashed, or the browser with it): start the job again
        # read without taking over the tools' tab: Claude may be using them meanwhile
        data, text = await self.srv.browser.peek(run.page)
        self._note_activity(run, data)
        return self._twice(run, self._looks_past(run, data, text))

    @staticmethod
    def _note_activity(run: Run, data: dict[str, Any]) -> None:
        """The address and what's in the boxes of a paused tab, as looked at: a change is the person at work in it (a
        bot check that reloads itself with a new token in its address isn't, nor the desk's own code typed there or
        link opened, while its page settles: the re-check of jobs at once, the person taken to be at that tab). Its code
        box holding another code than the desk's is the person's, settled or not (one the site turned down, the right
        one put in by them: the final check of jobs at once)."""
        mark = _tab_mark(data)
        settling = time.time() - run.desk_at <= DESK_SETTLE
        if settling and run.desk_code:
            typed = "".join(str(f.get("value") or "") for f in data.get("fields") or [] if _code_box(f))
            settling = not typed.strip() or _code_mark(typed) == run.desk_code  # (emptied by the site: not theirs)
        if run.tab_mark and mark != run.tab_mark and not settling:
            run.active_at = time.time()
        run.tab_mark = mark

    # --------------------------- a step's button that may have sent the application
    def _may_send(self, run: Run, data: dict[str, Any], button: str, email: bool = False, over: bool = False,
                  yours: bool = False, follows: bool = False) -> None:
        """A step's button is about to be pressed on the application's page (`data`), or its Submit was with no
        confirmation: until a further step of it shows (_step_shown), the press may have sent it. `yours`: the
        person's own press. `email`: a step that only asks for an email (one after a step of the application's own may
        be its last all the same); `over`: the button of a window over the page, which a press before it may have
        opened, so that one's step is what the next page is held against; `follows`: the page says that another step
        follows this one's button. Autopilot's job, which a restart fills again otherwise, is kept in the queue file so
        before the press, and counted against its limits (_count_step); not kept, it isn't pressed (_NotKept). The
        person's own is kept so too, for its card after a restart, which presses nothing that may send it either way."""
        before = run.maybe
        if not (over and run.maybe_sent):
            # (an earlier press that may have sent it still counts, until a further step shows)
            run.maybe_step = follows and not (run.maybe_sent and not run.maybe_email and not run.maybe_step)
            run.maybe_email = email and (not run.maybe_from or run.maybe_email)
            run.maybe_from, run.maybe_said = _step_place(data), tuple(_flagged(data))
        run.maybe_sent, run.maybe_theirs, run.maybe_at = button.strip() or "a button", False, time.monotonic()
        run.maybe_yours = yours
        if _app_fields(data):
            run.first_step = run.first_step or _step_asks(data)
        if run.by == "autopilot" and not (self._count_step(run) and self._save_queue()):
            self._sent_nothing(run, before)
            raise _NotKept
        if run.by != "autopilot" and run.maybe_in:
            self._save_queue()

    def _count_step(self, run: Run) -> bool:
        """Autopilot's job whose step's button may have sent it counts in the ledger of sends as a Submit's press does
        (one Submit was pressed for counts so already), and no longer once that press sent nothing; one pressed on a
        page that said another step follows never does. False where that couldn't be kept."""
        try:
            if run.may_have_sent and not run.maybe_step:
                self.srv.tracker().step_pressed(run.job_id, "person" if run.maybe_yours else run.by, self.clock())
            else:
                self.srv.tracker().step_over(run.job_id, sent=False)
            return True
        except sqlite3.Error:
            logging.getLogger(__name__).warning("couldn't keep job %s's press", run.job_id, exc_info=True)
            return False

    def _step_unanswered(self, run: Run) -> None:
        """The desk stopped after such a press with no further step of the application seen: it is one of the sends that
        showed no confirmation. Not where it is still being filled: a question on its card, or its Submit to press."""
        if run.may_have_sent and run.status != "ready" and not run.questions:
            with contextlib.suppress(sqlite3.Error):
                self.srv.tracker().step_over(run.job_id, sent=True)

    def _left_to_them(self, run: Run) -> tuple[str, str]:
        """Why what may send autopilot's job is the person's to press just now, as a send by itself is asked (_filled,
        _submit, Tracker.may_press): for the job's log, and for its card where that doesn't say it already. ("", "")
        while autopilot may send it."""
        if not self.settings_read():  # (first: it takes up what another desk turned off)
            return "can't read its settings just now", ""
        if not self.first_checked():
            return ("sends nothing before you have checked a first application",
                    FIRST_CHECK_SAYS)
        if run.led_off:
            return "leaves what may send this one a second time to you", ""
        if (run.pressed_before or run.filled_again or run.retry_held or run.carried_held or run.entries_short
                or run.draft_changed or run.kept_unchecked or run.end_shown):
            return "leaves the sending of this one to you", ""
        if not self.auto_submit:
            return "sends nothing while Submit for me is off", "Submit for me is off, so it waits for your Submit."
        if not run.submit:
            return "leaves the sending of this one to you", ""
        if stopped := self._send_stopped():
            return "may not send just now", stopped
        try:
            code = self.srv.tracker().held(run.job_id, self.daily_cap, self.per_employer_week, self.clock())
        except sqlite3.Error:
            code = "unread"
        return ("may not send just now", held_says(code, self.daily_cap, self.per_employer_week)) if code else ("", "")

    def _step_held(self, run: Run, data: dict[str, Any]) -> tuple[str, str]:
        """Why a step's button that may send this job is the person's to press just now, as _left_to_them says it:
        autopilot's job where that one may not be sent by itself, and anyone's that is filled again after it may have
        gone in, or after a restart, or whose resume the desk made before what it's made of changed. ("", "") where it
        isn't, and on the step they pressed Submit for."""
        if run.step_theirs and run.step_theirs == _this_step(data):
            return "", ""
        if run.by == "autopilot":
            held = self._left_to_them(run)
        else:
            held = ("this application is filled again, so what may send it is yours to press", "") if run.filled_again \
                else ("", "")
        if not held[0] and self._made_before(run):
            since = "as its resume may be from before you changed what it is made of"
            return (f"leaves what may send this one to you, {since}" if run.by == "autopilot"
                    else f"what may send this application is yours to press, {since}"), ""
        return held

    async def _waits_first(self, run: Run, data: dict[str, Any], button: dict[str, Any],
                           follows: bool | None = None) -> bool:
        """A job that may not be sent by itself now (_step_held): may this step's button itself be what sends it (a
        site whose last step's Continue does), as the page doesn't say that another step follows (`follows`)? Then
        it's the person's to press."""
        return bool(self._step_held(run, data)[0]) and not (
            await self._says_more(data, button) if follows is None else follows)

    async def _says_more(self, data: dict[str, Any], button: dict[str, Any]) -> bool:
        """Does the page say that another step follows this step's button (_another_follows)?"""
        words, left = "", None
        with contextlib.suppress(Exception):  # (whole: which step it is may stand under a long form)
            words = await self.srv.browser.all_words(PAGE_WORDS)
            states = [state for _, state in bar] if (bar := await self.srv.browser.steps_bar()) else []
            left = ([name for name, _ in bar[states.index("current") + 1:]] if "current" in states
                    else await self.srv.browser.steps_left(str(button["id"])))
        return _another_follows(data, button, words, left)

    async def _at_the_press(self, run: Run, data: dict[str, Any], follows: bool) -> _Then:
        """Asked again right before a press that may send the application, nothing awaited between this and the press's
        own record (_may_send), so that of two jobs at once the second counts the first's. The person turned it down
        meanwhile, wherever they said it, or that can't be told: STOP. A pause, a switch turned off or a limit reached
        since the step was judged: AGAIN, and it's judged anew."""
        if run.status in ("skipped", "submitted"):
            return _Then.STOP
        try:
            said = self._says_no(run.job_id)
        except sqlite3.Error:
            if follows:
                return _Then.ON
            self._pause(run, "stuck", "The desk couldn't read its job list just now, so it didn't press a button that "
                        "may send this application: you may have turned the job down meanwhile. Press Carry on to go "
                        "on with it.", code="not_submitted")
            return _Then.STOP
        if said in ("skipped", "not_interested") and run.maybe_in and not run.maybe_step:
            self._said_maybe_sent(run)  # (pressed on this step already: whether that sent it comes first)
            return _Then.STOP
        if said and await self._turned_down(run):
            return _Then.STOP
        return _Then.AGAIN if not follows and self._step_held(run, data)[0] else _Then.ON

    def _sent_nothing(self, run: Run, before: tuple[Any, ...] | None = None) -> None:
        """That press sent nothing (a further step showed), or wasn't made: then `before` (Run.maybe), as it was until
        then."""
        (run.maybe_sent, run.maybe_from, run.maybe_email, run.maybe_theirs, run.maybe_at,
         run.maybe_said, run.maybe_yours, run.maybe_step) = before or (
            "", run.maybe_from, run.maybe_email, False, 0.0, (), False, False)
        if before is None:
            run.not_gone, run.said_in, run.listed = (), "", ("", frozenset())
        if run.by == "autopilot":
            self._count_step(run)
        self._save_queue()

    def _step_shown(self, run: Run, ps: _Pass, data: dict[str, Any], text: str) -> None:
        """The page as the pass looks at it, after a press that may have sent the application: does it show that nothing
        was sent? A further step of it (_goes_on_with_it), on the same site and none this pass pressed on before; or the
        very step pressed on, marked with something wrong it didn't say before. Never while a window the desk may answer
        is open over the page (its heading joins the page's, and its button may be what sends it), nor at the same
        address with the same boxes as before the press. In doubt it may have gone: the person is asked."""
        if not run.maybe_sent or _notice(data) is not None:
            return
        place, (url, heads, boxes) = _step_place(data), run.maybe_from
        if host_of(place[0]) != host_of(url):
            return
        if (_step_page(data) == _step_page({"url": url, "headings": heads}) and _app_fields(data)
                and set(_flagged(data)) - set(run.maybe_said)):
            return self._sent_nothing(run)
        been = {(k[0], k[1], k[4]) for k in ps.pressed[ps.since:] if len(k) > 4}
        if (place[0], place[2]) != (url, boxes) and place not in been and _goes_on_with_it(data, text):
            if run.step_theirs != _this_step(data) or not set(_flagged(data)) - set(run.maybe_said):
                run.step_theirs = ()  # (a further step: what may send it is judged anew there)
            self._sent_nothing(run)

    async def _still_at_it(self, run: Run, data: dict[str, Any]) -> _Then:
        """A step's button about to be pressed on the step it was pressed on already, the page showing nothing since
        (a slow last step was sent two to four times so). Where that press sent the site something, the page is given
        time to go on: AGAIN once it changes. Still as it was, STOP, the person asked whether it went in, whoever's
        job it is (the owner's call, Dec 31: the person's own was pressed again once the site had answered). ON where
        nothing was sent (a press the page lost, or one the site turned down), on a step its page says isn't the last,
        for the person's job where its page said that another step follows, once the site has answered, on one that only
        asks for an email, and after the person's own Carry on."""
        place = _step_place(data)
        if (not run.maybe_sent or run.maybe_email or run.maybe_theirs or not run.maybe_from
                or (place[0], place[2]) != (run.maybe_from[0], run.maybe_from[2])
                or any(int(m[1]) < int(m[2]) for h in place[1] for m in _STEP_OF.finditer(str(h)))
                or not sent_since(run.page, run.maybe_at)):
            return _Then.ON

        async def gone_on() -> bool:
            now, _ = await self._look(text=False)
            return bool(_step_place(now) != place or now.get("challenge")
                        or set(_flagged(now)) - set(_flagged(data)))

        pressed = f"\u201c{_short(run.maybe_sent)}\u201d"
        self._log(run, f"you pressed {pressed} yourself, so I'm waiting for the site rather than press it too"
                  if run.maybe_yours else
                  f"the site was sent something by {pressed} and hasn't gone on, so I'm waiting before I press it "
                  "again")
        if await self._until(max(run.maybe_at + STEP_SAVE_WAIT - time.monotonic(), 0), WAIT_STEP, gone_on):
            return _Then.AGAIN
        went = sent_since(run.page, run.maybe_at)
        if went and (went == "waiting" or run.by == "autopilot" or run.may_resend):
            await self._bring_forward(run)
            self._said_maybe_sent(run, _flagged(data))
            return _Then.STOP
        return _Then.ON

    async def _theirs_first(self, run: Run, data: dict[str, Any], button: dict[str, Any],
                            typing: bool = True) -> _Then:
        """The desk is about to press this button of a job it may send by itself (a step's, on the page as `data` read
        it). Has the person been at work in its page (_hear)? Where they pressed that button themselves, it isn't
        pressed as well: the page is given time to go on (AGAIN), and where the site still hasn't answered they are
        asked whether it went in (STOP). While they are typing there, it waits until they are still, and the page is
        looked over again (AGAIN): never gone on with half a sentence. ON where they did nothing there, or their press
        was lost."""
        hands = self._hears.get(run.job_id)
        if hands is None or hands.tab is not run.page:
            return _Then.ON
        name, words = str(button["id"]), " ".join(str(button.get("text") or "").split())[:60]
        if hands.pressed(name, words):
            await hands.look()
            here, place, asked = hands.pressed_here(name, words), _step_place(data), time.monotonic()
            before, told = run.maybe, False

            async def gone_on() -> bool:
                now, _ = await self._look(text=False)
                return bool(_step_place(now) != place or now.get("challenge")
                            or set(_flagged(now)) - set(_flagged(data)))

            # (one of a step before this one says nothing of this one's, unless the site is still at what it sent)
            waits = bool(here)
            while waits or hands.sending(name, words):
                waits = ((hands.sending(name, words) or bool(here) and hands.busy(HANDS_STILL, name, words))
                         and time.monotonic() - asked < ANSWER_WAIT and run.status not in ("skipped", "submitted"))
                if not told:
                    self._may_send(run, data, words, yours=True)
                    told = True
                    self._log(run, f"you pressed \u201c{_short(words)}\u201d yourself, so I'm waiting for the site "
                              "rather than press it too")
                heard = [p for p in hands.pressed_here(name, words) if p in here]
                if await gone_on():
                    hands.answered(heard)
                    return _Then.AGAIN
                if not waits:  # (looked at once more, the site's answer in)
                    break
                await asyncio.sleep(WAIT_STEP)
            if here and (hands.sending(name, words) or run.by == "autopilot" and sent_since(run.page, here[0].at - 1)):
                await self._bring_forward(run)
                self._they_pressed(run, words)
                return _Then.STOP
            hands.answered(here)
            if told:
                self._sent_nothing(run, before)
        if typing and hands.busy(HANDS_STILL):
            self._log(run, f"{HANDS_SAY['typing']}, so I'm waiting before I go on")
            until = time.monotonic() + HANDS_WAIT
            while hands.busy(HANDS_STILL) and time.monotonic() < until and run.status not in ("skipped", "submitted"):
                await asyncio.sleep(WAIT_STEP)
            return _Then.AGAIN
        hands.asked = time.monotonic()
        return _Then.ON

    def _they_pressed(self, run: Run, words: str, shown: dict[str, Any] | None = None) -> None:
        """The person pressed the button that may send it themselves (on the page `shown`, where it isn't marked so
        yet): the desk presses nothing more, and asks."""
        if shown is not None:
            with contextlib.suppress(_NotKept):
                self._may_send(run, shown, words or "Submit", yours=True)
        run.pressed_before, run.thanked = True, ()  # (Submit for me never presses it again)
        self._pause(run, "check_submit", f"You pressed its \u201c{_short(words) or 'Submit'}\u201d yourself as "
                    "the desk was about to, so the desk didn't. Check the page or your email: if it went in, press "
                    "\u201cI submitted it myself\u201d; if it didn't, press Carry on.", code="check_submit")

    def _their_press(self, run: Run, data: dict[str, Any]) -> None:
        """Where a press of the person's own took the application on to the page shown now, the desk having pressed
        nothing there since, it is what may have sent it, as a step's press of the desk's is."""
        hands = self._hears.get(run.job_id)
        if hands is None or hands.on is None or (words := _pressed_on(hands)) is None \
                or _step_place(data) == _step_place(hands.on):
            return
        if not run.maybe_sent:
            self._may_send(run, hands.on, words, yours=True)
        run.maybe_sent, run.maybe_yours = words or run.maybe_sent, True

    async def _took_it_on(self, run: Run, ps: _Pass, data: dict[str, Any] | None = None) -> bool:
        """Has the person's own press taken the tab on from the page this lap began on (as `data` reads it, else read
        now)? Then nothing is picked on what it led to: it's looked at from the start, as after a press of the
        desk's."""
        hands = self._hears.get(run.job_id)
        if hands is None or _pressed_on(hands) is None:
            return False
        now = data if data is not None else (await self._look(text=False))[0]
        if (_step_page(now), bool(_app_fields(now))) == ps.at:
            return False
        if data is not None:  # (called with the page as just filled, before its look-over: without it, that's done)
            run.went_in.over.they_went_on = True
        return True

    @staticmethod
    def _who_pressed(run: Run) -> str:
        return (f"You pressed \u201c{_short(run.maybe_sent)}\u201d yourself" if run.maybe_yours
                else f"I pressed \u201c{_short(run.maybe_sent)}\u201d")

    async def _other_jobs(self, run: Run, ps: _Pass, data: dict[str, Any], text: str) -> None:
        """Which Applies on a page after such a press are plainly another job's (ps.others), never a way on; and the
        jobs it lists so. Never one that sends a form with boxes, nor one whose link names this job. Another's stands
        under a heading over other jobs, or in a card with other names than this job's title where the page or a link
        says so: the Apply's link names another job; the page says the application went in; or it is one of several,
        its card a job's by a title the desk knows or by its link. Before any such press they are told apart only where
        the page has a Submit besides: another's Apply is never taken for the button that sends this one
        (Browser.other_applies)."""
        ps.others = set()
        for a in data.get("actions") or []:
            a.pop("other_job", None)
        marked, tab = self.srv.browser.other_applies, self.srv.browser.current_tab or run.page
        if tab is not None:
            marked.pop(tab, None)
        ways = [a for a in data.get("actions") or [] if _action_in(a)]
        submits = {a["id"] for a in data.get("actions") or [] if a.get("is_submit") and not a.get("aside")}
        if not (run.maybe_sent or len(submits) > 1) or _application_boxes(data) and not ways:
            return
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        title = run.title or str(job.get("title") or "")
        # (after its thanks, an "Apply": never a "Start application")
        gone = {a["id"] for a in ways if re.search(r"\bapply\b", a["text"], re.I)} if _says_it_is_in(text) else set()

        def another(link: str) -> bool | None:  # (by the job's id in it; None where it names none)
            return _names_another_job(link, job, run.form_at) if _names_a_job(link) else None
        applies, listed = await self.srv.browser.other_jobs([a["id"] for a in ways])
        names = {n["text"] for n in listed if not _its_title(n["text"], title) and (
            _a_jobs_title(n["text"]) or another(n["href"]))}
        for a in applies:
            link = another(a["href"])
            if a["sends"] or link is False:
                continue
            # (its title is the first name in a card, or a name that holds it whole: never a "Phoenix, AZ" after it)
            card = [] if any(_its_title(n["text"], title) if n is a["card"][0] else _has_title(n["text"], title)
                             for n in a["card"]) else [n for n in a["card"] if not _ABOUT_IT.search(n["text"])]
            jobs = [n for n in card if link or a["id"] in gone and n["strong"] or len(applies) > 1 and (
                _a_jobs_title(n["text"]) or another(n["href"]))]
            # (a heading as big between the two is a card's own, but one about the application, or this job's title)
            ends = a["past"] or _its_title(a["under"], title) or _ABOUT_IT.search(a["under"]) \
                or any(_its_title(x, title) for x in a["after"])
            if a["over"] and not ends or jobs:
                ps.others.add(a["id"])
                names |= {n["text"] for n in jobs or card[:1]}
        if tab is not None and (run.maybe_sent or submits - ps.others):
            theirs = [a for a in ways if a["id"] in ps.others]
            for a in theirs:
                a["other_job"] = True
            marked[tab] = {(a["id"], a["text"]) for a in theirs}
        if names and run.maybe_sent:
            run.listed = _steady_url(data.get("url")), frozenset(map(norm, names))

    async def _led_off(self, run: Run, ps: _Pass, data: dict[str, Any], text: str) -> bool:
        """Did the way on from a page after such a press lead off the application: to a job that page listed as another,
        by its heading; or, once a page has said that it went in, back to its first step, or to its posting (not after
        thanks for applying alone, which a site also says before it asks how to)? The person is asked, and nothing is
        filled or pressed there; a form their Carry on finds in its tab is their word that it goes on there (never one
        the desk took up again by itself), its Submit theirs, and what may be its Submit (Run.led_off)."""
        if not run.maybe_sent:
            return False
        heads, page = [str(h) for h in data.get("headings") or []], _steady_url(data.get("url"))
        # (a page before this one listed other jobs: not its own foot, which every step of a form may have)
        listed = bool(run.listed[1]) and page != run.listed[0]
        first = bool(run.first_step) and _back_at(run.first_step, _step_asks(data), listed)
        said, where = _says_it_is_in(text), ""
        if page != run.listed[0] and (other := next((h for h in heads if norm(_FOR_A_JOB.sub("", h)) in run.listed[1]),
                                                    "")) and not any(_its_title(h, run.title) for h in heads):
            where = f"another job's page (\u201c{_short(other)}\u201d)"
        elif first and (run.said_in or listed and len(run.first_step[2]) > 1):
            where = "this application's first step"
        elif run.said_in and not _ONLY_THANKS.match(run.said_in) and not said and self._its_posting(run, ps, data):
            where = "this job's posting"
        if not where:
            if not first and (not run.said_in or said and _ONLY_THANKS.match(run.said_in)):
                run.said_in = said
            return False
        run.pressed_before = run.led_off = True
        if run.maybe_theirs and not ps.pressed and not run.opened_fresh and _app_fields(data):
            run.said_in, run.listed, run.submit = "", ("", frozenset()), False
            return False
        how = (f"\u201c{_short(run.maybe_sent)}\u201d then led to {where}" if ps.pressed else
               f"the job's tab is at {where}")
        run.step_theirs = ()
        await self._bring_forward(run)
        self._pause(run, "check_submit", "This application may have gone in already"
                    + (f" (the page said \u201c{_short(run.said_in)}\u201d)" if run.said_in else "")
                    + f", and {how}, so I filled in nothing there. Check your email or the site: if it went in, press "
                    "\u201cI submitted it myself\u201d; if it didn't, open this job's application form in the desk's "
                    "browser window, then press Carry on. Its Submit is yours to press.", code="check_submit")
        return True

    def _its_posting(self, run: Run, ps: _Pass, data: dict[str, Any]) -> bool:
        """Is a page with nothing to fill the job's own posting: its Apply, at its address or under its title?"""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        return not _application_like(data) and any(
            re.search(r"\bapply\b", final_text(a["text"]), re.I) and a["id"] not in ps.others
            for a in data.get("actions") or [] if _action_in(a)) and (
            _steady_url(data.get("url")) in {_steady_url(job.get(k)) for k in ("url", "apply_url")}
            or any(_has_title(str(h), run.title) for h in data.get("headings") or []))

    async def _says_it_went(self, run: Run, data: dict[str, Any], text: str) -> bool:
        """The page says the application went in, right after a step's press of the desk's (a last step whose Continue
        sends), or a press of the person's own: stopped for the person to check, as after a Submit with no confirmation,
        never a step button not found."""
        self._their_press(run, data)
        if not run.maybe_sent:
            return False
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        went = _sent_already(data, text, _step_place(data) != run.maybe_from,
                             run.title or str(job.get("title") or ""), str(job.get("location") or ""))
        if went and _mid_application(data, text, stepped=True):  # (its thanks say that more of it is to come)
            run.part_way = _thanks_place(data, text)
            return False
        if not went or self._denied(run, data, went):
            return False
        self._may_be_in(run, data, went)
        await self._bring_forward(run)
        self._pause(run, "check_submit", f"{self._who_pressed(run)}, and the page now "
                    f"says \u201c{_short(went)}\u201d: it may have gone in. Check your email or the site: if "
                    "it did, press \u201cI submitted it myself\u201d; if it didn't, press Carry on.",
                    code="check_submit")
        return True

    async def _only_another_jobs(self, run: Run, data: dict[str, Any]) -> None:
        """Stopped after such a press on a page with nothing to go on by but another job's Apply."""
        self._may_be_in(run, data, "")
        await self._bring_forward(run)
        self._pause(run, "check_submit", f"{self._who_pressed(run)}, and the page now has no way on but another "
                    "job's Apply: it may have gone in. Check your email or the site: if it did, press "
                    "\u201cI submitted it myself\u201d; if it didn't, press Carry on.",
                    code="check_submit")

    @staticmethod
    def _may_be_in(run: Run, data: dict[str, Any], went: str) -> None:
        """A step's press may have sent the application, by what its page says (`went`): no Submit for me after it, and
        the person is asked."""
        run.thanked, run.pressed_before = (_step_place(data), went, Applier._submit_pressed(run)), True

    @staticmethod
    def _submit_pressed(run: Run) -> bool:
        """Was a Submit pressed for it (the person's own press of one, say), not only a step's button? Then Submit for
        me never presses it again, whatever the person says of what it did."""
        return run.pressed_before or bool(SUBMIT_RE.search(run.maybe_sent))

    def _said_maybe_sent(self, run: Run, wrong: Sequence[str] = ()) -> None:
        """A job whose press may have sent it, and that can't go on: a card that asks whether it went in. `wrong`: what
        the page marks as wrong, said too: it's likely why nothing followed."""
        if not run.thanked:
            run.thanked, run.pressed_before = (run.maybe_from, "", self._submit_pressed(run)), True
        said = f" The page says: {' '.join(wrong[0].split())[:160].rstrip(' .')}." if wrong else ""
        fix = "fix that in the desk's browser window, then press Carry on" if wrong else "press Carry on"
        self._pause(run, "check_submit", f"{self._who_pressed(run)}, and then I saw no further step "
                    f"of this application, so it may have gone in.{said} Check your email or the site: if it did, "
                    f"press \u201cI submitted it myself\u201d; if it didn't, {fix}.", code="check_submit")

    @staticmethod
    def _denied(run: Run, data: dict[str, Any], went: str) -> bool:
        """Is this the page, with the same thanks on it, of which the person said that the application didn't go in?"""
        return run.not_gone == (_step_place(data), went)

    def _looks_past(self, run: Run, data: dict[str, Any], text: str) -> bool:
        """Does this look at a job's paused tab show it past the pause? Settled, not the page it
        paused on, not that kind of page any more, and still this job's (see _own_place)."""
        if data.get("loading") or (run.pause_sig is not None and _page_sig(data) == run.pause_sig):
            return False
        if run.hold_host and host_of(data.get("url")) == run.hold_host.lower():
            return False  # still on the account site the person is making their account on
        if (run.account_page and not run.accounts_tried and _bare(data.get("url") or "") == run.account_page
                and _email_account_view(data)):
            return False  # still in the steps of making their account, which are theirs (Eightfold's modal)
        if run.need == "bot_check" and _STILL_CHECKING.search(text[:4000]):
            return False  # the page still asks them to prove they're a person (an error on a form, say)
        return classify(data, text) != run.need and self._own_place(run, data.get("url") or "")

    def _own_place(self, run: Run, url: str, own: set[str] | None = None) -> bool:
        """Is this address still this job's? The host it paused on or one of the job's own (its
        posting's, its application's), or on from the employer's own site into a job system.
        Not another tenant of a job system many employers share (acme.wd1.myworkdayjobs.com vs
        other.wd5.myworkdayjobs.com), nor another posting elsewhere: driving another
        application as this job could submit it under this job's name. `own`: the job's hosts,
        looked up beforehand (off the event loop's thread the tracker can't be read)."""
        host = host_of(url)
        own = self._own_hosts(run) if own is None else own
        if host == run.paused_host or host and host in own:  # (a page saved on this computer has no host)
            return True
        if not run.paused_host:
            return False  # never paused, so nowhere it went on from: only its own addresses
        # paused on the employer's own address, and on from there into a job system many employers
        # share: not another employer's own careers site, which isn't one
        paused_on_own_site = shared_system(f"https://{run.paused_host}/") is None
        return paused_on_own_site and shared_system(url) not in (None, "linkedin", "indeed")

    async def _gone_home(self, run: Run, tab: Any) -> bool:
        """Has the person taken a job's tab back up to its site's careers home or front page: an
        address above the job's posting, or above the page it was left on ("/careers" from
        "/careers/job/12")? Never the page it was left on or the posting itself, nor a page that
        says the application went (a site may go home after its own Submit): those carry on."""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        own = [u for u in (run.url, job.get("url"), job.get("apply_url")) if u]
        # a site that names the job in its address's query (an Eightfold site's /careers?pid=123):
        # ?pid=999 there is another job, and /careers?query=... with no id its careers home. With no
        # query at all it's either: the careers home (the site's logo pressed), or the job's own page
        # with its address rewritten by the site's script (/careers/job?gh_jid=123 to /careers/job, the
        # application still open). The page tells: an application's boxes, or not
        mine: dict[str, set[str]] = {}
        for u in own:
            for key, value in _job_ids(u).items():
                mine.setdefault(key, set()).add(value)
        theirs = _job_ids(tab.url)
        rewritten = False
        if not any(k in mine and v not in mine[k] for k, v in theirs.items()):  # (not another job's)
            if any(_bare(tab.url) == _bare(u) for u in own):
                if not mine or any(k in theirs for k in mine):
                    return False  # the posting, its application, or the page it was left on
                rewritten = not urlparse(tab.url).query
            elif not any(_above(tab.url, u) for u in own):
                return False
        try:
            data, text = await self.srv.browser.peek(tab)
        except Exception:  # a tab mid-way through loading: carried on with, as before
            return False
        return not confirmations(text) and not (rewritten and _application_like(data))

    def _own_hosts(self, run: Run) -> set[str]:
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        return {(urlparse(u).hostname or "").lower() for u in (run.url, job.get("url"), job.get("apply_url")) if u}

    @staticmethod
    def _poll_for(runs: list[Run]) -> float:
        """How soon to look at tabs waiting on the person again: every POLL_SECONDS while one of them changed or
        paused within STILL_SECONDS (or the desk typed its code there, or opened its link: _note_activity), else every
        SLOW_POLL_SECONDS."""
        now = time.time()
        return (POLL_SECONDS if any(now - max(r.active_at, r.paused_at, r.desk_at) < STILL_SECONDS for r in runs)
                else SLOW_POLL_SECONDS)

    @staticmethod
    def _twice(run: Run, moved: bool) -> bool:
        """Past the pause on looks at least a poll apart, with none between them saying
        otherwise: a page caught mid-way between two states (a moment with nothing drawn, a
        spinner) isn't the person having got past it."""
        if not moved:
            run.moved_since = 0.0
            return False
        if not run.moved_since:
            run.moved_since = time.time()
            return False
        return time.time() - run.moved_since >= POLL_SECONDS

    # ------------------------ mail and codes: pipeline_mail.py (MailMixin)

    # ---------------------------------- one job: log, pause, look and open
    def _log(self, run: Run, text: str) -> None:
        """A line in the job's log (its last 40 are kept), with when it was logged beside it (Run.log_at)."""
        if len(run.log_at) != len(run.log):  # (lines put there some other way have no time of their own)
            run.log_at = (run.log_at + [0.0] * len(run.log))[:len(run.log)]
        run.log.append(text)
        run.log_at.append(round(time.time(), 1))
        run.logged += 1
        del run.log[:-40]
        del run.log_at[:-40]
        run.updated = time.time()

    def _pause(self, run: Run, need: str, reason: str, questions: list[dict[str, Any]] | None = None,
               seen: dict[str, Any] | None = None, *, code: str) -> None:
        """Wait on the person. `seen`: the page as it was paused on, which never counts as past
        the pause (Workday's sign-in step with no buttons drawn reads as an ordinary page). `code`:
        why, as one of STOP_CODES (the nightly sorts stops by it, never by the reason's words)."""
        if run.status in ("skipped", "submitted"):  # skipped, or marked applied, while it ran
            return
        run.hand_stop, run.hand_press = None, ""  # (a stop of a kind that hears the person's press says so after this)
        run.hand_heard = set()
        run.stop_boxes = None  # (a new stop forgets the old one's boxes: _keep_stop_boxes keeps this one's)
        run.pause_sig = _page_sig(seen) if seen else None
        run.entries_told = {}  # (the card that says a section is short sets it again, after this)
        run.status, run.need, run.reason, run.code = "needs_you", need, reason, code
        run.met_check = run.met_check or need == "bot_check"
        run.wants_resume = ""  # (a stop for a missing resume says so after this)
        run.watch_for, run.looks_sent = None, ""  # (a stop that is watched says so after this: Applier._watch)
        # (the pass a watch carried on by itself, stopped again by the same on the same page: said by _watch, which
        # reads Run.carried_from, as it watches the stop again; any other stop is a new one, alerted)
        run.repeat_stop = False
        if code not in WATCHED_STOPS:
            run.carried_from = ""
        run.no_retry = run.seen_sent = False  # (a stop that's never tried again by itself says so after this)
        # (one about one past job or school says so, for its card: no Remember, and answered for its own box; one whose
        # agreeing answer is never remembered says so too, and one whose question the page doesn't name)
        run.questions = list(questions or [])
        run.skill_words |= {str(q["skill_row"]) for q in run.questions if q.get("skill_row")}
        run.questions = [{k: v for k, v in q.items() if k != "take_out"}
                         if q.get("skill_row") in run.took_out or run.row_pressed else q for q in run.questions]
        if run.rows_left and any(q.get("skill_row") for q in run.questions):
            run.rows_left = False
            run.reason = reason = (f"{reason} The desk pressed Delete beside one skill you chose, and it is still "
                                   "listed, so it took out no other. Delete the rest yourself in the desk's browser "
                                   "window, or give each a level here.")
        if any(q.get("site_adds") for q in run.questions):
            run.reason = reason = f"{reason} {SITE_ADDS}"
        for mark, says in (("one_entrys", one_entrys), ("each_time", yes_agrees), ("unnamed", named_by_its_choices)):
            run.questions = [{**q, mark: True} if says(q) else q for q in run.questions]
        run.wont_take = {}
        if run.questions and run.filled_with == config.answers_key():
            with contextlib.suppress(Exception):  # (a profile that doesn't read answers nothing)
                from_before.keep_refused(run, self.srv.tracker().get(run.job_id, with_description=False))
        if not any(q.get("account") for q in run.questions):
            run.account_answers = {}  # (answers from an account form's card go into that form alone, on the way back)
        # (paused for their hands while they're at another job's tab, filled at once with it: its turn comes next, its
        # tab brought up then; one brought up as it paused, before this, isn't behind)
        # ("Don't wait for me": its card waits, the queue goes on; but not past an emailed code the desk reads itself,
        # which holds it while it's looked for, a minute as a rule: the inbox is one, and a later job's code step could
        # take this one's code, come late from the same sender, as its own: the review of 0.3.240)
        lets_go = need in HANDS_ON and self._dont_wait(run) and not (need == "email_code" and self._reads_mail(run))
        held = need in HANDS_ON and not lets_go
        if held and self._person_at(run) is not None:
            self._behind.add(run.job_id)
        run.blocking = held
        # a sign-in's or Create Account's own picture check (Edwards', live) counts too: the page it paused on shows it
        run.captcha = need in ("bot_check", "captcha") or bool(seen and (seen.get("captcha") or seen.get("challenge")))
        run.paused_at = run.active_at = time.time()
        # (a bot check: watched; and with Don't wait for me, a sign-in or code, as after Later)
        run.tab_mark, run.moved_since, run.desk_at = 0, 0.0, 0.0
        run.left = need == "bot_check" or lets_go
        run.mail_checked, run.mail_done, run.verifying = 0.0, False, False
        run.mail_told, run.mail_theirs, run.mail_texted, run.mail_looks = False, False, False, 0
        run.mail_looked, run.mail_held, run.mail_held_at = 0.0, 0.0, 0.0
        run.paused_host = host_of(run.url)
        run.hold_host = ""
        self._log(run, reason)
        if need not in _DRAFT_GOES_ON:  # (a stop the person may change the application's boxes at: theirs from here on)
            self._draft_off(run)
        run.form_check = None
        if code in formseen.DESK_FAULTS and run.seen_form:
            with contextlib.suppress(Exception):
                got = formseen.check(_learn_place(run, run.url), _form_shape(run.page_info), time.strftime("%Y-%m-%d"))
                if got is not None:
                    run.form_check = {"last": got}
        # (what the profile itself lacks, a resume say, is no fault of the desk's: nothing to file)
        failed_fill = need == "questions" and any(q.get("error") for q in run.questions)
        if code != "profile_gap" and (need in NOTED or failed_fill):
            self._take_note(run)
        if need == "questions" or self._similar_tasks or run.similar:
            self._suggest_soon(run, need)

    def _take_note(self, run: Run) -> None:
        """A note on this stop, for the person to file on the desk's Notes. Whatever goes wrong
        taking it, the job still pauses and the queue goes on."""
        try:
            job = self.srv.tracker().get(run.job_id, with_description=False) or {"id": run.job_id}
            # (what's this run's alone, kept out; and every employer the tracker's jobs name but this one's)
            report.take_note(job, run, hide=self._report_hidden(run), employers=self.srv.tracker().companies())
        except Exception:
            logging.getLogger(__name__).warning("couldn't take a note on job %s's stop", run.job_id, exc_info=True)

    @tally.timed("save")
    async def _save_stop(self, run: Run) -> None:
        """Save the page a job stopped on for the person in its folder's debug/, beside the pages a
        failed fill saves, so a problem report holds it (scrubbed) among its pages. The newest few
        stops are kept (as many as a report holds). Whatever goes wrong saving it, the job still
        waits on the person."""
        if (run.status != "needs_you" or run.need in ("tailor", "cover_letter") or run.page is None
                or run.page.is_closed()):
            return  # (waiting for a tailored resume, or the first cover letter's say, is before its tab opens)
        try:
            job = self.srv.tracker().get(run.job_id, with_description=False) or {}
            if not job.get("folder") or not self.srv.browser.use_tab(run.page):
                return
            debug = Path(job["folder"]) / "debug"
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            await self.srv.browser.snapshot(debug / f"{stamp}-{STOP}", note=f"stopped: {run.need}")
            for old in sorted(debug.glob(f"*-{STOP}"))[:-report.PAGES]:
                shutil.rmtree(old, ignore_errors=True)
            # (stop.json: a record only, written off the event loop)
            await asyncio.to_thread(report.write_stop, debug / f"{stamp}-{STOP}", report.stop_facts(run),
                                    self._report_hidden(run))
        except Exception:
            logging.getLogger(__name__).warning("couldn't save the page job %s stopped on", run.job_id, exc_info=True)

    async def _look(self, text: bool = True) -> tuple[dict[str, Any], str]:
        """The page as the desk reads it: its form, and with `text` its words (a read of their own, left out where
        they aren't wanted: the waits look every half second, the review of Oct 15)."""
        data = _rowed(await self.srv.inspect_form(include_dropdown_options=False))
        said = await self.srv.page_text(4000) if text else ""
        data["challenge"] = await self.srv.browser.challenge_showing()
        return data, said

    @tally.timed("open")
    async def _open(self, run: Run, fresh: bool = False) -> bool:
        """Open the job's application: in its own tab as it is, or opened again in a new one. `fresh`: tried again
        after the site's error, its own tab (as the stop left it: _touched_since_stop) opened afresh at the posting."""
        srv = self.srv
        # (never opened afresh by itself once a step's press may have sent it: on the person's Carry on alone, and then
        # what may send it is theirs to press, as after a restart)
        stays = run.maybe_in and not run.maybe_theirs
        if fresh and run.page is not None and not srv.browser.lost(run.page) and srv.browser.use_tab(run.page):
            if stays:
                self._said_maybe_sent(run)
                return False
            srv.browser.current_job_id = run.job_id
            self._from_its_start(run)
            return await self._open_here(run)
        # its own tab, while that still shows this job's application: carried on with as it is,
        # with what's filled in and uploaded there. One taken on to another posting meanwhile (by
        # the person, or by Claude's tools) is no longer this job's: filling it would put this
        # job's details into another employer's form, and Submit for me send it
        if run.page is not None and not srv.browser.lost(run.page):
            if not self._own_place(run, run.page.url):
                self._log(run, "its tab had gone on to another page, so I opened the job again in a new tab")
                run.page = None
            elif await self._gone_home(run, run.page):
                # no application there, and the jobs it lists aren't this one: an Apply pressed
                # there would apply to another job as this one
                self._log(run, "its tab had gone back to the site's careers home, so I opened the job again in a "
                          "new tab")
                run.page = None
        run.opened_fresh = False
        if srv.browser.use_tab(run.page):
            srv.browser.current_job_id = run.job_id
            await self._note_theirs(run)  # (before the desk goes anywhere: what's on the page now)
            return True
        if stays:
            self._said_maybe_sent(run)
            return False
        self._from_its_start(run)
        if run.page is not None:
            # The only other time it starts over: its tab is gone, and the form with it (nothing
            # brings back a resume uploaded there). Said, as all the person sees is a fresh form,
            # and after a browser crash Chrome's "Restore pages?"
            why = srv.browser.lost(run.page)
            self._log(run, {"browser": "the browser had closed (or crashed) since, and its tab with it",
                            "crashed": "its tab crashed"}.get(why, "its tab was closed")
                      + ", so I opened the job again in a new tab: its application starts over")
            if why == "crashed":
                with contextlib.suppress(Exception):
                    await run.page.close()  # its "Aw, Snap!" page: the new tab takes its place
        run.page = await srv.browser.new_tab()
        return await self._open_here(run)

    @staticmethod
    def _from_its_start(run: Run) -> None:
        """The application is about to be filled from its start: one that may have gone in is never sent by the desk
        from here on, and a step the person pressed Submit for is gone with the form."""
        run.step_theirs = ()
        if run.maybe_in:
            run.filled_again, run.pressed_before, run.submit = "step", True, False

    async def _open_here(self, run: Run) -> bool:
        """The job's application opened afresh in the tab the browser's tools are on (a new one, or its own)."""
        srv = self.srv
        # a form begun afresh: what went into one before is gone with it (an account made there is still there)
        # (and a draft's answers changed; and what its pages held that isn't the profile's or the person's, as the site
        # may have kept them and go on from the step it had reached: LookedOver.again)
        run.went_in = WentIn(accounts=run.went_in.accounts, changed=run.went_in.changed, over=run.went_in.over.again())
        run.before_apply = None  # (and its posting is looked at anew)
        srv.forget_presets(run.job_id)  # (a fresh form: the country lists it presets are the site's again)
        opened = await srv.open_application(job_id=run.job_id)
        run.page = srv.browser.current_tab or run.page
        # (the desk's own tabs for it: an old one left at its own place when it's opened again is Skip's to close)
        run.opened_tabs = [t for t in run.opened_tabs if not t.is_closed() and t is not run.page] + [run.page]
        if "error" in opened or opened.get("navigation_error"):
            run.status = "failed"
            said = opened.get("error") or opened.get("navigation_error") or ""
            run.no_answer = bool(_NO_ANSWER.search(str(said)))
            run.reason = f"Couldn't open the page: {said}"
            if "error" not in opened and no_answer(said):
                self._log(run, run.reason)  # (the browser's own words, for Report a problem)
                job = srv.tracker().get(run.job_id, with_description=False) or {}
                host = unreached_at(said) or host_of(job.get("apply_url") or job.get("url"))
                run.reason = _no_answer_says(said, host, run.pressed_before)
            self._log(run, run.reason)
            return False
        self._log(run, f"opened {opened['url']}")
        run.opened_fresh = True
        return True

    def _already_done(self, run: Run) -> bool:
        """Marked applied (or past that) since it was queued: by the person on the desk, by
        Claude, or from a confirmation email. It's never filled or submitted again."""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        if job.get("status") not in FINISHED:
            return False
        run.status, run.need, run.blocking, run.marked = "submitted", "", False, not run.pressed_before
        self._forget_draft_changes(run)  # (gone in: its draft's changes are no longer kept)
        run.reason = f"Already marked {job['status']}, so it isn't applied to again."
        self._log(run, run.reason)
        return True

    async def _hear(self, run: Run, data: dict[str, Any] | None = None) -> Hands | None:
        """The person heard in this job's tab, where the desk is to send it by itself, from its first form on until the
        pass ends (_drive_again_if_redrawn); None for any other job. `data`: a page of it the desk begins to fill. What
        was heard is over only as a press of the desk's own lands (Hands.desk_presses): what they do on the page that
        leads to is theirs from the moment it shows, however long the desk takes to read it."""
        if not (run.submit and self.auto_submit) or run.page is None:
            return None
        hands = self._hears.get(run.job_id)
        if hands is None or hands.tab is not run.page:
            await self._hear_no_more(run)
            hands = self._hears[run.job_id] = Hands(run.page)
            hands.told = self._save_queue  # (kept as they press it: a restart meanwhile never fills it again)
            with contextlib.suppress(Exception):
                await hands.listen()
        else:
            await hands.reach()
        if data is not None:
            hands.on, hands.done, hands.filled = data, False, 0.0
            await hands.next_page()
        return hands

    def _their_send(self, run: Run) -> str:
        """The words of the button the person pressed in the desk's window that may have sent it, on the page the desk
        is at or one no step of the application has followed yet; "" for none."""
        hands = self._hears.get(run.job_id)
        return "" if hands is None or (words := _pressed_on(hands, hands.over)) is None else words or "a button"

    def _put_all(self, run: Run) -> None:
        """The desk has put in this page what it puts there: what's typed from now on, in any box, is the person's."""
        if (hands := self._hears.get(run.job_id)) is not None:
            hands.filled = time.monotonic()

    async def _desk_done(self, run: Run, data: dict[str, Any], tried: Iterable[str] = ()) -> None:
        """The desk has filled this page in: what's done there from now on is the person's, and what was typed before in
        a box it neither put anything in nor `tried` (Hands.desk_done)."""
        if (hands := self._hears.get(run.job_id)) is not None:
            await hands.desk_done({*tried, *(fid for fid, place in _places_of(run, data).items()
                                             if place in run.went_in.put_in)})

    async def _hear_no_more(self, run: Run) -> None:
        if (hands := self._hears.pop(run.job_id, None)) is not None:
            await hands.let_go()

    async def _drive_again_if_redrawn(self, run: Run) -> None:
        """Drive the job, and once more, from its tab as it is, when a button went from the page as it was
        clicked and nothing like it was there to find (APS's SuccessFactors sign-in, live run 17, Oct 11:
        "KeyError: Nothing clickable matches 'ewr4'")."""
        run.checks_met = 0
        try:
            await self._drive(run)
        except _NotKept:
            self._pause(run, "stuck", "The desk couldn't record that it was about to press a button that may send this "
                        "application (is the disk full?), so it didn't press it: a restart could have sent it twice. "
                        "Make some room on the disk, then press Carry on.", code="not_submitted")
        except KeyError as e:
            if not ("Nothing clickable matches" in str(e) or isinstance(e, ChallengeOver)) or run.status in (
                    "skipped", "submitted"):
                raise
            logging.getLogger(__name__).warning("job %s: a button went as it was clicked", run.job_id, exc_info=True)
            if isinstance(e, ChallengeOver):
                if await self._check_met(run) is _Then.STOP:
                    return
                self._log(run, "a check that you're a person came up before I pressed a button, so I looked again")
            else:
                self._log(run, "the page changed as I clicked one of its buttons, so I looked at it again")
            try:
                await self._drive(run)
            except ChallengeOver:
                run.checks_met = 1  # (the second, whatever the first was)
                await self._check_met(run)
        finally:
            if run.status == "running" and not run.maybe_sent and (words := self._their_send(run)):
                # (cut short right after their own press: it may have gone in, as after a step's press of the desk's)
                with contextlib.suppress(_NotKept):
                    self._may_send(run, self._hears[run.job_id].on or {}, words, yours=True)
            await self._hear_no_more(run)

    def _maybe_done_elsewhere(self, run: Run) -> tuple[str, list[int]] | None:
        """The card's words when this job may be the same posting as jobs begun or applied to on another site (the
        tracker kept them apart, as it couldn't be sure: Tracker.maybe_same), each of them named, with their ids (the
        ones its Apply anyway clears: apply_anyway); None when there's none, or the person said Apply anyway for each.
        Begun is the tracker's word for it, or this desk's: under way, waiting on the person (but on this card of its
        own), at its review page, sent, or its application begun at all (the tracker says "in progress" only once its
        page is opened: two starting together each read the other as saved, the review of 0.3.206), unless it was
        skipped or failed since. Never for one only saved."""
        def begun_here(job_id: int) -> bool:
            other = self.runs.get(job_id)
            if other is not None and other.status in ("skipped", "failed"):
                return False  # (begun, and then not: the tracker's status says what it came to)
            return job_id in self._slots or other is not None and (
                other.started or other.status in ("running", "ready", "submitted")
                or other.status == "needs_you" and other.need != "maybe_duplicate")

        others = sorted((o for o in self.srv.tracker().maybe_same(run.job_id)
                         if o.get("status") in FINISHED | BEGUN or begun_here(o["id"])),
                        key=lambda o: (o["status"] not in FINISHED, o["id"]))
        if not others:
            return None

        def said(o: dict[str, Any]) -> tuple[str, str, str]:
            done = o["status"] in FINISHED
            when = str((o.get("applied_at") if done else "") or o.get("updated_at") or "")[:10]
            return ("applied to" if done else "started", JOB_BOARDS.get(o.get("board") or "", "the employer's site"),
                    when)

        ids = [o["id"] for o in others]
        if len(others) == 1:
            other = others[0]
            verb, where, when = said(other)
            return (f"This may be the job you already {verb} on {where}{f' on {when}' if when else ''} (job "
                    f"{other['id']}: {other.get('title') or 'a job'} at {other.get('company') or 'the same employer'})."
                    " Apply anyway, or Skip?"), ids
        named = "; ".join(
            f"job {o['id']}, {o.get('title') or 'a job'} at {o.get('company') or 'the same employer'} "
            f"({o['status'] if o['status'] in FINISHED else 'started'} on {where}{f', {when}' if when else ''})"
            for o in others for _, where, when in [said(o)])
        return f"This may be one of the jobs you already started or applied to: {named}. Apply anyway, or Skip?", ids

    def _held_for_maybe_same(self, run: Run) -> bool:
        """Stop this job on the card that asks whether it's a job begun or applied to on another site
        (_maybe_done_elsewhere), keeping which jobs it named (the ones its Apply anyway clears); False when there's
        nothing to ask."""
        found = self._maybe_done_elsewhere(run)
        if found is None:
            return False
        run.maybe_shown = found[1]
        self._pause(run, "maybe_duplicate", found[0], code="maybe_duplicate")
        return True

    # ---------------------------------------------- the drive and its laps
    async def _drive(self, run: Run) -> None:
        srv = self.srv
        if await self._turned_down(run):
            return
        # one that may be a job begun or applied to on another site: the person's say first, before any page opens
        # (Submit for me included: it never goes past this)
        if self._held_for_maybe_same(run):
            return
        # (a draft the desk changed before it was restarted: still held, its card's lines back)
        if not run.draft_changed:
            _restore_draft_changes(srv, run)
        if not run.went_in.over.steps:
            run.begun_before = run.begun_before or begun_before(srv, run)
        # (and the questions its cards asked that the person left empty: never asked again; and those remembered)
        if not run.asked_once or not run.remembered:
            _restore_asked_once(srv, run)
        # (carried on by itself after the person's act, B2: its tab looked at once more as the pass takes it)
        if not await self._carried_still(run):
            return
        run.status, run.need, run.reason = "running", "", "Working on it"
        run.learned_press = None
        await self._drop_mark(run)  # (the stop is over: the person's changes are no longer listened for)
        if run.cards_open and (run.hands_on or run.in_their_hands):  # (nor were they: what they did there isn't known)
            run.cards_by_hand = True
        run.cards_open = False
        if run.hand_stop is not None or run.hand_listening:
            await self._stop_hearing(run)  # (the stop that listened is over: what was pressed is looked at, first lap)
        if self.tailoring_on() and not run.usual_resume:
            job = srv.tracker().get(run.job_id, with_description=False) or {}
            if not tailored_ready(job):  # before its tab opens: nothing to keep waiting
                return self._pause(run, "tailor", _TAILOR_SAYS, code="tailor")
        # (the first cover letter the desk writes waits for the person's say, before its tab opens)
        if self.letters and await self._held_for_first_letter(run):
            return
        fresh = False
        if run.fresh_retry:
            # tried again by itself after the site's error (_retry_later), or the person's Try now: its tab opened
            # afresh at the job's posting, as the first time, its reloads for a page that asked or didn't load each had
            # once more. Only where the tab is still as the stop left it (it may have waited in the queue meanwhile):
            # one the person has been at is theirs, the stop said again. The desk's own try never sends by itself
            # (Run.retry_held): the person may have applied meanwhile in another tab or their own browser
            by, run.fresh_retry = run.fresh_retry, ""
            why = "" if run.restart_retry and run.page is None else await self._touched_since_stop(run)
            if why:
                return self._stop_again(run, why, by == "person")
            run.site_retries += 1
            if by != "person":
                run.auto_tries += 1  # (SITE_TRIES_MOST in all: Applier._retry_later)
            run.restart_retry = False
            run.retry_held = run.retry_held or by != "person"
            fresh = True
            self._log(run, "trying this job again after the site's error")
            run.refreshed = run.start_reloaded = run.load_reloaded = run.list_reloaded = False
            run.came_back_empty = False
        # left on a "Try Again Later" page, on its own tab still: the person has waited and pressed
        # Resume. Any other way back here (the queue carrying on after an emailed code, say, or the desk's own try after
        # the site's error) isn't that.
        waited_out = not fresh and run.try_later and run.page is not None and not run.page.is_closed()
        run.try_later = False
        # (and one autopilot took that it fills again by itself: opened afresh, maybe days on)
        anew = not run.started or bool(run.held_why) and run.by == "autopilot" and not _persons_hands(run) and (
            run.page is None or run.page.is_closed())
        if self.still_posted is not None and anew and not run.closed_undone:
            with tally.part("open"):
                what, said = await self.still_posted(run.job_id) or ("", "")
            if run.status != "running":  # (Skip, or "I submitted it", pressed while it was read)
                return
            if what == "gone":
                await self.skip(run.job_id, closed=said)
                return
            if what == "changed":
                run.changed_since = said
            if run.changed_since and not run.change_ok:  # (kept with the job: a search since lists it anew)
                return self._pause(run, "posting_changed", f"This posting has changed since you picked it: "
                                   f"{run.changed_since}. "
                                   "Press Carry on to apply anyway, or Skip.", code="posting_changed")
        run.pass_mono = time.monotonic()  # (a 429 from its site from here on, its page's opening too: a limit)
        run.started = True  # (its application begins: after a restart it's left on a card, never queued by itself)
        self._save_queue()  # (kept so before its tab opens: a desk killed then never brings it back as one not begun)
        # (fresh only for a try after the site's error: a stand-in for _open, a test's, takes the job alone)
        if not await (self._open(run, fresh=True) if fresh else self._open(run)):
            return
        self.srv.browser.may_send.pop(run.page, None)  # (its step's button is judged again as the page is now)
        ps = _Pass(began=time.monotonic())  # what this pass has done so far, lap by lap
        run.pass_presses = 0
        while ps.steps < MAX_STEPS + ps.more:
            ps.steps += 1
            ps.filling = {}
            # (this lap's page a step that may email the person, or the last one's one that asked for an email or a
            # code: _may_email, below; or a lap since that pressed nothing, a page reloaded or still loading, after one
            # that was so: a stop after the email step's NEXT and a reload is still never tried again by itself)
            # (carried, never a sign-in page's own mark: the page after its password's Sign In is the application's)
            held = ps.email_carried and len(ps.pressed) == ps.lap_presses
            run.email_step, ps.email_lap = ps.email_lap or held, False
            ps.email_carried, ps.lap_presses = run.email_step, len(ps.pressed)
            # (filled at once with others: while the person is at another job's tab for the desk, or another job got to
            # this one's site first, nothing is done here; a wait that's no part of the pass's own time)
            ps.began += await self._hold_for_site(run)
            if run.status in ("skipped", "submitted"):  # Skip, or "I submitted it", pressed while it ran
                return
            # (or said where the desk doesn't hear it; not while the step just pressed may have sent it: that's looked
            # at first, and said)
            if not run.maybe_sent and await self._turned_down(run):
                return
            data, text = await self._look()
            run.page_info = _page_info(data)
            run.url = data["url"]
            run.page = srv.browser.current_tab or run.page
            if run.hand_stop is not None:
                await self._learn_from_hand(run, data, text)
            if (run.seen_form and not ps.pressed and (gone := sorted(confirmations(text)))
                    and not _mid_application(data, text, run.part_way == _thanks_place(data, text))
                    and not self._denied(run, data, gone[0])):
                # Back on a job the desk filled in, before it has pressed anything: the person pressed the
                # site's own Submit and then Resume (Workday's Candidate Home shows "Application Submitted").
                # It went, so it's marked applied and never filled in again. (Not a step of the form that
                # thanks them: "Thank you for your application. Please complete the below questions.")
                srv.tracker().update(run.job_id, status="applied", note="submitted on the site")
                run.status, run.need, run.blocking, run.left = "submitted", "", False, False
                run.marked = not run.pressed_before  # (sent by the person, unless the desk's own press may have)
                self._forget_draft_changes(run)  # (gone in: its draft's changes are no longer kept)
                run.reason = f"Submitted: {_site(run, data)} says \u201c{gone[0]}\u201d."
                self._log(run, run.reason)
                return
            known = srv.tracker().get(run.job_id, with_description=False) or {}
            applied = _applied_before(data, text, run.title or str(known.get("title") or ""),
                                      str(known.get("location") or ""))
            if applied and not self._denied(run, data, applied):
                # applied to already (by hand, or before the tracker knew): never filled, or sent, again
                srv.tracker().update(run.job_id, status="applied", note="the site says it was applied to already")
                run.status, run.need, run.blocking, run.left = "submitted", "", False, False
                run.marked = not run.pressed_before  # (sent by the person, unless the desk's own press may have)
                self._forget_draft_changes(run)  # (gone in: its draft's changes are no longer kept)
                run.reason = (f"Applied to already: {_site(run, data)} says "
                              f"\u201c{applied}\u201d It isn't filled in again.")
                self._log(run, run.reason)
                return
            cookies = await self._decline_cookies(run, data, text)
            if cookies is False:
                await self._bring_forward(run, ("cookie_banner", data))
                self._pause(run, "stuck", f"{_cap(_site(run, data))} shows a cookie banner over the page that "
                    f"the "
                            "desk can't decline for you. Choose in the banner in the desk's browser window, "
                            "then press Carry on." + ("" if _cookie_setting() else " To have the desk accept "
                            "banners that have no way to decline, choose that in Settings, under Applying."),
                            code="cookie_banner")
                self._watch(run, data)
                return
            if cookies:
                data, text = await self._look()
                run.page_info = _page_info(data)
            kind = classify(data, text)
            ps.at = _step_page(data), bool(_app_fields(data))
            self._their_press(run, data)
            await self._other_jobs(run, ps, data, text)
            if await self._led_off(run, ps, data, text):
                return
            self._step_shown(run, ps, data, text)
            if not run.maybe_sent:  # (a further step of this application: its own buttons, whatever stands there)
                ps.others = set()
            limited = _try_later(data)
            if limited and not (waited_out and not ps.pressed and not ps.sign_ins):
                # "Too Many Attempts. Try Again Later." (Oracle after many sign-up emails in a day):
                # its Continue goes back to the posting, and pressing on only goes round again.
                # Where the person pressed Resume on it, they've waited: carry on from there.
                await self._bring_forward(run)
                # (a block said with "try again later": the block it is, never the site's passing trouble)
                refusal = "" if kind == "bot_check" else re.sub(r"\s+", " ", next(
                    (t for t in [limited, str(data.get("title") or ""), *(data.get("headings") or [])[:2]]
                     if _BLOCKED_LATER.search(t)), "")).strip()
                self._pause(run, "stuck", f"{_cap(_site(run, data))} turned the desk's browser away ({refusal}). Open "
                            "the posting in your own browser to apply there, or press Carry on to try again later."
                            if refusal else f"{_cap(_site(run, data))} says \u201c{limited}\u201d" + _LEAVE_IT,
                            code="site_blocks" if refusal else "try_later")
                if refusal:
                    run.no_retry = True
                    return
                run.try_later = run.status == "needs_you"
                # (tried again by itself only where its words are the site's passing trouble: never a rate limit, the
                # site's defence (a bare 429, Cloudflare's 1015), nor a page read as a bot check; and never on a step
                # that may email the person (a sign-in's, an account's, an emailed code's: Run.email_step), where
                # another try asks again (Oracle's "Too Many Attempts" after its sign-up emails, "We couldn't send the
                # verification code": the review of the try after a site's error)
                run.no_retry = kind == "bot_check" or bool(_RATE_LIMITED.search(limited))
                run.email_step = (run.email_step or _may_email(run, data, kind, None, None)
                                  or any(f.get("kind") == "password" for f in data.get("fields") or []))
                return
            actions = data.get("actions") or []
            entry_here = any(_action_in(a) and not a.get("disabled") for a in actions)
            # (a link that only scrolls to the form with this page's boxes says that form is the application: pick_next
            # never presses it)
            goes_in = any(_action_in(a) and not a.get("disabled") and not _to_the_boxes(a, data)
                          for a in actions)
            if kind == "form" and goes_in and not _application_like(data) and not _apply_is_the_boxes(data) \
                    and not _drawn_by_apply(run, data):
                kind = "page"  # a posting with a "send me similar jobs" box: go in through Apply
            if (kind == "page" and not data.get("fields") and _RESET_DONE.search(text[:2000])
                    and not _RESET_SENT.search(text[:2000]) and password_for(data.get("url") or "") is not None
                    and any(re.match(r"^(sign|log) ?in$", a.get("text", "").strip(), re.I) for a in actions)):
                kind = "sign_in"  # "Password has been reset" and its "Sign In" (Workday's, issue #112, note 14)
            # a step of making an account on the email-first sign-in that had none for the email
            view = (_email_account_view(data) if run.account_page and run.account_page == _bare(data.get("url") or "")
                    else None)
            if run.account_page and view is None and kind in ("form", "sign_in"):
                run.account_page = ""  # on to the application (or back at its sign-in): no longer read as one
            # the rest of a Create Account, on a page of its own (UKG Pro's "Almost there!"): not the application
            # (of the account's own place: a widget's frame around it, its password box or its "Sign Up", isn't it)
            finish = _finish_button(data, text) if kind == "form" else None
            if (run.account_made and kind in ("form", "email_code") and not run.resetting and view is None
                    and finish is None):
                # on from Create Account to the application (its sign-in got in) or to verifying the email:
                # only now is the account said to be made. A form that went away (a Workday site swaps it
                # for its Sign In) isn't that, nor the account's own next step
                self._log(run, run.account_made)
                run.went_in.account(run.account_made)
                run.account_made = ""
                run.account_in = True
                note_account(str(data.get("url") or ""), "made")  # (one known there from now on: _sign_in_lap)
            lap = _Lap(data=data, text=text, kind=kind, view=view, finish=finish, entry_here=entry_here)
            if kind != "bot_check" and (kind != "form" or view is not None or finish is not None):
                # (a page before the application's own, for what going on from it agrees to; or, past the form's first
                # or with a step's number, one of it with words alone: _look_over)
                await self._look_over(run, data, "account" if kind != "page" else "words" if step_numbers(data)
                                      or not run.went_in.over.just_opened else "posting")
            then = await self._off_to_the_list(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            then = await self._site_lap(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            then = await self._reset_lap(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            if lap.kind == "sign_in":
                if await self._sign_in_lap(run, ps, lap) is _Then.STOP:
                    return
                continue
            then = await self._code_and_notice_lap(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            if await self._opened_on_a_list(run, ps, lap) is _Then.STOP:
                return
            if lap.kind == "form":
                then = await self._form_lap(run, ps, lap)
                if then is _Then.STOP:
                    return
                if then is _Then.AGAIN:
                    continue
            then = await self._pick_action(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            then = await self._before_press(run, ps, lap)
            if then is _Then.STOP:
                return
            if then is _Then.AGAIN:
                continue
            if await self._press(run, ps, lap) is _Then.STOP:
                return
        self._pause(run, "stuck", "This application has more pages than I expected, and I haven't reached its review "
                    "page. Check where it is in the desk's browser window, press its Next if "
                    "there's more, then press Carry on.", code="too_long")

    async def _off_to_the_list(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """A way in pressed on a page (ps.entry_from) that landed on the site's list of jobs, on the same site (Station
        Casinos' Oracle, live run 144: its header's "Apply Now", a link to <site>/requisitions): an Apply pressed
        there could be any job's. Gone back from to the page it was pressed on, and tried once more; landed there again,
        said, back on that page. ON for any other page (and while the press's page is still showing)."""
        if ps.entry_from is None:
            return _Then.ON
        (came_from, button), url = ps.entry_from, str(lap.data.get("url") or "")
        if _bare(url) == _bare(came_from):
            return _Then.ON  # (not gone on yet)
        ps.entry_from = None
        if not _job_list(url) or _job_list(came_from) or \
                (urlparse(url).hostname or "").lower() != (urlparse(came_from).hostname or "").lower():
            return _Then.ON
        if _closed_notice(lap.data, lap.text):
            return _Then.ON  # (the site says the posting closed: said, and skipped, as it is: the review)
        ps.list_returns += 1
        with contextlib.suppress(Exception), tally.part("answer"):
            await run.page.go_back(wait_until="load")
        if _bare(run.page.url) != _bare(came_from):
            # (Back that doesn't get there: a list the site went to with location.replace, or in a tab of its own)
            with contextlib.suppress(Exception):
                await run.page.goto(came_from, wait_until="load")
        back = _bare(run.page.url) == _bare(came_from)
        ps.waited.clear()  # (the page gone back to is a new visit: its late buttons waited on again)
        if ps.list_returns > 1 or not back:
            await self._bring_forward(run)
            self._pause(run, "stuck", f"“{button}” on this job's page goes to {_whose(run, lap.data)} list "
                        "of jobs, not to this job's application"
                        + (", so I went back to the posting" if back else "") + ". Open the job's application in the "
                        "desk's browser window, then press Carry on; or skip the job.", code="no_way_in")
            return _Then.STOP
        self._log(run, f"“{button}” went to {_whose(run, lap.data)} list of jobs, not this job's "
                  "application, so I went back to the posting")
        return _Then.AGAIN

    async def _site_lap(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """The lap's page as the site left it, before any account's steps: one that couldn't be reached, one
        asking for a refresh (reloaded, once a job), one that turned the desk's browser away, a web server's error page
        (a posting's own reloaded once, or said), a bot check. Then the inbox's turn for the steps that may email the
        person, the steps of making an account on an email-first sign-in, and a Create Account form that draws its
        application below it. Sets lap.manage: whether the account's steps are the desk's on this page."""
        if str(lap.data.get("url") or "").startswith("chrome-error://"):
            host = unreached_host(lap.data, lap.text)
            where = f"{host}, which" if host else "a page that"
            # (Chromium's own code on that page, for the log and the stop's record: a reset, an address in use, ...)
            code = re.search(r"\bERR_[A-Z0-9_]+\b", lap.text or "")
            run.net_error = code[0] if code else ""
            if run.net_error:
                self._log(run, f"the browser said {run.net_error}")
            gone = (f" I had just pressed \u201c{_short(run.maybe_sent)}\u201d, so it may have gone in: check your "
                    "email or the site first." if run.maybe_sent else "")
            self._pause(run, "stuck", f"The application went on to {where} couldn't be reached, so the page "
                        f"didn't load.{gone} Press Carry on to try again, or open the posting in your own browser "
                        "to apply there.", code="site_unreachable")
            return _Then.STOP
        # (its error page with no form, whatever its header holds: a "Sign In" there isn't a sign-in to hand over)
        broke = lap.kind != "bot_check" and not _app_fields(lap.data) and _REFRESH_ASKED.search(lap.text)
        if broke and run.met_check:
            # after a check on this job it's the site's refusal: never loaded again by the desk, nor tried again
            await self._bring_forward(run)
            if run.may_resend:
                self._said_maybe_sent(run)
                return _Then.STOP
            self._pause(run, "stuck", f"{_cap(_site(run, lap.data))} showed an error after its check that you're a "
                        "person (\u201cSomething went wrong\u201d). I haven't loaded the page again. Try later: press "
                        "Carry on then, or open the posting in your own browser to apply there.", code="site_blocks")
            run.no_retry = True
            return _Then.STOP
        if broke and run.refreshed:
            # asked to refresh again after the one reload a job (Circle K's Workday, run 63: its Take Assessment
            # step, reached again, said the same): the site's own trouble, said for what it is
            await self._bring_forward(run)
            if run.may_resend:
                self._said_maybe_sent(run)
                return _Then.STOP
            self._pause(run, "stuck", f"{_cap(_site(run, lap.data))} said \u201cSomething went wrong\u201d again and "
                        "asked for the page to be refreshed, and I had reloaded once already for this application. "
                        "That's the site's own trouble: reload the page in the desk's browser window (now, or later "
                        "if it still says so), then press Carry on.", code="site_went_wrong")
            return _Then.STOP
        if broke and run.page is not None:
            if run.may_resend:  # (what a press that may have sent it led to: a reload may send it again)
                await self._bring_forward(run)
                self._said_maybe_sent(run)
                return _Then.STOP
            # KLA's Workday right after its sign-in (live, Oct 2026): "Something went wrong. Please refresh
            # the page and then try again." Done, once a job
            run.refreshed = True
            ps.waited.clear()  # (a new page: its late buttons waited on, whatever was before it)
            # and the steps it goes through again after that are no circle (Circle K's Workday, run 44: asked
            # on Voluntary Disclosures, it started again at My Information), nor more steps than expected. Once a
            # job, so a real circle after it is still caught on its next lap
            ps.since, ps.more = len(ps.pressed), ps.steps
            ps.refreshed_at = len(ps.pressed)
            self._log(run, f"{_site(run, lap.data)} said something went wrong and asked for the page to be "
                      "refreshed, so I reloaded it")
            with contextlib.suppress(Exception), tally.part("answer"):
                await run.page.reload(wait_until="load")
            return _Then.AGAIN
        # (on a page with nothing to fill but its language, and its later headings only where the page is a job
        # system's error page with no way on: iCIMS's edge's, run 74, at four employers at once, said "Request Not
        # Acceptable" under "Oops, something went wrong" and "Technical Details:". Never a posting's own words, a dress
        # code's "Not Acceptable", nor a frame's 403 on a posting with its Apply: the review of 0.3.160)
        bare = not _app_fields(lap.data)
        heads = lap.data.get("headings") or []
        deep = heads[1:] if (_ERROR_PAGE.search(lap.text[:2000])
                             and pick_next(lap.data.get("actions") or [], lap.kind == "form") is None) else []
        refused = next((t for t in [lap.data.get("title") or "", *heads[:1], *deep] if _TURNED_AWAY.search(t)), "") \
            or _turned_away_page(lap.data, lap.text)
        if lap.kind in ("page", "form") and bare and refused:
            refusal = re.sub(r"\s+", " ", refused).strip()
            self._pause(run, "stuck", f"{_cap(_site(run, lap.data))} turned the desk's browser away ({refusal}). "
                        "Open the posting in your own browser to apply there, or press Carry on to try "
                        "again later.", code="site_blocks")
            return _Then.STOP
        # (a web server's own error page and nothing else: the site's trouble, said in its words. Never a page with
        # a box or a way on, nor a posting whose own words say so beside its Apply. A posting's own address that
        # answers so is reloaded once first (nothing pressed on it: a 5xx is the most passing trouble there is);
        # a page a press led to is said at once (UKG Pro's sign-in, run 106: a reload may send its form again);
        # one that answered Submit is never to be reloaded, as the review page says of a Submit pressed before)
        page_title = str(lap.data.get("title") or "")
        failed = page_title if _SERVER_ERROR.search(page_title) or _SERVER_ERROR_CODE.search(page_title) else \
            next((h for h in heads[:1] if _SERVER_ERROR.search(h)), "")
        if (lap.kind == "page" and failed and not lap.data.get("fields")
                and pick_next(lap.data.get("actions") or [], False) is None):
            words = re.sub(r"\s+", " ", failed).strip()
            whose = _whose(run, lap.data)
            if run.pressed_before:
                await self._bring_forward(run)
                self._pause(run, "stuck", f"{_cap(whose)} page came back as its web server's error page "
                            f"({words}) after Submit was pressed for this job, with no confirmation "
                            "showing. Don't reload it (that may send the application again): check your "
                            "email or the site for a confirmation, then press \u201cI submitted it "
                            "myself\u201d if it went through, or open the "
                            "posting again later and press Carry on.", code="check_submit")
                return _Then.STOP
            if (run.opened_fresh and not ps.pressed and not ps.sign_ins and not ps.agreed and not run.seen_form
                    and not run.start_reloaded and not run.hands_on and not run.refreshed and not run.load_reloaded
                    and not run.accounts_tried and not run.account_made and not run.resetting
                    and not run.reset_from and run.page is not None):
                run.start_reloaded = True
                self._log(run, f"{whose} page came back as its web server's error page ({words}), so I reloaded it")
                with contextlib.suppress(Exception), tally.part("answer"):
                    await run.page.reload(wait_until="load")
                return _Then.AGAIN
            again = (", even after I reloaded it" if run.start_reloaded and run.opened_fresh and not ps.pressed
                     else "")
            await self._bring_forward(run)
            run.email_step = run.email_step or _may_email(run, lap.data, lap.kind, lap.view, lap.finish)
            self._pause(run, "stuck", f"{_cap(whose)} page came back as its web server's error page ({words}), "
                        f"without the application{again}. That's the site's own trouble: reload the page in "
                        "the desk's browser window (now, or later if it still says so), then "
                        "press Carry on.",
                        code="site_error")
            return _Then.STOP
        if lap.kind == "bot_check":
            await self._bring_forward(run)
            self._pause(run, "bot_check", _BOT_CHECK_SAYS, seen=lap.data, code="bot_check")
            return _Then.STOP
        if _may_email(run, lap.data, lap.kind, lap.view, lap.finish):
            run.email_step = True  # (a stop on this page is never tried again by itself: Run.email_step)
            ps.email_lap = lap.kind != "sign_in"  # (nor on the next, but after a sign-in with its password)
            # one job under way at a time in the steps that may email the person (the inbox is one)
            if inbox_wait := await self._take_inbox(run):
                ps.began += inbox_wait
                ps.steps -= 1  # (a wait's no step: the page is looked at again, as it is after it)
                return _Then.AGAIN
        elif lap.kind == "form":
            run.inbox, run.inbox_since = False, 0.0  # into its application: another job's sign-in may go ahead
        if lap.view in ("consent", "email", "options"):
            # the desk's to take on only where it began making the account (settings.manage_accounts);
            # the code step is an emailed code's, below (with its Submit pressed: _account_code_button)
            if run.accounts_tried and _may_manage_accounts():
                if await self._email_account_step(run, lap.data, lap.view):
                    return _Then.AGAIN
                return _Then.STOP
            await self._bring_forward(run)
            self._pause(run, "sign_in", f"{_cap(_site(run, lap.data))} has no account for your email yet, and its "
                        "steps of making one are yours: finish them in the desk's browser window (or sign "
                        "in with the email you use there); the desk "
                        "carries on by itself after that.", seen=lap.data, code="account_theirs")
            return _Then.STOP
        if (lap.kind == "sign_in" and not ps.account_waited and not run.resetting
                and not _account_and_application(lap.data)
                and sum(f.get("kind") == "password" and not _code_box(f) for f in lap.data.get("fields") or []) >= 2):
            # A Create Account form: Qorvo's draws its application below it a moment later
            ps.account_waited = True
            await self._wait_for_application(lap.data)
            return _Then.AGAIN
        if lap.kind == "sign_in" and _account_and_application(lap.data):
            await self._apply_with_account(run, lap.data)
            return _Then.STOP
        lap.manage = (lap.kind in ("sign_in", "page", "email_code") or run.resetting) and _may_manage_accounts()
        return _Then.ON

    async def _reset_lap(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """A password reset under way (settings.manage_accounts): a spent reset link, the reset's "email
        sent" page and the wait for its email, the new password set on the site's form; the reset left behind on a form
        past the sign-in; an account there already for the email after one was made (its password reset); and an
        account that waits on its emailed verification link."""
        if (lap.manage and run.resetting and run.reset_opened and not _new_password_boxes(lap.data, lap.text)
                and (refused := _reset_refused(lap.data, lap.text))):
            # the reset link from the inbox opened on a page that says it's spent (expired, used, invalid), with no
            # new-password boxes: nothing to set there, and the account is there (never a Create Account)
            if run.reset_spent_said and run.reset_from and run.page is not None:
                # Resume on its card, the tab still on the spent page: the person set the password through a new
                # email's link in their own browser, as the card asks. Back to the sign-in for one more try; a
                # refusal there is said (reset_opened), never a Create Account
                run.resetting, run.reset_spent_said = False, False
                await self._back_to_sign_in(run)
                ps.sign_ins.clear()
                run.sign_in_tries = min(run.sign_in_tries, SIGN_IN_TRIES - 1)
                return _Then.AGAIN
            run.reset_spent_said = True
            await self._bring_forward(run)
            site = _site(run, lap.data)
            whose = _whose(run, lap.data)
            self._pause(run, "sign_in", f"The password reset link from your email opened on {whose} page "
                        f"saying \u201c{refused.rstrip(' .')}\u201d, so the desk couldn't set your saved "
                        f"password there. Ask {site} for a new reset through its \u201cForgot password\u201d and open "
                        "the new email's link, set the password you saved on the desk"
                        f"{shown_where(self.standalone)} as the new one (or another, and save that one on the "
                        "desk), then press Carry on: the desk signs in with it.", seen=lap.data, code="reset_failed")
            return _Then.STOP
        # On the reset's "email sent" page, or back from waiting on an email that didn't come, on whatever
        # page the site left (Workday's reset form stays, filled, with its "if an account exists" note,
        # which can read as a form: so before a form's "past the sign-in" below)
        sent_page = lap.kind in ("page", "email_code") and bool(_RESET_SENT.search(lap.text))
        if lap.manage and run.resetting and (sent_page or run.reset_no_mail):
            if not run.reset_waited:
                await self._await_reset_email(run, lap.data)
                return _Then.STOP
            if run.reset_no_mail and run.reset_spent:
                # its wait ran out on an email whose link was opened already (a site that sent the same link again,
                # or an earlier reset's): an email came, so the account is there, and it's never "no email: no
                # account there, make one". Left where it is: a new reset's link opened in the tab is set on Resume
                run.reset_no_mail = run.reset_spent = False
                run.reset_opened = run.account_known = True
                await self._bring_forward(run)
                site = _site(run, lap.data)
                whose = _whose(run, lap.data)
                self._pause(run, "sign_in", f"{_cap(site)} emailed you a password reset, but its link is one the "
                            "desk opened already (a reset link works once), so it couldn't set your saved "
                            f"password with it. Ask {site} for a new one through its \u201cForgot "
                            "password\u201d in the desk's browser window, or open that email's link "
                            "yourself; set the password you saved on the desk"
                            f"{shown_where(self.standalone)} as the new one (or another, and save that one on the "
                            "desk), then press Carry on: the desk signs in with it.", seen=lap.data,
                            code="reset_failed")
                return _Then.STOP
            # Resume pressed on it: the person set the password from the email themselves (or the
            # inbox wait ran out), so back to the sign-in page, where the saved password is tried again.
            # No email in RESET_MAIL_WAIT: most likely no account there, so the way to a new one instead.
            run.resetting = False
            if run.reset_from and run.page is not None:
                await self._back_to_sign_in(run)
                ps.sign_ins.clear()
                if run.reset_no_mail:
                    self._log(run, f"no password reset email came from {_site(run, lap.data)} in "
                              f"{RESET_MAIL_WAIT // 60} minutes, so I went back to make an account there")
                    ps.sign_ins["submitted"] = ps.sign_ins["wants_account"] = 1
                else:  # the saved password is the site's now, as the person was asked: one more sign-in
                    run.sign_in_tries = min(run.sign_in_tries, SIGN_IN_TRIES - 1)
                return _Then.AGAIN
        if lap.kind == "form" and lap.finish is None:
            run.resetting = False  # past the sign-in, however the password was set
            if run.sign_in_tries:  # (the saved password signed in: an account of theirs is there, _sign_in_lap)
                note_account(str(lap.data.get("url") or ""), "signed in")
            run.sign_in_tries = 0  # (and none of its sign-ins was refused)
            run.reset_set = run.reset_opened = run.reset_spent = run.reset_spent_said = False  # (a refusal after
            # this is the ordinary one)
        if lap.kind == "sign_in":
            # signed in (or an account made) since a refresh for "Something went wrong": the page after it is the
            # account's, not what the refresh brought back (presses alone count the steps: the review of 0.3.172)
            ps.refreshed_at = None
        if lap.kind == "sign_in" and lap.manage and run.resetting:
            done_reset = await self._set_new_password(run, lap.data, lap.text)
            if done_reset == "set":
                ps.sign_ins.clear()  # the saved password is the site's now: signed in with afresh
                run.sign_in_tries = min(run.sign_in_tries, SIGN_IN_TRIES - 1)
                return _Then.AGAIN
            if done_reset == "paused":
                return _Then.STOP
        if (lap.kind == "sign_in" and lap.manage and not run.verifying
                and _wants_verification(run, lap.data, lap.text, ps.sign_ins)):
            # the account just made says it emailed a link to verify it (Banner Health's Workday, live,
            # Oct 2026): its Sign In takes no password before the link is opened. Or an account there from
            # before, never verified, refuses the sign-in for that (Vanguard's, the test identity, run 98:
            # "Verify your account before you sign in or request a verification email", in the page's own
            # alert: a sign-in's help or a one-box Create Account form saying so elsewhere isn't a refusal, the
            # review of 0.3.178): the same wait, and not a password reset, which such an account gets no email
            # for (runs 96 and 97: none in 3 minutes). Or the account made in this job on an earlier pass (a
            # Resume before its link was opened), the page still saying it emailed the link (the review's).
            # Not on the pass after that wait (the link opened from the inbox, or the person's Resume: the
            # account is verified, though the page still shows the words it refused with): the saved password
            # is tried once, which spends run.verifying
            await self._await_verify_email(run, lap.data, lap.text)
            return _Then.STOP
        said_exists = "\n".join([*(lap.data.get("errors") or []), lap.text[:3000]])
        if lap.kind == "sign_in" and lap.manage and ps.sign_ins.get("made") and _says_account_exists(said_exists):
            # the email has an account there already, and the saved password didn't sign in to it (after the wait
            # for the account's verification above: an account just made, its link not yet opened, gets that wait,
            # never a reset: the review of fix-ready-check, round 2)
            note_account(str(lap.data.get("url") or ""), "the site says it exists")
            asked = await self._ask_for_reset(run, lap.data, ps.sign_ins)
            if asked == "paused":
                return _Then.STOP
            if asked == "no_account":
                ps.sign_ins["submitted"] = ps.sign_ins["wants_account"] = 1
                return _Then.AGAIN
        return _Then.ON

    async def _sign_in_lap(self, run: Run, ps: _Pass, lap: _Lap) -> Literal[_Then.AGAIN, _Then.STOP]:
        """The lap's page is a sign-in: the saved password tried on it (_sign_in), a refused one reset or
        a new account made where the desk may (settings.manage_accounts), and otherwise the person's, said for what it
        is. AGAIN or STOP, never ON: a sign-in page is as far as its lap goes."""
        # With the inbox watched, a refused password is reset before a new account is made (the
        # owner's choice: an account there already is the likelier, on a second application), where the desk knows of
        # an account of theirs there (accounts.json: made, signed in to, a reset emailed, or the site said it exists).
        # Where it knows of none, Create Account first, and a reset only once the site says the email has one (the
        # owner's note 46, Oct 20: a site they'd never had an account at was asked for a reset)
        # (and where the tracker has a job applied to at the same place: an account from before the desk kept any)
        reset_first = lap.manage and not run.reset_asked and self.mail_login() is not None
        if reset_first and not run.account_known:
            applied = self.srv.tracker().applied_urls()
            reset_first = any(account_known(str(u or ""), applied)
                              for u in [lap.data.get("url"), *(lap.data.get("frame_urls") or {}).values()])
        shown = lap.data  # (what the page said before it's filled in again)
        done = await self._sign_in(run, lap.data, ps.sign_ins, reset_first=reset_first)
        if done == "submitted":
            run.verifying = False  # (the one sign-in after a verification wait, spent: refused again, it waits again)
        if done in ("email_step", "submitted", "create_account"):
            ps.sign_ins[done] = ps.sign_ins.get(done, 0) + 1
            if done == "create_account":
                # its form a moment after the press (Edwards Vacuum's SAP screen set, run 60: the sign-in read
                # again at once, its link pressed again, which starts it over, and the desk stopped)
                await self._wait_for_change(lap.data, LATE_BUTTONS_WAIT)
            return _Then.AGAIN
        if done == "refused":
            if lap.manage and not run.verifying:
                # the refusal as it stands now, not as the lap's look had it: Workday's comes a moment after the
                # press (Vanguard's, run 100: the look saw the form alone, the sign-in counted as refused, and a
                # reset was asked for). Its alert may still be on its way where the sign-in counted as refused
                # at once (no settle wait on this pass: the review): a moment more for it. For want of the
                # account's verification (an account from before, or the one just made), it's the wait
                shown_now, shown_text = await self._look()
                deadline = time.monotonic() + REFUSAL_SETTLE
                while (not shown_now.get("errors") and time.monotonic() < deadline
                       and sum(f.get("kind") == "password" and not _code_box(f)
                               for f in shown_now.get("fields") or []) == 1):
                    await asyncio.sleep(0.5)
                    shown_now, shown_text = await self._look()
                if _wants_verification(run, shown_now, shown_text, ps.sign_ins):
                    # (the account made: its sign-in waits on the link, it isn't refused)
                    await self._await_verify_email(run, shown_now, shown_text)
                    return _Then.STOP
            run.account_made = ""  # (its sign-in is refused: no account was made)
        asked = await self._ask_for_reset(run, lap.data, ps.sign_ins) if done == "refused" and lap.manage else None
        if asked == "paused":
            return _Then.STOP
        if asked == "no_account":  # back on the sign-in page: its way to a new account, next
            ps.sign_ins["submitted"] = ps.sign_ins["wants_account"] = 1
            return _Then.AGAIN
        await self._bring_forward(run)
        if done in ("prefilled", "filled"):
            lap.data, _ = await self._look(text=False)
            run.page_info = _page_info(lap.data)  # the page as filled
        if done == "prefilled" and _account_and_application(lap.data):
            await self._apply_with_account(run, lap.data)  # its application was drawn after all
            return _Then.STOP
        if (done == "prefilled" and lap.manage and not run.accounts_tried and run.account_answers
                and _security_asked(lap.data) and not _security_answered(lap.data)):
            # as answered on the card: in, its button is pressed next (_make_account)
            if await self._fill_account_answers(run, lap.data) == "failed":
                self._pause(run, "sign_in", f"I filled in {_whose(run, lap.data)} Create Account form with "
                            f"your details and {_password_said(lap.data)}, but couldn't put your answers to its "
                            "security questions into it. Fill them in in the desk's browser window, "
                            "tick their terms box if there is one and create the account; "
                            "the desk carries on after that.", seen=lap.data, code="security_questions")
                return _Then.STOP
            lap.data, _ = await self._look(text=False)
        if done == "prefilled" and lap.manage and not run.accounts_tried and await self._make_account(run, lap.data):
            # a new account: its sign-in (where the site asks for one) is tried afresh, once more
            # however many the refused password had
            # (and its settle wait is the new sign-in's own: spent on the page before the account, the next
            # press counted as refused at once, before Workday's "An email has been sent" was drawn: 0.3.180)
            ps.sign_ins.pop("submitted", None), ps.sign_ins.pop("create_account", None), \
                ps.sign_ins.pop("settled", None)
            ps.sign_ins["made"] = 1
            run.sign_in_tries = min(run.sign_in_tries, SIGN_IN_TRIES - 1)
            return _Then.AGAIN
        if done == "prefilled" and run.accounts_tried:
            # pressed for this job already, and it didn't go through: never pressed again
            run.account_made = ""
            wants = _account_wants(shown, lap.data) or ("see the page in the desk's browser window (a picture "
                                                        "code, say, or a password it doesn't accept).")
            wants += await self._boxes_cover(_account_view(lap.data))
            self._pause(run, "sign_in", f"I pressed {_whose(run, lap.data)} Create Account with your details "
                        f"and {_password_said(lap.data)}, and it wants something more: {wants} Finish it there; the "
                        "desk carries on after that.", seen=lap.data, code="account_form_more")
            return _Then.STOP
        if done == "prefilled":
            first = (f" {_cap(_password_said(lap.data))} didn't sign in there, so this is probably your first "
                     "application with them; if you do have an account, sign in instead."
                     if ps.sign_ins.get("create_account") else "")
            fields = lap.data.get("fields") or []
            user = (" (your email as its user name: sign in there with it)" if any(
                _user_name_box(f) for f in fields if f.get("kind") in ("text", "email")) else "")
            there = "On the Create Account form in the desk's browser window, "
            asks = (there + "fill in anything it still asks for (a picture code, say), tick its terms box if there "
                    "is one and create the account (then verify your email if they ask)")
            card: list[dict[str, Any]] = []
            if _security_asked(lap.data):  # (never made up, so never pressed for the person: _make_account)
                captcha = _captcha_on(lap.data)
                if _security_answered(lap.data):  # (yours from the card, in: its button wasn't pressed)
                    statement = _privacy_statement(lap.data) is not None and not run.statement_accepted
                    asks = (there + "check that your answers to its security questions are in" + (
                            ", solve its CAPTCHA (that's yours)" if captcha else "") + (
                            ", read and accept its data privacy statement (it agrees to something in your name, "
                            "so it's yours: accept it if you're happy to)" if statement else "")
                            + ", tick its terms box if there is one and create the account (then verify your "
                            "email if they ask)")
                else:  # (a CAPTCHA too: the person's whatever's answered here, so no card)
                    card = [] if run.accounts_tried or captcha else await self._account_card(run, lap.data)
                    asks = ("Answer its security questions here (their answers are yours to choose: the desk never "
                            "makes up answers, and they go into this form alone and are never remembered) and the "
                            "desk creates the account, or fill them in and create the account yourself on the "
                            "Create Account form in the desk's browser window" if card else
                            there + "fill in its security questions and their answers, which are yours to choose "
                            "(the desk never makes up answers)" + (
                                ", solve its CAPTCHA (that's yours)" if captcha else "")
                            + " and create the account (then verify your email if they ask)")
            elif _captcha_on(lap.data):  # (never touched, so never pressed for the person either)
                asks = (there + "solve its CAPTCHA (that's yours), tick its terms box if there is one and create "
                        "the account (then verify your email if they ask)")
            elif _privacy_statement(lap.data) is not None and not run.statement_accepted:  # (SuccessFactors')
                asks = (there + "read and accept its data privacy statement (it agrees to something in your name, "
                        "so it's yours: accept it if you're happy to), then create the account (and verify your "
                        "email if they ask)")
                first += (" (The desk accepts an employer's privacy notice for you outside practice mode: turn on "
                          "Agree to required notices and statements for me in Settings, under "
                          "Applying.)" if not _may_accept_notices()
                          else " I tried to open it and accept it for you, and couldn't." if lap.manage else "")
                # (the statement it opened for them is open still: paused on)
                lap.data, _ = await self._look(text=False)
            self._pause(run, "sign_in", f"{asks}; the desk carries on after that. "
                        f"I filled in {_whose(run, lap.data)} Create Account form with your details and "
                        f"{_password_said(lap.data)}{user}." + first, card or None, seen=lap.data,
                        code="account_captcha" if _captcha_on(lap.data) else "security_questions"
                        if _security_asked(lap.data) else "account_form_filled")
            return _Then.STOP
        if done == "filled":
            self._pause(run, "sign_in", f"I filled in your email and {_password_said(lap.data)} on "
                        f"{_whose(run, lap.data)} sign-in form. Press its sign-in button in the desk's "
                        "browser window; the desk carries on after that.", seen=lap.data,
                        code="account_theirs")
            return _Then.STOP
        if done == "refused" and (run.reset_set or run.reset_opened):
            # Right after the desk set the saved password through the site's own reset, or opened its link: the
            # account is there, so never a Create Account (KLA's Workday, the reset probe's second pass, run
            # 136: a spent link's reset set nothing, and the desk pressed Create Account)
            told = next((e for e in lap.data.get("errors") or [] if not _ERROR_COUNT.match(e.strip())), "")
            it_says = f" (it says \u201c{told[:160].rstrip(' .')}\u201d)" if told else ""
            opening = (f"I set {_password_said(lap.data)} through {_whose(run, lap.data)} password reset, and it still "
                      f"doesn't sign in there{it_says}. The site may not have taken it" if run.reset_set else
                      f"{_cap(_password_said(lap.data))} still doesn't sign in on {_site(run, lap.data)} after its "
                      f"password "
                      f"reset{it_says}. The reset may not have set it")
            self._pause(run, "sign_in", opening + ": a reset link works once, and some sites won't take "
                        "back a password you've used there before. Reset it there to the one you saved on "
                        f"the desk{shown_where(self.standalone)} (or another, and save that one on the desk), then "
                        "press Carry on: the "
                        "desk signs in with it.", seen=lap.data, code="reset_failed")
            return _Then.STOP
        if done == "refused":  # and no reset (one was asked for already, or the site has no way to one)
            told = next((e for e in lap.data.get("errors") or [] if not _ERROR_COUNT.match(e.strip())), "")
            self._pause(run, "sign_in", f"{_cap(_password_said(lap.data))} didn't sign in on {_site(run, lap.data)}"
                        + (", before or after I pressed its Create Account" if run.accounts_tried else "")
                        + (f" (it says \u201c{told[:160].rstrip(' .')}\u201d)" if told else "") + "."
                        + (" So that your account there isn't locked, the desk won't try it again for "
                           "this job unless you press Carry on."
                           if run.sign_in_tries >= SIGN_IN_TRIES else "")
                        + " Sign in in the desk's browser window and the desk carries on by itself "
                          "after that; or reset the password through its \u201cForgot password\u201d "
                          f"to the one you saved on the desk{shown_where(self.standalone)}, then press "
                          "Carry on: the desk signs in with it.", seen=lap.data, code="sign_in_refused")
            return _Then.STOP
        tip = _password_tip(lap.data["url"])
        failed = f" {_cap(_password_said(lap.data))} didn't sign in there." if ps.sign_ins.get("submitted") else ""
        self._pause(run, "sign_in", f"Sign in (or create your account) on {_site(run, lap.data)} in the "
                    "desk's browser window; the desk carries on by itself after that." + failed
                    + tip,
                    seen=lap.data, code="sign_in_refused" if failed else "account_theirs")
        return _Then.STOP

    async def _code_and_notice_lap(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """An emailed code or link to confirm the email (the person's, while the desk watches the
        inbox for it), a notice over the page (agreed to for the person with settings.accept_notices, or theirs), the
        rest of a Create Account on a page of its own, and a Create Account that asks for the email first."""
        if lap.kind == "email_code":
            await self._bring_forward(run)
            watching = (" Your email app password is saved, so the desk is also watching your inbox for it."
                        if self.mail_login() else "")
            if any(_code_box(f) for f in lap.data.get("fields") or []):
                self._pause(run, "email_code", "Type the code the site just emailed you into the desk's browser "
                    "window. "
                            "The desk carries on by itself after that." + watching,
                            seen=lap.data, code="email_code")
                run.mail_texted = _texted(lap.data)
                return _Then.STOP
            # The link opens in the person's own browser, which leaves this tab where it is
            self._pause(run, "email_code", "Open the link the site just emailed you, then reload this job's tab in the "
                        "desk's browser window. The link opens in your usual browser, so the tab doesn't change by "
                        "itself; the desk carries on after that." + watching, seen=lap.data, code="verify_pending")
            return _Then.STOP
        if (notice := _notice(lap.data)) is not None:  # the boxes behind it are filled once it's answered
            # (over a page with boxes, its language picker alone too, as before 0.3.161: its review)
            said = await self._answer_notice(run, lap.data, notice, ps.agreed,
                                             over_form=lap.kind == "form" or bool(lap.data.get("fields")))
            if said in ("agreed", "started"):
                return _Then.AGAIN
            if said == "paused":
                return _Then.STOP
        if lap.finish is not None:  # its boxes, its terms and its button (with settings.manage_accounts)
            if await self._finish_account(run, lap.data, lap.finish):
                return _Then.AGAIN
            return _Then.STOP
        if lap.kind == "form" and ps.sign_ins.get("create_account") and _email_first_account(lap.data):
            # the Create Account opened for the saved password asks for the email first (BrassRing's,
            # live, Oct 2026: its Continue emails a passcode there, the account's first step). The
            # desk's to go on with only with settings.manage_accounts, and never with a CAPTCHA on it
            captcha = _captcha_on(lap.data)
            if not captcha and _may_manage_accounts():
                if await self._email_account_step(run, lap.data, "email"):
                    return _Then.AGAIN  # (its passcode next: the inbox's, or the person's)
                return _Then.STOP
            await self._bring_forward(run)
            asks = (", with a CAPTCHA that's yours to solve: enter your email and solve it there"
                    if captcha else ". Making the account is yours: enter your email there")
            self._pause(run, "sign_in", f"{_cap(_password_said(lap.data))} didn't sign in on {_site(run, lap.data)}, "
                f"so I "
                        f"opened its Create Account, which asks for your email first{asks}, and go on in "
                        "the desk's browser window (or sign in with the email you use there); the desk "
                        "carries on by itself after that.", seen=lap.data, code="sign_in_refused")
            return _Then.STOP
        return _Then.ON

    async def _form_lap(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """The lap's page is a form: the person's once-answers, the profile's work and education blocks
        added, a resume kept from before replaced, the boxes filled from the profile, attestations ticked, and the page
        looked at again (lap.data, lap.text). Then what's still unanswered: filled again where answers drew new
        questions, a list that didn't load reloaded once, an unfit school's block or an extra empty one deleted, or the
        stop for what's left. ON with lap.entry_here as the page is after the fill."""
        if run.by_way_link:
            run.by_way_link = False  # (asked once: after their Carry on it's theirs)
            if other := _headed_by_another(lap.data, lap.text, run.title):
                await self._bring_forward(run)
                self._pause(run, "stuck", f"\u201cFill Out Application\u201d on {_site(run, lap.data)} opened an "
                            f"application that says it's for \u201c{_short(other)}\u201d, so I filled nothing in it. "
                            "If it is this job's, press Carry on; if not, open this job's posting in the desk's "
                            "browser window, or skip the job.", code="no_way_in")
                return _Then.STOP
        run.form_at = run.form_at or str(lap.data.get("url") or "")
        run.seen_form = True
        await self._hear(run, lap.data)
        if (ps.filled_at == len(ps.pressed) and _loaded_again(run.went_in.fresh, lap.data)
                and _EXPERIENCE_PAGE.search(" ".join(lap.data.get("headings") or []))):
            await asyncio.sleep(browser_module.SAVED_DRAW_WAIT / 1000)  # (cards the site kept are drawn a moment later)
        ps.filling, words = lap.data, await self.srv.browser.words_now()
        self._since_filled(run, ps, lap.data, words)
        ps.filled_at = len(ps.pressed)
        run.went_in.still_in(lap.data)
        run.went_in.words = _words_of(words)
        run.came_back_empty = False  # (the site's back: an empty page later is another's, the review of 0.3.171)
        run.filled_with = config.answers_key()
        once_failed = await self._fill_once(run, lap.data)
        ps.filled_values |= {norm(v) for v in run.once.values() if isinstance(v, str) and v.strip()}
        if _EXPERIENCE_PAGE.search(" ".join(lap.data.get("headings") or [])):
            # (Phenom's once a page as it was loaded: one that starts over reads the same, with its blocks gone)
            step, words = await self._step_loaded(run, lap.data) if lap.data.get("phenom") else ((), "")
            key = (_fingerprint(lap.data), step)
            if key not in ps.entries_done:
                ps.entries_done.add(key)
                drawing, had = page_read.set(lap.read), _words_of(await self.srv.browser.words_now())
                try:
                    for section in ("work", "education"):
                        if section not in ps.folded:
                            await self._add_blocks(run, ps, section, lap.data, step, words)
                finally:
                    page_read.reset(drawing)
                # (the blocks' own words are none drawn for an answer)
                run.went_in.words += _words_of(await self.srv.browser.words_now()) - had
        # a cover letter box while the job's letter is still being written: waited for (no part of the pass's own time)
        ps.began += await self._letter_ready(run, lap.data)
        # a skill row the person chose on the card to take out, before the profile's answers go in
        if (run.take_out or run.row_pressed) and (then := await self._take_out_row(run, lap.data)) is not _Then.ON:
            return then
        # a resume kept from before in its box (Workday's), where this job has one tailored for it: deleted, for
        # the fill to put the tailored one in its place; or, once the page is filled, the person's (paused)
        replacing = await self._replace_kept(run, lap.data)
        result = await self._autofill(run, lap.data, ps.filled_ids, {str(b["id"]) for b in replacing[0]})
        unsent = {str(f.get("error") or "").split(":")[0] for f in result.get("failed") or []}
        if unsent & {"StaleResume", "NoResume"}:  # (what this fill put in is kept all the same)
            _went_in(run, result["filled"], lap.data)
            ps.filled_ids |= {str(f["id"]) for f in result["filled"] if f.get("id")}
        if "StaleResume" in unsent:  # (the resume the desk made is old and couldn't be made again)
            await self._look_over(run, _rowed(await self.srv.browser.read_again()))
            self._pause(run, "stuck", "The desk couldn't make your resume again with what you have entered now, so it "
                        "didn't upload the old one. If the file is open, close it, and see that your name is "
                        "in your details. Then press Carry on.",
                        code="resume_not_remade")
            return _Then.STOP
        if "NoResume" in unsent:  # (no longer named: looked at again, for their own by now, or none)
            return _Then.AGAIN
        if result["filled"]:
            self._log(run, f"filled {len(result['filled'])} field(s) on {_where(lap.data)}")
        ps.filled_ids |= {str(f["id"]) for f in result["filled"] if f.get("id")}
        ps.filled_values |= {norm(f["value"]) for f in result["filled"] if f.get("value") not in (None, "")}
        if not await self._replaced_in(run, lap.data, replacing, result):
            await self._look_over(run, _rowed(await self.srv.browser.read_again()))
            return _Then.STOP
        _required_by_errors(result, lap.data)
        pending, missing_files = _pending(result, once_failed, run.asked_once)
        pending += _left_wrong(run, lap.data, pending)
        self._note_skipped(run, result)
        asked = {str(q["id"]) for q in pending if q.get("id") is not None}
        pending = await self._attest(run, pending)
        ticked = asked - {str(q.get("id")) for q in pending}
        attested = bool(ticked)
        before, page_key = lap.data, (_steady_url(lap.data.get("url")), tuple(lap.data.get("headings") or []))
        self._put_all(run)
        lap.data, lap.text = await self._look()  # filling can add or enable things (State after Country, Submit)
        run.page_info = _page_info(lap.data)  # what the person sees on the desk: the page as filled
        _went_in(run, result["filled"], before, lap.data, shown=lap.data)  # (and on the job's "What went in" panel)
        _put_in(run, lap.data, ticked)
        _went_left(run, result, before, lap.data)
        if await self._took_it_on(run, ps, lap.data):
            return _Then.AGAIN
        opened = await self._end_held_jobs(run, lap.data)
        if await self._end_open_jobs(run, lap.data) or opened:
            self._put_all(run)
            lap.data, lap.text = await self._look()
        if ps.back_from is not None and (result["filled"] or attested or _values(before) != _values(lap.data)):
            # something went in on the way back (the profile's, the person's own answers put back, an agreement):
            # the step is pressed again, whatever comes up first (a notice the tick opened: the second review)
            ps.back_from = None
        if (notice := _notice(lap.data)) is not None:  # one the fills brought up (Eightfold's, as the resume went up)
            said = await self._answer_notice(run, lap.data, notice, ps.agreed, over_form=True)
            if said in ("agreed", "started"):
                return _Then.AGAIN
            if said == "paused":  # (they may go on from this page themselves: looked over as it's left)
                await self._look_over(run, lap.data)
                return _Then.STOP
        # a question the site has since answered itself (Oracle fills County from the ZIP
        # picked); one whose answer was turned down (it has an error) is still asked
        now = {f["id"]: f for f in lap.data.get("fields") or []}
        # (a row's words as they are now: a row's box filled just now names it, and the answer is found by them)
        for q in pending:
            if (box := now.get(q.get("id"))) is not None:
                for mark in ("twin", "row_text", "skill_row", "site_adds", "take_out"):
                    q.pop(mark, None)
                    if box.get(mark):
                        q[mark] = box[mark]
        # a box drawn again has a new id: found by its label, when no other box has it
        # (Workday's Month / Day / Year boxes are all "Date")
        by_label: dict[str, list[dict[str, Any]]] = {}
        for f in lap.data.get("fields") or []:
            by_label.setdefault(f.get("label") or "", []).append(f)

        def answered(q: dict[str, Any]) -> bool:  # (called only in this lap)
            same = by_label.get(q.get("label") or "") or []
            f = now.get(q.get("id")) or (same[0] if len(same) == 1 and q.get("label") else None)
            return (f is not None and not is_empty_value(f.get("value")) and not unset_choice(f)
                    and not (not_asked(f, run.remembered) and site_default(f)))  # (the site's choice: another row's)

        def refused(q: dict[str, Any]) -> bool:  # a box lost while being drawn again wasn't turned down
            return bool(q.get("error")) and not str(q["error"]).startswith("KeyError")

        pending = [q for q in pending if refused(q) or not answered(q)]
        # (or a row the fill made one the person has answered for already, on a page loaded again: browser._keep_rows)
        row_known = any((now.get(q.get("id")) or q).get("row_key") != q["row_key"] for q in pending if q.get("row_key"))
        if (_new_required(before, lap.data) or result.get("countries_corrected") or row_known) \
                and page_key not in ps.refilled:
            # answers drew new questions ("If yes, explain"): fill those too; or a country the site preset,
            # corrected, drew that country's boxes over the old ones' ids (Onto's Workday, run 118: Mexico's
            # "Father's Family Name" relabelled Last Name), and what was planned for the other is gone
            ps.refilled.add(page_key)
            return _Then.AGAIN
        if not run.list_reloaded and not run.hands_on and not run.pressed_before and not run.may_resend \
                and run.page is not None \
                and (unloaded := _unloaded_lists(pending, lap.data, config.Profile.load())):
            # a school's Degree (or major) list with its placeholder alone, no choice at all (Grand Canyon
            # University's Workday, run 61): the page didn't finish loading it. Reloaded once a job (never
            # after a Submit, nor after the person's Resume: what they typed there would go), and the page
            # filled again, its blocks added again; still empty, it's said for what it is (_entry_gaps). Before
            # a school's block is deleted for having no fitting choice: an empty list has none for anything
            run.list_reloaded = True
            self._blocks_went(run, ps)
            ps.filled_ids.clear()
            ps.filled_values.clear()
            ps.refilled.discard(page_key)
            ps.bare_waited.discard(_page_key(lap.data))
            ps.step_waited.difference_update({d for d in ps.step_waited if d and d[0] == _page_key(lap.data)})
            ps.waited.clear()
            ps.since, ps.more = len(ps.pressed), ps.steps
            self._log(run, f"{_whose(run, lap.data)} {_unloaded_said(unloaded)} showed no choices at all, so I "
                      "reloaded the page")
            with contextlib.suppress(Exception), tally.part("answer"):
                await run.page.reload(wait_until="load")
            return _Then.AGAIN
        if await self._drop_unfit_school(run, lap.data, pending):
            return _Then.AGAIN  # the page looked at again without that school's block
        if await self._drop_added_extra(run, lap.data, pending, ps.blocks_added, ps.extra_tried, ps.filled_ids,
                                        ps.filled_values):
            return _Then.AGAIN  # and without the empty block it had added beside a saved one
        gaps, pending, gap_code = self._entry_gaps(run, lap.data, pending)
        on_experience = _EXPERIENCE_PAGE.search(" ".join(lap.data.get("headings") or []))
        short = self._short_entries(run) if on_experience else {}
        if short:  # (first on the card: the rest of what it needs comes after)
            gaps = f"{_short_said(_site(run, lap.data), short)} {gaps}".strip()
        pending = self._boxes_asked(run, lap.data, await self._said_above(pending))
        # (as it's left, gone on from or stopped on, where the person may take it on themselves: what on it isn't the
        # profile's or theirs, but the boxes they're asked about now)
        await self._look_over(run, lap.data, asked={str(q.get("id")) for q in pending})
        if self._stop_for_what_is_left(run, gaps, pending, missing_files, gap_code):
            run.entries_told = short
            for wrong in run.left_wrong.values():
                wrong["told"] = True
            return _Then.STOP
        if await self._theirs_to_sign(run, ps, lap.data):
            return _Then.STOP
        # the page's required boxes, read again as filled, before its Next is pressed or the job is called ready (the
        # owner's notes 47, 48, 50 and 51, Oct 20: "Ready to submit", and a Save and Continue pressed on a step it had
        # filled nothing on, with required boxes empty): one the fill went into that's empty again, one drawn or turned
        # on since, or one it took for optional. The page filled once more (once a step); then the person's, on the
        # card. Never one the profile's plan leaves empty on purpose (a current job's end date: autofill's "skipped")
        skipped = {str(i) for i in result.get("skipped") or []}
        run.skipped_on = (_step_page(lap.data), frozenset(skipped))
        empty = [f for f in _left_empty(lap.data) if str(f.get("id")) not in skipped]
        if empty and _step_page(lap.data) not in ps.rechecked:
            ps.rechecked.add(_step_page(lap.data))
            self._log(run, f"{_boxes_said(len(empty))} still empty after filling {_where(lap.data)} "
                      f"({_left_said(empty)}), so I filled it again")
            return _Then.AGAIN
        if empty:
            self._stop_for_left_empty(run, lap.data, empty, ps.filled_ids)
            return _Then.STOP
        if await self._still_filled(run, ps, lap.data) is _Then.AGAIN:
            return _Then.AGAIN
        if ps.back_from is not None:
            (back_page, stuck), ps.back_from = ps.back_from, None
            if back_page == _step_page(lap.data):
                # (nothing to fill, tick or ask: pressing again won't do)
                self._pause(run, "stuck", stuck, code="step_not_saved")
                self._watch(run, lap.data)
                return _Then.STOP
        actions = lap.data.get("actions") or []
        lap.entry_here = any(_action_in(a) and not a.get("disabled") for a in actions)
        await self._desk_done(run, lap.data, (str(f.get("id")) for f in result.get("failed") or []))
        return _Then.ON

    @staticmethod
    def _blocks_went(run: Run, ps: _Pass) -> None:
        """The page was loaded again, and the blocks the desk added to it are gone: they're added again."""
        ps.entries_done.clear()
        run.entries_closed = {s: v for s, v in run.entries_closed.items() if v[0] == "wrong"}
        run.entries_whole.clear()
        ps.blocks_added.clear()

    def _since_filled(self, run: Run, ps: _Pass, data: dict[str, Any], words: str) -> None:
        """A lap's page before its fill, where nothing was pressed since the last one: loaded again, its blocks are
        added again (LOOK_AGAIN_MOST times); never those of a section whose filled boxes went from the page as it
        stands, nor any on a page loaded again that says something new (a card of a job it kept, in whatever words:
        added again, the job would be entered twice)."""
        ps.folded = ps.folded if ps.filled_at == len(ps.pressed) else set()
        if ps.filled_at != len(ps.pressed) or not run.went_in.fresh:
            return
        loaded = _loaded_again(run.went_in.fresh, data)
        drew = _drawn_since(run.went_in.words, words, {}, data)
        here = {str(f.get("id")) for f in data["fields"]}
        went = [] if loaded else [str(box.get("section") or "") for fid, (box, _) in run.went_in.fresh.items()
                                  if fid not in here]
        for section, names in _BLOCK_KINDS.items():
            if loaded and drew or any(re.search(rf"\b(?:{names})\b", name, re.I) for name in went):
                ps.folded.add(section)
        if loaded and ps.loaded_again < LOOK_AGAIN_MOST:
            ps.loaded_again += 1
            self._blocks_went(run, ps)

    async def _still_filled(self, run: Run, ps: _Pass, now: dict[str, Any], button: dict[str, Any] | None = None
                            ) -> _Then:
        """The step as it is `now`, about to be gone on from: does it still hold what the desk filled in there, and is
        it the step that was filled? Only on proof that it isn't (_gone); on any doubt, ON. AGAIN where it lost an
        answer, or where another step came in its place while it was filled: looked at and filled again, LOOK_AGAIN_MOST
        times a step till a press. After that, about to press `button`: STOP, said on a card, once a step, where it lost
        a required answer, most of what went in or all of its boxes. Anything less is the form's own doing (a box an
        answer empties: a "None" ticked last), and it's gone on with, said in the log. STOP at once where a box asks
        another question now, over the answer to the last one. With no `button` (the page may hold the application's
        Submit, which this never holds back), never STOP."""
        gone = await self._gone(run, now, ps.filling)
        step = _step_page(now), frozenset(_app_labels(now))
        lost, told = [f for f, _ in gone.empty], step in run.emptied_told
        if gone.asks_other and not told:
            if button is None:
                return _Then.ON
            return await self._stop_for_gone(run, now, step, button, "page asks another question now where I filled "
                                             f"in {_left_said(gone.asks_other)}, and still shows what I filled in")
        if not (lost or gone.another or gone.loaded):
            run.went_in.emptied.pop(step, None)
            return _Then.ON
        if ps.looked_again[step] < LOOK_AGAIN_MOST:
            ps.looked_again[step] += 1
            self._log(run, f"another step came up while I was filling {_where(ps.filling)}" if gone.another else
                      f"the page no longer shows what I filled in for {_left_said(lost)}" if lost else
                      f"{_where(ps.filling)} was loaded again, without the blocks I filled in")
            return _Then.AGAIN
        if button is None:
            return _Then.ON
        if told:
            run.went_in.emptied[step] = gone.looks(_page_name(now))
        elif gone.another or gone.loaded:
            return await self._stop_for_gone(run, now, step, button, "page kept changing as I filled it in")
        elif gone.matters():
            run.emptied_told.add(step)
            pressed, them = _short(str(button.get("text") or "").strip()), "it" if len(lost) == 1 else "them"
            self._pause(run, "questions", f"Answer {them} here and the desk fills {them} in, or fill {them} in in the "
                        f"desk's browser window and press Carry on. {_cap(_whose(run, now))} page lost what I filled "
                        f"in for {_left_said(lost)} each time, so I didn't press “{pressed}”.",
                        [{**asked_with(f, _QUESTION_KEYS), "required": bool(f.get("required")),
                          "error": "the page didn't keep what was filled in"} for f in lost], code="box_not_filled")
            return _Then.STOP
        else:
            self._log(run, f"the page empties {_left_said(lost)} each time I fill the step in, so it's left empty")
        return _Then.ON

    async def _stop_for_gone(self, run: Run, now: dict[str, Any], step: tuple[Any, ...], button: dict[str, Any],
                             what: str) -> _Then:
        """A step that isn't the one that was filled any more: the person's to check, once a step."""
        run.emptied_told.add(step)
        await self._bring_forward(run)
        self._pause(run, "stuck", f"{_cap(_whose(run, now))} {what}, so I didn't press “"
                    f"{_short(str(button.get('text') or '').strip())}”. Check its answers in the desk's browser "
                    "window, then press Carry on.", code="box_not_filled")
        return _Then.STOP

    async def _gone(self, run: Run, now: dict[str, Any], filled: dict[str, Any]) -> _Gone:
        """What the step no longer holds of what the desk filled in there, on proof alone (_answers_gone): never a box
        the person has been in or one the fill left empty on purpose; and in a page not loaded again, nothing once it
        shows any word it didn't before the fill (a chip, a card, an error: typed again, the answer would be there
        twice), nor, in one loaded again, an answer drawn there so."""
        hands = self._hears.get(run.job_id)
        leave = set(hands.wrote) if hands is not None else set[str]()
        if run.skipped_on and run.skipped_on[0] == _step_page(now):
            leave |= run.skipped_on[1]
        prof, job = config.Profile.load(), self.srv.tracker().get(run.job_id) or {}

        def says(box: dict[str, Any]) -> Any:
            with contextlib.suppress(Exception):  # (not told: as a question the profile has no answer to)
                answer = resolve_field({**box, "value": ""}, prof, job)
                return None if answer is None or answer.value == autofill.SKIP else answer.value
            return None

        gone = _answers_gone(filled, run.went_in.fresh, now, leave, says)
        if gone.empty or gone.loaded:
            words = await self.srv.browser.words_now()
            drew = _drawn_since(run.went_in.words, words, filled, now)
            if _loaded_again(run.went_in.fresh, now):
                gone.empty = [(f, value) for f, value in gone.empty if not _drew(drew, value)]
                gone.loaded = gone.loaded and not drew
            elif drew or not words:
                gone.empty = []
        return gone

    async def _check_met(self, run: Run) -> Literal[_Then.AGAIN, _Then.STOP]:
        """A check that the person is one was drawn just as a button was to be pressed, and nothing was: the page is
        looked at again, where it stops for it; met a second time in a pass, it stops here."""
        run.checks_met += 1
        if run.checks_met < 2:
            return _Then.AGAIN
        seen = None
        with contextlib.suppress(Exception):  # (so that the page as it stands never counts as past it)
            seen, _ = await self._look(text=False)
        await self._bring_forward(run)
        self._pause(run, "bot_check", _BOT_CHECK_SAYS, seen=seen, code="bot_check")
        return _Then.STOP

    def _send_refused(self, page: Any, where: str) -> bool:
        """Practice mode's lock (browser_lock.py) kept an application from being sent from a job's tab: said on its
        card, and kept for the live check's audit, which fails the check on it. False where the tab is no job's."""
        run = next((r for r in self.runs.values() if r.page is page), None) or self.runs.get(
            self.srv.browser.tab_jobs.get(page) or -1)
        if run is not None:
            run.sends_refused.append(where)
            self._log(run, f"practice mode: the page tried to send the application ({where}), and the desk's browser "
                      "refused it. Nothing was sent")
        return run is not None

    async def _theirs_to_sign(self, run: Run, ps: _Pass, data: dict[str, Any]) -> bool:
        """The page asks for the person's name, signature or initials under an agreement that gives up a right (a box's
        `signs`: review_check.signs_away; Michaels' arbitration agreement, which the desk signed and sent on, live, Dec
        25 2026). Theirs alone, for the live check's test identity too (it agrees by an agree button only): the boxes
        are left empty, and the job stops with what the agreement says. True when it paused; False with no such box, or
        once they've signed it: filled, on a Carry on after a card said so, or where a pass before this one had left it
        empty. (One the site filled itself stops too: going on would sign it all the same.) What the desk typed there
        itself, before the page said what it signs, it takes out again."""
        boxes = [f for f in data.get("fields") or [] if isinstance(f, dict) and f.get("signs")]
        if not boxes:
            return False
        said = str(boxes[0]["signs"])
        key = (_step_page(data), said)
        if key not in run.sign_told and (taken := await self._take_back(run, data, boxes)):
            boxes = [{**f, "value": ""} if str(f.get("id")) in taken else f for f in boxes]
        # (one the page doesn't ask for is asked about once: left empty on the person's Carry on, it stays so)
        empty = [f for f in boxes if is_empty_value(f.get("value"))
                 and (f.get("required") or key not in run.sign_told and not _is_a_date(f))]
        if not empty and (key in run.sign_told or run.hands_on and run.sign_empty.get(key, ps) is not ps):
            return False
        if empty:
            run.sign_empty[key] = ps
        told = key in run.sign_told
        run.sign_told.add(key)
        named = next((h for h in map(str, data.get("headings") or []) if names_agreement(h)), "")
        filled = [f for f in boxes if not is_empty_value(f.get("value"))]
        there = (f" Filled in there already: {_boxes_named(filled)}." if empty and filled else
                 "" if empty else " It's filled in already, and going on from the page would sign it.")
        if empty and told:  # (carried on with some of it still to do: which boxes)
            there = f" Still empty there: {_boxes_named(empty)}."
        self._pause(run, "stuck", (f"“{_short(named)}” on {_site(run, data)}" if named
                                   else f"{_cap(_whose(run, data))} page")
                    + f" asks for your signature on an agreement that {_gives_up_said(named + ' ' + said, True)}"
                    + (f" (“{_said_of(said)}”)" if said != named else "")
                    + f". The desk never signs one for you.{there} Read it, and sign it in the desk's browser window "
                    "if you're happy to, then press Carry on.", code="agreement_theirs")
        if (on := pick_next(data.get("actions") or [], in_form=True)) is not None:
            self._watch(run, data, button=final_text(on["text"]))
        return True

    async def _take_back(self, run: Run, data: dict[str, Any], boxes: list[dict[str, Any]]) -> set[str]:
        """The boxes of an agreement's signature that show what the desk itself typed, emptied again: their ids. Never
        one the person typed in, or may have, nor one the browser couldn't empty (the card says it's filled in)."""
        mine, theirs, told = self._whose_boxes(run, data)
        typed = {fid: str(f["value"]) for f in boxes if f.get("kind") == "text" and not is_empty_value(f.get("value"))
                 and (fid := str(f["id"])) not in theirs | told and (put := mine.get(fid)) is not None
                 and not put.own and f["value"] == put.shown}
        if not typed:
            return set()
        taken = set(await self.srv.browser.take_back(typed))
        if taken:
            run.went_in.forget({place for fid, place in _places_of(run, data).items() if fid in taken})
            self._log(run, f"took out what I had typed in {_boxes_named([f for f in boxes if str(f['id']) in taken])}: "
                      "it signs an agreement that is yours to sign")
        return taken

    async def _going_on_agrees(self, run: Run, data: dict[str, Any], text: str, action: dict[str, Any]) -> bool:
        """The page's words say that going on from it, by this button, gives up a right of the person's ("By continuing
        you waive your right to a jury trial"), with no box to sign or tick: the press is theirs. True when it paused.
        (One the person signed has gone past _theirs_to_sign: the press only sends what they signed.)"""
        button = str(action.get("text") or "").strip()
        # (or it has a signature the desk can't fill, nor see filled: editable text, a pad, a web component's box; or a
        # read-only one still empty)
        line = next((str(f["signs"]) for f in data.get("fields") or [] if isinstance(f, dict) and f.get("signs")
                     and f.get("readonly") and is_empty_value(f.get("value")) and not _is_a_date(f)), "")
        with contextlib.suppress(Exception):
            line = line or await self.srv.browser.unfilled_signature(data)
        if line:
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page asks for your signature on an agreement that "
                        f"{_gives_up_said(line, True)} (“{_said_of(line)}”), on a line the desk can't fill. The desk "
                        f"never signs one for you, so its “{_short(button)}” is yours to press. Read the page, and "
                        "sign it and press that in the desk's browser window if you're happy to, then press Carry on.",
                        code="agreement_theirs")
            self._watch(run, data, button=final_text(button))
            return True
        if any(isinstance(f, dict) and f.get("signs") for f in data.get("fields") or []):
            return False
        try:
            words = await self.srv.browser.own_words(PAGE_WORDS)
        except Exception:  # (not read whole: the look taken of it)
            words = text
        apart: list[str] = []
        with contextlib.suppress(Exception):
            apart = await self.srv.browser.words_apart()
        fields, headings = [f for f in data.get("fields") or [] if isinstance(f, dict)], data.get("headings") or []
        said, chosen = going_on_agrees(words, fields, button, headings, apart), ""
        if not said:
            # (or a box there takes it, and the site ticked that itself: gone on with, it's agreed to all the same.
            # Asked about once: carried on after the card said so, it's theirs)
            mine, theirs, _ = self._whose_boxes(run, data)
            its = [f for f in fields if takes_it_for_them(f, mine, theirs)]
            said = going_on_agrees(words, [f for f in fields if f not in its], button, headings, apart) if its else ""
            if not said or (key := (_step_page(data), said)) in run.sign_told:
                return False
            run.sign_told.add(key)
            chosen = _short(str(its[0].get("label") or its[0].get("value") or ""))
        await self._bring_forward(run)
        if chosen:
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page has an agreement that {_gives_up_said(said)} "
                        f"(“{_said_of(said)}”), and the site itself has already chosen “{chosen}” there. The desk "
                        "never agrees to one for you. Read it, change that in the desk's browser window if you don't "
                        "agree, then press Carry on.", code="agreement_theirs")
            self._watch(run, data, button=final_text(button))
            return True
        quoted, filled = going_on_said(words, button, said), signatures_in(fields)
        self._pause(run, "stuck", (
                        f"Going on from this page {_gives_up_said(said)} in your name: “{_said_of(quoted)}” "
                        if goes_on_by(quoted, button) else
                        f"This page holds an agreement that {_gives_up_said(said)} (“{_said_of(quoted)}”), and going "
                        "on from the page may agree to it in your name. ")
                    + (f"Filled in there already: {_boxes_named(filled)}. " if filled else "")
                    + f"So its “{_short(button)}” is yours to press. Read the page, and press it in the desk's browser "
                    "window if you're happy to, then press Carry on.", code="agreement_theirs")
        self._watch(run, data, button=final_text(button))
        return True

    async def _step_told(self, seconds: float) -> bool:
        """Phenom's newer form: does the page say, within `seconds`, which of its steps is on show (formjs.PHFF_JS)?"""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            await asyncio.sleep(min(PHENOM_STEP_LOOK, seconds))
            if not any(a.get("sends") == "unknown" for a in await self.srv.browser.find_submit()):
                return True
        return False

    async def _pick_action(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """The button to press on the lap's page (lap.action): a Submit in the application is the review
        page's (_finish) or a sign-up's; a note over a posting is dismissed; a page or step that draws its buttons late
        is waited on, once; and with no button to press, _no_way_on says what's next. ON only with lap.action set."""
        srv = self.srv
        if await self._took_it_on(run, ps):
            return _Then.AGAIN
        # a step button beside a Submit (a footer "Submit" on step 1 of 4) means there's more to
        # fill: the review page is only where Submit is the way on
        forward_here = any(_forward(a) and not a.get("disabled") and not a.get("is_submit")
                           for a in lap.data.get("actions") or [])
        if ((lap.kind == "form" or run.seen_form and not lap.entry_here) and not forward_here
                and (submits := [a for a in await srv.browser.find_submit() if a["id"] not in ps.others])):
            if _sign_up_box(lap.data, submits):
                # the State of Arizona's "Apply Now": its button sends the name and email on, and the
                # application is after it. A sending button is the person's to press
                await self._sign_up_pause(run, lap.data, submits[0])
                return _Then.STOP
            step = (_page_key(lap.data), *sorted(_app_labels(lap.data)))  # (its steps may share one heading)
            if any(a.get("sends") == "unknown" for a in submits) and step not in ps.sends_waited:
                # (Phenom's newer form draws its button before what says which step this is: read again, once a step)
                ps.sends_waited.add(step)
                if await self._step_told(PHENOM_STEP_WAIT):
                    return _Then.AGAIN
            await self._finish(run, lap.data, lap.text)
            return _Then.STOP
        lap.action = pick_next([a for a in lap.data.get("actions") or [] if a["id"] not in ps.others],
                               in_form=lap.kind == "form")
        note = next((a for a in lap.data.get("actions") or [] if _DISMISS_NOTE.match(a.get("text", "").strip())
                     and not a.get("disabled")), None) if lap.action is None and lap.kind == "page" else None
        if note is not None and note["text"] not in ps.dismissed:
            ps.dismissed.add(note["text"])  # the posting under it is hidden until it goes
            run.did("pressed", note)
            await srv.click(note["id"])
            self._log(run, f"dismissed a note (\u201c{note['text'].strip()}\u201d)")
            return _Then.AGAIN
        sign_in_step = bool(_SIGN_IN_STEP.search(" ".join(lap.data.get("headings") or [])))
        # (a page with nothing but its language picker too: _app_fields, the review of 0.3.161)
        blank = not (_app_fields(lap.data) or lap.data.get("actions") or lap.data.get("headings")) \
            and len(lap.text.strip()) < 40
        # (a gate's page is read whole for a legal waiver, past the 4,000 characters a look reads: a long privacy
        # agreement's arbitration clause sits at its end, the review of 0.3.176)
        gate_text = (await srv.page_text(40000) if lap.action is None and _agreement_button(lap.data) is not None
                     else lap.text)
        gate_now = lap.action is None and (button := _agreement_button(lap.data)) is not None \
            and f"{_page_key(lap.data)} {button['text'].strip()}" not in ps.agreed \
            and _terms_gate(button, lap.data, gate_text, await self._gate_own_words(button)) and _may_accept_notices()
        # (a form with no button at all yet is a step still being drawn too: KLA's Workday showed only the last
        # step's resume box for a while, its questions and Save and Continue drawn after, live run 9, Oct 11)
        # (a greyed-out step button, or a page busy loading, is the branch below's)
        bare_form = (lap.kind == "form" and not lap.data.get("busy") and not any(
                         not a.get("cookie") and not a.get("step_tab")  # (nor a progress bar's "Review" tab)
                         and _STEPISH.search(final_text(a.get("text") or ""))
                         for a in lap.data.get("actions") or []) and not _greyed_step(lap.data)
                     # (not one whose stop is explained: an agreement to press, a bot check)
                     and _agreement_button(lap.data) is None and not lap.data.get("captcha")
                     and not _BOT_BADGE.search(" ".join([
                         lap.text[:3000], *(a.get("text") or "" for a in lap.data.get("actions") or [])])))
        if lap.action is None and bare_form and _page_key(lap.data) not in ps.bare_waited and not gate_now:
            # once a step, whatever was waited on before it on this pass (KLA's page reloaded after "Something
            # went wrong" drew its buttons late too, and its bare step after it went unwaited: live run 17)
            ps.bare_waited.add(_page_key(lap.data))
            if await self._wait_for_step(STEP_LOAD_WAIT, lap.data):
                return _Then.AGAIN
        elif (lap.action is None and lap.kind == "page" and (_page_key(lap.data), run.logged) not in ps.waited
              and not gate_now):
            # slow pages (Intel's Workday, Eightfold forms) draw their buttons late (and a page reached again, the
            # desk having done something since, is a new visit: its address can be the same)
            ps.waited.add((_page_key(lap.data), run.logged))
            # (a page a press led to with nothing drawn on it, its shell's words and all: the
            # blank page's wait, note 40)
            empty_now = bool(ps.pressed) and _nothing_drawn(lap.data, lap.text, run.title)
            wait = SIGN_IN_STEP_WAIT if sign_in_step else BLANK_PAGE_WAIT if blank or empty_now else LATE_BUTTONS_WAIT
            if await self._wait_for_progress(wait, lap.data):
                return _Then.AGAIN
        drawn = (_page_key(lap.data), _boxes(lap.data))  # a page that has drawn more since is waited on again
        loading = bool(lap.data.get("busy")) and not gate_now
        if (lap.action is None and drawn not in ps.step_waited
                and (loading or lap.kind == "form" and _greyed_step(lap.data))):
            # a form still being drawn: Oracle's Personal Info shows its upload boxes and a greyed-out
            # Next first, then its name, email and phone boxes and an enabled Next. Or a step still
            # loading: KLA's Workday showed its loading dots where its Application Questions go, and a
            # greyed-out Save and Continue, for a while (live, Oct 2026)
            ps.step_waited.add(drawn)
            if await self._wait_for_step(STEP_LOAD_WAIT if loading else LATE_BUTTONS_WAIT, lap.data):
                return _Then.AGAIN
        # a page still loading that nothing else explains the stop of (an agreement to press, a bot check, a closed
        # posting or a site down are said for what they are, the review of 0.3.147), and one the desk may reload
        # (once a job; never after a Submit was pressed, as a reload may send a form again, nor after any Resume of the
        # person's, a questions card's too, as what they typed there would go: Applier.resume, run.hands_on)
        reloadable = loading and _agreement_button(lap.data) is None and not lap.data.get("captcha") \
            and not _BOT_BADGE.search(
                " ".join([lap.text[:3000], *(a.get("text") or "" for a in lap.data.get("actions") or [])])) \
            and not _closed_notice(lap.data, lap.text) and not _maintenance_page(lap.data, run.title) \
            and not _account_step(lap.data) \
            and not any(g.startswith(f"{_page_key(lap.data)} ") for g in ps.agreed) \
            and not any(_errorish(e) for e in lap.data.get("errors") or []) \
            and not (lap.data.get("empty_frame") and (ps.refreshed_at == len(ps.pressed)
                                                      or run.came_back_empty and not ps.pressed))
        # (Workday's application frame left empty is a step still loading, GCU's after its sign-in, run 91; not the
        # one its "Something went wrong" refresh brought back, nor that page after Resume: the site's, said below,
        # 0.3.158 and 0.3.171, the review of 0.3.172)
        # (nor after any Resume of the person's, a questions card's too: what they typed into the page would go, the
        # review of Oct 15, as for every other reload here)
        may_reload = reloadable and not run.load_reloaded and not run.pressed_before and not run.hands_on \
            and run.page is not None and not run.may_resend
        if lap.action is None and sign_in_step and not may_reload:
            # Workday's sign-in step whose sign-in buttons never drew (Applied's, now and then):
            # read as an ordinary page, so only a change from this one is the person past it. One still loading
            # (Baker Tilly's, run 62: the whole step Workday's loading bars) is reloaded first, below
            await self._bring_forward(run)
            if loading:
                self._pause(run, "sign_in", f"{_cap(_whose(run, lap.data))} sign-in step hasn't finished loading. "
                            "Reload it in the desk's browser window, or sign in there (its Sign In at the "
                            "top); the desk carries on by itself after that.", seen=lap.data,
                            code="page_not_loaded")
                return _Then.STOP
            self._pause(run, "sign_in", f"Sign in (or create your account) on {_site(run, lap.data)} in the "
                        "desk's browser window; the desk carries on by itself after that.", seen=lap.data,
                        code="account_theirs")
            return _Then.STOP
        if lap.action is None:
            if await self._no_way_on(run, ps, lap.data, lap.text, blank=blank, drawn=drawn, reloadable=reloadable,
                                     may_reload=may_reload) is _Then.STOP:
                return _Then.STOP
            return _Then.AGAIN
        return _Then.ON

    async def _before_press(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """What's checked before lap.action is pressed: a kept application that may be another job's, a
        sign-up box or an application's own Apply (the person's to send), a way round in a circle, an assessment, a step
        pressed three times (waited on once as still saving, then said), and the pass's time limit. Sets lap.key, the
        press as the circle and stall checks compare them."""
        srv = self.srv
        assert lap.action is not None  # (_pick_action's: a lap with none goes no further)
        begun = _is_draft(lap.action) or bool(lap.action.get("way_link"))
        job = (srv.tracker().get(run.job_id, with_description=False) or {}) if begun else {}
        another = begun and lap.data.get("phenom") and _names_another_job(str(lap.action.get("href") or ""), job,
                                                                          run.form_at)
        if begun and (another or not _own_draft(lap.action, lap.data, str(job.get("url") or ""))
                      and not _after_own_form(run, lap.action, lap.data, lap.text, own_id=another is False and bool(
                          _named_jobs(str(lap.action.get("href") or ""))))):
            # an application kept from an earlier visit, on a page that doesn't say it's this job's (a candidate
            # home, a sidebar: another job's draft would be filled, and its review page shown, as this job's)
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_site(run, lap.data))} shows “{lap.action['text'].strip()}”, for an "
                        "application it kept from an earlier visit, but nothing on the page says it's this "
                        "job's, so I didn't press it. If it is, press it in the desk's browser window, "
                        "then press Carry on; if not, open this job's posting there, or skip the job.",
                        code="no_way_in")
            return _Then.STOP
        if (lap.kind == "form" and lap.action.get("form_fields") == len(lap.data.get("fields") or [])
                and _sign_up_box(lap.data, [lap.action])):
            await self._sign_up_pause(run, lap.data, lap.action)  # the same box, sent by a plain button
            return _Then.STOP
        if _APPLY_SENDS.match(final_text(lap.action["text"])) and (
                lap.kind == "form" or lap.kind == "page" and _application_like(lap.data)):
            # "Apply" on the form just filled in, or on a page that holds an application (SuccessFactors
            # shows a signed-in person's profile greyed out above its questions): the button that sends
            # it, which no live site has had as a way in. Never pressed for the person. (A posting the
            # site went back to, with no form on it, still has its Apply as the way in.)
            await self._theirs_to_send(run, lap.data, lap.action)
            return _Then.STOP
        if await self._going_on_agrees(run, lap.data, lap.text, lap.action):
            return _Then.STOP
        # (and which visit to the job: its Apply pressed again once it's opened again isn't a third press, EY's,
        # Freeport's and SRP's SuccessFactors, nightly Oct 11: "Apply now", then its menu's "Apply Now", before)
        lap.key = _step_key(lap.data, lap.action["text"], run)
        # (the presses since a refresh the site asked for: the steps it takes again are new)
        lately = ps.pressed[ps.since:]
        # (and for a step pressed three times, or a circle, those since the desk set right what the page said was
        # wrong: Entegris' Self Identify, run 54, its Date typed again after the second press, then never pressed a
        # third time; Intel's, run 56, its "Errors Found" heading gone once the Date was, read as back where it was)
        tries = ps.pressed[max(ps.since, ps.fixed_at):]
        if lap.key in tries and ps.pressed[-1] != lap.key:
            # Round in a circle (Oracle sent its sites back to the posting from "Continue"):
            # going round again only repeats it, and may email the person another code.
            circle = " \u2192 ".join(ps.pressed_on[ps.pressed.index(lap.key, max(ps.since, ps.fixed_at)):])
            self._pause(run, "stuck", f"The site keeps sending me back to {_where(lap.data)} instead of into "
                        f"the application ({circle}). Go one step into it in the desk's "
                        "browser window, then press Carry on.", code="no_way_in")
            return _Then.STOP
        test = _assessment_button(lap.data)
        # "next" on a list of jobs pressed again and again: its pages differ, but no application opens. Only
        # presses on pages with no form count (Wells Fargo's Workday, run 55: its Application Questions drew its boxes
        # a moment late, and the two steps' Save and Continue before it, at the same address, read as two such)
        circling = lap.kind == "page" and [p[:1] + p[2:4] for p in lately[-2:]] == [lap.key[:1] + lap.key[2:4]] * 2 \
            and all(p in ps.on_pages for p in lately[-2:])
        if test and (circling or lap.kind == "form" and tries[-3:] == [lap.key] * 3):
            # a step that won't go on until the applicant takes the employer's assessment (Circle K's Workday,
            # the nightly of Oct 12: "Take Assessment" beside its Save and Continue): a test of the person
            await self._assessment_pause(run, lap.data, test)
            return _Then.STOP
        if circling and lap.data.get("busy") and ("circling", len(ps.pressed)) not in ps.waited:
            # the site still on its way somewhere ("Please wait...": EY's posting while it sent the applicant on to
            # SuccessFactors, run 147, and the desk stopped before it got there): waited on once for the page to
            # change, as a blank page is, before it counts as going nowhere (once, whatever the page draws meanwhile)
            ps.waited.add(("circling", len(ps.pressed)))
            if await self._wait_for_change(lap.data, BLANK_PAGE_WAIT):
                return _Then.AGAIN
        if circling:
            # "next" on a list of jobs (a link to a search page): its pages differ, but no
            # application ever opens
            self._pause(run, "stuck", f"I pressed \u201c{lap.action['text'].strip()}\u201d three times on "
                        f"{_where(lap.data)} and no application opened. Have a look in the desk's "
                        "browser window, then press Carry on.", code="no_way_in")
            return _Then.STOP
        if lap.kind == "form" and tries[-3:] == [lap.key] * 3 and lap.key not in ps.saved_waited:
            # a step still saving: KLA's Workday took a while over its Application Questions 2 of 2 (live run
            # 11, Oct 11: the desk stopped after the fourth press, and the next step was there a little later).
            # Waited on once, with nothing said wrong, before the step counts as stuck
            ps.saved_waited.add(lap.key)
            if not any(_errorish(e) for e in lap.data.get("errors") or []) and \
                    await self._wait_for_step_change(lap.key, STEP_SAVE_WAIT):
                return _Then.AGAIN
        if lap.kind == "form" and tries[-3:] == [lap.key] * 3:
            # the same step button pressed three times on the same step: Cornerstone's (Matheson's,
            # under load, Oct 10) redraws its page a little after each press, so no single press
            # looked like a stall, and the desk pressed Next fifteen times
            problems = _flagged(lap.data) or [
                f"\u201c{a['text'].strip()}\u201d is greyed out, so the site still wants something (a file, say, "
                "or a box to tick)" for a in _greyed_step(lap.data)[:1]]
            if not problems and (kept := await self._resume_not_kept(run, lap.data)):
                if kept == "again":
                    # (a new start on the step: its way on pressed again)
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
                return _Then.STOP
            errors = "; ".join(problems)[:300].rstrip(" .")
            self._pause(run, "stuck", "The page didn't move on" + (f": {errors}." if errors else ".")
                        + " Fix it in the desk's browser window, then press Carry on.",
                        code="step_not_saved")
            self._watch(run, lap.data)
            return _Then.STOP
        if time.monotonic() - ps.began > PASS_SECONDS:
            # (before a press, never after one: a last press that reached the review page goes to it, the review
            # of 0.3.189)
            await self._bring_forward(run)
            self._pause(run, "stuck", f"This application has taken longer than {PASS_SECONDS // 60} minutes "
                        "without reaching its review page, so I stopped here. Check where it is in the "
                        "desk's browser window, press its Next if there's more, then press Carry on.",
                        code="too_long")
            return _Then.STOP
        return _Then.ON

    async def _click_as_read(self, run: Run, data: dict[str, Any], button: str) -> dict[str, Any]:
        """The driver's click on a button of the page as `data` read it: KeyError, with nothing pressed, where another
        step is there by the time the press lands, one the desk hasn't looked at (browser.decided_on). With none read,
        where it goes to another as the click waits; nor where the person has been at work there since _theirs_first."""
        hands = self._hears.get(run.job_id)
        reading, asked = decided_on.set(int(data.get("reading") or 0)), at_press.set(
            hands.desk_presses if hands is not None else None)
        try:
            clicked: dict[str, Any] = await self.srv.click(button)
            return clicked
        finally:
            decided_on.reset(reading)
            at_press.reset(asked)

    async def _press(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """lap.action pressed, and counted for the circle checks and the desk's history: a button gone by then
        is looked for again; practice mode's or a cookie banner's refusal is said; the final submit is the review
        page's (_finish); a kept application gone on with is checked against the profile; and a press that didn't move
        the page waits for a new tab, then _after_a_stall."""
        srv = self.srv
        assert lap.action is not None  # (_pick_action's: a lap with none goes no further)
        if (_FORWARD.match(final_text(lap.action["text"])) and not _application_boxes(lap.data)
                and await self._says_it_went(run, lap.data, lap.text)):
            return _Then.STOP  # (a thank-you page's own Continue: on to a survey, or back to the careers site)
        if (then := await self._still_at_it(run, lap.data)) is not _Then.ON:
            return then
        account = lap.kind in ("sign_in", "email_code") or lap.view is not None or lap.finish is not None
        steps = (lap.kind == "form" or run.seen_form) and not account and not (
            not run.maybe_from and _may_email(run, lap.data, lap.kind, lap.view, lap.finish))
        follows = steps and await self._says_more(lap.data, lap.action)
        if run.seen_form and (then := await self._theirs_first(run, lap.data, lap.action)) is not _Then.ON:
            return then
        if steps and await self._waits_first(run, lap.data, lap.action, follows):
            self._log(run, f"the page doesn't say whether another step follows its \u201c{lap.action['text'].strip()}"
                      f"\u201d, and {'autopilot ' if run.by == 'autopilot' else ''}"
                      f"{self._step_held(run, lap.data)[0] or 'left it to you'}")
            srv.browser.may_send[run.page] = (lap.action["id"], lap.action["text"])
            await self._finish(run, *await self._look())
            return _Then.STOP
        ps.pressed.append(lap.key)
        run.pass_presses = len(ps.pressed)  # (how far a pass the site refused got: Run.refused_depth)
        run.pass_steps.add(lap.key)  # (the steps gone through, for the pass's line in the desk's history)
        if lap.kind == "page":
            ps.on_pages.add(lap.key)
        ps.pressed_on.append(f"\u201c{lap.action['text'].strip()}\u201d on {_page_said(lap.data)}")
        looked = _fingerprint(lap.data)
        run.by_way_link = run.by_way_link or bool(lap.action.get("way_link"))
        if lap.kind == "form":  # (what the site wrote in its boxes since they were looked over goes on with them too)
            now = _rowed(await srv.browser.read_again())
            if any(f.get("signs") for f in now["fields"]) and not any(f.get("signs") for f in lap.data["fields"]):
                return _Then.AGAIN  # (an agreement drawn over the name typed: never gone on with, _theirs_to_sign)
            # (a bot check drawn since the step was read is the person's, and never pressed under; a step that lost what
            # the desk filled in, or that another took the place of meanwhile, is filled again)
            then = (await self._check_met(run) if await srv.browser.challenge_showing()
                    else await self._still_filled(run, ps, now, lap.action))
            if then is not _Then.ON:
                ps.pressed.pop()
                ps.pressed_on.pop()
                run.pass_presses = len(ps.pressed)
                return then
            if boxes_as_shown(now) != boxes_as_shown(lap.data) and now["url"] == lap.data.get("url"):
                await self._look_over(run, now)
            run.went_in.over.keep_asked(now)
        if lap.kind == "form" or run.seen_form:
            then = await self._at_the_press(run, lap.data, follows or not steps)
            if then is not _Then.ON:
                ps.pressed.pop()
                ps.pressed_on.pop()
                run.pass_presses = len(ps.pressed)
                return then
        run.did("pressed", lap.action)
        run.went_in.over.going_on(lap.data)
        before = run.maybe
        if lap.kind == "form" or run.seen_form:  # (never the way in on a posting)
            self._may_send(run, lap.data, lap.action["text"],
                           email=_may_email(run, lap.data, lap.kind, lap.view, lap.finish), follows=follows)
        try:
            clicked = await self._click_as_read(
                run, lap.data if lap.kind == "form" or run.seen_form else {}, lap.action["id"])
        except KeyError as e:  # the page changed between looking and clicking (a tab opened): look again
            asked = run.maybe_at
            self._sent_nothing(run, before)
            hands = self._hears.get(run.job_id)
            words = " ".join(str(lap.action.get("text") or "").split())[:60]
            if (hands is not None and (lap.kind == "form" or run.seen_form)
                    and hands.pressed(str(lap.action["id"]), words, asked)):
                # (their own press of it took the page on just then: it may have sent it, until a further step shows)
                self._may_send(run, lap.data, words, yours=True, follows=follows)
                run.maybe_at = asked
            ps.taken_back[lap.key] += 1
            if ps.taken_back[lap.key] <= TAKEN_BACK_MOST:
                ps.pressed.pop()
                ps.pressed_on.pop()
                run.pass_presses = len(ps.pressed)
            self._log(run, f"{HANDS_SAY['typing']} as I was about to press “{lap.action['text']}”, so I look again"
                      if (hands := self._hears.get(run.job_id)) is not None and hands.busy(HANDS_STILL) else
                      f"a check that you're a person came up before I pressed “{lap.action['text']}”, so I didn't"
                      if isinstance(e, ChallengeOver) else
                      f"“{lap.action['text']}” was gone by the time I clicked; looking again")
            run.page = srv.browser.current_tab or run.page
            return await self._check_met(run) if isinstance(e, ChallengeOver) else _Then.AGAIN
        if clicked.get("clicked") is False:  # (a guard stopped the press)
            self._sent_nothing(run, before)
        if clicked.get("clicked") is False and str(clicked.get("blocked") or "").startswith("Dry run"):
            # practice mode: a button that sends a form and isn't a step button ("Quick Apply" on
            # a posting) isn't pressed. That's no review page: nothing has been filled
            self._pause(run, "stuck", f"Practice mode: “{lap.action['text'].strip()}” sends a form "
                        "and isn't a step button I know, so I didn't press it. Nothing was sent. This is as "
                        "far as practice mode goes here: skip the job, or turn practice mode off to go on.",
                        code="practice_stop")
            return _Then.STOP
        if clicked.get("clicked") is False and str(clicked.get("blocked") or "").startswith("Cookie"):
            # never picked by the desk (it only declines banners), but never taken for the review page
            self._pause(run, "stuck", "A cookie or privacy banner is in the way, and the desk never "
                        "accepts one for you. Choose in the desk's browser window, then press Carry on.",
                        code="cookie_banner")
            self._watch(run, lap.data)
            return _Then.STOP
        if clicked.get("clicked") is False:  # the guard says it's the final submit
            await self._finish(run, lap.data, lap.text)
            return _Then.STOP
        if len(run.sends_refused) > run.refused_told and config.Profile.load().settings.dry_run:
            run.refused_told = len(run.sends_refused)  # (one a card said is no word on a later press)
            self._pause(run, "stuck", f"Practice mode: the page tried to send the application after "
                        f"“{lap.action['text'].strip()}”, and the desk's browser refused it. Nothing was sent. "
                        "This is as far as practice mode goes here: skip the job, or turn practice mode off to go on.",
                        code="practice_stop")
            return _Then.STOP
        ps.looked_again.clear()
        run.checks_met = 0  # (that step is gone on from: a check at the next one is the first there)
        self._log(run, f"clicked “{lap.action['text']}”")
        # (a way in pressed on a page: where it lands is looked at, _off_to_the_list)
        ps.entry_from = ((str(lap.data.get("url") or ""), lap.action["text"].strip())
                         if lap.kind == "page" and _ENTRY.match(final_text(lap.action["text"])) else None)
        if ps.entry_from and not (run.before_apply and _past_apply(_bare(ps.entry_from[0]), run.before_apply[0])
                                  is not None):
            # (its first press: a later one may come as the application's step is on its way, the address there already)
            run.before_apply = _as_it_was(lap.data)
        if _is_draft(lap.action) and lap.kind == "page" and not run.draft:
            # an application the site kept from an earlier visit (a draft), with the answers it was given then:
            # the profile's may have changed since (issue #112, note 38: the work descriptions), so its boxes are
            # checked against the profile, page by page (Applier._autofill)
            run.draft = run.went_in.over.just_opened = True
            self._log(run, f"{_site(run, lap.data)} kept this application from an earlier visit (a saved draft), so I "
                      "went on with it; I'll check the answers it holds against your profile")
            if run.hands_on:  # (gone on with on the person's Resume: the draft is theirs, kept so for a restart)
                self._draft_off(run)
        run.page = srv.browser.current_tab or run.page
        said = set(lap.data.get("errors") or [])  # what the page said before the press
        if _fingerprint(clicked) == looked:
            # (the next step drawn ends the wait early only for a form's step whose page said that another follows: any
            # other may have sent the application, and a screen passing by would read as a further step of it, so that
            # its button was pressed three times: the review of 0.4.99. Never a posting's way in, which may open its tab
            # late, nor a step that may email, which has its own wait below; nor after an error the press drew)
            watched = (lap.data if lap.kind == "form" and follows and _app_labels(lap.data)
                       and not _may_email(run, lap.data, lap.kind, lap.view, lap.finish)
                       and not set(clicked.get("errors") or []) - said else None)
            came = await self._new_tab_or_next_step(run, watched, NEW_TAB_WAIT)
            if came == "tab":
                return _Then.AGAIN  # asml.com's Apply Now opens Workday in a new tab a moment after the click
            if came == "step":
                _note_shape(run, lap.data)
                ps.stalls = ps.stalled_in_a_row = 0
                return _Then.ON
        # (Oracle's email step is waited on whatever the click drew: a page that changed a little, a spinner say, is
        # still that step, and a second press there asks for a second code or meets "Try again later" again)
        oracle = _oracle_email_step(lap.data)
        if (lap.key not in ps.email_waited and (oracle or _fingerprint(clicked) == looked)
                and _may_email(run, lap.data, lap.kind, lap.view, lap.finish)):
            # Oracle's email step, live Dec 2026: Next drew its "Enter verification code" boxes several seconds late,
            # and the desk, seeing the page as it was, pressed Next again: a second code asked for, and "Something went
            # wrong. Try again later." Given time to answer once (a step) before the press is made again; the site's
            # own "try again later" or a step drawn is looked at as after any press that moved, and where nothing at all
            # changed (a click the site lost) the press is made again as before. Never where the press has an answer
            # already, an error the site drew at once (Eightfold's "We don't recognize this email": the review's, a
            # 20 s wait on what was said), nor past one it draws or a CAPTCHA it shows meanwhile: those are a stall's,
            # looked at as they always were (_after_a_stall). The step's first such press only: the press made again
            # after an error is never waited on
            ps.email_waited.add(lap.key)
            new = set(clicked.get("errors") or []) - said
            if ((not new or oracle and _try_later(clicked) is not None)
                    and await self._wait_for_email_step(looked, said, EMAIL_STEP_WAIT, lap.data if oracle else None)):
                _note_shape(run, lap.data)
                ps.stalls = ps.stalled_in_a_row = 0
                return _Then.AGAIN
        if _fingerprint(clicked) == looked:
            then = await self._after_a_stall(run, ps, lap.data, lap.kind, lap.key, looked, clicked)
            if then is _Then.STOP:
                return _Then.STOP
            if then is _Then.AGAIN:
                return _Then.AGAIN
        else:
            _note_shape(run, lap.data)
            ps.stalls = ps.stalled_in_a_row = 0
        return _Then.ON

    def _posting_address(self, run: Run, data: dict[str, Any]) -> bool:
        """Is the page the posting's own address (the job's link, its query and fragment aside), not where the site
        sent the job (a search page, the site's home)?"""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        page = _bare(str(data.get("url") or "")).rstrip("/").lower()
        return bool(page) and any(page == _bare(str(u)).rstrip("/").lower()
                                  for u in (job.get("url"), job.get("apply_url")) if u)

    async def _opened_on_a_list(self, run: Run, ps: _Pass, lap: _Lap) -> _Then:
        """The job's link, opened afresh and nothing done since, landed on the site's list of jobs (_job_list) where
        the job's own link (and its apply link) isn't one (Edward Jones' posting, its Oracle job search, the run of Dec
        21: the job had likely closed). Its search, filters and "recommended jobs" upload aren't the application, nor
        is an Apply there this job's: said for what it is, not filled nor as a step button not found; and said again
        on the person's Carry on from that same list. A notice there that the job closed is said as that (_no_way_on).
        Never a page that names a job (a job's key in its query, whatever its value; a job in its fragment; the job's
        title as its heading or title: Jobvite's ?jvi=, LinkedIn's ?currentJobId=, a #/job/123: the review). ON for
        any other page."""
        data = lap.data
        url = str(data.get("url") or "")
        again = bool(run.listed_at) and _bare(url) == run.listed_at
        fresh = (run.opened_fresh and not ps.pressed and not ps.sign_ins and not ps.agreed and not ps.dismissed
                 and not run.seen_form and not run.pressed_before and not run.hands_on and not run.accounts_tried
                 and not run.account_made and not run.resetting and not run.reset_from)
        if not (fresh or again) or not _job_list(url) or self._posting_address(run, data) \
                or _closed_notice(data, lap.text):
            return _Then.ON
        parts = urlparse(url)
        title = norm(run.title)
        if (any(_ONE_JOB_KEY.fullmatch(k) or re.fullmatch(r"p|current_?job_?id", k, re.I)
                for k, _v in parse_qsl(parts.query)) or re.search(r"job", parts.fragment, re.I)
                or (title and any(norm(str(h)) == title or norm(str(h)).startswith(title + " ")
                                  for h in [*(data.get("headings") or []), data.get("title") or ""]))):
            return _Then.ON
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        links = [str(u) for u in (job.get("url"), job.get("apply_url")) if u]
        if not links or any(_job_list(u) for u in links):
            return _Then.ON
        run.listed_at = _bare(url)
        await self._bring_forward(run)
        self._pause(run, "stuck", f"This job's link opened {_whose(run, data)} list of jobs, not its application: "
                    "the job may have closed. If it's still there, find it in the desk's browser window and open its "
                    "application, then press Carry on; or skip the job.", code="no_way_in")
        return _Then.STOP

    async def _no_way_on(self, run: Run, ps: _Pass, data: dict[str, Any], text: str, *, blank: bool,
                         drawn: tuple[Any, ...], reloadable: bool,
                         may_reload: bool) -> Literal[_Then.AGAIN, _Then.STOP]:
        """The lap's page has no step button to press (_pick_action's `action is None`), after the waits for one. What
        it is decides: a step just pressed and still saving is waited on; a page still loading, a blank one, or the
        posting's own page with no way on is waited on, loaded again or said; an agreement is pressed for the person
        (settings.accept_notices) or left to them; a sign-in the site left for its job search opens the job again; a
        closed posting is skipped; and the rest is said for what it is, down to "I couldn't find the button". AGAIN or
        STOP, never ON: the rest of the lap is for a button to press. `blank`, `drawn`, `reloadable` and `may_reload`
        are as _pick_action worked them out for its waits."""
        srv = self.srv
        greyed = [a for a in data.get("actions") or [] if a.get("is_submit") and a.get("disabled")
                  and not a.get("aside")] or _greyed_step(data)
        # the step button just pressed here, greyed while the site saves the step: EMD's Phenom (run 51's
        # practice check, Oct 13) took longer than the wait for a page's buttons, then went on to its next
        # step at the same address but its query. Waited on as a step still saving, once a step, and the page
        # then read again, whatever it shows (gone on, its Next back on, a bot check drawn meanwhile: the review)
        just = greyed and _step_key(data, greyed[0]["text"], run)
        if just and ps.pressed and ps.pressed[-1] == just and just not in ps.saved_waited \
                and not any(_errorish(e) for e in data.get("errors") or []):
            ps.saved_waited.add(just)
            await self._wait_for_step_change(just, STEP_SAVE_WAIT)
            return _Then.AGAIN
        if reloadable:
            # still loading after the wait (Wells Fargo's and Hitachi's Workday My Information after the account's
            # sign-in, run 57: its Address, Email and Phone stayed loading placeholders, its Save and Continue
            # greyed, and the desk said it couldn't find the way on): reloaded once a job, the reload waited on as
            # a step of its own, and then said for what it is
            if may_reload:
                run.load_reloaded = True
                ps.step_waited.discard(drawn)
                # (a new page: its late buttons waited on, and the steps it goes through again no circle, as
                # after a refresh the site asked for)
                ps.waited.clear()
                ps.since, ps.more = len(ps.pressed), ps.steps
                self._log(run, f"{_whose(run, data)} page was still loading after {STEP_LOAD_WAIT} seconds, so I "
                          "reloaded it")
                with contextlib.suppress(Exception), tally.part("answer"):
                    await run.page.reload(wait_until="load")
                return _Then.AGAIN
            await self._bring_forward(run)
            if run.may_resend:  # (whether it went in comes first: its card never says to reload it)
                self._said_maybe_sent(run)
                return _Then.STOP
            # (a reload only if there was one: never after the person's Resume, the review of 0.3.188)
            waited_for = "a wait and a reload" if run.load_reloaded and not run.hands_on else "a wait"
            if data.get("empty_frame"):
                self._pause(run, "stuck", f"{_cap(_whose(run, data))} page didn't finish loading: the application "
                    f"never "
                            f"came up between the site's header and footer, after {waited_for}, so there's no way on "
                            f"yet. {_RELOAD_IT}", code="page_not_loaded")
                return _Then.STOP
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page didn't finish loading: parts of it still showed "
                        f"their loading placeholders after {waited_for}, so there's no way on yet. {_RELOAD_IT}",
                        code="page_not_loaded")
            return _Then.STOP
        if greyed:
            said = "; ".join(e for e in data.get("errors") or [] if _errorish(e))[:300] \
                or _unanswered(data)
            form = _screening_button(data)
            if form and not said:
                # a greyed Submit whose page says why (Station Casinos' Oracle: "you need to take a tax credit
                # assessment on a partner's site"), nothing else left: the screening
                await self._screening_pause(run, data, form)
                return _Then.STOP
            # (where a box is also left, it is named first, and the screening said beside it: both are true)
            if form:
                said = said.rstrip()  # (the page's own "...!" or "...?" kept as it ends, never "!.")
                said = (said if said.endswith((".", "!", "?")) else said.rstrip(" .") + ".") \
                    + f" It also wants its tax credit screening (its \u201c{form}\u201d), which only you can fill in."
            self._pause(run, "stuck", f"\u201c{greyed[0]['text']}\u201d is greyed out, so the site still "
                        "wants something" + (f": {said}" if said else ".") +
                        " Fix it in the desk's browser window, then press Carry on.", code="button_greyed")
            # (never watched where the page has a Submit, a greyed one included: Applier._watch)
            self._watch(run, data, before={"actions": [{"text": a["text"], "disabled": True} for a in greyed]})
            return _Then.STOP
        # a page with nothing drawn on it after the wait, but the posting's own page opened on this pass with
        # nothing pressed (that one's said below, reloaded once first): Eightfold's apply page after its Apply
        # Now (issue #112, note 40) came up blank white, the app shell with no headings, boxes or buttons, and
        # the form came once the person reloaded it. It didn't load
        empty = not (run.opened_fresh and not ps.pressed) and _nothing_drawn(data, text, run.title)
        now, now_text = data, text  # (the page as last looked at)
        if blank or empty:  # still, after the wait? (it was read before it)
            now, now_text = await self._look()
            # (never a page whose notice was drawn since: the site down, said below, the review of 5d4aee6)
            blank = blank and not (_app_fields(now) or now.get("actions") or now.get("headings")) \
                and len(now_text.strip()) < 40 and not _maintenance_page(now, run.title)
            empty = empty and _nothing_drawn(now, now_text, run.title)
        if empty and now.get("busy") and (_page_key(now), "busy", run.logged) not in ps.waited:
            # turned busy on this look (a loading indicator drawn since the first): waited out as a blank page is,
            # then looked at again, and loaded again as any other if it still has nothing on it (the review)
            ps.waited.add((_page_key(now), "busy", run.logged))
            if await self._wait_for_progress(BLANK_PAGE_WAIT, now):
                return _Then.AGAIN
            now, now_text = await self._look()
            if not _nothing_drawn(now, now_text, run.title):
                return _Then.AGAIN  # (something drawn since: the page read again from the top)
        if empty:
            where = _bare(now.get("url") or "")
            whose = _whose(run, now)
            after = f" after {ps.pressed_on[-1]}" if ps.pressed else ""
            if (ps.pressed and ps.blank_loads.get(where, 0) < BLANK_RELOADS and not run.pressed_before
                    and not run.hands_on and run.page is not None and not run.may_resend):
                # loaded again where the desk's own press on this pass led to it, up to BLANK_RELOADS times a
                # page, each one waited on as a new page (its log line makes it one): by its address, so nothing
                # the press sent is sent again. Never after a Submit was pressed for the job, nor after the
                # person's Resume (what they did in the tab would go), as for every other reload here; nor a page
                # the queue came back to by itself (the person was at work in the tab)
                ps.blank_loads[where] = ps.blank_loads.get(where, 0) + 1
                self._log(run, f"{whose} page came up blank{after} (no headings, boxes or buttons), so I loaded "
                          "it again")
                await _load_again(run.page)
                return _Then.AGAIN
            await self._bring_forward(run)
            if run.maybe_in:  # (after a press that may have sent it: whether it went in comes first)
                self._said_maybe_sent(run)
                return _Then.STOP
            times = ps.blank_loads.get(where, 0)
            again = f", even after I loaded it again{' twice' if times == 2 else ''}" if times else ""
            self._pause(run, "stuck", f"{_cap(whose)} page loaded blank{after}: nothing on it (no headings, boxes or "
                        f"buttons){again}. The site may be slow: reload the page in the desk's browser window (or try "
                        "again later), then press Carry on.", code="blank_page")
            return _Then.STOP
        if blank:
            if run.maybe_in:  # (as above)
                self._said_maybe_sent(run)
                return _Then.STOP
            self._pause(run, "stuck", "The page stayed blank: the site may be slow or down. Reload it in the desk's "
                        "browser window, then press Carry on.", code="blank_page")
            return _Then.STOP
        agree = _agreement_button(data)
        if agree is not None:
            said = agree["text"].strip()
            gate = f"{_page_key(data)} {said}"
            if gate in ps.agreed:  # pressed for them on this pass, and the page stayed
                self._pause(run, "stuck", f"I pressed \u201c{said}\u201d for you (Agree to required notices and "
                            "statements for me is on in Settings, Applying), but the page stayed as it was: it may "
                            "want a "
                            "box "
                            "ticked or a check passed first. Look in the desk's browser window, then press Carry on.",
                            code="agreement_stayed")
                self._watch(run, data, button=final_text(said))
                return _Then.STOP
            words = await srv.page_text(GATE_WORDS)  # (what _terms_gate reads, kept with the agreement: Run.agreed)
            # (an employer's privacy notice or terms; or an application's attestation that its information is true, a
            # "Statement of Truth": Clark County School District's Taleo, run 145)
            # (which reads the page again, whole, failing closed: Browser.gate_read)
            follows = run.seen_form and await self._says_more(data, agree)
            if (_terms_gate(agree, data, words, await self._gate_own_words(agree))
                    or _attestation_gate(agree, data, *await self._gate_read())) \
                    and _may_accept_notices() and not (
                        run.seen_form and await self._waits_first(run, data, agree, follows)):
                if run.seen_form and ((then := await self._theirs_first(run, data, agree, False)) is not _Then.ON
                                      or (then := await self._at_the_press(run, data, follows)) is not _Then.ON):
                    return then
                run.did("pressed", agree)
                before = run.maybe
                if run.seen_form:  # (an attestation's page may be the last step)
                    self._may_send(run, data, said, follows=follows)
                try:
                    clicked = await self._press_agreement(agree["id"])
                    if clicked.get("clicked") is False:  # (a guard stopped the press)
                        self._sent_nothing(run, before)
                except KeyError as e:  # the page changed between looking and clicking: look again
                    self._sent_nothing(run, before)
                    return await self._check_met(run) if isinstance(e, ChallengeOver) else _Then.AGAIN
                except Exception:  # it won't take a click: the person's, as without the setting
                    clicked = {"clicked": False}
                if clicked.get("clicked"):
                    ps.agreed.add(gate)  # (once a pass: a page that stays is the person's after all)
                    whose = _whose(run, data)
                    self._log(run, f"agreed to {whose} \u201c{_short(said)}\u201d for you (settings.accept_notices)")
                    run.went_in.agree(f"agreed to {whose} \u201c{_short(said)}\u201d")
                    run.keep_agreed("terms gate",
                                    next((str(h) for h in data.get("headings") or [] if str(h).strip()), ""),
                                    said, words)
                    return _Then.AGAIN
            self._pause(run, "stuck", f"The way on is \u201c{said}\u201d, which agrees to something in your name, so "
                        "it's yours to press. Read it and press it in the desk's browser window if "
                        "you're happy to, then press Carry on.", code="agreement_theirs")
            self._watch(run, data, button=final_text(said))
            return _Then.STOP
        if _account_step(data):
            # the person's to do (an account site's steps aren't a Create Account form the desk knows,
            # even with settings.manage_accounts), and theirs until they're off the account site: its
            # next steps (name, email code) read as forms, but aren't the application
            await self._bring_forward(run)
            self._pause(run, "sign_in", f"{_cap(_site(run, data))} wants an account for this email, and its account "
                f"steps "
                        "are yours: create it (or sign in with the email you use there) in the desk's browser window; "
                        "the desk carries on by itself after that.", seen=data, code="account_theirs")
            run.hold_host = run.paused_host
            return _Then.STOP
        if closed := _closed_notice(data, text):  # only where nothing else explains the stop
            said = f"{_cap(_site(run, data))} says \u201c{closed}\u201d" + ("" if closed[-1:] in ".!?" else ".")
            if run.closed_undone:  # (the person put it back after the desk skipped it for this: theirs now)
                await self._bring_forward(run)
                self._pause(run, "stuck", f"{said} You put this job back after I skipped it for that, so it's yours: "
                            "look at it in the desk's browser window, then skip it, or press Carry on "
                            "if there's a way on after all.", code="posting_closed")
                return _Then.STOP
            if run.hands_on or run.seen_form or _app_fields(data):
                # in the application already, or after the person's Resume, or with boxes of it on the page: the
                # words may be about something else there, and what's been done is the person's to judge
                await self._bring_forward(run)
                self._pause(run, "stuck", f"{_cap(_site(run, data))} says this posting has closed: "
                    f"\u201c{closed}\u201d If "
                            "so, there's nothing to apply to: skip this job; otherwise go on in the desk's "
                            "browser window, then press Carry on.", code="posting_closed")
                return _Then.STOP
            # nothing to apply to, and nothing in it for the person to do (issue #112, note 39: the owner's call):
            # skipped by itself, said among the jobs done, and the queue goes on. Undo puts it back
            await self.skip(run.job_id, closed=said)
            return _Then.STOP
        # (on the page as last looked at too: its notice drawn after the first look, the review of 5d4aee6)
        if down := _maintenance_page(now, run.title) or _maintenance_page(data, run.title):
            self._pause(run, "stuck", f"{_cap(_site(run, data))} is down for maintenance ({down}). Try again in a few "
                        "hours: press Carry on once it's back.", code="site_down")
            return _Then.STOP
        here = f"{_page_key(data)} "
        held = next((g[len(here):] for g in ps.agreed if g.startswith(here)), "")
        if held:  # an agreement pressed for them on this pass, its button greyed out since
            badge = _BOT_BADGE.search(" ".join([text, *(a.get("text") or "" for a in data.get("actions") or [])]))
            if badge:  # Charles Schwab's iCIMS (live check, Oct 2026): its hCaptcha held the press
                check = "reCAPTCHA" if "re" in badge.group(0).lower() else "hCaptcha"
                self._pause(run, "stuck", f"I pressed \u201c{held}\u201d for you (Agree to required notices and "
                            "statements for me is on in Settings, Applying), and the page stayed with it greyed out. "
                            "The "
                            "page "
                            f"is protected by a bot check ({check}), which may want you to show you're not a robot: "
                            "that's yours. Look at it in the desk's browser window, then press Carry on.",
                            code="agreement_stayed")
                self._watch(run, data, button=final_text(held))
                return _Then.STOP
            self._pause(run, "stuck", f"I pressed \u201c{held}\u201d for you (Agree to required notices and "
                        "statements for me is on in Settings, Applying), but the page stayed as it was: it may want "
                        "a box "
                        "ticked or a check passed first. Look in the desk's browser window, then press Carry on.",
                        code="agreement_stayed")
            self._watch(run, data, button=final_text(held))
            return _Then.STOP
        # an agreement's button greyed out on a page a bot check guards, not pressed on this pass (Charles Schwab's
        # iCIMS, run 57, after the person's Resume: read as a page with no way on)
        badge = _BOT_BADGE.search(" ".join([text, *(a.get("text") or "" for a in data.get("actions") or [])]))
        greyed_agree = next((a["text"].strip() for a in data.get("actions") or [] if a.get("disabled")
                             and not a.get("cookie") and _AGREEMENT.search(a["text"].strip())), "")
        if badge and greyed_agree:
            check = "reCAPTCHA" if "re" in badge.group(0).lower() else "hCaptcha"
            self._pause(run, "stuck", f"\u201c{greyed_agree}\u201d is greyed out, and the page is protected by a bot "
                        f"check ({check}), which may want you to show you're not a robot; or the page wants a box "
                        "ticked or its text read to the end first. Those are yours: look at it in the desk's "
                        "browser window, then press Carry on.", code="button_greyed")
            self._watch(run, data, button=final_text(greyed_agree))
            return _Then.STOP
        if run.reset_from and not run.reopened_elsewhere and _no_sign_in_here(run, data) and _job_search(data):
            # mid sign-in, the site's session gone, on its job search with no way on (Edwards' SuccessFactors
            # after the reset email's wait, the probe of Oct 12, without the desk going back): the job opened
            # again, once a job, whose Apply leads to a fresh sign-in
            run.reopened_elsewhere = True
            self._log(run, f"{_site(run, data)} left its sign-in for its job search, so I opened the job again")
            run.reopened += 1
            await srv.open_application(job_id=run.job_id)
            return _Then.AGAIN
        if (run.opened_fresh and not ps.pressed and not ps.sign_ins and not ps.agreed and not ps.dismissed
                and not run.seen_form and not run.start_reloaded and not run.hands_on and not run.pressed_before
                and not run.refreshed and not run.load_reloaded and not run.accounts_tried
                and not run.account_made and not run.resetting and not run.reset_from
                and not _app_fields(data) and run.page is not None):
            # the posting's own page (opened on this pass by its address, nothing done on it since) with no way
            # on (the State of Arizona's, runs 61 and 63: the block with its APPLY said "Content missing"; in run
            # 62 it drew): reloaded once a job. Never a page a press or a sign-in led to: a reload may send its
            # form again
            run.start_reloaded = True
            self._log(run, f"{_whose(run, data)} page showed no way on to the application, so I reloaded it")
            with contextlib.suppress(Exception), tally.part("answer"):
                await run.page.reload(wait_until="load")
            return _Then.AGAIN
        if (gone := _gone_notice(data, text)) and not ps.pressed and not run.seen_form and not run.pressed_before \
                and not _app_fields(data) and self._posting_address(run, data) \
                and not any(_action_in(a) for a in data.get("actions") or []):
            # the posting's own first page (reloaded once above), with nothing done on it and no way in, saying its page
            # isn't there (Taylor Morrison's Workday, live check Dec 3 2026): a posting taken down, or the site refusing
            # its job call. Never skipped by itself: the person looks, and skips it or carries on
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_site(run, data))} says the page for this job isn't there: "
                        f"\u201c{gone}\u201d The posting may have been taken down, or the site may be having "
                        "trouble. Look at it in the desk's browser window: if the job is gone, press Skip job; if it's "
                        "there after all, press Carry on.", code="posting_closed")
            return _Then.STOP
        full = ""
        if not run.seen_form:
            with contextlib.suppress(Exception):
                full = await srv.page_text(40000)  # (the page as it is now, whole: the block comes after its text)
        if _CONTENT_MISSING.search(full):
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page didn't draw its way to apply: part of "
                        "it says \u201cContent missing\u201d" + (", even after I reloaded it" if
                                                              run.start_reloaded else "")
                        + ". That's the site's own trouble: reload the page in the desk's browser window "
                        "(now, or later), then press Carry on.", code="site_error")
            return _Then.STOP
        said_error = _SPENT_PAGE.search(" ".join([*(data.get("headings") or []), (full or text)[:3000]]))
        if (run.start_reloaded and run.opened_fresh and not ps.pressed and not run.seen_form and not run.pressed_before
                and not _app_fields(data) and not data.get("actions") and said_error):
            # the site's own error page where the posting should be, still after the one reload (BrassRing's for
            # Edward Jones, run 100: "Error. An error occurred while processing your request."): the site's
            # trouble, said in its words, not as a step button not found
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page for this job says "
                f"\u201c{said_error.group(0)}\u201d, "
                        "even after I reloaded it. That's the site's own trouble: open the posting in the desk's "
                        "browser window later (then press Carry on), or skip the job.", code="site_error")
            return _Then.STOP
        if (run.start_reloaded and run.opened_fresh and not ps.pressed and not run.seen_form
                and not run.pressed_before and not _app_fields(data) and not data.get("actions")
                and not data.get("headings")):
            # the posting's own page, reloaded once (above) and nothing pressed since, still with nothing on it:
            # no job, nothing to press (Linde's Cornerstone requisition page, run 75; in runs 62 and 77 it drew).
            # The site's trouble, or a posting taken down: never a later page the reload had nothing to do with
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page for this job came up empty, even after I "
                f"reloaded "
                        "it: nothing of the job on it, and nothing to press. The site may be having trouble, or the "
                        "posting may have been taken down: look at it in the desk's browser window (reload it later, "
                        "or skip the job), then press Carry on.", code="blank_page")
            return _Then.STOP
        if (ps.refreshed_at == len(ps.pressed) and not run.pressed_before and not data.get("fields") and all(
                h.strip() == str(data.get("title") or "").strip() for h in data.get("headings") or [])):
            # the page the reload for its "Something went wrong" brought back (nothing pressed since, nor a Submit
            # before) with nothing but the site's own header and footer, no step at all (Northern Trust's
            # Workday, run 71): the site's own trouble, said so (the review of 0.3.158)
            run.came_back_empty = True
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_site(run, data))} said \u201cSomething went wrong\u201d and asked for "
                f"the "
                        "page to be refreshed; I reloaded it, and it came back without the application, only the "
                        "site's header and footer. That's the site's own trouble: reload the page in the desk's "
                        "browser window (now, or later if it's still so), then press Carry on.", code="site_went_wrong")
            return _Then.STOP
        if (run.came_back_empty and not ps.pressed and not run.pressed_before and not data.get("fields") and all(
                h.strip() == str(data.get("title") or "").strip() for h in data.get("headings") or [])):
            # Resume pressed on that page, nothing pressed since, and it's still only the header and footer (the
            # live check's Resume at Northern Trust and Axcelis, runs 88 and 90): still the site's, never reloaded
            # again here
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_whose(run, data))} page still shows only its header and footer, "
                f"without the "
                        "application, as after its \u201cSomething went wrong\u201d. That's the site's own trouble: "
                        "reload the page in the desk's browser window (later, if it's still so), then press Carry on.",
                        code="site_went_wrong")
            return _Then.STOP
        if run.seen_form and not _app_fields(data) and (turned := _ended_notice(data, text)):
            # inside the application, nothing left to fill and no step button, and the site's own words that it has
            # ended over the answers (Dutch Bros', after the screening questions): never a step the desk could press, so
            # not watched, not listened to, no learned press (its only button is a talent-community sign-up)
            await self._bring_forward(run)
            self._pause(run, "stuck", f"{_cap(_site(run, data))} ended this application: \u201c{turned}\u201d There's "
                        "nothing more for the desk to do there. Look at it in the desk's browser window: if that's so, "
                        "press Skip job; if there's a way on after all, go on there and press Carry on.",
                        code="application_ended")
            return _Then.STOP
        if await self._says_it_went(run, data, text):
            return _Then.STOP
        if ps.others and run.not_gone[:1] != (_step_place(data),):
            await self._only_another_jobs(run, data)
            return _Then.STOP
        if run.not_gone and run.not_gone[1] and run.not_gone[0] == _step_place(data):
            # (the page whose thanks the person said aren't this application's, with nothing on it that goes on)
            self._pause(run, "stuck", f"The page still says \u201c{_short(run.not_gone[1])}\u201d and has no button "
                        "that goes on with the application. If it did go in, press \u201cI submitted it "
                        "myself\u201d; if it didn't, go on with it in the desk's browser window, then press Carry on.",
                        code="no_step_button")
            self._watch(run, data)
            return _Then.STOP
        # (a learned press, only where learning is on: _press_learned. AGAIN where it took the page on to a step this
        # pass hadn't been on; a text (a confirmation's words, or "" where the page after it shows no further step of
        # this application) where it may have sent it, which stops for the person to check, as after a Submit with no
        # confirmation showing; else the stop as ever)
        learned = await self._press_learned(run, ps, data) if self._learning_on() else None
        if learned is _Then.AGAIN:
            return _Then.AGAIN
        if learned is _Then.STOP:  # (a press that agrees to what is theirs, said already)
            return _Then.STOP
        sent, said = isinstance(learned, str), learned if isinstance(learned, str) else ""
        pressed = (run.learned_press or {}).get("button", "")
        self._pause(run, "check_submit" if sent else "stuck",
                    f"I pressed \u201c{pressed}\u201d, as you did here before, and "
                    + (f"the page now says \u201c{said}\u201d" if said else "the page after it shows no further step "
                       "of this application") + ": it may have gone in. Check your email or the site: if it did, "
                    "press \u201cI submitted it myself\u201d; if it didn't, press Carry on." if sent else
                    "I couldn't find the button that moves this application on. Press the page's Next or Continue "
                    "button in the desk's browser window, then press Carry on here.",
                    code="check_submit" if sent else "no_step_button")
        if not sent:
            self._watch(run, data)
        if not sent and run.status == "needs_you" and self._learning_on():
            await self._listen_for_hand(run, data)
        return _Then.STOP

    async def _press_learned(self, run: Run, ps: _Pass, data: dict[str, Any]) -> _Then | str | None:
        """Before a "no step button" stop (learning on: _learning_on): the button the person pressed here before, at
        this employer's page of this shape (learned.py), pressed, once a run a page. Only if exactly one button on the
        page has its words, it's not greyed, and _may_learn's checks pass for it now (else the entry is forgotten, but
        for a greyed or doubled one, which may be there another time); the driver's own click then runs every guard
        again. Then the page is read: one that says the application went in (a confirmation) forgets the entry and
        gives the confirmation's words (the caller stops for the person to check, and the desk never presses Submit
        for the job), and so does one that shows no further step of this job's application (_further_step,
        _own_place), with "" for words; one that is a step this pass hadn't been on is AGAIN (learned.worked); any
        other is learned.failed, and AGAIN where the page changed at all (the driver's own checks take it from there),
        None where it didn't (the stop is said as ever). STOP where the page says going on by it gives a right up."""
        srv = self.srv
        place, key = _learn_place(run, str(data.get("url") or "")), _learn_page_key(data)
        entry = learned_buttons.lookup(place, key) if place and key and key not in run.learned_tried else None
        if entry is None:
            return None
        run.learned_tried.add(key)
        words = entry["button"]
        same = [a for a in data.get("actions") or [] if isinstance(a, dict)
                and learned_buttons.same_words(a.get("text"), words)]
        if len(same) != 1 or same[0].get("disabled"):
            return None
        if not _may_learn(words, _hand_buttons(data)):
            learned_buttons.forget(place, key)
            return None
        button, looked = same[0], _fingerprint(data)
        follows = await self._says_more(data, button)
        if await self._waits_first(run, data, button, follows):
            return None
        if await self._going_on_agrees(run, data, "", button):  # (what it agrees to is theirs, whoever pressed it once)
            return _Then.STOP
        if (then := await self._theirs_first(run, data, button)) is not _Then.ON:
            run.learned_tried.discard(key)  # (not tried yet: the page is looked at again first)
            return then
        shown = _rowed(await srv.browser.read_again())
        then = (await self._check_met(run) if await srv.browser.challenge_showing()
                else await self._still_filled(run, ps, shown, button))
        if then is not _Then.ON:
            run.learned_tried.discard(key)
            return then
        if (then := await self._at_the_press(run, data, follows)) is not _Then.ON:
            return then if then is _Then.STOP else None  # (theirs to press by now, as above)
        run.went_in.over.keep_asked(data)
        before, been = _step_place(data), {(k[0], k[1], k[4]) for k in ps.pressed if len(k) > 4}
        run.did("pressed", button)
        was = run.maybe
        self._may_send(run, data, words, follows=follows)
        try:
            clicked = await self._click_as_read(run, data, button["id"])
        except KeyError as e:  # (gone between looking and clicking: not this press's trouble)
            self._sent_nothing(run, was)
            if isinstance(e, ChallengeOver):  # (theirs to pass first)
                run.learned_tried.discard(key)
                return await self._check_met(run)
            return None
        if clicked.get("clicked") is False:  # a guard of the driver's click refused it: never learned from again
            self._sent_nothing(run, was)
            learned_buttons.forget(place, key)
            return None
        ps.looked_again.clear()
        run.checks_met = 0
        run.learned_press = {"button": words, "on": entry["on"], "id": learned_buttons.entry_id(place, key)}
        self._log(run, f"pressed \u201c{words}\u201d, as you did here on {_day_said(entry['on'])}")
        run.page = srv.browser.current_tab or run.page
        if _fingerprint(clicked) == looked:
            await self._new_tab_soon(run, NEW_TAB_WAIT)  # (one opened a moment after: read below, as the page now)
        after, text = await self._look()
        if gone := sorted(confirmations(text)):
            # the press sent the application, or may have: never pressed again, and nothing more pressed for the job
            learned_buttons.forget(place, key)
            self._may_be_in(run, after, gone[0])
            self._log(run, f"after that press the page says \u201c{_short(gone[0])}\u201d")
            return gone[0]
        now = _step_place(after)
        if now == before and self._own_place(run, str(after.get("url") or "")):
            # the press left the step as it was (a button that does nothing now): counted, and dropped at the second
            learned_buttons.failed(place, key)
            return _Then.AGAIN if _fingerprint(after) != looked else None
        if not _further_step(after, text) or not self._own_place(run, str(after.get("url") or "")):
            # nothing shows it went on to a further step of this application (a page that thanks the person in words
            # confirmations() doesn't know, or in another language; another job's or the site's home): taken as one
            # that may have gone in, as above
            learned_buttons.forget(place, key)
            self._may_be_in(run, after, "")
            self._log(run, "after that press the page shows no further step of this application")
            return ""
        if now not in been:
            _note_shape(run, data)
            _note_shape(run, after)
            learned_buttons.worked(place, key)
            ps.stalls = ps.stalled_in_a_row = 0
            return _Then.AGAIN
        learned_buttons.failed(place, key)
        return _Then.AGAIN if _fingerprint(after) != looked else None

    async def _listen_for_hand(self, run: Run, data: dict[str, Any]) -> None:
        """A "no step button" stop has begun: keep how it was (its place, system, page key and buttons: in memory), and
        listen in the job's tab for the button the person presses (learned.listen). Not where the page has no shape to
        know it by (no headings, no labels), nor with no employer known for the job. Whatever goes wrong, nothing is
        heard."""
        place, key = _learn_place(run, str(data.get("url") or "")), _learn_page_key(data)
        if not place or not key or run.page is None or run.status != "needs_you" or run.code != "no_step_button":
            return
        run.hand_stop = {"code": run.code, "place": place, "system": detect_ats(str(data.get("url") or "")) or "",
                         "page": key, "buttons": _hand_buttons(data), "employer": str(run.company or "")}
        run.hand_press, run.hand_heard = "", set()

        def heard(source: Any, words: Any) -> None:
            # (only while this run waits at such a stop, only from its own tab, and never a click of the desk's own or
            # of Claude's tools there: Browser.clicking)
            try:
                page = source["page"] if isinstance(source, dict) else getattr(source, "page", None)
            except (KeyError, TypeError):
                page = None
            if (self.learn_from_me and run.status == "needs_you" and run.code == "no_step_button"
                    and run.hand_stop is not None and run.hand_listening and isinstance(words, str)
                    and (page is None or page is run.page) and not self.srv.browser.clicking(run.page)
                    and (said := learned_buttons.words_of(words))):
                run.hand_press = said
                run.hand_heard.add(said.casefold())
        try:
            run.hand_bound = await learned_buttons.listen(run.page, run.hand_bound, heard)
            run.hand_listening = True
        except Exception:
            logging.getLogger(__name__).debug("couldn't listen in job %s's tab", run.job_id, exc_info=True)

    async def _stop_hearing(self, run: Run) -> None:
        """The stop ended (the pass begins again): the tab's listener is taken out (learned.mute)."""
        run.hand_listening = False
        with contextlib.suppress(Exception):
            await learned_buttons.mute(run.page)

    async def _learn_from_hand(self, run: Run, data: dict[str, Any], text: str) -> None:
        """The first look of the pass that follows a "no step button" stop: if the person pressed one button in the tab
        meanwhile (run.hand_press; two with different words: none is kept, the last may not be the one that moved the
        step on) and the application is on a different step now, still this job's and at the same place and employer
        (the _looks_past checks), showing a further step of it (_further_step) and not a page that says it went in,
        with the run going on (not ended, no Submit
        pressed), and _may_learn passes for that button as the stop saw the page, its words are kept for this place
        and the page as it was (learned.remember). Then the stop's record goes, learned or not."""
        stop, press, heard = run.hand_stop, run.hand_press, run.hand_heard
        run.hand_stop, run.hand_press, run.hand_heard = None, "", set()
        if (not stop or not press or len(heard) != 1 or stop.get("code") != "no_step_button"
                or run.status != "running" or run.pressed_before or run.submit_pressed or confirmations(text)
                or not _further_step(data, text)
                or not self._learning_on() or not self._looks_past(run, data, text)
                or _learn_page_key(data) == stop["page"]
                or _learn_place(run, str(data.get("url") or "")) != stop["place"]
                or not _may_learn(press, stop["buttons"])):
            return
        learned_buttons.remember(stop["place"], stop["system"], stop["page"], press,
                                 datetime.now().strftime("%Y-%m-%d"), stop.get("employer") or "")

    async def _after_a_stall(self, run: Run, ps: _Pass, data: dict[str, Any], kind: str, key: tuple[Any, ...],
                             looked: tuple[Any, ...], clicked: dict[str, Any]) -> _Then:
        """A press that left the page as it was (its fingerprint the same as before it: `looked`), counted on its step
        (ps.stalls, ps.stalled_on) and in a row. A posting's Apply that goes nowhere on the way to a new account gives
        way to its own Register (_register_from_posting); and on the second stall on a step (or the eighth in a row),
        or one the page says something is wrong on, what it says is put right where the desk can (the step reloaded,
        boxes typed, answered or filled again, a step still saving waited on, the boxes the errors name gone back to)
        for the step to be pressed again, or the stop is said. AGAIN: the page looked at again (the lap's `continue`);
        STOP: the pass ends (its `return`); ON: a first stall with nothing said wrong, and the lap goes
        on (to its end)."""
        srv = self.srv
        if await srv.browser.challenge_showing():  # the click brought up a CAPTCHA
            await self._bring_forward(run)
            self._pause(run, "bot_check", _BOT_CHECK_SAYS, code="bot_check")
            return _Then.STOP
        # (counted on this step only: a press on the step before that the site took a moment over, then went
        # on from by itself, isn't this one's stall. Baker Tilly's Workday, run 53: the first press of its
        # Voluntary Disclosures, whose error came a moment after, stopped the desk before it read the error)
        step = (_steady_url(data.get("url")), tuple(data.get("headings") or []))
        ps.stalls = ps.stalls + 1 if step == ps.stalled_on else 1
        ps.stalled_on = step
        # (and eight in a row stop it wherever they were, a page's retries among them: a step whose headings
        # change on every look, the review's)
        ps.stalled_in_a_row += 1
        if ps.stalled_in_a_row >= 8:
            ps.stalls = max(ps.stalls, 2)
        if (kind == "page" and ps.sign_ins.get("wants_account") and not run.accounts_tried
                and _may_manage_accounts() and await self._register_from_posting(run, looked)):
            # on its way to a new account (the sign-in page had no way to one: the job was opened
            # again), and the posting's Apply goes nowhere
            ps.sign_ins.pop("wants_account")
            ps.sign_ins["create_account"] = ps.sign_ins.get("create_account", 0) + 1
            ps.stalls = 0
            return _Then.AGAIN
        problems = [e for e in clicked.get("errors") or [] if _errorish(e)]
        if problems or ps.stalls >= 2:
            # say what's wrong: Workday lists it as links ("Error-Email") and marks fields
            problems = _flagged(clicked)
            if not problems:
                now = (await self._look(text=False))[0]
                problems = _flagged(now) or [  # a Next greyed out until a resume is attached, say
                    f"\u201c{a['text'].strip()}\u201d is greyed out, so the site still wants something (a file, "
                    "say, or a box to tick)" for a in _greyed_step(now)[:1]]
            if any(_ROBOT.search(p) for p in problems):  # Randstad's "verify that you are not a robot"
                await self._bring_forward(run)
                self._pause(run, "bot_check", _BOT_CHECK_SAYS, code="bot_check")
                return _Then.STOP
            # (the page's words as they are too: the sentence alone may read as no error, the review's)
            if _SAVED_ALREADY.search(" ".join([*problems, *(clicked.get("errors") or [])])) \
                    and looked not in ps.reloaded and run.page is not None and not run.may_resend:
                # the step saved part of itself on an earlier press, and won't save it twice: reloaded, it shows
                # what it saved, and goes on (once a page; the error again after it is the person's)
                ps.reloaded.add(looked)
                self._log(run, f"{_site(run, clicked)} said what it saved a moment ago is already there, so I "
                          "reloaded the page")
                with contextlib.suppress(Exception), tally.part("answer"):
                    await run.page.reload(wait_until="load")
                ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                return _Then.AGAIN
            if told := next((e for e in clicked.get("errors") or [] if _NO_ACCOUNT.search(e)), ""):
                # an email-first sign-in with no account for the email (an Eightfold site: "We don't
                # recognize this email. Create a new account"): the desk makes it with
                # settings.manage_accounts (once a job), and otherwise it's the person's to make
                now = (await self._look(text=False))[0]
                create = next((a for a in now.get("actions") or [] if not a.get("disabled")
                               and _CREATE_ACCOUNT.match(final_text(a["text"]))), None)
                if create is not None:
                    run.account_page = _bare(now.get("url") or "")
                    if not run.accounts_tried and _may_manage_accounts():
                        if await self._make_email_account(run, now, create):
                            ps.stalls = 0
                            return _Then.AGAIN
                        return _Then.STOP
                    await self._bring_forward(run)
                    self._pause(run, "sign_in", f"{_cap(_site(run, now))} has no account for your email yet (it says "
                                f"\u201c{told[:160].rstrip(' .')}\u201d). Create one in the desk's browser window (its "
                                f"\u201c{create['text'].strip()}\u201d), or sign in with the email you use there; the "
                                "desk carries on by itself after that.", seen=now, code="account_theirs")
                    return _Then.STOP
            # boxes the errors name that show a value all the same: the page lost its own record of them
            # (Nikon's UKG Pro, live run 10: its resume parse wiped Address 1 and Zip a moment after they
            # were typed). Typed again, once a page, and the step pressed again
            seen_now = (await self._look(text=False))[0] if (looked not in ps.retyped or looked not in ps.refilled_pages
                                                   or looked not in ps.redone_pages
                                                   or looked not in ps.digit_pages) else {}
            # (and Workday's error links, "Error-Date", where its words read as no error: Entegris' and Analog
            # Devices' Self Identify, runs 53 and 54, whose signature Date showed 10/13/2026)
            links = [a.get("text") or "" for a in seen_now.get("actions") or []
                     if re.match(r"\s*error\s*[-\u2013:]", a.get("text") or "", re.I)]
            said = norm(" ".join([*(e for e in seen_now.get("errors") or [] if _errorish(e)), *links]))
            # (a text area too: Microchip's Workday "Please specify your preferred work location.", run 84; one
            # short enough to be typed again key by key, as a cover letter isn't in the time it's given: the review)
            lost = [f for f in seen_now.get("fields") or [] if (f.get("kind") == "text" or f.get("kind") == "textarea"
                                                                and len(str(f.get("value"))) <= 300)
                    and not f.get("disabled") and not f.get("signs")
                    and not is_empty_value(f.get("value")) and len(norm(clean_label(f.get("label") or ""))) >= 3
                    and re.search(rf"\b{re.escape(norm(clean_label(f.get('label') or '')))}\b", said)]
            # a date's parts (Workday's Month / Day / Year) are answered again as a date is, in one run: typed
            # again one by one, each left before the next, they'd go into the wrong part
            # (only a date its label names alone: an "Error-From" on My Experience isn't about every job's From)
            blocks: dict[str, set[str]] = {}
            for f in seen_now.get("fields") or []:
                if f.get("role") == "spinbutton":
                    blocks.setdefault(norm(clean_label(f.get("label") or "")), set()).add(str(f.get("section") or ""))
            # a phone the page calls invalid, showing the profile's number written with dashes, brackets or spaces:
            # typed again in its digits alone, once a page (EMD Electronics' Phenom, run 170: "Invalid Phone Number"
            # for 480-555-0199 beside its own country code list, and 4805550199 taken)
            # (an error of its own saying so, naming the box: not another box's "invalid format", the review's)
            told = [norm(e) for e in [*(e for e in seen_now.get("errors") or [] if _errorish(e)), *links]]
            bare = {f["id"]: digits for f in lost if f.get("kind") == "text"
                    and any(re.search(rf"\b{re.escape(norm(clean_label(f.get('label') or '')))}\b", e)
                            and _SAID_INVALID.search(e) for e in told)
                    and (digits := phone_digits(f.get("value"), config.Profile.load(),
                                                clean_label(f.get("label") or "")))} if (
                lost and looked not in ps.digit_pages) else {}
            if bare:
                ps.digit_pages.add(looked)
                run.did("typed", [f for f in lost if f["id"] in bare])
                out = await srv.fill_form([{"id": fid, "value": value, "again": True} for fid, value in bare.items()])
                typed = {str(r.get("id")) for r in out.get("results") or [] if r.get("ok")}
                if typed:
                    _went_in(run, [{"id": fid, "value": value, "rule": "phone"} for fid, value in bare.items()
                                   if str(fid) in typed], seen_now)
                    ps.filled_values |= {norm(value) for fid, value in bare.items() if str(fid) in typed}
                    names = ", ".join(clean_label(f.get("label") or "") for f in lost if str(f["id"]) in typed)
                    self._log(run, f"typed your phone number again in its digits alone, as the page said it was "
                              f"invalid: {names}")
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
            # (never a text area: the profile never answers one again over what it shows, the review of 0.3.166)
            wrong = [f for f in lost
                     if f.get("kind") != "textarea" and f.get("invalid") or f.get("role") == "spinbutton"
                     and len(blocks.get(norm(clean_label(f.get("label") or "")), ())) <= 1]
            if wrong and looked not in ps.redone_pages:
                # of those, the ones the page marks invalid themselves (not a box whose label an error about
                # another names: the review's) showing something other than the profile's answer: what the
                # page put there itself (EMD's Phenom, live run 41, Oct 12: its resume parse wrote the phone
                # as 4805550199 in a box asking for +1##########, then called it invalid). The profile's
                # answer, once a page; a box already showing it is typed again below
                ps.redone_pages.add(looked)
                ids = {f["id"] for f in wrong}
                redone = (await self._profile_fill(run, redo=sorted(ids))).get("filled") or []
                run.did("", redone, seen_now)
                _went_in(run, redone, seen_now)
                given = {f.get("id") for f in redone if f.get("id") in ids}
                ps.filled_ids |= {str(f["id"]) for f in redone if f.get("id")}
                ps.filled_values |= {norm(f["value"]) for f in redone if f.get("value") not in (None, "")}
                # and a date the person gave for this application, where the profile has none (Robert Half's
                # Workday "Anticipated eligibility time for employment?", run 72: 10/14/2026 shown, and
                # "required and must have a value" all the same): typed again as a date is, from its first part
                theirs = _lost_answers(run, seen_now, [f for f in wrong if f["id"] not in given
                                                       and f.get("role") == "spinbutton"])
                theirs_again: set[str] = set()
                if theirs:
                    run.did("typed", [f for f in seen_now.get("fields") or [] if f.get("id") in theirs])
                    out = await srv.fill_form([{"id": fid, "value": value, "again": True}
                                               for fid, value in theirs.items()])
                    results = out.get("results") or []
                    # (said only where every part went in: a date's later parts read "typed" with its first
                    # one, even where that one's run didn't read back as typed, the review's)
                    if results and all(r.get("ok") for r in results):
                        theirs_again = {str(r.get("id")) for r in results}
                if given or theirs_again:
                    if given:
                        names = ", ".join(clean_label(f.get("label") or "") for f in wrong if f["id"] in given)
                        self._log(run, f"filled from your profile what the page said was wrong: {names}")
                    if theirs_again:
                        names = ", ".join(dict.fromkeys(clean_label(f.get("label") or "") for f in wrong
                                                        if str(f["id"]) in theirs_again))
                        self._log(run, f"typed your answer again where the page said it was missing: {names}")
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
            lost = [f for f in lost if f.get("role") != "spinbutton"]
            if lost and looked not in ps.retyped:
                ps.retyped.add(looked)
                run.did("typed", lost)
                again = await srv.browser.retype([f["id"] for f in lost])
                if again:
                    names = ", ".join(clean_label(f.get("label") or "") for f in lost if f["id"] in again)
                    self._log(run, f"typed again what the page said was empty though it showed it: {names}")
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
            # boxes the errors name that the page has emptied since they were filled (Nikon's resume parse
            # cleared Address 1, Zip, Company and Skills, live run 12): filled from the profile again, once
            emptied = [f for f in seen_now.get("fields") or [] if f.get("kind") == "text" and not f.get("disabled")
                       and is_empty_value(f.get("value")) and len(norm(clean_label(f.get("label") or ""))) >= 3
                       and re.search(rf"\b{re.escape(norm(clean_label(f.get('label') or '')))}\b", said)]
            if emptied and looked not in ps.refilled_pages:
                ps.refilled_pages.add(looked)
                refill = (await self._profile_fill(run)).get("filled") or []
                run.did("", refill, seen_now)
                _went_in(run, refill, seen_now)
                again_filled = [f for f in refill if f.get("id") in {e["id"] for e in emptied}]
                ps.filled_ids |= {str(f["id"]) for f in again_filled if f.get("id")}
                ps.filled_values |= {norm(f["value"]) for f in again_filled if f.get("value") not in (None, "")}
                if again_filled:
                    self._log(run, f"filled again {len(again_filled)} field(s) the page had emptied")
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
            if not problems and key not in ps.saved_waited:
                # nothing said wrong and nothing showing while it works: KLA's Workday saving its
                # Application Questions (live run 16, Oct 11: the next step was there a little after the
                # desk stopped). Waited on once, as for a step pressed three times
                ps.saved_waited.add(key)
                if await self._wait_for_step_change(key, STEP_SAVE_WAIT):
                    ps.stalls = 0
                    return _Then.AGAIN
                if await srv.browser.challenge_showing():  # a bot check drawn while it was waited on
                    await self._bring_forward(run)
                    self._pause(run, "bot_check", _BOT_CHECK_SAYS, code="bot_check")
                    return _Then.STOP
            if not problems and (kept := await self._resume_not_kept(run, data)):
                if kept == "again":
                    ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                    return _Then.AGAIN
                return _Then.STOP  # (it never kept the resume: typing the boxes again can't fix that)
            if not problems and looked not in ps.retyped:
                # nothing said wrong, and the page didn't move: it may have lost its own record of boxes that
                # still show their values (EMD's Phenom, live check Oct 11: it drops some of the boxes filled
                # quickly one after another, and says nothing). The required boxes typed again, key by key,
                # once a page, and the step pressed again
                ps.retyped.add(looked)
                shown = (await self._look(text=False))[0]  # (as it is after the wait above)
                boxes = [f["id"] for f in shown.get("fields") or [] if f.get("kind") == "text" and not f.get("signs")
                         and f.get("required") and not f.get("disabled") and not is_empty_value(f.get("value"))
                         and len(str(f.get("value"))) <= 80]  # (not a long answer: typed key by key)
                run.did("typed", [f for f in shown.get("fields") or [] if f.get("id") in boxes])
                if boxes and await srv.browser.retype(boxes):
                    self._log(run, f"typed {len(boxes)} required box(es) again: the page may have lost what "
                              "was typed in them")
                    ps.stalls = 0
                    return _Then.AGAIN
            if test := _assessment_button(data):  # (a step waiting on the applicant's assessment)
                await self._assessment_pause(run, data, test)
                return _Then.STOP
            form = _screening_button(data)
            if form or _SCREENING_SAID.search(" ".join(problems)):
                # (a step waiting on a questionnaire about the applicant; what else the page says, said too:
                # the review's)
                also = "; ".join(p for p in problems if not _SCREENING_SAID.search(p))[:240].rstrip(" .")
                await self._screening_pause(run, data, form, also)
                return _Then.STOP
            errors = "; ".join(problems)[:300].rstrip(" .")
            stuck = "The page didn't move on" + (f": {errors}." if errors else ".") \
                + " Fix it in the desk's browser window, then press Carry on."
            if kind == "form" and (page := _step_page(data)) not in ps.asked_back \
                    and _named_by_errors((await self._look(text=False))[0]):
                # boxes taken as optional, left empty, that the errors name or the page marks wrong (BrassRing's
                # consents, Edward Jones' run 83: each a lone "I agree" marked required only by a class and a
                # star beside it, "Required" once pressed): the form's questions after all. Gone back to, once
                # a step, where they're asked (or agreed to, a notice's, with settings.accept_notices); with
                # nothing there to fill, tick or ask after all, the stop is said as it was (the review's)
                ps.asked_back.add(page)
                ps.back_from = (page, stuck)
                self._log(run, f"{_site(run, data)} wants boxes it hadn't marked as required, so I went back to them")
                ps.stalls, ps.fixed_at = 0, len(ps.pressed)
                return _Then.AGAIN
            self._pause(run, "stuck", stuck, code="step_not_saved")
            self._watch(run, data)
            return _Then.STOP
        return _Then.ON  # (one stall, nothing said wrong: the lap ends, and the page is looked at again)

    async def _resume_not_kept(self, run: Run, data: dict[str, Any]) -> str:
        """A step that won't go on with nothing said wrong, whose page shows the resume as uploaded while the hidden
        fields it keeps the upload in are empty (EMD's Phenom, issue #112, note 28: Next did nothing and said nothing,
        and the desk pressed it three times and typed the required boxes again). Once a job, the file's own Delete is
        pressed and the resume goes up again (EMD's, runs 53 to 64: its server had the file; only the page hadn't
        kept it): "again" when the page then keeps it (its fields have a value). Otherwise the person's to put right,
        said as it stands: "paused". "" when it's not that.

        So is one the site says in so many words it didn't take (Browser.resume_refused: the Venetian's Phenom, live,
        Dec 26: "Unable to upload the file. Please choose another one.", and its Next did nothing): the desk's own goes
        up once more, and one still turned down is said in the site's words."""
        srv = self.srv
        if refusal := await srv.browser.resume_refused():
            return await self._resume_refused(run, data, *refusal)
        name = await srv.browser.upload_not_kept()
        if not name:
            return ""
        said = (f"{_cap(_site(run, data))} shows {name} as uploaded, but the resume didn't upload: its own upload "
            f"fields are "
                "empty, so its Next does nothing. In the desk's browser window, delete the file with its Delete link, "
                "upload your resume again, then press Carry on.")
        if not run.reuploaded:
            run.reuploaded = True
            run.did("pressed", "Delete (the resume's upload)")
            if (deleted := await srv.browser.delete_unkept_upload(name)) == "gone":  # (the row went; its name stays)
                said = (f"{_cap(_site(run, data))} showed {name} as uploaded, but hadn't kept it: I pressed its "
                    f"Delete to "
                        "upload it again, but the page still shows the file's name. In the desk's browser window, "
                        "delete the file if it's still there, upload your resume again, then press Carry on.")
            elif deleted == "deleted":
                # (the resume's box, empty again: its file goes up again)
                run.did("uploaded", "the resume's upload")
                _went_in(run, (await self._profile_fill(run)).get("filled") or [], data)
                state = ""
                for _ in range(20):  # (the page takes a moment to keep it)
                    await asyncio.sleep(0.5)
                    if (state := await srv.browser.upload_state(name)) == "kept":
                        self._log(run, f"{_site(run, data)} showed {name} as uploaded but hadn't kept it, so I "
                                  "deleted it and uploaded it again")
                        return "again"
                said = (f"{_cap(_site(run, data))} showed {name} as uploaded, but hadn't kept it: I deleted it and "
                    f"uploaded "
                        "it again, and it still didn't upload (its own upload fields are empty, so its Next does "
                        "nothing). In the desk's browser window, delete the file with its Delete link, upload your "
                        "resume again, then press Carry on." if state == "not kept" else
                        f"{_cap(_site(run, data))} showed {name} as uploaded, but hadn't kept it: I deleted it to "
                        f"upload it "
                        "again, and it didn't go up. In the desk's browser window, upload "
                        "your resume, then press Carry on.")
        await self._bring_forward(run)
        self._pause(run, "stuck", said, code="upload_not_kept")
        return "paused"

    async def _resume_refused(self, run: Run, data: dict[str, Any], why: str, name: str) -> str:
        """_resume_not_kept's, for a resume the site says it didn't take (`why`: its words; `name`: the file, where the
        desk put it in)."""
        srv, again = self.srv, bool(name) and not run.reuploaded
        if again:
            run.reuploaded = True
            await srv.browser.forget_upload(name)
            run.did("uploaded", "the resume's upload")
            _went_in(run, (await self._profile_fill(run)).get("filled") or [], data)
            gone = 0
            for _ in range(20):  # (its answer takes a moment; and the words may go while the page only loads)
                await asyncio.sleep(0.5)
                still = await srv.browser.resume_refused()
                gone, why = (0, still[0]) if still else (gone + 1, why)
                if gone == 3:
                    self._log(run, f"{_site(run, data)} hadn't taken {name}, so I uploaded it again")
                    return "again"
        await self._bring_forward(run)
        self._pause(run, "stuck", f"{_cap(_site(run, data))} didn't take your resume, so its Next does nothing. It "
                    f"says \u201c{_short(why)}\u201d" + (" (I uploaded it twice)" if again else "") + ". In the desk's "
                    "browser window, upload your resume there again, or another copy of it (a Word file, say), then "
                    "press Carry on.", code="upload_not_kept")
        return "paused"

    async def _replace_kept(self, run: Run, data: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        """A resume (or cover letter) box that shows a file kept from before, where this job has one tailored for it
        (autofill.kept_documents: Workday keeps an account's last resume in My Experience's "Resume/CV" upload, and the
        desk left it there, so the employer got the old resume: NXP's, the weekly probe of Oct 2026). The kept file is
        deleted with its own Delete in Workday's list (delete_kept_upload, in browser_uploads.py), and the fill that
        follows puts the tailored one in the box it emptied (_replaced_in says so). Only in Workday's list: another
        site's list of stored files may be the person's own file library, where a Delete takes the file off their
        account, so a file kept there stays as it is, as before. Once a job for each document (Run.kept_replaced), so a
        page that draws the old name again is never deleted from again and again. Never once the person has had the
        application in their hands (their Resume, after a stop or a restart of the desk, or a Submit pressed before; or
        the desk went on with it after they may have worked in its tab: Run.in_their_hands): a file there may be their
        own choice, and it stays, said in the log. A box whose file won't read (a slow page: browser_uploads.py's
        kept_upload_state's "unread") is the person's too, on a card: taken for a box gone, the kept file would go to
        the employer unreplaced. A file that won't delete, or a box where which file is the old one isn't sure, keeps
        what it shows, so the fill never uploads beside it (the employer would get two): the person's, said on a card
        once the page is filled, one box at a time (one after it is neither pressed nor settled, so the next pass says
        it). Returns the boxes emptied for their tailored file, and that card's words ("" for none)."""
        job = self.srv.tracker().get(run.job_id, with_description=False) or {}
        emptied: list[dict[str, Any]] = []
        for box in kept_documents(data.get("fields") or [], config.Profile.load(), job):
            if box["kind"] in run.kept_replaced:
                continue  # (settled for the job: replaced or tried, left as the person's, or the desk's own put in)
            # (the desk's own upload, whatever its name; not in Workday's list; or the box gone: as it is)
            state = await self.srv.browser.kept_upload_state(box["id"])
            if state and state != "unread":
                continue
            what, tailored, old = _DOCUMENT_SAID[box["kind"]], Path(box["tailored"]).name, ", ".join(box["shown"])
            upload = f"“{_short(box['where'])}” upload"
            if state == "unread" and not (run.hands_on or run.pressed_before or run.in_their_hands):
                return emptied, (f"The {upload} on {_site(run, data)} has a {what} kept from before"
                                 + (f" ({old})" if old else "") + ", and the page was too slow for me to read it, to "
                                 f"put the one tailored for this job ({tailored}) in its place. In the desk's browser "
                                 f"window, delete the old file with its Delete, upload {tailored} (in this "
                                 "job's folder), then press Carry on.")
            run.kept_replaced.add(box["kind"])
            if run.hands_on or run.pressed_before or run.in_their_hands:
                # (a restart's job goes on only by the person's Resume: hands_on. Never said of the
                # tailored file's name)
                if not any(s.lower() == tailored.lower() for s in box["shown"]):
                    self._log(run, f"left the {what} in its {upload} as it is" + (f" ({old})" if old else "") + ", not "
                              "the one tailored for this job: you've had this application in your hands, so what's in "
                              "it is yours")
                continue
            # A box that shows only that a file is there ("uploaded": Workday's item with no name) can't say what it
            # holds. It's replaced all the same, once a job: the desk's own upload of the tailored file is its own
            # (KEPT_STATE_JS's "mine", or settled when it went in: _replaced_in), so what's there is another; at worst
            # it's the tailored one sent again. So is a file of the tailored one's name (every tailored resume has the
            # same name: autofill.kept_documents). Never where which file is the old one isn't sure (several, or a box
            # for a resume and a cover letter both): the person's
            run.did("pressed", "" if box["unsure"] else f"Delete ({box['where']})")
            deleted = "" if box["unsure"] else await self.srv.browser.delete_kept_upload(
                box["id"], box["shown"][0] if box["shown"] else "")
            if deleted == "deleted":
                emptied.append(box)
                continue
            upload = f"The {upload} on {_site(run, data)}"
            put = f"upload {tailored} (in this job's folder), then press Carry on."
            if box["unsure"]:
                held = (f"files kept from before ({old})" if len(box["shown"]) > 1 else
                        f"a file kept from before ({old})" if old else "a file kept from before")
                return emptied, (f"{upload} still has {held}, and I can't tell "
                                 + ("which is" if len(box["shown"]) > 1 else "whether it's") + f" your old {what}, to "
                                 "put the one tailored for this job in its place. In the desk's browser window, "
                                 f"delete your old {what} there with its Delete, {put}")
            return emptied, (f"{upload} still has the {what} kept from before" + (f" ({old})" if old else "") + ", "
                             f"and I couldn't delete it to put in the one tailored for this job ({tailored}): uploaded "
                             f"beside it, the employer would get two {what}s. In the desk's browser window, delete the "
                             f"old file with its Delete, {put}")
        return emptied, ""

    async def _replaced_in(self, run: Run, data: dict[str, Any], replacing: tuple[list[dict[str, Any]], str],
                           result: dict[str, Any]) -> bool:
        """After the fill: a document the desk put in itself is settled for the job (a box showing it later is the
        desk's own, whatever name the site gives it: never deleted as one kept from before). Each box emptied of a file
        kept from before (_replace_kept) is said replaced once the fill sent its tailored file itself (never one the
        fill found the page showing already). On a saved draft, that's a change to its answers whether they were being
        re-checked or not: Submit for me leaves it for the person to check (_draft_changes). Where the tailored file
        didn't go, the box is the person's to put it in, said on a card, as is a kept file that wouldn't go (False:
        paused)."""
        emptied, stuck = replacing
        filled = result.get("filled") or []
        for f in filled:
            if (kind := _DOCUMENT_KINDS.get(str(f.get("from") or ""))) is not None:
                run.kept_replaced.add(kind)
        boxes = {str(f.get("id")): f for f in data.get("fields") or [] if isinstance(f, dict)}
        for box in emptied:
            what, tailored, old = _DOCUMENT_SAID[box["kind"]], Path(box["tailored"]).name, ", ".join(box["shown"])
            sent = next((f for f in filled if f.get("uploaded") and f.get("from") == f"documents.{box['kind']}"
                         and Path(str(f.get("value") or "")).name.lower() == tailored.lower()), None)
            if sent is not None:
                self._log(run, f"replaced the {what} kept from before with the one tailored for this job")
                if run.draft:
                    self._draft_changes(run, [(boxes.get(str(box["id"])) or {"id": box["id"], "label": box["where"]},
                                               old or "uploaded", sent.get("value"))], data)
            elif not stuck:
                stuck = (f"I deleted the {what} {_site(run, data)} kept from before" + (f" ({old})" if old else "")
                         + " to put in the one tailored for this job, and it didn't go in. In the desk's browser "
                           f"window, upload {tailored} (in this job's folder) into its "
                           f"“{_short(box['where'])}” upload, then press Carry on.")
        if not stuck:
            return True
        _went_in(run, filled, data)  # (what this fill put in, on the job's "What went in" panel)
        await self._bring_forward(run)
        self._pause(run, "stuck", stuck, code="upload_not_kept")
        return False

    # --------------------------------------------------------------- waits
    @tally.timed("answer")
    async def _new_tab_soon(self, run: Run, seconds: float) -> bool:
        """Follow a tab that opens a little after a click (the browser makes it current)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            tab = self.srv.browser.current_tab
            if tab is not None and tab is not run.page:
                run.page = tab
                self._log(run, "followed the application into a new tab")
                return True
            await asyncio.sleep(WAIT_STEP / 4)
        tally.new_tab_waited()
        return False

    @tally.timed("answer")
    async def _new_tab_or_next_step(self, run: Run, pressed: dict[str, Any] | None, seconds: float) -> str:
        """After a press that left the page as it was: wait up to `seconds` for a tab opened late, which is followed
        ("tab"), or, with `pressed` (the form's step pressed on), for the page to draw the step after it (_drawn_next,
        twice running and still so once the page is quiet: "step"). "" when neither came. An error the page draws, or
        a CAPTCHA, ends the looking at the page and leaves the wait for a tab, as before. Only reads the page."""
        deadline, look_at = time.monotonic() + seconds, time.monotonic() + PRESS_LOOK
        seen: tuple[Any, ...] | None = None
        while time.monotonic() < deadline:
            tab = self.srv.browser.current_tab
            if tab is not None and tab is not run.page:
                run.page = tab
                self._log(run, "followed the application into a new tab")
                return "tab"
            if pressed is not None and time.monotonic() >= look_at:
                look_at = time.monotonic() + PRESS_LOOK
                now = None
                with contextlib.suppress(PlaywrightError, PlaywrightTimeout):  # (read as the page went on)
                    now = (await self._look(text=False))[0]
                if now is not None and (now.get("challenge")
                                        or set(_flagged(now)) - set(_flagged(pressed))):
                    pressed = None  # (something wrong said: what came of the press is read as after the whole wait)
                elif now is None or not _drawn_next(pressed, now):
                    seen = None
                elif seen != _fingerprint(now):
                    seen = _fingerprint(now)
                else:
                    with contextlib.suppress(PlaywrightError, PlaywrightTimeout):
                        await self.srv.browser.settle()
                        now = (await self._look(text=False))[0]
                        if (self.srv.browser.current_tab is run.page and _drawn_next(pressed, now)
                                and _fingerprint(now) == seen):
                            return "step"
                    seen = None
            await asyncio.sleep(WAIT_STEP / 4)
        tally.new_tab_waited()
        return ""

    @staticmethod
    @tally.timed("answer")
    async def _until(seconds: float, step: float, check: Callable[[], Awaitable[bool]]) -> bool:
        """Look every `step` seconds, for `seconds`: True once `check` says so (first looked at after a wait, never
        before it), False when the time runs out first."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(step)
            if await check():
                return True
        return False

    async def _wait_for_application(self, data: dict[str, Any]) -> None:
        """Give a Create Account form (`data`) a moment to draw an application below it, as SuccessFactors does
        (Qorvo's). On a job system known to be another, only until the page has been quiet for ACCOUNT_QUIET_WAIT
        with no loading sign."""
        elsewhere = _not_successfactors(data)
        quiet_since, last = time.monotonic(), None

        async def drawn() -> bool:
            nonlocal quiet_since, last
            now = (await self._look(text=False))[0]
            if _account_and_application(now):
                return True
            if not elsewhere:
                return False
            seen = (_fingerprint(now), _box_labels(now))
            if seen != last or now.get("busy") or now.get("loading_window") or now.get("empty_frame"):
                quiet_since, last = time.monotonic(), seen
            return time.monotonic() - quiet_since >= ACCOUNT_QUIET_WAIT

        await self._until(ACCOUNT_DRAW_WAIT, WAIT_STEP / 4 if elsewhere else WAIT_STEP, drawn)

    async def _said_terms(self, boxes: list[dict[str, Any]], in_window: bool = False) -> list[dict[str, Any]]:
        """A Create Account form's terms boxes, less a bare one ("I agree", "I consent") or one agreeing to "the
        documents above" (Air Liquide's) whose words just above it say what it agrees to and that's more than the
        site's terms: job alerts, a talent network, texts, marketing (the safety audit of Oct 12). Those are the
        person's (_terms_above); and so is any whose page has it agree to what the desk never agrees to, read as an
        application's own box is (review_check.box_agrees: a jury trial given up, or autodialed calls taken, in the
        words above "I agree to the Terms and Conditions"), or whose page can't be read. `in_window`: a box in a modal
        window is read with that window's words alone (an email-first site's agreement step)."""
        if not boxes:
            return []
        kept = []
        words, there, apart = await self._box_page()
        others = list(there.values())
        for box in boxes:
            label = box.get("label") or ""
            now = there.get(str(box.get("id")))
            if not words or now is None:
                continue
            window = await self.srv.browser.window_words(box["id"]) if in_window else None
            said = window if window is not None and len(window) < PAGE_WORDS else words
            if _BARE_AGREE.match(label) or _READ_ABOVE.search(label) or _READ_UNDERSTOOD.match(label):
                # (gone, or not read: not ticked; agreed to, or read and understood, anything else: the person's)
                above = await self.srv.browser.words_before(box["id"]) or ""
                if not _terms_above(above):
                    continue
                # (from the last box above it, a bare "I agree" too; one of two boxes of the same words can't be told
                # from the other in the page's, and is read in those just above it)
                twins = sum(norm(f.get("label") or "") == norm(label) for f in others) > 1
                near = f"{above}\n{label}" if twins else from_the_box_before(said, now, others)
                own = max(near.rfind(label), 0)
                last = max((m.end() for m in _BARE_AGREE_LINE.finditer(near, 0, own)), default=0)
                if box_agrees(near[last:], [now] if twins else others, now, apart):
                    continue
            else:
                if box_agrees(said, others, now, apart):
                    continue
                above = words_above(said, now, AGREED_WORDS, apart)
            kept.append({**box, "words_above": above})  # (what it agrees to, kept with the agreement: Run.agreed)
        return kept

    async def _screening_pause(self, run: Run, data: dict[str, Any], form: str, also: str = "") -> None:
        """A step waiting on a tax credit screening questionnaire about the applicant: theirs to fill in."""
        await self._bring_forward(run, ("screening", data))
        self._pause(run, "stuck", f"{_cap(_site(run, data))} wants its tax credit screening filled in "
                    "before the application goes on" + (f" (its \u201c{form}\u201d)" if form else "")
                    + ": questions about you that only you can answer. Fill it "
                    "in in the desk's browser window" + (f" (the page also says: {also})" if also else "")
                    + ", then press Carry on.", code="screening")
        self._watch(run, data)

    async def _assessment_pause(self, run: Run, data: dict[str, Any], button: str) -> None:
        """A step that won't go on until the applicant takes the employer's assessment: theirs to take."""
        await self._bring_forward(run, ("assessment", data))
        self._pause(run, "stuck", f"Take {_whose(run, data)} assessment in the desk's browser window: press its "
                    f"\u201c{button}\u201d. The application doesn't go on without it, and an assessment is yours to "
                    "do. When the site brings you back to the application, press Carry on here.", code="assessment")
        self._watch(run, data)

    @tally.timed("answer")
    async def _wait_for_step(self, seconds: float, before: dict[str, Any]) -> bool:
        """Wait for a form still being drawn: its step button enabled, or more boxes to fill, or
        (a page showing a loading indicator) the indicator gone, and then, with nothing to press yet, a
        moment more for the button that may follow a render later (Cornerstone's Apply Now gets its words
        after its loading overlay goes)."""
        had = _boxes(before)
        deadline = time.monotonic() + seconds
        gone_at: float | None = None
        while time.monotonic() < deadline:
            await asyncio.sleep(WAIT_STEP)
            data = await self.srv.inspect_form(include_dropdown_options=False)
            if pick_next(data.get("actions") or [], in_form=True) or _boxes(data) > had or _came_on(before, data):
                return True
            if before.get("busy") and not data.get("busy"):
                gone_at = gone_at or time.monotonic()
                if time.monotonic() - gone_at >= INDICATOR_GONE_SETTLE:
                    return True
        return gone_at is not None

    async def _wait_for_step_change(self, key: tuple[Any, ...], seconds: float) -> bool:
        """Wait for the page to go on from a step (its address or headings no longer `key`'s)."""
        async def gone_on() -> bool:
            data, _ = await self._look(text=False)
            if (_steady_url(data.get("url")), tuple(data.get("headings") or [])) != key[:2]:
                return True
            # (or a question drawn in place of the one pressed on: a questionnaire asking one at a time, the review of
            # 0.3.189)
            return len(key) > 4 and questions_shown(data.get("fields") or []) != key[4]

        return await self._until(seconds, WAIT_STEP, gone_on)

    async def _wait_for_email_step(self, looked: tuple[Any, ...], said: set[str], seconds: float,
                                   oracle: dict[str, Any] | None = None) -> bool:
        """Wait for a step that may email, just pressed, to answer: its page other than `looked` (a code step drawn in
        place) or the site saying to try again later. True once either shows. The wait ends, False, on an error the
        page didn't show before the press (`said`) or a CAPTCHA: the press is a stall then, and they're its to read.
        `oracle`: the page pressed on, Oracle's email step: it has answered only once its address changes or a box it
        didn't have is drawn (a spinner, a button, or the form hidden a moment is the same step still)."""
        moved = False

        async def answered() -> bool:
            nonlocal moved
            data, _ = await self._look(text=False)
            if _try_later(data) is not None:
                moved = True
            elif data.get("challenge") or set(data.get("errors") or []) - said:
                return True
            elif oracle is not None:
                moved = (_steady_url(data.get("url")) != _steady_url(oracle.get("url"))
                         or bool(_box_labels(data) - _box_labels(oracle)))
            else:
                moved = _fingerprint(data) != looked
            return moved

        await self._until(seconds, WAIT_STEP / 2, answered)
        return moved

    async def _wait_for_change(self, before: dict[str, Any], seconds: float) -> bool:
        """Wait for the page to be other than `before` (its address, headings or boxes). True once it is."""
        async def changed() -> bool:
            now, _ = await self._look(text=False)
            return _page_sig(now) != _page_sig(before)

        return await self._until(seconds, WAIT_STEP / 2, changed)

    async def _wait_for_progress(self, seconds: float, before: dict[str, Any] | None = None) -> bool:
        """Wait for a form, a sign-in, a bot check or a button that moves things on to appear
        (KLA's Workday draws its "Sign in with email" button a few seconds late), or one greyed out on
        `before` to come on (Wells Fargo's review page drew its Submit greyed, run 49)."""
        async def progress() -> bool:
            data, text = await self._look()
            return bool(classify(data, text) != "page" or pick_next(data.get("actions") or [], in_form=False)
                        or before is not None and _came_on(before, data))

        return await self._until(seconds, WAIT_STEP, progress)

    # ------------------------- filling: pipeline_filling.py (FillingMixin)
    # -------------------- accounts, password resets: pipeline_accounts.py (AccountsMixin)

    # ----------------------------------- cookies, notices and attestations
    async def _decline_cookies(self, run: Run, data: dict[str, Any], text: str) -> bool | None:
        """Press Reject / Decline / Necessary on a cookie banner. Banners cover forms and catch
        clicks. One with no way to decline (TI's "Manage Preferences" or "Agree and Proceed") is
        accepted only where the person set settings.accept_cookies; otherwise, where it covers the
        page, it's theirs, and False says so (once a site). True: the banner was answered. None:
        nothing to do (a bar along the edge is left be).
        A banner is known by its text, or by its buttons sitting in a cookie/consent box: on
        a long page the banner comes after the part of the text that's read."""
        mentioned = "cookie" in text.lower()
        actions = [a for a in data.get("actions") or [] if not a.get("disabled")]
        # (in a cookie banner, or on a page that speaks of cookies; but with a dialog open that isn't a cookie banner
        # (an application's data-privacy statement: the review of Oct 15), only a button whose own words name cookies or
        # the necessary ones: its bare "Decline" is that dialog's. A banner the reader doesn't know by its names, a
        # dialog about cookies or a bar along the edge, is declined as before: the review of 0.3.188)
        other_dialog = any(not d.get("cookie") for d in data.get("dialogs") or [])
        button = next((a for a in actions if declines_cookies(a.get("text", ""), bool(a.get("cookie")))
                       and (a.get("cookie") or mentioned and (not other_dialog
                                                              or _NAMES_COOKIES.search(a.get("text", ""))))), None)
        if button is not None:
            run.did("pressed", button)
            try:
                result = await self.srv.click(button["id"])
            except ChallengeOver:  # (the page's own stop: the lap reads it next)
                return None
            if result.get("clicked"):
                self._log(run, f"declined cookies (\u201c{button['text']}\u201d)")
                return True
            return None
        accept = next((a for a in actions
                       if a.get("cookie") and _accepts_cookies(a["text"], a["text"].strip(), True)), None)
        if accept is None:
            return None
        banner = await self.srv.browser.element_info(accept["id"])
        if not banner or not banner.get("cookie"):  # gone, or an application's own consent box
            return None
        if may_accept_cookies(banner):
            run.did("pressed", accept)
            try:
                result = await self.srv.click(accept["id"])  # (its guard checks the banner again)
            except ChallengeOver:  # (the page's own stop: the lap reads it next)
                return None
            if result.get("clicked"):
                self._log(run, f"accepted cookies (\u201c{accept['text'].strip()}\u201d), as your settings allow: "
                               "the banner had no way to decline")
                return True
            return None
        host = host_of(data.get("url"))
        if not banner.get("cookieBlocking") or host in run.cookies_asked:
            return None  # out of the way, or asked once and the person pressed Resume with it there
        run.cookies_asked.add(host)
        return False

    async def _answer_notice(self, run: Run, data: dict[str, Any], notice: dict[str, Any], agreed: set[str],
                             over_form: bool) -> str | None:
        """A dialog open over the page that nothing else answers (_notice). An employer's notice about
        AI screening of the application is agreed to for the person where they allow it
        (settings.accept_notices; never in practice mode), once a pass, and said in the log: "agreed".
        Any other one over a form is theirs, as the boxes behind it don't fill: "paused". A dialog
        that offers how to start the application's profile is answered from the profile (_start_profile):
        "started". None: nothing done (on a page with nothing to fill, its buttons are the way on as
        before)."""
        if (started := await self._start_profile(run, data, notice, agreed)) is not None:
            return started
        heading = _notice_name(notice)
        ai, takes_ok = _agreeable_notice(heading, notice.get("text") or "", _test_identity())
        agree = next((b for b in notice.get("buttons") or [] if not b.get("disabled")
                      and (_AGREES.match(final_text(b.get("text") or ""))
                           or takes_ok and _TAKES_IN.match(final_text(b.get("text") or "")))), None)
        # (a last step's Continue may open it, and its button be what sends the application; the person's own press
        # there too. One that opened over the form by itself sends nothing)
        sends = run.seen_form and bool(run.maybe_sent or _persons_hands(run)
                                       or (hands := self._hears.get(run.job_id)) and hands.buttons)
        follows = not sends or run.maybe_step or agree is not None and await self._says_more(data, agree)
        allowed = ai and agree is not None and _may_accept_notices() and not await self._waits_first(
            run, data, agree, follows)
        if allowed and agree is not None and heading not in agreed and run.seen_form and (
                then := await self._theirs_first(run, data, agree, False)) is not _Then.ON:
            return "started" if then is _Then.AGAIN else "paused"
        if allowed and agree is not None and heading not in agreed:
            before = run.maybe
            if sends:
                if (then := await self._at_the_press(run, data, follows)) is not _Then.ON:
                    return "started" if then is _Then.AGAIN else "paused"
                self._may_send(run, data, agree.get("text") or "", over=True)
            run.did("pressed", agree)
            try:
                clicked = await self._press_agreement(agree["id"])
                if clicked.get("clicked") is False:  # (a guard stopped the press)
                    self._sent_nothing(run, before)
            except Exception as e:  # gone, or it won't take a click: the person's, as without the setting
                if isinstance(e, KeyError):  # (gone before the press; any other may have come after it)
                    self._sent_nothing(run, before)
                elif run.maybe_in and self.srv.browser.lost(run.page):  # (as any press its tab went with)
                    raise
                if isinstance(e, ChallengeOver):
                    raise
                clicked = {"clicked": False, "blocked": _error_said(e)}
            if not clicked.get("clicked"):
                self._log(run, f"the click on “{agree.get('text') or ''}” didn't go through: {clicked.get('blocked')}")
            if clicked.get("clicked"):
                agreed.add(heading)
                whose = _whose(run, data)
                self._log(run, f"agreed to {whose} notice “{_short(heading)}” for you (settings.accept_notices)")
                run.went_in.agree(f"agreed to {whose} notice “{_short(heading)}”")
                run.keep_agreed("notice", heading, agree.get("text") or "", notice.get("text") or "")
                await self._notice_closed(heading)
                return "agreed"
        if not over_form:
            return None
        await self._bring_forward(run, ("notice_theirs", data))
        self._pause(run, "stuck", f"Read the notice “{_short(heading)}” over {_whose(run, data)} form in the desk's "
                    "browser window and press its button there, then press Carry on here. Only you can answer it; "
                    "the desk fills the form in after that." + (
                        " (The desk agrees to an employer's notice about AI screening, its privacy notice or terms for "
                        "you outside practice mode: turn on Agree to required notices and statements for me in "
                        "Settings, under "
                        "Applying.)"
                        if ai and agree is not None
                        and not allowed else ""), code="notice_theirs")
        self._watch(run, data, heading=heading)
        return "paused"

    async def _start_profile(self, run: Run, data: dict[str, Any], notice: dict[str, Any],
                             agreed: set[str]) -> str | None:
        """A dialog that offers how to start the application's profile (_profile_start: Eightfold's
        "Profile Bootstrapping", Northrop Grumman's, live, Oct 2026: "Upload your resume" or "Enter
        information"). It's no agreement and no question, but a choice of how to begin: its "Enter
        information" is pressed, and the form is filled from the profile as usual. Never its resume
        upload: the site's reading of a resume would fill the boxes with its own guesses (a degree
        from some college classes), which the desk never overwrites and never claims; the resume
        goes in where the application asks for it. Nothing else in the dialog is touched. Said in
        the log. "started": on to the page behind it; "paused": it stayed open after that (once a
        pass); None: no such dialog, or its button wouldn't take the press."""
        enter = _profile_start(notice)
        if enter is None:
            return None
        heading = _notice_name(notice)
        said = enter["text"].strip()
        if f"{heading}: {said}" in agreed:  # pressed on this pass, and it stayed open
            await self._bring_forward(run, ("agreement_stayed", data))
            self._pause(run, "stuck", f"I pressed “{said}” in the “{_short(heading)}” dialog on {_site(run, data)}, "
                        "and it stayed open. Look at it in the desk's browser window, then press Carry on.",
                        code="agreement_stayed")
            self._watch(run, data, heading=heading)
            return "paused"
        run.did("pressed", enter)
        try:
            pressed = await self.srv.click(enter["id"])
        except ChallengeOver:  # (theirs first: looked at again, _drive_again_if_redrawn)
            raise
        except KeyError:  # the dialog went by itself meanwhile: looked at again
            return "started"
        except Exception as e:  # (still drawing, covered): said, and the dialog is the person's as before
            self._log(run, f"the click on “{said}” failed: {_error_said(e)}")
            return None
        if not pressed.get("clicked"):
            self._log(run, f"the click on “{said}” didn't go through: {pressed.get('blocked')}")
            return None
        whose = _whose(run, data)
        self._log(run, f"pressed “{said}” in {whose} “{_short(heading)}” dialog, to fill the application from your "
                  "profile (your resume goes in where it asks for one)")
        agreed.add(f"{heading}: {said}")
        await self._notice_closed(heading)
        return "started"

    async def _gate_own_words(self, button: dict[str, Any]) -> str | None:
        """A gate's own words: those of the frame that holds its button (Browser.own_frame_text), for _terms_gate to
        read for job opportunities sent. None where they can't be read: the page's whole words are read then."""
        try:
            return await self.srv.browser.own_frame_text(str(button.get("id") or ""), GATE_WORDS)
        except Exception:  # (any failure: the page's words, read whole, which refuse more)
            return None

    async def _gate_read(self) -> tuple[str, str | None]:
        """An attestation gate's page read whole (Browser.gate_read): its drawn words and every other word the person
        can see or open; ("", None) where it can't be read whole, which _attestation_gate leaves to the person."""
        try:
            read = await self.srv.browser.gate_read(GATE_WORDS)
        except Exception:  # (any failure fails closed)
            read = None
        return (read["visible"], read["hidden"]) if read is not None else ("", None)

    async def _press_agreement(self, element_id: str) -> dict[str, Any]:
        """Press a button found to agree for the person (settings.accept_notices: a terms gate's way
        on, a notice's agree), as the click tool does. Saying so lets the live check's test identity
        press it in practice mode (Browser.click's `agreement`); every other check on it stays."""
        try:
            return {"clicked": True, **await self.srv.browser.click(element_id, agreement=True)}
        except SubmitBlocked as e:
            return {"clicked": False, "blocked": str(e)}

    async def _notice_closed(self, heading: str, wait: float = NOTICE_WAIT) -> None:
        """After a notice's agree button: until the notice has gone. One fading out is read a
        moment longer, and looked at that soon, it would be taken for one that stayed."""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            data = await self.srv.inspect_form(include_dropdown_options=False)
            if not any(_notice_name(d) == heading for d in data.get("dialogs") or []):
                return
            await asyncio.sleep(0.5)

    async def _attest(self, run: Run, pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """settings.accept_notices: an application's attestation that its information is true and
        complete, or its consent to the background check that comes with applying (_attestation),
        is picked for the person and said in the log. Its answers come only from the profile and
        the person, so it is true; questions still open are theirs to answer before it's sent.
        Never a box whose words above it agree to what the desk never agrees to (review_check.box_agrees): that one is
        the person's, with the sentence on its card, as one on a page the desk can't read is. Returns the questions
        left."""
        attest = {q["id"]: value for q in pending if (value := _attestation(q)) is not None}
        if not attest or not _may_accept_notices():
            return pending
        words, boxes, apart = await self._box_page()
        above: dict[str, str] = {}
        theirs: dict[str, str] = {}
        for fid, value in attest.items():
            box = boxes.get(str(fid))
            if not words or box is None:
                theirs[fid] = ""
            elif said := box_agrees(words, list(boxes.values()), {**box, "value": value}, apart):
                theirs[fid] = said
            else:
                above[fid] = words_above(words, box, AGREED_WORDS, apart)
        attest = {fid: value for fid, value in attest.items() if fid not in theirs}
        pending = [{**q, "about": why} if (why := theirs.get(str(q.get("id")))) else q for q in pending]
        if not attest:
            return pending
        run.did("picked", [q for q in pending if q["id"] in attest])
        out = await self.srv.fill_form([{"id": fid, "value": value} for fid, value in attest.items()])
        done = {r["id"] for r in out.get("results") or [] if r.get("ok")}
        for q in pending:
            if q["id"] in done:
                what = "ticked" if attest[q["id"]] is True or isinstance(attest[q["id"]], list) \
                    else f"picked “{attest[q['id']]}” for"
                # (ticks renamed from a page's heading are named by all their words: the log says the ones ticked)
                named = "; ".join(attest[q["id"]]) if q.get("heading") and isinstance(attest[q["id"]], list) \
                    else q.get("label") or ""
                self._log(run, f"{what} “{_short(named)}” for you (settings.accept_notices)")
                run.went_in.agree(f"{what} “{_short(named)}”")
                value = attest[q["id"]]  # (a choice's words are what it agrees to, apart from its list's label)
                picked = [] if value is True else [str(v) for v in value] if isinstance(value, list) else [str(value)]
                run.keep_agreed("attestation", named, "; ".join(picked) or "ticked", above[q["id"]], picked)
        return [q for q in pending if q["id"] not in done]

    async def _box_page(self) -> tuple[str, dict[str, dict[str, Any]], list[str]]:
        """The page's words, all of them, its boxes by id and the words apart from its own text (words_apart), to read
        what stands above a box: ("", {}, []) where they can't be read whole, which leaves the box to the person."""
        try:
            data = await self.srv.inspect_form(include_dropdown_options=False)
            words = await self.srv.browser.all_words(PAGE_WORDS)
            apart = await self.srv.browser.words_apart()
        except Exception:
            return "", {}, []
        if len(words) >= PAGE_WORDS:
            return "", {}, []
        return words, {str(f.get("id")): f for f in data.get("fields") or []}, apart

    async def _said_above(self, pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """A box to tick whose own words don't say what it asks (Taylor Morrison's Workday "Acknowledgment*", run 73:
        what it acknowledges, and certifies, is the paragraph above it) goes on the card with those words. Where they
        hold a sentence of what the desk never agrees to, a release or a sign-up, the card says that sentence whole
        rather than only the end of the words; one _attest left the person for it keeps the sentence it gave. A choice
        named only for its texts ("Opt in for texts to this number", Paycom's, whose question is the paragraph above
        it) goes with those words too: which texts, and what they cost."""
        out, looks = [], 0
        page: tuple[str, dict[str, dict[str, Any]], list[str]] | None = None
        for q in pending:
            label = clean_label(q.get("label") or "")
            if named_by_its_choices(q) and not q.get("about"):
                # (what it asks is only in the words above its choices, too long to be its name)
                q = {**q, "about": str(q.get("above") or "")[-ABOUT_WHOLE:] or clean_label(str(q["heading"]))}
            if (q.get("kind") in ("radio_group", "select", "listbox", "combobox") and q.get("id")
                    and not q.get("about") and looks < ABOUT_LOOKS
                    and len(label.split()) <= 8 and _never_for_them(label, only={"texts or calls"})):
                looks += 1
                with contextlib.suppress(Exception):  # (gone, or not read: the card as it was)
                    # (a group's id is its choices', each with its number after it)
                    first = f"{q['id']}.0" if q["kind"] == "radio_group" else str(q["id"])
                    above = await self.srv.browser.words_before(first)
                    if above and norm(above) != norm(label):
                        q = {**q, "about": above[-ABOUT_SAID:]}
            if q.get("kind") == "checkbox" and q.get("id") and not q.get("about") and looks < ABOUT_LOOKS and (
                    len(label.split()) <= 3 or _BARE_AGREE.match(label) or _READ_ABOVE.search(label)
                    or _READ_UNDERSTOOD.match(label) or _UNDERSTOOD_AGREE.match(label)):
                looks += 1
                with contextlib.suppress(Exception):  # (gone, or not read: the card as it was)
                    above = await self.srv.browser.words_before(str(q["id"]))
                    if above and norm(above) != norm(label):
                        q = {**q, "about": above[-ABOUT_SAID:]}
                    page = page or await self._box_page()
                    words, boxes, apart = page
                    box = boxes.get(str(q["id"]))
                    others = list(boxes.values())
                    if box is not None and (
                            said := box_agrees(from_the_box_before(words, box, others), others, box, apart)
                            or waiver_above(words, box, others)):
                        # (the sentence, and beside it the words just above the box, which it may not be among)
                        near = q.get("about") or ""
                        q = {**q, "about": near if said in near else f"{said} \u2026 {near}" if near else said}
            elif q.get("kind") == "checkbox" and q.get("id") and not q.get("about") and _NAMES_TERMS.search(label):
                # (its terms are in a window its link opens, on no page the person has seen: what they agree to. The
                # page is read once for all of these: none of the looks is used up)
                with contextlib.suppress(Exception):  # (gone, or not read: the card as it was)
                    page = page or await self._box_page()
                    box = page[1].get(str(q["id"]))
                    if box is not None and (said := window_agrees(list(page[1].values()), box, page[2])):
                        q = {**q, "about": f"Its terms say: {said}"}
            out.append(q)
        return out

    # ----------------------- sign-in: pipeline_accounts.py (AccountsMixin)

    # --------------------------------------------------- finish and submit
    async def _bring_forward(self, run: Run, stop: tuple[str, dict[str, Any]] | None = None) -> None:
        """Bring the job's tab to the front for the person: never over another job's tab they're at for the desk (a
        round, a pause that needs their hands, or a sign-in they're still at work in after the queue went on): this one
        is brought up after that (_front_next, or as it holds the queue in turn). Never while an update holds the
        applier. With settings.quiet_browser (on unless the person turns it off) no tab is brought up by the desk at
        all: the bookkeeping here is the same, only the raise is left out. `stop`: the watched stop (its code and page)
        about to be paused for, by the caller: not brought up where it is the very stop the desk carried this pass on
        by itself from, watched again (_repeats: the person is there). Any other stop, a bot check's or a sign-in's
        included, is brought up as ever (unless quiet)."""
        if self.updating:
            return
        if stop is not None and self._repeats(run, *stop):
            return
        if self._person_at(run) is not None:
            self._behind.add(run.job_id)
            return
        self._behind.discard(run.job_id)
        if _quiet_browser():
            # (settings.quiet_browser: the desk's browser stays in the background. The job is the person's all the same,
            # on the desk's card, page title and banner; its tab comes up by their own press: Show in browser, a round)
            return
        if run.page is not None and not run.page.is_closed():
            try:
                await run.page.bring_to_front()
            except Exception:
                pass

    async def _finish(self, run: Run, data: dict[str, Any], text: str) -> None:
        """The review page (or a one-page form with its submit button) is reached. Before anything says it's filled
        (ready for Submit, Submit for me, a site whose Submit is the person's, a CAPTCHA's), the page is checked
        (_unready): no required box left empty, and no error the page shows."""
        srv = self.srv
        if run.status in ("skipped", "submitted"):
            return
        run.first_wait = False  # (at its review page: a first one checked later leaves its Submit to the person)
        _note_shape(run, data)
        if await self._before_the_application(run, data):
            return
        try:  # Indeed's form inside an employer's page is Indeed's
            ats = await srv.browser.human_submit_ats(run.page) or detect_ats(data["url"])
        except Exception:
            ats = detect_ats(data["url"])
        job = srv.tracker().get(run.job_id)
        invalid = [f["id"] for f in data.get("fields") or [] if f.get("invalid")
                   and f.get("kind") in ("select", "listbox", "combobox", "radio_group")]
        if any(not _ERROR_COUNT.match(e) for e in _flagged(data)) and invalid and not run.invalid_redone:
            # a list the page marks invalid, on a choice it made itself (Northrop's phone "Country code" on Mexico,
            # live run 13): the profile's answer, once a job (never again after the person has had the page), then
            # the page is read again
            run.invalid_redone = True
            redone = (await self._profile_fill(run, redo=invalid)).get("filled") or []
            run.did("", redone, data)
            _went_in(run, redone, data)
            again = [f for f in redone if f.get("id") in invalid]
            if again:
                self._log(run, f"filled again {len(again)} field(s) the page marked invalid")
                data, text = await self._look()
        changed: list[str] = []  # boxes typed again that show something else since (said on the stop)
        if lost := _shown_but_lost(run, data, job or {}):
            # text boxes the page says are blank though they show the profile's answer for that very box (or the
            # person's): the page lost its own record of them (Micron's Eightfold, run 200: "Error: Last Name cannot
            # be left blank." beside the last name shown, on a one-page form whose review is its own Submit, so the
            # retype after a step pressed in vain never came). Typed again key by key, once a box, and the page read
            # again; one it still refuses is the person's (_unready)
            # (once a box by its id: a box the page draws afresh gets a new id, so it may be typed once more on each
            # Carry on, as many times as the person presses it, never by the desk on its own)
            run.review_retyped |= {str(f["id"]) for f in lost}
            retyped = set(await srv.browser.retype([str(f["id"]) for f in lost], settle=REVIEW_RETYPE_SETTLE))
            again = [f for f in lost if str(f["id"]) in retyped]
            if again:
                run.did("typed", again)
                names = ", ".join(clean_label(f.get("label") or "") for f in again)
                self._log(run, f"typed again what the page said was empty though it showed your answer: {names}")
                await asyncio.sleep(REVIEW_RETYPE_SETTLE)
                data, text = await self._look()
                # (a page that clears its error while its own record stays empty can't be told from one fixed:
                # nothing the desk reads shows that record. But a box that no longer shows word for word what was
                # typed (a type-ahead drawn as a text box picks its suggestion as it's left) is never called fixed)
                typed_as = {str(f["id"]): str(f.get("value") or "").strip() for f in lost if str(f["id"]) in retyped}
                changed = [f"“{_short(clean_label(f.get('label') or ''))}” now shows "
                           f"“{_short(str(f.get('value') or '').strip())}”, not what was typed again"
                           for f in data.get("fields") or [] if str(f.get("id")) in typed_as
                           and str(f.get("value") or "").strip() != typed_as[str(f.get("id"))]]
        if (hands := await self._hear(run)) is not None and (lost or not hands.done):
            await self._desk_done(run, data)
        await self._filled(run, data, text, changed, ats, job, hands)

    async def _filled(self, run: Run, data: dict[str, Any], text: str, changed: list[str], ats: str,
                      job: dict[str, Any] | None, hands: Hands | None) -> None:
        """The rest of _finish: the page as the desk leaves it checked, and called ready, sent, or left to the
        person."""
        srv = self.srv
        run.url = data.get("url") or run.url  # (where that page is: read again since the pass last took its address)
        if self._unready(run, data, changed):
            return
        # what on it the person should look at before it goes; with none, the desk may send it itself (Submit for me)
        looks = await self._to_look_at(run, data)
        run.look_at = lines_said(looks, _page_name(data))
        if run.status in ("skipped", "submitted"):  # (meanwhile, by the person)
            return
        if hands is not None:  # (their own press of its Submit, whatever the look at a page going on from it found)
            own = OwnPress(run.page, "", (), lambda: True, functools.partial(self._last_page_looks, run), hands)
            own.looked_over(run.page, data, str((its_submit(data) or {}).get("id") or ""))
            if own.in_their_hands() == "theirs":
                await self._hands_off(run, own, time.monotonic())
                return
        if ats in config.HUMAN_SUBMIT_ONLY:
            srv._mark_ready(job, f"filled on {ATS_NAMES.get(ats, ats)} by the Job Desk")
            system, site = ATS_NAMES.get(ats, ats), _site(run, data)
            # (the board's own page says it once: "LinkedIn doesn't allow", never "LinkedIn's site runs on LinkedIn")
            subject = system if system in site else f"{_cap(site)} runs on {system}, which"
            return self._pause(run, "your_submit", f"Filled. {subject} doesn't allow automated "
                               "submitting: review it in the desk's browser window and click Submit yourself.",
                               code="submit_not_allowed")
        if _CAPTCHA.search(text):
            srv._mark_ready(job, "filled by the Job Desk; has a CAPTCHA")
            return self._pause(run, "captcha", "Filled. The form has a CAPTCHA: tick it in the desk's browser window, "
                               "then press Submit here." + (f" {SUBMIT_UNSENT}" if run.submit_unsent else ""),
                               code="captcha")
        # (settings_read first: it takes up what another desk turned off before auto_submit is asked)
        unread = run.submit and not self.settings_read()
        sends = (not unread and run.submit and self.auto_submit and not self.hold_submits and not run.retry_held
                 and not run.carried_held and (run.by != "autopilot" or self.taken_sends())
                 and run.page not in srv.browser.may_send)  # (a step's button left to them: _waits_first)
        # (jobs or schools left off, and a saved draft whose answers the desk changed to the profile's: the person's to
        # check, and to send: issue #112, note 38's review; and an application the desk opened again by itself after
        # the site's error, which may have gone in meanwhile elsewhere: Run.retry_held)
        self._log(run, f"to look at before it's sent: {looks_said(looks)}" if looks
                  else "looked over where its required answers came from: your profile, or you"
                       + (", but for the No the desk gave to a sign-up" if run.went_in.declined else ""))
        if (sends and not run.entries_short and not run.draft_changed and not run.kept_unchecked and not looks
                and not run.end_shown):
            return await self._submit(run, by_person=False, hands=hands, data=data)
        self._call_ready(run, data, sends)
        if unread:
            run.reason += f" {_SETTINGS_WAIT}"
        self._log(run, "checked the review page: no required box is left empty, and it shows no error")
        self._log(run, "reached the review page")

    def _call_ready(self, run: Run, data: dict[str, Any], sends: bool) -> None:
        """The application is filled and waits on its review page for the person's Submit, with what they should know
        of it first (Run.look_at, listed on its card, among it). `sends`: Submit for me would have sent it, but for
        what's said here."""
        self.srv._mark_ready(self.srv.tracker().get(run.job_id), "filled by the Job Desk")
        run.status, run.need = "ready", ""
        sourced = "" if run.look_at else f" {READY_DECLINED if run.went_in.declined else READY_SOURCED}"
        where = "Filled and waiting on the review page."
        if (button := its_submit(data)) is not None and (sends_it := button.get("sends")):
            # (Phenom's newer form has no review page, and no Submit of its own: its last step's Continue sends it)
            said = _short(str(button.get("text") or "").strip())
            where = ("Filled and waiting on its last page, whose \u201c" + said + "\u201d sends the application."
                     if sends_it == "last" else
                     "Filled and waiting on a page whose \u201c" + said + "\u201d may send the application (the site "
                     "doesn't say whether another step follows)."
                     + (f" {why}" if run.page in self.srv.browser.may_send and (why := self._step_held(run, data)[1])
                        else ""))
        run.reason = f"{where} {READY_CHECKED}{sourced} Check it in the desk's browser window, then press Submit."
        if run.pressed_before:
            what = "A button that may send it" if run.filled_again == "step" else "Submit"
            run.reason = (f"{where} {READY_CHECKED} {what} was pressed for this job "
                          "before and no confirmation showed, so it may have gone through: check your email or the "
                          "site before you press Submit.")
        if run.entries_short:  # gone on with, on the person's Resume (note 32): said where Submit is
            names = " and ".join(_blocks(s, *n) for s, n in run.entries_short.items())
            run.reason += (f" Note: {_site(run, data)} shows only {names} (the Add button was covered): add the rest "
                           "in the desk's browser window before you press Submit.")
        left = ", so Submit for me left it for you" if sends else ""
        if run.draft_changed:
            run.reason += ((f" Note: {_site(run, data)} filled this application with answers it kept from an earlier "
                            "one of yours" if run.kept_answers else
                            " Note: this is an application the site kept from an earlier visit")
                           + f", and I changed some of its answers to your profile's (see What went in){left}: check "
                           "them before you press Submit.")
        elif run.kept_unchecked:
            run.reason += (f" Note: {_site(run, data)} may have filled this application with answers it kept from an "
                           f"earlier one of yours{left}: check them before you press Submit.")
        if run.end_shown:
            run.reason += (f" Note: a job you still hold may show an end date on {_site(run, data)}{left}: check it "
                           "before you press Submit.")
        # (the person's Submit from before a restart is never carried over: theirs to press again)
        if run.submit_unsent:
            run.reason += f" {SUBMIT_UNSENT}"
        if run.retry_held:
            run.reason += f" {_HELD_AGAIN_SAYS.get(run.held_why, _RETRY_HELD_SAYS)}"
        elif run.carried_held and run.submit and self.auto_submit and not self.hold_submits:
            run.reason += f" {_CARRIED_HELD_SAYS}"  # (Submit for me would have sent it: said why it didn't)
        if run.look_at:  # (last: the card lists them under it; that Submit for me left it is said once)
            left = " Submit for me left it for you:" if sends and not (
                run.draft_changed or run.kept_unchecked or run.end_shown) else ""
            run.reason += f"{left} {things_said(len(run.look_at))}."

    async def _before_the_application(self, run: Run, data: dict[str, Any]) -> bool:
        """A page with a Submit that sends no application: a step that makes a profile on the site (_profile_dialog), or
        one that asks for the email alone before the application (KPMG's, live Dec 25, was called the review page).
        Never called ready, nor pressed: left to the person, and True."""
        if _profile_dialog(data) and not PRESS_PROFILE_DIALOG:
            await self._profile_dialog_pause(run, data)
            return True
        button = its_submit(data)
        if button is None or not _email_gate(data, button):
            return False
        await self._bring_forward(run)
        # (not watched: its button reads Submit, and the desk never carries on by itself from a stop at one)
        said = str(button.get("text") or "").strip()
        self._pause(run, "stuck", f"{_cap(_site(run, data))} asks for your email before the application itself, and "
                    f"its \u201c{said}\u201d sends that alone, so it's yours to press: check the address in the desk's "
                    "browser window and press it there, then press Carry on here.", code="sends_first")
        return True

    async def _profile_dialog_pause(self, run: Run, data: dict[str, Any]) -> None:
        """A "Create your profile" step (_profile_dialog, Northrop Grumman's Eightfold): its Submit makes a profile on
        the site and sends no application, so it is no review page and the desk doesn't press it (PRESS_PROFILE_DIALOG,
        the owner's to say). A name box the site filled with something that isn't the profile's name (Northrop's last
        name, "1729", live check of Dec 23) is filled with the profile's, once a job; once the person has had the page,
        or may have, only one with no letter in it, which is no name they typed. Then it's left to them."""
        if not run.profile_name_redone:
            run.profile_name_redone = True
            wrong = [str(f["id"]) for f in data.get("fields") or [] if _PROFILE_NAME_BOX.match(_box_name(f))
                     and not is_empty_value(f.get("value"))
                     and not ((run.hands_on or run.in_their_hands) and re.search(r"[^\W\d_]", str(f.get("value"))))]
            if wrong:
                redone = (await self._profile_fill(run, redo=wrong)).get("filled") or []
                run.did("", redone, data)
                _went_in(run, redone, data)
                if redone:
                    self._log(run, f"put your name in the box(es) the site had filled with something else "
                              f"({len(redone)})")
                    data, _ = await self._look(text=False)
        await self._bring_forward(run)
        self._pause(run, "stuck", f"{_cap(_site(run, data))} asks you to create a profile first. Check it in the "
                    "desk's browser window and press its Submit: that makes a profile on the site and sends no "
                    "application. Then press Carry on here, and the desk goes on with your application.",
                    code="profile_dialog")

    def _unready(self, run: Run, data: dict[str, Any], changed: list[str] | None = None) -> bool:
        """The check before a job is called filled, on its review page (or a one-page form at its Submit): the page as
        read, every frame the form is in, for required boxes still empty (_left_empty) and for what the page itself
        says is wrong or wanted (_page_says_wrong: its errors, Workday's "Errors Found", boxes it marks invalid).
        Either, and the job is the person's, said for what it is, never "Ready to submit" (the owner's notes 47, 48, 50
        and 51, Oct 20; Insight's review page listed "Error: Last Name cannot be left blank." and was called ready, with
        its errors said). A review page that shows the answers as words (Workday's Review step: no boxes) passes where
        it shows no error. `changed`: boxes the review typed again that show something else since (_finish), said too,
        and never ready while there are any. True when it paused."""
        # (never a box the fill of this very page left empty on purpose: a current job's end date, _form_lap's)
        skipped = run.skipped_on[1] if run.skipped_on and run.skipped_on[0] == _step_page(data) else frozenset()
        left = [f for f in _left_empty(data) if str(f.get("id")) not in skipped]
        wrong = _page_says_wrong(data)
        if not left and not wrong and not changed:
            return False
        said = "; ".join(wrong)[:300].rstrip(" .")
        moved = "; ".join(changed or [])[:300].rstrip(" .")  # (what the desk typed again, now otherwise)
        parts = [*([f"the page still has {_boxes_said(len(left))} empty ({_left_said(left)})"] if left else []),
                 *([moved] if moved else []), *([f"the page shows errors: {said}"] if said else [])]
        before = ("Submit was pressed for this job before and no confirmation showed, so it may have gone through: "
                  "check your email or the site first. " if run.pressed_before else "")
        self._pause(run, "stuck",
                    before + "Not ready to submit: " + "; ".join(parts)
                    + ". Fix it in the desk's browser window, then press Carry on: the desk checks the page again.",
                    self._boxes_asked(run, data, [{**asked_with(f, _QUESTION_KEYS), "required": True}
                                                  for f in left if f.get("kind") != "file"]),
                    code="review_errors")
        return True

    async def _last_looked_over(self, run: Run, press: OwnPress) -> bool:
        """The application looked over once more as it's about to go by itself (a site that reads the resume late writes
        over its boxes after the first look), and the press told what was looked over: this tab, its Submit and its
        boxes as they were. False where it's left for the person, said on its card."""
        self.srv.browser.stay_in(run.page)
        press.held = ""
        data = _rowed(await self.srv.inspect_form(include_dropdown_options=False))
        if press.in_their_hands() == "theirs":  # (pressed meanwhile: the page is what that led to)
            await self._hands_off(run, press, time.monotonic())
            return False
        if await self._before_the_application(run, data):
            return False
        if empty := [f.get("label") or "a field" for f in _left_empty(data)]:
            self._pause(run, "stuck", "Not submitted: required fields are still empty (" + ", ".join(empty[:5])
                        + "). Fill them in the desk's browser window, then press Carry on.", code="review_errors")
            return False
        looks = await self._to_look_at(run, data)
        if looks and press.in_their_hands() == "theirs":  # (pressed during the look: it found the page that led to)
            await self._hands_off(run, press, time.monotonic())
            return False
        if looks and run.status not in ("skipped", "submitted"):
            self._log(run, f"not sent, to look at first: {looks_said(looks)}")
            run.look_at = lines_said(looks, _page_name(data))
            self._call_ready(run, data, True)
        press.looked_over(run.page, data, str((its_submit(data) or {}).get("id") or ""))
        return not looks

    def _send_stopped(self) -> str:
        """Why autopilot's job may not be sent by itself now, "" while it may: a switch turned off (here or on another
        desk: taken_sends reads them again), Troubleshooting, or the person's Pause."""
        if not self.taken_sends() or not self.auto_submit or self.hold_submits:
            return "Sending by itself was turned off, so it waits for your Submit."
        if self.paused and not self._restore_held:
            return f"{self.paused_said()}, so it waits for your Submit."
        return ""

    async def _went_to_a_step(self, before: dict[str, Any]) -> bool:
        """After the person's Submit pressed a button that might send the application or go on to a step of it (Phenom's
        newer form, formjs.PHFF_JS; a step's button that autopilot left to them, _waits_first): does the same form show
        other boxes now, its own way on or its send still to press, and nothing that thanks the person? What proves that
        nothing was sent (_nothing_sent): a page that only might be a step (a survey after it went in, a sign-up's) is
        none, and the person is asked to look."""
        try:
            data, text = await self._look()
        except Exception:
            return False
        if confirmations(text) or CONFIRMATION_RE.search(text or ""):
            return False
        if not before.get("phenom") and _app_labels(before) and not _app_labels(data):
            # (its review page, with no boxes, its own Submit still to press)
            return bool(any(_REVIEWS.search(str(h)) for h in data.get("headings") or [])
                        and _goes_on_with_it(data, text)
                        and host_of(data.get("url") or "") == host_of(before.get("url") or ""))
        if not _app_labels(data) - _app_labels(before):
            return False
        if _bare(data.get("url") or "") == _bare(before.get("url") or ""):
            return any(a.get("sends") for a in data.get("actions") or []) or _further_step(data, text)
        # (a step's button left to them on another site, whose next step has an address of its own: _waits_first)
        return bool(not before.get("phenom") and _goes_on_with_it(data, text)
                    and host_of(data.get("url") or "") == host_of(before.get("url") or ""))

    async def _same_step_again(self, run: Run, left: tuple[str, str] | None, shown: dict[str, Any],
                               now: dict[str, Any], text: str) -> tuple[dict[str, Any], str, bool]:
        """After the person's Submit of a step's button left to them (`left`: its id and words; the page `shown`), the
        page now: where that very step shows again, that button is what their next Submit presses, and the page is read
        so. True where the page marks something as wrong that it didn't before: the site turned it down, and nothing
        was sent."""
        same = [a for a in now.get("actions") or [] if left and a.get("text") == left[1] and not a.get("disabled")]
        if left is None or run.page is None or len(same) != 1 or _this_step(now) != _this_step(shown):
            return now, text, False
        self.srv.browser.may_send[run.page] = (same[0]["id"], same[0]["text"])
        return *await self._look(), bool(set(_flagged(now)) - set(_flagged(shown)))

    def _nothing_sent(self, job: dict[str, Any], record: str | None) -> None:
        """The page proves that the Submit just pressed only went on to a step (_went_to_a_step), or was one of a step's
        button that the site turned down (_same_step_again): its record goes back
        to what it was before the press (`record`: none, or an earlier press's, which may still have gone), and so does
        the ledger of sends; and the tracker's note is answered, so none says that it may have gone (_press_recorded),
        nor counts in the employer's week."""
        with contextlib.suppress(OSError):  # (one that can't be put back stays held against the job)
            at = Path(job["folder"]) / never_reached.RECORD
            at.write_text(record, encoding="utf-8") if record is not None else at.unlink(missing_ok=True)
        self.srv.tracker().update(job["id"], note=ONLY_A_STEP)
        self.srv.tracker().only_a_step(job["id"])

    def _waits_for_submit(self, run: Run, why: str) -> None:
        """The desk was to send this one by itself, and doesn't after all (`why`, in words): it's filled and on its
        review page for the person's Submit, in the tracker as on its card."""
        run.status, run.need, run.blocking = "ready", "", False
        run.reason = f"Filled and waiting on the review page. {why}"
        with contextlib.suppress(sqlite3.Error):  # (a tracker that can't be written now: the card says it all the same)
            if job := self.srv.tracker().get(run.job_id):
                self.srv._mark_ready(job, "filled by the Job Desk")
        self._log(run, run.reason)

    async def _hands_off(self, run: Run, own: OwnPress, until: float) -> bool:
        """The desk is about to send this one by itself. Is the person at work in its page (OwnPress.in_their_hands)?
        Waited for until they have been still a while (never past `until`, time.monotonic()) and the site has answered
        what they did there; the page is looked over after it. True where it's left to them, said on its card: they
        pressed its Submit themselves, so it may have gone in, or the wait was over."""
        asked, told = 0.0, False
        while (why := own.in_their_hands()) and own.may():
            now = time.monotonic()
            if not told:
                self._log(run, f"{HANDS_SAY[why]}, so I'm waiting before it's sent")
                told = True
            if why == "typing":
                asked = 0.0
                if now >= until:
                    break
            else:
                asked = asked or now
                if now - asked >= ANSWER_WAIT or own.settled():
                    break
            await asyncio.sleep(WAIT_STEP)
        if run.status in ("skipped", "submitted"):
            return True
        if not why or not own.may():
            return False
        if why == "theirs":
            self._they_pressed(run, own.words, own.shown)
            return True
        self._log(run, f"not sent: {HANDS_SAY[why]}")
        run.look_at = [Look(why).said()]
        self._call_ready(run, _rowed(await self.srv.browser.read_again()), True)
        return True

    async def _submit(self, run: Run, by_person: bool = True, hands: Hands | None = None,
                      data: dict[str, Any] | None = None) -> None:
        """Press the final button: the person pressed Submit for this job, or (by_person
        False) "Submit for me" is on, which also needs every required field filled. `hands`: the person heard in its tab
        since the desk's last act there, on the page as `data` read it."""
        srv = self.srv
        if run.status == "skipped" or self._already_done(run):
            return
        if self.hold_submits:  # (a Submit pressed before troubleshooting was turned on, still waiting its turn)
            run.status, run.need, run.blocking = "ready", "", False
            run.reason = ("Troubleshooting is on, so it wasn't submitted. It waits on its review page: turn "
                          "troubleshooting off and press Submit to send it.")
            self._log(run, run.reason)
            return
        # Submit for me: once more, as the job that may be this one could have been begun since it was filled (a Submit
        # the person pressed is theirs to send)
        if not by_person and self._held_for_maybe_same(run):
            return
        if not by_person and run.retry_held:  # (opened again by the desk's own try: the person's Submit alone sends it)
            return self._waits_for_submit(run, _HELD_AGAIN_SAYS.get(run.held_why, _RETRY_HELD_SAYS))
        if not by_person and run.carried_held:  # (carried on by itself after the person's act: theirs to send, B2)
            return self._waits_for_submit(run, _CARRIED_HELD_SAYS)
        if run.page is not None and not run.page.is_closed() and not self._own_place(run, run.page.url):
            # its tab was taken on to another posting: Submit there would send that one as this job
            return self._pause(run, "stuck", "Its tab has gone on to another page, so I didn't press Submit there. "
                               "Press Carry on to fill this application again in a tab of its own.",
                               code="not_submitted")
        if not srv.browser.use_tab(run.page):
            # waiting on Resume now, whatever it waited on before (a CAPTCHA's pause has no Resume button)
            run.status, run.need, run.blocking, run.captcha = "needs_you", "stuck", False, False
            run.repeat_stop = False
            run.reason, run.code = "Its tab was closed. Press Carry on to fill it again first.", "not_submitted"
            self._log(run, run.reason)
            return
        srv.browser.current_job_id = run.job_id
        # (a step before the application, one that makes a profile on the site or asks the email alone: no application
        # to send there, so never pressed, for the person's own Submit too; the desk's own reads the page for it as it
        # looks it over: _last_looked_over)
        shown, ps = data or {}, _Pass(began=time.monotonic())
        if by_person:
            shown = _rowed(await srv.inspect_form(include_dropdown_options=False))
            if run.maybe_sent or len([x for x in shown.get("actions") or [] if x.get("is_submit")]) > 1:
                await self._other_jobs(run, ps, shown, await srv.page_text(4000))  # (never another job's Apply)
            if await self._before_the_application(run, shown):
                return
            maybe_step = shown if (its_submit(shown) or {}).get("sends") else None
        if not by_person and not self.settings_read():
            return self._waits_for_submit(run, _SETTINGS_WAIT)
        # (the desk sending it by itself: what it presses is what it looked over, or it looks again)
        was, own = (run.submit, self.auto_submit), None
        if not by_person:
            maybe_step = None
            def may() -> bool:
                try:
                    if self._says_no(run.job_id):
                        return False
                except sqlite3.Error:  # (whether they turned it down can't be told: it waits for their Submit)
                    return False
                return (self.settings_read() and (run.submit, self.auto_submit) == was and not self.hold_submits
                        and run.status not in ("skipped", "submitted")
                        and not (run.by == "autopilot" and self._send_stopped()))
            own = OwnPress(run.page, "", (), may, functools.partial(self._last_page_looks, run), hands)
            if data is not None:  # (its button: pressed by them already, say)
                own.looked_over(run.page, data, str((its_submit(data) or {}).get("id") or ""))
        result: dict[str, Any] = {}
        review = run.url  # (the page it waited on for this Submit)
        job, pressed_before, record = srv.tracker().get(run.job_id) or {}, run.pressed_before, None
        with contextlib.suppress(OSError, KeyError, ValueError):
            record = (Path(job["folder"]) / never_reached.RECORD).read_text(encoding="utf-8")
        looks, until = LAST_LOOKS if own is not None else 1, time.monotonic() + HANDS_WAIT
        while looks:
            if own is not None and (await self._hands_off(run, own, until)
                                    or not await self._last_looked_over(run, own)):
                return
            if run.status in ("skipped", "submitted"):  # skipped, or "I submitted it" pressed, while it was checked
                return
            if not by_person and await self._turned_down(run):
                return
            # (autopilot's send, stopped up to the press: asked here, and again at the press itself)
            if not by_person and run.by == "autopilot" and (stopped := self._send_stopped()):
                return self._waits_for_submit(run, stopped)
            # kept as being pressed while it is: a restart meanwhile (the program ended mid-press) never queues it
            # again, as it may have gone. Over once the press has had its answer, or failed (its record and the
            # tracker's note say). Not kept (a full disk, say, where its folder's record of the press may not be written
            # either): not pressed, as a restart mid-press couldn't tell it may have gone
            run.sending = True
            if not self._save_queue():
                run.sending = False
                return self._pause(run, "your_submit", "Not sent: the desk couldn't record that this application is "
                                   "being sent (is the disk full?), so a restart could send it twice. Press Submit "
                                   "yourself in the desk's browser window, then press I submitted it myself here.",
                                   code="not_submitted")
            did = run.last_action
            run.did("pressed", "Submit")
            shown = own.shown if own is not None else shown
            pressed = " ".join(str((its_submit(shown) or {}).get("text") or "").split()) or "Submit"
            # (who presses: autopilot only where the desk sends its job by itself; the person's Submit is theirs)
            by = "autopilot" if not by_person and run.by == "autopilot" else "person"
            pressing = own_press.set(own)
            try:
                with pressed_by(by, lambda: (self.daily_cap, self.per_employer_week), self.clock,
                                self._send_stopped):
                    result = await srv.submit_application(job_id=run.job_id, user_confirmed=True)
            except Exception as e:
                if own is not None and own.in_their_hands() == "theirs" and not self._press_recorded(job):
                    continue  # (the page went on under the desk by their own press: _hands_off)
                if run.status in ("skipped", "submitted") or not self._press_recorded(job):
                    raise
                # (the press went, and the page never answered: never "Try again", as it may have gone in)
                run.pressed_before, run.thanked = True, ()
                with contextlib.suppress(_NotKept):
                    self._may_send(run, shown, pressed)
                self._log(run, f"pressing Submit didn't finish: {_error_said(e)}")
                return self._pause(run, "check_submit", "I pressed Submit, but the site didn't finish answering, so it "
                                   "may or may not have gone in. Check your email or the site: if it did, press "
                                   "\u201cI submitted it myself\u201d; if it didn't, press Carry on.",
                                   code="check_submit")
            finally:
                run.sending = False
                own_press.reset(pressing)
            if not by_person and not result.get("submitted") and await self._turned_down(run):
                run.last_action = did
                return
            if result.get("held"):  # (autopilot's limits: nothing pressed, and it waits for the person's Submit)
                run.last_action = did
                return self._waits_for_submit(run, str(result["reason"]))
            if own is not None and not own.held and own.in_their_hands() == "theirs":  # (no button left to press, say)
                own.held = "theirs"
            if own is None or own.held in ("", "off") or result.get("submitted") or result.get("for_person"):
                break
            looks -= own.held == "changed"  # (the person at work in it uses none up: waited for)
        if own is not None and own.held and not result.get("submitted") and not result.get("for_person") \
                and run.status not in ("skipped", "submitted"):
            # nothing was pressed: it waits on its review page for theirs
            self._log(run, str(result.get("reason") or "not sent"))
            data = _rowed(await srv.browser.read_again())
            if own.held == "changed":
                run.look_at = [Look("changing").said()]
            return self._call_ready(run, data, own.held == "changed")
        if not result.get("submitted") and run.status in ("skipped", "submitted"):  # (and so not pressed: see there)
            return
        left = None
        if by_person and result.get("submitted"):
            left = srv.browser.may_send.pop(run.page, None)
            run.step_theirs = _this_step(shown) if left is not None else ()
            if left is not None:  # (a step of the application's own: one after it that asks an email alone may be last)
                run.maybe_from = run.maybe_from or _step_place(shown)
        if result.get("submitted") and not result.get("confirmed"):
            run.pressed_before = True  # it may have gone: Submit for me never presses it again
            run.thanked, run.led_off = (), False  # (an earlier step's press, and what it may have done, say no more)
        if result.get("certified"):  # (NEOGOV's Certify & Submit: its final button certifies the application)
            self._log(run, f"certified the application for you by pressing “{_short(result['certified'])}” "
                      "(settings.accept_notices)")
            run.went_in.agree(f"certified “{_short(result['certified'])}”")
            run.keep_agreed("attestation", result["certified"], "pressed", result["certified"])
        if result.get("for_person"):  # (it went on to a page whose rest is the person's: said, nothing more pressed)
            srv._mark_ready(srv.tracker().get(run.job_id), "filled by the Job Desk; its final page is yours")
            # (what happened and what to press are server._through_certify's words; the card's own button is said here)
            return self._pause(run, "your_submit", f"{result['for_person']} When it has gone in, press \u201cI "
                               "submitted it myself\u201d here.", code="your_submit")
        if result.get("submitted") and result.get("confirmed"):
            run.status, run.need, run.reason, run.marked = "submitted", "", "Submitted.", False  # (the desk's own send)
            self._forget_draft_changes(run)  # (gone in: its draft's changes are no longer kept)
            await self._drop_mark(run)
        elif result.get("submitted") and maybe_step is not None and await self._went_to_a_step(maybe_step):
            run.pressed_before, run.step_theirs = pressed_before, ()  # (it sent nothing: the form goes on)
            self._nothing_sent(job, record)
            if run.maybe_sent:  # (after an earlier press that may have sent it: on to another job's form, say)
                ps.pressed.append(("submit",))
                if await self._led_off(run, ps, *await self._look()):
                    return
            return self._pause(run, "stuck", f"{WENT_ON_SAYS} of the application, so nothing was sent yet. Press "
                               "Carry on and the desk fills it.", code="not_submitted")
        elif result.get("submitted"):
            still = False
            with contextlib.suppress(Exception):
                # (what's after it is read as after a step's press that may have sent it: _other_jobs, _step_shown)
                self._may_send(run, shown, pressed)
                now, said, refused = await self._same_step_again(run, left, shown, *await self._look())
                await self._other_jobs(run, ps, now, said)
                self._step_shown(run, ps, now, said)
                if refused:
                    self._sent_nothing(run)
                    run.pressed_before = pressed_before
                    self._nothing_sent(job, record)
                still = bool(await srv.browser.find_submit())
            problems = "; ".join(e for e in result.get("errors") or [] if _errorish(e))[:300]
            if still:  # the form is still there: the site didn't take it
                return self._pause(run, "submit_failed", "I pressed Submit, but the form is still there"
                                   + (f": {problems}" if problems else ".")
                                   + " Fix it in the desk's browser window, then press Submit again (or \u201cI "
                                   "submitted it myself\u201d if it did go through).", code="submit_failed")
            return self._pause(run, "check_submit", "I pressed Submit, but no confirmation showed. Check the page: if "
                               "it went through, press \u201cI submitted it myself\u201d.", code="check_submit")
        elif result.get("no_submit_button") and by_person:
            # Submit pressed on the desk after the person sent it on the site themselves (issue #112, note 31: Workday's
            # "Application Submitted" was showing, and the job ended up skipped, its application never counted): the
            # page's own word that it went is taken, nothing pressed. A confirmation only on a page the tab went on
            # to, not the review page it waited on or the posting (a session gone back to it): "Thank you for
            # applying" in a posting's words, or "this application submitted by me is true" in an attestation's
            data, text = await self._look()
            job = srv.tracker().get(run.job_id, with_description=False) or {}
            moved = (_bare(data.get("url") or "")
                     not in {_bare(u) for u in (review, job.get("url"), job.get("apply_url")) if u})
            if gone := _sent_already(data, text, moved, str(job.get("title") or run.title or ""),
                                     str(job.get("location") or "")):
                srv.tracker().update(run.job_id, status="applied", note="submitted on the site")
                run.status, run.need, run.blocking, run.left = "submitted", "", False, False
                run.marked = not run.pressed_before  # (sent by the person, unless the desk's own press may have)
                self._forget_draft_changes(run)  # (gone in: its draft's changes are no longer kept)
                run.reason = f"Submitted: {_site(run, data)} says \u201c{gone}\u201d."
            elif ps.others:
                return await self._only_another_jobs(run, data)
            else:
                return self._pause(run, "stuck", "I couldn't find a Submit button on this page. If you sent it "
                                   "yourself on the site, press \u201cI submitted it myself\u201d; otherwise press "
                                   "Carry on and the desk takes it on to its review page.", code="not_submitted")
        elif result.get("theirs_to_press"):  # (its words are for Claude)
            return self._pause(run, "your_submit", f"Filled. {result['theirs_to_press']} doesn't allow automated "
                               "submitting: review it in the desk's browser window and click Submit yourself.",
                               code="submit_not_allowed")
        else:
            run.status, run.need = "ready", ""
            run.reason = result.get("reason") or "Not submitted."
        self._log(run, run.reason)


# ---------------------------------------------------- helpers: password resets
# (never an "Email address": any sign-up asks for one, Phenom's job alerts beside a posting among them)
_APPLICATION_FIELD = re.compile(r"first name|last name|full name|legal name|resume|\bcv\b|phone|(?<!mail )address|"
                                # "email to start application"
                                r"authori[sz]ed|sponsor|start (?:the |your |an? )?appl", re.I)


_ACCOUNT_FIELD = re.compile(r"e-?mail|password|user ?name|log ?in|terms|privacy|captcha|language|locale|"
                            r"text in (?:the )?(?:image|picture)", re.I)  # Benchmark's "Enter the text in image above"


def _new_password_boxes(data: dict[str, Any], text: str) -> list[dict[str, Any]]:
    """A password reset's page (opened from its email): its new-password boxes. [] for any other page (a Create Account
    form asks for the email; a change asks the old one; a sign-in has one box, not a new password's). Only the page's
    and its frames' on the saved password's own system (_password_place)."""
    places = _password_place(data)[1]
    fields = [f for f in data.get("fields") or [] if _frame_of(f) in places]
    passwords = [f for f in fields if f.get("kind") == "password" and not _code_box(f)]
    # (an email asked beside them, in their own frame: never a side box's, a job alerts sign-up's on the page around it)
    named = [f for f in fields if f.get("kind") in ("text", "email") and not f.get("aside")
             and (not passwords or _frame_of(f) == _frame_of(passwords[0])
                  and (passwords[0].get("form") is None or f.get("form") == passwords[0].get("form")))
             and re.search(r"e-?mail|user ?name|login", f.get("label") or "", re.I)]
    new = len(passwords) >= 2 or any(_NEW_PASSWORD.search(f.get("label") or "") for f in passwords)
    if (not passwords or named or not new or any(_OLD_PASSWORD.search(f.get("label") or "") for f in passwords)
            or not _RESET_PAGE.search(" ".join([text[:2000], *(data.get("headings") or [])]))):
        return []
    return passwords


def _reset_refused(data: dict[str, Any], text: str) -> str:
    """What a reset's page says of a new password it didn't set, or can't (_LINK_SPENT, _PASSWORD_USED), in its own
    words: its alerts, then its headings and lines (but the site's password rules shown there). "" when it says no such
    thing, or says the password is reset."""
    if _RESET_DONE.search(text[:2000]):
        return ""
    errors = [" ".join(str(e or "").split()) for e in data.get("errors") or []]
    shown = [" ".join(str(t or "").split()) for t in [*(data.get("headings") or []), *text[:2000].splitlines()]]
    for said in [*errors, *(t for t in shown if not _PASSWORD_RULES.search(t))]:
        # (a sentence of help that only says what to do if it were: "If this link has expired, request a new one.",
        # "The link may be invalid in some mail apps.": the review of 0.3.209)
        if any((_LINK_SPENT.search(part) or _PASSWORD_USED.search(part)) and not _ONLY_IF.search(part)
               for part in re.split(r"(?<=[.!?])\s+", said)):
            return said[:160]
    return ""


def _try_later(data: dict[str, Any]) -> str | None:
    """A heading or error saying the site won't go on for now ("Too Many Attempts. Try Again
    Later."), in its own words, ending in a full stop."""
    for t in [*(data.get("headings") or []), *(data.get("errors") or [])]:
        if _TRY_LATER.search(t or ""):
            t = " ".join(t.split())
            return t if t[-1:] in ".!?" else t + "."
    return None


def _account_and_application(data: dict[str, Any]) -> bool:
    """A Create Account form that is also the whole application (Qorvo's SuccessFactors):
    password boxes, and five or more fields an application asks for, a name or address
    among them. Check boxes and file boxes don't count: Benchmark's registration asks for
    names, offers a resume upload and a "no resume" box, and is still only an account. Nor
    is a form whose button is Create Account or Register with no Apply or Submit on the page
    (EY's, whose name, phone and country make five boxes): the application comes after."""
    fields = data.get("fields") or []
    if not any(f.get("kind") == "password" for f in fields):
        return False
    said = [(a, final_text(a.get("text") or "").strip()) for a in data.get("actions") or []]
    if any(_ACCOUNT_BUTTON.match(t) for _, t in said) and not any(
            a.get("is_submit") or _way_in(t) or _APPLY_SENDS.match(t) or re.match(r"^submit\b", t, re.I)
            for a, t in said):
        return False
    others = [f for f in fields if f.get("kind") not in ("password", "checkbox", "file")
              and not _ACCOUNT_FIELD.search(f.get("label") or "")]
    return len(others) >= 5 and any(_APPLICATION_FIELD.search(f.get("label") or "") for f in others)


# ------------------------ helpers: questions, errors, notices and attestations
def _required_by_errors(result: dict[str, Any], data: dict[str, Any]) -> None:
    """A question left empty as optional that the page's errors name ("Errors Found Error-Please indicate
    your veteran status.", Workday's, live test 2, issue #112, note 18) is required after all: the page
    won't go on without it, though nothing on it said so. It's asked, instead of the step button being
    pressed twice more."""
    # (and Workday's error links, "Error-Please indicate if you are Hispanic or Latino?", where its errors read as
    # none: Baker Tilly's, the probe of Oct 12)
    links = [a.get("text") or "" for a in data.get("actions") or []
             if re.match(r"\s*error\s*[-\u2013:]", a.get("text") or "", re.I)]
    said = norm(" ".join([*(data.get("errors") or []), *links]))
    wrong = bool(links) or any(_errorish(e) for e in data.get("errors") or [])  # (not a "Saved": the second review's)
    invalid = {f.get("id") for f in data.get("fields") or [] if f.get("invalid")}
    if not said and not invalid:
        return
    # (only a label the page has once: one error about "Job Title" isn't about every block's)
    names = [norm(clean_label(f.get("label") or "")) for f in data.get("fields") or []]
    for f in result.get("needs_input") or []:
        # the page marks it wrong as it is, empty (a lone box to tick only where the page also says something's wrong:
        # one left marked from the start, an optional job alerts box, isn't a question to stop on: the
        # review of 0.3.170)
        if not f.get("required") and f.get("id") in invalid and (f.get("kind") != "checkbox" or wrong):
            f["required"] = True
            continue
        name = norm(clean_label(f.get("label") or ""))
        # or its section's (Kforce's "The field Closest Metropolitan City is mandatory." over its Region)
        section = norm(clean_label(str(f.get("section") or "")))
        # (a section only where the errors say it's mandatory or required, not wherever its name comes up)
        if not f.get("required") and (len(name) >= 8 and name in said and names.count(name) <= 1
                                      or len(section) >= 8 and re.search(
                                          re.escape(section) + r".{0,24}\b(mandatory|required)\b", said)):
            f["required"] = True


def _values(data: dict[str, Any]) -> dict[Any, Any]:
    """A page's boxes and what they show."""
    return {f.get("id"): str(f.get("value")) for f in data.get("fields") or []}


def _named_by_errors(data: dict[str, Any]) -> bool:
    """After a press the page didn't go on from: does it name in its errors, or mark wrong, a box of the application's
    left empty as optional (_required_by_errors)? Then that box is what holds it up, and its question is asked."""
    # (as autofill takes them: a read-only text box is never filled or asked)
    empty = [dict(f) for f in _app_fields(data)
             if not f.get("required") and not f.get("aside") and not f.get("disabled")
             and not (f.get("readonly") and f.get("kind") not in _CHOICE_KINDS)
             and f.get("kind") not in ("file", "password") and (is_empty_value(f.get("value")) or unset_choice(f))]
    _required_by_errors({"needs_input": empty}, data)
    return any(f.get("required") for f in empty)


def _pending(result: dict[str, Any], once_failed: dict[str, dict[str, Any]],
             asked_once: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """After autofill: the required questions to put to the person (with any answer of theirs
    the page turned down), and the required file inputs nothing could go in. And an optional question that is theirs
    to answer (an ID at this employer: plan_autofill's "employer_id"), once a job: never one they went on from, left
    empty, on an earlier card (`asked_once`: Run.asked_once)."""
    def turned_down(f: dict[str, Any]) -> dict[str, Any]:  # an answer of theirs for the box, or its label
        return once_failed.get(placed_key(f)) or once_failed.get(once_key(once_failed, f)) or {}

    def unoffered(f: dict[str, Any]) -> dict[str, Any]:  # why the profile's answer didn't go in
        return {"error": f"your profile's answer “{f['unmatched']}” isn't one of its choices"} \
            if f.get("unmatched") else {}

    pending = [{**f, **unoffered(f), **turned_down(f)} for f in result["needs_input"]
               if (f.get("required") or f.get("employer_id") and not _asked_before(asked_once, f))
               and f.get("kind") != "file"]
    # the profile's answers that didn't go in, where the site requires one (an optional field
    # is skipped: Qorvo's optional veteran question has no "don't wish to answer")
    # (and where the person's own answer was turned down too, theirs is what's said, with the entries it opened:
    # HonorHealth's and Microchip's "How Did You Hear About Us?", the probe of Oct 12, were asked again and again with
    # the profile's refusal and the same first list)
    pending += [{"label": f.get("label") or "", "kind": f.get("kind") or ("combobox" if f.get("options") else "text"),
                 "required": True, "error": f.get("error"),
                 **({"options": f["options"]} if f.get("options") else {}),
                 **{k: f[k] for k in ("section", "sublabel", "role", "group") if f.get(k)}, **asked_with(f, ()),
                 **turned_down(f),
                 "id": f["id"]}
                for f in result["failed"] if f.get("required", True)]
    # an answer of theirs the page turned down is asked again, even when the box isn't empty
    # (words left in a picker's search box read as an answer), unless the profile's answer
    # went in after it
    asked = ({question_key(f.get("label") or "") for f in pending + (result.get("filled") or [])}
             | {k for f in pending for k in (placed_key(f), own_key(f))})
    went = {f.get("id") for f in result.get("filled") or []}
    pending += [f for key, f in once_failed.items() if key not in asked and f.get("kind") != "file"
                and not (one_entrys(f) and f.get("id") in went)]
    # (never a file box the page doesn't show, nor its wrappers: a section folded shut, a step not on show)
    missing_files = [f for f in result["needs_input"] if f.get("required") and f.get("kind") == "file"
                     and not f.get("unseen")]
    return pending, missing_files


def _note_left_wrong(run: Run, failed: Iterable[dict[str, Any]], fields: Iterable[dict[str, Any]]) -> None:
    """The date boxes a fill left on a wrong date (browser.DateLeft: "left"), kept on the run by their own keys."""
    on_page = {str(f.get("id")): f for f in fields}
    for r in failed:
        if r.get("left") and (box := on_page.get(str(r.get("id")))) is not None:
            run.left_wrong[own_key(box)] = {"value": r["left"], "error": r.get("error"), "told": False}


def _left_wrong(run: Run, data: dict[str, Any], pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The page's date boxes still on a wrong date the desk put in (Run.left_wrong) and not yet said to the person, as
    questions: read as answered, and optional ones among them, they would go out as they are."""
    asked = {str(q.get("id")) for q in pending}
    return [{**asked_with(f, _QUESTION_KEYS), "required": True, "error": w["error"]}
            for f in data.get("fields") or [] if (w := run.left_wrong.get(own_key(f))) is not None
            and not w["told"] and f.get("value") == w["value"] and str(f.get("id")) not in asked]


def _asked_before(asked_once: dict[str, str] | None, f: dict[str, Any]) -> bool:
    """Was this box put to the person on an earlier card, and left empty there (Run.asked_once): by its own key, or by
    its label's (a box drawn again in another section)?"""
    if not asked_once:
        return False
    return placed_key(f) in asked_once or question_key(f.get("label") or "") in asked_once.values()


def _unfilled(pending: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The boxes the page never let the desk fill (_FILL_BROKE), whose answer the profile or the
    person gave, and the questions left for the person."""
    broke = [q for q in pending if _FILL_BROKE.match(str(q.get("error") or ""))]
    return broke, [q for q in pending if not _FILL_BROKE.match(str(q.get("error") or ""))]


def _unfilled_names(unfilled: list[dict[str, Any]]) -> str:
    """The names of the boxes the page didn't let the desk fill, the first three, with "and more" past them."""
    names = ", ".join(f"“{_short(q.get('label') or 'a box')}”" for q in unfilled[:3])
    return f"{names}{' and more' if len(unfilled) > 3 else ''}"


def _fill_timed_out(unfilled: list[dict[str, Any]]) -> bool:
    """Did every one of those boxes fail by the page not responding in time?"""
    return all(str(q.get("error") or "").startswith("TimeoutError") for q in unfilled)


def _couldnt_fill(unfilled: list[dict[str, Any]]) -> str:
    """Boxes the page didn't let the desk fill, said as that: not questions the profile doesn't
    answer (Eightfold's Country of Residence timed out behind a dialog, its error on the card)."""
    late = _fill_timed_out(unfilled)
    return (f"I couldn't fill {_unfilled_names(unfilled)}"
            + (" (the page didn't respond in time)." if late else "."))


def _notice(data: dict[str, Any]) -> dict[str, Any] | None:
    """A dialog open over the page (formjs' openDialogs) that the desk answers no other way: not a
    cookie banner (declined, or the person's, by its own rule and setting), nor one whose buttons
    are a way on the desk knows (Workday's "Start Your Application" with its Apply Manually, its
    "Sign in with email", a note's Dismiss)."""
    for d in data.get("dialogs") or []:
        texts = [final_text(b.get("text") or "") for b in d.get("buttons") or [] if not b.get("disabled")]
        if (not d.get("cookie")
                and not any(_ENTRY.match(t) or _DISMISS_NOTE.match(t) or re.match(r"^sign in with ", t, re.I)
                            for t in texts)):
            return d
    return None


# A step that makes a profile on the site before the application (Northrop Grumman's Eightfold, "Create your profile",
# live check of Dec 23): its heading, and only name, email, phone and place boxes, or whatever it asks where the site
# names the step itself (Eightfold's "Profile Bootstrapping", a heading out of sight there and on no application's page:
# Starbucks' asks the name the person goes by too, and was called the review page, live, Dec 25). Whether the desk may
# press its Submit (it makes a profile and sends no application) is the owner's to say: off, and nothing presses it.
PRESS_PROFILE_DIALOG = False
_PROFILE_HEADING = re.compile(r"^create your profile$", re.I)
_PROFILE_STEP = re.compile(r"^profile bootstrapping$", re.I)
_PROFILE_NAME_BOX = re.compile(r"^(?:legal )?(?:first|middle|last) name$")
_PROFILE_BOX = re.compile(r"^(?:(?:legal )?(?:first|middle|last|full) name|name|e ?mail(?: address)?|"
                          r"(?:preferred|known as)(?: (?:first|last|full))? name|"
                          r"(?:primary |mobile |home |cell )?(?:phone|telephone)(?: number)?|(?:phone )?country code|"
                          r"country(?: region)?|location|city(?: town)?|state(?: province)?|province|"
                          r"zip(?: postal)?(?: code)?|postal code)$")


def _box_name(field: dict[str, Any]) -> str:
    """A box's label as the profile step's boxes are told apart: its words alone, no star."""
    return norm(clean_label(field.get("label") or ""))


def _profile_dialog(data: dict[str, Any]) -> bool:
    """Is this the step that makes a profile on the site ("Create your profile"), holding only name, email, phone and
    place boxes, or named by the site as that step (_PROFILE_STEP), whatever it asks? A resume box, a password or, where
    the site doesn't name it, a question makes it another page; a sign-up's box beside it (job alerts), or one in
    another form of the page's (a job search), doesn't."""
    heads = [str(h).strip() for h in [*(data.get("headings") or []),
                                      *(d.get("heading") or "" for d in data.get("dialogs") or [])]]
    fields = [f for f in data.get("fields") or [] if not f.get("aside")]
    its = next((f.get("form") for f in fields if _PROFILE_NAME_BOX.match(_box_name(f))), None)
    if its is not None:
        fields = [f for f in fields if f.get("form") in (its, None) or f.get("kind") in ("file", "password")]
    if not fields or not any(_PROFILE_HEADING.match(h) for h in heads):
        return False
    if any(_PROFILE_STEP.match(h) for h in heads):
        return not any(f.get("kind") in ("file", "password") for f in fields)
    return all(
        f.get("kind") not in ("file", "password", "checkbox", "textarea", "radio_group", "checkbox_group")
        and _PROFILE_BOX.match(_box_name(f)) for f in fields)


def _profile_start(notice: dict[str, Any]) -> dict[str, Any] | None:
    """A dialog's "Enter information" button, where the dialog offers how to start the application's
    profile: a button to upload the resume and one to enter the information by hand (Eightfold's
    "Create your profile with existing information"). Known by that offer, not by a site's name."""
    buttons = [b for b in notice.get("buttons") or [] if not b.get("disabled")]
    if not any(_UPLOAD_RESUME.match(final_text(b.get("text") or "")) for b in buttons):
        return None
    return next((b for b in buttons if _ENTER_INFO.match(final_text(b.get("text") or ""))), None)


def _notice_name(notice: dict[str, Any]) -> str:
    """A dialog's heading, or its first words."""
    return notice.get("heading") or _short(notice.get("text") or "") or "a dialog"


def _agreeable_notice(heading: str, text: str, test_identity: bool) -> tuple[bool, bool]:
    """Is a dialog over the page one the desk may agree to for the person (settings.accept_notices, _answer_notice), and
    may its Ok take it in? A notice about AI screening of applications, or the employer's privacy notice or terms of use
    (_terms_notice: its "Ok" beside a Cancel, where its heading names it), or one the live check's test identity agrees
    to (_test_identity_agrees). Never one whose words waive a right or sign the person up in so many words (ANYWHERE),
    nor one headed as anything never agreed to (_never_for_them, _AGREEMENT_KINDS): the review of Oct 15 found the AI
    notice's path without the terms notice's guards. Only its heading is read for the rest: an AI notice's own words
    name the other positions it may suggest (Micron's, live), which it signs no one up for. The test identity's
    heading isn't read for the terms of employment, as before ("Employment At-Will Statement": the
    owner's call, Oct 13)."""
    said = f"{heading} {text}"
    terms, takes_ok = _terms_notice(heading, text)
    ai = bool(_AI_NOTICE.search(said) and _ABOUT_APPLYING.search(said)) or terms \
        or _test_identity_agrees(heading, said, test_identity)
    headed = _AGREEMENT_KINDS - ({"at-will"} if test_identity else set())
    if ai and (_never_for_them(text, only=ANYWHERE) or _never_for_them(heading, only=headed)):
        ai = False
    return ai, takes_ok


def _attestation(q: dict[str, Any]) -> Any:
    """What attests to an application's attestation, a required box whose label certifies its
    information true and complete, consents to the background check that comes with applying
    (Eightfold's "Terms and Conditions" dropdown, its one choice certifying the application is
    correct), or accepts the employer's privacy notice or terms of use: a tick, its one real choice
    where that agrees, or its one Yes. A group of one tick whose own words accept them (EMD's)
    is ticked, and a lone radio's one choice is picked. None for any other box."""
    label = q.get("label") or ""
    # (never anything never agreed to for the person in its words (_attests_more): a legal waiver, an arbitration
    # agreement or a jury trial waived, the review of 0.3.165; the terms of employment, an at-will statement
    # acknowledged "accurate", unless its words certify the application's own information, the second review of
    # 0.3.170; an agreement that also signs the person up, the safety audit's)
    # (a group's words are its section's too, and what the page says round it ("around", formjs): a waiver named in the
    # legend round it, where the group's own label is a bland "Please acknowledge", the reviews of Dec 19)
    group = q.get("kind") == "checkbox_group"
    if not q.get("required") or q.get("error") or q.get("kind") not in _ATTEST_KINDS \
            or _attests_more(f"{q.get('around') or ''} {q.get('section') or ''} {q.get('heading') or label} "
                             f"{q.get('above') or '' if q.get('heading') else ''}".strip()
                             if group else q.get("heading") or label, group=group):
        return None
    choices = [str(o) for o in q.get("options") or [] if not is_empty_value(o)]
    if q["kind"] == "radio_group" and (len(choices) != 1 or not (polarity(choices[0]) is True or _AGREES.match(
            choices[0].strip())) or _about_person(label)):
        # (a lone "I agree" is a tick box: BrassRing's consents, Edward Jones' run 83; a Yes / No isn't picked, nor a
        # lone "I disagree", nor one whose words say something about the person: the review's)
        return None
    if q["kind"] == "checkbox_group":
        # its ticks that accept the terms, and only those: EMD's required pair is its Terms of Use &
        # Data Privacy Statement and its "Email Communications" (marketing, left unticked)
        agreed = [o for o in choices if _agrees_to_terms(o) and not _never_for_them(o, only={EMAILS, MAIL})]
        return agreed or None
    label = q.get("heading") or label  # (a tick renamed from the page's heading: judged by what was read before)
    if not (_ATTESTS.search(label) or _agrees_to_terms(label)):
        return None
    if q["kind"] == "checkbox":
        # (a box whose words also say something about the person, "... and that I am legally authorized to work in
        # the US", or ask another question, is theirs, as a lone choice's are: the review of Oct 15)
        return None if _about_person(label) else True
    if len(choices) == 1:
        # (and only a choice that says no more than that: not "I agree, and send me text messages and job alerts", "I
        # agree to binding arbitration" or "I am authorized to work in the US", the second review of 0.3.165)
        # (an agreement's kinds and emails beyond the application, as before: "I have received and agree to the Privacy
        # Notice" is one)
        one = choices[0]
        more = _never_for_them(one, only=_AGREEMENT_KINDS | {EMAILS, MAIL}) or _CLAIMS.search(one)
        return one if polarity(one) is not False and not more else None
    if _about_person(label):
        return None  # a Yes there would answer something else too ("Have you ever been convicted ...?")
    yes = [o for o in choices if polarity(o) is True]
    return yes[0] if len(yes) == 1 else None


def _terms_gate(button: dict[str, Any], data: dict[str, Any], text: str = "", own: str | None = None) -> bool:
    """A page whose way on accepts the employer's privacy notice or terms ("I Acknowledge the
    Privacy Notice"; "I Accept" under a "Privacy Agreement" heading): its button, headings or title
    say so, not a privacy link in its footer. Never one that also sends the application ("I Accept
    and Apply"), nor one about what's never agreed to (_never_for_them: a talent community, an arbitration agreement),
    nor one on a page whose words (`text`, the page's, read whole by the callers) waive a right (arbitration, a
    jury trial: the review of Oct 15), nor one whose own words (`own`, the words of the frame that holds its button;
    the page's where they aren't given) send the person job opportunities (Kforce's privacy agreement, run 147:
    never.GATE_OWN).
    Its headings are those of its own frame: Charles Schwab's careers page around its iCIMS frame
    has a "Join our talent network" sign-up of its own beside the gate (live, Oct 10). So the page's words are read
    for a legal waiver alone, and the gate's own for job opportunities sent, never for that sign-up beside it."""
    said = button.get("text") or ""
    about = _gate_about(button, data)
    if _SENDS_TOO.search(said) or _never_for_them(f"{said} {about}", only=_AGREEMENT_KINDS) \
            or _never_for_them(str(button.get("lead_words") or ""), only=_AGREEMENT_KINDS) \
            or _never_for_them(text or "", only=GATE_PAGE) \
            or _never_for_them(text if own is None else own, only=GATE_OWN):
        return False
    return bool(_TERMS.search(said) or _TERMS.search(about))


def _gate_about(button: dict[str, Any], data: dict[str, Any]) -> str:
    """What a gate's page says it is: the headings of the button's own frame (or the page's), the page's title, and the
    bold title right above a bare accept (formjs's `lead`: Dutch Bros' "Applicant Privacy Notice", live Dec 14)."""
    framed = data.get("frame_headings")
    frame = re.match(r"f\d+-", str(button.get("id") or ""))
    own = framed.get(frame.group(0) if frame else "") if isinstance(framed, dict) else None
    return " ".join([*(own if own is not None else data.get("headings") or []), str(data.get("title") or ""),
                     str(button.get("lead") or "")])


# A page whose way on is an application's attestation that its information is true, named so in its headings or title
# (Clark County School District's Taleo "Statement of Truth", live run 145, its ways on "I Accept" and "I Decline"); its
# bare accept
_ATTESTATION_PAGE = re.compile(r"\bstatement of truth\b|\b(?:applicant|application)(?:'s)? (?:certification|"
                               r"attestation|affirmation|statement)\b|\bcertification of (?:truth|accuracy)\b", re.I)
_BARE_ACCEPT = re.compile(r"^(?:i )?(?:accept|agree)$", re.I)
# How much of a gate's page is read (Applier's page_text): a page cut off there may say more past it, so an attestation
# gate's is the person's
GATE_WORDS = 40000
# The page is read whole, as an allowlist (the third review of fix-accept-gates): every sentence on it, in any voice, is
# one of the shapes an attestation says (_ATTESTATION_SHAPES), or the page's own furniture (_gate_furniture), or the
# page is the person's. Each shape is whole, its lists of words its own
_TRUE = r"(?:true|correct|complete|accurate)"
_SAID_IN = (r"(?:information|answers?|statements?|responses?|documentation|documents)")
_APPLICATION = r"(?:this|my|the) (?:(?:online|employment) )*application"
_UNTRUE = r"(?:false|misleading|incomplete|untrue|inaccurate|fraudulent)"
_MISSTATED = r"(?:statements?|information|answers?|misrepresentations?|omissions?(?: of (?:material )?fact)?)"
_COSTS = (r"(?:my )?(?:immediate )?(?:removal from consideration(?: for employment)?|disqualification(?: from "
          r"(?:consideration|employment))?|dismissal(?: from employment)?|termination(?: of (?:my )?employment)?|"
          r"rejection of (?:my|this|the) application|withdrawal of (?:any|an|the) (?:job |employment )?offer(?: of "
          r"employment)?|discharge)")
_NAMED = r"(?:(?!\b(?:I|and|or|but)\b)[\w ])"  # (a law's or a body's name: no clause of its own)
_ATTESTATION_SHAPES = (
    # the information certified true ("Each time that I save this online application, I am certifying that the
    # information, statements, and documentation submitted on or in conjunction with this employment application are
    # true, correct, complete, and accurate as of the date and time this online application is saved"): only further
    # words of truth, "as of ...", "to the best of my knowledge" after it
    re.compile(r"(?:(?:each time|whenever|when) (?:that )?I (?:save|submit|update|change) (?:this|my) (?:online )?"
               r"application, |by (?:pressing|clicking|selecting) (?:I )?accept(?:ing)?, )?I (?:hereby )?(?:certify|"
               r"attest|affirm|declare|confirm) that (?:all )?(?:the )?" + _SAID_IN + r"(?:,? (?:and |or )?"
               + _SAID_IN + r")*(?: (?:submitted|given|provided|contained|included))?(?: (?:on|in|with)(?: or in)?"
               r"(?: conjunction with)? " + _APPLICATION + r")? (?:is|are) " + _TRUE + r"(?:,? (?:and )?" + _TRUE
               + r")*(?: as of the date and time " + _APPLICATION + r" is (?:saved|submitted))?(?:,? to the best of my "
               r"knowledge(?: and belief)?)?", re.I),
    # what a false statement costs ("I acknowledge and understand that any false, misleading, or incomplete statement,
    # misrepresentation, or omission of fact made in conjunction with this employment application shall result in my
    # immediate removal from consideration for employment or my dismissal"): only what it costs the application
    re.compile(r"I (?:acknowledge|understand)(?: and (?:acknowledge|understand))? that (?:any )?" + _UNTRUE + r"(?:,? "
               r"(?:or |and )?" + _UNTRUE + r")* " + _MISSTATED + r"(?:,? (?:or |and )?" + _MISSTATED + r")*"
               r"(?:(?: made)? (?:in conjunction with|on|in) " + _APPLICATION + r")? (?:shall|will|may|can) "
               r"(?:result in|be (?:cause|grounds) for|lead to) " + _COSTS + r"(?:,? (?:or|and(?:/or)?) " + _COSTS
               + r")*", re.I),
    # a duty before employment begins, in these words alone ("I acknowledge and understand that before any employment
    # contract becomes effective, I must personally comply with the Immigration Reform Act of 1986 and I must possess
    # and produce any required license from the Nevada Department of Education")
    re.compile(r"I (?:acknowledge|understand)(?: and (?:acknowledge|understand))? that (?:before|prior to) (?:any |an |"
               r"my |the )?employment (?:contract|agreement|offer)s? (?:becomes?|is|are) "
               r"(?:effective|signed|made|final),? (?:I must (?:personally )?(?:{duty})(?:,? and )?)+".format(duty=(
                   r"comply with (?:the )?" + _NAMED + r"*?\b(?:Act|Law|laws|requirements|regulations)(?: of \d{4})?|"
                   r"(?:possess|hold|obtain)(?: and (?:produce|present|provide))? (?:any |all |the )?required "
                   r"(?:licen[cs]es?|certificat\w+|credentials?)(?: (?:from|issued by) (?:the )?" + _NAMED + r"+)?")),
               re.I),
    # the background check that comes with applying, consented to, with no more than the information's verification
    re.compile(r"I (?:hereby )?(?:consent to|authori[sz]e) (?:a |the )?background (?:check|screening|investigation)"
               r"(?: and (?:the )?verification of (?:my |the )?(?:information|answers|application|statements)"
               r"(?: (?:given|provided|in " + _APPLICATION + r"))?)?", re.I),
    # the notice of what declining does, in these words alone ("Notice - If you decline to make this certification and
    # acknowledgement, you will not be allowed to edit any of your application information. You will be immediately
    # logged out of the system and sent back to the login screen. You must make this certification and acknowledgment
    # each time you make changes this online application.")
    re.compile(r"(?:notice\s*[-:–]\s*)?if you decline to make this certification(?: and acknowledge?ment)?, you "
               r"will (?:not be (?:allowed|able) to edit any of your application information|be (?:immediately )?"
               r"(?:logged|signed) out(?: of the system)?)|"
               r"you will be (?:immediately )?(?:logged|signed) out(?: of the system)?(?: and (?:sent|returned) "
               r"(?:back )?to the (?:login|sign[- ]in) (?:screen|page))?|"
               r"you must make this certification(?: and acknowledge?ment)? each time you (?:make changes(?: to)?|save|"
               r"update|change) (?:this|your) (?:online )?application", re.I),
)
# The page's own furniture, which says nothing in the person's name, by name alone (the fourth review of
# fix-accept-gates: no rule of a few words, which let "Unpaid training period." through): its skip links and sign-in
# line, its language picker, its navigation and its links' titles, its note to upload the documents a posting asks for,
# a browser's cookies warning (Taleo's, Clark County School District's page, run 145, which holds the titles and the
# warning out of sight: Browser.gate_read)
_NAVIGATION = re.compile(r"\b(?:welcome|sign in|sign out|log ?in|log ?out|job search|printable format|my jobpage|"
                         r"select a language|english|spanish|español|french|français)\b", re.I)
_FURNITURE = re.compile(r"(?:go|skip) to (?:the )?main content(?: section)?|(?:beginning|end) of the main content "
                        r"section|you are not signed in|"
                        # (its links' titles, as Taleo writes them)
                        r"log in to the system|go to the section job search|view a printable version of the "
                        r"(?:privacy agreement|statement of truth|page)|"
                        r"note\s*:\s*it'?s very important that (?:during the application process )?you upload all "
                        r"required documents(?: as per the job description)?(?: \(e\.g\.(?P<named>[^()]*)\))?|"
                        r"the action cannot be completed|cookies are not enabled on your browser|please enable cookies "
                        r"in your browser preferences and refresh your browser to continue", re.I)
# the documents the note names ("high school diploma/college degree, CPR/AED certification, DMV report, typing
# certificate, teaching license, etc."), each a document and no more
_DOCUMENT = re.compile(r"(?:(?:an?|the|your) )?(?:[\w/'-]+ ){0,4}(?:diplomas?|degrees?|certifications?|certificates?|"
                       r"licen[cs]es?|reports?|transcripts?|cards?|resumes?|records?)(?:/[\w' -]+)?|etc\.?", re.I)
# Words that commit someone to something: never in a line the page's furniture is taken for
_COMMITS = re.compile(r"\b(?:agree\w*|accept\w*|consent\w*|authori[sz]\w*|certif\w*|attest\w*|acknowledg\w*|waiv\w*|"
                      r"releas\w*|commit\w*|bound|bind\w*|oblig\w*|pay\w*|fees?|serv(?:e|ed|es|ing|ice)|undertak\w*|"
                      r"requir\w*|must|shall|will|polygraph\w*|drug\w*|constitut\w*|signature|"
                      r"sign(?:s|ed|ing)?\b(?! in\b| out\b))\b", re.I)
# and a label or a heading that names more words than the page shows ("Additional terms", "Read the full statement",
# "Employee Handbook and Code of Conduct"): never furniture
_NAMES_MORE = re.compile(r"\b(?:terms|conditions|agreements?|polic(?:y|ies)|statements?|handbook|code of conduct|"
                         r"read (?:more|the full)|additional|details|view|more)\b", re.I)
# A heading or title that is the attestation's name, and at most a site's or an employer's beside it ("Statement of
# Truth - Example School District")
_PAGE_NAME = re.compile(r"(?:(?P<before>[^.:|–-]{1,60}?)\s*[-:|–]\s*)?(?:statement of truth|"
                        r"(?:applicant|application)(?:'s)? (?:certification|attestation|affirmation|statement)|"
                        r"certification of (?:truth|accuracy))(?:\s*[-:|–]\s*(?P<after>[^.:|–-]{1,60}))?",
                        re.I)
_ENDED = re.compile(r"[.!?][\"')\]]*$")
_GOES_ON = re.compile(r"^(?:and|or|to|but|nor)\b", re.I)
# A full stop that ends no sentence: an abbreviation's ("U.S.", "e.g.", "Inc.")
_ABBREVIATION = re.compile(r"(?:^|[\s(])(?:[a-z]\.){1,3}$|\b(?:inc|co|corp|ltd|llc|etc|no|mr|mrs|ms|dr|st|jr|sr|vs|"
                           r"dept)\.$", re.I)
# and what such words say of when employment begins, which agrees to no terms of employment ("before any employment
# contract becomes effective": blanked before the page is read for what's never agreed to); the certifying said as it
# goes on ("I am certifying that ...") read as "I certify"; and the person's information shared with others in any
# voice ("the District may share your information with its partners")
_EMPLOYMENT_BEGINS = re.compile(r"\b(?:before|prior to) (?:any |an |my |the )?employment (?:contract|agreement)s? "
                                r"(?:becomes?|is|are) (?:effective|signed|made|final)\b", re.I)
_CERTIFYING = re.compile(r"\bI am (certify|attest|affirm|confirm)ing\b", re.I)
_SHARED = re.compile(r"\bshar\w*\b[^.]{0,40}\b(?:information|data|details)\b[^.]{0,40}\b(?:partners?|third[- ]"
                     r"part\w*|affiliat\w*|vendors?|others)\b", re.I)


def _plain_label(label: str) -> bool:
    """A button's or link's label that's the page's furniture: the gate's own bare accept or decline, or the page's
    navigation by name (_NAVIGATION: "Job Search", "Printable Format"), and no other (the fifth review of
    fix-accept-gates)."""
    return bool(re.fullmatch(r"(?:i )?(?:accept|agree|decline|disagree)", label, re.I)
                or not _NAVIGATION.sub(" ", label).strip(" |·-–"))


def _gate_furniture(said: str, labels: set[str], named: set[str]) -> bool:
    """Is this line or sentence of a gate's page its furniture, which says nothing in the person's name? Its heading or
    title when that's the attestation's name, and at most a site's beside it (_PAGE_NAME); its own plain button and
    link labels and its navigation by name, alone or side by side ("I Accept I Decline", "Sign In Job Search":
    _plain_label, _NAVIGATION); or its known furniture by name (_FURNITURE), the note's documents each a document
    (_DOCUMENT)."""
    bare = said.strip(" |·-–").rstrip(".!?:")
    if not bare:
        return True
    if bare in named and (page := _PAGE_NAME.fullmatch(bare)):
        beside = " ".join(v for v in (page["before"], page["after"]) if v)
        return len(beside.split()) <= 6 and not _COMMITS.search(beside) and not _NAMES_MORE.search(beside)
    rest = bare
    for label in sorted(labels, key=len, reverse=True):
        if label in rest and _plain_label(label):
            rest = rest.replace(label, " ")
    if not _NAVIGATION.sub(" ", rest).strip(" |·-–"):
        return True
    if not (known := _FURNITURE.fullmatch(bare)):
        return False
    documents = [d.strip() for d in (known["named"] or "").split(",") if d.strip()]
    return all(_DOCUMENT.fullmatch(d) and not _COMMITS.search(re.sub(r"\bcertificat\w*", " ", d)) for d in documents)


def _gate_sentences(text: str, labels: set[str], named: set[str]) -> list[str]:
    """A gate page's words as its sentences, its furniture left out (_gate_furniture). Lines are joined first: one that
    hasn't ended its sentence (no full stop) goes on in the next, one that opens a list (":") in its items until one
    ends, and one that begins in lowercase or with "and", "or", "to", "but", "nor" goes on from the one before; a
    table's cells are lines of their own. A sentence never ends at an abbreviation's full stop ("U.S.", "e.g.")."""
    entries: list[list[Any]] = []  # [words, still open, furniture]
    for raw in re.split(r"[\n\t]", text):
        line = " ".join(raw.split())
        if not line:
            continue
        if entries and (line[:1].islower() or _GOES_ON.match(line) or entries[-1][1]):
            entry = entries[-1]
            entry[0] += " " + line
            entry[1], entry[2] = entry[0].endswith(":") or not _ENDED.search(entry[0]), False
            continue
        furniture = _gate_furniture(line, labels, named)
        # (open: its sentence goes on in the next line; never one ending in the page's furniture, "... | Sign In")
        last = re.split(r"(?<=[.!?])\s+", line)[-1]
        entries.append([line, not furniture and (line.endswith(":") or not _ENDED.search(line)
                                                 and not _gate_furniture(last, labels, named)), furniture])
    out: list[str] = []
    for line, _, furniture in entries:
        if furniture:
            continue
        pieces = re.split(r"(?<=[.!?])\s+", line)
        for i, piece in enumerate(pieces):
            if i and _ABBREVIATION.search(pieces[i - 1]):
                out[-1] += " " + piece
            else:
                out.append(piece)
    return [s for s in out if not _gate_furniture(s, labels, named)]


# Where an attestation's gate is agreed to at all: Oracle Taleo's career sections, where the Statement of Truth is a
# standard step (the coordinator's call in the fifth review of fix-accept-gates); on any other host it's the person's
def _on_taleo(url: Any) -> bool:
    host = host_of(str(url or ""))
    return host == "taleo.net" or host.endswith(".taleo.net")


def _attestation_gate(button: dict[str, Any], data: dict[str, Any], text: str, hidden: str | None = "") -> bool:
    """A page whose way on is an application's attestation that its information is true (_ATTESTATION_PAGE: a
    "Statement of Truth"), which settings.accept_notices accepts for the person as CLAUDE.md's attestation: its bare
    "I Accept" (never one that names more, or sends); every sentence on the page, in any voice, one of the shapes it
    knows, whole (_ATTESTATION_SHAPES: the information certified true, what a false statement costs, a duty before
    employment, the background check's consent, the notice of what declining does) or the page's furniture, one of
    them certifying; and, as a second guard, nowhere in its words what's never agreed to for the person (_attests_more,
    a legal waiver, arbitration, the terms of employment) nor their information shared (_SHARED). A page cut off at
    GATE_WORDS is the person's; so is one that holds words the person can see or open but its drawn text doesn't
    (`hidden`: Browser.gate_read's, a collapsed "Additional terms", a read-only box, a shadow root) but its furniture
    or the same shapes, as terms there would be agreed to unread, and one that couldn't be read whole (`hidden` None:
    it fails closed). Only on Oracle Taleo's hosts (_on_taleo). The reviews of fix-accept-gates."""
    said = final_text(button.get("text") or "")
    about = _gate_about(button, data)
    if hidden is None or not _on_taleo(data.get("url")) or not _BARE_ACCEPT.match(said) \
            or not _ATTESTATION_PAGE.search(about) or _never_for_them(f"{said} {about}", only=_AGREEMENT_KINDS) \
            or len(text or "") >= GATE_WORDS or len(hidden) >= GATE_WORDS:
        return False
    labels = {" ".join(str(a.get("text") or "").split()) for a in data.get("actions") or []} - {""}
    named = {" ".join(str(h).split()) for h in [*(data.get("headings") or []), data.get("title") or ""]} - {""}
    if any(not any(rx.fullmatch(s.rstrip(".!? ")) for rx in _ATTESTATION_SHAPES)
           for s in _gate_sentences(_CERTIFYING.sub(r"I \1", hidden or ""), labels, named)):
        return False
    words = _CERTIFYING.sub(r"I \1", text or "")
    page = _EMPLOYMENT_BEGINS.sub(" ", words)
    if _attests_more(page) or _never_for_them(page, only=ANYWHERE | {"at-will"}) or _SHARED.search(page):
        return False
    certified = False
    for sentence in _gate_sentences(words, labels, named):
        said = sentence.rstrip(".!? ")
        match = next((m for rx in _ATTESTATION_SHAPES if (m := rx.fullmatch(said))), None)
        if match is None:
            return False
        certified = certified or match.re is _ATTESTATION_SHAPES[0]
    return certified


def _agreement_button(data: dict[str, Any]) -> dict[str, Any] | None:
    """A page's button that agrees to something ("I Acknowledge the Privacy Notice", "I Accept"). Never a cookie
    banner's (their own rule): what else it agrees to is _terms_gate's to read, the page's first such button."""
    return next((a for a in data.get("actions") or [] if _AGREEMENT.search(a["text"].strip())
                 and not a.get("cookie") and not _never_for_them(a["text"], only={"cookies"})
                 and not a.get("disabled")),
                None)


# ---------------------------------- helpers: the kept queue, a tailored resume
def _pressed_before(job: dict[str, Any]) -> bool:
    """Was Submit pressed for this job with no confirmation showing? submit_application keeps
    a record of each press in the job's folder, so this outlasts a restart of the desk."""
    if not job.get("folder"):
        return False
    try:
        record = json.loads((Path(job["folder"]) / "submission.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and not record.get("confirmed")


def _read_queue() -> dict[str, Any] | None:
    """The queue the desk kept (QUEUE_FILE), as {"paused": bool, "jobs": [{"id": int, ...}], "since": when it began
    being kept}; None when there's none. One that won't read (cut short, changed by hand) is said in the log, without
    its words, and the desk starts without it."""
    path = queue_path()
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(kept, dict) or not isinstance(kept.get("jobs"), list):
            raise ValueError("not a kept queue")
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("the desk's kept queue (%s) wouldn't read, so it starts without it",
                                            QUEUE_FILE)
        return None
    jobs = [e for e in kept["jobs"] if isinstance(e, dict) and type(e.get("id")) is int]
    since = kept.get("since")
    if not isinstance(since, (int, float)) or isinstance(since, bool) or since > time.time():
        since = mtime  # (a queue kept without it: as old as its file)
    return {"paused": kept.get("paused") is True, "restart_hold": kept.get("restart_hold") is True,
            "paused_by_you": kept.get("paused_by_you") is True, "jobs": jobs,
            "since": float(since)}


def _texts(value: Any, skip: tuple[str, ...] = ()) -> set[str]:
    """Every text in an answer or the profile (one of a list's, a dict's values, but those under the keys in `skip`),
    for _history_hidden."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        value = [v for k, v in value.items() if k not in skip]
    if isinstance(value, (list, tuple, set)):
        return {t for v in value for t in _texts(v, skip)}
    return set()


# The desk's own words for what went into a box (_went_value's), and a choice's: never hidden from a line's reason
_DESK_WORDS = {"ticked", "not ticked", "checked", "unchecked", "selected", "yes", "no", "true", "false", "none",
               "(set)", "uploaded", "(unconfirmed)"}


def _persons_hands(run: Run) -> bool:
    """Has the person done anything in this job's tab, as far as the desk can tell: Carry on, boxes changed by hand,
    or what its stop waited on there (or a change in a paused tab the desk didn't make)?"""
    return (run.hands_on or bool(run.went_in.over.hand) or run.tab_touched
            or run.status == "needs_you" and run.active_at > run.paused_at)


def tailored_ready(job: dict[str, Any]) -> bool:
    """A resume written for this job is in its folder, and not a draft that came out too long."""
    folder = Path(job["folder"]) if job.get("folder") else None
    # only the resume's marker holds the job: a cover letter that came out long doesn't
    too_long = folder and any(p.stem.lower().endswith("resume") for p in folder.glob("*.too-long"))
    return bool(tailored_document(job, "resume")) and not too_long


# ---------------------------------- helpers: sign-in pages, security questions
_CONTACT_FIELD = re.compile(r"^((first|last|full|given|family|legal) )?name$|^e ?mail( address)?$|^(mobile |"
                            r"cell )?phone( number)?$|^(zip|postal)( code)?$")


def _sign_up_box(data: dict[str, Any], submits: list[dict[str, Any]]) -> bool:
    """A box taking only a name and email (a phone, a ZIP) whose one button is an "Apply": the
    way into an application that sends them on first (the State of Arizona's "Apply Now"), not
    a filled application. An application asks for more, a resume at least."""
    fields = data.get("fields") or []
    return (0 < len(fields) <= 4 and len(submits) == 1 and bool(_ENTRY.match(final_text(submits[0]["text"])))
            and all(f.get("kind") != "file" and _CONTACT_FIELD.match(norm(clean_label(f.get("label") or "")))
                    for f in fields))


def _wants_verification(run: Run, data: dict[str, Any], text: str, sign_ins: dict[str, int]) -> bool:
    """A sign-in page refusing for want of the account's verification, with one password box and the page's words
    of verifying: the account the desk just made (Banner Health's "An email has been sent to you. Please verify
    your account"), or made on an earlier pass with the page still saying it emailed the link (a Resume before the
    link was opened), or an account from before whose refusal is in the page's own alerts ("Verify your account
    before you sign in", Vanguard's). Judged at the lap's look and again as a refusal stands (0.3.178 to 0.3.180)."""
    alerts = " ".join(data.get("errors") or [])
    return bool((sign_ins.get("made") or _VERIFY_FIRST.search(alerts)
                 or run.accounts_tried and _VERIFY_SENT.search(alerts))
                and _VERIFY_EMAIL.search(" ".join([alerts, text[:3000]]))
                and sum(f.get("kind") == "password" and not _code_box(f) for f in data.get("fields") or []) == 1)


def _forgot_action(actions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A sign-in page's way to a password reset ("Forgot your password?")."""
    return next((a for a in actions
                 if not a.get("disabled") and not a.get("cookie") and _FORGOT.search(a["text"])), None)


def _account_way(actions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A sign-in page's way to a new account, a link or plain button. A Create Account form's own
    button sends that form (it creates the account), so it's never it: a form's submit, or a button
    in a form with two password boxes (Workday's, a div)."""
    return next((a for a in actions if not a.get("disabled") and _CREATE_ACCOUNT.match(a["text"].strip())
                 and not a.get("form_submit") and not a.get("account_form")), None)


def _user_name_box(field: dict[str, Any]) -> bool:
    """A box for a user name, not the email (Taleo's "User Name"): the desk puts the email in it."""
    label = field.get("label") or ""
    return bool(_USER_NAME.search(label)) and not re.search(r"e-?mail", label, re.I)


def _shows_address(text: str, address: str) -> bool:
    """Does the page show the profile email, whole ("Signing in as <email>"; never inside a longer address)?"""
    return bool(address) and re.search(r"(?<![\w.+-])" + re.escape(address) + r"(?![\w-]|\.\w)", text, re.I) is not None


def _security_asked(data: dict[str, Any]) -> bool:
    """Security questions on a form, the person's: boxes for them, or a heading that says so (BrassRing's "Security
    questions", run 67: its question a list the form reader doesn't see, the review of 0.3.154). The account's own
    form's (_account_view): a widget's frame around it asking one of its own is never the account's to wait on."""
    headings = _account_headings(data)
    return bool(_security_boxes(_account_view(data)["fields"], headings)) or any(
        _SECURITY_QUESTION.search(h or "") for h in headings)


def _account_headings(data: dict[str, Any]) -> list[str]:
    """The headings of the account's own place (_account_view's frames, by frame_headings), or the page's all where
    the look doesn't say each frame's."""
    framed = data.get("frame_headings")
    if not isinstance(framed, dict) or not framed:
        return list(data.get("headings") or [])
    places = _password_place(data)[1] or {""}
    return [h for prefix, hs in framed.items() if prefix in places for h in hs or []]


def _security_boxes(fields: list[dict[str, Any]], headings: list[str] | None = None) -> list[dict[str, Any]]:
    """A Create Account form's security questions and their answer boxes (a plain "Answer"
    beside them too): the person's to choose and answer, never made up. Named so by a box, or by the
    form's heading (BrassRing's "Security questions" over "Question 1" and "Question 1 Answer", run 67)."""
    if not any(_SECURITY_QUESTION.search(f.get("label") or "") for f in fields) and not any(
            _SECURITY_QUESTION.search(h or "") for h in headings or []):
        return []
    return [f for f in fields if f.get("kind") not in ("password", "checkbox", "file")
            and re.search(r"\bquestions?\b|\banswers?\b|\bhint\b", f.get("label") or "", re.I)]


def _account_card_boxes(fields: list[dict[str, Any]], headings: list[str] | None = None) -> list[dict[str, Any]]:
    """An account form's security questions the desk can put to the person on its card: its boxes for them, where
    there's a question to choose or write as well as an answer to give (a heading over an answer box alone means a
    question the desk can't read: those stay in the browser), each told apart from the others on the card (by
    placed_key: two "Question" boxes under one heading can't be). Empty when there's nothing to ask."""
    boxes = _security_boxes(fields, headings)
    asks = [f for f in boxes if re.search(r"\bquestions?\b", f.get("label") or "", re.I)
            and not re.search(r"\banswers?\b", f.get("label") or "", re.I)]
    answers = [f for f in boxes if f not in asks]
    # (nor two rows of the same labels: what tells them apart is what's typed beside them, an answer maybe)
    if len({placed_key(f) for f in boxes}) < len(boxes) or any(f.get("twin") for f in boxes):
        return []
    # (an answer for each question: one the label patterns miss, "Your response", leaves the form to the browser)
    return boxes if asks and len(answers) >= len(asks) else []


def _security_answered(data: dict[str, Any]) -> bool:
    """An account form's security questions all hold the person's answers, as the desk put them in from its card: each
    box marked and filled (read back "(set)": Browser._keep_secret). Told from the form as it is, never from what was
    done before: a form drawn again since has them empty, and isn't pressed (the review of the card). The account's own
    form's (_account_view), as _security_asked reads it."""
    fields = _account_view(data)["fields"]
    boxes = _account_card_boxes(fields, _account_headings(data))
    # (and nothing under its security questions' heading left empty: a box the label patterns miss)
    left = [f for f in fields if f not in boxes and f.get("kind") not in (
                "password", "checkbox", "checkbox_group", "radio", "radio_group", "file") and not _page_chrome(f)
            and _SECURITY_QUESTION.search(f.get("section") or "") and is_empty_value(f.get("value"))]
    return bool(boxes) and all(f.get("value") == "(set)" for f in boxes) and not left


def _captcha_on(data: dict[str, Any]) -> bool:
    """A CAPTCHA on the page, always the person's: a check's own frame (reCAPTCHA's, hCaptcha's), its
    pictures over the page, or a picture code's box (BrassRing's password reset, live, Oct 2026)."""
    return bool(data.get("captcha") or data.get("challenge")) or any(
        f.get("kind") in ("text", "number") and _PICTURE_CODE.search(f.get("label") or "")
        for f in data.get("fields") or [])


def _email_first_account(data: dict[str, Any]) -> bool:
    """A Create Account that asks for the email before any password (BrassRing's "Let's Get Started",
    live, Oct 2026: an email box and Continue, which emails a passcode to it): an email box, and no
    other but a picture code's."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled") and not f.get("aside")]
    emails = [f for f in fields
              if f.get("kind") in ("text", "email") and re.search(r"e-?mail", f.get("label") or "", re.I)]
    headings = " ".join(data.get("headings") or [])
    return (bool(emails) and all(f in emails or _PICTURE_CODE.search(f.get("label") or "") for f in fields)
            and bool(re.search(r"\baccount\b", headings, re.I)) and not _NOT_TERMS.search(headings))


# ---------------------------------------------------- helpers: waiting on mail
def _mail_from(run: Run) -> float:
    """When a job's emailed code or link may have been sent: as its step that may email began on the way to its pause
    (_take_inbox), but never more than LOOK_BACK before its pause (as on its own); else as it paused."""
    if 0 < run.inbox_since <= run.paused_at:
        return max(run.inbox_since, run.paused_at - mailbox.LOOK_BACK)
    return run.paused_at


def _code_mark(code: str) -> int:
    """An emailed code as Run.desk_code keeps it: its letters and digits alone, in any case, hashed."""
    return hash(re.sub(r"[^0-9A-Za-z]", "", code).upper())


def _mail_waited(run: Run) -> float:
    """How long a job has waited on its email, but for the time its looks in the inbox were held off."""
    now = time.time()
    return now - run.paused_at - run.mail_held - (now - run.mail_held_at if run.mail_held_at else 0.0)


def _email_step(data: dict[str, Any]) -> bool:
    """A step that asks for the email alone (with its ticks): what's pressed on it may email a code there (Oracle
    Recruiting's "email to start the application", whose Next emails one)."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled") and not f.get("aside")
              and f.get("kind") not in ("checkbox", "radio", "radio_group", "checkbox_group")]
    return (len(fields) == 1 and fields[0].get("kind") in ("text", "email")
            and re.search(r"e-?mail", fields[0].get("label") or "", re.I) is not None)


def _email_gate(data: dict[str, Any], button: dict[str, Any]) -> bool:
    """Is this the email a site asks for before its application, with a Submit that sends that alone (KPMG's)? By the
    box's own words, that it's to apply and is the account's (autofill.opens_with_email), never by what is on the page:
    an application's last step may hold an email box and its Submit and nothing more (the review of 0.4.87). Nothing
    else is asked there, and the button is the box's own and names no application."""
    asked = [f for f in data.get("fields") or [] if not f.get("aside") and not f.get("disabled")]
    return (len(asked) == 1 and opens_with_email(str(asked[0].get("label") or ""))
            and asked[0].get("form") == button.get("form") and _frame_of(asked[0]) == _frame_of(button)
            and not re.search(r"\bapplication\b", str(button.get("text") or ""), re.I))


def _oracle_email_step(data: dict[str, Any]) -> bool:
    """Oracle Recruiting's own email step, by its address (<job>/apply/email), with an email box on it: whatever else is
    there (Fry's help widget adds a search box, so _email_step doesn't know it). Its Next emails a code, and on some
    computers says "Something went wrong. Try again later." a few seconds after the press."""
    url = str(data.get("url") or "")
    return (detect_ats(url) == "oracle_hcm" and urlparse(url).path.rstrip("/").endswith("/apply/email")
            and any(f.get("kind") in ("text", "email") and re.search(r"e-?mail", f.get("label") or "", re.I)
                    for f in data.get("fields") or []))


def _no_answer_says(error: str, host: str, pressed: bool) -> str:
    """A job's page that never opened because nothing answered, in the person's words: which site, or their own
    connection where the browser says it had none. Never why the site didn't answer: it isn't known. Where Submit was
    `pressed` for the job before, it may have gone in: said first, and never "nothing was sent"."""
    before = ("Submit was pressed for this job before and no confirmation showed, so it may have gone through: check "
              "your email or the site first. ") if pressed else ""
    unsent = "" if pressed else " Nothing was sent."
    if re.search(r"INTERNET_DISCONNECTED|NETWORK_CHANGED", error):
        return (f"{before}Your computer's internet connection dropped, so the job's page didn't open.{unsent} Check "
                "the connection, then press Try again.")
    return f"{before}{host or 'The site'} didn't answer, so the job's page didn't open.{unsent} Press Try again later."


def _box_labels(data: dict[str, Any]) -> set[str]:
    """A page's boxes by their labels, numbers left out (a ticking counter is the same box)."""
    return {re.sub(r"\d+", "#", norm(str(f.get("label") or ""))) for f in data.get("fields") or []}


def _not_successfactors(data: dict[str, Any]) -> bool:
    """Is the job system of a page, or of the frame holding its password boxes, known, and neither SuccessFactors?
    A company's own address says nothing of which it is."""
    urls = data.get("frame_urls") or {}
    frames = {m.group(1) if (m := re.match(r"(f\d+-)", str(f.get("id") or ""))) else ""
              for f in data.get("fields") or [] if f.get("kind") == "password"}
    systems = {detect_ats(url) for url in [data.get("url"), *(urls.get(prefix) for prefix in frames)] if url}
    return "successfactors" not in systems and bool(systems - {"company_site"})


def _may_email(run: Run, data: dict[str, Any], kind: str, view: str | None, finish: dict[str, Any] | None) -> bool:
    """A step that may email the person, or waits on an email: a sign-in (a site may email a code for one), making an
    account, a password reset, a verification, an emailed code, or a step asking for the email alone. Jobs filled at
    once take these one at a time (Applier._take_inbox)."""
    return (kind in ("sign_in", "email_code") or view is not None or finish is not None or run.resetting
            or run.verifying or bool(run.account_page) or _account_step(data) or _email_first_account(data)
            or kind == "form" and (_email_step(data) or _oracle_email_step(data)))  # (never a posting's job alerts box)


# ----------------------------------- helpers: saved passwords and their places
# A posting page's own boxes, never an application's: Phenom's "Save Job" ticks (a bare "Save" beside Apply Now, and
# "Save <a job> to job cart" beside each similar one) and its chatbot's box
_PAGE_WIDGET = re.compile(r"^saved?(?: (?:this )?job)?$|^save\b.{0,150}\bto job cart$|\bchat ?bot\b", re.I)


def _application_like(data: dict[str, Any]) -> bool:
    """Does a page hold an application's boxes: three or more, or one an application asks for?
    Not a sign-up's beside a posting (a talent community's email and consent, which the form
    reader marks aside) nor the posting page's own ("Save Job", a chatbot's box)."""
    fields = [f for f in data.get("fields") or []
              if not f.get("aside") and not _PAGE_WIDGET.search(clean_label(f.get("label") or ""))]
    return len(fields) >= 3 or sum(bool(_APPLICATION_FIELD.search(f.get("label") or "")) for f in fields) >= 1


def _own_boxes(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The page's own boxes, each with its label: never a sign-up's beside a posting (the form reader's aside), nor the
    posting page's own ("Save Job", a chatbot's box)."""
    return [(norm(clean_label(f.get("label") or "")), f) for f in data.get("fields") or []
            if not f.get("aside") and not f.get("disabled")
            and not _PAGE_WIDGET.search(clean_label(f.get("label") or ""))]


def _ways_on(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The page's ways on (Next, Continue, Start), each with its words, greyed or not: never a send, a progress bar's
    own entry, nor a button of the site's navigation or its cookie banner."""
    return [(norm(final_text(a["text"])), a) for a in data.get("actions") or []
            if _STEP.match(final_text(a["text"]))
            and not any(a.get(k) for k in ("is_submit", "step_tab", "site_nav", "cookie"))]


def _as_it_was(data: dict[str, Any]) -> tuple[str, Counter[str], Counter[str]]:
    """What Run.before_apply keeps of a posting: its address, its own boxes and its ways on, by their words."""
    return (_bare(str(data.get("url") or "")), Counter(words for words, _ in _own_boxes(data)),
            Counter(words for words, _ in _ways_on(data)))


def _to_the_boxes(a: dict[str, Any], data: dict[str, Any]) -> bool:
    """Does this link only scroll to the form that holds the page's own boxes, every one ("Apply Now" over a short
    form)? Not one to a form of words, a Start, a tick or a search, where another box is a sign-up's elsewhere."""
    own = _own_boxes(data)
    return "to_form" in a and bool(own) and all((_frame_of(f), f.get("form")) == (_frame_of(a), a["to_form"])
                                                for _, f in own)


def _past_apply(here: str, at: str) -> str | None:
    """How far this address is on from a posting's: "" at the posting's own, "/apply" and what follows where it went on
    to that (Oracle's <job>/apply/email), None for any other page (a posting under the one with the list of jobs)."""
    on = here.removeprefix(at.rstrip("/")) if here.startswith(at.rstrip("/")) else None
    return "" if here == at else on if on is not None and re.match(r"/apply(?:/|$)", on) else None


def _drawn_by_apply(run: Run, data: dict[str, Any]) -> bool:
    """Has this posting drawn the application's first step since the desk pressed its way in (Oracle's email page, drawn
    under its Apply Now a moment after: issue #112, note 33)? Its address went on to a step under the posting's own
    /apply (Oracle's <job>/apply/email), and there's a box it didn't have then, whatever it's called, and with it, in
    the same form (or both in none), a way on it didn't have (a Next, a Continue). Never a box alone: a posting draws
    its own late too (a job alerts box, a search, "Was this page helpful?" with a Submit), maybe beside a carousel's
    Next that was there before. Nor anything drawn at the posting's own address, or at a page <job>/apply with an Apply
    of its own, a way on with it or not: it may be a sign-up ("Not ready to apply? Leave your email" with a Continue),
    so the person looks (the review of 0.4.81, Dec 23)."""
    if run.before_apply is None:
        return False
    at, boxes, ways = run.before_apply
    if not re.match(r"/apply/[^/]", _past_apply(_bare(str(data.get("url") or "")), at) or ""):
        return False

    def drawn(items: list[tuple[str, dict[str, Any]]], had: Counter[str]) -> set[tuple[str, Any]]:
        """Where (the frame and the form) the page has more of something than it had."""
        now = Counter(words for words, _ in items)
        return {(_frame_of(i), i.get("form")) for words, i in items if now[words] > had[words]}

    return bool(drawn(_own_boxes(data), boxes) & drawn(_ways_on(data), ways))


FEW_BOXES = 3  # boxes of its own, at the most, on a page a way in still on it says is the posting (_way_in_left)


def _way_in_left(data: dict[str, Any]) -> str:
    """The words of a way into an application still on a page taken for its review page, where the page has a few boxes
    of its own or none: likely the posting, a sign-up's or a friend's email form on it taken for the application (eight
    employers of the nightly of Dec 23). Never its Submit itself, a link that only scrolls to the form, nor a one-page
    form with the posting's Apply left above it (Axon's, Marketech's: 10 boxes and more). "" where there's none."""
    ways = [str(a["text"]).strip() for a in data.get("actions") or [] if _way_in(final_text(a["text"]))
            and not any(a.get(k) for k in ("disabled", "is_submit", "same_page", "site_nav"))]
    return ways[0] if ways and len(_own_boxes(data)) <= FEW_BOXES else ""


def _apply_is_the_boxes(data: dict[str, Any]) -> bool:
    """Is the page's one way in the button of the very form that holds its boxes, all of them a sign-up's contact boxes
    (_sign_up_box: an email and an "Apply" that sends it on)? Then there's no posting's Apply beside them to go in by.
    Never a form with another button that sends (one round the whole page, ASP.NET's, a newsletter's box in it)."""
    actions = data.get("actions") or []
    ways = [a for a in actions if _action_in(a) and not a.get("disabled")]
    if not _sign_up_box(data, ways) or ways[0].get("form") is None:
        return False
    place = _frame_of(ways[0]), ways[0]["form"]
    return (all((_frame_of(f), f.get("form")) == place for f in data["fields"])
            and not any(a is not ways[0] and (a.get("is_submit") or a.get("form_submit"))
                        and (_frame_of(a), a.get("form")) == place for a in actions))


# A saved password is typed only into its own system's pages, on that system's own domains (systems.py's
# `password_domains`, shipped code only): never into a page that just mentions one in its address
# (evil.example/myworkdayjobs.com). Taleo's include an employer's own career section that Oracle hosts on the
# employer's address (Kforce's myhiring.kforce.com), named there one by one.
PASSWORD_SITES = {s.key: s.password_domains for s in SYSTEMS if s.password_domains}


def password_for(url: str) -> str | None:
    """The name of the saved password that belongs on this page, if any."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    for ats, domains in PASSWORD_SITES.items():
        if parsed.scheme == "https" and any(host == d or host.endswith("." + d) for d in domains):
            return f"{ats}_password"
    return None


def _frame_of(item: dict[str, Any]) -> str:
    """The frame a box or button is in, by its id's prefix ("f2-"); "" for the page itself."""
    m = re.match(r"f\d+-", str(item.get("id") or ""))
    return m.group(0) if m else ""


def _password_place(data: dict[str, Any]) -> tuple[str | None, set[str]]:
    """The saved password that belongs on this page (its name, as password_for gives it), and where on the page it may
    go: the page itself and each frame whose own address is on that password's system, by their ids' prefix ("" for
    the page). iCIMS draws its sign-in and Create Account in its frame, on its own address, inside an employer's
    careers page (whose own address is iCIMS' or the employer's): that frame is the password's place. A frame from
    anywhere else (an ad, a third party's widget, another job system) never is, nor are its boxes and buttons; nor a
    frame whose address isn't known. The page's own system's password where one is saved for it, else the first
    frame's whose is (iCIMS' frame on a page of a system with none saved); with none saved, the first system's.
    fill_secret checks the frame's own address again as it types (Browser.fill_secret)."""
    urls = {"": str(data.get("url") or "")}
    urls.update({p: str(u or "") for p, u in (data.get("frame_urls") or {}).items() if p})
    systems = [name for u in urls.values() if (name := password_for(u))]  # (the page's first, then its frames')
    secret = next((name for name in systems if _secret(name) is not None), systems[0] if systems else None)
    return secret, {p for p, u in urls.items() if secret is not None and password_for(u) == secret}


def _password_view(data: dict[str, Any]) -> dict[str, Any]:
    """The page as the saved password's own place shows it (_password_place): only the boxes, buttons and dialogs of
    the page and its frames on that password's system. A sign-in's, a reset's or a Create Account's steps are taken
    from it, never from a frame from another site (an employer's "Next" or "Save Job" around iCIMS' frame, a talent
    community widget's terms box and "Sign Up"). A dialog only with buttons, all of them there (one with none to read
    isn't known to be its own: _accept_statement says so)."""
    return _view_of(data, _password_place(data)[1])


def _account_view(data: dict[str, Any]) -> dict[str, Any]:
    """The page as an account's own place shows it: the saved password's (_password_view), or, on a page of no job
    system with a saved password, the page's own boxes and buttons, never a frame's. A Create Account's last step, its
    "Resend" and its security questions (whose answers are the person's, and go only into the job system's own form)
    are taken from it."""
    return _view_of(data, _password_place(data)[1] or {""})


def _view_of(data: dict[str, Any], places: set[str]) -> dict[str, Any]:
    def mine(dialog: dict[str, Any]) -> bool:
        buttons = dialog.get("buttons") or []
        return bool(buttons) and all(_frame_of(b) in places for b in buttons)

    return {**data, "fields": [f for f in data.get("fields") or [] if _frame_of(f) in places],
            "actions": [a for a in data.get("actions") or [] if _frame_of(a) in places],
            "dialogs": [d for d in data.get("dialogs") or [] if mine(d)]}


def _own_frame_first(actions: list[dict[str, Any]], near: dict[str, Any] | None,
                     only: bool = True) -> list[dict[str, Any]]:
    """The buttons of the frame `near` (a box) is in, in the page's order, and only those (`only`; else the rest
    after them); all of them, as they are, with no box to go by. A reset's Send and Save are its own frame's: never a
    button around it on the page that frames it ("Save Job" on an iCIMS page around iCIMS' frame). On a page of one
    frame, its buttons as they were (the order a press went by before)."""
    if near is None:
        return actions
    frame = _frame_of(near)
    own = [a for a in actions if _frame_of(a) == frame]
    return own + ([] if only else [a for a in actions if _frame_of(a) != frame])


def _box_buttons(actions: list[dict[str, Any]], box: dict[str, Any],
                 fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The buttons of a box's own form (formjs' form index), in the page's order; with none there, its frame's where no
    other <form> in that frame holds a box for an email or user name (a script's button outside the form, beside a
    language list or a search box in no form); else none. A reset's Send is never another form's beside it (a job
    alerts sign-up's "Submit")."""
    frame = _own_frame_first(actions, box)
    if box.get("form") is None:
        return frame
    own = [a for a in frame if a.get("form") == box.get("form")]
    others = {f.get("form") for f in fields if _frame_of(f) == _frame_of(box) and f.get("form") is not None
              and f.get("form") != box.get("form") and f.get("kind") in ("text", "email")
              and _NAMES_BOX.search(f.get("label") or "")}
    return own or ([] if others else frame)


# A box for an account's email or user name
_NAMES_BOX = re.compile(r"e-?mail|user ?name|login", re.I)
# A button whose own words name a password reset ("Send reset link", "Reset password", "Send link"): never a Submit,
# Send, Continue or Next alone, which a job alerts sign-up's says too
_NAMES_RESET = re.compile(r"\breset\b|\bpassword\b|\bsend (?:\w+ ){0,2}?link\b", re.I)


def _reset_choice(boxes: list[dict[str, Any]], actions: list[dict[str, Any]]
                  ) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """A reset's email box among several `boxes` (its frame's, no side boxes: a job alerts sign-up's beside it), and
    the button to press for it: the one box whose own group holds a button that names the reset (_NAMES_RESET), one
    the desk may press for an account step (never one that signs the person up). Its group is its <form> (formjs' form
    index), or, for a box in no form, the boxes and buttons in no form. None (the person's) where no box's group holds
    one, or more than one box's does (two boxes in no form, or in one form)."""
    found = []
    for box in boxes:
        group = [a for a in _box_group(actions, box) if _NAMES_RESET.search(final_text(a.get("text") or ""))]
        button = Applier._account_button(group, _RESET_ASK, full=False)
        if button is not None:
            found.append((box, button))
    return found[0] if len(found) == 1 else None


def _box_group(fields: list[dict[str, Any]], box: dict[str, Any]) -> list[dict[str, Any]]:
    """The fields of a box's own group: in its frame and its <form> (formjs' form index), or, for a box in no form,
    those in no form there (Workday's, where nothing is in a form)."""
    return [f for f in fields if _frame_of(f) == _frame_of(box) and f.get("form") == box.get("form")]


def _sign_in_boxes(boxes: list[dict[str, Any]], passwords: list[dict[str, Any]], new_account: bool
                   ) -> list[dict[str, Any]] | None:
    """A sign-in's (or a new account's) email or user-name boxes among `boxes` (its password boxes' frame's, no side
    boxes): with its password box in a <form>, that form's; with it in none, those in none (Workday's, where nothing is
    in a form, as ever; never a job alerts form's box beside it, whose change the typing alone sets off). A sign-in
    with more than one left is the person's (None); a new account's are all filled (Workday's "Retype Email")."""
    if passwords:
        boxes = _box_group(boxes, passwords[0])
        if not new_account and len(boxes) > 1:
            return None
    return boxes


def _sign_in_ways(data: dict[str, Any]) -> list[dict[str, Any]]:
    """A sign-in's (or a Create Account's) ways on ("Forgot your password?", "Sign In"), in the saved password's own
    place (_password_view): its own frame's, by its password box (the whole place's with none), never one that signs
    the person up. Not a link of the page around iCIMS' frame, which is in that place too where it's iCIMS' own."""
    mine = _password_view(data)
    box = next((f for f in mine["fields"] if f.get("kind") == "password" and not _code_box(f)), None)
    return [a for a in _own_frame_first(mine["actions"], box) if not _signs_them_up(a)]


# The systems whose password the desk page lets the person save, by the name it shows
DESK_PASSWORDS = config.DESK_PASSWORDS


def shown_where(standalone: bool) -> str:
    """Where the person sees the password they saved on the desk, said in brackets after those words in the stops that
    ask them to type it by hand (the design's E5): only on a desk run on its own, the one place Settings' Accounts and
    passwords shows a password (inside Claude its Show answers 409, so the words stay as they were)."""
    return " (Settings, Accounts and passwords shows it)" if standalone else ""


def _password_tip(url: str) -> str:
    """At a sign-in the person does by hand: that a password made on the desk would do it
    for them next time, when one can be made for this system and none is saved (the design's E5)."""
    name = password_for(url)
    if name not in DESK_PASSWORDS or _secret(name) is not None:
        return ""
    system = DESK_PASSWORDS[name]
    article = "an" if system[0].lower() in "aeio" else "a"  # an iCIMS, an Infor; a UKG Pro, a Workday
    return (f" Make {article} {system} password in Settings, under Accounts and passwords, and the desk fills these in "
            "for you next time.")


# ------------------------------- helpers: settings, the test identity, secrets
def _quiet_browser() -> bool:
    """settings.quiet_browser: the desk never brings a tab or its window to the front by itself (the person's own
    presses still do). On unless the profile turns it off; a profile that can't be read is not quiet (as before)."""
    try:
        return config.Profile.load().settings.quiet_browser
    except ValueError:
        return False


def _may_manage_accounts() -> bool:
    try:
        return config.Profile.load().settings.may_manage_accounts
    except ValueError:  # a profile with a typo allows nothing
        return False


def _manage_hint() -> str:
    """What a log line about an account made or a reset asked for ends with, until the profile has
    chosen the setting (either way): where to turn it off. Said to someone who chose it, it's noise
    (issue #112, notes 23 and 37)."""
    try:
        chosen = config.Profile.load().settings.manage_accounts_chosen
    except ValueError:  # a profile with a typo has chosen nothing
        chosen = False
    return "" if chosen else " (manage_accounts: false in profile.yaml leaves this to you)"


# The live check's test identity agrees to the notices a person's desk leaves to them (a waiver of rights in
# Freeport-McMoRan's data privacy statement on its Create Account, run 56): the owner's call, Oct 13, for the most to
# fix from. A notice of any of these sorts, never an error's or an existing profile's; and only by an agree button
# (_AGREES): never a Submit, which stays the person's (Insight Enterprises' notice confirms with one)
_TEST_NOTICE = re.compile(r"\b(?:privacy|terms|consent|agreement|notice|statement|policy)\b", re.I)


def _test_identity_agrees(heading: str, said: str, test_identity: bool) -> bool:
    """Whether the live check's test identity agrees to a notice the person's own desk leaves to them: only the
    test identity (config.live_test_identity: never a person's profile), only a notice (_TEST_NOTICE), never a
    dialog about an error, an overwrite, a deletion, a withdrawal or one that sends or applies (by its opening), never
    one that signs up for anything in so many words (CLAUDE.md's rule, test identity or not), and never one about
    cookies by its opening (their own rule: the review of 0.3.208)."""
    opening = said[:300]  # (its heading and first words say what it is; a long statement's later words don't)
    return (test_identity and bool(_TEST_NOTICE.search(said)) and not _NOT_A_NOTICE.search(opening)
            and not re.search(r"\bwent wrong\b|\bsubmit\w*|\bapply\b|\bwithdraw", opening, re.I)
            and not _never_for_them(said, only={"signs up"}) and not _never_for_them(opening, only={"cookies"}))


def _test_identity() -> bool:
    try:
        return config.Profile.load().settings.test_identity
    except ValueError:  # a profile with a typo: never the test identity
        return False


def _may_accept_notices() -> bool:
    try:
        return config.Profile.load().settings.may_accept_notices
    except ValueError:  # a profile with a typo allows nothing
        return False


def _secret(name: str) -> str | None:
    try:
        return config.get_secret(name)
    except Exception:  # a hand-edited secrets.yaml with a typo: sign in by hand rather than fail the job
        return None


# ------------------------------------------------ helpers: steps and addresses
def _empty_required(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in data.get("fields") or [] if f.get("required") and not f.get("disabled") and not f.get("aside")
            and f.get("kind") != "password" and is_empty_value(f.get("value"))]


def _left_empty(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The application's required boxes a page still has empty, as the desk checks before a step's Next and before
    it calls a job ready (the owner's notes 47, 48, 50 and 51, Oct 20: "Ready to submit", and a Save and Continue
    pressed, with required boxes empty). Required as the form reader reads it (its attribute, aria-required on the box
    or on its own group or wrapper, a star or "(required)" in its label or a class saying so, Workday's markers), or by
    the browser's own validity (`missing`); empty as autofill reads it (a list on its placeholder, a group with nothing
    chosen, a box to tick unticked, a file box with no file in it or named beside it); and one holding what the
    browser's own rules for it refuse (`bad`). Never a box not drawn (the reader reads none: a hidden one, a section
    folded shut), greyed, read-only (a text box), the page's own language list, a sign-up's beside the application
    (_application_boxes), a password's, nor a file box drawn nowhere (`unseen`)."""
    return [f for f in _application_boxes(data)
            if (f.get("required") or f.get("missing")) and not f.get("aside") and not _page_chrome(f)
            and f.get("kind") != "password" and not f.get("unseen")
            and not (f.get("readonly") and f.get("kind") not in _CHOICE_KINDS)
            and (f.get("missing") or f.get("bad") or is_empty_value(f.get("value")) or unset_choice(f))]


def _page_says_wrong(data: dict[str, Any]) -> list[str]:
    """What a page itself says is wrong or still wanted, as the desk checks before it calls a job ready: its error
    messages (the form reader's: alerts, Workday's field alerts and "Errors Found", a live region's or an "invalid"
    box's "This field is required"), Workday's "Error - <the box>" links, and the application's boxes it marks invalid
    (one not required only beside a message: a box left marked from the start, an optional job alerts one, isn't
    one, the review of 0.3.170). A count alone ("2 errors found") where the page says nothing more. Never a note to
    look things over (_errorish)."""
    # (and the form reader's "wanted": a live region's or an "invalid" message's word that a box is wanted, read by this
    # check alone, as everything else reads `errors` as it was)
    said = list(dict.fromkeys(" ".join(str(e).split()) for e in [*(data.get("errors") or []),
                                                                  *(data.get("wanted") or [])]))
    counts = [e for e in said if _ERROR_COUNT.match(e)]
    errors = [e for e in said if _errorish(e) and e not in counts]
    links = [f"“{_short(m.group(1))}” needs fixing" for a in data.get("actions") or []
             if (m := re.match(r"^error\s*[-–:]\s*(.+)$", str(a if isinstance(a, str) else a.get("text") or "")
                               .strip(), re.I))]
    marked = [f"“{_short(f.get('label') or '')}” is marked invalid" for f in _application_boxes(data)
              if f.get("invalid") and f.get("label") and not f.get("aside")
              and (f.get("required") or errors or links or counts)]
    return list(dict.fromkeys(errors + links + marked)) or counts


def _boxes_said(n: int, what: str = "required") -> str:
    """'1 required box', '3 required boxes'."""
    return f"{n} {what} box{'' if n == 1 else 'es'}"


def _left_said(boxes: list[dict[str, Any]]) -> str:
    """Required boxes still empty, said by their labels: "“Phone” and “Start date”", "“A”, “B”, “C” and 2 more"."""
    names = list(dict.fromkeys(f"“{_short(clean_label(f.get('label') or '') or 'a box')}”" for f in boxes))
    if len(names) > 4:
        return ", ".join(names[:3]) + f" and {len(names) - 3} more"
    return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else ""


def _application_boxes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """A page's boxes but a sign-up's for job alerts, a newsletter or a talent community: those whose
    own words say so, and the one or two name and email boxes of a page whose headings or buttons are
    about one ("Get job alerts": Email, Subscribe), as the form reader tells such a box's Submit. Those
    stay where they may be the application's after all: beside a step button (a sign-up has its own
    Subscribe or Sign up, not Next), or on a page whose sign-up email box its own words tell already."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled")]
    side = [bool(_SIDE_BOX.search(" ".join(str(f.get(k) or "") for k in ("label", "section", "sublabel"))))
            for f in fields]
    boxes = [f for f, s in zip(fields, side) if not s]
    about = any(_SIDE_BOX.search(h) for h in data.get("headings") or []) or any(
        a.get("aside") or _SIDE_BOX.search(a.get("text") or "") for a in data.get("actions") or [])
    told = any(s and f.get("kind") == "text" for f, s in zip(fields, side))  # ("Get job alerts by email")
    if (about and len(boxes) <= 2 and not told and not _step_beside(data)
            and all(_CONTACT_FIELD.match(norm(clean_label(f.get("label") or ""))) for f in boxes)):
        return []
    return boxes


def _step_beside(data: dict[str, Any]) -> bool:
    """Is a step button (Next, Continue) beside a page's boxes, greyed out or not (until they're
    filled in): one in a form with boxes, or any while no sign-up's button sits in a form of its own?
    Not a survey's bare Continue beside a job-alerts form's Email and Subscribe."""
    actions = data.get("actions") or []
    framed = [bool(a.get("form_submit") or a.get("form_fields")) for a in actions]
    own = any(a.get("aside") or f and _SIDE_BOX.search(a.get("text") or "") for a, f in zip(actions, framed))
    return any(_forward(a) and (f or not own) for a, f in zip(actions, framed))


# What a page that has the application asks a person to go on to after it: more jobs ("Please continue
# to browse our open positions"). Not "optional" or "voluntary" questions, nor a survey: an application's
# own steps say those before its Submit ("Please complete the voluntary self-identification questions below")
_AFTER_SENT = re.compile(r"\b(?:browse|explore|search|look at|view (?:our|all|other|more))\b|"
                         r"\b(?:open|other|more|similar) (?:positions|jobs|roles|opportunities)\b", re.I)


def _goes_on(text: str, stepped: bool = False) -> bool:
    """Does a page thank the person for applying and then ask them to go on with it, in the same
    sentence or the next ("Thank you for your application. Please complete the below questions.")?
    Not on to more jobs, as a page says once the application has gone. `stepped`: the desk's own press of a step led to
    it, so looser words count too (_NOT_UNTIL, _MORE_TO_DO)."""
    flat = re.sub(r"\s+", " ", (text or "").replace("\u2019", "'").replace("\xa0", " "))
    for m in CONFIRMATION_RE.finditer(flat):
        after = " ".join(re.split(r"(?<=[.!?]) ", flat[m.end():], maxsplit=2)[:2])
        if stepped and (_NOT_UNTIL.search(after) or _MORE_TO_DO.search(after)
                        and not re.search(r"submitted|received|complete", m[0], re.I)):
            return True
        if (go := _GO_ON.search(after)) and not _AFTER_SENT.search(after[go.start():go.start() + 80]):
            return True
    return False


def _thanks_place(data: dict[str, Any], text: str) -> tuple:
    """A page that thanks the person, told from the same address and headings once they've gone on there themselves: by
    all that it says (but a clock's numbers) and its buttons too."""
    return (*_step_place(data), " ".join(re.sub(r"\d+", "", text or "").split()),
            tuple(str(a.get("text") or "") for a in data.get("actions") or []))


def _mid_application(data: dict[str, Any], text: str, stepped: bool = False) -> bool:
    """A page partway through the form, though it may thank the person for applying: one that asks them
    to go on after that, a progress bar short of its last step (Workday's "current step 3 of 6"), a
    required box of the application's still empty, or a button on to the next step beside its boxes
    (Save and Continue even with none: nothing is saved once it's sent). Not a page that thanks the
    person and offers job alerts (a required Email, its Subscribe) or a bare Continue (to a voluntary
    survey, or back to the careers site). In doubt, partway: a confirmation missed leaves the person to
    press "I submitted it", and an application taken for sent is never filled in again. `stepped`: _goes_on's."""
    if _goes_on(text, stepped) or any(
            int(m[1]) < int(m[2]) for h in data.get("headings") or [] for m in _STEP_OF.finditer(h)):
        return True
    if any(a.get("way_link") and not a.get("disabled") for a in data.get("actions") or []):
        return True  # (a link to fill out the application: it has not gone, whatever thanks are said above it)
    boxes = _application_boxes(data)
    # (a progress bar's own "Review" tab counts here, as any button does: in doubt, partway)
    steps = [final_text(a.get("text") or "") for a in data.get("actions") or [] if not a.get("disabled")]
    return bool(_empty_required({"fields": boxes})) or any(
        _FORWARD.match(t) and (boxes or t.lower().startswith("save")) for t in steps)


# An application gone in, in words that browser.CONFIRMATION_RE leaves out ("Application sent!"): they only keep the
# desk from beginning it again (Applier._led_off)
_IS_IN = re.compile(r"\bapplication (?:(?:is|was|has been) )?(?:now )?(?:sent|received|submitted|complete)\b|"
                    r"\b(?:received|got) your application\b", re.I)


def _says_it_is_in(text: str) -> str:
    """A page's own words that the application went in, or ""."""
    flat = " ".join((text or "").replace("\u2019", "'").split())
    said = [*sorted(confirmations(text)), *(
        m[0] for m in _IS_IN.finditer(flat) if not _NOT_IN_YET.search(flat[:m.start()][-60:]))]
    return min(said, key=lambda x: bool(_ONLY_THANKS.match(x)), default="")  # (its plainest words first)


# (thanks that don't say it is in: "Thank you for applying", "Thanks for your application")
_ONLY_THANKS = re.compile(r"thank(?:s| you) for (?:applying|your\b)", re.I)
# (a heading about this application and what's left of it: no job's title)
_ABOUT_IT = re.compile(r"\b(?:apply|application|you|your|steps?|start(?:ed)?|finish|complete|questions?)\b", re.I)
_NOT_IN_YET = re.compile(r"\b(?:no|not|never|once|after|when|if|until|before|unless)\b[^.!?]*$", re.I)
_FOR_A_JOB = re.compile(r"^\W*(?:apply(?:ing)?(?: now)?|(?:job )?application)\s*(?:\bfor\b|\bto\b|[:\u2013\u2014-])\s*"
                        r"(?:the )?|\s+[|\u2013\u2014-]\s.*$", re.I)  # ("Apply: Process Tech - Tempe")


def _step_asks(data: dict[str, Any]) -> tuple[Any, ...]:
    """A step by its bare address, its headings and the questions of its boxes."""
    return (_bare(str(data.get("url") or "")), tuple(data.get("headings") or []),
            frozenset(norm(clean_label(str(f.get("label") or ""))) for f in _app_fields(data)))


def _back_at(step: tuple[Any, ...], now: tuple[Any, ...], more: bool = False) -> bool:
    """Is a page this step again: its headings and its questions, or at its address no others than its own; or
    (`more`), drawn otherwise, all of the two or more it asked with others beside them?"""
    return bool(now[2]) and now[1] == step[1] and (now[2] == step[2] or now[0] == step[0] and now[2] <= step[2]
                                                  or more and len(step[2]) > 1 and step[2] <= now[2])


def _new_required(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Did filling the page bring up required fields that weren't there before?"""
    seen = {f.get("id") for f in before.get("fields") or []}
    return any(f.get("id") not in seen for f in _empty_required(after))


def _no_sign_in_here(run: Run, data: dict[str, Any]) -> bool:
    """The sign-in page a reset was asked from, opened again, led elsewhere with no sign-in on it: another address,
    no password box, no box for an email or user name (an email-first sign-in's step), no way to an account, and
    nothing like an application (a job search's boxes aren't)."""
    fields = data.get("fields") or []
    # (a job search, at any address: Edwards' SuccessFactors draws its search at its sign-in's own address, the probe
    # of Oct 12)
    return (run.page is not None and (_bare(run.page.url) != _bare(run.reset_from or "") or _job_search(data))
            and not any(f.get("kind") == "password" or _SIGN_IN_NAME.search(f.get("label") or "") for f in fields)
            and _account_way(data.get("actions") or []) is None
            and (not _application_like(data) or _job_search(data) and not any(
                _APPLICATION_FIELD.search(f.get("label") or "") for f in fields)))


def _job_search(data: dict[str, Any]) -> bool:
    """A site's job search (Edwards' SuccessFactors careers home, the nightly of Oct 12: keywords, a requisition ID
    and seven filters, which read as an application's boxes): its Search button and a box for keywords."""
    return (any(_JOB_SEARCH_BUTTON.match(final_text(a.get("text") or "")) for a in data.get("actions") or [])
            and any(_JOB_SEARCH_BOX.search(f.get("label") or "") for f in data.get("fields") or []))


_JOB_SEARCH_BUTTON = re.compile(r"^\s*search(?: for)?(?: jobs| openings| positions| careers)?\s*$", re.I)
_JOB_SEARCH_BOX = re.compile(r"keywords?|requisition id|job id|search jobs", re.I)
_SIGN_IN_NAME = re.compile(r"e-?mail|user ?name|user ?id|login", re.I)


def _bare(url: str) -> str:
    """An address without its query and fragment."""
    return urlparse(url)._replace(query="", fragment="").geturl()


# The query keys that name a job in an address: Eightfold's pid, Taleo's job, SuccessFactors'
# career_job_req_id, Greenhouse's gh_jid, and the usual jobId / reqId
_JOB_ID_KEY = re.compile(r"pid|job|jid|gh_jid|job_?id|req_?id|job_?req_?id|requisition_?id|career_job_req_id", re.I)
# ...and, for telling one job's page from a list of jobs only (_job_list), a few more: Jobvite's jvi, UKG Pro's
# opportunityId, a selectedJob and a plain id (the review of the Station Casinos fix). Not for _gone_home's: there a
# key the job's own address has and the page it was left on lacks reads as a page away from it (UKG's walk with
# opportunityId: its application's steps, without it, read as its careers home, and the job was opened again)
_ONE_JOB_KEY = re.compile(_JOB_ID_KEY.pattern + r"|jvi|id|selected_?job|opportunity_?id", re.I)


def _job_ids(url: str) -> dict[str, str]:
    """The job ids an address carries in its query, by key (lower case): values with a digit, as a
    job's id has, not a word under one of those keys (?job=apply)."""
    return {k.lower(): v for k, v in parse_qsl(urlparse(url).query) if _JOB_ID_KEY.fullmatch(k) and re.search(r"\d", v)}


# A site's list of jobs, by its address's last part (Oracle's <site>/requisitions and <site>/jobs: Station Casinos',
# live run 144), with no job's id in its query
_JOB_LIST_PATH = re.compile(r"/(?:jobs|requisitions|job-?search|search-?jobs|search(?:-?results)?|careers|"
                            r"opportunities|openings|vacancies|job-?list|all-?jobs)/?$", re.I)


def _job_list(url: Any) -> bool:
    """Is this address a site's list of jobs (_JOB_LIST_PATH), not a job's own page?"""
    parts = urlparse(str(url or ""))
    one_job = any(_ONE_JOB_KEY.fullmatch(k) and re.search(r"\d", v) for k, v in parse_qsl(parts.query))
    return parts.scheme in ("http", "https") and bool(_JOB_LIST_PATH.search(parts.path)) and not one_job


def _above(url: str, below: str) -> bool:
    """Is `url` a page above `below` on the same site: "/careers" above "/careers/job/12", the
    front page above any other?"""
    a, b = urlparse(url), urlparse(below)
    if not a.hostname or a.hostname.lower() != (b.hostname or "").lower():
        return False
    return b.path.rstrip("/").startswith(a.path.rstrip("/") + "/")


# -------------------------------------------------- helpers: making an account
def _account_step(data: dict[str, Any]) -> bool:
    """A page about making an account, with nothing to fill and a button that makes one: not a
    page that only has a "Register" link in its header."""
    about = " ".join([data.get("title") or "", *(data.get("headings") or [])])
    return (not data.get("fields") and bool(_ACCOUNT_PAGE.search(about))
            and any(_CREATE_ACCOUNT.match(final_text(a["text"])) and not a.get("disabled")
                    for a in data.get("actions") or []))


def _email_account_view(data: dict[str, Any]) -> str | None:
    """Which of an email-first site's steps of making an account a page shows (an Eightfold site's
    modal, Northrop Grumman's, live, Oct 2026, once its sign-in said "We don't recognize this
    email"), read only on the page that said so (Run.account_page):

    - "consent": its agreement ("Please review before continuing"): only boxes and choices, one of
      them agreeing to the site's terms or privacy policy;
    - "email": the email again, under a "Create an account" heading;
    - "options": a password or a one-time code (a site that doesn't hide its password field);
    - "code": the emailed code.

    None for any other page (its application, or its sign-in again)."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled") and not f.get("aside")]
    if any(_code_box(f) for f in fields):
        return "code"
    if not fields:
        offered = any(_ONE_TIME_CODE.match(final_text(a["text"]).strip()) and not a.get("disabled")
                      for a in data.get("actions") or [])
        return "options" if offered else None
    if (all(f.get("kind") in ("checkbox", "radio", "radio_group", "checkbox_group") for f in fields)
            and any(f.get("kind") == "checkbox" and _TERMS_BOX.search(f.get("label") or "")
                    and not _NOT_TERMS.search(f.get("label") or "") for f in fields)):
        return "consent"
    if (len(fields) == 1 and fields[0].get("kind") in ("text", "email")
            and re.search(r"e-?mail", fields[0].get("label") or "", re.I)
            and any(_ACCOUNT_PAGE.search(h) for h in data.get("headings") or [])):
        return "email"
    return None


def _account_details(data: dict[str, Any], text: str) -> dict[str, Any] | None:
    """The rest of a Create Account that asks for more after its email and password (UKG Pro's
    Register page, live, Oct 2026: "Almost there!", a name and phone, a consent box, and "Create
    account", greyed out until the box is ticked): a page about making an account (its title,
    headings or address), with boxes and no password box, whose only way on is its own Create
    Account button. Never a sign-up for job alerts, a newsletter or a talent community. That
    button (greyed out or not), else None."""
    fields = data.get("fields") or []
    if (not any(not f.get("aside") for f in fields) or any(f.get("kind") == "password" for f in fields)
            or _SIDE_BOX.search(text[:3000])):
        return None
    about = " ".join([data.get("title") or "", *(data.get("headings") or []), urlparse(data.get("url") or "").path])
    if not _ACCOUNT_PAGE.search(about):
        return None
    actions = [a for a in data.get("actions") or [] if not a.get("cookie") and not a.get("aside")]
    if any(not a.get("disabled") and (a.get("is_submit") or _forward(a)
                                      or _ENTRY.match(final_text(a["text"]))) for a in actions):
        return None  # an application's step (or a posting's Apply) is the way on there
    return next((a for a in actions if _ACCOUNT_BUTTON.match(final_text(a["text"]).strip())
                 and not _SOCIAL.search(a["text"])), None)


def _finish_button(data: dict[str, Any], text: str) -> dict[str, Any] | None:
    """The rest of a Create Account's button (_account_details), read in the account's own place (_account_view): never
    a "Sign Up" in another site's frame around it, nor a page left unread for a password box in that frame."""
    return _account_details(_account_view(data), text)


def _terms_boxes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """A Create Account form's boxes that agree to the site's terms, still unticked: the required
    ones, or its terms, or a privacy notice read. Never one whose words take in more (_more_than_terms: a
    newsletter's, job alerts', text messages', a legal waiver's, the terms of employment), or a box that
    also says something about the person (the review of Oct 15), except an age the profile answers ("I am 16
    years or older, and I have read the Privacy Notice": Microchip's, ticked where the profile says over 18)."""
    over_18 = _profile_over_18()

    def claims(label: str) -> bool:
        return _about_person(_AGE_STATED.sub(" ", label) if over_18 else label)

    return [f for f in data.get("fields") or [] if f.get("kind") == "checkbox" and is_empty_value(f.get("value"))
            and (_READ_UNDERSTOOD.match(f.get("label") or "")  # (what it agrees to is above it: _said_terms reads it)
                 or _TERMS_BOX.search(f.get("label") or "") and not _more_than_terms(f.get("label") or "")
                 and not claims(f.get("label") or "")
                 and (f.get("required") or _TERMS_ONLY.search(f.get("label") or "")))]


def _consent_boxes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """An email-first site's agreement step's boxes that agree to its terms or privacy policy (_email_account_step's
    "consent"), still unticked: never one whose words take in more (_more_than_terms: a newsletter's, job alerts', a
    legal waiver's). Those choices are the person's."""
    return [f for f in data.get("fields") or [] if f.get("kind") == "checkbox" and not f.get("disabled")
            and is_empty_value(f.get("value")) and _TERMS_BOX.search(f.get("label") or "")
            and _TERMS_ONLY.search(f.get("label") or "") and not _more_than_terms(f.get("label") or "")]


def _profile_over_18() -> bool:
    """Whether the profile says the person is over 18 (work_authorization.over_18); a profile with a typo
    says nothing."""
    try:
        return config.Profile.load().get("work_authorization.over_18") is True
    except ValueError:
        return False


def _privacy_statement(data: dict[str, Any]) -> dict[str, Any] | None:
    """A Create Account form's link or button that opens the site's data privacy statement to be read
    and accepted (_STATEMENT_LINK: "Read and accept the data privacy statement."), after its password
    boxes and in the same form. Not one that also says something never agreed to (_agrees_to_terms:
    a newsletter's, job alerts', a talent community's), nor a privacy link that accepts nothing."""
    return next((a for a in data.get("actions") or [] if a.get("in_account_form") and not a.get("disabled")
                 and not a.get("cookie") and not a.get("aside") and _STATEMENT_LINK.match(a["text"].strip())
                 and _agrees_to_terms(a["text"])), None)


def _new_candidate_boxes(data: dict[str, Any], company: str) -> list[dict[str, Any]]:
    """A Create Account form's box saying the person is a new candidate, not a current employee
    (_NEW_CANDIDATE), still unticked: ticked from the profile, so only when it has no current job
    at this employer (autofill.works_there_now). Someone who works there now leaves it be (an
    employee applies the way their employer says)."""
    boxes = [f for f in data.get("fields") or [] if f.get("kind") == "checkbox" and not f.get("disabled")
             and is_empty_value(f.get("value"))
             and _NEW_CANDIDATE.fullmatch(clean_label(f.get("label") or "").rstrip(" ."))]
    profile = config.Profile.load()
    if not boxes or not company or not (profile.get("work_history") or profile.get("experience.current_company")):
        return []  # (a profile that says nothing of their work says nothing of this either)
    return [] if works_there_now(profile, company) else boxes


def _other_positions_consent(field: dict[str, Any]) -> Any:
    """The value that gives an account form's consent to be considered for other open positions
    (_OTHER_POSITIONS): True for its box, or a group's one choice. None for anything else: a group
    with a choice between yes and no (a question for the person), or words that also take in anything else never agreed
    to for them (_never_for_them, _AGREEMENT_KINDS: a newsletter, job alerts, a talent pool, keeping their data). Its
    own words, other roles, are the owner's call (Oct 10): that kind alone is read without them."""
    kind = field.get("kind")
    options = [o for o in field.get("options") or [] if isinstance(o, str)]
    value: Any
    if kind == "checkbox":
        said, value = field.get("label") or "", True
    elif kind in ("radio", "radio_group") and len(options) == 1:
        said, value = f"{field.get('label') or ''} {options[0]}", options[0]
    elif kind == "checkbox_group" and len(options) == 1:
        said, value = f"{field.get('label') or ''} {options[0]}", [options[0]]
    else:
        return None
    if not _OTHER_POSITIONS.search(said) or _never_for_them(said, only=_AGREEMENT_KINDS - {"other roles"}) \
            or _never_for_them(_OTHER_POSITIONS.sub(" ", said), only={"other roles"}):
        return None
    return value


def _tick(field: dict[str, Any]) -> Any:
    """The value that ticks an account form's box, or gives its consent to be considered for other
    open positions (_other_positions_consent)."""
    given = _other_positions_consent(field)
    return True if given is None else given


def _other_positions_boxes(data: dict[str, Any], required: bool = True) -> list[dict[str, Any]]:
    """An account form's consents to be considered for other open positions still not given: the
    ones it marks required (or, required=False, all of them: once the site has refused to go on
    without them)."""
    return [f for f in data.get("fields") or [] if not f.get("disabled") and not f.get("aside")
            and is_empty_value(f.get("value")) and (f.get("required") or not required)
            and _other_positions_consent(f) is not None]


def _account_made_says(site: str, terms: bool, password: bool = True, password_said: str = "your saved "
    "password") -> str:
    """What the log says once the site shows the account made (Run.account_made)."""
    return ((f"created your account on {site} with {password_said}" if password
             else f"finished creating your account on {site}") + (" and agreed to its terms" if terms else "")
            + _manage_hint())


# A resume's own name: a "Remove Resume" button's, or a file box's label ("Resume/CV", "Upload your resume")
_RESUME = r"(?:r[eé]sum[eé]|cv|curriculum vitae)s?"
_RESUME_REMOVE = re.compile(rf"^remove\s+(?:the\s+|your\s+|my\s+)?{_RESUME}$", re.I)
_RESUME_NAMED = re.compile(rf"\b{_RESUME}\b", re.I)


def _resume_on_page(data: dict[str, Any]) -> bool:
    """Does the page show a resume attached: a "Remove Resume" (or "Remove CV") button beside its file name (Oracle's,
    where the box at the top of the page for importing a profile from a resume stays empty), or a file box whose own
    label names a resume or CV holding one? Only a resume's own sign: a cover letter or another file attached says
    nothing of the resume (the review of the pills' commit). Read off the page itself, so it holds for a file the desk
    sent on this page, one sent in an earlier pass and one the person attached; what the desk did (run.did) says
    nothing of a file the page has since dropped."""
    return any(f.get("kind") == "file" and not is_empty_value(f.get("value"))
               and _RESUME_NAMED.search(clean_label(f.get("label") or "")) for f in data.get("fields") or []) \
        or any(_RESUME_REMOVE.match(final_text(a.get("text") or "").strip()) for a in data.get("actions") or [])


def _left_boxes(data: dict[str, Any]) -> list[str]:
    """The required boxes still empty, by name (a file box isn't one: _unanswered's last resort)."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled") and is_empty_value(f.get("value"))]
    left = [clean_label(f["label"]) for f in fields if f.get("required") and f.get("label") and f.get("kind") != "file"]
    return [label if len(label) <= 80 else label[:77].rsplit(" ", 1)[0] + "\u2026" for label in left if label]


def _unanswered(data: dict[str, Any]) -> str:
    """What a page whose Next is greyed out, and that says nothing itself, still waits on: its
    required boxes still empty, by name ("I Agree", which is the person's), or else a file (never where
    the page shows a resume attached)."""
    left = _left_boxes(data)
    if left:
        names = ", ".join(f"\u201c{label}\u201d" for label in left[:3]) + (" and more" if len(left) > 3 else "")
        return names + (" isn't answered." if len(left) == 1 else " aren't answered.")
    # Phoenix Children's waits on a resume, its box not marked required
    if any(f.get("kind") == "file" and not f.get("disabled") and is_empty_value(f.get("value"))
           for f in data.get("fields") or []) and not _resume_on_page(data):
        return "nothing is attached yet (your resume, say)."
    return ""


def _unloaded_lists(pending: list[dict[str, Any]], data: dict[str, Any], prof: Any) -> list[dict[str, Any]]:
    """The questions that are a school's Degree or major list read with its placeholder alone (entry_list_unloaded),
    never a search prompt (its choices come as it's typed in; the page's own record of the box says which)."""
    page = {f.get("id"): f for f in data.get("fields") or []}
    return [q for q in pending if not (page.get(q.get("id")) or {}).get("search") and entry_list_unloaded(q, prof)]


def _unloaded_said(unloaded: list[dict[str, Any]]) -> str:
    """Those lists by name ("“Degree” list")."""
    names = list(dict.fromkeys(clean_label(q.get("label") or "").strip() for q in unloaded))
    if not all(names):
        return "list" if len(names) == 1 else "lists"
    return f"{' and '.join(f'“{n}”' for n in names[:3])} list{'s' if len(names) > 1 else ''}"


def _account_wants(left: dict[str, Any], filled: dict[str, Any]) -> str:
    """What a Create Account form that didn't go through says it wants: as the site `left` it, its
    error or alert text and what it marks (Workday's "Error-Email" links, boxes marked invalid); or
    else, as `filled` in again, its boxes still empty that it requires or that agree to its terms, by
    name. "" when it shows nothing."""
    errors = left.get("errors") or []
    said = list(dict.fromkeys(" ".join(e.split()) for e in errors if not _ERROR_COUNT.match(e.strip())))
    marked = [m for m in _flagged(left) if m not in errors]
    if said or marked:
        return ("; ".join(([f"it says \u201c{'; '.join(said)[:300].rstrip(' .')}\u201d"] if said else []) + marked)
                + "." + _choices_left(left))
    empty = [f for f in filled.get("fields") or [] if f.get("label") and not f.get("disabled")
             and f.get("kind") not in ("password", "file") and is_empty_value(f.get("value"))
             and (f.get("required") or f.get("kind") == "checkbox" and (_TERMS_BOX.search(f["label"])
                  and not _NOT_TERMS.search(f["label"])
                  or _NEW_CANDIDATE.fullmatch(clean_label(f["label"]).rstrip(" ."))))]
    named = [f"\u201c{_short(f['label'])}\u201d "
             + ("isn't ticked" if f.get("kind") == "checkbox" else "is still empty")
             for f in empty[:3]]
    return "; ".join(named) + "." + _choices_left(filled) if named else ""


def _choices_left(data: dict[str, Any]) -> str:
    """A Create Account form's choices it marks or requires and the desk left (Edwards Vacuum's "Make my profile
    visible to:", run 61: which recruiters see the profile, the person's to say), each with what it offers."""
    left = [(f, options) for f in data.get("fields") or [] if f.get("kind") in ("radio_group", "select", "listbox")
            and f.get("label") and not f.get("disabled") and is_empty_value(f.get("value"))
            and (f.get("invalid") or f.get("required"))
            and (options := [o for o in f.get("options") or [] if not is_empty_value(o)])]
    return "".join(f" Its choices for \u201c{_short(f['label'])}\u201d: "
                   + ", ".join(f"\u201c{_short(o)}\u201d" for o in options[:4])
                   + (f" and {len(options) - 4} more" if len(options) > 4 else "") + "; that choice is yours."
                   for f, options in left[:2])


# ----------------------------------- helpers: assessments, step buttons, pages
_ASSESSMENT = re.compile(r"^(?:take|start|begin|launch|complete|go to)\s+(?:the\s+|your\s+|an?\s+)?"
                         r"(?:online\s+)?assessments?$", re.I)


# A step's link to a questionnaire about the applicant for a hiring tax credit (Kforce's Taleo, live run 41, Oct 12:
# ". Required Complete Tax Credit Screening Questionnaire", and "You must provide the information requested in the
# following section: Employment Tax Credit Screening"; Station Casinos' Oracle, Dec 4: "Take Tax Credit Assessment"):
# answers about the person only they can give. Never _ASSESSMENT's: not even the live check's test identity takes it
_SCREENING = re.compile(r"^\W*(?:required\s+)?(?:complete|start|take|begin|launch|go to|"
                        r"open)\s+(?:the\s+|your\s+|an?\s+)?"
                        r"(?:employment\s+)?(?:(?:work opportunity\s+)?tax credit|wotc)(?:\s+screening)?"
                        r"(?:\s+(?:questionnaire|survey|form|assessment))?$", re.I)


# What a step's errors say when it waits on that questionnaire ("...the following section: Employment Tax Credit
# Screening"), where its link isn't one the form reader lists
_SCREENING_SAID = re.compile(r"\btax credit screening\b|\bwotc\b", re.I)


def _screening_button(data: dict[str, Any]) -> str:
    """The link that opens a tax credit screening questionnaire about the applicant, if the page has one."""
    return next((re.sub(r"^\W*(?:required\s+)?", "", final_text(a.get("text") or "").strip(), flags=re.I)
                 for a in data.get("actions") or []
                 if _SCREENING.match(final_text(a.get("text") or "").strip()) and not a.get("disabled")), "")


def _assessment_button(data: dict[str, Any]) -> str:
    """The button that starts an employer's assessment of the applicant ("Take Assessment"), if the page has one."""
    return next((a["text"].strip() for a in data.get("actions") or []
                 if _ASSESSMENT.match(final_text(a.get("text") or "").strip()) and not a.get("disabled")), "")


def _greyed_step(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The page's step buttons (Next, Continue) that are greyed out."""
    return [a for a in data.get("actions") or [] if a.get("disabled") and _forward(a)]


def _came_on(before: dict[str, Any], data: dict[str, Any]) -> bool:
    """Has a Submit or step button greyed out on `before` come on? (Wells Fargo's Workday review page drew its
    Submit greyed for a moment, run 49.) Only those: another button coming on says nothing of the way on."""
    def way_on(a: dict[str, Any]) -> bool:
        return not a.get("aside") and bool(a.get("is_submit") or _forward(a))
    # (not a text a button already on had then: a covered Workday twin of a greyed Submit isn't one that came on)
    was = ({final_text(a.get("text") or "") for a in before.get("actions") or [] if a.get("disabled") and way_on(a)}
           - {final_text(a.get("text") or "") for a in before.get("actions") or []
              if not a.get("disabled") and way_on(a)})
    return any(not a.get("disabled") and way_on(a) and final_text(a.get("text") or "") in was
               for a in data.get("actions") or [])


def _carried_key(code: str, page: dict[str, Any] | tuple) -> str:
    """A watched stop as Run.carried_from keeps it: its code and its page as read (_page_sig: address, headings and
    questions), so a single-address site's later step is another stop."""
    sig = page if isinstance(page, tuple) else _page_sig(page)
    return f"{code} {sig!r}"


def _tab_address(run: Run) -> str:
    """The address a job's tab is at now, bare ("" for none)."""
    try:
        return _bare(str(getattr(run.page, "url", "") or ""))
    except Exception:  # (a closed tab)
        return ""


def _after_carry_on(reason: str, said: str) -> str:
    """A stop's words with `said` put after its sentence that says to press Carry on (at the end, where none does)."""
    found = re.search(r"press Carry on(?: here)?\.", reason)
    return reason[:found.end()] + said + reason[found.end():] if found else reason + said


def _looks_sent_says(sent: str) -> str:
    """What a watched stop's card says once its tab looks sent (B2): only the person's press marks it applied."""
    return (f" Its page now says \u201c{sent}\u201d, so it looks like the application went in. If it did, press Looks "
            "sent: mark as applied; if not, press Carry on.")


# A cookie link that stays on a page once its banner is answered (a footer's "Cookie Settings", OneTrust's floating
# button, often with no words of its own): never the banner itself still waiting
_COOKIE_LINK = re.compile(r"^(?:(?:manage|change|open|your)\s+)?(?:(?:cookies?|privacy|consent)\s*)?"
                          r"(?:settings|preferences|policy|notice|choices|statement)?$", re.I)


def _obstacle_gone(watch: dict[str, Any], data: dict[str, Any], text: str) -> bool:
    """Is what a watched stop waited on gone from its tab (B2: watch["code"]'s condition)? Read only: the page as a
    look at it shows, never anything pressed, typed or agreed to to make it so. `watch`: Applier._watch's marks.
    Only on the stop's own page (its address, watch["at"]) with what it waited on gone there, or on a page that is a
    further step of an application (moved, and _further_step: a step's way on beside boxes to fill); a step that
    didn't go on (no_step_button, step_not_saved) only on the latter, an assessment or a screening only on the former.
    Anywhere else (a search, another posting, the site's home page, a page mid-way through an assessment) it isn't."""
    code = str(watch.get("code") or "")
    actions = [a for a in data.get("actions") or [] if isinstance(a, dict)]
    dialogs = [d for d in data.get("dialogs") or [] if isinstance(d, dict)]
    moved = _page_sig(data) != watch.get("sig")
    here = bool(watch.get("at")) and _bare(str(data.get("url") or "")) == watch.get("at")
    further = moved and _further_step(data, text)

    def on_offer(button: str) -> bool:  # (an enabled action with the words the stop waited on the person to press)
        return any(not a.get("disabled") and final_text(a.get("text") or "") == button for a in actions)

    if code in ("step_not_saved", "no_step_button"):
        return further
    if code == "cookie_banner":
        # (the banner's own buttons, as the stop saw them, gone: some of them, with none but a cookie link come since;
        # a cookie link that stays, a footer's or OneTrust's floating one, is no banner still there)
        buttons = set(watch.get("buttons") or [])
        now = {final_text(str(a.get("text") or "")) for a in actions if a.get("cookie") and not a.get("disabled")}
        return ((here or further) and not any(d.get("cookie") for d in dialogs) and bool(buttons - now)
                and all(t in buttons or _COOKIE_LINK.match(t) for t in now))
    if code == "assessment":
        # (only back on the stop's own page: an assessment's own question pages, on the same site or not, look just
        # like a further step of an application, and an assessment stays the person's)
        return here and _assessment_button(data) == ""
    if code == "screening":
        return (here and moved and _screening_button(data) == ""
                and not _SCREENING_SAID.search(" ".join(str(e) for e in data.get("errors") or [])))
    if further:
        return True
    if not here:
        return False
    if code == "button_greyed":
        if watch.get("before") is not None:
            return _came_on(watch["before"], data) and not any(_errorish(e) for e in data.get("errors") or [])
        button = str(watch.get("button") or "")
        return moved and not any(a.get("disabled") and final_text(a.get("text") or "") == button for a in actions)
    if code == "agreement_stayed":
        if watch.get("heading"):
            return not any(_notice_name(d) == watch["heading"] for d in dialogs)
        return moved and not on_offer(str(watch.get("button") or ""))
    if code == "notice_theirs":
        notice = _notice(data)
        return notice is None or _notice_name(notice) != watch.get("heading")
    if code in ("agreement_theirs", "sends_first"):
        return moved and not on_offer(str(watch.get("button") or ""))
    return False


def _boxes(data: dict[str, Any]) -> int:
    """How many boxes a page has to fill (not counting file uploads)."""
    return sum(f.get("kind") != "file" and not f.get("disabled") for f in data.get("fields") or [])


def _page_key(data: dict[str, Any]) -> tuple:
    """Which page of an application this is: its address and headings."""
    return _bare(data.get("url") or ""), tuple(data.get("headings") or [])


# A heading the page shows over its own step when something on it is wrong (Workday's "Errors Found")
_ERRORS_HEADING = re.compile(r"^(?:\d+\s+)?errors?\s+(?:found|on (?:this|the) page)\b", re.I)


def _answers_page(data: dict[str, Any]) -> tuple:
    """The page an answer the person gave went in on (_fill_once): _page_key without an errors heading, which
    the same step shows once it's pressed with something wrong (Workday's "Errors Found")."""
    return _bare(data.get("url") or ""), tuple(h for h in data.get("headings") or []
                                               if not _ERRORS_HEADING.match(h.strip()))


# A heading (or the button Workday draws in one) that only says the step has something wrong: "Errors Found", "There
# are 1 errors on this page", "Please correct the following". Never a step's own ("Error Handling Experience",
# "Please Review Your Application", "Missing Information", "Problem Solving")
_SAYS_WRONG = re.compile(r"^\W*(?:\d+\s+)?errors?(?:\s+found)?\W*$|\b\d+\s+errors?\b|\berrors?\s+(?:found|on (?:this|"
                         r"the) page)\b|^\W*there (?:is|are|was|were) (?:an? |\d+ )?(?:errors?|problems?)\b"
                         r"|^\W*(?:oops\W*)?please (?:fix|correct)\b|"
                         r"\b(?:fix|correct) the (?:following|errors?|highlighted)\b",
                         re.I)
# Workday's list of what's wrong: a button for each ("Error - Available Start Date", "Error: Email")
_ERROR_LINK = re.compile(r"\s*error\s*[-\u2013:]", re.I)


def _says_wrong(heading: str) -> bool:
    """A heading that only says the step has something wrong (_SAYS_WRONG)."""
    return bool(_SAYS_WRONG.search(heading.strip()))


def _step_headings(data: dict[str, Any]) -> tuple[str, ...]:
    """A page's headings without any that only says what's wrong (_SAYS_WRONG), which a step draws over itself once
    it's pressed with something wrong: the same step whether it's drawn before the press's look at the page or after
    it (Workday draws its "Errors Found" a moment late)."""
    return tuple(h for h in data.get("headings") or [] if not _says_wrong(h))


def _app_labels(data: dict[str, Any]) -> set[str]:
    """The labels of a page's application boxes: which step it is, where its address and headings don't say."""
    return {norm(f.get("label") or "") for f in _application_boxes(data)}


def _no_answer(f: dict[str, Any]) -> bool:
    """Does the box show nothing, or a list its placeholder?"""
    return is_empty_value(f.get("value")) or unset_choice(f)


@dataclass
class _Gone:
    """What a step no longer holds of what the desk filled in there (_answers_gone). Each box as it is now, named as it
    was when filled (_as_filled): an answer is in no label here."""
    # the boxes empty now, each with what went in; those that show what went in for another question than they ask now
    empty: list[tuple[dict[str, Any], Any]] = field(default_factory=list)
    asks_other: list[dict[str, Any]] = field(default_factory=list)
    another: bool = False  # none of the boxes is one of the page that was filled, and one is empty: another step's
    loaded: bool = False  # the page was loaded again, with none of the boxes that were filled (blocks added to it)
    missing: list[Any] = field(default_factory=list)  # what went in the boxes that are nowhere on the page any more
    of: int = 0  # how many boxes were filled, and are still there, or were drawn again

    def matters(self) -> bool:
        """Did it lose a required answer, or most of them? One or two of several may be the form's own doing: a box that
        an answer empties."""
        return (any(f.get("required") or f.get("missing") or f.get("invalid") for f, _ in self.empty)
                or 2 * len(self.empty) > self.of)

    def looks(self, page: str = "") -> list[Look]:
        """Each box emptied, for the card of a job that is ready."""
        return [Look("emptied", clean_label(str(f.get("label") or "")), quiet=value is None,
                     section=str(f.get("section") or ""), page=page) for f, value in self.empty]


def _answers_gone(filled: dict[str, Any], put: dict[str, tuple[dict[str, Any], Any]], now: dict[str, Any],
                  theirs: Collection[str], says: Callable[[dict[str, Any]], Any] = lambda box: None) -> _Gone:
    """What of the desk's fills (`put`, WentIn.fresh) the page `now` no longer holds, `filled` being the page as the
    last fill read it, and `says` the profile's answer to a box. A box drawn again under a new id is the one of its
    section and label. Never a file's (its name may stand elsewhere, or nowhere), a password's, a tick for a No, a box
    greyed since (an answer's doing), one the person has been in (`theirs`, by id), nor one whose value reads "(set)";
    nor a box that went, or whose question can't be told from the last one."""
    out, boxes = _Gone(), [f for f in now.get("fields") or [] if isinstance(f, dict) and f.get("id") is not None]
    here = {str(f["id"]): f for f in boxes}
    bare_ids = {fid for fid, f in here.items()
                if _no_answer(f) and not (f.get("readonly") or f.get("disabled")) and fid not in theirs}
    redrawn: dict[str, list[tuple[dict[str, Any], Any]]] = {}
    for fid, (box, value) in put.items():
        if (fid in theirs or box.get("kind") in ("file", "password") or value is False
                or box.get("kind") == "checkbox" and value is not None and norm(value) in ("no", "false")):
            continue
        f = here.get(fid)
        if f is None:
            redrawn.setdefault(placed_key(box), []).append((box, value))
            continue
        asks = _asks_now(box, f, value, says)
        if asks == "another" and not _no_answer(f) and value is not None and _shows(f, f.get("value"), value):
            out.asks_other.append(_as_filled(f, box, value))
        if asks != "the same":
            continue
        out.of += 1
        if fid in bare_ids:
            out.empty.append((_as_filled(f, box, value), value))
    kept = out.of > len(out.empty)
    for place, were in redrawn.items():
        same = [f for f in boxes if placed_key(f) == place and str(f["id"]) not in put]
        bare = [f for f in same if str(f["id"]) in bare_ids]
        gone = max(len(were) - (len(same) - len(bare)), 0)
        kept = kept or len(same) > len(bare)
        out.of += min(len(were), len(same))
        out.empty += [(_as_filled(f, box, value), value) for f, (box, value) in list(zip(bare, were))[:gone]]
        out.missing += [value for _, value in were[len(same):]]
    old, new = ({re.sub(r"\d+", "#", label) for label in _app_labels(d) if label} for d in (filled, now))
    out.another = bool(
        old and new and not old & new and bare_ids and not out.empty and not out.asks_other and not any(
            str(f.get("id")) in here and _asks_now(f, here[str(f["id"])], None, says) != "another"
            for f in filled.get("fields") or []))
    out.loaded = bool(out.missing and not kept and not out.empty and not out.another and _loaded_again(put, now)
                      and _step_page(filled) == _step_page(now))
    return out


def _loaded_again(put: Iterable[str], now: dict[str, Any]) -> bool:
    """Is the page `now` another load of it than the one that had the boxes `put` (by id)? An id begins with letters of
    its page load's own (formjs.EXTRACT_JS: __jaDoc)."""
    was, here = ({m[1] for i in ids if (m := re.match(r"(?:f\d+-)?([a-z]+)", i))}
                 for ids in (put, [str(f.get("id") or "") for f in now.get("fields") or []]))
    return bool(was and here) and not was & here


def _words_of(said: str) -> Counter[str]:
    return Counter(norm(said).split())


def _drawn_since(before: Counter[str], said: str, filled: dict[str, Any], now: dict[str, Any]) -> Counter[str]:
    """The words a page shows (`said`) that it didn't `before` it was filled, but those a list's own button or a file's
    box says of what was chosen in it."""
    drew, was = _words_of(said) - before, {f.get("id"): f.get("value") for f in filled.get("fields") or []}
    for f in now.get("fields") or []:
        if f.get("kind") in ("listbox", "combobox", "file") and f.get("value") and f["value"] != was.get(f.get("id")):
            drew -= _words_of(_told(f["value"]))
    return drew


def _drew(drew: Counter[str], value: Any) -> bool:
    """Is this answer among the words drawn since?"""
    words = _words_of(_told(value))
    return bool(words) and not words - drew


def _told(value: Any) -> str:
    """An answer as words; "" for none, or a tick's."""
    return "" if value is None or isinstance(value, bool) else (
        " ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value))


def _as_filled(f: dict[str, Any], box: dict[str, Any], value: Any) -> dict[str, Any]:
    """A box as it is now, named as it was when the desk filled it (`box`), for whatever is said of it: a list that is
    named by its own choice ("State Arizona") says the answer in its label."""
    return {**f, **{k: _unvalued(str(box.get(k) or ""), box, f, value) for k in ("label", "sublabel") if box.get(k)}}


def _unvalued(label: str, *answers: Any) -> str:
    """A label without any of these answers in it (a box's: what it shows). A short one only at its end: a "no" may be
    the question's own word."""
    for a in answers:
        for v in (a if isinstance(a, (list, tuple)) else [a.get("value") if isinstance(a, dict) else a]):
            if said := _told(v).strip():
                ends = r"(?!\w)" if len(said) > 3 else r"\s*$"
                label = re.sub(rf"(?<!\w){re.escape(said)}{ends}", " ", label, flags=re.I)
    return " ".join(label.split())


# Words that say nothing of what a box asks, left out as two questions are told apart
_SAY_NOTHING = frozenset(
    "a an and any are as at be by can choose could did do does enter error field fill for from has have here how i if "
    "in invalid is it its may missing must my no not of on one only optional or our out please provide required "
    "select should tell that the there these this to type us valid value was we were what when where which will with "
    "would yes you your".split())


def _asks_now(was: dict[str, Any], now: dict[str, Any], value: Any, says: Callable[[dict[str, Any]], Any]
              ) -> Literal["the same", "another", ""]:
    """Does a box ask what it did when it was filled with `value`? "the same" for a label that only grew or shrank (a
    star, a count, its own answer). "another" on proof alone: the profile answers it otherwise now (`says`: "First Name"
    then "Phone"), or has no answer to what is plainly a question, and not a word of the two is the same. "" where that
    can't be told (its words changed: "Mobile number", "Phone number"; a note in their place: "Looks good")."""
    old, new = (" ".join(re.sub(r"\d+", " ", norm(_unvalued(
        f"{f.get('label') or ''} {f.get('sublabel') or ''}", was, now, value))).split()) for f in (was, now))
    if not old or not new or old in new or new in old:
        return "the same"
    before, asks = says(was), says(now)
    if asks is not None:
        return "another" if _told(before) != _told(asks) and not _shows(now, now.get("value"), asks) else ""
    if "?" not in str(now.get("label") or ""):
        return ""
    mine, other = (set(q.split()) - _SAY_NOTHING for q in (old, new))
    return "another" if mine and other and not mine & other else ""


def _drawn_next(pressed: dict[str, Any], now: dict[str, Any]) -> bool:
    """Is `now` plainly the step after the form `pressed`, drawn: another address or heading, none of the boxes that
    were there, boxes of its own, and a way on that isn't greyed? Anything less (a note or a window over the same step,
    a "Saving" screen, a new address or heading over the old boxes, a step half drawn, a page still loading, one with no
    boxes, as a review page is) is not, and the press's whole wait is waited out: ending it on such a page would press
    the same step again."""
    if (now.get("busy") or now.get("loading_window") or now.get("challenge") or now.get("hung")
            or len(now.get("dialogs") or []) > len(pressed.get("dialogs") or [])
            or set(_flagged(now)) - set(_flagged(pressed)) or _step_page(now) == _step_page(pressed)):
        return False
    old, new = ({re.sub(r"\d+", "#", label) for label in _app_labels(d) if label} for d in (pressed, now))
    if not old or not new or old & new:
        return False
    actions = now.get("actions") or []
    # (one that offers its Submit is no such step: with the rest of its boxes still to be drawn, it was called ready)
    return pick_next(actions, in_form=True) is not None and not any(
        a.get("is_submit") and not a.get("aside") for a in actions)


def _step_page(data: dict[str, Any]) -> tuple:
    """A step, as it is before and after it's pressed with something wrong: its bare address and headings, without
    any heading that says what's wrong ("Errors Found", "There are 2 errors on this page": the review of 0.3.165)."""
    return _bare(data.get("url") or ""), tuple(h for h in data.get("headings") or []
                                               if not _ERRORS_HEADING.match(h.strip()) and not _errorish(h))


def _code_only_submit(data: dict[str, Any]) -> dict[str, Any] | None:
    """The "Submit" of a page whose only boxes are an emailed code's (Northrop Grumman's Eightfold sign-in,
    live, Oct 2026: "Check your email", six "Please enter OTP character" boxes and "Submit"): it sends the
    code and nothing else, so it's pressed after the code, as a "Verify" is (and only where the step's own
    words don't speak of an application: Applier._code_only_submit)."""
    fields = [f for f in data.get("fields") or [] if not f.get("disabled") and not f.get("aside")]
    if not fields or not all(_code_box(f) for f in fields):
        return None
    return next((a for a in data.get("actions") or [] if not a.get("disabled") and not a.get("cookie")
                 and not a.get("aside") and _CODE_SENDS.match(final_text(a.get("text") or "").strip())), None)


def _error_said(e: BaseException) -> str:
    """An error, as the job's log says it: its kind and its first line (a browser's has a call log after)."""
    return f"{type(e).__name__}: " + (str(e).strip().splitlines() or [""])[0][:200]


def _stop_mark(data: dict[str, Any], text: str) -> tuple:
    """A tab as a stop left it, for a try after the site's error: its whole address (query and fragment too), title,
    headings, boxes (each with its value, and whether it's empty) and a digest of its words."""
    return (str(data.get("url") or ""), str(data.get("title") or ""), tuple(str(h) for h in data.get("headings") or []),
            tuple((f.get("id"), str(f.get("value")), is_empty_value(f.get("value"))) for f in data.get("fields") or []
                  if isinstance(f, dict)),
            hashlib.sha1(" ".join((text or "").split()).encode("utf-8", "surrogatepass")).hexdigest()[:16])


def _mark_changed(was: tuple, now: tuple) -> str:
    """How a tab changed since its stop (_stop_mark), in words that say no more than what's seen; "" for not at all."""
    if was == now:
        return ""
    if not was or was[0] != now[0]:
        return "its tab went on to another page after the site's error"
    before = {(f[0], f[1]) for f in was[3]}
    if any(not empty and (fid, value) not in before for fid, value, empty in now[3]):
        return "its boxes were filled in after the site's error"
    return "its page changed after the site's error"


def _tab_mark(data: dict[str, Any]) -> int:
    """A tab as looked at, its address and what's in its boxes: another mark later is someone at work in it."""
    return hash((_bare(data.get("url") or ""),
                 tuple((f.get("id"), str(f.get("value"))) for f in data.get("fields") or [])))


def _page_shape(data: dict[str, Any]) -> tuple[tuple, tuple]:
    """A page's headings and its boxes' labels (sorted): what it is, without its address."""
    return (tuple(data.get("headings") or []),
            tuple(sorted(f.get("label") or "" for f in data.get("fields") or [] if isinstance(f, dict))))


def _page_sig(data: dict[str, Any]) -> tuple:
    """What a page is, near enough: its address, headings and the questions on it."""
    return (_bare(data.get("url") or ""), *_page_shape(data))


def _learn_page_key(data: dict[str, Any]) -> str:
    """_page_sig's headings and labels, without the address, as a short hash (learned.page_key): what a learned press
    is kept by. Never the headings or labels themselves. "" for a page with neither (nothing to know it by: every such
    page of a site would be the same one), where nothing is learned or used."""
    headings, labels = _page_shape(data)
    if not any(str(h).strip() for h in headings) and not any(str(x).strip() for x in labels):
        return ""
    return learned_buttons.page_key(headings, labels)


def _form_shape(data: dict[str, Any]) -> dict[str, Any] | None:
    """A page as formseen keeps it (hashes of its headings and box labels), from a look's data or a run's page_info."""
    headings = [str(h) for h in (data.get("headings") or [])[:8] if str(h).strip() and not _says_wrong(str(h))]
    labels = [clean_label(str(f.get("label") or "")) for f in (data.get("fields") or [])[:150]
              if isinstance(f, dict)]
    return formseen.shape(headings, labels, _own_words())


def _own_words() -> set[str]:
    """The person's own name words (first, last, full, and the start of their email), which a page's heading or label
    may echo ("Welcome back, ..."): formseen never keeps such a heading or label."""
    from .fixtures import NAME_KEYS
    try:
        prof = config.Profile.load()
        values = [str(prof.get(k) or "") for k in NAME_KEYS] + [prof.full_name or ""]
        email = str(prof.get("personal.email") or "")
        values.append(email.split("@")[0] if "@" in email else "")
    except Exception:
        return set()
    return {w.casefold() for v in values for w in re.findall(r"[^\W\d_]+", v) if len(w) >= 3}


def _note_shape(run: "Run", data: dict[str, Any]) -> None:
    """The desk got through this page of the application: kept in the run until the application reaches its review page
    (then formseen.keep). Never in practice by the live check (never_submit)."""
    if config.never_submit() or len(run.form_shapes) >= 60:
        return
    with contextlib.suppress(Exception):
        got = _form_shape(data)
        if got is not None and all(s["page"] != got["page"] for s in run.form_shapes):
            run.form_shapes.append(got)


def _learn_place(run: "Run", url: str) -> str:
    """Where a press is learned and used: the address's place and the job's employer as the tracker names it
    (learned.place_key). "" with no employer known: nothing is learned or used."""
    return learned_buttons.place_key(url, run.company)


def _this_step(data: dict[str, Any]) -> tuple:
    """The step a page is at, told exactly: its site, its headings (but one that says what's wrong) and its boxes'
    names, numbers and all. Shown again at another address, as a site does with what it turned down, it's the same."""
    return host_of(data.get("url") or ""), _step_page(data)[1], tuple(
        norm(str(f.get("label") or "")) for f in data.get("fields") or [])


def _step_place(data: dict[str, Any]) -> tuple:
    """A step as _step_key tells it apart, without the button: its address (steady), its headings and the questions it
    shows. A learned press that leads to one of the steps pressed on in this pass went nowhere new."""
    return (_steady_url(data.get("url")), tuple(data.get("headings") or []),
            questions_shown(data.get("fields") or []))


# The reader's facts about a button that keep it from being learned (the person's press at a stop; _may_learn)
_HAND_FLAGS = ("is_submit", "form_submit", "cookie", "sign_in_form", "account_form", "in_account_form", "site_nav",
               "aside", "disabled", "step_tab")  # (step_tab: a progress bar's own entry, never a step's way on)
# Words never learned, whatever else holds: an agreement, a sign-in, an account, a check (only these words are new here:
# the others are browser.SUBMIT_RE, FINALISH_RE, _SENDS, NAVIGATION_RE, this module's _signs_them_up and
# never._never_for_them, and browser._accepts_cookies)
_NOT_LEARNED = re.compile(r"agree|accept|consent|\bi understand|acknowledg|sign[\s-]?in|log[\s-]?in|"
                          r"create (?:an |my |your )?account|register|verify|captcha", re.I)
# A learned press is allowed, not merely not refused: its words must say it goes on to a step (one of these, as whole
# words) and none of _REFUSED_WORDS (as a word's start) may be among them
_STEP_WORDS = re.compile(r"\b(?:next|continue|proceed|forward|go on|go to|section|step|save (?:and|&) continue|"
                         r"review)\b", re.I)
_REFUSED_WORDS = re.compile(
    r"\b(?:"
    # an end or a send: the application could go in with it (and "application" itself: "Proceed with application")
    r"done|finish|complet|send|submi|appl(?:y|ies|ied)\b|confirm|place|certif|attest|sign|finali[sz]|final\b|"
    r"lodge|e-?sign|application|"
    # a way back, out or past, or something taken away: not the step's way on
    r"back|previous|cancel|exit|skip|delet|remov|withdraw|discard|clear|reset|"
    # away from this application: another job, a list, the site's home, later, a sign-out, or past what it asks
    r"job|opening|position|home|dashboard|later|leave|log ?out|without|anyway|interview|survey|share|forward to\b|"
    r"career|portal|brows|end\b|last\b|verif|"
    r"my\b|all\b|list|search|close|menu|"
    # something added or begun: another block, a file, a test
    r"add|another|upload|attach|start|begin|test|assessment|"
    # another site's sign-in, a bot check, an account or the person's own details
    r"google|linkedin|facebook|apple|indeed|robot|human|log ?in|sign ?in|sign ?up|creat|regist|profile|account|"
    r"continue as\b|"
    # a subscription or alerts, and an answer to a question
    r"subscri|alert|notif|(?:yes|no|ok|okay)\b"
    r")", re.I)
# Words that may be the person's own, never kept: an email, a number, a file's or a site's name, a sentence
_PERSONAL_SHAPE = re.compile(r"@|\d|\.[^\W\d_]")
_MOST_WORDS = 6
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _letters(text: Any, shortest: int = 3) -> set[str]:
    """A text's words of `shortest` letters or more, case aside (a list's: each item's)."""
    if isinstance(text, (list, tuple)):
        return set().union(set(), *(_letters(t, shortest) for t in text))
    return {w for w in re.findall(r"[^\W\d_]+", str(text or "").casefold()) if len(w) >= shortest}


# The profile's keys whose words are the person's own: their names (words of two letters or more), and their email's
# local part, city, employers past and present and schools (three or more)
_NAME_KEYS = ("personal.first_name", "personal.middle_name", "personal.last_name", "personal.preferred_name",
              "personal.preferred_last_name")
_OWN_KEYS = ("personal.address.city", "history.previous_employers", "experience.current_company")


def _personal_words() -> set[str]:
    """The profile's words that are the person's own (_NAME_KEYS, _OWN_KEYS, the email's local part, each work_history
    entry's company and each education_history entry's school), as whole words. None where the profile doesn't
    read."""
    try:
        prof = config.Profile.load()
        email = str(prof.get("personal.email") or "")
        entries = [(e.get("company"), e.get("school")) for k in ("work_history", "education_history")
                   for e in (prof.get(k) if isinstance(prof.get(k), list) else []) if isinstance(e, dict)]
        return set().union(*(_letters(prof.get(k), 2) for k in _NAME_KEYS),
                           *(_letters(prof.get(k)) for k in _OWN_KEYS), _letters(email.split("@")[0]),
                           *(_letters([c, sch]) for c, sch in entries))
    except Exception:
        return set()


def _hand_buttons(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The page's buttons as a learned press is judged on: each one's words and the kinds _HAND_FLAGS name, nothing
    else (no id, no address)."""
    return [{"text": str(a.get("text") or ""), **{k: True for k in _HAND_FLAGS if a.get(k)}}
            for a in data.get("actions") or [] if isinstance(a, dict)]


def _may_learn(button_words: str, buttons_seen: list[dict[str, Any]], personal: set[str] | None = None) -> bool:
    """May a press of this button be learned (kept to be made again), or made again from what was learned? Only a
    button that is the one on its page with those words (case and spaces aside) and that, as the reader saw it, is no
    submit (a form's own only where its words are a step's: browser.NAVIGATION_RE), cookie, sign-in or account
    form's, site navigation, aside or greyed one; whose words say it goes on to a step (_STEP_WORDS) and nothing
    _REFUSED_WORDS names; that pass the checks a press of the desk's own gets (not a Submit, a Finish or a Send, a
    sign-up, what the never list refuses, a cookie's accept) and say nothing of agreeing, accepting, consent,
    understanding, a sign-in, an account, registering, verifying or a CAPTCHA; and that can't be the person's own
    (no @, digit, file's or site's name, nor more than six words, nor a word of their name, email or city:
    `personal`, the profile's when not given)."""
    words = learned_buttons.words_of(button_words)
    if not words:
        return False
    same = [b for b in buttons_seen if isinstance(b, dict) and learned_buttons.same_words(b.get("text"), words)]
    if len(same) != 1:
        return False
    seen = same[0]
    if any(seen.get(k) for k in _HAND_FLAGS if k != "form_submit"):
        return False
    if seen.get("form_submit") and not NAVIGATION_RE.match(str(seen.get("text") or "")):
        return False
    if _STEP_WORDS.search(words) is None or _REFUSED_WORDS.search(words) is not None:
        return False
    if _PERSONAL_SHAPE.search(words) or len(words.split()) > _MOST_WORDS:
        return False
    # (a look-alike letter, a button not in English, or a mark laid over a letter: "Su\u0301bmit")
    if any((c.isalpha() and not c.isascii()) or unicodedata.category(c).startswith("M") for c in words):
        return False
    said = final_text(words)
    if SUBMIT_RE.search(words) or FINALISH_RE.match(said) or _SENDS.match(said):
        return False
    if _signs_them_up({"text": words}) or _never_for_them(said) is not None or _accepts_cookies(words, words, True):
        return False
    if _NOT_LEARNED.search(words) is not None:
        return False
    return not _letters(words, 2) & (_personal_words() if personal is None else personal)


# A sign-up in words _SIDE_BOX doesn't know (the fourth review's): wider here than there, where a wide list would
# take an application's own boxes for a sign-up's; here a miss only means a press isn't learned
_LEARN_SIDE = re.compile(r"mailing list|keep me (?:posted|updated|informed)|stay in touch|\bupdates\b|"
                         r"(?:hear|know) about (?:new |other |future |similar )?(?:roles|jobs|openings|opportunit)|"
                         r"(?:roles|jobs|openings|opportunities) like this", re.I)
_BOX_WORDS = ("label", "section", "sublabel")  # (where a box's own words are)


def _further_step(data: dict[str, Any], text: str) -> bool:
    """Does this page show a further step of an application, the positive sign a press went on to one and sent nothing?
    A step's way on (_FORWARD: Next, Continue, Save and Continue; enabled, no submit, not the site's navigation)
    beside a box of the application's to fill (_application_boxes: not a job-alert sign-up's, a greyed-out one, a
    language picker or a search box; Save and Continue even with none), or a progress bar short of its last step.
    Never a page with a password box or a sign-in or account form's button, one with a sign-up for job alerts or
    the like on it, or one that thanks the person for applying (whatever it asks next).
    A box with only a Submit under it is none: a survey after the application went in looks the same
    as the form's last page, so a press that leads there is not learned. Not proof the page is this job's
    application: the caller checks that apart (_own_place)."""
    actions = [a for a in data.get("actions") or [] if isinstance(a, dict)]
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
    if any(a.get("sign_in_form") or a.get("account_form") or a.get("in_account_form") for a in actions) or any(
            f.get("kind") == "password" for f in fields):
        return False
    # a sign-up for job alerts, a newsletter or a talent community anywhere on the page (what a page shows once the
    # application has gone, beside a Continue): no sign of a step, whatever else is there
    def side(words: str) -> bool:
        return bool(_SIDE_BOX.search(words) or _LEARN_SIDE.search(words))

    if (any(side(str(h)) for h in data.get("headings") or [])
            or any(a.get("aside") or side(str(a.get("text") or "")) for a in actions)
            or any(f.get("aside") or side(" ".join(str(f.get(k) or "") for k in _BOX_WORDS)) for f in fields)):
        return False
    if CONFIRMATION_RE.search(text or ""):
        return False  # (it thanks the person for applying, whatever it asks next: a survey, "check your email")
    if any(int(m[1]) < int(m[2]) for h in data.get("headings") or [] for m in _STEP_OF.finditer(str(h))):
        return True
    ours = {id(f) for f in _app_fields(data)}
    boxes = [f for f in _application_boxes({**data, "fields": fields, "actions": actions})
             if id(f) in ours and f.get("kind") != "search"
             and not re.search(r"\bsearch|\bkeywords?\b", f"{f.get('label') or ''} {f.get('name') or ''}", re.I)]
    ways = [final_text(str(a.get("text") or "")) for a in actions if not a.get("disabled") and not a.get("is_submit")
            and not a.get("same_page") and not a.get("site_nav") and not a.get("aside") and not a.get("step_tab")]
    return any(_FORWARD.match(t) and (boxes or t.lower().startswith("save")) for t in ways)


# What an application's last page is known by, and a survey after it isn't: its headings, its Submit's words, its boxes
_REVIEWS = re.compile(r"^\W*(?:final )?(?:review|summary)\W*$|\breview (?:and|&|your (?:application|answers|details|"
                      r"information))\b|\bapplication (?:review|summary)\b", re.I)
_SENDS_IT = re.compile(r"^(?!.*\b(?:another|new|view|withdraw)\b).*\bapplication\b", re.I)
_ONLY_IT_ASKS = re.compile(r"r[e\u00e9]sum[e\u00e9]|\bcv\b|authori[sz]ed to work|sponsor", re.I)


# The job systems whose application ends in a button that says it sends it, known from the review pages the live checks
# reached there: a step's Next or Continue on one never does. (Phenom's says it for itself, step by step: PHFF_JS)
_SUBMITS_LAST = frozenset({"workday", "oracle_hcm", "successfactors", "eightfold", "ukg", "csod", "brassring",
                           "jobvite", "applicantstack", "neogov", "greenhouse", "lever"})
# Where a page says which of its steps it is ("Step 2 of 4", "Section 1/3"); never a list's "Page 1 of 9"
_WHICH_STEP = re.compile(r"\b(?:step|section|part)\s+(\d{1,2})\s*(?:of|/)\s*(\d{1,2})\b", re.I)
# A step of a progress bar that comes after the application went in
_ONCE_SENT = re.compile(r"^\W*\d*\W*(?:all )?(?:done|complete[d]?|finish(?:ed)?|confirmation|submitted|success|"
                        r"thank(?:s| you).*)\W*$", re.I)


def _another_follows(data: dict[str, Any], button: dict[str, Any], words: str, left: list[str] | None) -> bool:
    """Does the page (`words`, its whole text, and `left`, its progress bar's steps after the current one, None where it
    has none) say that another step of the application follows this step's button, so that pressing it sends nothing? In
    doubt, no."""
    if button.get("step_follows") or _REVIEWS.search(final_text(str(button.get("text") or ""))):
        return True  # (Phenom's own form says so; or it's a button to the review page)
    said = [(int(m[1]), int(m[2])) for h in data.get("headings") or [] for m in _STEP_OF.finditer(str(h))]
    said = said or [(int(m[1]), int(m[2])) for m in _WHICH_STEP.finditer(words)]
    if said:
        return all(at < of for at, of in said)
    if left is not None:
        return any(not _ONCE_SENT.match(name) for name in left)
    frame = re.match(r"f\d+-", str(button.get("id") or ""))
    at = (data.get("frame_urls") or {}).get(frame[0] if frame else "") or data.get("url") or ""
    return detect_ats(str(at)) in _SUBMITS_LAST


def _goes_on_with_it(data: dict[str, Any], text: str) -> bool:
    """Does this page show that the application is still being filled, so the press before it sent nothing: a further
    step (_further_step), or the last page with its Submit still to press? A survey after the application went in has a
    Submit too, so its page must say what it is: the Submit names the application, a heading says Review or which step
    it is, or it asks for what only an application does (a resume, whether the person may work there)."""
    if _further_step(data, text):
        return True
    button = its_submit(data)
    if button is None or CONFIRMATION_RE.search(text or "") or any(
            f.get("kind") == "password" for f in data.get("fields") or []):
        return False
    return bool(_SENDS_IT.search(str(button.get("text") or "")) or step_numbers(data)
                or any(_REVIEWS.search(str(h)) for h in data.get("headings") or [])
                or any(_ONLY_IT_ASKS.search(str(f.get("label") or "")) for f in _application_boxes(data)))


def _day_said(day: str) -> str:
    """A learned day ("2026-11-11") as "Nov 11"; the day as it is where it isn't one."""
    try:
        year, month, date = (int(x) for x in day.split("-"))
        return f"{_MONTHS[month - 1]} {date}"
    except (ValueError, IndexError):
        return day


# A requisition's id at the end of a posting's address (Workday's ".../job/<place>/<title>_R12345", "_JR-0012345")
_REQ_IN_PATH = re.compile(r"_([A-Za-z]{0,6}-?\d[\w-]*)/?$")


def _own_draft(action: dict[str, Any], data: dict[str, Any], job_url: str) -> bool:
    """Is a saved draft's Continue Application this job's (issue #112, note 38's review)? On the job's own page (its
    address, and the job ids in its query, the job's), or its link going on from the job's address or naming the job's
    id (Workday's ".../<title>_<req id>/apply"). Not on any other page with one draft's button on it (a candidate home,
    a sidebar): whose it is isn't known there."""
    if not job_url:
        return False
    page, href = str(data.get("url") or ""), str(action.get("href") or "")

    def steady(url: str) -> str:
        return _bare(url).rstrip("/").lower()
    if steady(page) == steady(job_url) and _job_ids(page) == _job_ids(job_url):
        return True
    if not href:
        return False
    if steady(href) == steady(job_url) or steady(href).startswith(steady(job_url) + "/"):
        return True
    ids = set(_job_ids(job_url).values())
    if m := _REQ_IN_PATH.search(urlparse(job_url).path):
        ids.add(m.group(1))
    # (an id of 4 characters or more, as a whole part of the link: one of its path's parts, or what follows a part's
    # last "_" (Workday's "<title>_<req id>"), or a query value; a "2" from an address ending "_2" is no job's id, and a
    # link's "?step=2" isn't it: the review)
    ids = {i.lower() for i in ids if len(i) >= 4}
    parts = urlparse(href)
    segments = [s.lower() for s in parts.path.split("/") if s]
    pieces = set(segments) | {s.rsplit("_", 1)[-1] for s in segments} | {v.lower() for _, v in parse_qsl(parts.query)}
    return bool(ids & pieces)


# A job's id in a link to an application, by its query's key: those of a job's page, and Phenom's jobSeqNo
_LINK_JOB_KEY = re.compile(_ONE_JOB_KEY.pattern + r"|(?:job_?)?(?:job|seq|req|requisition|posting|vacancy|position|"
                           r"opening)(?:_?seq)?_?(?:no|num|number|id|code|ref)?", re.I)
# ...or by its path (".../job/R12345/apply", ".../jobs/12345"): never a place's or a title's words
_LINK_JOB_PATH = re.compile(r"/jobs?/([A-Za-z]{0,20}\d\w*)(?=/|\.\w+$|$)", re.I)
# ...or anywhere in its path, where it's a long number or a requisition's ("9990001-line-cook", "Line-Cook_R9990001",
# "9990001.html"); never a postcode after its state ("Tempe-AZ-85281")
_LINK_LONG_ID = re.compile(r"(?<![A-Za-z0-9])((?:[A-Za-z]{1,4})?\d{5,})(?![A-Za-z0-9])")
_LINK_POSTCODE = re.compile(rf"(?<=[-/])(?:{'|'.join(autofill.US_STATES)})-\d{{5}}(?=[-/]|$)")


def _named_jobs(url: str, whole: bool = False) -> set[str]:
    """The jobs' ids an address names, in its query or its path (`whole`: every part of its path with a digit too, and
    what follows a part's last "_": a posting's own address, whose id stands anywhere in it), and in what follows its
    "#", read as an address of its own ("#jobSeqNo=...", a page app's "#/jobs/9990001/apply")."""
    parts = urlparse(url)
    if part := parts.fragment.lstrip("!/"):
        inner = part if re.match(r"[^/=]*[/?]", part) or "=" not in part else f"?{part}"
        more = _named_jobs(urlparse(f"https://x.example/{inner}")._replace(fragment="").geturl(), whole)
    else:
        more = set()
    ids = {v for k, v in parse_qsl(parts.query) if _LINK_JOB_KEY.fullmatch(k) and re.search(r"\d", v)}
    ids |= set(_LINK_JOB_PATH.findall(parts.path)) | set(
        _LINK_LONG_ID.findall(_LINK_POSTCODE.sub("", parts.path.replace("_", "/"))))
    if whole:
        said = [s for s in parts.path.split("/") if re.search(r"\d", s)]
        ids |= {*said, *(s.rsplit("_", 1)[-1] for s in said)}
    return {i.casefold() for i in ids} | more


def _names_a_job(href: str) -> bool:
    """Does a link name a job by a job's own key or path ("?jobId=80012", "/job/80012/apply"), not only by a number that
    may be an employer's or an application's ("/c/10442/apply/15", "/application/55512/start", "?id=77120")?"""
    parts = urlparse(href)
    return bool(_LINK_JOB_PATH.search(parts.path)) or any(
        k.lower() != "id" and _LINK_JOB_KEY.fullmatch(k) and re.search(r"\d", v) for k, v in parse_qsl(parts.query))


def _names_another_job(href: str, job: dict[str, Any], form_at: str = "") -> bool | None:
    """Does this link to an application name a job by its id, and not this one? This one's ids are those of its
    addresses in the tracker, its own there, and of the first form filled for it (`form_at`: the site's own id, which
    a posting's address may not hold). One id may hold the other whole, a site's letters around it (Phenom's jobSeqNo
    "EXUSR12345EXTERNALENUS" for R12345). None where the link names one and none of this one's is known."""
    said = _named_jobs(href)
    own = {i for k in ("url", "apply_url") for i in _named_jobs(str(job.get(k) or ""), whole=True)}
    own |= _named_jobs(form_at, whole=True) | {str(job.get("external_id") or "").strip().casefold()} - {""}

    def same(a: str, b: str) -> bool:
        short, long = sorted((a, b), key=len)
        return short == long or len(short) >= 4 and bool(
            re.search(rf"(?<!\d){re.escape(short)}(?!\d)", long)) and bool(re.search(r"\d", short))
    return False if not said else None if not own else not any(same(a, b) for a in said for b in own)


@functools.lru_cache(maxsize=256)
def _a_jobs_title(said: str) -> bool:
    """Does a heading name a job, by the titles the desk knows (the title ideas': "Line Cook, Store 12")?"""
    return any(hourly_title_matches(said, [title]) for titles in TITLE_IDEAS.values() for title in titles)


# Five Guys' Phenom's own words after its short first form, over the link to the rest of it
_NEXT_IS_THE_REST = re.compile(r"\bnext step is to complete (?:the|your) application\b", re.I)


def _after_own_form(run: Run, action: dict[str, Any], data: dict[str, Any], text: str = "",
                    own_id: bool = False) -> bool:
    """A link to fill out the application on the page that follows this job's own short form (Five Guys' Phenom): the
    desk has filled a form for this job, the page has that one such link, and something on it says the link is this
    job's: its id in the link (`own_id`), its title in a heading, or the site's own words that the next step is to
    complete the application, each but the first with no heading that names another job. Any other is the person's.
    Never a kept draft's words ("Complete Your Application"), nor one of several, as a candidate home lists them, nor
    on a page that says the application went in."""
    if not run.seen_form or _is_draft(action) or confirmations(text) \
            or sum(1 for a in data.get("actions") or [] if a.get("way_link")) != 1:
        return False
    if own_id:
        return True
    heads = [str(h) for h in data.get("headings") or []]
    if any(_a_jobs_title(h) and not _names_job(h, run.title) for h in heads):
        return False
    return bool(_NEXT_IS_THE_REST.search(" ".join(text.split()))) or any(_has_title(h, run.title) for h in heads)


# (words that don't tell a job's title written one way from it written another)
_NOT_OF_A_TITLE = frozenset("a an and at for in of on or the to with".split())


def _its_title(said: str, job_title: str) -> bool:
    """Is this the job's title, or that written otherwise: one's words all in the other's, but for a store's number and
    how senior is spelled ("Barista, Chandler AZ" for "Barista - Chandler, AZ", "Senior ..." for "Sr. ...")?"""
    def words(x: str) -> set[str]:
        return {{"sr": "senior", "jr": "junior"}.get(w, w) for w in norm(x).split()
                if w not in _NOT_OF_A_TITLE and not w.isdigit()}
    a, b = words(said), words(job_title)
    return _names_job(said, job_title) or bool(a and b) and (a <= b or b <= a)


def _has_title(said: str, job_title: str) -> bool:
    """Does a heading hold the job's whole title?"""
    return len(job_title.split()) > 0 and len(said.split()) >= len(job_title.split()) and _names_job(said, job_title)


# (the line after it, where it could be a title: no sentence)
_APPLYING_FOR = re.compile(r"\b(?i:you(?:['\u2019]re| are) applying (?:for|to))\b[\s:\u2013\u2014-]*"
                           r"([A-Z0-9][^\n]{2,120}(?<![.?!\s]))[ \t]*(?:\n|$)")


def _headed_by_another(data: dict[str, Any], text: str, job_title: str) -> str:
    """The other job an application's page says it's for, in its "You are applying for ..." or in a heading that names
    a job where none names this one, or ""."""
    if not job_title.strip():
        return ""
    said = [m.strip() for m in _APPLYING_FOR.findall(text or "") if not re.match(r"I\b", m)]
    heads = [str(h) for h in data.get("headings") or []]
    if any(_names_job(x, job_title) for x in [*said, *heads]):
        return ""
    return next((x for x in [*said, *(h for h in heads if _a_jobs_title(h))]), "")


def _turned_away_page(data: dict[str, Any], text: str) -> str:
    """A page that is only a refusal of the browser, said in its words: its whole text, where that's short and a
    refusal's words alone ("403 Forbidden" with no heading: UKG Pro's sign-in for Nikon Precision and UCT, run 147, and
    the desk took it for a blank page and loaded it again twice), or else a firewall's "Request not processed" or a bare
    403 or 406 for its title on a page with nothing else on it. "" when it isn't one, and on a page with a bot check
    (the person's: said as one)."""
    if data.get("captcha") or data.get("challenge"):
        return ""
    words = re.sub(r"\s+", " ", text or "").strip()
    if len(words) <= 80 and _TURNED_AWAY.search(words):
        return words
    title = str(data.get("title") or "").strip()
    if _REQUEST_REFUSED.match(title) and not _app_fields(data) and not data.get("actions") and len(words) <= 200:
        return title
    if (_TURNED_AWAY_CODE.match(title) and not _app_fields(data) and not data.get("actions")
            and not data.get("headings") and len(words) <= 80):
        return title
    return ""


def _nothing_drawn(data: dict[str, Any], text: str, job_title: str = "") -> bool:
    """A page with nothing drawn on it: no headings, boxes (but its own language picker) or buttons (Eightfold's apply
    page, issue #112, note 40: its app shell, and no form), and nothing in its words that says why. Never a bot check
    or a CAPTCHA (the person's), nor a page whose words are its own message: a posting closed, an error the page shows
    or the site's own error page, a confirmation, an application sent before, the browser turned away."""
    if _app_fields(data) or data.get("actions") or data.get("headings") or data.get("captcha") \
            or data.get("challenge") or data.get("empty_frame") or any(_errorish(e) for e in data.get("errors") or []) \
            or _turned_away_page(data, text):
        return False
    said = (text or "")[:3000]
    return not (_BOT_BADGE.search(said) or _BOT_TEXT.search(said) or _ROBOT.search(said) or _closed_notice(data, said)
                or _gone_notice(data, said)
                or _maintenance_page(data, job_title) or _ERROR_PAGE.search(said) or _SPENT_PAGE.search(said)
                or _REFRESH_ASKED.search(said) or _CONTENT_MISSING.search(said) or confirmations(said)
                or _applied_before(data, said))


@tally.timed("answer")
async def _load_again(page: Any) -> None:
    """Load a page again by its address: a fresh GET, so nothing a form's POST sent is sent again, as a reload of the
    page that POST answered would. One whose address has a fragment (a single-page app's route, which a visit to the
    same address wouldn't load again) is reloaded."""
    with contextlib.suppress(Exception):
        if urlsplit(page.url).fragment:
            await page.reload(wait_until="load")
        else:
            await page.goto(page.url, wait_until="load")


# A maintenance page's own words, as its title or a heading: Edward Jones' careers site's "Temporarily Offline: Security
# Maintenance Underway" (the accounts check's run 155, Oct 21), "We're down for scheduled maintenance". Read only on a
# page with nothing to fill or press, never as a posting's words (the review of 5d4aee6): a kind of maintenance from
# this list only ("Under Car Maintenance Technician" is a job), no line shut down for it, and offline as the page's
# own first words or the site's
_DOWN_KIND = (r"(?:(?:scheduled|planned|routine|system|site|emergency|security|unscheduled|technical|server|essential)"
              r" )?")
_DOWN_WORDS = re.compile(
    rf"(?:(?<!shut )\bdown for {_DOWN_KIND}|\bunder(?:going)? {_DOWN_KIND})maintenance\b"
    r"|\bmaintenance (?:is )?(?:underway|in progress)\b"
    r"|^\s*temporarily offline\b|\b(?:(?:this |our )?(?:web)?site is|we(?:'re|\u2019re| are)) (?:currently )?"
    r"temporarily offline\b"
    # (the site's own: BrassRing's "The application is currently unavailable for scheduled maintenance.", run 176;
    # never "equipment unavailable for maintenance" in a posting)
    rf"|\b(?:(?:web)?site|application|system|portal|service)(?: is| are)? (?:currently |temporarily )?unavailable "
    rf"(?:for|due to) {_DOWN_KIND}maintenance\b", re.I)


def _names_job(said: str, job_title: str) -> bool:
    """Whether a page's title or heading is the job's own title, holds it (a posting's "<its title> | <employer>
    Careers") or is held in it, whatever the case and spacing: the posting's words, never the site's notice."""
    own, said = (" ".join(x.casefold().split()) for x in (job_title, said))
    return bool(own and said) and bool(re.search(rf"(?<!\w){re.escape(own)}(?!\w)", said)
                                       or re.search(rf"(?<!\w){re.escape(said)}(?!\w)", own))


def _maintenance_page(data: dict[str, Any], job_title: str = "") -> str:
    """A site down for maintenance, said in a few words for the person ("it sent the job to <its address>", "its page
    says “...”"), or "" when the page isn't one. The job sent on to a page named for it (Workday's
    community.workday.com/maintenance-page, asml.com/en/maintenance's "We'll be back.", live, Oct 2026); and, on a
    page with nothing to fill or press, to the index of a folder or a file named for it at its host's top (Edward Jones'
    careers site, sent to its host's cdn-static.findly.com/maintenance/index.html in run 155: read as a page with no
    way on, reloaded, then said as a step button not found), or a page whose title or heading says it (_DOWN_WORDS) and
    isn't `job_title`, the job's own (Run.title), wherever it is; or one of its notices (a heading too long to be kept
    as one, an alert or a banner: never a posting's paragraphs) in a sentence or line of its own (BrassRing's one
    heading: run 176, said as a posting that may have been taken down)."""
    url = data.get("url") or ""
    path = urlparse(url).path.rstrip("/")
    if re.fullmatch(r"maintenance(?:-page)?|outage", path.rsplit("/", 1)[-1], re.I):
        return f"it sent the job to {_bare(url)}"
    if _app_fields(data) or any(not a.get("cookie") for a in data.get("actions") or []):
        return ""  # (something to fill or press: a page of the site's that works, a posting for maintenance work)
    # (or a file named for it there: Workday's static.community.workday.com/maintenance-page.html, run 160)
    if re.fullmatch(r"/(?:maintenance(?:-page)?|outage)(?:/(?:index|default))?\.\w+", path, re.I):
        return f"it sent the job to {_bare(url)}"  # (never a folder of postings: /jobs/maintenance/index.html)
    said = next((t.strip() for t in (data.get("title"), *(data.get("headings") or []))
                 if isinstance(t, str) and _DOWN_WORDS.search(t) and not _names_job(t, job_title)), "")
    if not said:
        said = next((s.strip() for n in data.get("notices") or [] if isinstance(n, str)
                     for s in re.split(r"(?<=[.!?])\s+|\n+", n)
                     if _DOWN_WORDS.search(s) and not _names_job(s, job_title)), "")
    return f"its page says \u201c{_short(said)}\u201d" if said else ""


def _sent_already(data: dict[str, Any], text: str, moved: bool, title: str = "", place: str = "") -> str:
    """The page's own words that this application has gone (a confirmation, on a page the tab `moved` on to, not a
    step of the form that thanks the person; or the job's page saying it was applied to), or "" when it doesn't."""
    if moved and (gone := sorted(confirmations(text))) and not _mid_application(data, text):
        return gone[0]
    return _applied_before(data, text, title, place)


# ------------------------------- helpers: entry blocks, applied before, closed
# A block's own Delete, and nothing else's ("Delete Military Experience 2", "Delete Job Reference 1" aren't a job's)
_BLOCK_KINDS = {"work": r"(?:work|employment|professional)\s+(?:experience|history)|employment|experience",
                "education": r"education(?:al)?(?:\s+(?:history|background))?"}


_TEXTLIKE_KINDS = {"text", "textarea", "select", "combobox", "listbox"}  # (a box whose value says who filled it)


def _block_key(name: str) -> str:
    """A block's name as words alone ("WORK EXPERIENCE #2" is "work experience 2"), as the form reader's ENTRIES_JS keys
    them."""
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _own_delete(deletes: list[dict[str, Any]], block: str) -> dict[str, Any] | None:
    """A block's own Delete: one that names the block, else the only Delete in it that names nothing else (not a file's
    or a pill's)."""
    own = [a for a in deletes if a.get("section") == block]
    bare = [a for a in own if not a.get("names_other")]
    return next((a for a in own if a.get("names_block")), bare[0] if len(own) == 1 and bare else None)


def _blocks_by_delete(data: dict[str, Any], section: str) -> int:
    """How many of a section's blocks the page shows, by their own numbered Delete ("Delete Education 2"), or Edit of a
    saved one (UKG Pro's "Edit Education Item 1": Nikon, UCT and Desert Financial, run 49)."""
    kind = re.compile(rf"^(?:delete|remove|edit)\s+(?:{_BLOCK_KINDS.get(section, section)})\s+(?:item\s+)?(\d+)\s*$",
                      re.I)
    return len({m.group(1) for a in data.get("actions") or [] if (m := kind.match(final_text(a.get("text") or "")))})


def _applied_before(data: dict[str, Any], text: str, title: str = "", place: str = "") -> str:
    """The page's own words that this job was applied to already, or "" when it doesn't say so: the sentence that says
    it. A question on the form that asks it ("Have you already applied for this position?") isn't that. Words that
    name no job count only in the page's own notices (its errors and alerts, banners, headings: formjs' `notices`,
    never a card in a list of postings) or as the page's whole message; words that name a job by its title only where
    that's this job's (`title`, at its `place`). A notice in a card of its own counts only where the jobs the card
    names (its links and headings) are this one (formjs' `card_notices`: the review of fix-ready-check, round 3)."""
    labels = " ".join(str(f.get("label") or "") for f in data.get("fields") or []).lower()
    notices = [str(n) for n in [*(data.get("errors") or []), *(data.get("notices") or []),
                                *(data.get("headings") or [])] if n]
    notices += [str(c.get("text") or "") for c in data.get("card_notices") or []
                if isinstance(c, dict) and c.get("text")
                and all(_same_title(str(n), title, place) for n in c.get("names") or [])]
    whole = len(" ".join((text or "").split())) < 300  # (a page whose words are its message alone)
    for said, alone in [*((n, True) for n in notices), (text or "", whole)]:
        said = re.sub(r"[ \t\xa0]+", " ", said.replace("\u2019", "'"))
        for m in _APPLIED_BEFORE.finditer(said):
            begun = max(said.rfind(c, 0, m.start()) for c in ".!?")
            line = said.rfind("\n", 0, m.start())
            if line > begun and not _WRAPPED.search(said[:line]):
                begun = line  # a line of its own (under a heading), not one sentence wrapped onto the next
            if m.group(0).lower() in labels or not re.fullmatch(r"[\s\W]*", said[begun + 1:m.start()]):
                continue  # a question on the form, or a sentence that only supposes it ("If you have already…")
            if m.group("bare") and not alone and not _under_title(data, said, m.start(), title, place):
                continue  # (naming no job, in a page's words that may be a list's: "Similar jobs" cards)
            if m.group("named") is not None and not _same_title(m.group("named"), title, place):
                continue  # (another job's: "You have already applied for Process Technician." on this one's page)
            if _APPLY_LIMIT.search(" ".join([m.group(0), *re.split(r"(?<=[.!?])\s+", said[m.end():m.end() + 300],
                                                                   maxsplit=2)[:2]])):
                continue  # a limit on how many it takes ("You have already applied. You may apply to 3 jobs…")
            # (that sentence alone, within its own line: never the rest of the page after it)
            line_end = said.find("\n", m.end())
            line_end = len(said) if line_end < 0 else line_end
            start, end = max(said.rfind(".", 0, m.start()) + 1, line + 1), said.find(".", m.end(), line_end)
            return " ".join(said[start:end + 1 if end >= 0 else line_end].split())[:200]
    return ""


_ON_DATE = re.compile(r"\s+on\s+(?:\w+\.? \d{1,2},? \d{4}|\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})\s*$", re.I)
_PLACE_TAIL = re.compile(r"[A-Za-z][A-Za-z .'-]*,\s*[A-Za-z][A-Za-z .]*|remote|hybrid", re.I)
_THE_POSITION = re.compile(r"^the\s+(.+?)(?:\s+(?:position|job|role|opening|posting|requisition|vacancy))?$", re.I)


# A heading over other postings than the job's ("Similar jobs", "You may also like")
_SIMILAR = re.compile(r"\b(?:similar|recommended|related|suggested|you (?:may|might) also like|other (?:jobs|openings|"
                      r"positions|roles|opportunities)|more (?:jobs|openings|positions|roles|opportunities))\b", re.I)


def _under_title(data: dict[str, Any], text: str, at: int, title: str, place: str = "") -> bool:
    """Is a place in the page's words under the job's own title as its main heading, with no other heading between
    ("Equipment Technician" then "You have already applied.")? Never under a heading over other postings ("Similar
    jobs"), nor under another posting's heading that's the same title (a similar job's): the first heading that's the
    job's title is the one (the reviews of fix-ready-check, rounds 2 and 3)."""
    headings = {" ".join(str(h).split()) for h in data.get("headings") or [] if str(h or "").strip()}
    lines = [" ".join(x.split()) for x in text[:at].split("\n")]
    if any(len(line) < 60 and _SIMILAR.search(line) for line in lines):
        return False
    heads = [(i, line) for i, line in enumerate(lines) if line in headings]
    if not heads:
        return False
    first = next((i for i, line in heads if _same_title(line, title, place)), None)
    return first is not None and heads[-1][0] == first


def _same_title(named: str, title: str, place: str = "") -> bool:
    """Is a job a page names by its title this job ("Field Service Engineer (R1234)" for "Field Service Engineer"):
    the same title as two sites agree on one (tracker.title_key), less any part in brackets, a date it was applied on
    ("… on 10/12/2026"), "the … position" around it, and a place after a dash ("… - Chandler, AZ") where the tracker's
    title has none, when it's the job's own `place` or the job gives none (the reviews of fix-ready-check, rounds 2
    and 3: a Tempe job's isn't a Chandler one's)."""
    def key(said: str) -> str:
        return title_key(re.sub(r"\([^)]*\)", " ", said))
    want = key(title)
    if not want:
        return False
    said = _ON_DATE.sub("", named.strip())
    for form in {said, (m.group(1) if (m := _THE_POSITION.match(said)) else said)}:
        if key(form) == want:
            return True
        # (less a place after a dash, "City, ST" or "Remote", never another word of a title: "\u2026 - Senior")
        parts = re.split(r"\s+[-\u2013\u2014|]\s+", form)
        if (len(parts) > 1 and key(" - ".join(parts[:-1])) == want and _PLACE_TAIL.fullmatch(parts[-1].strip())
                and (not place.strip() or (city := city_key(place)) is not None and city_key(parts[-1]) == city)):
            return True
    return False


def _closed_notice(data: dict[str, Any], text: str) -> str:
    """The page's own words that its posting has closed, or "" when it doesn't say so: the sentence that says it, within
    the element that says it (the page's text puts each element of its own on a line of its own). Never the page's
    header and menus before it: SuccessFactors' "Sorry, this position has been filled.", a paragraph of its own, was
    quoted with the 200 characters of the site's header and navigation above it, to the first comma (issue #112, note
    39)."""
    for said in list(data.get("errors") or []) + [text or ""]:
        for m in _CLOSED.finditer(said):
            line = said.rfind("\n", 0, m.start()) + 1
            line_end = said.find("\n", m.end())
            line_end = len(said) if line_end < 0 else line_end
            start, end = max(said.rfind(".", 0, m.start()) + 1, line), said.find(".", m.end(), line_end)
            before = said[start:m.start()]
            if _CLOSED_IF.search(said[start:m.end()]) or _CLOSED_HOW.match(said[m.end():line_end]) \
                    or before.count("(") > before.count(")"):
                # (a condition, how a posting is filled, what a board is closed for, or an aside about another)
                continue
            return " ".join(said[start:end + 1 if end >= 0 else line_end].split())[:200]
    return ""


def _ended_notice(data: dict[str, Any], text: str) -> str:
    """The page's own sentence that the site has ended this application over what the applicant answered, or "" when it
    doesn't say so (_APPLICATION_ENDED), within its own line and sentence, 200 characters at most. Never with a
    condition in its sentence ("If you do not meet the minimum requirements, ..."). Only the last stop of a step
    reads it, inside the application with no boxes left."""
    if confirmations(text or ""):  # (a page that says the application went in is never an ending of this kind)
        return ""
    for said in list(data.get("errors") or []) + [text or ""]:
        for m in _APPLICATION_ENDED.finditer(said):
            if m.group("soft") and not _TURNED_SIGN.search(text or said):
                continue
            line = said.rfind("\n", 0, m.start()) + 1
            line_end = said.find("\n", m.end())
            line_end = len(said) if line_end < 0 else line_end
            start = max(*(said.rfind(c, 0, m.start()) + 1 for c in ".!?"), line)
            ends = [i for i in (said.find(c, m.end(), line_end) for c in ".!?") if i >= 0]
            end = min(ends) if ends else line_end - 1
            if _TURNED_IF.search(said[start:end + 1]):
                continue
            return " ".join(said[start:end + 1].split())[:200]
    return ""


def _gone_notice(data: dict[str, Any], text: str) -> str:
    """The page's own words that the page (or the job) being looked for isn't there, or "" when it doesn't say so: the
    sentence that says it, within its own line, as _closed_notice finds one. Never after a condition in its sentence
    ("If the page you are looking for doesn't exist, ..."), nor one that also says to sign in."""
    for said in list(data.get("errors") or []) + [text or ""]:
        for m in _GONE.finditer(said):
            line = said.rfind("\n", 0, m.start()) + 1
            line_end = said.find("\n", m.end())
            line_end = len(said) if line_end < 0 else line_end
            start, end = max(said.rfind(".", 0, m.start()) + 1, line), said.find(".", m.end(), line_end)
            sentence = said[start:end + 1 if end >= 0 else line_end]
            if _CLOSED_IF.search(said[start:m.end()]) or _SIGN_IN_WORDS.search(sentence):
                continue
            return " ".join(sentence.split())[:200]
    return ""


def _blocks(section: str, have: int, wanted: int) -> str:
    """"1 of your 3 jobs", "0 of your 1 school": a section's blocks on the page against the profile's entries."""
    what = "job" if section == "work" else "school"
    return f"{have} of your {wanted} {what}{'' if wanted == 1 else 's'}"


def _short_said(site: str, short: dict[str, tuple[int, int]]) -> str:
    """The card for sections left short by a covered Add button: what is there, and what to do."""
    names = " and ".join(_blocks(s, *n) for s, n in short.items())
    return (f"{_cap(site)} shows only {names}: the Add button is covered by something on the page, so the rest weren't "
            "added. Press Add in the desk's browser window until all are there (the desk fills them in), or close "
            "what covers it, then press Carry on. Pressing Carry on with nothing added goes on without them.")


# --------------------------------------------------------- helpers: whose mail
def _cap(text: str) -> str:
    """A sentence's first letter in capitals, the rest as it was."""
    return text[:1].upper() + text[1:]


def _possessive(name: str) -> str:
    """A name as its owner: "Deloitte" -> "Deloitte's"; "Texas Instruments" -> "Texas Instruments'"; a name already in
    that form ("Phoenix Children's", with ' or ’) as it is; "" for no name."""
    name = name.strip()
    if not name or name.lower().endswith(("'s", "\u2019s")):
        return name
    last = name.split()[-1]
    acronym = len(last) > 1 and last.isalpha() and last.isupper()  # (CVS's, UPS's: said as letters)
    return name + ("'" if name.endswith(("s", "S")) and not acronym else "'s")


def _whose(run: Run, data: dict[str, Any]) -> str:
    """Whose page the person is on, as an owner: a job board's ("Indeed's") when the page is on one
    (ats.job_board(data url, else run.url)), else the employer's (_possessive(run.company)), else "the site's"."""
    board = job_board(data.get("url") or run.url or "")
    if board in JOB_BOARDS:
        return _possessive(JOB_BOARDS[board])
    return _possessive(run.company) or "the site's"


def _site(run: Run, data: dict[str, Any]) -> str:
    """The page's site as a subject: "Indeed's site" on a job board, "Deloitte's site", or "the site". Never the job
    system's name: that is said only where the person needs it (_password_said)."""
    whose = _whose(run, data)
    return "the site" if whose == "the site's" else f"{whose} site"


def _said_of(words: str) -> str:
    """An agreement's own words for a card, cut at a word past AGREEMENT_SAID characters."""
    return words if len(words) <= AGREEMENT_SAID else words[:AGREEMENT_SAID].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def _gives_up_said(words: str, signed: bool = False) -> str:
    """What an agreement that gives up a right does, in plain words, by what it says (review_check.signs_away's: over
    a signature, `signed`, also one that isn't among an application's own statements)."""
    return ("has disputes decided by an arbitrator instead of a court" if _never_for_them(words, only={"arbitration"})
            else "gives up a legal right of yours" if _never_for_them(words, only={"waiver"})
            else "may bind you to more than an application's usual statements do" if signed
            else "may give up a legal right of yours")


def _boxes_named(boxes: Iterable[dict[str, Any]]) -> str:
    return ", ".join(dict.fromkeys(f"“{_short(str(f.get('label') or ''))}”" for f in boxes))


def _is_a_date(f: dict[str, Any]) -> bool:
    return bool(f.get("date") or f.get("kind") == "date" or re.search(r"\bdate\b", str(f.get("label") or ""), re.I))


def _site_of(url: str) -> str:
    """A web address's site, as the last two parts of its host name ("example.com"); "" for none."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return ".".join(host.split(".")[-2:]) if "." in host else host


def _turn_says(run: Run) -> str:
    """A job's card while it waits for another job's try by itself at its employer to go first (Applier._retry_due):
    with no time, which would keep moving."""
    who = _cap(_site(run, {}))
    again = " again" if run.site_retries else ""
    return (f"{who} had an error{again}. Nothing to do: it waits its turn, as the desk tries one job at a time at "
            f"{run.company or 'this site'}.")


def _refused_says(run: Run, elsewhere: bool = False) -> str:
    """What a job's card says once the desk has tried it again by itself as often as it does and the site refused each
    time (Run.site_gave_up): how many tries and since when, and what the person can do instead. `elsewhere`: given up
    with fewer tries of its own, as the site refused every try at another job of the employer's (Applier._refusing)."""
    n = run.site_retries
    did = ("has refused the desk on another job too" if elsewhere else
           # (no count where the tries in all, kept across a restart, are more than its count since then says)
           f"has refused the desk since {_since(run.refused_at)}" if n <= 0 or run.auto_tries > n else
           f"has refused {n} {'try' if n == 1 else 'tries'} since {_since(run.refused_at)}")
    return (f"{_cap(_site(run, {}))} {did}. It may be turning away the desk's browser. Apply on their site in your own "
            "browser, or skip this job.")


def _password_said(data: dict[str, Any]) -> str:
    """ "your saved Workday password" where password_for(data's url) names one of DESK_PASSWORDS (passwords are saved
    per job system, so the person needs the system's name to find it in Settings), else "your saved password"."""
    name = password_for(data.get("url") or "")
    return f"your saved {DESK_PASSWORDS[name]} password" if name in DESK_PASSWORDS else "your saved password"


def _sent_from(found: mailbox.Found) -> str:
    """Whose email a code or link came from, for the log (and where it was, when not the inbox)."""
    return f"sent from {found.sender}" + (", in your Spam folder" if found.spam else "")


# Never an employer's mail domain, whatever a list says: a mail service's or a big shared site's, where anyone
# may have an address (the review of 0.3.137)
_PUBLIC_MAIL = {*mailbox.IMAP_HOSTS, "outlook.com", "hotmail.com", "live.com", "msn.com", "proton.me", "protonmail.com",
                "pm.me", "protonmail.ch", "gmx.com", "gmx.net", "mail.com", "zoho.com", "fastmail.com", "yandex.com",
                "google.com", "microsoft.com", "apple.com", "amazon.com",
                "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com", "monster.com"}


def _employer_mail_domains(company: str, hosts: set[str], own: str = "") -> set[str]:
    """The domains an employer on the person's lists mails from besides its job system's: its own site's (its
    careers_url, where that isn't a job system's) and any its entry names (`mail_domains`). Oracle Recruiting mails
    its code from the employer's own (careers.bdo.com, recruitment.americanexpress.com, us.gt.com: run 49, where each
    waited out a code the inbox had). The entry is the job's employer by name, or by searching the job's own site
    where no other employer on the lists searches it too (Nikon's, UCT's and Desert Financial's UKG Pro is one
    site: the review). Never a mail service's domain, nor the person's own address's (`own`). Read from the person's
    own employers and the lists that came with this version, never a list-updates pack's (datapack.py)."""
    def named(value: Any) -> list[str]:  # the addresses an entry names, its search's too
        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            return [s for v in value.values() for s in named(v)]
        return [s for v in value for s in named(v)] if isinstance(value, list) else []

    def host(s: str) -> str:  # (a search's words, "Test [x", read as an address: "")
        return host_of(s if "//" in s else f"https://{s}")

    try:  # (an entry of the person's written oddly: the job site's and its system's domains still)
        entries = [(c, {host(s) for s in named([c.get("careers_url"), c.get("search")])} - {""})
                   for c in every_employer(shipped=True)]  # (never a list-updates pack's: it adds no sender)
        claimed: dict[str, set[str]] = {}
        for c, theirs in entries:
            for h in theirs:
                claimed.setdefault(h, set()).add(norm(c.get("name") or ""))
        sites = {h for h in hosts if len(claimed.get(h, ())) == 1}
        out: set[str] = set()
        for c, theirs in entries:
            if norm(c.get("name") or "") != norm(company) and not sites & theirs:
                continue
            careers = c.get("careers_url")
            if isinstance(careers, str) and shared_system(careers) is None:
                out.add(mailbox.site_domain(host(careers)))
            listed = c.get("mail_domains")
            out |= {d.strip().lower() for d in listed if isinstance(d, str)} if isinstance(listed, list) else set()
    except Exception:
        return set()
    never = _PUBLIC_MAIL | ({own} if own else set())
    return {d for d in out if "." in d and not any(d == p or d.endswith("." + p) for p in never)}


def _another_employers_mail(company: str, own: frozenset[str]) -> Callable[[str, str], bool] | None:
    """Whether a code's mail is another job's by its subject: mail from a job system's shared address (not the
    employer's own domains, `own`) whose subject names another employer on the person's lists and not this one.
    Oracle mails every employer's code from one address, "onsemi Confirm Your Identity" (run 54: onsemi's code came
    after onsemi's wait ended, and American Express, waiting a minute later, put it in). None when there's nothing
    to tell by. Employers whose names begin with the same two words (Grand Canyon Education and Grand Canyon
    University) aren't told apart this way."""
    def names(name: str) -> set[str]:  # "Tokyo Electron (TEL)": the name, and the one in brackets
        return {n for n in (norm(x) for x in (re.sub(r"\(.*?\)", " ", name), *re.findall(r"\((.*?)\)", name)))
                if len(n) >= 3}

    try:
        mine = names(company)
        theirs = {n for c in every_employer() for n in names(str(c.get("name") or ""))} - mine
    except Exception:  # (an entry of the person's written oddly: told by sender alone, as before)
        return None
    # (not told apart where their names begin with the same two words, or one is the other's first word: Grand
    # Canyon Education's mail may name Grand Canyon University; American Express and American Airlines are)
    def lead(name: str) -> str:
        return " ".join(name.split()[:2])

    theirs = {t for t in theirs if lead(t) not in {lead(m) for m in mine} and not any(t in m or m in t for m in mine)}
    if not mine or not theirs:
        return None

    def others(domain: str, subject: str) -> bool:
        if any(domain == d or domain.endswith("." + d) for d in own):
            return False
        said = f" {norm(subject)} "
        return any(f" {t} " in said for t in theirs) and not any(f" {m} " in said for m in mine)
    return others


# -------------------- helpers: the "What went in" panel, and a draft's changes
# A box whose answer never goes on the "What went in" panel, by its words (each of its label, section, sub-label and
# name): a password's, an emailed code's (a bare "Code" too, never a ZIP or area code), a security question's or its
# answer's (_SECURITY_QUESTION's too), as none is ever logged, saved or reported either
_KEPT_OUT = re.compile(r"\bpass ?(?:word|code|phrase)|\bpin\b|security (?:question|answer)|secret (?:question|answer|"
                       r"word)|\bcreate (?:a |your )?secret\b|^\W*secret\W*$|mother'?s maiden name|verification code|"
                       r"one[- ]time (?:pass|code)|\botp\b|captcha|memorable (?:word|answer)|"
                       r"^\W*(?:enter (?:the |your )?)?(?:(?:access|auth(?:entication)?|confirmation|e-?mail|security|"
                       r"sms|text|verification) )?code\W*$", re.I)
_SECRETS_READ: dict[str, Any] = {}  # secrets.yaml's values, as last read, and when it was written then


def _secret_values() -> set[str]:
    """The secrets the desk keeps (each job system's password, the inbox's app password), from everywhere get_secret
    reads them (the environment, the password vault, secrets.yaml): the panel never shows one, whatever box it went
    into, and a problem report takes each out (_report_hidden). The file is read again only once it has changed; the
    vault, only every vault.READ_FOR seconds."""
    found = {v for k, v in os.environ.items() if k.startswith("JOB_APPLY_SECRET_") and v.strip()}
    with contextlib.suppress(Exception):  # (a vault that can't be read just now holds none it could show)
        found |= {v for v in vault.values() if v.strip()}
    with contextlib.suppress(Exception):  # (a file it can't read holds none it could show)
        if (path := config.secrets_path()).exists():
            stat = path.stat()
            stamp = (str(path), stat.st_mtime_ns, stat.st_size)
            if _SECRETS_READ.get("stamp") != stamp:
                _SECRETS_READ.update(stamp=stamp, values=frozenset(v for v in config.read_secrets(path).values()
                                                                   if v.strip()))
            found |= _SECRETS_READ["values"]
    return found


def _holds_secret(said: str, secrets: set[str]) -> bool:
    """A value that is one of the desk's secrets, or holds one that is no ordinary word (8 characters or more, not
    letters alone): a password "Arizona" doesn't take every answer naming the state off the panel."""
    said = said.strip()
    return any(s.strip() == said or len(s) >= 8 and not s.isalpha() and s in said for s in secrets)


def _kept_out(box: dict[str, Any], value: Any, secrets: set[str]) -> bool:
    """Never on the panel: a password box's value (anything typed into one), an emailed code's, a security question's
    or its answer's (by its words; _guarded's by the form's heading too), or a value that is (or holds) one of the
    desk's secrets."""
    if box.get("kind") == "password" or box.get("account") or box.get("id_number") or _code_box(box):
        return True
    words = [_no_clearance(box.get(k)) for k in ("label", "section", "sublabel", "name")]
    if any(_KEPT_OUT.search(w) or _SECURITY_QUESTION.search(w) for w in words):
        return True
    # (nor an identity number typed in: a Social Security number's, a passport's, never kept or remembered either)
    if box.get("kind") not in _CHOSEN and any(_ID_NUMBER.search(str(box.get(k) or "")) for k in ("label", "name")):
        return True
    return _holds_secret(", ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else str(value), secrets)


def _no_clearance(text: Any) -> str:
    """Words as the panel reads them for a security question: without a security clearance's ("Security Clearance
    Questions" over Northrop's, Boeing's and Honeywell's clearance questions is no account's security question)."""
    return re.sub(r"\bsecurity\s+clearances?\b", "clearance", str(text or ""), flags=re.I)


def _guarded(pages: tuple[dict[str, Any], ...]) -> set[str]:
    """The boxes (by id) of a page's security questions and their answers, named so by the boxes or by the form's
    heading alone (BrassRing's "Security questions" over "Question 1 Answer"): never on the panel. Never a security
    clearance's questions (_no_clearance)."""
    out: set[str] = set()
    for data in pages:
        fields = [{**f, "label": _no_clearance(f.get("label"))} for f in data.get("fields") or []
                  if isinstance(f, dict)]
        headings = [_no_clearance(h) for h in data.get("headings") or []]
        out |= {str(f.get("id")) for f in _security_boxes(fields, headings)}
    return out


def _page_name(data: dict[str, Any]) -> str:
    """A page as the panel names it: _where's, without its quotes, from its headings less those saying what's wrong
    (drawn over the same step once it's pressed: "Errors Found", "There is a problem with your answers") and those its
    boxes are under (a one-page form's "Education" isn't the page its First Name is on)."""
    sections = {norm(f.get("section")) for f in data.get("fields") or [] if isinstance(f, dict) and f.get("section")}
    headings = [h for h in data.get("headings") or [] if isinstance(h, str) and not _ERRORS_HEADING.match(h.strip())
                and not _errorish(h) and norm(h) not in sections]
    return _where({**data, "headings": headings}).strip("“”")


def _went_bases(data: dict[str, Any], boxes: list[dict[str, Any]]) -> dict[str, str]:
    """Each box's place on the "What went in" panel when it's new (WentIn.key_for keeps its first), by its id: its
    page's address (never its headings, which an error or a block drawn since changes), its section, label and
    sub-label (placed_key), and which of the boxes so placed it is (Workday's Month, Day and Year boxes are each a
    "Date")."""
    url = _steady_url(data.get("url"))
    seen: dict[str, int] = {}
    out: dict[str, str] = {}
    for f in boxes:
        placed = placed_key(f)
        seen[placed] = seen.get(placed, 0) + 1
        out.setdefault(str(f.get("id")), f"{url} | {placed} | {seen[placed]}")
    return out


def _page_place(data: dict[str, Any]) -> str:
    """A page of the application by its address and its name (a step drawn at the same address is another)."""
    return f"{_steady_url(data.get('url'))} | {question_key(_page_name(data))}"


def _places_of(run: Run, data: dict[str, Any]) -> dict[str, str]:
    """Each of a page's boxes by its place (WentIn.key_for), where what went into it is kept."""
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict) and f.get("id") is not None]
    bases, url, page = _went_bases(data, fields), _steady_url(data.get("url")), _page_name(data)
    return {str(f["id"]): run.went_in.key_for(url, str(f["id"]), bases[str(f["id"])], page) for f in fields}


@_quietly
def _put_in(run: Run, data: dict[str, Any], ids: Iterable[str]) -> None:
    """Boxes the desk ticked or picked for the person by the rules (_attest), as the page shows them since."""
    places = _places_of(run, data)
    shown = {str(f.get("id")): f.get("value") for f in data.get("fields") or [] if isinstance(f, dict)}
    for fid in ids:
        if fid in places:
            run.went_in.put_in[places[fid]] = Put(shown.get(fid), shown.get(fid), ruled=True)
            run.went_in.put_asks[places[fid]] = _asks(next(f for f in data["fields"] if str(f.get("id")) == fid))


@_quietly
def _went_forget(run: Run, data: dict[str, Any], section: str) -> None:
    """A block deleted from the page (a school's): what went into its boxes, and what was left empty in them, off the
    panel (by their places as kept, and as an earlier load of the page would have kept them)."""
    boxes = [f for f in data.get("fields") or [] if isinstance(f, dict)]
    bases, url, page = _went_bases(data, boxes), _steady_url(data.get("url")), question_key(_page_name(data))
    ids = [str(f.get("id")) for f in boxes if f.get("section") == section]
    places = run.went_in.places
    run.went_in.forget({places[f"{url} {i}"] for i in ids if f"{url} {i}" in places}
                       | {bases[i] for i in ids} | {f"{bases[i]} | {page}" for i in ids})


def _page_boxes(pages: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """The boxes of a page read before a fill and after it (blocks added since), each once, by id, in page order."""
    boxes: dict[str, dict[str, Any]] = {}
    for data in pages:
        for f in data.get("fields") or []:
            if isinstance(f, dict) and f.get("id") is not None:
                boxes.setdefault(str(f["id"]), f)
    return list(boxes.values())


# The kinds of box whose answer is one of the page's own choices (a WentIn answer's kind "choice")
_CHOSEN = {"select", "radio_group", "checkbox_group", "checkbox", "listbox"}


def _went_value(box: dict[str, Any], value: Any, rule: str) -> tuple[str, str]:
    """An answer as the panel shows it: ("file", its file's name) for a document put up, else ("answer", the words),
    a tick said in words, a long text's start alone."""
    if box.get("kind") == "file" or rule.startswith("documents."):
        # (several files into one box that takes several, autofill's transcripts and certificates: each by its name)
        if isinstance(value, str) or isinstance(value, (list, tuple)) and value \
                and all(isinstance(v, str) for v in value):
            return "file", ", ".join(re.split(r"[\\/]", v.strip())[-1] for v in ([value] if isinstance(value, str)
                                                                                 else value))
    if isinstance(value, bool):
        return "answer", "ticked" if value else "not ticked"
    said = ", ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else "" if value is None else str(value)
    said = " ".join(said.split())
    return "answer", said if len(said) <= WENT_IN_CHARS else said[:WENT_IN_CHARS - 1].rstrip() + "…"


def _box_said(box: dict[str, Any]) -> dict[str, str]:
    """A box as the panel names it: its label in a few words, a question's mark kept (with its sub-label), its
    section."""
    label = _short(box.get("label") or "") or "(a box with no label)"
    if not label.endswith(("?", "…")) and re.sub(r"[\s*:]+$", "", box.get("label") or "").endswith("?"):
        label += "?"
    if box.get("sublabel"):
        label += f" ({_short(str(box['sublabel']))})"
    return {"section": _short(str(box.get("section") or "")), "label": label}


# the profile's, by autofill's rule (its other documents' by _document_said: "documents.transcripts+certificates")
_DOCUMENTS = {"documents.resume": "Resume", "documents.cover_letter": "Cover letter"}
_DOCUMENT_KINDS = {"documents.resume": "resume", "documents.cover_letter": "cover_letter"}  # (Run.kept_replaced's)
_DOCUMENT_SAID = {"resume": "resume", "cover_letter": "cover letter"}


def _document_said(rule: str) -> str:
    """The profile's other documents a file box got, by autofill's rule ("documents.transcripts+certificates":
    "transcripts and certificates"), as config.EXTRA_DOCUMENTS says each; "" for any other rule."""
    slots = rule.removeprefix("documents.").split("+") if rule.startswith("documents.") else []
    if not slots or any(s not in config.EXTRA_DOCUMENTS for s in slots):
        return ""
    return " and ".join(config.EXTRA_DOCUMENTS[s] for s in slots)


def _read_back(box: dict[str, Any] | None, secrets: set[str]) -> Any:
    """What a box shows once filled, where that says more than what was sent (the choice a list made of the profile's
    words, a phone as the site writes it): None for nothing there, a site's placeholder, a secret's "(set)", a file
    (its name is the desk's own), and anything kept off the panel."""
    if box is None or box.get("kind") in ("file", "password"):
        return None
    value = box.get("value")
    if is_empty_value(value) or unset_choice(box) or str(value).strip() in ("(set)", "(unconfirmed)", "uploaded") \
            or _kept_out(box, value, secrets):
        return None
    return value


@_quietly
def _went_in(run: Run, filled: list[dict[str, Any]], *pages: dict[str, Any],
             shown: dict[str, Any] | None = None, own: bool = False) -> None:
    """What a fill put into the page (autofill's `filled`, or the person's answers that went in), kept for the job's
    "What went in" panel: each box's answer by its place (the page is the first of `pages`, read before the fill; any
    later read adds the boxes drawn since, such as blocks added), its last one standing, as the page shows it after the
    fill where `shown` (that read) has it. `own`: the person's own answers from this job's card.
    Never a password, a code or a security answer (_kept_out, _guarded).
    Nothing here goes into the log, and nothing going wrong here stops the job."""
    if not filled or not pages:
        return
    page, url = _page_name(pages[0]), _steady_url(pages[0].get("url"))
    boxes = _page_boxes(pages)
    by_id, bases, secrets, guarded = {str(f["id"]): f for f in boxes}, _went_bases(pages[0], boxes), _secret_values(), \
        _guarded(pages)
    after = {str(f.get("id")): f for f in (shown or {}).get("fields") or [] if isinstance(f, dict)}
    for f in filled:
        fid, value = str(f.get("id")), f.get("value")
        box = by_id.get(fid) or {"id": fid, "label": f.get("label") or ""}
        rule = str(f.get("from") or f.get("rule") or "")
        if value is None or value == "":
            continue
        key = run.went_in.key_for(url, fid, bases.get(fid) or f"{url} | {placed_key(box)} | 1", page)
        private = fid in guarded or _kept_out(box, value, secrets)
        run.went_in.put_in[key] = None if private else Put(value, (after.get(fid) or f).get("value"), own=own)
        run.went_in.put_asks[key] = _asks(box)
        run.went_in.fresh.pop(fid, None)
        if not f.get("unread"):  # (a date the box shows in a way the desk can't read)
            run.went_in.fresh[fid] = (box, None if private else value)
        if rule == "documents.resume":
            run.went_in.over.resume_asked = run.went_in.over.resume_in = True
        if private:
            continue
        kind, said = _went_value(box, value, rule)
        if kind != "file" and (back := _read_back(after.get(fid), secrets)) is not None \
                and (isinstance(value, bool) or not isinstance(back, bool)):  # (a "Yes" of the person's stays a "Yes",
            kind, said = _went_value(after[fid], back, "")                    # never "ticked", for the box it ticked)
        if not said:
            continue
        if kind == "answer" and (str(box.get("kind") or "") in _CHOSEN or said in {
                o for o in box.get("options") or [] if isinstance(o, str)}):
            kind = "choice"  # (one of a list's own choices: nothing typed, and no report keeps it out: _report_hidden)
        if rule == SIGN_UP_DECLINED and kind != "file":
            said += " (the desk's choice)"  # (a No the desk said for them, the site wouldn't go on without an answer)
        named = _box_said(box)
        if kind == "file":  # (said as the document it is: an upload's own words can be "Accepted file format: .pdf")
            named["label"] = _DOCUMENTS.get(rule) or _document_said(rule).capitalize() or named["label"]
        run.went_in.put(key, {"page": page, **named, "value": said, "kind": kind})


WENT_CHANGED_CHARS = 60  # of each side of a draft's answer changed, on the panel ("<label>: <old> → <new>")


@_quietly
def _went_changed(run: Run, changes: list[tuple[dict[str, Any], Any, Any]], page: dict[str, Any]) -> None:
    """A saved draft's answers the desk changed to the profile's (Applier._autofill), each as "<label>: <old> → <new>",
    for the job's "What went in" panel alone (never the log, a note or a report: the draft's old answer is no detail of
    the profile's that a scrubber would know). Never a password, a code or a security answer (_kept_out, _guarded), nor
    a value that holds one of the desk's secrets, on either side."""
    secrets, guarded = _secret_values(), _guarded((page,))

    def said(box: dict[str, Any], value: Any) -> str:
        _, words = _went_value(box, value, "")
        words = words or "(empty)"
        return words if len(words) <= WENT_CHANGED_CHARS else words[:WENT_CHANGED_CHARS - 1].rstrip() + "…"
    for box, old, new in changes:
        if str(box.get("id")) in guarded or _kept_out(box, old if old is not None else "", secrets) \
                or _kept_out(box, new if new is not None else "", secrets):
            continue
        named = _box_said(box)
        label = f"{named['section']}: {named['label']}" if named["section"] else named["label"]
        run.went_in.change(f"{label}: {said(box, old)} → {said(box, new)}")


# A saved draft's answers the desk changed, kept in the job's own folder (beside submission.json) so a restart of the
# desk still holds the job from Submit for me and shows them on its card: never in the log, a note,
# a report or a saved page
DRAFT_FILE = "draft-changes.json"
# said on the card of a job whose kept changes won't read back (cut short, or changed by hand): it's held all the same
DRAFT_UNREAD = ("Earlier changes the desk made to this saved draft couldn't be read back: check "
                "its answers on the review page")


def _draft_file(srv: Any, job_id: int) -> Path | None:
    job = srv.tracker().get(job_id, with_description=False) or {}
    return Path(job["folder"]) / DRAFT_FILE if job.get("folder") else None


def _save_draft_changes(srv: Any, run: Run) -> None:
    """Keep that the desk changed this job's draft, and the lines its card shows for it (_went_changed's, a secret
    never among them). Whatever goes wrong writing it, the job goes on (held for this run of the desk all the same)."""
    try:
        path = _draft_file(srv, run.job_id)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # (whole or not at all: a file cut short by a crash would let the job go unheld: the final review)
        config.write_text_atomic(path, json.dumps({"draft_changed": True, "changed": list(run.went_in.changed),
                                                   **({"draft_off": True} if run.draft_off else {})}))
    except Exception:
        logging.getLogger(__name__).warning("couldn't keep job %s's draft changes", run.job_id, exc_info=True)


def _keep_draft_off(srv: Any, job_id: int) -> None:
    """Keep that this job's draft is the person's now (Run.draft_off), beside what the desk changed in it. One that
    won't read is left as it is (it holds the job all the same: _restore_draft_changes)."""
    try:
        path = _draft_file(srv, job_id)
        if path is None:
            return
        kept: Any = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(kept, dict) or kept.get("draft_off") is True:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        config.write_text_atomic(path, json.dumps({**kept, "draft_off": True}))
    except Exception:
        logging.getLogger(__name__).warning("couldn't keep that job %s's draft is yours now", job_id, exc_info=True)


def _restore_draft_changes(srv: Any, run: Run) -> None:
    """A job the desk changed the draft of before it was restarted: held from Submit for me again, and its card's lines
    back (none holding a secret saved since). One gone in since (applied, or past that) has none: they're forgotten."""
    try:
        path = _draft_file(srv, run.job_id)
        if path is None or not path.is_file():
            return
        job = srv.tracker().get(run.job_id, with_description=False) or {}
        if job.get("status") in FINISHED:
            path.unlink(missing_ok=True)
            return
    except Exception:
        logging.getLogger(__name__).warning("couldn't look for job %s's draft changes", run.job_id, exc_info=True)
        return
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(kept, dict):
            raise ValueError("not an object")
    except Exception:
        # there, but it won't read (cut short, changed by hand): the job is held all the same, and the card says why
        logging.getLogger(__name__).warning("couldn't read job %s's draft changes", run.job_id, exc_info=True)
        run.draft_changed = True
        run.went_in.change(DRAFT_UNREAD)
        return
    if kept.get("draft_off") is True:  # (taken over by the person before a restart: theirs still, never re-checked)
        run.draft_off = True
    if not kept.get("draft_changed"):
        return
    run.draft_changed = True
    try:
        secrets = _secret_values()
        for line in kept.get("changed") or []:
            if isinstance(line, str) and not _holds_secret(line, secrets):
                run.went_in.change(line)
    except Exception:
        logging.getLogger(__name__).warning("couldn't read job %s's draft changes", run.job_id, exc_info=True)


def _forget_draft_changes(srv: Any, job_id: int) -> None:
    with contextlib.suppress(Exception):
        if (path := _draft_file(srv, job_id)) is not None:
            path.unlink(missing_ok=True)


# The optional questions of the person's own a card put to them and they went on from, leaving them empty
# (Run.asked_once), kept in the job's own folder so a restart of the desk doesn't ask them again, and those whose
# answers were remembered from its cards (Run.remembered): their keys alone, never an answer
ASKED_FILE = "asked-once.json"


def _asked_file(srv: Any, job_id: int) -> Path | None:
    job = srv.tracker().get(job_id, with_description=False) or {}
    return Path(job["folder"]) / ASKED_FILE if job.get("folder") else None


def _keep_asked_once(srv: Any, run: Run) -> None:
    """Keep the questions this job's cards asked that the person left empty (Run.asked_once). Whatever goes wrong
    writing it, the job goes on (they're left empty for this run of the desk all the same)."""
    try:
        path = _asked_file(srv, run.job_id)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        config.write_text_atomic(path, json.dumps({
            "left_empty": run.asked_once, **({"remembered": sorted(run.remembered)} if run.remembered else {})}))
    except Exception:
        logging.getLogger(__name__).warning("couldn't keep job %s's questions left empty", run.job_id, exc_info=True)


def _restore_asked_once(srv: Any, run: Run) -> None:
    """The questions this job's cards asked that the person left empty before the desk restarted: never asked again.
    A file that won't read is no record (they may be asked once more)."""
    try:
        path = _asked_file(srv, run.job_id)
        if path is None or not path.is_file():
            return
        saved = json.loads(path.read_text(encoding="utf-8"))
        for key in saved.get("remembered") or []:
            run.remembered.setdefault(str(key), set())
        kept = saved.get("left_empty")
        if isinstance(kept, dict):
            run.asked_once.update({k: v for k, v in kept.items() if isinstance(k, str) and isinstance(v, str)})
    except Exception:
        logging.getLogger(__name__).warning("couldn't read job %s's questions left empty", run.job_id, exc_info=True)


@_quietly
def _went_left(run: Run, result: dict[str, Any], *pages: dict[str, Any]) -> None:
    """The optional questions autofill left empty on its page (the profile doesn't answer them, none of their choices is
    its answer, or the box wouldn't take it), for the panel's "Left empty": the page's as its latest fill left them. An
    optional question of the person's own (an ID at this employer: "employer_id") is theirs on its card, not left empty,
    until they go on from that card leaving it empty (Run.asked_once), or did so at this employer before ("left_here"):
    then it's left, as theirs."""
    if not pages:
        return
    page, url = _page_name(pages[0]), _steady_url(pages[0].get("url"))
    secrets, guarded, left = _secret_values(), _guarded(pages), {}
    bases = _went_bases(pages[0], _page_boxes(pages))
    now = {str(f.get("id")): f for f in pages[-1].get("fields") or [] if isinstance(f, dict)}
    for q in [*(result.get("needs_input") or []), *(result.get("failed") or [])]:
        qid = str(q.get("id"))
        if q.get("required", True) or qid in guarded or _kept_out(q, "", secrets):
            continue
        shown = now.get(qid)
        if shown is not None and not is_empty_value(shown.get("value")) and not unset_choice(shown):
            continue  # (the site has answered it since: Oracle's County from the ZIP)
        # (or one they left empty on a card at this employer before, Remember ticked: plan_autofill's "left_here")
        theirs = bool(q.get("employer_id")) and _asked_before(run.asked_once, q) or bool(q.get("left_here"))
        if q.get("employer_id") and not theirs:
            continue  # (asked on its card: theirs to answer, not left)
        # (left empty at this employer on an earlier job's card: said with how it's undone, the third review's LOW 1)
        why = (f"you left it empty at {run.company or 'this employer'} before (to be asked there again, forget it on "
               "the Your answers page)" if q.get("left_here")
               else "you left it empty" if theirs
               else f"your profile's answer “{q['unmatched']}” isn't one of its choices" if q.get("unmatched")
               else "it wouldn't take your profile's answer" if q.get("error")
               else "your answer was for another box with the same words" if not_asked(q, run.remembered)
               else "your profile doesn't answer it")
        _, why = _went_value({}, why, "")
        key = run.went_in.key_for(url, qid, bases.get(qid) or f"{url} | {placed_key(q)} | 1", page)
        left[key] = {"page": page, **_box_said(q), "why": why}
    places = run.went_in.places
    run.went_in.leave({places[f"{url} {i}"] for i in bases if f"{url} {i}" in places}, left)


# ---------------------------------- helpers: keys, and pages named for the log
def question_key(label: str) -> str:
    return norm(clean_label(label))


def _rowed(data: dict[str, Any]) -> dict[str, Any]:
    """One of Phenom's pages as read, a row's boxes under their row's section, as the plan names them: the person's
    answers, and what went in, are found by it. Any other page is as it was."""
    if not any(isinstance(f, dict) and f.get("phenom") for f in data.get("fields") or []):
        return data
    return {**data, "fields": in_rows(data["fields"], config.Profile.load())}


# What a box read on the page is asked with on the card
_QUESTION_KEYS = ("id", "kind", "label", "section", "sublabel", "options", "role", "twin", "row_text",
                  "skill_row", "site_adds", "take_out")


def _more_boxes_said(questions: list[dict[str, Any]]) -> str:
    """What a card says of the boxes on it that are the person's to fill in the browser: an answer given for one can't
    be told from an answer for another (FillingMixin._boxes_asked). Nothing where there are none; the card says to
    press Carry on after it."""
    named = list(dict.fromkeys(_short(clean_label(q.get("label") or "") or "question")
                               for q in questions if q.get("in_browser")))
    if not named:
        return ""
    return (f"The form now has more than one “{'” and more than one “'.join(named)}” box, and the desk can't "
            f"tell them apart. Fill {'it' if len(named) == 1 else 'them'} in yourself in the desk's browser window")


def placed_key(field: dict[str, Any]) -> str:
    """The key of an answer given for one box: the desk sends "section | label | sub-label" (in a job's or school's row
    the profile doesn't have, whose row it is in the section's place, so its answer stays its own as rows come and
    go). A box another on the page shares all of those with (`twin`: a skills table's "Type*") has its row's own words
    after them (`row_text`), never its place."""
    where = field.get("whose") or field.get("section") or ""
    row = f" | {field.get('row_text') or ''}" if field.get("twin") else ""
    return question_key(f"{where} | {field.get('label') or ''} | {field.get('sublabel') or ''}{row}")


def own_key(field: dict[str, Any]) -> str:
    """The key an answer to this box alone is kept under in this application: its place's (placed_key), or in a job's
    or school's row the row's itself (`row_key`), whose name on the card and number change as it's filled, as the
    person takes one out or as their profile changes. An answer to an empty row is never the next empty one's."""
    if row := field.get("row_key"):
        return question_key(f"{row} | {field.get('label') or ''} | {field.get('sublabel') or ''}")
    return placed_key(field)


def once_key(once: Collection[str], field: dict[str, Any]) -> str:
    """The key this box's answer for this application is under (`once`: Run.once): its own (own_key), else its label's;
    one job's or school's box only by its own (one_entrys): an "Available Start Date" is never a past job's, and one
    of several boxes with the same words (`twin`) only by its own, or one answer would go in every row."""
    placed = own_key(field)
    if placed in once or one_entrys(field) or field.get("twin"):
        return placed
    return question_key(field.get("label") or "")


def _past_places(run: Run) -> set[str]:
    """Run.past_places but this job's own employer, which a report names as the job's."""
    return {p for p in run.past_places if norm(p) != norm(run.company)}


def _once_answer(run: Run, field: dict[str, Any], page: tuple) -> Any:
    """The answer the person gave for this box on the card, for this application alone, keyed as _fill_once keys it and
    on the page it first went in on (`page`: _answers_page); None for none."""
    key = once_key(run.once, field)
    return run.once.get(key) if run.once_page.get(key, page) == page else None


def _shown_but_lost(run: Run, data: dict[str, Any], job: dict[str, Any]) -> list[dict[str, Any]]:
    """The text boxes a review page marks invalid and its errors name, showing word for word the profile's answer for
    that very box, or the person's for this application (on the page it first went in on, keyed as _fill_once keys
    it): the page lost its own record of what it shows (Micron's Eightfold, run 200). Never one typed again before
    (Run.review_retyped), one shown long (it's typed key by key), or one showing anything else: what the site wrote
    itself, or the person typed in the browser, is theirs."""
    said = norm(" ".join(str(e) for e in [*(data.get("errors") or []), *(data.get("wanted") or [])]
                         if _errorish(str(e))))
    if not said:
        return []
    prof, here, out = config.Profile.load(), _answers_page(data), []
    for f in data.get("fields") or []:
        shown, label = str(f.get("value") or "").strip(), norm(clean_label(f.get("label") or ""))
        if (f.get("kind") != "text" or not f.get("invalid") or f.get("disabled") or f.get("readonly")
                or str(f.get("id")) in run.review_retyped or not shown or len(shown) > 80 or len(label) < 3
                or not re.search(rf"\b{re.escape(label)}\b", said)):
            continue
        key = once_key(run.once, f)
        answers = [run.once[key]] if key in run.once and run.once_page.get(key, here) == here else []
        try:
            if (ans := resolve_field(f, prof, job)) is not None:
                answers.append(ans.value)
        except Exception:  # (an odd box: the person's answer alone, if any)
            pass
        if any(isinstance(a, (str, int, float)) and not isinstance(a, bool) and str(a).strip() == shown
               for a in answers):
            out.append(f)
    return out


def _lost_answers(run: Run, data: dict[str, Any], fields: list[dict[str, Any]]) -> dict[str, Any]:
    """The person's answers for this application to these boxes that the page shows but says are missing, by id:
    keyed as _fill_once keys them (a box's own answer, else its label's), only on the page each first went in on, and
    only where the box still shows that answer, as a number (a date's part): never another answer in its place, nor
    over what the person has typed in the browser since (the review of 0.3.159)."""
    here = _answers_page(data)
    out = {}
    for f in fields:
        key = once_key(run.once, f)
        if key not in run.once or run.once_page.get(key, here) != here:
            continue
        shown, given = re.sub(r"\D", "", str(f.get("value") or "")), re.sub(r"\D", "", str(run.once[key] or ""))
        if shown and given and int(shown) == int(given):
            out[str(f["id"])] = run.once[key]
    return out


def _page_said(data: dict[str, Any]) -> str:
    """A page in a few words: its heading, and what it says if it shows a message."""
    message = next((e for e in data.get("errors") or [] if len(e) > 12), "")
    return _where(data) + (f" (\u201c{message[:160]}\u201d)" if message else "")


# Workday's progress bar names the step it is on: "current step 4 of 6 Voluntary Disclosures"
_STEP_NAME = re.compile(r"current step \d+ of \d+\s+(\S.*)", re.I)
# Headings that name no page: an error banner, the site's footer and menus
_NOT_A_PAGE = re.compile(r"errors? found|\d+ errors?.*|follow us|contact us|share.*|menu|skip to.*", re.I)


def _names_a_page(heading: str) -> bool:
    """Whether a heading could be the page's name: not a progress bar's, nor a banner's or a footer's, nor a
    sentence (a checkbox's legend: "I agree that I am 18 years of age or older and")."""
    words = heading.lower().split()
    return bool(words) and not (heading.lower().startswith("current step") or _NOT_A_PAGE.fullmatch(heading)
                                or len(words) > 8 or words[-1] in ("and", "or", "of"))


def _where(data: dict[str, Any]) -> str:
    """A page named for the log: its step's name, else its last heading that names a page (the site's
    own name comes first), else its title less the site's name (notes 23 and 37: the last heading was
    a footer's "follow us" or a checkbox's legend, and a Workday step's own name was thrown away)."""
    headings = [h.strip() for h in data.get("headings") or [] if h and h.strip()]
    name = next((m[1] for h in headings if (m := _STEP_NAME.match(h))), None) \
        or next((h for h in reversed(headings) if _names_a_page(h)), None) \
        or re.split(r"\s+\|\s+", str(data.get("title") or "").strip())[0]
    return f"“{name[:60]}”" if name else "this page"


def _short(label: str) -> str:
    """A question in a few words for the log: Micron's veteran question carries the whole
    VEVRAA notice in its label."""
    text = clean_label(label)
    return text if len(text) <= 80 else text[:78].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"

"""The look over an application before the desk sends it by itself ("Submit for me"), for Applier (a mixin): the posting
and the account's pages for what going on from them agrees to, each page of the application as the desk leaves it (or
stops on it), then its review page (review_check's rules), and once more as it's about to be pressed. What's found holds
the application on its card for the person's own Submit, which nothing here touches, and is said there.

What it can't know: a page the person fills and leaves entirely by themselves in the desk's browser window, on a site
whose progress bar doesn't say which steps were done. Their own answers there are theirs, but one the site put there,
or a consent it ticked, is never read. And what they type in a form framed from another site isn't heard as theirs:
it's listed for them to look at."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config, never_reached, pipeline, render
from .autofill import profile_entries
from .browser import EVERY_WORD, SAVED_DRAW_WAIT
from .browser_hands import Hands
from .never import _never_for_them
from .review_check import (Look, Put, applying_agrees, box_names, boxes, changed_since, folded_from_resume, its_file,
                           held_resume, kept_resume, named, other_files, own_files, page_findings, profile_values,
                           resume_asked,
                           resume_must, resume_named,
                           sending_certifies, stand_in, _shows)

if TYPE_CHECKING:
    from .pipeline import Run

LOOKS_KEPT = 40  # things to look at kept for a job's boxes (one is enough to hold it)
# Characters of a page read for the look: one with more is a page it couldn't read whole (real ones hold up to
# 254,000, their lists' choices with them: Starbucks', live, Dec 23 2026)
WORDS_READ = EVERY_WORD
# A progress bar's step that is the account's, not the application's (Workday's "Create Account/Sign In")
_ACCOUNT_STEP = re.compile(r"\b(?:create (?:an? |your )?account|sign[- ]?(?:in|up)|log[- ]?in|regist(?:er|ration))\b",
                           re.I)
# On a posting, the words about applying to it, or about the button that goes on from it: never those of a sign-up's box
# beside it ("By submitting your email, you agree to receive job alerts"), which the desk never fills nor presses
_GOING_ON = re.compile(r"\bappl(?:y|ying|ied|ications?)\b|\b(?:continuing|proceeding)\b|"
                       r"\b(?:click|press|select|tap|hit)\w*\b[^.;]{0,40}\b(?:continue|next|proceed)\b", re.I)
LAST_LOOKS = 3  # times an application is looked over as it's about to go, where the page changes in between


# The person at work in the page as the desk is about to send it: how long they must have been still, how long the desk
# waits for that, and how long for the site's answer to what their own press there may have sent, in seconds
HANDS_STILL = 5
HANDS_WAIT = 120
ANSWER_WAIT = 30
# Why a send waits for them (OwnPress.held), as the desk says it
HANDS_SAY = {
    "theirs": "you pressed its Submit yourself",
    "typing": "you were at work in the page",
    "sending": "the site was still working on something you did in the page",
}


@dataclass
class OwnPress:
    """A Submit the desk is about to press by itself (Submit for me): the tab and the button it looked over, the page's
    boxes as they were then, and what may still stop it. submit_application presses that button in that tab, or none;
    `sure` is asked with the page as read right before the click."""
    page: Any
    button: str
    boxes: tuple[Any, ...]
    may: Callable[[], bool]  # may it still go by itself (Submit for me on, Troubleshooting off, the job not skipped)?
    looks: Callable[[dict[str, Any]], Awaitable[int]]  # looks over the page this one leads to, whose button sends it
    hands: Hands | None = None  # what the person does in that tab meanwhile
    words: str = ""  # the button's own
    held: str = ""  # why it wasn't pressed: "changed" (the page: to be looked over again), HANDS_SAY's, or "off"
    shown: dict[str, Any] = field(default_factory=dict)  # the page as it was looked over

    def looked_over(self, page: Any, data: dict[str, Any], button: str) -> None:
        self.page, self.button, self.boxes, self.shown = page, button, boxes_as_shown(data), data
        self.words = next((" ".join(str(a.get("text") or "").split())[:60] for a in data.get("actions") or []
                           if a.get("id") == button), "")

    def in_their_hands(self) -> str:
        """Why the page is the person's just now (HANDS_SAY's), "" when it isn't: they pressed the button that sends it
        themselves, are typing there, or did something there that the site hasn't answered. Only their own keys and
        presses count: no request the page makes by itself holds a send."""
        if self.hands is None:
            return ""
        return ("theirs" if self.hands.pressed(self.button, self.words) else "typing" if self.hands.busy(HANDS_STILL)
                else "sending" if self.hands.sending() else "")

    def settled(self) -> bool:
        """Has the person's own press there had its answer: nothing it sent is out, nor was it a moment ago?"""
        return self.hands is None or not (self.hands.sending(self.button, self.words)
                                          or self.hands.busy(HANDS_STILL, self.button, self.words))

    def sure(self, data: dict[str, Any], words: str | None) -> str:
        if not self.may():
            self.held = "off"
            return "Not sent: sending by itself was turned off as it was about to go."
        if hands := self.in_their_hands():
            self.held = hands
            return f"Not sent: {HANDS_SAY[hands]} as it was about to go."
        # (`words`: the page's, None where they couldn't be read; one that agreed to more when it was looked over was
        # never about to go)
        if words is None or _applying_agrees(words, data.get("fields") or []) \
                or boxes_as_shown(data) != self.boxes or _over_the_page(data) or data.get("loading_window") \
                or not any(a.get("id") == self.button for a in _submits(data)):
            self.held = "changed"
            return "Not sent: the page changed as it was about to go."
        if self.hands is not None:  # (the desk's press now: what's heard after it is theirs, wherever it leads)
            self.hands.afresh()
        return ""


# The press the desk is making of its own; None for a Submit the person pressed, or Claude's on their word
own_press: ContextVar[OwnPress | None] = ContextVar("own_press", default=None)


def boxes_as_shown(data: dict[str, Any]) -> tuple[Any, ...]:
    """A page's boxes and what each shows, to tell whether one changed."""
    return tuple((f.get("id"), f.get("label"), repr(f.get("value"))) for f in data.get("fields") or []
                 if isinstance(f, dict))


def _submits(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The buttons that send the application (browser.find_submit's), never a cookie banner's, nor a dialog's where the
    page has one of its own, greyed for a moment or not."""
    ours = _the_pages_own(data) or [a for a in data.get("actions") or [] if a.get("is_submit")]
    return [a for a in ours if not (a.get("disabled") or a.get("aside") or a.get("covered") or a.get("cookie")
                                    or a.get("other_job"))]


def _the_pages_own(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The page's Submits outside any dialog, one it has greyed for now too."""
    return [a for a in data.get("actions") or [] if a.get("is_submit") and not (
        a.get("in_dialog") or a.get("aside") or a.get("covered") or a.get("cookie") or a.get("other_job"))]


def _over_the_page(data: dict[str, Any]) -> str:
    """A dialog open over the page that isn't a cookie banner's, by its name, or one with a Submit of its own beside the
    page's; "" for none."""
    if (open_now := next((d for d in data.get("dialogs") or [] if not d.get("cookie")), None)) is not None:
        return f"\u201c{pipeline._notice_name(open_now)}\u201d"
    return "a window with a Submit of its own" if _the_pages_own(data) and any(
        a.get("is_submit") and a.get("in_dialog") and not a.get("cookie") for a in data.get("actions") or []) else ""


def its_submit(data: dict[str, Any]) -> dict[str, Any] | None:
    """The button that sends the application: the page's last whose words agree to nothing else, or its last."""
    found = _submits(data)
    plain = [a for a in found if not _never_for_them(str(a.get("text") or ""))]
    return next(iter((plain or found)[-1:]), None)


# In the job's folder: that something was found on its application, which a restart of the desk forgets
FOUND_FILE = "looked-over.json"


@dataclass
class Left:  # (`label`: what it asked, as a site may draw its next step's box in the same element)
    """A box of a page of the application as the desk left it: its place (WentIn.key_for), what it showed, what the desk
    had put in it, the profile it was filled with then, and the file it was given (its_file)."""
    place: str
    value: Any
    put: Put | None
    prof: config.Profile
    file: str
    label: str


@dataclass
class LeftPage:
    """A page of the application as the desk left it: its boxes, each one's Left by its id, and those never said (a
    secret's, a security question's)."""
    name: str
    fields: list[dict[str, Any]]
    boxes: dict[str, Left]
    quiet: set[str]
    once: set[str]  # and those that hold the person's answer for this application alone


@dataclass
class LookedOver:
    """What the desk's look over one application has found so far. Kept while the job is the desk's, its application
    opened afresh or not (WentIn, which this is a part of)."""
    # The things to look at, each by the page it's on and its box ("words", "unread" for the page's own): a later look
    # at the same page puts its own in their stead. What a page's words agree to stays, once seen: the page is gone on
    # from, never taken back
    looks: dict[tuple[str, str], Look] = field(default_factory=dict)
    # Each page looked over (step): what kind of page and where, and its boxes' labels
    steps: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    seen: dict[str, int] = field(default_factory=dict)  # each as it was looked at: not looked at twice the same
    # An account page's boxes as the page first showed them, by id and name (a site may draw its next step's box in the
    # same element)
    came: dict[tuple[str, str], Any] = field(default_factory=dict)
    bar: set[str] = field(default_factory=set)  # the steps of the site's progress bar looked over, by their names
    just_opened: bool = True  # its next page of the form is the first since it was opened
    opened_at: str = ""  # that page, where the site opened it past pages the desk hasn't seen
    loading_stayed: bool = False  # a window saying the page was loading outlasted its wait once
    pages: dict[str, LeftPage] = field(default_factory=dict)  # each page of the form as it was left, by its step
    # The questions of the pages gone on from: the last page may repeat them (_agreement_held)
    asked: list[str] = field(default_factory=list)
    # What the person put in boxes by hand in the desk's browser at a stop, by the box's place, and whether it was heard
    # for sure (their own key or press on that box), or told from the page as the stop left it (Applier.hear); and
    # what the box asked
    hand: dict[str, tuple[Any, bool, str]] = field(default_factory=dict)
    at: str = ""  # the page looked over last, by its step
    # What each page's boxes showed as it was last looked at, or gone on from (their labels and values), and their ids
    held: dict[str, tuple[set[tuple[str, str]], set[str]]] = field(default_factory=dict)
    afresh: list[str] = field(default_factory=list)  # the pages of an earlier opening, not come to again since
    # Where the desk pressed on from, till the next page is looked over: that page's step, what its boxes showed (their
    # labels and values) and their ids
    went_on: tuple[str, set[tuple[str, str]], set[str]] | None = None
    numbers: set[int] = field(default_factory=set)  # the site's own numbers of the pages looked over ("Step 2 of 5")
    # The steps of a page with no boxes (yet, where it's still being drawn), and their numbers: seen once the desk goes
    # on from it
    glimpsed: tuple[set[str], set[int]] = field(default_factory=lambda: (set(), set()))
    ours: set[tuple[str, str]] = field(default_factory=set)  # an account page's boxes the desk ticked, by id and label
    noted: bool = False  # FOUND_FILE says something was found
    named: bool = False  # the person's name was on it
    asked_who: bool = False  # and a page of it asked for their name, or how to reach them
    they_went_on: bool = False  # their own press took it on from a page before it was looked over (_took_it_on)
    # The jobs and schools of the profile that a step gone past offered to add, and showed none of: how many of each
    # kind ("work", "education"), and that step's name for them (_entries_left)
    left_out: dict[str, tuple[int, str]] = field(default_factory=dict)
    resume_asked: bool = False
    resume_in: bool = False
    resume_step: str = ""  # the page that asked for a resume and showed none in
    resume_must: bool = False  # a resume's own box, or a required "Add Resume" (review_check.resume_must)
    resume_named: bool = False  # a page named a resume's file
    by_heading: str = ""  # a resume box one of its pages had only as a heading, by its label (_by_its_heading)
    resume_put: bool = False  # the desk put this job's resume in itself (the site may say it holds one ever after)
    no_resume: set[str] = field(default_factory=set)  # the pages that showed a resume box with nothing in it
    # What the resume the desk put in was made of, where it's one the desk made (render.made_of); "" for one of theirs
    made_of: str = ""

    def again(self) -> LookedOver:
        """The same, for the application opened afresh: what was found stands until that page is looked at again. A site
        that kept the draft goes on from the step it had reached, and never shows the ones before."""
        self.just_opened, self.went_on = True, None
        self.no_resume.clear()
        self.afresh = list(self.steps)
        self.seen.clear()
        self.came.clear()
        return self

    def going_on(self, data: dict[str, Any]) -> None:
        """The desk is about to press this page's way on (it was looked over last)."""
        self.went_on = (self.at, *_as_shown(data))
        self.held[self.at] = _as_shown(data)
        self.bar |= self.glimpsed[0]
        self.numbers |= self.glimpsed[1]

    def keep_asked(self, data: dict[str, Any]) -> None:
        """What this page asked, about to be gone on from, for the last page that repeats it."""
        labels = (str(f.get("label") or "") for f in data.get("fields") or [] if isinstance(f, dict))
        self.asked += [label for label in dict.fromkeys(labels) if label and label not in self.asked]

    def step(self, page: str, labels: frozenset[str], data: dict[str, Any]) -> tuple[str, bool]:
        """The page of the application this is, as its looks are kept, and whether it was looked over before: the one at
        this address and name whose boxes are half the same or more, else a new one (a step drawn in place keeps the
        address and often the title: Dutch Bros', Edward Jones', the review of Dec 23). One gone on from is the same
        only while most of what it held is still there (the press refused, or gone back to it), whatever came in
        between: a page asked once for each job is drawn again with its boxes empty, or with another job's answers. So
        is the one looked at last, unless its boxes are the same ones; and in an application opened afresh, the first
        time, a page is the one it was before by its labels alone."""
        found = [key for key, (where, had) in self.steps.items()
                 if where == page and (had == labels or 2 * len(had & labels) >= max(len(had), len(labels)) > 0)]
        (went_on, self.went_on), (shown, ids) = (self.went_on, None), _as_shown(data)

        def same(key: str) -> bool:
            held, had = self.held.get(key, (set(), set()))
            if key == self.at and went_on is None and ids & had:
                return True  # (its own boxes, filled since, or put right by the person)
            if key == (went_on or ("",))[0] and not held:
                return bool(ids & had)
            return 2 * len(held & shown) >= len(held)

        again = [key for key in self.afresh if key in found]
        found = [key for key in found if key not in again and same(key)] or again[:1]
        self.at = key = found[-1] if found else str(len(self.steps))
        self.afresh = [k for k in self.afresh if k != key]
        self.steps[key], self.held[key] = (page, labels), (shown, ids)
        return key, bool(found)

    def left(self, place: str) -> Left | None:
        """A box as the desk last left it, by its place."""
        return next((b for page in reversed(self.pages.values()) for b in page.boxes.values() if b.place == place),
                    None)

    def by_hand(self, place: str, box: dict[str, Any], sure: bool, was: Any = None) -> None:
        """The person put this in the box themselves, where it showed `was`: what an earlier look said of it as nobody's
        is said no more, whatever address its page had then; never what was said of another page's box of its name
        ("If yes, please explain")."""
        if sure or not self.hand.get(place, (None, False, ""))[1]:
            self.hand[place] = (box.get("value"), sure, _asks(box))
        names = box_names(box)

        def its(key: tuple[str, str]) -> bool:
            page = self.pages.get(key[0])
            left = page.boxes.get(key[1]) if page is not None else None
            if left is None:
                return key == (self.at, str(box.get("id")))
            return left.place == place or left.value == was and was not in (None, "", False, [])

        self.looks = {k: look for k, look in self.looks.items()
                      if look.code not in NOBODYS or look.label not in names or not its(k)}

    def put(self, step: str, here: Mapping[str, Collection[str]], found: dict[str, Look], words: list[Look],
            still: Collection[str] = ()) -> None:
        """What a look at a page found, in the stead of what an earlier one did there: the same page, or the same boxes
        (`here`, each by its id with its names: a page that has drawn more since; never another box a site drew in the
        same element, its next step's). `still`: the boxes the page has folded away since, which go with the form: what
        was found in them stays."""
        kept = {k: look for k, look in self.looks.items()
                if k[0] == "words" or k[1] in still or k[0] != step and look.label not in here.get(k[1], ())}
        for look in words:
            kept.setdefault(("words", pipeline.norm(look.why or look.shows)), look)
        self.looks = dict([*kept.items(), *(((step, box), look) for box, look in found.items())][:LOOKS_KEPT])


def _asks(box: dict[str, Any]) -> str:
    """What a box asks: a site may draw another question's box in the same element, on its next step."""
    return pipeline.norm(f"{box.get('label') or ''} {box.get('sublabel') or ''}")


def _asks_the_same(was: str | None, box: dict[str, Any]) -> bool:
    now = _asks(box)
    return was is None or was == now or bool(was and now) and (was.startswith(now) or now.startswith(was))


def _as_shown(data: dict[str, Any]) -> tuple[set[tuple[str, str]], set[str]]:
    """What a page's boxes hold, by their labels, and their ids."""
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
    return ({(_asks(f), repr(f.get("value"))) for f in fields if f.get("value") not in (None, "", False, [])},
            {str(f.get("id")) for f in fields})


def step_numbers(data: dict[str, Any]) -> list[int]:
    """The site's own number for a page of the application ("Step 3 of 5"), as its headings say it."""
    return [int(m[1]) for h in data.get("headings") or [] for m in pipeline._STEP_OF.finditer(str(h))]


# What a form's first page asks beside the name; and a later one that asks for the name too, to sign or to say who it is
_REACHED_AT = re.compile(r"\b(?:e-?mail|phone|mobile|address|street|city|zip|postal)\b", re.I)
_WHO = re.compile(r"\b(?:first|last|full|legal|your|family|given|sur) ?name\b|^\W*name\b|\be-?mail\b|\bphone\b|"
                  r"\bmobile\b|\bcell\b", re.I)
_SIGNS = re.compile(r"\bself[- ]?identif|\bdisabilit|\bveteran|\bsignature\b|\bsign\b|"
                    r"\bequal (?:employment )?opportunit", re.I)


def _form_begins(data: dict[str, Any], prof: config.Profile) -> bool:
    """Is this the form's own first page: it asks for the person's name and how to reach them?"""
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict) and not f.get("aside")]
    return named(data, "", prof) and any(_REACHED_AT.search(str(f.get("label") or "")) for f in fields) \
        and not any(_SIGNS.search(str(h)) for h in [data.get("title"), *(data.get("headings") or [])])


def _put_a_resume_in(run: Run, prof: config.Profile, job: dict[str, Any]) -> bool:
    """Did the desk put a resume in this application itself?"""
    ours = own_files(prof, job)
    return any(a.get("kind") == "file" and str(a.get("value") or "").casefold() in ours
               and re.search(r"r[e\u00e9]sum[e\u00e9]|\bcv\b", f"{a.get('label')} {a.get('value')}", re.I)
               for a in run.went_in.answers.values())


# The Looks that say an answer or a file is nobody's, or that there is none
NOBODYS = {"no_source", "resume", "earlier_resume", "unnamed"}
# Those that say what to look at in a resume box read from its heading: always one of them (_by_its_heading)
OF_A_HEADING = {"check_file", "which_file", "listed_file", "file_words", "file_refused"}


class SendingMixin:
    """Applier's look over an application before it goes by itself."""

    if TYPE_CHECKING:  # (the applier's own)
        srv: Any

        def _log(self, run: Run, text: str) -> None: ...

        async def _gone(self, run: Run, now: dict[str, Any], filled: dict[str, Any]) -> Any: ...

    async def _look_over(self, run: Run, data: dict[str, Any], page: str = "application",
                         asked: Collection[str] = ()) -> None:
        """A page as the desk is about to leave it, or to send the application from it: what on it didn't come from the
        profile or the person, or agrees to what the desk never agrees to (review_check). `page`: a page of the
        "application", one of it with "words" alone, or one before it, for what going on from it agrees to alone: the
        "posting" (its words) or an "account" page (its words, and the boxes the site ticked). `asked`: boxes the desk
        is stopping to ask the person about. Whatever goes wrong here, the page is one that wasn't looked over, and
        that's a thing to look at too."""
        over = run.went_in.over
        self._keep_heading(run)
        with contextlib.suppress(Exception):  # (not read again: the window is said, as one that stays is)
            data = await self._past_loading(over, data)
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        here, step, name = {str(f.get("id")): box_names(f) for f in fields}, "", ""
        try:
            name = pipeline._page_name(data)
            step, known = over.step(f"{page} {pipeline._page_place(data)}", frozenset(
                pipeline.norm(f.get("label")) for f in fields if not f.get("aside")), data)
            text = await self.srv.browser.all_words(WORDS_READ)
            if not text and page != "application":
                return  # (still being drawn: looked at again as the desk goes on from it)
            if not text or len(text) >= WORDS_READ:
                raise ValueError("a page with no words, or too many to read")
            prof, found = config.Profile.load(), dict[str, Look]()
            if page == "application":
                prof = self._keep_page(run, step, name, data, prof)
            sig = hash((text, repr([(f.get("id"), f.get("value"), f.get("required"), f.get("label")) for f in fields]),
                        repr(over.hand), len(run.once), tuple(sorted(asked)), id(prof), "loading_window" in data))
            if over.seen.get(step) == sig:
                return
            if page != "posting":  # (a page half drawn, read as a posting: none of its step was looked at)
                current = {pipeline.norm(step) for step, state in await self.srv.browser.steps_bar()
                           if state == "current"}
                over.glimpsed = (current, set(step_numbers(data))) if page == "words" else (set(), set())
                if page != "words":
                    over.bar |= current
                    over.numbers |= set(step_numbers(data))
                if page != "account":
                    self._first_page(run, data, prof, known, name)
            if page == "application":
                found = self._boxes_over(run, data, prof, asked)
                over.named = over.named or named(data, text, prof)
                over.asked_who = over.asked_who or any(
                    _WHO.search(str(f.get("label") or "")) for f in fields if not f.get("aside"))
                over.resume_named = over.resume_named or resume_named(text, str(prof.get("documents.resume") or ""))
                if (wants := resume_asked(data, text)) is not None:
                    over.resume_must = over.resume_must or not wants and resume_must(data)
                    over.resume_asked, over.resume_in = True, over.resume_in or wants
                    if not wants:
                        over.no_resume.add(step)
                        over.resume_step = pipeline._page_name(data)
            elif page == "account":  # (what the desk ticked there goes by the account's rules: as the page came)
                came = []
                for f in fields:
                    at = (str(f.get("id")), str(f.get("label")))
                    was = over.came.setdefault(at, f.get("value"))
                    came.append({**f, "value": was} if at in over.ours else f)
                found = dict(boxes({**data, "fields": came}, prof, None, mine={}, agreed_only=True))
            elif page == "posting":
                text = "\n".join(line for line in text.splitlines() if _GOING_ON.search(line))
            said = _applying_agrees(text, fields)
            words = [Look("applying_agrees", why=f"\u201c{said}\u201d", page=name)] if said else []
            if page == "application":
                job = self.srv.tracker().get(run.job_id) or {}
                shown = {str(f.get("value")) for f in fields if f.get("kind") == "file"} \
                    | {str(value) for value, _, _ in over.hand.values()} \
                    | {str(f["which_file"][0]) for f in fields if f.get("which_file")} \
                    | {str(put.given) for put in run.went_in.put_in.values() if put is not None}
                over.resume_put = over.resume_put or _put_a_resume_in(run, prof, job)
                # (a resume the page held before this run's own upload, or the person's)
                held = None if over.resume_put else held_resume(data, text)
                if held and any(held in str(value) for value, _, _ in over.hand.values()):
                    held = None
                # (none there before, and the person has been in the tab since: they attached it themselves)
                if held is not None and step in over.no_resume and (run.hands_on or run.in_their_hands):
                    held, over.resume_in = None, True
                words += [Look("resume", "Resume", file, page=name) for file in other_files(
                              text, own_files(prof, job), str(prof.full_name).split())
                          if file != held and not any(file in value for value in shown)]
                # (said in the site's words, not by a file's name: the desk's own only where it put one in for this job)
                if folded_count := folded_from_resume(text):
                    words.append(Look("folded", why=str(folded_count), page=name))
                if held is not None:
                    over.resume_in = True
                    words.append(Look("earlier_resume", "Resume", why=f" (\u201c{held}\u201d)" if held else "",
                                      page=name))
                elif over.resume_put:  # (and the one it kept, seen before the desk's own went in its place)
                    over.looks = {k: look for k, look in over.looks.items()
                                  if not (k[0] == "words" and (look.code == "earlier_resume" or look.code == "resume"
                                                               and kept_resume(look.shows)))}
            if page == "application" and data.get("loading_window"):
                found["loading"] = Look("loading")
            folded = {k[1] for k in over.looks if k[0] == step} - {*here, "unread", "loading"}
            still = await self.srv.browser.still_there(folded) if folded else set()
            over.put(step, here, {box: replace(look, page=name) for box, look in found.items()}, words, still)
            over.seen[step] = sig
            if over.looks and not over.noted:
                over.noted = True
                note_found(self.srv, run.job_id)
        except Exception:
            sends = " before it's sent" if page == "application" and not data.get("hung") else ""
            logging.getLogger(__name__).warning("job %s: a page wasn't looked over%s", run.job_id, sends,
                                                exc_info=True)
            over.seen.pop(step, None)
            over.put(step, here, {"unread": Look("unread", page=name)}, [],
                     {k[1] for k in over.looks if k[0] == step})
            if page == "application":
                over.just_opened = False  # (the page itself is said: never also that there were some before the next)

    def _keep_heading(self, run: Run) -> None:
        """That the application has a resume box read from its heading (Browser.resume_headings), by the box's label: in
        the job's folder too, as a draft gone on with after the desk was restarted may show that page no more."""
        over, label = run.went_in.over, self.srv.browser.resume_headings.get(run.page)
        if label and label != over.by_heading:
            over.by_heading, over.noted = label, True
            note_found(self.srv, run.job_id, label)

    async def _entries_left(self, run: Run) -> None:
        """A step of the application about to be gone past, or the page that sends it: does it offer to add jobs or
        schools by a button (Oracle's "Add Experience", "Add Education", on a step with no box at all), and show none,
        where the profile has some? That's remembered for the card (_left_out_look), and holds what the desk would send
        by itself: an application never goes without the person's work and schooling unsaid. Forgotten once such a
        section shows an entry: the person's, or one the site read from the resume."""
        prof, over = config.Profile.load(), run.went_in.over
        has = {"work": profile_entries(prof, "work_history"), "education": profile_entries(prof, "education_history")}
        wanted = {"work": len(has["work"]), "education": len(has["education"]) - len(run.schools_dropped)}
        waited, step = 0, 500
        while True:
            empty: dict[str, str] = {}
            there: set[str] = set()
            for s in await self.srv.browser.entry_sections():
                if s["filled"] or _AN_ENTRYS_DATES.search(s["words"]) or _names_one(has[s["kind"]], s["words"]):
                    there.add(s["kind"])
                else:
                    empty.setdefault(s["kind"], s["heading"] or ("Experience" if s["kind"] == "work" else "Education"))
            empty = {kind: where for kind, where in empty.items() if kind not in there and wanted[kind] > 0}
            if not empty or waited >= SAVED_DRAW_WAIT:
                break
            await asyncio.sleep(step / 1000)  # (entries the site kept are drawn a moment after the step)
            waited += step
        for kind in there:
            over.left_out.pop(kind, None)
        over.left_out.update({kind: (wanted[kind], where) for kind, where in empty.items()})
        if empty and not over.noted:
            over.noted = True
            note_found(self.srv, run.job_id)

    async def _past_loading(self, over: LookedOver, data: dict[str, Any]) -> dict[str, Any]:
        """The page once a window over it that says only that the site is loading has gone (the site may still be
        writing over its boxes: SCREEN's reading of a resume, live), or as it is after pipeline.LOADING_WAIT
        seconds. One that stayed that long once on this job isn't waited out again."""
        deadline = time.monotonic() + (0 if over.loading_stayed else pipeline.LOADING_WAIT)
        while data.get("loading_window") and time.monotonic() < deadline:
            await asyncio.sleep(pipeline.WAIT_STEP)
            data = pipeline._rowed(await self.srv.browser.read_again())
        over.loading_stayed = over.loading_stayed or bool(data.get("loading_window"))
        return data

    async def _account_left(self, run: Run, ticked: Collection[str] = ()) -> None:
        """An account's page as the desk is about to press its button: what the site ticked or wrote on it while it was
        filled is looked over too. `ticked`: the boxes the desk ticked there itself."""
        with contextlib.suppress(Exception):
            data = await self.srv.browser.read_again()
            run.went_in.over.ours |= {(str(f.get("id")), str(f.get("label"))) for f in data.get("fields") or []
                                      if str(f.get("id")) in set(ticked)}
            await self._look_over(run, data, "account")

    def _keep_page(self, run: Run, step: str, name: str, data: dict[str, Any], prof: config.Profile) -> config.Profile:
        """A page of the form as it is now, kept with the profile each of its boxes was filled with: a box that shows
        what it did, not filled again since, keeps the one it had. The profile as it's kept (one for each change)."""
        over, put = run.went_in.over, run.went_in.put_in
        prof = next((b.prof for page in over.pages.values() for b in page.boxes.values() if b.prof.data == prof.data),
                    prof)
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        files = sum(f.get("kind") == "file" for f in fields)
        job, boxes = self.srv.tracker().get(run.job_id) or {}, dict[str, Left]()
        had = {b.place: b for b in over.pages[step].boxes.values()} if step in over.pages else {}
        for fid, place in pipeline._places_of(run, data).items():
            f = next(f for f in fields if str(f.get("id")) == fid)
            was = had.get(place)
            if was is not None and _asks_the_same(was.label, f) and was.value == f.get("value") \
                    and was.put is put.get(place):
                boxes[fid] = was
            else:
                boxes[fid] = Left(place, f.get("value"), put.get(place), prof, its_file(f, prof, job, files), _asks(f))
        at = pipeline._answers_page(data)
        once = {str(f.get("id")) for f in fields if pipeline._once_answer(run, f, at) is not None}
        over.pages[step] = LeftPage(name, fields, boxes, pipeline._guarded((data,)), once)
        return prof

    def _changed_since(self, run: Run, now: config.Profile) -> list[Look]:
        """The boxes of the application, on every page of it, whose answer in the profile or among the remembered ones
        is another since they were filled (review_check.changed_since). What was said of one that shows the profile's
        answer now is said no more."""
        over, looks = run.went_in.over, list[Look]()
        job, secrets = self.srv.tracker().get(run.job_id) or {}, pipeline._secret_values()
        for step, page in over.pages.items():
            was = {fid: b.prof for fid, b in page.boxes.items() if b.prof.data != now.data}
            files = sum(f.get("kind") == "file" for f in page.fields)
            theirs = {fid for fid, b in page.boxes.items() if b.place in over.hand
                      and over.hand[b.place][0] == b.value}
            theirs |= page.once
            if was:
                found, right = changed_since(page.fields, was, now, job, theirs)
                for fid, look in found.items():
                    f = next(f for f in page.fields if str(f.get("id")) == fid)
                    if fid in page.quiet or pipeline._kept_out(f, f.get("value"), secrets) \
                            or pipeline._kept_out(f, look.yours, secrets):
                        look = replace(look, shows="", yours="", quiet=True)
                    looks.append(replace(look, page=page.name))
                over.looks = {k: look for k, look in over.looks.items() if not (
                    k[0] == step and k[1] in right and look.code in ("other_answer", "no_source", "changed"))}
            for f in page.fields:
                fid = str(f.get("id"))
                if fid in page.boxes and (file := page.boxes[fid].file) and fid not in theirs and f.get("value") \
                        and its_file(f, now, job, files) != file:
                    looks.append(Look("old_file", _box_label(f), str(f.get("value")), page=page.name))
        return looks

    def _boxes_over(self, run: Run, data: dict[str, Any], prof: config.Profile, asked: Collection[str]
                    ) -> dict[str, Look]:
        """The things to look at in a page's boxes, by their ids: never with what a password's, a code's, an identity
        number's or a security question's box holds, nor one of the desk's own secrets, wherever it stands."""
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        job = self.srv.tracker().get(run.job_id) or {}
        mine, theirs, told = self._whose_boxes(run, data)
        found = {fid: look for fid, look in boxes(data, prof, job, mine=mine, theirs=theirs | set(asked),
                                                  attests=_would_attest)
                 if look.code not in (*NOBODYS, "unagreed") or fid not in told}
        secrets, guarded = pipeline._secret_values(), pipeline._guarded((data,))
        for f in fields:
            fid = str(f.get("id"))
            if fid in found and (fid in guarded or pipeline._kept_out(f, f.get("value"), secrets)
                                 or pipeline._kept_out(f, found[fid].yours, secrets)):
                found[fid] = replace(found[fid], shows="", yours="", quiet=True)
        return found

    @staticmethod
    def _whose_boxes(run: Run, data: dict[str, Any]) -> tuple[dict[str, Put | None], set[str], set[str]]:
        """Whose answers a page's boxes hold, by their ids: what the desk put in (None for an answer never kept), those
        that are the person's for sure, and those that only look put in by them."""
        fields = [f for f in data.get("fields") or [] if isinstance(f, dict)]
        places, put, hand = pipeline._places_of(run, data), run.went_in.put_in, run.went_in.over.hand
        asked_of = {str(f.get("id")): f for f in fields}
        mine = {fid: put[place] for fid, place in places.items()
                if place in put and _asks_the_same(run.went_in.put_asks.get(place), asked_of[fid])}
        at = pipeline._answers_page(data)
        for f in fields:  # (an answer given on the card for this application alone, in a form opened again since)
            fid = str(f.get("id"))
            if fid not in mine and (answer := pipeline._once_answer(run, f, at)) is not None:
                mine[fid] = Put(answer, answer)
        theirs, told = set[str](), set[str]()
        for f in fields:  # (their own answer on this job's card, whoever filled it in: theirs)
            answer = pipeline._once_answer(run, f, at)
            put_there = mine.get(str(f.get("id")))
            if answer is not None and _shows(f, f.get("value"), answer) \
                    or put_there is not None and put_there.own and _shows(f, f.get("value"), put_there.given):
                theirs.add(str(f.get("id")))
        for f in fields:  # (and what the person put in by hand, in whatever words the site has it since)
            value, sure, of = hand.get(places.get(str(f.get("id")), ""), (None, False, ""))
            if value is not None and _asks_the_same(of, f) and _shows(f, f.get("value"), value):
                (theirs if sure else told).add(str(f.get("id")))
        return mine, theirs, told

    def _first_page(self, run: Run, data: dict[str, Any], prof: config.Profile, known: bool, name: str) -> None:
        """The form's first page since the application was opened: may the site have opened it past pages the desk
        hasn't seen? Never at one looked over before, nor one that asks for the person's name (a form's first page
        does). A page the site numbers ("Step 3 of 5") says how many come before it; one it doesn't may be past some in
        a draft gone on with, in an application opened again once some of it was filled, or in an account the person had
        before, where one they began earlier opens where they left it."""
        over = run.went_in.over
        if not over.just_opened:
            return
        over.just_opened = False
        before = [where for where, _ in list(over.steps.values())[:-1]]
        forms = sum(where.startswith("application ") for where in before)
        numbers = step_numbers(data)
        if _form_begins(data, prof):
            over.opened_at = ""  # (from its first page, whatever an earlier visit began at)
        elif known:
            return
        elif numbers:  # (the account's page may be one of those before it; in a draft, that's not known)
            account = not run.draft and any(where.startswith("account ") for where in before)
            if max(numbers) - 1 > forms + account:
                over.opened_at = name
        elif run.draft or forms or run.begun_before or not (over.bar or over.glimpsed[0]) \
                and self._theirs_before(run, data, before):
            over.opened_at = name

    @staticmethod
    def _theirs_before(run: Run, data: dict[str, Any], before: list[str]) -> bool:
        """Is this an account the person had before this application (signed in to on the way, or already, by the page's
        "Sign out"; not one the desk just made), at a page that asks for more than a resume?"""
        theirs = any(where.startswith("account ") for where in before) or any(
            re.match(r"\s*(?:sign|log) ?(?:out|off)\s*$", str(a.get("text") or ""), re.I)
            for a in data.get("actions") or [])
        return theirs and not run.account_in and not run.account_made and any(
            f.get("kind") != "file" and not f.get("aside") for f in data.get("fields") or [])

    @staticmethod
    def _made_before(run: Run) -> bool:
        """Did a resume the desk made go into this application, and is it another than the desk would make now (their
        jobs, schools or details changed since, all of them gone, or a resume of their own named)? So it is where that
        can't be told."""
        if not run.went_in.over.made_of:
            return False
        try:
            return run.went_in.over.made_of != render.made_now(config.Profile.load())
        except Exception:  # (a profile or a mark that can't be read just now)
            return True

    async def _to_look_at(self, run: Run, data: dict[str, Any]) -> list[Look]:
        """At the review page (or a one-page form's Submit): everything on the application the person should look at
        before it goes, none where the desk may send it: its pages' (_look_over, this one's as it is now), pages of it
        the desk never saw, their details changed since it was filled, the review page's words against the profile's,
        their name on it, no way into an application still on it, and the resume it asks for. What concerns the whole of
        it comes first, before a box's."""
        self.srv.browser.stay_in(run.page)
        await self._look_over(run, data)
        over = run.went_in.over
        boxes_looks = list(over.looks.values())
        looks: list[Look] = []
        try:
            prof = config.Profile.load()
            changed = self._changed_since(run, prof)
            boxes_looks = [*changed, *over.looks.values()]
            shown = await self.srv.browser.all_words(WORDS_READ)
            looks += _as_its_sent(data, shown)
            looks += [look for lost in run.went_in.emptied.values() for look in lost]
            looks += [look for waiting in run.went_in.greyed.values() for look in waiting]
            if (gone := await self._gone(run, data, {})).matters():
                looks += gone.looks()
            if signs := await self.srv.browser.unfilled_signature(data):  # (one the desk can't fill, nor see filled)
                looks.append(Look("applying_agrees", why=f"\u201c{signs}\u201d"))
            elif not any(look.code == "applying_agrees" for look in boxes_looks):
                looks += await self._agreement_held(run, data)
            words = " ".join(shown.split())
            looks += [Look("review_page", why=why) for why in page_findings(words, profile_values(prof.data))]
            if said_down := stand_in(words):
                looks.append(Look("stand_in", why=said_down))
            bar = await self.srv.browser.steps_bar()
            if unseen := _unseen(over, bar):
                looks.append(Look("unseen", why=unseen))
            elif over.named and not over.asked_who and not bar and not run.account_in and not run.account_made:
                looks.append(Look("unseen", why=THEY_WENT_ON if over.they_went_on else NEVER_ASKED))
            # (its posting's words, as the search or the link's own page gave them: one may draw them after its Apply)
            job = self.srv.tracker().get(run.job_id) or {}
            said_there = _applying_agrees("\n".join(line for line in str(job.get("description") or "").splitlines()
                                                   if _GOING_ON.search(line)), [])
            if said_there and not any(look.code == "applying_agrees" for look in boxes_looks):
                looks.append(Look("applying_agrees", why=f"\u201c{said_there}\u201d", page="the job's posting"))
            # (once, where a name box shows another's: that box is said already)
            said = any(look.code in ("other_answer", "changed", "profile") and "name" in look.label.lower()
                       for look in boxes_looks)
            await self._entries_left(run)
            # (nor those its last page names all of: added since, by the person)
            left = {kind: n for kind, n in over.left_out.items() if not _names_all(profile_entries(
                prof, "work_history" if kind == "work" else "education_history"), shown)}
            if left:
                looks.append(Look("entries_left_out", why=_left_out_said(left)))
            if not over.named and not said:
                looks.append(Look("no_name"))
            if way := pipeline._way_in_left(data):
                looks.append(Look("way_in", label=way))
            if (heading := over.by_heading or heading_kept(self.srv, run.job_id)) \
                    and not any(look.code in OF_A_HEADING for look in boxes_looks):
                looks.append(Look("check_file", pipeline.clean_label(heading) or "Resume"))
            if over.resume_asked and not over.resume_in and prof.get("documents.resume"):
                looks.append(Look("no_resume"))
            if self._made_before(run) and not any(look.code == "old_file" and "letter" not in look.label.lower()
                                                  for look in boxes_looks):
                looks.append(Look("old_file", "Resume", why="the resume the desk made for you, which may be from "
                                                            "before you changed what it is made of"))
        except Exception:
            logging.getLogger(__name__).warning("job %s: its review page wasn't looked over", run.job_id, exc_info=True)
            looks.append(Look("unread", page=pipeline._page_name(data)))
        whole = [look for look in boxes_looks if look.code in ("applying_agrees", "unread")]  # (a page's, not a box's)
        return [*looks, *whole, *(look for look in boxes_looks if look not in whole)]

    async def _agreement_held(self, run: Run, data: dict[str, Any]) -> list[Look]:
        """The agreement that gives up a right of the person's which the page with the Submit holds, with no box that
        takes it: sending the application may agree to it, as a step's button may (Applier._going_on_agrees). Not what
        it only repeats of the application: a question of the pages gone on from that is about other work, and the
        profile's own past work."""
        jobs = config.Profile.load().get("work_history") or []
        work = [str(value) for job in jobs if isinstance(job, dict) for value in job.values()]
        held = await self.srv.browser.agreement_there(data, str((its_submit(data) or {}).get("text") or ""), sends=True,
                                                      asked=run.went_in.over.asked, work=work)
        return [Look("agreement", why=f"\u201c{pipeline._said_of(held)}\u201d")] if held else []

    async def _last_page_looks(self, run: Run, data: dict[str, Any]) -> int:
        """The page a Submit led to, whose own button sends the application (NEOGOV's Certify & Submit), looked over
        before the desk presses that one by itself: how many things there are for the person to look at first, each
        listed on the job's card (Run.look_at) and only there, as they hold answers."""
        had = set(run.went_in.over.looks)
        await self._look_over(run, data)
        looks = [look for key, look in run.went_in.over.looks.items() if key not in had] + _as_its_sent(data, "")
        looks += await self._agreement_held(run, data) if not looks else []
        if looks:
            self._log(run, f"to look at before it's sent: {looks_said(looks)}")
            run.look_at = lines_said(looks, pipeline._page_name(data))
        return len(run.look_at) if looks else 0


# Words only an entry shown has: its dates ("Mar 2019 - Jun 2021", "2019 to present")
_AN_ENTRYS_DATES = re.compile(r"\b(?:19|20)\d\d\s*(?:[-\u2013\u2014]|to\b)\s*(?:\w+\.?\s+|\d{1,2}/)?(?:(?:19|20)\d\d|"
                              r"present|current|now)\b", re.I)


def _named_by(entry: dict[str, Any], words: str) -> bool:
    """Do these words name this job, by its title and its employer, or this school?"""
    names = [entry.get("school")] if entry.get("school") else [entry.get("title"), entry.get("company")]
    given = [pipeline.norm(n) for n in names if pipeline.norm(n)]
    return bool(given) and all(f" {n} " in words for n in given)


def _names_one(entries: list[dict[str, Any]], words: str) -> bool:
    said = f" {pipeline.norm(words)} "
    return any(_named_by(e, said) for e in entries)


def _names_all(entries: list[dict[str, Any]], words: str) -> bool:
    said = f" {pipeline.norm(words)} "
    return bool(entries) and all(_named_by(e, said) for e in entries)


def _left_out_said(left: Mapping[str, tuple[int, str]]) -> str:
    """The profile's jobs and schools a step was gone past without, for the card."""
    what = {"work": "job", "education": "school"}
    kinds = [kind for kind in what if kind in left]
    names = " and ".join(f"your {what[k]}" if left[k][0] == 1 else f"your {left[k][0]} {what[k]}s" for k in kinds)
    one = len(kinds) == 1 and left[kinds[0]][0] == 1
    where = " and ".join(dict.fromkeys(" ".join(left[k][1].split())[:60].title() if left[k][1].isupper()
                                       else " ".join(left[k][1].split())[:60] for k in kinds))
    return (f"{names} {'is' if one else 'are'}n't on this form: add {'it' if one else 'them'} on its step with "
            f"{where}, or send it without {'it' if one else 'them'}")


# (an application the person began earlier, which the site went on with by itself where they were signed in)
NEVER_ASKED = ("it shows your name, though no page the desk went through asked for it or for how to reach you, so "
               "there may be pages before them that the desk hasn't looked at")
# (nor this: pages the desk filled, gone on from by the person's own press)
THEY_WENT_ON = ("you went on from pages of it before the desk had looked them over, so look through those before "
                "it's sent")


def _applying_agrees(text: str, fields: list[dict[str, Any]]) -> str:
    """review_check.applying_agrees, where a plain at-will statement is taken with settings.accept_notices alone."""
    said = applying_agrees(text, fields)
    return applying_agrees(text, fields, at_will=True) if said and pipeline._may_accept_notices() else said


def _as_its_sent(data: dict[str, Any], text: str) -> list[Look]:
    """What's on the page that sends the application, and none of its boxes': a dialog open over it, a button that
    agrees to more, and a certification that is the person's (settings.accept_notices off)."""
    looks: list[Look] = []
    if name := _over_the_page(data):
        looks.append(Look("dialog", why=name))
    button = str((its_submit(data) or {}).get("text") or "")
    if (its_submit(data) or {}).get("sends") == "unknown":  # (Phenom's newer form: the person's alone)
        looks.append(Look("may_send", label=" ".join(button.split())))
    if _never_for_them(button):
        looks.append(Look("button", label=" ".join(button.split())))
    if not pipeline._may_accept_notices() and (why := sending_certifies(text, button, data.get("fields") or [])):
        looks.append(Look("certify", why=f"\u201c{why}\u201d"))
    return looks


def lines_said(looks: list[Look], here: str) -> list[str]:
    """The things to look at as the card of an application waiting on the page `here` says them, each once: a wrong
    answer shown on an earlier page and on this one too is said on this one, where it can be put right."""
    now = {(look.code, look.label, look.shows, look.yours) for look in looks if look.page == here}
    return list(dict.fromkeys(look.said(here) for look in looks
                              if look.page == here or (look.code, look.label, look.shows, look.yours) not in now))


def things_said(n: int) -> str:
    """How many things there are to look at, for a sentence on the card, which lists them under it."""
    return f"{n} thing{' on it is' if n == 1 else 's on it are'} for you to look at first"


def _found_file(srv: Any, job_id: int) -> Path | None:
    job = srv.tracker().get(job_id, with_description=False) or {}
    return Path(job["folder"]) / FOUND_FILE if job.get("folder") else None


def note_found(srv: Any, job_id: int, heading: str = "") -> None:
    """Kept in the job's folder: that something on its application is for the person to look at (never what), and the
    label of a resume box it has only as a heading (`heading`)."""
    try:
        if (path := _found_file(srv, job_id)) is not None and (heading or not path.is_file()):
            path.parent.mkdir(parents=True, exist_ok=True)
            config.write_text_atomic(path, json.dumps({"found": True, **({"heading": heading} if heading else {})}))
    except Exception:
        logging.getLogger(__name__).warning("couldn't keep that job %s has something to look at", job_id, exc_info=True)


def heading_kept(srv: Any, job_id: int) -> str:
    """The label of the resume box an application has only as a heading, as note_found kept it; "" where it has none."""
    path = _found_file(srv, job_id)
    if path is None or not path.is_file():
        return ""
    return str(json.loads(path.read_text(encoding="utf-8")).get("heading") or "")


def begun_before(srv: Any, run: Run) -> bool:
    """Was this application begun before the desk was started: something was found on it, or, the first time this run
    of it is driven, the tracker has had it under way (or its card is back from then: Run.left_at_restart)? What was
    found is forgotten, and what it was filled with; and a site that kept the draft may go on past those pages."""
    try:
        first, run.driven = not run.driven, True
        if first:  # (skipped since, or not; but for one the person applies to again: never_reached.AGAIN)
            events = srv.tracker().events(run.job_id)
            again = max((i for i, e in enumerate(events) if e.get("note") == never_reached.AGAIN), default=-1)
            if any(e.get("status") in ("in_progress", "ready_to_submit") for e in events[again + 1:]):
                return True
        path = _found_file(srv, run.job_id)
        if path is not None and path.is_file():
            if (srv.tracker().get(run.job_id, with_description=False) or {}).get("status") not in pipeline.FINISHED:
                return True
            path.unlink(missing_ok=True)
    except Exception:
        logging.getLogger(__name__).warning("couldn't look for what was found on job %s", run.job_id, exc_info=True)
        return True
    return False


def _box_label(f: dict[str, Any]) -> str:
    return next(iter(sorted(box_names(f) - {""}, key=len, reverse=True)), "Resume") if not f.get("label") \
        else " ".join(str(f["label"]).split())[:80]


def _unseen(over: LookedOver, bar: list[tuple[str, str]]) -> str:
    """Pages of this application the desk never looked over, said ("" for none): steps the site's progress bar has as
    done that weren't seen (a draft opened at the step an earlier visit left it on; the account's own step apart), or,
    where the bar doesn't say, the pages before the one the site opened it at."""
    done = [name for name, state in bar if state == "completed"]
    missed = [name for name in done if pipeline.norm(name) not in over.bar and not _ACCOUNT_STEP.search(name)]
    if missed:
        names, one = [f"\u201c{name}\u201d" for name in missed], len(missed) == 1
        said = names[0] if one else f"{', '.join(names[:-1])} and {names[-1]}"
        return (f"{said} {'was' if one else 'were'} already filled in when the desk got there, so it hasn't looked at "
                f"{'it' if one else 'them'}")
    if not bar and not over.opened_at and over.numbers:
        gone = [str(n) for n in range(min(over.numbers), max(over.numbers)) if n not in over.numbers]
        if gone:
            which = f"step {gone[0]}" if len(gone) == 1 else f"steps {', '.join(gone[:-1])} and {gone[-1]}"
            return (f"the site went past {which} without showing {'it' if len(gone) == 1 else 'them'}, so there may be "
                    "answers there that the desk hasn't looked at")
    if over.opened_at and not done:
        return (f"the site opened this application at \u201c{over.opened_at}\u201d, so there may be pages before it "
                "that the desk hasn't looked at")
    return ""


def _would_attest(box: dict[str, Any]) -> bool:
    """Would the desk tick or pick this itself, by the rules (settings.accept_notices): an attestation that the
    application is true, the employer's terms or privacy notice, already on it (the site ticked it)?"""
    with contextlib.suppress(Exception):
        if not pipeline._may_accept_notices():
            return False
        want = pipeline._attestation({**box, "value": None})
        return want is True and box.get("value") is True or want is not None and want is not True \
            and pipeline.norm(want) == pipeline.norm(box.get("value"))
    return False


def looks_said(looks: list[Look]) -> str:
    """The things to look at for the job's log: each one's kind and the box it's about, never an answer, nor a security
    question's words."""
    return "; ".join(dict.fromkeys(
        look.code.replace("_", " ") + (f" (\u201c{look.label}\u201d)" if look.label and not look.quiet else "")
        for look in looks))

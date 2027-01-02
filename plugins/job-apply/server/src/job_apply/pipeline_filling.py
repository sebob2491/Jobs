"""Filling a job's pages, for Applier (a mixin): the person's answers for one application, the profile's
(srv.autofill), a saved draft's changes kept, and the entry blocks left short, added past the profile's or unfit
for it."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from . import config, tally
from .autofill import (SIGN_UP_DECLINED, UNIT_MARKS, anothers_section, asked_with, classes_only, clean_label,
                       degree_kinds_listed,
                       degree_not_listed, entry_named, entry_of, held_job_of, held_jobs_end, is_empty_value,
                       listed_names, month_missing, no_choice_for_no_degree, norm, parse_month_year, past_places,
                       profile_entries, school_not_listed, site_default, typed_id, unset_choice, _profile_employers,
                       with_address)
from .browser import final_text
from .browser_blocks import card_dates, shows_end
from .browser_hands import Hands

if TYPE_CHECKING:
    from .pipeline import Run, _Pass, _Then

# how long a skill row may take to go once its delete is pressed, seconds
ROW_GONE_WAIT = 5
# the boxes an Oracle application holding answers the site kept shows them in (Run.kept_looked): its lists and choices,
# never the country and phone code lists it may set for anyone (the third review of 0.3.244)
_KEPT_KINDS = {"select", "listbox", "combobox", "radio_group"}
_PRESET_FOR_ANYONE = re.compile(r"\b(?:country|countries|phone|dial\w*|calling code|region|state|province|language|"
                                r"locale|prefix|suffix)\b")

# what the card is told of a box whose answer didn't go in: what it needs to ask it, and its place (placed_key)
_ASKED_AGAIN = ("id", "kind", "label", "section", "sublabel", "required", "options", "multiple", "twin", "row_text",
                "skill_row", "site_adds", "take_out")


# from how many skill rows on one card they're asked as one block
SKILL_BLOCK_ROWS = 5


def _history_names(prof: config.Profile) -> set[str]:
    """The profile's job titles, employers, schools and degrees (with their majors too), as norm reads them."""
    out = [str(c) for c in _profile_employers(prof)]
    out += [str(e.get(k) or "") for e in profile_entries(prof, "work_history") for k in ("title", "company")]
    for e in profile_entries(prof, "education_history"):
        school, degree, major = (str(e.get(k) or "") for k in ("school", "degree", "major"))
        out += [school, degree, *((f"{degree} {major}", f"{degree} in {major}") if degree and major else ())]
    return {norm(n) for n in out} - {""}


def skill_block(questions: list[dict[str, Any]], prof: config.Profile) -> dict[str, Any] | None:
    """A card's many skill rows as one block: what it says, and which of its questions (by their place on the card)
    look like the person's jobs or school, and which aren't among the skills their profile lists. The card and
    Claude's tools both say it from this. A level is never picked here."""
    asked = [i for i, q in enumerate(questions) if q.get("skill_row") and not q.get("in_browser")]
    if len(asked) < SKILL_BLOCK_ROWS:
        return None
    listed = {norm(n) for n in listed_names(prof, "skills", "certifications")}
    past = _history_names(prof) - listed
    history = [i for i in asked if norm(questions[i]["skill_row"]) in past]
    rows = [i for i in asked if i not in history]
    # (with no skills listed, "not in my profile" would be every row: not offered)
    unlisted = [i for i in rows if listed and questions[i].get("take_out")
                and norm(questions[i]["skill_row"]) not in listed]
    levels = list(dict.fromkeys(str(o) for i in rows for o in questions[i].get("options") or []
                                if o and not re.match(r"(select|choose|--|no selection$|certification|licen[sc]e)",
                                                      str(o), re.I)))
    said = (f"This site made {len(asked)} skills out of the resume and wants a level for each."
            if any(questions[i].get("site_adds") for i in asked) else
            f"This page has {len(asked)} skill rows that each want a level.")
    return {"said": said, "levels_said": "Give all still unanswered the same level", "levels": levels,
            "unlisted_said": "Take out all that aren't in my profile's skills", "unlisted": unlisted,
            "history_said": "These look like your jobs or school, not skills", "history": history,
            "history_out_said": "Take these out", "history_out": [i for i in history if questions[i].get("take_out")],
            "rows": rows}


def asked_count(questions: list[dict[str, Any]], whole: list[dict[str, Any]] | None = None) -> int:
    """How many questions a card says it asks: its skills block (skill_block) is one, however many rows it has.
    Whether there is a block goes by the `whole` card, where `questions` are those left of it."""
    def rows(asked: list[dict[str, Any]]) -> int:
        return sum(bool(q.get("skill_row") and not q.get("in_browser")) for q in asked)
    here, block = rows(questions), rows(questions if whole is None else whole) >= SKILL_BLOCK_ROWS
    return len(questions) - (here - 1 if here and block else 0)


def would_fill(run: Run, field: dict[str, Any], answer: Any = None) -> bool:
    """Would an answer of the person's for this box go in (_fill_once)? Into an empty one, one still on its own "Not
    Specified", which isn't an answer (Kforce's, the probe of Oct 12), one on the site's first choice where the answer
    is another (the review of 0.3.138), or one on a wrong date the desk itself put in; never an agreement's signature,
    typed by the person alone."""
    value = field.get("value")
    return not field.get("signs") and (
        is_empty_value(value) or unset_choice(field)
        or site_default(field) and (answer is None or norm(answer) != norm(value))
        or value == run.left_wrong.get(pipeline.own_key(field), {}).get("value", ""))


@dataclass
class AskedBoxes:
    """What a card asked under one answer's key, and the page's other boxes the same key answers, as they were then."""
    total: int  # how many boxes on the page had the key, filled or not
    asked: int  # how many of them the card asked
    ids: set[str]  # the asked ones
    others: dict[str, str]  # the rest, with what each held
    places: set[str]  # the asked ones' own keys (pipeline.own_key), for an answer kept by its label alone


def _anothers(field: dict[str, Any], places: Collection[str]) -> bool:
    """Does this box stand under another person's or thing's heading, where the card asked none (`places`)? One drawn
    since in the asked one's place, with its words, is never taken for it there."""
    return not field.get("twin") and anothers_section(field.get("section")) and pipeline.own_key(field) not in places


def boxes_of(key: str, fields: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The boxes of a page that an answer kept under this key alone would be for (pipeline.once_key)."""
    return [f for f in fields if pipeline.once_key({key}, f) == key]


def _the_asked(run: Run, key: str, fields: list[dict[str, Any]],
               takes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Of the empty boxes the person's answer under `key` would go in (`takes`), those their card asked; none where that
    can't be told: the page has more boxes with the key than it had as the card was made, more would take the answer
    than were asked, one of them wasn't asked, or the boxes were drawn again so that which is which is lost. An answer
    kept by its label alone still goes in the asked box, where its section tells it from the rest."""
    boxes, was = boxes_of(key, fields), run.once_boxes.get(key)
    twins = any(f.get("twin") for f in boxes)
    if was is None:  # (an answer no card asked for)
        return [] if twins and len(takes) > 1 else takes
    takes = [f for f in takes if str(f["id"]) in was.ids or not _anothers(f, was.places)]
    here, new = {str(f["id"]) for f in boxes}, [f for f in takes if str(f["id"]) not in was.ids]
    told = len(boxes) <= was.total and len(takes) <= was.asked and not any(str(f["id"]) in was.others for f in takes)
    if told and new:  # (a box drawn again: only in the place of one that's gone, the others still holding theirs)
        lost = Counter(norm(v) for fid, v in was.others.items() if fid not in here and v)
        full = Counter(norm(str(f.get("value") or "")) for f in boxes if f not in takes)
        told = len(new) <= was.asked - len(was.ids & here) and not lost - full and not (
            key in run.once_page and norm(str(run.once[key])) in lost)
    if told:
        return takes
    return [] if twins else [f for f in takes if pipeline.own_key(f) in was.places]


def _after(q: dict[str, Any], fields: list[dict[str, Any]]) -> str:
    """Which of several boxes with the same words a question is for, where its row has none of its own (`row_text`):
    the list or choice just before it in the same part of the form, with what is chosen there ("Language: German",
    "Have you used a mill: Yes"), for the card alone to say; "" where that is no such box, has nothing chosen, reads
    the same before another of them, or may be the row's before (the rows begin with the box asked: one with the same
    words as it stands after the last of them too)."""
    def before(at: int) -> str:
        box, near = fields[at], fields[at - 1] if at else {}
        label, value = clean_label(near.get("label") or ""), near.get("value")
        if near.get("kind") not in _KEPT_KINDS or norm(near.get("section")) != norm(box.get("section")) or not label \
                or norm(label) == norm(clean_label(box.get("label") or "")) or not isinstance(value, str) \
                or is_empty_value(value) or unset_choice(near):
            return ""
        return f"{pipeline._short(label)}: {pipeline._short(value)}"

    places = [i for i, f in enumerate(fields) if pipeline.own_key(f) == pipeline.own_key(q)]
    at = next((i for i in places if str(fields[i].get("id")) == str(q.get("id"))), 0)
    if at and norm(fields[at - 1].get("label")) in {norm(f.get("label")) for f in fields[places[-1] + 1:]}:
        return ""
    said = {str(fields[i]["id"]): before(i) for i in places}
    mine = said.pop(str(q.get("id")), "")
    return "" if mine in said.values() else mine


def _skill_rows(fields: Iterable[dict[str, Any]]) -> tuple[Counter[str], Counter[tuple[str, str]]]:
    """What a skills and certifications table (Cornerstone's) holds: the names typed in its "Skill / Certification*"
    boxes, and each named row's level."""
    boxes = list(fields)
    return (Counter(str(f.get("value") or "") for f in boxes if f.get("kind") == "text"
                    and re.match(r"skill\s*/\s*certification\s*\*?$", clean_label(f.get("label") or ""), re.I)),
            Counter((str(f["skill_row"]), str(f.get("value") or "")) for f in boxes if f.get("skill_row")))


def _row_to_take_out(data: dict[str, Any], key: str, name: str) -> dict[str, Any] | None:
    """The "Type" of the one row named `name` that the person chose to take out, as their card showed it (the box's own
    `key`, its delete still plainly its own); None where it isn't so any more."""
    rows = [f for f in data.get("fields") or [] if f.get("skill_row") == name]
    return rows[0] if len(rows) == 1 and rows[0].get("take_out") and pipeline.own_key(rows[0]) == key else None


def _all_shown(entries: list[dict[str, Any]], words: str) -> bool:
    """Do a page's words name each of these jobs (its title and its employer) or schools?"""
    said = f" {norm(words)} "
    return all(any(names) and all(f" {n} " in said for n in names if n) for names in (
        [norm(e.get("school"))] if e.get("school") else [norm(e.get("title")), norm(e.get("company"))]
        for e in entries))


def _only_the_year(so: bool) -> str:
    """What the card says of a date the profile gives only a year of, where the box takes no date without its month."""
    return "It has only the year there, and the box needs the month. " if so else ""


def _flagged(box: dict[str, Any], page: dict[str, Any]) -> bool:
    """Does the page say this box is wrong: marked invalid, an error of its own, or one of the page's errors naming
    it?"""
    said = clean_label(box.get("label") or "").lower()
    return bool(box.get("invalid") or box.get("error")
                or said and any(said in str(e).lower() for e in page.get("errors") or []))


def _card_key(card: dict[str, Any]) -> str:
    """A saved job card's job, by employer and start (Run.cards_ended, Run.cards_theirs)."""
    start = parse_month_year(card_dates(card["dates"])[0])
    return f"{norm(card['company'])} {'/'.join(str(v) for v in start)}"


class FillingMixin:
    """Applier's filling."""

    if TYPE_CHECKING:  # (the applier's own)
        srv: Any
        standalone: bool
        _hears: dict[int, Any]

        def _log(self, run: Run, text: str) -> None: ...

        def _keep_heading(self, run: Run) -> None: ...

        def _pause(self, run: Run, need: str, reason: str, questions: list[dict[str, Any]] | None = None,
                   seen: dict[str, Any] | None = None, *, code: str) -> None: ...

        async def _look(self, text: bool = True) -> tuple[dict[str, Any], str]: ...

    @tally.timed("fill")
    async def _fill_once(self, run: Run, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Answers the person gave for this application only (not remembered). Returns the
        ones that didn't go in, by question: the field, the reason, and the entries to
        choose from when the answer was a group of them.

        An answer that didn't go in, or went in and was gone a moment later, gets a second
        try before the person is asked for it again: Eightfold's dropdowns (Lam's and
        Micron's consent questions, live) now and then take one only the second time."""
        if not run.once:
            return {}
        filled: set[str] = set()
        failed: dict[str, dict[str, Any]] = {}
        dropped: set[str] = set()  # (optional ones the site emptied after the second try: left empty)
        # (the page as it was, and each box an answer was sent to, with its key: for the "What went in" panel)
        first = data
        sent: dict[str, str] = {}
        given = dict(run.once)  # (as given: one held back below is in run.once no more)
        for attempt in range(2):
            fields = {f["id"]: f for f in data.get("fields") or []}
            # a box's own answer (the desk's "section | label | sub-label", for a label more than
            # one box has), else the answer to its label
            by_id = {fid: pipeline.once_key(run.once, f) for fid, f in fields.items()}
            # an answer stays with the page it first went in on: "If yes, please explain" about
            # relatives isn't the answer to a later page's "If yes, please explain" (the same step with its errors
            # shown is the same page: Robert Half's Workday, run 59, came back with "Errors Found" over it and an
            # answer lost, which was never put back)
            here = pipeline._answers_page(data)
            if attempt == 0:  # (an answer that is the site's first choice a list shows: the person's now, never asked
                # again for being the site's: the review of 0.3.138)
                same = [fid for fid, key in by_id.items() if key in run.once and run.once_page.get(key, here) == here
                        and site_default(fields[fid]) and norm(run.once[key]) == norm(fields[fid].get("value"))]
                if same:
                    await self.srv.browser.mark_judged(same, [])
            # (an identity number or an ID typed in goes in as a secret: never read back nor saved, typed_id)
            fills = [{"id": fid, "value": run.once[key], **({"secret": True} if typed_id(fields[fid]) else {})}
                     for fid, key in by_id.items()
                     if key in run.once and run.once_page.get(key, here) == here
                     # (never an optional box left empty before, while it still is optional and nothing says it's
                     # wrong: once required, or flagged, it's filled again: the third review of run 147's fixes)
                     and not (pipeline.own_key(fields[fid]) in run.once_left and not fields[fid].get("required")
                              and not _flagged(fields[fid], data))
                     and would_fill(run, fields[fid], run.once[key])]
            # (never into a box the card didn't ask about: a row the person or the site added since, one emptied since)
            for key in dict.fromkeys(by_id[f["id"]] for f in fills):
                takes = [fields[f["id"]] for f in fills if by_id[f["id"]] == key]
                asked_ids = {f["id"] for f in _the_asked(run, key, list(fields.values()), takes)}
                fills = [f for f in fills if by_id[f["id"]] != key or f["id"] in asked_ids]
                if not asked_ids:
                    self._hold_answer(run, key, takes[0], here)
            if not fills:
                break
            sent.update({f["id"]: by_id[f["id"]] for f in fills})
            run.did("", [fields[f["id"]] for f in fills if f["id"] in fields], data)
            out = await self.srv.fill_form(fills)
            pipeline._note_left_wrong(run, out.get("results", []), fields.values())
            self._said_unread(run, out.get("results") or [])
            failed = {by_id[r["id"]]: {**asked_with(fields[r["id"]], _ASKED_AGAIN),
                                       "error": r.get("error") or "didn't take",
                                       **({"options": r["options"]} if r.get("options") else {}),
                                       # (the group those are the entries of: the card says whose they are)
                                       **({"group": r["group"]} if r.get("group") else {})}
                      for r in out.get("results", []) if not r.get("ok") and r.get("id") in fields}
            for r in out.get("results", []):
                if r.get("group") and r.get("id") in fields:  # (a group's name is no answer: not kept as one)
                    with contextlib.suppress(OSError, ValueError, LookupError):
                        config.forget_group_pick(str(fields[r["id"]].get("label") or ""), r["group"], run.company)
            filled |= {by_id[f["id"]] for f in fills} - set(failed)
            for key in {by_id[f["id"]] for f in fills} - set(failed):
                run.once_page.setdefault(key, here)
            await asyncio.sleep(pipeline.ONCE_SETTLE)  # long enough for an answer that won't stick to be gone
            data, _ = await self._look(text=False)
            if attempt == 1:
                # gone again after the second try: the site won't keep it (UKG Pro's number box, run 147, empties itself
                # of anything but a number, and the desk said it filled the answer and asked for it again each round).
                # A required one goes back to the person, said so; never another answer made up in its place. An
                # optional one is left empty, and said in the log
                now = {f.get("id"): f for f in data.get("fields") or []}
                for f in fills:
                    key, box = by_id[f["id"]], now.get(f["id"])
                    if key in failed or box is None or not (is_empty_value(box.get("value")) or unset_choice(box)):
                        continue
                    asked = fields[f["id"]]
                    number = asked.get("numeric") or asked.get("input_type") == "number"
                    if not asked.get("required") and not box.get("required") and not _flagged(box, data):
                        # (that box alone, by its own key, is not tried again on every look at the page: the answer
                        # stays for any other box its label's key answers, the second review of run 147's fixes)
                        dropped.add(key)
                        run.once_left[pipeline.own_key(asked)] = pipeline.question_key(asked.get("label") or "")
                        self._log(run, "the site didn't keep your answer to the optional "
                                  f"“{pipeline._short(clean_label(asked.get('label') or '') or 'question')}”"
                                  + (" (the box takes a number)" if number else "") + ", so it's left empty")
                        continue
                    failed[key] = {**asked_with(asked, _ASKED_AGAIN),
                                   "error": "the site didn't keep your answer" + (
                                       ": this box takes a number" if number else ", and emptied the box again")}
        filled -= set(failed) | dropped
        given = {key: ", ".join(map(str, v)) if isinstance(v, list) else v for key, v in given.items()}
        pipeline._went_in(run, [{"id": fid, "value": given.get(key)} for fid, key in sent.items() if key in filled],
                          first, data, shown=data, own=True)
        if filled:
            self._log(run, f"filled {len(filled)} answer(s) you gave for this application")
        if failed:
            self._log(run, f"{len(failed)} of your answers didn't go in")
        return failed

    def _hold_answer(self, run: Run, key: str, box: dict[str, Any], page: tuple) -> None:
        """An answer of the person's that can't be told for which box it is any more (_the_asked): forgotten, so the
        empty box is asked for what it is, and never given to it by itself."""
        run.once.pop(key, None)
        run.once_page.pop(key, None)
        run.once_boxes.pop(key, None)
        run.once_held[key] = (page, run.once_held.get(key, ((), 0))[1] + 1)
        if box.get("twin"):
            self._log(run, f"left “{pipeline._short(clean_label(box.get('label') or '') or 'a box')}” as it is: the "
                      "form isn't as it was when you answered, and I can't tell which one your answer is for")

    def _boxes_asked(self, run: Run, data: dict[str, Any], questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """A card's questions (every card that asks for boxes of a page calls this), each with what the page as read
        (`data`) says of the boxes its answer would be for: kept beside the answers (Run.once_boxes) for the fill to
        hold it to; `alike` on one of several with the same words, how many the fill would put it in, asked or not
        (Desk._told_apart); and `in_browser` on one whose answer was held back once already, the form still having more
        than one: the person's to fill in the browser, so the card never asks it in a loop. Asked once more all the same
        where it's the only one left empty and the card can say which it is, by its row's words or by what stands just
        before it (`after`: _after)."""
        fields, here = data.get("fields") or [], pipeline._answers_page(data)
        marks: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(Exception):  # (a profile that doesn't read has no unit to keep out)
            for f in with_address(fields, config.Profile.load()):
                marks[str(f.get("id"))] = {k: f[k] for k in UNIT_MARKS if k in f}
        out = []
        for q in questions:
            q = {**marks.get(str(q.get("id")), {}), **q}
            own, bare = pipeline.own_key(q), pipeline.question_key(q.get("label") or "")
            if q.get("twin") and bare != own and bare in run.once and bare in run.once_boxes \
                    and own in run.once_boxes[bare].places and boxes_of(own, fields):
                # (answered by its words alone while it was the only one)
                run.once.pop(bare)
                run.once_boxes.pop(bare)
                self._hold_answer(run, own, q, here)
            after = _after(q, fields) if q.get("twin") and not q.get("row_text") else ""
            for key in {own, pipeline.once_key((), q)}:
                boxes = boxes_of(key, fields)
                mine = [x for x in questions if pipeline.once_key({key}, x) == key]
                ids = {str(x.get("id")) for x in mine} & {str(f["id"]) for f in boxes}
                others = [f for f in boxes if str(f["id"]) not in ids]
                places = {pipeline.own_key(x) for x in mine}
                drawn = len(mine) - len(ids)  # (asked under an id the page has drawn again since)
                again = [f for f in others if would_fill(run, f) and not _anothers(f, places)][:drawn]
                if run.once_page.get(key, here) != here:
                    # (the same question on a later step: the earlier step's answer stays there, and one given now is
                    # this step's; kept to the earlier page, it never went in and the card came back for ever)
                    run.once.pop(key, None)
                    run.once_page.pop(key, None)
                if key in run.once and (now := [f for f in boxes if f in again or f not in others]) \
                        and not _the_asked(run, key, fields, now):
                    self._hold_answer(run, key, now[0], here)  # (an earlier answer, for another box than these)
                run.once_boxes[key] = AskedBoxes(len(boxes), len(mine), ids | {str(f["id"]) for f in again}, {
                    str(f["id"]): str(f.get("value") or "") for f in others if f not in again},
                    places | {pipeline.own_key(f) for f in boxes if f in again or f not in others})
                page, times = run.once_held.get(key, ((), 0))
                # (one of several with the same words is asked once more where it's the one left empty and the card can
                # say which it is)
                once_more = times < 2 and (q.get("row_text") or after) and sum(would_fill(run, f) for f in boxes) < 2
                if len(boxes) > 1 and (page == here and (q.get("twin") and not once_more or times > 2) or times > 3):
                    q = {**q, "in_browser": True}
            if q.get("twin"):
                alike = sum(pipeline.own_key(f) == own and would_fill(run, f) for f in fields)
                q = {**q, "alike": alike, **({"after": after} if after and alike < 2 else {})}
            out.append(q)
        return out

    @tally.timed("fill")
    async def _autofill(self, run: Run, data: dict[str, Any], own: set[str] | None = None,
                        replacing: set[str] | None = None) -> dict[str, Any]:
        """The profile's answers into the page's empty boxes (srv.autofill). On a saved draft's pages (Run.draft: gone
        in through the site's "Continue Application", issue #112, note 38), once a page and only until the job first
        pauses after going in (from then on the person may be at work in its tab: a Resume, a tab the queue carried on
        with by itself, a card answered, and what they changed there is theirs), also into boxes that show another
        answer than the profile's: the draft's, given on an earlier visit, may be out of date. Never a box the profile
        doesn't answer, a self-identification or how-heard answer, this application's own answers (run.once), nor any
        other plan_autofill's refresh leaves alone. Said in the log either way. A box that won't take the profile's
        answer is read again: what it holds is said, and one left empty is asked as any box a fill didn't go into."""
        run.past_places |= past_places((f for f in data.get("fields") or [] if isinstance(f, dict)),
                                       config.Profile.load())
        prof = config.Profile.load()
        ends = {pipeline.own_key(f) for f in data.get("fields") or [] if isinstance(f, dict) and held_jobs_end(f, prof)}
        ends -= run.ends_looked  # (never taken out a second time: the person's, or the site's own again)
        run.ends_looked |= ends
        page = pipeline._answers_page(data)
        ats = pipeline.detect_ats(str(data.get("url") or ""))
        # (a Workday job's or school's block that already holds answers: its dates are no list or choice)
        blocks = [f for f in data.get("fields") or [] if isinstance(f, dict) and ats == "workday"
                  and re.search(r"^(?:work experience|education) \d+$", norm(f.get("section")))]
        jobs_page = ats == "workday" and bool(blocks or pipeline._EXPERIENCE_PAGE.search(
            " ".join(data.get("headings") or [])))
        # (what the person typed there, where the desk hears them: theirs, whatever the profile says)
        places = pipeline._places_of(run, data)
        hands = self._hears.get(run.job_id)
        typed = {fid for fid in (hands.wrote if hands is not None else ()) if places.get(fid) not in run.went_in.put_in}
        if (not run.kept_looked and not run.draft and not run.draft_off
                and (jobs_page or ats == "oracle_hcm" and any(isinstance(f, dict) and f.get("kind") in _KEPT_KINDS
                                                              for f in data.get("fields") or []))):
            # an Oracle application, on the first of its pages with a list or choices: one that shows answers there
            # the desk didn't give (the site's, kept from the person's earlier applications once its emailed code
            # signed them in: NV Energy's, the accounts check's runs 176 and 177, "No" to being over 18 among them, and
            # the page taken as ready) has them checked against the profile as a saved draft's are. Where the person
            # had worked in its tab before (a Resume, a tab the queue went on with), they may be theirs: left as they
            # are, and never sent by Submit for me (the review of 0.3.244)
            # (Workday reopens a draft it kept with no "Continue Application" button: its jobs and schools alone are
            # looked at, the first time they're seen. Any other answer it shows stays, held by the look over the page)
            run.kept_looked = True
            shown = [f for f in data.get("fields") or [] if ats == "oracle_hcm" and isinstance(f, dict)
                     and f.get("kind") in _KEPT_KINDS
                     and str(f.get("id")) not in (own or set()) and not is_empty_value(f.get("value"))
                     and not unset_choice(f) and not site_default(f)
                     and not _PRESET_FOR_ANYONE.search(norm(clean_label(f.get("label") or "")))]
            shown += [f for f in blocks if f.get("kind") not in ("checkbox", "file")
                      and str(f.get("id")) not in (own or set()) and not is_empty_value(f.get("value"))
                      and not unset_choice(f)]
            if ats == "workday":  # (never what the desk itself put in on an earlier look at this page)
                shown = [f for f in shown if places.get(str(f.get("id"))) not in run.went_in.put_in]
            shown = [f for f in shown if str(f.get("id")) not in typed]
            if shown and (run.hands_on or run.in_their_hands or ats == "workday" and hands is not None and hands.acts):
                # (on Workday a Resume pressed for a bot check is no sign the person typed there: each box that isn't
                # the profile's, or has no source, is held by the look over the page all the same)
                run.kept_unchecked = ats == "oracle_hcm"
                if run.kept_unchecked:
                    self._log(run, f"{pipeline._site(run, data)} shows answers on this application that may be ones it "
                          "kept from an earlier application of yours; I didn't check them against your profile, as "
                          "you'd worked in its tab, so check them before you press Submit")
            elif shown:  # (said once the check finds one that isn't the profile's: never of a new applicant's)
                run.draft = run.kept_answers = True
        checking = run.draft and not run.draft_off and not run.hands_on
        before = {str(f.get("id")): f for f in data.get("fields") or [] if isinstance(f, dict)}

        def replaced(filled: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Any, Any]]:
            # what else went into a box the draft had filled, and changed it (the third review: a preset country set
            # right, a list on its first choice answered again): the draft's answers changed all the same. Never a box
            # this pass filled itself (filled_ids: its "before" is the desk's own fill), nor one whose file kept from
            # before the desk replaced (`replacing`: said by _replaced_in, whether the draft is re-checked or not)
            out = []
            for f in filled:
                box = before.get(str(f.get("id"))) or {}
                old = box.get("value")
                if f.get("refreshed") or str(f.get("id")) in (own or set()) | (replacing or set()) \
                        or is_empty_value(old) or unset_choice(box) or norm(old) == norm(f.get("value")):
                    continue
                out.append((box, old, f.get("value")))
            return out
        # (what Workday kept is put right once a job: a heading more on the page, or the same jobs on another, and what
        # they show by then may be the person's)
        once = ats == "workday" and run.kept_answers and bool(run.draft_pages)
        if not checking or once or page in run.draft_pages:
            result = await self._profile_fill(run, ends)
            run.did("", result.get("filled"), data)
            if checking and (others := replaced(result.get("filled") or [])):
                self._draft_changes(run, others, data)
            return result
        run.draft_pages.add(page)
        keep = [str(f["id"]) for f in data.get("fields") or [] if f.get("id") is not None
                and (pipeline.once_key(run.once, f) in run.once or str(f["id"]) in typed)]
        if ats == "workday" and run.kept_answers:
            # (its jobs and schools alone, and none that has changed since the look: someone is at work there)
            own_ids, now = {str(f.get("id")) for f in blocks}, (await self._look(text=False))[0].get("fields") or []
            shows = {str(f.get("id")): f.get("value") for f in now if isinstance(f, dict)}
            keep = [fid for fid in {**before, **shows} if fid not in own_ids or fid in keep
                    or shows.get(fid) != before[fid].get("value")]
        result = await self._profile_fill(run, ends, refresh=True, keep=keep)
        run.did("", result.get("filled"), data)
        changed = [f for f in result.get("filled") or [] if f.get("refreshed")]
        refused = [f for f in result.get("failed") or [] if f.get("refreshed")]
        # what each box the refresh went into held, and holds now (for the job's "What went in" panel alone: the log,
        # notes and reports never say a draft's answer, which the profile no longer holds and no scrubber knows)
        changes: list[tuple[dict[str, Any], Any, Any]] = [
            (before.get(str(f.get("id"))) or {"id": f.get("id"), "label": f.get("label")},
             (before.get(str(f.get("id"))) or {}).get("value"), f.get("value")) for f in changed]
        changes += replaced(result.get("filled") or [])
        kept: list[dict[str, Any]] = []
        emptied: set[str] = set()
        if refused:
            now = {str(f.get("id")): f for f in (await self._look(text=False))[0].get("fields") or []}
            emptied = {str(f.get("id")) for f in refused if is_empty_value(now.get(str(f.get("id")), {}).get("value"))}
            # (one left empty is a fill that didn't go in, as any other: asked; one holding
            # something, said by its label)
            result["failed"] = [f for f in result.get("failed") or [] if not f.get("refreshed")
                                or str(f.get("id")) in emptied]
            kept = [f for f in refused if str(f.get("id")) not in emptied and str(f.get("id")) in now]
            for f in refused:  # (half typed, or emptied: changed all the same)
                box, held = before.get(str(f.get("id"))) or {}, now.get(str(f.get("id")), {}).get("value")
                if (str(held if held is not None else "")
                        != str(box.get("value") if box.get("value") is not None else "")):
                    changes.append((box or {"id": f.get("id"), "label": f.get("label")}, box.get("value"), held))
        if changes:
            self._draft_changes(run, changes, data)

        def named(fields: list[dict[str, Any]]) -> str:
            return ", ".join(dict.fromkeys(f"“{pipeline._short(clean_label(f.get('label') or '') or 'a field')}”"
                                           for f in fields))
        where = pipeline._where(data)
        # (an Oracle application's answers the site kept: said so where one wasn't the profile's, and nothing said where
        # they all were, which may be a new applicant's own or the desk's: Run.kept_answers)
        drafted = (f"checked the answers {pipeline._site(run, data)} kept from an earlier application of yours"
                   + (", or read from your resume" if ats == "workday" else "")
                   if run.kept_answers else "re-checked the saved draft's answers")
        if changed:
            self._log(run, f"{drafted} on {where}: {len(changed)} field(s) showed another "
                      f"answer than your profile's, so I put your profile's in: {named(changed)}")
        elif not refused and not run.kept_answers and (
                not replacing or any(not is_empty_value(f.get("value")) for fid, f in before.items()
                                     if fid not in replacing)):
            # (never of a box whose kept file the desk replaces: that's said on its own. With no other box showing an
            # answer, there's nothing to say here)
            self._log(run, f"re-checked the saved draft's answers on {where}: they match your profile")
        if refused:
            self._log(run, f"{drafted} on {where}: {len(refused)} field(s) wouldn't take "
                      "your profile's answer" + (f"; as they are now: {named(kept)}" if kept else "")
                      + (f"; {len(emptied)} left empty, so they're asked" if emptied else ""))
        return result

    @tally.timed("fill")
    async def _profile_fill(self, run: Run, ends: Collection[str] = (), **how: Any) -> dict[str, Any]:
        """The profile's answers into the job's page (srv.autofill, with `how`: redo, refresh, keep; `ends`: the end
        dates of jobs still held that no pass has been over yet, the only ones taken out), and the profile's
        other documents it uploaded said in the job's log (_said_uploads): every fill of the desk's comes here."""
        # (the desk's own No to a sign-up never goes over what the person answered for this application, nor into a
        # question already put to them on its card: autofill's `answered`)
        asked = {pipeline.once_key((), q) for q in run.questions or [] if isinstance(q, dict)}
        answered = {*(run.ends_looked - set(ends)), *run.once, *run.once_held, *asked, *run.asked_once,
                    *run.asked_once.values()} - {""}
        self._keep_heading(run)  # (before the resume goes in: a tab or a desk that ends midway forgets nothing)
        made, over, result = self.srv.browser.made_resumes, run.went_in.over, dict[str, Any]()
        made.pop(run.page, None)
        cards = self.srv.CARD_KEYS.set({key: run.once_page.get(key) for key in run.once})
        try:
            result = await self.srv.autofill(job_id=run.job_id, answered=sorted(answered), **how, **(
                {"asked_apart": {k: sorted(ids) for k, ids in run.remembered.items()}} if run.remembered else {}))
        finally:
            self.srv.CARD_KEYS.reset(cards)
            # (one the page held already goes by what it was made of when it went in; so does one that may have gone in
            # as the fill failed)
            rows = [f for f in result.get("filled") or [] if f.get("from") == "documents.resume"]
            if any(f.get("uploaded") for f in rows):
                over.made_of = made.get(run.page, "")
            elif made.get(run.page):
                # (one there before the desk came, under the made one's name: kept by the site, from no one knows when)
                over.made_of = over.made_of or ("kept" if rows else made[run.page])
        pipeline._note_left_wrong(run, result.get("failed") or [], result.get("failed") or [])
        self._said_uploads(run, result)
        self._said_declined(run, result)
        self._said_unread(run, result.get("filled") or [])
        return result

    async def _note_theirs(self, run: Run) -> None:
        """At the start of a pass over a tab the person may have worked in (their Carry on, or in_their_hands): the job
        cards already on the page are theirs from here on, as they may have saved or made them, so no end date is
        taken off one. A card the desk itself goes on to afterwards is the desk's to put right. So is a file listed in
        a resume box since the desk last read it (Browser.their_files), and the desk's own never goes in over it."""
        if run.hands_on or run.in_their_hands:
            run.cards_theirs.extend(_card_key(c) for c in await self.srv.browser.job_cards())
            with contextlib.suppress(Exception):  # (a tab mid-way through loading: nothing of theirs is told there)
                data, _ = await self.srv.browser.peek(run.page)
                await self.srv.browser.their_files(run.page, data["fields"], data["errors"])
                await self.srv.browser.once_theirs_are_in(run.page, data["fields"])

    async def _end_held_jobs(self, run: Run, data: dict[str, Any]) -> bool:
        """A job the person still holds, ended by the site's reading of the resume (UKG Pro makes a card of each job,
        and ends one still held on the month of the day): the end date taken off with the card's own editor, once a card
        a job, and the profile's title put in where the card's is the site's "<title>, <employer>". Only where the card
        is that job for certain (autofill.held_job_of), and only while its end is this month (the site's reading puts
        the day's month there): an end of any other date is one the person or an earlier visit gave. Never a card the
        person had on the page at a Carry on (_note_theirs), nor any where they may have saved one at a stop and come
        back from it (Run.cards_by_hand), or in an application begun before the desk was started; nor a saved draft, nor
        while an editor of the cards is open (someone is at work in it). One still showing an end is noted
        (Run.end_shown: never sent by Submit for me). The cards are read again after each save, as the site may draw its
        list in another order. True when a card's editor was opened (the page is looked at again)."""
        cards = await self.srv.browser.job_cards()
        if not cards:
            return False
        prof = config.Profile.load()
        # (yesterday's too: a card made just before the month turned)
        read = {(f"{day.month:02d}", str(day.year)) for day in (date.today(), date.today() - timedelta(days=1))}
        opened = False
        while True:
            theirs = run.draft or any(c["open"] for c in cards)
            shown = False
            for card in cards:
                start, end = card_dates(card["dates"])
                entry, may = held_job_of(prof, card["company"], start)
                if not may or not shows_end(card["dates"]):
                    continue
                key = _card_key(card)
                typed = f"{card['month'].zfill(2)}/{card['year']}"  # (the editor's own record agrees with what's shown)
                if (entry is None or theirs or key in run.cards_ended
                        or parse_month_year(typed) != parse_month_year(start) or parse_month_year(end) not in read):
                    shown = True
                    continue
                if key in run.cards_theirs or run.cards_by_hand or run.begun_before:
                    shown = True
                    line = ("left the end date on a job you still hold, as you may have put it there: check it before "
                            "you press Submit")
                    if line not in run.log:
                        self._log(run, line)
                    continue
                break
            else:
                run.end_shown = shown
                return opened
            run.cards_ended.append(key)
            title = str(entry.get("title") or "").strip()
            # (only the site's own reading of a title is replaced: any other is the person's)
            read_as = {norm(f"{title}, {employer}") for employer in (card["company"], str(entry.get("company") or ""))}
            run.did("pressed", "Save")
            ended = await self.srv.browser.end_job_card(card, title if norm(card["title"]) in read_as else "")
            opened = True
            if ended:
                self._log(run, "took the end date off the job you still hold, which the site had read from your resume")
            else:
                self._log(run, "couldn't take the end date off a job you still hold, which the site had read from your "
                          "resume: check it before you press Submit")
            cards = await self.srv.browser.job_cards()

    async def _end_open_jobs(self, run: Run, data: dict[str, Any]) -> bool:
        """_end_held_jobs for a job that stands open in numbered boxes (UKG Pro's first step, before its cards are
        saved): the same end date taken off, and the profile's title put in, under the same guards. The job is found by
        its employer, its start, its title and its end, never by its place. Nor where the person may have typed in the
        tab, or answered one of these boxes: what stays is held by the look over the page. True when a box was
        changed."""
        if (pipeline.detect_ats(str(data.get("url") or "")) != "ukg" or run.draft or run.hands_on
                or run.in_their_hands or run.begun_before or run.cards_by_hand):
            return False
        prof = config.Profile.load()
        read = {(f"{day.month:02d}", str(day.year)) for day in (date.today(), date.today() - timedelta(days=1))}
        blocks: dict[str, list[dict[str, Any]]] = {}
        for f in data.get("fields") or []:
            if isinstance(f, dict) and re.search(r"\bwork experience \d+$", norm(f.get("section"))):
                blocks.setdefault(norm(f.get("section")), []).append(f)
        places, hands = pipeline._places_of(run, data), self._hears.get(run.job_id)
        typed = {fid for fid in (hands.wrote if hands is not None else ()) if places.get(fid) not in run.went_in.put_in}
        changed = False
        for boxes in blocks.values():
            if any(str(f.get("id")) in typed for f in boxes):  # (someone is at work in it: the look holds what stays)
                continue
            named = {norm(clean_label(f.get("label") or "")): f for f in boxes}
            title, company = named.get("job title"), named.get("company organization") or named.get("company")
            month, year = named.get("month"), named.get("year yyyy") or named.get("year")
            to_month, to_year = named.get("to month"), named.get("to year")
            if not (title and company and month and year and to_month and to_year) \
                    or norm(year.get("sublabel")) != "from year":
                continue
            if any(pipeline.once_key(run.once, f) in run.once for f in (title, company, month, year, to_month,
                                                                        to_year)):
                continue
            employer = str(company.get("value") or "")
            start = f"{month.get('value') or ''} {year.get('value') or ''}"
            entry, _ = held_job_of(prof, employer, start)
            if entry is None or parse_month_year(f"{to_month.get('value') or ''} {to_year.get('value') or ''}") \
                    not in read:
                continue
            own = str(entry.get("title") or "").strip()
            read_as = {norm(f"{own}, {name}") for name in (employer, str(entry.get("company") or ""))}
            shown = norm(title.get("value"))
            if not own or shown not in read_as | {norm(own)}:
                continue
            once = f"open job {norm(employer)} {parse_month_year(start)}"
            if once in run.ends_looked:  # (put back since: the person's, or the site's own again)
                continue
            run.ends_looked.add(once)
            was = str(to_month.get("value") or ""), str(to_year.get("value") or ""), str(title.get("value") or "")
            if (place := places.get(str(to_year["id"]))) is not None:
                # (emptying a box is a key pressed there: the desk's own, never heard as the person's)
                run.went_in.put_in.setdefault(place, pipeline.Put("", "", ruled=True))
            done = await self.srv.browser.end_open_job(to_month["id"], to_year["id"], title["id"],
                                                       own if shown in read_as else "", was)
            if done is None:
                run.went_in.put_in.pop(place or "", None)
                continue
            if hands is not None:
                await hands.look()  # (its own key is heard by now, before the desk says it has put all in: _put_all)
            if done:
                self._log(run, "took the end date off the job you still hold, which the site had read from your resume")
            else:
                self._log(run, "couldn't take the end date off a job you still hold, which the site had read from your "
                          "resume: check it before you press Submit")
            changed = True
        return changed

    def _said_declined(self, run: Run, result: dict[str, Any]) -> None:
        """The No the desk said for the person to a sign-up a site wouldn't go on without an answer to
        (settings.decline_sign_ups: autofill.SIGN_UP_DECLINED), each said once in the job's log with its question."""
        for f in result.get("filled") or []:
            if f.get("from") != SIGN_UP_DECLINED:
                continue
            run.went_in.declined = True  # (never said to be the profile's or the person's: _call_ready)
            asked = pipeline._box_said({"label": f.get("label") or ""})["label"]
            line = (f"said {pipeline._short(str(f.get('value') or 'No'))} to \u201c{asked}\u201d for you "
                    "(the site wouldn't go on without an answer)")
            if line not in run.log:
                self._log(run, line)

    def _said_unread(self, run: Run, filled: list[dict[str, Any]]) -> None:
        """A date picked in a box's calendar that the box shows in a way the desk can't read ("Jan 4", with no year):
        left as it is, and said once in the job's log for the person to look at."""
        for f in filled:
            if f.get("unread"):
                asked = pipeline._box_said({"label": f.get("label") or ""})["label"]
                line = (f"picked the date for “{asked}” in its calendar, and I can't tell from what the box shows "
                        "whether it's the right one. Check it before you submit.")
                if line not in run.log:
                    self._log(run, line)

    def _said_uploads(self, run: Run, result: dict[str, Any]) -> None:
        """The profile's other documents a fill uploaded (its transcripts, reference list or certificates: autofill's
        documents_asked), each said in the job's log with the box it went into ("uploaded your transcripts to “Please
        upload your Unofficial Transcripts”"), and a reference list the desk made from the profile's references:
        entries said as that. Never a file's name (it may hold the person's name or more), nor a reference's details."""
        for f in result.get("filled") or []:
            if f.get("put_again"):  # (over a file of theirs, maybe, that the desk couldn't hear them add)
                self._log(run, "the page was loaded again since the desk put your resume in, so the desk put it in "
                               "again. If you added another file there meanwhile, check which one it shows")
            what = pipeline._document_said(str(f.get("from") or ""))
            if not f.get("uploaded") or not what:
                continue
            value = f.get("value")
            count = len(value) if isinstance(value, (list, tuple)) else 1
            # (a reference list, with no file of the profile's for one, is the page the desk made: document_files)
            made = "references" in str(f.get("from")) and not config.Profile.load().document_files("references")
            self._log(run, f"uploaded your {what}" + (f" ({count} files)" if count > 1 else "")
                      + (" (a page the desk made from the references in your profile)" if made else "")
                      + f" to “{pipeline._short(clean_label(f.get('label') or '').rstrip(' .') or 'a file box')}”")

    def _draft_changes(self, run: Run, changes: list[tuple[dict[str, Any], Any, Any]], page: dict[str, Any]) -> None:
        """A saved draft's answers the desk changed: never sent by Submit for me (the person checks them first:
        _finish), each on the job's "What went in" panel, and both kept in the job's own folder for after a restart of
        the desk (_save_draft_changes)."""
        run.draft_changed = True
        pipeline._went_changed(run, changes, page)
        pipeline._save_draft_changes(self.srv, run)

    def _forget_draft_changes(self, run: Run) -> None:
        """The job went in (the person's Submit, or marked applied): its draft's changes are no longer kept."""
        pipeline._forget_draft_changes(self.srv, run.job_id)

    def _draft_off(self, run: Run) -> None:
        """A draft's answers are re-checked no more for this job (Run.draft_off), said once in its log, and kept in its
        folder: after a restart of the desk, a draft the person had taken over isn't re-checked either."""
        if run.draft and not run.draft_off:
            run.draft_off = True
            self._log(run, "draft not re-checked from here on: what you change in the desk's "
                           "browser window stays as you leave it")
            pipeline._keep_draft_off(self.srv, run.job_id)

    def _note_skipped(self, run: Run, result: dict[str, Any]) -> None:
        """Optional fields that wouldn't take the profile's answer are skipped, and said so. So
        are optional ones whose choices don't have it (Qorvo's veteran list has no "I don't
        wish to answer"): left empty, since no other choice is the person's. Each said once."""
        said = []
        skipped = [f.get("label") or "a field" for f in result["failed"] if f.get("required") is False]
        if skipped:
            said.append(f"skipped {len(skipped)} optional field(s) that wouldn't take your profile's answer: "
                        + ", ".join(f"\u201c{pipeline._short(label)}\u201d" for label in skipped[:3]))
        unoffered = [f for f in result.get("needs_input") or [] if f.get("unmatched") and not f.get("required")]
        if unoffered:
            said.append(f"left {len(unoffered)} optional question(s) empty, as none of their choices is your profile's "
                        "answer: " + ", ".join(f"\u201c{pipeline._short(f.get('label') or 'a field')}\u201d (yours: "
                                               f"\u201c{f['unmatched']}\u201d)" for f in unoffered[:3]))
        for line in said:
            if line not in run.log:
                self._log(run, line)

    async def _drop_unfit_school(self, run: Run, data: dict[str, Any], pending: list[dict[str, Any]]) -> bool:
        """A school attended without finishing a degree, whose block's Degree list has nothing for that (issue #112,
        note 26, the owner's call): the desk deletes that block with its own Delete and carries on (the resume
        still shows the classes; a degree not earned is never picked). Only the page's last school block, and
        never its only one (the site may need one): a block before others would hand its number to the next
        school's. Once a block; any other way, the person's (_entry_gaps says so). True when it deleted one."""
        prof = config.Profile.load()
        # (only where the profile says no degree was finished there: not a degree it lacks, nor one under way)
        unfit = {str(q.get("section") or "") for q in pending
                 if no_choice_for_no_degree(q, prof) and classes_only(q, prof)} - {""}
        if not unfit:
            return False
        school_block = re.compile(r"education\b.*\d\s*$", re.I)
        deletes = [a for a in data.get("actions") or [] if not a.get("disabled")
                   and re.match(r"^(?:delete|remove)\b", final_text(a.get("text") or ""), re.I)]
        # the blocks by their boxes, and by their Deletes (a block's boxes can be drawn a moment after it)
        blocks = sorted({str(x.get("section") or "") for x in [*(data.get("fields") or []), *deletes]
                         if school_block.match(str(x.get("section") or ""))},
                        key=lambda s: int(re.findall(r"\d+", s)[-1]))
        last = blocks[-1] if blocks else ""
        if len(blocks) < 2 or last not in unfit:
            return False
        delete = pipeline._own_delete(deletes, last)
        if delete is None or last in run.schools_tried:
            return False
        run.schools_tried.append(last)  # (pressed once a block, whatever comes of it)
        run.did("pressed", delete)
        try:
            await self.srv.click(delete["id"])
        except pipeline.ChallengeOver:  # (theirs first: _drive_again_if_redrawn)
            run.schools_tried.remove(last)
            raise
        except Exception:  # gone, or it won't take a click: the person's, as before
            return False
        await asyncio.sleep(0.5)  # (the block goes from the page)
        now, _ = await self._look(text=False)
        if any(f.get("section") == last for f in now.get("fields") or []):
            return False  # still there (a "Are you sure?" over it, say): the person's
        run.schools_dropped.append(last)  # gone: one block fewer of the profile's schools from here on
        pipeline._went_forget(run, data, last)  # (and what went into it, off the "What went in" panel)
        found = next((entry_of(q, prof) for q in pending if q.get("section") == last and entry_of(q, prof)), None)
        school = found[0] if found else last
        self._log(run, f"deleted {last} ({school}): its Degree list has no choice for classes without a degree, and "
                  "the desk never picks a degree you didn't earn (your resume still shows the classes)")
        return True

    async def _take_out_row(self, run: Run, data: dict[str, Any]) -> _Then:
        """One skill row the person chose on the card to take out (Run.take_out), with that row's own delete: looked at
        again and pressed in one step in the page, once, and never while the person is at work in it. ON where nothing
        was pressed and the page goes on as ever (the row is asked about again), AGAIN once it's gone, STOP where
        what the press led to is the person's."""
        if not any(f.get("skill_row") for f in data.get("fields") or []):
            return pipeline._Then.ON  # (another step: the rows aren't here yet)
        if run.row_pressed:
            # (a delete pressed before, whose window the desk may not have known for one: no other row's is pressed
            # until that row is gone from the page. The rest is asked again)
            names = {" ".join(n.split())[:80] for n in _skill_rows(data["fields"])[0]}
            if run.row_pressed in names | {f.get("skill_row") for f in data["fields"]}:
                if run.take_out:
                    run.take_out.clear()
                    run.rows_left = True
                    self._log(run, "I took out no other row under Skills / Certifications: the one I pressed Delete "
                              "beside before is still listed")
                return pipeline._Then.ON
            run.row_pressed = ""
        if not run.take_out:
            return pipeline._Then.ON
        key, name = next(iter(run.take_out.items()))

        def left_as_it_is() -> _Then:
            run.take_out.pop(key, None)
            if run.take_out:  # (the first that doesn't go: no other is pressed, and the card says so)
                run.take_out.clear()
                run.rows_changed = True
            self._log(run, "I left a row under Skills / Certifications as it is: it isn't as your card showed it")
            return pipeline._Then.AGAIN

        if _row_to_take_out(data, key, name) is None:
            return left_as_it_is()
        hands = Hands(run.page)
        try:
            await hands.listen()
            until = time.monotonic() + pipeline.HANDS_WAIT
            await asyncio.sleep(pipeline.HANDS_STILL)
            while True:
                while hands.busy(pipeline.HANDS_STILL) and time.monotonic() < until:
                    await asyncio.sleep(pipeline.WAIT_STEP)
                # (the page as it is now: the person's levels, given on the same card, went in since `data` was read)
                data, _ = await self._look(text=False)
                if not hands.busy(pipeline.HANDS_STILL) or time.monotonic() >= until:
                    break
            if hands.busy(pipeline.HANDS_STILL):
                self._pause(run, "stuck", "You were at work in the page, so the desk hasn't taken out the skill you "
                            "chose. Press Carry on once you're done, and it will.", code="skill_theirs")
                return pipeline._Then.STOP
            if run.status in ("skipped", "submitted"):
                return pipeline._Then.STOP
            row = _row_to_take_out(data, key, name)
            run.take_out.pop(key, None)  # (before the press: never a second one)
            if row is None or not await self.srv.browser.take_out_row(str(row["id"]), str(row["skill_box"]), name):
                return left_as_it_is()
        finally:
            await hands.let_go()
        run.took_out.add(name)
        was, others = _skill_rows(data.get("fields") or []), _skill_rows(
            f for f in data.get("fields") or [] if str(f.get("id")) not in (str(row["id"]), str(row["skill_box"])))
        until = time.monotonic() + ROW_GONE_WAIT
        while True:
            await asyncio.sleep(pipeline.WAIT_STEP)
            window = await self.srv.browser.new_window()
            now = _skill_rows((await self._look(text=False))[0].get("fields") or [])
            if window is not None or now == others or time.monotonic() > until:
                break
        if window is None and now == others:
            self._log(run, "took a row out of Skills / Certifications, as you chose on the card")
            return pipeline._Then.AGAIN
        said = ", ".join(w for w in window or [] if norm(name) not in norm(w))
        gone = (was[0] - others[0]).keys().isdisjoint(now[0])
        what = (" and the site opened a window" + (f" (its buttons: {said})" if said else "") + ". Answer it"
                if window is not None else
                " and the other skills on the form changed too. Look them over" if gone else
                " but the skill is still listed. Delete it yourself")
        run.row_pressed = name
        self._pause(run, "stuck", f"The desk pressed Delete beside the skill you chose,{what} in the desk's browser "
                    "window, then press Carry on here. The desk won't press Delete there again.", code="skill_theirs")
        return pipeline._Then.STOP

    async def _drop_added_extra(self, run: Run, data: dict[str, Any], pending: list[dict[str, Any]],
                                added: dict[str, int], tried: set[str], filled: set[str] | None = None,
                                given: set[str] | None = None) -> bool:
        """A block past the profile's entries, with nothing in it, where the desk added a block of that kind on this
        pass: Workday's My Experience drew the account's saved school (or job) after the desk had looked for it and
        added one (Hitachi High-Tech America's, run 92; U.S. Bank's and Baker Tilly's, runs 52 and 62), and the page
        then had more blocks than the profile has entries. The empty one goes with its own Delete, as many as the desk
        added (`added`, by kind: taken down as they go; or, on a later pass, the block the desk's mark is on: KLA's,
        run 147), only the last block of its kind, never its only one (a block before others would hand its number on;
        a marked one numbered 2 or more isn't, though the ones before it aren't drawn yet), and only the very block an
        Add the desk pressed drew (browser_blocks.py's added_blocks); once a block (`tried`). A block with anything in
        it, or one the desk didn't add, stays the person's (_entry_gaps says so). Where the site drew the saved entry
        INTO the desk's block (Workday numbers its blocks by place: Arizona State University's, run 108, the desk's mark
        left on a block now holding the saved job, and a new empty block after it, unmarked), the marked block holds a
        value the desk never put there (a text box or list neither among `filled`, the boxes its own fills went into on
        this pass, by id, nor showing one of `given`, what they put there: a box drawn again under a new id, or a
        once-answer, is still the desk's), and the empty last block is the desk's own. True when it deleted one."""
        prof = config.Profile.load()
        extra: dict[str, str] = {}  # block: its kind
        for q in pending:
            found = entry_of(q, prof)
            if found is not None and found[1] == "extra" and q.get("section"):
                extra[str(q["section"])] = "education" if "no school" in found[0] else "work"
        deletes = [a for a in data.get("actions") or [] if not a.get("disabled")
                   and re.match(r"^(?:delete|remove)\b", final_text(a.get("text") or ""), re.I)]
        for block, kind in extra.items():
            if block in tried:
                continue
            numbered = re.compile(rf"^(?:{pipeline._BLOCK_KINDS[kind]})\s+(\d+)\s*$", re.I)
            # the blocks of its kind by their boxes, and by their Deletes (a block's boxes can be drawn after it)
            blocks = sorted({str(x.get("section") or "") for x in [*(data.get("fields") or []), *deletes]
                             if numbered.match(str(x.get("section") or ""))},
                            key=lambda s: int(re.findall(r"\d+", s)[-1]))
            if not blocks or blocks[-1] != block:
                continue
            # the very block the desk's own press drew (browser_blocks.py's add_entries marks it), never a saved one
            # drawn beside it, empty for a moment (the review of 0.3.173): a block it can't tell so is the person's.
            # The mark says so on a later pass too: the person's Carry on, where this pass added none (`added` is the
            # pass's own; KLA's Workday, run 147, stopped again on the desk's own empty block)
            marked = [h for h in await self.srv.browser.added_blocks() if numbered.match(h)]
            own = pipeline._block_key(block) in {pipeline._block_key(h) for h in marked}
            if added.get(kind, 0) < 1 and not own:
                continue
            # never its kind's only block: one the desk's own Add drew, numbered 2 or more, isn't, though the blocks
            # before it aren't read yet (KLA's, run 147: Workday's "refresh" reload drew the saved job above the desk's
            # block late, its boxes and Delete not there yet)
            if len(blocks) < 2 and not (own and int(re.findall(r"\d+", block)[-1]) >= 2):
                continue
            boxes = [f for f in data.get("fields") or [] if f.get("section") == block]
            if not boxes or any(not is_empty_value(f.get("value")) and not unset_choice(f) for f in boxes):
                continue  # (something in it: someone's, never deleted)
            delete = pipeline._own_delete(deletes, block)
            if delete is None:
                continue
            # Unless the mark sits on a block of this kind the site filled (values in it the desk never typed: the saved
            # entry drawn into the desk's own, the empty one after it then the desk's)
            reused = not own
            if reused:
                def site_filled(heading: str) -> bool:
                    # a text box or list with a value the desk didn't put there: not one it filled (by id), nor showing
                    # what it or the person gave (a box drawn again under a new id, a once-answer: the review's), nor a
                    # list left on the site's own default; never a date's part or a tick
                    return any(pipeline._block_key(str(f.get("section") or "")) == pipeline._block_key(heading)
                               and f.get("kind") in pipeline._TEXTLIKE_KINDS and f.get("role") != "spinbutton"
                               and str(f.get("id")) not in (filled or set())
                               and norm(f.get("value")) not in (given or set())
                               and not f.get("judged") and not site_default(f)
                               and not is_empty_value(f.get("value")) and not unset_choice(f)
                               for f in data.get("fields") or [])
                if not any(site_filled(h) for h in marked):
                    continue
            tried.add(block)  # (pressed once a block, whatever comes of it)
            run.did("pressed", delete)
            try:
                await self.srv.click(delete["id"])
            except pipeline.ChallengeOver:  # (theirs first: _drive_again_if_redrawn)
                raise
            except Exception:  # gone, or it won't take a click: the person's, as before
                return False
            await asyncio.sleep(0.5)  # (the block goes from the page)
            now, _ = await self._look(text=False)
            if any(f.get("section") == block for f in now.get("fields") or []):
                return False  # still there (a "Are you sure?" over it, say): the person's
            added[kind] = max(0, added.get(kind, 0) - 1)
            thing = "schools" if kind == "education" else "jobs"
            self._log(run, f"deleted {block}: an empty block past your profile's {thing}, " + (
                f"left over after the page drew the {thing} saved there into the one I had added" if reused
                else f"one I had added while the page was still drawing the {thing} saved there"))
            return True
        return False

    async def _step_loaded(self, run: Run, data: dict[str, Any]) -> tuple[tuple[Any, ...], str]:
        """Which step of the form this is, as it was loaded (its tab, its address, its first heading, and the marks of
        the page and its frames: Browser.form_documents), and the words it shows."""
        marks, words = frozenset[str](), ""
        with contextlib.suppress(Exception):  # (a page that can't be read now: told by its address and heading)
            marks, words = await self.srv.browser.form_documents()
        heading = next(iter(pipeline._answers_page(data)[1]), "")
        return (id(run.page), pipeline._bare(str(data.get("url") or "")), norm(heading), marks), words

    async def _add_blocks(self, run: Run, ps: _Pass, section: str, data: dict[str, Any],
                          step: tuple[Any, ...] = (), words: str = "") -> None:
        """One section's blocks added for the profile's entries. On Phenom's pages (the only ones with a `step`), unless
        this application is done with it: its rows were all there before on this same `step` (_step_loaded: a later pass
        that reads fewer adds none), or were all there on another and `words`, what the page shows, name each (saved,
        and shown without their boxes). A button whose press drew no row of the kind (the Venetian's "Gaps in
        Employment", pressed on 14 passes) is left alone where it stands, on that page address; one whose press showed
        no row at all, until a row it was slow to draw is there. The person is told where the row a press drew is left
        in place."""
        whole = run.entries_whole.get(section)
        if whole is not None and whole[:3] == step[:3] and whole[3] <= step[3]:
            return  # (the same step, as it was loaded: every mark it had is there)
        entries = profile_entries(config.Profile.load(), "work_history" if section == "work" else "education_history")
        if whole is not None and entries and _all_shown(entries, words):
            return
        url = run.page.url if run.page is not None else ""
        here = f"{section}\n{url}\n"
        self.srv.browser.adds_to_leave = {k[len(here):]: None if how == "wrong" else rows
                                          for k, (how, rows) in run.entries_closed.items() if k.startswith(here)}
        # (one block fewer for each school deleted from this job's form: never added back)
        run.did("pressed", f"Add ({section})")
        try:
            added = await self.srv.add_entries(section, **({"count": len(profile_entries(
                config.Profile.load(), "education_history")) - len(run.schools_dropped)}
                if section == "education" and run.schools_dropped else {}))
        finally:
            self.srv.browser.adds_to_leave = {}
        if drew := added.get("added", added.get("clicks")):  # (on Phenom's, those that drew a row)
            self._log(run, f"added {drew} {section} block(s)")
            ps.blocks_added[section] = ps.blocks_added.get(section, 0) + drew
        if added.get("add_button_covered"):
            self._log(run, f"couldn't press the {section} section's Add button: something on the page "
                      "covers it, so its blocks are left as they are")
        thing = "schools" if section == "education" else "jobs"
        if (left := added.get("left_alone")) and not any(left in line for line in run.log):
            self._log(run, f"left the Add button under “{left}” alone, as that section names something else. If your "
                      f"{thing} go there, add them in the desk's browser window.")
        if added.get("wrong"):
            self._log(run, f"a press on an Add button for your {thing} drew something else, so I won't press it "
                      "again here. " + ("I took the empty row out again." if added.get("removed") else
                                        "The row it drew is still there: check it in the desk's browser window."))
        if added.get("drew_none"):
            self._log(run, f"a press on the Add button for your {thing} added no row I could read, so I won't press "
                      "it again unless one shows up. Check your " + thing + " in the desk's browser window.")
        for where in added.get("wrong_at") or ([added["where"]] if added.get("wrong") else []):
            run.entries_closed[here + where] = ("wrong", 0)
        if added.get("drew_none"):  # (left until the page counts more rows than it does now)
            run.entries_closed[here + added["where"]] = ("nothing", added["after"])
        elif step and added.get("wanted") and added.get("after", 0) >= added["wanted"]:
            run.entries_whole[section] = step
        self._note_short_entries(run, section, added, data)

    def _note_short_entries(self, run: Run, section: str, added: dict[str, Any], data: dict[str, Any]) -> None:
        """A section whose Add button stayed covered, with fewer blocks on the page than the profile has entries
        (Workday's My Experience, issue #112, note 32: 2 of 5 jobs reached the form, and on another site the job went
        on to its review page with its school missing), is remembered on the run: the job stops for it. Its blocks
        are counted by their own Deletes too: UKG Pro's, filled from the resume, have no numbered heading ("Delete
        Work Experience 1"; run 44 stopped Nikon, UCT and Desert Financial on "0 of your 1 job")."""
        after, wanted = max(added.get("after", 0), pipeline._blocks_by_delete(data, section)), added.get("wanted", 0)
        if not added.get("add_button_covered") or after >= wanted:
            run.entries_short.pop(section, None)
            return
        run.entries_short[section] = (after, wanted)
        if run.entries_ok.get(section) == (after, wanted):
            self._log(run, f"went on with {pipeline._blocks(section, after, wanted)}: the Add button is still covered, "
                      "and you pressed Carry on for it")

    def _short_entries(self, run: Run) -> dict[str, tuple[int, int]]:
        """The sections left short that the person hasn't pressed Resume on, as they stand (one pressed on, with the
        shortfall unchanged, is gone on with: pressing Resume on a page nothing was added to would only stop again)."""
        return {s: n for s, n in run.entries_short.items() if run.entries_ok.get(s) != n}

    def _entry_gaps(self, run: Run, data: dict[str, Any],
                    pending: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], str]:
        """Boxes in a job's or school's block ("Work Experience 2": its From and To) whose answer
        lives in the profile's work_history or education_history are never asked one by one:
        twenty bare "From" and "To" boxes on the desk couldn't say whose they were, and an answer
        typed there would go in every one. What's said instead (which entries lack what, or
        which of the profile's answers the site didn't take), and the questions left to ask.
        A school is named with its block on the page ("Education 2"): one school can have two. And the stop's code
        (STOP_CODES), by what it's mostly about: a Degree list, a box that refused the profile's answer, a list that
        didn't load, or entries the profile lacks."""
        prof = config.Profile.load()
        missing: dict[str, dict[str, list[str]]] = {"work": {}, "education": {}, "extra": {}}
        refused: dict[str, list[str]] = {}  # the profile has it; the page didn't take it
        no_choice: list[str] = []  # Degree lists with nothing for classes without a degree
        unlisted: dict[str, str] = {}  # Degree lists with nothing for the profile's degree (a GED's)
        # Degree lists with several kinds of it (BA, BS) and the profile naming none
        kinds: dict[str, tuple[str, list[str]]] = {}
        unloaded: dict[str, list[str]] = {}  # a school's lists with their placeholder alone: not loaded
        empty_lists = pipeline._unloaded_lists(pending, data, prof)
        boxes = {f.get("id"): f for f in data.get("fields") or []}
        lists_say: dict[str, str] = {}  # what a school's list says of the school it doesn't name
        years_only: set[str] = set()  # the lists with a date the profile gives a year of, in a box that takes its month
        rest = []
        for q in pending:
            found = entry_of(q, prof)
            if found is None:
                rest.append(q)
                continue
            name, kind = found
            block = str(q.get("section") or "")
            if kind == "education" and block and block != name:
                name = f"{name} in {block}"
            if any(q is e for e in empty_lists):
                what = clean_label(q.get("label") or "").strip() or "a list"
                if what not in unloaded.setdefault(name, []):
                    unloaded[name].append(what)
                continue
            if no_choice_for_no_degree(q, prof):
                if name not in no_choice:
                    no_choice.append(name)
                continue
            if (degree := degree_not_listed(q, prof)) is not None:
                if listed_kinds := degree_kinds_listed(q, degree):
                    kinds.setdefault(name, (degree, listed_kinds))
                else:
                    unlisted.setdefault(name, degree)
                continue
            what = clean_label(q.get("label") or "").strip() or "a box"
            if not q.get("error") and month_missing(boxes.get(q.get("id"), q), prof):
                what = f"the month of {what}"
                years_only.add(kind)
            into = refused if q.get("error") or entry_named(q, prof) else missing[kind]
            if into is refused and (said_of := school_not_listed(boxes.get(q.get("id"), q), prof)):
                lists_say[name] = said_of
            if what not in into.setdefault(name, []):
                into[name].append(what)

        def listed(entries: dict[str, list[str]]) -> str:
            return "; ".join(f"{name} ({', '.join(what)})" for name, what in entries.items())

        site, said = pipeline._site(run, data), []
        whose = pipeline._whose(run, data)

        def add_it(ask: str, last: bool) -> str:
            """Where to add it: the profile on the desk, or (inside Claude) by asking Claude; then Carry on, asked for
            once after the last of them, whichever way they were added (the second look of Nov 10: the old words left
            the one who asked Claude with nothing to press)."""
            if self.standalone:
                return "Add it in your profile (Settings, Your profile)" + (", then press Carry on." if last else ".")
            return f"Add it in your profile (Settings, Your profile), or {ask}." + (" Then press Carry on." if last
                                                                                    else "")

        if missing["work"]:
            said.append(f"{pipeline._cap(site)} asks about your past jobs, and your profile doesn't have this for "
                f"them: "
                        f"{listed(missing['work'])}. " + _only_the_year("work" in years_only)
                        + add_it("ask Claude: \u201cadd the start and end months of my jobs from my resume to my "
                                 "profile\u201d", last=not missing["education"]))
        if missing["education"]:
            said.append(f"{pipeline._cap(site)} asks about your schools, and your profile doesn't have this for them: "
                        f"{listed(missing['education'])}. " + _only_the_year("education" in years_only)
                        + add_it("ask Claude to add it from your resume (only what it says: never a degree you didn't "
                                 "finish)", last=True)
                        # (a Degree box: coursework is never a degree. The profile's form saves a college not finished,
                        # its "Did you finish this degree?" answered No, as Some college (no degree): profile_setup)
                        + (" For a college where you took classes without finishing, your profile says Some college "
                           "(no degree), never a degree: answer No to \u201cDid you finish this degree?\u201d."
                           if re.search(r"degree|qualification|diploma", " ".join(
                               w for boxes in missing["education"].values() for w in boxes).lower()) else ""))
        if said:
            # (the Carry on asked for above, said once: what it does, not a second press)
            said.append("From then on, the desk fills them in from your profile on every application. Or type them "
                        "into the page in the desk's browser window instead, then press Carry on.")
        if missing["extra"]:
            said.append(f"The page has more blocks than your profile has entries: {listed(missing['extra'])}. Remove "
                        "the extra block in the desk's browser window (or fill it in there), then press Carry on.")
        if refused:
            said.append(f"{pipeline._cap(site)} didn't take your profile's answer for: {listed(refused)}. Fill those "
                f"in the desk's "
                        "browser window (in a list, the closest choice), then press Carry on.")
            said += [f"For {name}, {what}." for name, what in lists_say.items()]
        if no_choice:
            # "Some college (no degree)" in the profile can't go there, and coursework is never a degree
            said.append(f"The Degree list for {'; '.join(no_choice)} has no choice for classes without a degree, so "
                        "that box is yours (the desk never picks a degree you didn't earn): choose in the desk's "
                        "browser window, or delete that school's block with its Delete button where the site doesn't "
                        "need it (your resume still shows the classes), then press Carry on. If you did finish a "
                        "degree there, add the one you earned to that school in your profile (Settings, Your "
                        "profile), and the desk fills it in from then on.")
        if kinds:
            # the list has the level, in kinds the profile doesn't choose between: never one it didn't say
            said.append("; ".join(f"The Degree list for {name} has several kinds of {degree} ({', '.join(options[:4])})"
                                  for name, (degree, options) in kinds.items())
                        + ", and your profile doesn't say which you earned, so that box is yours: choose it in the "
                        "desk's browser window, then press Carry on. Or write it in full in your profile (Settings, "
                        "Your profile), Bachelor of Science, say, and the desk picks it from then on.")
        if unloaded:
            one = sum(len(w) for w in unloaded.values()) == 1
            said.append(f"{pipeline._cap(whose)} {'list' if one else 'lists'} for {listed(unloaded)} showed no "
                f"choices at all, only "
                        f"{'its' if one else 'their'} placeholder: the page didn't finish "
                        f"loading {'it' if one else 'them'}"
                        + (", even after I reloaded it" if run.list_reloaded else "")
                        + ". Reload the page in the desk's browser window (or try again later), then press Carry on.")
        if unlisted:
            # the profile has it; the list doesn't (no high school or GED choice: issue #112, note 16)
            said.append("The Degree list has no choice for " + "; ".join(f"your {degree} ({name})" for name, degree in
                                                                         unlisted.items())
                        + ", so that box is yours: choose the closest honest one in the desk's browser window "
                          "(“Others” or the like, where it's there; never a degree you "
                          "didn't earn), then press Carry on.")
        return " ".join(said), rest, ("degree_list" if no_choice or kinds or unlisted else "box_refused_answer"
                                      if refused else "page_not_loaded" if unloaded else "profile_gap")


# pipeline.py's own names (its waits, patterns, helpers and classes) are read from it as pipeline.<name> when a method
# runs: a test's patch of one (monkeypatch.setattr(pipeline, ...)) reaches the code here as it does pipeline.py's.
# Imported last: pipeline.py imports this module for Applier's bases, and either may be imported first.
from . import pipeline  # noqa: E402

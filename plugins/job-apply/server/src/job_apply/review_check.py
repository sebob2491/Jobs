"""What the desk looks over before it sends an application by itself ("Submit for me"): whether every answer on it came
from the profile or from the person, whether anything on it agrees to what the desk never agrees to for them (never.py),
whether it has their name and their resume on it, and whether its review page shows the profile's jobs, schools and
dates.

Each thing found is a Look, and an application with one waits on its card for the person's own Submit, which none of
this holds back, with what to look at said there. Nothing here reads a browser or changes a page: pipeline_sending.py
asks, page by page as the desk leaves each one, and the live check's audit (scripts/live_audit.py) reads each review
page it saved with the same rules (page_findings)."""

from __future__ import annotations

import bisect
import hashlib
import itertools
import functools
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .autofill import (SKIP, _COMMON_FIRST, _DEGREES, _asks_how_heard, _degree_words, _employer_key, _entry_slot,
                       heard_as_saved,
                       _may_be_employer, _partial_study, _with_context, another_persons, anothers_section,
                       choose_option, clean_label, degree_key, entry_date, entry_dates, held_job_of,
                       is_decline, is_empty_value,
                       is_present, month_and_year, named_by_its_choices, norm, plain_letters, polarity,
                       profile_entries, resolve_field, said_the_same, same_date, shows_the_profiles, still_held,
                       still_to_come, typed_id, unit_left_out, unset_choice, with_address)
from .config import Profile
from .formjs import Unopened
from .never import (_RESTRICTS, BEYOND_CHECK, EMAILS, FUTURE_ROLES, JOB_NEWS, MAIL, OTHER_JOB_TERMS, PARAGRAPH_WORDS,
                    PRECISE, _never_for_them, says_at_will, without_at_will)

MAY_SEND_SAYS = "may send the application"  # (how a job's card tells such a page from its review page: Run.at_a_step)
# What a Look may be, each with its words for the person ({label}, {shows}, {yours} and {why} as Look has them)
SAID = {
    "other_answer": "{label} shows {shows}; {why} {yours}",
    "changed": "{label} shows {shows}, not the {yours} that went in",
    "no_source": "{label} shows {shows}, which isn't from your profile or an answer you gave the desk",
    "consent": "{label} was already {shows} on the page, not by the desk: it {why}",
    # (a consent the desk itself put in, said in its own words: never "not by the desk")
    "given": "{label} was {shows} by the desk, from your profile or a remembered answer: it {why}",
    "unagreed": "{label} was already set to {shows} on the page, not by you or the desk, and it asks you to "
                "agree to or confirm something",
    "applying_agrees": "the page says applying agrees to more: {why}",
    "agreement": "its last page holds an agreement that gives up a right of yours, and sending it may agree to that in "
                 "your name: {why}",
    "entry": "{label} shows {shows}, which isn't in your profile",
    "degree": "{label} shows {shows}, and your profile gives no degree at that school",
    "row_unnamed": "a row of the form (its {label} filled in) says neither whose job nor which school it is",
    "resume": "{label} holds {shows}, a file the site kept from before",
    "earlier_resume": "it holds a resume from an earlier visit{why}. Check it's the right one",
    "which_file": "the page doesn't say which file is in {label}, or whether one is",
    "listed_file": "{label} lists {shows}, and the desk can't tell that it's the resume to send",
    "file_words": "the page says \u201c{why}\u201d by {label}, so the desk can't tell that your resume is in",
    "not_taken": "the site didn't take the file for {label}: it says \u201c{why}\u201d",
    "check_file": "check that your resume is in {label}, with no problem said of it: the desk can't be sure of that on "
                  "a page like this one",
    "file_refused": "the site turned down the file you added to {label} (\u201c{why}\u201d), so the desk put its own "
                    "in",
    "unnamed": "a question with choices was left empty, and the desk couldn't read what it asks",
    "emptied": "{label} is empty: the desk filled it in, and the page emptied it again",
    "greyed": "{label} is required and stayed greyed, so nothing is in it",
    "no_resume": "it asks for a resume, and none went in",
    "entries_left_out": "{why}",
    "no_name": "your name isn't on any page of it the desk saw, so it may not be the application",
    "way_in": "{label} is still on the page, so it may be the job's posting, not your application",
    "dialog": "{why} is open over the page, and it's yours to answer",
    "button": "its button says {label}, which agrees to more than sending the application",
    "may_send": f"its {{label}} {MAY_SEND_SAYS}: the page doesn't say whether another step follows",
    "certify": "sending it certifies its answers for you ({why}), and that's yours to do while Settings leaves notices "
               "to you",
    "changing": "the page kept changing as the desk was about to send it",
    "typing": "you were still at work in its page as the desk was about to send it",
    "sending": "the site was still working on something you did in its page as the desk was about to send it",
    "review_page": "{why}",
    "unread": "the desk couldn't read this page back",
    "folded": "the site has folded away what it took from your resume ({why} in all), and the desk didn't read it: "
              "read what the site took from your resume before you send",
    "loading": "a window saying the page was loading stayed over it, so the site may have changed its answers",
    "unseen": "{why}",
    "stand_in": "the page says its application system is down and this form only stands in for it, so it may not be "
                "your application: \u201c{why}\u201d",
    "profile": "{label} shows {shows}, from before you changed it; your answer is now {yours}",
    "forgotten": "{label} shows {shows}, which you've since taken out of your profile or the desk's remembered answers",
    "old_file": "{label} holds {shows}, as it was before you changed that file",
}
SHOWN = 80  # characters of a label or an answer said
# What a consent found on a page does, by never.py's kind of it, in the person's words
_IT_DOES = {
    **dict.fromkeys(("arbitration", "waiver"), "gives up a legal right"),
    "at-will": "agrees to terms of the job itself",
    **dict.fromkeys(("job alerts", JOB_NEWS), "signs you up for job alerts"),
    "talent community": "signs you up for their talent community",
    **dict.fromkeys(("marketing", "offers", "newsletter"), "signs you up for their marketing"),
    "texts or calls": "agrees to texts or calls",
    "being contacted": "lets them contact you about other things",
    **dict.fromkeys(("other roles", FUTURE_ROLES), "puts you up for other openings too"),
    "their data shared": "shares your details with others",
    "their data kept": "lets them keep your details",
    "profile shown": "lets employers find your profile",
    BEYOND_CHECK: "agrees to more than the background check",
    "terms": "accepts terms that are yours to read each time",
}
_SIGNS_UP = "signs you up for their messages"


@dataclass(frozen=True)
class Look:
    """One thing on an application for the person to look at before it goes: its kind (SAID's), and the words for it.
    `shows` and `yours` hold answers: for the card alone, never the log, a note, a report or the run history. `section`
    and `page` say where the box is (a form with three "From" boxes), `quiet` that its label is kept out of the log too
    (a security question's, which says the question chosen)."""
    code: str
    label: str = ""
    shows: str = ""
    yours: str = ""
    why: str = ""
    section: str = ""
    page: str = ""
    quiet: bool = False
    given: bool = False  # a consent that's an answer the desk put in, from the profile or from memory

    def said(self, here: str | None = None) -> str:
        """In words for the person, as it was when the desk looked: they may have put it right since. `here`: the page
        the application waits on; a thing on another page is said with that page's name."""
        quoted = {k: f"\u201c{v}\u201d" for k, v in (("label", self.label), ("shows", self.shows),
                                                     ("yours", self.yours)) if v}
        if self.label and self.section and norm(self.section) != norm(self.label):
            quoted["label"] += f" (under \u201c{self.section}\u201d)"
        said, why = SAID["given" if self.given else self.code], self.why
        if self.code == "consent":
            why = ("agrees to something the desk can't make out" if why == UNSAID else _IT_DOES.get(why, _SIGNS_UP))
            quoted["shows"] = f"set to {quoted['shows']}" if self.shows else "ticked"
        elif self.code == "other_answer":
            why = why or "your profile's answer is"
        elif self.code == "old_file" and why:  # (the resume the desk made: no file of theirs changed)
            said = "{label} holds {why}"
        elif self.code == "resume" and not self.shows:
            said = "{label} holds a file the site kept from before"
        elif self.code == "review_page":
            said, why = "{why}", re.sub(r"\bshows\b", "showed", why, count=1).replace("the profile", "your profile")
        for is_, was in _WAS.items():
            said = said.replace(is_, was)
        if self.page and here is not None and self.page != here:
            said = f"on \u201c{self.page.replace('{', '(').replace('}', ')')}\u201d, {said}"
        return said.format(**{"label": "a box with no label", "shows": "an answer", "yours": "another", **quoted,
                              "why": why})


_WAS = {"{label} shows": "{label} showed", "{label} holds": "{label} held", "button says": "button said",
        "page says": "page said", "stayed greyed, so nothing is": "was still greyed, so nothing was"}


@dataclass(frozen=True)
class Put:
    """What the desk put in a box of the application (from the profile, a remembered answer, or the person's own answer
    on its card), and what the box showed right after. A box whose answer is never kept (an ID's, a code's) has None in
    its stead: accounted for whatever it shows."""
    given: Any
    shown: Any
    ruled: bool = False  # ticked or picked by the desk's own rules (an attestation: settings.accept_notices)
    own: bool = False  # the person's own answer on this job's card: theirs, whatever the page's headings become


def _cut(text: Any) -> str:
    said = " ".join(str(text if text is not None else "").split())
    if len(said) <= SHOWN:
        return said
    cut = said[:SHOWN - 1]  # (at a word, where it has one near)
    return (cut[:at] if (at := cut.rfind(" ")) > SHOWN // 2 else cut).rstrip(" ,.;:") + "\u2026"


def _text(value: Any) -> str:
    """A box's answer in words, the whole of it."""
    if isinstance(value, bool):
        return "ticked" if value else "not ticked"
    said = ", ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else value
    return " ".join(str(said if said is not None else "").split())


def _words(value: Any) -> str:
    """A box's answer in words, as the card shows it."""
    return _cut(_text(value))


def _apart(shown: Any, given: Any) -> tuple[str, str]:
    """Two answers as the card shows them: from a few words before they part, where they begin alike for most of what
    it shows of one."""
    a, b = _text(shown), _text(given)
    alike = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    if a == b or alike < SHOWN * 3 // 4:
        return _cut(a), _cut(b)
    start = max(a.rfind(" ", 0, alike - SHOWN // 2) + 1, alike - SHOWN * 3 // 4)
    return _cut("\u2026" + a[start:]), _cut("\u2026" + b[start:])


def _shows(f: dict[str, Any], shown: Any, answer: Any) -> bool:
    """Is what a box shows this answer, the whole of it, however it's written there: the same words, a number, a date,
    a place or an address written another way, or the choice of a list that the answer picks?"""
    said = _text(answer)
    if norm(plain_letters(said)) == norm(plain_letters(_text(shown))):
        return True
    if isinstance(answer, bool) or isinstance(shown, bool):
        # (a tick for a yes: a box to tick answered in words)
        return isinstance(shown, bool) and not isinstance(answer, bool) and polarity(answer) is shown
    if isinstance(shown, (list, tuple)):  # (a list of several choices: the desk's among them, and none but its own)
        given = {norm(v) for v in (answer if isinstance(answer, (list, tuple)) else str(answer).split(", "))}
        return bool(shown) and {norm(v) for v in shown} <= given
    return said_the_same(str(shown), said) or f.get("kind") in _TICKS and choose_option(said, [str(shown)]) is not None


# What a box that takes only a number leaves out of an answer typed there ("25" of "$25 an hour", "3" of "3 years")
_UNITS = frozenset("a an per hour hours hr hrs hourly day days week weeks month months year years yr yrs yearly "
                   "annually usd dollars percent pounds lbs lb miles wpm".split())


def _in_other_words(f: dict[str, Any], shown: Any, given: Any) -> bool:
    """Could what a box shows be the site's own writing of the answer given: more of it (a type-ahead's "Chandler, AZ,
    USA"), less (a choice's "Nights" for "Nights, 10pm to 6am", a number without its unit), or another way to say its
    yes or its no? For an answer the profile doesn't have a rule for alone: a name with a word added is another name.
    Never for the person's own words in a text area, nor for typed ones cut short: what's missing may be what they
    meant ("Nights, but never on Sundays")."""
    if isinstance(shown, (bool, list, tuple)) or f.get("kind") == "textarea":
        return False  # (a tick, or ticks: one more of them is one more answer)
    a, b = (set(norm(plain_letters(_text(v))).split()) for v in (shown, given))
    typed = f.get("kind") == "text" and not f.get("search")
    if a and b and (b <= a or a <= b and (not typed or b - a <= _UNITS)):
        return True
    said = polarity(shown)
    return said is not None and said == polarity(given) and (not typed or b in ({"yes"}, {"no"}))


# ------------------------------------------------------------------------------------ a page's boxes, as it's left
_RESUME_BOX = re.compile(r"\bresumes?\b|\br\u00e9sum\u00e9s?\b|\bcv\b|\bcurriculum vitae\b", re.I)
_FILE_NAME = re.compile(r"\.(?:pdf|docx?|rtf|odt|txt|pages|png|jpe?g)\b", re.I)
_OTHER_FILE = re.compile(r"\bcover letter\b|\btranscripts?\b|\bcertificat\w*\b|\breferences?\b|\bportfolio\b", re.I)
# The county, which a site draws from the ZIP or city it was given (Oracle's): the site's own, and never wrong of itself
_DRAWN_FROM_THE_ZIP = re.compile(r"county(?: or parish)?")
_TICKS = {"checkbox", "checkbox_group", "radio_group", "select", "listbox", "combobox"}
_AGREED = re.compile(r"^(?:i |yes,? i )?(?:agree|accept|consent|opt[- ]?in|acknowledge)\b", re.I)
# The kinds a box's own words are read for: never.py's, but cookies (their own rule) and the two whose words are a
# sign-up only where one of its lists read them. A paragraph's are read above a bare "I agree" (_ABOVE), and in a tick's
# own few words (SuccessFactors' "Notification:", ticked by the site, live, Dec 23 2026); those that are more than a
# site's terms (BOX_WORDS) nowhere here: "Save my answers for future applications" (Infineon's, Lam Research's and
# Micron's, ticked by the site) agrees to nothing
_IN_A_BOX = PRECISE - {"cookies"} | {FUTURE_ROLES, EMAILS, MAIL}
# and the words above a box that says only that it agrees (not the account's own mail, as pipeline's _ABOVE_KINDS)
_ABOVE = PRECISE - {"cookies"} | {FUTURE_ROLES, EMAILS, PARAGRAPH_WORDS}
# The kinds of a question about messages or a sign-up, which any choice but a no agrees to, whatever it's called ("Text
# message alerts": On; "Join our Talent Community": Sure, add me)
_SIGN_UPS = frozenset({"signs up", "newsletter", "job alerts", JOB_NEWS, "talent community", "texts or calls"})
_REFUSED = re.compile(r"\W*(?:please\s+)?(?:i\s+|i['\u2019]d\s+)?(?:(?:would|am|choose|prefer|rather)\s+){0,2}"
                      r"(?:no|not|none|never|off|false|neither|do(?:n['\u2019]?t| not)|declin\w*|opt(?:ed)?[- ]?out|"
                      r"unsubscrib\w*|n/?a)\b", re.I)
_HOW_HEARD = re.compile(r"\b(?:how|where) (?:did|have) you\b|\bsource\b", re.I)
# What a question says that asks the person to agree or attest: a notice, terms, or that what they gave is true
# (Linde's "Recruitment Privacy Notice / Accuracy of Information", a Yes / No the site sets to No)
# (never a bare "certification", "declaration" or "acknowledgement": a forklift certification is a fact)
_AGREE_OR_ATTEST = re.compile(r"\b(?:privacy (?:notice|policy|statement)|terms (?:of use|and conditions)|"
                              r"data protection|accuracy of|attest\w*|certify|truthful|"
                              r"true and (?:accurate|correct|complete)|i acknowledge|acknowledge that|"
                              r"i (?:accept|agree|confirm))\b", re.I)
# A box whose label says only that it agrees, or says yes; and words that agree to what stands above them
_SAYS_ONLY_YES = re.compile(r"\W*(?:yes\b\W*)?(?:i\s+)?(?:(?:have\s+read|understand|acknowledge)(?:\s+(?:and|&))?\s*)*"
                            r"(?:agree|accept|consent|acknowledge)?\W*", re.I)
_THE_ABOVE = re.compile(r"\b(?:above|foregoing|preceding)\b", re.I)
_KIND_SAID = {PARAGRAPH_WORDS: "messages or a sign-up", "signs up": "a sign-up"}  # (in the card's words)
# A tick's few words that are a shift, a skill or a department as often as a message ("On Call", "Call Center",
# "Customer calls"), read as a sign-up's only beside a word that sends, reaches or agrees
_WORK_ON_CALL = re.compile(r"\bon[- ]call\b|\bcall[- ]cent(?:er|re)s?\b", re.I)
_MAYBE_WORK = re.compile(r"\b(?:texts?|calls?|partners|staffing)\b", re.I)
_REACHES = re.compile(r"\b(?:receiv\w*|send\w*|contact\w*|notif\w*|agree\w*|consent\w*|accept\w*|opt\w*|allow\w*|"
                      r"permi\w*|authori[sz]\w*|may|me)\b", re.I)
UNSAID = "the desk can't tell to what"  # what a tick agrees to, where the form reader doesn't give the words above it


def _kind_in(words: str, kinds: Collection[str]) -> str | None:
    """The first of these kinds never.py reads in the words, its precise ones before those its wider words are: the
    card says which ("texts or calls", not "an email or a message", of text messages)."""
    return (_never_for_them(words, only=PRECISE.intersection(kinds))
            or _never_for_them(words, only=set(kinds) - PRECISE))


def _said_by_its_ticks(f: dict[str, Any], value: Any) -> str:
    """The label a box is judged by with this value: of ticks the form reader named by their choices, all of them in one
    label, the words of the ticked ones alone. One left empty ("I consent to marketing texts") agrees to nothing. A name
    the reader took from the words above them is their question: judged as any label."""
    said = clean_label(f.get("label") or "")
    ticked = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else []
    if f.get("kind") != "checkbox_group" or not named_by_its_choices(f) or not ticked \
            or not {norm(v) for v in ticked} <= {norm(o) for o in f.get("options") or []}:
        return said
    return clean_label(" / ".join(str(v) for v in ticked))


def _answers_to_above(choice: str) -> bool:
    """Does a ticked choice answer to the words above it: one that says only that it agrees or yes, or that agrees to
    terms, a notice or what stands above?"""
    said = clean_label(choice)
    return bool(polarity(said) is True or _SAYS_ONLY_YES.fullmatch(said) or _THE_ABOVE.search(said)
                or _AGREED.match(said) or _ACCEPTS.search(said) or _AGREES.search(said) and _TO_IT.search(said))


# A question to the person that is whole by itself, of the work and what they can do ("Are you legally authorized to
# work in the United States?"): the only ones read without the words above them, by what they ask about
# (_OF_WORK_ASKED). Any other may answer to those ("Are you willing to do so?" under an arbitration clause)
_ASKS_THEM = re.compile(r"\W*(?:are|can|could|did|do|have|were|will|would) you(?: [^\s?!]+){2,}", re.I)
_IF_HIRED = re.compile(r"^\W*(?:if|when|once) (?:you are |you're )?(?:hired|selected|offered (?:the|this|a) \w+)\W+|"
                       r"(?<=^can you),? (?:upon|after) (?:hire|being hired|an offer),?(?= )", re.I)
_THIS_JOB = re.compile(r"\b(?:this|the) (?:job|position|role|company|location|site|shift)\b", re.I)
_A_TEST = r"(?:drug|physical|tb|tuberculosis|background) (?:tests?|screen\w*|exams?|checks?)"
_OF_WORK_ASKED = re.compile(
    r"\b(?:(?:authori[sz]ed|eligible|legal(?:ly)?|permitted|right|able|willing|available)(?: [\w,-]+){0,3} to work|"
    r"eligibility to work|proof of (?:your )?(?:identity|eligibility|age|insurance)|work permits?|sponsor\w*|visa|"
    r"years? old|years? of age|over the age|(?:at least|over) (?:1[4-9]|2[01])|"
    r"(?:1[4-9]|2[01])(?: years)? or (?:older|over)|"
    r"weekends?|weekdays?|nights?|evenings?|mornings?|overnights?|holidays?|shifts?|hours|overtime|on work|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|(?:full|part)[- ]time|work schedule|"
    r"lift\w*|carry|stand|climb\w*|kneel\w*|crouch\w*|pounds?|lbs?|ladders?|heights?|forklifts?|"
    r"driv(?:e|ing|er)|licen[cs]e[ds]?|transportation|vehicle|commut\w*|relocat\w*|travel\w*|"
    r"diploma|ged|degrees?|high school|college|graduat\w*|certifi(?:ed|cations?)|"
    r"experience\w*|english|spanish|languages?|bilingual|"
    r"(?:ever|previously|currently|before|past)(?: [\w,-]+){0,2} (?:work(?:ed)?|employed|applied)|"
    r"(?:worked|employed|applied)(?: [\w,-]+){1,6} (?:before|previously|in the past)|"
    r"felon\w*|misdemeanou?rs?|convicted|crimes?|terminated|fired|let go|resign\w*|"
    rf"{_A_TEST}|essential (?:functions|duties)|"
    r"related to|relatives?|veteran|uniforms?|steel[- ]toed?)\b", re.I)
# (a tick, or an answer, that agrees to what stands over it)
_BY_A_TICK = re.compile(r"\bby (?:selecting|choosing|checking|ticking|marking|answering|responding)\b", re.I)
# words a question of the work has too, which speak of nothing said elsewhere: left out before the next is read
_ONLY_OF_WORK = re.compile(
    r"\bon work\b|\b(?:work|worked|working|employed|applied|interviewed)(?: here)? (?:for|with|at|by) us\b|"
    r"\bread(?=(?:,| and|/| or) (?:speak|write|understand)|(?: \w+)? english)|(?<=and )understand(?= \w+\W*$)|"
    r"\b(?:the |any of the |all of the )?following (?:shifts?|hours|days|times|schedules?)\b|"
    r"\binterested in (?:working )?(?:full|part)[- ]time\b|\b(?:legally )?permitted (?=to work)|"
    r"\bsubmit to(?= (?:an? )?(?:[\w-]+ )?(?:drug|physical|tb|background) (?:test|screen|exam|check))|"
    r"\b(?:weather|working|hot|cold|wet|noisy|dusty|loud|dirty|environmental)(?: [\w,]+){0,3} conditions\b", re.I)
_OF_SOMETHING_SAID = re.compile(
    r"\b(?:this|these|that|those|it|its|them|such|same|above|below|foregoing|preceding|following|we|us|our|so|agree\w*|"
    r"accept\w*|consent\w*|acknowledg\w*|understand|understood|confirm\w*|certify|attest|allow\w*|permit\w*|let us|"
    r"permission|approv\w*|authori[sz]e|like|want|wish|prefer|interested|join\w*|sign(?:s|ed|ing|atures?)?|subscrib\w*|"
    r"enrol\w*|opt\w*|receiv\w*|hear\w*|reach(?:ed|es)?(?= (?:you|out|by|me)\b)|reached|added|included|described|"
    r"contact\w*|text\w*|call\w*|e?-?mail\w*|messag\w*|notif\w*|updates?|alerts?|inform\w*|aware|told|given|"
    r"read|review\w*|notices?|polic(?:y|ies)|terms|conditions|statements?|disclosures?|agreements?|proceed|continue|"
    r"program|arrangement|community|list|loop|openings?|opportunit\w*|recruiters?|"
    r"submit\w*|participat\w*|take part|abide|comply|bound|arbitrat\w*|disputes?|waiv\w*|releas\w*)\b", re.I)


def _whole_question(f: dict[str, Any]) -> bool:
    """Does a group of ticks' own label ask the person something of the work that is whole by itself ("Can you work
    weekends?"), so that a Yes says nothing of what stands above it?"""
    label = _IF_HIRED.sub("", _THIS_JOB.sub("work", _WORK_ON_CALL.sub("on work", re.sub(
        r"\blbs?\.", "lbs", clean_label(f.get("label") or "")))))
    return bool(not named_by_its_choices(f) and _ASKS_THEM.fullmatch(label) and not re.search(r"[.:;] ", label)
                and _OF_WORK_ASKED.search(label) and not _OF_SOMETHING_SAID.search(_ONLY_OF_WORK.sub(" ", label)))


def _words_above(f: dict[str, Any]) -> str:
    """The words over a group of ticks (`above`) that a choice of it may answer to. Of a question whole by itself, only
    those that say an answer or a tick is what agrees ("By ticking a box you agree ..."): a note about texts or a
    sign-up standing over it is no part of what a Yes says."""
    above = str(f.get("above") or "")
    if above and _whole_question(f):
        # (a test's or a check's own terms may stand over it: a Yes to it is one to a right given up there)
        if re.search(rf"\b{_A_TEST}\b", clean_label(f.get("label") or ""), re.I) \
                and _never_for_them(above, only=_SAID_WITH_IT - _SIGN_UPS | {BEYOND_CHECK}):
            return above
        return " ".join(s for s in _sentences(above) if _BY_THE_BOX.search(s) or _BY_A_TICK.search(s))
    return above


def _agreed_to(f: dict[str, Any]) -> str | None:
    """What a box agrees to, as it stands, that's never the desk's to give (never.py's kinds), or None: a tick, a chosen
    Yes or "I agree", or any choice but a no where the question itself is about texts, alerts or a sign-up. One that
    says only that it agrees, or agrees to what's above it, is read with the words above it (`around`, `words_before`);
    a tick without any is UNSAID."""
    value, kind = f.get("value"), f.get("kind")
    said = _said_by_its_ticks(f, value)
    around = f"{f.get('around') or ''} {f.get('section') or ''}".strip()
    if kind == "checkbox":
        if value is not True and str(value).lower() != "true":
            return None
        words = _WORK_ON_CALL.sub(" ", f"{around} {said}")
        found = _kind_in(words, _IN_A_BOX) or _never_for_them(
            words if _REACHES.search(words) else _MAYBE_WORK.sub(" ", words), only={PARAGRAPH_WORDS})
    elif kind == "checkbox_group":  # (each choice's own words: the ticked ones alone)
        ticked = value if isinstance(value, (list, tuple)) else re.split(r",\s+(?=[A-Z])", str(value))
        found = _kind_in(" ".join([said, *(str(v) for v in ticked)]), _IN_A_BOX)
        if found is None and any(_answers_to_above(str(v)) for v in ticked):
            found = _kind_in(_words_above(f), _ABOVE)
        return _KIND_SAID.get(found, found) if found else None
    elif kind not in _TICKS:
        return None
    elif polarity(value) is True or str(value).lower() == "true" or _AGREED.match(str(value).strip()):
        found = _kind_in(f"{around} {said} {value}", _IN_A_BOX)
    elif _REFUSED.match(str(value)) or _HOW_HEARD.search(said):
        return None
    else:  # (by its label alone: a phone's kind, chosen under "by giving your number you agree to texts", is no answer)
        found = _never_for_them(said, only=_SIGN_UPS) or _never_for_them(str(value), only={"texts or calls"})
        chosen = str(value)
        if found is None and _ABOUT_ME.search(chosen) and _FOR_OTHER_JOBS.search(chosen) \
                and not _ONLY_THIS.search(chosen):
            found = "other roles"
        return _KIND_SAID.get(found, found) if found else None
    if found is None and said and (_SAYS_ONLY_YES.fullmatch(said) or _THE_ABOVE.search(said)):
        above = f"{f.get('words_before') or ''} {around}".strip()
        found = _kind_in(above, _ABOVE) if above or kind != "checkbox" else UNSAID
    return _KIND_SAID.get(found, found) if found else None


# A choice that puts the person up for other jobs than this one, in their own words (Lam's "Recruiters can contact me
# for ANY open position"), and one that keeps to this one ("... for ONLY the roles I apply to")
_ABOUT_ME = re.compile(r"\b(?:me|my|i)\b", re.I)
_FOR_OTHER_JOBS = re.compile(r"\b(?:any|all|other|future|similar)\b[^.;]{0,30}\b(?:positions?|roles?|jobs?|openings?|"
                             r"opportunit\w*)\b", re.I)
_ONLY_THIS = re.compile(r"\bonly\b", re.I)
# A question that asks what is so of the person ("Are you currently subject to a non-compete?", "Have you worked for
# Linde or its affiliates?"): its Yes states a fact and agrees to nothing, unless its words ask that. A veteran's is
# a fact too, whose words speak of badges "authorized" and "campaigns": only agreeing or consenting in it counts
_BOUND_BY = r"(?:non-?\s?(?:compete|competition|solicit\w*)|restrictive|confidentiality)"
_ASKS_A_FACT = re.compile(r"^\W*(?:are you (?:currently |now |presently )?(?:related|subject|bound|a party|"
                          r"(?:obligated )?under)|have you (?:ever|entered|previously|signed (?:an?|any))|"
                          r"do you (?:currently |now |presently )?(?:have|hold|work)|did you|were you|"
                          r"can you (?:read|speak|write|understand))\b|"
                          # (one that binds them already: never "Is there any interest in job alerts?")
                          rf"^\W*(?:is there|does) (?:an?|any) {_BOUND_BY}\b"
                          r"(?![^?]*\b(?:willing|interest|work for you|"
                          r"you(?: would|'d| will| can) (?:sign|accept|abide))\b)"
                          r"[^?]{0,80}\b(?:restrict|prevent|prohibit|limit|bind|appl(?:y|ies) to you)", re.I)
_A_VETERAN = re.compile(r"\bveteran\b", re.I)
# An immigration waiver ("without a J-1 waiver"), never a waiver of something else beside a visa's name
_A_VISA_WAIVER = re.compile(r"\b(?:visa|[jh]-?\d\w?)(?: visa)?(?: (?:program|home residency|two-year))? waivers?\b"
                            r"(?! of\b)", re.I)
_TICKED = {"true", "ticked"}
# What a Yes agrees to however the question is put: a sign-up, a legal right given up, the terms of the job, their data
# kept. The rest of never.py's kinds are words a question of fact or of work has too ("affiliates", "offers"),
# so a Yes to one of those agrees only where the words also ask for leave, or say they agree
_AGREED_HOWEVER_PUT = _SIGN_UPS | {"arbitration", "waiver", "at-will", "marketing", "their data kept"}
_ASKS_LEAVE = re.compile(r"\b(?:may we|can we|(?:would|do) you (?:like|wish)|i (?:would like|wish)|"
                         r"willing to be considered|contact (?:me|you))\b", re.I)


# A question whose own words are a legal right given up or the terms of the job: any answer to it but a no agrees,
# however it's put ("Confirmed", "I understand", initials)
_IN_SO_MANY_WORDS = frozenset({"arbitration", "waiver", "at-will"})
# A box that accepts terms or a notice, or says the answers are true: what it agrees to stands on its page, so it's
# never answered from memory
_ACCEPTS = re.compile(r"\bterms (?:and|&) conditions\b|\bterms of (?:use|service)\b|"
                      r"\b(?:above|these|following|foregoing) terms\b|\bprivacy (?:notice|policy|statement)\b|"
                      r"\b(?:certify|attest)\b.{0,80}\b(?:true|accurate|correct|complete)\b", re.I)
# What a sentence said with a question names that makes a Yes to it an agreement
_SAID_WITH_IT = _SIGN_UPS | {"arbitration", "waiver", "at-will", "marketing"}
# Questions that look like a consent and ask a preference or a fact: may employers or references be called (nothing
# released or disclosed), and how to be reached about this application
_CALL_THEM = re.compile(r"\b(?:may|can) we (?:contact|call)\b|\b(?:contact|call)\w*\b.{0,30}\breferences?\b", re.I)
_EMPLOYERS = re.compile(r"\bemployers?\b|\breferences?\b", re.I)
_RECORDS = re.compile(r"releas|disclos|provid|obtain|record", re.I)
_HOW_REACHED = re.compile(r"\b(?:preferred|best)\b.{0,20}\b(?:contact|way to reach|method)|\bhow (?:would you like|"
                          r"should we|do you prefer|can we)\b.{0,20}\b(?:contact|reach)|\bbest way to reach\b", re.I)


def agrees_to(f: dict[str, Any], answer: Any) -> str | None:
    """What giving a box this answer would agree to that the desk never agrees to for the person (never.py's kinds, or
    UNSAID for a tick whose words above it aren't known), or None: for an answer the person gives on a card, which is
    then that application's alone, and for one remembered, which is never given. A No agrees to nothing, nor does the
    answer to a question of fact."""
    kind = f.get("kind") or "text"
    if answer is None or answer == "" or _REFUSED.match(str(answer)):
        return None
    label = _said_by_its_ticks(f, answer)
    if not re.search(r"\b(?:agree|accept|consent|confirm)", label, re.I):
        label = _A_VISA_WAIVER.sub("visa", label)
    f = {**f, "label": label}
    fact = bool(_ASKS_A_FACT.search(label) and not _AGREEING.search(label))
    if not fact and (named_so := _never_for_them(label, only=_IN_SO_MANY_WORDS)):
        if kind != "checkbox" or polarity(answer) is True or str(answer).lower() in _TICKED:
            return named_so
    agreeing = any(polarity(a) is True or str(a).lower() in _TICKED or bool(_AGREED.match(str(a).strip()))
                   for a in (answer if isinstance(answer, (list, tuple)) else [answer]))  # (a group's ticks: a list)
    if agreeing:  # (by the words said with it on its card, and by what a box that accepts terms stands under)
        if found := _never_for_them(str(f.get("about") or ""), only=_SAID_WITH_IT):
            return _KIND_SAID.get(found, found)
        if kind in _TICKS and _ACCEPTS.search(f"{label} {'' if answer is True else answer}"):
            return _agreed_to({**f, "value": True if kind == "checkbox" else answer}) or "terms"
    if kind == "checkbox":
        if polarity(answer) is not True and str(answer).lower() not in _TICKED:
            return None
        answer = True
    elif kind == "checkbox_group":
        ticked = answer if isinstance(answer, (list, tuple)) else [str(answer)]
        if all(_REFUSED.match(str(v)) for v in ticked):
            return None
    elif kind not in _TICKS:  # (a box to type in: only an answer that says it agrees)
        if polarity(answer) is not True and not _AGREED.match(str(answer).strip()):
            return None
        kind = "combobox"
    if fact or _A_VETERAN.search(label) and not re.search(r"\b(?:agree|consent)\w*", label, re.I):
        return None
    found = _agreed_to({**f, "kind": kind, "value": answer})
    if kind == "checkbox" and _SAYS_ONLY_YES.fullmatch(label):
        return found or UNSAID  # (what it agrees to is each page's own: the card says it's asked every time)
    if found is None or kind == "checkbox":
        return found
    if found == BEYOND_CHECK and _CALL_THEM.search(label) and _EMPLOYERS.search(label) \
            and not _RECORDS.search(label):
        return None
    if found == "texts or calls" and _HOW_REACHED.search(label) and not _AGREEING.search(label):
        return None
    if found == "marketing" and kind == "checkbox_group" and not _REACHES.search(f"{label} {answer}"):
        return None  # (a skill or a department of that name: nothing is sent or received)
    words = " ".join(str(f.get(k) or "") for k in ("words_before", "around", "section")) + f" {label} {answer}"
    if kind == "checkbox_group" and any(_answers_to_above(str(v)) for v in ticked):
        words = f"{_words_above(f)} {words}"
    asked = _AGREEING.search(words) or _ASKS_LEAVE.search(words) or _AGREED.match(str(answer).strip())
    return found if asked or _never_for_them(words, only=_AGREED_HOWEVER_PUT) else None


def yes_agrees(q: dict[str, Any]) -> bool:
    """Would some answer to this question on a job's card agree to what the desk never agrees to (agrees_to)? The card
    then says that such an answer is asked each time."""
    if q.get("kind") not in _TICKS:
        return False  # (a box to type in, or a file's: nothing there is picked to agree)
    f = {**q, "words_before": f"{q.get('words_before') or ''} {q.get('about') or ''}".strip()}
    answers = [True] if q.get("kind") == "checkbox" else q.get("options") or ["Yes"]
    return any(agrees_to(f, answer) for answer in answers)


def _set_to_no_by_the_site(f: dict[str, Any]) -> bool:
    """Is this a Yes / No that asks the person to agree or attest, showing a No nobody of theirs chose? (Never one
    about something the desk never agrees to: a No there is the right answer to leave.)"""
    said = " ".join(str(f.get(k) or "") for k in ("label", "around", "section", "words_before"))
    label = clean_label(f.get("label") or "")
    if _ASKS_A_FACT.search(label) and not _AGREEING.search(label):
        return False
    return f.get("kind") in _TICKS and f.get("kind") != "checkbox" and norm(f.get("value")) == "no" \
        and bool(_AGREE_OR_ATTEST.search(said)) and not _never_for_them(said)


# The profile's lists a form asks for in rows, a job or a school in each, by what a site that numbers them calls one
_BLOCKS = {"work_history": "Work Experience", "education_history": "Education"}
# A row's own boxes where the site doesn't number its rows, each by its label (norm's), with the label it has in a
# numbered one: Phenom's "Job title", "School or University"; Cornerstone's "Institution", "Area of Study"; UKG's
# "Company / Organization", "Level of Education / Degree"
_SCHOOL_WORD = r"(?:school|university|college|institution)"
_ROW_BOXES = [(key, box, re.compile(said)) for key, box, said in (
    ("work_history", "Company", r"(?:name of )?(?:company|employer|organi[sz]ation)(?: organi[sz]ation)?(?: name)?"),
    ("work_history", "Job Title", r"(?:job |position |role )?title|position(?: held)?|role"),
    ("work_history", "Location", r"(?:job |company |work )?location|city(?: state)?"),
    ("education_history", "School", rf"(?:name of )?{_SCHOOL_WORD}(?:(?: or| and)? {_SCHOOL_WORD})*"
                                    r"(?: name| attended)?"),
    ("education_history", "Degree", r"degree(?: type| level| earned| received)?|level of education(?: degree)?"),
    ("education_history", "Field of Study", r"major|field of study|area of study|discipline"))]
_BOX_OF = {"school": "School", "degree": "Degree", "major": "Field of Study"}  # (as autofill's own rules name them)
_ONCE_A_ROW = {"Company", "Job Title", "School"}  # another of these is another row's
# The heading of a section of such rows, and one of a row's own dates (Michaels' "Date Range", UKG's "From")
_ROW_SECTIONS = {"work_history": re.compile(r"\b(?:experience|employment|work history|job history)\b"),
                 "education_history": re.compile(r"\b(?:education|schools?|academic\w*)\b")}
_DATES_SECTION = re.compile(r"(?:from|to|start|end)(?: date)?|date range|dates?(?: attended| employed)?")
_DATE_WORDS = frozenset("from start started to end ended until date dates month year yyyy mm dd day actual or expected "
                        "attended employed".split())
# What else comes in a row, between its boxes, where the site gives the section no heading
_IN_A_ROW = re.compile(r"(?:(?:role|job) )?(?:description|duties|responsibilit\w*|summary)\b.*|minor|gpa|"
                       r"overall result.*|(?:name of )?supervisor.*|reason for leaving|state|country")
_ROW_KINDS = {"text", "textarea", "select", "listbox", "combobox"}
# A supervisor's part among a job's own boxes (the form reader names it for the boxes of their name and phone)
_ITS_SUPERVISOR = re.compile(r"(?:another person )?"
                             r"(?:(?:your|current|present|former|previous|last|most recent|immediate|direct) )*"
                             r"(?:supervisor|manager)s?(?: s)?(?: (?:name|contact|information|info|details|\d+))*")


@dataclass
class _Row:
    """One row of a form's jobs or schools: which of the profile's lists it's from, its place among the page's rows of
    that list (the site's own number, where it has one), its section, and its boxes by their place on the page, each as
    a numbered block of that entry would have it but for the number. `named`: the one that shows its employer or its
    school. `dates`: its date boxes as they come, each with what it says it takes (_which_date)."""
    key: str
    nth: int
    section: str = ""
    numbered: bool = False
    boxes: dict[int, dict[str, Any]] = field(default_factory=dict)
    named: int | None = None
    dates: list[tuple[int, str, str]] = field(default_factory=list)

    @property
    def name(self) -> str:
        """The employer or the school it shows, "" where it shows none."""
        return "" if self.named is None else str(self.boxes[self.named].get("value"))

    def has(self, box: str) -> bool:
        return any(f["label"] == box for f in self.boxes.values())


def _which_date(label: str, more: str) -> tuple[str, str] | None:
    """What a row's date box takes, by its label and the words with it (its sublabel, its heading): "From" or "To" ("?"
    where they don't say), and "Month", "Year", "Day" or "" for the whole of it. None for any other box, one for both
    ends together among them."""
    words = set(label.split())
    if not words or not words <= _DATE_WORDS:
        return None
    words |= _DATE_WORDS & set(more.split())
    start, end = words & {"from", "start", "started"}, words & {"to", "end", "ended", "until"}
    part = next((p for p in ("Month", "Year", "Day") if p.lower() in words), "")
    if start and end or not (start or end or part):
        return None
    return "From" if start else "To" if end else "?", part


def _rows(raw: list[dict[str, Any]], fields: list[dict[str, Any]], prof: Profile) -> list[_Row]:
    """The page's rows for the person's jobs and schools: the blocks a site numbers, each by its section, and those of a
    site that doesn't, told apart by their labels coming again (Phenom's, Cornerstone's and UKG's, which the site fills
    in from the resume). `fields`: the page's boxes (`raw`) as _with_context has them. A tick is in no row of a site
    that doesn't number them: the form reader gives a page's ticks after its other boxes."""
    rows: list[_Row] = []
    row: _Row | None = None  # the one being read
    first = ""  # the label the rows of its kind begin with
    early = False  # dates came before it, under no heading: whose the dates after it are isn't sure
    for i, (f, near) in enumerate(zip(raw, fields)):
        section, label = norm(f.get("section")), norm(clean_label(f.get("label") or ""))
        if (slot := _entry_slot(f, prof)) is not None:
            block = next((r for r in rows if r.numbered and r.section == section), None)
            if block is None:
                block = _Row(slot[0], slot[1], section, numbered=True)
                rows.append(block)
            block.boxes[i] = f
            if slot[3] in ("company", "school") and block.named is None and not _nothing_in(f):
                block.named = i
            row, early = None, False
            continue
        if f.get("kind") not in _ROW_KINDS:
            continue
        if row is not None and row.key == "work_history" and _ITS_SUPERVISOR.fullmatch(section):
            continue  # (the job goes on after them)
        loose = not section or bool(_DATES_SECTION.fullmatch(section))  # (under no heading that says whose)
        key = "" if loose else next((k for k, p in _ROW_SECTIONS.items() if p.search(section)), None)
        date = _which_date(label, f"{norm(f.get('sublabel'))} {section if loose else ''}")
        own = next(((k, box) for k, box, p in _ROW_BOXES if p.fullmatch(label) and key in ("", k)), None)
        if own is None and loose and (slot := _entry_slot(near, prof)) is not None and slot[3] in _BOX_OF:
            own = slot[0], _BOX_OF[slot[3]]
        if key is None or loose and date is None and own is None and not _IN_A_ROW.fullmatch(label):
            row, early = None, False  # (another part of the form, or another question)
            continue
        if date is None and own is None or row is None and loose and (own is None or own[1] == "Location"):
            early = early or row is None and date is not None
            continue
        of, box = own if own is not None else (key or (row.key if row else ""), "")
        if row is None or of != row.key or label == first or box in _ONCE_A_ROW and row.has(box) \
                or not loose and row.section and section != row.section:
            if row is None or of != row.key:
                first = label
            row = _Row(of, sum(r.key == of for r in rows) + 1, "" if loose else section)
            rows.append(row)
        row.section = row.section or ("" if loose else section)
        if date is not None:
            row.dates += [] if early else [(i, *date)]
        elif not row.has(box):
            row.boxes[i] = {**f, "label": box, "sublabel": ""}
            if box in ("Company", "School") and not _nothing_in(f):
                row.named = i
    for row in rows:
        row.boxes |= _from_says(row.boxes, raw, prof) if row.numbered else _as_from_and_to(row.dates, raw)
    return rows


def _from_says(boxes: dict[int, dict[str, Any]], raw: list[dict[str, Any]],
               prof: Profile) -> dict[int, dict[str, Any]]:
    """A numbered block's bare "Month" and the "Year" right after it that says "From year" (UKG's first step), as its
    From. Nothing else of a numbered block is guessed at."""
    out: dict[int, dict[str, Any]] = {}
    for i, f in boxes.items():
        year = boxes.get(i + 1)
        if norm(clean_label(f.get("label") or "")) != "month" or norm(f.get("sublabel")) or year is None \
                or norm(year.get("sublabel")) != "from year" \
                or not norm(clean_label(year.get("label") or "")).startswith("year"):
            continue
        # (both its end boxes empty on a job the profile doesn't say is still held: it would go in as one that is)
        ends = [b for b in boxes.values() if norm(clean_label(b.get("label") or "")) in ("to month", "to year")]
        if ends and all(_nothing_in(b) for b in ends):
            company = next((str(b.get("value") or "") for b in boxes.values() if norm(clean_label(
                b.get("label") or "")) in ("company", "company organization")), "")
            if held_job_of(prof, company, f"{f.get('value') or ''} {year.get('value') or ''}")[0] is None:
                continue
        out[i] = {**raw[i], "label": "From", "sublabel": "Month", "bare_month": True}
        out[i + 1] = {**raw[i + 1], "label": "From", "sublabel": "Year"}
    return out


def _as_from_and_to(dates: list[tuple[int, str, str]], raw: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """A row's date boxes as a numbered block's From and To. One that says only "Month" or "Year" is the other part of
    the one beside it (UKG's required "Month", before a "Year (YYYY)" that says "From year"); of the pairs that say
    neither, the first is the start and the second the end."""
    out: dict[int, dict[str, Any]] = {}
    unsaid = 0
    for n, (i, which, part) in enumerate(dates):
        beside = dates[n + 1:n + 2] if part == "Month" else dates[max(n - 1, 0):n]
        if which == "?" and beside and {part, beside[0][2]} == {"Month", "Year"}:
            which = beside[0][1]
        if which == "?":
            which = "From" if unsaid < 2 else "To"
            unsaid += 1
        if not any((f["label"], f["sublabel"]) == (which, part) for f in out.values()):
            out[i] = {**raw[i], "label": which, "sublabel": part}
    return out


def _nothing_in(f: dict[str, Any]) -> bool:
    return is_empty_value(f.get("value")) or unset_choice(f)


# "I currently work here", a tick a row
_STILL_THERE = re.compile(r"(?:i )?(?:am )?(?:currently|presently|still) (?:work|employed)\b.*")


def _ticks_for_the_jobs_still_held(f: dict[str, Any], matched: list[tuple[_Row, int | None]], prof: Profile) -> bool:
    """Is this the "I currently work here" of every row in one group of ticks (Michaels' Phenom), with one ticked for
    each row without an end, each of them a job the profile says is still held? `matched`: _matched's rows."""
    if f.get("kind") != "checkbox_group" or not isinstance(f.get("value"), (list, tuple)) or not f.get("options") \
            or not all(_STILL_THERE.fullmatch(norm(o)) for o in f["options"]):
        return False
    going_on = [n for row, n in matched if row.key == "work_history"
                and not any(b["label"] == "To" and not _nothing_in(b) for b in row.boxes.values())]
    entries = profile_entries(prof, "work_history")
    return len(f["value"]) == len(going_on) and all(n is not None and still_held(entries[n - 1]) for n in going_on)


def _entry_of(row: _Row, prof: Profile, job: dict[str, Any] | None, files: int) -> int | None:
    """Which of the profile's entries a row shows, by its employer or its school: its number, or None for none of
    them. Where several have that name (two jobs at one employer), the one the row's other boxes are likest to; of two
    alike, the one at the row's own place."""
    named = [n for n, e in enumerate(profile_entries(prof, row.key), 1)
             if (name := _employer_or_school(e)) and choose_option(name, [row.name], names=True) is not None]

    def unlike(n: int) -> int:
        where = f"{_BLOCKS[row.key]} {n}"
        return sum(shows_the_profiles({**f, "section": where}, prof, job, files, {where}) is False
                   for f in row.boxes.values() if not _nothing_in(f))
    if len(named) > 1:
        return min(named, key=lambda n: (unlike(n), n != row.nth, n))
    return named[0] if named else None


def _employer_or_school(entry: Mapping[str, Any]) -> str:
    return str(entry.get("company") or entry.get("employer") or entry.get("school") or "")


def _matched(rows: list[_Row], prof: Profile, job: dict[str, Any] | None,
             files: int) -> list[tuple[_Row, int | None]]:
    """The rows that say whose they are, each with the profile's entry it shows (_entry_of), None for none of them. A
    box alone in a form without numbers ("Company") is no row: a question of its own. Two rows of different employers
    never lean on one entry, though both names hold its ("Acme Devices", "Acme Devices Europe"): it's the one's that
    has its very name, else the first's."""
    found = [(row, _entry_of(row, prof, job, files)) for row in rows
             if row.name and (row.numbered or len(row.boxes) > 1)]
    out: list[tuple[_Row, int | None]] = []
    for row, n in found:
        if n is not None:
            very = _employer_key(_employer_or_school(profile_entries(prof, row.key)[n - 1]))
            names = [_employer_key(r.name) for r, m in found if m == n and r.key == row.key]
            if _employer_key(row.name) != (very if very in names else names[0]):
                n = None
        out.append((row, n))
    return out


def _a_degree_not_theirs(f: dict[str, Any], prof: Profile) -> bool:
    """Does a school's Degree box (as its numbered block has it: _placed) show a degree where the profile gives that
    school none (its resume's reading put one there)? One with a degree is compared as any answer is."""
    if f["label"] != "Degree" or not (nth := re.fullmatch(rf"{_BLOCKS['education_history']} (\d+)", f["section"])):
        return False
    schools = profile_entries(prof, "education_history")
    its = schools[int(nth[1]) - 1]
    held = [str(e.get("degree") or "") for e in schools if _employer_or_school(e) == _employer_or_school(its)]
    shown = str(f.get("value") or "")
    return not any(held) and (key := degree_key(shown)) is not None and key not in _own_levels(held) \
        and not _partial_study(norm(shown))


def _says_no_name(row: _Row, rows: list[_Row], raw: list[dict[str, Any]], theirs: Collection[str]) -> int | None:
    """The first filled box of a row of one of Phenom's pages that holds dates and names no job, employer or school, or
    None: never where another box beside it holds something, whose heading the desk may not know, nor where the person
    filled it."""
    filled = [i for i in row.boxes if not _nothing_in(raw[i])]
    if not filled or row.numbered or not raw[filled[0]].get("phenom") \
            or all(str(raw[i].get("id")) in theirs for i in filled) \
            or not any(row.boxes[i]["label"] in ("From", "To") for i in filled) \
            or any(row.boxes[i]["label"] in _ONCE_A_ROW for i in filled):
        return None
    taken = {i for other in rows for i in other.boxes}
    for way in (range(min(row.boxes) - 1, -1, -1), range(min(row.boxes) + 1, len(raw))):
        for i in itertools.takewhile(lambda i: i in row.boxes or i not in taken and raw[i].get("section")
                                     == raw[filled[0]].get("section"), way):
            if i not in row.boxes and raw[i].get("kind") in _ROW_KINDS and not _nothing_in(raw[i]):
                return None
    return filled[0]


def own_files(prof: Profile, job: dict[str, Any] | None) -> set[str]:
    """The names of the documents the desk would put up for this job: the profile's, and the ones in its folder."""
    names = {Path(str(p)).name for p in (prof.get("documents") or {}).values() if isinstance(p, str) and p}
    folder = Path(str((job or {}).get("folder") or ""))
    if (job or {}).get("folder") and folder.is_dir():
        names |= {p.name for p in folder.iterdir() if p.suffix.lower() in (".pdf", ".docx", ".doc", ".txt", ".rtf")}
    return {n.casefold() for n in names}


_ON = {"ticked", "true", "on", "1"}  # (a tick, as a page may write it: nothing of its own to say)
_ITS_QUESTION = re.compile(r"(?<=[.!?*:)])\s+([A-Z][^.!?]{14,300}\?)")


def _label(f: dict[str, Any]) -> str:
    """A box's label as it's said, with which part of its answer it takes ("From (Year)")."""
    label, part = clean_label(f.get("label") or ""), clean_label(str(f.get("sublabel") or ""))
    if len(label) > SHOWN:  # (the question itself, where it comes after a page of why it's asked: Micron's, Axon's)
        asks = [m for m in _ITS_QUESTION.finditer(str(f["label"])) if m.start(1) >= SHOWN // 2]
        label = clean_label(asks[-1][1]) if asks else label
    return _cut(f"{label} ({part})" if label and part and norm(part) not in norm(label) else label or part)


def box_names(f: dict[str, Any]) -> set[str]:
    """What a Look at this box may have as its label: the box's own, or its block's (one that holds a job or school
    that isn't the profile's is said by its name)."""
    return {_label(f), _label(f) or "Resume", _cut(clean_label(str(f.get("section") or "")))}


def _unnamed(f: dict[str, Any]) -> bool:
    """A list or a group of choices with no words of its own the reader found, and nothing chosen in it."""
    return f.get("kind") in ("radio_group", "checkbox_group", "select", "listbox", "combobox") \
        and not f.get("disabled") and _nothing_in(f) \
        and not any(clean_label(str(f.get(k) or "")) for k in ("label", "sublabel"))


def _by_its_heading(f: dict[str, Any], label: str, where: str) -> Look:
    """What to look at in a resume box read from its heading and the words under it (browser_uploads._file_in): there is
    always something. No box there says which file it holds, and a site has too many ways to say it refused one (an
    alert, an icon, a size of 0) for the desk to send it by itself, however well the words read. (One the site takes
    away once a file is in: LookedOver.by_heading.)"""
    if f.get("which_file"):  # (one went in, and the page doesn't say so in so many words)
        file, words = f["which_file"]
        return Look("file_words" if words else "listed_file" if file else "which_file", label, file, why=words,
                    section=where)
    if f.get("theirs_refused"):
        return Look("file_refused", label, why=f["theirs_refused"], section=where)
    if f.get("listed_too"):
        return Look("listed_file", label, f["listed_too"][0], section=where)
    return Look("check_file", label, section=where)


_LISTS = ("select", "listbox", "combobox")


def _names_the_site(i: int, fields: list[dict[str, Any]], mine: Mapping[str, Put | None],
                    theirs: Collection[str]) -> bool:
    """Is this a "Please specify" list right after the how-heard list of its section, holding that one's answer with
    nothing but "career(s)", "page" or "(web)site" added to it (EMD's "Company Website Career Page")? Only where the
    how-heard answer is the desk's or the person's."""
    f, before = fields[i], fields[i - 1] if i else None
    if before is None or norm(clean_label(f.get("label") or "")) != "please specify" or f.get("kind") not in _LISTS \
            or before.get("kind") not in _LISTS or f.get("section") != before.get("section") \
            or not _asks_how_heard(clean_label(before.get("label") or ""), listed=True) \
            or not _accounted(before, mine, theirs):
        return False
    said, shows = norm(_words(before.get("value"))).split(), norm(_words(f.get("value"))).split()
    return bool(said) and shows[:len(said)] == said and set(shows[len(said):]) <= {"career", "careers", "page", "site",
                                                                                 "website"}


def _the_forms_language(f: dict[str, Any], fields: list[dict[str, Any]]) -> bool:
    """Is this the "Language" list of a disability self-identification form, known by the form's own choices beside it
    (Workday's)? It picks the words the form is shown in: nothing about the person."""
    return norm(clean_label(f.get("label") or "")) == "language" and f.get("kind") in _LISTS and any(
        sum(bool(re.search(r"\bdisabilit", norm(o))) for o in other.get("options") or []) >= 2
        and any(is_decline(str(o)) for o in other.get("options") or []) for other in fields)


def boxes(data: dict[str, Any], prof: Profile, job: dict[str, Any] | None, *, mine: Mapping[str, Put | None],
          theirs: Collection[str] = (), attests: Callable[[dict[str, Any]], bool] = lambda f: False,
          agreed_only: bool = False) -> Iterator[tuple[str, Look]]:
    """What a page's boxes show, as the desk leaves it, that the person should look at before it goes: each box's id
    with its Look. `mine`: the boxes the desk put an answer in for this job, by id (Put; None for an answer that's never
    kept). `theirs`: the boxes the person changed by hand in the desk's browser. `attests`: whether the desk would tick
    this box itself, by the rules (settings.accept_notices). `agreed_only`: what they agree to alone, on a page that
    isn't the application's own (an account's).

    A required box must hold one of those, or show the profile's own answer; an optional one must not show another
    than the profile's. A site's first choice no one chose, an answer it kept from an earlier application or put in the
    place of the desk's, a file it kept, and a consent it ticked itself are the person's to look at."""
    raw = [f for f in data.get("fields") or [] if isinstance(f, dict) and not f.get("aside")]
    fields = with_address(_with_context(raw), prof)
    files = sum(1 for f in fields if f.get("kind") == "file")
    placed: dict[int, dict[str, Any]] = {}  # each box of a row that shows one of the profile's entries, as that entry's
    strange: dict[int, int] = {}  # and of a row that shows none of them, with the box that says whose it is
    rows = [] if agreed_only else _rows(raw, fields, prof)
    own = {*theirs, *(k for k, put in mine.items() if put is None or put.own)}
    unnamed = {i for row in rows if (i := _says_no_name(row, rows, raw, own)) is not None}
    matched = _matched(rows, prof, job, files)
    for row, n in matched:
        if n is not None:
            placed |= {i: {**f, "section": f"{_BLOCKS[row.key]} {n}"} for i, f in row.boxes.items()}
        elif row.named is not None and not _accounted(raw[row.named], mine, theirs) and (
                row.section or choose_option((job or {}).get("company"), [row.name], names=True) is None):
            # (none of the profile's; under no heading, the employer's own name is the job applied for, not one held)
            strange |= dict.fromkeys(row.boxes, row.named)
    ours: set[str] | None = None
    for i, f in enumerate(fields):
        value, fid, section = f.get("value"), str(f.get("id")), str(f.get("section") or "")
        if i in unnamed:
            yield fid, Look("row_unnamed", _label(f), section=_cut(clean_label(section)))
        if not agreed_only and _unnamed(f) and fid not in theirs:
            yield fid, Look("unnamed")  # (nothing says whether it's required, so it may be: SCREEN's, live, Dec 24)
            continue
        if f.get("not_taken") and not agreed_only:  # (whoever put it in, and whatever the box itself still shows)
            yield fid, Look("not_taken", _label(f) or "Resume", why=_cut(f["not_taken"]),
                            section=_cut(clean_label(section)))
            continue
        if f.get("disabled") or f.get("kind") == "password" or _nothing_in(f):
            continue
        if "listed" in f:  # (whoever put the file in)
            if not agreed_only:
                yield fid, _by_its_heading(f, _label(f) or "Resume", _cut(clean_label(section)))
            continue
        if not agreed_only and not {fid, str((f.get("unit_box") or {}).get("id"))} & set(theirs) \
                and (whole := unit_left_out(placed.get(i, f), prof, job)):
            # (whoever put it in: a picked suggestion leaves the unit out, and may empty the box that had it)
            yield fid, Look("other_answer", _label(f), *_both(f, _words(value), whole),
                            section=_cut(clean_label(section)))
            continue
        put = mine.get(fid)
        if _accounted(f, mine, theirs):
            # (but an agreement the desk gave from the profile or from memory: never its to give, so never accounted
            # for. The person's own, on this job's card or by hand, is theirs, and so is what the desk's rules ticked)
            if fid in theirs or put is None or put.ruled or put.own or (kind := agrees_to(f, value)) in (None, UNSAID):
                continue
            yield fid, Look("consent", _label(f),
                            "" if f.get("kind") == "checkbox" or norm(_words(value)) in _ON else _words(value),
                            why=kind, section=_cut(clean_label(section)), given=True)
            continue
        left_so = put is not None and _shows(f, value, put.shown)  # (as the desk left it)
        label, where = _label(f), _cut(clean_label(section))
        if not left_so and _set_to_no_by_the_site(f) \
                and shows_the_profiles(placed.get(i, f), prof, job, files,
                                       {placed[i]["section"]} if i in placed else set()) is not True:
            yield fid, Look("unagreed", label, _words(value), section=where)
            continue
        shows = "" if typed_id(f) or str(value).strip() in ("(set)", "(unconfirmed)") else _words(value)
        # (an at-will statement the desk would take itself: what else the box says is read as of any other)
        kind = None if left_so else _agreed_to(f)
        if kind == "at-will" and attests(f):
            kind = _agreed_to({k: without_at_will(v) if isinstance(v, str) else v for k, v in f.items()})
            kind = None if kind == UNSAID else kind
        if kind and not (kind == UNSAID and attests(f)):
            chose = "" if f.get("kind") == "checkbox" or norm(shows) in _ON else shows
            yield fid, Look("consent", label, chose, why=kind, section=where)
            continue
        if agreed_only:
            continue
        if f.get("kind") == "file":
            named = f"{label} {clean_label(section)}"
            resume = bool(_RESUME_BOX.search(named)) and not _OTHER_FILE.search(label)
            ours = own_files(prof, job) if ours is None else ours
            kept = [n.strip() for n in str(value).split(", ") if n.strip()]
            # (without what the site puts after a name: "resume.pdf (18 KB)", "resume.pdf Remove")
            named_files = [n[:m.end()] for n in kept if (m := _FILE_NAME.search(n))]
            if left_so and not named_files:
                continue  # (the desk's upload, on a site that doesn't say which file it holds)
            # (the desk's own, in the site's words for it: "Rivera_resume (1).pdf"; one the site kept, by its own name;
            # and an optional box's too, where it names another file: a letter to another employer, say)
            others = [n for n in named_files if not _is_own(n, ours, str(prof.full_name).split())]
            if others or not left_so and (resume or f.get("required")) and not all(
                    n.casefold() in ours for n in named_files or kept):
                yield fid, Look("resume" if resume else "no_source", label or "Resume",
                                "" if str(value).strip().lower() == "uploaded"
                                else _cut(", ".join(named_files)) or shows, section=where)
            continue
        if i in strange:
            # (the row said once, by its employer's or school's box: none of its other boxes is the profile's)
            if i == strange[i]:
                yield fid, Look("entry", _cut(clean_label(str(raw[i].get("section") or ""))) or label, shows)
            continue
        same = shows_the_profiles(placed.get(i, f), prof, job, files, {placed[i]["section"]} if i in placed else set())
        if same or same is None and _ticks_for_the_jobs_still_held(f, matched, prof):
            continue
        # (the desk's own words for the saved answer, kept on the site from its earlier visit)
        if put is None and heard_as_saved(prof, str(f.get("label") or ""), _text(value), job):
            continue
        if left_so and put is not None:  # (the site's own words for what went in, or another answer in its place)
            if same is False or not _in_other_words(f, put.shown, put.given):
                yield fid, Look("changed", label, *_both(f, shows, put.given), section=where)
        elif same is False:
            due, source = _due(placed.get(i, f), prof, job, files)
            yield fid, Look("other_answer", label, *_both(f, shows, due), why=source, section=where)
        elif i in placed and _a_degree_not_theirs(placed[i], prof):
            yield fid, Look("degree", label, shows, section=where)
        elif f.get("required") and not (f.get("readonly") and f.get("kind") in ("text", "textarea")) \
                and not _DRAWN_FROM_THE_ZIP.fullmatch(norm(label)) and not attests(f) \
                and not _names_the_site(i, fields, mine, theirs) and not _the_forms_language(f, fields):
            yield fid, Look("no_source", label, shows, section=where)


@dataclass
class _Now:
    """A box of a page against one profile: does it show that profile's answer (shows_the_profiles), that answer in
    words, and the row it's in where that shows none of the profile's entries (its employer's or school's box)."""
    same: bool | None
    due: str
    strange: int | None


def _against(raw: list[dict[str, Any]], prof: Profile, job: dict[str, Any] | None) -> list[_Now]:
    fields = with_address(_with_context(raw), prof)
    files = sum(1 for f in fields if f.get("kind") == "file")
    placed: dict[int, dict[str, Any]] = {}
    strange: dict[int, int] = {}
    for row, n in _matched(_rows(raw, fields, prof), prof, job, files):
        if n is not None:
            placed |= {i: {**f, "section": f"{_BLOCKS[row.key]} {n}"} for i, f in row.boxes.items()}
        elif row.named is not None:
            strange |= dict.fromkeys(row.boxes, row.named)
    out = []
    for i, f in enumerate(fields):
        box = placed.get(i, f)
        same = shows_the_profiles(box, prof, job, files, {box["section"]} if i in placed else set())
        out.append(_Now(same, _due(box, prof, job, files)[0], strange.get(i)))
    return out


def changed_since(raw: list[dict[str, Any]], was: Mapping[str, Profile], now: Profile, job: dict[str, Any] | None,
                  theirs: Collection[str] = ()) -> tuple[dict[str, Look], set[str]]:
    """A page as it was left, against the profile (with the remembered answers) as it is now: the boxes whose answer is
    another one since they were filled, by id with their Looks, and the ids of those that show the profile's answer now.
    `was`: the profile each box was filled with, by id (none for one filled with the profile as it is). `theirs`: the
    boxes that hold the person's own answer, given for this application.

    The answers are compared, never the profile: a year put down with its month since, a phone corrected before its page
    was filled again, or an answer no box of the page asks for is nothing to look at."""
    today = _against(raw, now, job)
    then: dict[int, list[_Now]] = {}
    found: dict[str, Look] = {}
    right = {str(f.get("id")) for f, n in zip(raw, today) if n.same is True}
    for i, f in enumerate(raw):
        fid = str(f.get("id"))
        prof = was.get(fid)
        if prof is None or fid in right or fid in theirs or f.get("disabled") or f.get("kind") in ("password", "file") \
                or is_empty_value(f.get("value")) and f.get("value") is not False or unset_choice(f):
            continue
        before = then.setdefault(id(prof), _against(raw, prof, job))[i]
        section = _cut(clean_label(str(f.get("section") or "")))
        shows = "" if typed_id(f) else _words(f.get("value"))
        if today[i].strange is not None and before.strange is None:
            if today[i].strange == i:  # (its employer or school isn't the profile's any more: said once, for the row)
                found[fid] = Look("entry", section or _label(f), shows)
        elif before.due and before.same is not False and norm(before.due) != norm(today[i].due):
            found[fid] = Look("profile", _label(f), *_both(f, shows, today[i].due), section=section) if today[i].due \
                else Look("forgotten", _label(f), shows, section=section)
    return found, right


def its_file(f: dict[str, Any], prof: Profile, job: dict[str, Any] | None, files: int) -> str:
    """The file the desk puts in a box, by what's in it (a digest): "" for none, or one that can't be read."""
    ans = resolve_field(f, prof, job, files) if f.get("kind") == "file" else None
    if ans is None or not isinstance(ans.value, str) or ans.value == SKIP:
        return ""
    try:
        return hashlib.sha256(Path(ans.value).expanduser().read_bytes()).hexdigest()
    except OSError:
        return ""


def _accounted(f: dict[str, Any], mine: Mapping[str, Put | None], theirs: Collection[str]) -> bool:
    """Does a box hold what the person or the desk put in it: one they changed by hand, one whose answer is never kept,
    or one that shows what it showed right after the desk's fill, where that was the answer given and not a value the
    site put there instead? (A file is read by its name whoever put it up.)"""
    fid = str(f.get("id"))
    put = mine.get(fid)
    if fid in theirs or fid in mine and put is None:
        return True
    return put is not None and f.get("kind") != "file" and _shows(f, f.get("value"), put.shown) \
        and _shows(f, put.shown, put.given)


def _both(f: dict[str, Any], shows: str, due: Any) -> tuple[str, str]:
    """What a box shows and what it should, as the card says them: neither for an ID's, and what a box that keeps its
    answer to itself holds (`shows`, "") not at all."""
    if typed_id(f):
        return "", ""
    return _apart(f.get("value"), due) if shows else ("", _words(due))


def _due(f: dict[str, Any], prof: Profile, job: dict[str, Any] | None, files: int) -> tuple[str, str]:
    """The answer a box is due, in words ("" where it isn't one to say), and whose it is where it isn't the profile's:
    one the person gave the desk before, or today's date."""
    if (dated := entry_date(f, prof)) is not None and dated[1]:
        return dated[1], ""
    ans = resolve_field(f, prof, job, files)
    if ans is None or ans.value == SKIP:
        return "", ""
    return _text(ans.value), ("the answer you gave before is" if ans.rule.startswith("answers[") else
                              "today is" if ans.rule == "signed_date" else "")


# ------------------------------------------------------------------------- a page's words: what applying agrees to
# "By applying to this job and providing your mobile number, you are agreeing to receive an initial text" (Dollar
# Tree's), "By providing your telephone number you agree to receive these text messages" (Linde's), "By submitting, you
# agree to be contacted by a virtual recruiter via phone, text, or email" (Dignity Health's), live, Dec 23 2026: an
# agreement with no box to tick, given by the send itself
# (done by applying itself: never a choice of the form's own, "By selecting yes, I consent to Swift contacting me via
# text message", which is that box's to answer; nor a banner's, "By clicking Continue to Site ... you are agreeing to";
# nor a button named as a question's answer, "By clicking the 'I agree' button below, you are consenting to Texting or
# automated calling", Edward Jones' consents, live, run 4928: unless its name sends too, "I agree and submit")
_QUOTES = "\"'\u2018\u2019\u201c\u201d"
_NOT_AN_ANSWERS = (rf"(?!(?:\s+on)?(?:\s+the)?(?:\s+button)?\s*[{_QUOTES}]*(?:yes\b,?\s*)?(?:i\s+)?"
                   r"(?:agree|accept|consent|acknowledge|opt[- ]in|yes)\b"
                   rf"(?![^.;,{_QUOTES}]{{0,20}}\b(?:submit|apply|send|continue|next)\b))")
_ITS_BUTTON = (rf"{_NOT_AN_ANSWERS}(?:[^.;]{{0,40}}?\b(?:submit|apply|send|next|continue(?! to\b)|finish|the button|"
               rf"button below)|(?:\s+on)?(?:\s+the)?\s*[{_QUOTES}]*(?:complete|finali[sz]e|confirm|below|"
               r"(?:i['\u2019]m )?done))\b")
# (nor an answer given false, "I understand that if I provide false information", nor a letter that takes an agreement
# back, "by sending us an email at any time")
_ITS_OWN = (r"(?! (?:(?:any|an?) )?(?:false|inaccurate|incomplete|incorrect|misleading|untrue)\b)"
            r"(?! (?:us )?(?:an?|any) (?:\w+ )?(?:e-?mail|request|message|letter|notice|text)\b(?! address))")
_ON_WITH_IT = r"(?! (?:to (?:use|browse|access|visit)|using|browsing|on)\b)"
_GIVING = (r"(?:(?:applying|submitting|providing|giving|entering|completing|signing(?! (?:up|in|out)\b)|sending|"
           rf"supplying|sharing|filling|typing)\b{_ITS_OWN}|(?:continuing|proceeding)\b{_ON_WITH_IT}|moving forward\b|"
           r"creating (?:this|your|an|my) (?:application|profile|account)\b|"
           rf"(?:clicking|pressing|hitting|tapping|selecting|using)\b{_ITS_BUTTON})")
_GIVE = (rf"(?:(?:apply|submit|provide|give|enter|complete|sign(?! (?:up|in|out)\b)|send|supply|share)\b{_ITS_OWN}|"
         rf"(?:continue|proceed)\b{_ON_WITH_IT}|(?:click|press|hit|tap|select|use)\b{_ITS_BUTTON})")
# However it's put: "By submitting", "When you apply", "If you submit", "Submitting this application means", "Upon
# submission", "Your submission of this application is"
# (never "in" what another does: "service providers that assist in providing ...", Grant Thornton's notice, live)
_NOT_ANOTHERS = "".join(rf"(?<!\b{who} )" for who in ("assist", "assists", "assisting", "involved", "engaged", "help"))
_BY_DOING = re.compile("|".join((
    rf"\b(?:by|when|upon|on|{_NOT_ANOTHERS}in|after|through)\s+(?:\w+ing\b[^.;]{{0,40}}?\s(?:and|or)\s+)?"
    rf"(?:{_GIVING}|including\b)",
    rf"\b(?:if|when|whenever|once|as soon as)\s+(?:you|i|the applicant|applicants|candidates)\s+(?:\w+\s+){{0,2}}?"
    rf"{_GIVE}",
    rf"(?:^\W*|\bthat\s+){_GIVING}",
    r"\b(?:by|upon|on|in|with|after)\s+(?:(?:your|my|the|this)\s+)?submission\b",
    r"\bby\s+(?:your|my|this)\s+application\b",
    # ("Submission constitutes acceptance of our Arbitration Agreement", "Your application means your agreement to")
    r"(?:\b(?:your|my|the|this)\s+|^\W*)(?:submission|application)\s+(?:constitutes|means|indicates|signifies)\b",
    r"\bas\s+(?:a|the)\s+condition\s+(?:of|to)\s+(?:(?:your|my|this)\s+)?(?:appl(?:ying|ication)|submi\w+)\b",
    r"\b(?:all|every)\s+applicants?\b(?=\s+(?:are|is|will|must|agrees?|consents?)\b)",
    # (an applicant's statement that opens so: Edwards Vacuum's, live, Dec 23 2026)
    r"\bi\s+am\s+submitting\s+(?:this|my)\s+application\b",
    r"(?:\b(?:your|my|the)\s+|^\W*)submission\s+of\s+(?:this|the|your|my|an)\s+(?:\w+\s+)?"
    r"(?:application|form|profile|resume)\b")), re.I)
_AGREEING = re.compile(r"\b(?:agree(?:s|d|ing)?|(?:your|my) agreement|consent\w*|authori[sz]\w*|opt(?:ing|s|ed)?[- ]in|"
                       r"accept\w*|waiv\w*|releas\w*|acknowledg\w*|understand\w*|permission|permit\w*|allow\w*|"
                       r"subscrib\w*|sign(?:ing|s)? (?:(?:you|me) )?up)\b", re.I)
# (never what says the agreement is taken back, not given or only offered: "you may withdraw your consent by sending
# ...", "you can also join our Talent Community")
# (nor what a clause says isn't done, to its end: "we will never contact you via text message or WhatsApp", a posting's
# warning; "does not sign you up for job alerts"; "I am not bound by any non-compete agreement". Never of what a waiver
# itself says won't be done, "you will not take part in any class action")
_NOT = r"(?:\s+not|n['\u2019]t|\s+never)"
_TO_ITS_END = r"(?:(?!\bbut\b|\bunless\b|\bexcept\b|\b(?:and|,) (?:i|you|we|by)\b)[^.;])*"
_NOT_AGREEING = re.compile("|".join((
    r"\b(?:withdraw\w*|revok\w*)\b[^.;]{0,20}\b(?:consent|agreement|permission|authori[sz]ation)\b",
    r"\b(?:can|may|could|please)(?: also)? (?:subscribe|sign up|opt[- ]in|join)\b",
    rf"\b(?:do|does|did){_NOT} (?:agree|consent|accept|authori[sz]e|allow|permit)\b{_TO_ITS_END}",
    rf"\b(?:will|shall|would|do|does|did){_NOT}(?: \w+)? (?:be )?(?:contact|text|call|send|sent|ask|add|plac|put|"
    rf"enrol|enter|regist|subscrib|sign|opt|receiv|messag)\w*\b{_TO_ITS_END}",
    r"\bnever (?:be )?(?:contact|text|call|send|sent|ask|messag|add)\w*\b" + _TO_ITS_END,
    rf"\b(?:am|are|is){_NOT} (?:\w+ )?(?:agreeing|consenting|opting|signing|waiving|bound|subject|party)\b"
    + _TO_ITS_END,
    rf"\b(?:do|does|did){_NOT} (?:\w+ )?(?:waive|require|constitute)\b[^.;,]*")), re.I)
# What applying does of itself, in words that agree to nothing: a sign-up ("when you apply for a job ... you will be
# automatically placed into the Wells Fargo Talent Community", live, Dec 23 2026) or texts ("you'll receive", "we may
# text you"), but for a code's, or the one that says the application came
_THE_PERSON = re.compile(r"\b(?:you|your|i|my|applicants?|candidates?)\b", re.I)
_IS_DONE = re.compile(r"\b(?:(?:placed|put|entered|enrolled|registered|added|opted)\b(?= (?:in|into|to|on|for)\b)|"
                      r"receive|receiving|joining|join|be (?:contacted|called|texted|sent))\b", re.I)
_IS_SENT = re.compile(r"\b(?:will|may|might|can) (?:\w+ )?(?:text|call|send|contact|message|e-?mail) (?:you|me)\b|"
                      r"\b(?:enrol(?:l?s|l)?|adds?|enters?|registers?|subscribes?|places?|signs?) "
                      r"(?:you|me|your (?:profile|name|details|information))\b", re.I)
_A_CODES = re.compile(r"\b(?:code|passcode|one[- ]time|verif\w*|confirm(?:s|ing|ation)|reset)\b", re.I)
# How a message reaches the person, in words never.py's kinds don't hold ("contacted ... via phone, text, or email"):
# read after the agreeing word ("By applying through our text line, you accept ..." agrees to none), and never an
# automated tool that reads the application
# (from the nearest such word before it: from each of them, "by ... by ... by" was read over again for every one)
_BY_ITS_WAY = r"\b(?:by|via|through|over|receive|send(?:ing)?)\b"
_REACHING = r"\b(?:contact|call|reach|messag)"
_BY_TEXT = re.compile(rf"{_BY_ITS_WAY}(?:(?!{_BY_ITS_WAY})[^.;]){{0,60}}\b(?:texts?|sms|autodial\w*|pre-?recorded|"
                      rf"whatsapp)\b|{_REACHING}\w*\b(?:(?!{_REACHING})[^.;]){{0,60}}\b(?:by|via|through|using|with)\b"
                      r"[^.;]{0,20}\bautomated\b(?! (?:tools?|decision|employment|screening|review|process\w*|"
                      r"assessment)\b)|\bbe (?:called|contacted)\b[^.;]{0,20}\btexted\b|"
                      r"\bto (?:\w+ ){0,2}?texts\b|\breceive (?:\w+ ){0,3}?calls\b", re.I)
# The kinds read in the page's words: never.py's, but for what a privacy notice says of the site's own ways (their data
# shared or kept, other roles they may be thought of for), which applying agrees to as it does to the notice
_AGREEMENT_KINDS = _SIGN_UPS | {"arbitration", "waiver", "at-will", "marketing", MAIL, "profile shown", BEYOND_CHECK}
_RIGHTS = {"arbitration", "waiver"}
# An agreement to what was said just before it ("Example Fab may text you. ... By providing your number you opt in.")
_TO_THAT = re.compile(r"\b(?:opt(?:ing)?[- ]in|agree|consent|accept)(?: to (?:this|these|such|that|it|them)\b"
                      r"[^.;]{0,40})?\W*$", re.I)
# What the page says in the person's name ("I agree that ... arbitration is the final, exclusive and required forum",
# "I ... release all parties from all liability": American Express' last step, live), or to them ("You also acknowledge
# that Marriott will use Personal Data to communicate with you ... via email, SMS", live; "The applicant agrees"; "You
# and Example Fab agree"), agreed to by a signature typed under it (_signed), or by applying ("By submitting my
# application, I certify that I have read ... and accept all terms of the foregoing Applicant Certification", Qorvo's)
_IN_THEIR_NAME = re.compile(
    r"\b(?=[iyatub])(?:(?<!\w )|(?<!\bif )(?<!\bwhen )(?<!\bwhere )(?<!\bwhether )(?<!\bunless )(?<!\bonce ))"
    r"(?:i|you(?: and (?:[\w&'\u2019.-]+ ){1,6}?(?=\b(?:agree|consent|waive)))?|(?:the )?(?:applicants?|undersigned)|"
    r"(?:the |both )parties)\b(?:,? (?!not\b|don['\u2019]t\b)[\w()]+){0,3}?,? "
    r"(?=[acwrugdi])(?:agree|consent|waive|release|authori[sz]e|accept|understand|acknowledge|certify|give|grant|"
    r"discharge|indemnify|certifies|indemnifies)s?\b", re.I)
# A right given up, whoever the sentence speaks of ("Any dispute shall be resolved exclusively by binding arbitration",
# "An arbitrator will decide all disputes"): agreed to by the signature under it as the person's own words are. Never
# one that only names it ("our Terms of Use, which hold an arbitration clause"), nor a question
_BINDS = re.compile(r"\b(?<!\basked to )(?:agrees?|waives?|waiving|releases?|discharges?|consents?|accepts?|forfeits?|"
                    r"gives? up|giving up|not hold|bound by)\b", re.I)
# (what is only said to be decided gives a right up where it's by arbitration: "Jury duty leave must be submitted to
# HR" is none)
_WILL_BE_DECIDED = re.compile(r"\b(?:shall|must|will|may)\b(?: [\w,-]+){0,4}? (?:resolved?|decided?|settled?|"
                              r"submit(?:ted)?|arbitrated?|determined?|heard|brought|filed)\b", re.I)
# (a site's terms on which court hears a dispute, "Users waive any and all objections or defenses against such
# jurisdiction and venue", Randstad's, live: no court or jury is given up)
_OF_THE_PLACE = re.compile(r"\bwaives? (?:(?:any|all|and|their|your) )*(?:objections?|defenses?)\b", re.I)
_SIGNATURE = re.compile(r"\bsignature\b|\binitials\b|\be-?sign\b|\b(?:electronically )?sign(?:ed)? (?:here|below|by)\b|"
                        r"\btype (?:in )?(?:your|my) (?:full |legal |full legal )?name\b", re.I)
_FULL_NAME = re.compile(r"\W*(?:(?:your|my|applicant'?s?|candidate'?s?) )?(?:full |legal |full legal |printed )?"
                        r"name\b", re.I)
# A box that is signed by its whole label, and a part of the form where a name typed signs it ("Applicant's
# Certification and Agreement": Name)
_TO_SIGN = re.compile(r"\W*(?:sign|print(?:ed)?(?: (?:your )?(?:full )?name)?)\W*", re.I)
_ANY_NAME = re.compile(r"\W*(?:(?:your|my|applicant'?s?|candidate'?s?|first and last|full|legal|printed) ){0,3}name\b",
                       re.I)
_SIGNED_PART = re.compile(r"\b(?:certification|acknowledge?ment|agreement|attestation|declaration|"
                          r"(?<!work )authori[sz]ation)\b", re.I)
_SIGN_HERE = re.compile(r"\b(?:e-?|electronic )signature\b", re.I)
_AGREES = re.compile(r"\b(?:agree|accept|consent|acknowledge|understand|certify)\b", re.I)
_TO_IT = re.compile(r"\b(?:above|foregoing|preceding|statements?|terms|conditions|certifications?)\b", re.I)
# An agreement to what comes after it: "you agree to the following terms.", "I agree to the statements below."
_BELOW = re.compile(r"\b(?:following\W*$|following (?:terms|statements?|conditions|provisions|agreements?)\b|"
                    r"(?:terms|statements?|conditions|provisions|agreements?|certifications?) (?:\w+ )?below\b)", re.I)
# A question's own way to agree ("By selecting Yes, I agree to receive text messages")
_BY_ANSWERING = re.compile(r"\W*by (?:selecting|choosing|checking|ticking|marking|answering|clicking)\b[^,.;]{0,30}?"
                           r"\b(?:yes|agree|box)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"\u201c(*])")
WHY_SAID = 200  # characters of a sentence of the page said
ABOUT_WHOLE = 600  # characters of a sentence said with a question on its card: enough to see what it is
LIST_LINES = 12  # lines read of a list under a line that ends in a colon
GO_ON = 2  # paragraphs read as going on from one that agrees by applying, and again after each that does
LIST_GOES_ON = 12  # and after one that agrees to what follows, or what's below
GOES_ON = 1500  # characters of a paragraph that a sentence of it which agrees by applying goes on for
NEAR_ITS_LABEL = 5000  # characters after a box's label within which its own words or choices are looked for
BELOW_LINES = 6  # lines read below a box that doesn't say its terms are there, down to the page's own button
_THE_BUTTONS = re.compile(r"^\W*(?:submit|next|continue|save|apply|back|cancel|send)\b.{0,25}$", re.I | re.M)
# A clause that gives something up, however it is put, not a word of the work or the pay
_GIVES_UP = re.compile(
    r"\bwaiv(?:e|es|ed|ing)\b|\breleas(?:e|es|ed|ing)\b.{0,80}\b(?:liab|claim|part(?:y|ies)|compan|employer)|"
    r"\bh[eo]ld\b.{0,250}\bharmless\b|\bindemnif|\b(?:claims?|disputes?|controvers(?:y|ies))\b.{0,200}\barbitrat|"
    r"\barbitrat\w*\b.{0,200}\b(?:claims?|disputes?|controvers(?:y|ies))\b.{0,80}\b(?:me|my|you|your|parties|"
    r"applicants?|appl(?:ying|ication))\b|\b(?:binding|agreement to|mutual|final) arbitrat|"
    r"\b(?:jury trial|trial by jury|class action)|\bemploy(?:ment|ed)\b.{0,120}\bat[- ]will\b|"
    r"\bat[- ]will\b.{0,60}\bemploy|\bemploy(?:ment|ed)\b.{0,120}\bat any time\b|\bwith or without cause\b", re.I)
# Such a word where it is the work's or the pay's own ("will represent the company in arbitration", "a tuition waiver"),
# in a sentence that binds nobody
_OF_THE_WORK = re.compile(
    r"^(?!.*\b(?:shall|must be|exclusive\w*|agree\w*|bound|rights?)\b).*(?:"
    r"\b(?:tuition|fees?|visa|[jh]-?\d\w?|lien|medicaid|hcbs|premium|vaccin\w+)\b.{0,30}\bwaive(?:rs?|d)\b|"
    r"\bwaivers? of (?:the |an? |any )?(?:tuition|fees?|premiums?|vaccin\w+|\w+ requirements?)\b|"
    r"\b(?:collects?|process\w*|reviews?|requests?|granted|ensures?(?: \w+)? sign) (?:\w+ ){0,2}waivers?\b|"
    r"\bno waivers? (?:will|can)\b|"
    r"\bjury (?:duty|service)\b|"
    r"\b(?:represent(?:s|ing)?|experience|knowledge|prepar(?:es?|ing)|handl(?:es?|ing)|assist(?:s|ing)?|"
    r"support(?:s|ing)?|manag(?:es?|ing)|serves? as|grievances?,? (?:and|or|mediation))\b.{0,80}\barbitrat|"
    r"\bmanag(?:es?|ing)\b.{0,40}\bclass actions?\b|"
    r"\b(?:position|role|job|opportunity)\b.{0,30}\bat[- ]will\b|"
    r"\bat[- ]will\b.{0,20}\b(?:position|role|job|opportunity)\b)", re.I)


def _gives_up(said: str) -> bool:
    """Whether a sentence _terms_say found gives a right up, or is the person's own word, not one of the work's."""
    return bool(_GIVES_UP.search(said) or _IN_THEIR_NAME.search(said)
                or _never_for_them(said, only=_RIGHTS) and not _OF_THE_WORK.search(said))


A_CLAUSE = 6  # words of a line without a full stop that says something, not a heading or a link
LONG = 1500  # characters of a sentence read as one; a longer one is read around each of its agreeing words
AROUND = (300, 900)  # characters read before and after such a word
NEAR = 150  # characters after it whose agreeing words are read with it
CUT_MATCHES = 30  # characters of a sentence that a question's words, cut short, must still hold


def _questions_words(fields: Collection[dict[str, Any]]) -> list[str]:
    """The words of a page's boxes to choose in (a tick, one choice of several): their labels, choices and the words
    around them, and their section's where the label says only that they agree. What such a box agrees to is given by
    its answer, which boxes() judges. (Never those of a box to type in: a telephone number given under "By providing
    your telephone number you agree ..." is what agrees. But any of a sign-up's beside the application, which the desk
    never fills nor sends.)"""
    said: list[str] = []
    for f in fields:
        if isinstance(f, dict) and (f.get("kind") in _TICKS or f.get("aside")):
            words = [f.get("label"), f.get("around"), *(f.get("options") or [])]
            if _SAYS_ONLY_YES.fullmatch(clean_label(f.get("label") or "")):
                words.append(f.get("section"))
            said += [" ".join(str(w).split()) for w in words if w]
    return said


def _is_a_questions(sentence: str, words: Collection[str]) -> bool:
    """Is this sentence of the page a question's own words (_questions_words), or does it begin in the last of what the
    form reader kept of them (it cuts a long label short)?"""
    said = norm(sentence)
    return any(said in (own := norm(w)) or w.rstrip(" *").endswith(("...", "\u2026"))
               and (at := own.find(said[:CUT_MATCHES])) >= 0 and said.startswith(own[at:]) for w in words)


def _paragraphs(text: str) -> Iterator[tuple[int, list[str]]]:
    """The page's paragraphs, each with its place in the page's words, as the lines it's drawn in: one, and with it the
    next where it ends in a comma ("By submitting this application,"), or a line of the list under it where it ends in
    a colon ("... you agree to the following:"), once for each line of that list."""
    raw, at = text.splitlines(keepends=True), 0
    lines = [" ".join(line.split()) for line in raw]
    for i, line in enumerate(lines):
        under = next((n for n in range(i + 1, min(i + 4, len(lines))) if lines[n]), None)
        if line and line[-1] == "," and under is not None:
            yield at, [line, lines[under]]
        elif line and line[-1] == ":" and under is not None:
            for item in lines[under:under + LIST_LINES]:
                if not item:
                    break
                yield at, [line, item]
        elif line:
            yield at, [line]
        at += len(raw[i])


def _signed(fields: Collection[dict[str, Any]], text: str) -> int:
    """How far down the page's words something on it agrees to them: to their end where a signature is typed, or
    initials; to the last place the person's full name is asked for, where that's the page's electronic signature
    (Oracle's "E-Signature ... Full Name"), or to a name in a part of the form that is a certification or an agreement;
    to a tick that agrees to the statement or the terms above it, which the desk
    ticks by its own words (one that says only "I agree" is asked on the card, with the words above it, and is the
    person's). 0 where nothing does."""
    end = 0
    for f in fields:
        label = clean_label(f.get("label") or "") if isinstance(f, dict) else ""
        if not label or f.get("aside") or _nothing_in(f):
            continue
        at = _box_at(text, f) if _name_there(text, f) in text else -1
        section, typed = clean_label(f.get("section") or ""), f.get("kind") in ("text", "textarea")
        if typed and (_SIGNATURE.search(f"{label} {section}") or _TO_SIGN.fullmatch(label)):
            return len(text)
        if typed and _ANY_NAME.match(label) and _SIGNED_PART.search(section):
            end = max(end, text.find(label[:CUT_MATCHES], max(text.rfind(section[:CUT_MATCHES]), 0)))
        agrees = _AGREES.search(label) if f.get("kind") == "checkbox" and f.get("value") is True else None
        chosen = str(f.get("value"))
        picked = f.get("kind") in _TICKS and f.get("kind") != "checkbox" \
            and (polarity(chosen) is True or _AGREED.match(chosen.strip())) \
            and _AGREES.search(f"{label} {chosen}") and _TO_IT.search(f"{label} {chosen}")
        if f.get("kind") == "text" and _FULL_NAME.match(label) and _SIGN_HERE.search(text, 0, max(at, 0)) \
                or agrees and _TO_IT.search(label, agrees.end()) or picked:
            end = max(end, at)
    return end


def _agrees_by_doing(said: str) -> int | None:
    """Where a sentence of the page says that applying, or giving a detail there, agrees to what the desk never agrees
    to for the person, by the place its telling words begin; None where it says no such thing."""
    if not (doing := _BY_DOING.search(said)):
        return None
    low, kinds = said.lower(), _AGREEMENT_KINDS | {EMAILS}
    kinds -= {k for word, k in (("cookie", "marketing"), ("electronic", EMAILS)) if word in low}
    plain = _NOT_AGREEING.sub(lambda m: " " * len(m[0]), said)
    after, first = _AGREEING.search(plain, doing.start()), _AGREEING.search(plain)
    if after and (_never_for_them(plain[doing.start():], only=kinds) or _BY_TEXT.search(plain, after.end())):
        return doing.start()
    if first and first.start() < doing.start() and (_never_for_them(plain, only=kinds)
                                                    or _BY_TEXT.search(plain, first.end())):
        return 0
    does = _does_what(plain)
    return None if does is None else min(doing.start(), does)


def _does_what(said: str) -> int | None:
    """Where a sentence begins to say that applying signs the person up, or has them sent texts (_does_of_itself); None
    where it does neither."""
    if (does := _does_of_itself(said)) is None or _A_CODES.search(said):
        return None
    signs_up = _never_for_them(said[does:], only=_SIGN_UPS | {"marketing"}) or _BY_TEXT.search(said, does)
    return does if signs_up else None


def _does_of_itself(said: str) -> int | None:
    """Where a sentence begins to say what applying does of itself ("you will be automatically placed into ..."), None
    where it doesn't."""
    sent = _IS_SENT.search(said)
    return min([*itertools.islice(_done_to_them(said), 1), *([sent.start()] if sent else [])], default=None)


def _done_to_them(said: str) -> Iterator[int]:
    """Where the person is named, in order, at most 60 characters before what's done to them ("placed into")."""
    after = 0  # (one named before an earlier "placed" is that one's, or too far off, or in another clause)
    for done in _IS_DONE.finditer(said):
        for who in _THE_PERSON.finditer(said, max(after, done.start() - 75), done.start()):
            between = said[who.end():done.start()]
            if len(between) <= 60 and "." not in between and ";" not in between:
                yield who.start()
                break
        after = done.start()


def _agrees(said: str, given: int) -> str | None:
    """The words of a sentence of the page, from its telling ones on, that agree to what the desk never agrees to for
    the person: by applying (_agrees_by_doing), or where that's `given`, by their signature under it or by applying:
    in their name (1), and in what applying does to them (2: the paragraph's own words after "By submitting ..., you
    agree"). None where it doesn't."""
    if len(said) > LONG:
        found = list(_agrees_far_in(said, given))
        return next((s for s in found if _never_for_them(s, only=_RIGHTS)), found[0] if found else None)
    start = _agrees_from(said, given)
    return None if start is None else said[start:]


def _agrees_from(said: str, given: int) -> int | None:
    start = _agrees_by_doing(said)
    if start is not None or not given or said.rstrip().endswith("?"):  # ("Do you waive ...?" is asked, not agreed to)
        return start
    plain = _NOT_AGREEING.sub(lambda m: " " * len(m[0]), said)
    if theirs := _IN_THEIR_NAME.search(plain):
        if _never_for_them(plain, only=_AGREEMENT_KINDS) or _BY_TEXT.search(plain, theirs.end()):
            return 0
    if _BINDS.search(plain) and _never_for_them(_OF_THE_PLACE.sub(" ", plain), only=_RIGHTS) \
            or _WILL_BE_DECIDED.search(plain) and _never_for_them(plain, only={"arbitration"}):
        return 0
    return _does_what(plain) if given > 1 else None


def _agrees_far_in(said: str, given: int) -> Iterator[str]:
    """What a sentence too long to be read as one agrees to (_agrees): whole, its first words and its last may have
    nothing to do with each other (words that come with no stop between them). Each agreeing word is read with what's
    around it, and with the "By submitting ..." that the sentence begins or ends with, however far off that stands: "By
    submitting this application, I certify that (a) ... and (k) I agree to receive text messages". One in the middle
    is its own clause's alone."""
    doing = _BY_DOING.search(said)
    if doing is None and not given:
        return
    its = doing if doing and doing.start() < NEAR else _BY_DOING.search(said, len(said) - NEAR)
    lead = f"{its[0][:NEAR]} \u2026 " if its else ""
    plain = _NOT_AGREEING.sub(lambda m: " " * len(m[0]), said)
    telling = (*((_AGREEING, _IS_SENT) if doing else ()), _IN_THEIR_NAME,
               *((_BINDS, _WILL_BE_DECIDED) if given else ()))
    read = 0  # (the agreeing words before here have been)
    for at in sorted({m.start() for words in telling for m in words.finditer(plain)}.union(
            _done_to_them(plain) if doing else ())):
        if at < read:
            continue
        read, before, after = at + NEAR, max(0, at - AROUND[0]), at + AROUND[1]
        before = before and plain.find(" ", before, at) + 1 or before  # (never from the middle of a word)
        if _agrees_from(lead + plain[before:after], given) is not None:
            alone = _agrees_from(lead + plain[at:after], given) is not None  # (said from its agreeing word on)
            yield lead + said[at if alone else before:after]


def _declined(after: list[str], before: list[str], fields: Collection[dict[str, Any]]) -> bool:
    """Do a statement's words belong to a question answered No, or a tick left off: the first box of the page's whose
    words come in the lines right after it (`after`), or whose choices do under its name (`before`)? What it asks is
    said above it ("I agree to receive text messages about jobs." over "Yes", a tick)."""
    for line in after:
        asked = [f for f in fields if (own := norm(clean_label(f.get("label") or ""))) and (
            own == line or len(own) >= CUT_MATCHES and line.startswith(own[:CUT_MATCHES])
            or own in before and line in [*(said := [norm(o) for o in f.get("options") or []]), " ".join(said)])]
        if asked:
            return all(f.get("kind") in _TICKS and _says_no(f) for f in asked)
    return False


def _says_no(f: dict[str, Any]) -> bool:
    """Is a box to choose in left off, unanswered or answered No?"""
    return _nothing_in(f) or str(f.get("value")).lower() == "false" or bool(_REFUSED.match(_text(f.get("value"))))


def _agreements(text: str, fields: Collection[dict[str, Any]], signed_to: int = 0) -> Iterator[str]:
    """The sentences of a page that applying_agrees looks for, in its order. `signed_to`: how far down the page's words
    something agrees to them, beside what _signed finds (a box the desk would tick: box_agrees)."""
    questions, paragraphs = _questions_words(fields), [(at, lines, " ".join(lines)) for at, lines in _paragraphs(text)]
    drawn_with = [w for w in questions if len(w) >= CUT_MATCHES]  # (a tick's words, on one line with what's beside it)
    its_boxes = [f for f in fields if isinstance(f, dict) and not f.get("aside")]
    agreed = max([signed_to, _signed(fields, text), *(at for at, _, words in paragraphs if _THE_ABOVE.search(words)
                                           and _BY_DOING.search(words) and _AGREEING.search(words))])
    # (what each sentence says, and whether it's a question's, once for one said over and over)
    read: dict[tuple[str, int], str | None] = {}
    asks: dict[str, bool] = {}

    def is_a_questions(words: str) -> bool:
        if words not in asks:
            asks[words] = _is_a_questions(words, questions)
        return asks[words]

    def agrees(said: str, given: int) -> str | None:
        """_agrees, without the questions' words drawn on the same line."""
        if (said, given) not in read:
            found, rest = _agrees(said, given), said
            for own in drawn_with if found is not None else ():
                rest = rest.replace(own, " ")
            read[said, given] = found if rest == said or _agrees(rest, given) is not None else None
        return read[said, given]

    declined: dict[int, bool] = {}  # (by where a paragraph begins)

    def is_declined(at: int, said: str, found: str) -> bool:
        """Is this a sign-up in the person's name that a question of its own gives, and didn't?"""
        if _agrees_by_doing(said) is not None or _never_for_them(found, only=_RIGHTS):
            return False
        if at not in declined:
            ends = text.find("\n", at) + 1 or len(text)
            after, before = ([w for line in part.splitlines() if (w := norm(line))]
                             for part in (text[ends:ends + LONG], text[max(0, at - LONG):at]))
            declined[at] = _declined(after[:4], before[-2:], its_boxes)
        return bool(_BY_ANSWERING.match(said)) or declined[at]

    done: set[tuple[str, int]] = set()
    goes_on, how = 0, 0  # (paragraphs still read as going on from one that agrees by applying, and as what: _agrees)
    for at, lines, words in paragraphs:
        over = max(int(at < agreed), how if goes_on else 0)
        by_applying = _BY_DOING.search(words)
        if not by_applying:  # (one in the person's name goes on; a few others may stand between)
            goes_on = max(goes_on, GO_ON) if goes_on and _IN_THEIR_NAME.search(words) else max(0, goes_on - 1)
        if (words, over) in done and not by_applying:
            continue
        done.add((words, over))
        before, given = "", None  # (what the paragraph has said, and where in it applying was said to agree)
        signs_up, looked = False, 0  # (whether that is of a sign-up, as far as it's been looked at)
        for said in _SENTENCE.split(words):
            if not said:
                continue
            gives = 2 if given is not None and len(before) - given < GOES_ON else over
            doing = _BY_DOING.search(said)
            found = agrees(said, gives)
            if found is None and doing and _TO_THAT.search(said, max(doing.start(), len(said) - LONG)) \
                    and not any(own in said for own in drawn_with):
                signs_up = signs_up or bool(_never_for_them(before[max(0, looked - 2 * NEAR):], only=_SIGN_UPS))
                looked = len(before)
                found = before[:GOES_ON] + said if signs_up else None
            if found is not None and not any(map(is_a_questions, [said, *lines])) \
                    and not is_declined(at, said, found):
                yield found
            before += f"{said} "
            if doing and (_AGREEING.search(said) or _IN_THEIR_NAME.search(said)):
                given = len(before)
                far = bool(_BELOW.search(said)) or lines[0].endswith(":")
                goes_on, how = (LIST_GOES_ON, 2) if far else (max(goes_on, GO_ON), max(how if goes_on else 1, 1))


# What stands beside an at-will statement that leaves it the person's: never.py's kinds, but cookies (their own rule)
_BESIDE_AT_WILL = _ABOVE - {"at-will"}
# (and the site's terms accepted beside it, which are no more than the setting takes by themselves; a button drawn right
# after a box comes with no space between: "the Terms and ConditionsSubmit")
_SITE_TERMS = re.compile(r"\bterms (?:and|&) conditions(?:\b(?! of\b)|(?=(?-i:[A-Z])))", re.I)
NEAR_AT_WILL = 1500  # characters either side of such a statement that are read for it


# (and a claim about the person in a sentence of its own: the desk says none for them)
_CLAIMS_BESIDE = re.compile(r"(?<!\bif )(?<!\bonce )(?<!\bwhen )(?<!\bshould )\bI(?: am|'m| have (?:not|never)|"
                            r" was (?:not|never))\b", re.I)


# (what past employers and references may say of the person is their reference check's, a whole sentence of it and no
# more: a release from liability beside it is read as ever)
_REFERENCES_SAY = re.compile(
    r"^\W*(?:i (?:agree|consent|understand|authori[sz]e)(?: that| to)? )?(?:my )?(?:(?:former|past|previous|prior) )?"
    r"(?:employers?|references)(?:,? and (?:the )?(?:references|(?:former |past )?employers)(?: (?:that )?i list)?)? "
    r"(?:may |can |to )?(?:give|provide|furnish)s? (?:the (?:company|employer) )?(?:any )?information (?:about|on|"
    r"concerning) me(?: to the (?:company|employer))?\W*$", re.I)


# (nobody liable to the person, said beside it in the employer's voice)
_NOT_LIABLE = re.compile(
    r"\b(?:not|never|no)\b[^.;!?\n]{0,30}\b(?:liable|liability)\b|\bnot (?:be )?held responsible\b", re.I)
# What an employer's privacy notice says it collects, by name: nothing else may stand in such a line
_COLLECTED = (r"(?:(?:your|the|any) )?(?:names?|contact (?:data|details|information)|"
              r"(?:(?:postal|mailing|home|e-?mail) )?address(?:es)?|(?:tele)?phone numbers?|"
              r"(?:personal|application|(?:job|work|employment)[- ]related) "
              r"(?:data|information)|(?:work|employment|job|pay|salary|education) history|education|hours worked|"
              r"licen[cs]es|(?:changes to )?your position)")
# Lines of a terms window's privacy notice that hold no box, each a whole sentence of its own and every word of it one
# of these: what the employer keeps confidential, how a consent is taken back, what it collects, that it sells and
# shares nothing, that it will ask where a later change needs consent
_HARMLESS = re.compile(
    r"(?:^|(?<=[.!?]\s)|(?<=\n))[ \t]*(?:"
    r"(?:we|the company) (?:will )?(?:keep|hold|maintain|treat)s? your (?:personal )?(?:information|data|details) "
    r"(?:strictly )?confidential|"
    r"if (?:(?:a|any) (?:later |future |material )?change|(?:we (?:later )?change )?this (?:privacy )?(?:notice|policy)"
    r"(?: changes)?)(?: to this (?:privacy )?(?:notice|policy))? (?:(?:in a way )?that |and (?:the change )?)?"
    r"(?:calls for|needs|requires) your consent, we (?:will|shall) (?:ask for|seek|obtain|request|get) "
    r"(?:it|your consent)(?: before (?:the|that|any) change (?:applies(?: to you)?|takes effect))?|"
    r"we do not (?:sell|share)(?: or (?:sell|share))? your personal (?:information|data)"
    r"(?:,? (?:and|or) (?:we )?(?:do not )?(?:sell|share) it)?"
    r"(?: for (?:cross[- ]context )?(?:behaviou?ral )?(?:advertising|marketing))?|"
    r"you (?:may|can) (?:withdraw|revoke) your consent to (?:receive )?(?:text messages|texts|calls|emails?)"
    r"(?: at any time)?|"
    rf"we (?:may )?(?:collect|process) {_COLLECTED}(?:(?:, and|,| and) {_COLLECTED})*"
    r")(?=[.!?](?:\s|$)|\n|$)", re.I)


def _less_harmless(text: str, apart: Collection[str]) -> tuple[str, list[str]]:
    """The page's words and the parts apart, less the harmless lines (_HARMLESS) of each window not opened yet that
    holds an at-will statement: in its part, and where the page's words have it too."""
    parts = list(apart)
    for i, part in enumerate(parts):
        if isinstance(part, Unopened) and says_at_will(part):
            parts[i] = Unopened(_HARMLESS.sub(" ", part))
            text = text.replace(part, parts[i])
    return text, parts


def at_will_alone(text: str, own: Collection[str] = (), apart: Collection[str] = ()) -> bool:
    """Is a plain at-will statement here with nothing of the person's beside it (beside_at_will)?"""
    return beside_at_will(text, own, apart) == ""


def beside_at_will(text: str, own: Collection[str] = (), apart: Collection[str] = ()) -> str | None:
    """The sentence that keeps a plain at-will statement the person's: "" where none does, None where these words hold
    no such statement (never.says_at_will) and no other terms of the job. Read for it: other terms of the job anywhere
    (never.OTHER_JOB_TERMS: pay cut or taken back, confidentiality, inventions), and near the statement anything the
    desk never agrees to, or a sentence that binds them to more than an application's own statement
    does (_binds_to_more).
    `own`: other questions' words, which their answers give; `apart`: the words that can't be placed on the page. What
    stands there is the person's with the statement, as it was before the desk took one."""
    text, apart = _less_harmless(text, apart)
    whole = "\n".join([text, *apart])
    if found := OTHER_JOB_TERMS.search(whole):
        return next((x for x in _sentences(whole) if OTHER_JOB_TERMS.search(x)), found.group())
    said, near = list(_sentences(whole)), set[int]()
    starts = [0, *itertools.accumulate(len(s) + 1 for s in said)][:-1]
    here = [i for i, s in enumerate(said) if says_at_will(s)]
    for i in here:
        near.update(range(bisect.bisect_left(starts, starts[i] - NEAR_AT_WILL),
                          bisect.bisect_right(starts, starts[i] + len(said[i]) + NEAR_AT_WILL)))
    if not here:
        return None
    # (a window the statement stands in is one document, ticked whole: every sentence of it is beside the statement,
    # however far, its headings too)
    windows = [x for part in apart if isinstance(part, Unopened) and says_at_will(part) for x in _sentences(part)]
    return next((
        one for one in [*(said[n] for n in sorted(near)), *windows]
        if not _asked(one) and not _is_a_questions(one, own)
        and (rest := _NOT_AGREEING.sub(" ", without_at_will(one))).strip()
        and (_CLAIMS_BESIDE.search(one) or _NOT_LIABLE.search(one)
             or _never_for_them(rest, only=_BESIDE_AT_WILL | {"at-will"})
             or not _REFERENCES_SAY.match(rest) and _binds_to_more(_SITE_TERMS.sub("terms of use ", rest)))), "")


def _but_at_will(found: list[str], text: str, own: Collection[str], apart: Collection[str] = ()) -> list[str]:
    """Sentences that agree, less those that say only that employment is at will where nothing of the person's stands
    beside them; where something does and no other sentence agrees, the one that holds it (beside_at_will), for the
    card to quote."""
    beside = beside_at_will(text, own, apart) if found else None
    if beside is None:
        return found
    return [s for s in found if re.search(r"\w", without_at_will(s))] or ([beside] if beside else [])


def applying_agrees(text: str, fields: Collection[dict[str, Any]] = (), at_will: bool = False) -> str:
    """The sentence of a page that says applying, or giving a detail there, agrees to what the desk never agrees to
    for the person (texts or automated calls, marketing, a talent community, a legal waiver), or that says it in their
    name over their signature; "" where none does. The first of them, or the first that waives a right. An agreement to
    the site's terms or privacy notice, or that the answers are true, isn't one, nor is a question's own words, which
    its answer agrees to or not. `fields`: the page's boxes. `at_will`: a statement that employment is at will, with
    nothing of the person's beside it (at_will_alone), isn't one either (settings.accept_notices)."""
    found = list(_agreements(text or "", fields))
    if at_will:
        found = _but_at_will(found, text, _questions_words(fields))
    said = _the_first_that_counts(found)
    return said if len(said) <= WHY_SAID else said[:WHY_SAID - 1].rstrip() + "\u2026"


def _the_first_that_counts(found: Iterable[str]) -> str:
    """The first of a page's sentences that agree, or the first that waives a right; "" where there is none."""
    said = ""
    for each in found:
        waives = _never_for_them(each, only=_RIGHTS)
        said = each if waives else said or each
        if waives:
            break
    return said


# A sentence that says the box it stands beside is what agrees ("By checking the box below, you consent ...")
_BY_THE_BOX = re.compile(r"\b(?:check(?:ing)?|tick(?:ing)?|select(?:ing)?|mark(?:ing)?|click(?:ing)?)\b[^.;]{0,30}"
                         r"\b(?:box|below)\b|\b(?:box|checkbox) (?:below|above)\b", re.I)


def _name_there(text: str, box: dict[str, Any]) -> str:
    """The first words of a box's name as the page's words have it: its label, or, for ticks the form reader named by
    their choices, which stand on the page one by one, the heading they had (`heading`: formjs)."""
    names = [clean_label(str(box.get(k) or ""))[:CUT_MATCHES] for k in ("label", "heading")]
    return next((name for name in names if name and name in text), names[0])


def _box_at(text: str, box: dict[str, Any]) -> int:
    """Where a box stands in the page's words, or their end where its label isn't among them: what stands above it
    can't then be told apart, so all of them are. A box's label may be its group's heading (a fieldset's legend), with
    the terms between it and the box, so it stands where the last of its label, its own words and its choices do."""
    label = _name_there(text, box)
    at = text.rfind(label) if label else -1
    if at < 0:
        return len(text)
    for own in [box.get("own"), *(box.get("options") or [])]:
        words = clean_label(str(own or ""))[:CUT_MATCHES]
        found = text.find(words, at + len(label)) if len(words) > 2 else -1
        if at < found < at + NEAR_ITS_LABEL:
            at = found
            if box.get("heading"):  # (its choices one after another, each shorter than the heading they stand under)
                label = words
    return at


def _boxes_before(text: str, at: int, others: list[dict[str, Any]], kinds: Collection[str] = _TICKS) -> int:
    """Where the last box above this one stands: the last of the other boxes' labels (of these `kinds`, the ticks and
    choices unless said), at the start of a line, before `at`; 0 where none does."""
    found = 0
    for f in others:
        label = _name_there(text, f)
        if f.get("kind") in kinds and len(label) > 8 and (i := text.rfind(f"\n{label}", 0, at)) > found:
            found = i + 1
    return found


def _sentences(words: str) -> Iterator[str]:
    for line in words.splitlines():
        yield from (s for s in _SENTENCE.split(" ".join(line.split())) if s)


# "No delay in exercising a right will constitute a waiver of it": a site's terms keeping their own rights, not the
# person giving one up
_NO_WAIVER = re.compile(r"\b(?:no|not|nor)\b[^.]{0,200}\b(?:constitute|operate as|be (?:deemed|construed)"
                        r"(?: as| to be)?)\s+(?:a )?waiver\b", re.I)
# Marketing counts where the person is to receive it: a privacy notice names the employer's own ("campaigns",
# "advertisements"), which is its practices
_SENT_TO_THEM = re.compile(r"\breceiv\w*|\bsend\w* (?:\w+ )?(?:you|me)\b|\be-?mail (?:you|me)\b", re.I)


def _terms_say(words: str, own: Collection[str], rights: bool = False) -> list[str]:
    """The sentences of a box's terms that never.py reads as a right given up, the terms of the job, a sign-up, texts or
    calls, or marketing sent to the person, whoever they speak of ("Any claim is subject to binding arbitration").
    Never a question, one of another box's own words, a heading or a link (no full stop), what is denied, or a waiver
    of objections or of the site's own rights. `rights`: a right given up or the terms of the job alone, in a line of a
    list with no full stop too."""
    found = []
    for s in _sentences(words):
        if not s.rstrip().endswith((".", "!", ";")) and not (rights and len(s.split()) >= A_CLAUSE) \
                or s.rstrip().endswith("?") or _is_a_questions(s, own):
            continue
        plain = _NO_WAIVER.sub(" ", _OF_THE_PLACE.sub(" ", _NOT_AGREEING.sub(" ", s)))
        kinds = _IN_SO_MANY_WORDS if rights else _SAID_WITH_IT if _SENT_TO_THEM.search(plain) \
            else _SAID_WITH_IT - {"marketing"}
        if _never_for_them(plain, only=kinds):
            found.append(s)
    return found


# A box whose words name terms that a window holds
_NAMES_TERMS = re.compile(r"\b(?:terms|conditions|agreement|policy|notice)\b", re.I)


def window_agrees(fields: Collection[dict[str, Any]], box: dict[str, Any], apart: Collection[str]) -> str:
    """What the window a box's link opens has the person agree to (Edward Jones': "you agree to receive text
    messages"), for the box's card: the sentences of the page's unopened windows that say what the desk never agrees
    to, where this is the page's only box that names terms, its links open one window alone (with two of either, whose
    window is whose isn't known), and the window's own heading is in the box's words. "" for none."""
    def names(f: dict[str, Any]) -> bool:
        return f.get("kind") == "checkbox" and bool(_NAMES_TERMS.search(clean_label(f.get("label") or "")))

    windows = [part for part in apart if isinstance(part, Unopened)]
    if not names(box) or len(windows) != 1 or any(names(f) for f in fields if f.get("id") != box.get("id")):
        return ""
    heading = norm(next((line for line in windows[0].splitlines() if line.strip()), ""))
    if len(heading) < 5 or f" {heading} " not in f" {norm(clean_label(box.get('label') or ''))} ":
        return ""
    found = [s for part in windows for s in _sentences(part)
             if not s.rstrip().endswith("?")
             and _never_for_them(_NOT_AGREEING.sub(" ", s), only=_AGREEMENT_KINDS | {"texts or calls"})]
    return " \u2026 ".join(dict.fromkeys(found))[:ABOUT_WHOLE]


# An account box ("I agree to creating this account ...") and what the page says making the account does
_ACCOUNT_BOX = re.compile(r"\b(?:creat\w*|open\w*|regist\w*)\b.{0,40}\baccount\b", re.I)
_BY_MAKING_IT = re.compile(r"\bby\s+(?:creating|registering|opening|clicking|pressing|selecting)\b[^.!?\n]{0,40}?"
                           r"\b(?:account|register)\b", re.I)
# (an invitation to make one, right under a line that signs the person up)
_MAKE_ONE_TO = re.compile(r"\s*create (?:your|an|a new) account to\b", re.I)
_MADE_SIGNS_UP = PRECISE | {FUTURE_ROLES, EMAILS}


# A Create Account box that consents to making the account and nothing else, by its whole words ("I consent to give
# information and creation of the account with my email and password", "I agree to creating a candidate home account":
# a Workday's). A word more, and it isn't one
ACCOUNT_ITSELF = re.compile(r"\W*(?:yes,? )?i (?:consent|agree) to "
                            r"(?:(?:giv\w*|provid\w*) (?:my |the )?information and (?:the )?)?"
                            r"(?:the )?creat(?:ion|ing|e) (?:of )?(?:the |an? |my )?(?:candidate (?:home )?)?account"
                            r"(?: with my e-?mail(?: address)? and password)?\W*", re.I)
# The words of making an account: its boxes, its password's rules, its buttons. A line with any other word is about
# something else (a list of what's allowed, never of what isn't: what's shared, sent, tested or agreed to needs a word
# that isn't here)
_ACCOUNT_WORDS = frozenset((
    "a account address agree already alphabetic an and apply at be been candidate character "
    "characters choose confirm consent contain create created creating creation digit digits e eight "
    "email enter finish for forgot give has have home i in include information is least letter "
    "letters long lowercase mail minimum must my name needs new now number numbers numeric of one "
    "page password please re required requirements sign special symbol the this to up uppercase user "
    "username verify welcome when with you your yes").split())
# A Create Account page's other lines that say nothing of what's agreed to, each whole: the steps bar, the way back
_STEP_NAMES = r"(?:create account/sign in|my information|my experience|application questions|voluntary disclosures|"\
              r"self[- ]identify|review)"
_ACCOUNT_PAGE = re.compile(rf"\W*(?:(?:(?:current |completed )?step \d+ of \d+\s*)?{_STEP_NAMES}|"
                           r"(?:current |completed )?step \d+ of \d+|back to job posting|skip to main content|english|"
                           r"search for jobs|application progress)\W*", re.I)
# Words of agreeing, sharing or being reached: a header's or foot's line with any of them is read like the rest
_AGREES_OR_SHARES = re.compile(
    r"\b(?:agree\w*|consent\w*|accept\w*|acknowledg\w*|certif\w*|authori[sz]\w*|shar(?:e[sd]?|ing)|sell\w*|"
    r"disclos\w*|provid\w*|partners?|affiliat\w*|third.part\w*|text(?:s|ed|ing)?|sms|calls?|receiv\w*|send\w*|"
    r"market\w*|test\w*|screen\w*|check(?:ed|s)?|arbitrat\w*|waiv\w*|terms|conditions|contact\w*|"
    r"pass(?:ed|es|ing)?|notif\w*|enrol\w*|recruiters?|agenc\w*|your (?:details|data|information)|"
    r"by (?:creating|ticking|checking|clicking|signing|registering|submitting|selecting|continuing|pressing|using))\b",
    re.I)
# The robots' box's two sentences, and a foot's copyright line: short, and said to nobody
_FOR_ROBOTS = re.compile(r"(?:enter website\.|this input is for robots only, do not enter if you're human\.|\s)+", re.I)
_COPYRIGHT = re.compile(r"(?:(?:copyright\s*)?\u00a9|copyright)?\s*(?:\d{4}(?:\s*[-\u2013]\s*\d{4})?)?[,\s]*"
                        r"(?:[^\s.,]+(?:[\s,]+|(?=\.)|$)){0,7}[.|\s]*(?:all rights reserved)?\W*", re.I)

# A careers site's own name, as its header says it ("Example Fab Careers")
_SITE_NAME = re.compile(r"(?:[A-Z0-9][\w&.'-]*\s+){1,4}(?:Careers?|Jobs)")


def _only_links(line: str, links: Collection[str]) -> bool:
    """Is a line nothing but whole links' or buttons' words, one after another (a menu drawn on one line), each short
    (a longer one is a sentence)?"""
    links, ends = [w for w in links if len(w.split()) <= 6], {0}
    for at in range(len(line)):
        if at in ends:
            ends |= {at + 1} if line[at].isspace() else {at + len(w) for w in links if w and line.startswith(w, at)}
    return len(line) in ends


def says_nothing_agreed(words: str) -> bool:
    """English letters only, and no word of agreeing or sharing?"""
    return not _AGREES_OR_SHARES.search(words) and all(c.isascii() for c in words if c.isalpha())


def undrawn_says(words: str) -> bool:
    """Do a form's undrawn words (a closed hover tip) speak of agreeing, sharing or being reached, or say a sentence
    this can't tell of (no word of making an account in it: another language's)?"""
    return bool(_AGREES_OR_SHARES.search(words)) or any(
        len(mine := re.findall(r"[^\W\d_]+", s.lower())) >= 4 and not _ACCOUNT_WORDS & set(mine)
        for s in _sentences(words))


def without_chrome(words: str, parts: Collection[str], title: Collection[str], links: Collection[str]) -> str:
    """A page's words less the only lines of it that may be left out of only_the_account: of a header or foot (`parts`),
    a line of links' or buttons' whole words (`links`), the site's name, "Follow Us" or a copyright line; of the
    job's `title` heading, each line; and the robots' box's sentences. None with a word of agreeing or sharing."""
    whole = {link.strip() for link in links}

    def passed(line: str, heading: bool) -> bool:
        return says_nothing_agreed(line.replace("\u00a9", "")) and bool(
            heading or _only_links(line, whole) or line.lower() == "follow us"
            or re.search(r"\u00a9|copyright|all rights reserved", line, re.I) and _COPYRIGHT.fullmatch(line)
            or _SITE_NAME.fullmatch(line))

    for part in sorted({*parts, *title}, key=len, reverse=True):
        if words.count(part) == 1:
            kept = [line for line in part.splitlines() if line.strip() and not passed(line.strip(), part in title)]
            words = words.replace(part, "\n" + "\n".join(kept) + "\n")
    return "\n".join(line for line in words.splitlines() if not _FOR_ROBOTS.fullmatch(line.strip()))


def only_the_account(lines: Collection[str]) -> bool:
    """Is every line of a page about making the account, and one of them says "account"?"""
    found = False
    for s in _sentences("\n".join(lines)):
        mine = set(re.findall(r"[^\W\d_]+", s.lower()))
        found = found or "account" in mine
        if not (mine <= _ACCOUNT_WORDS or _ACCOUNT_PAGE.fullmatch(s)):
            return False
    return found


def _making_it_signs_up(above: str) -> str:
    """The words above an account box that say making the account signs the person up for what the desk never agrees
    to (job alerts, a talent community, a newsletter): what follows "By creating this account ..." down to the box, its
    lines and list items as one, or a line that signs up, right over "Create your account to ...". "" where none."""
    found = _BY_MAKING_IT.search(above)
    if found is not None:
        said = " ".join(above[found.start():].split())[:ABOUT_WHOLE]
        if _never_for_them(said, only=_MADE_SIGNS_UP):
            return said
    lines = [line.strip() for line in above.splitlines() if line.strip()]
    for before, line in zip(lines, lines[1:]):
        if _MAKE_ONE_TO.match(line) and _never_for_them(before, only=_MADE_SIGNS_UP):
            return before
    return ""


def box_agrees(text: str, fields: Collection[dict[str, Any]], box: dict[str, Any], apart: Collection[str] = (),
               at_will: bool = False) -> str:
    """What ticking a box, or picking its agreement, would agree to that the desk never agrees to for the person: a
    sentence of the page (a waiver first), or "" where none does. The words above the box are read as they would be with
    it ticked, whatever kind of box it is: a sentence the page only has with the box ticked, or one it has either way
    that the box's words answer to (they speak of the terms or what is above, or say only that they agree, and the
    sentence is above the box; or the sentence says that the box is what agrees). A box that answers to the terms is
    also read for what they say in the employer's voice (_terms_say): above it, between its heading and it, below it
    where it says so or they come right after, and in the frames, shadow roots, read-only boxes, folded sections and
    unopened windows (`apart`), which can't be placed on the page. A right given up counts past the boxes between.
    `at_will`: as applying_agrees's."""
    if at_will:
        text, apart = _less_harmless(text, apart)
    at = _box_at(text, box)
    if _ACCOUNT_BOX.search(clean_label(box.get("label") or "")) and (said := _making_it_signs_up(text[:at])):
        return said[:ABOUT_WHOLE]
    others = [f for f in fields if isinstance(f, dict) and f.get("id") != box.get("id")]
    ticked = {**box, "kind": "checkbox", "value": True}
    on = list(_agreements(text, [*others, ticked], signed_to=at))
    off = set(_agreements(text, [*others, {**ticked, "value": False}]))
    label = clean_label(box.get("label") or "")
    chosen = box.get("value") if isinstance(box.get("value"), (str, list)) else ""
    refers = bool(_TO_IT.search(f"{label} {chosen}") or _SAYS_ONLY_YES.fullmatch(label)
                  or ACCOUNT_ITSELF.fullmatch(label)  # (the page says what making the account takes in)
                  or re.search(r"\bnotice\b|\bprivacy\b", label, re.I) and _AGREES.search(label))
    before = _boxes_before(text, at, others)
    takes_all = bool(re.search(r"\b(?:above|foregoing|preceding|terms)\b", label, re.I)
                     or _SAYS_ONLY_YES.fullmatch(label))

    def its_own(s: str) -> bool:
        """Not a sentence of the box above it: one that says its own box agrees, or speaks in the person's name, with a
        box between it and this one."""
        where = text.find(s[:CUT_MATCHES])
        return takes_all or not -1 < where < before or not (_BY_THE_BOX.search(s) or _IN_THEIR_NAME.search(s))

    covered = [s for s in on if its_own(s) and (s not in off or refers and -1 < text.find(s[:CUT_MATCHES]) <= at)]
    # (a sentence that says ticking the box is what agrees: the box's own words needn't answer to it, and the look
    # reads it as that box's answer to give)
    # (never another box's own question, "By clicking the 'I agree' button below, you are consenting to Texting")
    # (nor its own words, which its choice is judged by; a name it was given from the words above it is those words)
    named = [] if box.get("named_by") == "above" else [label]
    own = [*_questions_words(others), *named, *(str(o) for o in box.get("options") or [])]
    covered += [s for line in text[:at].splitlines() for s in _SENTENCE.split(line.strip())
                if _BY_THE_BOX.search(s) and _never_for_them(s, only=_AGREEMENT_KINDS | {EMAILS})
                and not _is_a_questions(s, own) and its_own(s)]
    if refers:
        # (below it: where the box says so, or right after it, down to the next box)
        start = text.find("\n", at) + 1 or len(text)
        end = min([i for f in others if f.get("kind") in _TICKS
                   and len(w := _name_there(text, f)) > 8
                   and (i := text.find(f"\n{w}", start - 1)) >= 0] or [len(text)])
        below = text[start:end]
        if not re.search(r"\bbelow\b|\bfollowing\b", label, re.I):
            below = "\n".join(below.splitlines()[:BELOW_LINES])
            covered += [s for s in _terms_say(below, own, rights=True) if _gives_up(s)]
            below = _THE_BUTTONS.split(below, maxsplit=1)[0]  # (a footer's sign-up is no term of the box)
        # (from the last box of any kind above: what stands over that one is its own)
        near = _boxes_before(text, at, others, (*_TICKS, "text", "textarea", "file"))
        covered += _terms_say(f"{text[near:at]}\n{below}", own)
        # (a name to type, or an optional tick, between a clause and the box that accepts the terms changes nothing)
        # (nor does a posting's text above the form: "will represent the company in arbitration", "a tuition waiver")
        covered += [s for s in _terms_say(text[0 if takes_all else before:at], own, rights=True)
                    if _gives_up(s)]
        mine = clean_label(label)[:CUT_MATCHES]
        beside = "\n".join(part for part in apart if not isinstance(part, Unopened) and (not mine or mine not in part))
        covered += [*_terms_say(beside, own), *_terms_say(beside, own, rights=True)]
        # (a whole policy as often as the terms of the box, "when you join a Talent Community": what it says in the
        # person's name, and a right given up however it is put)
        unopened = "\n".join(part for part in apart if isinstance(part, Unopened))
        covered += [s for s in [*_terms_say(unopened, own), *_terms_say(unopened, own, rights=True)]
                    if _gives_up(s)]
    if at_will:
        covered = _but_at_will(covered, text, _questions_words(others), apart)
    return _the_first_that_counts(covered)[:ABOUT_WHOLE]


def words_above(text: str, box: dict[str, Any], most: int, apart: Collection[str] = ()) -> str:
    """A page's words down to a box, the `most` characters nearest it first and the rest after: what's kept with an
    agreement keeps its first words whole and, past them, those around a waiver's (pipeline.Run.keep_agreed)."""
    above = text[:_box_at(text, box) + CUT_MATCHES]
    return "\n".join([above[-most:], *apart, above[:-most]])


def from_the_box_before(text: str, box: dict[str, Any], others: Collection[dict[str, Any]]) -> str:
    """A page's words from the last other box above this one: what stands above that one is that box's."""
    return text[_boxes_before(text, _box_at(text, box), [f for f in others if f.get("id") != box.get("id")]):]


_HOW_TO = re.compile(r"\W*(?:please (?:read|review|indicate)|fields marked|required fields)\b", re.I)


def only_at_will_above(text: str, box: dict[str, Any], others: Collection[dict[str, Any]],
                       apart: Collection[str] = ()) -> bool:
    """Is a plain at-will statement all that stands above a box that says only that it agrees, from the box before it
    down: that, headings (a few words with no full stop) and how to fill the form in; and nothing of the person's beside
    it on the page (at_will_alone)?"""
    at = _box_at(text, box)
    above = text[_boxes_before(text, at, [f for f in others if f.get("id") != box.get("id")],
                               (*_TICKS, "text", "textarea", "file")):at]
    rest = [s for s in _sentences(without_at_will(above)) if re.search(r"\w", s)]
    own = _questions_words([f for f in others if f.get("id") != box.get("id")])
    return says_at_will(above) and at_will_alone(text, own, apart) and all(
        _HOW_TO.match(s) or len(s.split()) < A_CLAUSE and not s.rstrip().endswith((".", ";", "!", "?")) for s in rest)


def waiver_above(text: str, box: dict[str, Any], others: Collection[dict[str, Any]] = ()) -> str:
    """The sentence nearest above a box that waives a right (never.py's), however it is put, or "": for the card of a
    box the desk leaves to the person, so that the person reads it, not only the words just above the box. Never one
    above another box (`others`): that box's."""
    at = _box_at(text, box)
    before = _boxes_before(text, at, [f for f in others if f.get("id") != box.get("id")])
    for line in reversed(text[before:at].splitlines()):
        for said in reversed(_SENTENCE.split(line.strip())):
            if said and not said.endswith("?") and _never_for_them(said, only=_RIGHTS):
                return said[:ABOUT_WHOLE]
    return ""


# ---------------------------------------------- an agreement signed by name, or taken by going on, and never the desk's
# A name typed under an agreement to arbitrate, or that gives up a jury trial, signs it as a tick agrees to it
# (Michaels' "Mutual Arbitration Agreement - Applicant", its Today's Date and Your Name typed and its Continue pressed:
# live, Dec 25 2026). Read with the reader above, as the page would be once signed; never another list of its words.
# Where it can't be told, the box is held: a stop costs the person one look, a signature may cost them a right.
_NAME = re.compile(r"\bnames?\b", re.I)
# (a name that is no signature of the person's: another person's or thing's, or one they only go by)
_NOT_THEIR_NAME = re.compile(
    r"\b(?:compan(?:y|ies)|employers?|schools?|colleges?|universit\w*|institutions?|organi[sz]ations?|business(?:es)?|"
    r"agenc(?:y|ies)|bank|user|account|log-?in|file|job(?! applicant)|positions?|street|city|state|county|course|"
    r"program|degree|major|preferred|nick|other|former|previous|maiden|suffix|prefix|friends?|parents?|guardians?|child\w*|"
    r"dependents?|recruiters?|supervisors?|managers?|references?|referr\w*|referees?|emergency|contact|spouse|"
    r"relatives?|relationship|doctor|physician|witness)\b|"
    r"\bname (?:an?|any|one|two|three|some|the (?!applicant|candidate|employee|undersigned))\b", re.I)
# (a note beside a name that says whose it is; the parts of a form of other people; a name said alone)
_ANOTHERS_NAME = re.compile(r"\b(?:compan(?:y|ies)|employer|school|college|universit\w*|references?|referr\w*|"
                            r"emergency|spouse|relatives?|supervisor|manager|friend|parent|guardian|child\w*|"
                            r"dependents?|witness|recruiter|doctor)\b", re.I)
_OTHER_PEOPLE = re.compile(r"\breferences?\b|\bemergency\b|\bkin\b|\bnotify\b|\bwitness|\bdependents?\b|"
                           r"\bbeneficiar|\bguardian", re.I)
_OF_AN_AGREEMENT = re.compile(r"\bagree|\barbitrat|\bclaims?\b|\bdisputes?\b|\backnowledg|\bwaive|\brelease|"
                              r"\bcertif|\bsign", re.I)
_BARE_NAME = re.compile(r"\W*(?:full )?name\W*", re.I)
_PART_OF_NAME = re.compile(r"\b(?:first|last|middle|given|family|sur)[- ]?names?\b|^\W*(?:first|last|middle)\W*$", re.I)
_WHOLE_NAME = re.compile(r"\b(?:first|last)\b[^a-z]*(?:middle|m\.?i\.?|and|last|first)?[^a-z]*\b(?:last|first)\b", re.I)
_A_DATE = re.compile(r"^(?:(?:enter|the|today s|todays|current|signature|signed|signing) )*date\b(?! (?:of birth|"
                     r"available|you|graduat))|\bdate signed\b|\bdate of signature\b|^(?:month|day|year)$", re.I)
_INITIALS = re.compile(r"^\W*(?:(?:your|my|(?:applicant|candidate|employee)(?:'?s)?|please) )*initials?\b(?! (?:"
                       r"interview|start|offer|hire|contact|salary|pay|training)\b)", re.I)
# (_SIGNATURE's, and the other names a box to sign goes by)
_SIGNS = re.compile(r"\be-?signature\b|\bby (?:signing|typing)\b|\besign\b|\bsignator(?:y|ies)\b|"
                    r"\bsignee\b|\bsigner\b|\bundersigned\b|"
                    r"\b(?:acknowledged|agreed|accepted|signed|executed|certified|attested)(?: (?:to|and \w+))? by\b|"
                    r"^\W*(?:applicant|candidate|employee|signed|acknowledged|agreed|accepted|acknowledge?ment)\W*$",
                    re.I)
# A box beside it that says the name is one of the person's details, on a form that asks for them
_A_DETAIL = re.compile(r"\be-?mail\b|\b(?:tele)?phone\b|\bmobile\b|\baddress\b|\bcity\b|\b(?:zip|postal)\b|"
                       r"\blinkedin\b|\bresume\b", re.I)
# A heading, or a link's or a document's name, that is such an agreement's; and one that is a job's title
_ITS_AGREEMENT = re.compile(r"\b(?:agreement|waiver|acknowledge?ment|consent|release|polic(?:y|ies)|program|plan|"
                            r"terms)\b|\barbitration\W*$", re.I)
_A_JOBS_TITLE = re.compile(r"\b(?:specialist|manager|coordinator|analyst|director|counsel|attorney|lawyer|paralegal|"
                           r"associate|assistant|administrator|clerk|officer|representative|adjuster|examiner|"
                           r"supervisor|advisor|consultant|arbitrator|mediator|intern)s?\b", re.I)
_TITLE_WORDS = 14  # words of a line that is a title or a link
# An agreement signed some day, not here ("new employees must sign an arbitration agreement when they start")
_LATER = re.compile(r"\bnew (?:employees|hires|team members)\b|\b(?:when|once|after|before) (?:you|they|employees) "
                    r"(?:start|begin|join|are hired)\b|\bfirst day\b|\b(?:upon|after|at) (?:hire|being hired)\b", re.I)
# Words that name a right and give none up: what binds the person already ("will not violate any non-compete", "must
# disclose any restrictive covenants"), what waives nothing, and a jury that convicts
_THE_ONES_THEY_HAVE = re.compile("|".join((
    rf"\bnothing\b[^.;]{{0,80}}?\bwaiv\w*{_TO_ITS_END}",
    rf"\bunless (?:you|i|the applicant) (?:\w+ )?waiv\w*{_TO_ITS_END}",
    r"\b(?:no|not|nor)\b[^.;]{0,60}?\bbe (?:considered )?a waiver\b",
    r"\b(?:convict\w*|verdict|found guilty)\b[^.;]{0,30}\bjury\b",
    r"\b(?:violat\w*|breach\w*|conflict\w*|disclos\w*|tell|inform|notify|report|list)\b[^.;]{0,60}?"
    r"\b(?:any|existing|other|prior|previous|former)\b(?! (?:and all|such)\b)[^.;]{0,30}?"
    rf"(?:{_RESTRICTS}|\brestrictive covenants?\b)(?![^.;]*\b(?:with (?:the company|us)|this agreement)\b)"
    + _TO_ITS_END,
    # (what an employer says it doesn't do to those who claim, and what a privacy notice says the data is used for)
    rf"\b(?:not|never|nor|prohibits?)\b[^.;]{{0,60}}\b(?:retaliat\w*|discriminat\w*) against\b{_TO_ITS_END}",
    r"\b(?:use|process|disclose|share|retain|keep|collect)\w* (?:your |the |this |any |such )?(?:\w+ ){0,2}"
    r"(?:information|data)\b(?![^.;]*\b(?:waiv|releas|agree))[^.;]*")), re.I)
# A non-compete, in a sentence, is one the person has already unless they agree to it there, or it's the employer's own
_A_RESTRICTION = rf"(?:{_RESTRICTS}|\brestrictive covenants?\b)"
_ANY_RESTRICTION = re.compile(_A_RESTRICTION, re.I)
_ITS_RESTRICTION = re.compile(
    rf"\b(?:agree\w*|consent\w*|accept\w*|promis\w*|bound by|comply|abide|subject to)\b[^.;]*{_A_RESTRICTION}|"
    rf"\b(?:this|our|the company['\u2019]s|the following)\b[^.;]{{0,40}}{_A_RESTRICTION}|"
    rf"{_A_RESTRICTION}[^.;]*\b(?:with (?:the company|us)|this agreement|shall|will|appl(?:y|ies)|survives?)\b", re.I)
# (a site's own terms, which its use agrees to, and a union's grievance steps)
_OF_THE_SITE = re.compile(r"\bterms of (?:use|service)\b|\b(?:this|our|the) (?:web ?)?site\b|"
                          r"(?<!\bcredit )\bunion\b|\bcollective bargaining\b", re.I)
# (a site's terms that its use agrees to, whatever the page then asks: no press nor name of the application's does)
_BY_ITS_USE = re.compile(r"\bby (?:using|accessing|visiting|browsing) (?:this|our|the) (?:web ?site|site|services?)\b|"
                         r"\bthe use of (?:these technologies|cookies)\b", re.I)
_TO_BE_SIGNED = re.compile(r"\bthis (?:[\w-]+ ){0,4}agreement\b|\bsign(?:ing|ature)? below\b|"
                           r"\bby (?:my |your )?(?:signing|signature|typing)\b|\btyp(?:e|ing) (?:my|your)\b", re.I)
# What binds the parties in words that name no one agreeing ("Neither party may bring a class action", "the sole means
# of resolving claims", "I have received and read the Company's Mutual Arbitration Agreement")
_BETWEEN_THEM = re.compile(r"\b(?:neither|each|either|both|the) part(?:y|ies)\b|\b(?:sole|exclusive\w*|only) "
                           r"(?:means|way|method|remedy|forum)\b|\bthis (?:[\w-]+ ){0,3}agreement\b|"
                           r"\b(?:i|you|the applicant) (?:will not|shall not|may not|hold|covenant|promise|choose|"
                           r"may bring)\b|\bhereby\b|\bmandatory\b|"
                           r"\b(?:my|your|the) rights? to\b|\b(?:i|you) have (?:\w+,? ){0,4}?"
                           r"(?:read|received|understood)\b", re.I)
_THE_PERSONS = re.compile(r"\b(?:i|me|my|you|your|applicants?|undersigned|part(?:y|ies))\b", re.I)
_THE_EMPLOYEES = re.compile(r"\b(?:employees|team members|associates|candidates|hires)\b", re.I)
# (an agreement to be signed, not here: "Candidates who receive an offer must sign our Mutual Arbitration Agreement")
_SIGNS_ONE = re.compile(r"\b(?:sign|signing|execut\w+|enter(?:ing)? into)\b(?: [\w,-]+){0,6}? (?:agreement|waiver)",
                        re.I)
_SIGNS_HERE = re.compile(r"\b(?:below|here|hereby)\b|\bby (?:my|your|signing|typing|entering)\b", re.I)
# A statement of its own, between one signature and the next
_STATES = re.compile(r"\b(?:agree|certif\w*|attest|affirm|declare|acknowledge|authori[sz]e|understand|consent|"
                     r"waive|release)\b", re.I)
# The rule turned round, over a box that signs: wordings of an agreement never end, but what an application's own
# statement says is of few kinds. What the person says or does there that binds them ("I agree", "I hereby release",
# "and authorize"), read up to the next such word, is of one of them, or the box is the person's
_GIVING_UP = (r"(?:waive|giv(?:e|en|ing) up|relinquish|absolve|exonerate|relieve|indemnify|surrender|"
              r"release(?!s? (?:(?:of|this|the|my|such|any|all|and|other|relevant|personal|medical|school|driving|test|"
              r"employment) )*(?:information|records?|results|transcripts?)\b))")
_BINDING = rf"(?:{_GIVING_UP}|agree|consent|accept|acknowledge|authori[sz]e|grant|permit|allow|release|discharge|" \
           r"forfeit|assign|assume|promise|covenant|undertake)"
_BINDS_THEM = re.compile(
    r"(?:(?<!\bif )(?<!\bwhen )(?<!\bonce )(?<!\bunless )(?<!\bwhether )"
    r"\b(?:i|you|(?:the )?(?:applicants?|candidates?|undersigned)|(?:the |both )parties)\b"
    r"(?:,? (?!(?:not|can|may|will|must|should|could|would|to|if|do|don['\u2019]t|no|such|any|an?|the|my|your|that|"
    r"of)\b)[\w()]+){0,4}?,? |"
    rf"\b(?:and|hereby|also|further) (?:i |you )?(?:(?:hereby|also|further) )?)\b({_BINDING}s?)\b|"
    r"\bi ((?:will|shall) not)\b(?! be\b)", re.I)
_KNOWN_KINDS = re.compile("|".join((
    # its answers are true, and false ones may cost the job
    r"\b(?:true|truthful\w*|accura\w+|correct|(?:and|is|are|or) complete|complete (?:and|or)|best of "
    r"my knowledge|fals\w+|untru\w+|mislead\w*|misrepresent\w*|misstate\w*|omi(?:t|ssion)\w*|inaccura\w*|incomplete)\b",
    # employment at will, and an application that is no contract, promise or offer of a job
    r"\bat[- ]will\b|\b(?:in)?definite (?:period|duration|term)|\bterminat\w*\b[^.]*\b(?:any time|with or without)\b|"
    r"\b(?:not?|nor|none|neither|nothing)\b[^.]*\b(?:contract|guarantee\w*|promises?|representations?|offer)\b",
    # a check of the person, by whatever name, and what their schools and past employers say for one
    r"\b(?:background|references?|drugs?|alcohol|credit|criminal|medical|motor vehicle|driving) (?:\w+ ){0,3}?"
    r"(?:checks?|tests?|testing|screen\w*|exam\w*|clearance|investigations?|records?|reports?|history)\b|"
    r"\binvestigat\w*|\binquir(?:y|ies)\b|\bconsumer reports?\b|\bverif(?:y|ication|ying)\b|\bproof of\b|"
    r"^(?:authori[sz]|consent|permit|allow|grant)\w*\b[^.]*\b(?:contact\w*|furnish\w*|provid\w*|give|giving|"
    r"releas\w*|disclos\w*|obtain\w*|answer\w*|suppl(?:y|ying))\b[^.]*\b(?:information|records?|references?|employers?|"
    r"schools?|transcripts?|results)\b|^authori[sz]\w*\b[^.]*\b(?:answer|respond|contact)\b|"
    r"^release|\b(?:contact|call)\w* (?:\w+ ){0,4}?(?:references?|employers?|schools?)\b",
    # equal opportunity, a notice (a privacy policy, a site's terms of use), and what the application is used for (and
    # a site's cookie banner, which its own button answers)
    r"\bequal (?:employment )?opportunit|\bdiscriminat|\bprivacy\b|\bterms of (?:use|service)\b|"
    r"\b(?:this|the|your|our|following|above) (?:\w+ ){0,3}(?:notices?|disclosures?)\b|"
    r"\binformation\b[^.]*\b(?:in|on|with) (?:this|my|the) application\b|"
    r"\b(?:this|my|the) application\b[^.]*\b(?:active|days|months|considered|on file)\b|\breapply\b|"
    r"\bai\b|\bartificial intelligence\b|\bcookies?\b",
    # an electronic signature counts as one written by hand
    r"\belectronic(?:ally)?\b|\be-?sign|\bsignature\b[^.]*\b(?:same|equivalent|valid|legal\w*|written)\b",
    # the employer's rules and hours kept, its questions told the truth, and the statements above, each read by itself
    r"\b(?:comply|abide|conform|follow|observe|adhere)\w*\b[^.]*\b(?:rules|regulations|polic(?:y|ies)|procedures|"
    r"standards|handbook)\b|(?<!\bnot )\bto (?:tell|inform|notify|advise)\b|"
    r"\bovertime\b|\bshift work\b|\bi have (?:\w+ )?read\b|\b(?:above|foregoing|preceding)\b|"
    r"\b(?:these|this|the) (?:statements?|instructions?|conditions)\b")), re.I)
_IF_THEY_DO = re.compile(r"\b(?:if|when|once|where) (?:i|you)\b[^,.;]*,", re.I)
# (words that speak of what was said before them: read with their whole sentence)
_SAID_BEFORE = re.compile(r"\b(?:such|the same)\b|\b(?:this|these|it|them|so)\W*$", re.I)
# (and what no harmless word beside it excuses: someone who answers to the person for nothing, a court taken away)
_NOBODY_LIABLE = re.compile(r"(?=.*\b(?:i|me|my|you|your)\b).*(?:\bliab(?:le|ility)\b|"
                            r"\b(?:not|nor|never|instead of|rather than|outside(?: of)?)\b[^.;]{0,30}\bcourt\b"
                            r"(?! (?:records?|orders?|appearances?)))", re.I)
_GIVES_IT_UP = re.compile(rf"{_GIVING_UP}s?\b", re.I)
_CLAUSE_SAYS = 3  # words of a clause that says something past its "agree"
# A part of the form that asks for the person's details, whatever agreement stood above it
_ITS_APPLICATION = re.compile(r"\bapply (?:for|to|now)\b|\b(?:your|submit an?) application\b|"
                              r"^\W*(?:job )?application(?: form)?\W*$", re.I)
_THEIR_DETAILS = re.compile(r"\b(?:personal|contact|your|applicant|candidate) (?:details|information|info)\b|"
                            rf"\babout you\b|{_ITS_APPLICATION.pattern}", re.I)
# Going on from the page is what agrees ("By continuing", "By clicking Next", "Select Continue to accept these terms"),
# where sending the application isn't said
_GOES_ON_BY = re.compile(r"\b(?:continu(?:es?|ed (?:participation|progress)|ing(?! waivers?\b))|"
                         r"proceed\w*|completing (?:this|the) (?:step|page|section|form)|advancing (?:to|past|with)|"
                         r"(?:mov(?:e|ing)|go(?:ing)?) (?:forward|on|to the next)|"
                         r"click\w*|press\w*|hit\w*|tap\w*|select(?:ing)?|us(?:e|ing))\b", re.I)
_BY_USING = re.compile(r"\bus(?:e|ing)\b", re.I)
_TAKES_IT = re.compile(r"\b(?:agree(?:s|d|ing)?|accept\w*|acknowledg\w*|consent\w*|bound|your agreement to|waiv\w*|"
                       r"sign(?:s|ing|ed)?(?! (?:up|in|out)\b))\b", re.I)
_A_POLICY = re.compile(r"\b(?:privacy|cookies?) (?:policy|notice|statement)\b", re.I)
_MORE_THAN_IT = re.compile(r"\bagreements?\b|\bterms\b|\babove\b|\bdocuments?\b|\bpolicies\b|"
                           r"\barbitrat|\bwaiv", re.I)
_A_BOX = re.compile(r"\b(?:check)?box(?:es)?\b", re.I)
_ITS_NAME = re.compile(r"\b(submit|apply|start|begin|send|next|continue|finish|complete|finali[sz]e|confirm|"
                       r"done)\b", re.I)
_BY_SENDING = re.compile(r"\b(?:appl|submi|send)", re.I)
# (a sentence that says so with no one named: "Select Continue to accept these terms", "Continuing constitutes ...")
_ITS_TAKING = re.compile(r"\bto (?:accept|agree|acknowledge|consent|sign)\b|"
                         r"\b(?:constitutes?|means|indicates?|signif\w+|serves as)\b", re.I)
_ENTERS = re.compile(r"\W*(?:easy |quick )?(?:apply|start|begin)\b", re.I)
_BY_STARTING = re.compile(r"\bby (?:starting|beginning) (?:(?:an?|your|this|the) )?(?:job )?application\b", re.I)
_BY_A_NAME = re.compile(r"\b(?:sign\w*|typing|type|name|initial\w*)\b", re.I)


def _asked(words: str) -> bool:
    """Is a sentence a question of the form's ("Are you subject to a non-compete agreement?*")? It signs nothing."""
    return words.rstrip(" *").endswith("?")


def _gives_a_right(words: str) -> bool:
    """Do these words name a right given up (_RIGHTS), once what they deny, or say of what binds the person already, is
    left out?"""
    plain = words
    for apart in (_NOT_AGREEING, _NO_WAIVER, _OF_THE_PLACE, _THE_ONES_THEY_HAVE):
        plain = apart.sub(" ", plain)
    if words.rstrip().endswith(".") and not _ITS_RESTRICTION.search(plain):
        plain = _ANY_RESTRICTION.sub(" ", plain)
    return bool(_never_for_them(plain, only=_RIGHTS)) and not _asked(words) and not _BY_ITS_USE.search(words)


def _speaks_of_a_right(words: str) -> bool:
    """Does a line of a page name a right given up at all, in any words: one that isn't of the work, of a site's terms
    or a union's, of an agreement signed some other day, nor a job's title?"""
    return bool(_gives_a_right(words)
                and not any(other.search(words) for other in (_OF_THE_WORK, _OF_THE_SITE, _LATER))
                and not (not words.rstrip().endswith(".") and len(words.split()) <= _TITLE_WORDS
                         and _A_JOBS_TITLE.search(words) and not re.search(r"\b(?:agreement|waiver)\b", words, re.I)))


def _binds_them(words: str) -> bool:
    """Does a sentence bind the person here and now to what gives a right up: in their name, or between the parties?
    Never one of what applying agrees to by itself (the look over the review page reads that one), of what employees do,
    or of an agreement that is signed with an offer."""
    doing = _BY_DOING.search(words)
    if not _speaks_of_a_right(words) or doing and _BY_SENDING.search(doing[0]) \
            or _THE_EMPLOYEES.search(words) and not _THE_PERSONS.search(words):
        return False
    if _IN_THEIR_NAME.search(words):
        return True
    return bool(not (_SIGNS_ONE.search(words) and not _SIGNS_HERE.search(words))
                and any(binds.search(words) for binds in (_BINDS, _WILL_BE_DECIDED, _BETWEEN_THEM)))


def _binds_to_more(words: str, given_up: bool = False) -> bool:
    """Does a sentence over a signature bind the person to anything but what an application's own statement does
    (_KNOWN_KINDS)? Each thing it has them agree to, release or authorize is read by itself. `given_up`: only where it
    has them give something up (a waiver, a release of claims, nobody liable to them)."""
    plain = _IF_THEY_DO.sub(" ", _NOT_AGREEING.sub(" ", words))
    if _asked(words) or _BY_ITS_USE.search(words):
        return False
    if _NOBODY_LIABLE.match(plain):
        return True
    binds = [m.start(m.lastindex or 0) for m in _BINDS_THEM.finditer(plain)]
    if binds and _gives_a_right(words):
        return True
    for start, end in zip(binds, [*binds[1:], len(plain)]):
        clause = plain[start:end]
        if _GIVES_IT_UP.match(clause):  # (whatever stands beside it: information alone is released for a check)
            return True
        if not given_up and len(clause.split()) > _CLAUSE_SAYS and not _KNOWN_KINDS.search(clause) \
                and not (_SAID_BEFORE.search(clause) and _KNOWN_KINDS.search(plain)):
            return True
    return False


def _lines_of_a_right(text: str, own: Collection[str]) -> Iterator[str]:
    """The sentences and lines of a page's words that speak of a right given up (_speaks_of_a_right), but for a
    question's own words (`own`), a heading over a question about it ("Non-Compete Agreement", "Are you bound by
    one?"), and what a line about a union's contract says."""
    lines = [line for raw in text.splitlines() if (line := " ".join(raw.split())).strip(" *")]
    for n, line in enumerate(lines):
        if _OF_THE_SITE.search(line) and "union" in line.lower() and not _IN_THEIR_NAME.search(line):
            continue
        over_one = n + 1 < len(lines) and _asked(lines[n + 1])
        for said in _SENTENCE.split(line):
            if said and _speaks_of_a_right(said) and not _is_a_questions(said, own) \
                    and not (over_one and names_agreement(said)):
                yield said


def names_agreement(words: str) -> bool:
    """Is a heading the name of an agreement that gives up a right ("Mutual Arbitration Agreement - Applicant"), not a
    sentence that only speaks of one, nor a job's title ("Arbitration Program Specialist")?"""
    return not words.rstrip().endswith(".") and len(words.split()) <= _TITLE_WORDS and _speaks_of_one(words)


def _speaks_of_one(words: str) -> bool:
    """Do these words name such an agreement ("Please read the Mutual Arbitration Agreement and sign.")?"""
    return bool(_ITS_AGREEMENT.search(words) and _gives_a_right(words)
                and not any(other.search(words) for other in (_OF_THE_WORK, _OF_THE_SITE, _LATER))
                and not (_A_JOBS_TITLE.search(words) and not re.search(r"\b(?:agreement|waiver)\b", words, re.I)))


def _without_its_notes(label: str) -> str:
    """A name box's label without what it says of how the name is written ("Full Name (First, Middle, Last, Suffix)",
    "Full name as it appears on your state ID"), but for a note of whose it is ("Name (Employer)")."""
    plain = re.sub(r"\(([^()]*)\)", lambda m: m[0] if _ANOTHERS_NAME.search(m[1]) else " ", label)
    return re.sub(r"\W*\b(?:exactly )?(?:as (?:it |they )?(?:appears?|is|shown|listed|written|on)\b|including\b).*", "",
                  plain, flags=re.I) or label


def _of_other_people(section: str, label: str) -> bool:
    """Is a name's box in a part of the form that is of other people ("References", "Emergency Contact": not theirs to
    sign), or, for a bare "Name", another thing's ("Previous Employer")? Never in one that is an agreement's by its
    name ("Agreement Between Applicant and Employer"), nor one that is a job's title ("Family Liaison Coordinator")."""
    if _A_JOBS_TITLE.search(section) and not another_persons(section) and not _ITS_SUPERVISOR.fullmatch(norm(section)):
        return False
    return bool(anothers_section(section) and not _OF_AN_AGREEMENT.search(section)
                and (_of_people(section) or _BARE_NAME.fullmatch(label)))


def _of_people(section: str) -> bool:
    return bool(_OTHER_PEOPLE.search(section)) or another_persons(section)


def _sign_kind(f: dict[str, Any], stated: bool = False) -> str:
    """What typing in a box would be, by its label and its part of the form: "signature" (a signature, a name in a part
    that is a certification or an agreement), "initials", "name", "part" (a first or last name), "date", "detail"
    (an email, a phone, an address), or "" for none: another person's name too, unless a statement of the person's
    stands between it and the box before (`stated`)."""
    kind = f.get("kind")
    label, section = clean_label(f.get("label") or "").replace("\u2019", "'"), clean_label(f.get("section") or "")
    plain, typed = _without_its_notes(label), kind in ("text", "textarea")
    signs = typed and (_SIGNATURE.search(label) or _SIGNS.search(label) or _TO_SIGN.fullmatch(label))
    if kind in ("email", "tel", "file") or kind not in _TICKS and not signs and _A_DETAIL.search(plain):
        return "detail"
    if f.get("aside") or f.get("disabled") or kind in {*_TICKS, "password"}:
        return ""
    if _A_DATE.search(norm(label)) or f.get("date") and not label:
        return "date"
    if not typed:
        return ""
    if _INITIALS.search(label):
        return "initials"
    if signs:
        return "signature"
    if not stated and _of_other_people(section, label):
        return ""
    named = _NAME.search(plain) and not _NOT_THEIR_NAME.search(plain) and not _asked(label)
    if named and (_SIGNATURE.search(section) or _SIGNED_PART.search(section)):
        return "signature"
    if _PART_OF_NAME.search(plain) and not _WHOLE_NAME.search(label) and not _NOT_THEIR_NAME.search(plain):
        return "part"
    return "name" if named else ""


_SIGNING = ("signature", "initials", "name", "part")


def might_sign(fields: Collection[dict[str, Any]]) -> bool:
    """Is any of a page's boxes one a name, a signature or initials would sign? (Read before the page's words are.)"""
    return any(_sign_kind(f, stated=True) in _SIGNING for f in fields if isinstance(f, dict))


def signatures_in(fields: Collection[dict[str, Any]]) -> list[dict[str, Any]]:
    """The signatures, initials and whole names that a page's boxes hold already."""
    return [f for f in fields if _sign_kind(f) in ("signature", "initials", "name")
            and not is_empty_value(f.get("value"))]


def may_give_a_right(*words: str) -> bool:
    """Do any of a page's words name a right at all? (Read before anything else of them is.)"""
    return any(_never_for_them(w, only=_RIGHTS) for w in words)


def _starts(text: str, fields: list[dict[str, Any]]) -> list[int]:
    """Where each box stands in the page's words, in the page's own order: the first place its label stands at a line's
    start past the box before it (or, for one the form reader listed out of the page's order, the one line that is only
    its label), or -1 where it doesn't."""
    out, at = list[int](), 0
    for f in fields:
        label = _name_there(text, f)
        found = -1
        if label:
            found = text.find(f"\n{label}", max(0, at - 1)) + 1 or (0 if not at and text.startswith(label) else -1)
            if found < 0 and len(label) > 3:
                found = text.find(label, at)
            alone = [m.start(1) for m in re.finditer(rf"^[* ]*({re.escape(label)})[* ]*$", text, re.M)]
            if found < 0 and len(alone) == 1 and alone[0] not in out:
                out.append(alone[0])
                continue
        out.append(found)
        at = max(at, found + len(label) if found >= 0 else at)
    return out


def _to_its_button(text: str, at: int, buttons: Collection[str]) -> int:
    """Where the page's own button stands past `at` (a footer's words come after it), or the words' end."""
    named = {b for raw in buttons if (b := " ".join(str(raw).split())) and _THE_BUTTONS.match(b)}
    for line in re.finditer(r"^.*$", text[at:], re.M):
        if line.start() and " ".join(line[0].split()) in named:
            return at + line.start()
    return len(text)


def signs_away(text: str, fields: Collection[dict[str, Any]], apart: Collection[str] = (),
               headings: Collection[str] = (), buttons: Collection[str] = ()) -> dict[str, str]:
    """The boxes of a page that would sign, for the person, an agreement that gives up a right (_RIGHTS: arbitration, a
    jury trial, a waiver), by id, each with the line that says so. A list of what such an agreement may say never ends
    (two reviews of 0.4.89 each found as many wordings again), so the rule turns on the box:

    - a signature, initials, or a whole name that isn't one of a form's contact details: under any line that speaks of
      such a right (_speaks_of_a_right), whatever the headings and the label's notes say. Read from the last signature
      of an ordinary statement on, down past its block of boxes to the next box or the page's `buttons`. Once one is
      the person's, so is every signature, initials and name to sign after it on the page;
    - a first or last name, or a name beside an email, a phone or an address: only under words that bind the person
      here (_binds_them), or a heading that names the agreement. An application's own first page has a whole posting
      above such boxes;
    - the date beside either;
    - and over a signature, initials or a name with a date, the rule turned round: under any sentence that binds the
      person to more than an application's own statement does (_binds_to_more).

    A name in a part of the form that is of other people ("References") is none of these, unless words that bind the
    person, or speak of such a right, stand between it and the box before: the part may have ended with no heading the
    form reader gives.

    An agreement folded shut, or in a frame, counts by its words."""
    text = text.replace("\xa0", " ")  # (as the labels are read: "* First name", Edwards Vacuum's, live)
    boxes = [f for f in fields if isinstance(f, dict) and f.get("id") is not None and not f.get("aside")]
    if not might_sign(boxes):
        return {}
    at, out = _starts(text, boxes), dict[str, str]()
    # (a box to choose in is read by its own words alone: what stands around it is above the signature too)
    others = [{**f, "value": "", "around": "", "above": "", "section": ""} for f in boxes]
    own = _questions_words(others)
    titles = sorted((i, clean_label(str(raw))) for raw in headings
                    if (h := clean_label(str(raw))) and (i := text.find(h)) >= 0)

    def after(i: int) -> int:
        return at[i] + len(_name_there(text, boxes[i]))

    def between(i: int, k: int) -> str:
        return text[after(i):at[k]] if 0 <= at[i] < at[k] else ""

    def stated(n: int, part: str) -> bool:  # (past the heading of that part, and the box before)
        part = part.removeprefix("Another person: ")  # (the page's own words of it)
        begins = max([text.rfind(part, 0, max(at[n], 0)), 0, *(after(i) for i in range(n) if 0 <= at[i] < at[n])])
        words = text[begins:max(at[n], 0)]
        return any(_binds_them(s) or _binds_to_more(s) for s in _sentences(words)) \
            or any(True for _ in _lines_of_a_right(words, own))

    def more(words: str) -> list[str]:
        return [s for _, lines in _paragraphs(words) for s in _SENTENCE.split(" ".join(lines))
                if _binds_to_more(s) and not any(_is_a_questions(w, own) for w in (s, *lines))]

    kinds = [_sign_kind(f) or _sign_kind(f, stated=True) and _sign_kind(
        f, stated=stated(n, clean_label(str(f.get("section") or "")))) for n, f in enumerate(boxes)]
    signed_before = ""  # (what the first box of the page that is the person's signs)
    for n, (f, kind) in enumerate(zip(boxes, kinds)):
        if kind not in _SIGNING:
            continue
        here = at[n] if at[n] >= 0 else len(text)
        near = _boxes_beside(n, len(boxes), lambda i: bool(_STATES.search(between(i, i + 1))))
        dated, detail = (any(kinds[i] == of for i in near) for of in ("date", "detail"))
        contact = kind in ("name", "part") and not dated and (kind == "part" or detail)
        to_sign = dated or kind in ("signature", "initials")
        over = [h for i, h in titles if i < here]
        label = clean_label(str(f.get("label") or ""))
        if kind in ("name", "part") and over and _of_other_people(over[-1], label) \
                and (contact or _of_people(over[-1])) and not stated(n, over[-1]):
            continue
        if signed_before and not contact:
            out[str(f["id"])] = signed_before
            continue
        # its block: the names, dates and details that follow it, up to a statement that a later box answers (a contact
        # form's name by itself: a statement at the form's foot is under a page of other boxes, Edwards Vacuum's, live)
        last = n
        while not contact and last + 1 < len(boxes) \
                and kinds[last + 1] in ("name", "part", "date", "detail", "initials") and not (
                    kinds[last + 1] in _SIGNING and _STATES.search(between(last, last + 1))):
            last += 1
        nxt = next((i for i in range(last + 1, len(boxes)) if at[i] > here), None)
        answered = nxt is not None and (kinds[nxt] in _SIGNING or boxes[nxt].get("kind") in _TICKS)
        end = (after(last) if at[last] >= 0 else here) if answered else \
            at[nxt] if nxt is not None else _to_its_button(text, max(here, at[last]), buttons)
        part = clean_label(str(f.get("section") or ""))
        # (where it begins: past the last signature of an ordinary statement, with one of its own under it; a contact
        # form's past the last box that took what stood above it, a signature or a tick that agrees)
        start = next((after(i) for i in range(n - 1, -1, -1) if at[i] >= 0 and (
            kinds[i] in ("signature", "initials") and (contact or _STATES.search(text[after(i):here]))
            or contact and _takes_it(boxes[i]))), 0)
        if contact and detail:  # (an application's own first boxes: a posting's words above its heading are none of it)
            of = _THEIR_DETAILS if kind == "part" else _ITS_APPLICATION
            begins = max([start, *(text.rfind(h, 0, here) for h in [part, *over] if of.search(h))])
            # (but one that says typing the name agrees to it is of these boxes, wherever it stands)
            if not any(_BY_A_NAME.search(s) and _binds_them(s) for s in _sentences(text[start:begins])):
                start = begins
        words = text[min(start, here):max(here, end)]
        named = [t for t in [part, *reversed([h for i, h in titles if start <= i < here])]
                 if t and names_agreement(t) and not _over_a_question(text, t)]
        if contact:
            # (past the last heading over it, a posting's words: only what the person says or does there binds them)
            right_above = text[max([start, here - ABOUT_WHOLE, *(i for i, _ in titles if i < here)]):here]
            found = [s for s in _sentences(text[start:here]) if _binds_them(s) and not _is_a_questions(s, own)
                     and (_IN_THEIR_NAME.search(s) or s in right_above)]
        else:
            found = list(_lines_of_a_right(words, own))
            found += more(words) if to_sign else []
            if kind != "signature":  # (what applying agrees to by itself, over a name: the name signs none of it)
                found = [s for s in found if _BY_A_NAME.search(s) or not (
                    (m := _BY_DOING.search(s)) and _BY_SENDING.search(m[0]))]
        if not found and not named:
            # (in a frame, a read-only box or a part folded shut, which can't be placed on the page: over a contact
            # form, one that speaks of signing it)
            found = [s for p in apart if kind == "signature" or not isinstance(p, Unopened)
                     and (not contact or _TO_BE_SIGNED.search(p))
                     for s in _terms_say(p, own, rights=True) if _gives_a_right(s) and _gives_up(s)]
            found += [s for p in apart if to_sign and not isinstance(p, Unopened) for s in more(p)]
        if found or named:
            out[str(f["id"])] = said = (found or named)[0][:ABOUT_WHOLE]
            signed_before = signed_before or ("" if contact else said)
    for n, kind in enumerate(kinds):  # (the date of the box signed before it, else after it, past dates and details)
        beside = [next((i for i in way if kinds[i] not in ("date", "detail")), None)
                  for way in (range(n - 1, -1, -1), range(n + 1, len(boxes)))] if kind == "date" else []
        signed_with = next((i for i in beside if i is not None and kinds[i] in _SIGNING), None)
        if signed_with is not None and (signs := out.get(str(boxes[signed_with]["id"]))):
            out[str(boxes[n]["id"])] = signs
    return out


def _boxes_beside(n: int, many: int, apart: Callable[[int], bool]) -> range:
    """The boxes beside box `n` of a page's `many`, three each way at most, up to a statement of its own between two of
    them (`apart`: is there one between this box and the next?)."""
    first = last = n
    while first > max(0, n - 3) and not apart(first - 1):
        first -= 1
    while last < min(many - 1, n + 3) and not apart(last):
        last += 1
    return range(first, last + 1)


def takes_it_for_them(f: dict[str, Any], mine: Mapping[str, Put | None], theirs: Collection[str]) -> bool:
    """Does a box that agrees to the page's terms stand ticked, or its yes chosen, by the site and not by the person
    (`mine` and `theirs`: boxes()'s)?"""
    fid, value = str(f.get("id")), f.get("value")
    on = value is True or bool(value) and not _says_no(f) and (
        polarity(value) is True or bool(_AGREED.match(str(value).strip())))
    put = mine.get(fid)
    return on and _takes_it(f) and fid not in theirs and not (fid in mine and (put is None or put.own))


# (a tick that says no; one that says only that they agree, or that they agree to an agreement or to what's there)
_LEFT_OUT = re.compile(r"\b(?:not|don['\u2019]?t|never)\b(?: \w+){0,3}? (?:agree|accept|consent|bound|take part|"
                       r"participate|waive)\b|\b(?:decline|reject|refuse|disagree|opt(?:ing)?[- ]?out)\b", re.I)
_ONLY_AGREES = re.compile(r"\W*(?:(?:yes|please|do|you|i|we|hereby|have|read|reviewed|and|fully|understand|understood|"
                          r"agree|agreed|accept|accepted|consent|acknowledge|certify|sign|signed|to|continue|required)\b"
                          r"\W*)*", re.I)
_TO_THE_AGREEMENT = re.compile(r"\b(?:agreements?|terms|conditions|above|foregoing|preceding|statements?|documents?|"
                               r"polic(?:y|ies)|program|disputes?|claims?|liability|arbitrat\w*|waive\w*|releas\w*|jury)\b|"
                               r"\b(?:it|this|these|them|following|below)\W*$", re.I)


def _takes_it(f: dict[str, Any]) -> bool:
    """Is a box one to tick or choose in that takes the page's agreement: its words agree to that ("I have read and
    agree to the above", "Do you agree?"), not to something of their own ("I agree to be contacted by email") nor to be
    left out of it ("I do not agree to arbitration"), and the page asks for it, or it's answered? One that may be left
    empty takes nothing: going on past it is what agrees."""
    label = clean_label(str(f.get("label") or ""))
    said = " ".join([label, *(clean_label(str(w or "")) for w in (f.get("around"), *(f.get("options") or [])))])
    return f.get("kind") in _TICKS and bool(f.get("required") or f.get("value")) \
        and bool(_AGREES.search(said) or _TAKES_IT.search(said)) and not _never_for_them(said, only=_SIGN_UPS) \
        and not (f.get("kind") == "checkbox" and _LEFT_OUT.search(label)) \
        and bool(_ONLY_AGREES.fullmatch(label) or _TO_THE_AGREEMENT.search(_A_POLICY.sub(" ", label)))


_DRAWN_LINE = re.compile(r"^[^\n_.]{0,40}\b(?:signature|sign here|signed)\b[^\n_.]{0,20}(?=_{3})", re.I | re.M)


def unfilled_signature(lines: Collection[str], text: str, fields: Collection[dict[str, Any]],
                       apart: Collection[str] = (), headings: Collection[str] = (),
                       buttons: Collection[str] = ()) -> str:
    """What says that a signature the form reader gives no box for signs an agreement that gives up a right, or "": the
    desk can't fill one nor see that it's filled, so going on from the page is the person's. `lines`: the names of the
    page's editable texts, pads and web components' boxes (formjs.UNREAD_LINES_JS); and a line drawn in its words alone
    ("Signature: ______")."""
    lines = [*lines, *(m[0] for m in _DRAWN_LINE.finditer(text))]
    here = [{"id": f"unread {n}", "kind": "text", "label": line, "value": ""} for n, line in enumerate(lines)]
    if not might_sign(here):
        return ""
    found = signs_away(text, [*fields, *here], apart, headings, buttons)
    return next((found[f["id"]] for f in here if f["id"] in found and _sign_kind(f) in _SIGNING), "")


def _over_a_question(text: str, title: str) -> bool:
    """Is what comes right after a heading a question about it ("Non-Compete Agreement", "Are you bound by one?*")?"""
    under = text[text.find(title) + len(title):] if title in text else ""
    return _asked(next((line for line in under.splitlines() if line.strip(" *")), ""))


def goes_on_by(words: str, button: str) -> bool:
    """Does this speak of going on from the page by its `button`, or by none it names?"""
    named, said_on = ({w.lower() for w in _ITS_NAME.findall(s)} for s in (words, button))
    by_name = re.search(r"\b(?:click|press|hit|tap|select|us(?:e|ing)\b)", words, re.I)
    if _BY_STARTING.search(words) and _ENTERS.match(button):
        return True
    return bool(_GOES_ON_BY.search(words) and not (by_name and named and not named & said_on))


def going_on_said(text: str, button: str, gives: str) -> str:
    """The sentence of the page that says that going on by its `button` agrees ("By clicking the button below you agree
    to the terms above"), which a card quotes in place of what it agrees to (`gives`: going_on_agrees's); `gives`
    where it says so itself, or no sentence does."""
    if goes_on_by(gives, button):
        return gives
    return next((s for s in _sentences(text) if not _asked(s) and goes_on_by(_BY_USING.sub(" ", s), button)
                 and (_TAKES_IT.search(s) or _AGREEING.search(s)) and not _A_BOX.search(s)), gives)[:ABOUT_WHOLE]


def going_on_agrees(text: str, fields: Collection[dict[str, Any]], button: str, headings: Collection[str] = (),
                    apart: Collection[str] = (), sends: bool = False) -> str:
    """The sentence of a page that says going on from it, by its `button`, gives up a right for the person ("By
    continuing you waive your right to a jury trial"), or takes the agreement that the page holds, names, links to or
    has folded shut or in a frame (`apart`: "Select Continue to accept these terms"); else, with no box there that takes
    it, the heading that names such an agreement, or the sentence that binds the person to one, however the page puts
    what going on means. "" where there is none of it: never one that applying or submitting agrees to (the look over
    the review page reads that one), one that a box on the page is what agrees, nor a site's terms of use. `sends`: the
    button is the application's own Submit, "Apply" too, not a posting's."""
    if not may_give_a_right(text or "", *map(str, headings), *apart):
        return ""
    by_this = functools.partial(goes_on_by, button=button)
    empty = [{**f, "value": ""} for f in fields if isinstance(f, dict)]
    own = _questions_words(empty)
    # (the button's own words end no sentence: a box's "I accept the agreement", its Continue on the same line)
    text = "\n".join(rest if (rest := line.rstrip().removesuffix(button).rstrip()) != line.rstrip()
                     and _is_a_questions(rest, own) else line for line in text.splitlines())
    drawn = "\n".join(" ".join(line.split()) for line in text.splitlines())
    without = "\n".join(_BY_DOING.sub(lambda m: " " * len(m[0]) if by_this(m[0]) else m[0], line)
                        for line in drawn.splitlines())
    either = set(_agreements(without, empty)) if without != drawn else set()
    found = [s for s in _agreements(text, empty) if s not in either and _gives_a_right(s)
             and not _BY_THE_BOX.search(s)] if without != drawn else []
    if found:
        return found[0][:ABOUT_WHOLE]
    named = next((h for h in map(str, headings) if names_agreement(h) and not _over_a_question(text, h)), "")
    binds = next((s for s in _sentences(text) if _binds_them(s) and not _is_a_questions(s, own)
                  and not _BY_THE_BOX.search(s) and (by_this(s) or not _BY_DOING.search(s))), "")
    takes = [s for s in _sentences(text) if not _asked(s) and by_this(_BY_USING.sub(" ", s))
             and _TAKES_IT.search(_NOT_AGREEING.sub(" ", s)) and not _A_BOX.search(s) and not _BY_ITS_USE.search(s)
             and not ((m := _BY_DOING.search(s)) and _BY_SENDING.search(m[0])) and not _is_a_questions(s, own)
             and (_THE_PERSONS.search(s) or _ITS_TAKING.search(s))]
    if takes and not binds:
        there = named or next(_lines_of_a_right(text, own), "") or next(
            (s for p in apart for s in _terms_say(p, own, rights=True) if _gives_a_right(s) and _gives_up(s)), "")
        # (one only named isn't what a privacy policy's own words take: Randstad's "waiver" heading, live)
        takes = [s for s in takes if there and (not _A_POLICY.search(s) or _MORE_THAN_IT.search(_A_POLICY.sub(" ", s)))]
    if takes:
        # (the release or waiver itself, where the page's words hold it: above "by clicking below you are signing")
        right = next((s for s in _lines_of_a_right(text, own) if _THEY_RELEASE.search(s) and _gives_a_right(s)), "")
        return (right or takes[0])[:ABOUT_WHOLE]
    # (nor a posting's Apply: what stands beside it is the posting and its site's terms, Henderson's NEOGOV, saved)
    taken = any(_takes_it(f) for f in fields if isinstance(f, dict))
    return "" if taken or _ENTERS.match(button) and not sends else (binds or named)[:ABOUT_WHOLE]


_THEY_RELEASE = re.compile(r"\bhereby (?:release|discharge|waive)s?\b|"
                           r"\b(?:i|you|applicant|undersigned)\b[^.]{0,60}?\b(?:release|discharge|waive)s?\b", re.I)
# (the applicant speaks, never a posting of the work: "You waive late fees and resolve customer claims")
_THEY_SAY = re.compile(r"\b(?:i|undersigned|hereby|the applicant)\b|\byou (?:\w+ )?agree\b", re.I)
# (and what a posting over a one-page form says of the job's own agreement, taken with an offer, or of its work)
_WITH_AN_OFFER = re.compile(r"\bif (?:you(?:['\u2019]re| are) )?(?:offered|hired|selected)\b|"
                            r"\bby accepting (?:an|the|any|our) (?:\w+ )?offer\b|"
                            r"\bmust\b[^.]*\bcondition of (?:your |any )?(?:employment|hire)\b", re.I)
_OF_BOTH = re.compile(r"\b(?:i|my|your|undersigned|hereby|part(?:y|ies)|you and|agree\w*|arbitrat\w*|jury|court)\b",
                      re.I)


def _of_a_posting(words: str) -> bool:
    return bool(_WITH_AN_OFFER.search(words) and not re.search(r"\b(?:i|undersigned|hereby)\b", words, re.I)
                or not _OF_BOTH.search(words) and _binds_them(words))


# (words of a right given up that no question's own words excuse on a last page: _of_other_work)
_NEVER_REPEATED = re.compile(r"\barbitrat|\bjur(?:y|ies)\b|\bcourts?\b|\bwaiv|\breleas|\bliabilit|\bclaims?\b|"
                             r"\bdisputes?\b|\bclass (?:action|basis)\b|\bsue\b", re.I)
_THEY_TAKE = re.compile(r"\b(?:i|you)\b(?: \w+){0,3} (?:agree|accept|consent|acknowledge)\b", re.I)


def _of_other_work(words: str) -> bool:
    """Does a question's sentence only speak of a restriction the person may have elsewhere ("typically found in offer
    letters, non-compete or non-solicitation agreements": Capital One's), taking nothing and binding nobody?"""
    return bool(_ANY_RESTRICTION.search(words)) and not (
        _NEVER_REPEATED.search(words) or _TAKES_IT.search(words) or names_agreement(words) or _binds_them(words))


def sending_takes(text: str, fields: Collection[dict[str, Any]], button: str, headings: Collection[str] = (),
                  apart: Collection[str] = (), asked: Collection[str] = (), work: Collection[str] = ()) -> str:
    """What stands on the page that sends the application, by its `button`, that sending it may agree to for the person:
    an agreement as for any step's button (going_on_agrees), or a waiver or a release of claims in their name; "" for
    none, or with a box there that takes it. Not a whole sentence that repeats the profile's own past `work`, or one of
    the questions `asked` before this page that is about other work (_of_other_work), where no sentence of the page
    takes anything for the person. Nothing else of an earlier page counts, not even an agreement the person took there:
    which one a tick took can't be told for sure."""
    done = {norm(s) for words in work for said in (words, " ".join(words.split())) for s in _sentences(said)} - {""}
    of_other = {norm(s) for words in asked for s in _sentences(" ".join(words.split())) if _of_other_work(s)}

    def of_theirs(words: str) -> bool:
        before, _, after = words.partition(": ")
        return norm(words) in done or norm(after) in done and not (
            _TAKES_IT.search(before) or _GIVES_IT_UP.search(before) or _THEY_SAY.search(before)
            or _gives_a_right(before))

    # (an answer shown, "Yes, I have read and consent to the terms and conditions", was given on its own page)
    taking = any(_TAKES_IT.search(_NOT_AGREEING.sub(" ", s)) and not _asked(s) and not of_theirs(s)
                 and not re.match(r"\W*yes, i\b", s, re.I)
                 and (_ITS_TAKING.search(s) or _BINDS_THEM.search(s) or _THEY_TAKE.search(s)) for s in _sentences(text))

    def repeats(words: str) -> bool:
        return not taking and (of_theirs(words) or norm(words) in of_other)

    theirs = "\n".join(" ".join(s for s in _SENTENCE.split(line) if not _of_a_posting(s) and not repeats(s))
                       for line in text.splitlines())
    if found := going_on_agrees(theirs, fields, button, headings, apart, sends=True):
        return found
    if any(_takes_it(f) for f in fields if isinstance(f, dict)):
        return ""
    own = _questions_words([{**f, "value": ""} for f in fields if isinstance(f, dict)])
    return next((s for _, lines in _paragraphs(theirs) for s in _SENTENCE.split(" ".join(lines))
                 if _THEY_SAY.search(s) and _binds_to_more(s, given_up=True) and not _BY_THE_BOX.search(s)
                 and not any(_is_a_questions(w, own) for w in (s, *lines))), "")[:ABOUT_WHOLE]


# ----------------------------------------------------------------- whose application it is, and the resume it asks for
_CERTIFY = re.compile(r"\b(?:certif(?:y|ies|ying|ication)|attest\w*|affirm\w*|declar(?:e|es|ing|ation)|swear)\b",
                      re.I)
_SENDING = re.compile(r"\b(?:submi(?:t\w*|ssion)|sign(?:ing|ed|ature)?|click\w*|press\w*|select\w*|sending|below)\b",
                      re.I)
_AGREES_AND = re.compile(r"\b(?:i |we )?(?:accept|agree|certify|attest|acknowledge|consent)\b", re.I)


def sending_certifies(text: str, button: str, fields: Collection[dict[str, Any]] = ()) -> str:
    """What says that sending the application from this page certifies its answers for the person: its button ("Accept
    and Submit"), or a sentence of the page about sending it that isn't a question's own words; "" where none does."""
    if _AGREES_AND.search(button):
        return button
    theirs = _questions_words(fields)
    for line in (text or "").splitlines():
        for said in _SENTENCE.split(line.strip()):
            if _CERTIFY.search(said) and _SENDING.search(said) and not _is_a_questions(said, theirs):
                return said if len(said) <= WHY_SAID else said[:WHY_SAID - 1].rstrip() + "\u2026"
    return ""


# A file listed on a page, and what may stand on its line beside its name, as the sites the desk applies on write it:
# when it went up, its size, its kind and the buttons it has ("Delete document resume.pdf Opens a dialog")
_LISTED_FILE = re.compile(r"(?<![\w/.@-])([\w(][\w ()&',.+\u2026-]{0,90}?\.(?:pdf|docx?|rtf|odt|pages))(?![\w/])", re.I)
_BESIDE_FILE = re.compile(
    r"\b(?:(?:successfully |file |is )*uploaded(?: successfully)?|last modified|opens a dialog|required|"
    r"(?:download|edit|delete|remove|replace|view|preview|change)(?: (?:document|file|resume))?|"
    r"documents?|files?|attach(?:ed|ments?)|names?|my|your|r[e\u00e9]sum[e\u00e9]s?|cv|cover letter|on|"
    r"[ap]m|[kmg]?b|bytes|jan\w*|feb\w*|mar\w*|apr\w*|may|june?|july?|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\b"
    r"|[^a-z\u00c0-\u024f]+", re.I)


# What a site says beside a file. That nothing is wrong with it ("No virus found", "0 errors", "Virus scan passed"),
# taken out first, so that its "virus" and "errors" are no refusal's
_NOTHING_WRONG = re.compile(
    # (never the end of a size: "18.0 KB - Failed", "2.0 MB upload failed")
    r"(?:\b(?:no|zero|without(?: any)?|free of)|(?<![\d.,])\b0) (?!(?:[kmg]?b|bytes)\b)(?:[a-z][a-z-]* ){0,2}?"
    r"(?:error|virus|threat|problem|issue|malware|infect|fail|reject)\w*"
    r"(?: (?:was |were )?(?:found|detected|reported))?(?![\w'\u2019])|"
    r"\b(?:virus|error)[- ]free\b|"
    r"\b(?:(?:virus|security|malware) )?(?:scan(?:ned|ning)?|check(?:ed|ing)?|(?:up)?loading|upload|processing|parsing)"
    r"(?: (?:is|was|has))? (?:passed|completed?|finished|done|clean|success(?:ful(?:ly)?)?|ok)\b|"
    r"\breport (?:an? )?(?:error|problem|issue)s?\b|"
    # (nor that it has no picture of the file to show, or couldn't read every detail out of it)
    r"\b(?:failed to|unable to|could(?: not|n['\u2019]t)|can(?:not|['\u2019]t)) (?:load|show|display|generate) "
    r"(?:(?:the|a|this|your|file|document) ){0,2}(?:preview|thumbnail)s?\b|"
    r"\b(?:preview|thumbnail)s? (?:(?:is|are) )?(?:not (?:supported|available)|unavailable|unsupported)\b|"
    r"\bsome (?:details|fields|sections) could(?: not|n['\u2019]t) be read\b"
    r"(?: from (?:your|the) (?:resume|cv|file|document)\b)?", re.I)
# that it's still on its way: read again until it isn't
_ON_ITS_WAY = re.compile(
    r"\b(?:(?:up)?loading|processing|scanning|checking|verifying|analy[sz]ing|parsing|saving|importing|queued|"
    r"in progress|please wait|not yet)\b|\bscan pending\b|\bpending (?:\w+ )?scan\b|"
    r"(?<![\d.])\d{1,2}(?:\.\d+)?\s?%", re.I)
# that it didn't take it, in so many words: never a rule on what it takes ("Maximum file size: 5 MB", "Only one file can
# be attached"), nor what may or must be done with it ("You can't add another", "Not the right file?")
_TAKEN = (r"(?:(?:been|be|we|successfully|properly) ){0,3}(?:upload|attach|add|read|open|process|accept|support|allow|"
          r"permit|sav|stor|receiv|import|load|recogni[sz]|us)(?:e?d|e)?\b(?! (?:another|more|any|other|additional|"
          r"further|a second|multiple|until|unless|yet|again|for|by|to)\b)")
_REFUSED_FILE = re.compile(
    r"\bfail(?:ed|ure)\b(?! uploads\b)|\berror\b|\bunsuccessful(?:ly)?\b|\bwent wrong\b|\bthere (?:was|is) a problem\b|"
    r"\b(?:unsupported|invalid|incorrect|wrong|bad)(?: \w+)? (?:file|type|format|document|size|extension)s?\b|"
    r"\bnot (?:a )?(?:valid|supported|accepted|allowed|permitted|recogni[sz]ed)\b(?! (?:until|unless|yet|to|for)\b)|"
    r"\b(?:corrupt(?:ed)?|damaged|infected|rejected|refused|denied|declined)\b|\bis empty\b|"
    r"\bvirus(?:es)? (?:was |were )?(?:found|detected)\b|\bcontains? (?:a |\w+ )?virus|"
    r"\btoo (?:large|big|long|small|many)\b|\bexceed(?:s|ed)\b|"
    r"(?<!\byou )\b(?:(?:could|did|was|were|is|are|has|have|does)(?:n['\u2019]?t| not)|can(?:['\u2019]?t|not| not)|"
    rf"unable to|(?<!\bdo )not) {_TAKEN}", re.I)
# (a rule for any file, a condition or a question, which say nothing of the one that went in)
_FOR_ANY_FILE = re.compile(r"\b(?:if|when|unless|until|in case|once|files|documents|attachments|resumes)\b[^.;!]*|"
                           r"[^.;!]*\?", re.I)
# and what else it may say on its row of one that's in
_IN_ALREADY = re.compile(r"\b(?:(?:has |have )?(?:been )?(?:uploaded|attached|added|received|parsed)|"
                         r"success(?:ful(?:ly)?)?|completed?|done|size|type|added|selected|pdf|docx?|rtf|odt|txt|"
                         r"last updated|just now|today|yesterday|(?:(?:a few|an?) )?(?:seconds?|minutes?|hours?|days?) "
                         r"ago|at|by you|pages?|ready(?! (?:to|for)\b)|clear|x)\b", re.I)


def beside_file(words: Iterable[str]) -> tuple[str, str]:
    """What the words on a listed file's row say of it, and the words that say so: "" where they're only its size, its
    date, its kind, that it's in and its buttons; "refused" where the site says in so many words that it didn't take it;
    "busy" where it's still on its way; else "unsure" (a rule on what the site takes among them): the file is left where
    it is, for the person to look at."""
    found = dict[str, str]()
    for said in words:
        plain = _NOTHING_WRONG.sub(" ", said)
        if _REFUSED_FILE.search(_FOR_ANY_FILE.sub(" ", plain)):
            return "refused", said
        if _ON_ITS_WAY.search(plain):
            found.setdefault("busy", said)
        elif _BESIDE_FILE.sub("", _IN_ALREADY.sub(" ", plain)):
            found.setdefault("unsure", said)
    return next(((state, found[state]) for state in ("busy", "unsure") if state in found), ("", ""))


def file_refused(errors: Iterable[str], names: Collection[str]) -> str:
    """An alert or an error of the page's, wherever it stands, that says a file, or the resume, didn't go in ("Your
    resume could not be uploaded"), or "": never another document's alone ("cover letter")."""
    for said in errors:
        named = any(n and n.casefold() in said.casefold() for n in names)
        if (named or re.search(r"\bfiles?\b|\bdocument\b|\battachment\b|\bupload\w*\b", said, re.I)
                and not _OTHER_FILE.search(said) or _RESUME_BOX.search(said)) and beside_file([said])[0] == "refused":
            return said
    return ""


def _bare(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.rsplit(".", 1)[0].casefold())


def _beside(words: list[str]) -> int:
    """How many words stand before a listed file's name ("Delete document Sam Resume.pdf": the name is the last two)."""
    n = 0
    while n < len(words) - 1 and not _BESIDE_FILE.sub("", words[n]):
        n += 1
    return n


def _is_own(listed: str, ours: Collection[str], names: Collection[str]) -> bool:
    """Is a listed file one of the desk's own, however the site writes its name: other marks for its spaces, cut short
    ("sam_rive\u2026.pdf"), and a number, "copy" or one of the person's `names` put to it ("resume (1).pdf",
    "Rivera_resume.pdf"); never another's ("taylor-resume.pdf")."""
    known = {_bare(n) for n in ours if _bare(n)}
    added = "|".join(["\\d+", "copy", *(re.escape(b) for n in names if (b := re.sub(r"[^a-z0-9]", "", n.casefold())))])

    def one(name: str) -> bool:
        first, cut, last = name.partition("\u2026") if "\u2026" in name else name.partition("...")
        if cut:
            return any(k.startswith(_bare(first + ".")) and k.endswith(_bare(last)) for k in known)
        return any(re.fullmatch(rf"(?:{added})*{re.escape(k)}(?:{added})*", _bare(name)) for k in known)

    words = listed.split(" ")
    return any(one(" ".join(words[k:])) for k in range(_beside(words) + 1))


def other_files(text: str, ours: Collection[str], names: Collection[str] = ()) -> list[str]:
    """The files a page lists as put up (a line with a file's name and nothing said beside it) that aren't the desk's
    own (_is_own)."""
    out = list[str]()
    for line in (text or "").splitlines():
        for m in _LISTED_FILE.finditer(line[:300]):
            words = m[1].split(" ")
            if _BESIDE_FILE.sub("", f"{line[:m.start()]} {line[m.end():]}"):
                continue
            name = " ".join(words[_beside(words):])
            if _bare(name) and not re.match(r"(?:our|the|this|an?)\b", name, re.I) and name not in out \
                    and not _is_own(m[1], ours, names):
                out.append(name)
    return out


# (read once from where each word begins: from every letter of it, a long run without a space or an "@" held the desk
# up for minutes)
_ADDRESS = re.compile(r"(?<!\S)[^\s@]*@\S*|https?://\S+|\b(?:www\.|linkedin\.com)\S*", re.I)


_KEPT_RESUME = re.compile(r"[\w.' \u2019-]{1,80}['\u2019]s "
                          r"(?:r[e\u00e9]sum[e\u00e9]|cv) \((?:pdf|docx?|rtf|odt|txt)\)", re.I)


# A form that counts what the site read from the resume into a part folded away, to be reviewed (Infineon's "Profile
# Information 5 total item(s) ... import from your resume or input manually ... Review my information", live): a job,
# a school or skills the desk neither opened nor read
_FOLDED = re.compile(r"\b(\d{1,3})(?: \d{1,3})? total item(?:\(s\)|s)?\b[^.]{0,100}?"
                     r"\bfrom your (?:resume|r\u00e9sum\u00e9|cv)\b.{0,700}?\breview my information\b", re.I)


def folded_from_resume(text: str) -> int:
    """How many things a page says it took from the resume into a part folded away unread; 0 for none."""
    return max((int(m[1]) for m in _FOLDED.finditer(" ".join(text.split()))), default=0)


# A form that stands in while the site's application system is down (Dignity Health's, its iCIMS out): both said
_STAND_IN = re.compile(r"\b(?:application|applicant|recruiting|careers?) (?:software|system|site|portal) (?:is )?"
                       r"(?:currently |temporarily )?(?:experiencing an outage|unavailable|down)\b[^.!?]{0,40}[.!?]\s+"
                       r"in the meantime\b[^.!?]{0,120}\b(?:fill (?:out|in)|complete) this form\b[^.!?]{0,200}", re.I)


def stand_in(words: str) -> str:
    """What a page says where its form only stands in for the application while the site's own system is down, or ""."""
    found = _STAND_IN.search(" ".join((words or "").split()))
    return found[0][:ABOUT_WHOLE] if found else ""


def kept_resume(text: str) -> str:
    """The resume a page says it holds in the site's own words for it, no file's name (SuccessFactors' "Sam Rivera's
    Resume (pdf)", over "Last Updated: 10/12/2026": Amkor's, live, Dec 24 2026), or "" for none."""
    return next((m[0].strip() for line in (text or "").splitlines() if (m := _KEPT_RESUME.search(line[:300]))), "")


_RESUME_REMOVE = re.compile(r"remove (?:the |your |my )?(?:resume|r\u00e9sum\u00e9|cv|curriculum vitae)", re.I)


def _removes_resume(data: dict[str, Any]) -> bool:
    """Is there a "Remove Resume" button to press: a resume is in."""
    return any(not a.get("disabled") and _RESUME_REMOVE.fullmatch(" ".join(str(a.get("text") or "").split()))
               for a in data.get("actions") or [] if isinstance(a, dict))


def held_resume(data: dict[str, Any], text: str) -> str | None:
    """The resume the page says it holds already (a "Remove Resume" button, or kept_resume's words): its file's name
    where the page gives one, "" where it doesn't; None where it holds none."""
    kept = kept_resume(text)
    if not kept and not _removes_resume(data):
        return None
    named = _FILE_NAMED.search(text or "")
    return named[0] if named else kept


def _shown(data: dict[str, Any], text: str) -> str:
    """A page's words and its boxes' answers, without email and web addresses: "sam.rivera@example.com" in a job alerts
    box isn't Sam Rivera's name on an application."""
    values = [str(f.get("value")) for f in data.get("fields") or [] if isinstance(f, dict) and not f.get("aside")
              and isinstance(f.get("value"), str)]
    return norm(plain_letters(_ADDRESS.sub(" ", " ".join([text or "", *values]))))


def named(data: dict[str, Any], text: str, prof: Profile) -> bool:
    """Is the person's name on this page: their first name (or the one they go by) and their last, shown or in its
    boxes? True for a profile that has no name to look for."""
    shown = f" {_shown(data, text)} "
    last = norm(plain_letters(prof.get("personal.last_name")))
    firsts = {norm(plain_letters(prof.get(k))) for k in ("personal.first_name", "personal.preferred_name")} - {""}
    if not last or not firsts:
        return True
    return f" {last} " in shown and any(f" {first} " in shown for first in firsts)


_ADD_RESUME = re.compile(r"\b(?:add|attach|upload|select|choose|drop|provide|submit)\b.{0,30}"
                         r"\b(?:resume|r\u00e9sum\u00e9|cv)\b", re.I)


def resume_asked(data: dict[str, Any], text: str) -> bool | None:
    """Does this page ask for a resume, and is one in: None where it asks for none, False where it does and shows none
    in, True where it shows one. (A box drawn nowhere counts: Knight-Swift's "Add Resume*" stayed on SELECT while the
    form reader found nothing required there, live, Dec 23 2026.)"""
    fields = [f for f in data.get("fields") or [] if isinstance(f, dict) and not f.get("aside")]
    files = [f for f in fields if f.get("kind") == "file"
             and not _OTHER_FILE.search(clean_label(f.get("label") or ""))]
    named_so = [f for f in files if _RESUME_BOX.search(f"{f.get('label') or ''} {f.get('section') or ''}")]
    words = [str(a.get("text") or "") for a in data.get("actions") or [] if isinstance(a, dict)]
    asked = bool(named_so) or bool(files) and bool(_ADD_RESUME.search(text or "")) \
        or any(_ADD_RESUME.search(w) and len(w) <= 60 for w in words)
    if not asked:
        return None
    return _removes_resume(data) or any(not is_empty_value(f.get("value")) for f in (named_so or files))


def resume_must(data: dict[str, Any]) -> bool:
    """Is a page's asking for a resume sure enough to stop the application for it: a resume's own file box (one not
    said to be optional), or an "Add Resume" marked required? Any other words ("Submit your resume to our talent
    network", "Upload a different resume") are only something to look at."""
    for f in data.get("fields") or []:
        if not isinstance(f, dict) or f.get("aside") or f.get("kind") != "file":
            continue
        label = clean_label(f.get("label") or "")
        if _RESUME_BOX.search(f"{f.get('label') or ''} {f.get('section') or ''}") and not _OTHER_FILE.search(label) \
                and "optional" not in label.lower():
            return True
    words = [str(a.get("text") or "") for a in data.get("actions") or [] if isinstance(a, dict)]
    return any(len(w) <= 60 and _ADD_RESUME.search(w) and ("*" in w or "(required)" in w.lower()) for w in words)


_FILE_NAMED = re.compile(r"[^\s/\\:\"\u201c]*(?:resume|r\u00e9sum\u00e9|cv)[^\s/\\:\"\u201d]*"
                         r"\.(?:pdf|docx?|rtf|odt|txt)\b", re.I)


def resume_named(text: str, mine: str) -> bool:
    """Does the page name a resume's file: one called a resume or CV, or the profile's own (`mine`, its path)?"""
    name = re.split(r"[/\\]", mine or "")[-1].lower()
    return bool(_FILE_NAMED.search(text or "")) or bool(name) and name in (text or "").lower()


# ----------------------------------------------------------- the review page's words against the profile's (the live
# audit's values check, from scripts/live_audit.py)
# Workday's review page is a summary ("Work Experience 1 Job Title … From 03/2021 … Education 1 School or University
# … Degree Bachelor of Science … From 2016 To (Actual or Expected) 2020"); elsewhere it's the form itself. Its words
# come in one line, so the heading of a section is told from the same word in a job's title, its employer or its
# description by the words around it.
_DATE = r"(?:\d{1,2}/\d{1,2}/\d{4}|\d{1,2}/\d{4}|\d{4}-\d{2}(?:-\d{2})?|[A-Z][a-z]+\.? \d{4}|\d{4})\b"
_WITH_MONTH = (r"(?:\d{1,2}/\d{1,2}/\d{4}|\d{1,2}/\d{4}|\d{4}-\d{2}(?:-\d{2})?|"
               r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{4})\b")
_NOW = r"(?:[Pp]resent|[Cc]urrent|[Nn]ow|[Oo]ngoing|[Tt]oday)\b"
_EXPECTED = r"(?: \(Actual or Expected\))?:?"
_BLANK = "\x01"  # what the profile's own titles, employers and schools are read as: never a heading
_SHOWS = r"(?: ?[*:]){0,2} "  # between a label and what the page shows for it ("School* Example College")
# What comes after a job's employer in its row, which ends the employer's name there, and after a school's name
_AFTER_COMPANY = (r"\b(?:Job [Tt]itle|Location|City(?! of\b)|I currently|From|Start Date|End Date|Dates?|"
                  r"Role [Dd]escription|Description|Work Experience)\b")
_AFTER_SCHOOL = (r"\b(?:Degree|Level of Education|(?:Field|Area) of [Ss]tudy|Major|Discipline|Location|From|Start Date|"
                 r"End Date|Dates?|Overall)\b")
# The jobs' section by its other names ("My Experience 1 Job Title Stocker": Sysco's Workday, live, Dec 23 2026). The
# same words are a step's or a question's elsewhere ("My Experience Application questions", Edward Jones' "Employment
# Are you currently employed ..."), so they head it only right before its first row, or before what Oracle's tells there
_THEIR_JOBS = (r"(?:(?:My|Professional) Experience|(?:MY|PROFESSIONAL|WORK) EXPERIENCE|"
               r"(?:Work|Job|Employment) History|(?:WORK|JOB|EMPLOYMENT) HISTORY)")
_TELLS = r" Please (?:provide|enter|include|add|list)\b[^.]{0,90}\."
# A section's own Edit button after its heading, drawn with or without a space ("MY EXPERIENCEEdit Job title": Panera's
# Phenom review page), with the heading it edits where it's named; nothing more may stand between
_EDIT = rf"(?: ?Edit\b(?: (?:{_THEIR_JOBS}|Work Experience|Experience|Education|EDUCATION)\b)?)?"
_GRADUATED = rf"Graduated:? {_DATE}"
LINE_WINDOW = 160  # the chars between a row's own words and its dates, where these have no label
# (each begins with one of these, the start of a word: tried at every letter of the page, they took it 20 times as long)
_ON_A_REVIEW = re.compile(r"(?<!\w)(?=[\x01AC-HJL-PR-TVWh]|\d{1,4}[/-])(?:" + "|".join((
    rf"(?P<row>\bJob [Tt]itle{_SHOWS}(?P<title>(?:(?!\b(?:Job [Tt]itle|Company|Location|From)\b).){{1,100}}?) "
    rf"Company(?: ?/ ?Organi[sz]ation)?{_SHOWS}(?!/)(?P<company>(?:(?!{_AFTER_COMPANY}).){{1,100}}?) "
    rf"(?={_AFTER_COMPANY}))",
    # (a label, by its words, its mark or its place right after the heading: never in "Degree High School Diploma", nor
    # a question's "High School Name", which may ask for one the profile leaves out)
    rf"(?P<place>\b(?<!High )(?<!Trade )(?<!Technical )(?<!Vocational )(?<!Graduate )"
    rf"(?:School(?: ?(?:or|/) ?University| Name| ?[*:]){_SHOWS}|(?:(?<=Education )|(?<=\d ))School )"
    rf"(?!or\b|/|Name\b)(?P<named>(?:(?!{_AFTER_SCHOOL}).){{1,100}}?) (?={_AFTER_SCHOOL}))",
    rf"(?P<graduated>\b{_GRADUATED})",
    # (one box for both, "From - To 2015 - 2019": Panera's and Dutch Bros' Phenom, live, Dec 23 2026: once an end of
    # 2015)
    rf"(?P<both>\bFrom ?[-\u2013\u2014/] ?To:? (?P<since>{_DATE}) ?[-\u2013\u2014] ?(?P<until>{_DATE}|{_NOW}))",
    # (a row's dates with no label of their own: "Example Fab Chandler, AZ March 2021 - December 2026", UKG's)
    rf"(?P<span>(?<![\w/-])(?P<first>{_WITH_MONTH}) ?(?:[-\u2013\u2014]|to|until) ?(?P<last>{_WITH_MONTH}|{_NOW}))",
    rf"(?P<from>\b(?:From|Start Date){_EXPECTED} (?P<start>{_DATE}))",
    rf"(?P<to>\b(?:To{_EXPECTED} (?P<end>{_DATE})|End Date{_EXPECTED} (?P<ended>{_DATE}|{_NOW})))",
    rf"(?P<work>\b(?:Work (?:Experience\b|experience(?={_EDIT} ?:| Job [Tt]itle\b|{_EDIT} Job [Tt]itle\b))|"
    rf"{_THEIR_JOBS}(?={_EDIT} ?:? (?:\d{{1,2}} )?(?:Job [Tt]itle\b|{_BLANK}))|"
    rf"(?:Employment|EMPLOYMENT)(?={_EDIT} ?:? (?:\d{{1,2}} )?Job [Tt]itle\b)|"
    rf"(?:Experience|EXPERIENCE|Work History|WORK HISTORY){_TELLS}))",
    rf"(?P<school>\b(?:Education|EDUCATION)(?:{_EDIT}(?: ?:)? (?:\d{{1,2}} )?"
    rf"(?={_BLANK}|(?:School|University|College|Institution)\b)|{_TELLS}|"
    # (UKG's, its rows closed: "Education Example College Bachelor of Science, Business Graduated Jan 2020", live)
    rf"(?= [^.?!*:]{{1,{LINE_WINDOW}}}? {_GRADUATED})))",
    rf"(?P<own>{_BLANK}+)",
    r"(?P<degree>\bDegree(?: Level| Type)?\b)",
    r"(?P<highest>\b[Hh]ighest (?:[Ll]evel of [Ee]ducation|(?:[Ee]ducation|[Dd]egree)(?: [Ll]evel)?)\b"
    r"[^.?:*]{0,60}[?:*]+)",
    r"(?P<told>\bRole [Dd]escription\b)",
    r"(?P<other>\b(?:Education|Certifications|Licen[cs]es|Languages|Resume|R\u00e9sum\u00e9|Websites|Skills|"
    r"Social Network|References?|Application Questions|Voluntary|Self Identify|Review|EDUCATION|LICEN[CS]ES|LANGUAGES|"
    r"SKILLS)\b)")) + ")")
# Where what the page shows for a degree ends: at the next label (never at the School of "High School")
_AFTER_DEGREE = re.compile(r"\b(?:(?:Field|Area) of [Ss]tudy|Major|Minor|Discipline|(?<!High )School|From|To|"
                           r"Start Date|End Date|Overall|Graduated|Education|Skills|Add)\b")
_DEGREE = re.compile(r"\bDegree(?: Level| Type)?\b[\s:*]*")
# Where the answer to "highest level of education?" ends: at the next question, by the words one begins with
_NEXT_QUESTION = re.compile(r"\b(?:Do|Does|Did|Are|Is|Was|Were|Have|Has|Will|Would|Can|Could|May|What|Which|Who|Why|"
                            r"When|Where|How|Please|If|You|Your)\b|[?*]")
_NOT_EARNED = re.compile(r"\bno\b.{0,30}\b(?:degree|diploma)\b|\b(?:toward|towards|pursuing|working on)\b")
SCHOOL_WINDOW = 300  # the chars after a school's name where its degree is read
ROW_WINDOW = 600  # the chars before a date where its job's employer, or its school, is read
# The words in small letters that may stand there; any other is a person's own ("... team on Line 4, March 2022 - June")
_IN_A_LINE = frozenset("at from to when until date dates location of de del la las los".split())
# The end of a section of closed rows (Oracle's tiles)
_ADD_ANOTHER = re.compile(r"\bAdd (?:(?:Work |Another |More )?(?:Experience|Education)|EXPERIENCE|EDUCATION)\b")
# What tells a job's row from the posting's own details ("Job Title ... Company ... Location Chandler, AZ Full time")
_A_JOBS_DATES = re.compile(rf"\b(?:I currently|Start Date|From ?[-\u2013\u2014/]? ?[Tt]o)\b|\bFrom{_EXPECTED} {_DATE}|"
                           rf"{_WITH_MONTH} ?[-\u2013\u2014]")
# What stands in a name's place where the page has none: an empty list's words, a hint, "No Response"
_NO_NAME = re.compile(r"(?:(?:please|select|choose|pick|enter|type|search|add|optional|unlisted|unknown|n/?a)\b.*|"
                      r"none|no (?:response|answer|selection)\b.*|.*\bnot (?:listed|found|applicable|in the list)\b.*|"
                      r"other(?:\W.*)?)?\W*", re.I)
_SMALL_IN_A_NAME = frozenset("a an and as at by de del des du for in la las los of on or the to von with".split())
# The person's own details on a review page, each right after its label (Workday's "Name Sam Rivera ... Email Address
# ... Phone +1 (480) 5550123 (Mobile)", "Resume/CV resume.pdf"): the first two soon after their name, and none on a page
# that doesn't show it so (a form's boxes hold theirs; a footer's are the employer's own)
DETAILS_WINDOW = 600
_EMAIL_AT = re.compile(rf"\bE-?mail(?: [Aa]ddress)?{_SHOWS}([^\s@]{{1,64}}@[^\s@]{{1,190}})")
_PHONE_AT = re.compile(rf"\b(?:Phone|Telephone|Mobile|Cell)(?: (?:[Pp]hone|[Nn]umber)){{0,2}}{_SHOWS}"
                       r"([+(\d][\d ().+-]{6,24}\d)")
_RESUME_AT = re.compile(rf"\b(?:Resume(?: ?/ ?CV)?|R\u00e9sum\u00e9|CV){_SHOWS}"
                        r"((?:[^\s/:]{1,150} ){0,7}?[^\s/:]{1,150}\.(?:pdf|docx?|rtf|odt|txt))\b")
# One a form shows how to write: "name@example.com", "(555) 555-5555", "702-555-0142"
_FOR_EXAMPLE = re.compile(r"(?:you|your\w*|name|e-?mail|example|user\w*|someone|first\w*[._]?last\w*|"
                          r"(?:john|jane)[._]?doe)@.*|1?(?:(\d)\1{5}\d{4}|1234567890)", re.I)
# The words of a resume's name that say nothing of whose it is
_A_FILES_WORDS = frozenset("my a the resume cv curriculum vitae final updated new latest current copy draft version "
                           "general master main document file upload uploaded word v1 v2 v3".split())


class _Values(dict[str, Any]):
    """What a review page should show of the profile (profile_values), and beside it the person's own email addresses,
    phone numbers, names, documents' names and highest degree, only to know them by on the page. They are never among
    the values: the live check writes those out with each employer's record (live_smoke.profile_values)."""

    def __init__(self, values: Mapping[str, Any], prof: Mapping[str, Any]) -> None:
        super().__init__(values)
        said, personal = list(_leaves(prof)), prof.get("personal") or {}
        self.emails = {_mailbox(word) for each in said for word in each.split() if "@" in word}
        self.phones = {re.sub(r"\D", "", number)[-10:] for each in said
                       for number in re.findall(r"\d[\d ().-]{5,}\d", each)}
        names = [str(personal[k]) for k in ("first_name", "last_name", "preferred_name") if personal.get(k)]
        self.names = {norm(plain_letters(n)).replace(" ", "") for n in names} - {""}
        written = "|".join(re.escape(n) for name in names for n in (name, plain_letters(name)))
        self.named = re.compile(rf"\bName{_SHOWS}(?:{written})(?!\w)", re.I) if written else None
        self.files = {re.split(r"[\\/]", each)[-1].casefold() for each in _leaves(prof.get("documents"))}
        self.highest = degree_key(str((prof.get("education") or {}).get("highest_degree") or ""))


def _leaves(value: Any) -> Iterator[str]:
    """Each value in a part of the profile, as words, however deep it is."""
    if isinstance(value, Mapping):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for v in value:
            yield from _leaves(v)
    elif value not in (None, ""):
        yield str(value)


def _mailbox(address: str) -> str:
    """An email address without what doesn't tell its mailbox from another: its case, a "+tag", the marks around it."""
    name, _, host = address.strip("<>()[]{},;:.\"'").casefold().partition("@")
    return f"{name.split('+')[0]}@{host}"


def profile_values(prof: Mapping[str, Any]) -> dict[str, Any]:
    """What a review page should show of the profile (its data): the name, the jobs and schools (title, company, start,
    end; school, degree, start, end) and the degree levels it holds, each date as entry_dates reads it, and "present"
    for one still held. Never the email, the phone or the address (_Values holds those aside)."""
    def entries(key: str, fields: tuple[str, ...]) -> list[dict[str, str]]:
        out = []
        for e in prof.get(key) or []:
            if isinstance(e, dict):
                start, end = entry_dates(e)
                e = {**e, "start": start, "end": "present" if still_held(e) else end}
                if norm(str(e.get("degree") or "")) == "diploma" and re.search(
                        r"\bhigh school\b|\bsecondary\b", str(e.get("school") or ""), re.I):
                    e["degree"] = "High School Diploma"  # (as the desk reads it: a high school gives no other)
                out.append({k: str(e[k]) for k in fields if e.get(k) not in (None, "")})
        return out
    personal = prof.get("personal") or {}
    degrees = (prof.get("education") or {}).get("degrees_earned") or []
    return _Values({"name": " ".join(str(personal.get(k) or "") for k in ("first_name", "last_name")).strip(),
                    "work": entries("work_history", ("title", "company", "start", "end")),
                    "education": entries("education_history", ("school", "degree", "major", "start", "end")),
                    "levels": sorted({str(d["level"]) for d in degrees if isinstance(d, dict) and d.get("level")})},
                   prof)


def month_year(value: Any) -> tuple[int | None, int | None]:
    """A date as the profile or a page writes it: "2021-03", "03/2021", "3/1/2021", "March 2021", "Mar. 2021" and
    2016 read (3, 2021) and (None, 2016); anything else (None, None)."""
    return month_and_year(value)


@dataclass
class _Shown:
    """What a review page shows of the person's jobs and schools: the rows that name one that is none of the profile's,
    in words; the dates of its other rows, each with whose it is ("work", "education"), "start" or "end", and its row's
    words before it; and where the degree of a school, or the highest one, is labelled."""
    strange: list[str] = field(default_factory=list)
    dates: list[tuple[str, str, str, str]] = field(default_factory=list)
    degrees: list[int] = field(default_factory=list)
    highest: list[int] = field(default_factory=list)


def _jobs_and_schools(text: str, profile: Mapping[str, Any]) -> _Shown:
    """The jobs and the schools a review page shows, read in its order. None of the dates in a job's description
    ("From 2019 To 2020 I led ..."), nor from under a heading that isn't sure to be either section's. A span with no
    label ("March 2021 - Present") is a row's own only right after its employer, its title or its school, or the
    section's heading: one further on is in what the person says of the work. A row that is none of the profile's is
    said by its name alone: what dates and degree come with it aren't the profile's either. Under a heading that lists
    closed rows (Oracle's tiles, UKG's schools), the words before each date are that row's whole: its employer or
    school and its title, with no label."""
    names = {n for whose in ("work", "education") for e in _entries(profile, whose) for n in (
        str(e.get("title") or ""), _employer_or_school(e)) if n}
    bare = text
    if names:
        said = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        bare = re.sub(rf"(?<!\w)(?:{said})(?!\w)", lambda m: _BLANK * len(m[0]), text, flags=re.I)
    shown = _Shown()
    whose, worked, row, school = "", False, 0, 0  # (`school`: where the last school's name, or its heading, ends)
    strange = False  # the row being read is none of the profile's
    undated: int | None = None  # where the words of a row that has shown no date yet end
    tile: int | None = None  # where the closed row being read begins, under a heading that lists them
    for m in _ON_A_REVIEW.finditer(bare):
        kind = m.lastgroup or ""
        if kind == "own":
            undated = school = m.end()
            continue
        if kind == "highest":
            shown.highest.append(m.end())
            continue
        if kind == "degree" or kind == "place" and whose != "education":
            if whose == "education" and not strange and m.start() - school <= SCHOOL_WINDOW:
                shown.degrees.append(m.start())
            continue
        if kind == "graduated" and whose != "education":
            continue
        if tile is not None and kind in ("span", "graduated"):
            its, words = True, text[tile:m.start()]
            if _ADD_ANOTHER.search(words):
                whose, tile, undated = "", None, None
                continue
            tile = m.end()
            if len(words) <= LINE_WINDOW and set(re.findall(r"\b[a-z]+\b", words)) <= _IN_A_LINE | _SMALL_IN_A_NAME:
                if stranger := _strange_tile(words, whose, profile):
                    shown.strange.append(stranger)
                else:
                    shown.dates += [(whose, end, date, words) for end, date in _ends(m)]
                row, undated, strange = m.end(), None, False
                continue
        if kind in ("both", "from", "to", "span", "graduated"):
            between = "" if undated is None else bare[undated:m.start()]
            its = kind != "span" or undated is not None and len(between) <= LINE_WINDOW \
                and set(re.findall(r"\b[a-z]+\b", between)) <= _IN_A_LINE
            words = text[max(row, m.start() - ROW_WINDOW):m.start()]
            if whose and its and not strange:
                shown.dates += [(whose, end, date, words) for end, date in _ends(m)]
            row, undated = row if kind == "from" else m.end(), None
            continue
        row, undated, before, stranger = m.start(), m.end(), whose, ""
        if kind in ("row", "place"):
            tile = None  # (a row that says what each of its words is)
        if kind == "row":  # (another of the section's, after the last one's description)
            whose = "work" if worked else whose
            if whose == "work" and (before == "work"
                                    or _A_JOBS_DATES.search(bare, m.end(), m.end() + LINE_WINDOW)):
                stranger = _strange_job(text[slice(*m.span("title"))], text[slice(*m.span("company"))], profile)
        elif kind == "place":
            named, school = text[slice(*m.span("named"))], m.end()
            if _none_of(named, [str(e.get("school") or "") for e in _entries(profile, "education")], _may_be_school):
                stranger = f"a school, \u201c{_cut(named)}\u201d"
        else:
            whose, school = {"work": "work", "school": "education"}.get(kind, ""), m.end()
            worked = worked or kind == "work"
            tile = m.end() if whose and (m[0].endswith(".") or _CLOSED.match(bare, m.end())) else None
        strange = bool(stranger)
        shown.strange += [stranger] if stranger else []
    return shown


# A school's closed row right after its section's heading (UKG's)
_CLOSED = re.compile(rf" [^.?!*:]{{1,{LINE_WINDOW}}}? {_GRADUATED}")


def _ends(m: re.Match[str]) -> list[tuple[str, str]]:
    """The dates a match of _ON_A_REVIEW holds, each with "start" or "end". Of the day one graduated, the year alone:
    UKG writes January for a resume that gives no month."""
    if m.lastgroup == "graduated":
        return [("end", str(month_year(m[0].partition(" ")[2])[1]))]
    return [(end, date) for end, date in (("start", m["since"] or m["first"] or m["start"]),
                                          ("end", m["until"] or m["last"] or m["end"] or m["ended"])) if date]


def _strange_tile(words: str, whose: str, profile: Mapping[str, Any]) -> str:
    """A job or a school that a closed row's words ("Vice President Globex") name, in words, where they hold no
    employer or school of the profile's, or no word of the title of the one they hold; "" where they may be one's."""
    entries = _entries(profile, whose)
    names = [_employer_or_school(e) for e in entries]
    shown = re.sub(r"^\W*(?:\d+\W+)*(?=[A-Za-z])", "", " ".join(words.split())).strip(" ,|-")
    if not norm(shown) or not entries or not all(names) or _NO_NAME.fullmatch(shown):
        return ""
    if not any(_may_name(shown, name) for name in names):
        return f"a {'job' if whose == 'work' else 'school'}, \u201c{_cut(shown)}\u201d"
    if whose != "work":
        return ""
    held = [str(entries[n].get("title") or "") for n in _named_in(shown, names)]
    at = {w for name in names for w in norm(plain_letters(name)).split()}
    left = {w for w in norm(plain_letters(shown)).split() if not w.isdigit()} - at
    others = left and held and all(held) and not any(left & set(norm(plain_letters(t)).split()) for t in held)
    return f"a job as \u201c{_cut(shown)}\u201d" if others else ""


def _named_in(words: str, names: list[str]) -> list[int]:
    """Which of the profile's employers or schools these words hold by its whole name, by place: never one whose name
    is only a part of another's there ("Acme" in "Acme Devices")."""
    said = f" {norm(plain_letters(words))} "
    keys = [_employer_key(plain_letters(n)) for n in names]
    found = [n for n, key in enumerate(keys) if key and f" {key} " in said]
    return [n for n in found if not any(keys[n] != keys[o] and f" {keys[n]} " in f" {keys[o]} " for o in found)]


def _may_name(words: str, name: str) -> bool:
    """May these words hold this employer's or school's name: its first word (its first two where many share that one),
    or its short form ("ASU")?"""
    key = _employer_key(plain_letters(name)).split()
    first = key[:2] if not key or len(key[0]) < 3 or key[0] in _COMMON_FIRST else key[:1]
    return f" {' '.join(first)} " in f" {norm(plain_letters(words))} " \
        or any(_may_be_employer(w, name) for w in re.findall(r"\b[A-Z]\w*[A-Z]\w*\b", words))


def _strange_job(title: str, company: str, profile: Mapping[str, Any]) -> str:
    """A job a review page names, in words, where its title or its employer is none of the profile's; "" where both are,
    or may be."""
    jobs = _entries(profile, "work")

    def same_title(shown: str, given: str) -> bool:
        """The same title or less of it, whether or not the employer's name stands with it (UKG's "Job Title Equipment
        Technician, Example Fab")."""
        at = set(norm(company).split())
        a, b = (set(norm(plain_letters(re.sub(r"\([^)]*\)", " ", t))).split()) - at for t in (shown, given))
        return a <= b
    held = _none_of(title, [str(e.get("title") or "") for e in jobs], same_title)
    at = _none_of(company, [_employer_or_school(e) for e in jobs], _may_be_employer)
    said = f" as \u201c{_cut(title)}\u201d" * held + f" at \u201c{_cut(company)}\u201d" * at
    return said and f"a job{said}"


def _may_be_school(shown: str, given: str) -> bool:
    """Two names that may be one school's: as two employers' (_may_be_employer), or one with all the other's words, in
    any order ("Arizona, University of"; a list's "Mesa Community College (Red Mountain)")."""
    a, b = (set(norm(plain_letters(s)).split()) - {"of", "the", "at"} for s in (shown, given))
    return a <= b or b <= a or _may_be_employer(shown, given)


def _none_of(shown: str, given: list[str], same: Callable[[str, str], bool]) -> bool:
    """Is a name the page shows none of these, the profile's, nor one of them cut short? Never one that is no name (an
    empty list's words, a hint), nor where one of the profile's entries gives none: it may be that one."""
    small = set(re.findall(r"(?<![\w'\u2019])[a-z][\w'\u2019]*", shown))
    return bool(given) and all(given) and not _NO_NAME.fullmatch(shown) and small <= _SMALL_IN_A_NAME \
        and not any(norm(g).startswith(norm(shown)) or same(shown, g) for g in given)


def _entries(profile: Mapping[str, Any], whose: str) -> list[dict[str, Any]]:
    return [e for e in profile.get(whose) or [] if isinstance(e, dict)]


def _its_date(shown: str, given: Any, whose: str) -> bool | None:
    """Is a date the page shows this one of the profile's? None where the profile's is missing or can't be read. The end
    of a job still held is no date; that of a school still attended may be when it's to end."""
    if is_present(given):
        month, year = month_year(shown)
        return is_present(shown) or whose == "education" and year is not None and still_to_come(month, year)
    return same_date(shown, given) if month_year(given)[1] else None


def _another_level(text: str, at: int, levels: Collection[str], highest: bool = False) -> str:
    """What the page shows for the degree labelled here, in words, where its level is none of these; "" where it is one
    of them, or no one level is there: a list drawn whole has them all ("Select... High School Associate's
    Bachelor's"). `highest`: the answer to a question for the highest level, read to the next question, and none
    where it says the degree isn't earned ("Some College Do you have an Associate's degree ...?", "Some college, no
    Bachelor's degree")."""
    label = _DEGREE.match(text, at)
    begins = label.end() if label else at
    ends = _AFTER_DEGREE.search(text, begins, begins + SCHOOL_WINDOW)
    said = text[begins:ends.start() if ends else begins + SCHOOL_WINDOW]
    if highest:
        if ends := _NEXT_QUESTION.search(said):
            # (where its first word isn't known, up to its mark: the answer's own first words alone)
            said = said[:ends.start()] if ends[0] not in "?*" else " ".join(said[:ends.start()].split()[:3])
        if _partial_study(norm(said)) or _NOT_EARNED.search(norm(said)):
            return ""
    left, there = norm(said), []
    for level, words in _DEGREES:  # (the highest first: the "B.A." in an "M.B.A." is no bachelor's)
        if (rest := re.sub(words, " ", left)) != left:
            there.append(level)
            left = rest
    if len(there) != 1 or there[0] in levels:
        return ""
    return f"a {there[0].replace('_', ' ')} degree (\u201c{' '.join(said.split()[:3])}\u201d)"


# A degree's own name and then what it's in, joined by "in" or "and" ("Bachelor of Science and Nursing"), or an
# abbreviation that says so ("BSN")
_IN_A_FIELD = re.compile(r"(?:bachelor|master|associate|doctor)\w*(?: s\b)?(?: degree)?(?: of (?:applied )?\w+)?"
                         r"(?: degree)? (?:in|and) (?P<field>\w+(?: \w+)?)|\b(?P<short>bsn|msn|bsee|bsme|bsed|bsw)\b")


# The other ways a field is written beside a degree: "B.S.N.", "BS Nursing", "Bachelor of Science, Nursing",
# "Bachelor of Science (Nursing)", "Bachelor of Nursing"
_DEGREE_NAMED = r"(?:Bachelor|Master|Associate|Doctor)(?:['\u2019]?s)?(?: [Dd]egree)?"
_FIELD_PUT_OTHERWISE = re.compile(
    r"((?i:\b(?:[bm]\.\s?s\.\s?n|a\.\s?d\.\s?n|b\.\s?s\.\s?(?:e\.\s?e|m\.\s?e|b\.\s?a|e\.\s?d|w))\b\.?|adn\b))|"
    r"(?:BSc?|BA|MS|B\.S\.|B\.A\.|M\.S\.) ([A-Z][a-z]{3,})|"
    rf"{_DEGREE_NAMED}(?: of(?: Applied)? [A-Z]\w+)?(?:\s*[,(]\s*|\s[-\u2013]\s)([A-Z][a-z]{{3,}})(?!\w| \d)|"
    rf"{_DEGREE_NAMED} of (?!Applied\b|Science|Arts)([A-Z][a-z]{{3,}})")


def _another_field(text: str, at: int, schools: list[dict[str, str]]) -> str:
    """The words of the degree the page shows where it names a field that is none of these schools' degrees or majors;
    "" otherwise, and where the profile names no degree to compare with. A field is read where the words say it is one
    (after "in" or "and", or an abbreviation such as BSN), so that what a row shows next isn't taken for one."""
    label = _DEGREE.match(text, at)
    begins = label.end() if label else at
    # ("Bachelor of Arts in Education" is the degree's own words, not the next section's heading)
    ends = next((m for m in _AFTER_DEGREE.finditer(text, begins, begins + SCHOOL_WINDOW)
                 if not (m[0] == "Education" and text[:m.start()].endswith((" in ", " and ")))), None)
    said = " ".join(text[begins:ends.start() if ends else begins + SCHOOL_WINDOW].split())
    found = _IN_A_FIELD.match(norm(said))
    held = [f"{e.get('degree') or ''} {e.get('major') or ''}" for e in schools if e.get("degree")]
    if not held or _partial_study(norm(said)):
        return ""
    if found:
        field_ = (found["short"] or found["field"]).split()[0]
    elif other := _FIELD_PUT_OTHERWISE.match(said):
        field_ = next(g for g in other.groups() if g)
    else:
        return ""
    named = _degree_words(field_)
    return " ".join(said.split()[:8]) if named and not any(named <= _degree_words(h) for h in held) else ""


# Between a school's name and a degree's label: another school's own row
_ANOTHER_SCHOOL = re.compile(r"\bEducation \d|\bSchool(?: ?(?:or|/) ?University| Name| ?[*:])")


_HIGHEST = re.compile(r"\b[Hh]ighest(?: [Ll]evel of)?(?: [Cc]ompleted| [Ee]arned)? $")  # (the person's, no school's)


# Between a school and a degree's label: a question of the form's, or another part of the page
_ANOTHER_PART = re.compile(r"\?|\b(?:Work Experience|Employment|Skills|Certifications?|Languages|Questions|"
                           r"Questionnaire|Additional Information)\b")


def _degree_first(text: str, schools: list[str]) -> bool:
    """Does the page put each degree before its school ("Degree: Bachelor of Science School: ...")? A degree's label,
    with its level, right before the first school the page has."""
    label = _ANOTHER_SCHOOL.search(text)
    first = min([i for s in schools if (i := text.find(s)) >= 0] + ([label.start()] if label else []), default=-1)
    over = [m for m in _DEGREE.finditer(text, max(0, first - LINE_WINDOW), max(0, first))
            if not _HIGHEST.search(text[:m.start()][-SHOWN:])]
    said = text[over[-1].end():first] if over else ""
    return bool(degree_key(said) or "no degree" in norm(said) or _partial_study(norm(said))) \
        and not re.search(r"[.?!] ", said)


def _own_levels(degrees: list[str]) -> set[str]:
    """The degree levels a school's own entries give ("Some college (no degree)", or no degree at all, none but the high
    school before it); empty where one of them can't be told."""
    keys = {"high_school" if not d or _partial_study(norm(d)) and not degree_key(d) else degree_key(d)
            for d in degrees}
    return set() if None in keys else {k for k in keys if k} | {"high_school"}


def _anothers(text: str, own: _Values) -> Iterator[str]:
    """The details a review page shows with the person's name, each in its labelled place, that aren't theirs: an email
    address, a phone number, a resume's file. Never said with what the page shows: it's another person's, and these
    words go in the log too."""
    name = own.named.search(text) if own.named else None
    if name is None:
        return
    near = name.end(), name.end() + DETAILS_WINDOW
    emails = {_mailbox(m[1]) for m in _EMAIL_AT.finditer(text, *near) if not _FOR_EXAMPLE.fullmatch(m[1])}
    if emails and own.emails and not emails & own.emails:
        yield "an email address that isn't the profile's"
    phones = {re.sub(r"\D", "", m[1]) for m in _PHONE_AT.finditer(text, *near)}
    phones = {p for p in phones if len(p) >= 8 and not _FOR_EXAMPLE.fullmatch(p)}
    if phones and own.phones and not any(mine in p for p in phones for mine in own.phones):
        yield "a phone number that isn't the profile's"

    def may_be_theirs(file: str) -> bool:
        """One of the profile's documents, one with their name (Sam_Rivera_Resume.pdf, made for one job), or one whose
        name says nothing of whose it is ("resume.pdf")."""
        words = norm(plain_letters(file[:file.rfind(".")])).split()
        return file.casefold() in own.files or any(n in "".join(words) for n in own.names) \
            or all(w in _A_FILES_WORDS or w.isdigit() for w in words)

    def is_a_file(m: re.Match[str]) -> bool:
        """Is this a resume's file, and not words that end in another's: each word of a name with spaces is written as
        a name's is, and none before its label is the person's ("Sam Rivera Resume Tech.pdf")?"""
        before = re.search(r"([\w'\u2019-]+) $", text[max(0, m.start() - SHOWN):m.start()])
        return (" " not in m[1] or not _OTHER_FILE.search(m[1]) and not re.search(r"(?:^| )[a-z]", " ".join(
            w for w in m[1].split() if norm(w) not in _A_FILES_WORDS))) \
            and not (before and norm(plain_letters(before[1])) in own.names)
    page = f" {norm(plain_letters(text))} "
    if not own.files or any(f" {norm(plain_letters(f))} " in page for f in own.files):
        return
    strange = {m[1] for m in _RESUME_AT.finditer(text, name.end()) if is_a_file(m) and not may_be_theirs(m[1])}
    rest = text
    for file in strange:  # (the "Resume.pdf" that ends another's isn't one of their own)
        rest = rest.replace(file, " ")
    if strange and not any(may_be_theirs(w) for w in re.split(r"[\s:/]+", rest) if _FILE_NAME.search(w)):
        yield "a resume file that isn't one of the profile's"


def page_findings(text: str, profile: dict[str, Any]) -> Iterator[str]:
    """What the review page's words show that isn't the profile's (profile_values), one line each: a job or a school
    named in its row that is none of the profile's; a job or school from or to a date the profile doesn't give
    (Workday's "From 02/2021" for a job the profile starts 2021-03: the test identity's entry saved at Early Warning
    Services, KLA and Hitachi by an earlier run, run 105; a school "From 1900" at Western Alliance Bank; UKG's "March
    2021 - December 2026" for a job still held); a degree of a level the profile doesn't have, beside its school or
    anywhere among the schools; an email, a phone or a resume that isn't the person's; or another role's employer
    (`others`, the live check's). A page with none of these in a labelled place says nothing, nor does a date where one
    of the profile's is missing or can't be read: it may be that one."""
    text = " ".join(text.split())
    for other in profile.get("others") or []:
        if other and other in text:
            yield f"the review page names another role's employer, {other}"
    shown = _jobs_and_schools(text, profile)
    for what in dict.fromkeys(shown.strange):
        yield f"the review page shows {what}, which isn't in the profile"
    for whose, called in (("work", "job"), ("education", "school")):
        entries = _entries(profile, whose)
        names = [_employer_or_school(e) for e in entries]
        for end, to in (("start", "from"), ("end", "to")):
            for of, which, date, row in shown.dates if entries else ():
                if (of, which) != (whose, end):
                    continue
                # (the dates of the job its row names alone: another's are as wrong there as none of theirs. Safeway's
                # Oracle made one row of two jobs, "Stocker Example Distribution 06/2019 - 04/2022", live, run 4928)
                its = [entries[n] for n in _named_in(row, names)] or entries
                right = [_its_date(date, e.get(end), whose) for e in its]
                if True in right or None in right:  # (None: it may be the date the profile doesn't give)
                    continue
                given = [str(e[end]) for e in its if month_year(e.get(end))[1]]
                due = f"{end} {', '.join(given)}" if given else f"are still {'held' if whose == 'work' else 'attended'}"
                yield f"the review page shows a {called} {to} {date}; the profile's {due}"
    schools = _entries(profile, "education")
    levels = {str(lv) for lv in profile.get("levels") or []}
    levels |= {k for e in schools if e.get("degree") for k in [degree_key(str(e["degree"]))] if k}
    if "ged" in levels:  # (degree_key reads a page's "GED" and "High School Diploma or GED" as high_school's)
        levels.add("high_school")
    # (where a degree is labelled after a school of the profile's: the last such before it, with where that ends)
    beside: dict[int, tuple[int, str]] = {}
    every = sorted({str(e["school"]) for e in schools if e.get("school")})
    first = _degree_first(text, every)
    for school in every:
        for named in re.finditer(re.escape(school), text):
            if first:  # (a page that puts each school's degree before it; one with another between is that one's)
                before = [m for m in _DEGREE.finditer(text, max(0, named.start() - LINE_WINDOW), named.start())
                          if not _HIGHEST.search(text[:m.start()][-SHOWN:])]
                if before and not any(other in text[before[-1].end():named.start()] for other in every):
                    beside[before[-1].start()] = named.end(), school
                continue
            if label := _DEGREE.search(text, named.end(), named.end() + SCHOOL_WINDOW):
                beside[label.start()] = max(beside.get(label.start(), (0, "")), (named.end(), school))
    for at in [*beside, *(at for at in shown.degrees if schools and at not in beside)]:
        ends, school = beside.get(at, (at, ""))
        where = f"beside {school} " if school else ""
        if another := _another_level(text, at, levels):
            yield f"{where}the review page shows {another}; the profile's levels: {', '.join(sorted(levels)) or 'none'}"
        elif school and not _ANOTHER_SCHOOL.search(text, ends, at) and not _HIGHEST.search(text[:at][-SHOWN:]) \
                and not _ANOTHER_PART.search(text, ends, at):
            held = [str(e.get("degree") or "") for e in schools if e.get("school") == school]
            if (own := _own_levels(held)) and (another := _another_level(text, at, own)):
                yield (f"{where}the review page shows {another}; the profile's there: "
                       f"{', '.join(d or 'no degree' for d in held)}")
        its = [e for e in schools if not school or e.get("school") == school]
        if another := _another_field(text, at, its):
            yield f"{where}the review page shows a degree in another field (\u201c{another}\u201d)"
    if isinstance(profile, _Values):
        levels |= {profile.highest} if profile.highest else set()
        for at in shown.highest if levels else ():
            if another := _another_level(text, at, levels, highest=True):
                yield f"the review page shows {another}, the highest; the profile's levels: {', '.join(sorted(levels))}"
        yield from (f"the review page shows {what}" for what in _anothers(text, profile))

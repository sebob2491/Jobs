"""Which openings to apply to first.

Listings from the employer search are scored against the applicant's profile: the
titles they target, their experience against the role's level, how recent the
posting is and, when the posting text can be read, hard requirements such as a
degree, years of experience, a clearance or U.S.-person status. The score only
orders the list; every point comes with a plain-language reason or concern.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import functools
import hashlib
import heapq
import itertools
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Collection

from . import config, pay, workplace
from . import search as sites
from .ats import host_of
from .autofill import _PARTIAL_STUDY, _availability_grid, degree_key, entry_dates, norm, school_under_way
from .config import Profile, kind_titles, listed
from .outcomes import DIMENSIONS, TEST_HITS, TEST_MIN, Learned, Tally
from .postings import QUESTIONS_HEADING, Posting, fetch_posting, reading_client, sent_elsewhere, titled
from .search import (DEFAULT_TITLES, US_STATES, Watch, avoided_title, centre_place, location_matches,
                     location_terms, pace, rest_workday, resting_long, shared_host, target_hit, title_words, watched)

RECOMMEND_AT = 60  # scores from here up are preselected in the Job Desk

_LEVEL = {"high_school": 1, "associate": 2, "bachelor": 3, "master": 4, "doctorate": 5}
_DEGREE_NAME = {"high_school": "a high school diploma", "associate": "an Associate's", "bachelor": "a Bachelor's",
                "master": "a Master's", "doctorate": "a doctorate"}
_SENIOR = re.compile(r"\b(senior|sr|staff|principal|lead|manager|mgr|director|dir|head|vp|vice president|chief|"
                     r"supervisor)\b")
_JUNIOR = re.compile(r"\b(early career|entry level|entry|junior|jr|graduate|new grad|apprentice|trainee)\b")
_INTERN = re.compile(r"\b(intern|internship|co op|coop)\b")
# Words in many titles that say nothing of the work: "HR Coordinator" is no reason to suggest an
# "Enrollment Coordinator" or a "Clinical Research Coordinator"
_GENERIC_TITLE_WORDS = {"coordinator", "specialist", "manager", "analyst", "associate", "assistant", "representative",
                        "consultant", "director", "senior", "lead", "officer", "administrator", "clerk", "supervisor",
                        "partner", "principal", "junior", "intern", "staff", "team", "level",
                        # (and their short forms, as titles write them: "Coord" says no more than "Coordinator")
                        "coord", "spec", "mgr", "assoc", "asst", "rep", "admin", "sr", "jr", "dept"}
# Metro areas the employer lists cover: a place in the same one as a person's named places is
# near them (Mesa for Tempe), one outside it isn't (Bagdad's or Morenci's mines for Phoenix).
_METROS = [
    {"phoenix", "chandler", "tempe", "mesa", "scottsdale", "gilbert", "glendale", "peoria", "goodyear",
     "surprise", "avondale", "queen creek", "maricopa", "buckeye", "tolleson", "laveen", "cave creek",
     "fountain hills", "el mirage", "litchfield park", "sun city", "paradise valley", "apache junction",
     "san tan valley", "anthem", "casa grande", "ahwatukee", "sun city west", "sun lakes", "youngtown",
     "waddell", "new river", "gold canyon"},
    {"tucson", "oro valley", "marana", "sahuarita", "vail"},
    {"las vegas", "north las vegas", "henderson", "paradise", "spring valley", "enterprise", "summerlin",
     "sunrise manor", "whitney", "winchester", "boulder city"},
    {"reno", "sparks", "carson city"},
]
_CITY_STATE = re.compile(r"^\s*([a-z][a-z .'-]*?)\s*[,-]\s*([a-z]{2})\b")
# iCIMS's US-AZ-Bagdad
_COUNTRY_STATE_CITY = re.compile(r"^\s*(?:us|usa)\s*-\s*([a-z]{2})\s*-\s*([a-z][a-z .'-]*?)\s*$")
_STATE_CODES = {code.lower() for code in US_STATES}


def _far_place(location: str, cities: list[str]) -> str | None:
    """The place a listing names when every place it names is a "City, ST" away from the metro
    area of the person's own places ("Bagdad, AZ" for Phoenix); None when any is near, remote,
    or not a city ("Arizona", "2 Locations", "+80 more"), or the person's places aren't in an
    area this knows."""
    near: set[str] = set().union(*(m for m in _METROS if any(c in m for c in cities)))  # (every named place's metro)
    where = location.lower()
    if not near or not where.strip() or re.search(r"remote|\bmore\b", where):
        return None
    if any(re.search(rf"\b{re.escape(c)}\b", where) for c in near | set(cities)):
        return None
    places = []
    for part in where.split(";"):
        if m := _COUNTRY_STATE_CITY.match(part):
            state, town = m.group(1), m.group(2)
        elif (m := _CITY_STATE.match(part)) and m.group(1).strip() not in ("us", "usa"):
            town, state = m.group(1), m.group(2)
        else:
            return None
        if state not in _STATE_CODES:
            return None
        places.append(f"{town.strip().title()}, {state.upper()}")
    return places[0] if places else None


# Words whose first letters don't say what the work is: an Account Specialist or Key Accounts
# Manager looks after customers, an Accountant (or Accounts Payable) keeps the books.
_SAME_WORK = {"accountant": "acctg", "accountants": "acctg", "accounting": "acctg", "accountancy": "acctg",
              "account": "account", "accounts": "account"}
_PAYABLES = re.compile(r"\baccounts? (payable|receivable)\b")


def _near_target(title: str, targets: list[str]) -> bool:
    """A title sharing a word that says what the work is with a target title: "field" for field
    service, "recruiting" for Recruiter (a word's first six letters), "HR" for HR Generalist
    ("Human Resources Assistant" says HR too). Not a generic one: "coordinator"."""
    def stems(text: str) -> set[str]:
        words = _PAYABLES.sub(r"accounting \1", title_words(text)).split()
        return {_SAME_WORK.get(w, w[:6]) for w in words if (len(w) > 3 or w == "hr") and w not in _GENERIC_TITLE_WORDS}
    mine = stems(title)
    return any(stems(t) & mine for t in targets)


_TITLE_LEVEL = re.compile(r"\b(?:engineer|technician|tech|specialist|fse|representative|analyst|"
                          r"level)\s+(i{1,3}|iv|v|[1-5])\b")
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5}
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

# Posting text
_DEGREES = [  # lowest first, so "Associate's or Bachelor's" counts as an Associate's
    ("high_school", r"high school|\bged\b"),
    ("associate", r"associate'?s?\s+(?:degree|of)|associate's|associates? or (?:a )?bachelor|\ba\.?a\.?s\.?\b|"
                  r"\ba\.s\.|(?:2|two)[- ]year (?:technical )?(?:degree|program)|"
                  r"technical degree|(?:technical|trade|vocational) school"),
    ("bachelor", r"bachelor|\bb\.?s\.?(?:e\.?e\.?|m\.?e\.?|c\.?)?\b|"
                 r"\bb\.?a\.?\b|(?:4|four)[- ]year degree|undergraduate degree|"
                 r"(?:^|\b(?:a|an|or)\s+)degree in (?:electrical|electronic|mechanical|engineering|computer|physics|"
                 r"chemi|science|math|a related|related|a technical|technical)"),
    ("master", r"master'?s|\bm\.?s\.?(?:c\.?)?\b(?!\s*(?:office|word|excel|project))|\bmba\b"),
    ("doctorate", r"\bph\.?\s?d\b|doctorate"),
]
_EQUIVALENT = re.compile(r"or equivalent|equivalent (?:combination|experience|work|military)|in lieu of|"
                         r"substitut\w* for (?:a |an |the )?(?:\w+ )?degree|(?:may|can) be substituted|"
                         r"or (?:relevant|related|equivalent) (?:work )?experience|"
                         # (a word "or", not "for": "licensed for 2 years" is no way around a degree)
                         r"\bor (?:at least |a minimum of )?(?:\d+|one|two|three|four|five|six|seven|eight|nine|"
                         r"ten)\+? years|(?:ged|high school)[^.\n]{0,40}(?:plus|and|with) \d|"
                         # a list of ways in: "an associate degree, military technical training, field service
                         # experience, or trade certification" (an item of the list, so a comma after it); not
                         # "a bachelor's degree, with hands-on experience troubleshooting ... or ..."
                         r",\s+(?!with\b|and\b|including\b)(?:[a-z-]+\s+){0,2}(?:training|certification|experience)\s*,"
                         r"[^.]*\bor\b|"
                         # "associate degree or technical certification"; not "and Six Sigma or Lean certification"
                         r"\bor\s+(?:an?\s+)?(?:equivalent|technical|trade|vocational|military|relevant|industry|"
                         r"professional)\s+(?:\w+\s+)?(?:training|certification|certificate)\b")
_PREFERRED = re.compile(r"\b(preferred|a plus|desired|desirable|nice to have|ideally|bonus)\b")
# Headings start with these words or end with a colon ("Preferred Qualifications",
# "Nice to have:"); "Bachelor's degree preferred" is a requirement line, not a heading.
_PREF_WORDS = r"(preferred|desired|nice to have|bonus|a plus)"
_REQ_WORDS = r"(minimum|required|basic|must have|requirements|qualifications|what you need|what you'll need|" \
             r"who you are|you have|you bring|key skills)"
_PREF_HEADING = re.compile(rf"^{_PREF_WORDS}\b|\b{_PREF_WORDS}\b.*:$")
# Not "Education" or "Experience" on their own: under "Preferred Qualifications" they're the
# preferred list's own sub-headings, and reading them as the required list back again put a
# preferred Bachelor's among the requirements
_REQ_HEADING = re.compile(rf"^{_REQ_WORDS}\b|\b{_REQ_WORDS}\b.*:$")
# a degree the posting says it doesn't ask for: "A bachelor's degree is not required", "no degree required"
_NO_DEGREE = re.compile(r"\b(degree|diploma)s?\b(?: is| are)? not (?:\w+ )?(?:required|needed|necessary|mandatory)\b|"
                        r"\bno (?:\w+ )?(?:degree|diploma)s? (?:is |are )?(?:required|needed|necessary)\b|"
                        r"\b(?:does|do) not require (?:an? |any )?(?:[\w']+ ){0,2}(?:degree|diploma)")
_CLAUSES = re.compile(r"\s*[;,()]\s*|\s+(?:but|while|whereas)\s+")
_CLEARANCE = re.compile(r"(?:active|current|secret|top secret|ts/sci|security|"
                        r"dod)\s+clearance|clearance (?:is )?required")
_NO_CLEARANCE = re.compile(r"\bno (?:\w+ )?clearance|clearance (?:is )?not required|"
                           # a labelled line that says none ("Security Clearance Level: None", "Clearance: N/A")
                           r"clearance[\w ]{0,40}\??:\s*(?:none|n/?a|no|not required)\b|"
                           r"(?:not require|without) (?:a |an |any )?(?:\w+ )?clearance")
# (and "eligible for a Secret clearance": one to be granted, not held now: the review of Oct 15)
_CLEARANCE_LATER = re.compile(r"(?:ability|able|eligib\w*) to obtain|obtain and maintain|be able to get|"
                              r"eligib\w* (?:for|to (?:hold|receive)) (?:an? )?(?:[\w/]+ ){0,3}clearance")
_US_PERSON = re.compile(r"\bu\.?s\.? persons?\b|\bitar\b|export[- ]control|export administration regulations|"
                        r"\bu\.?s\.? citizenship (?:is )?required")
# in capitals only, and not the safety gear written so ("EAR protection", "EAR plugs": the review of Oct 15)
_EAR = re.compile(r"\bEAR\b(?!\s*(?:-\s*)?(?i:protection|protectors?|plugs?|muffs?|defenders?|wear|buds?|safety))"
                  r"(?!\s*(?:/|&|and)\s*(?i:hearing|eye))")
_YEARS = re.compile(r"(\d{1,2})(?:\s*(?:-|\u2013|to)\s*\d{1,2})?\s*\+?\s*(?:\+|or more|plus)?\s*(?:years?|yrs?)\b"
                    r"[^.\n]{0,60}?\bexperience")
_TRAVEL = re.compile(r"(\d{2,3})\s*%\s*(?:of\s+(?:the\s+)?time\s+)?(?:domestic\s+|international\s+)?travel|"
                     r"travel[^.\n]{0,40}?(\d{2,3})\s*%")
_SHIFTS = re.compile(r"night shift|nights|weekend|rotating shift|12[- ]hour|on[- ]call")
# The age a posting asks of the applicant (18 or 21), only where it says so of the applicant: "must be 18 years of
# age or older", "must be at least 21", "must be 21 to serve alcohol", "at least eighteen (18) years old", "minimum
# age: 18", "21+ only", a requirement list's "18 years of age or older". Never "18 months", "18 years of experience",
# "18 or more hours", a range ("ages 18-24"), a sentence about the people served before it ("sell alcohol to
# customers 21 and over") or about who may join a benefit ("employees 21 or older are eligible to participate in the
# 401(k)"); "under 18 must have a work permit" asks nothing, and 18 is not asked where the posting says a younger
# person may apply ("18, or 16 with a work permit").
_AGE_NUM = r"(18|21|eighteen|twenty[- ]one)\b"
_AGE_N = _AGE_NUM + r"(?:\s*\((?:18|21)\))?"
_AGE_NOT = (r"(?!\s*(?:-|to)\s*\d)(?!\s*(?:or\s+(?:more|less|fewer)\s+|and\s+)?(?:months?|hours?|hrs?|weeks?|days?|"
            r"%|percent|(?:years?|yrs?)\s+(?:of\s+)?(?:experience|exp\b|work|service|in\b|with\b|as\b)))")
# after a bare "at least 18" or "minimum of 21", the words that make it an age ("at least 21 pounds" is none)
_AGE_SAID = (r"(?=\s*(?:(?:years?|yrs?)\s+(?:of\s+age|old)|yrs?\.?\s+old|(?:or|and)\s+(?:older|over|above)|"
             r"to\s+(?:apply|work|serve|sell|be\s+considered)|[.;,)]|$))")
_AGE_OLDER = r"\s*(?:(?:years?|yrs?)\s+(?:of\s+age\s+|old\s+)?)?(?:or|and)\s+(?:older|over|above)\b"
_MIN_AGE = [re.compile(p) for p in (
    rf"\b(?:must|have to|need to|required to|should)\s+be\s+(?:at\s+least\s+)?{_AGE_N}{_AGE_NOT}",
    rf"\bat\s+least\s+{_AGE_N}{_AGE_SAID}",
    rf"\bminimum\s+age(?:\s+requirement)?(?:\s+(?:of|is))?\s*:?\s*{_AGE_N}{_AGE_NOT}",
    rf"\bminimum\s+of\s+{_AGE_N}{_AGE_SAID}",
    rf"\b{_AGE_NUM}\+\s*(?:only|years?\s+(?:of\s+age|old)|to\s+apply|required)",
    rf"\b(?:must|required|applicants?|candidates?|employees?|eligible)\b.*?\b{_AGE_NUM}{_AGE_OLDER}",
    rf"^\W*{_AGE_NUM}\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+age|old)\b(?!\s+(?:children|kids|students|youth))",
    rf"\bage\s*:?\s*{_AGE_NUM}(?:\+|\s*(?:(?:years?|yrs?)\s+)?(?:or|and)\s+(?:older|over|above)\b)",
)]
_AGE_SERVED = re.compile(r"\b(?:customers?|guests?|patrons?|buyers?|shoppers?|purchasers?|clients?|diners?|members?|"
                         r"residents?|adults?|children|kids|students?|youth|passengers?|visitors?|players?)\b")
_AGE_BENEFIT = re.compile(r"\b401\s*\(?k|\bretirement\b|\bbenefits?\b|\btuition\b|\binsurance\b|\bsavings\s+plan\b|"
                          r"\bstock\s+purchase\b|\beligible\s+to\s+(?:participate|enroll|contribute)\b")
# a younger age the posting takes too ("16 with a work permit", "16-17", "16 and older", "16 years or older")
_AGE_YOUNGER = re.compile(
    r"(?<![$\d.,:#])\b(?:1[4-7]|sixteen|seventeen)\b\s*(?:\+|(?:years?|yrs?)\s*(?:of\s+age|old|or\s+older|and\s+older)|"
    r"(?:or|and)\s+(?:older|over|up|above)\b|with\s+(?:an?\s+)?(?:valid\s+)?(?:work(?:ing)?\s+)?permit|"
    r"(?:-|to|or|and|&)\s*1[5-7]\b|year[- ]olds?)")
_AGE_VALUE = {"18": 18, "eighteen": 18, "21": 21, "twenty one": 21}


def min_age_asked(text: str) -> int | None:
    """18 or 21 where the posting plainly says the applicant must be that age, else None (the higher of two)."""
    low = re.sub(r"\b(18|21)(yrs?|years?)\b", r"\1 \2", (text or "").lower())
    ages: set[int] = set()
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", low):
        if _AGE_BENEFIT.search(sentence):
            continue
        for pattern in _MIN_AGE:
            for m in pattern.finditer(sentence):
                if not _AGE_SERVED.search(sentence[:m.start(1)]):
                    ages.add(_AGE_VALUE[m.group(1).replace("-", " ")])
    if _AGE_YOUNGER.search(low):
        ages.discard(18)
    return max(ages) if ages else None


# Full time or part time, and overnight work, as an opening's title and employment type say them (whole words only)
# ("PT" is also a patient's and a physical therapist's: "PT Care Technician", "PT Aide", "PT/OT"; "Ft" a fort's
# and feet: "Ft. Worth", "Ft Mohave", "26 ft Truck". Bare "nights" is an evening's too, at a restaurant: not said)
_PART_TIME = re.compile(
    r"\bpart[- ]?time\b|(?<!ot/)(?<!slp/)\bpt\b(?!\s*/\s*(?:ot|slp|st)\b|\s+(?:care|access|transport\w*|"
    r"registration|services?|sitter|escort|aide|tech|technician|assistant|asst|observer|safety|experience|"
    r"financial|relations|clinic)\b)")
_NOT_PART_TIME = re.compile(r"therap|rehab")
_FULL_TIME = re.compile(
    r"\bfull[- ]?time\b|(?<!\d)(?<!\d\s)(?<!sq\s)(?<!sq\.\s)\bft\b(?!\.\s*[a-z])(?!\s+(?:worth|lauderdale|myers|"
    r"collins|wayne|smith|pierce|mohave|huachuca|mcdowell|defiance|apache|hood|bragg|knox|bliss|campbell|lewis|"
    r"carson|belvoir|meade|benning|riley|sill|drum|irwin|dodge|lee|walton|mill|mitchell|wright|washington)\b)")
# both, said with one "time": "Full/Part Time", "Full & Part Time", "Part or Full-Time"
_BOTH_TIMES = re.compile(r"\b(?:full\s*(?:/|&|and|or|,)\s*part|part\s*(?:/|&|and|or|,)\s*full)\b")
_OVERNIGHT = re.compile(r"\bover[- ]?nights?\b|\bnight[- ]?shift\b|\b3rd shift\b|\bthird shift\b|\bgraveyard\b|"
                        r"\bnight auditor\b")
# a title that names another shift too offers the choice ("Days/Overnights", "Day Shift or Night Shift", "1st, 2nd or
# 3rd Shift", "all shifts"): no overnight rule
_SHIFT_CHOICE = re.compile(
    r"\bdays?\b|\bday[- ]?shift\b|\b(?:1st|first|2nd|second)\s*(?:,|/|&|or\b|and\b|shift\b)|\bmornings?\b|"
    r"\bafternoons?\b|\bevenings?\b|\b(?:all|any|multiple|various|flexible)\s+shifts?\b")


# The posting's plain word that it won't sponsor a work visa (the design of Oct 18, F7): "We will not sponsor", "unable
# to sponsor", "no visa sponsorship", "Sponsorship is not available", "not eligible for visa sponsorship", "must be
# authorized to work in the US without sponsorship", "Visa Sponsorship: No". Never a hedge or the other way ("may
# sponsor", "Sponsorship available", "with or without sponsorship", "Sponsorship may not be available", "..., but"), a
# question, or a sponsorship of something else (a security clearance, a license, relocation, a green card, an event).
# Unsure, it says nothing: a missed one only leaves a job unmarked, a wrong one keeps a job from a person who needs a
# visa (the review of F7). For ranking only: never an application's answer
_SPONSOR_NOUN = (r"(?:(?:employment-based\s+)?(?:visa|work\s+visa|employment\s+visa|immigration|employment|employer|"
                 r"company|h-?1-?b|work\s+authori[sz]ation|work\s+permit)\s+)?sponsorship")
_WONT = (r"(?:will\s+not|won't|do\s+not|don't|does\s+not|doesn't|cannot|can\s*not|can't|is\s+not|isn't|are\s+not|"
         r"aren't|unable\s+to|not\s+able\s+to|not\s+in\s+a\s+position\s+to|never)")
_NOW = r"(?:(?:currently|presently|be|able\s+to|at\s+this\s+time|now)\s+)*"
_OTHER_THINGS = r"(?:[\w-]+\s+(?:or|and)\s+)?"  # ("relocation or visa sponsorship")
_WHO_NEEDS = (r"(?:candidates|applicants|individuals|anyone|those)\s+(?:who|"
              rf"that)\s+(?:will\s+)?(?:now\s+or\s+in\s+the\s+future\s+)?(?:require|need)\s+(?:any\s+)?{_SPONSOR_NOUN}")
_NO_SPONSORSHIP = re.compile(
    rf"\b{_WONT}\s+{_NOW}sponsor(?:ing)?\b(?!ship)|"
    rf"\bnot\s+(?:currently\s+)?sponsoring\b|"
    rf"\b{_WONT}\s+{_NOW}(?:offer|offering|provide|providing|support|supporting|consider|considering)\s+"
    rf"(?:any\s+|a\s+|the\s+)?{_OTHER_THINGS}{_SPONSOR_NOUN}|"
    rf"\b{_WONT}\s+{_NOW}consider\s+{_WHO_NEEDS}|\bnot\s+open\s+to\s+{_WHO_NEEDS}|"
    rf"\bno\s+{_SPONSOR_NOUN}\b(?!\s+(?:is\s+|will\s+be\s+)?(?:required|needed|necessary|needs?|requirements?))|"
    rf"{_SPONSOR_NOUN}(?:\s+for\s+(?:work\s+authori[sz]ation|employment|work\s+visas?|visas?))?\s+"
    rf"(?:(?:is|are|will)\s+not\s+(?:be\s+)?|isn't\s+|aren't\s+|not\s+|(?:is|are)\s+un)"
    rf"(?:currently\s+)?(?:available|offered|provided|possible|supported|considered|an\s+option)\b|"
    rf"\b(?:not\s+eligible|ineligible|(?:does|do)\s+not\s+qualify)\s+(?:for|to\s+receive)\s+(?:any\s+)?{_OTHER_THINGS}"
    rf"{_SPONSOR_NOUN}|"
    rf"(?<!with or )(?<!with and )\bwithout\s+(?:(?:the\s+)?need\s+(?:for|of)\s+|needing\s+|requiring\s+|"
    rf"(?:the\s+)?requirement\s+(?:of|for)\s+|any\s+|current\s+or\s+future\s+|now\s+or\s+in\s+the\s+future\s+)*"
    rf"{_SPONSOR_NOUN}(?!\s+from\b)|"
    rf"\bmust\s+not\s+(?:now\s+or\s+in\s+the\s+future\s+|currently\s+or\s+in\s+the\s+future\s+)?(?:require|need)\s+"
    rf"(?:any\s+)?{_SPONSOR_NOUN}|"
    # ("Applicants requiring sponsorship will not be considered", "...are not eligible for this role"; not "...are not
    # eligible for the expedited interview track")
    rf"\b(?:requir(?:e|es|ing)|need(?:s|ing)?)\s+(?:[\w-]+\s+){{0,6}}?{_SPONSOR_NOUN}[^.;]{{0,60}}?\b(?:will\s+not\s+"
    rf"be\s+considered|(?:are|is)\s+(?:not\s+eligible|ineligible)(?!\s+for\s+(?!(?:this|the)\s+(?:position|role|job|"
    rf"opening|opportunity)\b|employment\b|hire\b))|need\s+not\s+apply|should\s+not\s+apply|cannot\s+be\s+"
    rf"considered)")
# a line labelled with it: "Visa Sponsorship: No", "Sponsorship Available: None", "Visa Sponsorship Offered? No"
_SPONSORSHIP_LINE = re.compile(r"(?im)^[ \t*•·-]*(?:visa\s+|immigration\s+|h-?1-?b\s+)?sponsorship(?:\s+(?:available|"
                               r"offered|provided|eligible|eligibility))?[ \t]*(?:\??[ \t]*:|\?)[ \t]*(?:no|none|not\s+"
                               r"(?:available|offered|provided))\b[ \t.]*$")
# a sponsorship of something else ("Security clearance sponsorship is not available", "We will not sponsor relocation",
# "We do not sponsor professional licenses", "...are not eligible for the sign-on bonus"), and what makes it a visa's
_ELSE = (r"clearances?|cdls?|licen[cs]es?|licensure|licensing|tuition|training|certifications?|degrees?|education|"
         r"courses?|exams?|events?|corporate|community|programs?|relocat\w*|housing|travel\w*|memberships?|"
         r"societ(?:y|ies)|bonus(?:es)?|green\s+cards?|perm|conferences?|athletes?|teams?|sports?|clubs?|"
         r"organi[sz]ations?|politic\w*|endorse\w*|charit\w*|booths?|tournaments?|golf|internships?|interns?|"
         r"supervis\w*|managers?|faculty|letters?|famil(?:y|ies)|dependents?|spouses?|relatives?")
_SPONSORED_ELSE = re.compile(rf"\b(?:{_ELSE})\b")
# (never a visa of theirs: "sponsorship of family members' visas")
_NOT_THEIRS = re.compile(r"\b(?:famil(?:y|ies)|dependents?|spouses?|relatives?)\b")
# ("Relocation and sponsorship are not available": two things, the second a visa's)
_ALSO_RELOCATION = re.compile(r"\brelocation\s*,?\s+(?:and|or)\s+(?=(?:visa\s+)?sponsorship\b)")
_VISA = re.compile(r"\bvisas?\b|\bh-?1-?b\b|\bimmigration\b|\bwork\s+(?:authori[sz]ation|permit)\b")
# a sponsor of a work visa, said so ("sponsor applicants", "sponsor for this position"), not a bare "we don't sponsor"
_VISA_CONTEXT = re.compile(rf"{_VISA.pattern}|\bsponsorship\b|\bauthori[sz]|\bemployment\b|\bcandidates?\b|"
                           r"\bapplicants?\b|\bindividuals?\b|\bforeign\b|\bcitizenship\b|\bstatus\b|"
                           r"\bfor\s+this\s+(?:position|role|job|opportunity)\b")
# a hedge, a limit, or sponsorship said the other way in the same sentence ("...for interns, but full-time hires may
# be", "...for internships; full-time roles are eligible", "We will sponsor visas, but...")
_SPONSOR_HEDGE = re.compile(r"\b(?:may|might|could|possibly|potentially|case[- ]by[- ]case|unless|except|generally|"
                            r"typically|usually|in\s+most\s+cases|not\s+always|some\s+(?:positions|roles|cases)|"
                            r"certain\s+(?:positions|roles|cases)|preferred|preferably|ideally|a\s+plus|transfers?|"
                            r"but|however|(?:is|are)\s+eligible|will\s+sponsor|we\s+sponsor|"
                            # (a need for one not held against anyone, sponsorship limited to some: "...will not be
                            # considered a negative factor", "...in hiring decisions", "...any less favorably", "...not
                            # available to contractors; employees hired directly receive sponsorship")
                            r"factors?|negative\w*|against|in\s+(?:hiring|employment|our)\s+decisions?|"
                            r"less\s+favou?rabl\w*|any\s+less|contractors?|receives?\s+(?:visa\s+)?sponsorship|"
                            r"(?<!no )(?<!no visa )(?<!no h-1b )(?<!no h1b )(?<!no immigration )sponsorship\s+is\s+"
                            r"available)\b|\?")


def _sponsors_else(sentence: str, m: re.Match[str]) -> bool:
    """Whether a match is of another thing's sponsorship: the word right before its "sponsorship" names one
    ("relocation sponsorship"), or its clause does with no visa in it ("We will not sponsor relocation", "...not
    eligible for the sign-on bonus"), or it's a family's."""
    for at in (m.start() + s.start() for s in re.finditer(r"sponsorship", m.group())):
        words = re.findall(r"[\w-]+", sentence[:at])
        if words and _SPONSORED_ELSE.fullmatch(words[-1]):
            return True
    start = sentence.rfind(";", 0, m.start()) + 1
    stop = sentence.find(";", m.end())
    clause = _ALSO_RELOCATION.sub(" ", sentence[start:stop if stop >= 0 else len(sentence)])
    return bool(_NOT_THEIRS.search(clause) or _SPONSORED_ELSE.search(clause) and not _VISA.search(clause))


def no_sponsorship_said(text: str) -> bool:
    """Whether a posting says plainly that it won't sponsor a work visa (_NO_SPONSORSHIP): in a sentence of its own,
    with no hedge in it, of a visa (not a clearance's, a license's or relocation's sponsorship), or on a line labelled
    so ("Visa Sponsorship: No", "Visa Sponsorship Offered? No"). A question, "may not sponsor", "sponsorship
    available" or a "but" says nothing."""
    text = _prepared(text)
    if _SPONSORSHIP_LINE.search(text):
        return True
    low = re.sub(r"\bu\.\s?s\.(?:\s?a\.)?", "us", text.lower())  # ("in the U.S. without sponsorship": one sentence)
    for sentence in _sentences(low):
        if _SPONSOR_HEDGE.search(sentence):
            continue
        for m in _NO_SPONSORSHIP.finditer(sentence):
            if _sponsors_else(sentence, m):
                continue
            if "sponsorship" not in m.group() and not _VISA_CONTEXT.search(sentence):
                continue  # ("We do not sponsor." alone: of what?)
            return True
    return False


_DRIVERS = re.compile(r"\b(?:driver'?s?|driving) licen[cs]e|\bcdl\b")
# the license's own "not required", not another requirement's in the same sentence
_NO_DRIVERS = re.compile(r"(?:licen[cs]e|\bcdl)(?: is| are)? not (?:\w+ )?(?:required|needed|necessary)\b|"
                         r"\bno (?:\w+ )?(?:driver|cdl)|"
                         r"\b(?:do|does) not (?:need|require) (?:a |an )?(?:valid )?(?:driver|cdl)")


START = 50  # where every opening's score starts, before what's added for it and taken off


@dataclass
class Fit:
    score: int = START
    reasons: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    blocked: bool = False  # a hard requirement the profile says isn't met
    avoided: str = ""  # the title has one of the person's titles to leave out (this one): never recommended
    held: bool = False  # not preselected until checked: its posting unread, or it's outside the area
    # what the title and the posting say of the job, for the desk's filter row (posting_facts): its level always, its
    # requirements once the posting is read. A filter hides an opening only for a fact said here that fails it
    facts: dict[str, Any] = field(default_factory=dict)
    # how the score adds up, part by part, its start among them ({"why": "posted this week", "points": 10}): they sum to
    # the score (the Job Desk shows them by each opening's score)
    parts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def recommended(self) -> bool:
        return not self.blocked and not self.held and not self.avoided and self.score >= RECOMMEND_AT

    def add(self, points: int, why: str) -> None:
        """`points` added to the score (taken off, below 0), with what for, among its parts."""
        self.score += points
        self.parts.append({"why": why, "points": points})

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "recommended": self.recommended}


# Points off each other opening at an employer the person said they're not interested in (the Job Desk's Not
# interested, for its reason "Company"): enough to take a borderline one out of the recommended, not to hide it
NOT_INTERESTED_COMPANY = 10


def not_interested_in(fit: dict[str, Any], company: str, points: int = NOT_INTERESTED_COMPANY) -> dict[str, Any]:
    """An opening's fit (Fit.to_dict()) at an employer the person said Not interested in, for reason Company: `points`
    off its score (kept within 0 to 100), said among its concerns and its parts ("you said not interested in Acme",
    -10), and recommended no longer once that takes it under RECOMMEND_AT. A fit saved before scores had parts gets
    none."""
    score = int(fit.get("score") or 0)
    lowered = max(0, score - points)
    said = f"you said not interested in {company}"
    out = {**fit, "score": lowered, "concerns": [*(fit.get("concerns") or []), said],
           "recommended": bool(fit.get("recommended")) and lowered >= RECOMMEND_AT}
    if isinstance(fit.get("parts"), list):
        out["parts"] = [*fit["parts"], {"why": said, "points": lowered - score}]
    return out


# "Worked before": an opening like the person's applications that went on to an interview or a test is placed a little
# higher in the list, one like those that didn't a little lower, from their own outcomes (outcomes.py;
# settings.learn_from_responses). Only from a group whose interviews and tests surely differ from the rest of its kind's
# (outcomes.Learned.leaning: Fisher's exact test, Holm's correction), its rate drawn toward the person's overall one as
# if it had WORKED_BEFORE_PRIOR more applications at that rate, in proportion to how many standard errors it's away
# (WORKED_BEFORE_FULL of them for the whole cap), at most WORKED_BEFORE_CAP points' worth of order either way (a tenth
# of the score's 0 to 100). The score, its colour and whether it's recommended stay as they were: only the order moves
WORKED_BEFORE_CAP = 10
WORKED_BEFORE_PRIOR = 20
WORKED_BEFORE_FULL = 2.0


def worked_before_points(group: Tally | None, overall: Tally) -> int:
    """The points of order a group's outcomes are worth (from -WORKED_BEFORE_CAP to WORKED_BEFORE_CAP): none for no
    group, one under outcomes.TEST_MIN applications, while the person's applications all went the same way (none went
    further, or all did), or up for a group with fewer than outcomes.TEST_HITS interviews or tests."""
    if group is None or group.n < TEST_MIN or not overall.n:
        return 0
    p = overall.further / overall.n
    if p <= 0 or p >= 1:
        return 0
    rate = (group.further + WORKED_BEFORE_PRIOR * p) / (group.n + WORKED_BEFORE_PRIOR)
    z = (rate - p) / math.sqrt(p * (1 - p) / (group.n + WORKED_BEFORE_PRIOR))
    points = max(-WORKED_BEFORE_CAP, min(WORKED_BEFORE_CAP, round(WORKED_BEFORE_CAP * z / WORKED_BEFORE_FULL)))
    return 0 if points > 0 and group.further < TEST_HITS else points


def worked_before(fit: dict[str, Any], learned: Learned, keys: dict[str, tuple[str, str, str]]) -> dict[str, Any]:
    """An opening's fit (Fit.to_dict()) with where what worked before places it: among the groups it's in
    (outcomes.keys_of: its job system, source, title, pay, distance) whose interviews and tests surely differ from the
    rest of their kind's (Learned.leaning), the one worth the most points either way (never two added up). Said in
    `placed` ("Placed higher: applications through Workday led to an interview or a test 6 times in 12; yours overall,
    6 in 32"), with `rank`, its score and those points: the desk's order goes by it. Its score, its parts and whether
    it's recommended stay as they were (an opening is never hidden or kept out of the queue by it), and nothing it
    fills changes. The fit as it was when no group moves it."""
    if not isinstance(fit, dict) or not isinstance(fit.get("score"), (int, float)):
        return fit
    leaning = learned.leaning()
    best: tuple[int, Tally] | None = None
    for dimension in DIMENSIONS:
        key = keys.get(dimension)
        group = learned.tally(dimension, key[0]) if key else None
        if group is None or (dimension, group.key) not in leaning:
            continue
        points = worked_before_points(group, learned.overall)
        if (points > 0) != leaning[(dimension, group.key)]:  # (only the way the difference goes)
            continue
        if points and (best is None or abs(points) > abs(best[0])):
            best = (points, group)
    if best is None:
        return fit
    points, group = best
    o = learned.overall
    times = {0: "not once", 1: "once"}.get(group.further, f"{group.further} times")
    said = (f"Placed {'higher' if points > 0 else 'lower'}: applications {group.phrase} led to an interview or a test "
            f"{times} in {group.n}; yours overall, {o.further} in {o.n}")
    return {**fit, "rank": fit["score"] + points, "placed": said}


# --------------------------------------------------------------------- profile


def target_titles(prof: Profile) -> list[str]:
    """The job titles Find jobs looks for: the person's own (preferences.titles), then the titles of the kinds of
    hourly work they chose (preferences.job_kinds: config.kind_titles); the plugin's own with neither."""
    titles = [str(t).strip() for t in listed(prof.get("preferences.titles")) if str(t).strip()]
    return titles + kind_titles(prof) or list(DEFAULT_TITLES)


AVOIDED = "which you leave out"  # (said in each concern and part a title to leave out makes)
AVOID_POINTS = 25


def target_query(prof: Profile) -> str:
    # every title (an hourly employer's openings are kept by all of them); alternatives() sends ordinary employers four
    return " | ".join(target_titles(prof))


def target_location(prof: Profile) -> str | None:
    """States named in preferences.locations ("Phoenix, AZ"), else the home state."""
    states = []
    names = sorted(US_STATES.items(), key=lambda x: -len(x[1]))  # "West Virginia" before "Virginia"
    for loc in listed(prof.get("preferences.locations")):
        m = re.search(r",\s*([A-Za-z]{2})\b", str(loc))
        if m:
            states.append(m.group(1).upper())
            continue
        padded = f" {norm(str(loc))} "  # "Phoenix, Arizona"
        states += [code for code, name in names if f" {norm(name)} " in padded][:1]
    if not states and prof.get("personal.address.state"):
        states.append(str(prof.get("personal.address.state")).strip())
    return "|".join(dict.fromkeys(states)) or None


def _month(value: Any, today: date) -> tuple[int, int] | None:
    t = str(value or "").strip().lower()
    if not t:
        return None
    if t in ("present", "current", "now", "today"):
        return today.year, today.month
    year = re.search(r"\b(19|20)\d{2}\b", t)
    if not year:
        return None
    month = 1
    for name, num in _MONTHS.items():
        if name in t:
            month = num
            break
    else:
        m = re.search(r"\b(\d{1,2})[/-](?:19|20)\d{2}\b|\b(?:19|20)\d{2}[/-](\d{1,2})\b", t)
        if m:
            month = int(m.group(1) or m.group(2))
    return int(year.group()), min(max(month, 1), 12)


def applicant_years(prof: Profile, today: date | None = None) -> float | None:
    """experience.total_years, else the sum of the work_history spans."""
    total = prof.get("experience.total_years")
    if total is not None:
        try:
            return float(total)
        except (TypeError, ValueError):
            pass
    today = today or date.today()
    months = 0
    for job in prof.get("work_history") or []:
        if not isinstance(job, dict):
            continue
        written = entry_dates(job)
        start = _month(written[0], today)
        end = _month(written[1] or "present", today)
        if start and end:
            months += max(0, (end[0] - start[0]) * 12 + end[1] - start[1])
    return round(months / 12, 1) if months else None


def applicant_degree(prof: Profile) -> str | None:
    """The person's highest degree. "Some college", or a school not finished (no degree in
    its entry), is no degree yet: counted as a high school diploma, so a posting that
    requires one above it says so. None only when the profile says nothing about schooling."""
    values = [prof.get("education.highest_degree")] + [
        e.get("degree") for e in prof.get("education_history") or [] if isinstance(e, dict)]
    # (a degree still under way isn't had yet: "Bachelor's (in progress)", or a school that ends in 2027 or "present":
    # the review of Oct 15)
    done = [prof.get("education.highest_degree")] + [
        e.get("degree") for e in prof.get("education_history") or [] if isinstance(e, dict) and not school_under_way(e)]
    for value in done:
        key = degree_key(str(value or ""))
        if key and not _PARTIAL_STUDY.search(norm(str(value))):
            return key
    education = prof.get("education")
    schooling = values + (list(education.values()) if isinstance(education, dict) else [])
    if any(str(v or "").strip() for v in schooling) or prof.get("education_history"):
        return "high_school"
    return None


def _travel_limit(value: Any) -> int | None:
    """willing_to_travel: True -> 100, False -> 0, "Yes, up to 75%" -> 75."""
    if isinstance(value, bool):
        return 100 if value else 0
    m = re.search(r"(\d{1,3})\s*%", str(value or ""))
    if m:
        return int(m.group(1))
    if re.match(r"\s*(yes|y)\b", str(value or ""), re.I):
        return 100
    if re.match(r"\s*(no|n)\b", str(value or ""), re.I):
        return 0
    return None


# --------------------------------------------------------------------- listings


def days_since(posted: str, today: date | None = None) -> int | None:
    """'Posted Today', 'Posted 3 Days Ago', 'Posted 30+ Days Ago', '2026-09-29', '09/29/2026'."""
    t = (posted or "").strip().lower()
    if not t:
        return None
    today = today or date.today()
    if "today" in t or "just posted" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = re.search(r"(\d+)(\+?)\s*(day|week|month)s?\s+ago", t)
    if m:  # "30+ Days Ago" is more than 30: none of the "this month" credit
        return int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(3)] + (1 if m.group(2) else 0)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t) or None
    try:
        if m:
            return (today - date(int(m.group(1)), int(m.group(2)), int(m.group(3)))).days
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
        if m:
            return (today - date(int(m.group(3)), int(m.group(1)), int(m.group(2)))).days
    except ValueError:
        return None
    return None


def title_level(title: str) -> int | None:
    m = _TITLE_LEVEL.search(norm(title))
    if not m:
        return None
    v = m.group(1)
    return _ROMAN.get(v) or int(v)


def _split_sections(text: str) -> tuple[str, str]:
    """(required, preferred): lines under a "Preferred ..." heading count as preferred
    until the next heading."""
    req: list[str] = []
    pref: list[str] = []
    mode = "req"
    for line in text.splitlines():
        # Markdown, as Eightfold's postings come: "## Preferred qualifications", "**Requirements:**"
        low = re.sub(r"^#+\s*|^\*\*(.*?)\*\*(:?)$", r"\1\2", line.strip().lower()).strip()
        if low and len(low) <= 70 and not re.match(r"[-*\u2022\u00b7]", low):
            if _PREF_HEADING.search(low):
                mode = "pref"
            elif _REQ_HEADING.search(low):
                mode = "req"
        (pref if mode == "pref" else req).append(line)
    return "\n".join(req), "\n".join(pref)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


_DEGREE_WORD = re.compile(r"degree|diploma|\bged\b|bachelor|master|associate|ph\.?\s?d|doctorate")
_MARKED = re.compile(rf"{_PREFERRED.pattern}|\b(required|requires?|minimum|must|mandatory)\b")


def _without_preferred(sentence: str) -> str:
    """The parts of a sentence that aren't marked preferred: "bachelor's degree required,
    master's preferred" keeps the Bachelor's. A clause without a degree of its own belongs
    to the one before, until that one says required or preferred: "bachelor's degree in
    engineering, physics, or a related field preferred" is all preferred."""
    groups: list[list[str]] = []
    closed = True
    for clause in re.split(r"\s*[;,]\s*|\s+(?:and|but|while|whereas)\s+", sentence):
        if closed or _DEGREE_WORD.search(clause):
            groups.append([])
        groups[-1].append(clause)
        # a clause that says so (required, preferred) or gives a way around the degree ends its group:
        # "relevant experience in lieu of a degree is acceptable" isn't dropped with a later
        # "field service experience preferred"
        closed = bool(_MARKED.search(clause) or _EQUIVALENT.search(clause))
    return " ".join(" ".join(g) for g in groups if not _PREFERRED.search(" ".join(g))).strip()


def requirements(text: str) -> dict[str, Any]:
    """What a posting's minimum requirements ask for, read from its text."""
    # Workday's and Oracle's curly apostrophes and non-breaking hyphens ("2\u2011year program")
    text = re.sub(r"[\u2010-\u2015]", "-", (text or "").replace("\u2019", "'").replace("\u2018", "'"))
    text = text.split(f"\n{QUESTIONS_HEADING}\n")[0]  # the application form's questions, not the job's
    required, _ = _split_sections(text)
    out: dict[str, Any] = {"degree": None, "degree_or_equivalent": False, "years": None, "clearance": False,
                           "clearance_later": False, "us_person": False, "travel": None, "shifts": False,
                           "drivers_license": False, "no_sponsorship": no_sponsorship_said(text),
                           "min_age": min_age_asked(text)}
    degree_levels: list[int] = []
    years: list[int] = []
    sentences = _sentences(required.lower())
    for i, sentence in enumerate(sentences):
        if _PREFERRED.search(sentence):
            sentence = _without_preferred(sentence)
            if not sentence:
                continue
        # (a clause saying a degree is NOT required drops that degree only: "Bachelor's degree required; an advanced
        # degree is not required" still asks the Bachelor's, the review of 0.3.187)
        asked = " ".join(c for c in _CLAUSES.split(sentence) if not _NO_DEGREE.search(c))
        levels = [_LEVEL[key] for key, pattern in _DEGREES if re.search(pattern, asked)]
        if (levels and re.search(r"degree|diploma|\bged\b|\bbs\b|\bb\.s|\ba\.a?\.?s\.|bachelor|master|associate|ph\.?d",
                                 asked)):
            degree_levels.append(min(levels))
            following = sentences[i + 1] if i + 1 < len(sentences) else ""
            # the way around it may be the next sentence: "Equivalent combination of education and
            # experience will be considered.", "In lieu of a degree, 4 additional years..."
            if _EQUIVALENT.search(sentence) or _EQUIVALENT.search(following) \
                    or re.match(r"[-\s]*or\b", following) and _EQUIVALENT.search("or " + following):
                out["degree_or_equivalent"] = True
        years += [int(y) for y in _YEARS.findall(sentence) if 0 < int(y) <= 15]
        # (not a heading that names a clearance among other things: Boeing's "Security Clearance and Export Control
        # Requirements: This position must meet U.S. export control ...", the second review of F5)
        cleared = re.sub(r"^[^:.]{0,40}clearance\s+and\s+[^:.]{0,60}:\s*", "", sentence)
        if _CLEARANCE.search(cleared) and not _NO_CLEARANCE.search(cleared):
            if _CLEARANCE_LATER.search(cleared):
                out["clearance_later"] = True
            else:
                out["clearance"] = True
        if _DRIVERS.search(sentence) and not _NO_DRIVERS.search(sentence):
            out["drivers_license"] = True
    low = (text or "").lower()
    out["us_person"] = bool(_US_PERSON.search(low) or _EAR.search(text or ""))
    travel = [int(a or b) for a, b in _TRAVEL.findall(low)]
    out["travel"] = max(travel) if travel else None
    out["shifts"] = bool(_SHIFTS.search(low))
    if degree_levels:
        level = min(degree_levels)
        out["degree"] = next(k for k, v in _LEVEL.items() if v == level)
    out["years"] = min(years) if years else None
    return out


# -------------------------------------------------------------------- the filter row's facts (the design of Oct 18, F5)
# As for pay (pay.py): only a reading that is surely the job's may hide it. For a degree or a security clearance that
# is a line the posting labels with the requirement and its strength, its value on the same line ("Education:
# Bachelor's (Required)", "Required Education: Master's", "Clearance Type: Secret", "Security Clearance Level:
# TS/SCI"), with no hedge, preference or way around it. Its sections can't be told apart surely ("Preferred Education
# and Experience", "Nice to Haves", "Bonus Points", "Plus:" all read as more requirements), so nothing else hides a job:
# what requirements() reads elsewhere is shown, marked as read from the text (the reviews of F5). A shift or travel
# hides only from its own labelled line too.

# A title's level words, read with care: "staff" only as a staff engineer, scientist or architect; "senior" not of a
# senior center, senior living or a senior companion; not a Head Start teacher, lead abatement or lead generation, an
# assistant to the principal or the CEO; and a trainee is entry level whatever else the title says
_RANK_SENIOR = re.compile(r"\b(?:senior(?!\s+(?:living|care|center|centre|services|citizens?|community|housing|"
                          r"residents?|life|day|companion))|sr|snr|staff(?=\s+(?:engineer|scientist|architect))|"
                          r"principal(?!\s+s\b)|lead(?!\s+(?:generation|abatement|free|based|paint|safe|safety|"
                          r"poisoning))|manager|mgr|director|dir|head(?!\s+start)|vp|vice president|"
                          r"chief|supervisor|supervising)\b")
_BOSS = (r"(?:(?:senior|executive|associate|lead)\s+)?(?:principal|director|vp|vice president|ceo|cfo|coo|cto|cio|"
         r"president|chief\s+\w+|manager|dean|superintendent|pastor|rabbi|head|executive director)(?:\s+of\s+\w+)?")
_TO_THE = re.compile(rf"\bto\s+(?:the\s+)?{_BOSS}(?:\s+(?:and|&)\s+(?:the\s+)?{_BOSS})*\b")
_RANK_TRAINEE = re.compile(r"\b(?:trainee|in training)\b")
_RANK_JUNIOR = re.compile(r"\b(?:early career|entry level|(?<!data )entry|junior|jr|graduate|new grad|apprentice|"
                          r"trainee)\b")
# a number at the end of a title's first part that is its level ("Accountant II", "Clerk 2"), not a shift, grade,
# building, store, route or the like ("Production Worker - Shift 2", "Teacher, Grade 5", "RN - PCU Level 2")
_LEVEL_AT_END = re.compile(r"\b(?<!shift )(?<!grade )(?<!grades )(?<!building )(?<!bldg )(?<!store )(?<!route )"
                           r"(?<!region )(?<!district )(?<!site )(?<!location )(?<!clinic )(?<!unit )(?<!room )"
                           r"(?<!post )(?<!fab )(?<!module )(?<!phase )(?<!cohort )(?<!team )(?<!area )(?<!zone )"
                           r"(?<!line )(?<!floor )(?<!station )(?<!title )(?<!pcu )(?<!icu )(?<!nicu )"
                           r"(i{1,3}|iv|v|[1-5])$")


def title_rank(title: str) -> str:
    """A job's level as its title says it: "intern", "senior" (senior, lead, staff engineer, principal, manager,
    supervisor, director..., or level III and up), "entry" (entry level, junior, graduate, apprentice, a trainee
    whatever else it says, or level I), "mid" (level II), or "" when the title doesn't say. A level is read in the
    title's first part only (before " - ", ",", "(" or "/"): its number after the work's word (title_level:
    "Technician II") or its last word ("Accountant II", "Office Assistant III"), never a shift's, a grade's or a
    building's ("Production Worker - Shift 2", "Teacher, Grade 5")."""
    n = norm(title)
    first = norm(re.split(r"\s[-–]\s|[,(/]", title, maxsplit=1)[0])
    level = title_level(first)
    if level is None and (m := _LEVEL_AT_END.search(first)):
        level = _ROMAN.get(m.group(1)) or int(m.group(1))
    if _INTERN.search(n):
        return "intern"
    if _RANK_TRAINEE.search(n):
        return "entry"
    if _RANK_SENIOR.search(_TO_THE.sub(" ", n)) or (level is not None and level >= 3):
        return "senior"
    if _RANK_JUNIOR.search(n) or level == 1:
        return "entry"
    return "mid" if level == 2 else ""


# A line labelled with a requirement: "Required Education: Master's Degree", "Clearance Type: Secret"
_LABELLED = re.compile(r"^[ \t*•·-]*([A-Za-z][A-Za-z /&'()-]{1,60}?)[ \t]*\??[ \t]*:[ \t]*(\S.*)$")
_EDUCATION_LABEL = re.compile(r"(?i)^(?:(?:required|minimum)\s+(?:education(?:al)?|degree)(?:\s+(?:level|required))?|"
                              r"(?:education(?:al)?|degree)\s+(?:\(?required\)?|requirements?)|"
                              r"(?:education(?:al)?|degree)(?:\s+level)?)$")
_STRENGTH = re.compile(r"(?i)\brequired\b|\bminimum\b|\brequirements?\b")
_CLEARANCE_LABEL = re.compile(r"(?i)^(?:required\s+(?:security\s+)?clearance|(?:security\s+)?clearance\s+(?:type|level|"
                              r"required|requirements?|level\s+required|level\s+must\s+currently\s+possess|"
                              r"level\s+must\s+be\s+able\s+to\s+obtain|status))$")
# a hedge, a preference or a way around it: never sure
_HEDGE = re.compile(r"(?i)\b(?:may|might|could|some|certain|depending|depends|future|eventually|tbd|to be determined|"
                    r"within\s+\d+\s+(?:years?|months?|days?)|after\s+hire|of\s+hire|not\s+required|not\s+mandatory|"
                    r"preferred|preferably|preference|a plus|plus|desired|desirable|nice|"
                    r"ideal(?:ly)?|bonus|advantage\w*|"
                    r"beneficial|helpful|optional|asset|welcome|favou?rabl\w*|great|recommended|valued|considered|"
                    r"strongly)\b")
_EQUIVALENT_WIDE = re.compile(r"(?i)\bor\b|\bequivalen\w*|\bin lieu\b|\bin place of\b|\bsubstitut\w*|\binstead\b|"
                              r"\bcombination\b|\bwithout a degree\b|\babsence of\b")
_NOT_SECURITY = re.compile(r"(?i)\b(?:card|fingerprint|dps|dcs|ivp|board|medical|health|tax|customs|osha|fbi|"
                           r"background|drug)\b")
_CLEARANCE_LEVEL = re.compile(r"(?i)\b(?:top secret|secret|ts|ts/sci|sci|confidential|public trust|q|l|"
                              r"yankee white)\b")
_CLEARANCE_NONE = re.compile(r"(?i)^(?:none|n/?a|no|nothing|not\b)|\b(?:not|no|none|without)\b")


def _labelled_lines(text: str) -> list[tuple[str, str, str]]:
    """A posting's labelled lines: (label, value, the next line), the label lowercased."""
    lines = [line.strip() for line in _prepared(text).splitlines() if line.strip()]
    out = []
    for i, line in enumerate(lines):
        if m := _LABELLED.match(line):
            out.append((m.group(1).strip().lower(), m.group(2).strip(), lines[i + 1] if i + 1 < len(lines) else ""))
    return out


def degree_said(text: str) -> tuple[str | None, bool]:
    """The degree a posting surely asks, and whether experience is taken instead (sure only without one: a way around
    it on the line, or the next, makes it unsure); (None, False) when nothing says it surely. Sure only from a line
    labelled with the education asked and its strength, its value on that line: "Education: Bachelor's degree
    (Required)", "Required Education: Master's Degree", "Minimum Education: Bachelor's Degree"; never with a hedge or a
    preference ("within 2 years of hire", "preferred", "a plus") or a way around it ("or equivalent experience")."""
    found: list[int] = []
    for label, value, following in _labelled_lines(text):
        if not _EDUCATION_LABEL.match(label) or not (_STRENGTH.search(label) or re.search(r"(?i)\brequired\b", value)):
            continue
        if _HEDGE.search(value) or _HEDGE.search(label) or _EQUIVALENT_WIDE.search(value) \
                or _EQUIVALENT_WIDE.search(following) and not _LABELLED.match(following):
            continue
        level = _degree_level(value.lower())
        if level is not None:
            found.append(level)
    if not found:
        return None, False
    level = min(found)
    return next(k for k, v in _LEVEL.items() if v == level), False


def _degree_level(value: str) -> int | None:
    """The lowest degree a requirement names, as requirements() reads it (a clause saying one is not required left
    out); None for none."""
    asked = " ".join(c for c in _CLAUSES.split(value) if not _NO_DEGREE.search(c))
    levels = [_LEVEL[key] for key, pattern in _DEGREES if re.search(pattern, asked)]
    if (levels and re.search(r"degree|diploma|\bged\b|\bbs\b|\bb\.s|\ba\.a?\.?s\.|bachelor|master|associate|ph\.?d",
                             asked)):
        return min(levels)
    return None


def clearance_said(text: str) -> tuple[bool, bool, bool]:
    """(asks a security clearance held now, one to be got, sure). Sure only from a line labelled with the clearance
    asked, its level on that line: "Clearance Type: Secret", "Clearance Required: Secret", "Security Clearance Level:
    TS/SCI", "Clearance Level Must Currently Possess: Secret" ("Must Be Able to Obtain": one to be got); never with a
    hedge or a preference ("may", "some assignments", "preferred"), a None, N/A or No, nor a clearance card,
    fingerprint, DPS, DCS, IVP or Board one. (False, False, False) when nothing says it surely: requirements()'s reading
    is shown, never filtered by."""
    now = later = False
    for label, value, _ in _labelled_lines(text):
        if not _CLEARANCE_LABEL.match(label) or _NOT_SECURITY.search(f"{label} {value}"):
            continue
        if _CLEARANCE_NONE.search(value) or _HEDGE.search(value) or not _CLEARANCE_LEVEL.search(value):
            continue
        if re.search(r"(?i)\bobtain|\beligib|\bable to\b", f"{label} {value}"):
            later = True
        else:
            now = True
    return now, later, now or later


# A posting's own label for its shift ("Shift: 1st Shift (United States of America)", "Shift: Nights", "Schedule:
# Days/Nights"): a line of its own, the label first. Not "Hours:" ("Hours: 40 per week; occasional evenings")
_SHIFT_LINE = re.compile(r"(?im)^[ \t*•-]*(?:work\s+)?(?:shift|shifts|shift\s+(?:schedule|type|pattern|time|details)|"
                         r"schedule|work\s+schedule)[ \t]*:[ \t]*(.{1,160})$")
_DAY_WORDS = re.compile(r"(?i)\b(?:days?|daytime|mornings?|1st|first)\b")
# a value's part that is another shift, whole ("Nights", "Swing", "3rd", "Night Job") or as a shift ("2nd shift",
# "Rotating shifts"); not "every third Saturday", "on-call rotation", "occasional evenings"
_OTHER_PART = re.compile(r"(?i)^(?:the\s+)?(?:\d+\s*x\s*\d+s?\s+)?(?:(?:nights?|overnights?|evenings?|swing|"
                         r"grave(?:yard)?|noc|mids|2nd|3rd|second|third)(?:\s+(?:shifts?|jobs?)\b.*)?|rotating|"
                         r"rotating\s+shifts?\b.*|shift\s+rotation)$")
# a shift said not to be ("no nights", "not nights", "no weekends or nights", "no night shifts")
_NOT_SHIFT = re.compile(r"(?i)\b(?:no|not|non|never|without)\s+(?:(?:\w+\s+)?(?:or|and)\s+)?(?:night|evening|overnight|"
                        r"weekend|swing|graveyard|rotating)\w*(?:\s+shifts?)?(?:\s+(?:or|and)\s+\w+)?")
# pay for a shift is no shift ("differentials paid for evenings and nights", "Evening shift differential: $2.00/hr")
_SHIFT_PAY = re.compile(r"(?i)differential|premium|\bpay\b|\bpaid\b|bonus|\$")
_ROTATING = re.compile(r"(?i)\brotat\w*\b")
# a shift in the posting's sentences: "this is a night shift position", "day shift"
_DAY_SHIFT = re.compile(r"(?i)\b(?:day|1st|first)[ -]shifts?\b")
_OTHER_SHIFT = re.compile(r"(?i)\b(?:night|overnight|evening|swing|graveyard|2nd|3rd|"
                          r"second|third|rotating)[ -]shifts?\b")


def _shift_value(value: str) -> str:
    """A shift line's value as day, other (nights, evenings, swing, a 2nd or 3rd or rotating shift), mixed (both, or a
    rotation of days and nights) or "" (neither, or any: "Any", "Varies", "All shifts")."""
    value = _NOT_SHIFT.sub(" ", re.sub(r"\([^)]*\)", " ", value))
    # (a clause about a shift's pay is no shift: "differentials paid for evenings and nights")
    value = " ; ".join(c for c in re.split(r"[;,]", value) if not _SHIFT_PAY.search(c))
    if re.match(r"(?i)\s*(?:any|all|varies|variable|various|open|flexible|n/?a|not applicable)\b", value):
        return ""
    parts = [" ".join(p.split()) for p in re.split(r"(?i)[,;/|&]|\s[-\u2013]\s|\b(?:and|or|with|plus)\b", value)]
    parts = [p for p in parts if p]
    other = any(_OTHER_PART.match(p) for p in parts)
    day = bool(_DAY_WORDS.search(value))
    if _ROTATING.search(value) and re.search(r"(?i)\bdays?\b", value) and re.search(r"(?i)\bnights?\b", value):
        return "mixed"  # ("Rotating Days/Nights", "Day/Night rotation")
    return "mixed" if day and other else "day" if day else "other" if other else ""


def shift_said(text: str) -> tuple[str, bool]:
    """A posting's shift: ("day", sure), ("other", sure) for nights, evenings, swing, rotating or a 2nd or 3rd shift,
    ("mixed", sure) when it names both, or ("", False) when it doesn't say. `sure` only from a line the posting labels
    its shift or schedule on, read with care (a "no nights" is none, "every third Saturday", "on-call rotation" and a
    shift's pay aren't shifts); one read from its sentences is shown, and never hides a job."""
    text = _prepared(text)
    for line in _SHIFT_LINE.findall(text):
        said = _shift_value(line)
        if said:
            return said, True
    text = _NOT_SHIFT.sub(" ", text)
    d, o = bool(_DAY_SHIFT.search(text)), bool(_OTHER_SHIFT.search(text))
    return ("mixed" if d and o else "day" if d else "other" if o else ""), False


# travel said as the job's, a share of its time: "up to 25% travel", "Travel: 0-25%", "Travel: Yes, 50% of the Time",
# "30-40% overnight travel"; on one line. Not "travel reimbursement", "travel budget", "Travel perks: 30% off", "401(k)
# with 100% match", "100% employer-paid", "100% free standby flights"
_NOT_TRAVEL = (r"(?![ \t]*(?:reimburs|expenses?|allowance|stipends?|pay\b|paid\b|time\b|bonus|policy|insurance|"
               r"benefits?|budget|spend|costs?|claims?|booking|agents?|nurses?|coordinat|perks?|discounts?|"
               r"privileges|arrangements|management|desk|accident|and\s+expense|&))")
_NOT_TRAVEL_AFTER = (r"(?![ \t]*(?:off\b|discounts?|match|paid|covered|reimburs\w*|free\b|employer|employee|vested|"
                     r"commission|coverage|compliance|accuracy|satisfaction|optional|higher|of[ \t]+(?:mileage|airfare|"
                     r"costs?|expenses?|the[ \t]+irs)))")
_TRAVEL_SAID = re.compile(
    rf"(?i)(?:(\d{{1,3}})[ \t]*%?[ \t]*(?:-|to)[ \t]*)?(\d{{1,3}})[ \t]*%[ \t]*(?:of[ \t]+(?:the[ \t]+|your[ \t]+)?"
    rf"time[ \t]+)?(?:(?:domestic|international|overnight|business|regional|local|and|or|/)[ \t]*)*"
    rf"travel(?:ing|ling)?\b{_NOT_TRAVEL}|"
    rf"\btravel(?:ing|ling)?(?:[ \t]+(?:required|requirements?|expectations?|percentage(?:[ \t]+required)?|percent|"
    rf"amount|is[ \t]+required(?:[ \t]+at)?))?[ \t]*(?::|-|–|is|of|requires?|at)?[ \t]*(?:yes[ \t]*,?[ \t]*)?"
    rf"(?P<more>>=?|≥|more[ \t]+than|over|at[ \t]+least)?"
    rf"(?:up[ \t]+to|approximately|approx\.?|about|around|roughly|less[ \t]+than|under|<|~)?"
    rf"[ \t]*(?:(\d{{1,3}})[ \t]*%?[ \t]*(?:-|to)[ \t]*)?(\d{{1,3}})[ \t]*%{_NOT_TRAVEL_AFTER}")


def _prepared(text: str) -> str:
    """A posting's text as requirements() reads it: plain apostrophes and hyphens, without the application's
    questions."""
    text = re.sub(r"[‐-―]", "-", (text or "").replace("’", "'").replace("‘", "'"))
    return text.split(f"\n{QUESTIONS_HEADING}\n")[0]


def travel_said(text: str) -> int | None:
    """The most travel a posting says the job asks, as a share of its time ("up to 25% travel", "Travel: 0-25%": 25;
    "Travel: >25%": 26), or None when it doesn't say it so."""
    found = [int(m.group(2) or m.group(5)) + (1 if m.group("more") else 0)
             for m in _TRAVEL_SAID.finditer(_prepared(text))]
    found = [n for n in found if 0 <= n <= 101]
    return min(max(found), 100) if found else None


def posting_facts(title: str, req: dict[str, Any] | None = None, text: str = "") -> dict[str, Any]:
    """What an opening says of itself, for the desk's filter row (the design of Oct 18, F5): its `level` from its title
    (title_rank) always; once its posting is read (`req`, requirements() of its `text`), `read`, its degree (`degree`,
    None when none is asked; `degree_or_equivalent` when experience is taken instead; `degree_sure` when degree_said
    reads it surely, else requirements()'s reading, shown only), its security clearance (`clearance` held now,
    `clearance_later` to be got; `clearance_sure` from clearance_said, else requirements()'s reading, shown only), its
    travel (`travel`, a share of its time; `travel_sure` when said as the job's), its shift (`shift`: day, other,
    mixed or ""; `shift_sure` from its own shift line) and whether it says it won't sponsor a work visa
    (`no_sponsorship`). A filter hides an opening only for a fact said and sure that
    fails it; an unread posting says none of these, and stays."""
    out: dict[str, Any] = {"level": title_rank(title)}
    if req is None:
        return out
    travel = travel_said(text)
    shift, shift_sure = shift_said(text)
    degree, instead = degree_said(text)
    now, later, clearance_sure = clearance_said(text)
    out.update({"read": True,
                "degree": degree or req["degree"],
                "degree_or_equivalent": instead if degree else req["degree_or_equivalent"],
                "degree_sure": degree is not None,
                "clearance": now or (not clearance_sure and req["clearance"]),
                "clearance_later": later or (not clearance_sure and req["clearance_later"]),
                "clearance_sure": clearance_sure,
                "travel": travel if travel is not None else req["travel"], "travel_sure": travel is not None,
                "shift": shift, "shift_sure": shift_sure,
                # (said plainly, or not at all: no_sponsorship_said)
                "no_sponsorship": bool(req.get("no_sponsorship"))})
    return out


def _hourly_said(figure: float) -> str:
    """"$18 an hour" or "$18.50 an hour"."""
    return f"${figure:.0f} an hour" if figure == int(figure) else f"${figure:.2f} an hour"


def score_listing(listing: dict[str, Any], prof: Profile, description: str = "",
                  today: date | None = None) -> Fit:
    fit = Fit()
    fit.facts = posting_facts(listing.get("title") or "")
    fit.parts.append({"why": "start", "points": fit.score})
    title = listing.get("title") or ""
    n = norm(title)
    targets = target_titles(prof)
    # the titles the desk added for the kinds of hourly work the person chose: its words, not theirs, so each is the
    # posting's job or it isn't (search.hourly_title_matches), and only the person's own titles can be near one
    for_kinds = {t.casefold() for t in kind_titles(prof)}
    hit = target_hit(title, targets, for_kinds)
    if hit:
        fit.add(25, f"title matches “{hit}”")
        fit.reasons.append(f"title matches “{hit}”")
    elif _near_target(title, [t for t in targets if t.casefold() not in for_kinds]):
        # near one ("Field Engineer" for field service, "Recruiting Coordinator" for Recruiter)
        fit.add(5, "title near one of yours")
    else:  # even fresh, nearby and qualified, not what the person looks for: shown, not preselected
        fit.add(-25, "not one of your target titles")
        fit.concerns.append("not one of your target titles")
    # a title the person leaves out (preferences.avoid_titles, the What and where window): shown under All, never
    # recommended (the design of Oct 18, F4)
    if avoided := avoided_title(title, prof.avoid_titles):
        fit.add(-AVOID_POINTS, f"title has “{avoided}”, {AVOIDED}")
        fit.avoided = avoided
        fit.concerns.append(f"title has “{avoided}”, {AVOIDED}")

    years = applicant_years(prof, today)
    level = title_level(title)
    if _INTERN.search(n):
        fit.add(-40, "internship")
        fit.concerns.append("internship")
    elif _SENIOR.search(n):
        if years is None or years < 5:
            fit.add(-20, "senior-level role")
            fit.concerns.append("senior-level role"
                                + (f"; you have about {years:g} years" if years is not None else ""))
    elif level and level >= 3:
        if years is None or years < 4:
            fit.add(-10, f"level {level} role")
            fit.concerns.append(f"level {level} role"
                                + (f"; you have about {years:g} years" if years is not None else ""))
    elif _JUNIOR.search(n) or level == 1:
        if years is None or years < 3:
            fit.add(8, "entry-level role")
            fit.reasons.append("entry-level role")

    days = days_since(listing.get("posted") or "", today)
    if days is not None:
        if days <= 7:
            fit.add(10, "posted this week" if days else "posted today")
            fit.reasons.append("posted this week" if days else "posted today")
        elif days <= 30:
            fit.add(4, "posted this month")
        elif days > 60:
            fit.add(-5, "posted over two months ago")
            fit.concerns.append("posted over two months ago")

    cities = [norm(str(c).split(",")[0]) for c in prof.get("preferences.locations") or []]
    where = norm(listing.get("location") or "")
    # (whole words: "Phoenixville, PA" isn't in Phoenix: the review of Oct 15)
    city = next((c for c in cities if c and re.search(rf"\b{re.escape(c)}\b", where)), None)
    if city:
        fit.add(5, f"in {city.title()}")
        fit.reasons.append(f"in {city.title()}")
    elif far := _far_place(listing.get("location") or "", cities):
        if prof.get("preferences.willing_to_relocate") is False:  # shown, not preselected
            fit.add(-25, f"in {far}, away from the places you named")
            fit.blocked = True
            fit.concerns.append(f"in {far}, away from the places you named (and you'd rather not relocate)")
        else:
            fit.add(-5, f"in {far}, away from the places you named")
            fit.concerns.append(f"in {far}, away from the places you named")
    for note in listing.get("notes") or []:
        fit.concerns.append(note)
    # pay: a plus where it reaches what the person wants; never a minus, and nothing for pay not listed
    desired = pay.desired_yearly(prof.get("preferences.desired_salary"))
    hourly = pay.desired_hourly(prof.get("preferences.desired_hourly"))
    listed = pay.from_fields(listing)  # (only a sure pay: one read from the words may be wrong)
    if listed is not None and listed.sure and listed.listed:
        said = ""
        if hourly and listed.period == "hour":  # (an hourly opening against the hourly pay wanted: one plus at most)
            top = listed.max if listed.max is not None else listed.min
            if top is not None and top >= hourly:
                said = f"pay meets your desired {_hourly_said(hourly)}"
        elif desired:
            if pay.meets(listed, desired):
                said = f"pay meets your desired ${desired:,.0f}"
        elif hourly and pay.meets(listed, hourly * pay.YEARLY["hour"]):  # (over a year, for ranking only)
            said = f"pay meets your desired {_hourly_said(hourly)}"
        if said:
            fit.add(5, said)
            fit.reasons.append(said)

    _score_schedule(fit, listing, prof)
    if description:
        req = requirements(description)
        _score_requirements(fit, req, prof, years)
        _score_age(fit, req, prof)
        fit.facts = posting_facts(title, req, description)
    kept = max(0, min(100, fit.score))
    if kept != fit.score:  # (said among the parts too: they sum to the score)
        fit.add(kept - fit.score, "kept within 0 to 100")
    return fit


def _score_requirements(fit: Fit, req: dict[str, Any], prof: Profile, years: float | None) -> None:
    mine = applicant_degree(prof)
    if req["degree"] and req["degree"] != "high_school":
        asked = _DEGREE_NAME[req["degree"]]
        if mine and _LEVEL[mine] < _LEVEL[req["degree"]]:
            if req["degree_or_equivalent"]:
                fit.add(-6, f"asks for {asked} or equivalent experience")
                fit.concerns.append(f"asks for {asked} or equivalent experience (you have {_DEGREE_NAME[mine]})")
            else:  # a requirement not met: shown, not preselected
                fit.add(-25, f"requires {asked}")
                fit.blocked = True
                fit.concerns.append(f"requires {asked} (you have {_DEGREE_NAME[mine]})")
        elif mine:
            fit.add(5, f"your degree meets the minimum ({asked})")
            fit.reasons.append(f"your degree meets the minimum ({asked})")
    if req["years"] is not None and years is not None:
        if req["years"] > years + 0.5:
            fit.add(-12, f"asks for {req['years']}+ years")
            fit.concerns.append(f"asks for {req['years']}+ years (you have about {years:g})")
            # far short (10+ asked of about 5): shown, not preselected; unless the years are the other
            # way to a degree the applicant has ("a Bachelor's or 4 years")
            degree_instead = req["degree_or_equivalent"] and mine and req["degree"] and \
                _LEVEL[mine] >= _LEVEL[req["degree"]]
            fit.blocked = (fit.blocked
                           or (req["years"] >= years + 3 and req["years"] > years * 1.5 and not degree_instead))
        else:
            fit.add(5, f"you have the {req['years']}+ years it asks for")
            fit.reasons.append(f"you have the {req['years']}+ years it asks for")
    clearance = str(prof.get("work_authorization.security_clearance") or "").strip().lower()
    if req["clearance"] and clearance in ("", "none", "no", "n/a"):
        fit.add(-30, "requires an active security clearance")
        fit.blocked = True
        fit.concerns.append("requires an active security clearance")
    # a posting that says plainly it won't sponsor a work visa, for a person who needs one: shown, not preselected (the
    # design of Oct 18, F7). Ranking only: no application's question is answered from it
    if req.get("no_sponsorship") and prof.get("work_authorization.requires_sponsorship") is True:
        fit.add(-30, "says it won't sponsor a work visa")
        fit.blocked = True
        fit.concerns.append("says it won't sponsor a work visa (your profile says you need sponsorship)")
    if req["us_person"]:
        us_person = prof.get("work_authorization.us_person")
        if us_person is False:
            fit.add(-40, "export-controlled: U.S. persons only")
            fit.blocked = True
            fit.concerns.append("export-controlled: U.S. persons only")
        elif us_person is None:
            fit.concerns.append("export-controlled role: check that you count as a U.S. person")
    limit = _travel_limit(prof.get("preferences.willing_to_travel"))
    if req["travel"] and limit is not None and req["travel"] > limit:
        fit.add(-10, f"up to {req['travel']}% travel")
        fit.concerns.append(f"up to {req['travel']}% travel (you said {limit}%)")
    if req["shifts"] and prof.get("preferences.flexible_schedule") is False:
        fit.add(-5, "shift, weekend or on-call work")
        fit.concerns.append("shift, weekend or on-call work")
    if req["drivers_license"] and prof.get("personal.drivers_license") is False:
        fit.add(-15, "requires a driver's license")
        fit.concerns.append("requires a driver's license")


def _schedule_wanted(value: Any) -> str:
    """"full" or "part" from `preferences.schedule_type` as people write it ("Full time", "FT", "part-time", "PT"),
    else "" (either, any, empty or anything else: not said)."""
    said = re.sub(r"[\s_-]+", " ", str(value or "").strip().lower())
    return {"full time": "full", "ft": "full", "part time": "part", "pt": "part"}.get(said, "")


def _opening_kind(listing: dict[str, Any]) -> str:
    """"full" or "part" where the listing's title and employment type say exactly one of them, else ""."""
    said = re.sub(r"_", " ", f"{listing.get('title') or ''} {listing.get('employment_type') or ''}".lower())
    if _BOTH_TIMES.search(said):
        return ""
    part = bool(_PART_TIME.search(said)) and not (_NOT_PART_TIME.search(said) and "part" not in said)
    full = bool(_FULL_TIME.search(said))
    return "part" if part and not full else "full" if full and not part else ""


def _is_overnight(listing: dict[str, Any]) -> bool:
    """Whether the title or employment type says plainly that the work is overnight (not as a choice)."""
    said = re.sub(r"_", " ", f"{listing.get('title') or ''} {listing.get('employment_type') or ''}".lower())
    return bool(_OVERNIGHT.search(said)) and not _SHIFT_CHOICE.search(said)


def _score_schedule(fit: Fit, listing: dict[str, Any], prof: Profile) -> None:
    """Full time against part time, and overnight work against the availability: each a requirement not met, shown, not
    preselected. Ranking only: no application's question is answered from it."""
    wanted = _schedule_wanted(prof.get("preferences.schedule_type"))
    kind = _opening_kind(listing)
    if wanted and kind and wanted != kind:
        said = "full" if wanted == "full" else "part"
        fit.add(-15, f"{kind} time work")
        fit.blocked = True
        fit.concerns.append(f"{kind} time (you want {said} time)")
    grid = _availability_grid(prof.get("preferences.availability"))
    if grid is not None and not any("overnight" in times for times in grid.values()) and _is_overnight(listing):
        fit.add(-15, "overnight work")
        fit.blocked = True
        fit.concerns.append("overnight work (your availability has no overnights)")


def _score_age(fit: Fit, req: dict[str, Any], prof: Profile) -> None:
    """An age the posting asks (18 or 21) against what the profile says: not met, shown, not preselected; not said
    for 21, only a concern. Ranking only."""
    asked = req.get("min_age")
    if asked not in (18, 21):
        return
    if prof.get("work_authorization.over_18") is False or (
            asked == 21 and prof.get("work_authorization.over_21") is False):
        fit.add(-40, f"asks for {asked} or older")
        fit.blocked = True
        fit.concerns.append(f"asks for {asked} or older")
    elif asked == 21 and prof.get("work_authorization.over_21") is None:
        fit.concerns.append("asks for 21 or older: check that you are")


# --------------------------------------------------------------------- whole list

Search = Callable[[str, str | None, int], Awaitable[dict[str, Any]]]
Fetch = Callable[[str], Awaitable[Posting]]


async def _read(item: dict[str, Any], ways: list[tuple[Fetch, str]],
                slot: contextlib.AbstractAsyncContextManager[Any] | None = None,
                asked: list[str] | None = None, gave: list[str] | None = None) -> Posting | None:
    """A listing's posting by the first of `ways` (a reader and an address) that reads one with
    its text; a page that answers with a menu and no posting (one that builds itself with
    script) only when none does. Read from another address, it's still applied for where the
    listing links (a Jibe site's page describes an iCIMS posting). `slot`: the reads at once (recommend's six), taken
    for each address tried. `asked`: each address a request went to is added (none where its data centre was resting,
    so it can be tried later). `gave`: the address that gave a posting with its text is added.
    A posting on a site a search paced (search.pace) is read in that site's turn, a quick burst drawing a security
    check, and takes no slot: its turn is its limit, and waiting it must not hold up the other sites' reads. One on
    a Workday data centre that has answered 429 waits for that data centre's turn too (centre_place), and keeps its
    slot."""
    short = None
    for reader, url in ways:
        with contextlib.suppress(Exception):
            if resting_long(url) is not None:
                continue  # (its data centre asked to be left longer than a read waits: not asked)
            in_turn = await pace(url, centre=False)
            async with contextlib.nullcontext() if in_turn or slot is None else slot:
                async with centre_place(url) as may_go:  # (its slot in hand, so the read starts when its turn comes)
                    if not may_go:
                        continue
                    if asked is not None:
                        asked.append(url)
                    try:
                        posting = await reader(url)
                    except Exception as e:
                        if "HTTP 429" in str(e):  # (a Workday data centre's refusal: it rests, for the searches too)
                            rest_workday(url)
                        raise
            if url != item["url"] or sent_elsewhere(posting) and not titled(
                    posting, str(item.get("title") or "")):  # (a careers home's first Apply is another job's)
                posting.apply_url = item["url"]
            if _has_text(posting):
                if gave is not None:
                    gave.append(url)
                return posting
            short = short or posting
    return short


async def read_again(item: dict[str, Any], reader: Fetch) -> Posting | None:
    """A listing's posting read once more by its own address, as a search reads one (_read: the site's pace and its
    Workday data centre's turn). None where nothing was read."""
    return await _read(item, [(reader, item["url"])])


def reread(prof: Profile, row: dict[str, Any], posting: Posting, location: str | None,
           keep: bool = False) -> tuple[dict[str, Any], str]:
    """`row`, a listed opening, with its posting as read again just now: scored and held by its new words, as a search
    would (_listed). And where the words it had would still be preselected and the new ones are not, what they now say
    ("" otherwise). `keep`: its text is kept for the next search too, in place of the one it had. Where it is applied to
    stays as it was: never an address the page gives now."""
    posting.apply_url = str((row.get("posting") or {}).get("apply_url") or "")
    if keep:
        _Postings(config.never_submit()).put(row["url"], posting, plain=True)
    before = with_last_posting(prof, row, row, location)["fit"] if row.get("posting") else {}
    item = {**row}
    item.pop("posting_kept", None)
    _with_posting(item, posting)
    item["fit"] = score_listing(item, prof, posting.description)
    now = _listed([item], location)[0]
    if not before.get("recommended") or now["fit"]["recommended"]:
        return now, ""
    new = [c for c in now["fit"]["concerns"] if c not in before["concerns"]]
    return now, "; ".join(new) or "it fits what you look for less than it did"


def _has_text(posting: Posting | dict[str, Any] | None) -> bool:
    text = posting.get("description", "") if isinstance(posting, dict) else posting.description if posting else ""
    return len(str(text).strip()) >= MIN_POSTING_TEXT


READ_AT_MOST = 150  # postings read per search: every one that would be preselected, up to this
READS_AT_ONCE = 6
HARD_READS = 10  # postings read the hard way (the desk's browser, shared with applications) per search
MIN_POSTING_TEXT = 200  # less than this, and the page held no posting (it builds itself with script)


class _Slots:
    """`n` places at once, each given to the waiter with the lowest priority (a tuple), not the first to come: the
    posting read next is always the best one found so far."""

    def __init__(self, n: int) -> None:
        self.free = n
        self.waiting: list[tuple[Any, int, asyncio.Future]] = []
        self.count = itertools.count()  # (ties keep the order they came in)

    async def take(self, priority: Any) -> None:
        if self.free and not self.waiting:
            self.free -= 1
            return
        turn: asyncio.Future = asyncio.get_running_loop().create_future()
        heapq.heappush(self.waiting, (priority, next(self.count), turn))
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():  # (given its place just as it was stopped: passed on)
                self.give_back()
            raise

    def give_back(self) -> None:
        while self.waiting:
            turn = heapq.heappop(self.waiting)[2]
            if not turn.done():
                turn.set_result(None)
                return
        self.free += 1


class _Place:
    """A place among _Slots, taken at `priority`: entered once for each request."""

    def __init__(self, slots: _Slots, priority: Any) -> None:
        self.slots, self.priority = slots, priority

    async def __aenter__(self) -> None:
        await self.slots.take(self.priority)

    async def __aexit__(self, *exc: object) -> None:
        self.slots.give_back()


def _order(item: dict[str, Any]) -> tuple[Any, ...]:
    """The order one employer's openings come in, best first, the same however its search answered."""
    return (-item["fit"].score, item.get("company", ""), not item.get("title_match", True), item.get("title", ""),
            item.get("url", ""))


def _ranked(items: list[dict[str, Any]], home: Any) -> dict[str, tuple[bool, bool, bool]]:
    """url -> what is read first, before the score: (not one that would be preselected, the same job as a nearer one
    (same_job.py: those are read last), not its employer's best). Each employer's best comes before any other opening,
    so it is certain to be read however the other employers answer; the rest go by score."""
    from . import places
    from .same_job import group_openings  # (same_job reads this module)

    by_company: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_company.setdefault(item.get("company", ""), []).append(item)
    out: dict[str, tuple[bool, bool, bool]] = {}
    for mine in by_company.values():
        mine = sorted(mine, key=_order)
        rows = [{**i, "fit": {"score": i["fit"].score},
                 "miles": places.away(home, i.get("location")) if home else None} for i in mine]
        others = {url for url, said in group_openings(rows, {i["url"]: str(i.get("employment_type") or "")
                                                             for i in mine}).items() if said["place"] > 0}
        seen: set[tuple[bool, bool]] = set()
        for item in mine:
            tier = (not item["fit"].recommended, item["url"] in others)
            out[item["url"]] = (*tier, tier in seen)
            seen.add(tier)
    return out


@dataclass
class Progress:
    """What a search has found so far (recommend's on_progress): the employers that have answered (name -> its error,
    "" for none), how many are searched, and `rows()`, their openings as the finished search would list them, those
    whose postings aren't read yet held."""
    answered: dict[str, str]
    total: int
    rows: Callable[[], list[dict[str, Any]]]
    query: str = ""
    location: str | None = None
    refused: set[str] = field(default_factory=set)  # the employers whose site refused the search


POSTINGS_KEPT = 7 * 86400  # seconds a posting's text is kept: a second search reads only the new ones
POSTINGS_MOST = 2000  # posting texts kept at most; the oldest go


class _Postings:
    """The text of postings read, a week, one file each in the desk's folder (written whole), so the next search asks a
    site only for those it hasn't read. An unreadable or old file is none; a failure to write is passed over. Never
    with JOB_APPLY_NEVER_SUBMIT=1 (the live check reads the sites)."""

    def __init__(self, off: bool) -> None:
        self.off = off
        self.plain: set[str] = set()  # the addresses a plain read gave the posting of, this search or when it was kept

    def _file(self, url: str) -> Path:
        return config.postings_kept_path() / (hashlib.sha256(url.encode("utf-8")).hexdigest()[:40] + ".json")

    def get(self, url: str) -> Posting | None:
        """The posting kept for this address, or None; whether a plain read gave it is added to `plain`."""
        if self.off:
            return None
        try:
            entry = json.loads(self._file(url).read_text(encoding="utf-8"))
            if not 0 <= sites._today() - entry["at"] <= POSTINGS_KEPT or entry["url"] != url:
                return None
            posting = Posting(**entry["posting"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None
        if not _has_text(posting):
            return None
        if entry.get("plain") is True:
            self.plain.add(url)
        return posting

    def put(self, url: str, posting: Posting, plain: bool = False) -> None:
        """Keep it. `plain`: a plain read of `url` itself gave it (not the employer's own page, nor the browser)."""
        if self.off or not _has_text(posting):
            return
        with contextlib.suppress(OSError, TypeError, ValueError):
            config.ensure_home()
            config.postings_kept_path().mkdir(exist_ok=True)
            config.write_text_atomic(self._file(url), json.dumps(
                {"url": url, "at": sites._today(), "plain": plain, "posting": posting.to_dict()}))

    def trim(self) -> None:
        """Let the old go: those older than POSTINGS_KEPT, then the oldest past POSTINGS_MOST."""
        if self.off:
            return
        with contextlib.suppress(OSError):
            files = sorted(config.postings_kept_path().glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
            cut = time.time() - POSTINGS_KEPT
            for n, file in enumerate(files):
                if n >= POSTINGS_MOST or file.stat().st_mtime < cut:
                    file.unlink()


class _Reading:
    """The postings of one search, read while the employers are still being searched: the best found so far first,
    READS_AT_ONCE at once. One is read early only where it is certain to be read at the end too, whatever the employers
    still to answer say, so a search asks no more than one read at the end would."""

    def __init__(self, prof: Profile, today: date | None, query: str, location: str | None, fetch: Fetch,
                 on_progress: Callable[[Progress], None] | None, keep: bool = False) -> None:
        from . import places

        self.prof, self.today, self.query, self.location = prof, today, query, location
        self.fetch, self.on_progress = fetch, on_progress
        self.home = places.home(prof)[0]
        self.slots = _Slots(READS_AT_ONCE)
        self.expected: dict[str, set[str]] = {}  # employer -> the shared hosts its search asks
        self.answered: dict[str, str] = {}
        self.items: list[dict[str, Any]] = []  # the answered employers' openings, scored
        self.wanted: set[str] = set()  # the employers with an opening that would be preselected
        self.refused: set[str] = set()  # (search.Watch.refused: a site that turned the search away isn't asked on)
        self.early: dict[str, tuple[dict[str, Any], tuple[Any, ...]]] = {}  # url -> (opening, priority), not started
        self.tasks: dict[str, asyncio.Task] = {}
        self.posts: dict[str, Posting | None] = {}  # url -> what reading it gave
        self.kept = _Postings(not keep or config.never_submit())  # (a reader of the caller's own is asked as ever)
        self.from_keep: set[str] = set()  # (read from the desk's folder: read again before it's applied to)
        # (the reads run as the search itself would not: never paced or timed as the employer's task that found one)
        self.context = contextvars.copy_context()

    def expect(self, shared: dict[str, set[str]]) -> None:
        self.expected = dict(shared)
        self.said()

    def found(self, name: str, rows: list[dict[str, Any]], error: str) -> None:
        items = [{**r, "fit": score_listing(r, self.prof, today=self.today)} for r in rows]
        self.answered[name] = error
        self.items.extend(items)
        for item in items:  # (a text read in the last week costs no request: shown at once, never held meanwhile)
            if item["url"] not in self.posts and (kept := self.kept.get(item["url"])) is not None:
                self.from_keep.add(item["url"])
                self.posts[item["url"]] = kept
            if item["url"] in self.posts:
                self.take(item, self.posts[item["url"]])
        ranks = _ranked(items, self.home)
        for item in items if name not in self.refused else []:
            rank = ranks[item["url"]]
            if not any(rank):  # (its employer's best, to be preselected: only that one is certain so far)
                self.wanted.add(name)
                if item["url"] not in self.tasks and item["url"] not in self.posts:
                    self.early[item["url"]] = (item, (*rank, *_order(item)))
        self.start_certain()
        self.said()

    def start_certain(self) -> None:
        """Read now each employer's best opening, where it will be among the READ_AT_MOST read however the employers
        still to answer turn out: no more employers have, or may have, one than that. Never one on a host an employer
        still to be searched shares: the reads wait for that host's searches."""
        pending = [n for n in self.expected if n not in self.answered]
        if len(self.wanted) + len(pending) > READ_AT_MOST:
            return
        busy = {host for n in pending for host in self.expected[n]}
        for url, (item, priority) in sorted(self.early.items(), key=lambda x: x[1][1]):
            if shared_host(url) not in busy:
                del self.early[url]
                self.tasks[url] = self.context.run(asyncio.get_running_loop().create_task, self.read(item, priority))

    async def read(self, item: dict[str, Any], priority: tuple[Any, ...]) -> None:
        asked: list[str] = []
        if (posting := self.kept.get(item["url"])) is not None:  # (no request, so no turn and no slot)
            self.from_keep.add(item["url"])
            self.posts[item["url"]] = posting
            self.take(item, posting)
            self.said()
            return
        ways = [(self.fetch, item["url"]),
                *([(self.fetch, item["company_url"])] if item.get("company_url") else [])]
        gave: list[str] = []
        posting = await _read(item, ways, _Place(self.slots, priority), asked, gave)
        if gave == [item["url"]]:
            self.kept.plain.add(item["url"])
        if posting is not None:
            self.kept.put(item["url"], posting, gave == [item["url"]])
        if posting is not None or asked:  # (not asked, its data centre resting: tried again at the end)
            self.posts[item["url"]] = posting
            self.take(item, posting)
            self.said()

    def take(self, item: dict[str, Any], posting: Posting | None) -> None:
        if posting is None:  # an unreadable posting keeps its title-based score
            return
        if item["url"] in self.from_keep:
            item["posting_kept"] = True
        if item["url"] in self.kept.plain:
            item["read_plain"] = True  # (so an address that no longer gives it says it's gone: Desk.still_posted)
        _with_posting(item, posting)
        item["fit"] = score_listing(item, self.prof, posting.description, self.today)

    def said(self) -> None:
        if self.on_progress is not None:
            items = self.items
            self.on_progress(Progress(dict(self.answered), len(self.expected),
                                      lambda: _listed([{**i, "fit": copy.deepcopy(i["fit"])} for i in items],
                                                      self.location), self.query, self.location, self.refused))

    async def stop(self) -> None:
        for task in self.tasks.values():
            task.cancel()
        if self.tasks:
            await asyncio.wait(self.tasks.values())


def _with_posting(item: dict[str, Any], posting: Posting) -> None:
    """Put a posting read into its opening, with what it says that the list didn't. Changes `item`."""
    item["posting"] = {k: getattr(posting, k) for k in
                       ("title", "location", "description", "apply_url", "salary", "employment_type",
                        "posted_at", "external_id", "ats", "seen", *pay.FIELDS, *workplace.FIELDS)}
    if posting.pay_period and not item.get("pay_period"):  # (the opening's pay: shown on the desk, and scored)
        item.update({k: getattr(posting, k) for k in pay.FIELDS})
    if workplace.better(vars(posting), item):  # (where it's done, as the posting says it better than the list)
        item.update({k: getattr(posting, k) for k in workplace.FIELDS})
    if not str(item.get("posted") or "").strip() and posting.posted_at:
        item["posted"] = posting.posted_at  # the list didn't say when (EY's, iCIMS portals'); the posting does


def with_last_posting(prof: Profile, row: dict[str, Any], last: dict[str, Any],
                      location: str | None) -> dict[str, Any]:
    """A listed opening whose posting isn't read yet, shown by the posting it had in the last list (`last`): scored
    against the profile again, and held as the finished search would hold it (_listed: a posting that says another
    town, or held too little text)."""
    item = {**row, "posting": last["posting"], **({"read_plain": True} if last.get("read_plain") else {})}
    item["fit"] = score_listing(item, prof, str(last["posting"].get("description") or ""))
    return _listed([item], location)[0]


def rank_again(prof: Profile, listings: list[dict[str, Any]], location: str | None,
               today: date | None = None) -> list[dict[str, Any]]:
    """Openings already listed, scored, held and ordered again against the profile as it is now (a setup finished
    after they were found), from what was read of each: no request. `listings` stays as it was (the desk runs this in a
    thread: some 4 seconds for 500 openings read)."""
    items = [{**r, "fit": score_listing(r, prof, str((r.get("posting") or {}).get("description") or ""), today)}
             for r in listings]
    return _listed(items, location)


def _listed(items: list[dict[str, Any]], location: str | None) -> list[dict[str, Any]]:
    """The openings as listed: one whose posting wasn't read, or says it's elsewhere, held; best first; each fit a
    dict. Changes them."""
    terms = location_terms(location)
    for item in items:
        fit = item["fit"]
        if "posting" not in item or not _has_text(item["posting"]):
            if fit.score >= RECOMMEND_AT and not fit.blocked and not fit.avoided:
                fit.held = True
                fit.concerns.append("posting not read yet: its requirements are unchecked" if "posting" not in item
                                    else "the posting's text couldn't be read: its requirements are unchecked")
            continue
        where = item["posting"].get("location") or ""
        # (never for a posting the site's own area filter found, whose place it names by the facility: Banner's)
        if where and not item.get("in_area") and location_matches(where, terms) is False \
                and location_matches(item.get("location") or "", terms) is not True:
            fit.held = True
            fit.concerns.append(f"the posting says it's in {where}")
    items.sort(key=lambda x: (-x["fit"].score, x.get("company", ""), x.get("title", "")))
    for item in items:
        item["fit"] = item["fit"].to_dict()
    return items


KEEP_DAYS = 7  # the days a failed search's openings stay, from the last search that answered


def keep_last(prof: Profile, before: list[dict[str, Any]], rows: list[dict[str, Any]], failed: Collection[str],
              before_at: float | None, location: str | None, today: date | None = None) -> list[dict[str, Any]]:
    """The openings of `before` (the last search's, of the same titles and places) to keep beside `rows` (this
    one's): those of an employer whose search failed, wholly or in part (`failed`, by name), that this one didn't
    find, each marked "as_of" the time its site last answered (`before_at` where it has none yet), for KEEP_DAYS.
    Scored again against the profile as it is now; one of a title the person has since set aside is left out."""
    failed = {name.casefold() for name in failed}
    found = {r["url"] for r in rows}
    now = time.time()
    kept = []
    for row in before:
        if str(row.get("company") or "").casefold() not in failed or row["url"] in found:
            continue
        said = row.get("as_of") or row.get("seen_at") or before_at
        as_of = float(said) if isinstance(said, int | float) else now
        if now - as_of > KEEP_DAYS * 86400:
            continue
        item = {**row, "as_of": as_of}
        text = str((row.get("posting") or {}).get("description") or "")
        item["fit"] = score_listing(item, prof, text, today)
        if not item["fit"].avoided:
            kept.append(item)
    return _listed(kept, location)


async def recommend(prof: Profile, search: Search, limit_per_company: int = 10, read_postings: int = 30,
                    fetch: Fetch = fetch_posting, today: date | None = None,
                    fetch_hard: Fetch | None = None, *, on_progress: Callable[[Progress], None] | None = None,
                    busy: Callable[[], bool] | None = None,
                    rank: Callable[[str], int] | None = None) -> dict[str, Any]:
    """Search every employer for the profile's target titles and area, score each listing,
    then read the postings (the top `read_postings`, and every one that would be preselected)
    to check their requirements: each by its own address, else its page on the employer's own
    site, else `fetch_hard` (the desk's browser, for postings that turn away plain requests). None is read, either way,
    of an employer whose site refused the search (Watch.refused). One that wasn't read, or turns out to be elsewhere,
    isn't preselected: its requirements (a degree, a clearance) are unchecked.
    A search that reports its employers as they answer (search.Watch) has their postings read meanwhile, and
    `on_progress` is told what there is so far; what is returned at the end is the same either way. `busy` and `rank`
    go to the search (Watch). A posting's text read by `fetch_posting` (or `fetch_hard`) is kept a week (_Postings),
    so the next search reads only the new ones."""
    keep = fetch is fetch_posting
    async with _one_client(fetch) as fetch:
        query, location = target_query(prof), target_location(prof)
        reading = _Reading(prof, today, query, location, fetch, on_progress, keep)
        try:
            with watched(Watch(reading.expect, reading.found, busy, rank, reading.refused)):
                found = await search(query, location, limit_per_company)
            return await _finish(reading, found, query, location, read_postings, fetch_hard)
        finally:
            await reading.stop()


@contextlib.asynccontextmanager
async def _one_client(fetch: Fetch) -> AsyncIterator[Fetch]:
    """The posting reader of one search: `fetch_posting` on one HTTP client for all its reads (not one each, so a
    site's connection is made once); any other reader as it is."""
    if fetch is not fetch_posting:
        yield fetch
        return
    async with reading_client() as client:
        yield functools.partial(fetch_posting, client=client)


async def _finish(reading: _Reading, found: dict[str, Any], query: str, location: str | None, read_postings: int,
                  fetch_hard: Fetch | None) -> dict[str, Any]:
    """The whole search's answer: its openings scored, the postings not yet read read, and listed."""
    items: list[dict[str, Any]] = []
    for r in found.get("results", []):
        items.append({**r, "fit": score_listing(r, reading.prof, today=reading.today)})
    items.sort(key=lambda x: -x["fit"].score)
    reading.items = items  # (what there is so far is now these)
    # (every employer whose search failed, by name: the errors may say one job system once for several of them, or the
    # person's own connection: search.Reach)
    told, errors = dict(reading.answered), found.get("errors", {})
    unanswered = sorted({n for n, e in told.items() if e} | {n for n in errors if told.get(n) != ""})
    # (did every employer's search fail, with no opening from any? Counted by employer, for the same reason. A site
    # that turned the desk away answered, so it's no lost connection)
    failing = {n for n, e in told.items() if e} if told else set(errors)
    none_answered = not items and not reading.refused and 0 < found.get("asked", 0) <= len(failing)
    reading.answered.update({name: "" for name in reading.expected if name not in reading.answered})
    ranks = _ranked(items, reading.home)
    readable = [i for i in items if i.get("company") not in reading.refused]
    wanted = list({id(i): i for i in readable[:read_postings] + [i for i in readable if i["fit"].recommended]}.values())
    priority = {id(i): (*ranks[i["url"]], *_order(i)) for i in wanted}
    to_read = sorted(wanted, key=lambda i: priority[id(i)])[:READ_AT_MOST]

    async def read(item: dict[str, Any]) -> None:
        if (task := reading.tasks.get(item["url"])) is not None:
            await task
        if item["url"] in reading.posts:
            reading.take(item, reading.posts[item["url"]])
        else:
            await reading.read(item, priority[id(item)])

    for item in items:  # (those read already, or kept, show at once)
        if item["url"] in reading.posts:
            reading.take(item, reading.posts[item["url"]])
    reading.said()
    await asyncio.gather(*(read(i) for i in to_read))
    if fetch_hard is not None:
        # the rest the hard way, one at a time, best first, a few: the browser is shared with the
        # applications, and a portal that turned one away (or is down) isn't asked again
        failed: set[str] = set()
        hard = 0
        chosen = {id(i) for i in to_read}
        unread = [i for i in items if id(i) in chosen and not _has_text(i.get("posting"))]
        for item in sorted(unread, key=lambda i: -i["fit"].score):
            host = host_of(item["url"])
            if hard >= HARD_READS or host in failed:
                continue
            hard += 1
            posting = await _read(item, [(fetch_hard, item["url"])])
            if posting is None or not _has_text(posting):
                failed.add(host)
                continue
            reading.kept.put(item["url"], posting)
            reading.take(item, posting)
    reading.kept.trim()
    return {"query": query, "location": location, "results": _listed(items, location),
            "errors": errors, "failed": unanswered, "browser_only": found.get("browser_only", []),
            "none_answered": none_answered}
